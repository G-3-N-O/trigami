"""GUI routes for the files of the current project (build 73, item 135). Plug-in module: see PLUGIN_MODULES in api.py. Logic: trigami/runfiles.py.

GET /api/files/list                              the project's files, newest first: {root, items: [{path, name, size, mtime, open}], more, complete}
GET /api/files/download?path=<project-relative>&inline=0|1&project=<project id>
                                                 one regular file inside the project folder. Download by default; `inline=1` shows a PDF or a
                                                 picture in the tab (png, jpg, jpeg, gif, webp). HTML, SVG, scripts and everything else are
                                                 always a download. Every download is written to the audit log.

Both are reads with the same sign-in as the page (the server checks the cookie or token on every /api/ path first) and both are
open to a signed-in home-network device or paired phone (flag `remote_ok`): they only ever read files inside the project folder
that Trigami's own file rules allow. Nothing here is listed in a no-sign-in list."""

from __future__ import annotations

import re
from pathlib import Path

from .. import runfiles
from .projectfiles_api import _guard
from .store import ApiError

# Shown inline files get this extra header. A PDF or picture cannot run a script in the page's origin, and `sandbox` keeps even a
# disguised file from doing so. (If a browser's built-in PDF viewer refuses to draw a sandboxed PDF, set this to "" for PDFs only.)
INLINE_CSP = "sandbox"
_PROJECT_ID = re.compile(r"[0-9a-f]{12}")


def _audit(app, rel: str, size: int, *, verdict: str = "allow", reason: str = "") -> None:
    try:
        from ..audit import AuditLog
        from ..config import audit_log_path
        AuditLog(audit_log_path(app.home)).record("file_download", {"path": rel[:300], "bytes": size}, verdict=verdict, auto_allowed=True,
                                                  reason=reason)
    except Exception:
        pass


def get_list(app, req):
    guard = _guard(app)
    if guard is None:  # the protected-path list could not be built: show nothing rather than skip the check
        return 200, {"root": str(app.workspace), "items": [], "more": 0, "complete": False}
    return 200, runfiles.list_files(app.workspace, guard)


def _project_root(app, q):
    """Build 76 (item 142 c): the folder a download resolves against. No `project` parameter: the current project (as before). With
    one: that REGISTERED project's own folder, so an old run's link still works after a switch. A value that is not the id of a
    registered project gives None (refused); a client can never name a folder, only pick one of the person's own projects."""
    pid = q.get("project")
    if pid in (None, ""):
        return app.workspace
    if not isinstance(pid, str) or not _PROJECT_ID.fullmatch(pid):
        return None
    try:
        proj = app.projects.get(pid)
        return Path(str(proj["path"])) if proj else None
    except Exception:
        return None


def get_download(app, req):
    from .api import Raw
    q = req.query or {}
    rel = q.get("path", "")
    if not isinstance(rel, str) or not rel:
        raise ApiError(400, "path is required")
    guard = _guard(app)
    if guard is None:
        _audit(app, rel, 0, verdict="deny", reason="protected-path list unavailable")
        raise ApiError(404, "not found")
    root = _project_root(app, q)
    if root is None:
        _audit(app, rel, 0, verdict="deny", reason="unknown project")
        raise ApiError(404, "not found")
    target, why = runfiles.resolve(root, rel, guard)  # the same checks as ever (inside the root, guard, names), against the run's root
    if target is None:
        _audit(app, rel, 0, verdict="deny", reason=why)
        raise ApiError(404, "not found")  # the same plain answer for every refusal: the reason is in the audit log only
    try:
        dl = runfiles.open_download(target, root=root, guard=guard)
    except runfiles.RunFileError as exc:
        _audit(app, rel, 0, verdict="deny", reason=exc.message)
        raise ApiError(exc.status, exc.message) from None
    try:
        return _download_response(app, q, rel, target, dl, Raw)
    except BaseException:
        dl.close()  # anything that fails after the file is open must not leave the handle behind
        raise


def _download_response(app, q, rel, target, dl, Raw):
    streamed = dl.size > runfiles.STREAM_MIN  # a big file is sent in chunks; a small one is handed over whole
    data = dl.head
    if not streamed:
        data = dl.head + b"".join(dl.rest())
    name = target.name
    want_inline = str(q.get("inline", "0")) == "1"
    shown = runfiles.inline_type(name, data) if want_inline else ""
    from urllib.parse import quote
    disp = f"{'inline' if shown else 'attachment'}; filename=\"{runfiles.ascii_name(name)}\"; filename*=UTF-8''{quote(name, safe='')}"
    extra = {"Content-Disposition": disp, "X-Content-Type-Options": "nosniff"}
    if shown:
        if INLINE_CSP:
            extra["Content-Security-Policy"] = INLINE_CSP
        _audit(app, rel, dl.size, reason="shown")
        return Raw(200, data, shown, extra, dl.rest() if streamed else None, dl.size, dl.close if streamed else None)
    _audit(app, rel, dl.size)
    return Raw(200, data, "application/octet-stream", extra, dl.rest() if streamed else None, dl.size, dl.close if streamed else None)


ROUTES = [
    ("GET", "/api/files/list", get_list, ("remote_ok",)),
    ("GET", "/api/files/download", get_download, ("remote_ok",)),
]
