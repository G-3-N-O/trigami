"""Build 61 (9d): a pre-flight look at a shell command for known waits-forever patterns.

It only warns: the command still runs (stdin is always closed, so a prompt cannot be answered, and the command's
timeout still applies). The warning is fixed text with the fix; nothing from the command is copied into it.
Used for local `shell` and for `remote_run` / `remote_job_start` through the executor.
"""

from __future__ import annotations

import re

_I = re.IGNORECASE


def _has(cmd: str, pat: str) -> bool:
    return re.search(pat, cmd, _I) is not None


def warnings(command: object) -> list[str]:
    if not isinstance(command, str) or not command.strip():
        return []
    c = command
    out: list[str] = []
    if _has(c, r"(?<![\w.-])robocopy(?:\.exe)?\b") and not (_has(c, r"\s/R:\d") and _has(c, r"\s/W:\d")):
        out.append("robocopy without /R:1 /W:1 retries a locked file a million times; add /R:1 /W:1")
    if _has(c, r"(?<![\w.-])(?:pause|choice)(?:\.exe)?(?![\w.-])") or _has(c, r"\bRead-Host\b"):
        out.append("this command waits for a keypress or typed answer that nobody can give; remove pause, choice or Read-Host")
    if _has(c, r"\bmsiexec\b") and not _has(c, r"\s/(?:qn|quiet|passive|qb)\b"):
        out.append("msiexec without /qn can open a window and wait; add /qn /norestart")
    if _has(c, r"\b(?:apt|apt-get|yum|dnf)\s+(?:-\S+\s+)*(?:install|remove|upgrade)\b") and not _has(c, r"\s-y\b|--yes|--assume-yes"):
        out.append("a package install without -y asks for confirmation; add -y")
    if _has(c, r"\b(?:choco|scoop)\s+install\b") and not _has(c, r"\s-y\b|--yes|--confirm"):
        out.append("choco install without -y asks for confirmation; add -y")
    if _has(c, r"\bwinget\s+install\b") and not _has(c, r"--accept-(?:source|package)-agreements|--silent|-h\b"):
        out.append("winget install can wait on a license prompt; add --silent --accept-package-agreements --accept-source-agreements")
    if _has(c, r"\bgit\s+(?:clone|push|pull|fetch|ls-remote)\b") and _has(c, r"https?://") and not _has(c, r"GIT_TERMINAL_PROMPT"):
        out.append("git over https can ask for a username and password; set GIT_TERMINAL_PROMPT=0 so it fails instead")
    if _has(c, r"(?<![\w.-])ssh(?:\.exe)?\s") and not _has(c, r"BatchMode"):
        out.append("ssh can ask for a password or a host key answer; add -o BatchMode=yes")
    if _has(c, r"\b(?:npm|npx)\s+(?:init|create)\b") and not _has(c, r"\s-y\b|--yes"):
        out.append("npm init asks questions; add -y")
    if _has(c, r"\b(?:pip3?|python\d?\s+-m\s+pip)\s+uninstall\b") and not _has(c, r"\s-y\b|--yes"):
        out.append("pip uninstall asks for confirmation; add -y")
    return out


def warning_line(command: object) -> str:
    """One line, or "" when the command looks fine."""
    w = warnings(command)
    return ("Pre-flight warning (the command still ran; stdin is closed, so it cannot be answered): " + "; ".join(w) + ".") if w else ""
