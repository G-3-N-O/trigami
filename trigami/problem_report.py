"""The problem report (build 69, package A6, item 7b): one zip a person can look at and send to whoever is helping. NOTHING IS SENT: the zip
is built in memory when the person asks, they see the file list (and can read each file) first, and it is saved only where they choose.

What is in it (every file is scrubbed by `redact.scrub`, and this computer's home folder is written as ~):
  README.txt              what the files are and what is not in the report
  version.json            Trigami version and build, Python, the operating system, when the report was made
  settings.json           the saved settings with every secret-named value removed, and the model list without keys
  run-timings.json        the newest runs from the Activity numbers: status, seconds, steps, where the time went
  command-verdicts.json   the newest checks of commands: when, which tool, allowed or refused, the reason, the program name and how many arguments (never the command text)
  detailed.log            the detailed log, when that switch was on (and its older copies)
  last-errors.txt         the newest failed runs and error lines

What is never in it: Memory notes, lessons, skills, chats, the full log of fallback questions, the license, saved logins, API keys or
tokens, file contents, and what the assistant wrote. The size is capped."""

from __future__ import annotations

import io
import json
import platform
import secrets
import sys
import threading
import time
import zipfile
from pathlib import Path

from . import diaglog, redact

FILE_MAX = 400_000        # bytes per file (the end is kept)
TOTAL_MAX = 3_000_000     # bytes for the whole report
VERDICT_ROWS = 200
RUN_ROWS = 40
CALL_ROWS = 60
ERROR_LINES = 80
HOLD_S = 600.0            # a prepared report is kept this long, one at a time
SETTINGS_SECTIONS = ("advanced", "ui", "model", "workspace")

# what each file is, shown next to its name before saving
DESCRIPTIONS = {
    "README.txt": "What is in this report, and what is not.",
    "version.json": "Trigami version and build, Python, and the operating system.",
    "settings.json": "Your settings with passwords, keys and tokens removed, and the list of models (no keys).",
    "run-timings.json": "The newest runs: how long they took and where the time went.",
    "command-verdicts.json": "The newest command checks: allowed or refused, and why. Only the program name and the number of arguments are kept, never the command text.",
    "detailed.log": "The detailed log (only if the Detailed logging switch was on).",
    "last-errors.txt": "The newest failed runs and error lines.",
}
NEVER = ("Memory notes", "lessons and skills", "chats", "the full log of fallback questions", "the license", "saved logins",
         "API keys and tokens", "file contents")


def _tail(data: bytes, limit: int = FILE_MAX) -> bytes:
    return data if len(data) <= limit else b"[earlier part left out]\n" + data[-limit:]


def _text(value: object) -> bytes:
    return redact.scrub(value if isinstance(value, str) else str(value), paths=True).encode("utf-8", "replace")


def _json(value: object) -> bytes:
    return json.dumps(redact.scrub_obj(value, paths=True), indent=2, ensure_ascii=False, default=str).encode("utf-8")


def _readme(files: list[str]) -> str:
    return (
        "Trigami problem report\n"
        "======================\n\n"
        "Nothing was sent anywhere. This file was made on your computer when you asked for it, and it is saved only where you chose.\n"
        "Passwords, keys and tokens were removed from every file, and your user folder is written as ~.\n\n"
        "Files:\n" + "\n".join(f"  {n}: {DESCRIPTIONS.get(n, '')}" for n in files) + "\n\n"
        "Never in this report: " + ", ".join(NEVER) + ".\n"
    )


def _version(home: Path) -> dict:
    from . import __version__, brand
    return {"version": __version__, "build": getattr(brand, "BUILD", ""), "python": sys.version.split()[0],
            "system": platform.platform(), "made": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
            "detailed_logging": diaglog.read_switch(home)}


def _settings(home: Path, registry: dict | None) -> dict:
    out: dict = {}
    try:
        from .ui.store import GuiConfig
        cfg = GuiConfig(home).load()
        cfg = cfg if isinstance(cfg, dict) else {}
        # a short list of sections known to hold only preferences; any other section (notification topics, addresses, pairing) is named, not copied
        out["settings"] = {k: v for k, v in cfg.items() if k in SETTINGS_SECTIONS}
        out["other_sections_not_copied"] = sorted(str(k) for k in cfg if k not in SETTINGS_SECTIONS)
    except Exception as exc:
        out["settings"] = {"error": type(exc).__name__}
    models = []
    for name, e in sorted((registry or {}).items()):
        models.append({"name": name, "protocol": getattr(e, "protocol", ""), "model": getattr(e, "model", ""),
                       "base_url": redact.scrub(getattr(e, "base_url", "")), "hosted": bool(getattr(e, "hosted", False)),
                       "shared": bool(getattr(e, "pair", "")), "own_hardware": bool(getattr(e, "own_hardware", False)),
                       "context_window": getattr(e, "context_window", None), "tool_mode": getattr(e, "tool_mode", ""),
                       "wake_on_demand": bool(getattr(e, "wake_start", ()))})
    out["models"] = models
    return out


def _run_timings(home: Path) -> dict:
    from . import speed, usage
    recs = usage.read_records(home)
    runs = [r for r in recs if r.get("t") == "run"]
    runs.sort(key=lambda r: r.get("ts", ""), reverse=True)
    rows = []
    for r in runs[:RUN_ROWS]:
        w = r.get("wait") if isinstance(r.get("wait"), dict) else None
        rows.append({k: r.get(k) for k in ("ts", "run", "project", "model", "status", "steps", "secs", "retries", "fbs")}
                    | {"where_the_time_went": speed.plain_wait(w) if w else "", "wait": w or {}})
    calls = [r for r in recs if r.get("t") == "call"]
    calls.sort(key=lambda r: r.get("ts", ""), reverse=True)
    crow = [{k: r.get(k) for k in ("ts", "run", "model", "purpose", "secs", "pt", "ct", "cached", "pms", "dms")} for r in calls[:CALL_ROWS]]
    return {"runs": rows, "model_calls": crow}


def _verdicts(home: Path) -> list[dict]:
    from .config import audit_log_path
    out: list[dict] = []
    try:
        lines = Path(audit_log_path(home)).read_text(encoding="utf-8", errors="replace").splitlines()[-VERDICT_ROWS * 3:]
    except OSError:
        return out
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict) or "verdict" not in r:
            continue
        tool = str(r.get("tool", ""))
        args = r.get("args") if isinstance(r.get("args"), dict) else {}
        row = {"ts": r.get("ts"), "tool": tool, "verdict": r.get("verdict"), "auto_allowed": r.get("auto_allowed"),
               "confirmed": r.get("confirmed")}
        if tool not in diaglog.MEMORY_TOOLS:
            row["reason"] = redact.scrub(" ".join(str(r.get("reason", "")).split()), paths=True)[:200]
            cmd = args.get("command") or args.get("cmd")
            if isinstance(cmd, str):   # the program and the argument count only: a command can carry a password
                row["program"], row["arguments"] = redact.command_summary(cmd)
        out.append(row)
    return out[-VERDICT_ROWS:]


def _log_text(home: Path) -> bytes:
    parts = []
    for p in reversed(diaglog.log_files(home)):   # oldest first
        try:
            parts.append(p.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    return _tail("".join(parts).encode("utf-8", "replace"))


def _errors(home: Path, runs: list[dict]) -> str:
    out = []
    for r in runs:
        if r.get("status") not in ("done", "finished", "ok", "completed", None) and r.get("status"):
            err = r.get("error") or ""
            out.append(f"{r.get('ts', '')}  run {r.get('run', '')}  {r.get('status', '')}  {r.get('model', '')}  {err}".rstrip())
    log_lines = []
    try:
        for p in reversed(diaglog.log_files(home)):
            log_lines += p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        pass
    keep, i = [], 0
    while i < len(log_lines):   # an ERROR or WARNING line, with the traceback lines that follow it
        if " ERROR " in log_lines[i] or " WARNING " in log_lines[i]:
            block = [log_lines[i]]
            i += 1
            while i < len(log_lines) and not log_lines[i][:4].isdigit():
                block.append(log_lines[i])
                i += 1
            keep.append("\n".join(block[:40]))
        else:
            i += 1
    if not out and not keep:
        return "No failed runs and no error lines were found.\n" + ("" if diaglog.read_switch(home) else "Detailed logging was off, so errors are only listed when a run failed.\n")
    return "Failed runs (newest first):\n" + ("\n".join(out[:20]) or "  none") + "\n\nError lines from the detailed log (newest last):\n" + ("\n\n".join(keep[-ERROR_LINES:]) or "  none") + "\n"


def collect(home, registry: dict | None = None) -> dict[str, bytes]:
    """name -> scrubbed bytes, in the order they are listed."""
    home = Path(home)
    files: dict[str, bytes] = {}
    files["version.json"] = _json(_version(home))
    files["settings.json"] = _json(_settings(home, registry))
    timings = _run_timings(home)
    files["run-timings.json"] = _json(timings)
    files["command-verdicts.json"] = _json(_verdicts(home))
    if diaglog.log_files(home):
        files["detailed.log"] = _text(_log_text(home).decode("utf-8", "replace")).replace(b"\r\n", b"\n")
    files["last-errors.txt"] = _text(_errors(home, timings["runs"]))
    files = {n: _tail(b) for n, b in files.items()}
    files = {"README.txt": _text(_readme(list(files) + ["README.txt"])), **files}
    # cap the whole report: drop the log first, then cut the biggest files
    while sum(len(b) for b in files.values()) > TOTAL_MAX:
        big = max((n for n in files if n != "README.txt"), key=lambda n: len(files[n]))
        files[big] = _tail(files[big], max(1000, len(files[big]) // 2))
    return files


def make_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, date_time=time.localtime()[:6])
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return buf.getvalue()


# ---- one prepared report at a time: what the person saw is exactly what they save ----------------------------------

_lock = threading.Lock()
_held: dict = {}


def prepare(home, registry: dict | None = None, now=time.monotonic) -> dict:
    """Build the report, keep it for HOLD_S, and return what to show: {id, files: [{name, bytes, what}], total_bytes}."""
    files = collect(home, registry)
    data = make_zip(files)
    rid = secrets.token_urlsafe(12)
    with _lock:
        _held.clear()
        _held.update(id=rid, zip=data, files=files, at=now())
    return {"id": rid, "total_bytes": len(data),
            "files": [{"name": n, "bytes": len(b), "what": DESCRIPTIONS.get(n, "")} for n, b in files.items()]}


def _current(rid: str, now=time.monotonic) -> dict | None:
    with _lock:
        if not _held or not isinstance(rid, str) or not secrets.compare_digest(str(_held.get("id", "")), rid):
            return None
        if now() - _held["at"] > HOLD_S:
            _held.clear()
            return None
        return dict(_held)


def zip_bytes(rid: str, now=time.monotonic) -> bytes | None:
    h = _current(rid, now)
    return h["zip"] if h else None


def file_text(rid: str, name: str, now=time.monotonic) -> str | None:
    h = _current(rid, now)
    if not h or name not in h["files"]:
        return None
    return h["files"][name].decode("utf-8", "replace")


def discard() -> None:
    with _lock:
        _held.clear()
