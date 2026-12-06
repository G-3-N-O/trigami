"""Where a machine's password lives: the OS secret store (Windows Credential Manager, the keyring on
macOS and Linux), else an owner-only file in the remote folder of the config home. Same layer the
MCP connections and the share client use (`share/secret_store.py`). The store is probed on first
use, not at startup."""

from __future__ import annotations

import threading
from pathlib import Path

from .store import remote_dir


class LazySecrets:
    def __init__(self, home: Path):
        self._home = Path(home)
        self._store = None
        self._lock = threading.Lock()

    def _get_store(self):
        with self._lock:
            if self._store is None:
                self._store = open_secrets(self._home)
            return self._store

    @property
    def kind(self) -> str:
        return self._get_store().kind

    def get(self, account: str):
        return self._get_store().get(account)

    def set(self, account: str, value: str) -> None:
        self._get_store().set(account, value)

    def delete(self, account: str) -> None:
        self._get_store().delete(account)


def open_secrets(home: Path, kind: str = ""):
    from ..share.secret_store import FileSecrets, default_store
    if kind == "file":
        return FileSecrets(remote_dir(home) / "client-secrets.json")
    return default_store(remote_dir(home))
