"""GUI routes for the project's instruction files and @ references (build 69, package B7). Plug-in module: see PLUGIN_MODULES in api.py.

GET  /api/projectfiles/list?q=<text>&limit=<n>   project files and folders for the @ popup (read-only; names only)
POST /api/projectfiles/resolve                   {"text"} -> {"chips": [...]}: what the @ references in a message would add
GET  /api/projectfiles/settings                  {"instructions": bool, "found": [...], "skipped": [...], "names": [...]}
PUT  /api/projectfiles/settings                  {"instructions": bool}: read the project's instruction files, yes or no

All of them are for this computer's own screen only (the default for a plug-in route): they read the project folder."""

from __future__ import annotations

from .. import projectfiles
from .store import ApiError

_GUARDS: dict = {}


def _guard(app):
    """The same protected-path list the run uses (config home, secrets), built once per home."""
    key = str(app.home)
    if key not in _GUARDS:
        try:
            from ..guard import HardDeny
            _GUARDS[key] = HardDeny.build(app.home, app.registry_path())
        except Exception:
            return None  # a failed build is not remembered (the next call tries again); callers that hand files out refuse on None
    return _GUARDS[key]


def get_list(app, req):
    q = str((req.query or {}).get("q") or "")[:200]
    try:
        limit = int((req.query or {}).get("limit") or projectfiles.LIST_LIMIT)
    except (TypeError, ValueError):
        limit = projectfiles.LIST_LIMIT
    rows = projectfiles.list_files(app.workspace, q, limit)
    guard = _guard(app)
    if guard is not None:
        rows = [r for r in rows if projectfiles.resolve_inside(app.workspace, r["path"], guard)[0] is not None]
    return 200, {"items": rows}


def post_resolve(app, req):
    body = req.body if isinstance(req.body, dict) else {}
    text = body.get("text")
    if not isinstance(text, str):
        raise ApiError(400, "send {\"text\": \"...\"}")
    rows = projectfiles.resolve_refs(text, app.workspace, _guard(app))
    return 200, {"chips": projectfiles.chips(rows)}


def get_settings(app, req):
    got = projectfiles.read_instruction_files(app.workspace, _guard(app))
    return 200, {"instructions": projectfiles.instructions_enabled(app.home, app.workspace),
                 "found": got["files"], "skipped": got["skipped"], "names": list(projectfiles.INSTRUCTION_FILES)}


def put_settings(app, req):
    body = req.body if isinstance(req.body, dict) else {}
    if not isinstance(body.get("instructions"), bool):
        raise ApiError(400, "send {\"instructions\": true} or {\"instructions\": false}")
    return 200, {"instructions": projectfiles.set_instructions_enabled(app.home, app.workspace, body["instructions"])}


ROUTES = [
    ("GET", r"/api/projectfiles/list", get_list),
    ("POST", r"/api/projectfiles/resolve", post_resolve),
    ("GET", r"/api/projectfiles/settings", get_settings),
    ("PUT", r"/api/projectfiles/settings", put_settings),
]
