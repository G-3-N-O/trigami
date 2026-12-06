"""Licensing (docs/LICENSING.md). Free is the full agent forever; Pro ($49 once, all updates, up to 3 PCs) adds a few
features that live in the private `trigami_pro` package.

The gate is one function, `allows(feature)`. A Pro feature runs only when BOTH are true:
  1. the private Pro package is in this build (`propkg.present()`; the public source and wheel never have it), and
  2. a valid, signed Pro (or trial) activation for this PC is saved (the app entry points call `install(home)`).
A source build without either runs as Free. Free features (Office, OneDrive and SharePoint, Microsoft 365 mail,
calendar and Teams, web search, skills and safety, basic browsing, Telegram approvals) are never gated.
A gate only ever REMOVES a convenience (browse Full falls back to Look, the phone bridge stays off); it never changes
a safety verdict and never touches the confirm cards.
Code that runs without `install` (unit tests, library use) is ungated only when the Pro package is importable.
"""

from __future__ import annotations

from pathlib import Path

from . import propkg
from .manager import LicenseError, LicenseManager

_manager: LicenseManager | None = None
_failed: str = ""  # set when install() raised in the real entry point: Pro stays OFF (the free core is untouched)

BUY_SENTENCE = "Pro is $49 once, with all updates, for up to 3 PCs."


def install(home: Path, **kw) -> LicenseManager:
    global _manager
    _manager = LicenseManager(home, **kw)
    return _manager


def uninstall() -> None:
    global _manager, _failed
    _manager = None
    _failed = ""


def fail_closed(reason: str) -> None:
    """The license could not start. Every Pro feature stays off until the next start; free features and the core
    are unaffected."""
    global _failed
    _failed = reason or "unknown error"


def current() -> LicenseManager | None:
    return _manager


def pro_available() -> bool:
    """Is the private Pro package in this build? Without it no license can turn a Pro feature on."""
    return propkg.present()


def _plans() -> dict:
    from .manager import _keys
    return _keys.plans()


def _is_free(feature: str) -> bool:
    return feature in _plans().get("free_features", [])


def allows(feature: str) -> bool:
    """May this Pro feature run now?"""
    if _is_free(feature):
        return True
    m = _manager
    if m is None:
        # Not installed: unit tests and library use. Every real entry point (console script, python -m trigami,
        # python -m trigami.ui, the packaged exe) calls install() first and reaches the manager's check below. A path
        # that skips install() is ungated only where the private Pro package exists (the private dev tree and its
        # tests); a public source tree gets Free.
        return (not _failed) and propkg.present()
    return m.allows(feature)


def why_not(feature: str) -> str:
    """A friendly sentence that explains a switched-off Pro feature. Never empty while `allows(feature)` is False
    (callers treat an empty answer as "allowed")."""
    if allows(feature):
        return ""
    name = _plans()["features"].get(feature, feature)
    if not propkg.present():
        return (f"{name} is part of Trigami Pro, which this copy does not include (it was built from the public "
                f"source). {BUY_SENTENCE} Get the signed build at trigami.dev.")
    if _failed:
        return (f"{name} is a Pro feature, and Pro is off because the license check could not start ({_failed}). "
                "The free core is unaffected. Restart Trigami; if this stays, contact support.")
    m = _manager
    if m is None:
        return f"{name} is a Pro feature. {BUY_SENTENCE}"
    if not m.configured:
        return f"{name} is a Pro feature, and this build cannot check licenses, so Pro is off. {BUY_SENTENCE}"
    try:
        e = m.entitlement()
        msg = "" if e.status == "free" else e.message
    except Exception:
        msg = ""
    return f"{name} is a Pro feature. {msg or BUY_SENTENCE}".strip()


def failed() -> str:
    return _failed


__all__ = ["LicenseError", "LicenseManager", "install", "uninstall", "fail_closed", "failed", "current", "allows",
           "why_not", "pro_available"]
