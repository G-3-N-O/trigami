"""Tool folders: places the shell may RUN programs from without them being project roots (build 31, piece 5).

A command such as `& "C:/Program Files/Python312/python.exe" -m unittest` names a program outside the allowed
roots. Before this module that was a locked confirm nobody could answer. A tool folder is a read-and-run
exception for the PROGRAM word of a shell segment only: every other path in the command is judged as before, and
a tool folder is never a place to write. The list lives in `<home>/tool-folders.json` (config home, so the model
cannot edit it outside Braveheart):

    {"version": 1, "discovered": bool, "folders": [{"path", "how": discovered|auto|user, "added"}], "removed": [path]}

Folders arrive three ways: a one-time discovery of the usual toolchains (Python, Git, Node), automatically the
first time a program is run by absolute path from below Program Files or AppData\\Local\\Programs (audited as
`tool_folder`, and saved only after the whole command was judged), or by the user in Settings > Safety. Entries are
re-checked every time they are read, so a hand-edited entry for an unsafe folder is ignored.
A folder the user removed is remembered in `removed` and is never brought back by discovery or auto-add.
Windows only: elsewhere nothing here applies.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from .fsutil import write_atomic
from .guard import IS_WINDOWS

FILE_NAME = "tool-folders.json"
VERSION = 1
PROGRAM_SUFFIXES = (".exe", ".com")
SCRIPT_SUFFIXES = (".cmd", ".bat")  # run only from a folder that is already a tool folder
SENTENCE = "Trigami and its sandbox may read and run programs in these folders, never change them."

# Path components that mark credentials or per-user program data (compared lower case).
_BANNED_PARTS = frozenset({".ssh", ".aws", ".azure", ".gnupg", ".kube", ".docker"})
_BANNED_PAIRS = (("appdata", "roaming"), ("microsoft", "credentials"), ("microsoft", "protect"))


# ---- machine facts (functions, so tests can point them at temp folders) -------------------------------------------

def profile_dir() -> Path:
    return Path(os.environ.get("USERPROFILE") or Path.home())


def _env_path(name: str) -> Path | None:
    v = os.environ.get(name)
    return Path(v) if v else None


def discovery_patterns() -> list[tuple[Path, str]]:
    """(base folder, glob) pairs searched once per machine for the usual toolchains."""
    out: list[tuple[Path, str]] = []
    for var in ("ProgramFiles", "ProgramFiles(x86)"):
        base = _env_path(var)
        if base:
            out.append((base, "Python*"))
    local = _env_path("LOCALAPPDATA")
    if local:
        out.append((local / "Programs" / "Python", "Python*"))
    pf = _env_path("ProgramFiles")
    if pf:
        out += [(pf, "Git"), (pf, "nodejs")]
    return out


def auto_roots() -> list[Path]:
    """Where a program may put its folder on the list by itself. Anywhere else needs the user (or discovery)."""
    out = [v for v in (_env_path("ProgramFiles"), _env_path("ProgramFiles(x86)")) if v]
    local = _env_path("LOCALAPPDATA")
    return out + ([local / "Programs"] if local else [])


def _norm(p: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(p)))


def _is_user_home(p: Path | str) -> bool:
    """The one profile folder (besides AppData\\Local\\Programs) a per-user install may use: .NET's own default,
    %LOCALAPPDATA%\\Microsoft\\dotnet (build 38a). Exactly that folder, not what is inside it or beside it."""
    from . import userinstall
    try:  # compare resolved paths: LOCALAPPDATA may be a short (8.3) name while the folder was resolved
        mine = _norm(Path(p).resolve())
        return any(mine == _norm(Path(h).resolve()) for h in userinstall.per_user_homes())
    except (OSError, ValueError, RuntimeError):
        return False


def _inside(p: Path | str, base: Path | str) -> bool:
    n, b = _norm(p), _norm(base)
    return n == b or n.startswith(b.rstrip("\\/") + os.sep)


# ---- the safety test ----------------------------------------------------------------------------------------------

def safe_folder(path: str | os.PathLike, hard=None, home: str | os.PathLike | None = None,
                keep_out=()) -> tuple[bool, str]:
    """(ok, why). A folder that is refused is never added, by any route. `hard` is the policy's HardDeny and
    `home` the config home (both optional so discovery and tests can run without a session). `keep_out` are
    project folders and roots: a folder inside, equal to or above one of them is refused, so a folder a project
    can write to never becomes a tool folder."""
    raw = str(path)
    if raw.startswith("\\\\") or raw.startswith("//"):
        return False, "a network folder"
    try:
        p = Path(raw).resolve()
    except (OSError, ValueError, RuntimeError):
        return False, "the folder cannot be resolved"
    if not p.is_absolute() or str(p).startswith("\\\\"):
        return False, "a network folder" if str(p).startswith("\\\\") else "the folder is not an absolute path"
    if len(p.parts) <= 1:
        return False, "a whole drive"
    if not p.is_dir():
        return False, "the folder does not exist"
    prof = profile_dir()
    users = prof.parent
    system_root = _env_path("SystemRoot")
    named = {"the Windows folder": system_root, "the Users folder": users,
             "Program Files": _env_path("ProgramFiles"), "Program Files (x86)": _env_path("ProgramFiles(x86)"),
             "ProgramData": _env_path("ProgramData"), "the per-user Programs folder": prof / "AppData" / "Local" / "Programs"}
    for label, v in named.items():
        if v is not None and _norm(p) == _norm(v):
            return False, label
    parts = [c.lower() for c in p.parts]
    if any(c in _BANNED_PARTS for c in parts) or any(
            parts[i:i + 2] == list(pair) for pair in _BANNED_PAIRS for i in range(len(parts) - 1)):
        return False, "a credentials or per-user program data folder"
    programs = prof / "AppData" / "Local" / "Programs"
    if _inside(p, users) and not (_inside(p, programs) and _norm(p) != _norm(programs)) and not _is_user_home(p):
        return False, "inside a user profile (only AppData\\Local\\Programs may hold tools)"
    if home is not None and (_inside(p, home) or _inside(home, p)):
        return False, "the Trigami settings folder"
    for k in keep_out:
        if _inside(p, k) or _inside(k, p):
            return False, "a project folder"
    if hard is not None:
        try:
            if hard.check(p) or hard.check(p, write=True):
                return False, "a protected Trigami folder"
        except Exception:
            return False, "the folder could not be checked"
    return True, ""


def folder_for(program: str | os.PathLike) -> Path | None:
    """The tool folder for a program path: the folder holding it, or the install root when the program sits in
    Scripts or bin of a Python install (`...\\Python312\\Scripts\\pip.exe` -> `...\\Python312`). None off Windows
    or when the program is not an existing file."""
    if not IS_WINDOWS:
        return None
    try:
        p = Path(program).resolve()
        if not p.is_file():
            return None
    except (OSError, ValueError, RuntimeError):
        return None
    folder = p.parent
    if folder.name.lower() in ("scripts", "bin") and folder.parent.name.lower().startswith("python"):
        folder = folder.parent
    return folder


# ---- the file -----------------------------------------------------------------------------------------------------

def _empty() -> dict:
    return {"version": VERSION, "discovered": False, "folders": [], "removed": []}


def load(home: str | os.PathLike) -> dict:
    try:
        data = json.loads((Path(home) / FILE_NAME).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return _empty()
    except (OSError, ValueError):
        return _empty()
    out = _empty()
    out["discovered"] = data.get("discovered") is True
    out["folders"] = [{"path": str(f["path"]), "how": str(f.get("how", "user")), "added": str(f.get("added", ""))}
                      for f in data.get("folders", []) if isinstance(f, dict) and isinstance(f.get("path"), str)]
    out["removed"] = [str(r) for r in data.get("removed", []) if isinstance(r, str)]
    return out


def save(home: str | os.PathLike, data: dict) -> bool:
    path = Path(home) / FILE_NAME
    try:
        write_atomic(path, json.dumps(data, indent=2), mode=None, newline=None)
        return True
    except OSError:
        return False


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _valid(data: dict, home) -> list[dict]:
    """The entries that still pass the safety test (a hand-edited entry for an unsafe folder is ignored)."""
    return [f for f in data["folders"] if safe_folder(f["path"], None, home)[0]]


def _known(data: dict, p: Path, home) -> bool:
    return any(_inside(p, f["path"]) for f in _valid(data, home))


def _removed(data: dict, p: Path) -> bool:
    return any(_inside(p, r) for r in data["removed"])


def folders(home: str | os.PathLike) -> list[Path]:
    """The registered folders that still exist, then the folders of the tools the installer bundles (MinGit,
    ripgrep; build 38a) unless the user removed one. The bundled ones are read from the install folder every time,
    not stored, so an update that adds a tool needs no new discovery. They come last, so a system copy of git or
    rg earlier on the PATH wins."""
    data = load(home)
    out = [Path(f["path"]) for f in _valid(data, home)]
    from . import bundled
    for b in bundled.path_folders():
        if not _removed(data, b) and not any(_norm(b) == _norm(o) for o in out):
            out.append(b)
    return out


def _add(home, data: dict, folder: Path, how: str, audit=None, project: str = "") -> None:
    data["folders"].append({"path": str(folder), "how": how, "added": _now()})
    data["removed"] = [r for r in data["removed"] if _norm(r) != _norm(folder)]
    if audit is not None:
        try:
            audit.event("tool_folder", decision="added", folder=str(folder), how=how, project=project)
        except Exception:
            pass


# ---- discovery, adding, removing ----------------------------------------------------------------------------------

def _keep_list(keep_out) -> list:
    """The folders to keep out; raises when they cannot be listed (the caller then refuses)."""
    return list(keep_out() if callable(keep_out) else keep_out)


def discover() -> list[Path]:
    """The usual toolchain folders that exist on this machine and pass the safety test."""
    if not IS_WINDOWS:
        return []
    found: list[Path] = []
    for base, pattern in discovery_patterns():
        try:
            hits = sorted(base.glob(pattern)) if base.is_dir() else []
        except OSError:
            continue
        for hit in hits:
            if hit.is_dir() and safe_folder(hit)[0] and hit not in found:
                found.append(hit)
    return found


def run_discovery(home: str | os.PathLike, audit=None, hard=None, keep_out=()) -> list[Path]:
    """Add what `discover` finds (skipping removed entries). Returns the folders newly added."""
    data = load(home)
    added: list[Path] = []
    try:
        keep = _keep_list(keep_out)
    except Exception:
        return added
    for f in discover():
        if _known(data, f, home) or _removed(data, f) or not safe_folder(f, hard, home, keep)[0]:
            continue
        _add(home, data, f, "discovered", audit)
        added.append(f)
    data["discovered"] = True
    save(home, data)
    return added


def ensure_discovered(home: str | os.PathLike, audit=None, hard=None, keep_out=()) -> None:
    """The one-time discovery: runs on the first start after this build, never again unless asked."""
    if IS_WINDOWS and not load(home)["discovered"]:
        run_discovery(home, audit, hard, keep_out)


def add_user(home: str | os.PathLike, path: str, audit=None, hard=None, keep_out=()) -> tuple[bool, str]:
    """A folder the user chose in Settings. Same safety test; a folder removed earlier may be added back."""
    try:
        keep = _keep_list(keep_out)
    except Exception:
        return False, "The project list could not be read, so the folder was not added."
    ok, why = safe_folder(path, hard, home, keep)
    if not ok:
        return False, f"That folder cannot be used: {why}."
    folder = Path(path).resolve()
    data = load(home)
    if any(_norm(f["path"]) == _norm(folder) for f in data["folders"]):
        return True, "That folder is already in the list."
    _add(home, data, folder, "user", audit)
    return (True, "") if save(home, data) else (False, "The list could not be saved.")


def remove(home: str | os.PathLike, path: str) -> bool:
    """Take a folder out and remember that, so discovery and auto-add leave it out."""
    data = load(home)
    n = _norm(path)
    keep = [f for f in data["folders"] if _norm(f["path"]) != n]
    if len(keep) == len(data["folders"]):
        return False
    data["folders"] = keep
    if n not in {_norm(r) for r in data["removed"]}:
        data["removed"].append(str(path))
    return save(home, data)


def check_program(home: str | os.PathLike, program: str | os.PathLike, hard=None,
                  keep_out=()) -> tuple[bool, Path | None]:
    """(allowed, folder to add). Changes nothing: the folder is saved by `commit` once the whole command was
    judged. A program in a registered folder is allowed (.exe/.com, and .cmd/.bat there). Otherwise only an
    .exe/.com below Program Files or AppData\\Local\\Programs, in a folder that passes the safety test, that
    the user did not remove, and that is clear of every project folder and root."""
    folder = folder_for(program)
    if folder is None:
        return False, None
    suffix = Path(program).suffix.lower()
    data = load(home)
    if _known(data, folder, home):
        return suffix in PROGRAM_SUFFIXES + SCRIPT_SUFFIXES and not _removed(data, folder), None
    if suffix not in PROGRAM_SUFFIXES or _removed(data, folder):
        return False, None
    if not any(_inside(folder, r) and _norm(folder) != _norm(r) for r in auto_roots()) and not _is_user_home(folder):
        return False, None
    try:
        keep = _keep_list(keep_out)
    except Exception:
        return False, None
    return (True, folder) if safe_folder(folder, hard, home, keep)[0] else (False, None)


def commit(home: str | os.PathLike, folders_: list, audit=None, hard=None, project: str = "", keep_out=()) -> bool:
    """Save the folders `check_program` asked for, re-checking each one first. Audited as `tool_folder`."""
    data = load(home)
    changed = False
    try:
        keep = _keep_list(keep_out)
    except Exception:
        return False
    for f in folders_:
        f = Path(f)
        if _known(data, f, home) or _removed(data, f) or not safe_folder(f, hard, home, keep)[0]:
            continue
        _add(home, data, f, "auto", audit, project)
        changed = True
    return save(home, data) if changed else False


def add_auto(home: str | os.PathLike, program: str | os.PathLike, audit=None, hard=None, project: str = "",
             keep_out=()) -> bool:
    """`check_program` and `commit` in one step (the policy does them apart; this is for callers without a command)."""
    ok, folder = check_program(home, program, hard, keep_out)
    if ok and folder is not None:
        commit(home, [folder], audit, hard, project, keep_out)
    return ok


def grant_list(home: str | os.PathLike) -> list[Path]:
    """Folders to open for reading to the sandbox. Program Files, the Windows folder and ProgramData are
    already readable by the restricted token (and cannot be changed without administrator rights): left out."""
    skip = [v for v in (_env_path("ProgramFiles"), _env_path("ProgramFiles(x86)"), _env_path("SystemRoot"),
                        _env_path("ProgramData")) if v]
    out = [f for f in folders(home) if not any(_inside(f, s) for s in skip)]
    from . import bundled  # the whole bundled tool folders: git.exe in cmd\ runs helpers from MinGit's other folders
    for b in bundled.grant_folders():
        if not any(_norm(b) == _norm(o) for o in out) and not any(_inside(b, s) for s in skip):
            out.append(b)
    return out


def blocked_message(command: str, home: str | os.PathLike, output: str = "") -> str:
    """The sandbox refused to start a program that sits in a tool folder: say where to look. '' for any other
    command, and when the output does not show the program itself failing to start."""
    low = output.lower().replace("/", "\\")
    data = load(home)  # a folder the user removed counts too: the message tells them to add it back
    for f in [Path(x["path"]) for x in data["folders"]] + [Path(r) for r in data["removed"]]:
        pattern = re.escape(str(f).replace("\\", "/")).replace("/", "[\\\\/]")
        m = re.search(r"[\"']?(" + pattern + r"[^\"'\s]*?\.(?:exe|com|cmd|bat))", command, re.I)
        if m and ("failed to run" in low or m.group(1).lower().replace("/", "\\") in low):
            return (f"The sandbox could not start {m.group(1)}. Its folder is in Settings > Safety > Tools the sandbox "
                    "may read; if it was removed there, add it back, or turn the sandbox off for this project.")
    return ""
