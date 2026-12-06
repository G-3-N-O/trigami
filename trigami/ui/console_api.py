"""GUI routes for opening the console on a phone (Settings > Phone and alerts). Making a pairing link is allowed
only from this computer's own window, or (build 67) from a device on the home network when the switch "Trust devices on my home
network" is on; the link itself never carries the long-lived token."""

from __future__ import annotations

from . import console_link, localaccess


def get_console(app, req):
    return 200, console_link.view(app)


def _audit(app, what: str, how: str) -> None:
    from ..audit import AuditLog
    from ..config import audit_log_path
    try:  # fixed words only: never the code or the address
        AuditLog(audit_log_path(app.home)).record(what, {"via": how}, verdict="allow", auto_allowed=False, confirmed=True)
    except Exception:
        pass


def post_pair(app, req):
    how = localaccess.require_local(app, "phone_console_pair", {})
    out = console_link.start_pairing(app)
    _audit(app, "phone_console_pair", how)
    return 200, out


def delete_pair(app, req):
    how = localaccess.require_local(app, "phone_console_pair_cancel", {})
    console_link.cancel_pairing(app)
    _audit(app, "phone_console_pair_cancel", how)
    return 200, console_link.view(app)
