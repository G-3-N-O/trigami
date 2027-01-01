"""Wake the model early (build 61). The Chat page asks when it is opened or the person starts typing, so the 4-minute
engine start overlaps with writing the message instead of following it.

GET reads the state and never wakes anything; POST starts the same wake the first request would (the model's own
wake-on-demand for a local model, the share host's `/wake` for a model on another computer). The browser only ever
talks to this GUI server, so a page opened from another PC works the same way. The wake counts as a short use: the
engine sleeps on its normal idle timer afterwards.

`select: true` (build 121) is sent when the person picks a model on another computer: that computer may then unload an idle model for
it. `busy` in the answer is that computer's own words for why the model cannot be loaded now."""

from __future__ import annotations

import threading
import time

from ..cli import clean
from .store import ApiError

TYPICAL_WAKE_S = 240

# 2.0 (S10): how long the current wake has been going, by model, so the page can count up instead of looking hung. Kept here (not
# read from the Wake object) and dropped as soon as a model is no longer waking.
_WAKE_SINCE: dict[str, float] = {}
_SINCE_LOCK = threading.Lock()
LABELS = {"starting_engine": "Starting the engine", "loading_model": "Loading the model"}


def waking_stage(entry) -> str:
    """"starting_engine" while Trigami is starting this model's engine, else "loading_model" (the engine is up and the model is
    loading or reading the first message). Never contacts the engine and never wakes it."""
    try:
        if entry is not None and getattr(entry, "wake_start", ()):
            from ..providers import waking as _w
            key = (entry.name, entry.base_url, tuple(entry.wake_start), entry.wake_idle_minutes)
            w = _w._WAKES.get(key)
            if w is not None and w.waking:  # the start command runs and the engine does not answer yet
                return "starting_engine"
    except Exception:  # noqa: BLE001
        pass
    return "loading_model"


def _with_progress(entry, out: dict, clock=time.monotonic) -> dict:
    """Add elapsed_s and a plain label while the model is waking; forget the start time once it is not."""
    key = str(getattr(entry, "name", "") or "")
    with _SINCE_LOCK:
        if out.get("state") != "waking":
            _WAKE_SINCE.pop(key, None)
            return out
        began = _WAKE_SINCE.setdefault(key, clock())
    stage = waking_stage(entry)
    return {**out, "elapsed_s": int(max(0.0, clock() - began)), "stage": stage, "label": LABELS[stage]}


def _entry(app, body):
    reg, _err, _path = app.registry()
    name = body.get("model") if isinstance(body, dict) and isinstance(body.get("model"), str) and body.get("model") else app.model
    return reg.get(name) if name else None


def _local_wake(entry):
    from ..providers.waking import wake_for
    return wake_for(entry)


def _answer(entry, wake_it: bool, select: bool = False) -> dict:
    if entry is None:
        return {"needs_wake": False, "state": "ready", "eta_s": 0, "text": ""}
    if getattr(entry, "pair", None):
        from ..share.client import remote_status
        r = remote_status(entry, wake=wake_it, **({"select": True} if select else {}))
        if not r.get("ok"):
            return {"needs_wake": False, "state": r.get("state", "error"), "eta_s": 0, "text": clean(r.get("text", ""))[:200]}
        return {"needs_wake": True, "state": r["state"], "eta_s": int(r.get("eta_s") or 0), "text": clean(r.get("text", ""))[:200],
                **({"busy": clean(r["busy"])[:200]} if r.get("busy") else {})}
    if getattr(entry, "wake_start", ()):
        w = _local_wake(entry)
        info = w.wake_early() if wake_it and not select else w.info()  # a model on this computer loads when it always did, not when picked
        return {"needs_wake": True, "state": info["state"], "eta_s": info["eta_s"], "text": ""}
    return {"needs_wake": False, "state": "ready", "eta_s": 0, "text": ""}


def get_wake(app, req):
    entry = _entry(app, getattr(req, "query", None))  # ?model=NAME: the one in the picker, else the main model
    return 200, _with_progress(entry, _answer(entry, False))


def post_wake(app, req):
    body = req.body if isinstance(req.body, dict) else {}
    if app.model is None and not body.get("model"):
        raise ApiError(400, "no model selected")
    entry = _entry(app, body)
    if getattr(getattr(app, "runner", None), "team_job_active", False):  # build 127: say how it stands; loading it now would push out the team's model
        return 200, _with_progress(entry, _answer(entry, False))
    return 200, _with_progress(entry, _answer(entry, True, body.get("select") is True))
