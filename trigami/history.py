"""Saved conversations for the terminal view: list, resume, branch.

A saved session is a short record of what was asked and answered, NOT the raw model
messages: for each run the task, the final answer, the status and the names of the tools
used. That keeps secrets out (tool output and file contents are never stored) and makes
resuming work in any tool mode. A resumed run gets the earlier turns as background in its
first message, under the untrusted-summary label (Agent.run(context=...)). Build 125: a run
that ended without finishing also leaves its newest summary (`notes`, secrets taken out), so
what it learned is not lost.

Files live in `<config home>/sessions/<id>.json`. The config home is in the hard-deny set,
so the model's tools can neither read nor plant a session. Reads validate every field;
anything odd is dropped or the file is ignored. Writes are atomic.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
import time
from pathlib import Path

from . import runcard

SESSIONS_DIR = "sessions"
MAX_SESSIONS = 200
MAX_TURNS = 200
MAX_TEXT = 4000
MAX_CONTEXT_CHARS = 12000
MAX_NOTES = 2000
_ID = re.compile(r"[0-9a-f]{12}")


def sessions_path(home: Path | str) -> Path:
    return Path(home) / SESSIONS_DIR


def _text(value: object, limit: int = MAX_TEXT) -> str:
    return value[:limit] if isinstance(value, str) else ""


OMITTED = "[earlier turns omitted]"
NOTES_HEAD = "NOTES FROM THAT RUN, which ended before it was finished:"
NOTES_END = "(end of the notes)"
_NOTES = re.compile(rf"\n?{re.escape(NOTES_HEAD)}.*?(?:{re.escape(NOTES_END)}|\Z)", re.S)


def without_notes(text: str) -> str:
    """The text of `context_for` without the saved notes. They say where the work is and what was seen there, so a model that is not on the
    user's own hardware never gets them, also when the run that wrote them had a model on this computer."""
    text = _NOTES.sub("", text)
    before, omitted, rest = text.partition(f"{OMITTED}\n")
    # A long text is cut at its front, so the notes can have lost their first lines: then they start where the text does.
    return before + omitted + rest[rest.index(NOTES_END) + len(NOTES_END):] if NOTES_END in rest else text


def clean_notes(value: object) -> str:
    """The notes of a run that ended early, at most MAX_NOTES characters, cut at the end of a line when there is one."""
    text = value.strip() if isinstance(value, str) else ""
    if len(text) <= MAX_NOTES:
        return text
    return text[:MAX_NOTES + 1].rpartition("\n")[0].rstrip() or text[:MAX_NOTES]


_TIMING_KEYS = ("wall_secs", "model_secs", "prefill_secs", "decode_secs", "model_other_secs", "first_wait_secs", "tail_secs",
                "model_other_explained_secs", "timed_calls", "tool_secs", "check_secs",
                "model_calls", "main_calls", "side_calls", "side_secs", "prompt_tokens", "evaluated_tokens", "cached_tokens",
                "cache_hit_rate", "main_cache_hit_rate", "completion_tokens")
_STEP_KEYS = ("step", "secs", "prompt_tokens", "evaluated_tokens", "cached_tokens", "cache_hit", "completion_tokens", "prefill_ms", "decode_ms", "ttft_ms", "tail_ms", "tool_secs", "calls")


def _num(v: object) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) < 1e12 else None


def clean_timing(raw: object) -> dict | None:
    """The per-run timing summary (speed.RunTiming.summary) as stored in a turn: numbers only, a bounded number of rows."""
    if not isinstance(raw, dict):
        return None
    out: dict = {k: _num(raw.get(k)) for k in _TIMING_KEYS if _num(raw.get(k)) is not None}
    rounds = raw.get("rounds")
    if isinstance(rounds, dict):
        out["rounds"] = {str(k)[:30]: int(v) for k, v in list(rounds.items())[:12] if isinstance(v, int) and not isinstance(v, bool)}
    rows = raw.get("steps")
    if isinstance(rows, list):
        keep = []
        for r in rows[:80]:
            if isinstance(r, dict):
                row = {k: _num(r.get(k)) for k in _STEP_KEYS if _num(r.get(k)) is not None}
                row["purpose"] = _text(r.get("purpose"), 12)
                keep.append(row)
        out["steps"] = keep
    return out or None


MAX_CALLS = 3000       # build 76 (item 167): tool calls kept per turn (the older limit was 50)
MAX_CALL_PATH = 300    # characters of a file call's path
MAX_FILE_ROWS = 50     # build 76 (item 142 b): files named under one answer (the same limit as runfiles.MAX_ROWS)


def clean_calls(names: object, paths: object) -> tuple[list[str], list[str]]:
    """Build 76 (item 167): the whole call list (names, in order) and, parallel to it, the PATH argument of file calls ("" for the
    rest; never content or any other argument). Both are bounded; the paths list is always as long as the names list."""
    if not isinstance(names, list):
        return [], []
    given = paths if isinstance(paths, list) else []
    out_n: list[str] = []
    out_p: list[str] = []
    for i, n in enumerate(names[:MAX_CALLS]):
        if isinstance(n, str):
            out_n.append(_text(n, 40))
            out_p.append(_text(given[i] if i < len(given) else "", MAX_CALL_PATH))
    return out_n, out_p


def call_path(args: object) -> str:
    """The PATH argument of a tool call (write_file, read_file, edit, patch, append, delete, view_document and any other tool that
    takes a `path`), cut to MAX_CALL_PATH; "" for a call without one. Never any other argument, never file content."""
    if isinstance(args, dict):
        for key in ("path", "file_path"):
            v = args.get(key)
            if isinstance(v, str) and v:
                return v[:MAX_CALL_PATH]
    return ""


def clean_files(raw: object) -> dict | None:
    """Build 76 (item 142 b): the files a run made, as saved with its turn (`runfiles.changed` plus the run's project id), so the list
    and its download links come back after a reload. Bounded; None when there is nothing to keep."""
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
        return None
    items = []
    for r in raw["items"][:MAX_FILE_ROWS * 4]:
        if len(items) >= MAX_FILE_ROWS:
            break
        if isinstance(r, dict) and isinstance(r.get("path"), str) and r["path"]:
            items.append({"path": _text(r["path"], MAX_CALL_PATH), "name": _text(r.get("name"), 200),
                          "size": int(_num(r.get("size")) or 0), "mtime": _num(r.get("mtime")) or 0.0, "open": r.get("open") is True})
    if not items:
        return None
    more = raw.get("more")
    return {"root": _text(raw.get("root"), 500), "items": items,
            "more": more if isinstance(more, int) and not isinstance(more, bool) and 0 <= more <= 10**6 else 0,
            "complete": raw.get("complete") is True,
            **({"project": raw["project"]} if isinstance(raw.get("project"), str) and _ID.fullmatch(raw["project"]) else {})}


def _clean_turn(raw: object) -> dict | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("task"), str):
        return None
    tools = raw.get("tools")
    steps = raw.get("steps")
    return {
        "task": _text(raw["task"]), "final": _text(raw.get("final")), "status": _text(raw.get("status"), 40),
        "steps": steps if isinstance(steps, int) and not isinstance(steps, bool) and 0 <= steps <= 10000 else 0,
        "tools": [_text(t, 40) for t in tools[:50] if isinstance(t, str)] if isinstance(tools, list) else [],
        # build 69 (C4): every tool call in order (tools above is de-duplicated), so a reloaded chat shows all its steps; optional, old records have none
        # build 76 (item 167): `calls` stays a list of names (1.15.0 and 1.15.1 read it as strings, the first 50) but is now whole;
        # `call_paths` is a NEW parallel list (same length) with the path of file calls; older versions simply ignore it
        **({"calls": clean_calls(raw["calls"], raw.get("call_paths"))[0]} if isinstance(raw.get("calls"), list) and raw["calls"] else {}),
        **({"call_paths": clean_calls(raw["calls"], raw.get("call_paths"))[1]}
           if isinstance(raw.get("calls"), list) and any(isinstance(x, str) and x for x in (raw.get("call_paths") or [])) else {}),
        **({"files": clean_files(raw.get("files"))} if clean_files(raw.get("files")) else {}),  # build 76 (item 142 b)
        **({"timing": clean_timing(raw.get("timing"))} if clean_timing(raw.get("timing")) else {}),
        **({"card": runcard.clean_card(raw.get("card"))} if runcard.clean_card(raw.get("card")) else {}),  # build 44
        **({"model": _text(raw.get("model"), 80)} if raw.get("model") else {}),  # build 46: the model that answered this turn
        # build 64: the run that made this turn, so thumbs and Save correction work on older answers (old records have none)
        **({"memory": True} if raw.get("memory") is True else {}),  # build 64: this turn used Memory; the next run counts it as carried
        **({"desktop": True} if raw.get("desktop") is True else {}),  # build 69: this turn read the screen; the next run counts it as read (old readers ignore it)
        **({"notes": clean_notes(raw.get("notes"))} if clean_notes(raw.get("notes")) else {}),  # build 125: see the top of this file
        **({"run_id": raw["run_id"]} if isinstance(raw.get("run_id"), str) and _ID.fullmatch(raw["run_id"]) else {}),
    }


MAX_DRAFTS = 50
_DRAFT_STATES = ("offered", "queued", "drafting", "drafted", "no_skill", "refused", "error", "dismissed", "expired")


def clean_drafts(raw: object) -> dict:
    """Build 66: the skill draft pass's state per run (`run_id -> {offer, state, name, reason}`), as shown again after a reload."""
    if not isinstance(raw, dict):
        return {}
    out: dict = {}
    for rid, d in list(raw.items())[-MAX_DRAFTS:]:
        if isinstance(rid, str) and _ID.fullmatch(rid) and isinstance(d, dict) and d.get("state") in _DRAFT_STATES:
            out[rid] = {"offer": _text(d.get("offer"), 80), "state": d["state"], "name": _text(d.get("name"), 64),
                        "reason": _text(d.get("reason"), 300)}
    return out


def clean_record(raw: object) -> dict | None:
    """A validated copy of a stored record, or None when it is not one."""
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not _ID.fullmatch(raw["id"]):
        return None
    turns = raw.get("turns")
    if not isinstance(turns, list):
        return None
    good = [t for t in (_clean_turn(t) for t in turns[:MAX_TURNS]) if t]
    def num(key):
        v = raw.get(key)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else 0.0
    return {
        "id": raw["id"], "title": _text(raw.get("title"), 120), "model": _text(raw.get("model"), 80),
        "workspace": _text(raw.get("workspace"), 500), "created": num("created"), "updated": num("updated"),
        "unread": raw.get("unread") is True,  # build 44: a run ended here and the chat was not opened since
        "pin_model": _text(raw.get("pin_model"), 64),  # build 46: this chat always uses this model ("" = none)
        "turns": good, "branched_from": raw["branched_from"] if isinstance(raw.get("branched_from"), str)
        and _ID.fullmatch(raw["branched_from"]) else "",
        **({"skill_drafts": clean_drafts(raw.get("skill_drafts"))} if clean_drafts(raw.get("skill_drafts")) else {}),  # build 66
    }


def new_record(model: str, workspace: str) -> dict:
    now = time.time()
    return {"id": secrets.token_hex(6), "title": "", "model": model, "workspace": workspace,
            "created": now, "updated": now, "turns": [], "branched_from": "", "unread": False,
            "pin_model": ""}


def add_turn(record: dict, task: str, final: str, status: str, steps: int, tools: list[str], timing: dict | None = None,
             card: dict | None = None, model: str = "", run_id: str = "", memory: bool = False, desktop: bool = False,
             call_paths: list[str] | None = None, files: dict | None = None, notes: str = "") -> None:
    """Append one finished run (with where its time went, build 42). The first task names the session."""
    record["turns"].append(_clean_turn({"task": task, "final": final, "status": status, "steps": steps,
                                        "tools": list(dict.fromkeys(tools)), "calls": list(tools), "timing": timing, "card": card, "model": model,
                                        "run_id": run_id, "memory": memory, "desktop": desktop,
                                        "call_paths": call_paths, "files": files, "notes": notes}))
    record["turns"] = record["turns"][-MAX_TURNS:]
    record["updated"] = time.time()
    if not record["title"]:
        record["title"] = " ".join(task.split())[:80]


def branch(record: dict, upto: int) -> dict:
    """A new record holding the first `upto` turns of `record` (0 = an empty branch)."""
    upto = max(0, min(int(upto), len(record["turns"])))
    out = new_record(record.get("model", ""), record.get("workspace", ""))
    out["turns"] = [dict(t, tools=list(t["tools"])) for t in record["turns"][:upto]]
    out["title"] = (record.get("title") or "session") + f" (branch at turn {upto})"
    out["branched_from"] = record["id"]
    return out


def context_for(record: dict) -> str:
    """Earlier turns as plain text for Agent.run(context=...), newest turns kept when long. Of the saved notes only the newest: a later
    run's summary was written with the earlier notes in front of it."""
    parts = []
    noted = next((t for t in reversed(record["turns"]) if t.get("notes")), None)
    for t in record["turns"]:
        line = f"USER: {t['task']}\nASSISTANT ({t['status'] or 'done'}): {t['final']}"
        if t["tools"]:
            line += f"\n(tools used: {', '.join(t['tools'])})"
        if t is noted:
            line += f"\n{NOTES_HEAD}\n{t['notes'].replace(NOTES_END, '').replace(NOTES_HEAD, '')}\n{NOTES_END}"
        parts.append(line)
    text = "\n\n".join(parts)
    if len(text) > MAX_CONTEXT_CHARS:
        text = f"{OMITTED}\n" + text[-MAX_CONTEXT_CHARS:]
    return text


class HistoryStore:
    def __init__(self, home: Path | str):
        self.dir = sessions_path(home)

    def _file(self, sid: str) -> Path:
        return self.dir / f"{sid}.json"

    def save(self, record: dict) -> None:
        rec = clean_record(record)
        if rec is None:
            raise ValueError("not a session record")
        try:
            self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=self.dir)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(rec, fh, indent=1)
                os.replace(tmp, self._file(rec["id"]))
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
        except OSError:
            return  # history is a convenience; a full disk must not stop a run
        self._prune()

    def load(self, sid: str) -> dict | None:
        if not isinstance(sid, str) or not _ID.fullmatch(sid):
            return None
        try:
            return clean_record(json.loads(self._file(sid).read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return None

    def delete(self, sid: str) -> bool:
        """Remove one saved record (only the saved file). False when there was none."""
        if not isinstance(sid, str) or not _ID.fullmatch(sid):
            return False
        try:
            self._file(sid).unlink()
            return True
        except OSError:
            return False

    def list(self) -> list[dict]:
        """Valid records, newest first."""
        out = []
        try:
            files = [p for p in self.dir.iterdir() if p.suffix == ".json" and _ID.fullmatch(p.stem)]
        except OSError:
            return []
        for p in files:
            rec = self.load(p.stem)
            if rec and rec["turns"]:
                out.append(rec)
        return sorted(out, key=lambda r: r["updated"], reverse=True)

    def _prune(self) -> None:
        try:
            files = sorted((p for p in self.dir.iterdir() if p.suffix == ".json"), key=lambda p: p.stat().st_mtime)
            for p in files[:-MAX_SESSIONS]:
                p.unlink()
        except OSError:
            pass
