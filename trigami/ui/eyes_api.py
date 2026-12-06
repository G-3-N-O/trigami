"""GUI routes for Eyes (ARCHITECTURE 1.28, docs/GUI_API.md). Starting, stopping, resuming, listing windows and every
grant are things only this computer's own window may do (`_local_only`). No route returns a frame or a window
title other than to this window's own picker, and nothing here writes a frame anywhere."""

from __future__ import annotations

import shutil
from pathlib import Path

from ..cli import clean
from ..eyes import Eyes, EyesError, Settings, Target, availability, make_capturer
from ..eyes import config as eyes_config
from ..eyes import model as eyes_model
from ..eyes.hotkey import PauseKey
from ..eyes.privacy import DenyList, clean_extra
from ..eyes.watcher import MODES
from .mcp_api import _local_only
from .store import ApiError

RECORDINGS = "eyes-recordings"


def recordings_dir(app) -> Path:
    return Path(app.home) / RECORDINGS


def _audit(app, kind: str, data: dict) -> None:
    from ..audit import AuditLog
    from ..config import audit_log_path
    AuditLog(audit_log_path(app.home)).record(kind, data, verdict="allow", auto_allowed=False, confirmed=True)


def _capturer(app):
    factory = getattr(app, "_eyes_capturer_factory", None)
    return factory() if factory else make_capturer()


def _cloud_ok(app) -> bool:
    return bool(getattr(app, "_eyes_cloud_ok", False))


def _model_rows(app, cfg) -> list[dict]:
    reg, _err, _path = app.registry()
    rows = []
    for e in reg.values():
        state, why = eyes_model.vision_state(e, cfg.see_models)
        rows.append({"name": e.name, "vision": state, "why": clean(why), "cloud": eyes_model.is_cloud(e)})
    return rows


def _view(app) -> dict:
    ok, reason = availability()
    cfg = eyes_config.load(app.home)
    eyes: Eyes | None = getattr(app, "_eyes", None)
    state = eyes.view() if eyes is not None else {
        "on": False, "paused": False, "mode": "coach", "target": "screen", "status": "Off", "frames_sent": 0,
        "in_flight": False, "keep_recording": False, "cloud": False, "model": "", "suggestions": []}
    reg, _err, _path = app.registry()
    name = cfg.model if cfg.model in reg else (app.model or "")
    entry = reg.get(name)
    problem = eyes_model.check_model(entry, cfg.see_models, _cloud_ok(app)) if entry else "Pick a model first."
    rec = recordings_dir(app)
    return {
        "available": ok, "unavailable_reason": reason, "state": state,
        "model": name, "model_problem": clean(problem), "models": _model_rows(app, cfg),
        "cloud_allowed": _cloud_ok(app), "cloud_cap": Settings().cloud_cap,
        "config": cfg.to_dict(), "pause_key": bool(getattr(app, "_eyes_key_ok", False)),
        "recordings": len(list(rec.glob("*.png"))) if rec.is_dir() else 0,
        "limits": ["Windows only for now.",
                   "Password boxes are blacked out only in ordinary Windows programs, not inside a web browser. "
                   "Use the private list for web pages.",
                   "The Eyes light shows in this window. Press Pause/Break to pause from anywhere."],
    }


def get_eyes(app, req):
    return 200, _view(app)


def get_windows(app, req):
    _local_only(app, "eyes_windows", {})
    ok, reason = availability()
    if not ok:
        raise ApiError(501, reason)
    cap = _capturer(app)
    cfg = eyes_config.load(app.home)
    deny = DenyList(cfg.extra_deny)
    eyes: Eyes | None = getattr(app, "_eyes", None)
    out = []
    for w in cap.windows():
        if w.minimized or deny.match(w) or (eyes is not None and eyes._is_own(w)):
            continue
        out.append({"id": w.hwnd, "title": clean(w.title)[:120], "process": clean(w.process)[:60]})
    return 200, {"windows": out}


def post_start(app, req, body):
    _local_only(app, "eyes_start", {})
    ok, reason = availability()
    if not ok:
        raise ApiError(501, reason)
    if getattr(app, "_eyes", None) is not None and app._eyes.on:
        raise ApiError(409, "Eyes is already on")
    mode = body.get("mode", "coach")
    if mode not in MODES:
        raise ApiError(400, "mode must be coach or watch")
    tgt = body.get("target") or {"kind": "screen"}
    kind = tgt.get("kind") if isinstance(tgt, dict) else None
    if kind not in ("screen", "window"):
        raise ApiError(400, "pick a window or the whole screen")
    cfg = eyes_config.load(app.home)
    reg, _err, _path = app.registry()
    name = body.get("model") or cfg.model or app.model
    entry = reg.get(name) if isinstance(name, str) else None
    if entry is None:
        raise ApiError(400, "Pick a model first.")
    problem = eyes_model.check_model(entry, cfg.see_models, _cloud_ok(app))
    if problem:
        raise ApiError(400, clean(problem))
    keep = body.get("keep_recording") is True
    if keep and body.get("confirmed") is not True:
        raise ApiError(400, "Keeping a recording needs a yes first: pictures of your screen are saved on this computer.")
    cap = _capturer(app)
    hwnd = 0
    if kind == "window":
        hwnd = tgt.get("id")
        if isinstance(hwnd, bool) or not isinstance(hwnd, int):
            raise ApiError(400, "pick a window from the list")
        deny = DenyList(cfg.extra_deny)
        chosen = next((w for w in cap.windows() if w.hwnd == hwnd), None)
        if chosen is None:
            raise ApiError(400, "That window is not open any more.")
        if deny.match(chosen):
            raise ApiError(400, "Eyes does not look at that window: it is on the private list.")
    factory = getattr(app, "_eyes_ask_factory", None)
    ask = factory(entry) if factory else eyes_model.make_asker(entry, trust_env=app.trust_env)

    def publish(kind_: str, data: dict) -> None:
        app.bus.publish(kind_, data)

    eyes = Eyes(capturer=cap, ask=ask, deny=DenyList(cfg.extra_deny), settings=getattr(app, "_eyes_settings", None),
                publish=publish, audit=lambda k, d: _audit(app, k, d), cloud=eyes_model.is_cloud(entry),
                cloud_allowed=lambda: _cloud_ok(app), model=entry.name,
                busy_chat=lambda: app.run_id is not None, record_dir=recordings_dir(app),
                run_async=not getattr(app, "_eyes_no_thread", False))
    try:
        eyes.start(mode, Target(kind, hwnd or 0), keep_recording=keep,
                   thread=not getattr(app, "_eyes_no_thread", False))
    except EyesError as exc:
        raise ApiError(400, clean(exc)) from None
    app._eyes = eyes
    key = PauseKey(eyes.toggle_pause) if not getattr(app, "_eyes_no_thread", False) else None
    app._eyes_key = key
    app._eyes_key_ok = key.start() if key else False
    return 200, _view(app)


def _stop(app) -> None:
    eyes: Eyes | None = getattr(app, "_eyes", None)
    key = getattr(app, "_eyes_key", None)
    if key is not None:
        key.stop()
        app._eyes_key, app._eyes_key_ok = None, False
    if eyes is not None:
        eyes.stop()


def post_stop(app, req):
    _local_only(app, "eyes_stop", {})
    _stop(app)
    return 200, _view(app)


def post_pause(app, req, body):
    eyes: Eyes | None = getattr(app, "_eyes", None)
    if eyes is None or not eyes.on:
        raise ApiError(409, "Eyes is off")
    paused = body.get("paused")
    if paused is None:
        paused = not eyes.paused
    if not isinstance(paused, bool):
        raise ApiError(400, "paused must be true or false")
    if not paused:
        _local_only(app, "eyes_resume", {})  # looking again is a start; pausing is always allowed
    eyes.set_paused(paused)
    return 200, _view(app)


def put_settings(app, req, body):
    _local_only(app, "eyes_settings", {})
    cfg = eyes_config.load(app.home)
    unknown = set(body) - {"extra_deny", "model", "see_models"}
    if unknown:
        raise ApiError(400, "unknown settings")
    reg, _err, _path = app.registry()
    try:
        if "extra_deny" in body:
            cfg.extra_deny = clean_extra(body["extra_deny"])
    except ValueError as exc:
        raise ApiError(400, clean(exc)) from None
    if "model" in body:
        m = body["model"]
        if m not in ("",) and m not in reg:
            raise ApiError(400, "pick a model from your list")
        cfg.model = m
    if "see_models" in body:
        sm = body["see_models"]
        if not isinstance(sm, list) or any(not isinstance(x, str) or x not in reg for x in sm):
            raise ApiError(400, "pick models from your list")
        cfg.see_models = list(dict.fromkeys(sm))
    eyes_config.save(app.home, cfg)
    eyes: Eyes | None = getattr(app, "_eyes", None)
    if eyes is not None and eyes.on:
        eyes.deny = DenyList(cfg.extra_deny)  # the private list applies at once
    return 200, _view(app)


def post_cloud(app, req, body):
    _local_only(app, "eyes_cloud", {})
    allow = body.get("allow")
    if not isinstance(allow, bool):
        raise ApiError(400, "allow must be true or false")
    if allow and body.get("confirmed") is not True:
        raise ApiError(400, "This needs a yes first: your screen would be sent over the internet and may cost money.")
    app._eyes_cloud_ok = allow  # memory only: off at every start, and no file or Braveheart can set it
    _audit(app, "eyes_cloud_grant", {"allowed": allow})
    return 200, _view(app)


def delete_recordings(app, req):
    _local_only(app, "eyes_recordings", {})
    d = recordings_dir(app)
    n = 0
    if d.is_dir():
        n = len(list(d.glob("*.png")))
        shutil.rmtree(d, ignore_errors=True)
    out = _view(app)
    out["deleted"] = n
    return 200, out


def shutdown(app) -> None:
    """The app is closing: Eyes goes off."""
    try:
        _stop(app)
    except Exception:
        pass
