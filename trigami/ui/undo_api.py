"""GUI routes for undoing a chat run (build 69, package B3). Plug-in module: see PLUGIN_MODULES in api.py.

GET  /api/undo/last?chat=<id>   what the chat's last run changed (the page asks this to decide whether to show "Undo")
GET  /api/undo/changes?run=<id> the same for one run
GET  /api/undo/diff?run=<id>[&path=<file>]   a plain diff of each file against how the run found it
POST /api/undo/run   {"run": id, "also_later": false}              undo every change of the run
POST /api/undo/file  {"run": id, "path": "a/b.txt", "also_later": false}   undo one file

Every route is local-only (no remote_ok): a phone or another device can neither read a diff nor restore files. The folder is always the
one the page is showing (app.workspace); a run saved for another folder is refused. Remote machines' files are not covered."""

from __future__ import annotations

import re

from .. import undo
from .store import ApiError

_CHAT_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
NOT_COVERED = "Files on other machines (remote work) and files outside this project folder are not covered."


def _run_arg(raw) -> str:
    run = str(raw or "").strip()
    if not undo.RUN_ID.fullmatch(run):
        raise ApiError(400, "that run id is not valid")
    return run


def _root(app):
    return app.workspace


def _busy(app) -> None:
    if getattr(app, "run_id", None) is not None:
        raise ApiError(409, "Wait for the task that is running to finish (or cancel it) before you undo.")


def _view(app, run: str) -> dict:
    info = undo.list_changes(_root(app), run)
    if info is None:
        return {"run": run, "files": [], "note": NOT_COVERED}
    info["note"] = NOT_COVERED
    return info


def get_last(app, req):
    chat = str((req.query or {}).get("chat") or "").strip()
    if chat and not _CHAT_ID.fullmatch(chat):
        raise ApiError(400, "that chat id is not valid")
    run = ""
    try:
        rec = app.chats.get(chat) if chat else app.chats.record
        turns = (rec or {}).get("turns") or []
        if turns:
            run = str(turns[-1].get("run_id") or "")
    except Exception:
        run = ""
    if not run or not undo.RUN_ID.fullmatch(run):
        return 200, {"run": "", "files": [], "note": NOT_COVERED}
    return 200, _view(app, run)


def get_changes(app, req):
    return 200, _view(app, _run_arg((req.query or {}).get("run")))


def get_diff(app, req):
    q = req.query or {}
    run = _run_arg(q.get("run"))
    path = str(q.get("path") or "") or None
    out = undo.show_diff(_root(app), run, path)
    if out is None:
        raise ApiError(404, "there is nothing saved for that run")
    return 200, out


def _body(req) -> dict:
    return req.body if isinstance(req.body, dict) else {}


def post_run(app, req):
    b = _body(req)
    _busy(app)
    try:
        return 200, undo.undo_run(_root(app), _run_arg(b.get("run")), None, b.get("also_later") is True)
    except undo.UndoError as exc:
        raise ApiError(409, str(exc)) from None


def post_file(app, req):
    b = _body(req)
    path = b.get("path")
    if not isinstance(path, str) or not path:
        raise ApiError(400, "send the file as {\"path\": \"folder/name.txt\"}")
    _busy(app)
    try:
        return 200, undo.undo_run(_root(app), _run_arg(b.get("run")), [path], b.get("also_later") is True)
    except undo.UndoError as exc:
        raise ApiError(409, str(exc)) from None


ROUTES = [
    ("GET", r"/api/undo/last", get_last),
    ("GET", r"/api/undo/changes", get_changes),
    ("GET", r"/api/undo/diff", get_diff),
    ("POST", r"/api/undo/run", post_run),
    ("POST", r"/api/undo/file", post_file),
]
