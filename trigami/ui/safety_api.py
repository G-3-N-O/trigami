"""GET and POST /api/safety/home_trust: the switch "Trust devices on my home network" (build 67, design section A).

GET  -> {"name": this computer's name, "enabled": bool, "local": this request is this computer's own screen, "home": this request qualifies as the home network}
POST {"enabled": bool}: ON needs this computer's own screen (strict, never home-network trust); OFF is allowed from anywhere. Both are
audited with how the request was seen (screen, home or remote) and tell the pages with the bus event settings_changed {"section": "safety"}.
"""

from __future__ import annotations

import socket

from .. import home_trust
from . import console_link, localaccess
from .mcp_api import _local_only
from .store import ApiError


def _audit(app, enabled: bool, how: str) -> None:
    try:
        from ..audit import AuditLog
        from ..config import audit_log_path
        AuditLog(audit_log_path(app.home)).record("safety_home_trust", {"enabled": enabled, "via": how}, verdict="allow", auto_allowed=False, confirmed=True)
    except Exception:
        pass


def _computer_name() -> str:
    try:
        return socket.gethostname()[:60]
    except OSError:
        return ""


def get_home_trust(app, req):
    return 200, {"enabled": home_trust.get(app.home), "local": not localaccess.physically_remote(app),
                 "home": console_link.request_on_home_network(), "name": _computer_name()}


def post_home_trust(app, req, b: dict):
    on = b.get("enabled")
    if not isinstance(on, bool):
        raise ApiError(400, "enabled must be true or false")
    if on:
        _local_only(app, "home_trust_on", {"enabled": True})  # giving more reach: this computer's own screen only
    how = "screen" if not localaccess.physically_remote(app) else ("home" if console_link.request_on_home_network() else "remote")
    if on != home_trust.get(app.home):
        home_trust.set(app.home, on)
    _audit(app, on, how)
    app.bus.publish("settings_changed", {"section": "safety"})
    return 200, {"enabled": home_trust.get(app.home), "local": how == "screen", "home": console_link.request_on_home_network()}
