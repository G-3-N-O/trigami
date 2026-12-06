"""GUI route for the Windows network block of the OS sandbox (ARCHITECTURE 1.23): one administrator
approval to set the block up or to take it away again. Nothing runs without `confirmed: true`."""

from __future__ import annotations

from .. import sandbox, sandbox_net
from ..cli import clean
from .store import ApiError, sandbox_status


def post_setup(app, req, body: dict):
    if body.get("confirmed") is not True:
        raise ApiError(400, "this needs confirmed: true (the app explains the administrator step first)")
    action = body.get("action")
    if action not in ("install", "remove"):
        raise ApiError(400, "action must be install or remove")
    if not sandbox_net.IS_WINDOWS:
        raise ApiError(400, "the network block is set up only on Windows (Linux needs nothing)")
    ok, message = sandbox_net.run_elevated(action)
    sandbox_net.forget_probe()
    mode = "block"
    try:
        from ..config import load_settings
        mode = load_settings(app.workspace, app.home, apply_braveheart=False).sandbox_network
    except Exception:
        pass
    return 200, {"ok": ok, "message": clean(message), "sandbox_status": sandbox_status(mode)}
