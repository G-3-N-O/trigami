"""GUI routes for Microsoft 365 (Graph), build 72 feature D. Plug-in module: see PLUGIN_MODULES in api.py.

GET  /api/graph/status        {secure_store, settings_problem, settings, connected, account, granted, needed, reconnect_needed, write_enabled, flow}
PUT  /api/graph/settings      {client_id, tenant, sharepoint, full_write, mail, calendar, teams (each "", "read" or "full"), understood}
PUT  /api/graph/write_folder  {where: onedrive|sharepoint, site, path} or {drive_id, item_id} or {clear: true}
POST /api/graph/connect       starts the device code sign-in: {user_code, verification_uri, expires_in}
POST /api/graph/cancel        cancels a sign-in that is waiting
POST /api/graph/disconnect    deletes the stored sign-in

EVERY route is "this computer's own screen" (no remote_ok, strict names; build 73: or a trusted home-network device with the switch on, and
the status read is in `localaccess.HOME_READS`). No route returns a token or the device code, so none is in `STRICT_ALWAYS`.
"""

from __future__ import annotations

from ..graph import GraphError
from ..graph import service as gsvc
from .store import ApiError


def _audit(app, what: str, args: dict, verdict: str = "allow") -> None:
    try:
        from ..audit import AuditLog
        from ..config import audit_log_path
        AuditLog(audit_log_path(app.home)).record(f"local_only_graph_{what}" if verdict == "deny" else f"graph_admin_{what}", args,
                                                  verdict=verdict, auto_allowed=False, confirmed=verdict == "allow")
    except Exception:  # noqa: BLE001
        pass


def _local(app, what: str, args: dict | None = None) -> None:
    from . import localaccess
    localaccess.require_local(app, localaccess.strict("graph", what), args or {}, audit=lambda a, n, ar, verdict="deny", reason="": _audit(a, n, ar, verdict))


def _body(req) -> dict:
    return req.body if isinstance(req.body, dict) else {}


def _svc(app) -> gsvc.GraphService:
    return gsvc.get(app.home)


def _fail(exc: GraphError):
    status = 409 if exc.code in ("busy", "no_secret_store", "not_connected") else 400
    raise ApiError(status, str(exc)) from None


def get_status(app, req):
    _local(app, "status")
    return 200, _svc(app).status()


def put_settings(app, req):
    _local(app, "settings")
    b = _body(req)
    doc = {k: b[k] for k in ("client_id", "tenant", "sharepoint", "full_write", "mail", "calendar", "teams") if k in b}
    svc = _svc(app)
    raised = [k for k in ("mail", "calendar", "teams") if doc.get(k) == "full" and getattr(svc.cfg, k) != "full"]
    if raised and b.get("understood") is not True:
        raise ApiError(400, "Read the notice and tick the box first: with Full, the assistant can draft and ask to send mail, invite people to events and post in Teams. "
                            "Every send, reply, forward, invitation, cancellation, post and share link shows you the full text and waits for your OK, whatever the safety profile.")
    if doc.get("full_write") is True and not svc.cfg.full_write and b.get("understood") is not True:
        raise ApiError(400, "Read the notice and tick the box first: full write lets the assistant write anywhere you can open (the normal profile asks for each write; the trusted-machine profile and Braveheart do not).")
    try:
        st = svc.save_settings(doc)
    except GraphError as exc:
        _fail(exc)
    _audit(app, "settings", {k: v for k, v in doc.items() if k != "client_id"})
    return 200, st


def put_write_folder(app, req):
    _local(app, "write_folder")
    try:
        st = _svc(app).set_write_folder(_body(req))
    except GraphError as exc:
        _fail(exc)
    _audit(app, "write_folder", {"set": bool(st["settings"]["write_folder"])})
    return 200, st


def post_connect(app, req):
    _local(app, "connect")
    try:
        out = _svc(app).begin_connect()
    except GraphError as exc:
        _fail(exc)
    _audit(app, "connect", {"started": True})
    return 200, out


def post_cancel(app, req):
    _local(app, "cancel")
    _svc(app).cancel_connect()
    return 200, _svc(app).status()


def post_disconnect(app, req):
    _local(app, "disconnect")
    svc = _svc(app)
    svc.cancel_connect()
    svc.disconnect()
    _audit(app, "disconnect", {"done": True})
    return 200, svc.status()


ROUTES = [
    ("GET", r"/api/graph/status", get_status),
    ("PUT", r"/api/graph/settings", put_settings),
    ("PUT", r"/api/graph/write_folder", put_write_folder),
    ("POST", r"/api/graph/connect", post_connect),
    ("POST", r"/api/graph/cancel", post_cancel),
    ("POST", r"/api/graph/disconnect", post_disconnect),
]
