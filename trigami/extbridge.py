"""The Trigami browser extension bridge (build 51).

Trigami's browsing normally drives its own clean browser profile. A person's own signed-in browser (Edge, Chrome,
Brave, Vivaldi, Opera) can instead be driven by the Trigami extension, which connects OUT to this server:

* **Pairing.** Settings > Connections shows a short one-time code (8 characters, single use, 10 minutes, locked after 10
  wrong tries). The extension sends the code once and gets back a random 32-byte pairing KEY. Trigami keeps the key in the
  operating system's secret store (never in a file); the extension keeps it as a non-extractable key.
* **Two-way proof, no bearer token.** Nothing secret is ever sent after pairing. Every request carries a MAC over a
  server-issued single-use challenge, a client nonce, the method, the path and the body; every answer carries a MAC over
  the client's nonce, the status and the exact answer bytes (so a command, and the stop counter inside it, cannot be
  forged or replayed). A different program that takes over the extension's saved address cannot answer, and the
  extension then does nothing. See `ChallengePool`, `request_mac` and `response_mac`.
* **Transport.** The extension long-polls `POST /api/ext/poll` (about 20 seconds) and posts each result back. There is
  no incoming connection to the browser, so Trigami may run on another PC or Windows account. Plain http is accepted
  only from this computer; anything else must be HTTPS (checked in server.py).
* **What it can do.** A fixed set of operations on ONE tab the extension made (goto, back, snapshot, click, fill,
  submit, search box, scroll, screenshot, release). There is no "run this script" operation.
* **Stop.** `stop()` raises the epoch: every call made by a run that began before it fails at once, and the extension
  is told to halt. A new run reads the current epoch and works again.

`ExtensionBrowser` has the same shape as `browser.Browser`, so the browse tool, the page snapshot checks, the policy's
password and payment locks and the audit log all work unchanged.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

from . import redact
from .browser import BrowserError, PageChanged


class ExtUnavailable(BrowserError):
    """The browser is switched off, gone, not connected or paused (as opposed to an answer it gave)."""

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I
CODE_LEN = 8
PAIRING_TTL_S = 600.0
MAX_FAILS = 10
POLL_WAIT_S = 20.0
CONNECTED_WITHIN_S = 45.0  # a browser that polled this recently counts as connected
CALL_TIMEOUT_S = 150.0
MAX_BROWSERS = 8
STORE_FILE = "browser_ext.json"
CHOICE_PREFIX = "ext:"
OPS = ("hello", "goto", "back", "snapshot", "act", "search_box", "scroll", "screenshot", "release", "vault_fill")
VAULT_MIN_EXT_VERSION = "1.16.0"   # build 77: the first extension that knows the vault_fill op
VAULT_WRAP_LABEL = "trigami-vault-wrap"
VAULT_FILL_TIMEOUT_S = 40.0
# the reason codes a fill answer may carry (the page function's own, plus the bridge's); anything else reads as "failed"
VAULT_REASONS = ("frame", "changed", "no_field", "no_code", "ambiguous", "signup", "cross_site", "get_form", "no_form", "failed",
                 "no_page", "ext_unpaired")


def clean_name(text: object, limit: int = 60) -> str:
    s = "".join(ch if ch.isprintable() else " " for ch in str(text or ""))
    return " ".join(s.split())[:limit]


def choice_id(choice: object) -> str:
    """The device id inside a project's browser choice ("ext:<id>"), or ''."""
    if isinstance(choice, str) and choice.startswith(CHOICE_PREFIX):
        rest = choice[len(CHOICE_PREFIX):]
        if 1 <= len(rest) <= 32 and all(c in "0123456789abcdef" for c in rest):
            return rest
    return ""


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


# ---- the signed envelope -----------------------------------------------------------------------------------------------
REALM = "trigami-ext-v1"
CHALLENGE_TTL_S = 300.0
CHALLENGE_POOL = 16
HELLO_POOL = 4
SECRET_SERVICE = "Trigami browser extension"
NO_SECRET_STORE = ("This computer has no secure place to keep the pairing key (Windows Credential Manager, the macOS Keychain or the "
                   "Linux Secret Service), so browser pairing is not available here.")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def request_mac(key: bytes, device: str, challenge: str, cnonce: str, method: str, path: str, body: bytes) -> str:
    """The proof a request carries. Fields are fixed-shape (hex or url-safe text, an upper-case verb, a path), so joining with
    a bar is unambiguous."""
    msg = "|".join([REALM, "req", device, challenge, cnonce, method.upper(), path, sha256_hex(body)])
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).hexdigest()


def response_mac(key: bytes, device: str, cnonce: str, status: int, body: bytes) -> str:
    """The proof an answer carries: bound to the nonce of the request it answers and to the exact bytes sent."""
    msg = "|".join([REALM, "resp", device, cnonce, str(int(status)), sha256_hex(body)])
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).hexdigest()


def version_tuple(text: object) -> tuple[int, ...]:
    """The leading dotted number of a version text ("1.16.0 (build 77)" -> (1, 16, 0)); () when there is none."""
    m = re.match(r"\s*(\d+(?:\.\d+){0,3})", str(text or ""))
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def ext_new_enough(version: object) -> bool:
    v = version_tuple(version)
    return bool(v) and v >= version_tuple(VAULT_MIN_EXT_VERSION)


def vault_wrap_key(key: bytes, device: str, challenge: str, cnonce: str) -> bytes:
    """The AES-256 key of ONE message: HMAC-SHA256(pairing key, "trigami-vault-wrap|device|challenge|cnonce"). The challenge and the
    nonce are those of the poll that delivers the command, so a captured poll body cannot be opened without the pairing key and
    never twice."""
    msg = "|".join([VAULT_WRAP_LABEL, device, challenge, cnonce])
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def vault_aad(origin: str, part: str, device: str) -> bytes:
    return "|".join([origin, part, device]).encode("utf-8")


def vault_seal(key: bytes, device: str, challenge: str, cnonce: str, origin: str, part: str, plain: dict, _iv: bytes | None = None) -> str:
    """base64(IV(12) + ciphertext + tag) of the JSON of `plain`, AES-256-GCM, additional data origin|part|device."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    iv = _iv or os.urandom(12)   # _iv: tests only (a fixed vector)
    body = json.dumps(plain, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    ct = AESGCM(vault_wrap_key(key, device, challenge, cnonce)).encrypt(iv, body, vault_aad(origin, part, device))
    return base64.b64encode(iv + ct).decode("ascii")


def vault_open(key: bytes, device: str, challenge: str, cnonce: str, origin: str, part: str, enc: str) -> dict:
    """The inverse of `vault_seal` (tests and a fake extension client). Raises ValueError on a wrong key, device, challenge,
    nonce, origin, part or any change to the bytes."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    try:
        raw = base64.b64decode(enc, validate=True)
        plain = AESGCM(vault_wrap_key(key, device, challenge, cnonce)).decrypt(raw[:12], raw[12:], vault_aad(origin, part, device))
        out = json.loads(plain.decode("utf-8"))
    except Exception:
        raise ValueError("the sealed login could not be opened") from None
    if not isinstance(out, dict):
        raise ValueError("the sealed login could not be opened")
    return out


class VaultSecret:
    """The username, password and one-time code of one fill while they wait in the command queue. Its repr and str never show
    them, it cannot be copied or pickled, it is sealed at most once (when the poll that delivers it is answered) and `drop()`
    (on timeout, cancel, Stop, forget or after sealing) removes them."""

    __slots__ = ("_v",)

    def __init__(self, username: str, password: str, code: str = "") -> None:
        self._v = [str(username), str(password), str(code or "")]

    def __repr__(self) -> str:
        return "<VaultSecret hidden>"

    __str__ = __repr__

    def __reduce__(self):
        raise TypeError("a VaultSecret is never copied or saved")

    def __copy__(self):
        raise TypeError("a VaultSecret is never copied or saved")

    def __deepcopy__(self, memo):
        raise TypeError("a VaultSecret is never copied or saved")

    def drop(self) -> None:
        v, self._v = self._v, None
        if v:
            for i in range(len(v)):
                v[i] = ""

    @property
    def alive(self) -> bool:
        return self._v is not None

    def seal(self, key: bytes, device: str, challenge: str, cnonce: str, origin: str, part: str) -> str:
        """The encrypted payload; the plaintext is gone afterwards, so a second call fails (delivered at most once)."""
        v = self._v
        if v is None:
            raise ValueError("already delivered or dropped")
        try:
            return vault_seal(key, device, challenge, cnonce, origin, part, {"username": v[0], "password": v[1], "code": v[2]})
        finally:
            self.drop()


class ChallengePool:
    """Single-use challenges the server issued, per device, each good for 5 minutes. Two separate pools: the ones handed out inside
    SIGNED answers (up to CHALLENGE_POOL, so a popup request and a long poll can both be in flight) and the ones from the
    unauthenticated `hello` (at most HELLO_POOL). Anyone can call `hello`, so flooding it can only push out other `hello`
    challenges, never one a signed answer gave. No clock agreement between the two computers is needed (that is why this is not a
    timestamp)."""

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._pool: dict[str, dict[str, float]] = {}
        self._hello: dict[str, dict[str, float]] = {}

    def issue(self, device: str, kind: str = "signed") -> str:
        ch = secrets.token_urlsafe(18)
        now = self._clock()
        with self._lock:
            table, cap = (self._hello, HELLO_POOL) if kind == "hello" else (self._pool, CHALLENGE_POOL)
            pool = table.setdefault(device, {})
            for k in [k for k, exp in pool.items() if exp < now]:
                del pool[k]
            while len(pool) >= cap:
                del pool[min(pool, key=pool.get)]
            pool[ch] = now + CHALLENGE_TTL_S
            for t in (self._pool, self._hello):
                if len(t) > 256:  # a flood of made-up device ids cannot grow this without limit
                    for dev in [d for d, p in t.items() if not p][:128]:
                        del t[dev]
        return ch

    def consume(self, device: str, challenge: str) -> bool:
        now = self._clock()
        with self._lock:
            exp = self._pool.get(device, {}).pop(challenge, None)
            if exp is None:
                exp = self._hello.get(device, {}).pop(challenge, None)
        return exp is not None and exp >= now


WORKER_ACCOUNT = "worker-bridge"
WORKER_DEVICE = "worker"


def worker_key(home) -> bytes | None:
    """The key a worker program (another process of this user) proves itself to the app with. In the OS secret store only; it
    exists only while Settings > Connections > Use Trigami as a worker has the browser switch on."""
    store = open_ext_secrets(home)
    try:
        raw = store.get(WORKER_ACCOUNT) if store is not None else None
        key = bytes.fromhex(raw) if raw else b""
    except Exception:
        key = b""
    return key if len(key) == 32 else None


def worker_key_make(home) -> bool:
    store = open_ext_secrets(home)
    if store is None:
        return False
    try:
        if worker_key(home) is None:
            store.set(WORKER_ACCOUNT, secrets.token_hex(32))
        return True
    except Exception:
        return False


def worker_key_delete(home) -> None:
    store = open_ext_secrets(home)
    if store is not None:
        try:
            store.delete(WORKER_ACCOUNT)
        except Exception:
            pass


class MemorySecrets:
    """A secret store that lives in memory (tests, and nothing else)."""

    def __init__(self) -> None:
        self._d: dict[str, str] = {}

    def get(self, account: str):
        return self._d.get(account)

    def set(self, account: str, value: str) -> None:
        self._d[account] = value

    def delete(self, account: str) -> None:
        self._d.pop(account, None)


def open_ext_secrets(home: Path | str):
    """The OS secret store for the pairing keys, or None. Never a file."""
    try:
        from .share.secret_store import default_store
        return default_store(Path(home) / "browser_ext", service=SECRET_SERVICE, allow_file=False)
    except Exception:
        return None


# ---- what is kept on disk -----------------------------------------------------------------------------------------
class ExtStore:
    """`browser_ext.json` in the config home: the master switch and one row per paired browser (device id, name, version).
    The pairing KEY is not here: it is in the operating system's secret store (`secrets`), one entry per device."""

    def __init__(self, home: Path | str, secrets_store=None) -> None:
        self.path = Path(home) / STORE_FILE
        self._lock = threading.Lock()
        self._home = Path(home)
        self._secrets = secrets_store
        self._secrets_opened = secrets_store is not None

    def secret_store(self):
        if not self._secrets_opened:
            self._secrets = open_ext_secrets(self._home)
            self._secrets_opened = True
        return self._secrets

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        rows = data.get("browsers")
        data["browsers"] = rows if isinstance(rows, dict) else {}
        data["enabled"] = data.get("enabled") is True
        return data

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".bext-", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=1)
            os.replace(tmp, self.path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def enabled(self) -> bool:
        with self._lock:
            return self._load()["enabled"]

    def set_enabled(self, on: bool) -> None:
        with self._lock:
            data = self._load()
            data["enabled"] = bool(on)
            if not on:
                data.pop("default_device", None)   # switching browsers off also ends the automatic default
            self._save(data)

    def default_device(self) -> str:
        """The browser the setup wizard's yes made the automatic default for projects nobody set ('' = none). Only a pairing that
        carried the wizard's armed code sets it, so the plain switch and old installs never get a default."""
        with self._lock:
            data = self._load()
            dev = data.get("default_device")
            return dev if isinstance(dev, str) and dev in data["browsers"] else ""

    def set_default_device(self, dev: str) -> None:
        with self._lock:
            data = self._load()
            if dev in data["browsers"]:
                data["default_device"] = dev
                self._save(data)

    def browsers(self) -> dict[str, dict]:
        with self._lock:
            return {k: dict(v) for k, v in self._load()["browsers"].items() if isinstance(v, dict)}

    def add(self, name: str, kind: str, version: str) -> tuple[str, str]:
        """(device id, key as hex). The key is returned once, to the extension; here it goes to the secret store only."""
        store = self.secret_store()
        if store is None:
            raise ValueError(NO_SECRET_STORE)
        with self._lock:
            data = self._load()
            if len(data["browsers"]) >= MAX_BROWSERS:
                raise ValueError(f"{MAX_BROWSERS} browsers are already paired. Remove one in Settings > Connections first.")
            dev = secrets.token_hex(6)
            key = secrets.token_hex(32)
            try:
                store.set(dev, key)
            except Exception:
                raise ValueError(NO_SECRET_STORE) from None
            data["browsers"][dev] = {"name": clean_name(name) or "Browser", "browser": clean_name(kind, 30),
                                     "version": clean_name(version, 20), "created": time.time()}
            self._save(data)
            return dev, key

    def remove(self, dev: str) -> bool:
        with self._lock:
            data = self._load()
            if dev not in data["browsers"]:
                return False
            del data["browsers"][dev]
            if data.get("default_device") == dev:
                data.pop("default_device", None)
            self._save(data)
        store = self.secret_store()
        if store is not None:
            try:
                store.delete(dev)
            except Exception:
                pass
        return True

    def key_for(self, dev: str) -> bytes | None:
        """The pairing key of a paired device, or None."""
        if dev not in self.browsers():
            return None
        store = self.secret_store()
        try:
            raw = store.get(dev) if store is not None else None
        except Exception:
            raw = None
        try:
            key = bytes.fromhex(raw) if raw else b""
        except ValueError:
            key = b""
        return key if len(key) == 32 else None

    def rename(self, dev: str, name: str) -> None:
        with self._lock:
            data = self._load()
            if dev in data["browsers"]:
                data["browsers"][dev]["name"] = clean_name(name) or data["browsers"][dev].get("name", "Browser")
                self._save(data)


# ---- the one-time code --------------------------------------------------------------------------------------------
class ExtPairing:
    """At most one active code, in memory only. Not the phone's code (`console_link.PairingCodes`): that one buys a GUI
    session cookie, this one buys a browser token that works on /api/ext only."""

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._code = ""
        self._expires = 0.0
        self._fails = 0
        self._armed = False  # build 52: the Settings wizard's yes ("turn browsers on when this code is used"); it lives and dies with the code

    def create(self, armed: bool = False) -> tuple[str, float]:
        with self._lock:
            self._code = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LEN))
            self._expires = self._clock() + PAIRING_TTL_S
            self._fails = 0
            self._armed = bool(armed)
            return self._code, PAIRING_TTL_S

    def cancel(self) -> None:
        with self._lock:
            self._code = ""
            self._armed = False

    def remaining(self) -> int:
        with self._lock:
            return max(0, int(self._expires - self._clock())) if self._code else 0

    def consume(self, code: object) -> bool:
        return self.consume_armed(code)[0]

    def consume_armed(self, code: object) -> tuple[bool, bool]:
        """(code was right, the wizard had armed it). A code is good once; arming goes with it."""
        if not isinstance(code, str):
            return False, False
        norm = "".join(ch for ch in code.upper() if ch.isalnum())
        with self._lock:
            if not self._code or self._clock() > self._expires:
                self._code = ""
                self._armed = False
                return False, False
            if hmac.compare_digest(norm.encode("utf-8", "replace"), self._code.encode("utf-8")):
                armed = self._armed
                self._code = ""
                self._armed = False
                return True, armed
            self._fails += 1
            if self._fails >= MAX_FAILS:
                self._code = ""
                self._armed = False
            return False, False


# ---- the hub: who is connected, what they were asked, what they answered ---------------------------------------
class ExtHub:
    def __init__(self, home: Path | str, clock=time.monotonic, secrets_store=None) -> None:
        self.store = ExtStore(home, secrets_store)
        self.challenges = ChallengePool(clock)
        self.pairing = ExtPairing(clock)
        self._issued: dict[str, str] = {}  # command id -> device it was handed to (the only ids a result may answer)
        self._clock = clock
        self._cv = threading.Condition()
        self._seen: dict[str, dict] = {}  # device id -> {"at", "sites", "active", "paused"}
        self._queue: dict[str, deque] = {}
        self._results: dict[str, dict] = {}
        self._stopped_at = 0.0
        self.epoch = 0
        self.audit = None  # callable(kind, args, verdict, reason) set by the app

    # ---- state the settings page and the browse tool read ----
    def enabled(self) -> bool:
        return self.store.enabled()

    def connected(self) -> list[dict]:
        now = self._clock()
        rows = self.store.browsers()
        out = []
        with self._cv:
            for dev, row in rows.items():
                seen = self._seen.get(dev) or {}
                ok = bool(seen) and now - seen.get("at", -1e9) <= CONNECTED_WITHIN_S
                out.append({"id": dev, "name": row.get("name", ""), "browser": row.get("browser", ""),
                            "version": row.get("version", ""), "ext_version": (seen.get("version") if ok else "") or row.get("version", ""),
                            "connected": ok,
                            "active": bool(ok and seen.get("active")), "paused": bool(ok and seen.get("paused")),
                            "sites": list(seen.get("sites") or [])[:100] if ok else [],
                            "created": row.get("created", 0)})
        return out

    def find(self, dev: str) -> dict | None:
        return next((b for b in self.connected() if b["id"] == dev), None)

    def first_connected(self) -> str:
        return next((b["id"] for b in self.connected() if b["connected"]), "")

    # ---- the extension side ----
    def note_seen(self, dev: str, state: object) -> None:
        st = state if isinstance(state, dict) else {}
        sites = [clean_name(s, 100) for s in (st.get("sites") or []) if isinstance(s, str)][:100]
        with self._cv:
            self._seen[dev] = {"at": self._clock(), "sites": sites, "active": st.get("active") is True,
                               "paused": st.get("paused") is True, "version": clean_name(st.get("version"), 40)}

    def poll(self, dev: str, state: object, wait: float | None = None, wrap: tuple | None = None) -> dict:
        """The next command for this browser (waits up to `wait` seconds), plus the state it should obey. `wrap` is (pairing key,
        challenge, client nonce) of THIS poll request: a command that carries a VaultSecret is encrypted here, under a key only
        this poll's two ends can make, and the plaintext leaves the queue for good. Without `wrap` such a command is failed."""
        wait = POLL_WAIT_S if wait is None else wait
        self.note_seen(dev, state)
        end = self._clock() + wait
        with self._cv:
            while True:
                q = self._queue.get(dev)
                if q:
                    cmd = q.popleft()
                    sec = (cmd.get("args") or {}).get("secret")
                    if isinstance(sec, VaultSecret):
                        cmd = self._seal_command(cmd, sec, dev, wrap)
                        if cmd is None:
                            continue
                    self._issued[cmd["id"]] = dev  # from now on exactly this device may answer exactly this command
                    return {"command": cmd, "epoch": self.epoch, "enabled": self.enabled()}
                left = end - self._clock()
                if left <= 0 or dev not in self.store.browsers():
                    return {"command": None, "epoch": self.epoch, "enabled": self.enabled()}
                self._cv.wait(min(left, 1.0))

    def _seal_command(self, cmd: dict, sec: "VaultSecret", dev: str, wrap: tuple | None) -> dict | None:
        """Called with the lock held. The command to send (secret replaced by its encrypted form), or None after the command was
        failed (no wrap, or the encryption refused): the waiting `call` then answers a failed fill."""
        args = cmd["args"]
        try:
            if wrap is None:
                raise ValueError("no poll to wrap under")
            enc = sec.seal(wrap[0], dev, wrap[1], wrap[2], str(args.get("origin", "")), str(args.get("part", "")))
        except Exception:
            sec.drop()
            self._results[cmd["id"]] = {"dev": dev, "result": {"ok": False, "error": "the sign-in could not be sent to the browser"}}
            self._cv.notify_all()
            return None
        return {"id": cmd["id"], "op": cmd["op"], "args": {"origin": args.get("origin"), "part": args.get("part"), "enc": enc}}

    @staticmethod
    def _drop_secrets(args: object) -> None:
        if isinstance(args, dict):
            for v in args.values():
                if isinstance(v, VaultSecret):
                    v.drop()

    def submit_result(self, dev: str, cmd_id: object, result: object) -> bool:
        """Accepted only for a command that was handed to THIS device and is still waiting; one answer per command."""
        if not isinstance(cmd_id, str) or not isinstance(result, dict):
            return False
        with self._cv:
            if self._issued.get(cmd_id) != dev:
                return False
            del self._issued[cmd_id]
            self._results[cmd_id] = {"dev": dev, "result": result}
            self._cv.notify_all()
        return True

    def wait_epoch(self, epoch: int, wait: float = POLL_WAIT_S) -> int:
        """Block until the stop counter differs from `epoch` (or `wait` seconds pass); returns the counter. The extension keeps
        one of these open while a command runs, so Stop reaches a command in flight."""
        end = self._clock() + wait
        with self._cv:
            while self.epoch == epoch:
                left = end - self._clock()
                if left <= 0:
                    break
                self._cv.wait(min(left, 1.0))
            return self.epoch

    def stop(self, who: str = "Trigami") -> None:
        """The Stop button (in Trigami or in the extension): every call from a run that began before now fails, and
        queued commands are dropped."""
        with self._cv:
            self.epoch += 1
            self._stopped_at = self._clock()
            for q in self._queue.values():
                for c in q:
                    self._drop_secrets(c.get("args"))
            self._queue.clear()
            self._cv.notify_all()
        self._record("browser_ext_stop", {"by": who}, "allow", "")

    def forget(self, dev: str) -> bool:
        ok = self.store.remove(dev)
        with self._cv:
            self._seen.pop(dev, None)
            for c in self._queue.pop(dev, ()):
                self._drop_secrets(c.get("args"))
            for cid in [c for c, d in self._issued.items() if d == dev]:
                del self._issued[cid]
            self._cv.notify_all()
        if ok:
            self._record("browser_ext_forget", {"browser": dev}, "allow", "")
        return ok

    def _record(self, kind: str, args: dict, verdict: str, reason: str) -> None:
        cb = self.audit
        if cb is not None:
            try:
                cb(kind, args, verdict, reason)
            except Exception:
                pass

    # ---- the Trigami side ----
    def call(self, dev: str, op: str, args: dict, epoch: int, timeout: float = CALL_TIMEOUT_S) -> dict:
        if op not in OPS:
            raise BrowserError("that is not an operation the browser extension supports")
        if not self.enabled():
            raise ExtUnavailable("Browser extensions are switched off. Turn them on in Settings > Connections.")
        info = self.find(dev)
        if info is None:
            raise ExtUnavailable("That browser is no longer paired with Trigami. Pick another browser for this project "
                               "(Project > Browser) or pair it again in Settings > Connections.")
        if not info["connected"]:
            raise ExtUnavailable(f"The browser '{info['name']}' is not connected to Trigami right now. Open it (signed in) with "
                               "the Trigami extension switched on, or choose another browser for this project. "
                               "Trigami will not fall back to its own browser for this task.")
        if info["paused"]:
            raise ExtUnavailable(f"The Trigami extension in '{info['name']}' is paused. Switch it on in the extension, then try again.")
        cmd_id = secrets.token_hex(8)
        try:
            with self._cv:
                if epoch != self.epoch:
                    raise BrowserError("You pressed Stop, so this task's browsing ended. Start a new task to browse again.")
                self._queue.setdefault(dev, deque()).append({"id": cmd_id, "op": op, "args": args})
                self._cv.notify_all()
                end = self._clock() + timeout
                while True:
                    got = self._results.pop(cmd_id, None)
                    if got is not None:
                        break
                    if epoch != self.epoch:
                        raise BrowserError("You pressed Stop, so this task's browsing ended. Start a new task to browse again.")
                    if dev not in self.store.browsers():
                        raise BrowserError("That browser was removed from Trigami.")
                    left = end - self._clock()
                    if left <= 0:
                        raise BrowserError("The browser did not answer in time. Check that it is open and the extension is on.")
                    self._cv.wait(min(left, 1.0))
        finally:
            with self._cv:  # whatever happened, this command can never be answered (or answered twice) from now on
                self._drop_secrets(args)
                self._issued.pop(cmd_id, None)
                self._results.pop(cmd_id, None)
                q = self._queue.get(dev)
                if q:
                    try:
                        q.remove(next(c for c in q if c["id"] == cmd_id))
                    except (StopIteration, ValueError):
                        pass
        res = got["result"]
        if res.get("ok") is not True:
            err = redact.scrub(clean_name(res.get("error"), 300)) or "the browser could not do that"
            if res.get("changed") is True:
                raise PageChanged(err)
            raise BrowserError(err)
        data = res.get("data")
        return data if isinstance(data, dict) else {}


def _doc_id(value: object) -> str:
    """A document id the extension reported: a short string, else ''."""
    return value if isinstance(value, str) and len(value) <= 128 else ""


# ---- the browser the browse tool drives ---------------------------------------------------------------------------
class ExtensionBrowser:
    """Same methods as `browser.Browser`, answered by a paired browser extension. It holds the hub's epoch from when it
    was made, so the Stop button ends it for good."""

    mode = "web"
    profile_kind = "extension"

    def __init__(self, hub: ExtHub, dev: str, root=None) -> None:
        self.hub, self.dev, self.root = hub, dev, root
        self.epoch = hub.epoch
        self._tg_attr = ""
        self.links: list[dict] = []
        self.last_url = ""
        self.blocked = 0
        self.filled: dict[str, str] = {}   # build 77: one key per fill -> the origin that was filled (the after-sign-in check reads the values)
        self._fills = 0
        self._fill_pending = False         # a fill happened and no navigating action has finished since
        self.doc_filled = False            # True right after a fill: the current document is the one that received it
        self.snap_doc = ""                 # build 78: the document id the last snapshot came from ('' = the extension sent none, 1.16.0)
        self.fill_doc = ""                 # build 78: the document id that received the last fill ('' = none, or the extension sent none)
        self.fill_origin = ""              # build 78: the origin that last fill was for
        self.fill_kinds: tuple = ()        # build 78: what the last fill typed (username, password, code)
        info = hub.find(dev)
        self.name = (info or {}).get("name", "your browser")

    def _call(self, op: str, args: dict | None = None, timeout: float = CALL_TIMEOUT_S) -> dict:
        return self.hub.call(self.dev, op, args or {}, self.epoch, timeout)

    # ---- navigation ----
    def goto(self, url: str) -> None:
        self._call("goto", {"url": url})
        self.last_url = url
        self._note_action()

    def back(self) -> None:
        self._call("back")
        self._note_action()

    def search(self, engine: str, query: str) -> None:
        from .browser import ENGINES
        home, selector = ENGINES[engine]
        self.goto(home)
        self._call("search_box", {"selector": selector, "query": query})

    def scroll(self, direction: str) -> None:
        self._call("scroll", {"direction": "up" if direction == "up" else "down"}, timeout=30)

    # ---- the page ----
    def snapshot(self, timeout: float = CALL_TIMEOUT_S) -> dict:
        prev, self._tg_attr = self._tg_attr, "data-tg-" + secrets.token_hex(6)
        data = self._call("snapshot", {"tg": self._tg_attr, "prev": prev}, timeout)
        raw = data.get("page")
        try:
            page = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            raise BrowserError("the page could not be read") from None
        if not isinstance(page, dict):
            raise BrowserError("the page could not be read")
        self.links = [x for x in page.get("links", []) if isinstance(x, dict)][:80]
        self.last_url = str(page.get("url", self.last_url))
        self.reported_url = self.last_url   # build 77: only a snapshot sets this (vault_origin reads it)
        self.snap_doc = _doc_id(data.get("doc"))   # build 78: which document this snapshot came from
        return page

    def _act(self, kind: str, tag: str, sig: str, text: str = "") -> None:
        import re
        if not re.fullmatch(r"[clf]\d{1,4}", tag or "") or not sig or not self._tg_attr:
            raise BrowserError("that is not an element of the last page")
        args = {"kind": kind, "tag": tag, "sig": sig, "tg": self._tg_attr, "text": text}
        if kind in ("click", "submit") and self.doc_filled and self.snap_doc:
            args["doc"] = self.snap_doc   # build 78: the extension refuses when the tab shows another document than the one that was read
        self._call("act", args)
        if kind != "fill":   # typing into a plain field does not leave the document
            self._note_action()

    def click_tag(self, tag: str, sig: str = "") -> None:
        self._act("click", tag, sig)

    def fill_tag(self, tag: str, text: str, sig: str = "") -> None:
        self._act("fill", tag, sig, text)

    def submit_tag(self, tag: str, sig: str = "") -> None:
        self._act("submit", tag, sig)

    def screenshot(self, full_page: bool = False) -> tuple[bytes, int, int]:
        data = self._call("screenshot", {}, timeout=40)
        try:
            png = base64.b64decode(data.get("png", ""), validate=False)
        except (ValueError, TypeError):
            png = b""
        if not png:
            raise BrowserError("the browser returned no picture")
        return png, int(data.get("width") or 0), int(data.get("height") or 0)

    def download(self, *a, **k):
        raise BrowserError("downloads are not done through the browser extension (they would land in your own Downloads folder)")

    def evaluate(self, expression: str):
        raise BrowserError("the browser extension does not run scripts")

    def close(self) -> None:
        try:
            self.hub.call(self.dev, "release", {}, self.epoch, 10)
        except Exception:
            pass

    # ---- saved logins (build 77) ----
    reported_url = ""
    vault_signed_in = False   # set (sticky) when the first navigating action finishes after a fill the extension reported done

    def _note_action(self) -> None:
        """A navigating action (goto, back, search, click, submit) finished. The document that received a fill is no longer the current one,
        and the first such action after a fill is what makes the browser count as signed in (sticky). Setting it at the fill itself made the
        sign-in form's own POST read as 'send a form'."""
        self.doc_filled = False
        self.fill_doc, self.fill_kinds = "", ()   # build 78: the document that received the fill is gone (fill_origin is harmless alone)
        if self._fill_pending:
            self._fill_pending = False
            self.vault_signed_in = True

    def vault_path(self) -> str:
        """"ext" while this browser is paired, else ''. (An extension too old for the op still reports "ext"; every fill then
        answers ext_unpaired.)"""
        return "ext" if self.hub.find(self.dev) is not None else ""

    def vault_origin(self) -> str:
        """The origin of the page the extension last reported (its snapshot's address), or '' unless it is plain https on port 443."""
        from urllib.parse import urlsplit
        try:
            u = urlsplit(self.reported_url)
            host = u.hostname or ""
            if u.scheme != "https" or u.username or u.password or u.port not in (None, 443) or not host:
                return ""
            if not host.isascii() or ":" in host or not re.fullmatch(r"[a-z0-9.-]+", host):
                return ""
        except ValueError:
            return ""
        return "https://" + host

    def vault_signin_origin(self) -> str:
        """Build 78: the origin whose sign-in form the vault just filled, but only while ALL hold: the browser still counts the open
        document as filled, the extension named the document that received the fill, the last snapshot came from that same document,
        and the page that snapshot reported is still on that origin. Else ''. An extension that sends no document ids (1.16.0) always
        gives '' here (fail closed)."""
        if (self.doc_filled is True and self.fill_doc and self.snap_doc == self.fill_doc and self.fill_origin
                and self.vault_origin() == self.fill_origin):
            return self.fill_origin
        return ""

    def vault_fill(self, expected: str, part: str, username: str, password: str, code: str) -> dict:
        """Ask the extension to type a saved login into its tab. Returns {"ok": True, "filled": [...]} or {"ok": False, "reason": code};
        never a value. The values go to the extension encrypted under a key of the delivering poll (see ExtHub.poll)."""
        info = self.hub.find(self.dev)
        if info is None or not ext_new_enough(info.get("ext_version")):
            return {"ok": False, "reason": "ext_unpaired"}   # nothing is sent to a browser that cannot take it
        if part not in ("sign_in", "code") or not re.fullmatch(r"https://[a-z0-9.-]+", str(expected)):
            return {"ok": False, "reason": "failed"}
        secret = VaultSecret(username, password, code)
        try:
            data = self.hub.call(self.dev, "vault_fill", {"origin": expected, "part": part, "secret": secret}, self.epoch, VAULT_FILL_TIMEOUT_S)
        except PageChanged:
            return {"ok": False, "reason": "changed"}
        except ExtUnavailable:
            return {"ok": False, "reason": "ext_unpaired"}
        except BrowserError:
            return {"ok": False, "reason": "failed"}
        finally:
            secret.drop()
        if data.get("wrap_bad") is True:
            self.hub._record("vault_ext_wrap_bad", {"browser": self.dev}, "deny", "the browser could not open the sign-in it was sent")
        if data.get("ok") is True:
            filled = [x for x in (data.get("filled") or []) if x in ("username", "password", "code")][:3]
            self._fills += 1
            self.filled[f"fill{self._fills}"] = expected   # the after-sign-in check treats this origin as the sign-in site
            self._fill_pending = True
            self.doc_filled = True
            self.fill_doc, self.fill_origin, self.fill_kinds = _doc_id(data.get("doc")), expected, tuple(filled)
            return {"ok": True, "filled": filled}
        reason = data.get("reason")
        return {"ok": False, "reason": reason if reason in VAULT_REASONS else "failed"}


# ---- one hub per process ------------------------------------------------------------------------------------------
_HUB: ExtHub | None = None
_HUB_LOCK = threading.Lock()


def hub_for(home: Path | str, secrets_store=None) -> ExtHub:
    global _HUB
    with _HUB_LOCK:
        if _HUB is None or str(_HUB.store.path.parent) != str(Path(home)):
            _HUB = ExtHub(home, secrets_store=secrets_store)
        return _HUB


# ---- ids the extension may have (build 52) ---------------------------------------------------------------------
# The extension loaded from a folder always has the id its manifest `key` gives. A copy installed from the Chrome Web Store or Edge
# Add-ons gets an id the store assigns (the store package has no `key`), so those ids are listed here once they are known. This is
# a code constant on purpose: nothing a window or a web page can reach adds an id. TRIGAMI_EXTENSION_IDS (comma separated, set in
# the environment of the app) is for testing a store build before its id is in a release.
STORE_EXTENSION_IDS: tuple[str, ...] = ()
STORE_URLS: dict[str, str] = {"chrome": "", "edge": ""}   # the store pages, once they exist; the wizard shows a button for each that is set
_ID32 = re.compile(r"[a-p]{32}")


def extension_ids() -> tuple[str, ...]:
    """Every extension id /api/ext accepts as a browser Origin."""
    ids = [extension_id()]
    extra = [x.strip().lower() for x in os.environ.get("TRIGAMI_EXTENSION_IDS", "").split(",")]
    for x in list(STORE_EXTENSION_IDS) + extra:
        if _ID32.fullmatch(x) and x not in ids:
            ids.append(x)
    return tuple(ids)


def origin_allowed(origin: str) -> bool:
    return any(origin == "chrome-extension://" + i for i in extension_ids())


# ---- the pairing link (build 52) ---------------------------------------------------------------------------------
# One string holds the address and the one-time code: "trigami-pair:ABCD-EFGH@https://host:8780". Pasting it in the extension fills both.
# It adds no trust: the extension applies the same address rules as for typed fields and the code is the same one-time code.
_LINK = re.compile(r"\s*trigami-pair:([A-Za-z0-9-]{8,12})@(https?://[^\s@/?#]+)\s*")


def make_pairing_link(origin: str, code: str) -> str:
    return "trigami-pair:" + str(code).replace(" ", "").upper() + "@" + str(origin).rstrip("/")


def address_ok(origin: str) -> bool:
    """https anywhere, plain http only on this computer (the same rule the extension applies)."""
    from urllib.parse import urlsplit
    try:
        u = urlsplit(origin)
        u.port  # noqa: B018 (raises on a bad port)
    except ValueError:
        return False
    if u.username or u.password or u.path not in ("", "/") or u.query or u.fragment or not u.hostname:
        return False
    return u.scheme == "https" or (u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost", "::1"))


def parse_pairing_link(text: object) -> tuple[str, str] | None:
    """(origin, code without the dash) from a pairing link, or None when it is not one or the address is not allowed."""
    m = _LINK.fullmatch(text) if isinstance(text, str) else None
    if not m or not address_ok(m.group(2)):
        return None
    code = "".join(ch for ch in m.group(1).upper() if ch.isalnum())
    return (m.group(2), code) if len(code) == CODE_LEN else None


def extension_id() -> str:
    """The id the browser gives the packaged extension. The manifest carries a fixed public key, so the id is the same on every
    computer and after every reload; `/api/ext` accepts a browser Origin only from exactly this id."""
    global _EXT_ID
    if not _EXT_ID:
        from importlib import resources
        m = json.loads(resources.files("trigami").joinpath("browser_ext").joinpath("manifest.json").read_text(encoding="utf-8"))
        der = base64.b64decode(m["key"])
        _EXT_ID = "".join(chr(ord("a") + int(c, 16)) for c in hashlib.sha256(der).hexdigest()[:32])
    return _EXT_ID


_EXT_ID = ""


def current_hub() -> ExtHub | None:
    return _HUB
