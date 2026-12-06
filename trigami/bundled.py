"""The small tools the installer bundles: portable Git (MinGit) and ripgrep (build 38a).

The installer puts them under `<install dir>\\tools\\mingit` and `<install dir>\\tools\\ripgrep`. Trigami uses its own
copy only when the computer has none of its own: every lookup here tries the system first (PATH and the usual
install folders) and falls back to the bundled copy last. From source or in the portable exe there is no install
folder, so nothing is bundled and these functions return nothing extra.

The install folder is write-protected from the agent already (`guard._code_and_env_trees` lists it), and the tool
folders list (`toolfolders`) makes the bundled folders readable and runnable by the sandbox and puts them at the end
of the shell's PATH, so a system copy always wins.
"""

from __future__ import annotations

import os
from pathlib import Path

from .frozen import install_dir

# name -> path of the program relative to the tools folder
PROGRAMS = {
    "git": ("mingit", "cmd", "git.exe"),
    "rg": ("ripgrep", "rg.exe"),
}


def tools_dir(base: Path | None = None) -> Path | None:
    """`<install dir>\\tools`, or None when not installed (source run, portable exe outside an install)."""
    base = base if base is not None else install_dir()
    return None if base is None else Path(base) / "tools"


def bundled_path(name: str, base: Path | None = None, exists=os.path.isfile) -> str:
    """Full path of the bundled copy of `name` ("git" or "rg"), or '' when it is not there."""
    parts = PROGRAMS.get(name.lower().removesuffix(".exe"))
    root = tools_dir(base)
    if not parts or root is None:
        return ""
    p = root.joinpath(*parts)
    return str(p) if exists(p) else ""


def find_program(name: str, which=None, base: Path | None = None, exists=os.path.isfile) -> str:
    """The system copy of `name` if there is one on PATH, else the bundled copy, else ''."""
    import shutil
    found = (which or shutil.which)(name)
    return str(found) if found else bundled_path(name, base, exists)


def path_folders(base: Path | None = None, isdir=os.path.isdir) -> list[Path]:
    """Folders of the bundled programs that exist (for the shell's PATH): MinGit's `cmd` and ripgrep's folder."""
    root = tools_dir(base)
    if root is None:
        return []
    out = [root.joinpath(*parts[:-1]) for parts in PROGRAMS.values()]
    return [p for p in out if isdir(p)]


def grant_folders(base: Path | None = None, isdir=os.path.isdir) -> list[Path]:
    """Folders the sandbox may read and run from: each whole bundled tool folder (git.exe in `cmd` runs helper
    programs from MinGit's other folders)."""
    root = tools_dir(base)
    if root is None:
        return []
    out = [root / parts[0] for parts in PROGRAMS.values()]
    return [p for p in out if isdir(p)]
