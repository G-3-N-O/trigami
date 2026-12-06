"""GUI routes for model sharing (docs/GUI_API.md, "Sharing and pairing"). Thin wrappers over
trigami.share; every answer is plain text for the screen. The share listener started here is NOT
the GUI server: it has its own port, its own certificate and its own device tokens, and it can only
answer model questions (ARCHITECTURE 1.24)."""

from __future__ import annotations

import json
import socket
from pathlib import Path

from ..cli import clean
from ..registry import default_registry_path
from .store import ApiError


def _need_extra():
    try:
        import cryptography  # noqa: F401
        import spake2  # noqa: F401
    except ImportError:
        raise ApiError(400, "Sharing needs the optional extra. Install it with: pip install \"trigami[share]\"") from None


def share_host(app):
    with app.lock:
        if getattr(app, "_share_host", None) is None:
            from ..share.host import ShareHost
            app._share_host = ShareHost(app.home)
        return app._share_host


def _share_error(exc) -> ApiError:
    return ApiError(400, clean(exc))


def available() -> bool:
    try:
        import cryptography  # noqa: F401
        import spake2  # noqa: F401
        return True
    except ImportError:
        return False


def get_share(app, req):
    host = share_host(app)
    out = host.view()
    reg, _e, _p = app.registry()
    from ..share.host import check_shareable
    from ..share.store import ShareError
    options = []
    for e in reg.values():
        try:
            check_shareable(e)
            options.append(e.name)
        except ShareError:
            continue
    out["models"] = options
    out["available"] = available()
    out["default_label"] = socket.gethostname().split(".")[0].upper()[:40]
    return 200, out


def _audit_share(app, patch: dict, *, verdict: str, confirmed: bool, reason: str = "") -> None:
    from ..audit import AuditLog
    from ..config import audit_log_path
    args = {k: (json.dumps(v) if isinstance(v, list) else v) for k, v in patch.items()}
    AuditLog(audit_log_path(app.home)).record("share_config", args, verdict=verdict, auto_allowed=False,
                                              confirmed=confirmed, reason=reason)


def put_share(app, req, body):
    """Save sharing settings. Changing a start or stop command (a program this computer will run) is
    refused when the GUI listens beyond this computer, and otherwise needs `confirmed: true` (the
    screen asks the owner to type a word first). Every change is written to the audit log."""
    from ..share.store import ShareError, check_config
    host = share_host(app)
    if not isinstance(body, dict):
        raise ApiError(400, "settings must be an object")
    body = dict(body)
    confirmed = body.pop("confirmed", None) is True
    try:
        patch = check_config(body)
    except ShareError as exc:
        raise _share_error(exc) from None
    current = host.store.config()
    changed = {k: v for k, v in patch.items() if current.get(k) != v}
    if any(k.startswith("wake_") for k in changed):
        from . import localaccess  # per request: this computer's own screen is local whatever the bind address (strict)
        what = localaccess.strict("share", "share_wake")
        if not localaccess.acts_as_local(app, what):
            _audit_share(app, changed, verdict="deny", confirmed=False, reason="wake command change over a remote GUI")
            from .localonly import refusal_message  # build 73: the same words as every other refusal (names the home-network switch)
            raise ApiError(403, "The start and stop commands: " + refusal_message(app, what))
        if not confirmed:
            _audit_share(app, changed, verdict="deny", confirmed=False, reason="wake command change not confirmed")
            raise ApiError(400, "Changing the start or stop command needs your confirmation.")
    try:
        host.store.save_config(patch)
    except ShareError as exc:
        raise _share_error(exc) from None
    if changed:
        _audit_share(app, changed, verdict="allow", confirmed=confirmed)
    if "idle_minutes" in patch:
        host.set_idle_minutes(patch["idle_minutes"])  # a running share follows at once
    return get_share(app, req)


def post_share_start(app, req):
    _need_extra()
    from ..share.store import ShareError
    host = share_host(app)
    cfg = host.store.config()
    reg, _e, _p = app.registry()
    entry = reg.get(cfg.get("model", ""))
    if entry is None:
        raise ApiError(400, "Choose the model to share first.")
    if not cfg["bind"]:
        raise ApiError(400, "Choose the address to listen on first.")
    label = cfg.get("label") or socket.gethostname().split(".")[0].upper()[:40]
    try:
        host.start(entry, label=label, binds=cfg["bind"], port=cfg["port"], wake_start=cfg["wake_start"],
                   wake_stop=cfg["wake_stop"], idle_minutes=cfg["idle_minutes"])
        host.service.pairing.show_code()
    except ShareError as exc:
        raise _share_error(exc) from None
    return get_share(app, req)


def post_share_stop(app, req):
    share_host(app).stop()
    return get_share(app, req)


def post_share_code(app, req):
    host = share_host(app)
    if host.service is None:
        raise ApiError(400, "Start sharing first.")
    from ..share.pairing import PairingError
    try:
        host.service.pairing.show_code()
    except PairingError as exc:
        raise ApiError(429, exc.message) from None
    return get_share(app, req)


def delete_device(app, req, device_id):
    if not share_host(app).store.unpair(device_id):
        raise ApiError(404, "unknown device")
    return get_share(app, req)


# ---- the other computers' side -------------------------------------------------------------------
def get_pair_hosts(app, req):
    from ..share.discovery import DiscoveryUnavailable, find_hosts
    try:
        return 200, {"available": True, "hosts": [
            {"name": clean(h["name"])[:60], "address": h["address"], "port": h["port"]} for h in find_hosts()]}
    except DiscoveryUnavailable as exc:
        return 200, {"available": False, "hosts": [], "message": clean(exc)}


def post_pair(app, req, body):
    _need_extra()
    from ..share.client import register_pairing, test_connection
    from ..share.pairing import PairError, client_pair
    from ..share.store import DEFAULT_PORT, ShareError
    from ..share.store import check_host
    try:
        host = check_host(body.get("host", ""))
    except ShareError as exc:
        raise _share_error(exc) from None
    port = body.get("port", DEFAULT_PORT)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ApiError(400, "The port must be a number from 1 to 65535.")
    name = body.get("name") or None
    if name is not None and not isinstance(name, str):
        raise ApiError(400, "name must be text")
    try:
        result = client_pair(host, port, str(body.get("code", "")), socket.gethostname().split(".")[0].upper())
    except PairError as exc:
        raise ApiError(400, clean(exc)) from None
    path = app.registry_path()
    if path is None:
        path = Path(app.models_arg) if app.models_arg else default_registry_path()
    try:
        key = register_pairing(result, host=host, port=port, models_path=path, name=name)
    except ShareError as exc:
        raise _share_error(exc) from None
    app.set_registry_path(path)
    if app.model is None:
        app.model = key
    app.bus.publish("settings_changed", {"section": "models"})
    reg, _e, _p = app.registry()
    test = test_connection(reg[key]) if key in reg else {"ok": False, "detail": "The model was not added."}
    return 200, {"ok": True, "model": key, "host_name": result.host_name,
                 "fingerprint": _prefix(result.fingerprint), "test": test}


def _prefix(fp: bytes) -> str:
    from ..share.certs import fingerprint_prefix
    return fingerprint_prefix(fp)


def get_pair_status(app, req, model):
    reg, _e, _p = app.registry()
    entry = reg.get(model)
    if entry is None or not entry.pair:
        raise ApiError(404, "that model is not on another computer")
    from ..share.client import remote_status
    return 200, remote_status(entry)
