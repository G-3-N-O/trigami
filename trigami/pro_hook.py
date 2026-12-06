"""The one place the public harness looks for the private Pro package (`trigami_pro`).

Trigami is open core: the harness in this package is the whole free product. The Pro parts (the phone console's pairing, the
Full web browsing actions that click, fill, submit and download, and the admin helper's install and request steps) live in the
separate package `trigami_pro`, which ships only compiled inside the signed installer. Every shim in the public code asks
`module(name)` for its Pro half on each call; None means "run as Free": the feature is hidden or answers with a plain sentence,
never a traceback. Whether a Pro feature may run at all is still `trigami.licensing.allows(feature)` (a key is needed too).

Tests hide the package with `block()` (or by putting None in sys.modules["trigami_pro"]); nothing here caches a result.
"""

from __future__ import annotations

import importlib
from types import ModuleType

PACKAGE = "trigami_pro"
PRO_ONLY = "This is a Pro feature. See Settings > About."

_blocked = False


def module(name: str) -> ModuleType | None:
    """`trigami_pro.<name>`, or None when the Pro package is not installed (or was blocked). Never raises."""
    if _blocked:
        return None
    try:
        return importlib.import_module(f"{PACKAGE}.{name}")
    except Exception:  # ImportError when it is absent; anything else from a broken install also means Free
        return None


def available() -> bool:
    """True when the Pro package can be imported (says nothing about the license key)."""
    if _blocked:
        return False
    try:
        importlib.import_module(PACKAGE)
        return True
    except Exception:
        return False


def block(on: bool = True) -> None:
    """Tests: behave as if `trigami_pro` were not installed (on=False restores normal lookup)."""
    global _blocked
    _blocked = bool(on)
