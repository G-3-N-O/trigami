"""Usage dashboard data (ARCHITECTURE 1.20, M4.6): the ledger, the price table, the numbers and the CSV.

Everything is local. Per-project numbers (project_totals, project_summary) come from an incremental cache of the ledger.
Two files live in the config home and both are inside the hard-deny set, with the fallback
spend-cap files' extra rule (Braveheart does not unlock them):

  usage-ledger.jsonl   append-only records: one per model call, one per run, one per worker-mode packet.
                       Counts and names only: never task text, file contents, keys or a conversation.
  usage-prices.json    the editable price table (dollars per million tokens), the electricity numbers and the
                       model the "saved" estimate compares against.

Every dollar figure is an ESTIMATE. "Saved" is what the same tokens would have cost on a frontier model
(`compare_to` in the price table), less what actually went to cloud models and the manager, less electricity.
It is not a bill. Nothing here sends anything anywhere.
"""

from __future__ import annotations

import csv
import io
import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path

from . import tokens as tkn
from . import tokrate

LEDGER_NAME = "usage-ledger.jsonl"
PRICES_NAME = "usage-prices.json"
PERIODS = ("day", "week", "month")
SLICES = ("model", "project", "caller", "job")
PRICES_DATE = "2026-10-28"
MAX_PRICE = 1000.0

# Dollars per million tokens. Claude rows are the published API prices on the date above; the OpenAI row and the
# electricity numbers are guesses. Edit them in Settings > Advanced > Usage prices.
DEFAULT_PRICES: dict = {
    "updated": PRICES_DATE,
    "compare_to": "claude-sonnet",
    "watts": 250.0,        # a guess: what the PC draws more while the local model works
    "kwh_price": 0.16,     # a guess: a typical US price per kWh
    "models": [
        {"id": "claude-fable", "label": "Claude Fable", "provider": "Claude", "match": ["fable"],
         "in": 10.0, "out": 50.0, "cache": 0.25},
        {"id": "claude-opus", "label": "Claude Opus", "provider": "Claude", "match": ["opus"],
         "in": 4.0, "out": 20.0, "cache": 0.20},
        {"id": "claude-sonnet", "label": "Claude Sonnet", "provider": "Claude", "match": ["sonnet"],
         "in": 2.0, "out": 10.0, "cache": 0.20},
        {"id": "claude-haiku", "label": "Claude Haiku", "provider": "Claude", "match": ["haiku"],
         "in": 0.10, "out": 0.50, "cache": 0.01},  # the cached price is a guess
        {"id": "openai-gpt", "label": "OpenAI GPT (guess)", "provider": "OpenAI",
         "match": ["gpt", "codex", "chatgpt", "openai", "o3", "o4"], "in": 1.25, "out": 10.0, "cache": 0.125},
    ],
}

METHOD_NOTES = (
    "Everything on this page is an estimate, not a bill. The prices come from the table in Settings > Advanced and "
    "are dated; edit them and every figure changes.",
    "Local tokens are what your local model read and wrote, even when its engine runs on another PC. A step re-reads the whole conversation, so the "
    "reading side is large; the part the server reused from its cache is priced at the cheap cached rate.",
    "Dollars saved = what those local tokens would have cost on the comparison model, minus what actually went to "
    "cloud models (hand-offs when the local model was stuck or down), minus what the manager (Claude Code or Codex) "
    "spent sending jobs and reading results, minus the electricity estimate.",
    "Where a server does not report token counts, they are estimated from text length (about 4 characters to a "
    "token) and marked as estimated.",
    "Electricity = watts x the time the local model ran x your price per kWh. Both numbers are guesses until you "
    "set your own.",
    "Trigami stores usage records in two files in the settings folder on the computer running the app.",
)

_locks: dict[str, threading.Lock] = {}


def _lock_for(path: Path) -> threading.Lock:
    return _locks.setdefault(str(path), threading.Lock())


def ledger_path(home: Path) -> Path:
    return Path(home) / LEDGER_NAME


def prices_path(home: Path) -> Path:
    return Path(home) / PRICES_NAME


# ---- price table ----------------------------------------------------------------------------------------------------
class PriceError(ValueError):
    pass


def _num(v: object, what: str, hi: float = MAX_PRICE) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= hi or v != v:
        raise PriceError(f"{what} must be a number from 0 to {hi:g}")
    return float(v)


def validate_prices(raw: object) -> dict:
    """A clean price table, or PriceError with plain words."""
    if not isinstance(raw, dict):
        raise PriceError("the price table must be an object")
    rows_in = raw.get("models")
    if not isinstance(rows_in, list) or not 1 <= len(rows_in) <= 40:
        raise PriceError("the price table needs between 1 and 40 models")
    rows, seen = [], set()
    for r in rows_in:
        if not isinstance(r, dict):
            raise PriceError("each model row must be an object")
        rid = str(r.get("id", "")).strip()[:40]
        if not rid or rid in seen:
            raise PriceError("each model row needs its own short id")
        seen.add(rid)
        match = [str(m).strip().lower()[:40] for m in (r.get("match") or []) if str(m).strip()][:12]
        rows.append({"id": rid, "label": str(r.get("label") or rid)[:60], "provider": str(r.get("provider") or "Cloud")[:30],
                     "match": match, "in": _num(r.get("in"), f"{rid}: input price"),
                     "out": _num(r.get("out"), f"{rid}: output price"),
                     "cache": _num(r.get("cache", r.get("in")), f"{rid}: cached-input price")})
    cmp_to = str(raw.get("compare_to", ""))
    if cmp_to not in seen:
        raise PriceError("the comparison model must be one of the rows")
    return {"updated": str(raw.get("updated") or PRICES_DATE)[:10], "compare_to": cmp_to,
            "watts": _num(raw.get("watts", 250), "watts", 20000), "kwh_price": _num(raw.get("kwh_price", 0.16), "price per kWh", 10),
            "models": rows}


def load_prices(home: Path) -> dict:
    """The saved table, or the defaults when the file is missing or damaged."""
    try:
        return validate_prices(json.loads(prices_path(home).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return validate_prices(DEFAULT_PRICES)


def save_prices(home: Path, raw: object) -> dict:
    table = validate_prices(raw)
    table["updated"] = datetime.now().strftime("%Y-%m-%d")
    path = prices_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    tmp.write_text(json.dumps(table, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return table


def price_row(prices: dict, model: str) -> dict:
    """The row for a model name (first row whose match words appear in it), else the comparison row."""
    low = (model or "").lower()
    for r in prices["models"]:
        if any(m in low for m in r["match"]):
            return r
    return next(r for r in prices["models"] if r["id"] == prices["compare_to"])


def dollars(row: dict, uncached_in: float, cached_in: float, out: float) -> float:
    return (uncached_in * row["in"] + cached_in * row["cache"] + out * row["out"]) / 1e6


def hosted_price(prices: dict, model: str) -> tuple[float, float]:
    """(input, output) dollars per million tokens for a hosted model, from the price table. A model no row matches is
    counted at the Claude Sonnet row, to be safe (the monthly API cap and the planner's per-job tally both use this)."""
    low = (model or "").lower()
    for r in prices["models"]:
        if any(m in low for m in r["match"]):
            return (r["in"], r["out"])
    row = next((r for r in prices["models"] if r["id"] == "claude-sonnet"), None) or price_row(prices, model)
    return (row["in"], row["out"])


# ---- the ledger -----------------------------------------------------------------------------------------------------
def est_tokens(chars: int) -> int:
    return tkn.ceil(max(0, chars))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def append(home: Path, record: dict) -> bool:
    """Add one record. A write problem returns False and never stops a run."""
    path = ledger_path(home)
    try:
        line = json.dumps(record, ensure_ascii=True, separators=(",", ":"))
        with _lock_for(path):
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        return True
    except (OSError, TypeError, ValueError):
        return False


def read_records(home: Path) -> list[dict]:
    """Every readable record. A damaged line is skipped."""
    out: list[dict] = []
    try:
        with open(ledger_path(home), encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and isinstance(r.get("ts"), str) and r.get("t") in ("call", "run", "manager"):
                    out.append(r)
    except OSError:
        pass
    return out


def eyes_records(audit_path: Path) -> list[dict]:
    """Cloud frames Eyes sent, from the audit log's `eyes_off` entries (frames, model, cloud). Tokens are not
    reported there, so they are estimated (about 1,500 per frame in, 60 out) and marked as such."""
    out: list[dict] = []
    try:
        with open(audit_path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"eyes_off"' not in line:
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                a = e.get("args") or {}
                n = a.get("frames_sent")
                if e.get("tool") != "eyes_off" or not a.get("cloud") or not isinstance(n, int) or n <= 0:
                    continue
                out.append({"t": "call", "ts": e.get("ts", ""), "run": "eyes", "job": "eyes", "model": str(a.get("model") or "(Eyes model)"),
                            "cloud": True, "fb": False, "eyes": True, "caller": "Eyes", "project": e.get("project", ""),
                            "pt": 1500 * n, "ct": 60 * n, "cached": 0, "est": True, "secs": 0, "calls": n})
    except OSError:
        pass
    return out


def provider_label(prices: dict, model: str) -> str:
    low = (model or "").lower()
    for r in prices["models"]:
        if any(m in low for m in r["match"]):
            return r["provider"]
    return "Other cloud"


class Recorder:
    """Writes the usage records for one agent run. Built by `make_agent`; the agent calls `call` after each model
    reply, `event` for each of its events and `finish` once when the run ends. It never raises."""

    def __init__(self, home: Path, *, run: str, caller: str, project: str, model: str, cloud: bool, job: str = "",
                 project_id: str = ""):
        self.home, self.run, self.caller, self.project = Path(home), run, caller, project
        self.pid = str(project_id or "")  # build 82: the project's stable id, written next to its name (the CLI has none)
        self.model, self.cloud, self.job = model, cloud, job or run
        self.chat = ""  # build 69 (S6): the chat this run belongs to; a budget run and its continuation share it
        self.retries = 0
        self.rungs: dict[str, int] = {}
        self.fallbacks = 0
        self._t0 = datetime.now().timestamp()
        self._t0m = time.monotonic()  # build 69 round 2: monotonic stamps for the waits the events show (a retry's failed call)
        self._mark = self._t0m
        self._retry_secs = 0.0
        self._timing: dict | None = None  # build 69 (7c): the run's timing summary, from the agent's run_timing event
        try:  # build 69 (7a): detailed logging follows the switch in this config home (a no-op while it is off)
            from . import diaglog
            diaglog.configure(self.home)
        except Exception:
            pass

    def call(self, turn, prompt_chars: int, secs: float, purpose: str = "main") -> None:
        try:
            t = getattr(turn, "timings", None) or {}
            model = getattr(turn, "model", "") or self.model
            fb = model != self.model
            est = False
            pt = getattr(turn, "prompt_tokens", None) or 0
            if not pt:
                pt, est = est_tokens(prompt_chars), True
            ct = int(t.get("completion_tokens") or 0)
            if not ct:
                chars = len(getattr(turn, "text", "") or "") + sum(
                    len(json.dumps(getattr(c, "arguments", {}), default=str)) for c in getattr(turn, "tool_calls", []) or [])
                ct, est = est_tokens(chars), True
            pn = int(t.get("prompt_tokens") or 0)
            cached = int(t.get("cached_tokens") or 0) or (max(0, pt - pn) if pn and pt >= pn else 0)
            rec = {"t": "call", "ts": _now_iso(), "run": self.run, "job": self.job, "model": model,
                   "cloud": True if fb else self.cloud, "fb": fb, "caller": self.caller, "project": self.project,
                   **_pid_key(self.pid), "pt": int(pt), "ct": int(ct), "cached": min(int(cached), int(pt)), "est": est, "secs": round(secs, 2)}
            if purpose != "main":
                rec["purpose"] = purpose  # build 42: review | summary, so side calls can be told from the steps
            for key, name in (("pn", "prompt_tokens"), ("pms", "prefill_ms"), ("cn", "completion_tokens"), ("dms", "decode_ms")):
                if t.get(name):
                    rec[key] = round(float(t[name]), 1)
            win = tokrate.measured_window(t)  # build 85 (item 238): our own decode seconds, thinking included
            if win and win >= 0.05:
                rec["dsecs"] = round(min(win, max(0.0, secs)), 2)
            append(self.home, rec)
            self._mark = time.monotonic()
            from . import diaglog  # build 69 (7a): one line per model call while detailed logging is on
            diaglog.model_call(run=self.run, model=model, secs=secs, prompt_tokens=int(pt), completion_tokens=int(ct), cached=rec["cached"],
                               prefill_ms=float(t.get("prefill_ms") or 0), decode_ms=float(t.get("decode_ms") or 0), purpose=purpose, estimated=est)
        except Exception:
            pass

    def hand_off(self) -> None:
        """A hand-off whose turn is counted by `call` (the fallback model took a step): count it in `fbs` (build 50)."""
        self.fallbacks += 1

    def question_call(self, model: str, prompt_chars: int, answer_chars: int, secs: float, turn=None) -> None:
        """A question-only hand-off (fallback.py): one short question went out, not the chat. Counts only."""
        try:
            pt = int(getattr(turn, "prompt_tokens", 0) or 0) or est_tokens(prompt_chars)
            est = not getattr(turn, "prompt_tokens", 0)
            self.fallbacks += 1
            append(self.home, {"t": "call", "ts": _now_iso(), "run": self.run, "job": self.job, "model": model,
                               "cloud": True, "fb": True, "question": True, "caller": self.caller,
                               "project": self.project, **_pid_key(self.pid), "pt": pt, "ct": est_tokens(answer_chars), "cached": 0,
                               "est": True if est else False, "secs": round(secs, 2)})
        except Exception:
            pass

    def private_call(self, model: str, prompt_chars: int, answer_chars: int, secs: float, turn=None) -> None:
        """A private-mode hand-off (fallback.py): the one scrubbed question that went out. Counts and names only,
        marked `private: true` so the Activity page can show it."""
        try:
            pt = int(getattr(turn, "prompt_tokens", 0) or 0) or est_tokens(prompt_chars)
            est = not getattr(turn, "prompt_tokens", 0)
            self.fallbacks += 1
            append(self.home, {"t": "call", "ts": _now_iso(), "run": self.run, "job": self.job, "model": model,
                               "cloud": True, "fb": True, "private": True, "caller": self.caller,
                               "project": self.project, **_pid_key(self.pid), "pt": pt, "ct": est_tokens(answer_chars), "cached": 0,
                               "est": True if est else False, "secs": round(secs, 2)})
        except Exception:
            pass

    def event(self, kind: str, data: dict) -> None:
        try:
            if kind == "tool":
                self._mark = time.monotonic()
            if kind == "retry":
                self.retries += 1
                now = time.monotonic()   # the time since the last finished step was the failed call (and its wait): named, not lost
                self._retry_secs += max(0.0, now - self._mark)
                self._mark = now
            elif kind == "ladder" and data.get("status") == "fired":
                r = str(data.get("rung", ""))[:30]
                self.rungs[r] = self.rungs.get(r, 0) + 1
            elif kind == "fallback":
                self.fallbacks += 1
            elif kind in ("delta", "thinking"):
                from . import diaglive  # build 69 (item 75): the first word of a reply ends "waiting on the engine"
                diaglive.note_token()
            elif kind == "run_timing" and isinstance(data, dict):
                self._timing = {k: v for k, v in data.items() if k != "line"}  # build 69 (7c): kept for the run row in finish()
        except Exception:
            pass

    def finish(self, status: str, steps: int, error: str = "") -> None:
        try:
            row = {"t": "run", "ts": _now_iso(), "run": self.run, "job": self.job, "caller": self.caller,
                   "project": self.project, **_pid_key(self.pid), "model": self.model, "status": str(status)[:30], "steps": int(steps),
                   "secs": round(datetime.now().timestamp() - self._t0, 1), "retries": self.retries,
                   "rungs": dict(self.rungs), "fbs": self.fallbacks}
            if self.chat:
                row["chat"] = str(self.chat)[:60]
            wait = None
            if self._timing:  # build 69 (7c): where the time went, in four plain parts (kept as numbers; the sentence is made on read)
                from . import speed
                from . import diaglive
                wait = speed.wait_breakdown(self._timing, run_secs=row["secs"],
                                            extra={"retrying": self._retry_secs, "waking": diaglive.waking_secs(self._t0m)})
                row["wait"] = wait
            if error:  # why a run ended badly (the server's own words, cut short), so a log tells more than "provider_error"
                from . import redact  # round 2: the status, the error type and 80 scrubbed characters, not the provider's whole text
                row["error"] = redact.error_brief(error)
            append(self.home, row)
            from . import diaglog, speed
            diaglog.run_summary(run=self.run, status=str(status), steps=int(steps), secs=row["secs"], error=row.get("error", ""),
                                wait_line=speed.plain_wait(wait) if wait else "")
        except Exception:
            pass


def _pid_key(pid: object) -> dict:
    """Build 82: {"pid": id} for a ledger record, or nothing when the id is not known (older readers ignore the key)."""
    p = str(pid or "")[:40]
    return {"pid": p} if p else {}


def lookup_project_id(home: Path, workspace: object) -> str:
    """Build 82: the id of the project whose folder is `workspace` in this config home's project list, or "" (a folder that
    is not a project, an unreadable list). Read only: it never adds a project."""
    try:
        from .ui.projects import ProjectStore
        found = ProjectStore(home).find_path(workspace)
        return str(found["id"]) if found else ""
    except Exception:
        return ""


def record_call(home: Path, *, purpose: str, model: str, cloud: bool, project: str, run: str = "", job: str = "", caller: str = "",
                turn=None, prompt_chars: int = 0, answer_chars: int = 0, secs: float = 0.0, project_id: str = "") -> bool:
    """A side call made outside a run's Recorder (build 81): a compaction summary, a skill draft, a Wisdom review, a job
    plan. Counts and names only. The context (project, run, job, caller) is captured when the work is queued, because an
    idle-time draft or review runs after the run's own record is written. Token counts come from the turn when the server
    reported them, else from the lengths (marked estimated). Never raises; False when nothing was written."""
    try:
        t = getattr(turn, "timings", None) or {}
        pt = int(getattr(turn, "prompt_tokens", 0) or 0)
        ct = int(t.get("completion_tokens") or 0) if isinstance(t, dict) else 0
        est = False
        if not pt:
            pt, est = est_tokens(prompt_chars), True
        if not ct:
            ct, est = est_tokens(answer_chars or len(str(getattr(turn, "text", "") or ""))), True
        cached = int(t.get("cached_tokens") or 0) if isinstance(t, dict) else 0
        rec = {"t": "call", "ts": _now_iso(), "run": str(run or "")[:40], "job": str(job or run or "")[:80],
               "model": str(getattr(turn, "model", "") or model or "")[:120], "cloud": bool(cloud), "fb": False,
               "caller": str(caller or "")[:80], "project": str(project or "")[:200], **_pid_key(project_id), "pt": pt, "ct": ct,
               "cached": min(cached, pt), "est": est, "secs": round(float(secs or 0), 2), "purpose": str(purpose)[:30]}
        return append(home, rec)
    except Exception:
        return False


def record_manager(home: Path, *, job: str, caller: str, project: str, model: str, goal_chars: int, packet_chars: int,
                   project_id: str = "") -> None:
    """Worker mode: what the manager (the frontier agent that delegated) spent: the goal it wrote and the packet
    it read. Estimated from lengths, because the manager's own token counts are not visible from here."""
    append(home, {"t": "manager", "ts": _now_iso(), "job": job, "run": job, "caller": caller, "project": project,
                  **_pid_key(project_id), "model": model, "mout": est_tokens(goal_chars), "min": est_tokens(packet_chars), "est": True})


# ---- the numbers ----------------------------------------------------------------------------------------------------
@dataclass
class Window:
    period: str
    start: datetime
    end: datetime
    label: str


def window_for(period: str, now: datetime) -> Window:
    """Local day, ISO week (Monday first) or calendar month containing `now`."""
    if period not in PERIODS:
        period = "week"
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "day":
        return Window(period, day, day + timedelta(days=1), "Today")
    if period == "week":
        start = day - timedelta(days=day.weekday())
        return Window(period, start, start + timedelta(days=7), "This week")
    start = day.replace(day=1)
    end = (start.replace(year=start.year + 1, month=1) if start.month == 12 else start.replace(month=start.month + 1))
    return Window(period, start, end, "This month")


def _local(ts: str, tz: tzinfo) -> datetime | None:
    try:
        d = datetime.fromisoformat(ts)
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(tz)


def _blank() -> dict:
    return {"runs": 0, "ok": 0, "bad": 0, "secs": 0.0, "retries": 0, "rungs": {}, "local_calls": 0, "cloud_calls": 0,
            "local_in": 0, "local_cached": 0, "local_out": 0, "cloud_tokens": 0, "esc_tokens": 0, "mgr_tokens": 0,
            "gross": 0.0, "cloud_usd": 0.0, "esc_usd": 0.0, "mgr_usd": 0.0, "local_secs": 0.0, "estimated": False,
            "pn": 0, "pms": 0.0, "cn": 0, "dms": 0.0, "by_provider": {}}


def _add_call(acc: dict, c: dict, prices: dict, cmp_row: dict) -> None:
    pt, ct, cached = int(c.get("pt") or 0), int(c.get("ct") or 0), int(c.get("cached") or 0)
    n = int(c.get("calls") or 1)
    if c.get("est"):
        acc["estimated"] = True
    if c.get("cloud"):
        row = price_row(prices, str(c.get("model", "")))
        usd = dollars(row, max(0, pt - cached), cached, ct)
        acc["cloud_calls"] += n
        acc["cloud_tokens"] += pt + ct
        acc["cloud_usd"] += usd
        p = acc["by_provider"].setdefault(provider_label(prices, str(c.get("model", ""))), {"calls": 0, "tokens": 0, "usd": 0.0})
        p["calls"] += n
        p["tokens"] += pt + ct
        p["usd"] += usd
        if c.get("fb"):
            acc["esc_tokens"] += pt + ct
            acc["esc_usd"] += usd
    else:
        acc["local_calls"] += n
        acc["local_in"] += max(0, pt - cached)
        acc["local_cached"] += cached
        acc["local_out"] += ct
        acc["gross"] += dollars(cmp_row, max(0, pt - cached), cached, ct)
        acc["local_secs"] += float(c.get("secs") or 0)
        if c.get("pn") and c.get("pms"):
            acc["pn"] += c["pn"]
            acc["pms"] += c["pms"]
        if c.get("cn") and c.get("dms"):
            acc["cn"] += c["cn"]
            acc["dms"] += _decode_ms(c)


def _decode_ms(c: dict) -> float:
    """Build 85 (item 238): the milliseconds one call spent writing. The server's `dms` can leave out the thinking (1 s for 2,200
    tokens); a record with our own measured seconds (`dsecs`) uses the larger of the two, and an older record that has none is checked
    against the call's seconds less the prompt read: a server rate over 1.5 times that rate and over the highest believable rate is
    replaced by it."""
    dms = float(c["dms"])
    if c.get("dsecs"):
        return max(dms, float(c["dsecs"]) * 1000.0)
    wall = float(c.get("secs") or 0) * 1000.0 - float(c.get("pms") or 0)
    big = wall >= tokrate.MIN_MEASURE_SECS * 1000.0 and float(c["cn"]) >= tokrate.MIN_MEASURE_TOKENS
    if big and dms * tokrate.MAX_SERVER_OVER_WALL < wall and float(c["cn"]) / (dms / 1000.0) > tokrate.MAX_DECODE_TOK_S:
        return wall
    return dms


def _add_run(acc: dict, r: dict) -> None:
    status = r.get("status")
    if status == "canceled":
        return  # a run the user stopped is neither a success nor a failure
    acc["runs"] += 1
    acc["ok" if status == "done" else "bad"] += 1
    acc["secs"] += float(r.get("secs") or 0)
    acc["retries"] += int(r.get("retries") or 0)
    for k, v in (r.get("rungs") or {}).items():
        acc["rungs"][k] = acc["rungs"].get(k, 0) + int(v)


def _add_manager(acc: dict, m: dict, cmp_row: dict) -> None:
    tin, tout = int(m.get("min") or 0), int(m.get("mout") or 0)
    acc["mgr_tokens"] += tin + tout
    acc["mgr_usd"] += dollars(cmp_row, tin, 0, tout)
    acc["estimated"] = True


def _finish(acc: dict, prices: dict) -> dict:
    kwh = acc["local_secs"] / 3600 * prices["watts"] / 1000
    elec = kwh * prices["kwh_price"]
    local_tokens = acc["local_in"] + acc["local_cached"] + acc["local_out"]
    runs = acc["runs"]
    saved_tokens = max(0, local_tokens - acc["mgr_tokens"] - acc["esc_tokens"])
    net = acc["gross"] - acc["esc_usd"] - acc["mgr_usd"] - elec
    return {
        "runs": runs, "success_rate": round(acc["ok"] / runs, 3) if runs else None,
        "avg_secs": round(acc["secs"] / runs, 1) if runs else None, "retries": acc["retries"], "rungs": dict(acc["rungs"]),
        "local_tokens": local_tokens, "local_in": acc["local_in"] + acc["local_cached"], "local_out": acc["local_out"],
        "local_calls": acc["local_calls"], "cloud_tokens": acc["cloud_tokens"], "cloud_calls": acc["cloud_calls"],
        "by_provider": {k: {"calls": v["calls"], "tokens": v["tokens"], "usd": round(v["usd"], 4)} for k, v in acc["by_provider"].items()},
        "manager_tokens": acc["mgr_tokens"], "escalation_tokens": acc["esc_tokens"], "escalation_usd": round(acc["esc_usd"], 4),
        "manager_usd": round(acc["mgr_usd"], 4), "cloud_usd": round(acc["cloud_usd"], 4),
        "saved_tokens": saved_tokens, "gross_saved_usd": round(acc["gross"], 4), "electricity_usd": round(elec, 4),
        "net_usd": round(net, 4), "estimated": acc["estimated"],
        "prefill_tok_s": round(acc["pn"] / (acc["pms"] / 1000), 1) if acc["pms"] else None,
        "decode_tok_s": round(acc["cn"] / (acc["dms"] / 1000), 1) if acc["dms"] else None,
    }


def _key(rec: dict, slice_: str) -> str:
    v = rec.get(slice_ if slice_ != "job" else "job") or ""
    return str(v) or "(none)"


def summarize(records: list[dict], prices: dict, *, period: str = "week", slice_: str = "model",
              now: datetime | None = None, tz: tzinfo | None = None) -> dict:
    """The totals, the table (rows per `slice_`), a per-day series for the chart and the one-line headline."""
    tz = tz or datetime.now().astimezone().tzinfo
    now = (now or datetime.now(tz)).astimezone(tz)
    win = window_for(period, now)
    if slice_ not in SLICES:
        slice_ = "model"
    cmp_row = next(r for r in prices["models"] if r["id"] == prices["compare_to"])
    total, groups, days = _blank(), {}, {}
    for r in records:
        d = _local(r.get("ts", ""), tz)
        if d is None or not win.start <= d < win.end:
            continue
        g = groups.setdefault(_key(r, slice_), _blank())
        day = days.setdefault(d.strftime("%Y-%m-%d"), _blank())
        for acc in (total, g, day):
            kind = r["t"]
            if kind == "call":
                _add_call(acc, r, prices, cmp_row)
            elif kind == "run":
                _add_run(acc, r)
            else:
                _add_manager(acc, r, cmp_row)
    totals = _finish(total, prices)
    rows = [dict(name=k, **_finish(v, prices)) for k, v in groups.items()]
    rows.sort(key=lambda x: (-x["local_tokens"] - x["cloud_tokens"], x["name"]))
    series, cur = [], win.start
    while cur < win.end and cur <= now + timedelta(days=1):
        k = cur.strftime("%Y-%m-%d")
        s = _finish(days.get(k, _blank()), prices)
        series.append({"date": k, "local_tokens": s["local_tokens"], "cloud_tokens": s["cloud_tokens"], "net_usd": s["net_usd"]})
        cur += timedelta(days=1)
    return {"period": win.period, "label": win.label, "slice": slice_, "from": win.start.strftime("%Y-%m-%d"),
            "to": (win.end - timedelta(days=1)).strftime("%Y-%m-%d"), "totals": totals, "rows": rows, "series": series,
            "headline": headline(win.label, totals), "prices_updated": prices["updated"], "compare_to": cmp_row["label"],
            "notes": list(METHOD_NOTES)}


def fmt_tokens(n: float) -> str:
    n = float(n)
    if n >= 1e9:
        return f"{n / 1e9:.1f}B"
    if n >= 1e6:
        return f"{n / 1e6:.1f}M"
    if n >= 1e3:
        return f"{n / 1e3:.0f}k" if n >= 1e4 else f"{n / 1e3:.1f}k"
    return str(int(n))


def fmt_usd(x: float) -> str:
    return f"${x:,.0f}" if abs(x) >= 100 else f"${x:,.2f}"


def headline(label: str, t: dict) -> str:
    if not t["local_tokens"] and not t["cloud_tokens"]:
        return f"{label}: nothing recorded yet."
    text = f"{label}: {fmt_tokens(t['local_tokens'])} tokens done locally"
    if t["net_usd"] > 0:
        text += f", about {fmt_usd(t['net_usd'])} saved (estimate)"
    return text + "."


CSV_COLUMNS = (
    ("name", "Name"), ("runs", "Runs"), ("success_rate", "Success rate"), ("avg_secs", "Average seconds"),
    ("retries", "Retries"), ("local_tokens", "Local tokens"), ("cloud_tokens", "Cloud tokens"),
    ("cloud_calls", "Cloud calls"), ("saved_tokens", "Estimated tokens saved"), ("gross_saved_usd", "Estimated gross saved USD"),
    ("escalation_usd", "Escalation spend USD"), ("manager_usd", "Manager spend USD"), ("electricity_usd", "Electricity USD"),
    ("net_usd", "Estimated net savings USD"),
)


def table_rows(view: dict) -> list[list]:
    """The table as plain rows, header first. The screen and the CSV both read this, so they cannot differ."""
    out: list[list] = [[h for _k, h in CSV_COLUMNS]]
    for r in view["rows"] + [dict(view["totals"], name="Total")]:
        out.append([("" if r.get(k) is None else r[k]) for k, _h in CSV_COLUMNS])
    return out


def to_csv(view: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    for row in table_rows(view):
        w.writerow([_safe_cell(c) for c in row])
    return buf.getvalue()


def _safe_cell(v: object) -> object:
    """A text cell that a spreadsheet could read as a formula gets a leading quote."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def build_view(home: Path, *, period: str = "week", slice_: str = "model", now: datetime | None = None,
               tz: tzinfo | None = None, audit_path: Path | None = None) -> dict:
    recs = read_records(home)
    if audit_path is not None:
        recs += eyes_records(audit_path)
    view = summarize(recs, load_prices(home), period=period, slice_=slice_, now=now, tz=tz)
    view["recent_runs"] = recent_runs(recs)
    return view


RECENT_RUNS = 6


def recent_runs(records: list[dict], limit: int = RECENT_RUNS) -> list[dict]:
    """The newest runs with where their time went, in plain words (build 69, item 7c). A run recorded before this build has no
    breakdown and shows only its total."""
    from . import speed
    runs = [r for r in records if r.get("t") == "run"]
    runs.sort(key=lambda r: r.get("ts", ""), reverse=True)
    out = []
    for r in runs[:limit]:
        w = r.get("wait") if isinstance(r.get("wait"), dict) else None
        text = speed.plain_wait(w) if w else ""
        if not text:
            text = f"{round(float(r.get('secs') or 0))} s in all."
        row = {"ts": r.get("ts", ""), "project": str(r.get("project") or ""), "model": str(r.get("model") or ""),
               "status": str(r.get("status") or ""), "steps": int(r.get("steps") or 0), "text": text}
        chat = str(r.get("chat") or "")
        if chat:  # the whole task: every run of this chat (a budget run and its continuation)
            same = [x for x in runs if x.get("chat") == chat]
            if len(same) > 1:
                row["chat"] = chat
                row["task_runs"] = len(same)
                row["task_secs"] = round(sum(float(x.get("secs") or 0) for x in same))
                row["task_steps"] = sum(int(x.get("steps") or 0) for x in same)
        out.append(row)
    return out


def text_report(view: dict, detail: bool = False) -> list[str]:
    """Plain lines for the terminal view (`/usage`): the headline, then the numbers on request."""
    t = view["totals"]
    lines = [view["headline"]]
    if not detail:
        lines.append("Type /usage details for the numbers, /usage day|week|month to change the period.")
        return lines
    lines += [
        f"Period: {view['label']} ({view['from']} to {view['to']}). All figures are estimates, not a bill.",
        f"Local: {fmt_tokens(t['local_tokens'])} tokens in {t['local_calls']} calls"
        + (f"; prefill {t['prefill_tok_s']} tok/s" if t["prefill_tok_s"] else "")
        + (f", decode {t['decode_tok_s']} tok/s" if t["decode_tok_s"] else ""),
        f"Cloud: {fmt_tokens(t['cloud_tokens'])} tokens in {t['cloud_calls']} calls, about {fmt_usd(t['cloud_usd'])}"
        + "".join(f"; {k} {v['calls']} calls" for k, v in sorted(t["by_provider"].items())),
        f"Saved: about {fmt_tokens(t['saved_tokens'])} frontier tokens; {fmt_usd(t['gross_saved_usd'])} gross, less "
        f"{fmt_usd(t['escalation_usd'])} escalation, {fmt_usd(t['manager_usd'])} manager, {fmt_usd(t['electricity_usd'])} electricity "
        f"= {fmt_usd(t['net_usd'])} net (compared with {view['compare_to']}, prices dated {view['prices_updated']}).",
        "Jobs: " + (f"{t['runs']} runs, {round(t['success_rate'] * 100)}% finished, {t['avg_secs']} s on average, {t['retries']} retries"
                    if t["runs"] else "none yet")
        + ("; stuck-ladder rungs: " + ", ".join(f"{k} x{v}" for k, v in sorted(t["rungs"].items())) if t["rungs"] else ""),
    ]
    if t["estimated"]:
        lines.append("Some counts are estimated from text length because the server did not report them.")
    for r in view["rows"][:8]:
        lines.append(f"  {r['name']}: {fmt_tokens(r['local_tokens'])} local, {fmt_tokens(r['cloud_tokens'])} cloud, "
                     f"{fmt_usd(r['net_usd'])} net")
    return lines


# ---- per-project numbers (build 81) ---------------------------------------------------------------------------------
# The ledger only grows and the MCP server (another process) appends to it, so the per-project numbers are kept in a
# small cache that is brought up to date by reading only the bytes added since last time. The cache holds counts and
# names, bucketed by LOCAL date, never text. Build 82: new records carry the project's stable id ("pid") next to its name
# and are totaled by id, so a rename keeps the total and two projects with one name stay apart. A record from before
# (no "pid") is counted for the project whose CURRENT name matches; after a rename those stay with the old name. Eyes is left out: its audit entries carry no project name.
NOT_RECORDED_BEFORE = "1.18.0"
USED_FOR = {
    "main": ("Main work steps", "The model's own steps on your tasks"),
    "fallback": ("Fallback help", "Another model stepped in or answered a question when the main one was stuck or down"),
    "review": ("Review pass", "A second look at the changes before finishing"),
    "finish_check": ("Finish check", "Checking that the answer covers what you asked"),
    "goldfish": ("Fresh-eyes check", "A look at the files with no chat history"),
    "summary": ("Summaries", "Shortening older steps to make room in the model's memory"),
    "skill_draft": ("Skill drafting", "Writing a reusable skill from a finished task"),
    "wisdom": ("Wisdom reviews", "Deciding which lessons to keep"),
    "planner": ("Job planning", "Splitting a job into steps"),
    "manager": ("Manager packets", "What the manager (Claude Code or Codex) spent handing jobs to the local model (estimated)"),
    "other": ("Other", "Calls this version cannot name"),
}
_NAMED_PURPOSES = frozenset(("main", "review", "goldfish", "finish_check", "summary", "skill_draft", "wisdom", "planner"))
_BLOCK = 8 * 1024 * 1024
_FP = 64  # bytes kept from the start and from just before the read position, to notice a replaced file
_MAX_STATES = 12
_pcache_lock = threading.RLock()
_pcache: dict = {}
STATS = {"bytes_read": 0, "lines": 0, "rebuilds": 0}  # read by the tests: proof that a warm call reads only new bytes


def _n(v: object) -> int:
    try:
        x = int(v)  # type: ignore[call-overload]
    except (TypeError, ValueError, OverflowError):
        return 0
    return x if x > 0 else 0


class _Day:
    __slots__ = ("used", "models", "est", "runs", "byrun")

    def __init__(self) -> None:
        self.used: dict = {}     # key -> [tokens, calls]
        self.models: dict = {}   # (model, kind) -> [read, cached, written, calls]; kind local, cloud or manager
        self.est = False
        self.runs = 0
        self.byrun: dict = {}    # run id -> [tokens, last epoch, run records]


class _PState:
    def __init__(self, tz) -> None:
        self.tz = tz
        self.reset()

    def reset(self) -> None:
        self.projects: dict[str, dict[str, _Day]] = {}   # records with no project id, by name (build 81 and older)
        self.by_id: dict[str, dict[str, _Day]] = {}      # records with a project id (build 82), by id
        self.run_chat: dict[str, str] = {}
        self.ident = None
        self.size = 0
        self.mtime = 0
        self.offset = 0
        self.head = b""
        self.tail = b""
        self.valid = False


def _classify(r: dict) -> str:
    if r.get("fb"):
        return "fallback"
    p = r.get("purpose")
    if not p:
        return "main"
    return p if isinstance(p, str) and p in _NAMED_PURPOSES else "other"


def _ingest(st: _PState, r: object) -> None:
    if not isinstance(r, dict):
        return
    t, ts = r.get("t"), r.get("ts")
    if t not in ("call", "run", "manager") or not isinstance(ts, str):
        return
    try:
        d = datetime.fromisoformat(ts)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        epoch = d.timestamp()
        date = d.astimezone(st.tz).date().isoformat()
    except (ValueError, OverflowError, OSError):
        return
    run = r.get("run")
    run = run[:60] if isinstance(run, str) else ""
    if t == "run" and run and isinstance(r.get("chat"), str) and r["chat"]:
        st.run_chat[run] = r["chat"][:60]
    name = r.get("project")
    if not isinstance(name, str) or not name:
        return
    pid = r.get("pid")
    days = st.by_id.setdefault(pid[:40], {}) if isinstance(pid, str) and pid else st.projects.setdefault(name, {})
    day = days.get(date)
    if day is None:
        day = days[date] = _Day()
    entry = day.byrun.setdefault(run, [0, 0.0, 0]) if run else None
    if entry is not None and epoch > entry[1]:
        entry[1] = epoch
    if t == "run":
        day.runs += 1
        if entry is not None:
            entry[2] += 1
        return
    model = str(r.get("model") or "(unknown)")[:120]
    if t == "manager":
        read, cached, written, key, kind, n = _n(r.get("min")), 0, _n(r.get("mout")), "manager", "manager", 1
        day.est = True
    else:
        pt, ct = _n(r.get("pt")), _n(r.get("ct"))
        read, cached, written = pt, min(_n(r.get("cached")), pt), ct
        key, kind, n = _classify(r), ("cloud" if r.get("cloud") else "local"), (_n(r.get("calls")) or 1)
        if r.get("est"):
            day.est = True
    tokens = read + written
    u = day.used.setdefault(key, [0, 0])
    u[0] += tokens
    u[1] += n
    m = day.models.setdefault((model, kind), [0, 0, 0, 0])
    m[0] += read
    m[1] += cached
    m[2] += written
    m[3] += n
    if entry is not None:
        entry[0] += tokens


def _consume(st: _PState, chunk: bytes) -> None:
    for line in chunk.split(b"\n"):
        if not line.strip():
            continue
        STATS["lines"] += 1
        try:
            r = json.loads(line)
        except (ValueError, RecursionError):
            continue  # a damaged line (or bytes that are not text) is skipped
        _ingest(st, r)


def _sync(st: _PState, path: Path) -> None:
    """Bring the cache up to date: nothing when the file is unchanged, only the new complete lines when it grew, a full
    rebuild when it shrank or was replaced. A partial last line is left until its newline arrives."""
    try:
        s = os.stat(path)
    except OSError:
        if st.valid:
            st.reset()
        return
    ident = (s.st_ino, s.st_dev)
    if st.valid and ident == st.ident and s.st_size == st.size and s.st_mtime_ns == st.mtime:
        return
    rebuild = (not st.valid) or ident != st.ident or s.st_size < st.size
    try:
        with open(path, "rb") as fh:
            if not rebuild and st.offset > 0:
                fh.seek(0)
                ok = fh.read(len(st.head)) == st.head
                if ok:
                    fh.seek(st.offset - len(st.tail))
                    ok = fh.read(len(st.tail)) == st.tail
                rebuild = not ok
            if rebuild:
                st.reset()
                STATS["rebuilds"] += 1
            pos = st.offset
            while True:
                fh.seek(pos)
                block = fh.read(_BLOCK)
                STATS["bytes_read"] += len(block)
                i = block.rfind(b"\n")
                if i < 0:
                    break
                chunk = block[:i + 1]
                _consume(st, chunk)
                if len(st.head) < _FP:
                    st.head = (st.head + chunk)[:_FP]
                st.tail = (st.tail + chunk)[-_FP:]
                pos += i + 1
                if len(block) < _BLOCK:
                    break
            st.offset = pos
    except OSError:
        st.reset()
        return
    st.ident, st.size, st.mtime, st.valid = ident, s.st_size, s.st_mtime_ns, True


def _tz_key(tz) -> str:
    return "local" if tz is None else (getattr(tz, "key", None) or repr(tz))


def _state(home: Path, tz) -> _PState:
    """The up-to-date cache for this ledger and time zone. The caller holds `_pcache_lock`."""
    path = ledger_path(home)
    k = (str(path), _tz_key(tz))
    st = _pcache.pop(k, None)
    if st is None:
        st = _PState(tz)
    _pcache[k] = st  # most recently used last
    while len(_pcache) > _MAX_STATES:
        _pcache.pop(next(iter(_pcache)))
    _sync(st, path)
    return st


def reset_project_cache() -> None:
    with _pcache_lock:
        _pcache.clear()


def _sum_days(days: dict) -> int:
    return sum(t for day in days.values() for t, _c in day.used.values())


def _merge_days(a: dict, b: dict) -> dict:
    """Two per-date maps as one (new objects; the cache is not changed). Used to add a project's id-keyed records to the
    older name-only records that still match its current name."""
    if not a or not b:
        return a or b
    out: dict = {}
    for src in (a, b):
        for date, day in src.items():
            o = out.get(date)
            if o is None:
                o = out[date] = _Day()
            o.est = o.est or day.est
            o.runs += day.runs
            for k, v in day.used.items():
                u = o.used.setdefault(k, [0, 0])
                u[0] += v[0]
                u[1] += v[1]
            for k, v in day.models.items():
                m = o.models.setdefault(k, [0, 0, 0, 0])
                for i in range(4):
                    m[i] += v[i]
            for rid, v in day.byrun.items():
                e = o.byrun.setdefault(rid, [0, 0.0, 0])
                e[0] += v[0]
                e[1] = max(e[1], v[1])
                e[2] += v[2]
    return out


def project_totals(home: Path, now: datetime | None = None, tz: tzinfo | None = None) -> dict:
    """All-time tokens (read + written, the manager's estimate included) for every project NAME found on records that
    have no project id (build 81 and older). See `project_totals_by_id` for the id-based numbers."""
    with _pcache_lock:
        st = _state(home, tz)
        return {name: _sum_days(days) for name, days in st.projects.items()}


def project_totals_by_id(home: Path, projects: list, tz: tzinfo | None = None) -> dict:
    """Build 82: all-time tokens per project id for the given projects ([{id, name}]). A project counts the records that
    carry its id, plus older name-only records whose name equals its current name."""
    with _pcache_lock:
        st = _state(home, tz)
        out: dict = {}
        for p in projects or []:
            pid, name = str(p.get("id") or ""), str(p.get("name") or "")
            if not pid:
                continue
            n = _sum_days(st.by_id.get(pid, {})) + (_sum_days(st.projects.get(name, {})) if name else 0)
            if n:
                out[pid] = n  # a project with nothing recorded is left out, as before
        return out


def _range(days: dict, st: _PState, keep, label: str, prices: dict, cmp_row: dict, chat_title) -> dict:
    used: dict = {}
    models: dict = {}
    runs_n, est = 0, False
    by_run: dict = {}
    for date, day in days.items():
        if not keep(date):
            continue
        runs_n += day.runs
        est = est or day.est
        for k, (tok, n) in day.used.items():
            u = used.setdefault(k, [0, 0])
            u[0] += tok
            u[1] += n
        for k, v in day.models.items():
            m = models.setdefault(k, [0, 0, 0, 0])
            for i in range(4):
                m[i] += v[i]
        for rid, v in day.byrun.items():
            e = by_run.setdefault(rid, [0, 0.0, 0])
            e[0] += v[0]
            e[1] = max(e[1], v[1])
            e[2] += v[2]
    read = sum(m[0] for m in models.values())
    cached = sum(m[1] for m in models.values())
    written = sum(m[2] for m in models.values())
    calls = sum(m[3] for m in models.values())
    total = read + written
    used_for = [{"key": k, "label": USED_FOR[k][0], "tip": USED_FOR[k][1], "tokens": v[0], "calls": v[1],
                 "pct": round(v[0] * 100 / total, 1) if total else 0.0} for k, v in used.items() if v[0] or v[1]]
    used_for.sort(key=lambda x: (-x["tokens"], x["label"]))
    rows, usd_total = [], 0.0
    for (model, kind), (rd, ca, wr, n) in models.items():
        if kind == "local":
            usd, prov = None, "Local"
        elif kind == "manager":
            usd, prov = dollars(cmp_row, rd, 0, wr), "Manager"
        else:
            usd, prov = dollars(price_row(prices, model), max(0, rd - ca), ca, wr), provider_label(prices, model)
        if usd is not None:
            usd_total += usd
        rows.append({"model": model, "local": kind == "local", "provider": prov, "tokens": rd + wr, "read": rd, "cached": ca,
                     "written": wr, "calls": n, "usd": None if usd is None else round(usd, 4)})
    rows.sort(key=lambda x: (-x["tokens"], x["model"]))
    groups: dict = {}
    for rid, (tok, last, rn) in by_run.items():
        chat = st.run_chat.get(rid, "")
        gid, kind = (chat, "chat") if chat else (rid, "run")
        g = groups.setdefault((kind, gid), [0, 0, 0.0])
        g[0] += tok
        g[1] += rn
        g[2] = max(g[2], last)
    top = []
    for (kind, gid), (tok, rn, last) in groups.items():
        if tok <= 0:
            continue
        top.append({"id": gid, "kind": kind, "title": "", "tokens": tok, "runs": rn,
                    "last": datetime.fromtimestamp(last, timezone.utc).isoformat(timespec="seconds")})
    top.sort(key=lambda x: (-x["tokens"], x["id"]))
    del top[5:]
    for row in top:  # review fix: titles only for the five shown (each is a chat file read)
        if row["kind"] == "chat":
            found = chat_title(row["id"]) if chat_title else ""
            row["title"] = "Deleted chat" if found is None else str(found)
    return {"label": label, "read": read, "cached": cached, "written": written, "tokens": total, "calls": calls, "runs": runs_n,
            "estimated": est, "used_for": used_for, "by_model": rows, "usd_total": round(usd_total, 4), "top": top[:5]}


def project_summary(home: Path, name: str, now: datetime | None = None, tz: tzinfo | None = None, chat_title=None,
                    project_id: str = "") -> dict:
    """Today, the last 7 local days (rolling, today included) and all time for one project (by id when given, plus older records
    that carry only its current name; build 82): tokens read, cached and
    written, what they were used for, per model, an estimated dollar figure, and the top chats. `chat_title(chat_id)`
    gives a chat's title, or None when the chat is gone (shown as "Deleted chat"); titles are never stored."""
    now_l = (now or datetime.now(timezone.utc)).astimezone(tz)
    today = now_l.date()
    week_from, today_s = (today - timedelta(days=6)).isoformat(), today.isoformat()
    prices = load_prices(home)
    cmp_row = next((r for r in prices["models"] if r["id"] == prices["compare_to"]), prices["models"][0])
    with _pcache_lock:
        st = _state(home, tz)
        legacy = st.projects.get(name, {}) if name else {}
        days = _merge_days(st.by_id.get(project_id, {}), legacy) if project_id else legacy
        ranges = {
            "today": _range(days, st, lambda d: d == today_s, "Today", prices, cmp_row, chat_title),
            "week": _range(days, st, lambda d: week_from <= d <= today_s, "Last 7 days", prices, cmp_row, chat_title),
            "all": _range(days, st, lambda d: True, "All time", prices, cmp_row, chat_title),
        }
    return {"project": {"id": project_id, "name": name}, "tokens": ranges["all"]["tokens"], "ranges": ranges,
            "not_recorded_before": NOT_RECORDED_BEFORE, "prices_updated": prices["updated"],
            "updated": now_l.astimezone(timezone.utc).isoformat(timespec="seconds")}


__all__ = ["DEFAULT_PRICES", "LEDGER_NAME", "PRICES_NAME", "PriceError", "Recorder", "build_view", "load_prices", "read_records",
           "record_manager", "save_prices", "summarize", "table_rows", "text_report", "to_csv", "project_totals", "project_totals_by_id", "lookup_project_id",
           "project_summary", "USED_FOR", "NOT_RECORDED_BEFORE"]
