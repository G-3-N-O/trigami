"""The one message every "this computer's own window only" refusal shows, so it says what to do (build 67: it also knows about the
switch "Trust devices on my home network")."""

from __future__ import annotations

import socket

# Where a phone is connected for approvals. The tap on the phone goes through the Telegram bridge (`PhoneBridge` in
# trigami/ui/phone.py), which is set up in Settings > Phone and alerts (tab id "phone"); opening the console on a phone by QR code
# is a different link and is not what approvals need. Build 67 (UI review 7): a refusal that needs it sends `goto: PHONE_GOTO`, and
# the page shows one button ("Open Phone and alerts") next to the list where the button was pressed.
PHONE_HINT = "Connect your phone's Telegram first (Settings > Phone and alerts)."
PHONE_GOTO = "phone"


def _name() -> str:
    try:
        return socket.gethostname() or "this computer"
    except OSError:
        return "this computer"


def home_hint(app) -> str:
    """One sentence for a refusal that has its own wording: how to turn the home-network switch on (empty when it is already on)."""
    from . import localaccess
    if localaccess.switch_on(app):
        return ""
    name = _name()
    return (f"If this device is on your home network, you can turn on Settings > Safety > Trust devices on my home network at {name} "
            "once, then do this from here.")


def refusal_message(app, what: str | None = None) -> str:
    """Why a request was refused (build 73: `what` is the exact name the call site produced; never "sit at" for what the switch covers).

    * `what` in `localaccess.STRICT_ALWAYS`: what it is and why it stays at this computer, whatever the switch says.
    * anything else, switch off: how to turn the home-network switch on once.
    * anything else, switch on: a read that is not for another device (GET), or a request that did not come from the home network
      (a proxy or another network)."""
    from . import console_link, localaccess
    name = _name()
    if what is not None and what in localaccess.STRICT_ALWAYS:
        return localaccess.STRICT_ALWAYS[what].format(name=name) + f" Do this from a browser on {name} itself."
    if what is None:  # a check that home-network trust never applies to (it is about this computer's own screen, or a phone's OK)
        return f"This can only be done from {name}'s own screen. Open this same page in a browser on {name} (same address and ?t= code)."
    if not localaccess.switch_on(app):
        return (f"This can only be done from {name}'s own screen. If this device is on your home network, you can turn on "
                f"Settings > Safety > Trust devices on my home network at {name} once, then do this from here.")
    if console_link.request_method() in ("GET", "HEAD") and (what is None or what not in localaccess.HOME_READS):
        return (f"This is only shown on {name}'s own screen, not on another device, even on your home network.")
    return (f"This can only be done from {name}'s own screen or from a device on the same home network. This request came "
            "through a proxy or from another network.")
