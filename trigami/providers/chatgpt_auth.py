"""Continue with ChatGPT: sign in with the user's own ChatGPT account so fallback requests run on their
ChatGPT plan (no API key). This follows OpenAI's open-source "Sign in with ChatGPT" flow
(developers.openai.com/siwc, token-sharing-open-source): a public OAuth/OIDC client with PKCE, no client
secret and no partner key.

Rules this module keeps:
  * Every endpoint is a constant in this file. Nothing from models.toml, the GUI or the model can point the
    tokens somewhere else. Tests pass fake endpoints to the constructor only.
  * Tokens live only in the operating system's secret store (Credential Manager, Keychain, Secret Service).
    There is no file fallback: with no OS store, sign-in is unavailable. Credential Manager caps one secret
    at about 2.5 KB, so a record is stored in small chunks, new chunks first, then a header that points at
    them, then the old chunks are removed, so a crash during a refresh cannot lose the rotating refresh token.
  * No token, code, authorization URL or response body is ever logged, audited, returned to the GUI or put in
    an error message. Errors carry fixed words and a short OAuth error code.
  * The listener binds 127.0.0.1 only, accepts one callback on /auth/callback with the right state, and its
    reply page echoes nothing.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.server
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import httpx

from ..runlock import exclusive

ISSUER = "https://auth.openai.com"
AGENT_NAME = "Trigami"
DYNAMIC_CLIENT = "dynamic_agent_client"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = "openid profile email offline_access resource.invoke " + PLAN_SCOPE
USAGE_URL = "https://chatgpt.com/settings/usage"
SECRET_SERVICE = "Trigami ChatGPT"
CHUNK = 900  # characters per stored piece (UTF-16 doubles it, under Credential Manager's 2560-byte limit)
MAX_RECORD = 60_000
REFRESH_MARGIN = 300  # refresh when the access token has under five minutes left
SIGNIN_TIMEOUT = 300.0
FIRST_PORT = 1455  # OpenAI's documented example; any free port is fine when it is taken
_CLIENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
TERMINAL_REFRESH = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
                    "refresh_token_invalidated", "refresh_token_reused"}


@dataclass(frozen=True)
class Endpoints:
    authorize: str = ISSUER + "/api/accounts/authorize"
    token: str = ISSUER + "/api/accounts/oauth/token"
    revoke: str = ISSUER + "/api/accounts/oauth/revoke"
    jwks: str = ISSUER + "/.well-known/jwks.json"
    issuer: str = ISSUER
    api: str = "https://api.openai.com/v1"  # the resource, and the base of /models and /responses


class AuthError(Exception):
    """Sign-in or token trouble. `code` is a fixed word; the message is safe to show."""

    def __init__(self, message: str, code: str = "error", *, sign_in_needed: bool = False):
        super().__init__(message)
        self.code = code
        self.sign_in_needed = sign_in_needed


class TransientAuthError(AuthError):
    """Network or server trouble: keep the tokens and try again later."""


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _oauth_code(resp: httpx.Response) -> str:
    """The short OAuth error code in a reply (letters, digits, underscore only), else ''."""
    try:
        d = resp.json()
        c = d.get("error") if isinstance(d, dict) else ""
        if isinstance(c, dict):
            c = c.get("code")
        return c[:60] if isinstance(c, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", c) else ""
    except Exception:
        return ""


# ---- the secret store, in chunks ------------------------------------------------------------------
class Vault:
    """Named JSON documents in the OS secret store, split in pieces and swapped in safely."""

    def __init__(self, store):
        self.store = store

    def put(self, name: str, doc: dict) -> None:
        text = json.dumps(doc, separators=(",", ":"))
        if len(text) > MAX_RECORD:
            raise AuthError("the sign-in record is too large to store", "too_large")
        old = self._header(name)
        gen = secrets.token_hex(4)
        pieces = [text[i:i + CHUNK] for i in range(0, len(text), CHUNK)] or [""]
        for i, piece in enumerate(pieces):
            self.store.set(f"{name}:{gen}:{i}", piece)
        self.store.set(name, json.dumps({"gen": gen, "n": len(pieces)}))
        if old is not None:
            self._drop(name, old)

    def get(self, name: str) -> dict | None:
        head = self._header(name)
        if head is None:
            return None
        parts = [self.store.get(f"{name}:{head['gen']}:{i}") for i in range(head["n"])]
        if any(p is None for p in parts):
            return None
        try:
            doc = json.loads("".join(parts))
        except ValueError:
            return None
        return doc if isinstance(doc, dict) else None

    def delete(self, name: str) -> None:
        head = self._header(name)
        self.store.delete(name)
        if head is not None:
            self._drop(name, head)

    def _header(self, name: str) -> dict | None:
        raw = self.store.get(name)
        if not raw:
            return None
        try:
            h = json.loads(raw)
            if (isinstance(h, dict) and isinstance(h.get("gen"), str) and re.fullmatch(r"[0-9a-f]{8}", h["gen"])
                    and isinstance(h.get("n"), int) and 0 < h["n"] <= MAX_RECORD // CHUNK + 2):
                return h
        except ValueError:
            pass
        return None

    def _drop(self, name: str, head: dict) -> None:
        for i in range(head["n"]):
            try:
                self.store.delete(f"{name}:{head['gen']}:{i}")
            except Exception:
                pass


def open_secret_store(home: Path):
    """The OS secret store for sign-in tokens, or None when this computer has none (never a file)."""
    from ..share.secret_store import default_store
    return default_store(Path(home) / "chatgpt", service=SECRET_SERVICE, allow_file=False)


def _crypto_ok() -> bool:
    try:
        import cryptography.hazmat.primitives.asymmetric.rsa  # noqa: F401
        return True
    except Exception:
        return False


# ---- the ID token -----------------------------------------------------------------------------------
def verify_id_token(token: str, jwks: dict, *, issuer: str, audience: str, nonce: str, now: float,
                    leeway: float = 120.0) -> dict:
    """The claims of an OpenAI ID token after the signature (RS256, key chosen by kid), issuer, audience (must
    contain the issued client id), expiry and nonce all check out. Raises AuthError otherwise."""
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
    except Exception:
        raise AuthError("Continue with ChatGPT needs the 'cryptography' package: pip install \"trigami[chatgpt]\"",
                        "no_crypto") from None
    bad = AuthError("the ChatGPT sign-in could not be verified", "bad_id_token")
    try:
        head_b, body_b, sig_b = token.split(".")
        header = json.loads(_unb64url(head_b))
        claims = json.loads(_unb64url(body_b))
        sig = _unb64url(sig_b)
    except Exception:
        raise bad from None
    if not isinstance(header, dict) or not isinstance(claims, dict) or header.get("alg") != "RS256":
        raise bad
    keys = [k for k in (jwks.get("keys") or []) if isinstance(k, dict) and k.get("kty") == "RSA"
            and (k.get("use") in (None, "sig")) and (header.get("kid") is None or k.get("kid") == header.get("kid"))]
    if not keys:
        raise bad
    ok = False
    for k in keys:
        try:
            pub = rsa.RSAPublicNumbers(int.from_bytes(_unb64url(k["e"]), "big"),
                                       int.from_bytes(_unb64url(k["n"]), "big")).public_key()
            pub.verify(sig, f"{head_b}.{body_b}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
            ok = True
            break
        except (InvalidSignature, KeyError, ValueError, TypeError):
            continue
    if not ok or claims.get("iss") != issuer:
        raise bad
    aud = claims.get("aud")
    if audience not in (aud if isinstance(aud, list) else [aud]):
        raise bad
    exp = claims.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, (int, float)) or exp + leeway < now:
        raise bad
    if not isinstance(claims.get("nonce"), str) or not hmac.compare_digest(claims["nonce"], nonce):
        raise bad
    if not isinstance(claims.get("sub"), str) or not claims["sub"]:
        raise bad
    return claims


# ---- the account store and the token refresh -------------------------------------------------------
class ChatGptAuth:
    """Accounts, tokens, refresh and sign-out. One per config home; safe across threads and programs."""

    _tlock = threading.Lock()

    def __init__(self, home: Path, store=None, *, endpoints: Endpoints | None = None,
                 http: Callable[[], httpx.Client] | None = None, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, trust_env: bool = True):
        self.home = Path(home)
        self.store = store if store is not None else open_secret_store(self.home)
        self.vault = Vault(self.store) if self.store is not None else None
        self.ep = endpoints or Endpoints()
        self._http = http or (lambda: httpx.Client(timeout=30.0, trust_env=trust_env))
        self.clock, self.sleep = clock, sleep
        self._jwks: dict | None = None

    # -- availability
    def unavailable(self) -> str:
        """Why sign-in cannot work on this computer, or '' when it can."""
        if self.vault is None:
            return ("this computer has no secure place to keep a sign-in (Windows Credential Manager, the macOS "
                    "Keychain or a Linux keyring), and Trigami never writes it to a file")
        if not _crypto_ok():
            return "the 'cryptography' package is not installed (pip install \"trigami[chatgpt]\")"
        return ""

    def _need(self) -> Vault:
        why = self.unavailable()
        if why:
            raise AuthError("Continue with ChatGPT is unavailable: " + why, "unavailable")
        return self.vault  # type: ignore[return-value]

    # -- host id (not a secret; one per computer, chosen before the first sign-in)
    def host_id(self) -> str:
        path = self.home / "chatgpt-host.json"
        try:
            v = json.loads(path.read_text(encoding="utf-8")).get("ext_agent_host_id")
            if isinstance(v, str) and re.fullmatch(r"urn:uuid:[0-9a-f-]{36}", v):
                return v
        except (OSError, ValueError, AttributeError):
            pass
        v = "urn:uuid:" + str(uuid.uuid4())
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.tmp-{secrets.token_hex(6)}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"ext_agent_host_id": v}))
        os.replace(tmp, path)
        return v

    # -- records
    def _index(self) -> dict:
        d = self.vault.get("index") if self.vault else None
        accounts = [c for c in (d or {}).get("accounts", []) if isinstance(c, str) and _CLIENT_ID.fullmatch(c)]
        active = (d or {}).get("active")
        return {"accounts": accounts, "active": active if active in accounts else ""}

    def _set_index(self, idx: dict) -> None:
        self.vault.put("index", idx)

    def record(self, client_id: str) -> dict | None:
        if not self.vault or not _CLIENT_ID.fullmatch(client_id or ""):
            return None
        return self.vault.get("acct-" + client_id)

    def _save(self, rec: dict, *, activate: bool = False) -> None:
        self.vault.put("acct-" + rec["client_id"], rec)
        idx = self._index()
        if rec["client_id"] not in idx["accounts"]:
            idx["accounts"].append(rec["client_id"])
        if activate or not idx["active"]:
            idx["active"] = rec["client_id"]
        self._set_index(idx)

    def active_id(self) -> str:
        return self._index()["active"] if self.vault else ""

    def accounts(self) -> list[dict]:
        """What the GUI may show: no token of any kind."""
        out = []
        if not self.vault:
            return out
        idx = self._index()
        for cid in idx["accounts"]:
            r = self.record(cid) or {}
            out.append({"client_id": cid, "email": str(r.get("email") or "")[:200], "active": cid == idx["active"],
                        "signed_in": bool(r.get("refresh_token")),
                        "plan_enabled": PLAN_SCOPE in (r.get("scopes") or []) and bool(r.get("refresh_token")),
                        "welcomed": bool(r.get("welcomed"))})
        return out

    def _locked(self):
        """The thread lock plus the cross-program refresh lock, for every writer that is not a refresh."""
        import contextlib
        stack = contextlib.ExitStack()
        stack.enter_context(self._tlock)
        try:
            stack.enter_context(exclusive(self.home / "chatgpt-refresh.lock", 15.0))
        except BaseException:
            stack.close()
            raise
        return stack

    def set_active(self, client_id: str) -> None:
        self._need()
        with self._locked():
            idx = self._index()
            if client_id not in idx["accounts"]:
                raise AuthError("that ChatGPT account is not saved here", "unknown_account")
            idx["active"] = client_id
            self._set_index(idx)

    def mark_welcomed(self, client_id: str) -> None:
        with self._locked():
            r = self.record(client_id)  # re-read inside the lock: a refresh may have rotated the token
            if r is not None:
                r["welcomed"] = True
                self._save(r)

    # -- sign-in
    def new_attempt(self, *, reauth: str = "", force_consent: bool = False) -> "Attempt":
        self._need()
        rec = None
        if reauth:
            rec = self.record(reauth)
            if rec is None:
                raise AuthError("that ChatGPT account is not saved here", "unknown_account")
        return Attempt(self, rec, force_consent=force_consent)

    def exchange(self, form: dict) -> dict:
        try:
            with self._http() as c:
                resp = c.post(self.ep.token, data=form, headers={"Accept": "application/json"})
        except httpx.HTTPError:
            raise TransientAuthError("could not reach OpenAI to finish the sign-in", "network") from None
        if resp.status_code >= 500 or resp.status_code == 429:
            raise TransientAuthError("OpenAI's sign-in service is busy; try again in a moment", "unavailable")
        if resp.status_code != 200:
            code = _oauth_code(resp)
            raise AuthError(f"OpenAI did not accept the sign-in ({code or 'HTTP ' + str(resp.status_code)})",
                            code or "rejected", sign_in_needed=code in TERMINAL_REFRESH)
        try:
            d = resp.json()
        except ValueError:
            d = None
        if not isinstance(d, dict) or not isinstance(d.get("access_token"), str):
            raise AuthError("OpenAI sent an unexpected sign-in reply", "bad_reply")
        return d

    def jwks(self) -> dict:
        if self._jwks is None:
            try:
                with self._http() as c:
                    resp = c.get(self.ep.jwks)
                d = resp.json() if resp.status_code == 200 else None
            except (httpx.HTTPError, ValueError):
                d = None
            if not isinstance(d, dict) or not isinstance(d.get("keys"), list):
                raise TransientAuthError("could not fetch OpenAI's signing keys", "network")
            self._jwks = d
        return self._jwks

    def _scopes_of(self, tok: dict, fallback: str = "") -> list[str]:
        s = tok.get("scope") if isinstance(tok.get("scope"), str) else fallback
        return sorted(set(str(s or "").split()))[:40]

    def _expiry(self, tok: dict) -> int:
        n = tok.get("expires_in")
        return int(n) if isinstance(n, (int, float)) and not isinstance(n, bool) and 0 < n < 10 ** 7 else 3600

    def _earliest(self, tok: dict) -> float:
        v = tok.get("earliest_refresh_at")
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
        if isinstance(v, str):
            try:
                return float(v)
            except ValueError:
                try:
                    from datetime import datetime
                    return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
                except ValueError:
                    pass
        return 0.0

    def finish_sign_in(self, att: "Attempt", params: dict) -> dict:
        """Validate the callback, exchange the code, check the ID token and scopes, save. Returns a summary
        with no token in it: {client_id, email, plan_enabled, new}."""
        vault = self._need()
        if "error" in params:
            raise AuthError("the ChatGPT sign-in was canceled or declined" if params.get("error") == "access_denied"
                            else "ChatGPT returned an error during sign-in", "denied")
        code = params.get("code") or ""
        got_cid = params.get("client_id") or ""
        if att.rec is not None:
            cid = att.rec["client_id"]
            if got_cid and got_cid != cid:
                raise AuthError("the sign-in came back for a different ChatGPT registration", "client_mismatch")
        else:
            cid = got_cid
            if not _CLIENT_ID.fullmatch(cid) or cid == DYNAMIC_CLIENT:
                raise AuthError("OpenAI did not issue a client id for this sign-in; registration is incomplete",
                                "no_client_id")
        if not code:
            raise AuthError("the sign-in came back without a code", "no_code")
        tok = self.exchange({"grant_type": "authorization_code", "client_id": cid, "code": code,
                             "code_verifier": att.verifier, "redirect_uri": att.redirect_uri,
                             "resource": self.ep.api})
        idt = tok.get("id_token")
        if not isinstance(idt, str):
            raise AuthError("OpenAI sent no ID token, so the account could not be verified", "bad_id_token")
        claims = verify_id_token(idt, self.jwks(), issuer=self.ep.issuer, audience=cid, nonce=att.nonce,
                                 now=self.clock())
        old = att.rec
        if old is not None and old.get("subject") and old["subject"] != claims["sub"]:
            raise AuthError("you signed in with a different ChatGPT account than the one selected", "wrong_account")
        if old is None and self.record(cid) is not None:  # this registration already exists: same identity only
            prev = self.record(cid)
            if prev.get("subject") != claims["sub"]:
                raise AuthError("this registration belongs to a different ChatGPT account", "wrong_account")
            old = prev
        if not isinstance(tok.get("refresh_token"), str):
            raise AuthError("OpenAI sent no refresh token, so this sign-in would end in an hour", "no_refresh")
        scopes = self._scopes_of(tok, params.get("scope", ""))
        email = claims.get("email") if isinstance(claims.get("email"), str) else (old or {}).get("email", "")
        rec = {"email": email, "issuer": self.ep.issuer, "subject": claims["sub"], "client_id": cid,
               "ext_agent_host_id": self.host_id(), "id_token": idt, "access_token": tok["access_token"],
               "refresh_token": tok["refresh_token"], "token_type": "Bearer", "expires_in": self._expiry(tok),
               "scopes": scopes, "saved_at": self.clock(), "earliest_refresh_at": self._earliest(tok),
               "welcomed": bool((old or {}).get("welcomed"))}
        with self._locked():
            self._save(rec, activate=True)
        return {"client_id": cid, "email": email, "plan_enabled": PLAN_SCOPE in scopes, "new": old is None,
                "welcomed": rec["welcomed"]}

    # -- tokens for a request
    def access_token(self, client_id: str = "", *, force: bool = False) -> tuple[str, str]:
        """(access token, client_id) for the account, refreshed when it is about to expire. Serialized across
        threads and programs; the store is re-read inside the lock because another program may have refreshed."""
        self._need()
        with self._tlock:
            try:
                with exclusive(self.home / "chatgpt-refresh.lock", 15.0):
                    return self._access_locked(client_id or self.active_id(), force)
            except TimeoutError:
                raise TransientAuthError("another Trigami window is refreshing the ChatGPT sign-in; try again",
                                         "busy") from None

    def _access_locked(self, cid: str, force: bool) -> tuple[str, str]:
        rec = self.record(cid) if cid else None
        if rec is None or not rec.get("refresh_token"):
            raise AuthError("you are not signed in to ChatGPT. Press Continue with ChatGPT in Settings, Models.",
                            "not_signed_in", sign_in_needed=True)
        if PLAN_SCOPE not in (rec.get("scopes") or []):
            raise AuthError("ChatGPT plan use is not enabled for this sign-in. Open Settings, Models, Fallback "
                            "model and choose Enable ChatGPT plan use.", "plan_off")
        now = self.clock()
        expires = float(rec.get("saved_at") or 0) + float(rec.get("expires_in") or 0)
        if not force and now < expires - REFRESH_MARGIN:
            return rec["access_token"], cid
        if not force and now < float(rec.get("earliest_refresh_at") or 0) and now < expires - 30:
            return rec["access_token"], cid  # OpenAI asked us not to refresh yet and it still works
        return self._refresh(rec), cid

    def _refresh(self, rec: dict) -> str:
        try:
            tok = self.exchange({"grant_type": "refresh_token", "client_id": rec["client_id"],
                                 "refresh_token": rec["refresh_token"], "resource": self.ep.api})
        except TransientAuthError:
            raise
        except AuthError as exc:
            if exc.code in TERMINAL_REFRESH:  # revoked, expired or already used: the sign-in is over
                self._clear_tokens(rec)
                raise AuthError("your ChatGPT sign-in has ended (it was disconnected or expired). Press Continue "
                                "with ChatGPT to sign in again.", exc.code, sign_in_needed=True) from None
            if exc.code == "invalid_client":
                raise AuthError("OpenAI no longer accepts this Trigami registration (invalid_client). Sign out and "
                                "sign in again to register it afresh.", "invalid_client") from None
            raise
        if not isinstance(tok.get("refresh_token"), str):
            raise AuthError("OpenAI sent no replacement refresh token", "no_refresh")
        rec = dict(rec, access_token=tok["access_token"], refresh_token=tok["refresh_token"],
                   expires_in=self._expiry(tok), saved_at=self.clock(), earliest_refresh_at=self._earliest(tok),
                   scopes=self._scopes_of(tok, " ".join(rec.get("scopes") or [])))
        if isinstance(tok.get("id_token"), str):
            rec["id_token"] = tok["id_token"]
        self._save(rec)  # token, expiry, scopes and the rotated refresh token swap together
        return rec["access_token"]

    def _clear_tokens(self, rec: dict) -> None:
        kept = {k: rec.get(k) for k in ("email", "issuer", "subject", "client_id", "ext_agent_host_id", "welcomed")}
        kept.update(id_token="", access_token="", refresh_token="", token_type="Bearer", expires_in=0, scopes=[],
                    saved_at=self.clock(), earliest_refresh_at=0)
        self._save(kept)

    # -- sign-out
    def sign_out(self, client_id: str) -> bool:
        """Revoke the refresh token and clear every token, keeping the account-to-client mapping and the host
        id. True when OpenAI confirmed the revocation; False when it could not be confirmed (tokens are cleared
        either way)."""
        self._need()
        with self._tlock, exclusive(self.home / "chatgpt-refresh.lock", 15.0):
            rec = self.record(client_id)
            if rec is None:
                raise AuthError("that ChatGPT account is not saved here", "unknown_account")
            confirmed = not rec.get("refresh_token")
            if not confirmed:
                for attempt in range(3):
                    try:
                        with self._http() as c:
                            r = c.post(self.ep.revoke, data={"token": rec["refresh_token"],
                                                             "token_type_hint": "refresh_token",
                                                             "client_id": rec["client_id"]})
                        if r.status_code == 200:
                            confirmed = True
                            break
                        if r.status_code < 500:
                            break
                    except httpx.HTTPError:
                        pass
                    self.sleep(0.5 * (attempt + 1))
            self._clear_tokens(rec)
            return confirmed

    def forget(self, client_id: str) -> None:
        """Remove the account entirely (after sign-out)."""
        self._need()
        with self._locked():
            self.vault.delete("acct-" + client_id)
            idx = self._index()
            idx["accounts"] = [c for c in idx["accounts"] if c != client_id]
            if idx["active"] == client_id:
                idx["active"] = idx["accounts"][0] if idx["accounts"] else ""
            self._set_index(idx)


class _ExclusiveServer(http.server.HTTPServer):
    allow_reuse_address = False  # on Windows, reuse would let another program share the callback port


# ---- one sign-in attempt ---------------------------------------------------------------------------
class Attempt:
    """The pending sign-in: its listener, state, nonce and PKCE verifier. Kept apart from the active account
    until the ID token has been verified."""

    def __init__(self, auth: ChatGptAuth, rec: dict | None, *, force_consent: bool = False):
        self.auth, self.rec, self.force_consent = auth, rec, force_consent
        self.state, self.nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.verifier = secrets.token_urlsafe(64)
        self.redirect_uri = ""
        self.status = "waiting"  # waiting | done | plan_off | error | canceled
        self.message = ""
        self.result: dict | None = None
        self._cancel = threading.Event()
        self._server: http.server.HTTPServer | None = None
        self._thread: threading.Thread | None = None

    def authorize_url(self) -> str:
        """Contains the account's ID token when re-signing in: pass it only to the browser, never log it."""
        q = {"client_id": self.rec["client_id"] if self.rec else DYNAMIC_CLIENT,
             "ext_agent_host_id": self.auth.host_id(), "response_type": "code", "redirect_uri": self.redirect_uri,
             "scope": SCOPES, "resource": self.auth.ep.api, "state": self.state, "nonce": self.nonce,
             "code_challenge_method": "S256", "code_challenge": _b64url(hashlib.sha256(self.verifier.encode()).digest())}
        if self.rec is None:
            q["agent_name_hint"] = AGENT_NAME
        else:
            if self.rec.get("id_token"):
                q["id_token_hint"] = self.rec["id_token"]
            if self.rec.get("email"):
                q["login_hint"] = self.rec["email"]
        if self.force_consent:
            q["prompt"] = "consent"
        return self.auth.ep.authorize + "?" + urllib.parse.urlencode(q, quote_via=urllib.parse.quote)

    def start(self, open_browser: Callable[[str], bool], timeout: float = SIGNIN_TIMEOUT) -> None:
        att = self

        class Handler(http.server.BaseHTTPRequestHandler):
            timeout = 5  # a silent connection cannot hold the listener

            def log_message(self, *_a):  # the default prints the path, and the path carries the code
                pass

            def _reply(self, code: int, text: str) -> None:
                body = ("<!doctype html><meta charset=utf-8><title>Trigami</title><body style=\"font-family:system-ui;"
                        "margin:3em\"><h1>Trigami</h1><p>" + text + "</p>").encode()
                self.send_response(code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                u = urllib.parse.urlsplit(self.path)
                host = (self.headers.get("Host") or "").lower()
                if u.path != "/auth/callback" or host not in (f"127.0.0.1:{att.port}", "127.0.0.1"):
                    return self._reply(404, "Not found.")
                q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query, keep_blank_values=True).items() if v}
                if not hmac.compare_digest(q.get("state", ""), att.state) or att._done.is_set():
                    return self._reply(400, "This sign-in link is not valid. Go back to Trigami and try again.")
                att._params = q
                self._reply(200, "You can close this tab and go back to Trigami.")
                att._done.set()

            def _no(self):
                self._reply(405, "Not allowed.")

            do_POST = do_PUT = do_DELETE = do_HEAD = _no

        self._done = threading.Event()
        self._params: dict = {}
        server = None
        for port in (FIRST_PORT, 0):
            try:
                server = _ExclusiveServer(("127.0.0.1", port), Handler)
                break
            except OSError:
                continue
        if server is None:
            raise AuthError("could not open a local port to receive the ChatGPT sign-in", "no_port")
        self._server, self.port = server, server.server_address[1]
        self.redirect_uri = f"http://127.0.0.1:{self.port}/auth/callback"
        server.timeout = 0.25
        self._thread = threading.Thread(target=self._run, args=(timeout,), daemon=True, name="chatgpt-signin")
        self._thread.start()
        try:
            opened = open_browser(self.authorize_url())
        except Exception:
            opened = False
        if not opened:
            self.cancel()
            self.status, self.message = "error", "Trigami could not open your web browser. Set a default web browser in Windows, then press Continue with ChatGPT again."
            raise AuthError("Trigami could not open your web browser for the ChatGPT sign-in. Set a default web browser in Windows, then press Continue with ChatGPT again.", "no_browser")

    def _run(self, timeout: float) -> None:
        end = time.monotonic() + timeout
        try:
            while not self._done.is_set() and not self._cancel.is_set() and time.monotonic() < end:
                self._server.handle_request()
            if self._cancel.is_set():
                self.status, self.message = "canceled", "sign-in canceled"
            elif not self._done.is_set():
                self.status, self.message = "error", "The sign-in page was not finished in time. Press Continue with ChatGPT to try again."
            else:
                self._complete()
        except Exception:
            self.status, self.message = "error", "The ChatGPT sign-in did not finish. Check your internet connection and press Continue with ChatGPT to try again."
        finally:
            try:
                self._server.server_close()
            except Exception:
                pass

    def _complete(self) -> None:
        try:
            self.result = self.auth.finish_sign_in(self, self._params)
            self.status = "done" if self.result["plan_enabled"] else "plan_off"
        except AuthError as exc:
            self.status, self.message = "error", str(exc)
            self.error_code = exc.code
        finally:
            self._params = {}

    error_code = ""

    def cancel(self) -> None:
        self._cancel.set()

    def wait(self, timeout: float = 10.0) -> None:
        if self._thread is not None:
            self._thread.join(timeout)
