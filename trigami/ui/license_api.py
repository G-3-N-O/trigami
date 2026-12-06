"""GUI routes for Settings > About (docs/LICENSING.md). Reading the status is open; changing it (activate, trial,
deactivate) is a local-only act, like the other account-level settings, and goes to the audit log with fixed
words only (never a key). Responses never carry the license key or the activation token, only its last six
characters."""

from __future__ import annotations

from ..cli import clean
from ..licensing import LicenseError, LicenseManager
from ..licensing import current as _installed
from .mcp_api import _local_only
from .store import ApiError


def _mgr(app) -> LicenseManager:
    m = _installed()
    if m is not None:
        return m
    with app.lock:
        if getattr(app, "_license", None) is None:
            app._license = LicenseManager(app.home)
        return app._license


def _audit(app, what: str, *, verdict: str = "allow") -> None:
    from ..audit import AuditLog
    from ..config import audit_log_path
    try:
        AuditLog(audit_log_path(app.home)).record(f"license_{what}", {}, verdict=verdict, auto_allowed=False, confirmed=True)
    except Exception:
        pass


def get_license(app, req):
    return 200, _mgr(app).snapshot()


def _act(app, what: str, fn):
    _local_only(app, f"license_{what}", {})
    try:
        out = fn()
    except LicenseError as exc:
        _audit(app, what, verdict="deny")
        if exc.code == "limit_reached":  # not an error page: the screen lists the PCs so one can be removed
            return 200, {"ok": False, "error": exc.code, "message": clean(exc), "machines": exc.detail.get("machines") or {}}
        raise ApiError(409 if exc.code in ("limit_reached", "already") else 400, clean(exc)) from None
    _audit(app, what)
    app.bus.publish("settings_changed", {"section": "license"})
    return 200, {"ok": True, **out}


def post_activate(app, req, body):
    code = body.get("code") if isinstance(body, dict) else None
    if not isinstance(code, str) or not code.strip():
        raise ApiError(400, "Paste your license key first.")
    return _act(app, "activate", lambda: _mgr(app).activate(code))


def post_trial(app, req):
    return _act(app, "trial", lambda: _mgr(app).start_trial())


def post_check(app, req):
    return _act(app, "check", lambda: _mgr(app).refresh(force=True))


def post_deactivate(app, req, body):
    body = body if isinstance(body, dict) else {}
    target, code = body.get("target", ""), body.get("code", "")
    if not isinstance(target, str) or not isinstance(code, str):
        raise ApiError(400, "target and code must be text")
    return _act(app, "deactivate", lambda: _mgr(app).deactivate(target, code))
