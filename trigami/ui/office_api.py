"""GUI routes for "Open with Office without asking" (build 72, 1.14.0). Plug-in module: see PLUGIN_MODULES in api.py.

GET  /api/office/trusted          {folders: [{path, ok, why}]}
POST /api/office/trusted/add      {path}     adds one folder (checked: a local folder only)
POST /api/office/trusted/remove   {path}     removes one folder
POST /api/office/mode             {mode}     open_all | scan_pass | ask: what Braveheart does with an Office file

EVERY route is "this computer's own screen" (strict names, session token; build 73: or a trusted home-network device with the switch on). The list is a signed Wisdom setting (officetrust.py)."""

from __future__ import annotations

from .. import officetrust
from .store import ApiError


def _audit(app, what: str, args: dict, verdict: str = "allow") -> None:
    try:
        from ..audit import AuditLog
        from ..config import audit_log_path
        AuditLog(audit_log_path(app.home)).record(f"local_only_office_{what}" if verdict == "deny" else f"office_trusted_{what}", args,
                                                  verdict=verdict, auto_allowed=False, confirmed=verdict == "allow")
    except Exception:  # noqa: BLE001
        pass


def _local(app, what: str, args: dict | None = None) -> None:
    from . import localaccess
    localaccess.require_local(app, localaccess.strict("office", what), args or {}, audit=lambda a, n, ar, verdict="deny", reason="": _audit(a, n, ar, verdict))


def _body(req) -> dict:
    return req.body if isinstance(req.body, dict) else {}


def _state(app) -> dict:
    return {"folders": officetrust.listing(app.home), "mode": officetrust.get_mode(app.home)}


def get_trusted(app, req):
    _local(app, "list")
    return 200, _state(app)


def post_add(app, req):
    _local(app, "add")
    path = _body(req).get("path")
    ok, why = officetrust.add(app.home, path)
    if not ok:
        raise ApiError(400, why)
    _audit(app, "add", {"path": str(path)[:300]})
    return 200, _state(app)


def post_remove(app, req):
    _local(app, "remove")
    path = _body(req).get("path")
    if not officetrust.remove(app.home, path):
        raise ApiError(400, "That folder is not on the list.")
    _audit(app, "remove", {"path": str(path)[:300]})
    return 200, _state(app)


def post_mode(app, req):
    _local(app, "mode")
    mode = _body(req).get("mode")
    ok, why = officetrust.set_mode(app.home, mode)
    if not ok:
        raise ApiError(400, why or "Trigami could not sign the setting, so it is not in use.")
    _audit(app, "mode", {"mode": mode})
    return 200, _state(app)


ROUTES = [
    ("POST", r"/api/office/mode", post_mode),
    ("GET", r"/api/office/trusted", get_trusted),
    ("POST", r"/api/office/trusted/add", post_add),
    ("POST", r"/api/office/trusted/remove", post_remove),
]
