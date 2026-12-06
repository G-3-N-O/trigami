"""Notification channels. Each has `enabled()`, `send(kind, title, link)` and `test()`.

* webpush: one encrypted message per subscribed device; a 404 or 410 from the push service removes the device.
* ntfy: a POST of the title to https://ntfy.sh/<topic>. ntfy.sh is a public service: anyone who learns the topic
  can read the messages, so the topic is random (128 bits) and the messages carry only a title.
* email: SMTP with STARTTLS (or SSL on port 465). The password is read from the OS secret store at send time.
* telegram: an adapter over the existing phone bridge. It keeps the run-end behavior exactly as it was (the runner
  still calls `phone.notify_text`); `send` therefore does nothing, and `test` is the bridge's own test message.

A payload never holds code, file contents, secrets or a model's words: a title built from the project name and a
status phrase, and a link of the form /#chat=<id>.
"""

from __future__ import annotations

import logging
import re
import secrets as _secrets
import smtplib
import ssl
from email.message import EmailMessage

from . import vault, webpush
from .webpush import NotifyError

log = logging.getLogger("trigami.notify")

NTFY_SERVER = "https://ntfy.sh"
NTFY_NOTE = ("ntfy.sh is a public service. Anyone who learns your topic name can read these messages, so keep it "
             "private. Messages hold only a short title, never your code or files.")
TOPIC_RE = re.compile(r"[A-Za-z0-9_-]{22,64}")
EMAIL_RE = re.compile(r"[^\s@<>,;\"']{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}")
HOST_RE = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")


def new_topic() -> str:
    """128 bits from the OS random source, URL-safe (22 characters)."""
    return "trigami-" + _secrets.token_urlsafe(16)


class WebPushChannel:
    name = "webpush"

    def __init__(self, notifier):
        self.n = notifier

    def enabled(self) -> bool:
        return bool(self.n.settings()["webpush"]["enabled"]) and bool(self.n.devices.all())

    def _key(self):
        if vault.store() is None:
            raise NotifyError("This computer has no secure place to keep the push key, so push notifications are not available here.")
        return self.n.vapid_key()

    def send(self, kind: str, title: str, link: str) -> dict:
        key = self._key()
        payload = webpush.payload_bytes(title, link)
        sub = self.n.settings()["webpush"].get("sub")
        sent = pruned = failed = 0
        for dev in self.n.devices.all():
            try:
                status = webpush.send(dev, payload, key, sub, self.n.transport)
            except NotifyError as exc:
                failed += 1
                log.warning("push to one device failed: %s", exc)
                continue
            if status in (404, 410):
                self.n.devices.remove(_did(dev))
                pruned += 1
            elif 200 <= status < 300:
                sent += 1
            else:
                failed += 1
                log.warning("push service answered %s", status)
        return {"sent": sent, "pruned": pruned, "failed": failed}

    def test(self) -> dict:
        if not self.n.devices.all():
            raise NotifyError("No device is subscribed yet. Open the Trigami address on your phone and tap Notify me.")
        r = self.send("test", "Trigami test: this is only a test", "/")
        if not r["sent"]:
            raise NotifyError("No device accepted the test message." + (" A device that is gone was removed." if r["pruned"] else ""))
        return {"message": f"Sent to {r['sent']} device{'s' if r['sent'] != 1 else ''}."}


def _did(dev: dict) -> str:
    from .devices import device_id
    return device_id(dev["endpoint"])


class NtfyChannel:
    name = "ntfy"

    def __init__(self, notifier):
        self.n = notifier

    def enabled(self) -> bool:
        s = self.n.settings()["ntfy"]
        return bool(s["enabled"]) and bool(TOPIC_RE.fullmatch(s.get("topic") or ""))

    def send(self, kind: str, title: str, link: str) -> dict:
        topic = self.n.settings()["ntfy"].get("topic") or ""
        if not TOPIC_RE.fullmatch(topic):
            raise NotifyError("ntfy has no topic yet.")
        # The title only: no link (it would be a path on this PC's address, useless on the public service).
        status = int(self.n.transport(f"{NTFY_SERVER}/{topic}", {"Title": "Trigami", "Content-Type": "text/plain; charset=utf-8"},
                                      title.encode("utf-8"), 15.0))
        if not 200 <= status < 300:
            raise NotifyError(f"ntfy answered {status}.")
        return {"sent": 1}

    def test(self) -> dict:
        if not TOPIC_RE.fullmatch(self.n.settings()["ntfy"].get("topic") or ""):
            raise NotifyError("Turn ntfy on first so it gets a topic.")
        self.send("test", "Trigami test: this is only a test", "/")
        return {"message": "Sent to ntfy."}


class EmailChannel:
    name = "email"

    def __init__(self, notifier):
        self.n = notifier

    def _cfg(self) -> dict:
        return self.n.settings()["email"]

    def enabled(self) -> bool:
        c = self._cfg()
        return bool(c["enabled"] and c.get("host") and c.get("from") and c.get("to"))

    def send(self, kind: str, title: str, link: str) -> dict:
        c = self._cfg()
        if not (c.get("host") and c.get("from") and c.get("to")):
            raise NotifyError("Email needs a server, a from address and a to address.")
        user = c.get("user") or ""
        password = vault.get(vault.SMTP_ACCOUNT) if user else ""
        port = int(c.get("port") or 587)
        use_ssl = port == 465
        tls = use_ssl or bool(c.get("starttls"))
        if user and not tls:
            raise NotifyError("Email sign-in needs STARTTLS or SSL, so the password is never sent in the clear.")
        if user and not password:
            raise NotifyError("Save the email password first.")
        msg = EmailMessage()
        msg["Subject"] = title
        msg["From"] = c["from"]
        msg["To"] = c["to"]
        msg.set_content(title + "\n\nOpen Trigami to see it.\n")
        smtp = self.n.smtp_factory(c["host"], port, use_ssl, 20.0)
        try:
            smtp.ehlo()
            if c.get("starttls") and not use_ssl:
                smtp.starttls(context=ssl.create_default_context())
                smtp.ehlo()
            if user:
                smtp.login(user, password)
            smtp.send_message(msg)
        except (smtplib.SMTPException, OSError) as exc:
            # Never put the exception text in the message: servers sometimes echo the login line back.
            raise NotifyError("The email server refused or could not be reached (" + type(exc).__name__ + ").") from None
        finally:
            try:
                smtp.quit()
            except Exception:
                pass
        return {"sent": 1}

    def test(self) -> dict:
        self.send("test", "Trigami test: this is only a test", "/")
        return {"message": "Test email sent."}


def default_smtp_factory(host: str, port: int, use_ssl: bool, timeout: float):
    if use_ssl:
        return smtplib.SMTP_SSL(host, port, timeout=timeout, context=ssl.create_default_context())
    return smtplib.SMTP(host, port, timeout=timeout)


class TelegramChannel:
    """Adapter over the existing phone bridge (trigami/ui/phone.py). It changes nothing about when Telegram speaks.
    Build 69: the replies to a task the owner started from Telegram (ui/telegram_api.py) are the bridge's own too, so this
    channel still sends nothing itself; `intake_enabled` only lets Settings say whether that switch is on."""

    name = "telegram"

    def __init__(self, notifier):
        self.n = notifier

    def _bridge(self):
        return getattr(self.n.app, "_phone", None)

    def enabled(self) -> bool:
        b = self._bridge()
        try:
            return bool(b is not None and b.active())
        except Exception:
            return False

    def intake_enabled(self) -> bool:
        b = self._bridge()
        try:
            return bool(b is not None and b.intake_on())
        except Exception:
            return False

    def send(self, kind: str, title: str, link: str) -> dict:
        return {"sent": 0}  # run-end and approval messages are the phone bridge's own, exactly as before

    def test(self) -> dict:
        b = self._bridge()
        if b is None:
            from ..ui.phone_api import bridge
            b = bridge(self.n.app)
        from ..ui.phone import PhoneError
        try:
            b.send_test()
        except PhoneError as exc:
            raise NotifyError(str(exc)) from None
        return {"message": "Test message sent to Telegram."}
