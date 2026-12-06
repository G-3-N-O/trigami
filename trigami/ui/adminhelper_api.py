"""GUI routes for the optional admin helper (build 38a, item 4d): its status, and installing or removing it (one Windows
prompt each). The prompt appears on this PC's screen, so install and remove are this computer's own window only (never a
phone), need `confirmed: true`, and run in the background while the page polls the status."""

from __future__ import annotations

import sys
import threading

from .. import adminhelper
from ..cli import clean
from .store import ApiError

_LOCK = threading.Lock()


def _deps(app):
    return getattr(app, "adminhelper_deps", None) or adminhelper.Deps()


def _supported(app) -> bool:
    return sys.platform == "win32" or getattr(app, "adminhelper_deps", None) is not None  # tests inject fakes


def _job(app) -> dict:
    job = getattr(app, "_adminhelper_job", None)
    if job is None:
        job = app._adminhelper_job = {"busy": "", "ok": None, "message": ""}
    return job


def _local_only(app) -> None:
    from . import localaccess  # strict: a Windows administrator prompt appears on this PC's screen (never the home-network switch)
    localaccess.require_local(app, localaccess.strict("adminhelper", "admin_helper"), {})


def get_status(app, req):
    deps = _deps(app)
    job = _job(app)
    supported = _supported(app)
    st = adminhelper.status(deps).as_dict() if supported else {
        "installed": False, "running": False, "version": "", "mine": False, "ready": False, "detail": "Windows only",
        "ids": list(adminhelper.ALLOWED_IDS)}
    with _LOCK:
        busy, ok, message = job["busy"], job["ok"], job["message"]
    pro = adminhelper.pro_available()  # open core: without Trigami Pro the row says so and offers no install
    return 200, {"supported": supported, "pro": pro, "pro_message": "" if pro else adminhelper.PRO_ONLY,
                 "available": bool(pro and supported and deps.source_exe()), "status": st, "busy": busy,
                 "last": {"ok": ok, "message": clean(message)} if ok is not None else None}


def _post(app, action: str, body: dict):
    _local_only(app)
    if body.get("confirmed") is not True:
        raise ApiError(400, "this needs confirmed: true (the app explains the Windows prompt first)")
    if not _supported(app):
        raise ApiError(400, "the admin helper is for Windows only")
    if action == "install" and not adminhelper.pro_available():  # removing is never gated (it works on every edition)
        raise ApiError(403, adminhelper.PRO_ONLY)
    deps = _deps(app)
    job = _job(app)
    with _LOCK:
        if job["busy"]:
            raise ApiError(409, "the admin helper is already being " + ("installed" if job["busy"] == "install" else "removed"))
        job.update(busy=action, ok=None, message="")

    def work() -> None:
        try:
            ok, msg = (adminhelper.install if action == "install" else adminhelper.remove)(deps)
        except Exception as e:  # never leave the page waiting
            ok, msg = False, f"unexpected error ({type(e).__name__})"
        with _LOCK:
            job.update(busy="", ok=bool(ok), message=msg or ("Installed." if action == "install" else "Removed."))
    t = threading.Thread(target=work, name="adminhelper-" + action, daemon=True)
    app._adminhelper_thread = t
    t.start()
    return 202, {"busy": action}


def post_install(app, req, body: dict):
    return _post(app, "install", body)


def post_remove(app, req, body: dict):
    return _post(app, "remove", body)
