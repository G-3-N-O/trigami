"""GUI routes for notifications (Settings > Phone and alerts, and the small subscribe page a phone opens).

Open to a paired remote device without Pro: the public key, listing/adding/removing push devices.
Local only (this PC's own window): changing settings and sending a test, because those decide where
notices go (an email server, a topic) and must not be reachable from another device. Responses never carry
a key, a password or a push endpoint."""

from __future__ import annotations

from ..cli import clean
from ..notify import Notifier, NotifyError
from .mcp_api import _local_only
from .store import ApiError
from .tscert import trusted_status


def notifier(app) -> Notifier:
    with app.lock:
        n = getattr(app, "notifier", None)
        if n is None:
            n = app.notifier = Notifier(app)
        return n


def trusted_url(app) -> str:
    """The Tailscale address with a real certificate ("" when there is none): the one a phone can use for push."""
    return trusted_status(app).get("url", "")


def _wrap(fn):
    try:
        return fn()
    except NotifyError as exc:
        raise ApiError(400, clean(exc)) from None


def get_vapid(app, req):
    return 200, _wrap(lambda: {"key": notifier(app).vapid_public()})


def get_devices(app, req):
    return 200, {"devices": notifier(app).devices.listing(), "trusted_url": trusted_url(app)}


def post_device(app, req, body):
    keys = body.get("keys") if isinstance(body.get("keys"), dict) else body  # PushSubscription.toJSON() or flat
    dev = _wrap(lambda: notifier(app).devices.add(body.get("endpoint"), keys.get("p256dh"), keys.get("auth"), body.get("label")))
    app.bus.publish("settings_changed", {"section": "notify"})
    return 200, {"device": dev, "devices": notifier(app).devices.listing()}


def delete_device(app, req, did):
    if not notifier(app).devices.remove(did):
        raise ApiError(404, "no such device")
    app.bus.publish("settings_changed", {"section": "notify"})
    return 200, {"devices": notifier(app).devices.listing()}


def get_settings(app, req):
    _local_only(app, "notify_settings_view", {})  # the ntfy topic is a read key: not for another device
    return 200, notifier(app).view()


def post_settings(app, req, body):
    _local_only(app, "notify_settings", {})
    n = notifier(app)
    if isinstance(body, dict) and n.email_redirect(body):
        _local_only(app, "notify_email_redirect", {})  # a saved password must not be sent to a server a home device just named
    # the answer carries the ntfy topic only where the topic may be shown at all (it works like a password for alerts)
    from . import localaccess
    secret = localaccess.acts_as_local(app, localaccess.strict("mcp", "notify_settings_view"))
    out = _wrap(lambda: n.update_settings(body, secret=secret))
    app.bus.publish("settings_changed", {"section": "notify"})
    return 200, out


def post_test(app, req, channel):
    _local_only(app, "notify_test", {})
    if channel not in ("webpush", "ntfy", "email", "telegram"):
        raise ApiError(404, "no such channel")
    return 200, _wrap(lambda: notifier(app).test(channel))
