"""GUI routes for desktop control (build 69, package D2). Plug-in module: see PLUGIN_MODULES in api.py. Rules and design:
docs/designs/DESKTOP_CONTROL_DESIGN_1.13.0.md (D-G1, D-G2).

GET  /api/desktop/status     {available, enabled, running, settings, stop_keys, built_in}
POST /api/desktop/switch     {on, understood}
PUT  /api/desktop/settings   {stop_key, limit, once_per_program, extra}
POST /api/desktop/stop       ends every open session at once

EVERY route is "this computer's own screen" (build 73: or a trusted home-network device with the switch on, and the status read is in
`localaccess.HOME_READS`): no route has `remote_ok`, none is in `STRICT_ALWAYS`, and every name is made by `localaccess.strict("desktop", ...)`. The built-in block list is shown read-only;
there is no route that changes it and no setting that allows a browser.
"""

from __future__ import annotations

from .. import desktop
from ..desktop import guard, settings as dsettings, tool as dtool
from .store import ApiError

try:  # read the signed switch once at start (R13), so the vault flag is live before any route runs
    desktop.active()
except Exception:  # noqa: BLE001
    pass


def start(app) -> None:
    """Build 69 (D4): the app's own home is read at start (not a guess at the default home), so the switch and the vault flag are right
    before the first chat. Never raises."""
    try:
        desktop.init(app.home)
    except Exception:  # noqa: BLE001
        pass


def _audit(app, what: str, args: dict, verdict: str = "allow") -> None:
    try:
        from ..audit import AuditLog
        from ..config import audit_log_path
        AuditLog(audit_log_path(app.home)).record(f"local_only_desktop_{what}" if verdict == "deny" else f"desktop_admin_{what}", args,
                                                  verdict=verdict, auto_allowed=False, confirmed=verdict == "allow")
    except Exception:  # noqa: BLE001
        pass


def _local(app, what: str, args: dict | None = None) -> None:
    from . import localaccess
    localaccess.require_local(app, localaccess.strict("desktop", what), args or {}, audit=lambda a, n, ar, verdict="deny", reason="": _audit(a, n, ar, verdict))


def _body(req) -> dict:
    return req.body if isinstance(req.body, dict) else {}


def _settings_view(s) -> dict:
    return {"stop_key": s.stop_key, "limit": s.limit, "once_per_program": s.once_per_program, "extra": list(s.extra)}


def get_status(app, req):
    _local(app, "status")
    return 200, {"available": __import__("sys").platform == "win32", "enabled": desktop.switch_on(), "running": len(desktop._sessions),
                 "settings": _settings_view(dsettings.load(app.home)), "stop_keys": list(guard.STOP_KEYS),
                 "built_in": [{"what": n, "programs": list(i), "classes": list(c)} for n, i, c in guard.BUILT_IN_BLOCK]}


def post_switch(app, req):
    _local(app, "switch", {"on": _body(req).get("on")})
    b = _body(req)
    on = b.get("on")
    if not isinstance(on, bool):
        raise ApiError(400, "on must be true or false")
    if on:
        if b.get("understood") is not True:
            raise ApiError(400, "Read the notice and tick the box first.")
        if __import__("sys").platform != "win32":
            raise ApiError(409, "Computer control is not available on this system yet.")
    value = desktop.set_switch(app.home, on)
    _audit(app, "switch", {"on": value})
    return 200, {"enabled": value}


def put_settings(app, req):
    _local(app, "settings")
    try:
        s = dsettings.save(app.home, _body(req))
    except ValueError as exc:
        raise ApiError(400, str(exc)) from None
    _audit(app, "settings", {"limit": s.limit, "once_per_program": s.once_per_program, "stop_key": s.stop_key, "extra": len(s.extra)})
    return 200, {"settings": _settings_view(s)}


def post_stop(app, req):
    _local(app, "stop")
    dtool.end_all("stop")
    return 200, {"ok": True}


ROUTES = [
    ("GET", r"/api/desktop/status", get_status),
    ("POST", r"/api/desktop/switch", post_switch),
    ("PUT", r"/api/desktop/settings", put_settings),
    ("POST", r"/api/desktop/stop", post_stop),
]
