"""Install scope "Just me" for shell commands (build 54).

With Settings > Advanced > "Install new tools for" = "Just me" (`advanced.install_scope` = "user", the default), nothing may ask
Windows for administrator approval. The harness's own installs already honor that (stack.py, userinstall.py), but the model
can still run an installer through the shell tool: on 2026-11-07 it ran a machine-wide Java MSI, Windows raised a UAC prompt
(card `admin.prompt`) and the run sat blocked. This module spots the obviously machine-wide installer commands so the policy can
refuse them before anything runs, with a message that points the model at the per-user way, and it writes the matching
guidance for the system prompt.

Spotted: msiexec, an .msi file started as a program, `winget install|upgrade` without `--scope user`, `choco install|upgrade`,
and `Start-Process -Verb RunAs`. Everything else (zip extracts, `winget install --scope user`, `pip install --user`) is left alone.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Callable

_MSIEXEC = re.compile(r"(?<![\w.\-])msiexec(?:\.exe)?(?![\w\-])", re.I)
# an .msi named as the thing to run: first word of a segment, or after start / Start-Process / & / call / Invoke-Item / cmd /c
_MSI_RUN = re.compile(
    r"""(?:^|[;&|(\n]|\b(?:start|start-process|invoke-item|ii|call|cmd(?:\.exe)?\s+/[ck])\b)\s*(?:-filepath\s+)?(?:&\s*)?["']?[^\s"';|&]*\.msi\b""",
    re.I)
_MSI_RUN_QUOTED = re.compile(
    r"""(?:^|[;&|(\n]|\b(?:start|start-process|invoke-item|ii|call|cmd(?:\.exe)?\s+/[ck])\b)\s*(?:-filepath\s+)?(?:&\s*)?(?:"[^"]*\.msi"|'[^']*\.msi')""",
    re.I)
_WINGET =re.compile(r"(?<![\w.\-])winget(?:\.exe)?\s+(?P<rest>[^;&|\n]*)", re.I)
_CHOCO = re.compile(r"(?<![\w.\-])(?:choco|chocolatey)(?:\.exe)?\s+(?:install|upgrade)\b", re.I)
_RUNAS = re.compile(r"-verb\s+runas\b", re.I)
_SCOPE_USER = re.compile(r"--scope(?:\s+|=)user\b", re.I)


def tools_folder() -> str:
    """The per-user folder the harness itself installs tools into (userinstall.tools_root)."""
    local = os.environ.get("LOCALAPPDATA")
    return str(Path(local) / "Programs" / "Trigami Tools") if local else "your own profile folder"


def machine_install_problem(command: str) -> str:
    """The reason (a short label) when the command line is an obviously machine-wide install, else ""."""
    cmd = str(command or "")
    if not cmd.strip():
        return ""
    if _MSIEXEC.search(cmd):
        return "msiexec runs a machine-wide Windows installer"
    if _MSI_RUN.search(cmd) or _MSI_RUN_QUOTED.search(cmd):
        return "an .msi file is a machine-wide Windows installer"
    if _RUNAS.search(cmd):
        return "Start-Process -Verb RunAs asks Windows for administrator rights"
    if _CHOCO.search(cmd):
        return "Chocolatey installs machine-wide and needs administrator rights"
    for m in _WINGET.finditer(cmd):
        rest = m.group("rest")
        words = rest.lower().split()
        if words and words[0] in ("install", "upgrade", "update") and not _SCOPE_USER.search(rest):
            return "winget install without --scope user installs machine-wide"
    return ""


def blocked_message(why: str) -> str:
    """The text the model sees when a machine-wide installer is refused."""
    return (f"blocked: {why}, and Install new tools for is set to Just me, so nothing may ask Windows for administrator "
            "approval. Install per user instead: download the tool's .zip or .tar.gz (the portable build, not the .msi or .exe "
            f"installer) and extract it into {tools_folder()}\\<tool>, then call it by its full path or add it to PATH inside the "
            "command; or use `winget install --id <id> -e --scope user`; or `pip install --user`. Try again that way.")


def check_command(command: str, scope: str | Callable[[], str] | None) -> str:
    """The refusal text when `scope` is "Just me" ("user") and the command is a machine-wide installer, else ""."""
    if scope is None:
        return ""
    try:
        value = scope() if callable(scope) else scope
    except Exception:
        value = "user"
    if str(value) != "user":
        return ""
    why = machine_install_problem(command)
    return blocked_message(why) if why else ""


def guidance(scope: str | Callable[[], str] | None) -> str:
    """The system prompt paragraph for the scope; "" when installs are allowed for everyone or nothing is known."""
    if scope is None:
        return ""
    try:
        value = scope() if callable(scope) else scope
    except Exception:
        value = "user"
    if str(value) != "user":
        return ""
    return ("Installs are per user, with no administrator approval: msiexec, .msi files and winget without --scope user are refused. "
            f"Use portable .zip builds extracted into {tools_folder()}\\<tool> (run by full path), `winget install --scope user`, "
            "or `pip install --user`.")
