"""One agent run at a time across programs.

The app window keeps its "a run is already active" state in memory, and the worker MCP server is a
different process, so neither can see the other. This file lock in the config home is what they
both take for the length of a run. It is advisory and held by the operating system, so a crash
releases it. It guards the model and the project folder; it never holds a secret.
"""

from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path

LOCK_NAME = "run.lock"
_OWNER_AT = 16  # the lock is the first byte; the owner label sits after it so it can still be read


class RunLock:
    def __init__(self, home: Path | str) -> None:
        self.path = Path(home) / LOCK_NAME
        self._fd: int | None = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def acquire(self, owner: str) -> bool:
        """True when this object now holds the lock. Never waits."""
        if self._fd is not None:
            return True
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o600)
        except OSError:
            return False
        try:
            _lock_byte(fd)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        try:
            os.lseek(fd, _OWNER_AT, os.SEEK_SET)
            os.ftruncate(fd, _OWNER_AT)
            os.write(fd, owner.encode("utf-8", "replace")[:200])
        except OSError:
            pass
        return True

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            os.ftruncate(fd, 0)
        except OSError:
            pass
        try:
            _unlock_byte(fd)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass

    def owner(self) -> str:
        """Who holds it, or '' (best effort, for the "busy" message)."""
        try:
            with open(self.path, "rb") as fh:
                fh.seek(_OWNER_AT)  # the first byte is locked while a run is active; read past it
                data = fh.read(300)
        except OSError:
            return ""
        return data.decode("utf-8", "replace").strip()


@contextmanager
def exclusive(path: Path | str, timeout: float = 2.0):
    """Hold an operating-system lock on `path` for the length of the `with` block, waiting up to
    `timeout` seconds for another program to let go. Raises TimeoutError when it cannot get it and
    OSError when the file cannot be opened; callers that guard money treat both as "no". A crash
    releases it. (Inside one process, take a threading lock as well: POSIX file locks do not
    separate threads of the same process.)"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                _lock_byte(fd)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"{path.name} is locked by another program") from None
                time.sleep(0.01)
        try:
            yield
        finally:
            try:
                _unlock_byte(fd)
            except OSError:
                pass
    finally:
        os.close(fd)


if os.name == "nt":
    import msvcrt

    def _lock_byte(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock_byte(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock_byte(fd: int) -> None:
        fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 0)

    def _unlock_byte(fd: int) -> None:
        fcntl.lockf(fd, fcntl.LOCK_UN, 1, 0)
