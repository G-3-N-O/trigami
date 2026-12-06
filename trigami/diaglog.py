"""Detailed logging (build 69, package A6, item 7a). A switch, OFF by default, that writes more detail to a log file in the config home:
model calls with timing, tool calls (name, status, how long, a shortened and scrubbed command), run starts and ends, and errors with
their tracebacks. Everything goes through `redact.scrub` on its way to the file. Never in the log: Memory note text, tool output, file
contents, the task text, keys or tokens.

The file is `diag/detailed.log` in the config home (a folder the hard-deny set already covers, so the model cannot read it), capped at
LOG_BYTES with LOG_FILES-1 older copies (rotation). The switch itself is `diag/diag.json`, so it needs no change to the settings store.
Nothing is written, and no handler is installed, until `configure(home)` has run for that home AND the switch is on."""

from __future__ import annotations

import json
import logging
import logging.handlers
import threading
import time
from pathlib import Path

from . import redact

LOG_BYTES = 1_000_000      # one file; with LOG_FILES it holds at most about 3 MB
LOG_FILES = 3
DIR_NAME = "diag"
LOG_NAME = "detailed.log"
SWITCH_NAME = "diag.json"
COMMAND_MAX = 200
MEMORY_TOOLS = frozenset({"remember", "forget", "memory", "recall", "memory_search", "memory_note", "ask_for_help",
                          "save_lesson", "skill_propose", "skill_view", "remember_picture"})  # name only, never arguments

_log = logging.getLogger("trigami.diag")
_root = logging.getLogger("trigami")
_lock = threading.Lock()
_state: dict = {"home": None, "on": False, "handler": None, "prev_level": None}
_starts: dict[tuple, float] = {}   # (run, tool) -> monotonic start, for the duration of a tool call


def diag_dir(home) -> Path:
    return Path(home) / DIR_NAME


def log_path(home) -> Path:
    return diag_dir(home) / LOG_NAME


def log_files(home) -> list[Path]:
    """The log and its rotated copies that exist, newest first."""
    base = log_path(home)
    out = [base] + [base.with_name(f"{LOG_NAME}.{i}") for i in range(1, LOG_FILES)]
    return [p for p in out if p.is_file()]


def read_switch(home) -> bool:
    try:
        data = json.loads((diag_dir(home) / SWITCH_NAME).read_text(encoding="utf-8"))
        return isinstance(data, dict) and data.get("detailed_logging") is True
    except (OSError, ValueError):
        return False


def _write_switch(home, on: bool) -> None:
    d = diag_dir(home)
    d.mkdir(parents=True, exist_ok=True)
    (d / SWITCH_NAME).write_text(json.dumps({"detailed_logging": bool(on)}), encoding="utf-8")


class _SafeRotating(logging.handlers.RotatingFileHandler):
    """A rotation that fails (on Windows another process may hold the file) must not break a run: the log just keeps growing a little."""

    def doRollover(self) -> None:  # noqa: N802
        try:
            super().doRollover()
        except OSError:
            try:
                if self.stream is None:
                    self.stream = self._open()
            except OSError:
                pass

    def handleError(self, record) -> None:  # noqa: N802
        pass


class _ScrubFormatter(logging.Formatter):
    """The whole formatted record, traceback included, goes through the scrubber."""

    def format(self, record) -> str:
        try:
            return redact.scrub(super().format(record), paths=True)
        except Exception:
            return redact.PLACEHOLDER


def _install(home) -> None:
    d = diag_dir(home)
    d.mkdir(parents=True, exist_ok=True)
    h = _SafeRotating(str(log_path(home)), maxBytes=LOG_BYTES, backupCount=LOG_FILES - 1, encoding="utf-8", delay=True)
    h.setFormatter(_ScrubFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    h.setLevel(logging.INFO)
    _state["prev_level"] = _root.level
    if not _root.level or _root.level > logging.INFO:
        _root.setLevel(logging.INFO)
    _root.addHandler(h)
    _state["handler"] = h


def _uninstall() -> None:
    h = _state.get("handler")
    if h is not None:
        _root.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass
        _root.setLevel(_state.get("prev_level") or logging.NOTSET)
    _state["handler"] = None


def configure(home) -> bool:
    """Point the logger at this config home and read its switch. Safe to call often (a Recorder does, per run). Returns whether it is on."""
    try:
        home = Path(home)
        with _lock:
            same = _state["home"] is not None and Path(_state["home"]) == home
            on = read_switch(home)
            if same and on == _state["on"] and (_state["handler"] is not None) == on:
                return on
            _uninstall()
            _state.update(home=str(home), on=on)
            if on:
                _install(home)
            return on
    except Exception:
        return False


def set_enabled(home, on: bool) -> bool:
    """Turn the switch on or off for this home (writes the switch file, installs or removes the handler)."""
    home = Path(home)
    _write_switch(home, on)
    with _lock:
        _uninstall()
        _state.update(home=str(home), on=bool(on))
        if on:
            _install(home)
    if on:
        _log.info("detailed logging switched on")
    return bool(on)


def enabled() -> bool:
    return bool(_state["on"]) and _state["handler"] is not None


def reset_for_tests() -> None:
    with _lock:
        _uninstall()
        _state.update(home=None, on=False)
    _starts.clear()


# ---- what gets written ------------------------------------------------------------------------------------------

def model_call(*, run: str, model: str, secs: float, prompt_tokens: int, completion_tokens: int, cached: int = 0,
               prefill_ms: float = 0.0, decode_ms: float = 0.0, purpose: str = "main", estimated: bool = False) -> None:
    if not enabled():
        return
    _log.info("model call run=%s model=%s purpose=%s secs=%.2f prompt_tokens=%d completion_tokens=%d cached=%d prefill_ms=%.0f decode_ms=%.0f%s",
              run, model, purpose, secs, prompt_tokens, completion_tokens, cached, prefill_ms, decode_ms, " estimated" if estimated else "")


def run_summary(*, run: str, status: str, steps: int, secs: float, error: str = "", wait_line: str = "") -> None:
    if not enabled():
        return
    if error:
        _log.error("run %s ended: status=%s steps=%d secs=%.1f error=%s", run, status, steps, secs, redact.error_brief(error))
    else:
        _log.info("run %s ended: status=%s steps=%d secs=%.1f %s", run, status, steps, secs, wait_line)


def _command_text(tool: str, args: object) -> str:
    """What the log says about a call's command: the program name and how many arguments, never the text (a password can sit anywhere in
    it). The path of a file tool is kept."""
    if tool in MEMORY_TOOLS or not isinstance(args, dict):
        return ""
    cmd = args.get("command") or args.get("cmd")
    if isinstance(cmd, str):
        prog, n = redact.command_summary(cmd)
        return f"{prog} ({n} arguments)" if prog else ""
    path = args.get("path")
    if isinstance(path, str) and tool in ("read_file", "write_file", "list_dir", "edit_file"):
        return path[:COMMAND_MAX]
    return ""


def _failure_detail(args: object, text: object) -> str:
    """The start of a failed tool's message. A shell error often repeats the command line, so the command's own text is taken out first
    (a password in a form no pattern knows would otherwise ride along); the rest is scrubbed, then cut."""
    one = " ".join(str(text or "").split())
    cmd = args.get("command") or args.get("cmd") if isinstance(args, dict) else None
    if isinstance(cmd, str) and cmd.strip():
        one = one.replace(" ".join(cmd.split()), "<command>")
    return redact.scrub(one)[:120]


def on_run_start(*, run, task, **_kw) -> None:
    if enabled():
        _log.info("run %s started (task is %d characters)", run, len(task or ""))


def on_before_tool(*, run, tool, args, **_kw) -> None:
    if not enabled():
        return
    _starts[(run, str(tool))] = time.monotonic()
    if len(_starts) > 200:
        _starts.clear()
    cmd = _command_text(str(tool), args)
    _log.info("tool call run=%s tool=%s%s", run, str(tool)[:60], f" command={cmd!r}" if cmd else "")


def on_after_tool_result(*, run, step, tool, args, status, text, **_kw) -> None:
    if not enabled():
        return
    t0 = _starts.pop((run, str(tool)), None)
    secs = f" secs={time.monotonic() - t0:.2f}" if t0 is not None else ""
    bad = str(status).lower() not in ("ok", "done", "success", "allowed", "")
    line = f"tool result run={run} step={step} tool={str(tool)[:60]} status={str(status)[:40]}{secs} chars={len(text or '')}"
    if bad and str(tool) not in MEMORY_TOOLS:
        _log.warning("%s detail=%r", line, _failure_detail(args, text))
    else:
        _log.info(line)


def on_run_end(*, run, status, steps, **_kw) -> None:
    if enabled():
        _log.info("run %s hook: ended status=%s steps=%s", run, status, steps)


def register_hooks() -> None:
    """Add the observers to the hook bus (idempotent; each one returns at once while the switch is off)."""
    from . import hooks
    hooks.register("run_start", on_run_start)
    hooks.register("before_tool", on_before_tool)
    hooks.register("after_tool_result", on_after_tool_result)
    hooks.register("run_end", on_run_end)


def unregister_hooks() -> None:
    from . import hooks
    for ev, fn in (("run_start", on_run_start), ("before_tool", on_before_tool), ("after_tool_result", on_after_tool_result), ("run_end", on_run_end)):
        hooks.unregister(ev, fn)
