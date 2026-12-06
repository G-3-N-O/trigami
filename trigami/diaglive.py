"""What a run is doing while it waits (build 69, package A6, item 75). A run that is slow looks dead ("I sent a new task in an old chat and
it is not doing anything"). This module follows the hook bus and tells the page, through one SSE event `diag_wait`, what the run is doing
right now; the page counts the seconds itself (it is sent how long the wait had lasted when the event was sent), so no timer thread is
needed here and an idle run costs nothing.

Event payload: {"run", "step", "phase", "elapsed"}. `phase` is one of
    reading   the model is reading the task and the earlier conversation (first call of a run)
    engine    waiting on the engine for the next answer
    waking    the engine is starting up
    loading   the engine is loading the model (a warm-up request is in flight; build 70)
    writing   the model is writing its answer (the first word has arrived)
    tool      a command or tool is running (`tool` names it)
    ""        nothing to show (the wait is over); the page clears its line
The events come from the hooks (`run_start`, `wait_status`, `before_tool`, `after_tool_result`, `run_end`) and from `note_token`, which the
usage recorder calls when the first streamed word of a reply arrives. Observe only: nothing here changes a run."""

from __future__ import annotations

import threading
import time

EVENT = "diag_wait"
_lock = threading.Lock()
_bus = {"publish": None}
_wake = {"open": None}        # monotonic start of the wake being waited on now, or None
_wake_spans: list[tuple[float, float]] = []   # finished waits on the waking engine (monotonic start, end); the newest 200
_runs: dict[str, dict] = {}   # run id -> {"step", "phase", "t0" (monotonic), "token" (first word seen this call)}


def set_bus(publish) -> None:
    """The function that sends an SSE event (app.bus.publish). Set from the first request or snapshot; None until then (nothing is sent)."""
    _bus["publish"] = publish


def _send(run: str, step: int, phase: str, elapsed: float = 0.0, tool: str = "") -> None:
    pub = _bus["publish"]
    if pub is None:
        return
    try:
        pub(EVENT, {"run": run, "step": step, "phase": phase, "elapsed": round(max(0.0, elapsed), 1), **({"tool": tool[:40]} if tool else {})})
    except Exception:
        pass


def _wake_note(phase: str, elapsed: float = 0.0) -> None:
    """Keep the spans in which a run was waiting on a waking engine (the lock is held by the caller). The engine is shared, so the
    spans are not tied to a run id: the usage recorder asks for the seconds that fall inside its own run."""
    now = time.monotonic()
    if phase == "waking" and _wake["open"] is None:
        _wake["open"] = now - elapsed
    elif phase != "waking" and _wake["open"] is not None:
        _wake_spans.append((_wake["open"], now))
        del _wake_spans[:-200]
        _wake["open"] = None


def waking_secs(since: float, until: float | None = None) -> float:
    """Seconds between `since` and `until` (monotonic; default now) during which a run was waiting on a waking engine."""
    end = time.monotonic() if until is None else until
    with _lock:
        spans = list(_wake_spans) + ([(_wake["open"], end)] if _wake["open"] is not None else [])
    return round(sum(max(0.0, min(b, end) - max(a, since)) for a, b in spans), 2)


def _set(run: str, step: int, phase: str, elapsed: float = 0.0, tool: str = "", only_if: str = "") -> None:
    with _lock:
        if only_if and (_runs.get(run) or {}).get("phase") != only_if:
            return   # the run moved on while the caller was deciding
        _wake_note(phase, elapsed)
        r = _runs.setdefault(run, {"step": step, "phase": "", "t0": 0.0, "token": False})
        r.update(step=step, phase=phase, t0=time.monotonic() - elapsed, token=False)
    _send(run, step, phase, elapsed, tool)


def _waking() -> bool:
    try:
        from .providers import waking
        with waking._LOCK:
            wakes = list(waking._WAKES.values())
        return any(getattr(w, "waking", False) for w in wakes)
    except Exception:
        return False


def _loading(model: str = "") -> bool:
    """True while the engine is loading a model. With `model` (the run's key) only a warm-up of THAT model counts."""
    try:
        from .providers import waking
        return waking.warming_model(model) if model else waking.warming_now()
    except Exception:
        return False


def on_run_start(*, run, task, model="", **_kw) -> None:
    _set(str(run), 1, "loading" if _loading(model) else "reading")


def on_after_tool_result(*, run, step, tool, **_kw) -> None:
    _set(str(run), int(step or 0) + 1, "waking" if _waking() else "engine")


def on_before_tool(*, run, tool, **_kw) -> None:
    with _lock:
        step = _runs.get(str(run), {}).get("step", 0)
    _set(str(run), step, "tool", 0.0, str(tool))


def on_wait_status(*, run, step, message="", model="", **_kw) -> None:
    """The model has had no answer for a while (the agent's own timer, on a timer thread): say which kind of wait it is."""
    phase = "waking" if _waking() else ("loading" if _loading(model) else ("reading" if int(step or 0) <= 1 else "engine"))
    with _lock:
        t0 = _runs.get(str(run), {}).get("t0")
    elapsed = max(0.0, time.monotonic() - t0) if t0 else 15.0
    _set(str(run), int(step or 0), phase, elapsed)


def command_status(run: str) -> None:
    """A shell command has been running a while (told every ~30 s by the command watcher): the page keeps saying the run is working on
    a command, with the seconds counted from the call's start. (It went through `wait_status` before, which says "waiting on the engine".)
    Build 86 (item 240): only while the run is still inside a command. The watcher's last tick can arrive after the command returned;
    it used to put "Running a command, 12 min" back on the page, and a streamed word never clears that phase."""
    with _lock:
        r = _runs.get(str(run))
        if not r or r["phase"] != "tool":
            return
        step = r["step"]
        t0 = r["t0"]
    elapsed = max(0.0, time.monotonic() - t0) if t0 else 0.0
    _set(str(run), step, "tool", elapsed, "shell", only_if="tool")


def on_run_end(*, run, **_kw) -> None:
    with _lock:
        _wake_note("")
        _runs.pop(str(run), None)
    _send(str(run), 0, "")


def note_token() -> None:
    """The first streamed word (or thinking) of a reply arrived, for every run that is waiting: the wait is over, the model is writing."""
    with _lock:
        todo = [(rid, r["step"]) for rid, r in _runs.items() if not r["token"] and r["phase"] in ("reading", "engine", "waking", "loading")]
        for rid, _s in todo:
            _runs[rid]["token"] = True
            _wake_note("writing")
            _runs[rid]["phase"] = "writing"
            _runs[rid]["t0"] = time.monotonic()
    for rid, step in todo:
        _send(rid, step, "writing")


def active_count() -> int:
    with _lock:
        return len(_runs)


def reset_for_tests() -> None:
    with _lock:
        _runs.clear()
        _wake_spans.clear()
        _wake["open"] = None
    _bus["publish"] = None


def register_hooks() -> None:
    from . import hooks
    hooks.register("run_start", on_run_start)
    hooks.register("after_tool_result", on_after_tool_result)
    hooks.register("before_tool", on_before_tool)
    hooks.register("wait_status", on_wait_status)
    hooks.register("run_end", on_run_end)


def unregister_hooks() -> None:
    from . import hooks
    for ev, fn in (("run_start", on_run_start), ("after_tool_result", on_after_tool_result), ("before_tool", on_before_tool),
                   ("wait_status", on_wait_status), ("run_end", on_run_end)):
        hooks.unregister(ev, fn)
