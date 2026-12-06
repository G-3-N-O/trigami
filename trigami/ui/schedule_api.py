"""GUI routes for scheduled tasks (build 69, package B1). Plug-in module: see PLUGIN_MODULES in api.py. Logic: trigami/schedule.py.

GET    /api/schedules                  the list, the switches and the plain-words texts (remote_ok: it only reads)
POST   /api/schedules                  add one {name, task, project, model, when} (when = a rule object or plain words)
PUT    /api/schedules/<id>             change one (name, task, project, model, when, paused)
DELETE /api/schedules/<id>             delete one
POST   /api/schedules/<id>/run         run it now
PUT    /api/schedule-settings          {on, understood} / {paused} / {model_may_add}: the three switches

Every write is local-only (this computer's own screen, or a trusted home-network device since build 73: no name here is in STRICT_ALWAYS) and is
refused while a task that a schedule started is running."""

from __future__ import annotations

from .. import schedule as sc
from .store import ApiError


def _audit(app, what: str, args: dict, verdict: str = "allow") -> None:
    try:
        from ..audit import AuditLog
        from ..config import audit_log_path
        AuditLog(audit_log_path(app.home)).record(f"schedule_{what}", args, verdict=verdict, auto_allowed=False, confirmed=True)
    except Exception:  # noqa: BLE001
        pass


def _local_only(app, what: str, args: dict) -> None:
    from . import localaccess
    localaccess.require_local(app, localaccess.strict("schedule", what), args, audit=lambda a, n, ar, verdict="deny", reason="": _audit(a, n, ar, verdict))


def _body(req) -> dict:
    return req.body if isinstance(req.body, dict) else {}


def _run(app, what: str, args: dict, fn):
    _local_only(app, what, args)
    if what != "run_now":  # a task started from Telegram may not create, change or delete schedules
        from .telegram_api import refuse_schedule
        refuse_schedule(app)
    try:
        out = fn(sc.scheduler(app))
    except sc.ScheduleError as exc:
        _audit(app, what, {"why": exc.message[:80]}, "deny")
        raise ApiError(exc.status, exc.message) from None
    _audit(app, what, args)
    app.bus.publish("settings_changed", {"section": "schedules"})
    return 200, out


def get_list(app, req):
    from . import localaccess
    local = localaccess.shows_local(app, localaccess.strict("schedule", "list"))  # build 73: a trusted home device sees the full text too
    return 200, {**sc.view(app, full_text=local), "local": local}


def post_add(app, req):
    b = _body(req)
    return _run(app, "add", {"name": str(b.get("name") or "")[:60]}, lambda s: {"item": s.store.add(b)})


def put_item(app, req, sid):
    b = _body(req)
    return _run(app, "change", {"id": sid}, lambda s: {"item": s.store.update(sid, b)})


def delete_item(app, req, sid):
    return _run(app, "delete", {"id": sid}, lambda s: (s.store.delete(sid), {"ok": True})[1])


def post_run_now(app, req, sid):
    return _run(app, "run_now", {"id": sid}, lambda s: {"started": s.run_now(sid)})


def put_settings(app, req):
    b = _body(req)
    if sum(k in b for k in ("on", "paused", "model_may_add")) != 1:
        raise ApiError(400, "Send one switch at a time: on, paused or model_may_add.")
    name = next(k for k in ("on", "paused", "model_may_add") if k in b)
    if not isinstance(b[name], bool):
        raise ApiError(400, f"{name} must be true or false.")
    if name == "on" and b["on"] and b.get("understood") is not True:
        raise ApiError(400, "Read the notice on the screen and tick that you understand it before turning schedules on.")
    if name == "model_may_add" and b["model_may_add"] and not sc.scheduler(app).store.settings()["on"]:
        raise ApiError(409, "Turn schedules on first.")
    return _run(app, "switch_" + name, {"value": b[name]}, lambda s: {"settings": s.store.set_switch(name, b[name])})


ROUTES = [
    ("GET", r"/api/schedules", get_list, ("remote_ok",)),
    ("POST", r"/api/schedules", post_add),
    ("PUT", r"/api/schedule-settings", put_settings),
    ("PUT", r"/api/schedules/([^/]+)", put_item, ("takes_name",)),
    ("DELETE", r"/api/schedules/([^/]+)", delete_item, ("takes_name",)),
    ("POST", r"/api/schedules/([^/]+)/run", post_run_now, ("takes_name",)),
]
