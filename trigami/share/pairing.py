"""Pairing: how another computer earns a device token from the share host.

Protocol (ARCHITECTURE 1.24). The host shows a 6-digit code for 5 minutes. The client connects over
TLS, reads the host certificate's SHA-256 fingerprint F, and runs SPAKE2 (a password-authenticated
key exchange, from the `spake2` package) with the code as the password. F is part of both SPAKE2
identities and of every confirmation, so a man in the middle that terminates TLS with its own
certificate makes the two sides derive different keys and the proof fails, even if the code is right.
A passive or active attacker gets no offline test of the code: each SPAKE2 run allows one guess.
The host therefore counts a try when a run STARTS, so at most MAX_TRIES guesses exist per code in
total, however the runs end.

Order: client proof first (HMAC over the transcript), then the host releases a 256-bit device token
with its own MAC. The client verifies that MAC before it stores the token or pins F. The host keeps
only SHA-256(token)."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
import unicodedata
from collections import deque
from dataclasses import dataclass, field

from ..reasoning import MODES as REASONING_MODES
from ..registry import TOOL_MODES, clean_label

CODE_LIFETIME_S = 300.0
MAX_TRIES = 5
MAX_SESSIONS = MAX_TRIES  # a try is spent per session, so this is also the cap on open sessions
VERSION = b"trigami-pair-v1"
MAX_EVENTS = 20
MAX_MODELS = 8  # names one share may answer to
# Starts are counted across codes, whatever their outcome (a malformed message counts too).
GLOBAL_PER_MINUTE, GLOBAL_PER_HOUR = 10, 30
SOURCE_PER_MINUTE, SOURCE_PER_HOUR = 6, 15
MAX_SOURCES = 512
COOLDOWN_BASE_S, COOLDOWN_MAX_S = 30.0, 3600.0  # between a lockout and the next code the owner may show


def clean_device_name(name: object) -> str:
    """A device name safe to print: no control, format (bidi override), separator or unassigned
    characters, spaces collapsed, at most 60 characters. Both sides use this, so the proof matches."""
    text = "".join(" " if ch.isspace() else ch for ch in str(name)
                   if ch.isspace() or unicodedata.category(ch)[0] not in "CZ")
    return " ".join(text.split())[:60].rstrip() or "Another computer"


def new_code(rand=secrets.randbelow) -> str:
    return f"{rand(1_000_000):06d}"


def identities(fp: bytes) -> tuple[bytes, bytes]:
    return VERSION + b"|client|" + fp, VERSION + b"|host|" + fp


def derive_keys(spake_key: bytes, fp: bytes) -> tuple[bytes, bytes]:
    """(client confirmation key, host confirmation key), separated by HKDF labels."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    okm = HKDF(algorithm=hashes.SHA256(), length=64, salt=fp, info=VERSION + b"|keys").derive(spake_key)
    return okm[:32], okm[32:]


def _mac(key: bytes, label: bytes, *parts: bytes) -> bytes:
    h = hmac.new(key, label, hashlib.sha256)
    for p in parts:  # length-prefixed so fields cannot slide into each other
        h.update(len(p).to_bytes(4, "big"))
        h.update(p)
    return h.digest()


def client_proof(kc: bytes, a_msg: bytes, b_msg: bytes, fp: bytes, device_name: str) -> bytes:
    return _mac(kc, b"client", a_msg, b_msg, fp, device_name.encode("utf-8"))


def host_proof(kh: bytes, a_msg: bytes, b_msg: bytes, fp: bytes, device_id: str, token: str) -> bytes:
    return _mac(kh, b"host", a_msg, b_msg, fp, device_id.encode(), token.encode())


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class PairingError(Exception):
    """Carries an HTTP status and a short message safe to show the caller."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


@dataclass
class _Session:
    a_msg: bytes
    b_msg: bytes
    kc: bytes
    kh: bytes


@dataclass
class _Code:
    code: str
    expires: float
    starts: int = 0
    sessions: dict = field(default_factory=dict)


class PairingHost:
    """The host's pairing state. `clock` is injectable; `on_paired(device_name) -> (device_id, token)`
    is called with the lock released only after the client proved it knew the code."""

    def __init__(self, fingerprint: bytes, issue_device, clock=time.monotonic, rand=secrets.randbelow):
        self.fp = fingerprint
        self._issue = issue_device
        self._clock = clock
        self._rand = rand
        self._lock = threading.Lock()
        self._cur: _Code | None = None
        self.events: list[str] = []  # the last MAX_EVENTS short plain notes ("locked out", "paired X")
        self.event_seq = 0  # how many notes were ever added (the list keeps only the newest)
        self._all: deque = deque()  # start times, all sources
        self._by_source: dict[str, deque] = {}
        self._lockouts = 0
        self._cooldown_until = 0.0

    def _event(self, text: str) -> None:
        self.events.append(text)
        self.event_seq += 1
        del self.events[:-MAX_EVENTS]

    def events_since(self, seq: int) -> tuple[list[str], int]:
        """(notes added after the first `seq`, new sequence number). For a terminal that prints them."""
        with self._lock:
            fresh = self.event_seq - seq
            return (self.events[-fresh:] if fresh > 0 else []), self.event_seq

    # ---- the code on screen -----------------------------------------------------------------------
    def show_code(self) -> str:
        """Start a fresh code (the old one, if any, stops working). Only the owner calls this. After a
        lockout the owner must wait out a cooldown that doubles each time (reset by a pairing)."""
        with self._lock:
            wait = self._cooldown_until - self._clock()
            if wait > 0:
                raise PairingError(429, f"Too many wrong tries. Wait {int(wait) + 1} seconds, then show a new code.")
            self._cur = _Code(new_code(self._rand), self._clock() + CODE_LIFETIME_S)
            return self._cur.code

    def _lock_out(self) -> None:
        """Too many tries: the code disappears and stays gone until the owner shows one again."""
        self._cur = None
        self._cooldown_until = self._clock() + min(COOLDOWN_BASE_S * 2 ** self._lockouts, COOLDOWN_MAX_S)
        self._lockouts += 1
        self._event("Too many wrong tries: pairing is closed. Show a new code when you are ready.")

    def _count_start(self, source: str) -> None:
        """Rate-limit starts across codes: per source and in total. Called with the lock held."""
        now = self._clock()
        mine = self._by_source.setdefault(source, deque())
        for q, per_min, per_hour in ((self._all, GLOBAL_PER_MINUTE, GLOBAL_PER_HOUR),
                                     (mine, SOURCE_PER_MINUTE, SOURCE_PER_HOUR)):
            while q and now - q[0] >= 3600.0:
                q.popleft()
            if len(q) >= per_hour or sum(1 for t in q if now - t < 60.0) >= per_min:
                raise PairingError(429, "too many tries")
        self._all.append(now)
        mine.append(now)
        if len(self._by_source) > MAX_SOURCES:  # forget the quietest sources; the global cap still holds
            quiet = sorted((k for k in self._by_source if k != source),
                           key=lambda k: self._by_source[k][-1] if self._by_source[k] else 0.0)
            for k in quiet[:MAX_SOURCES // 2]:
                del self._by_source[k]

    def hide_code(self) -> None:
        with self._lock:
            self._cur = None

    def current(self) -> dict | None:
        """What the host screen shows, or None when no code is active."""
        with self._lock:
            cur = self._live()
            if cur is None:
                return None
            return {"code": cur.code, "expires_in": max(0, int(cur.expires - self._clock())),
                    "tries_left": max(0, MAX_TRIES - cur.starts)}

    def _live(self) -> _Code | None:
        if self._cur is not None and self._clock() >= self._cur.expires:
            self._cur = None
            self._event("The pairing code expired.")
        return self._cur

    # ---- protocol steps -----------------------------------------------------------------------------------
    def start(self, a_msg: bytes, source: str = "") -> tuple[str, bytes]:
        """Step 1. Spends one try. Returns (session id, host SPAKE2 message). Every start counts
        against the rate caps; a message that is not a valid point spends no try, because rejecting
        it tells the sender nothing about the code."""
        from spake2 import SPAKE2_B
        with self._lock:
            cur = self._live()
            if cur is None:
                raise PairingError(404, "not found")  # nothing on screen: the route does not exist
            self._count_start(source)
            if cur.starts >= MAX_TRIES:
                self._lock_out()
                raise PairingError(429, "too many tries")
            id_a, id_b = identities(self.fp)
            try:
                spake = SPAKE2_B(cur.code.encode("ascii"), idA=id_a, idB=id_b)
                b_msg = spake.start()
                key = spake.finish(a_msg)
            except Exception:  # SPAKEError, a bad point, a wrong length: all the same answer
                raise PairingError(400, "bad pairing message") from None
            cur.starts += 1
            kc, kh = derive_keys(key, self.fp)
            sid = secrets.token_hex(16)
            cur.sessions[sid] = _Session(a_msg, b_msg, kc, kh)
            return sid, b_msg

    def note_malformed_start(self, source: str = "") -> None:
        """A start request that was not even well formed still costs its sender rate budget."""
        with self._lock:
            if self._live() is not None:
                self._count_start(source)  # raises 429 once the caps are used up

    def finish(self, sid: str, device_name: str, proof: bytes) -> tuple[str, str, bytes]:
        """Step 2. On the right proof: (device id, token, host proof). Single use."""
        name = clean_device_name(device_name)
        with self._lock:
            cur = self._live()
            sess = cur.sessions.pop(sid, None) if cur is not None else None
            if cur is None or sess is None:
                raise PairingError(404, "not found")
            ok = hmac.compare_digest(proof, client_proof(sess.kc, sess.a_msg, sess.b_msg, self.fp, name))
            if not ok:
                # The try was already spent at start. Once all are spent and none is open, rotate.
                if cur.starts >= MAX_TRIES and not cur.sessions:
                    self._lock_out()
                raise PairingError(403, "pairing failed")
            self._cur = None  # single use: the pairing window closes, with every other open session
            self._lockouts, self._cooldown_until = 0, 0.0
        device_id, token = self._issue(name)
        with self._lock:
            self._event(f"Paired {name}.")
        return device_id, token, host_proof(sess.kh, sess.a_msg, sess.b_msg, self.fp, device_id, token)


# ---- the client's half ---------------------------------------------------------------------------------------
class PairError(Exception):
    """Why pairing did not finish, in words for the person at the keyboard."""


@dataclass
class PairResult:
    device_id: str
    token: str
    cert_pem: str
    fingerprint: bytes
    host_name: str
    model: str
    context_window: int | None
    reasoning: str = "none"  # how the shared model takes a thinking level (budget_tokens, effort, both) or none
    constrain: bool = False  # the host's engine holds replies to a JSON schema (its model has constrain = "always")
    tool_mode: str = ""  # how the shared model writes tool calls (native, text, auto); "" when the host did not say
    models: list = field(default_factory=list)  # [{"name", "label"?}] when the host's engine answers to several names (or has labels)


def read_models(value: object) -> list[dict]:
    """The host's list of names as the other computer may use it: at most MAX_MODELS, anything odd left out."""
    out: list[dict] = []
    for m in value[:MAX_MODELS] if isinstance(value, list) else []:
        name = m.get("name") if isinstance(m, dict) else None
        if isinstance(name, str) and 0 < len(name) <= 100 and name.isprintable() and name not in [x["name"] for x in out]:
            label = clean_label(m.get("label"))
            out.append({"name": name, **({"label": label} if label else {})})
    return out


def client_pair(host: str, port: int, code: str, device_name: str, *, timeout: float = 20.0,
                fetch=None) -> PairResult:
    """Pair with a share host. Nothing is stored here: the caller saves the result, and only after
    this function has verified the host's proof."""
    import httpx
    from spake2 import SPAKE2_A

    from . import certs
    fetch = fetch or certs.fetch_peer_certificate
    code = "".join(ch for ch in str(code) if ch.isdigit())
    if len(code) != 6:
        raise PairError("The pairing code is 6 digits.")
    name = clean_device_name(device_name)
    try:
        cert_pem = fetch(host, port)
    except (OSError, ValueError) as exc:
        raise PairError("Could not reach that computer. Check the address, that it is on, and that sharing "
                        f"is started there ({type(exc).__name__}).") from None
    fp = certs.fingerprint_pem(cert_pem)
    id_a, id_b = identities(fp)
    shown = f"[{host.strip('[]')}]" if ":" in host else host
    try:
        with httpx.Client(base_url=f"https://{shown}:{port}", verify=certs.pinned_context(cert_pem),
                          trust_env=False, timeout=timeout) as http:
            spake = SPAKE2_A(code.encode("ascii"), idA=id_a, idB=id_b)
            a_msg = spake.start()
            r = http.post("/pair/start", json={"msg": a_msg.hex()})
            if r.status_code == 404:
                raise PairError("That computer is not showing a pairing code. Click \"Show pairing code\" there.")
            if r.status_code == 429:
                raise PairError("That computer locked out pairing after too many wrong tries. "
                                "Use the new code it is showing.")
            if r.status_code != 200:
                raise PairError("That computer refused to start pairing.")
            info = r.json()
            sid, b_msg = str(info["sid"]), bytes.fromhex(info["msg"])
            key = spake.finish(b_msg)
            kc, kh = derive_keys(key, fp)
            proof = client_proof(kc, a_msg, b_msg, fp, name)
            r = http.post("/pair/finish", json={"sid": sid, "name": name, "proof": proof.hex()})
            if r.status_code == 403:
                raise PairError("Pairing failed. The code was wrong, or this is not the computer you meant to "
                                "pair with. Check the code and try again.")
            if r.status_code != 200:
                raise PairError("Pairing did not finish. Ask for a new code and try again.")
            data = r.json()
            device_id, token = str(data["device_id"]), str(data["token"])
            if not hmac.compare_digest(bytes.fromhex(data["proof"]), host_proof(kh, a_msg, b_msg, fp, device_id, token)):
                raise PairError("That computer could not prove who it is. Nothing was saved.")
            cw = data.get("context_window")
            rm = data.get("reasoning")
            return PairResult(device_id, token, cert_pem, fp, str(data.get("host_name") or host)[:60],
                              str(data.get("model") or "")[:100],
                              cw if isinstance(cw, int) and not isinstance(cw, bool) and cw > 0 else None,
                              rm if rm in REASONING_MODES else "none",
                              data.get("constrain") == "always",
                              data["tool_mode"] if data.get("tool_mode") in TOOL_MODES else "",
                              read_models(data.get("models")))
    except PairError:
        raise
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise PairError("The pairing conversation broke off. Check the network and try again.") from None
    except Exception:  # a SPAKE2 error on a hostile reply
        raise PairError("Pairing failed. Try again.") from None
