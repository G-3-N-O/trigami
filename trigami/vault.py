"""The login vault (build 69, package B5; design: docs/designs/LOGIN_VAULT_DESIGN_1.13.0.md, changed by the Opus review of that note).

A saved login is typed into a web page by Trigami itself, never by the model. The model sees only a handle such as
"login: example.com (sam)". It ships OFF; the switch, and every add, view, replace and delete, work only at this computer's own screen.

WHERE EACH RULE IS ENFORCED (every line names the function a reviewer can read and the test that checks it)

  V-S1/S2/S3  secrets only in Windows Credential Manager, no file        keystore.vault_store / vault_accounts; tests test_V_S_*
  V-S4        size, count, address limits                                 add_entry, normalize_origin
  V-S5        delete removes both records and verifies                    delete_entry
  V-M1/M3     exact origin, both records agree                            find_matches, read_secret
  Q1          no fill while Braveheart is on; turning it on clears        check_gate (reason braveheart), on_braveheart, broker.set_braveheart
  Q2          contexts: screen/phone/job/schedule ask, worker/unknown never   CONTEXT_RULES, check_gate
  Q3          no screenshot of a document that received a fill; no .value   browser.Browser.screenshot, browser.FACTS_JS controlText
  H1          no fill while any app-started command is alive; browser     shell_busy, close_filled_browsers, browser.BrowserTools._guard_shell
              closed before the next shell
  H2          CDP events scrubbed when stored                              cdp.Cdp._keep, cdp.clean_event
  H3          meta and secret records signed with the Wisdom key           sign_meta, sign_joint, read_meta, read_secret
  M4          redact registration, pinned; a failed registration stops    register_secret, fill_login
  M5          form action/formaction re-check, no GET forms                browser.VAULT_FILL_FN, browser.VAULT_GUARD_JS
  M6          password manager/autofill/leak detection off, p-* cleanup    browser.Browser._write_prefs, browser.sweep_profiles
  M7          ASCII host as the browser computes it                        normalize_origin, browser.Browser.vault_origin
  M8          no fill or admin while desktop control is on                 desktop_control_active, check_gate
  L9          mode == "web", no universal access, scroll before check      browser.Browser.vault_fill, browser.VAULT_FILL_FN
  V-A         card per site and chat, "always", audit before and after    ask_for_fill, fill_login
  V-X         every route local-only                                       ui/vault_api.py

Nothing here writes a password to a file, a log, the audit record, a prompt or a chat.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import struct
import sys
import threading
import time
import unicodedata
import weakref
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import urlsplit

from . import redact
from .providers import keystore

SWITCH_KEY = "vault_enabled"
BH_ALLOW = "allow_braveheart"   # build 84: what the card returns when Braveheart (not a person) pressed "allow": the fill goes ahead, no "yes for this chat" is kept
FILL_RULE = "vault.fill"
MAX_LOGINS = 100
MAX_RECORD_CHARS = 1200
PASSWORD_MIN, PASSWORD_MAX = 6, 500
USER_MAX, LABEL_MAX = 100, 40
CODE_KEEP = 12  # one-time codes kept registered (pinned) for scrubbing; older ones are dropped

# What the model is told when something is refused (rule V-F6). The reason code goes to the audit record.
REASONS = {
    "off": "Saved logins are switched off. Ask the person to turn them on in Settings at their computer.",
    "no_match": "No saved login matches this page.",
    "not_https": "Saved logins are used only on secure (https) pages.",
    "frame": "The sign-in box is not part of this page itself, so it was not filled.",
    "no_field": "No sign-in box was found that this login can be used in.",
    "ambiguous": "More than one possible sign-in box was found, or one is covered, so nothing was filled.",
    "cross_site": "This form would send the sign-in to another website, so nothing was filled.",
    "get_form": "This form would put the sign-in in the web address, so nothing was filled.",
    "no_form": "The sign-in box is not inside a form, so it was not filled.",
    "signup": "This looks like a sign-up or change-password form, not a sign-in.",
    "changed": "The page changed while filling. Read the page again.",
    "declined": "The person said no. Do not try again unless they ask.",
    "unattended": "Saved logins are not used when no person is present.",
    "unsupported_browser": "Saved logins work only in Trigami's own browser profile.",
    "no_code": "This login has no one-time code saved, or the page splits the code over several boxes.",
    "audit": "The sign-in could not be recorded, so it was not done.",
    "braveheart": "Saved logins are not used while Braveheart is on.",
    "shell_running": "Saved logins are not used while a command started by Trigami is still running. Try again when it has ended.",
    "desktop": "Saved logins are not used while desktop control is on.",
    "failed": "The sign-in could not be completed.",
    "no_page": "There is no page open yet. Open the sign-in page first, then ask again.",
    "bad_choice": "Say which saved login to use with the number shown on the page.",
    "path_off": "Saved logins are not switched on for this kind of browser.",
    "needs_ok": "This login is not allowed in runs where nobody is watching. The person can change that in Settings.",
    "eyes": "The visible browser could not be hidden from screen watching, so nothing was filled.",
    "ext_unpaired": "The browser extension is not connected, or it needs an update.",
}
HANDLE_NOTE = ('A saved login is available for this page: {handles}. Use browse with action "login" to sign in; you cannot see the password.')

# Run contexts (Q2). A harness fact, never a model claim. `worker` and `unknown` never fill; the rest ask (or honor "always").
CONTEXT_RULES = {"screen": True, "phone": True, "job": True, "schedule": False, "worker": False, "unknown": False}

_lock = threading.RLock()
_yes: dict[tuple[str, str, str, str], str] = {}   # (chat id, run kind, run origin, entry id) -> the entry's meta MAC when the person said yes (memory only)
_recent_codes: list[str] = []


def _keep_code(c: str) -> None:
    """Build 82: remember a one-time code that was just registered for scrubbing, newest last, at most CODE_KEEP of them.
    A code already in the list moves to the end instead of being added twice, and only codes that fall out of the kept list
    are unregistered (before, a sixth fill inside one 30 s window unregistered the very code it was about to type)."""
    with _lock:  # review: two fills of the same code at once must not race on the list
        if c in _recent_codes:
            _recent_codes.remove(c)
        _recent_codes.append(c)
        keep = _recent_codes[-CODE_KEEP:]
        for old in _recent_codes[:-CODE_KEEP]:
            if old not in keep:
                redact.unregister(old)
        _recent_codes[:] = keep
_cache: dict = {"at": 0.0, "rows": None}
_browsers: "weakref.WeakSet" = weakref.WeakSet()   # BrowserTools that hold a browser that received a fill
_toolboxes: "weakref.WeakSet" = weakref.WeakSet()  # every Toolbox (for the app-wide "is a command alive" check)
_desktop_on = False
_notified: dict[tuple[str, str], None] = {}       # (run id, entry id) -> None: the "wanted to sign in" notice goes out once per run per login
_last_home = None                                  # the config home of the latest Context (on_braveheart reads the switch there)
UNATTENDED_KINDS = ("job", "schedule", "worker")   # runs where nobody is at a card


class VaultError(Exception):
    """A refusal with a reason code. `code` is in REASONS; the text is the fixed sentence, never page or browser text."""

    def __init__(self, code: str):
        super().__init__(REASONS.get(code, REASONS["failed"]))
        self.code = code


# ---- desktop control flag (M8) ------------------------------------------------------------------------------------------
def set_desktop_control_active(on: bool) -> None:
    """The desktop-control module (trigami/desktop/) calls this when its switch or a session turns on or off."""
    global _desktop_on
    _desktop_on = bool(on)


def desktop_control_active() -> bool:
    """True while desktop control is on. Fails closed: a desktop module that exists but cannot answer counts as on."""
    if _desktop_on:
        return True
    mod = sys.modules.get("trigami.desktop")
    if mod is None:
        return False
    for name in ("active", "is_active", "control_active"):
        fn = getattr(mod, name, None)
        if callable(fn):
            try:
                return bool(fn())
            except Exception:
                return True
    return False


# ---- the switch ----------------------------------------------------------------------------------------------------------
def available() -> bool:
    return keystore.vault_available()


def enabled(home) -> bool:
    """True only for a verified, blessed "1" on a computer with Windows Credential Manager. Any doubt reads off (like home_trust.get)."""
    try:
        if not available():
            return False
        from . import tripwire
        from .wisdom import Wisdom, read_signed
        with Wisdom(home)._conn() as c:
            value, tampered = read_signed(c, SWITCH_KEY, True)
        if tampered or value != "1":
            return False
        held = tripwire.held(home, "setting")
        if SWITCH_KEY in held or tripwire.HOLD_ALL in held:
            return False
        return tripwire.blessed_value(home, "setting", SWITCH_KEY) == "1"
    except Exception:
        return False


def set_enabled(home, on: bool) -> bool:
    from .wisdom import Wisdom
    w = Wisdom(home)
    with w._txn() as c:
        w._put_signed(c, SWITCH_KEY, "1" if on else "0")
    if not on:
        clear_memory()
        close_filled_browsers()
    return enabled(home)


# ---- addresses (M7) -----------------------------------------------------------------------------------------------------
_DEVIATION = set("ßς‌‍­ͅ᠋᠌᠍⁠﻿")  # where IDNA2003 and the browser (UTS 46) disagree
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_BAD_SUFFIX = ("local", "localhost", "internal", "localdomain", "lan", "home", "corp", "intranet", "test", "invalid", "arpa", "onion", "example")


def normalize_origin(raw: object) -> tuple[str, str]:
    """(`https://host` with the host in ASCII form, "") or ("", a plain refusal). https only, port 443, a public DNS name, no user or
    password in the address. Characters where Python's IDNA (2003) and the browser's (UTS 46) differ are refused, and so is anything that
    does not round-trip; the matching at fill time uses the origin the browser itself reports, so a disagreement can only mean no match."""
    s = str(raw if raw is not None else "").strip()
    if not s or len(s) > 300:
        return "", "Type the web address of the sign-in page, for example https://accounts.example.com"
    if any(ord(c) < 33 or c in "\\" for c in s):
        return "", "That address has characters that are not allowed."
    if "://" not in s:
        s = "https://" + s
    try:
        parts = urlsplit(s)
        port = parts.port
    except ValueError:
        return "", "That is not a valid web address."
    if parts.scheme.lower() == "http":
        return "", "Only secure addresses (https) can be saved."
    if parts.scheme.lower() != "https":
        return "", "Only secure addresses (https) can be saved."
    if "@" in parts.netloc or parts.username or parts.password:
        return "", "An address with a user name or password in it cannot be saved."
    if port not in (None, 443):
        return "", "Only the standard secure port (443) can be used."
    host = (parts.hostname or "").strip()
    if not host or host.endswith("."):
        return "", "That address has no usable host name."
    if any(c in _DEVIATION for c in host):
        return "", "That host name has characters that browsers and Trigami could read differently."
    for ch in host:
        cat = unicodedata.category(ch)
        if not (ch in "-." or cat[0] in "LNM"):
            return "", "That host name has characters that are not allowed."
    if unicodedata.normalize("NFC", host) != host:
        return "", "That host name is not written in a standard form."
    try:
        ascii_host = host.encode("idna").decode("ascii").lower() if not host.isascii() else host.lower()
        if not host.isascii() and ascii_host.encode("ascii").decode("idna") != host.lower():
            return "", "That host name does not convert cleanly. Use the form that starts with xn-- instead."
    except (UnicodeError, ValueError):
        return "", "That host name could not be converted."
    labels = ascii_host.split(".")
    if len(labels) < 2 or len(ascii_host) > 253 or not all(_LABEL.fullmatch(x) for x in labels):
        return "", "That is not a public web address."
    for lab in labels:
        if lab.startswith("xn--"):
            try:
                if lab.encode("ascii").decode("idna").encode("idna").decode("ascii") != lab:
                    return "", "That host name does not convert cleanly."
            except (UnicodeError, ValueError):
                return "", "That host name could not be converted."
    tld = labels[-1]
    try:
        ipaddress.ip_address(ascii_host)
        return "", "Use a web address with a name, not a number."
    except ValueError:
        pass
    if tld.isdigit() or tld.startswith("0x") or tld in _BAD_SUFFIX or not (tld.isalpha() or tld.startswith("xn--")):
        return "", "That is not a public web address."
    return "https://" + ascii_host, ""


def origin_host(origin: str) -> str:
    return urlsplit(origin).hostname or ""


# ---- time-based codes (RFC 6238, standard library only) -------------------------------------------------------------------
def parse_seed(raw: object) -> tuple[str, str]:
    """(normalized Base32 seed, "") from a seed or an otpauth:// link, or ("", a refusal). Only the common kind is supported:
    SHA-1, 6 digits, 30 seconds."""
    s = str(raw or "").strip()
    if not s:
        return "", ""
    if s.lower().startswith("otpauth://"):
        try:
            from urllib.parse import parse_qs
            q = parse_qs(urlsplit(s).query)
        except ValueError:
            return "", "That one-time-code link could not be read."
        if q.get("algorithm", ["SHA1"])[0].upper() != "SHA1" or q.get("digits", ["6"])[0] != "6" or q.get("period", ["30"])[0] != "30":
            return "", "Only the common 6-digit, 30-second kind of one-time code is supported."
        s = (q.get("secret") or [""])[0]
    s = re.sub(r"[\s-]", "", s).upper().rstrip("=")
    if not re.fullmatch(r"[A-Z2-7]{10,128}", s):
        return "", "That one-time-code key is not valid."
    try:
        base64.b32decode(s + "=" * (-len(s) % 8))
    except (binascii.Error, ValueError):
        return "", "That one-time-code key is not valid."
    return s, ""


def totp(seed: str, now: float | None = None, offset: int = 0) -> str:
    key = base64.b32decode(seed + "=" * (-len(seed) % 8))
    counter = int((time.time() if now is None else now) // 30) + offset
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = mac[-1] & 0x0F
    return f"{(struct.unpack('>I', mac[o:o + 4])[0] & 0x7FFFFFFF) % 1000000:06d}"


# ---- records, signed with the key home_trust and the Wisdom settings use (H3) -----------------------------------------------
def _key() -> bytes:
    from .wisdom import wisdom_key
    return wisdom_key()


def _canon(d: dict) -> bytes:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def sign_meta(meta: dict) -> str:
    body = {k: v for k, v in meta.items() if k != "mac"}
    return hmac.new(_key(), b"vault-meta\0" + str(meta.get("id", "")).encode() + b"\0" + _canon(body), hashlib.sha256).hexdigest()


def sign_joint(meta: dict, secret: dict) -> str:
    mbody = {k: v for k, v in meta.items() if k != "mac"}
    sbody = {k: v for k, v in secret.items() if k != "mac2"}
    return hmac.new(_key(), b"vault-joint\0" + str(meta.get("id", "")).encode() + b"\0" + hashlib.sha256(_canon(mbody)).hexdigest().encode()
                    + b"\0" + _canon(sbody), hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class Entry:
    """What a listing may carry: no password and no seed attribute exists here (rule V-X2)."""
    id: str
    origin: str
    username: str
    label: str
    always: bool          # kept for build 69 callers and for rollback: always == (use != "ask")
    has_totp: bool
    created: str
    mac: str
    ok: bool = True
    use: str = "ask"                # "ask" | "present" | "unattended" (build 77); derived from `always` for a record without it
    act_unattended: bool = False    # only true with use == "unattended"
    source: str = ""                # "" for a login typed into Trigami (informational)

    @property
    def host(self) -> str:
        return origin_host(self.origin)

    def handle(self) -> str:
        return f"login: {self.host} ({self.label or self.username})"

    def row(self) -> dict:
        return {"id": self.id, "address": self.origin, "host": self.host, "username": self.username, "label": self.label,
                "always": self.always, "has_totp": self.has_totp, "created": self.created, "ok": self.ok,
                "use": self.use, "act_unattended": self.act_unattended, "source": self.source}


def _clean_text(v: object, limit: int) -> str:
    return "".join(ch for ch in str(v or "") if ch.isprintable() and ch not in "\r\n\t")[:limit].strip()


def _store():
    st = keystore.vault_store()
    if st is None or getattr(st, "kind", "") != keystore.VAULT_KIND:
        raise VaultError("off")
    return st


def _use_of(m: dict) -> str:
    """A record's level. Missing `use` (a build-69 record) comes from `always`; an unknown value reads "ask" (the safe end)."""
    if "use" not in m:
        return "present" if m.get("always") is True else "ask"
    u = m.get("use")
    return u if isinstance(u, str) and u in LEVELS else "ask"


def read_meta(entry_id: str) -> Entry | None:
    """The entry for `meta:<id>` if its signature is good (a bad one returns a not-ok entry; a missing record returns None)."""
    st = _store()
    raw = st.get(f"meta:{entry_id}")
    if raw is None:
        return None
    try:
        m = json.loads(raw)
        good = (isinstance(m, dict) and m.get("v") == 1 and m.get("id") == entry_id and isinstance(m.get("mac"), str)
                and hmac.compare_digest(m["mac"], sign_meta(m)))
        origin, err = normalize_origin(m.get("origin")) if good else ("", "x")
        if not good or err or origin != m.get("origin"):
            return Entry(entry_id, "", "", "", False, False, "", "", ok=False)
        use = _use_of(m)
        return Entry(entry_id, origin, str(m.get("username", "")), str(m.get("label", "")), use != "ask",
                     m.get("has_totp") is True, str(m.get("created", "")), m["mac"], True, use,
                     use == "unattended" and m.get("act_unattended") is True, str(m.get("source", ""))[:20])
    except Exception:
        return Entry(entry_id, "", "", "", False, False, "", "", ok=False)


def list_entries(fresh: bool = False) -> list[Entry]:
    """Every saved login, read from the `meta:` records only (never a secret record, rule V-S3)."""
    with _lock:
        if not fresh and _cache["rows"] is not None and time.monotonic() - _cache["at"] < 30:
            return list(_cache["rows"])
    ids = sorted({a[5:] for a in keystore.vault_accounts("meta:") if a.startswith("meta:")})
    rows = [e for e in (read_meta(i) for i in ids) if e is not None]
    rows.sort(key=lambda e: (e.host, e.username))
    with _lock:
        _cache.update(at=time.monotonic(), rows=rows)
    return list(rows)


def _drop_cache() -> None:
    with _lock:
        _cache.update(at=0.0, rows=None)


def find_matches(origin: str, fresh: bool = False) -> list[Entry]:
    """Entries whose saved origin equals `origin` exactly (V-M1): same scheme, ASCII host and port, nothing else."""
    if not isinstance(origin, str) or not origin.startswith("https://"):
        return []
    return [e for e in list_entries(fresh) if e.ok and e.origin == origin]


def read_secret(entry: Entry) -> dict:
    """The verified secret record of `entry`: {"password", "totp"}. Raises VaultError("failed") on anything odd (missing, bad
    signature, an origin that differs from the meta record). Only the fill and the admin edit paths call this."""
    st = _store()
    raw_m = st.get(f"meta:{entry.id}")
    raw_s = st.get(f"secret:{entry.id}")
    try:
        m, s = json.loads(raw_m or ""), json.loads(raw_s or "")
        if (not isinstance(m, dict) or not isinstance(s, dict) or m.get("id") != entry.id or s.get("id") != entry.id
                or not hmac.compare_digest(str(m.get("mac")), sign_meta(m)) or not hmac.compare_digest(str(s.get("mac2")), sign_joint(m, s))
                or m.get("origin") != s.get("origin") or m.get("origin") != entry.origin or not isinstance(s.get("password"), str)):
            raise VaultError("failed")
        return {"password": s["password"], "totp": s.get("totp") if isinstance(s.get("totp"), str) else "", "meta": m}
    except VaultError:
        raise
    except Exception:
        raise VaultError("failed") from None


def _write(entry_id: str, meta: dict, secret: dict) -> None:
    meta = {**meta, "id": entry_id}
    secret = {**secret, "id": entry_id, "origin": meta["origin"], "v": 1}
    meta["mac"] = sign_meta(meta)
    secret["mac2"] = sign_joint(meta, secret)
    m, s = json.dumps(meta, ensure_ascii=True), json.dumps(secret, ensure_ascii=True)
    if len(m) > MAX_RECORD_CHARS or len(s) > MAX_RECORD_CHARS:
        raise VaultError("failed")
    st = _store()
    st.set(f"secret:{entry_id}", s)
    st.set(f"meta:{entry_id}", m)
    _drop_cache()


def _store_problem(exc: VaultError) -> str:
    return "Saved logins need Windows Credential Manager, which is not available here." if exc.code == "off" else "That login is too long to store."


def register_secret(value: str) -> bool:
    """Pin a secret in redact before it goes anywhere (M4). False when it could not be registered; the caller then stops."""
    return bool(value) and redact.register(value, pinned=True) and redact.is_registered(value)


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def add_entry(address: str, username: str, password: str, label: str = "", seed: str = "", use: str = "ask", act_unattended: bool = False) -> Entry:
    """Save a new login. Returns the (secret-free) entry. Raises ValueError with a plain sentence."""
    origin, err = normalize_origin(address)
    if err:
        raise ValueError(err)
    user, lab = _clean_text(username, USER_MAX), _clean_text(label, LABEL_MAX)
    if not user:
        raise ValueError("Type the user name for this login.")
    if not isinstance(password, str) or not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
        raise ValueError(f"The password must be {PASSWORD_MIN} to {PASSWORD_MAX} characters.")
    totp_seed, serr = parse_seed(seed)
    if serr:
        raise ValueError(serr)
    if use not in LEVELS:
        raise ValueError("Choose how Trigami may use this login.")
    existing = list_entries(fresh=True)
    if len(existing) >= MAX_LOGINS:
        raise ValueError(f"At most {MAX_LOGINS} logins can be saved.")
    if any(e.origin == origin and e.username == user for e in existing):
        raise ValueError("That login is already saved. Replace its password instead.")
    entry_id = secrets.token_hex(8)
    meta = {"v": 1, "origin": origin, "username": user, "label": lab, "always": use != "ask", "use": use,
            "act_unattended": use == "unattended" and act_unattended is True, "source": "", "has_totp": bool(totp_seed), "created": _today()}
    try:
        _write(entry_id, meta, {"password": password, "totp": totp_seed})
    except VaultError as exc:
        raise ValueError(_store_problem(exc)) from None
    except Exception:
        raise ValueError("Windows could not save it.") from None
    register_secret(password)
    if totp_seed:
        register_secret(totp_seed)
    return read_meta(entry_id)  # type: ignore[return-value]


def _entry_or_fail(entry_id: str) -> Entry:
    e = read_meta(entry_id) if re.fullmatch(r"[0-9a-f]{16}", str(entry_id)) else None
    if e is None or not e.ok:
        raise ValueError("That saved login was not found or is damaged. Delete it and save it again.")
    return e


def update_entry(entry_id: str, *, username=None, label=None, always=None, use=None, act_unattended=None, password=None, seed=None) -> Entry:
    """Change a login's user name, label, "always" flag, password or code seed. The old password is never read out; the record is signed again."""
    e = _entry_or_fail(entry_id)
    try:
        cur = read_secret(e)
    except VaultError:
        raise ValueError("That saved login is damaged. Delete it and save it again.") from None
    meta = {k: v for k, v in cur["meta"].items() if k != "mac"}
    secret = {"password": cur["password"], "totp": cur["totp"]}
    if username is not None:
        meta["username"] = _clean_text(username, USER_MAX)
        if not meta["username"]:
            raise ValueError("Type the user name for this login.")
    if label is not None:
        meta["label"] = _clean_text(label, LABEL_MAX)
    # `use` wins over `always`; `always=True` means "present", `always=False` means "ask".
    if use is None and always is not None:
        use = "present" if always else "ask"
    if use is not None and use not in LEVELS:
        raise ValueError("Choose how Trigami may use this login.")
    new_use = use if use is not None else _use_of(meta)
    tick = act_unattended if act_unattended is not None else meta.get("act_unattended") is True
    meta["use"] = new_use
    meta["always"] = new_use != "ask"
    meta["act_unattended"] = new_use == "unattended" and tick is True
    meta.setdefault("source", "")
    if password is not None:
        if not isinstance(password, str) or not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
            raise ValueError(f"The password must be {PASSWORD_MIN} to {PASSWORD_MAX} characters.")
        secret["password"] = password
    if seed is not None:
        s, serr = parse_seed(seed)
        if serr:
            raise ValueError(serr)
        secret["totp"] = s
        meta["has_totp"] = bool(s)
    try:
        _write(entry_id, meta, secret)
    except VaultError as exc:
        raise ValueError(_store_problem(exc)) from None
    except Exception:
        raise ValueError("Windows could not save it.") from None
    for v in (secret["password"], secret["totp"]):
        if v:
            register_secret(v)
    for k in [k for k in _yes if k[-1] == entry_id]:
        _yes.pop(k, None)  # an edit ends every "yes for this chat" for that login
    return read_meta(entry_id)  # type: ignore[return-value]


def delete_entry(entry_id: str) -> bool:
    """Delete both records, then read both back (V-S5). True when both are gone. Also forgets the values in redact and the chat memory."""
    if not re.fullmatch(r"[0-9a-f]{16}", str(entry_id)):
        return False
    st = _store()
    try:
        raw = st.get(f"secret:{entry_id}")
        if raw:
            s = json.loads(raw)
            for v in (s.get("password"), s.get("totp")):
                if isinstance(v, str) and v:
                    redact.unregister(v)
    except Exception:
        pass
    st.delete(f"meta:{entry_id}")
    st.delete(f"secret:{entry_id}")
    for k in [k for k in _yes if k[-1] == entry_id]:
        _yes.pop(k, None)
    _drop_cache()
    return st.get(f"meta:{entry_id}") is None and st.get(f"secret:{entry_id}") is None


def delete_all() -> tuple[int, bool]:
    """(how many logins were removed, whether every record is gone). Also removes orphan records."""
    ids = {a[5:] for a in keystore.vault_accounts("meta:")} | {a[7:] for a in keystore.vault_accounts("secret:")}
    n, ok = 0, True
    for i in sorted(ids):
        done = delete_entry(i)
        n += 1 if done else 0
        ok = ok and done
    return n, ok


# ---- per-chat memory, cards, Braveheart (V-A, Q1) -------------------------------------------------------------------------
def clear_memory() -> None:
    with _lock:
        _yes.clear()


def on_braveheart(on: bool, home=None) -> None:
    """The broker calls this when Braveheart is switched on: every "yes for this chat" is forgotten and every browser that received a
    fill is closed (Q1). Build 77: with the vault_braveheart switch on (for `home`, or the home of the latest run) Braveheart no longer
    ends them: the person chose to allow saved logins there."""
    if on:
        h = home if home is not None else _last_home
        if h is not None and switch(h, "vault_braveheart"):
            return
        clear_memory()
        close_filled_browsers()


def note_filled(bt) -> None:
    _browsers.add(bt)


def close_filled_browsers() -> int:
    """Close every browser that received a fill (H1, Q1). Returns how many."""
    n = 0
    for bt in list(_browsers):
        try:
            bt.close()
            n += 1
            _browsers.discard(bt)
        except Exception:
            pass  # a browser that failed to close stays listed, so the next call retries
    return n


_baseline: set[int] | None = None  # the app's own long-lived children (tool servers, helpers) when the first toolbox was made


def watch_toolbox(tb) -> None:
    """Remember a toolbox (its job set is read by shell_busy). The first call also records the children the app already has: those are
    not "commands started by this app" (a decision for the owner is in the package report)."""
    global _baseline
    if _baseline is None:
        try:
            from .ui import procsweep
            _baseline = set(procsweep.descendants(os.getpid(), procsweep.list_processes()))
        except Exception:
            _baseline = set()
    _toolboxes.add(tb)


def shell_busy() -> bool:
    """True while any command or code process this app started is alive, in any chat (H1): the browser's debugging port on 127.0.0.1 has
    no password, and a sandboxed command can still reach loopback. Every toolbox's job set is checked, and every process below this
    app's own except the vault browsers' own trees. A lister that fails counts as busy. Long-lived children of the app (a tool server)
    therefore block a fill too; that is deliberate."""
    try:
        for tb in list(_toolboxes):
            jobs = getattr(getattr(tb, "jobs", None), "_jobs", [])
            if any(j.active() for j in list(jobs)):
                return True
        from .ui import procsweep
        procs = procsweep.list_processes()
        if not procs:
            return True
        below = {pid: n for pid, n in procsweep.descendants(os.getpid(), procs).items() if pid not in (_baseline or ())}
        from . import browser as _b
        own: set[int] = set()
        for b in list(getattr(_b, "_LIVE", [])):
            proc = getattr(b, "proc", None)
            pid = getattr(proc, "pid", None)
            if pid:
                own.add(pid)
                own.update(procsweep.descendants(pid, procs))
        return any(pid not in own for pid in below)
    except Exception:
        return True


# AFTER_RULE and UNATTENDED_ASK: not used by the product since build 77 (unattended runs never raise a card; see after_decision). Kept only
# because older tests import them; nothing in the product reads them.
AFTER_RULE = "vault.after"
UNATTENDED_ASK = ("job", "schedule")

# ---- build 77 interface (docs/builds/BUILD77_WORK_PLAN.md, "Interface contract"). Other workers code against these names; the vault-core
# worker replaces the stub bodies below and keeps every name and signature.
PATHS = ("headless", "visible", "ext")          # where a fill happens: Trigami's invisible browser, its visible window, the person's own browser
LEVELS = ("ask", "present", "unattended")       # "How may Trigami use this login?", lowest to highest
SWITCH_KEYS = ("vault_ext", "vault_visible", "vault_unattended", "vault_braveheart")   # the wider switches (signed, off by default)


SWITCHES = {
    "vault_ext": ("Use saved logins in my own browser (through the Trigami extension)",
                  "Your browser may offer to save or sync the password, and anyone watching your screen sees the signed-in page."),
    "vault_visible": ("Use saved logins in a visible Trigami browser window",
                      "The signed-in page shows on your screen, where a person or a screen recorder can see it (the password itself stays masked)."),
    "vault_unattended": ("Use saved logins when nobody is watching (scheduled runs, worker mode, job loops)",
                         "Trigami can sign in and act as you on those sites with nobody there to stop a mistake."),
    "vault_braveheart": ("Use saved logins in Braveheart runs",
                         "With Braveheart the command sandbox is off, so a command the assistant runs could read your saved passwords straight out of Windows."),
}
LEVEL_LABELS = {"ask": "Ask me once per chat", "present": "Use without asking while I am here",
                "unattended": "Use without asking, even when nobody is watching"}
ACT_LABEL = "May also post, send, delete and download when nobody is watching"


def switch(home, key: str) -> bool:
    """True only for a verified, blessed "1" for one of SWITCH_KEYS, on a computer with Windows Credential Manager. Any doubt (unknown
    key, unsigned, wrong MAC, rollback, an open tripwire item, any error) reads off, exactly like `enabled`."""
    try:
        if key not in SWITCH_KEYS or not available():
            return False
        from . import tripwire
        from .wisdom import Wisdom, read_signed
        with Wisdom(home)._conn() as c:
            value, tampered = read_signed(c, key, True)
        if tampered or value != "1":
            return False
        held = tripwire.held(home, "setting")
        if key in held or tripwire.HOLD_ALL in held:
            return False
        return tripwire.blessed_value(home, "setting", key) == "1"
    except Exception:
        return False


def set_switch(home, key: str, on: bool) -> bool:
    """Write one wider switch (signed). Turning it off forgets every "yes for this chat" and closes filled browsers. Returns what
    `switch` now reads. ValueError for a key that is not in SWITCH_KEYS."""
    if key not in SWITCH_KEYS:
        raise ValueError("Unknown saved-login setting.")
    from .wisdom import Wisdom
    w = Wisdom(home)
    with w._txn() as c:
        w._put_signed(c, key, "1" if on else "0")
    if not on:
        clear_memory()
        close_filled_browsers()
    return switch(home, key)


def switches(home) -> dict:
    return {k: switch(home, k) for k in SWITCH_KEYS}


def unlock_all(home) -> list:
    """Turn on the four wider switches; returns the keys set. Never touches `vault_enabled` or any login's level (the route writes the audit rows)."""
    done = []
    for k in SWITCH_KEYS:
        if set_switch(home, k, True):   # only a switch that now reads on counts (a write that did not hold is not reported as set)
            done.append(k)
    return done


def is_raise(entry, use=None, act_unattended=None) -> bool:
    """True when the new level ranks higher than `entry`'s, or the act-unattended tick goes from off to on (what a home device may not do)."""
    new_use = use if use is not None else entry.use
    if new_use not in LEVELS:
        return True
    if LEVELS.index(new_use) > LEVELS.index(entry.use if entry.use in LEVELS else "ask"):
        return True
    new_tick = (act_unattended is True) if act_unattended is not None else entry.act_unattended
    return new_use == "unattended" and new_tick and not entry.act_unattended


def _notify_once(ctx, ent) -> None:
    """One notice per run per login (handle facts only, never a value). A failed send never blocks the run."""
    key = (str(getattr(ctx, "run_id", "") or getattr(ctx, "chat_id", "")), ent.id)
    with _lock:
        if key in _notified:
            return
        _notified[key] = None
        while len(_notified) > 500:
            _notified.pop(next(iter(_notified)), None)
    text = f"A {ctx.kind} run wanted to sign in to {ent.host} as {ent.username}. Allow it in Settings > Saved logins if you want that."
    try:
        fn = getattr(ctx, "notify", None)
        if fn is not None:
            fn(text)
    except Exception:
        pass


def after_decision(bt, what: str) -> str:
    """Called by the browse tool for a risky step (`what`, plain words such as "download a file") in a browser that has signed in with a
    saved login. '' means go ahead; anything else is the "error: ..." sentence for the model. Screen and phone runs: always ''. Job,
    schedule and worker runs (nobody at a card): the step goes ahead only when vault_unattended is on AND the login that signed this
    browser in has use "unattended" with the act tick; otherwise it is refused at once (never a card) and the person is told once."""
    ctx = get_context(bt)
    if ctx is None or ctx.kind not in UNATTENDED_KINDS or not signed_in(getattr(bt, "_browser", None)):
        return ""
    ent = None
    try:
        eid = str(getattr(bt, "vault_signed_by", "") or "")
        ent = read_meta(eid) if re.fullmatch(r"[0-9a-f]{16}", eid) else None
        if ent is not None and not ent.ok:
            ent = None
        bh_open = _bh_open(ctx)
        if ent is not None and (bh_open or (switch(ctx.home, "vault_unattended") and ent.use == "unattended" and ent.act_unattended)):
            extra = {"by": "braveheart"} if bh_open else {}   # build 84: the line "Ask before using a saved login" is off
            if _audit(ctx, "vault_after", decision="auto", login=ent.handle(), step=redact.scrub(what)[:200], run_kind=ctx.kind, **extra):
                return ""
            return "error: the step could not be recorded, so it was not done"
    except Exception:
        pass
    if ent is not None:
        _notify_once(ctx, ent)
    return f"error: This run is signed in and nobody is watching; this login is not allowed to {what} without you."


def signed_in(b) -> bool:
    """True once this browser has moved on from a document that received a fill to a later document of a filled origin (the sign-in went
    through). Sticky for the life of the browser."""
    if getattr(b, "vault_signed_in", False):
        return True
    try:
        filled = getattr(b, "filled", None)
        if not filled:
            return False
        frame = b._main_frame()
        origin = b.vault_origin() if frame else ""
        if frame and origin and str(frame.get("loaderId", "")) not in filled and origin in set(filled.values()):
            b.vault_signed_in = True
            return True
    except Exception:
        pass
    return False


@dataclass
class Context:
    """What the session tells the vault about this run (all facts from the harness, never from the model). A missing or failing
    `login_context` callable is the same as kind "unknown", which never fills."""
    kind: str
    chat_id: str
    home: object
    braveheart: Callable[[], bool]
    ask: Callable[..., str]              # (card text, rule=FILL_RULE) -> the pressed button id ("allow") or "" for no answer
    audit: Callable[..., bool]           # (kind, **fields) -> True when the row was written
    origin: str = ""                     # the run's raw origin ("telegram", "remote_ui", ...): a yes is never shared across origins
    run_id: str = ""                     # build 77: one notice per run per login is counted by this id
    notify: Callable[[str], None] | None = None   # build 77: sends a handle-only notice (Notifier.vault_needs_ok); a failure is ignored
    bh_open: Callable[[], bool] | None = None     # build 84: () -> True while Braveheart is on and its line "Ask before using a saved login" is OFF


def context_for(app, run_id: str, chat_id: str, kind: str, is_canceled: Callable[[], bool] = lambda: False, origin: str = "",
                bh_run: bool = False) -> Context:
    """The Context the session builds for a run (the line to add in session.py is in the package report). Uses the app's broker for the
    card (rule vault.fill: never answered by a setting; Braveheart presses it only through its line, and the wait never does) and its audit log. `by` (who pressed the button) goes into the
    audit rows of the fill. `origin` is the run's raw origin: an answer from the paired phone (a Telegram button) counts only for a run
    that started over Telegram (origin "telegram"); a run from a phone or computer browser on the network has kind "phone" too, and
    only this computer's own screen may approve its fill cards."""
    global _last_home
    _last_home = app.home
    seen = {"by": ""}

    def notify(text: str) -> None:
        n = getattr(app, "notifier", None)
        if n is None:
            from .ui.notify_api import notifier
            n = notifier(app)
        n.vault_needs_ok(text, chat_id)

    def ask(text: str, rule: str = FILL_RULE) -> str:
        labels = [("allow", "Allow for this chat"), ("no", "No")] if rule == FILL_RULE else [("allow", "Allow this step"), ("no", "No")]
        seen["by"] = ""
        from .ui.broker import NEVER_AUTO_RULES, clean
        if rule not in NEVER_AUTO_RULES:
            raise ValueError("a choice card must use a locked rule")
        broker = app.broker
        if getattr(broker, "_closed", False) or is_canceled():
            return ""
        pending = broker._ask_pending(run_id, is_canceled, "browse", "", text, rule, True, None,
                                      choices=[{"id": i, "label": clean(lab)} for i, lab in labels])
        if pending is None:
            return ""
        seen["by"] = str(getattr(pending, "by", "") or "")
        if not (pending.approved and pending.choice):
            return ""
        if seen["by"] == "phone" and not (kind == "phone" and origin == "telegram"):
            return ""  # the paired phone answers only a phone-kind run that came in over Telegram (never a job or any other kind); the screen answers the others
        if seen["by"] in ("braveheart", "braveheart-wait") and pending.choice == "allow":
            return BH_ALLOW  # build 84: Braveheart pressed it (a line turned off while the card was open); this fill goes ahead, nothing is remembered
        return pending.choice

    def audit(kind_: str, **fields) -> bool:
        from .audit import AuditLog
        from .config import audit_log_path
        if kind_.startswith("vault_fill") and fields.get("asked") not in (None, "", "card"):
            seen["by"] = str(fields["asked"])  # no button was pressed: the row says which rule allowed it
        if kind_.startswith("vault_fill") and seen["by"]:
            fields.setdefault("by", seen["by"])
        return AuditLog(audit_log_path(app.home), {"chat": chat_id, "run": run_id}).event(kind_, **fields)
    def bh_open() -> bool:  # build 84: this run is a Braveheart run, Braveheart is still on, and the line "Ask before using a saved login" is off
        if not bh_run or kind in ("worker", "unknown"):
            return False  # a run that started with Braveheart off (or a worker/unknown run) never gets the opening
        b = app.broker
        lines = getattr(b, "lines", None)
        return bool(getattr(b, "braveheart", False) and lines is not None and not lines.on("ask_logins"))
    return Context(kind, chat_id, app.home, lambda: bool(getattr(app.broker, "braveheart", True)), ask, audit, str(origin or ""), str(run_id or ""), notify,
                   bh_open)


RUN_KINDS = {"ui": "screen", "remote_ui": "phone", "tui": "screen", "telegram": "phone", "schedule": "schedule", "job": "job", "mcp": "worker"}


def kind_for_run(app, origin: str, job: bool = False) -> str:
    """The run kind for Q2, from facts the harness holds (never from the model): a job loop, a schedule, a task that came in over
    Telegram (the phone), a typed task at this screen or terminal, an MCP worker. Anything else (a benchmark, a name nobody knows) is
    "unknown", which never fills."""
    if job:
        return "job"
    return RUN_KINDS.get(str(origin or ""), "unknown")  # origin "telegram" is explicit; a screen run is never upgraded to a phone run


def get_context(bt) -> Context | None:
    fn = getattr(bt, "vault_ctx", None)
    if fn is None:
        return None
    try:
        c = fn()
        return c if isinstance(c, Context) else None
    except Exception:
        return None


def listed_for(bt) -> bool:
    """True when the browse tool should list the login action: switch on and a usable context (nothing about the vault is shown otherwise)."""
    c = get_context(bt)
    return bool(c and _kind_allowed(c) and enabled(c.home))


def note_for(bt, url: str) -> str:
    """The one line a page read may carry: the handles of logins whose origin equals this page's (V-M4). '' when none or not allowed."""
    try:
        c = get_context(bt)
        if not (c and _kind_allowed(c) and enabled(c.home)):
            return ""
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.port not in (None, 443) or not parts.hostname:
            return ""
        origin = "https://" + parts.hostname.lower()
        rows = find_matches(origin)
        if not rows:
            return ""
        handles = rows[0].handle() if len(rows) == 1 else "  ".join(f"[{i}] {e.handle()}" for i, e in enumerate(rows, 1))
        return HANDLE_NOTE.format(handles=handles)
    except Exception:
        return ""


# ---- the fill ---------------------------------------------------------------------------------------------------------------
def _kind_allowed(ctx) -> bool:
    """May a run of this kind fill at all? Screen, phone and job: as in build 69. Schedule and worker: only with vault_unattended. Unknown: never."""
    if CONTEXT_RULES.get(ctx.kind, False):
        return True
    return ctx.kind in ("schedule", "worker") and (_bh_open(ctx) or switch(ctx.home, "vault_unattended"))


def _bh_open(ctx) -> bool:
    """Build 84: Braveheart is on and its line "Ask before using a saved login" is OFF: Braveheart may use any saved login without asking.
    The per-login checks (the switches "Use with Braveheart" and "Use when nobody is watching", the login's level and its act tick)
    are then treated as allowed. The master switch "Saved logins", the site match and the vault's own refusals stay. Any doubt is False."""
    fn = getattr(ctx, "bh_open", None)
    try:
        return bool(fn()) if callable(fn) else False
    except Exception:
        return False


def check_gate(bt, ctx: Context, path: str | None = None) -> bool:
    """Every refusal that needs no page, in the design's D.3 order: raises VaultError(code). `path` (headless, visible, ext) adds the path
    switch; None skips it (the path is not known yet). Returns whether Braveheart is on. A running command is checked per login (`_shell_check`)."""
    if not enabled(ctx.home):
        raise VaultError("off")
    if desktop_control_active():
        raise VaultError("desktop")
    if path in ("visible", "ext") and not switch(ctx.home, "vault_visible" if path == "visible" else "vault_ext"):
        raise VaultError("path_off")
    try:
        brave = bool(ctx.braveheart())
    except Exception:
        brave = True
    if brave:
        if not _bh_open(ctx) and not switch(ctx.home, "vault_braveheart"):
            on_braveheart(True, ctx.home)   # build 69: the yeses are forgotten and filled browsers closed
            raise VaultError("braveheart")
    if not _kind_allowed(ctx):
        raise VaultError("unattended")
    return brave


def _shell_check(ctx: Context, ent: Entry, brave: bool) -> str:
    """"" when no command is alive; the switch name that relaxed the rule when one is alive but this login is `unattended` in a run that
    vault_unattended or vault_braveheart allowed (recorded as shell_running); else raises shell_running."""
    if not shell_busy():
        return ""
    if _bh_open(ctx):
        return "braveheart_line"   # build 84: Braveheart may use any saved login (recorded as shell_running)
    if ent.use == "unattended":
        if ctx.kind in UNATTENDED_KINDS and switch(ctx.home, "vault_unattended"):
            return "vault_unattended"
        if brave and switch(ctx.home, "vault_braveheart"):
            return "vault_braveheart"
    raise VaultError("shell_running")


def _level_mode(ctx: Context, entry: Entry) -> str:
    """The level table (design D.3): "level" (the login's level lets it fill), "remembered" (a yes for this chat), "card" (ask the person),
    or raises needs_ok (nobody to ask; one notice per run per login)."""
    kind = ctx.kind
    use = getattr(entry, "use", "present" if getattr(entry, "always", False) else "ask")   # a bare test double may carry only `always`
    if _bh_open(ctx):
        return "level"   # build 84: Braveheart with the line "Ask before using a saved login" off: the login's own level is not asked
    if kind == "job":
        ok = use != "ask"
    elif kind in ("schedule", "worker"):
        ok = use == "unattended"
    else:   # screen, phone
        if use != "ask":
            return "level"
        with _lock:
            if ctx.chat_id and _yes.get((ctx.chat_id, ctx.kind, ctx.origin, entry.id)) == entry.mac:
                return "remembered"
        return "card"
    if ok:
        return "level"
    _notify_once(ctx, entry)
    raise VaultError("needs_ok")


def ext_signin_allowed(bt) -> bool:
    """Build 78 (item 187). Side-effect-free: may the click that sends the sign-in form the vault just filled in the person's OWN browser go
    without the build-51 "send a sign-in or password form" card? True only when the vault would still allow a fill of the login that signed
    this browser in, in this run kind, WITHOUT a card: the vault and its own-browser switch are on, desktop control is off, Braveheart is
    off or its switch is on, the run kind may use the vault, that login is still saved and unchanged, and its level allows it here (job:
    anything but ask; schedule and worker: unattended; screen and phone: anything but ask, or a yes remembered for this chat). Never asks,
    notifies, writes an audit row or raises; any doubt is False."""
    try:
        ctx = get_context(bt)
        if ctx is None or not enabled(ctx.home) or desktop_control_active() or not switch(ctx.home, "vault_ext"):
            return False
        try:
            brave = bool(ctx.braveheart())
        except Exception:
            brave = True
        bh_open = _bh_open(ctx)
        if brave and not bh_open and not switch(ctx.home, "vault_braveheart"):
            return False
        if not _kind_allowed(ctx):
            return False
        eid = str(getattr(bt, "vault_signed_by", "") or "")
        ent = read_meta(eid) if re.fullmatch(r"[0-9a-f]{16}", eid) else None
        if ent is None or not ent.ok:
            return False
        kind = ctx.kind
        use = getattr(ent, "use", "ask")
        if kind == "job":
            level_ok = use != "ask"
        elif kind in ("schedule", "worker"):
            level_ok = use == "unattended"
        elif kind in ("screen", "phone"):
            level_ok = use != "ask"
            if not level_ok and ctx.chat_id:
                with _lock:
                    level_ok = _yes.get((ctx.chat_id, ctx.kind, ctx.origin, ent.id)) == ent.mac
        else:
            level_ok = False
        if bh_open:
            return True   # build 84: the login is still saved and unchanged; its level and the running-command rule are not asked
        if not level_ok:
            return False
        if shell_busy():   # mirror _shell_check without raising
            if use != "unattended":
                return False
            if not ((kind in UNATTENDED_KINDS and switch(ctx.home, "vault_unattended")) or (brave and switch(ctx.home, "vault_braveheart"))):
                return False
        return True
    except Exception:
        return False


def _where(path: str, device: str) -> str:
    if path == "visible":
        return " in a visible Trigami browser window"
    if path == "ext":
        return f" in your own browser ({device})" if device else " in your own browser"
    return ""


def _card(ctx: Context, entry: Entry, part: str, path: str = "headless", device: str = "") -> str:
    what = "the saved password and the one-time code" if part == "code" else "the saved password"
    text = (f"Trigami wants to sign in to {entry.host} as {entry.username}{_where(path, device)}. Trigami types {what} itself; the assistant never sees it.")
    try:
        answer = ctx.ask(text)
    except Exception:
        answer = ""
    if answer not in ("allow", BH_ALLOW):
        raise VaultError("declined")
    if ctx.chat_id and answer == "allow":  # no chat id, no memory: a yes is never kept under an empty key. Braveheart's own "allow" (build 84) is never kept: it is not a person's yes
        with _lock:
            _yes[(ctx.chat_id, ctx.kind, ctx.origin, entry.id)] = entry.mac
    return "card"


def ask_for_fill(ctx: Context, entry: Entry, part: str, path: str = "headless", device: str = "") -> str:
    # Not used by the product since build 77 (fill_login gates by level); kept because tests/test_build69_vault_f3.py still calls it.
    """"level" (the login's level allows it), "remembered" (a yes for this chat), or "card" (the person just said yes). Raises
    VaultError("declined") for a no and VaultError("needs_ok") where nobody can be asked."""
    mode = _level_mode(ctx, entry)
    return _card(ctx, entry, part, path, device) if mode == "card" else mode


def _audit(ctx: Context, kind: str, **fields) -> bool:
    try:
        return bool(ctx.audit(kind, **fields))
    except Exception:
        return False


def _allowed_by(path: str, ctx: Context, brave: bool, shell: str) -> list:
    out = []
    if path == "visible":
        out.append("vault_visible")
    elif path == "ext":
        out.append("vault_ext")
    if ctx.kind in ("schedule", "worker"):
        out.append("vault_unattended")
    if brave:
        out.append("vault_braveheart")
    if _bh_open(ctx):
        out.append("braveheart_line")
    if shell and shell not in out:
        out.append(shell)
    return out


def fill_login(bt, args: dict) -> str:
    """The `browse` action "login". Returns the plain answer for the model; never a value, a length or a page text."""
    ctx = get_context(bt)
    ent: Entry | None = None
    part = "sign_in"
    info: dict = {"run_kind": ctx.kind if ctx is not None else "unknown"}
    try:
        if ctx is None:
            raise VaultError("unattended")
        part = str(args.get("part") or "sign_in")
        if part not in ("sign_in", "code"):
            raise VaultError("bad_choice")
        check_gate(bt, ctx)
        b = bt._browser
        if b is None:
            raise VaultError("no_page")
        pf = getattr(b, "vault_path", None)
        path = pf() if callable(pf) else ""
        if path not in PATHS:
            raise VaultError("unsupported_browser")
        device = str(getattr(b, "name", "") or "")[:60] if path == "ext" else ""
        info.update(path=path, **({"device": device} if device else {}))
        brave = check_gate(bt, ctx, path)
        info["braveheart"] = brave
        if path == "ext":   # build 78: read the page again first (a site-permission prompt may have made an earlier read time out)
            refresh = getattr(bt, "_vault_refresh", None)
            if callable(refresh):
                refresh()
        origin = b.vault_origin()   # asked from the browser now: its own ASCII origin (V-M2, M7)
        if not origin.startswith("https://"):
            raise VaultError("not_https")
        matches = find_matches(origin, fresh=True)
        if not matches:
            raise VaultError("no_match")
        n = args.get("login")
        if len(matches) > 1 and n is None:
            raise VaultError("bad_choice")
        if n is not None:
            if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= len(matches):
                raise VaultError("bad_choice")
            ent = matches[n - 1]
        else:
            ent = matches[0]
        info.update(level=ent.use, source=ent.source)
        if path != "ext":
            note_filled(bt)  # before the card: a switch turned off while the card is open must still close this browser
        mode = _level_mode(ctx, ent)
        shell = _shell_check(ctx, ent, brave)
        asked = _card(ctx, ent, part, path, device) if mode == "card" else ("level" if mode == "level" else mode)
        if mode == "card":
            brave = check_gate(bt, ctx, path)  # the card can stay open for minutes: Braveheart, desktop control, the switch and commands are checked again
            shell = _shell_check(ctx, ent, brave)
        info.update(asked=asked, allowed_by=_allowed_by(path, ctx, brave, shell), shell_running=bool(shell), braveheart=brave)
        if _bh_open(ctx):
            info["by"] = "braveheart"   # build 84: the fill's audit rows say Braveheart allowed it (no card was shown)
        if not _audit(ctx, "vault_fill", decision="start", login=ent.handle(), part=part, context=ctx.kind, **info):
            raise VaultError("audit")
        rec = read_secret(ent)
        password, seed = rec["password"], rec["totp"]
        if part == "code" and not seed:
            raise VaultError("no_code")
        if not (register_secret(password) and (not seed or register_secret(seed))):
            raise VaultError("failed")
        code = ""
        if part == "code":
            now = time.time()
            for off in (-1, 0, 1):
                c = totp(seed, now, off)
                if register_secret(c):
                    _keep_code(c)
                if off == 0:
                    code = c
            if not redact.is_registered(code):
                raise VaultError("failed")
        try:
            bt.vault_filled_sites.add(origin_host(ent.origin))
            result = b.vault_fill(ent.origin, part, ent.username, password if part == "sign_in" else "", code)
        finally:
            password = seed = code = ""  # drop our references (Python cannot wipe memory; see the design note, section 9)
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise VaultError(str(result.get("reason")) if isinstance(result, dict) and result.get("reason") in REASONS else "failed")
        try:
            bt.vault_signed_by = ent.id   # which login signed this browser in (after_decision reads its level)
        except Exception:
            pass
        _audit(ctx, "vault_fill_result", decision="ok", login=ent.handle(), part=part, context=ctx.kind, **info)
        if part == "code":
            return f"Filled in the one-time code for {ent.handle()}. Nothing has been sent yet; submit the form when you are ready."
        return f"Filled in the sign-in for {ent.handle()}. Nothing has been sent yet; submit the form when you are ready."
    except VaultError as exc:
        if ctx is not None and exc.code not in ("audit",):
            _audit(ctx, "vault_fill_result", decision=exc.code, login=ent.handle() if ent else "", part=part, context=ctx.kind, **info)
        return f"error: {REASONS.get(exc.code, REASONS['failed'])}"
    except Exception:
        if ctx is not None:
            _audit(ctx, "vault_fill_result", decision="failed", login=ent.handle() if ent else "", part=part, context=ctx.kind, **info)
        return f"error: {REASONS['failed']}"
