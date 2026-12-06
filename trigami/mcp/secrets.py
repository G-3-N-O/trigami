"""Secret values for MCP servers (environment variables the user named). They live in the OS secret
store, account `mcp:<server>:<NAME>`, and are never written to mcp.json, logs or API answers. The
store is probed on first use, not at startup."""

from __future__ import annotations

import threading
from pathlib import Path

from .store import mcp_dir


class LazySecrets:
    def __init__(self, home: Path):
        self._home = Path(home)
        self._store = None
        self._lock = threading.Lock()

    def _get_store(self):
        with self._lock:
            if self._store is None:
                from ..share.secret_store import default_store
                self._store = default_store(mcp_dir(self._home))
            return self._store

    def get(self, account: str):
        return self._get_store().get(account)

    def set(self, account: str, value: str) -> None:
        self._get_store().set(account, value)

    def delete(self, account: str) -> None:
        self._get_store().delete(account)
