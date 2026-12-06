"""Files other programs run by themselves, kept out of reach of commands that run without a click (build 36).

The Safe-project rule (projectrule.py) lets the project's own code run inside the OS sandbox without asking. That code
cannot leave the project folder, but inside it some files are read and run later by the user's own tools, outside any
sandbox: git hooks and git settings (`core.fsmonitor`, filters), editor tasks and settings, Python start-up files, a
virtual environment's programs, direnv and package-manager settings, and Trigami's own `.trigami` folder (the job file
names the acceptance command). For a command that runs without a click ("a guarded run"):

  * every one of these that already exists is made read-only for that run (Windows: a deny entry for a second SID that
    only guarded runs carry; Linux: a read-only bind), so it cannot be changed, renamed or deleted;
  * on Windows the run also cannot add a folder at the top of the project, so `.git`, `.vscode` or `.idea` cannot be
    created there (a new folder further down still can);
  * after the run, any of these names that did not exist before is moved to `.trigami/quarantine/` and the command's
    output says so.

A command the person approved with a click runs without this guard, as before.
"""

from __future__ import annotations

import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

# Names at the top of the project: folders and files that tools read and act on when they open the project.
ROOT_NAMES = frozenset({
    ".git", ".gitattributes", ".gitmodules", ".lfsconfig", ".githooks", ".husky", ".hg", ".github",
    ".vscode", ".idea", ".devcontainer", ".fleet", ".zed", ".vs", ".cursor", ".claude", ".mcp.json",
    ".envrc", ".env", ".npmrc", ".yarnrc", ".yarnrc.yml", ".pnpmfile.cjs", ".pre-commit-config.yaml",
    ".mise.toml", ".tool-versions", ".cargo", ".pdbrc", ".dir-locals.el", ".exrc", ".nvimrc", ".nvim.lua",
    "sitecustomize.py", "usercustomize.py", ".trigami", "pyvenv.cfg",
})
ROOT_SUFFIXES = (".code-workspace", ".pth", "._pth")
# Names that matter wherever they are: a repository or editor folder in a subfolder (editors and git find them there
# too), and the Python start-up files (a virtual environment's site-packages, an embedded Python's `._pth`).
ANY_NAMES = frozenset({".git", ".gitattributes", ".vscode", "sitecustomize.py", "usercustomize.py", "pyvenv.cfg",
                       "directory.build.props", "directory.build.targets", "nuget.config"})
ANY_SUFFIXES = (".pth", "._pth")
# Folders whose whole content is protected because one of them marks it: a virtual environment (pyvenv.cfg) or an
# embedded Python (a `._pth` file beside python.exe).
_MARKS_FOLDER = ("pyvenv.cfg", "._pth")
_SKIP = {"node_modules", "__pycache__", "site-packages", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
_DEPTH = 8
_LIMIT = 20000
QUARANTINE = Path(".trigami") / "quarantine"


def _low(name: str) -> str:
    return name.lower()


def is_protected_name(name: str, at_root: bool) -> bool:
    n = _low(name)
    if at_root and (n in ROOT_NAMES or n.endswith(ROOT_SUFFIXES)):
        return True
    return n in ANY_NAMES or n.endswith(ANY_SUFFIXES)


def is_protected_path(path: Path, root: Path) -> bool:
    """True when `path` (inside `root`) is, or is inside, one of the protected names."""
    try:
        rel = Path(os.path.normcase(str(Path(path).resolve()))).relative_to(Path(os.path.normcase(str(Path(root).resolve()))))
    except (OSError, ValueError, RuntimeError):
        return False
    return any(is_protected_name(part, i == 0) for i, part in enumerate(rel.parts))


@dataclass
class Snapshot:
    """What a walk of the project found: the protected paths that exist (`marks`, as found), every ordinary file
    (`files`, case-normalized, for "the task made this file"), and whether the walk was complete."""
    marks: dict = field(default_factory=dict)  # path -> file id, so a protected item swapped for a new one is seen
    files: set = field(default_factory=set)
    complete: bool = True
    top_done: bool = False  # the top folder itself was read in full


def _is_link(path: str) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return bool(getattr(st, "st_file_attributes", 0) & 0x400) or os.path.islink(path)


def _file_id(path: str) -> int:
    try:
        return os.lstat(path).st_ino
    except OSError:
        return -1


def snapshot(root: Path) -> Snapshot:
    """One bounded walk of the project. A protected folder is recorded but not entered (it is protected whole)."""
    root = Path(root).resolve()
    snap = Snapshot()
    seen = 0
    stack = [(str(root), 0)]
    while stack:
        d, depth = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = list(it)
        except OSError:
            snap.complete = False
            continue
        if depth > 0:
            marker = [e for e in entries if _low(e.name) == "pyvenv.cfg" or _low(e.name).endswith("._pth")]
            if marker:  # a virtual environment or an embedded Python: protected whole, not walked
                snap.marks.update((e.path, _file_id(e.path)) for e in marker)
                continue
        for e in entries:
            seen += 1
            if seen > _LIMIT:
                snap.complete = False
                return snap
            at_root = depth == 0
            if is_protected_name(e.name, at_root):
                snap.marks[e.path] = _file_id(e.path)
                continue
            try:
                if _is_link(e.path):
                    continue
                if e.is_dir(follow_symlinks=False):
                    if depth + 1 < _DEPTH and _low(e.name) not in _SKIP:
                        stack.append((e.path, depth + 1))
                    elif depth + 1 >= _DEPTH:
                        snap.complete = False
                elif e.is_file(follow_symlinks=False):
                    snap.files.add(os.path.normcase(e.path))
            except OSError:
                continue
        if depth == 0:
            snap.top_done = True
    return snap


def _hooks_folder(root: Path) -> str | None:
    """The folder `core.hooksPath` in the project's git settings names, when it is inside the project (live hooks)."""
    try:
        text = (root / ".git" / "config").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = re.search(r"(?im)^\s*hookspath\s*=\s*(.+?)\s*$", text)
    if not m:
        return None
    val = m.group(1).strip().strip('"')
    try:
        p = (root / val).resolve() if not os.path.isabs(val) else Path(val).resolve()
        p.relative_to(root)
    except (OSError, ValueError, RuntimeError):
        return None
    return str(p) if p.exists() and p != root else None


def guard_paths(root: Path, snap: Snapshot | None = None) -> list[Path]:
    """The existing paths to make read-only for a guarded run: each protected name found, or for a virtual
    environment or embedded Python the whole folder it marks, and a hooks folder the git settings name. Nested entries
    under another one are left out."""
    snap = snap if snap is not None else snapshot(root)
    root = Path(root).resolve()
    out: set[str] = set()
    hooks = _hooks_folder(root)
    if hooks:
        out.add(hooks)
    for p in snap.marks:
        name = _low(os.path.basename(p))
        if name == "pyvenv.cfg" or name.endswith("._pth"):
            parent = os.path.dirname(p)
            out.add(parent if os.path.normcase(parent) != os.path.normcase(str(root)) else p)
        else:
            out.add(p)
    kept = sorted(out, key=len)
    final: list[str] = []
    for p in kept:
        if not any(p == q or p.startswith(q + os.sep) for q in final):
            final.append(p)
    return [Path(p) for p in final]


def quarantine_new(root: Path, before: Snapshot, after: Snapshot) -> list[str]:
    """Move each protected path that appeared during a guarded run into `.trigami/quarantine/<time>/`. Returns the
    project-relative names moved (and any that could not be moved, marked so)."""
    root = Path(root).resolve()
    sure = before.complete and after.complete
    new = sorted(p for p, fid in after.marks.items() if before.marks.get(p) != fid)  # new, or replaced by another item
    if not sure:
        # A walk cut short may simply not have reached an item that was always there: only the top of the project,
        # which both walks read in full first, can be judged then.
        top = os.path.normcase(str(root))
        new = [p for p in new if os.path.normcase(os.path.dirname(p)) == top] if before.top_done and after.top_done else []
    if not new:
        return []
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest_root = root / QUARANTINE / stamp
    notes: list[str] = []
    for p in new:
        rel = os.path.relpath(p, str(root))
        if _low(Path(rel).parts[0]) == ".trigami":
            continue  # Trigami's own folder: the harness may make it while a command runs (Windows blocks the command)
        src = p
        if not os.path.lexists(src):
            continue
        target = dest_root / (rel + ".quarantined")  # the suffix keeps git, editors and Python from using it there
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(src, target)
            notes.append(rel)
        except OSError:
            # Not left in place when both walks were complete (so the item is surely the command's own): removed.
            try:
                if not sure:
                    raise OSError
                shutil.rmtree(src) if os.path.isdir(src) and not _is_link(src) else os.remove(src)
                notes.append(f"{rel} (could not be moved, so it was removed)")
            except OSError:
                notes.append(f"{rel} (could not be moved: check it before you use git or an editor here)")
    return notes


def quarantine_note(moved: list[str]) -> str:
    if not moved:
        return ""
    return ("\n[Trigami moved " + ", ".join(moved) + f" to {QUARANTINE.as_posix()}/: a command that runs without asking may "
            "not create files that git, editors or Python run by themselves. Ask the user if one of them is needed.]")
