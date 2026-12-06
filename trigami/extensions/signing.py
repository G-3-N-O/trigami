"""Official extensions are signed (docs/EXTENSIONS.md).

The signature file `trigami-extension.sig` in an extension folder is JSON: {"v": 1, "digest": "<hex>", "sig": "<base64url>"}.
`digest` is the extension's digest (discover.digest_of over every file except the signature itself) and `sig` is an
Ed25519 signature over `b"trigami-extension-v1\\n" + digest` made with the OFFICIAL EXTENSION key. The matching public
key is embedded in this program (licensing/keys.py); the private key never leaves the owner. Changing any file after
signing changes the digest, so the signature stops matching and the extension is refused.

An extension that claims to be official (`official = true` in its manifest, the author "Trigami", or a name that
starts with "trigami-") and has no valid signature is NOT loaded and is listed with the reason. Everyone else may
publish extensions unsigned; they show as "Community" and need the usual confirm.
"""

from __future__ import annotations

import json
import re
import unicodedata

from ..licensing import keys as _keys
from ..licensing.token import TokenError, b64u_decode, b64u_encode

SIG_NAME = "trigami-extension.sig"
DOMAIN = b"trigami-extension-v1\n"


# Letters and digits that look like another letter. Applied after NFKC and case folding, then everything that is
# not a letter is dropped, so "Tr1gami", "Trigаmi" (Cyrillic а), "T.r.i.g.a.m.i", "trigarni" and "trigami_inc" all
# collapse to something that contains "trigami".
_LOOKALIKES = str.maketrans({
    "0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "8": "b", "@": "a", "$": "s", "|": "i", "!": "i",
    "l": "i", "\u0131": "i", "\u0269": "i",
    "\u0430": "a", "\u0435": "e", "\u0456": "i", "\u0458": "j", "\u043e": "o", "\u0440": "p", "\u0441": "c",
    "\u0442": "t", "\u0433": "r", "\u0455": "s", "\u0501": "d", "\u0261": "g", "\u0251": "a", "\u043c": "m",
    "\u03bf": "o", "\u03b1": "a", "\u03c1": "p", "\u03b9": "i", "\u03c4": "t", "\u03bc": "m", "\u03b3": "y",
})


def _squash(text: str) -> str:
    s = unicodedata.normalize("NFKC", str(text)).casefold().translate(_LOOKALIKES)
    s = re.sub(r"[^a-z]", "", s)  # drops digits left over, punctuation, spaces, zero-width and other invisible characters
    return s.replace("rn", "m")


def _lookalike(text: str, prefix_only: bool) -> bool:
    s = _squash(text)
    return s.startswith("trigami") if prefix_only else "trigami" in s


def claims_official(manifest, source: str) -> bool:
    """True when the extension presents itself as an official Trigami one (so it must be signed): the `official`
    flag, an author or a name that spells "trigami" in any lookalike way."""
    if source == "builtin":
        return False  # shipped inside the signed program itself
    return bool(manifest.official or _lookalike(manifest.author, False) or _lookalike(manifest.name, True))


def verify_signature(digest: str, sig_text: str) -> bool:
    from cryptography.exceptions import InvalidSignature
    try:
        data = json.loads(sig_text)
        if not isinstance(data, dict) or data.get("v") != 1 or data.get("digest") != digest:
            return False
        sig = b64u_decode(str(data.get("sig", "")))
    except (ValueError, TokenError, TypeError):
        return False
    keys, _test = _keys.extension_keys()
    for k in keys:
        try:
            k.verify(sig, DOMAIN + digest.encode("ascii"))
            return True
        except InvalidSignature:
            continue
    return False


def sign_digest(digest: str, private_key) -> str:
    """Used by tools/extensions/sign_extension.py and the tests; the app never holds a private key."""
    sig = private_key.sign(DOMAIN + digest.encode("ascii"))
    return json.dumps({"v": 1, "digest": digest, "sig": b64u_encode(sig)}, indent=2)
