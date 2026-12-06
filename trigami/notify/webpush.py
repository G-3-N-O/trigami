"""Web Push: RFC 8291 message encryption (aes128gcm), RFC 8292 VAPID (ES256), endpoint validation.

Only the `cryptography` package is used. Rules this module keeps:

* The payload is built by the caller from a title and a chat link only. Nothing here reads files or secrets.
* The VAPID private key lives only in the OS secret store (see vault.py). It is never returned, logged or
  written to a settings file; only the public key leaves this module.
* A subscription endpoint must be https on a public push-service host (ALLOWED_HOST_SUFFIXES) with no user
  info, no odd port and no IP literal, so a pairing page cannot aim the PC at an internal address.
* Redirects are never followed.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import struct
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

# Push-service hosts a browser can hand out. Exact names and "*." suffixes (the label before the suffix is
# whatever the service picked, such as wns2-par02p.notify.windows.com).
ALLOWED_HOSTS = ("fcm.googleapis.com", "android.googleapis.com", "web.push.apple.com")
ALLOWED_HOST_SUFFIXES = (".push.services.mozilla.com", ".notify.windows.com", ".push.apple.com")
MAX_ENDPOINT = 2048
MAX_PLAINTEXT = 200
RECORD_SIZE = 4096
DEFAULT_TTL = 3600
VAPID_LIFETIME_S = 12 * 3600
DEFAULT_SUB = "https://trigami.dev"


class NotifyError(Exception):
    """A plain message fit to show in Settings. Never contains a key, a token or a password."""


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64u_decode(text: str) -> bytes:
    if not isinstance(text, str) or not text or len(text) > 400:
        raise NotifyError("bad key encoding")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError):
        raise NotifyError("bad key encoding") from None


# ---- endpoint and key validation ---------------------------------------------------------------
def host_allowed(host: str) -> bool:
    h = (host or "").lower()
    if not h or h.endswith(".") or any(c.isspace() or ord(c) < 33 or ord(c) > 126 for c in h):
        return False
    try:
        ipaddress.ip_address(h.strip("[]"))
        return False  # an IP literal (private or not) is never a push service
    except ValueError:
        pass
    return h in ALLOWED_HOSTS or any(h.endswith(s) and len(h) > len(s) for s in ALLOWED_HOST_SUFFIXES)


def validate_endpoint(endpoint: object) -> str:
    """The endpoint unchanged when it is acceptable, else NotifyError."""
    if not isinstance(endpoint, str) or not endpoint or len(endpoint) > MAX_ENDPOINT:
        raise NotifyError("That is not a push address.")
    if any(ord(c) < 33 or ord(c) > 126 for c in endpoint):
        raise NotifyError("That is not a push address.")
    try:
        parts = urlsplit(endpoint)
        port = parts.port
    except ValueError:
        raise NotifyError("That is not a push address.") from None
    if parts.scheme != "https":
        raise NotifyError("A push address must start with https.")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise NotifyError("A push address cannot carry a user name.")
    if port not in (None, 443):
        raise NotifyError("A push address cannot use another port.")
    if parts.fragment or not parts.hostname or not host_allowed(parts.hostname):
        raise NotifyError("That push service is not one Trigami sends to.")
    return endpoint


def validate_keys(p256dh: object, auth: object) -> tuple[bytes, bytes]:
    """(65-byte uncompressed P-256 point, 16-byte auth secret) or NotifyError."""
    pub, sec = b64u_decode(p256dh), b64u_decode(auth)  # type: ignore[arg-type]
    if len(pub) != 65 or pub[0] != 4 or len(sec) != 16:
        raise NotifyError("The device keys are not valid.")
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), pub)
    except ValueError:
        raise NotifyError("The device keys are not valid.") from None
    return pub, sec


# ---- RFC 8291 -----------------------------------------------------------------------------------
def _public_bytes(pub) -> bytes:
    return pub.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def encrypt(plaintext: bytes, ua_public: bytes, auth_secret: bytes, *, as_private=None, salt: bytes | None = None) -> bytes:
    """The aes128gcm request body (header block plus one record). `as_private` and `salt` are for the RFC
    test vector; real sends leave them out so every message gets a fresh key and salt."""
    if len(plaintext) > MAX_PLAINTEXT:
        raise NotifyError("The notification is too long.")
    if len(ua_public) != 65 or len(auth_secret) != 16:
        raise NotifyError("The device keys are not valid.")
    as_private = as_private or ec.generate_private_key(ec.SECP256R1())
    salt = salt if salt is not None else os.urandom(16)
    as_public = _public_bytes(as_private.public_key())
    ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    ecdh = as_private.exchange(ec.ECDH(), ua_key)
    key_info = b"WebPush: info\x00" + ua_public + as_public
    ikm = HKDF(algorithm=hashes.SHA256(), length=32, salt=auth_secret, info=key_info).derive(ecdh)
    cek = HKDF(algorithm=hashes.SHA256(), length=16, salt=salt, info=b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(algorithm=hashes.SHA256(), length=12, salt=salt, info=b"Content-Encoding: nonce\x00").derive(ikm)
    record = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)  # 0x02: the last (and only) record, no padding
    return salt + struct.pack(">IB", RECORD_SIZE, len(as_public)) + as_public + record


# ---- RFC 8292 -----------------------------------------------------------------------------------
def vapid_private_from_b64(text: str):
    raw = b64u_decode(text)
    if len(raw) != 32:
        raise NotifyError("The stored push key is damaged.")
    return ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())


def vapid_private_to_b64(key) -> str:
    return b64u(key.private_numbers().private_value.to_bytes(32, "big"))


def vapid_public_b64(key) -> str:
    return b64u(_public_bytes(key.public_key()))


def build_jwt(key, audience: str, sub: str, *, now: float | None = None) -> str:
    """ES256 JWT with the raw 64-byte r||s signature (not DER)."""
    now = time.time() if now is None else now
    header = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    claims = b64u(json.dumps({"aud": audience, "exp": int(now) + VAPID_LIFETIME_S, "sub": sub},
                             separators=(",", ":")).encode())
    signing_input = f"{header}.{claims}".encode("ascii")
    r, s = decode_dss_signature(key.sign(signing_input, ec.ECDSA(hashes.SHA256())))
    return f"{header}.{claims}.{b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


def audience_for(endpoint: str) -> str:
    p = urlsplit(endpoint)
    return f"{p.scheme}://{p.hostname}"


def valid_sub(sub: object) -> str:
    if isinstance(sub, str) and len(sub) <= 200 and (sub.startswith("https://") or sub.startswith("mailto:")) \
            and all(33 <= ord(c) <= 126 for c in sub):
        return sub
    return DEFAULT_SUB


# ---- sending ------------------------------------------------------------------------------------
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


def http_post(url: str, headers: dict, body: bytes, timeout: float = 15.0) -> int:
    """The real transport: the HTTP status of one POST, redirects refused. Tests pass their own callable with
    the same signature, so nothing in the suite touches a push service."""
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=timeout) as resp:  # noqa: S310 (https only, host allowlisted by the caller)
            resp.read(2000)
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except Exception as exc:  # the URL names a device; keep it out of the message
        raise NotifyError("Could not reach the push service (" + type(exc).__name__ + ").") from None


def payload_bytes(title: str, link: str) -> bytes:
    """`{"t": title, "u": link}`, trimmed so the plaintext is at most MAX_PLAINTEXT bytes."""
    def dump(t: str) -> bytes:
        return json.dumps({"t": t, "u": link}, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    out = dump(title)
    while len(out) > MAX_PLAINTEXT and title:
        title = title[:-4].rstrip() + "…" if len(title) > 4 else ""
        out = dump(title)
    return out


def send(device: dict, payload: bytes, vapid_key, sub: str, transport=http_post, *, ttl: int = DEFAULT_TTL) -> int:
    """Encrypt for one device and POST it. Returns the push service's HTTP status (201 is accepted;
    404 and 410 mean the subscription is gone)."""
    endpoint = validate_endpoint(device.get("endpoint"))
    pub, sec = validate_keys(device.get("p256dh"), device.get("auth"))
    body = encrypt(payload, pub, sec)
    jwt = build_jwt(vapid_key, audience_for(endpoint), valid_sub(sub))
    headers = {"Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream", "TTL": str(int(ttl)),
               "Urgency": "normal", "Authorization": f"vapid t={jwt}, k={vapid_public_b64(vapid_key)}"}
    return int(transport(endpoint, headers, body, 15.0))
