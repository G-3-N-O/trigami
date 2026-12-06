"""GUI routes for phone approvals (Settings > Phone and alerts; ARCHITECTURE 1.7). Everything that sets up,
changes or turns on the phone link is a local-only act: over a remote GUI it is refused, because
whoever could do it could send approvals to their own bot. Responses never carry the bot token."""

from __future__ import annotations

from ..cli import clean
from .mcp_api import _local_only
from .phone import PhoneBridge, PhoneError
from .store import ApiError


def bridge(app) -> PhoneBridge:
    with app.lock:
        if getattr(app, "_phone", None) is None:
            app._phone = PhoneBridge(app)
        return app._phone


def _audit(app, what: str, *, verdict: str = "allow") -> None:
    """Fixed words only: never a token, a code or a name."""
    from ..audit import AuditLog
    from ..config import audit_log_path
    try:
        AuditLog(audit_log_path(app.home)).record(f"phone_{what}", {}, verdict=verdict, auto_allowed=False, confirmed=True)
    except Exception:
        pass


def _run(app, what: str, fn):
    _local_only(app, f"phone_{what}", {})
    try:
        out = fn()
    except PhoneError as exc:
        _audit(app, what, verdict="deny")
        raise ApiError(400, clean(exc)) from None
    _audit(app, what)
    app.bus.publish("settings_changed", {"section": "phone"})
    return 200, out


def get_phone(app, req):
    return 200, bridge(app).view()


def put_token(app, req, body):
    return _run(app, "token", lambda: bridge(app).save_token(body.get("token")))


def put_phone(app, req, body):
    if not isinstance(body.get("enabled"), bool):
        raise ApiError(400, "enabled must be true or false")
    b = bridge(app)
    if body["enabled"]:  # turning it ON opens a way in from outside the home network: this computer's own screen only (STRICT_ALWAYS)
        return _run(app, "on", b.enable)
    return _run(app, "off", b.disable)


def post_pair_start(app, req):
    return _run(app, "pair_start", lambda: bridge(app).start_pairing())


def post_pair_confirm(app, req):
    return _run(app, "pair_confirm", lambda: bridge(app).confirm_pairing())


def delete_pair(app, req):
    def go():
        bridge(app).cancel_pairing()
        return bridge(app).view()
    return _run(app, "pair_cancel", go)


def post_test(app, req):
    return _run(app, "test", lambda: bridge(app).send_test())


def delete_phone(app, req):
    return _run(app, "forget", lambda: bridge(app).forget())
