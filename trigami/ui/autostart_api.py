"""GUI routes for "Launch when I sign in" (build 67, item H). Turning it on or off changes what this computer does at
every sign-in, so POST is local-only (this computer's screen, or a trusted home-network device; build 73) and both
outcomes are audited. GET only reports."""

from __future__ import annotations

import socket
import threading
import time

from .. import autostart
from . import localaccess
from .mcp_api import _local_only
from .store import ApiError


def _backend(app):
    """Tests put a fake on the app (`app.autostart_backend`); otherwise the real one for this system."""
    return getattr(app, "autostart_backend", None) or autostart.default_backend()


def _audit(app, enabled: bool, *, verdict: str = "allow", reason: str = "") -> None:
    """Fixed words only: never a command line or a path."""
    from ..audit import AuditLog
    from ..config import audit_log_path
    try:
        AuditLog(audit_log_path(app.home)).record("autostart_set", {"enabled": bool(enabled)}, verdict=verdict,
                                                  auto_allowed=False, confirmed=True, reason=reason)
    except Exception:
        pass


_remote_cache: dict = {}  # {home: (time, status)}: the scheduled-task scan runs at most once a minute for a request from another device
_remote_lock = threading.Lock()
REMOTE_CACHE_S = 60.0
REMOTE_KEYS = ("supported", "enabled", "ours", "mode")


def _remote_status(app) -> dict:
    """Review L3: a device that is not this computer gets a short answer (no task names, no paths) from a scan done at most every 60 s."""
    key = str(app.home)
    now = time.monotonic()
    with _remote_lock:
        hit = _remote_cache.get(key)
        if hit and now - hit[0] < REMOTE_CACHE_S:
            return dict(hit[1])
    full = autostart.status(app.home, _backend(app))
    out = {k: full.get(k) for k in REMOTE_KEYS}
    out["existing"] = "another start entry" if full.get("existing") else ""
    with _remote_lock:
        _remote_cache[key] = (now, out)
    return dict(out)


def get_autostart(app, req):
    remote = not localaccess.shows_local(app, localaccess.strict("autostart", "status"))  # build 73: a trusted home device counts as this screen
    out = _remote_status(app) if remote else autostart.status(app.home, _backend(app))
    try:
        out["name"] = socket.gethostname()[:60]
    except OSError:
        out["name"] = ""
    out["local"] = not remote  # the page says "Turn this on at <name>." when it is not
    return 200, out


def post_autostart(app, req, body):
    enabled = body.get("enabled") if isinstance(body, dict) else None
    if not isinstance(enabled, bool):
        raise ApiError(400, "send {\"enabled\": true or false}")
    try:
        _local_only(app, "autostart_set", {"enabled": enabled})  # audits the refusal as mcp_autostart_set
    except ApiError:
        _audit(app, enabled, verdict="deny", reason="refused: not this computer's own screen")
        raise
    try:
        out = autostart.set(app.home, enabled, _backend(app))
    except autostart.AutostartError as exc:
        _audit(app, enabled, verdict="deny", reason="refused: " + ("already set" if "already" in exc.message else "not available"))
        raise ApiError(exc.status, exc.message) from None
    except OSError:
        _audit(app, enabled, verdict="deny", reason="the system refused the change")
        raise ApiError(500, "Windows would not let Trigami change its start-at-sign-in entry.") from None
    with _remote_lock:
        _remote_cache.clear()
    _audit(app, enabled)
    return 200, out
