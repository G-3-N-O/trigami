"""The Notifier: one place that turns "a run ended" or "a card needs your OK" into a short notice.

* In the app: always, as an SSE bus event `notice` {kind, title, chat, run}. Free for everyone.
* Outside the app: the enabled channels (web push, ntfy, email), sent from one worker thread so a run thread
  never waits on a network call. Telegram keeps its own existing behavior (see channels.TelegramChannel).
* The text is built here from the project name and a fixed status phrase only. A model's words, file contents,
  commands and secrets never reach a channel.
"""

from __future__ import annotations

import logging
import queue
import re
import secrets
import threading
import time
import unicodedata

from .. import pending_signal
from . import channels as ch, vault, webpush
from .devices import DeviceStore
from .webpush import NotifyError

log = logging.getLogger("trigami.notify")

SECTION = "notify"
KINDS = ("run_finished", "run_needs_you", "run_failed", "run_stopped", "approval", "approval_waiting", "job_grew")
CHANNELS = ("webpush", "ntfy", "email", "telegram")
_STATE_KIND = {"finished": "run_finished", "needs_you": "run_needs_you", "stopped": "run_stopped", "failed": "run_failed"}
_STATE_WORDS = {"run_finished": "Finished", "run_needs_you": "Done, needs you", "run_stopped": "Stopped",
                "run_failed": "Failed", "approval": "needs your OK", "job_grew": "A job got more room"}
JOB_GREW = "job_grew"  # build 79 (NEXT_BUILD 198): a job's step and time limits were raised for the first time
WAITING = "approval_waiting"  # build 67: lessons or skills wait for the user's OK
WAITING_LINK = "/#wisdom"  # a path only: the page resolves it against its own address; never a token or a code
WAITING_WINDOW_S = 60.0  # the first waiting item starts a window; everything saved in it is one notice
WAITING_GAP_S = 600.0  # at most one waiting notice per 10 minutes (counted for this kind only: no other kind has a limit)
_FAILED = {"tests_failed", "provider_error", "parse_failed", "context_overflow"}
_CHAT_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
MAX_PROJECT = 40

DEFAULTS = {
    "webpush": {"enabled": True, "sub": webpush.DEFAULT_SUB},
    "ntfy": {"enabled": False, "topic": ""},
    "email": {"enabled": False, "host": "", "port": 587, "starttls": True, "user": "", "from": "", "to": ""},
    "kinds": {WAITING: True, JOB_GREW: True},  # build 67: a saved config without this section reads as ON for every channel that is set up
}


def clean_project(name: object) -> str:
    s = "".join(c if unicodedata.category(c)[0] not in "CZ" or c == " " else " " for c in str(name or ""))
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > MAX_PROJECT:
        s = s[:MAX_PROJECT - 1].rstrip() + "…"
    return s or "Trigami"


def make_title(project: object, kind: str) -> str:
    return f"{clean_project(project)}: {_STATE_WORDS[kind]}"


def kind_for(summary: dict) -> str | None:
    """The notice kind for a finished run, or None when nobody needs telling (the user canceled it)."""
    status = str(summary.get("status", ""))
    if status == "canceled":
        return None
    card = summary.get("card")
    state = card.get("state") if isinstance(card, dict) else None
    if state in _STATE_KIND:
        return _STATE_KIND[state]
    if status == "done":
        return "run_finished"
    return "run_failed" if status in _FAILED else "run_stopped"


def waiting_title(lessons: int, skills: int) -> str:
    """"1 lesson waits for your OK", "2 lessons and 1 skill wait for your OK". Counts only: no lesson or skill text, name or id."""
    parts = []
    if lessons:
        parts.append(f"{lessons} lesson{'s' if lessons != 1 else ''}")
    if skills:
        parts.append(f"{skills} skill{'s' if skills != 1 else ''}")
    return f"{' and '.join(parts)} {'waits' if lessons + skills == 1 else 'wait'} for your OK"


# Build 69 (item 83): a new ntfy topic is typed on a phone by a person who may have to read it out, so its random part uses no
# look-alike characters: no 0 or o, 1 or l or i. 26 characters of a 31-letter alphabet is about 128.8 bits, the same strength as
# the 22 URL-safe characters it replaces. The "trigami-" prefix is not part of the random part. Topics already saved are kept.
TOPIC_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
TOPIC_RANDOM_CHARS = 26


def new_topic() -> str:
    return "trigami-" + "".join(secrets.choice(TOPIC_ALPHABET) for _ in range(TOPIC_RANDOM_CHARS))


def ntfy_app_link(topic: str) -> str:
    """The link that opens the ntfy Android app on a topic and subscribes to it: ntfy://<host>/<topic>. Source:
    https://docs.ntfy.sh/subscribe/phone/ ("Directly opens the Android app detail view for the given topic and server.
    Subscribes to the topic if not already subscribed."). It works in the Android app only; a plain https address opens a
    browser, which is why the QR code carries this link and the https address stays under it as the fallback."""
    from urllib.parse import urlsplit
    return "ntfy://" + urlsplit(ch.NTFY_SERVER).netloc + "/" + topic


def link_for(chat_id: object) -> str:
    return f"/#chat={chat_id}" if isinstance(chat_id, str) and _CHAT_RE.fullmatch(chat_id) else "/"


def _trusted(app) -> dict:
    try:
        from ..ui.tscert import trusted_status
        return trusted_status(app)
    except Exception:
        return {"state": "off", "url": "", "line": "", "reason": ""}


def known_address(app) -> str:
    """The address a phone or another computer would use to open Trigami, or "" when none is known. Read-only and quick: it
    reads the saved `phone_url`, the trusted Tailscale name and the bind address, and never asks Tailscale or changes the
    Host allowlist (console_link.address does both). Only scheme, host and port: never a path, a code or a token."""
    try:
        from urllib.parse import urlsplit
        from ..ui.server import is_loopback_host
        url = app.config.load().get("phone_url")
        if isinstance(url, str) and url.startswith("https://") and urlsplit(url).hostname:
            return f"https://{urlsplit(url).netloc}"
        tc = getattr(app, "tailscale_cert", None)
        trusted = tc.status().get("url", "") if tc is not None else ""
        if isinstance(trusted, str) and trusted.startswith("https://") and urlsplit(trusted).hostname:
            return f"https://{urlsplit(trusted).netloc}"
        bind = str(getattr(app, "bind_host", "127.0.0.1"))
        port = int(getattr(app, "port", 0) or 0)
        if port > 0 and not is_loopback_host(bind) and bind not in ("0.0.0.0", "::"):
            scheme = "https" if getattr(app, "tls_info", None) is not None else "http"
            return f"{scheme}://[{bind}]:{port}" if ":" in bind else f"{scheme}://{bind}:{port}"
    except Exception:
        pass
    return ""


def email_body(title: str, kind: str, link: str, base: str) -> str:
    """The text of a notice email. With a known address it holds a link to the page (a path such as /#wisdom is added to the
    address); without one it says where to look, in plain words."""
    path = link if isinstance(link, str) and link.startswith("/") and len(link) <= 120 and not re.search(r"\s", link) else "/"
    if base:
        return f"{title}\n\nOpen Trigami: {base}{path}\n"
    if kind == WAITING:
        return f"{title}\n\nOpen Trigami on your computer and choose Wisdom. The waiting items are at the top.\n"
    return title + "\n\nOpen Trigami to see it.\n"


class _ThroughEmail:
    """Stands in for the notifier inside the email channel: same settings and transport, but the SMTP object it hands out puts
    this channel's own body text into the message just before it is sent. The factory is looked up at send time."""

    def __init__(self, notifier, channel) -> None:
        self._n = notifier
        self._channel = channel

    def __getattr__(self, name):
        return getattr(self._n, name)

    def smtp_factory(self, *args):
        smtp = self._n.smtp_factory(*args)
        text = getattr(self._channel._local, "body", None)
        return _BodySmtp(smtp, text) if text else smtp


class _BodySmtp:
    def __init__(self, smtp, text: str) -> None:
        self._smtp, self._text = smtp, text

    def __getattr__(self, name):
        return getattr(self._smtp, name)

    def send_message(self, msg, *a, **kw):
        msg.set_content(self._text)
        return self._smtp.send_message(msg, *a, **kw)


class LinkedEmailChannel(ch.EmailChannel):
    """The email channel with a better body (build 69, item 50): a link when the address is known. channels.py is untouched."""

    def __init__(self, notifier) -> None:
        self._local = threading.local()
        super().__init__(_ThroughEmail(notifier, self))

    def send(self, kind: str, title: str, link: str) -> dict:
        self._local.body = email_body(title, kind, link, known_address(self.n._n.app))
        try:
            return super().send(kind, title, link)
        finally:
            self._local.body = None


class _HeadlessApp:
    """Build 82 (NEXT_BUILD 200): what a Notifier needs from an app, for a process with no window (the MCP worker): the saved
    GUI config of the same home, a bus that does nothing, no phone, no broker."""

    def __init__(self, home) -> None:
        from ..ui.store import GuiConfig
        self.home = home
        self.config = GuiConfig(home)
        self.bus = self
        self.broker = None
        self._phone = None

    def publish(self, *a, **kw) -> None:
        return None


def headless_notifier(home, **kw) -> "Notifier":
    """A Notifier for a process without the app window. It sends on the channels that are set up in the saved notification
    settings (web push, ntfy, email), synchronously, so the process cannot end before the notice is out. Callers use it for
    `job_grew` only."""
    kw.setdefault("synchronous", True)
    return Notifier(_HeadlessApp(home), **kw)


class Notifier:
    def __init__(self, app, *, transport=None, smtp_factory=None, synchronous: bool = False, clock=time.monotonic):
        self.app = app
        self._clock = clock
        self._waiting: dict[str, set] = {"lesson": set(), "skill": set()}
        self._timer: threading.Timer | None = None
        self._last_waiting: float | None = None
        self._unsub = None
        self.transport = transport or webpush.http_post
        self.smtp_factory = smtp_factory or ch.default_smtp_factory
        self.devices = DeviceStore(app.home)
        self.synchronous = synchronous
        self._lock = threading.RLock()
        self._vapid = None
        self._jobs: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._seen_cards: list[str] = []
        self.channels = {c.name: c for c in (ch.WebPushChannel(self), ch.NtfyChannel(self), LinkedEmailChannel(self),
                                              ch.TelegramChannel(self))}

    def attach_broker(self) -> None:
        """Announce each new confirm card (kind "approval"). Not done in the constructor: tests count the broker's
        listeners. The GUI launcher calls this once after the App exists."""
        broker = getattr(self.app, "broker", None)
        if broker is not None:
            broker.add_listener(self._on_broker)
        self.attach_pending()

    def attach_pending(self) -> None:
        """Listen for lessons and skills saved as pending (build 67). Once; the stores emit through trigami.pending_signal."""
        if self._unsub is None:
            self._unsub = pending_signal.subscribe(self.pending_added)

    # ---- settings (gui.json "notify"; secrets are not here) --------------------------------------------
    def settings(self) -> dict:
        saved = self.app.config.load().get(SECTION)
        saved = saved if isinstance(saved, dict) else {}
        out = {}
        for name, default in DEFAULTS.items():
            part = saved.get(name) if isinstance(saved.get(name), dict) else {}
            out[name] = {k: (part[k] if k in part and type(part[k]) is type(v) else v) for k, v in default.items()}
        return out

    def update_settings(self, body: dict, *, secret: bool = True) -> dict:
        cur = self.settings()
        patch: dict = {}
        if isinstance(body.get("webpush"), dict):
            en = body["webpush"].get("enabled")
            if isinstance(en, bool):
                patch["webpush"] = {**cur["webpush"], "enabled": en}
        if isinstance(body.get("ntfy"), dict):
            n = dict(cur["ntfy"])
            en = body["ntfy"].get("enabled")
            if isinstance(en, bool):
                n["enabled"] = en
            if body["ntfy"].get("regenerate") is True:
                n["topic"] = new_topic()
            if n["enabled"] and not ch.TOPIC_RE.fullmatch(n.get("topic") or ""):
                n["topic"] = new_topic()
            patch["ntfy"] = n
        if isinstance(body.get("email"), dict):
            patch["email"] = self._email_patch(cur["email"], body["email"])
        if isinstance(body.get("kinds"), dict):
            k = dict(cur["kinds"])
            for name in k:
                if isinstance(body["kinds"].get(name), bool):
                    k[name] = body["kinds"][name]
            patch["kinds"] = k
        if patch:
            self.app.config.update(SECTION, patch)
        return self.view(secret=secret)

    def email_redirect(self, body: dict) -> bool:
        """True when `body` would point email at a different server or sign-in name while a password is saved and the request does not
        replace or clear that password (so the saved one would be sent to the new place)."""
        b = body.get("email") if isinstance(body, dict) else None
        if not isinstance(b, dict) or b.get("password") is not None:
            return False
        cur = self.settings()["email"]
        changed = False
        for key in ("host", "user"):
            if key in b and (b[key].strip() if isinstance(b[key], str) else b[key]) != cur.get(key):
                changed = True
        if "port" in b and b["port"] != cur.get("port"):
            changed = True
        return changed and bool(vault.get(vault.SMTP_ACCOUNT))

    def _email_patch(self, cur: dict, b: dict) -> dict:
        e = dict(cur)
        for key in ("host", "user", "from", "to"):
            if key in b:
                v = b[key]
                if not isinstance(v, str) or len(v) > 200 or any(c in v for c in "\r\n\x00"):
                    raise NotifyError(f"Check the email {key}.")
                e[key] = v.strip()
        if e["host"] and not ch.HOST_RE.fullmatch(e["host"]):
            raise NotifyError("Check the email server name.")
        for key in ("from", "to"):
            if e[key] and not ch.EMAIL_RE.fullmatch(e[key]):
                raise NotifyError(f"Check the email {key} address.")
        if "port" in b:
            p = b["port"]
            if not isinstance(p, int) or isinstance(p, bool) or not 1 <= p <= 65535:
                raise NotifyError("The email port must be a number from 1 to 65535.")
            e["port"] = p
        if isinstance(b.get("starttls"), bool):
            e["starttls"] = b["starttls"]
        if isinstance(b.get("enabled"), bool):
            e["enabled"] = b["enabled"]
        pw = b.get("password")
        if pw is not None:
            if not isinstance(pw, str) or len(pw) > 500 or "\x00" in pw:
                raise NotifyError("Check the email password.")
            if pw == "":
                vault.remove(vault.SMTP_ACCOUNT)
            else:
                try:
                    vault.put(vault.SMTP_ACCOUNT, pw)
                except RuntimeError:
                    raise NotifyError("This computer has no secure place to keep the email password, so email is not available here.") from None
        if e["user"] and not (e["starttls"] or e["port"] == 465):
            raise NotifyError("Email sign-in needs STARTTLS or port 465 (SSL), so the password is never sent in the clear.")
        return e

    def view(self, secret: bool = True) -> dict:
        """The settings page. With secret=False the ntfy topic (a read key) and everything made from it are left out."""
        s = self.settings()
        topic = (s["ntfy"].get("topic") or "") if secret else ""
        ntfy = {"enabled": s["ntfy"]["enabled"], "topic": topic, "url": f"{ch.NTFY_SERVER}/{topic}" if topic else "",
                "app_link": ntfy_app_link(topic) if topic else "", "qr": "", "note": ch.NTFY_NOTE}
        if topic:
            try:
                from ..ui.console_link import qr_data_uri
                ntfy["qr"] = qr_data_uri(ntfy["app_link"])
            except Exception:
                pass
        email = {k: v for k, v in s["email"].items()}
        email["password_set"] = bool(vault.get(vault.SMTP_ACCOUNT))
        phone = getattr(self.app, "_phone", None)
        try:
            tg = bool(phone is not None and phone.active())
        except Exception:
            tg = False
        return {"available": vault.store() is not None, "kinds": dict(s["kinds"]),
                "webpush": {**s["webpush"], "devices": self.devices.listing()},
                "ntfy": ntfy, "email": email, "telegram": {"enabled": tg, "note": "Set up under Settings, Phone and alerts."},
                "trusted": _trusted(self.app)}

    # ---- the push key ----------------------------------------------------------------------------------
    def vapid_key(self):
        """The VAPID key pair; the private half is created on first use and kept only in the OS secret store."""
        with self._lock:
            if self._vapid is not None:
                return self._vapid
            if vault.store() is None:
                raise NotifyError("This computer has no secure place to keep the push key, so push notifications are not available here.")
            stored = vault.get(vault.VAPID_ACCOUNT)
            key = None
            if stored:
                try:
                    key = webpush.vapid_private_from_b64(stored)
                except NotifyError:
                    key = None
            if key is None:
                from cryptography.hazmat.primitives.asymmetric import ec
                key = ec.generate_private_key(ec.SECP256R1())
                vault.put(vault.VAPID_ACCOUNT, webpush.vapid_private_to_b64(key))
            self._vapid = key
            return key

    def vapid_public(self) -> str:
        return webpush.vapid_public_b64(self.vapid_key())

    # ---- events ----------------------------------------------------------------------------------------
    def run_ended(self, summary: dict, chat_id: object, project_name: object) -> str | None:
        """Called once per ended run. Returns the kind that was announced, or None."""
        kind = kind_for(summary if isinstance(summary, dict) else {})
        if kind is None:
            return None
        run = summary.get("run") if isinstance(summary.get("run"), (str, int)) else ""
        title = make_title(project_name, kind)
        if summary.get("test_fails"):  # a job that ended done with one of its tests failing
            title = f"{clean_project(project_name)}: Done, but a test fails"
        self._announce(kind, title, chat_id, str(run))
        return kind

    def approval(self, title: object, chat_id: object) -> None:
        """A card is waiting for the user's OK. `title` is the project name (or a short phrase): only that and a fixed
        status phrase are sent, never the card's tool, arguments or reason."""
        self._announce("approval", make_title(title, "approval"), chat_id, "")

    def vault_needs_ok(self, text: object, chat_id: object) -> None:
        """Build 77: a run with nobody at a card wanted a saved login that is not allowed there. `text` is the fixed sentence built from a
        host and a user name (the vault's handle facts, never a value); only control characters are removed. Goes out as a "needs you" notice."""
        t = "".join(c if unicodedata.category(c)[0] != "C" else " " for c in str(text or ""))
        t = re.sub(r"\s+", " ", t).strip()[:240]
        if t:
            self._announce("run_needs_you", t, chat_id, "")

    def job_grew(self, project_name: object, text: object) -> bool:
        """Build 79: a job's limits were raised for the first time. `text` is the fixed sentence the job loop builds from numbers
        ("The job's limit was raised from 800 to 1000 steps ... because 1 milestone is done."); only control characters are removed.
        One notice, in the app and on the channels that are set up, unless the "A job got more room" switch is off. True when sent."""
        try:
            if not self.settings()["kinds"].get(JOB_GREW, True):
                return False
        except Exception:
            pass
        t = "".join(c if unicodedata.category(c)[0] != "C" else " " for c in str(text or ""))
        t = re.sub(r"\s+", " ", t).strip()[:200]
        if not t:
            return False
        self._announce(JOB_GREW, f"{clean_project(project_name)}: {t}", "", "")
        return True

    # ---- "lessons or skills wait for your OK" (build 67, section C) -------------------------------------
    def waiting_enabled(self) -> bool:
        return bool(self.settings()["kinds"].get(WAITING, True))

    def pending_added(self, home, kind: str, ident: str = "") -> None:
        """A lesson or skill was just saved as pending (called by the store through pending_signal, possibly inside the store's
        own write, so only in-memory work here). The first item starts the 60 s window; the notice is built when it ends."""
        try:
            if kind not in self._waiting or str(home) != str(getattr(self.app, "home", "")) or not self.waiting_enabled():
                return
            with self._lock:
                self._waiting[kind].add(str(ident))
                if self._timer is None and not self.synchronous:
                    wait = WAITING_WINDOW_S
                    if self._last_waiting is not None:
                        wait = max(wait, self._last_waiting + WAITING_GAP_S - self._clock())
                    self._timer = threading.Timer(wait, self.flush_waiting)
                    self._timer.daemon = True
                    self._timer.start()
        except Exception:
            pass

    def _still_waiting(self, items: dict) -> tuple[int, int]:
        """(lessons, skills) from the batch that still wait: not approved, deleted or auto-approved since, and not held by the
        tripwire (a held item is the tripwire's own notice). A store that cannot be read counts nothing."""
        from .. import tripwire
        home = self.app.home
        lessons = skills = 0
        try:
            if items.get("lesson"):
                from ..wisdom import Wisdom, _pending
                w, held = Wisdom(home), tripwire.held(home, "lesson")
                if tripwire.HOLD_ALL not in held:
                    for lid in items["lesson"]:
                        x = w.get(lid)
                        if x and _pending(x) and lid not in held:
                            lessons += 1
        except Exception as exc:
            log.warning("waiting notice: lessons not read (%s)", type(exc).__name__)
        try:
            if items.get("skill"):
                from ..skills import SkillStore
                st, held = SkillStore(home), tripwire.held(home, "skill")
                if tripwire.HOLD_ALL not in held:
                    for name in items["skill"]:
                        row = st.get(name)
                        if row and row.get("status") == "pending" and name not in held:
                            skills += 1
        except Exception as exc:
            log.warning("waiting notice: skills not read (%s)", type(exc).__name__)
        return lessons, skills

    def flush_waiting(self) -> str | None:
        """End of the window: one notice for what still waits, or nothing. Within 10 minutes of the last waiting notice the batch
        is kept and one later notice covers it. Returns the title that was sent, or None."""
        with self._lock:
            self._timer = None
            if not any(self._waiting.values()):
                return None
            now = self._clock()
            if self._last_waiting is not None and now - self._last_waiting < WAITING_GAP_S:
                if not self.synchronous:
                    self._timer = threading.Timer(self._last_waiting + WAITING_GAP_S - now + 1.0, self.flush_waiting)
                    self._timer.daemon = True
                    self._timer.start()
                return None
            items, self._waiting = self._waiting, {"lesson": set(), "skill": set()}
        if not self.waiting_enabled():
            return None
        lessons, skills = self._still_waiting(items)
        if not (lessons or skills):
            return None
        with self._lock:
            self._last_waiting = now
        title = waiting_title(lessons, skills)
        self._announce(WAITING, title, "", "", WAITING_LINK)
        return title

    def _on_broker(self, kind: str, data: dict) -> None:
        """Broker listener (run thread: must not block). The broker publishes "pending" only for a card it will NOT answer
        itself: a card that braveheart, auto-allow or a remembered rule answers at once never reaches here. So whatever arrives
        waits for a person, braveheart or not (build 76: hand-over, full-look, private and other locked cards still wait)."""
        if kind != "pending":
            return
        cid = str(data.get("id", ""))
        with self._lock:
            if cid in self._seen_cards:
                return
            self._seen_cards = (self._seen_cards + [cid])[-100:]
        try:
            rec = self.app.chats.record
            proj = self.app.projects.active()
            self.approval(proj["name"] if proj else "Trigami", rec["id"] if rec else "")
        except Exception:
            pass

    def _announce(self, kind: str, title: str, chat_id: object, run: str, link: str | None = None) -> None:
        chat = chat_id if isinstance(chat_id, str) and _CHAT_RE.fullmatch(chat_id) else ""
        link = link_for(chat) if link is None else link
        try:
            self.app.bus.publish("notice", {"kind": kind, "title": title, "chat": chat, "run": run})
        except Exception:
            pass
        if self.synchronous:
            self._deliver(kind, title, link)
            return
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._loop, name="trigami-notify", daemon=True)
                self._thread.start()
        self._jobs.put((kind, title, link))

    def _loop(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                return
            self._deliver(*job)

    def _deliver(self, kind: str, title: str, link: str) -> None:
        for name in ("webpush", "ntfy", "email"):
            c = self.channels[name]
            try:
                if c.enabled():
                    c.send(kind, title, link)
            except NotifyError as exc:
                log.warning("%s notice failed: %s", name, exc)
            except Exception as exc:
                log.warning("%s notice failed (%s)", name, type(exc).__name__)

    def test(self, channel: str) -> dict:
        c = self.channels.get(channel)
        if c is None:
            raise NotifyError("Unknown channel.")
        return c.test()

    def shutdown(self) -> None:
        broker = getattr(self.app, "broker", None)
        if broker is not None:
            broker.remove_listener(self._on_broker)
        if self._unsub is not None:
            self._unsub()
            self._unsub = None
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            t, self._thread = self._thread, None
        if t is not None:
            self._jobs.put(None)
            t.join(2.0)
