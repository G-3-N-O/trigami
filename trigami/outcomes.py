"""Opt-in, local dashboard run review. Never a policy, training or prompt input."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from contextvars import ContextVar
from functools import wraps
from pathlib import Path

from . import __version__, brand

_ACTIVE = ContextVar("outcome", default=None)
ID = re.compile(r"[a-f0-9]{12}")
TOOLS = frozenset(("shell read_file write_file edit_file list_files search_files glob grep find_files "
                   "plan decide ask_user view_page browse remote_run remote_read_file remote_write_file remote_edit_file "
                   "remember forget look ask_for_help run_python move_file delete_file").split())
STATES = frozenset(("done canceled budget loop stall provider_error parse_failed context_overflow "
                    "tests_failed tests_weakened error no_work timeout interrupted").split())
CAUSES = ("unknown", "environment", "permission", "connectivity", "cancellation", "requirements", "model", "other")
FIXES = ("arguments", "implementation", "verification", "requirements", "environment")
PROOFS = ("manual", "recheck")
DAYS = (7, 30, 90)
MAX_RUNS = 500
MAX_CALLS = 1000


def _key(salt, name):
    # Even a registry label can be a path, personal name or pasted credential.
    if not isinstance(name, str) or not name or len(name) > 512:
        return ""
    return hmac.digest(salt, name.encode(), "sha256").hex()[:16]


def _file(home):
    return Path(home) / "outcomes.sqlite3"


@contextmanager
def _db(home):
    if not _file(home).exists():
        os.close(os.open(_file(home), os.O_CREAT | os.O_WRONLY, 0o600))
    with closing(sqlite3.connect(_file(home), timeout=0.1)) as db, db:
        db.execute("PRAGMA secure_delete=ON")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS control (enabled INTEGER, days INTEGER, salt BLOB, epoch TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, stamp INTEGER, data TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS examples (run TEXT REFERENCES runs(id) ON DELETE CASCADE, "
                   "issue TEXT, fix TEXT, proof TEXT, PRIMARY KEY(run, issue))")
        config = db.execute("SELECT * FROM control").fetchone()
        if not config:
            config = (0, 30, secrets.token_bytes(32), secrets.token_hex())
            db.execute("INSERT INTO control VALUES (?,?,?,?)", config)
        _trim(db, config[1])
        yield db, config


def _trim(db, days):
    db.execute("DELETE FROM runs WHERE stamp < ?", (int(time.time()) - days * 86400,))
    db.execute("DELETE FROM runs WHERE rowid IN (SELECT rowid FROM runs ORDER BY rowid DESC LIMIT -1 OFFSET ?)",
               (MAX_RUNS,))


def settings(home):
    if not _file(home).is_file():
        return {"enabled": False, "days": 30}
    with _db(home) as (_, (enabled, days, *_)):
        return {"enabled": bool(enabled), "days": days}


def review(home, entries=()):
    if not _file(home).is_file():
        return {"enabled": False, "days": 30, "runs": [], "labels": {}}
    with _db(home) as (db, (enabled, days, salt, _)):
        rows = [json.loads(data) for data, in db.execute("SELECT data FROM runs ORDER BY rowid DESC")]
        by_id = {r["run"]: r for r in rows}
        for rid, issue, fix, proof in db.execute("SELECT * FROM examples"):
            by_id[rid].setdefault("examples", {})[issue] = {"fix": fix, "proof": proof}
    # Resolve only still-configured names, in memory, for local display.
    names = {_key(salt, e.name): e.name for e in entries}
    labels = {c["profile"]: names[c["profile"]] for row in rows for c in row["calls"] if c["profile"] in names}
    return {"enabled": bool(enabled), "days": days, "runs": rows, "labels": labels}


def change(home, b):
    op = b.get("op")
    with _db(home) as (db, (enabled, days, _, epoch)):
        if op == "toggle" and type(b.get("enabled")) is bool:
            if bool(enabled) != b["enabled"]:
                db.execute("UPDATE control SET enabled=?, epoch=?", (b["enabled"], secrets.token_hex()))
            return
        if op == "settings" and type(b.get("enabled")) is bool and type(b.get("days")) is int and b["days"] in DAYS:
            if bool(enabled) != b["enabled"]:
                epoch = secrets.token_hex()
            db.execute("UPDATE control SET enabled=?, days=?, epoch=?", (b["enabled"], b["days"], epoch))
            _trim(db, b["days"])
            return
        if op == "clear":
            db.execute("DELETE FROM runs")
            db.execute("UPDATE control SET salt=?, epoch=?", (secrets.token_bytes(32), secrets.token_hex()))
            return
        rid = b.get("run")
        if not isinstance(rid, str) or not ID.fullmatch(rid):
            raise ValueError()
        if op == "delete":
            db.execute("DELETE FROM runs WHERE id=?", (rid,))
            return
        found = db.execute("SELECT data FROM runs WHERE id=?", (rid,)).fetchone()
        if not found:
            raise ValueError()
        row = json.loads(found[0])
        if op == "verdict" and b.get("value") in ("unknown", "verified", "failed"):
            row["verdict"] = b["value"]
            if row["verdict"] != "verified":
                db.execute("DELETE FROM examples WHERE run=?", (rid,))
        elif op in ("flag", "example", "forget_example"):
            issue = b.get("issue")
            if not isinstance(issue, str) or issue not in row["flags"]:
                raise ValueError()
            f = row["flags"][issue]
            state = b.get("state")
            if op == "example":
                # No free text. A separate choice per reviewed mistake. Never auto-create from Wisdom.
                if (row["verdict"] != "verified" or f["state"] != "fixed" or b.get("reviewed") is not True
                        or b.get("fix") not in FIXES or b.get("proof") not in PROOFS
                        or (b["proof"] == "recheck" and not (row["green"] and row.get("rechecked")))):
                    raise ValueError()
                db.execute("INSERT OR REPLACE INTO examples VALUES (?,?,?,?)", (rid, issue, b["fix"], b["proof"]))
                return
            if op == "forget_example" or state != "fixed" or b.get("cause") != f["cause"]:
                db.execute("DELETE FROM examples WHERE run=? AND issue=?", (rid, issue))
            if op == "forget_example":
                return
            if state == "delete":
                del row["flags"][issue]
            elif state in ("open", "confirmed", "dismissed", "fixed") and b.get("cause") in CAUSES:
                f.update(state=state, cause=b["cause"])
            else:
                raise ValueError()
        else:
            raise ValueError()
        db.execute("UPDATE runs SET data=? WHERE id=?", (json.dumps(row), rid))


def feedback(home, rid, kind):
    """Wisdom content never enters the review. A vote is a signal, never a verdict."""
    try:
        if kind not in ("up", "down", "correction") or not _file(home).is_file():
            return
        with _db(home) as (db, (enabled, *_)):
            found = db.execute("SELECT data FROM runs WHERE id=?", (rid,)).fetchone()
            if not enabled or not found:
                return
            row = json.loads(found[0])
            if kind != "up":
                _flag(row, kind)
            if kind != "correction":
                row["thumb"] = kind
            db.execute("UPDATE runs SET data=? WHERE id=?", (json.dumps(row), rid))
    except Exception:
        pass


def _flag(row, issue, cause="unknown"):
    return row["flags"].setdefault(issue, {"state": "open", "cause": cause, "call": row["count"]})


def _count(n):
    return int(n) if type(n) in (float, int) and 0 <= n <= 10**12 and int(n) == n else None


def _cause(text):
    head = text[:512].lower()
    if re.search(r"access denied|permission denied|unauthorized|forbidden|access is denied", head):
        return "permission"
    if re.search(r"connection (?:refused|reset)|unreachable|timed? ?out|connecterror|connecttimeout", head):
        return "connectivity"
    if re.search(r"no module named|command not found|not recognized as|modulenotfounderror", head):
        return "environment"
    return "unknown"


class Record:
    def __init__(self, home, rid, chat, parent, salt, epoch):
        self.home, self.salt, self.epoch = home, salt, epoch
        self.started = time.monotonic()
        self.failed = {}
        self.pending_claim = False
        self.passed = set()
        self.broken = set()
        self.row = dict(run=rid, chat=chat if chat and ID.fullmatch(chat) else "",
                        parent=parent if parent and ID.fullmatch(parent) else "",
                        version=__version__, build=brand.BUILD, stamp=int(time.time()),
                        calls=[], count=0, tools={}, retries=0, recovered=0, flags={}, tests="none",
                        checks={}, cause="unknown", verdict="unknown", thumb="", partial=False)

    def call(self, entry, turn, error, elapsed):
        r = self.row
        r["count"] += 1
        if len(r["calls"]) >= MAX_CALLS:
            r["partial"] = True
            return
        timings = getattr(turn, "timings", None) or {}
        cause = _cause(str(error)) if error is not None else ""
        if cause and cause != "unknown":
            r["cause"] = cause
        r["calls"].append(dict(profile=_key(self.salt, entry.name),
                               configured=_key(self.salt, getattr(entry, "model", "")),
                               reported=self.reported if turn is not None else "",
                               answered=turn is not None, error=cause, ms=round(elapsed * 1000),
                               input=_count(getattr(turn, "prompt_tokens", None)),
                               output=self.output if self.output is not None else _count(timings.get("completion_tokens"))))

    def tool(self, name, args, status, text, failed):
        r = self.row
        outcome = status if status in ("invalid", "denied", "declined", "held") else "failed" if failed else "ok"
        counts = r["tools"].setdefault(name if name in TOOLS else "other", {})
        counts[outcome] = counts.get(outcome, 0) + 1
        if outcome == "invalid":
            _flag(r, "invalid")
        if not failed and not self.failed:
            return
        if outcome in ("denied", "declined", "held"):
            if outcome != "held":
                r["cause"] = "permission" if outcome == "denied" else "cancellation"
            return
        # Equality only within this run. No argument, digest or output goes on disk.
        key = hashlib.sha256(json.dumps([name, args], sort_keys=True, default=str).encode()).digest()
        if key in self.failed:
            r["retries"] += 1
            if failed:
                _flag(r, "repeat", self.failed[key])
            else:
                del self.failed[key]
                r["recovered"] += 1
        if failed:
            cause = _cause(text)
            if cause != "unknown":
                r["cause"] = cause
            self.failed[key] = cause

    def check(self, rec):
        from .gate import is_test_command, test_counts, summary_passes
        if not is_test_command(rec["command"]) and not rec.get("test_state"):
            return
        r = self.row
        summary = rec["summary"]
        bad, total = test_counts(summary)
        zero = total == 0 or re.search(r"(?im)^\s*(?:=+\s*)?(?:no tests ran|collected 0 items|0 tests\b)", rec["text"])
        if rec.get("test_state"):
            state = rec["test_state"]
        elif zero and not bad:
            state = "zero"
        elif bad or rec["failed"]:
            state = "failed"
        elif total and summary_passes(summary) and rec["code"] == 0:
            state = "passed"
        else:
            state = "unknown"
        r["tests"] = state
        r["checks"][state] = r["checks"].get(state, 0) + 1
        key = (rec["tool"] + rec.get("machine", ""), hashlib.sha256(rec["command"].encode()).digest())
        if state == "passed":
            self.passed.add(key)
            # Build 121: the same check under another spelling, or inside a wider run (editreview.py says which ones it settles)
            fixed = {key, *((rec["tool"], hashlib.sha256(c.encode()).digest()) for c in rec.get("settled", ()))} & self.broken
            if fixed:
                self.broken -= fixed
                r["rechecked"] = r.get("rechecked", 0) + 1
        elif state in ("failed", "zero"):
            self.broken.add(key)
            if key in self.passed:
                _flag(r, "regression", _cause(rec["text"]))

    def claim(self, final, forced=False):
        if not (self.broken or forced):
            return
        if re.search(r"(?im)(?:^|[.!]\s+)\s*(?:(?:all |the )?(?:\d+ )?tests? (?:have )?passed|"
                     r"all green|done|completed successfully)\s*(?:[.!,]|$)", final[:4000]):
            _flag(self.row, "claim")
            self.pending_claim = True

    def finish(self, status, final, gate, unreachable):
        r = self.row
        r["ms"] = round((time.monotonic() - self.started) * 1000)
        r["status"] = status if status in STATES else "unknown"
        if status in ("interrupted", "canceled"):
            r["cause"] = "cancellation"
        elif unreachable:
            r["cause"] = "connectivity"
        r["green"] = bool(not r["partial"] and gate and gate.tests_green() and r["tests"] == "passed" and not self.broken
                          and status == "done" and not getattr(gate, "end_suspect", ""))
        if status in ("done", "tests_failed", "tests_weakened"):
            self.claim(final, status == "tests_failed")
        if self.pending_claim and r["green"] and r.get("rechecked"):
            r["flags"]["claim"]["recovered"] = True
        with _db(self.home) as (db, (enabled, days, _, epoch)):
            if enabled and self.epoch == epoch:
                db.execute("INSERT INTO runs VALUES (?,?,?)", (r["run"], r["stamp"], json.dumps(r)))
                _trim(db, days)


def start(home, rid, chat="", parent=""):
    try:
        if _file(home).is_file() and ID.fullmatch(rid):
            with _db(home) as (_, (enabled, _, salt, epoch)):
                if enabled:
                    return _ACTIVE.set(Record(home, rid, chat, parent, salt, epoch))
    except Exception:
        pass
    return None


def finish(token, status, final="", agent=None, unreachable=False):
    if token is None:
        return
    try:
        rec = _ACTIVE.get()
        _ACTIVE.reset(token)
        rec.finish(status, final, getattr(agent, "gate", None), unreachable)
    except Exception:
        pass


def note(event, *args):
    rec = _ACTIVE.get()
    if rec is None:
        return
    try:
        if event == "reported":
            rec.reported = _key(rec.salt, args[0])
            if len(args) > 1:
                rec.output = _count(args[1])
        elif event == "invalid":
            _flag(rec.row, "invalid")
        elif event == "retry":
            rec.row["retries"] += 1
        elif event == "tool":
            rec.tool(*args)
        elif event == "claim":
            rec.claim(*args)
        elif event == "edit_review":
            rec.row["edit_review"] = args[0].metrics()
        elif event == "check":
            rec.check(*args)
    except Exception:
        rec.row["partial"] = True


def observe(fn):
    """Observe concrete calls below fallback routing. Never change the result or catch provider errors."""
    @wraps(fn)
    def measured(provider, *args, **kwargs):
        rec = _ACTIVE.get()
        if rec is None:
            return fn(provider, *args, **kwargs)
        rec.reported = ""
        rec.output = None
        t0 = time.monotonic()
        result = error = None
        try:
            result = fn(provider, *args, **kwargs)
            return result
        except Exception as exc:
            error = exc
            raise
        finally:
            try:
                rec.call(provider.entry, result, error, time.monotonic() - t0)
            except Exception:
                rec.row["partial"] = True
    return measured
