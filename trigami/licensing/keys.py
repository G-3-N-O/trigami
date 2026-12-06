"""The public keys this copy of Trigami trusts, and the plan table.

Public keys only. The matching private keys live in Supabase secrets (license keys and activation tokens)
and with the owner (official extensions); they are never in this repo. Paste a public key here after running
`node tools/licensing/gen_keys.mjs` (it prints the public half and writes the private half to a file you name).

Test mode: in a QA build only (buildflags.ALLOW_TEST_KEYS is True), set TRIGAMI_LICENSE_TEST_PUBKEY (or
TRIGAMI_EXT_TEST_PUBKEY for official extensions) to a throwaway public key; the window then shows a TEST MODE
badge so a test key is never mistaken for a real license. A release build ignores these variables completely.
"""

from __future__ import annotations

import json
import logging
import os
from functools import lru_cache
from importlib import resources

from . import buildflags

log = logging.getLogger("trigami.licensing")

# kid -> raw 32-byte Ed25519 public key, base64. The production key (G3NO SYSTEMS, LLC).
LICENSE_PUBLIC_KEYS: dict[str, str] = {"g3no-2026-12": "GHwrGIopTmxBkK3DaTQRMSLdH3GTlpXX9ZogqPEBrbg"}  # production key, 2026-12-03 (private half: Supabase secret LICENSE_SIGNING_KEY)
EXTENSION_PUBLIC_KEYS: dict[str, str] = {}

LICENSE_TEST_ENV = "TRIGAMI_LICENSE_TEST_PUBKEY"
EXTENSION_TEST_ENV = "TRIGAMI_EXT_TEST_PUBKEY"


def _keys(table: dict[str, str], test_env: str) -> tuple[list, bool]:
    from .token import TokenError, public_key
    out, test = [], False
    for kid, raw in table.items():
        try:
            out.append(public_key(raw))
        except (TokenError, ValueError):
            log.warning("licensing: the embedded public key %r could not be read, so it is ignored. "
                        "If every key fails, Pro cannot be verified.", kid)
            continue
    extra = os.environ.get(test_env, "").strip() if buildflags.ALLOW_TEST_KEYS else ""
    if extra:
        try:
            out.append(public_key(extra))
            test = True
        except (TokenError, ValueError):
            log.warning("licensing: %s is set but is not a valid public key, so it is ignored.", test_env)
    return out, test


def test_keys_allowed() -> bool:
    return bool(buildflags.ALLOW_TEST_KEYS)


def license_keys() -> tuple[list, bool]:
    """(public keys, whether a test key is in use)."""
    return _keys(LICENSE_PUBLIC_KEYS, LICENSE_TEST_ENV)


def extension_keys() -> tuple[list, bool]:
    return _keys(EXTENSION_PUBLIC_KEYS, EXTENSION_TEST_ENV)


@lru_cache(maxsize=1)
def plans() -> dict:
    return json.loads(resources.files("trigami.licensing").joinpath("plans.json").read_text(encoding="utf-8"))


def plan_features(plan: str) -> frozenset:
    p = plans()["plans"].get(plan) or {}
    return frozenset(p.get("features", []))
