"""Log every way the web UI process can end, to logs/gui.log, with the time (build 73, item 134).

On 2026-11-17 the test agent's web UI process ended with 0xC000013A (STATUS_CONTROL_C_EXIT) seconds after a Remote Desktop session
disconnected, and nothing in gui.log said why. This module writes one line per event so the next exit leaves a trace:
a normal return (with its exit code), an uncaught exception (main thread or another thread), atexit, SIGINT (and
SIGTERM on non-Windows), and on Windows the console control events CTRL_C, CTRL_BREAK, CTRL_CLOSE, CTRL_LOGOFF and
CTRL_SHUTDOWN. Windows gives a console handler only a few seconds, so each line is flushed and synced at once.

It changes no shutdown behavior: the console handler returns False (the next handler, the default, still runs), the SIGINT
and SIGTERM wrappers call whatever handler was there before, and nothing here ever raises. Used only by the real entry
(`trigami.cli.entry`); unit tests and `launch.main` never install it.
"""
from __future__ import annotations

import atexit
import os
import signal
import sys
import threading
import time
import traceback
from pathlib import Path

CTRL_NAMES = {0: "CTRL_C_EVENT", 1: "CTRL_BREAK_EVENT", 2: "CTRL_CLOSE_EVENT", 5: "CTRL_LOGOFF_EVENT", 6: "CTRL_SHUTDOWN_EVENT"}

_state: dict = {"path": None, "installed": False, "code": None, "handler": None}


def log_path(home: Path | str) -> Path:
    return Path(home) / "logs" / "gui.log"


def exit_code_words(code) -> str:
    """'code=3221225786 (0xC000013A)'; a string or None code is kept as words."""
    if code is None:
        return "code=0 (0x0)"
    if isinstance(code, bool) or not isinstance(code, int):
        return f"code={code!r} (a message, so the exit code is 1)"
    return f"code={code} (0x{code & 0xFFFFFFFF:X})"


def write_line(path, text: str) -> bool:
    """Append `<time> pid=N <text>` to the log, flushed and synced. Never raises."""
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        line = f"=== web UI {stamp} pid={os.getpid()} {text}\n"
        with open(p, "ab") as f:
            f.write(line.encode("utf-8", "replace"))
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        return True
    except Exception:
        return False


def _log(text: str) -> None:
    if _state["path"] is not None:
        write_line(_state["path"], text)


def console_event_line(ctrl_type) -> str:
    return "console control event " + CTRL_NAMES.get(ctrl_type, f"unknown({ctrl_type})") + f" ({ctrl_type})"


def console_handler(ctrl_type) -> bool:
    """The body of the Windows console handler. Logs and returns False so Windows carries on with its default. Never raises."""
    try:
        _log(console_event_line(ctrl_type))
    except Exception:
        pass
    return False


def excepthook(exc_type, exc, tb, _previous=None) -> None:
    try:
        text = "".join(traceback.format_exception(exc_type, exc, tb)).strip()
        _log("uncaught exception in the main thread: " + text)
    except Exception:
        pass
    prev = _previous or sys.__excepthook__
    prev(exc_type, exc, tb)


def thread_excepthook(args, _previous=None) -> None:
    try:
        if args.exc_type is not SystemExit:
            name = getattr(args.thread, "name", "?")
            text = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)).strip()
            _log(f"uncaught exception in thread {name}: " + text)
    except Exception:
        pass
    prev = _previous or threading.__excepthook__
    prev(args)


def _atexit() -> None:
    code = _state["code"]
    _log("process exiting (atexit); " + (exit_code_words(code) if code is not None else "exit code not known here"))


def signal_wrapper(name: str, previous):
    """A handler that logs the signal, then does what was there before (the default for SIGINT raises KeyboardInterrupt)."""
    def handler(signum, frame):
        _log(f"signal {name} ({signum}) received")
        if callable(previous):
            return previous(signum, frame)
        if previous == signal.SIG_DFL:
            try:
                signal.signal(signum, signal.SIG_DFL)
                os.kill(os.getpid(), signum)
            except Exception:
                pass
    return handler


def _install_console_handler() -> None:
    import ctypes
    from ctypes import wintypes
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
    cb = proto(console_handler)
    _state["handler"] = cb   # keep a reference or the callback is freed
    ctypes.windll.kernel32.SetConsoleCtrlHandler(cb, True)


def install(home: Path | str) -> bool:
    """Turn the exit log on. Safe to call twice; returns False when it was already on. Never raises."""
    if _state["installed"]:
        return False
    try:
        _state["path"] = log_path(home)
        _state["installed"] = True
        atexit.register(_atexit)
        prev = sys.excepthook
        sys.excepthook = lambda t, e, tb: excepthook(t, e, tb, prev)
        prev_t = threading.excepthook
        threading.excepthook = lambda a: thread_excepthook(a, prev_t)
        if threading.current_thread() is threading.main_thread():
            names = ["SIGINT"] if sys.platform == "win32" else ["SIGINT", "SIGTERM", "SIGHUP"]
            for name in names:
                sig = getattr(signal, name, None)
                if sig is None:
                    continue
                try:
                    signal.signal(sig, signal_wrapper(name, signal.getsignal(sig)))
                except Exception:
                    pass
        if sys.platform == "win32":
            try:
                _install_console_handler()
            except Exception:
                pass
        _log("logging exits (version " + _version() + ")")
    except Exception:
        return False
    return True


def _version() -> str:
    try:
        from .. import brand
        return str(getattr(brand, "VERSION", "") or "unknown")
    except Exception:
        return "unknown"


def run(fn, home: Path | str):
    """Run `fn()` (the gui command) with exit logging on, and log how it ended. Re-raises whatever `fn` raised."""
    install(home)
    try:
        code = fn()
    except SystemExit as exc:
        _state["code"] = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        _log("SystemExit raised; " + exit_code_words(exc.code))
        raise
    except KeyboardInterrupt:
        _state["code"] = 0xC000013A
        _log("KeyboardInterrupt reached the top of the program (Ctrl+C or the console closing)")
        raise
    except BaseException as exc:
        _state["code"] = 1
        _log(f"uncaught {type(exc).__name__} escaped the gui command: " + "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).strip())
        raise
    _state["code"] = code if isinstance(code, int) else 0
    _log("the gui command returned normally; " + exit_code_words(code if isinstance(code, int) else 0))
    return code
