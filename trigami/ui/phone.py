"""Phone approvals through a Telegram bot the user made (ARCHITECTURE 1.7, M6).

When a run raises a confirm, the card is also sent to the user's phone with Approve and Deny
buttons. A tap answers the SAME pending confirm through `ConfirmBroker.answer`: it never creates
a new permission, never touches policy, and a locked confirm stays a locked confirm (the message
says so). Rules this module keeps:

* Off by default. No thread and no network until the feature is enabled or a pairing is open.
* The bot token lives only in the OS secret store (no file fallback) and is scrubbed from every
  error string. It is never written to gui.json, the audit log, an event or an API response.
* Only the paired private chat counts. A tap needs `message.chat.id` AND `from.id` to equal the
  stored chat id and `message_id` to be the message sent for that card. Everything else is
  ignored without a reply.
* Pairing uses a one-time code shown in Settings (a t.me deep link), so finding the bot's name is
  not enough, and the user confirms the account it found before it is saved.
* The remote plus auto-allow invariant (`remote_problems` with `remote` forced on) is checked when
  the bridge starts and again before every send. Blocked means nothing goes to the phone; the card
  on the PC is unaffected.
* The text is plain (no parse_mode), shows the exact JSON-escaped arguments, and a card whose text
  does not fit one message gets no Approve button.
* Build 69 (two-way intake, ui/telegram_api.py): when the owner turned "Start tasks from Telegram" on at this computer's own
  screen, a message from the paired chat starts a task like one typed in the page. That switch is the one exception to the
  remote invariant above: it is bound to the paired chat, so the phone can start runs even while Braveheart is on (by the
  owner's ruling); approval cards and taps stay gated exactly as before.
"""

from __future__ import annotations

import hmac
import json
import queue
import re
import secrets as _secrets
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from collections import OrderedDict
from dataclasses import replace
from pathlib import Path

from ..cli import clean
from ..config import remote_problems

SERVICE = "Trigami phone"
ACCOUNT = "telegram-bot-token"
TOKEN_RE = re.compile(r"\d{6,12}:[A-Za-z0-9_-]{30,60}")
CODE_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
_START_RE = re.compile(r"/start(?:@\w+)?[ \t]+(\S+)[ \t]*")
_CALLBACK_RE = re.compile(r"([ad]|c[0-9]):([0-9a-f]{16})")  # a approve, d deny, cN: choice number N of a choice card
API_BASE = "https://api.telegram.org"
MAX_TEXT = 4000  # Telegram allows 4096; a card longer than this is not reviewable on a phone
PC_ONLY_RULES = frozenset({"exfil.after_read", "browse.ext_sensitive", "desktop.act"})  # build 51: cards whose text must not go to Telegram
PAIRING_TTL_S = 600.0
MAX_PAIRING_FAILS = 10
POLL_TIMEOUT_S = 25
_SENT_KEEP = 200

NO_STORE = ("This computer has no secure place to keep a bot token (Windows Credential Manager, the macOS "
            "Keychain or the Linux Secret Service), so phone approvals are not available here.")


class PhoneError(Exception):
    """A plain message fit to show in Settings."""


def open_phone_secrets(home: Path):
    """The OS secret store for the bot token, or None. Never a file."""
    from ..share.secret_store import default_store
    return default_store(Path(home) / "phone", service=SERVICE, allow_file=False)


def phone_clean(text: object, *, one_line: bool = False) -> str:
    """Like cli.clean, and invisible or direction-changing characters (bidi overrides, zero-width,
    line and paragraph separators) become a visible \\uXXXX so the phone shows what will run."""
    out = []
    for ch in clean(text):
        cat = unicodedata.category(ch)
        if one_line and ch in "\n\t":
            out.append("\\n" if ch == "\n" else "\\t")
        elif cat in ("Cf", "Zl", "Zp") or (cat == "Zs" and ch != " "):
            out.append("\\u%04x" % ord(ch))
        else:
            out.append(ch)
    return "".join(out)


def scrub(text: object, token: str) -> str:
    s = str(text)
    if token:
        s = s.replace(token, "[token]")
    return re.sub(r"bot\d{6,12}:[A-Za-z0-9_-]{20,}", "bot[token]", s)


# ---- the Telegram Bot API --------------------------------------------------------------------------
class TelegramApi:
    """The real transport: HTTPS POST of JSON to api.telegram.org. Tests pass their own object with the
    same `call` method, so nothing in the suite talks to Telegram."""

    def __init__(self, token: str, *, base: str = API_BASE):
        self._token = token
        self._base = base

    def call(self, method: str, params: dict | None = None, timeout: float = 15.0):
        url = f"{self._base}/bot{self._token}/{method}"
        data = json.dumps(params or {}).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout + 5) as resp:  # noqa: S310 (fixed https host)
                body = json.loads(resp.read(2_000_000).decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                body = json.loads(exc.read(100_000).decode("utf-8"))
            except Exception:
                raise PhoneError(f"Telegram answered with error {exc.code}.") from None
        except Exception as exc:  # never let the URL (and so the token) travel in an exception
            raise PhoneError("Could not reach Telegram: " + scrub(type(exc).__name__, self._token)) from None
        if not isinstance(body, dict) or not body.get("ok"):
            desc = body.get("description") if isinstance(body, dict) else ""
            raise PhoneError("Telegram refused the request: " + scrub(clean(str(desc))[:200], self._token))
        return body.get("result")


# ---- the message ----------------------------------------------------------------------------------
def _expires_text(timeout_s: float) -> str:
    secs = max(1, int(timeout_s))
    return f"{secs // 60} minute{'s' if secs // 60 != 1 else ''}" if secs >= 120 else f"{secs} seconds"


def _carries_file_text(payload: dict) -> bool:
    """True for a card that holds file text: the full second look (rule fallback.full) or any card whose arguments carry `files`."""
    if payload.get("rule") == "fallback.full":
        return True
    raw = str(payload.get("args_text") or "")
    try:
        args = json.loads(raw)
    except ValueError:  # a cut or oddly formatted text: fail closed when the key is there at all
        return payload.get("tool") == "model_fallback" and re.search(r'"files"\s*:\s*\[\s*"', raw) is not None
    return isinstance(args, dict) and bool(args.get("files"))


def build_message(payload: dict, project: str) -> tuple[str, bool]:
    """(text, reviewable). Not reviewable means the whole card does not fit one message, so the phone
    gets no Approve button. The arguments are never cut."""
    one = lambda v: phone_clean(v, one_line=True)  # noqa: E731
    if payload.get("rule") == "desktop.act":
        # Build 69 (D4): the program, window title, element names and typed text of a computer-control card stay on the PC.
        return ("Trigami needs your OK\n" + f"Project: {one(project) or '(none)'}\n\n"
                "A computer-control question is waiting at your PC. The details are not sent to Telegram. "
                "Open Trigami on your PC to read and answer it. "
                f"If nobody answers in {_expires_text(float(payload.get('timeout_s') or 0))} it is denied."), False
    if _carries_file_text(payload):
        # Build 75 (item 159 review M2): a hand-over to the fallback model with the text of project files (or the full second look) is
        # the one card that holds file text: it stays on the PC, like the other cards whose details must not go to Telegram.
        return ("Trigami needs your OK\n" + f"Project: {one(project) or '(none)'}\n\n"
                "The fallback model is being sent the text of one or more of your project files. "
                "The details are not sent to Telegram. Open Trigami on your PC to read and answer it. "
                f"If nobody answers in {_expires_text(float(payload.get('timeout_s') or 0))} it is denied."), False
    if payload.get("rule") in PC_ONLY_RULES:
        # Build 51 (review): the card of an exfiltration check shows what was read and where it would go (the very data the check
        # exists to keep in), and a browser-extension card shows text from a signed-in page. Telegram gets neither: a short
        # line and a Deny button only.
        return ("Trigami needs your OK\n" + f"Project: {one(project) or '(none)'}\n\n"
                "The assistant is working in your own browser and wants to do something that always needs a person. "
                "The details are not sent to Telegram. Open Trigami on your PC to read and answer it. "
                f"If nobody answers in {_expires_text(float(payload.get('timeout_s') or 0))} it is denied."), False
    lines = ["Trigami needs your OK", f"Project: {one(project) or '(none)'}", f"Tool: {one(payload.get('tool', ''))}"]
    if payload.get("machine"):
        lines.append(f"Network machine: {one(payload['machine'])}")
    if payload.get("server"):
        lines.append(f"Tool server: {one(payload['server'])}")
    shown = phone_clean(payload.get("args_text", ""))
    lines += ["", "What will run:", shown or "(nothing shown)"]
    # A file write is approvable only when the whole change is on the phone, as on the PC card.
    diff_ok = True
    if payload.get("tool") in ("write_file", "edit_file"):
        d = payload.get("diff")
        if isinstance(d, dict) and not d.get("skipped") and isinstance(d.get("unified"), str):
            lines += ["", "Change:", phone_clean(d["unified"]) or "(no change)"]
        else:
            diff_ok = False
    lines += ["", f"Why it asks: {one(payload.get('reason', ''))}"]
    if payload.get("locked"):
        lines.append("Protected: this kind of action is always asked and never automatic.")
    if payload.get("choices"):
        lines.append(f"If nobody answers in {_expires_text(float(payload.get('timeout_s') or 0))} nothing is chosen for you.")
    else:
        lines.append(f"If nobody answers in {_expires_text(float(payload.get('timeout_s') or 0))} it is denied.")
    text = "\n".join(lines)
    if len(text) <= MAX_TEXT and diff_ok:
        return text, True
    why = "This is too long to read on a phone" if diff_ok else "The full change cannot be shown on a phone"
    keep = lines[:3] + [x for x in lines if x.startswith("Protected:")]
    head = "\n".join(keep) + f"\n\n{why}, so it can only be denied here. Answer it on your PC."
    return head[:MAX_TEXT], False


def _keyboard(cid: str, reviewable: bool, choices: list | None = None) -> dict:
    if choices:  # a choice card (the Windows admin prompt alert): one button per choice, one row each
        return {"inline_keyboard": [[{"text": str(c.get("label", ""))[:60], "callback_data": f"c{i}:{cid}"}]
                                    for i, c in enumerate(choices[:9])]}
    row = []
    if reviewable:
        row.append({"text": "Approve", "callback_data": f"a:{cid}"})
    row.append({"text": "Deny", "callback_data": f"d:{cid}"})
    return {"inline_keyboard": [row]}


_RESOLVED_TEXT = {
    ("phone", True): "Approved from your phone.",
    ("phone", False): "Denied from your phone.",
    ("user", True): "Approved on your PC.",
    ("user", False): "Denied on your PC.",
    ("braveheart-installs", True): "Approved automatically by Braveheart (Approve installs too).",
    ("braveheart", True): "Allowed by Braveheart.",
    ("braveheart-wait", True): "Nobody answered: allowed by Braveheart.",
    ("timeout", False): "Expired: nobody answered in time, so it was denied.",
    ("gone", False): "Closed: the Windows prompt is gone, so nothing more is needed.",
    ("cancel", False): "Canceled: the task was stopped.",
    ("shutdown", False): "Closed: Trigami was closed, so it was denied.",
}


MAX_MESSAGE_AGE_S = 120.0


def _stale_message(m: dict) -> bool:
    """True when a Telegram message is older than about two minutes, or carries no usable date (Telegram always sends one)."""
    d = m.get("date")
    if isinstance(d, bool) or not isinstance(d, (int, float)):
        return True
    return time.time() - d > MAX_MESSAGE_AGE_S


# ---- the bridge -----------------------------------------------------------------------------------
class PhoneBridge:
    def __init__(self, app, *, secrets=None, api_factory=None, poll_timeout: float = POLL_TIMEOUT_S):
        self.app = app
        self._secrets = secrets
        self._secrets_opened = secrets is not None
        self._api_factory = api_factory or TelegramApi
        self._poll_timeout = poll_timeout
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._poller: threading.Thread | None = None
        self._sender: threading.Thread | None = None
        self._jobs: queue.Queue = queue.Queue()
        self._sent: OrderedDict[str, dict] = OrderedDict()  # cid -> {message_id, text, done}
        self._pairing: dict | None = None
        self._offset: int | None = None
        self._epoch = 0
        self._error = ""
        self._listening = False
        self._intake = None

    @property
    def intake(self):
        """The task-intake half (ui/telegram_api.py), made on first use."""
        with self._lock:
            if self._intake is None:
                from .telegram_api import TelegramIntake
                self._intake = TelegramIntake(self)
            return self._intake

    def intake_on(self) -> bool:
        """True only when the owner switched task intake on at this computer for THIS paired chat (and approvals are connected).
        Braveheart is the one blocking reason it may ignore (the owner's ruling); any other reason, including unreadable
        settings, keeps it off."""
        try:
            if not (self.active() and self.intake.enabled()):
                return False
            return not self.blocked_reason() or self.braveheart_is_only_block()
        except Exception:
            return False

    def alerts_ok(self) -> bool:
        """Build 84 (item 225 rule 6): may a one-way alert (no buttons, nothing that can be tapped) go out? Yes when nothing blocks the
        phone, or when Braveheart is the only block. The block exists because auto-allow plus a remote channel would let a phone
        approve things unseen (M6, 2026-10-28); a plain text alert approves nothing. Approval cards and taps keep `blocked_reason`."""
        try:
            return not self.blocked_reason() or self.braveheart_is_only_block()
        except Exception:
            return False

    def braveheart_is_only_block(self) -> bool:
        """True when approvals are blocked, Braveheart is on, and the owner's own saved settings (without the Braveheart
        override) would not block them. Unreadable settings are another reason, so this is False for them."""
        try:
            if not getattr(self.app, "braveheart", False):
                return False
            own = self.app.settings_for(own=True)
            if own is None:
                return False
            return not remote_problems(replace(own, remote=True))
        except Exception:
            return False

    def reset_offset(self) -> None:
        """Skip to the latest Telegram update on the next poll without acting on anything older."""
        with self._lock:
            self._offset = None
            self._epoch += 1  # a batch already on its way from before this moment is dropped too

    # ---- config and secrets ---------------------------------------------------------------------
    def _store(self):
        with self._lock:
            if not self._secrets_opened:
                self._secrets_opened = True
                try:
                    self._secrets = open_phone_secrets(self.app.home)
                except Exception:
                    self._secrets = None
            return self._secrets

    def _cfg(self) -> dict:
        v = self.app.config.load().get("phone")
        return v if isinstance(v, dict) else {}

    def _save_cfg(self, patch: dict) -> None:
        self.app.config.update("phone", patch)

    def _token(self) -> str:
        store = self._store()
        if store is None:
            return ""
        try:
            v = store.get(ACCOUNT)
        except Exception:
            return ""
        return v if isinstance(v, str) and TOKEN_RE.fullmatch(v) else ""

    def _chat_id(self) -> int | None:
        v = self._cfg().get("chat_id")
        return v if isinstance(v, int) and not isinstance(v, bool) else None

    def _api(self):
        token = self._token()
        if not token:
            raise PhoneError("Save your bot token first.")
        return self._api_factory(token), token

    def _call(self, method: str, params: dict | None = None, timeout: float = 15.0):
        api, token = self._api()
        try:
            return api.call(method, params, timeout)
        except PhoneError as exc:
            raise PhoneError(scrub(exc, token)) from None
        except Exception as exc:
            raise PhoneError("Could not reach Telegram: " + scrub(type(exc).__name__, token)) from None

    # ---- the invariant -----------------------------------------------------------------------------
    def blocked_reason(self) -> str:
        """Why nothing may be sent to a phone right now ('' = fine). A phone is a remote channel, so
        this is `remote_problems` with `remote` forced on, on the live settings (runtime Braveheart
        included). Unreadable settings count as blocked. Approval pings are free, not gated by a license."""
        # Telegram approval pings are free; the full phone console is the Pro feature
        # (ui/console_link.blocked_reason), so no license check here.
        if self.app.run_id is not None and getattr(self.app, "run_remote_problem", ""):
            return self.app.run_remote_problem  # the running task started under these settings
        s = self.app.settings_for()
        if s is None:
            return "your safety settings could not be read, so approvals are not sent to the phone"
        problems = remote_problems(replace(s, remote=True))
        if not problems:
            return ""
        return problems[0].replace("remote is on while", "phone approvals are paused while", 1)

    # ---- status for Settings ---------------------------------------------------------------------------
    def view(self) -> dict:
        store_ok = self._store() is not None
        cfg = self._cfg()
        pairing = None
        with self._lock:
            p = self._pairing
            if p and time.monotonic() > p["expires"] and p["state"] == "waiting":
                self._pairing = p = None
            if p:
                pairing = {"state": p["state"], "link": p["link"], "code": p["code"], "bot": p["bot"],
                           "found": p.get("label", "")}
            error = self._error
        return {
            "available": store_ok, "reason": "" if store_ok else NO_STORE,
            "token_saved": bool(self._token()), "bot": clean(cfg.get("bot", "")),
            "paired": self._chat_id() is not None, "phone": clean(cfg.get("label", "")),
            "enabled": bool(cfg.get("enabled")) and self._chat_id() is not None,
            "running": self._listening, "blocked": self.blocked_reason() if cfg.get("enabled") else "",
            "pairing": pairing, "error": error,
        }

    # ---- setup actions (the API checks they come from this computer's own window) -----------------------
    def save_token(self, token: object) -> dict:
        if not isinstance(token, str) or not TOKEN_RE.fullmatch(token.strip()):
            raise PhoneError("That does not look like a bot token. It looks like 123456789:ABC... and BotFather sends it when you make the bot.")
        token = token.strip()
        store = self._store()
        if store is None:
            raise PhoneError(NO_STORE)
        try:
            me = self._api_factory(token).call("getMe", {}, 15.0)
        except PhoneError as exc:
            raise PhoneError(scrub(exc, token)) from None
        except Exception as exc:
            raise PhoneError("Could not reach Telegram: " + scrub(type(exc).__name__, token)) from None
        if not isinstance(me, dict) or not isinstance(me.get("username"), str):
            raise PhoneError("Telegram did not accept that token.")
        try:
            store.set(ACCOUNT, token)
        except Exception:
            raise PhoneError("Could not save the token to the secure store on this computer.") from None
        old = self._cfg().get("bot")
        self._intake_off()
        self.disable()
        self.cancel_pairing()
        patch = {"bot": clean(me["username"])[:64]}
        if old != patch["bot"]:
            patch.update(chat_id=None, label="")  # a different bot: the old phone does not carry over
        self._save_cfg(patch)
        return self.view()

    def start_pairing(self) -> dict:
        me = self._call("getMe", {}, 15.0)
        bot = me.get("username") if isinstance(me, dict) else None
        if not isinstance(bot, str) or not bot:
            raise PhoneError("Telegram did not accept the saved token.")
        code = _secrets.token_urlsafe(6)
        with self._lock:
            self._pairing = {"state": "waiting", "code": code, "bot": clean(bot), "fails": 0,
                             "expires": time.monotonic() + PAIRING_TTL_S,
                             "link": f"https://t.me/{clean(bot)}?start={code}"}
            self._offset = None  # drop anything sent before this moment
        self._ensure_threads()
        return self.view()

    def cancel_pairing(self) -> None:
        with self._lock:
            self._pairing = None
        self._after_change()

    def confirm_pairing(self) -> dict:
        with self._lock:
            p = self._pairing
            if not p or p["state"] != "found":
                raise PhoneError("Nothing to confirm. Start again and send the code from your phone.")
            chat_id, label = p["chat_id"], p["label"]
            self._pairing = None
        self._intake_off()
        self._save_cfg({"chat_id": chat_id, "label": label, "enabled": False})
        try:
            self._call("sendMessage", {"chat_id": chat_id, "text": "Connected. Trigami can now send you approvals here once you turn them on in Settings."})
        except PhoneError:
            pass
        self._after_change()
        return self.view()

    def enable(self) -> dict:
        if not self._token() or self._chat_id() is None:
            raise PhoneError("Save your bot token and connect your phone first.")
        why = self.blocked_reason()
        if why:
            raise PhoneError("Cannot turn this on: " + why)
        self._save_cfg({"enabled": True})
        self._error = ""
        self._ensure_threads()
        return self.view()

    def _intake_off(self) -> None:
        try:
            self.intake.turn_off()
        except Exception:
            pass

    def disable(self) -> dict:
        self._intake_off()  # approvals off means no Telegram tasks either
        self._save_cfg({"enabled": False})
        self._after_change()
        return self.view()

    def forget(self) -> dict:
        store = self._store()
        if store is not None:
            try:
                store.delete(ACCOUNT)
            except Exception:
                pass
        self._intake_off()
        self.app.config.update("phone", {"enabled": False, "chat_id": None, "label": "", "bot": ""})
        self.cancel_pairing()
        return self.view()

    def send_test(self) -> dict:
        chat = self._chat_id()
        if chat is None:
            raise PhoneError("Connect your phone first (Settings > Phone and alerts).")
        self._call("sendMessage", {"chat_id": chat, "text": "This is a test from Trigami. Nothing is waiting for you."})
        return self.view()

    # ---- lifecycle -----------------------------------------------------------------------------------
    def active(self) -> bool:
        cfg = self._cfg()
        return bool(cfg.get("enabled")) and self._chat_id() is not None and bool(self._token())

    def _wanted(self) -> bool:
        return self.active() or self._pairing is not None

    def _after_change(self) -> None:
        if not self._wanted():
            self._halt()
        else:
            self._wake.set()

    def autostart(self) -> None:
        """Called once by the launcher. Starts nothing unless the user turned the feature on."""
        if self.active() and (self.intake_on() or self.alerts_ok()):  # build 84: alerts need the sender thread even under Braveheart
            self._ensure_threads()

    def _ensure_threads(self) -> None:
        with self._lock:
            if self._poller is not None and self._poller.is_alive():
                self._wake.set()
                return
            # One generation per start: an old poller still inside a long poll can never be revived.
            self._stop = stop = threading.Event()
            self._offset = None  # whatever piled up while nothing was listening is dropped
            self._jobs = jobs = queue.Queue()
            self.app.broker.add_listener(self._on_broker)
            self._sender = threading.Thread(target=self._send_loop, args=(stop, jobs), name="trigami-phone-send", daemon=True)
            self._poller = threading.Thread(target=self._poll_loop, args=(stop,), name="trigami-phone-poll", daemon=True)
            self._sender.start()
            self._poller.start()

    def _halt(self) -> None:
        with self._lock:
            self._stop.set()
            self._wake.set()
            self._listening = False
            poller, sender, jobs = self._poller, self._sender, self._jobs
            self._poller = self._sender = None
        self.app.broker.remove_listener(self._on_broker)
        if self._intake is not None:
            self._intake.shutdown()
        jobs.put(None)
        for t in (poller, sender):
            if t is not None and t is not threading.current_thread():
                t.join(2.0)

    def shutdown(self) -> None:
        self._halt()

    # ---- broker events (run threads: only queue work) ---------------------------------------------------
    def _on_broker(self, kind: str, data: dict) -> None:
        if kind == "pending" and self.active():
            self._jobs.put(("send", data))
        elif kind == "resolved":
            self._jobs.put(("edit", data))

    def notify_text(self, text: str) -> bool:
        """A one-way notice to the phone (a run that stopped, with the reason). Queued on the sender thread so a
        run thread never waits on Telegram. False when the phone is not connected or paused."""
        if not self.active() or not self.alerts_ok():
            return False
        jobs = getattr(self, "_jobs", None)
        if jobs is None or self._poller is None:
            return False
        jobs.put(("text", clean(str(text))[:1000]))
        return True

    def _send_loop(self, stop, jobs) -> None:
        while not stop.is_set():
            job = jobs.get()
            if job is None or stop.is_set():
                continue
            try:
                if job[0] == "send":
                    self._do_send(job[1])
                elif job[0] == "text":
                    chat = self._chat_id()
                    if chat is not None and self.active():
                        self._call("sendMessage", {"chat_id": chat, "text": job[1], "link_preview_options": {"is_disabled": True}})
                elif job[0] == "reply":  # build 69: an answer to a task from the phone; gated by the intake switch, not by the approvals pause
                    chat = self._chat_id()
                    if chat is not None and self.intake_on():
                        self._call("sendMessage", {"chat_id": chat, "text": job[1], "link_preview_options": {"is_disabled": True}})
                else:
                    self._do_edit(job[1])
            except Exception as exc:
                self._error = scrub(clean(exc), self._token())[:200]

    def intake_reply(self, text: str) -> bool:
        """A reply to a task from the phone: scrubbed, plain, cut to one message, sent on the sender thread. False when intake is off."""
        if not self.intake_on():
            return False
        jobs = getattr(self, "_jobs", None)
        if jobs is None or self._poller is None:
            return False
        from .telegram_api import safe_text
        jobs.put(("reply", safe_text(text)))
        return True

    def _pending_ids(self) -> set[str]:
        return {p["id"] for p in self.app.broker.pending_payloads()}

    def _do_send(self, payload: dict) -> None:
        cid, chat = payload.get("id"), self._chat_id()
        if not isinstance(cid, str) or chat is None or not self.active():
            return
        with self._lock:
            if cid in self._sent:
                return
        if self.blocked_reason() or cid not in self._pending_ids():
            return  # settings changed since, or the card was already answered
        proj = self.app.projects.active()
        text, reviewable = build_message(payload, proj["name"] if proj else "")
        msg = self._call("sendMessage", {
            "chat_id": chat, "text": text, "reply_markup": _keyboard(cid, reviewable, payload.get("choices")),
            "link_preview_options": {"is_disabled": True}})
        mid = msg.get("message_id") if isinstance(msg, dict) else None
        if not isinstance(mid, int):
            return
        with self._lock:
            self._sent[cid] = {"message_id": mid, "text": text, "done": False, "approvable": reviewable,
                               "choices": [c.get("id") for c in (payload.get("choices") or [])]}
            while len(self._sent) > _SENT_KEEP:
                self._sent.popitem(last=False)
        self._error = ""
        if cid not in self._pending_ids():  # answered while the message was on its way
            self._finish_card(cid, "Closed before it reached you.")

    def _do_edit(self, data: dict) -> None:
        cid = data.get("id")
        with self._lock:
            known = cid in self._sent
        if not known:
            return
        note = _RESOLVED_TEXT.get((data.get("by"), bool(data.get("approved"))), "Closed.")
        self._finish_card(cid, note)

    def _finish_card(self, cid: str, note: str) -> None:
        chat = self._chat_id()
        with self._lock:
            rec = self._sent.get(cid)
            if rec is None or rec["done"] or chat is None:
                return
            rec["done"] = True
            mid, text = rec["message_id"], rec["text"]
        # Keep what was asked above the outcome, drop the buttons.
        body = (note + "\n\n" + text)[:MAX_TEXT]
        try:
            self._call("editMessageText", {"chat_id": chat, "message_id": mid, "text": body,
                                           "reply_markup": {"inline_keyboard": []},
                                           "link_preview_options": {"is_disabled": True}})
        except PhoneError:
            pass

    # ---- polling ---------------------------------------------------------------------------------------
    def _poll_loop(self, stop) -> None:
        backoff = 1.0
        paused = False
        while not stop.is_set():
            if not self._wanted():
                break
            if self.active() and not self._pairing_open() and self.blocked_reason() and not self.intake_on():
                self._listening = False  # paused by the invariant: no network until it clears
                paused = True
                self._wake.wait(5.0)
                self._wake.clear()
                continue
            if paused:
                paused = False
                self.reset_offset()  # whatever was said while paused is dropped, never run as a task
            try:
                self._listening = True
                self._poll_once(stop)
                backoff = 1.0
            except PhoneError as exc:
                self._error = clean(exc)[:200]
                self._wake.wait(backoff)
                self._wake.clear()
                backoff = min(30.0, backoff * 2)
            except Exception as exc:
                self._error = "Phone approvals hit an error: " + scrub(type(exc).__name__, self._token())
                self._wake.wait(backoff)
                self._wake.clear()
                backoff = min(30.0, backoff * 2)
        self._listening = False
        with self._lock:
            mine = self._stop is stop
        if mine:
            self._halt()  # this generation ended by itself: drop its listener and sender too

    def _pairing_open(self) -> bool:
        with self._lock:
            p = self._pairing
            return bool(p and p["state"] == "waiting" and time.monotonic() <= p["expires"])

    def _poll_once(self, stop) -> None:
        params: dict = {"timeout": int(self._poll_timeout), "allowed_updates": ["message", "callback_query"]}
        first = self._offset is None
        epoch = self._epoch
        if first:
            params = {"offset": -1, "timeout": 0, "allowed_updates": ["message", "callback_query"]}
        elif self._offset is not None:
            params["offset"] = self._offset
        updates = self._call("getUpdates", params, float(params["timeout"]))
        if not isinstance(updates, list) or stop.is_set():
            return
        with self._lock:  # one step: the epoch is still this fetch's, and the switch's state at this moment is stamped on the batch
            if epoch != self._epoch:
                return
            batch_intake = self.intake_on()  # a batch fetched before the switch turned on can never become a task, however late it is handled
        if first:  # skip whatever was waiting before we started listening
            top = max((u.get("update_id", 0) for u in updates if isinstance(u, dict)), default=-1)
            self._offset = top + 1 if top >= 0 else 0
            return
        for u in updates:
            if stop.is_set():
                return
            if isinstance(u, dict) and isinstance(u.get("update_id"), int):
                with self._lock:
                    self._offset = max(self._offset or 0, u["update_id"] + 1)
                self.handle_update(u, batch_intake)

    # ---- one update ---------------------------------------------------------------------------------------
    def handle_update(self, u: dict, intake_ok: bool | None = None) -> None:
        """`intake_ok` is the switch's state when the batch was fetched (None: ask now)."""
        if isinstance(u.get("callback_query"), dict):
            self._handle_tap(u["callback_query"])
        elif isinstance(u.get("message"), dict):
            if _stale_message(u["message"]):
                return  # an old message (sent while paused, off or offline) is never acted on and never answered
            self._handle_message(u["message"], intake_ok)

    def _handle_message(self, m: dict, intake_ok: bool | None = None) -> None:
        with self._lock:
            p = self._pairing
        if not p or p["state"] != "waiting":
            self._answer_question_by_text(m, intake_ok)  # build 60: a text from the paired phone answers a waiting question
            return
        chat, text = m.get("chat"), m.get("text")
        if not isinstance(chat, dict) or chat.get("type") != "private" or not isinstance(chat.get("id"), int) or not isinstance(text, str):
            return
        match = _START_RE.fullmatch(text.strip())
        if not match:
            return
        with self._lock:
            if time.monotonic() > p["expires"]:
                self._pairing = None
                return
            if not hmac.compare_digest(match.group(1).encode("utf-8", "replace"), p["code"].encode("ascii")):
                p["fails"] += 1
                if p["fails"] >= MAX_PAIRING_FAILS:
                    self._pairing = None
                return
            sender = m.get("from") if isinstance(m.get("from"), dict) else {}
            name = " ".join(x for x in (sender.get("first_name"), sender.get("last_name")) if isinstance(x, str))
            user = sender.get("username") if isinstance(sender.get("username"), str) else ""
            label = phone_clean((name + (f" (@{user})" if user else "")).strip() or "your Telegram account", one_line=True)[:100]
            label += f" [Telegram id {chat['id']}]"
            p.update(state="found", chat_id=chat["id"], label=label)

    def _answer_question_by_text(self, m: dict, intake_ok: bool | None = None) -> None:
        """A typed message from the paired chat while a job waits between milestones is the answer ("continue" or a note).
        Anyone else, or no waiting question, gets no reply at all."""
        chat = self._chat_id()
        if chat is None or not self.active():
            return
        c, sender, text = m.get("chat"), m.get("from"), m.get("text")
        intake = self.intake_on() and intake_ok is not False
        who_ok = (isinstance(c, dict) and c.get("type") == "private" and c.get("id") == chat and isinstance(sender, dict)
                  and sender.get("id") == chat and not isinstance(sender.get("id"), bool))
        if not who_ok:
            if intake:
                self.intake.stranger()  # logged (fixed words, no content), never answered
            return
        if not isinstance(text, str):
            return
        try:
            took = self.app.runner.answer_checkin(text)
        except Exception:
            took = False
        if took:
            self.notify_text("Got it.")
            return
        if intake:
            self.intake.handle(text)  # build 69: a command, a hint to the working task, or a new task
            return
        try:  # build 61 (9a): no question waits but a task works: the paired phone's text is a hint to it
            self.app.runner.send_hint(text)
            self.notify_text("Sent to the model as a hint.")
        except Exception:
            pass

    def _handle_tap(self, cq: dict) -> None:
        chat = self._chat_id()
        if chat is None or not self.active():
            return
        msg = cq.get("message") if isinstance(cq.get("message"), dict) else {}
        sender = cq.get("from") if isinstance(cq.get("from"), dict) else {}
        mchat = msg.get("chat") if isinstance(msg.get("chat"), dict) else {}
        # The wrong person or chat gets no reply at all.
        if mchat.get("id") != chat or sender.get("id") != chat or isinstance(sender.get("id"), bool):
            if self.intake_on():
                self.intake.stranger()
            return
        match = _CALLBACK_RE.fullmatch(cq.get("data") if isinstance(cq.get("data"), str) else "")
        qid = cq.get("id")
        if not match or not isinstance(qid, str):
            return
        kind, cid = match.group(1), match.group(2)
        approve = kind != "d"
        with self._lock:
            rec = self._sent.get(cid)
            ours = rec is not None and rec["message_id"] == msg.get("message_id")
        if not ours:
            self._answer_query(qid, "That question has expired.")
            return
        pick = None
        if kind.startswith("c"):
            idx = int(kind[1:])
            if idx >= len(rec.get("choices") or []):
                self._answer_query(qid, "That question has expired.")
                return
            pick = rec["choices"][idx]
        elif rec.get("choices"):
            self._answer_query(qid, "Answer on the buttons of that message.")
            return
        if approve and not rec["approvable"]:
            self._answer_query(qid, "That one can only be answered on your PC.")
            return
        if approve and self.blocked_reason() and pick != "skip":
            self._answer_query(qid, "Approvals from the phone are paused. Answer on your PC.")
            return
        from .broker import ConflictError
        try:
            self.app.broker.answer(cid, approve, by="phone", choice=pick)
        except (KeyError, ConflictError):
            self._answer_query(qid, "That question has expired.")
            self._finish_card(cid, "Expired: it was already answered or timed out.")
            return
        self._audit(cid, approve)
        self._answer_query(qid, "Done." if pick else "Approved." if approve else "Denied.")

    def _answer_query(self, qid: str, text: str) -> None:
        try:
            self._call("answerCallbackQuery", {"callback_query_id": qid, "text": text})
        except PhoneError:
            pass

    def _audit(self, cid: str, approve: bool) -> None:
        from ..audit import AuditLog
        from ..config import audit_log_path
        try:
            AuditLog(audit_log_path(self.app.home)).record(
                "phone_answer", {"confirm": cid}, verdict="allow" if approve else "deny",
                auto_allowed=False, confirmed=True, reason="answered from the phone")
        except Exception:
            pass
