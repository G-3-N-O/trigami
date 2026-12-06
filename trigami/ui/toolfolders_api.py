"""GUI routes for the tool folders (build 31, piece 5): folders whose programs the shell may run and the
sandbox may read. Widening the list is a local-GUI act, like approving an MCP server; removing is always
allowed. Every change goes to the audit log."""

from __future__ import annotations

from pathlib import Path

from .. import sandbox, toolfolders
from ..audit import AuditLog
from ..cli import clean
from ..config import audit_log_path
from .mcp_api import _local_only
from .store import ApiError


def _audit(app) -> AuditLog:
    return AuditLog(audit_log_path(app.home))


def _keep_out(app) -> list:
    from ..ui.projects import ProjectStore
    return [Path(p["path"]) for p in ProjectStore(app.home).all()]


def _hard(app):
    from ..guard import HardDeny
    return HardDeny.build(app.home)


def _view(app) -> dict:
    data = toolfolders.load(app.home)
    rows = [{"path": f["path"], "how": f["how"], "added": f["added"], "exists": Path(f["path"]).is_dir()}
            for f in data["folders"]]
    return {"folders": rows, "applies": toolfolders.IS_WINDOWS, "sentence": toolfolders.SENTENCE}


def get_tool_folders(app, req):
    with app.lock:
        toolfolders.ensure_discovered(app.home, None, _hard(app), lambda: _keep_out(app))
        return 200, _view(app)


def post_add(app, req, body):
    if not isinstance(body, dict) or not isinstance(body.get("path"), str) or not body["path"].strip():
        raise ApiError(400, "path is required")
    if body.get("confirmed") is not True:
        raise ApiError(400, "this needs confirmed: true (the app asks first)")
    _local_only(app, "tool_folder_add", {"path": body["path"]})
    with app.lock:
        ok, why = toolfolders.add_user(app.home, body["path"].strip(), _audit(app), _hard(app), lambda: _keep_out(app))
        if not ok:
            raise ApiError(400, clean(why))
        return 200, {"ok": True, "message": why, **_view(app)}


def post_remove(app, req, body):
    if not isinstance(body, dict) or not isinstance(body.get("path"), str):
        raise ApiError(400, "path is required")
    with app.lock:
        if not toolfolders.remove(app.home, body["path"]):
            raise ApiError(404, "That folder is not in the list.")
        _audit(app).event("tool_folder", decision="removed", folder=body["path"], how="user")
        try:
            sandbox.revoke_path(app.home, body["path"])  # the sandbox loses its read access at once
        except Exception:
            pass
        return 200, {"ok": True, **_view(app)}


def post_find(app, req):
    _local_only(app, "tool_folder_find", {})
    with app.lock:
        added = toolfolders.run_discovery(app.home, _audit(app), _hard(app), lambda: _keep_out(app))  # each addition is audited
        return 200, {"ok": True, "added": [str(p) for p in added], **_view(app)}
