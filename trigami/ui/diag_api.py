"""Routes for build 69 package A6: the Detailed logging switch, the problem report, and the warm-up when the chat page opens.
A plug-in module (loaded by the route loader in api.py): ROUTES below. Every route is local-only (this computer's own screen, never the
home-network switch) except the warm-up, which is `remote_ok` because it sits beside `/api/model/wake`, which a page on a phone already
uses; it is still token-gated and behind the Pro gate, and it can only warm the model the registry already names, on rules in
`providers.waking.warm_eligible`.

  GET  /api/diag/state              {detailed_logging, log_bytes}
  POST /api/diag/logging            {on: bool}                       the switch
  POST /api/diag/report/prepare     builds the report in memory; returns {id, files: [{name, bytes, what}], total_bytes}
  GET  /api/diag/report/view        ?id=&name=   one file of the prepared report as text
  GET  /api/diag/report/file        ?id=         the zip of the prepared report (the exact bytes the person saw listed)
  POST /api/diag/warm               {model?}     one-word request so a cold model loads now (own hardware only)
"""

from __future__ import annotations

import threading

from .. import diaglive, diaglog, problem_report, redact
from . import state as _state
from .store import ApiError

_seen = {"app": None}
_cap_lock = threading.Lock()


def capture(app) -> None:
    """Remember this app's event bus, config home and token (the hooks run with no app in hand). Cheap after the first time."""
    if _seen["app"] is app:
        return
    with _cap_lock:
        if _seen["app"] is app:
            return
        _seen["app"] = app
        try:
            diaglive.set_bus(app.bus.publish)
            diaglog.configure(app.home)
            redact.register(getattr(app, "token", ""))
            try:
                redact.register(app.config.auth_token())   # the saved sign-in token in gui.json
            except Exception:
                pass
        except Exception:
            pass


def _snapshot(app):
    capture(app)
    return {"detailed_logging": diaglog.enabled()}


try:
    _state.add_snapshot_extra("diag", _snapshot)
except Exception:  # a duplicate key on a re-import: the first registration stays
    pass
diaglog.register_hooks()
diaglive.register_hooks()


def _log_bytes(home) -> int:
    total = 0
    for p in diaglog.log_files(home):
        try:
            total += p.stat().st_size
        except OSError:
            pass
    return total


def get_state(app, req):
    capture(app)
    return 200, {"detailed_logging": diaglog.enabled(), "log_bytes": _log_bytes(app.home)}


def post_logging(app, req):
    capture(app)
    body = req.body if isinstance(req.body, dict) else {}
    if not isinstance(body.get("on"), bool):
        raise ApiError(400, "on must be true or false")
    try:
        diaglog.set_enabled(app.home, body["on"])
    except OSError:
        raise ApiError(500, "Could not save the switch.")
    return 200, {"detailed_logging": diaglog.enabled(), "log_bytes": _log_bytes(app.home)}


def post_prepare(app, req):
    capture(app)
    reg = None
    try:
        reg, _err, _path = app.registry()
    except Exception:
        reg = None
    try:
        return 200, problem_report.prepare(app.home, reg)
    except OSError:
        raise ApiError(500, "Could not build the report.")


def get_view(app, req):
    q = getattr(req, "query", {}) or {}
    text = problem_report.file_text(str(q.get("id", "")), str(q.get("name", "")))
    if text is None:
        raise ApiError(404, "That report is no longer ready. Prepare it again.")
    return 200, {"name": str(q.get("name", "")), "text": text}


def get_file(app, req):
    q = getattr(req, "query", {}) or {}
    data = problem_report.zip_bytes(str(q.get("id", "")))
    if data is None:
        raise ApiError(404, "That report is no longer ready. Prepare it again.")
    from .api import Raw
    return Raw(200, data, "application/zip", {"Content-Disposition": 'attachment; filename="trigami-problem-report.zip"'})


def post_warm(app, req):
    """Item 68. Starts at most one one-word request, in the background, and answers at once."""
    capture(app)
    body = req.body if isinstance(req.body, dict) else {}
    reg, _err, _path = app.registry()
    name = body.get("model") if isinstance(body.get("model"), str) and body.get("model") else app.model
    entry = reg.get(name) if name else None
    from ..providers import waking
    try:
        busy = bool(app.runner.running())
    except Exception:
        busy = False
    busy = busy or bool(getattr(app.runner, "team_job_active", False))  # build 127: no warm-up beside a team job

    def last_answer(key):
        try:
            from .. import agent
            return agent._LAST_ANSWER.get(key)
        except Exception:
            return None
    return 200, waking.warm_up(entry, app.home, busy=busy, last_answer=last_answer)


ROUTES = [
    ("GET", r"/api/diag/state", get_state),
    ("POST", r"/api/diag/logging", post_logging),
    ("POST", r"/api/diag/report/prepare", post_prepare),
    ("GET", r"/api/diag/report/view", get_view),
    ("GET", r"/api/diag/report/file", get_file),
    ("POST", r"/api/diag/warm", post_warm, ("remote_ok",)),
]
