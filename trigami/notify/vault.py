"""Secrets for notifications, kept only in the OS secret store (no file fallback): the VAPID private key and the
SMTP password. Tests install a fake with `use_store`. Nothing here prints a value."""

from __future__ import annotations

import threading

SERVICE = "Trigami notify"
VAPID_ACCOUNT = "notify-vapid-private"
SMTP_ACCOUNT = "notify-smtp-password"
_lock = threading.Lock()
_store = None
_probed = False


def store():
    """The OS secret store, or None when this computer has none. Probed once."""
    global _store, _probed
    with _lock:
        if not _probed:
            try:
                from ..config import config_home
                from ..share.secret_store import default_store
                _store = default_store(config_home() / "notify", service=SERVICE, allow_file=False)
            except Exception:
                _store = None
            _probed = True
        return _store


def use_store(fake, *, probed: bool = True) -> None:
    global _store, _probed
    with _lock:
        _store, _probed = fake, probed


def get(account: str) -> str:
    st = store()
    if st is None:
        return ""
    try:
        return st.get(account) or ""
    except Exception:
        return ""


def put(account: str, value: str) -> None:
    st = store()
    if st is None:
        raise RuntimeError("no OS secret store")
    st.set(account, value)


def remove(account: str) -> None:
    st = store()
    if st is not None:
        try:
            st.delete(account)
        except Exception:
            pass


class MemoryStore:
    """An in-memory stand-in with the same get/set/delete interface (for tests)."""

    kind = "memory"

    def __init__(self):
        self.data: dict[str, str] = {}

    def get(self, account):
        return self.data.get(account)

    def set(self, account, value):
        self.data[account] = value

    def delete(self, account):
        self.data.pop(account, None)
