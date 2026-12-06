"""License keys and activation tokens: the wire format (docs/LICENSING.md).

Both are `PREFIX.<payload>.<signature>` where payload is the base64url of compact JSON and the signature is
Ed25519 over `DOMAIN + payload-text` (the exact base64url characters, never a re-encoding). The JSON is parsed
only AFTER the signature passed. Two domains keep a license key from ever being accepted as an activation
token or the other way round. The private key never exists in the app or the repo; only public keys do.
"""

from __future__ import annotations

import base64
import json
import re

KEY_PREFIX = "TRG1"        # a signed license key: what a customer holds
TOKEN_PREFIX = "TRA1"      # a signed activation token: a license key bound to one PC, with a check-in date
DOMAINS = {KEY_PREFIX: b"trigami-license-v1\n", TOKEN_PREFIX: b"trigami-activation-v1\n"}
MAX_TEXT = 4096
_B64 = re.compile(r"[A-Za-z0-9_-]+")


class TokenError(Exception):
    """The text is not a valid, correctly signed key or token. The message is a plain sentence."""


def b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def b64u_decode(text: str) -> bytes:
    if not _B64.fullmatch(text or ""):
        raise TokenError("The text is not a Trigami key (it has characters a key never has).")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def public_key(raw_b64: str):
    """A cryptography Ed25519 public key from 32 raw bytes in base64 (standard or url-safe)."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    raw = base64.urlsafe_b64decode(raw_b64.replace("+", "-").replace("/", "_") + "=" * (-len(raw_b64) % 4))
    if len(raw) != 32:
        raise TokenError("A public key must be 32 bytes.")
    return Ed25519PublicKey.from_public_bytes(raw)


def verify(text: str, prefix: str, keys: list) -> dict:
    """Check the signature with any of `keys` (cryptography public keys) and return the payload dict."""
    from cryptography.exceptions import InvalidSignature
    text = (text or "").strip()
    if not text or len(text) > MAX_TEXT:
        raise TokenError("That does not look like a Trigami key.")
    parts = text.split(".")
    if len(parts) != 3 or parts[0] != prefix:
        raise TokenError("That does not look like a Trigami key.")
    payload_text, sig_text = parts[1], parts[2]
    sig = b64u_decode(sig_text)
    b64u_decode(payload_text)
    if not keys:
        raise TokenError("This copy of Trigami has no license key to check against yet.")
    msg = DOMAINS[prefix] + payload_text.encode("ascii")
    for key in keys:
        try:
            key.verify(sig, msg)
            break
        except InvalidSignature:
            continue
    else:
        raise TokenError("That key's signature is not valid. Check that it was copied whole, with no spaces added.")
    try:
        payload = json.loads(b64u_decode(payload_text))
    except ValueError:
        raise TokenError("That key could not be read.") from None
    if not isinstance(payload, dict) or payload.get("v") != 1:
        raise TokenError("That key was made for a different version of Trigami.")
    return payload


def sign(payload: dict, prefix: str, private_key) -> str:
    """Used by tests and by tools/licensing only; the app never holds a private key."""
    payload_text = b64u_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = private_key.sign(DOMAINS[prefix] + payload_text.encode("ascii"))
    return f"{prefix}.{payload_text}.{b64u_encode(sig)}"
