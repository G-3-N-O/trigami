"""One way to replace a file all at once, and one way to read a small JSON file back.

`write_atomic` writes the text to a temp file in the same folder and swaps it in with os.replace, so a crash or a reader never sees
half a file. The parameters reproduce each older hand-written copy exactly (file mode, newline handling, folder creation, the retry
on Windows). The security-critical writers (the vault, the license record, the secret store, the Braveheart lines, the updater state)
keep their own code and do not use this module."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path


def _ensure_private_dir(folder: Path) -> None:
    """Create the folder (and parents) with mode 0o700 where it is new; any failure is ignored and shows up at the write."""
    try:
        Path(folder).mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        pass


def write_atomic(path, text: str, *, mode: int | None = 0o600, newline: str | None = "", private_dir: bool = False,
                 attempts: int = 1) -> None:
    """Replace `path` with `text` in one step. Raises OSError when the folder cannot be made or the file cannot be written.

    mode: file mode of the new file (0o600 owner only, best effort on Windows); None keeps the system default, like Path.write_text.
    newline: passed to open(); "" writes the text as given, None turns "\\n" into the platform's line ending (Path.write_text).
    private_dir: make the folder with mode 0o700 and ignore a failure (ui/store behavior); otherwise a normal mkdir that raises.
    attempts: tries of the final swap when Windows reports PermissionError (a reader holds the target for an instant); 1 = no retry.
    The temp file never outlives the call."""
    path = Path(path)
    if private_dir:
        _ensure_private_dir(path.parent)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    try:
        if mode is None:
            fh = open(tmp, "w", encoding="utf-8", newline=newline)
        else:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
            fh = os.fdopen(fd, "w", encoding="utf-8", newline=newline)
        with fh:
            fh.write(text)
        for attempt in range(max(1, attempts)):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt >= attempts - 1:
                    raise
                time.sleep(0.02)
    finally:
        try:
            tmp.unlink()  # gone after a good swap; removed here when anything failed
        except OSError:
            pass


def read_json(path, default=None, *, expect=None, max_bytes: int | None = None):
    """The parsed JSON in `path`, or `default` when the file is missing, unreadable, too big (over `max_bytes`), not valid JSON,
    or (when `expect` is a type or tuple of types) not of that type. Never raises for those."""
    try:
        path = Path(path)
        if max_bytes is not None and path.stat().st_size > max_bytes:
            return default
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    if expect is not None and not isinstance(data, expect):
        return default
    return data
