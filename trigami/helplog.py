"""The per-run record of every time Trigami asked for help (build 69, package A11).

One row each time Wisdom was looked in, the web was searched, or the fallback model was asked (or the step was skipped, with the reason):
when, why, what was asked in one line, what came back in one line, and whether the next tool step then succeeded. Kept in
`<home>/help.db` (SQLite, counts and short scrubbed lines only; never a key, a token or a long text). Every function is safe to call
from any thread and never raises: a log failure must not stop a run.

Kinds: wisdom | web | fallback | second_look | handoff.   Outcomes: used | none | answered | declined | failed | capped | skipped | ...
"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from pathlib import Path

from . import run_tuning as T
from .evidence import shell_exit_code

_lock = threading.Lock()
_SCHEMA = """CREATE TABLE IF NOT EXISTS help (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run TEXT NOT NULL, ts REAL NOT NULL, kind TEXT NOT NULL, why TEXT NOT NULL DEFAULT '',
    asked TEXT NOT NULL DEFAULT '', said TEXT NOT NULL DEFAULT '', outcome TEXT NOT NULL DEFAULT '', mark INTEGER NOT NULL DEFAULT 0,
    next_ok INTEGER)"""
_KINDS = ("wisdom", "web", "fallback", "second_look", "handoff")
_CTRL = re.compile(r"[\x00-\x1f\x7f]+")


def db_path(home) -> Path:
    return Path(home) / "help.db"


def _line(value: object, limit: int = T.HELP_LINE_CHARS) -> str:
    """One short, scrubbed line (secrets, tokens and the user's home folder are replaced before anything is stored)."""
    try:
        from .redact import scrub
        text = scrub(value if isinstance(value, str) else ("" if value is None else str(value)), paths=True)
    except Exception:
        text = ""
    return " ".join(_CTRL.sub(" ", text).split())[:limit]


def _connect(home) -> sqlite3.Connection:
    p = db_path(home)
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=5)
    con.execute(_SCHEMA)
    return con


def record(home, run: str, kind: str, *, why: str = "", asked: str = "", said: str = "", outcome: str = "", mark: int = 0) -> int:
    """Add one row. `mark` is the count of tool results seen so far: the next tool result after it decides `next_ok`. Returns the row id
    (0 when nothing was written)."""
    if home is None or not run or kind not in _KINDS:
        return 0
    try:
        with _lock:
            con = _connect(home)
            try:
                cur = con.execute("INSERT INTO help (run, ts, kind, why, asked, said, outcome, mark) VALUES (?,?,?,?,?,?,?,?)",
                                  (str(run)[:64], time.time(), kind, _line(why), _line(asked), _line(said), _line(outcome, 60), int(mark)))
                rid = int(cur.lastrowid or 0)
                con.execute("DELETE FROM help WHERE id <= (SELECT MAX(id) FROM help) - ?", (T.HELP_LOG_MAX_ROWS,))
                con.commit()
                return rid
            finally:
                con.close()
    except Exception:
        return 0


def update(home, row_id: int, **fields) -> None:
    """Fill in what came back (said, outcome) on a row written before the answer was known."""
    allowed = {"said": T.HELP_LINE_CHARS, "outcome": 60, "asked": T.HELP_LINE_CHARS, "why": T.HELP_LINE_CHARS}
    sets = {k: _line(v, allowed[k]) for k, v in fields.items() if k in allowed}
    if home is None or not row_id or not sets:
        return
    try:
        with _lock:
            con = _connect(home)
            try:
                con.execute(f"UPDATE help SET {', '.join(k + '=?' for k in sets)} WHERE id=?", (*sets.values(), int(row_id)))
                con.commit()
            finally:
                con.close()
    except Exception:
        pass


def resolve(home, run: str, results_seen: int, ok: bool) -> None:
    """A tool step finished: every row of this run that was written before it and not yet judged is marked helped (ok) or not."""
    if home is None or not run:
        return
    try:
        with _lock:
            con = _connect(home)
            try:
                con.execute("UPDATE help SET next_ok=? WHERE run=? AND next_ok IS NULL AND mark < ? AND outcome NOT IN ('skipped','declined','capped','no_help')",
                            (1 if ok else 0, str(run)[:64], int(results_seen)))
                con.commit()
            finally:
                con.close()
    except Exception:
        pass


def tool_ok(status: str, text: object) -> bool:
    """Did a tool step work: status ok, no error line, no non-zero exit code."""
    t = str(text or "")
    return status == "ok" and not t.startswith("error") and not shell_exit_code(t)


def rows(home, run: str) -> list[dict]:
    if home is None or not run or not db_path(home).exists():
        return []
    try:
        with _lock:
            con = _connect(home)
            try:
                cur = con.execute("SELECT id, ts, kind, why, asked, said, outcome, next_ok FROM help WHERE run=? ORDER BY id", (str(run)[:64],))
                return [{"id": r[0], "when": r[1], "kind": r[2], "why": r[3], "asked": r[4], "said": r[5], "outcome": r[6],
                         "next_step_ok": None if r[7] is None else bool(r[7])} for r in cur.fetchall()]
            finally:
                con.close()
    except Exception:
        return []


def counts(rs: list[dict]) -> dict:
    out = {"web": 0, "fallback": 0, "second_look": 0, "wisdom": 0, "skipped": 0}
    for r in rs:
        if r["outcome"] == "skipped":
            out["skipped"] += 1
        elif r["kind"] in ("web",):
            out["web"] += 1
        elif r["kind"] in ("fallback", "handoff"):
            out["fallback"] += 1
        elif r["kind"] == "second_look":
            out["second_look"] += 1
        elif r["kind"] == "wisdom":
            out["wisdom"] += 1
    return out


def _times(n: int) -> str:
    return "once" if n == 1 else f"{n} times"


def card_line(rs: list[dict], fallback_name: str = "") -> str:
    """"Asked for help: searched the web once; asked Claude once (it said: ...)." or "" when no help was used."""
    c = counts([r for r in rs if r["outcome"] != "skipped"])
    name = fallback_name or "the fallback model"
    parts = []
    if c["web"]:
        parts.append(f"searched the web {_times(c['web'])}")
    if c["fallback"] or c["second_look"]:
        said = next((r["said"] for r in reversed(rs) if r["kind"] in ("fallback", "handoff") and r["outcome"] == "answered" and r["said"]), "")
        n = c["fallback"]
        if n:
            tail = f" (it said: {said[:100].rstrip('. ')})" if said else ""
            parts.append(f"asked {name} {_times(n)}{tail}")
        if c["second_look"]:
            parts.append(f"had {name} take a second look")
    return ("Asked for help: " + "; ".join(parts) + ".") if parts else ""


def tried_lines(rs: list[dict], fallback_name: str = "") -> list[str]:
    """What was tried, one plain line each, with how it ended (for the honest ending and the card)."""
    name = fallback_name or "the fallback model"
    words = {"wisdom": "Wisdom", "web": "Web search", "fallback": name, "handoff": name, "second_look": f"{name} second look"}
    out: list[str] = []
    for r in rs:
        who = words.get(r["kind"], r["kind"])
        if r["outcome"] == "skipped":
            out.append(f"{who}: skipped ({r['why'] or 'not allowed'})")
            continue
        end = {"answered": "answered", "used": "found something", "none": "found nothing", "declined": "you declined", "capped": "daily limit reached",
               "failed": "did not work", "timeout": "no answer in time",
               "no_help": "answered, but could not use it (it could not see the file, or gave no real answer)"}.get(r["outcome"], r["outcome"] or "tried")
        after = "" if r["next_step_ok"] is None else (", and the next step worked" if r["next_step_ok"] else ", but the next step still failed")
        out.append(f"{who}: {end}{after}")
    return out
