"""The "Open with Office without asking" folders (build 72, 1.14.0).

Trigami asks before it opens a Word, Excel or PowerPoint file with Office or LibreOffice, unless the file is one the assistant itself just
made, or lies in a folder the person listed here, or Braveheart is on. This module keeps that list and answers "is this file inside one of
them".

The list is a SIGNED Wisdom setting (`office_trusted_folders`), like the home-network and desktop-control switches: the value is a JSON
list of folder paths, signed with the Wisdom key and counted so an older copy cannot be put back, and the tripwire holds it when anything
other than Trigami's own screen changed it. A list that is unsigned, edited, rolled back or held reads as EMPTY, never as a looser one.
The Wisdom database lives in the config home, which no file tool or shell command of the assistant may touch (guard.py), and a
Credential Manager command cannot reach it at all (it is not kept there).

Every folder is checked when it is saved AND again every time it is used: it must resolve (links followed) to an existing LOCAL folder; a
network spelling (UNC, a device prefix, `//`), a network drive, Trigami's own home, the Wisdom key folder, a drive root or the user profile
folder (or anything that contains or lies inside them) is refused. A file counts as inside only when its fully resolved path lies under the
folder's fully resolved path, so a junction or link inside that leads out does not count."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .guard import _is_device_text, _is_unc_text

KEY = "office_trusted_folders"
MAX_FOLDERS = 40
MAX_LEN = 400
_DRIVE_ABS = re.compile(r"^[A-Za-z]:[\\/]")


def _norm(p) -> Path:
    return Path(os.path.normcase(str(p)))


def _inside(child: Path, parent: Path) -> bool:
    c, p = _norm(child), _norm(parent)
    return c == p or p in c.parents


def _real(raw) -> Path:
    p = os.path.realpath(str(raw))
    if p.startswith("\\\\?\\") and not p.startswith("\\\\?\\UNC\\"):
        p = p[4:]  # the extended-length form of an ordinary local path
    return Path(p)


def _is_network(p: Path) -> bool:
    text = str(p)
    if _is_unc_text(text) or _is_device_text(text):
        return True
    if os.name == "nt":
        try:
            import ctypes
            anchor = os.path.splitdrive(text)[0] + "\\"
            return ctypes.windll.kernel32.GetDriveTypeW(anchor) == 4  # DRIVE_REMOTE
        except Exception:  # noqa: BLE001
            return True  # cannot tell: treated as a network drive
    return False


def _hard(home, hard):
    if hard is not None:
        return hard
    from .guard import HardDeny
    return HardDeny.build(home)


def check_folder(raw: object, home, hard=None) -> tuple[Path | None, str]:
    """(the resolved folder, "") or (None, the plain reason it may not be on the list). Used when saving and every time the list is used."""
    if not isinstance(raw, str) or not raw.strip():
        return None, "Type the full path of a folder."
    text = raw.strip()
    if len(text) > MAX_LEN or any(ord(ch) < 32 for ch in text):
        return None, "That is not a folder path."
    if _is_device_text(text) or _is_unc_text(text):
        return None, "A folder on another computer or a device path cannot be on this list. Use a folder on this computer's own disk."
    if os.name == "nt" and not _DRIVE_ABS.match(text):
        return None, "Type the full path starting with the drive, for example C:\\Users\\you\\Documents\\Reports."
    if os.name != "nt" and not text.startswith("/"):
        return None, "Type the full path of a folder."
    try:
        folder = _real(text)
    except (OSError, ValueError, RuntimeError):
        return None, "That folder could not be found."
    if _is_network(folder):
        return None, "That folder is on another computer or a network drive. Use a folder on this computer's own disk."
    try:
        if not folder.is_dir():
            return None, "That is not an existing folder."
    except OSError:
        return None, "That folder could not be found."
    if folder == Path(folder.anchor):
        return None, "A whole drive cannot be on this list."
    try:
        profile = _real(Path.home())
    except (OSError, RuntimeError):
        profile = None
    if profile is not None and (_inside(profile, folder)):
        return None, "Your whole user folder (or a folder that contains it) cannot be on this list. Pick a folder inside it."
    try:
        home_real = _real(home)
    except (OSError, ValueError, RuntimeError):
        return None, "Trigami's own folder could not be checked."
    if _inside(folder, home_real) or _inside(home_real, folder):
        return None, "Trigami's own folder, or a folder that contains it, cannot be on this list."
    try:
        h = _hard(home, hard)
        if h.is_key_path(folder) or any(_inside(Path(k).resolve(), folder) for k in h.key_dirs):
            return None, "The folder that holds Trigami's approval key, or a folder that contains it, cannot be on this list."
    except Exception:  # noqa: BLE001
        return None, "Trigami's own folders could not be checked."
    return folder, ""


# ---- the signed list ----------------------------------------------------------------------------------------------------
def load(home) -> list[str]:
    """The saved folders (as typed and saved), or [] when there are none, or the record is unsigned, edited, rolled back or held. Never raises."""
    try:
        import sqlite3
        from . import tripwire
        from .wisdom import read_signed
        db = Path(home) / "lessons" / "wisdom.sqlite3"
        if not db.is_file():
            return []  # nothing was ever saved here: read nothing, create nothing
        c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
        try:
            value, tampered = read_signed(c, KEY, True)
        finally:
            c.close()
        if tampered or value is None:
            return []
        held = tripwire.held(home, "setting")
        if KEY in held or tripwire.HOLD_ALL in held:
            return []
        if tripwire.blessed_value(home, "setting", KEY) != value:
            return []
        data = json.loads(value)
        if not isinstance(data, list):
            return []
        return [x for x in data if isinstance(x, str)][:MAX_FOLDERS]
    except Exception:  # noqa: BLE001
        return []


def _save(home, folders: list[str]) -> list[str]:
    from .wisdom import Wisdom
    w = Wisdom(home)
    with w._txn() as c:
        w._put_signed(c, KEY, json.dumps(folders, ensure_ascii=True, separators=(",", ":")))
    return load(home)


def listing(home, hard=None) -> list[dict]:
    """[{path, ok, why}] for the settings page: each saved folder and whether it is still acceptable right now."""
    out = []
    for raw in load(home):
        folder, why = check_folder(raw, home, hard)
        out.append({"path": raw, "ok": folder is not None, "why": why})
    return out


def add(home, raw: object, hard=None) -> tuple[bool, str]:
    folder, why = check_folder(raw, home, hard)
    if folder is None:
        return False, why
    current = load(home)
    if any(_norm(_real(c)) == _norm(folder) for c in current):
        return True, ""
    if len(current) >= MAX_FOLDERS:
        return False, f"At most {MAX_FOLDERS} folders can be on this list."
    saved = _save(home, [*current, str(folder)])
    if str(folder) not in saved:
        return False, "Trigami could not sign the list, so it is not in use."
    return True, ""


def remove(home, raw: object) -> bool:
    if not isinstance(raw, str):
        return False
    current = load(home)
    keep = [c for c in current if _norm(c) != _norm(raw.strip())]
    if len(keep) == len(current):
        return False
    _save(home, keep)
    return True


def is_trusted(home, target, hard=None) -> bool:
    """True when the file `target` lies inside a listed folder, judged now: the list verified, each folder re-checked, both paths fully
    resolved. Never raises."""
    try:
        t = _real(target)
        if _is_network(t):
            return False
        for raw in load(home):
            folder, _why = check_folder(raw, home, hard)
            if folder is not None and _inside(t, folder) and t != folder:
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


# ---- what Braveheart does with an Office file --------------------------------------------------------------------------
MODE_KEY = "office_braveheart_mode"
MODES = ("open_all", "scan_pass", "ask")
DEFAULT_MODE = "open_all"  # when the person never chose


def _marker_account(home) -> str:
    import hashlib
    return "office-mode-set:" + hashlib.sha256(str(Path(home).resolve()).encode("utf-8", "replace")).hexdigest()[:16]


def _mode_marker(home) -> bool:
    """True when this home's Braveheart Office choice was saved at least once (kept in the OS secret store, like the tripwire head,
    so deleting or replacing the database cannot bring back "never set")."""
    try:
        from . import tripwire
        st = tripwire._store()
        return bool(st is not None and st.get(_marker_account(home)))
    except Exception:  # noqa: BLE001
        return True  # cannot tell: treat as set (the missing value then reads as "ask")


def _set_mode_marker(home) -> None:
    try:
        from . import tripwire
        st = tripwire._store()
        if st is not None:
            st.set(_marker_account(home), "1")
    except Exception:  # noqa: BLE001
        pass


def get_mode(home) -> str:
    """"open_all" (never set), "scan_pass" or "ask". A value that is present but unsigned, edited, rolled back, held by the tripwire or
    not one of the three reads as "ask" (the strictest), and so does a saved value that went missing. Never raises."""
    try:
        import sqlite3
        from . import tripwire
        from .wisdom import read_signed
        from .wisdom_db import get_meta
        db = Path(home) / "lessons" / "wisdom.sqlite3"

        def missing() -> str:
            # Security review M2: no value in the database. "Never set" (open_all) only when nothing says a choice was saved: the
            # "mode was set" marker kept in the OS secret store (beside the tripwire head, out of the database's reach), a hold, or
            # this key's own record all mean the value went missing, which reads as "ask".
            if _mode_marker(home):
                return "ask"
            held_now = tripwire.held(home, "setting")
            if MODE_KEY in held_now or tripwire.HOLD_ALL in held_now:
                return "ask"
            return "ask" if db.is_file() and tripwire.has_record(home, "setting", MODE_KEY) else DEFAULT_MODE

        if not db.is_file():
            return missing()
        c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
        try:
            present = any(get_meta(c, k) is not None for k in (MODE_KEY, MODE_KEY + "_mac", MODE_KEY + "_mac2"))
            value, tampered = read_signed(c, MODE_KEY, True) if present else (None, False)
        finally:
            c.close()
        if not present:
            return missing()
        held = tripwire.held(home, "setting")
        if tampered or value not in MODES or MODE_KEY in held or tripwire.HOLD_ALL in held:
            return "ask"
        return value if tripwire.blessed_value(home, "setting", MODE_KEY) == value else "ask"
    except Exception:  # noqa: BLE001
        return "ask"


def set_mode(home, mode: object) -> tuple[bool, str]:
    if mode not in MODES:
        return False, "Pick one of the three choices."
    from .wisdom import Wisdom
    _set_mode_marker(home)  # first: from now on a missing value reads as "ask", never as "never set"
    w = Wisdom(home)
    with w._txn() as c:
        w._put_signed(c, MODE_KEY, mode)
    return (get_mode(home) == mode), ""
