"""Build 127: temporary folders in the Windows sandbox. Since Python 3.12.4 (and the security releases of older versions)
`os.mkdir(path, 0o700)` gives a new folder an access list of its own, without the sandbox's SID, so `tempfile` and pytest's
`tmp_path` could not write into their own folders, and `mkstemp` in one retried without end. A sandboxed Python gets a
`sitecustomize` that makes 0o700 the default again: the new folder inherits from its parent, as before 3.12.4. It changes
nothing outside the sandbox and gives the sandbox nothing it did not have."""

from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

FOLDER_NAME = "TrigamiPythonHook"
_OWN_TMP = re.compile(r"\.\d+\.\d+\.tmp\Z")
_TMP_KEPT_S = 60  # younger may be another process writing right now; older is what a killed one left

# Written as a file at run time (a packaged app has no .py files to point at), so it has to run on any Python: no newer syntax.
SOURCE = '''# Written by Trigami for commands in its Windows sandbox (trigami/pyhook.py). Safe to delete: it is written again.
# os.mkdir(path, 0o700) would give the new folder an access list that leaves out the sandbox. Here 0o700 is the default again.
import os
import sys


class _Mkdir(object):  # an object, not a function: Python 3.10 and older keep os.mkdir on a class, where a function would bind
    def __init__(self, real):
        self.real = real

    def __call__(self, path, mode=0o777, **kw):
        return self.real(path, 0o777 if mode == 0o700 else mode, **kw)


def _install():
    real = os.mkdir
    os.mkdir = mkdir = _Mkdir(real)
    accessor = getattr(sys.modules.get("pathlib"), "_NormalAccessor", None)  # 3.8 to 3.10, when pathlib is already imported
    if accessor is not None and getattr(accessor, "mkdir", None) is real:
        accessor.mkdir = mkdir


def _next():
    """The sitecustomize that would have run without this folder."""
    here = os.path.normcase(os.path.dirname(os.path.abspath(__file__)))
    sys.path[:] = [p for p in sys.path if os.path.normcase(os.path.abspath(p or ".")) != here]
    mine = sys.modules.pop("sitecustomize", None)
    try:
        __import__("sitecustomize")
    except ImportError as exc:
        if getattr(exc, "name", "sitecustomize") != "sitecustomize":
            raise
        sys.modules["sitecustomize"] = mine  # there is none: the import that brought us here looks for this module


_install()
# tempfile takes 'access denied' for 'that name is taken' and tries again, two billion times on Windows. Where the sandbox does not
# allow a new folder (the project's top folder, for a command that runs without a question) it now gives up at once.
if getattr(os, "TMP_MAX", 0) > 100:
    os.TMP_MAX = 100
_next()
'''


def place() -> Path:
    """Where the hook lives: a folder of its own directly under Local AppData, so nothing in it is inherited from Temp, where
    other programs may write."""
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / FOLDER_NAME


def folders() -> list[Path]:
    """Every spelling of that folder: inside a packaged app (MSIX) Windows may put the file in the package's own cache."""
    base = place()
    out = [base]
    try:
        real = (base / "sitecustomize.py").resolve().parent
    except (OSError, RuntimeError):
        return out
    if real != base:
        out.append(real)
    return out


def _holds_only_the_hook(folder: Path) -> bool:
    """The one file and its __pycache__. Anything else there could be imported by a sandboxed Python before the hook takes the
    folder off its path (`encodings` is). What this module's own write left behind cannot be imported; old ones are removed."""
    from .sandbox import is_reparse_point
    for entry in list(folder.iterdir()):
        if entry.name == "sitecustomize.py" and not entry.is_dir():
            continue
        if _OWN_TMP.match(entry.name):
            try:
                if time.time() - entry.lstat().st_mtime > _TMP_KEPT_S:
                    entry.unlink()
            except OSError:
                pass
            continue
        if (entry.name == "__pycache__" and entry.is_dir() and not entry.is_symlink() and not is_reparse_point(entry)
                and all(c.name.startswith("sitecustomize.") and c.name.endswith(".pyc") for c in entry.iterdir())):
            continue
        return False
    return True


def folder() -> Path | None:
    """The folder holding the hook, written if needed; None when it cannot be, or when something else is in it (the command then
    runs without it). A sandboxed command is only ever given read access to it."""
    from .sandbox import is_reparse_point
    base = place()
    target, data = base / "sitecustomize.py", SOURCE.encode("utf-8")
    try:
        base.mkdir(parents=True, exist_ok=True)
        if is_reparse_point(base) or not _holds_only_the_hook(base):
            return None
        if target.is_symlink() or not target.is_file() or target.read_bytes() != data:
            fresh = base / f".{os.getpid()}.{threading.get_ident()}.tmp"
            try:
                fresh.write_bytes(data)
                os.replace(fresh, target)
            finally:
                fresh.unlink(missing_ok=True)  # still there only when the replace failed
        real = target.resolve().parent  # the folder the file is really in: that one is opened to the sandbox
        if real != base and (is_reparse_point(real) or not _holds_only_the_hook(real)):
            return None
    except OSError:
        return None
    return real
