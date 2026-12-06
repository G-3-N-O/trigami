"""Is this the packaged single executable, and how do helper processes start? (ARCHITECTURE 1.10, 1.14)

A packaged build (Nuitka onefile, or PyInstaller as the fallback) has no Python to run
`python -m trigami` or `python script.py`, so every place that used to relaunch the
interpreter relaunches the executable itself with a hidden `--internal-*` command instead.
`dispatch_internal` runs those before the normal argument parser. Plain stdlib only; no
imports from the rest of the package at module level.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

SANDBOX_HELPER = "--internal-sandbox-helper"
ASKPASS = "--internal-askpass"
UNINSTALL_CLEANUP = "--internal-uninstall-cleanup"
NET_HELPER = "--internal-net"  # elevated install or remove of the sandbox network block
TERMINAL = "--internal-terminal"  # the "Trigami Terminal" Start menu shortcut
TERMINAL_PROFILE = "Trigami Terminal"
INTERNAL_COMMANDS = (SANDBOX_HELPER, ASKPASS, UNINSTALL_CLEANUP, TERMINAL, NET_HELPER)


def is_frozen() -> bool:
    """True inside a packaged build: PyInstaller sets sys.frozen, Nuitka defines __compiled__ in each module."""
    return bool(getattr(sys, "frozen", False)) or "__compiled__" in globals()


def executable_path() -> str:
    """The program to start for a helper process: the installed exe when packaged (sys.argv[0] is the
    original path in a onefile build), else the Python running now."""
    if is_frozen():
        original = os.environ.get("TRIGAMI_EXE") or sys.argv[0]
        if original and Path(original).suffix.lower() == ".exe" and Path(original).is_file():
            return str(Path(original).resolve())
    return sys.executable


def install_dir() -> Path | None:
    """The folder holding the packaged exe, or None when running from source."""
    if not is_frozen():
        return None
    exe = Path(executable_path())
    return exe.parent if exe.suffix.lower() == ".exe" else None


def terminal_command(exe: str, which=None) -> list[str]:
    """The command that opens the terminal view in its own window: Windows Terminal with the Trigami
    profile when wt.exe exists, else a plain console window."""
    import shutil
    wt = (which or shutil.which)("wt.exe")
    if wt:
        return [wt, "-p", TERMINAL_PROFILE]
    return ["conhost.exe", exe, "tui"]


def dispatch_internal(argv: list[str]) -> int | None:
    """Run a hidden helper command and return its exit code, or None when argv is not one."""
    if not argv or argv[0] not in INTERNAL_COMMANDS:
        return None
    if argv[0] == SANDBOX_HELPER:
        from . import sandbox
        sandbox._helper_main()
        return 0
    if argv[0] == NET_HELPER:
        from . import sandbox_net
        return sandbox_net._cli(argv[1] if len(argv) > 1 else "", argv[2] if len(argv) > 2 else "")
    if argv[0] == UNINSTALL_CLEANUP:
        from .config import config_home
        from .uninstall import run_cleanup
        for note in run_cleanup(Path(argv[argv.index("--home") + 1]) if "--home" in argv[1:] else config_home()):
            print(note)
        return 0
    if argv[0] == TERMINAL:
        import subprocess
        subprocess.Popen(terminal_command(executable_path()), cwd=str(Path.home()))
        return 0
    from .remote import askpass
    return askpass.main([sys.argv[0]])
