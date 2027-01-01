"""The single permission choke point.

`Policy.check(tool, args) -> Decision` is called by the executor before EVERY
tool call. Nothing else in the codebase decides whether a call may run, and
there is no flag or environment variable that skips it. Model output is data.

Verdicts:
  allow   run it
  confirm ask a human (no human available means deny)
  deny    never run; the reason goes back to the model as the tool result

Evaluation order, always:
  1. hard-deny: harness-owned paths (config, policy files, models registry,
     secrets, spend ledger, audit log), by fully resolved path. No profile
     or toggle changes this. Braveheart (build 84) does not skip it either
     unless the person turned the matching restriction line off: see below.
  2. base rules: allowed roots and their ro/rw mode, huge writes, the
     destructive-command list, argument checks. Denies here are final.
  3. toggles and profile: turn the remaining `confirm` verdicts into `allow`
     (auto-allowed, and flagged so the audit log says so).

Shell commands that name a protected path, whose path-like tokens hit the
protected set, a read-only root or a place outside the roots, or that build a
path with quotes or variables, stay `confirm` in every mode (a "locked"
confirm). That is a speed bump on command text, not a sandbox.

Braveheart (build 84, NEXT_BUILD 225) is "allow all, with restriction lines". With it on, this module allows every known
tool call at once EXCEPT what still blocks, and every confirm that is left (a locked one included: the Office-file card, the
sensitive browser actions, a locked remote-machine confirm) is answered by the broker according to the person's restriction
lines (ui/broker.py), not by this module. What still blocks under Braveheart:
  - the protect lines, each of which the person can turn off (Settings.bh_protect, three plain keys):
      protect_settings    braveheart.spend_cap, braveheart.config_file (every file of the config home, the Wisdom key folder,
                          braveheart-lines.json) and ext.protected;
      protect_program     braveheart.program_files (Trigami's own code and Python environment: write_file into it, a shell
                          command or an MCP/extension argument that names it);
      protect_destructive braveheart.destructive (mkfs, `format X:`, `dd of=/dev/..`, a fork bomb, a recursive delete of a
                          drive, root, home or a parent of one) and braveheart.too_large (a write over max_write_bytes);
  - what no line governs: project-state files (projmem.owned), the bot-check guard (bot.*), the "Just me" install scope
    (shell.machine_install), device and UNC paths, an unknown tool, and a bad browse call.
When a line is off and a call would have been blocked by it, the allow says so in its reason, so the audit line names the line.
"""

from __future__ import annotations

import ipaddress
import json
import threading
import os
import re
import shutil
import socket
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

from . import bhlines as _bhlines, officeconv, officetrust
from .audit import summarize_args
from .config import Settings, config_home
from .projectrule import is_project_command
from .remote import gate as _remote_gate
from .guard import (  # noqa: F401  (resolve_in_jail and IS_WINDOWS are re-exported)
    IS_WINDOWS, RW, HardDeny, PathGuard, RootSet, _norm, resolve_in_jail, resolve_path,
)

ALLOW, CONFIRM, DENY = "allow", "confirm", "deny"

# Where the "*" root removes the out-of-roots check, a shell that changes directory
# or hides its text (an encoded command) could reach the harness's code with a
# relative name. Both lock when the command may write. PowerShell takes any prefix
# of -EncodedCommand (and the dash can be an en dash, an em dash or a slash).
_DASH = r"[-/\u2010-\u2015\u2212]"
_CD_RE = re.compile(
    r"(?is)(?<![\w.$\\/-])(?:cd|chdir|pushd|set-location|sl|push-location)(?=$|[\s.\\/;&|)\"'])"
    r"|-{1,2}(?:workingdirectory|wd)\b")
_ENC_LONG = "|".join(sorted({"encodedcommand"[:n] for n in range(3, 15)} | {"encodedarguments"[:n] for n in range(3, 17)},
                            key=len, reverse=True))
_ENC_RE = re.compile(rf"(?i)(?<![\w-]){_DASH}(?:{_ENC_LONG})(?=[\s:=\"']|$)")
_ENC_SHORT_RE = re.compile(rf"(?i)(?<![\w-]){_DASH}(?:e|ec|en|ea)(?=[\s:=\"']|$)")
_POWERSHELL_RE = re.compile(r"(?i)powershell|pwsh")


def _encoded(cmd: str) -> bool:
    return bool(_ENC_RE.search(cmd) or (_POWERSHELL_RE.search(cmd) and _ENC_SHORT_RE.search(cmd)))


def shell_escape_hatch(cmd: str) -> str:
    """'cd' or 'encoded' when the command changes directory or runs an encoded
    command, else ''. The short flags -e, -ec, -en and -ea count only next to a
    PowerShell name (other tools use -e for something harmless)."""
    if _CD_RE.search(cmd):
        return "cd"
    if _ENC_RE.search(cmd) or (_POWERSHELL_RE.search(cmd) and _ENC_SHORT_RE.search(cmd)):
        return "encoded"
    return ""

# Read-only commands that may run without confirmation (see check_shell).
# git is intentionally absent: --output, -c, --ext-diff and friends write
# files or run code.
DEFAULT_SHELL_ALLOWLIST = frozenset({
    "ls", "dir", "pwd", "cat", "type", "echo", "head", "tail", "wc", "grep", "findstr",
    "get-childitem", "get-content", "get-location", "select-string",
})

# A backslash is a path separator on Windows only; on POSIX it is an escape
# character (`cat \/etc\/passwd` reaches /etc/passwd), so it is not "safe" there.
_SAFE_COMMAND_WIN = re.compile(r"[A-Za-z0-9 _.\-/\\:]+")
_SAFE_COMMAND_POSIX = re.compile(r"[A-Za-z0-9 _.\-/:]+")
_SAFE_FLAG = re.compile(r"-{1,2}[A-Za-z][A-Za-z0-9\-]*")
# Only single-letter Windows flags (dir /b, findstr /i, /?). Longer tokens such
# as /Windows are paths and get resolved like any other argument.
_WIN_SLASH_FLAG = re.compile(r"/[A-Za-z?]")

# Commands that search file contents; pointing them at a directory is a bulk read.
_CONTENT_SEARCH = frozenset({"grep", "findstr", "select-string"})

# A command word counts only where a command can start: at the beginning, after
# ; & | a newline, ( or $(, after a shell keyword, or after a wrapper such as
# sudo, env, `cmd /c`, `sh -c` or `powershell -Command` (optionally quoted). So
# `grep reboot log` and `echo format c:` are not matched, `echo hi; reboot` is.
_CMD_START = (
    r"(?:^|[;&|\n(`]|\$\()\s*"
    r"(?:(?:sudo|doas|env|nohup|time|command|exec|xargs|nice|start|call|then|do|else|elif|if|while|until|!"
    r"|(?:cmd(?:\.exe)?)\s+/[ck]|(?:sh|bash|zsh|dash)\s+-[a-z]*c"
    r"|(?:powershell|pwsh)(?:\.exe)?(?:\s+-[a-z]+)*?\s+-c(?:ommand)?|timeout\s+\S+|ssh\s+(?:-\S+\s+)*\S+)"
    r"\s+(?:(?:-\S+|\w+=\S*)\s+)*)*"
    r"""["']?(?:[^\s;&|"']*[\\/])?"""
)


def _cmd(names: str, tail: str = r"\b") -> "re.Pattern[str]":
    return re.compile(_CMD_START + r"(?:" + names + r")(?:\.exe)?" + tail, re.I)


# Build 84: the four commands that wipe or ruin a drive, shared by the normal deny list and the Braveheart protect_destructive line
# (power control, piping into an interpreter and `del /s` of a folder are NOT in it: Braveheart allows those).
_WIPE_SHELL = (
    (_cmd(r"mkfs(?:\.\w+)?"), "filesystem creation"),
    (_cmd(r"format", r"\s+[a-z]:"), "disk format"),
    (_cmd(r"dd", r"\s+[^|;]*\bof=/dev/"), "raw device write"),
    (re.compile(r":\(\)\s*\{"), "fork bomb"),
)
_MKFS, _FORMAT, _DD, _FORK_BOMB = _WIPE_SHELL
# Build 84 review M4: more ways to wipe a Windows drive. Braveheart's protect_destructive line only: the normal deny list
# (_DENY_SHELL) is unchanged, so Braveheart-off verdicts are the same as before.
_BH_WIPE_SHELL = (
    (_cmd(r"format(?:\.com)?", r"""\s+(?:[/-]\S+\s+)*["']?[a-z]:"""), "disk format"),
    (_cmd(r"format-volume"), "disk format"),
    (_cmd(r"clear-disk"), "disk wipe"),
    (_cmd(r"initialize-disk", r"\b[^|;&\n]*-removedata"), "disk wipe"),
    (_cmd(r"remove-partition"), "partition removal"),
    (_cmd(r"diskpart"), "disk partitioning"),
    (_cmd(r"cipher", r"\s+(?:\S+\s+)*?/w\b"), "free-space wipe"),
)
_DENY_SHELL = [
    _MKFS,
    _FORMAT,
    (_cmd(r"shutdown|reboot|halt|poweroff|restart-computer|stop-computer"), "power control"),
    _DD,
    (_cmd(r"del", r"\s+(/[a-z]\s+)*/[sq]\b"), "recursive delete"),
    (re.compile(r"\|\s*(sh|bash|zsh|iex|invoke-expression)\b", re.I), "piping content into an interpreter"),
    _FORK_BOMB,
]

# What the person sees for each Braveheart protect line (the same words as the Settings page).
_PROTECT_LINE_LABELS = {k: _bhlines._LABELS[k] for k in _bhlines.PROTECT_KEYS}  # one source: bhlines

# Build 60: getting past a site's bot check. Browser impersonation and stealth tools are refused unless the person turned on
# "Allow getting past bot checks" (Settings > Safety); CAPTCHA-solving services are refused always, whatever is on, Braveheart included.
_NOT_WORD = r"(?<![\w-])"
_NOT_WORD_AFTER = r"(?![\w-])"
_BOT_BYPASS = re.compile(
    _NOT_WORD + r"(?:curl[_.-]cffi|cloudscraper|undetected[_-]?(?:chromedriver|playwright)|playwright[_-]stealth|selenium[_-]stealth|"
    r"puppeteer-extra-plugin-stealth|flaresolverr|curl-impersonate|curl_chrome\d*|tls[_-]client|nodriver|zendriver|primp|hrequests|"
    r"camoufox|patchright|seleniumbase)" + _NOT_WORD_AFTER
    + r"|\bimpersonate\s*=\s*[\"']?(?:chrome|safari|edge|firefox|ff|opera)", re.I)
_CAPTCHA_SOLVER = re.compile(
    _NOT_WORD + r"(?:2captcha|twocaptcha|anti-?captcha|anticaptcha\w*|python_anticaptcha|capsolver|capmonster|deathbycaptcha|nopecha|"
    r"solvecaptcha|(?:h|re)?captcha[_-]?(?:solver|breaker|cracker))", re.I)
# Source files are scanned only on their import lines (so Trigami can write its own policy, tests and docs that merely name
# these tools); install lines and dependency manifests are scanned whole.
_IMPORT_LINE = re.compile(r"^[ \t]*(?:from[ \t]+\S+[ \t]+import\b.*|import[ \t]+.*|(?:const|let|var)[ \t]+.*\brequire\(.*|.*\bfrom[ \t]+[\"'].*)$", re.I | re.M)
_MANIFESTS = re.compile(r"(?:^|[/\\])(?:requirements[^/\\]*\.(?:txt|in)|pyproject\.toml|pipfile|package\.json|setup\.(?:py|cfg)|environment\.ya?ml)$", re.I)

# Commands that read the computer's saved passwords and keys. Never denied (a user may mean it), but always a
# locked confirm, even for a command the allowlist would run on its own.
_SECRET_STORE_PATTERNS = [
    re.compile(p, re.I) for p in (
        r"CredRead", r"CredEnum", r"CredWrite", r"CredDelete", r"cmdkey", r"Get-StoredCredential", r"New-StoredCredential",
        r"Remove-StoredCredential", r"keyring", r"secret-tool",
        r"security\s+find-generic-password", r"vaultcmd", r"PasswordVault",
    )
]

# Delete commands are checked token by token (see delete_verdict), so flag
# order, flag separation (`-r -f`, `--recursive --force`, `/s /q`, `/s/q`) and
# wrappers (`cmd /c rd /s /q C:\`, `sudo rm -rf /`) do not matter.
_RM_NAMES = frozenset({"rm", "remove-item", "ri"})
_WIN_DEL_NAMES = frozenset({"rd", "rmdir", "del", "erase"})
_SLASH_FLAGS = re.compile(r"(/[a-z?])+", re.I)
_RELATIVE_DANGER = re.compile(r"^(\*|\.\.|\$|%)")  # cannot be told apart from a root or parent
_ABSOLUTE = re.compile(r"^(/|\\|~|[A-Za-z]:)")
_DRIVE_ONLY = re.compile(r"^[A-Za-z]:[\\/]*$")
_RM_CLUSTER = re.compile(r"[rfivdx]+")


def _is_recursive_arg(low: str) -> bool:
    """Exact recursive flags: -r -R -rf -fr (rm clusters), --recursive, and the
    PowerShell -Recurse with its unambiguous prefixes (-re -rec ...). A flag that
    merely contains an r, such as -force, is not recursive."""
    if low.startswith("--"):
        body = low[2:]
        return bool(body) and ("recursive".startswith(body) or "recurse".startswith(body))
    body = low[1:]
    if not body:
        return False
    return "recurse".startswith(body) or (bool(_RM_CLUSTER.fullmatch(body)) and "r" in body)


def _absolute_target_verdict(t: str, roots: list[Path], home: Path) -> str:
    """For an absolute delete target: 'deny' for the filesystem anchor, the home
    folder, a root or a parent of one (or anything that cannot be resolved), else 'confirm'."""
    if re.search(r"[$%`]", t):
        return "deny"  # a variable: the real target is unknown
    if _DRIVE_ONLY.match(t):
        return "deny"
    cut = min((t.find(c) for c in "*?[" if c in t), default=-1)
    if cut >= 0:
        t = re.sub(r"[^\\/]*$", "", t[:cut]) or "/"
    if t.startswith("~"):
        t = os.path.expanduser(t)
        if t.startswith("~"):
            return "deny"
    try:
        p = _norm(Path(t).resolve())
        h = _norm(home.resolve())
    except (OSError, ValueError, RuntimeError):
        return "deny"
    if p.parent == p or p == h or h.is_relative_to(p):
        return "deny"
    for r in roots:
        n = _norm(r)
        if n == p or n.is_relative_to(p):
            return "deny"
    return "confirm"


def _delete_verdict(name: str, args: list[str], roots: list[Path], home: Path) -> tuple[str, str]:
    """(deny label, confirm reason) for one delete command; either may be ''."""
    recursive = slash_s = False
    targets: list[str] = []
    for a in args:
        low = a.lower()
        if low == "--":
            continue
        if low.startswith("--"):
            recursive = recursive or _is_recursive_arg(low)
        elif (param := _PATH_PARAM.fullmatch(a)):
            targets.append(param[1].strip("\"\x27"))
        elif _SLASH_FLAGS.fullmatch(a):
            slash_s = slash_s or "s" in low
        elif low.startswith("-") and len(low) > 1:
            recursive = recursive or _is_recursive_arg(low)
        else:
            targets.append(a)
    if name in _WIN_DEL_NAMES and slash_s:
        recursive = True
        if not any(_ABSOLUTE.match(t) for t in targets):
            return "recursive delete", ""
    if not recursive:
        return "", ""
    confirm = ""
    for t in targets:
        if _ABSOLUTE.match(t):
            v = _absolute_target_verdict(t, roots, home)
            if v == "deny":
                return "recursive delete of a root, home, drive or parent", ""
            confirm = confirm or f"recursive delete of '{t[:80]}'"
        elif _RELATIVE_DANGER.match(t):
            return "recursive delete of a root, home, drive or parent", ""
    return "", confirm


def _delete_segments(cmd: str, pipelines=False):
    """Keep the original checks, then add interpretations for spaced targets.
    Additional views can tighten a verdict but never discard an existing deny.
    A quoted Windows path keeps backslashes, spaces and shell punctuation.
    """
    for segment in re.split(r"[;&\n]+" if pipelines else r"[;|&\n]+", cmd):
        yield [[t.strip("\"'\x60") for t in st.split()] for st in re.split(r"(?<!\|)\|(?!\|)", segment)]
    if not re.search(r"(?i)\b(?:rm|remove-item|ri|rd|rmdir|del|erase)\b", cmd):
        return
    # Preserve quoted spans inside e.g. -LiteralPath:"...". Also consider
    # unquoted absolute names split on spaces, without consuming another path.
    pattern = r"""(?:[^\s;|&"']+|"[^"\r\n]*"|'[^'\r\n]*')+|[;|&\n]+"""
    for merge in (False, True):
        stages = [[]]
        join = False
        previous_end = 0
        for match in re.finditer(pattern, cmd):
            raw = match[0]
            if raw[0] in ";|&\n":
                if pipelines and raw == "|":
                    stages.append([])
                else:
                    yield stages
                    stages = [[]]
                join = False
                continue
            # Remove only paired delimiters. In a double-quoted path an
            # apostrophe (e.g. O'Brien) remains a literal filename character.
            tok = re.sub(r"""("[^"]*"|'[^']*')""", lambda span: span[0][1:-1], raw)
            absolute = bool(_ABSOLUTE.match(tok) or _PATH_PARAM.fullmatch(tok))
            if merge and join and raw == tok and not absolute and not tok.startswith("-"):
                stages[-1][-1] += cmd[previous_end:match.start()] + tok
            else:
                stages[-1].append(tok)
                join = absolute and raw == tok
            previous_end = match.end()
        yield stages


def delete_verdict(cmd: str, roots=(), home: Path | None = None) -> tuple[str, str]:
    """Check delete commands in `cmd`. Returns (deny label, confirm reason): a
    recursive delete of the anchor, home, a root or a parent of one is denied;
    a recursive delete of any other absolute path needs a confirm."""
    root_list = [Path(r) for r in roots]
    home = home or Path.home()
    confirm = ""
    for stages in _delete_segments(cmd):
        toks = stages[0]
        for i, tok in enumerate(toks):
            name = re.split(r"[\\/]", tok)[-1].lower()
            if name.endswith(".exe"):
                name = name[:-4]
            if name in _RM_NAMES or name in _WIN_DEL_NAMES:
                label, why = _delete_verdict(name, toks[i + 1:], root_list, home)
                if label:
                    return label, ""
                confirm = confirm or why
    return "", confirm


_WIPE_VAR_TARGETS = frozenset({
    "$home", "${home}", "$env:userprofile", "${env:userprofile}", "%userprofile%", "$env:homedrive", "${env:homedrive}",
    "%homedrive%", "$env:systemdrive", "${env:systemdrive}", "%systemdrive%", "$env:homepath", "%homepath%",
})


def _wipe_target_literal(t: str, home: Path) -> bool:
    """True when the delete target NAMES a drive, a filesystem root, the home folder or a parent of one, literally.
    An unresolved variable (`$d`, `%TEMP%/x`), a bare `*`, `..` or a relative folder is not named literally: false."""
    if re.search(r"[$%`]", t):
        return re.sub(r"[\\/*]+$", "", t).lower() in _WIPE_VAR_TARGETS
    if _DRIVE_ONLY.match(t):
        return True
    cut = min((t.find(c) for c in "*?[" if c in t), default=-1)
    if cut >= 0:
        t = re.sub(r"[^\\/]*$", "", t[:cut]) or "/"
    if t.startswith("~"):
        t = os.path.expanduser(t)
        if t.startswith("~"):
            return False
    try:
        p = _norm(Path(t).resolve())
        h = _norm(home.resolve())
    except (OSError, ValueError, RuntimeError):
        return False
    return p.parent == p or p == h or h.is_relative_to(p)


_LISTERS = frozenset({"gci", "get-childitem", "dir", "ls", "get-item", "gi"})
_PATH_PARAM = re.compile(r"-(?:p|pa|pat|path|l|li|lit|lite|liter|litera|literal|literalp|literalpa|literalpat|literalpath):(.+)", re.I)


def _flag_on(low: str) -> bool:
    """Build 84 review M4: whether a recursive flag is on. `-Recurse:$true` and a bare `-Recurse` are on, `-Recurse:$false` is off,
    and a value that is not plainly false (a variable) counts as on, so it fails closed."""
    head, sep, val = low.partition(":")
    if not _is_recursive_arg(head):
        return False
    return not sep or val.strip("\"'") not in ("$false", "0", "false")


def _delete_stage(toks: list[str]):
    """For the tokens of one command stage: (recursive, targets) when it holds a delete command, else None."""
    for i, tok in enumerate(toks):
        name = re.split(r"[\\/]", tok)[-1].lower()
        if name.endswith(".exe"):
            name = name[:-4]
        if name not in _RM_NAMES and name not in _WIN_DEL_NAMES:
            continue
        recursive = slash_s = False
        targets: list[str] = []
        for a in toks[i + 1:]:
            low = a.lower()
            pm = _PATH_PARAM.fullmatch(a)
            if low == "--":
                continue
            if pm:
                targets.append(pm.group(1))
            elif low.startswith("-") and len(low) > 1:
                recursive = recursive or _flag_on(low)
            elif _SLASH_FLAGS.fullmatch(a):
                slash_s = slash_s or "s" in low
            else:
                targets.append(a)
        return recursive or (name in _WIN_DEL_NAMES and slash_s), targets
    return None


def _named_wipe_target(t: str, home: Path) -> bool:
    return bool(_ABSOLUTE.match(t) or t[:1] in ("$", "%")) and _wipe_target_literal(t, home)


def wipe_delete_label(cmd: str, roots=(), home: Path | None = None) -> str:
    """Build 84 (Braveheart protect_destructive): a label when some delete command in `cmd` is a RECURSIVE delete whose target
    literally is a drive, a filesystem root, the home folder or a parent of one, else ''. Targets that `delete_verdict` fails
    closed on (unresolved variables, `*`, `../x`, relative folders, workspace roots) are not denied here. Every segment is looked
    at. `roots` is accepted for call compatibility and unused. Review M4: `-Recurse:$true` counts as recursive, and a delete fed
    by a pipe (`gci C:\\ | ri -r`, `Get-ChildItem C:\\ -Recurse | Remove-Item`) is judged by what the pipe starts from."""
    home = home or Path.home()
    label = "recursive delete of a root, home, drive or parent"
    for stages in _delete_segments(cmd, pipelines=True):
        for idx, toks in enumerate(stages):
            found = _delete_stage(toks)
            if found is None:
                continue
            recursive, targets = found
            if recursive and any(_named_wipe_target(t, home) for t in targets):
                return label
            if targets or idx == 0:
                continue
            # A delete with no target of its own takes what the pipe brings: look at the stages that feed it.
            for before in stages[:idx]:
                if not before or before[0].lower().rsplit("\\", 1)[-1].rsplit("/", 1)[-1] not in _LISTERS:
                    continue
                listed = []
                for a in before[1:]:
                    pm = _PATH_PARAM.fullmatch(a)
                    if pm:
                        listed.append(pm.group(1))
                    elif not a.startswith("-"):
                        listed.append(a)
                deep = any(a.startswith("-") and _flag_on(a.lower()) for a in before[1:])
                if (recursive or deep) and any(_named_wipe_target(t, home) for t in listed):
                    return label
    return ""


_MOVE_NAMES = frozenset({"mv", "move", "move-item", "mi", "ren", "rename", "rename-item", "rni"})


def _removes_or_moves(cmd: str) -> bool:
    """Build 84 review M5: True when some command in `cmd` is a recursive delete or a move or rename (so a folder named next to
    it, or one the shell is moved into, can be taken away whole)."""
    for segment in re.split(r"[;&\n]+", cmd):
        for st in re.split(r"(?<!\|)\|(?!\|)", segment):
            toks = [t.strip("\"'`") for t in st.split()]
            found = _delete_stage(toks)
            if found is not None and found[0]:
                return True
            for tok in toks:
                name = re.split(r"[\\/]", tok)[-1].lower()
                if (name[:-4] if name.endswith(".exe") else name) in _MOVE_NAMES:
                    return True
    return False


def destructive_label(cmd: str, roots=(), home: Path | None = None) -> str:
    """Reason a delete command is plainly destructive (to be denied), else ''."""
    return delete_verdict(cmd, roots, home)[0]


# Allowlisted names that the shell itself provides. Every other allowlisted
# name is an external program found through PATH, which must not resolve into
# an allowed root (a planted grep.exe).
_SHELL_BUILTINS = frozenset({"echo", "pwd", "get-childitem", "get-content", "get-location", "select-string"}) | (
    frozenset({"ls", "dir", "cat", "type"}) if IS_WINDOWS else frozenset({"type"})
)

_SENSITIVE_SUFFIXES = (".pem", ".key", ".pfx", ".p12", ".kdbx")
_SENSITIVE_NAMES = {
    "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", "credentials", ".netrc", ".npmrc", ".pypirc",
    ".git-credentials",
}
# Files that run code automatically when a tool, editor or interpreter starts.
_AUTORUN_NAMES = {"sitecustomize.py", "usercustomize.py"}
_AUTORUN_SUFFIXES = (".pth",)

HTTP_METHODS = ("GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE")

# Launch 2.0 (deep dive B8): content read from outside this computer (Microsoft 365 mail, Teams and files, a downloaded file, a web
# page or search results, a document) marks the run, like a page read in the person's own browser does, but with a lighter rule:
# afterwards a request that could carry data out asks first (see Policy._outside_read_guard). Its labels end with OUTSIDE_SUFFIX,
# so the strict browser rule (_exfil_guard) is not switched on by them.
OUTSIDE_SUFFIX = " (outside content)"
OUTSIDE_RULE = "exfil.outside_read"          # a fetch_url GET or a web search (not locked: "Don't ask again" covers only these)
OUTSIDE_UPLOAD_RULE = "exfil.outside_upload"  # a non-GET fetch, a Microsoft 365 write, an Office file to Microsoft 365 or a shared folder (locked)
OUTSIDE_SHELL_RULE = "exfil.outside_shell"    # a shell command that names an address or a network program (not locked, its own rule)
OUTSIDE_TOOL_RULE = "exfil.outside_tool"      # a tool-server (MCP) tool or a command on another machine (not locked, its own rule)
OUTSIDE_RULES = (OUTSIDE_RULE, OUTSIDE_UPLOAD_RULE, OUTSIDE_SHELL_RULE, OUTSIDE_TOOL_RULE)
_SHELL_NET_RE = re.compile(r"(?i)://|\\\\|(?:^|[\s;&|(`'\"])(?:curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod|start-bitstransfer|"
                           r"bitsadmin|certutil|ssh|scp|sftp|ftp|tftp|nc|ncat|netcat|telnet|rsync|nslookup|dig|ping|"
                           r"send-mailmessage|resolve-dnsname|test-netconnection|net\s+use|new-object\s+net\.webclient|\[net\.webclient|system\.net|git\s+(?:push|clone|fetch|pull|remote))(?:\.exe)?(?=$|[\s;&|)`'\"])")
OUTSIDE_TAIL_MAX = 64  # characters after the host (path, query and fragment) a fetch may carry once the run is marked
OUTSIDE_QUERY_MAX = 200  # a web search goes to one fixed engine whose logs nobody else reads; only a very long query asks
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_OUTSIDE_NOT_HOSTS = frozenset({"py", "md", "txt", "docx", "doc", "xlsx", "xls", "pptx", "ppt", "pdf", "csv", "json", "js", "ts", "html",
                                "htm", "css", "xml", "yaml", "yml", "toml", "ini", "log", "png", "jpg", "jpeg", "gif", "svg", "zip", "exe",
                                "msi", "bat", "ps1", "sh", "cfg", "env", "lock", "tmp", "bak", "rs", "go", "java", "cs", "cpp", "rb", "php"})
_URL_HOST_RE = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://(?:[^\s/@?#]*@)?(\[[0-9a-f:.]+\]|[^\s/:?#]+)")
_BARE_HOST_RE = re.compile(r"(?i)(?<![\w@.\\/-])((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63})(?![\w-]|\.[a-z0-9])")


def _call_key(tool: str, args: dict) -> str:
    try:
        import hashlib
        return tool + "\x00" + hashlib.sha256(json.dumps(args, sort_keys=True, default=str).encode("utf-8", "replace")).hexdigest()
    except Exception:
        return tool + "\x00?" + str(id(args))


def _norm_host(host: str) -> str:
    h = (host or "").strip().strip("[]").lower().rstrip(".")
    return h[4:] if h.startswith("www.") else h


def _address_tail(url: str) -> str:
    """Path, query and fragment: what an address carries after the host."""
    start = url.find("//")
    return url[start + 2 + len(urlsplit(url).netloc):] if start >= 0 else url


def hosts_in_text(text: str) -> set[str]:
    """The hosts a person named in their own words: the host of every address (https://..., any scheme) and every bare domain
    (example.com). File names with a common extension (report.docx, app.py) and the domain of an e-mail address do not count."""
    if not isinstance(text, str) or not text:
        return set()
    text = text[:200_000]
    out = {_norm_host(m.group(1)) for m in _URL_HOST_RE.finditer(text)}
    for m in _BARE_HOST_RE.finditer(text):
        name = m.group(1)
        if name.rsplit(".", 1)[-1].lower() in _OUTSIDE_NOT_HOSTS:
            continue
        out.add(_norm_host(name))
    out.discard("")
    return out


@dataclass(frozen=True)
class Decision:
    verdict: str
    reason: str = ""
    auto_allowed: bool = False  # allow that a prompt would otherwise have been needed for
    locked: bool = False  # a confirm that no profile or toggle may turn into allow
    # Stable id of the rule behind a confirm or deny (for example "shell.not_allowlisted").
    # The GUI maps it to the setting that would change the outcome. Never part of a verdict.
    rule: str = ""

    @property
    def allowed(self) -> bool:
        return self.verdict == ALLOW


def is_sensitive_name(name: str) -> bool:
    n = name.lower()
    return n.startswith(".env") or n in _SENSITIVE_NAMES or n.endswith(_SENSITIVE_SUFFIXES)


def is_sensitive_path(path: Path) -> bool:
    """Secret-looking by name, or anywhere under a .ssh directory."""
    if is_sensitive_name(path.name):
        return True
    return any(part.lower() == ".ssh" for part in path.parts[:-1])


def _guard_rule(why: str, hard: bool) -> str:
    """Rule id for a PathGuard refusal."""
    if hard:
        return "hard_deny"
    if "read-only root" in why:
        return "file.read_only_root"
    if "escapes the allowed roots" in why:
        return "file.outside_roots"
    return "file.bad_path"


def _is_recursive_flag(tok: str) -> bool:
    """-r -R -s clusters (grep -rn), -Recurse and its abbreviations, --recursive."""
    if tok.startswith("--"):
        return "recurs" in tok.lower()
    body = tok[1:]
    if "recurse".startswith(body.lower()):  # -r, -re, -rec ... -Recurse
        return True
    return len(body) <= 3 and any(ch in "rRs" for ch in body)


def _strings(value, depth: int = 0, limit: int = 200):
    """String values (and dict keys) anywhere inside a JSON-like value, bounded."""
    out: list[str] = []
    stack = [(value, 0)]
    while stack and len(out) < limit:
        v, d = stack.pop()
        if isinstance(v, str):
            out.append(v)
        elif d < 8 and isinstance(v, dict):
            for k, x in v.items():
                if isinstance(k, str):
                    out.append(k)
                stack.append((x, d + 1))
        elif d < 8 and isinstance(v, (list, tuple)):
            stack.extend((x, d + 1) for x in v[:200])
    return out


# The prompts the Safe-project rule may lift for a command that only runs the project's own files (projectrule.py).
PROJECT_RULE_WAIVES = frozenset({"shell.not_allowlisted", "shell.unsafe_characters", "shell.unusual_flag"})

def _sandbox_network_blocked() -> bool:
    """True only when a live (or 30-second-old) check shows the sandbox blocks the network for shell commands."""
    try:
        from . import sandbox as _sb
        return bool(_sb.network_status("block", fresh=True).get("blocked"))
    except Exception:
        return False


_OFFICE_MAKE = ("make_spreadsheet", "make_document", "make_slides")


def _spec_images(spec: object) -> list[str]:
    """The picture paths named in a make_document or make_slides spec (a JSON string is read too)."""
    if isinstance(spec, str):
        try:
            spec = json.loads(spec)
        except ValueError:
            return []
    out: list[str] = []
    if isinstance(spec, dict):
        for key in ("blocks", "slides"):
            for item in spec.get(key) or []:
                if isinstance(item, dict) and isinstance(item.get("image"), str):
                    out.append(item["image"])
    return out[:50]


def _file_alias(tool: str, args: dict) -> tuple[str, dict]:
    """Build 72 (Microsoft Graph): the two Graph tools that touch a local file are judged by the file guards like the file tool they
    behave as: a download is a write_file of its dest_path, an upload is a read_file of its source_path."""
    if tool == "graph_file_download":
        return "write_file", {"path": args.get("dest_path")}
    if tool == "graph_file_upload":
        return "read_file", {"path": args.get("source_path")}
    if tool in _OFFICE_MAKE and not args.get("place"):  # 1.22.0: an Office file made inside the project is the write_file of that path
        return "write_file", {"path": args.get("path"), "content": ""}
    return tool, args


_OFFICE_EXTS = (".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt")


def _is_office_path(path: object, target: "Path | None" = None) -> bool:
    """True when the argument, or the file it resolves to, is a Word, Excel or PowerPoint file (by its ending, trailing dots and spaces
    ignored: Windows drops them); a PDF is not one."""
    if isinstance(path, str) and path.strip().rstrip(". ").lower().endswith(_OFFICE_EXTS):
        return True
    if target is not None:
        try:
            return target.suffix.lower() in _OFFICE_EXTS or Path(os.path.realpath(target)).suffix.lower() in _OFFICE_EXTS
        except (OSError, ValueError):
            return True  # cannot tell: treat as an Office file (the stricter way)
    return False


_KNOWN_TOOLS = frozenset({"make_spreadsheet", "make_document", "make_slides", "read_file", "write_file", "edit_file", "shell", "fetch_url", "web_search", "view_page", "view_document", "browse", "plan", "remember", "forget", "ask_for_help", "decide", "look", "save_lesson", "ask_advisor", "recall", "remember_picture", "skill_view", "skill_propose"})


class Policy:
    def __init__(
        self,
        workspace: str | os.PathLike,
        *,
        settings: Settings | None = None,
        roots: list[tuple[str | os.PathLike, str]] | None = None,
        hard_deny: HardDeny | None = None,
        shell_allowlist: frozenset[str] = DEFAULT_SHELL_ALLOWLIST,
        max_write_bytes: int = 1_000_000,
        resolver=socket.getaddrinfo,
        which=shutil.which,
    ):
        self.root = Path(workspace).resolve()  # relative paths and the shell start here
        self.settings = settings or Settings()  # frozen; there is no reload
        if roots is None:
            roots = [(r.path, r.mode) for r in self.settings.roots] or [(self.root, RW)]
        self.rootset = RootSet(roots)
        if self.rootset.has_wildcard and self.settings.profile != "trusted-machine":
            raise ValueError("the '*' root needs the trusted-machine profile")
        self.hard = hard_deny if hard_deny is not None else HardDeny.build(config_home())
        self.guard = PathGuard(self.rootset, self.root, self.hard)
        self.guard.open_all = self.settings.braveheart
        self.shell_allowlist = self._trusted_allowlist(shell_allowlist, which)
        self._pins: dict[tuple[str, int], list[str]] = {}
        # MCP tools registered for this session: namespaced name -> (server, definition hash).
        self._mcp: dict[str, tuple[str, str]] = {}
        self._mcp_allowed = lambda: {}
        self._mcp_up = lambda server: False
        # Network machines switched on for this session (1.21): name -> Host, frozen for the run.
        self._remote: dict = {}
        # Extension tools loaded for this run (1.9): namespaced tool name -> extension name.
        self._ext: dict[str, str] = {}
        # The memory store for this run (1.29), or None: then remember and forget get the unknown-tool deny.
        self._memory = None
        # Microsoft Graph tools offered in this session (build 72): tool name -> "read" | "write". Empty unless the person signed in.
        self._graph: dict[str, str] = {}
        self._graph_describe = None   # (tool, args) -> "target: ..." text for a write's card and audit line (display only), or None
        self.max_write_bytes = max_write_bytes
        self._resolver = resolver
        # Whether the OS sandbox really keeps a shell command off the network on this computer right now (the
        # Safe-project rule needs it; tests replace it).
        self.network_blocked = _sandbox_network_blocked
        # own_file(path): whether this task made that file (the session wires Toolbox.is_task_file). The Safe-project
        # rule lets such a file be deleted without asking (build 36); without it, deletes ask as before.
        self.own_file = None
        # office_own(path) -> whether write_file made that file in this run and it still holds those bytes (the executor wires
        # Toolbox.made_by_write_file). Without it nothing counts as own and every Office file that is not trusted asks (build 72).
        self.office_own = None
        # 1.22.0: office_place(name) -> the saved Place or None, and office_shared_ok, the set of shared libraries already approved this
        # session (the executor wires both from Toolbox.office).
        self.office_place = None
        self.office_shared_ok = None
        # edit_result(args) -> the whole file as an edit_file call would leave it, or None when the edit cannot be made (the executor wires
        # Toolbox.edit_preview; build 81 review H1). edit_file is judged on that text, so a content check sees what the file will hold,
        # not just the snippet. Without it (a Policy used with no executor) the edit is judged on its new text alone.
        self.edit_result = None
        # The browse tool (build 36): `browse_asked` is set by the executor once the person said yes (one yes per
        # session); `browse_worker` is "allow" or "deny" when a worker run decides it from its own settings, else None.
        self.browse_asked = False
        self.browse_worker: str | None = None
        # browse_probe(args) -> what the Full-level action is aimed at on the open page (BrowserTools.probe); the session
        # wires it. Without it, nothing is known about the page and only the arguments are judged.
        self.browse_probe = None
        # Build 54: a callable returning "user" (Just me) or "machine" (Everyone on this PC), set by the session. With "user", shell
        # commands that install machine-wide (msiexec, .msi, winget without --scope user) are refused before they run.
        self.install_scope = None
        self._edit_local = threading.local()  # set only while an edit_file call is judged as the write_file it is (see check)
        self.ext_read_hosts: set = set()  # build 51: sites read through the browser extension in this task (BrowserTools fills it)
        # Launch 2.0 (B8): hosts the person named in their own request (note_user_text). Once the run has read outside content, a
        # fetch_url GET to any other host asks first.
        self.user_hosts: set[str] = set()
        # Set on a team job's building run after its planning read the web: the sites a long address may still go to.
        self.long_get_hosts: frozenset[str] | None = None
        # B8: label -> the calls that added it. A check of the very call that added a label ignores that label, so a call judged twice
        # (lookfirst's plan, then the executor) is not held back by its own mark. Labels added elsewhere (the browser, a carried run) count.
        self._outside_src: dict[str, set[str]] = {}

    def _trusted_allowlist(self, names, which) -> frozenset[str]:
        """Drop allowlisted external commands that cannot be found, or that PATH
        resolves to a file inside an allowed root (a planted program)."""
        keep: set[str] = set()
        root_paths = [self.root, *(r for r, _m in self.rootset.roots)]
        for name in names:
            if name in _SHELL_BUILTINS:
                keep.add(name)
                continue
            try:
                found = which(name)
                if not found:
                    continue
                real = _norm(Path(found).resolve())
            except (OSError, ValueError, RuntimeError):
                continue
            if any(real == _norm(r) or real.is_relative_to(_norm(r)) for r in root_paths):
                continue
            keep.add(name)
        return frozenset(keep)

    def pinned_addresses(self, host: str, port: int) -> list[str]:
        """The addresses the last fetch check resolved for host:port. The tool
        connects to these and never resolves the name again (DNS rebinding)."""
        key = (host.lower().rstrip("."), int(port))
        if key not in self._pins and self.settings.braveheart:
            # Braveheart skips the fetch check, so nothing resolved this host yet: resolve it once here and pin it.
            try:
                infos = self._resolver(key[0], key[1], proto=socket.IPPROTO_TCP)
                self._pins[key] = [str(i[4][0]).split("%")[0] for i in infos]
            except (OSError, ValueError):
                return []
        return list(self._pins.get(key, ()))

    def rootset_paths(self) -> list[Path]:
        """The workspace and every allowed root: places a planted program could sit."""
        return [self.root, *(r for r, _m in self.rootset.roots)]

    def register_mcp(self, tools: dict[str, tuple[str, str]], allowed, is_up) -> None:
        """Tell the policy which tool names belong to MCP servers (1.25). `tools` maps the
        namespaced name to (server, definition hash); `allowed()` returns the user's always-allow
        map (name -> definition hash); `is_up(server)` says whether the server is still running.
        A name that is not registered keeps getting the unknown-tool deny."""
        self._mcp = dict(tools)
        self._mcp_allowed = allowed
        self._mcp_up = is_up

    def register_extensions(self, tools: dict[str, str]) -> None:
        """Tell the policy which tool names belong to enabled extensions (1.9). A name that is not
        registered keeps getting the unknown-tool deny."""
        self._ext = dict(tools)

    def register_graph(self, tools: dict[str, str], describe=None) -> None:
        """Tell the policy which Microsoft Graph tools are on for this run (build 72). A name that is not registered keeps getting the
        unknown-tool deny, so with no sign-in there is no way to call one."""
        self._graph = dict(tools)
        self._graph_describe = describe

    def register_memory(self, store) -> None:
        """Tell the policy which memory store `remember` and `forget` write to (ARCHITECTURE 1.29)."""
        self._memory = store

    def register_remote(self, hosts: dict) -> None:
        """Tell the policy which network machines are on for this run (ARCHITECTURE 1.21). With none
        registered the remote tool names get the unknown-tool deny."""
        self._remote = dict(hosts)

    def edit_content(self, args: dict) -> str:
        """The text an edit_file call is judged on: the whole file as the edit would leave it, or, when that is not known (no
        edit_result wired, or the edit is refused anyway), the new text alone."""
        fn = self.edit_result
        if callable(fn):
            try:
                whole = fn(args)
            except Exception:
                whole = None
            if isinstance(whole, str):
                return whole
        new_text = args.get("new_text")
        return new_text if isinstance(new_text, str) else ""

    def note_user_text(self, text: str) -> None:
        """Launch 2.0 (B8): remember the hosts the person named in their request (the agent calls this with what the person asked).
        Only the person's own words go here, never tool output or model text."""
        try:
            self.user_hosts |= hosts_in_text(text)
        except Exception:
            pass

    # ---- entry point -------------------------------------------------
    def check(self, tool: str, args: object) -> Decision:
        d = self._check(tool, args)
        if d.verdict == DENY or not isinstance(args, dict):
            return d
        if self.long_get_hosts is not None and tool == "fetch_url" and not self.settings.braveheart:
            try:
                declined = self._long_get_refusal(args)
            except Exception:
                declined = Decision(DENY, "the address could not be checked", rule="exfil.job_long_get")  # fail closed
            if declined is not None:
                return declined
        try:  # launch 2.0 (B8): added on top of the decision, never in place of it, so every refusal, lock and address pin stays
            outside = self._outside_read_guard(tool, args)
        except Exception:
            outside = Decision(CONFIRM, "the request could not be checked after the assistant read outside content",
                               locked=True, rule=OUTSIDE_UPLOAD_RULE)  # fail closed
        if outside is not None and not (d.verdict == CONFIRM and d.rule in ("exfil.after_read", *OUTSIDE_RULES)):
            if d.verdict == CONFIRM:  # the call already asks: one card, which keeps the stricter lock and both reasons
                d = Decision(CONFIRM, f"{d.reason}. {outside.reason}"[:2400], locked=bool(d.locked or outside.locked),
                             rule=d.rule if d.locked else f"{outside.rule}+{d.rule}")  # a combined rule: a remembered answer to
                # either rule alone never answers it (only a 'Don't ask again' on this same pair does)
            else:
                d = outside
        try:
            self._mark_outside_read(tool, args)
        except Exception:
            pass
        return d

    def _long_get_refusal(self, args: dict) -> Decision | None:
        """A building run of a team job whose planning read the web: an address long enough to carry data, to a site the person did
        not name, is declined. No question is added; this computer and named sites are left as they are."""
        url = str(args.get("url", "")).strip()
        host = _norm_host(urlsplit(url).hostname or "")
        if str(args.get("method", "GET") or "GET").upper() not in ("GET", "HEAD") or not host:
            return None
        try:
            here = ipaddress.ip_address(host).is_loopback
        except ValueError:
            here = host == "localhost" or host.endswith(".localhost")
        if here or any(host == n or host.endswith("." + n) for n in self.long_get_hosts):
            return None
        labels_in_front = len(host) - len(".".join(host.split(".")[-2:]))  # data can leave in the name too
        if len(_address_tail(url)) + labels_in_front <= OUTSIDE_TAIL_MAX:
            return None
        return Decision(DENY, "this job's planning read web pages, so a long address to a site the person did not name is not "
                              "fetched. Use a shorter address, or go on without it", rule="exfil.job_long_get")

    def _mark_outside_read(self, tool: str, args: dict) -> None:
        """Launch 2.0 (B8): a call that brings outside content into the run marks it (ALLOW and CONFIRM alike: over-marking only adds
        questions). The call itself was judged before the mark, so a first fetch is never held back by its own read."""
        label = ""
        if tool in self._ext or tool in self._mcp:
            return  # not marked: a tool-server tool marking the run would make every later tool-server call ask (they are guarded, not marked)
        if tool in self._graph:
            if self._graph.get(tool) == "read" and tool != "graph_whoami":
                label = "Microsoft 365 mail, Teams or files"
        elif tool == "fetch_url":
            host = _norm_host(urlsplit(str(args.get("url", "")).strip()).hostname or "")
            label = f"web page {host[:100]}" if host else "a web page"
        elif tool == "web_search":
            label = "web search results"
        elif tool == "view_document":
            label = "a document"
        elif tool == "browse" and args.get("action") in ("open", "link", "search", "back", "click", "download"):
            info = self._probe_info(args)
            if info.get("ext") and not info.get("ambiguous"):
                return  # the person's own browser: BrowserTools marks the host itself, for the strict rule (a broken probe still marks)
            label = "a web page in the browser"
        if label:
            self.ext_read_hosts.add(label + OUTSIDE_SUFFIX)
            src = self._outside_src.setdefault(label + OUTSIDE_SUFFIX, set())
            if len(src) < 1000:
                src.add(_call_key(tool, args))

    def _check(self, tool: str, args: object) -> Decision:
        if not isinstance(args, dict):
            return Decision(DENY, "arguments must be an object", rule="args.invalid")
        if tool == "edit_file" and tool not in self._ext and tool not in self._mcp:
            # Build 81: the built-in edit_file is judged as the write_file it is: every guard, profile, auto-allow list and Braveheart
            # rule below sees a write to the same path (the text being added stands for the content, so the bot and size checks read
            # it). Nothing is decided for edit_file by itself, so it can never be allowed where write_file is not.
            new_text = args.get("new_text")
            if not isinstance(args.get("path"), str) or not isinstance(args.get("old_text"), str) or not isinstance(new_text, str):
                return Decision(DENY, "path, old_text and new_text must be text", rule="file.bad_args")
            # Review (info): under Braveheart the 1 MB check judges the text the edit inserts, not the whole file it leaves, so a small
            # edit to a big file is not refused. Held on the instance (never in the arguments, which the model controls).
            self._edit_local.new_bytes = len(new_text.encode("utf-8", "replace"))
            try:
                d = self.check("write_file", {"path": args["path"], "content": self.edit_content(args)})
            finally:
                self._edit_local.new_bytes = None
            if d.rule == "file.overwrite":
                d = replace(d, reason=d.reason.replace("overwrite existing file", "change part of existing file", 1))
            elif d.rule == "projmem.owned":
                d = replace(d, reason=d.reason.replace("with write_file", "with edit_file", 1))
            return d
        owned = self._projmem_guard(tool, args)
        if owned is not None:  # the harness's own project-state files: not even Braveheart unlocks them
            return owned
        if tool == "browse":  # build 51 (review H1): a call names ONE element, whatever the safety level
            from .browser import target_problem
            why = target_problem(args)
            if why:
                return Decision(DENY, why, rule="browse.bad_args")
        outward = self._graph_outward_guard(tool, args)  # release 1.22.0: mail, calendar and Teams actions that reach other people (before the exfil guard: its card would be answered by Braveheart)
        if outward is not None:
            return outward
        leak = self._exfil_guard(tool, args)  # build 51 (review H4): after reading a page in the person's own browser, no quiet way out
        if leak is not None:
            return leak
        bot = self._bot_guard(tool, args)  # build 60: before the Braveheart branch, so Braveheart cannot open this
        if bot is not None:
            return bot
        if self.settings.braveheart and tool not in _remote_gate.REMOTE_TOOLS:
            # Braveheart (build 84): no rules, except what is still blocked (see the module docstring): an unknown tool name
            # (there is nothing to run), the "Just me" install scope, the bot guard and the project-state files (above), and
            # the three protect lines (settings and spend limits, program files, wipe and very large write), each of which the
            # person can turn off in Settings. A line that is off lets the call through and the allow says which line it was.
            prot = self.settings.bh_protect
            skipped: list[str] = []

            def line(key: str, blocked: Decision | None) -> Decision | None:
                if blocked is None or key in prot:
                    return blocked
                if key not in skipped:
                    skipped.append(key)
                return None

            spend = line("protect_settings", self._spend_cap_guard(tool, args))
            if spend is not None:
                return spend
            if tool == "shell" and self.install_scope is not None and isinstance(args.get("command"), str):
                # Build 54: "Just me" holds even in Braveheart. The 2026-11-07 Java MSI ran with Braveheart on and raised a UAC prompt.
                from .installscope import check_command
                refusal = check_command(args["command"], self.install_scope)
                if refusal:
                    return Decision(DENY, refusal, rule="shell.machine_install")
            if tool in self._ext:  # an extension's tool may not be pointed at the harness's own files
                protected = line("protect_settings", self._ext_protected(args))
                if protected is not None:
                    return protected
            if tool == "browse":  # a password or a payment still asks, even under Braveheart (build 36)
                sensitive = self._browse_sensitive_decision(args)
                if sensitive is not None:
                    return sensitive
            refused = self._braveheart_path_refusal(tool, args)
            if refused is not None:  # build 72 (NEXT_BUILD 118): the audit line says what the path guard will do with this spelling
                return refused
            if tool == "view_document":  # build 72: opening an Office file with Office or LibreOffice asks even under Braveheart
                office = self._office_lock(args)
                if office is not None:
                    return office
            if tool in self._mcp or tool in self._ext or tool in self._graph or tool in _KNOWN_TOOLS:
                program = line("protect_program", self._program_files_guard(tool, args))
                if program is not None:
                    return program
                wipe = line("protect_destructive", self._destructive_guard(tool, args))
                if wipe is not None:
                    return wipe
                target = self._graph_target(tool, args)
                why = ("braveheart: allowed because " + " and ".join(f"'{_PROTECT_LINE_LABELS[k]}' is off" for k in skipped)
                       if skipped else "braveheart: no rules apply")
                return Decision(ALLOW, why + (f"; {target}" if target else ""), auto_allowed=True, rule="braveheart")
            return Decision(DENY, f"unknown tool '{tool}'", rule="tool.unknown")
        if tool in self._ext:
            try:
                return self._finalize(tool, self._ext_check(tool, args))
            except Exception:  # fail closed
                return Decision(DENY, "policy error", rule="policy.error")
        if tool in self._mcp:
            try:
                return self._finalize(tool, self._mcp_check(tool, args))
            except Exception:  # fail closed
                return Decision(DENY, "policy error", rule="policy.error")
        if tool in self._graph:
            try:
                return self._graph_check(tool, args)
            except Exception:  # fail closed
                return Decision(DENY, "policy error", rule="policy.error")
        if tool in _remote_gate.REMOTE_TOOLS and self._remote:
            try:
                return self._remote_check(tool, args)
            except Exception:  # fail closed
                return Decision(DENY, "policy error", rule="policy.error")
        handler = {
            "read_file": self._read_file,
            "write_file": self._write_file,
            "shell": self._shell,
            "fetch_url": self._fetch_url,
            "web_search": self._web_search,
            "view_page": self._view_page,
            "view_document": self._view_document,
            "look": self._look,
            "browse": self._browse,
            "plan": self._plan,
            "ask_for_help": self._ask_for_help,
            "save_lesson": self._save_lesson,
            "ask_advisor": self._ask_advisor,
            "recall": self._recall,
            "skill_view": self._skill_view,
            "skill_propose": self._skill_propose,
            "remember_picture": self._remember_picture,
            "remember": lambda a: self._memory_check("remember", a),
            "forget": lambda a: self._memory_check("forget", a),
            "decide": self._decide,
            "make_spreadsheet": lambda a: self._office_make(tool, a),
            "make_document": lambda a: self._office_make(tool, a),
            "make_slides": lambda a: self._office_make(tool, a),
        }.get(tool)
        if handler is None:
            return Decision(DENY, f"unknown tool '{tool}'", rule="tool.unknown")
        try:
            return self._finalize(tool, handler(args))
        except Exception as exc:  # fail closed
            return Decision(DENY, f"policy error: {type(exc).__name__}", rule="policy.error")

    def _projmem_guard(self, tool: str, args: dict) -> Decision | None:
        """Deny `write_file` to the files the harness owns under `.trigami/` (PLAN.md, DECISIONS.md, MAP.md,
        purposes.json, JOB.json), however the path is spelled (`..`, links, case): the check is on the resolved
        target. `.trigami/memory.md` is not one of them (ARCHITECTURE 1.29 governs it)."""
        tool, args = _file_alias(tool, args)
        if tool != "write_file":
            return None
        try:
            target, _why, _root, _hard = self.guard.resolve(args.get("path"), write=True)
            if target is None:
                return None  # the normal checks deny it
            from .projmem import FOLDER, OWNED_FILES
            if target.name.lower() in OWNED_FILES and target.parent.name.lower() == FOLDER:
                return Decision(DENY, f"'{target.name}' is kept by the harness and cannot be written with write_file. "
                                      "Use the decide tool for decisions; the plan and map update themselves.",
                                rule="projmem.owned")
        except Exception:
            return Decision(DENY, "the path could not be checked", rule="projmem.owned")
        return None

    def _decide(self, args: dict) -> Decision:
        from .memory import looks_secret
        decision, reason = args.get("decision"), args.get("reason", "")
        if not isinstance(decision, str) or not decision.strip() or not isinstance(reason, str):
            return Decision(DENY, "decision and reason must be text", rule="projmem.bad_args")
        if looks_secret(decision) or looks_secret(reason):
            return Decision(DENY, "this looks like a password, key or token, and project notes never store those",
                            rule="memory.secret")
        return Decision(ALLOW)

    def _program_files_guard(self, tool: str, args: dict) -> Decision | None:
        """Braveheart protect_program: a write into Trigami's own code or Python environment (the hard-deny write trees), a shell
        command that names them, or an MCP/extension argument that does."""
        why = ""
        tool, args = _file_alias(tool, args)
        try:
            if tool == "write_file":
                target, _why, _root, _hard = self.guard.resolve(args.get("path"), write=True)
                if target is not None and self.hard.in_write_tree(target):
                    why = "that path is inside Trigami's own program files or Python environment"
            elif tool == "shell" and isinstance(args.get("command"), str):
                # Review M3: an encoded powershell command is read, and judged as the text it carries; one that cannot be read is refused.
                texts, bad = self.hard.decoded_texts(args["command"])
                if bad:
                    why = "the command carries an encoded command that cannot be read"
                for text in (args["command"], *texts):
                    if why:
                        break
                    if self.hard.mentions_write_tree(text):
                        why = "the command names Trigami's own program files or Python environment"
                    # Review M5: removing or moving a folder that holds the program folder takes the program with it.
                    # (A wipe of a drive, root or home is the protect_destructive line's to judge, not this one's.)
                    elif _removes_or_moves(text) and not wipe_delete_label(text) and self.hard.mentions_write_ancestor(text):
                        why = "the command removes or moves a folder that holds Trigami's own program files or Python environment"
            elif tool in self._mcp or tool in self._ext:
                if any(self.hard.mentions_write_tree(t) for t in _strings(args, limit=5000)):  # review L1: the strings, not their JSON
                    why = "an argument names Trigami's own program files or Python environment"
        except Exception:
            why = "the path could not be checked"
        if not why:
            return None
        return Decision(DENY, f"braveheart does not unlock Trigami's program files: {why}. Turn off "
                              f"\"{_PROTECT_LINE_LABELS['protect_program']}\" in Settings, Safety, Braveheart if this is on purpose.",
                        rule="braveheart.program_files")

    def _destructive_guard(self, tool: str, args: dict) -> Decision | None:
        """Braveheart protect_destructive: a shell command that wipes a drive (mkfs, `format X:`, `dd of=/dev/...`, a fork bomb, a
        recursive delete of a drive, root, home or a parent of one) and a write over `max_write_bytes`. Power control, piping into
        an interpreter and `del /s` of a relative folder stay allowed."""
        tool, args = _file_alias(tool, args)
        if tool == "write_file":
            content = args.get("content")
            new_bytes = getattr(self._edit_local, "new_bytes", None)
            size = new_bytes if new_bytes is not None else (
                len(content.encode("utf-8", "replace")) if isinstance(content, str) else 0)
            if size > self.max_write_bytes:
                return Decision(DENY, f"braveheart does not unlock a very large write: over {self.max_write_bytes} bytes. Turn off "
                                      f"\"{_PROTECT_LINE_LABELS['protect_destructive']}\" in Settings, Safety, Braveheart if this is on purpose.",
                                rule="braveheart.too_large")
            return None
        cmd = args.get("command") if tool == "shell" else None
        if not isinstance(cmd, str):
            return None
        # Review M3: an encoded powershell command is read and judged as the text it carries; one that cannot be read is refused.
        texts, bad = self.hard.decoded_texts(cmd)
        label = "an encoded command that cannot be read" if bad else ""
        for text in (cmd, *texts):
            if label:
                break
            label = next((lab for pattern, lab in (*_WIPE_SHELL, *_BH_WIPE_SHELL) if pattern.search(text)), "")
            if not label:
                label = wipe_delete_label(text, [self.root, *(r for r, _m in self.rootset.roots)])
        if not label:
            return None
        return Decision(DENY, f"braveheart does not unlock a command that wipes a drive ({label}). Turn off "
                              f"\"{_PROTECT_LINE_LABELS['protect_destructive']}\" in Settings, Safety, Braveheart if this is on purpose.",
                        rule="braveheart.destructive")

    def _spend_cap_guard(self, tool: str, args: dict) -> Decision | None:
        """Under Braveheart (protect_settings): refuse a write to, or a shell command that names, the files that hold the
        fallback daily cap and its count. Best effort for the shell (text match); the count also has an
        in-memory floor that a deleted or rewritten file cannot lower for the running program."""
        why = ""
        tool, args = _file_alias(tool, args)
        try:
            if tool == "write_file":
                target, _why, _root, _hard = self.guard.resolve(args.get("path"), write=True)
                if target is not None and self.hard.is_spend_path(target):
                    why = "that file holds a spending limit or record (the hand-off limit, the usage records or the monthly Claude API total)"
            elif tool == "shell" and isinstance(args.get("command"), str):
                if self.hard.mentions_spend_file(args["command"]):
                    why = "the command names the file that holds a spending limit or record (the hand-off limit, the usage records or the monthly Claude API total)"
            elif tool in self._mcp or tool in self._ext:  # a file-system tool on an MCP server or extension could write it directly
                if any(self.hard.mentions_spend_file(t) for t in _strings(args, limit=5000)):  # review L1: strings, not their JSON
                    why = "an argument names the file that holds a spending limit or record (the hand-off limit, the usage records or the monthly Claude API total)"
        except Exception:
            why = "the file could not be checked"
        if why:
            return Decision(DENY, f"braveheart does not unlock the spend limit: {why}. Change it in Settings, Models, "
                                  "Fallback model.", rule="braveheart.spend_cap")
        return self._config_file_guard(tool, args)

    def _config_file_guard(self, tool: str, args: dict) -> Decision | None:
        """Under Braveheart (protect_settings): the global config (it holds the monthly Claude API cap), the GUI's file (it holds the
        page's token), the GUI's log, the restriction lines file and, since build 84, every file inside the config home stay out of
        reach of a tool, as the spend files do."""
        what = ""
        tool, args = _file_alias(tool, args)
        try:
            if tool == "write_file":
                target, _why, _root, _hard = self.guard.resolve(args.get("path"), write=True)
                # Build 84: every file in the config home (audit log, integrity file, Wisdom, license, logs...), not only the named
                # config files. A project's own scratch folder resolves outside the home, so it is never caught here.
                if target is not None and (self.hard.is_config_path(target) or self.hard.in_home(target)):
                    what = "that file"
            elif tool in ("read_file", "view_document"):  # build 72: view_document reads a file too, so it meets the same rule
                # Reading is refused only for the two files that hold the page's sign-in token.
                target, _why, _root, _hard = self.guard.resolve(args.get("path"), write=False)
                if target is not None and self.hard.is_config_path(target) and target.name.lower().startswith("gui"):
                    what = "that file holds the page's sign-in token"
                elif target is not None and self.hard.is_key_path(target):
                    what = "that file holds the Wisdom approval key"
            elif tool == "shell" and isinstance(args.get("command"), str):
                if self.hard.mentions_config_file(args["command"]):
                    what = "the command names a file of that kind"
                else:
                    why = self.hard.config_home_write(args["command"], cwd=self.root)  # review recheck 1a
                    if why:
                        what = why
            elif tool in self._mcp or tool in self._ext:
                # Review M6 and L1: every string argument is looked at on its own (as an extension's are), so any file of the home
                # (audit.jsonl, integrity.json, wisdom.sqlite3, license.json), the key folder and the secret store words are
                # covered, not only the named config files; JSON escaping can no longer hide a non-ASCII profile path.
                for t in _strings(args, limit=5000):
                    if self.hard.mentions_config_file(t) or (len(t) < 4096 and self.hard.mentions(t)):
                        what = "an argument names a file of that kind"
                        break
        except Exception:
            what = "the file could not be checked"
        if not what:
            return None
        return Decision(DENY, "braveheart does not unlock Trigami's own settings files (config.toml, gui.json, worker.json, "
                              f"logs/gui.log in the config home): {what}. They hold the spending cap and the page's "
                              "sign-in token. Change settings in the app.", rule="braveheart.config_file")

    def _finalize(self, tool: str, d: Decision) -> Decision:
        """Step 3: profile and per-tool auto-allow turn confirm into allow."""
        if d.verdict != CONFIRM or d.locked:
            return d
        s = self.settings
        if s.profile == "trusted-machine" or tool in s.auto_allow:
            return replace(d, verdict=ALLOW, auto_allowed=True)
        return d

    def _remote_check(self, tool: str, args: dict) -> Decision:
        """Network machines (1.21). Not passed through `_finalize`: the trusted-machine profile and the
        per-tool auto-allow list never waive a remote confirm. Only the machine's own "allow" setting
        and Braveheart (inside remote/gate.py) turn a non-locked confirm into an allow here; a locked confirm stays a
        confirm, which the broker answers under Braveheart by the "other machines" restriction line. Nothing in this
        module waives a locked confirm or a deny."""
        name = args.get("host")
        host = self._remote.get(name) if isinstance(name, str) else None
        if host is None:
            return Decision(DENY, "unknown machine; use one of the names in the tool description", rule="remote.unknown_host")
        if len(json.dumps(args)) > 1_300_000:
            return Decision(DENY, "arguments are too large", rule="remote.too_large")
        # Network machines keep their own per-machine setting, even under braveheart.
        g = _remote_gate.check(host, tool, args, braveheart=self.settings.braveheart)
        return Decision(g.verdict, g.reason, auto_allowed=g.auto_allowed, locked=g.locked, rule=g.rule)

    def _braveheart_path_refusal(self, tool: str, args: dict) -> Decision | None:
        """Braveheart has no rules, but the path guard still refuses a device path (\\\\?\\, \\\\.\\), a UNC path without a UNC root, this
        machine's own shares and a name that cannot be resolved: read_file, write_file and view_document (and the two Graph tools that
        act as one) return an error for them. Say so here, with a rule name, so the audit line agrees with what happened. Tightening only:
        it is the same `guard.resolve` call the tool makes."""
        name, a = _file_alias(tool, args)
        if name not in ("read_file", "write_file", "view_document") or not isinstance(a, dict):
            return None
        target, why, _root, hard = self.guard.resolve(a.get("path"), write=(name == "write_file"))
        if target is None:
            return Decision(DENY, why, rule=_guard_rule(why, hard))
        return None

    def _graph_outward_guard(self, tool: str, args: dict) -> Decision | None:
        """Release 1.22.0: a Microsoft 365 action that reaches other people (send, reply, forward, invite, change or cancel an event with
        attendees, Teams post, share link) is a LOCKED confirm that shows the person the full text, recipients and attachments. It is decided
        here, before the Braveheart branch, so no profile, auto-allow list, remembered answer or Braveheart can answer it for the person:
        this adds a rule for these new tools and changes none of Braveheart's own. Braveheart answers question cards by itself, so while it
        is on the tools refuse instead of asking. A worker run (nobody to ask) is refused. The tools send exactly the arguments shown."""
        if self._graph.get(tool) not in ("outward", "draft"):
            return None
        from .graph.outward import attachment_paths, reason
        what = reason(tool, args)
        if not what:
            return None
        if self.browse_worker is not None:
            return Decision(DENY, "a worker task may not send or post in Microsoft 365; this always needs a person", rule="m365.worker")
        if self.settings.braveheart:
            return Decision(DENY, "Sending, replying, forwarding, inviting, posting and sharing in Microsoft 365 always need your OK, and Braveheart "
                                  "answers question cards for you, so Trigami does not do them while Braveheart is on. Turn Braveheart off to do this.",
                            rule="m365.braveheart")
        resolved, extra = {}, ""
        for pth in (attachment_paths(args.get("attachments")) if tool in ("mail_send", "mail_draft") else []):
            d = self._read_file({"path": pth})      # the read_file rules: a secret or hidden file asks, a refused path is refused
            if d.verdict == DENY:
                return d
            if d.verdict == CONFIRM:
                extra += f" The file {pth}: {d.reason}."
            r = self._resolved(pth)
            if r is not None:
                resolved[pth] = str(r)
                if r != self.root and self.root not in r.parents:      # an attachment comes from the workspace folder itself, nothing wider
                    return Decision(DENY, f"the attachment {pth} is outside the workspace folder; copy it into the workspace first", rule="m365.attachment")
        shown = self._graph_target(tool, args)
        if tool == "mail_send" and (args.get("reply_to") or args.get("forward")) and (not shown or "LOOKUP_FAILED" in shown):
            return Decision(DENY, "Trigami could not read the original message just now, so it cannot show you who this would go to. Try again in a moment.",
                            rule="m365.lookup")
        if "TOO_MANY_RECIPIENTS" in shown:
            return Decision(DENY, "That reply goes to too many people to show on the confirmation card. Trigami will not send what you cannot see in full: "
                                  "reply in Outlook, or send a new email to the people you pick.", rule="m365.too_many")
        text = reason(tool, args, shown, resolved) + extra
        if self._exfil_guard(tool, args) is not None:
            text += " The assistant also read a page in your own browser in this run, so this could pass on what it read."
        return Decision(CONFIRM, text[:6000] + " This always needs your OK.", locked=True, rule="m365.outward")

    def _graph_target(self, tool: str, args: dict) -> str:
        """Where a Microsoft 365 write would land, read at check time through the session's Graph tools (display only; "" for a read, when
        nothing is registered, or on any problem)."""
        fn = self._graph_describe
        if fn is None or self._graph.get(tool) not in ("write", "outward", "draft"):
            return ""
        try:
            return str(fn(tool, args) or "")[:(2000 if self._graph.get(tool) == "outward" else 420)]
        except Exception:  # noqa: BLE001
            return ""

    def _office_make(self, tool: str, args: dict) -> Decision:
        """make_spreadsheet, make_document, make_slides (1.22.0). Into the project: judged as the write_file of that path (roots, hard-deny
        paths, hidden and autorun names, overwrite asks). Into a saved place: never a file replaced (the writer picks "Name (2)"); the first
        write into a shared (SharePoint or team) library in a session is a locked confirm saying everyone with access will see it; a
        Microsoft 365 place is a confirm like any Graph write."""
        for k in args:
            if k not in ("spec", "path", "place"):
                return Decision(DENY, f"unexpected argument '{k}'", rule="office.bad_args")
        if not isinstance(args.get("path"), str) or not args["path"].strip():
            return Decision(DENY, "path must be text", rule="office.bad_args")
        try:
            if len(json.dumps(args.get("spec"), default=str)) > 4_000_000:
                return Decision(DENY, "the spec is too large", rule="office.too_large")
        except (TypeError, ValueError):
            return Decision(DENY, "the spec must be JSON", rule="office.bad_args")
        for img in _spec_images(args.get("spec")):   # a picture inside the file is read like read_file: a secret or protected file is refused or asked about
            rd = self._read_file({"path": img})
            if rd.verdict == DENY:
                return rd
            if rd.verdict == CONFIRM:
                return Decision(CONFIRM, f"puts the picture {img[:200]} into the file; the picture {rd.reason}", rule=rd.rule)
        place = args.get("place")
        if not place:
            return self._write_file({"path": args["path"], "content": ""})
        found = self.office_place(place) if callable(self.office_place) and isinstance(place, str) else None
        if found is None:
            return Decision(DENY, f"unknown place '{place}'", rule="office.unknown_place")
        if found.backend == "local":
            why = self.hard.check(Path(found.root), write=True)
            if why:
                return Decision(DENY, why, rule="file.hard_deny")
        if found.backend != "local":
            # Locked: the per-tool auto-allow list never waives it (that would be a silent upload); only the trusted-machine profile does,
            # like every Graph write (security review 1.22.0).
            if self.settings.profile == "trusted-machine":
                return Decision(ALLOW, f"saves a file to Microsoft 365: {found.name}", auto_allowed=True, rule="graph.write")
            return Decision(CONFIRM, f"saves a file to Microsoft 365: {found.name}", locked=True, rule="graph.write")
        approved = self.office_shared_ok
        if found.shared and not (isinstance(approved, set) and found.name.lower() in approved):
            return Decision(CONFIRM, f"saves a file into the shared library '{found.name}': everyone with access to it will see the file",
                            locked=True, rule="office.shared")
        return Decision(ALLOW, f"saves a new file in {found.name}", rule="office.place")

    def _graph_check(self, tool: str, args: dict) -> Decision:
        """Microsoft Graph tools (build 72). Reads are allowed (like a fetch_url read). Every write is a confirm that the per-tool
        auto-allow list never waives (it would make a silent write under the normal profile); only the trusted-machine profile (and
        Braveheart, above) waive it, as they do for a fetch_url POST and an MCP tool. The write-folder limit is NOT decided here: it is
        checked inside the tool, so no profile can lift it."""
        if len(json.dumps(args, default=str)) > 3_000_000:
            return Decision(DENY, "arguments are too large", rule="graph.too_large")
        local = None
        if tool == "graph_file_download":   # saving a file in the workspace: the write_file rules (hidden paths, autorun names, secrets)
            local = self._write_file({"path": args.get("dest_path"), "content": ""})
        elif tool == "graph_file_upload":   # reading a workspace file: the read_file rules
            local = self._read_file({"path": args.get("source_path")})
        if local is not None and local.verdict == DENY:
            return local
        if self._graph[tool] in ("read", "draft"):   # a draft or an event for the person only: nothing reaches anybody (outward calls were decided above)
            if local is not None and local.verdict == CONFIRM:
                return self._finalize(tool, local)
            return Decision(ALLOW, "reads from Microsoft 365" if self._graph[tool] == "read" else "saves a draft or a personal entry in Microsoft 365",
                            rule="graph.read" if self._graph[tool] == "read" else "graph.draft")
        why = "writes to Microsoft 365 (OneDrive, SharePoint or Excel)"
        target = self._graph_target(tool, args)
        if target:
            why += f"; {target}"
        if local is not None and local.verdict == CONFIRM:
            why += f"; the file {local.reason}"
        d = Decision(CONFIRM, why, rule="graph.write")
        if self.settings.profile == "trusted-machine":
            return replace(d, verdict=ALLOW, auto_allowed=True)
        return d

    def _mcp_check(self, tool: str, args: dict) -> Decision:
        server, def_hash = self._mcp[tool]
        if not self._mcp_up(server):
            return Decision(DENY, f"the MCP server '{server}' is not connected", rule="mcp.down")
        if len(json.dumps(args)) > 100_000:
            return Decision(DENY, "arguments are too large", rule="mcp.too_large")
        # A server's tools can read and write files by themselves, so a string argument that names a
        # protected harness path (the config folder, the registry, the code) is a locked confirm:
        # no always-allow, toggle or profile waives it (this branch is not reached under Braveheart: see check()).
        for text in _strings(args):
            ref = self.hard.mentions(text) if len(text) < 4096 else None
            if ref:
                return Decision(CONFIRM, "an argument names a protected harness path; always needs your approval",
                                locked=True, rule="locked.mcp_path")
        s = self.settings
        table = dict(s.mcp)
        mode = table.get(tool) or table.get(server) or s.mcp_default
        short = tool.split("__", 1)[-1]
        if self._mcp_allowed().get(tool) == def_hash:
            return Decision(ALLOW, f"'{short}' on '{server}' is marked always allow", auto_allowed=True,
                            rule="mcp.always_allow")
        if mode == "allow":
            return Decision(ALLOW, f"MCP server '{server}' is set to allow", auto_allowed=True, rule="mcp.allow")
        return Decision(CONFIRM, f"MCP server '{server}' wants to run its tool '{short}'", rule="mcp.ask")

    # ---- extensions (1.9) -----------------------------------------------------------------------
    # One self-contained block: the other places that touch extensions are `register_extensions`, the two
    # `self._ext` branches in `check` and `_spend_cap_guard`.
    def _ext_protected(self, args: dict) -> Decision | None:
        """Deny when any string argument names the harness's own files or the spend-cap files. Used where
        nothing else would ask (Braveheart) and for calls an extension makes itself."""
        for text in _strings(args):
            if len(text) >= 4096:
                continue
            if self.hard.mentions(text) or self.hard.mentions_spend_file(text):
                return Decision(DENY, "an extension may not touch Trigami's own settings, policy, secrets or spend limit, "
                                      "even with Braveheart on", rule="ext.protected")
        return None

    def _ext_check(self, tool: str, args: dict) -> Decision:
        if len(json.dumps(args)) > 100_000:
            return Decision(DENY, "arguments are too large", rule="ext.too_large")
        protected = self._ext_protected(args)
        if protected is not None:
            return protected
        ext = self._ext[tool]
        short = tool.split("__", 1)[-1]
        return Decision(CONFIRM, f"the extension '{ext}' wants to run its tool '{short}'", rule="ext.ask")

    def extension_origin_guard(self, tool: str, args: object, origin: str) -> Decision | None:
        """A call an extension makes through `api.call_tool` (origin 'ext:NAME'). Only the four built-in
        tools are allowed, and a path or text that names a protected harness file or the spend-cap files is
        denied outright. This runs before `check` and Braveheart does not skip it (no restriction line governs it, since it is not
        a call the model makes), so an extension can never
        read the secrets file or the spend ledger, or rewrite a policy file, through the API."""
        who = origin.split(":", 1)[-1]
        if tool not in ("read_file", "write_file", "shell", "fetch_url"):
            return Decision(DENY, f"the extension '{who}' may call only the built-in tools", rule="ext.call_tool")
        if not isinstance(args, dict):
            return Decision(DENY, "arguments must be an object", rule="args.invalid")
        try:
            if tool in ("read_file", "write_file"):
                target, _why = resolve_path(self.guard.base, args.get("path"), allow_unc=self.guard.roots.has_unc)
                if target is not None and (self.hard.check(target, write=tool == "write_file")
                                           or self.hard.is_spend_path(target)):
                    return Decision(DENY, f"the extension '{who}' may not use that path: it is part of Trigami's own "
                                          "data", rule="ext.protected")
            hit = self._ext_protected(args)
            if hit is not None:
                return hit
        except Exception:
            return Decision(DENY, "the path could not be checked", rule="ext.protected")
        return None

    def mcp_verdict(self, server: str) -> str:
        """Schema hook for M4: an MCP call is confirm unless the server is set to allow."""
        s = self.settings
        if s.mcp_mode(server) == "allow" or s.profile == "trusted-machine":
            return ALLOW
        return CONFIRM

    # ---- memory (1.29) ------------------------------------------------------------------------
    def _memory_check(self, tool: str, args: dict) -> Decision:
        """remember and forget are always a confirm (a trusted-machine profile or Braveheart waives it like any
        other confirm). The card names the file. Bad or secret-looking text is refused BEFORE a card exists, so it
        never reaches a phone approval either. Nothing here reads what the notes say."""
        from .memory import MemoryProblem, SCOPES, check_entry, normalize_scope
        store = self._memory
        if store is None:
            return Decision(DENY, f"unknown tool '{tool}'", rule="tool.unknown")
        scope = normalize_scope(args.get("scope", "project"))
        if scope not in SCOPES:
            return Decision(DENY, "scope must be 'project' or 'global'", rule="memory.bad_args")
        text = args.get("text")
        if not isinstance(text, str):
            return Decision(DENY, "text must be a string", rule="memory.bad_args")
        try:
            check_entry(text) if tool == "remember" else None
        except MemoryProblem as exc:
            return Decision(DENY, str(exc), rule="memory.secret" if exc.secret else "memory.bad_args")
        if scope == "project":
            target, why, _root, _hard = self.guard.resolve(str(store.path(scope)), write=True)
            if target is None:
                return Decision(DENY, f"this project's memory cannot be written: {why}", rule="memory.no_write")
        verb = "Save this note to" if tool == "remember" else "Remove this note from"
        return Decision(CONFIRM, f"{verb} {store.describe(scope)}", rule=f"memory.{tool}")

    def _plan(self, args: dict) -> Decision:
        """The internal plan tool only edits the model's own checklist. It reads
        nothing and runs nothing, so it is allowed; the executor still audits it."""
        return Decision(ALLOW, "internal planning tool")

    def _save_lesson(self, args: dict) -> Decision:
        """Build 61: save_lesson writes one checked, length-capped line into Wisdom (the lessons bank under the config home,
        which the model's file tools cannot reach). Every guard is in wisdom.WisdomRun.save; a lesson is advice only and
        changes no rule, so there is no card. The executor still writes an audit row."""
        return Decision(ALLOW, "saves one short lesson to Wisdom (advice only; it changes no rule)")

    def _recall(self, args: dict) -> Decision:
        """Build 64: recall searches the user's own past chats in the Memory database under the config home (read only, no
        network, nothing written). The tool is not offered in Private mode or with a cloud model, and its output is data."""
        return Decision(ALLOW, "searches the user's past chats on this computer (read only)")

    def _skill_view(self, args: dict) -> Decision:
        """Build 65: skill_view opens a saved skill under the protected config home. Read only, nothing runs, nothing leaves this
        computer; the tool re-verifies the skill on every call and the text it shows is advice. It changes no rule."""
        return Decision(ALLOW, "reads a saved skill (advice only, read only)")

    def _skill_propose(self, args: dict) -> Decision:
        """Build 65: skill_propose saves a skill DRAFT that waits for the user's approval (pending, never offered or opened until then).
        It runs nothing and changes no rule; every guard is in the tool."""
        return Decision(ALLOW, "saves a skill draft that waits for approval; runs nothing")

    def _remember_picture(self, args: dict) -> Decision:
        """Build 64: remember_picture keeps one frame of a TRUSTED camera (a folder only the user can add, at this computer) as a
        reference picture in the Memory database under the config home. The tool checks the folder, the file and the caps itself;
        it is offered only with a trusted camera, a local model and not in Private mode. Nothing leaves this computer."""
        return Decision(ALLOW, "keeps one frame of a trusted camera as a reference picture (the tool checks the folder and the limits)")

    def _ask_advisor(self, args: dict) -> Decision:
        """Build 61: ask_advisor sends a short, scrubbed question to the fallback model. The tool itself refuses in private
        mode and under Braveheart without the user's own "auto" choice, counts against the fallback budget and shows the
        fallback's own hand-off card in "ask" mode (advisor.py)."""
        return Decision(ALLOW, "asks the fallback model (it has its own hand-off rules)")

    def _ask_for_help(self, args: dict) -> Decision:
        """Asking the fallback model sends nothing by itself: the fallback wrapper shows its own hand-off card
        (in "ask" mode), counts the call against the daily limit and writes the audit line."""
        return Decision(ALLOW, "asks the fallback model (it has its own hand-off rules)")

    # ---- files -------------------------------------------------------
    def _read_file(self, args: dict) -> Decision:
        target, why, _root, hard = self.guard.resolve(args.get("path"))
        if target is None:
            return Decision(DENY, why, rule=_guard_rule(why, hard))
        if is_sensitive_path(target):
            return Decision(CONFIRM, f"'{target.name}' looks like a secret file", rule="file.sensitive")
        return Decision(ALLOW)

    def _bot_guard(self, tool: str, args: dict) -> Decision | None:
        """Shell commands and written files that use browser impersonation or stealth to pass a bot check are refused
        unless `bot_bypass` is on; CAPTCHA-solving services are refused always."""
        if tool == "shell":
            text = args.get("command")
        elif tool == "write_file":
            content = args.get("content")
            path = str(args.get("path") or "")
            if not isinstance(content, str):
                return None
            if _MANIFESTS.search(path):
                text = content  # a dependency manifest: the whole file lists packages
            else:
                text = "\n".join(m.group(0) for m in _IMPORT_LINE.finditer(content))
        else:
            return None
        if not isinstance(text, str):
            return None
        if _CAPTCHA_SOLVER.search(text):
            return Decision(DENY, "blocked: Trigami never solves CAPTCHAs or uses a service that does", rule="bot.captcha")
        if not self.settings.bot_bypass and _BOT_BYPASS.search(text):
            return Decision(DENY, "blocked: this gets around a website's bot check. Stop and tell the person (offer their own "
                                  "browser, a comparison site, or a question to them). Settings > Safety has the switch "
                                  "\"Allow getting past bot checks\", off by default", rule="bot.bypass")
        return None

    def _write_file(self, args: dict) -> Decision:
        target, why, root, hard = self.guard.resolve(args.get("path"), write=True)
        if target is None:
            return Decision(DENY, why, rule=_guard_rule(why, hard))
        content = args.get("content")
        if not isinstance(content, str):
            return Decision(DENY, "content must be a string", rule="file.bad_args")
        if len(content.encode("utf-8", "replace")) > self.max_write_bytes:
            return Decision(DENY, f"write exceeds {self.max_write_bytes} bytes", rule="file.too_large")
        if is_sensitive_path(target):
            return Decision(CONFIRM, f"'{target.name}' looks like a secret file", rule="file.sensitive")
        if target.is_dir():
            return Decision(DENY, "path is a directory", rule="file.is_directory")
        base = root if root is not None else Path(target.anchor)
        try:
            rel_parts = _norm(target).relative_to(_norm(base)).parts
        except ValueError:
            rel_parts = ()
        # Build 38a: .trigami/scratch/ (build 80: now .scratch/) is where the run prompt tells the model to keep scratch work
        # (and where the tidy moves leftovers); nothing there runs by itself, so a plain file under it is not a hidden or
        # tool-config path. The old folder keeps the same rule.
        scratch = ((len(rel_parts) >= 3 and rel_parts[0].lower() == ".trigami" and rel_parts[1].lower() == "scratch"
                    and not any(part.startswith(".") for part in rel_parts[2:]))
                   or (len(rel_parts) >= 2 and rel_parts[0].lower() == ".scratch"
                       and not any(part.startswith(".") for part in rel_parts[1:])))
        if not scratch and any(part.startswith(".") for part in rel_parts):
            return Decision(CONFIRM, f"'{'/'.join(rel_parts)}' is a hidden or tool-config path (hooks, editor tasks)",
                            rule="file.hidden_path")
        lname = target.name.lower()
        if lname in _AUTORUN_NAMES or lname.endswith(_AUTORUN_SUFFIXES):
            return Decision(CONFIRM, f"'{target.name}' runs automatically when Python starts", rule="file.autorun")
        if target.exists():
            # An append keeps the rule name: the executor waives it for a file this task made, like an overwrite.
            what = "add to the end of" if args.get("append") is True else "overwrite"
            return Decision(CONFIRM, f"{what} existing file '{target.name}'", rule="file.overwrite")
        return Decision(ALLOW)

    # ---- shell -------------------------------------------------------
    def _shell(self, args: dict) -> Decision:
        """The shell decision. A tool folder the command needs (piece 5) is saved only when the whole command
        was judged: not denied and not locked. Nothing is saved for a command that is refused."""
        self.guard.pending_tools = []
        decision = self._shell_judge(args)
        pending, self.guard.pending_tools = self.guard.pending_tools, []
        if pending and decision.verdict != DENY and not decision.locked and self.guard.tool_commit is not None:
            try:
                self.guard.tool_commit(pending)
            except Exception:
                pass
        return decision

    def _shell_judge(self, args: dict) -> Decision:
        cmd = args.get("command")
        if not isinstance(cmd, str) or not cmd.strip():
            return Decision(DENY, "command must be a non-empty string", rule="shell.bad_command")
        for pattern, label in _DENY_SHELL:
            if pattern.search(cmd):
                return Decision(DENY, f"blocked: {label}", rule="shell.blocked")
        if self.install_scope is not None:
            from .installscope import check_command
            refusal = check_command(cmd, self.install_scope)
            if refusal:
                return Decision(DENY, refusal, rule="shell.machine_install")
        label, delete_confirm = delete_verdict(cmd, [self.root, *(r for r, _m in self.rootset.roots)])
        if label:
            return Decision(DENY, f"blocked: {label}", rule="shell.blocked")
        if delete_confirm:
            return Decision(CONFIRM, f"{delete_confirm}; always needs your approval", locked=True,
                            rule="shell.recursive_delete")
        base = self._shell_allowlist_check(cmd)
        # Locks: no profile or toggle turns these into allow (Braveheart never gets here: check() allows before the handlers run).
        if any(p.search(cmd) for p in _SECRET_STORE_PATTERNS):
            return Decision(CONFIRM, "reads the computer's saved passwords and keys; always needs your approval",
                            locked=True, rule="locked.secret_store")
        ref = self.hard.mentions(cmd)
        if ref:
            return Decision(CONFIRM, "command names a protected harness path; always needs your approval",
                            locked=True, rule="locked.harness_path")
        if self.hard.ssh_guard:
            from .remote.rules import local_ssh_label
            if local_ssh_label(cmd):
                return Decision(
                    CONFIRM, "command runs an ssh-family program, which could reach your network machines with your saved "
                    "logins and go around their own settings; always needs your approval", locked=True, rule="locked.local_ssh")
        # Every path-like token goes through the same guard as the file tools. A
        # command that is not a plain allowlisted read may write, so it must
        # respect read-only roots too.
        why = self.guard.scan_shell(cmd, write=base.verdict != ALLOW)
        if why:
            return Decision(
                CONFIRM, f"command touches a path the shell cannot be trusted with ({why}); always needs your approval",
                locked=True, rule="locked.shell_path")
        if self.rootset.has_wildcard and base.verdict != ALLOW:
            hatch = shell_escape_hatch(cmd)
            if hatch == "cd" and not self.settings.ask_on_folder_change:
                # Folder-change lock is an option (off by default). A cd command can still
                # carry an encoded command, so look again for that alone.
                hatch = "encoded" if _encoded(cmd) else ""
            if hatch == "cd":
                return Decision(
                    CONFIRM, "command may write and changes directory, which could reach the harness's own code "
                    "by a relative name; always needs your approval", locked=True, rule="locked.shell_cwd")
            if hatch:
                return Decision(
                    CONFIRM, "command may write and runs an encoded command that cannot be checked; "
                    "always needs your approval", locked=True, rule="locked.shell_encoded")
        mode = self.settings.shell
        if mode == "ask" and base.verdict == ALLOW:
            return Decision(CONFIRM, "shell is set to ask for every command", rule="shell.ask_mode")
        if mode == "allow-all" and base.verdict == CONFIRM and not base.locked:
            return replace(base, verdict=ALLOW, auto_allowed=True)
        if (base.verdict == CONFIRM and not base.locked and base.rule in PROJECT_RULE_WAIVES and mode != "ask"
                and self.settings.sandbox == "on" and self.settings.sandbox_network == "block"
                and is_project_command(cmd, self.root, lambda part: self._shell_allowlist_check(part).verdict == ALLOW,
                                       own_file=self.own_file)
                and self.network_blocked()):
            # The Safe-project rule (projectrule.py): the project's own files and tests, every path inside the project.
            # Only the "not on the allowlist" kinds of prompt; every lock and deny above has already been applied.
            return Decision(ALLOW, "runs the project's own files or tests, inside the project folder (OS sandbox on, network blocked)",
                            auto_allowed=True, rule="shell.project_rule")
        return base

    def _shell_allowlist_check(self, cmd: str) -> Decision:
        safe = _SAFE_COMMAND_WIN if IS_WINDOWS else _SAFE_COMMAND_POSIX
        if len(cmd) > 1000 or not safe.fullmatch(cmd):
            return Decision(CONFIRM, "command uses characters outside the safe set", rule="shell.unsafe_characters")
        tokens = cmd.split()
        name = tokens[0].lower()
        if name.endswith(".exe"):
            name = name[:-4]
        if name not in self.shell_allowlist or "/" in tokens[0] or "\\" in tokens[0]:
            return Decision(CONFIRM, f"'{tokens[0]}' is not on the allowlist", rule="shell.not_allowlisted")
        searches = name in _CONTENT_SEARCH
        for tok in tokens[1:]:
            if tok.startswith("-"):
                if not _SAFE_FLAG.fullmatch(tok):
                    return Decision(CONFIRM, f"unusual flag '{tok}'", rule="shell.unusual_flag")
                if _is_recursive_flag(tok):
                    return Decision(CONFIRM, f"recursive flag '{tok}'", rule="shell.recursive_flag")
                continue
            if IS_WINDOWS and _WIN_SLASH_FLAG.fullmatch(tok):
                if tok[1].lower() == "s":
                    return Decision(CONFIRM, f"recursive flag '{tok}'", rule="shell.recursive_flag")
                continue
            target, why, _root, hard = self.guard.resolve(tok)  # reading: ro or rw roots both fine
            if target is None:
                return Decision(CONFIRM, f"argument '{tok}': {why}", locked=hard,
                                rule=_guard_rule(why, hard))
            if is_sensitive_path(target):
                return Decision(CONFIRM, f"'{target.name}' looks like a secret file", rule="file.sensitive")
            if searches and target.is_dir():
                return Decision(CONFIRM, f"'{tok}' is a directory; searching it reads many files",
                                rule="shell.directory_search")
        return Decision(ALLOW)

    # ---- web search ----------------------------------------------------
    def _web_search(self, args: dict) -> Decision:
        """A read-only GET to one fixed host: allowed in every profile, no confirm. The 10-per-run cap is in the
        tool. Only the web "ask" setting and a local-network answer for the host can turn it into a prompt, as for
        fetch_url. Resolves and pins the host so the tool connects to exactly what was checked."""
        from .tools import SEARCH_HOST, SEARCH_HOST_2
        for k in args:
            if k not in ("query", "count"):
                return Decision(DENY, f"unexpected argument '{k}'", rule="web.bad_args")
        query = args.get("query")
        if not isinstance(query, str) or not query.strip():
            return Decision(DENY, "query must be a non-empty string", rule="web.bad_args")
        count = args.get("count", 5)
        if not isinstance(count, int) or isinstance(count, bool):
            return Decision(DENY, "count must be an integer", rule="web.bad_args")
        s = self.settings
        if s.web == "ask":
            return Decision(CONFIRM, "web access is set to ask", rule="web.ask")
        try:
            infos = self._resolver(SEARCH_HOST, 443, proto=socket.IPPROTO_TCP)
        except (OSError, ValueError):
            self._pins.pop((SEARCH_HOST, 443), None)
            return Decision(ALLOW, rule="web.search")  # the tool reports that the host could not be reached
        self._pins[(SEARCH_HOST, 443)] = [str(i[4][0]).split("%")[0] for i in infos]
        for info in infos:
            addr = ipaddress.ip_address(info[4][0].split("%")[0])
            if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
                addr = addr.ipv4_mapped
            if not addr.is_global and s.local_network != "allow":
                return Decision(CONFIRM, f"'{SEARCH_HOST}' resolves to a local or private address", rule="web.private_host")
        # The second engine (2.2.2) never leads to a question: without a public address it is not pinned, and the tool cannot reach it.
        self._pins.pop((SEARCH_HOST_2, 443), None)
        try:
            second = [str(i[4][0]).split("%")[0] for i in self._resolver(SEARCH_HOST_2, 443, proto=socket.IPPROTO_TCP)]
            if second and all(ipaddress.ip_address(a).is_global for a in second):
                self._pins[(SEARCH_HOST_2, 443)] = second
        except (OSError, ValueError):
            pass
        return Decision(ALLOW, rule="web.search")

    # ---- pages (build 36) ----------------------------------------------
    def _view_page(self, args: dict) -> Decision:
        """Renders a page of this project (a file in it, or localhost) and looks at it: read-only and local, so allowed
        like read_file. Anything else is refused (other sites are read with fetch_url)."""
        from .browser import file_url_path, view_target
        for k in args:
            if k not in ("url", "width", "full_page"):
                return Decision(DENY, f"unexpected argument '{k}'", rule="page.bad_args")
        width = args.get("width", 1280)
        if isinstance(width, bool) or not isinstance(width, int):
            return Decision(DENY, "width must be an integer", rule="page.bad_args")
        if not isinstance(args.get("full_page", False), bool):
            return Decision(DENY, "full_page must be true or false", rule="page.bad_args")

        def resolve(path: str):
            target, why, _root, _hard = self.guard.resolve(path)
            return target, why
        url, why = view_target(args.get("url"), self.root, resolve)
        if why:
            return Decision(DENY, why, rule="page.refused")
        if url.startswith("file:") and is_sensitive_path(Path(file_url_path(url))):
            return Decision(CONFIRM, "the file looks like a secret file", rule="file.sensitive")
        return Decision(ALLOW, rule="page.view")

    def _view_document(self, args: dict) -> Decision:
        """view_document (build 72) reads a document and shows its pages: judged exactly like read_file for the path (roots, hard-deny
        paths, device and UNC refusals, a secret-looking file asks), with its own three arguments checked first."""
        for k in args:
            if k not in ("path", "pages", "max_pages"):
                return Decision(DENY, f"unexpected argument '{k}'", rule="doc.bad_args")
        pages, count = args.get("pages"), args.get("max_pages")
        if pages is not None and (not isinstance(pages, str) or len(pages) > 200):
            return Decision(DENY, "pages must be text like 1-3,5", rule="doc.bad_args")
        if count is not None and (isinstance(count, bool) or not isinstance(count, int)):
            return Decision(DENY, "max_pages must be an integer", rule="doc.bad_args")
        read = self._read_file({"path": args.get("path")})
        if read.verdict == DENY:
            return read
        lock = self._office_lock(args)
        if lock is None:
            return read  # a PDF (or nothing to open) keeps read_file's verdict
        if read.verdict == CONFIRM and read.reason:
            return Decision(CONFIRM, f"{read.reason}; {lock.reason}"[:2400], locked=True, rule=lock.rule)
        return lock

    def _office_lock(self, args: dict) -> Decision | None:
        """The locked confirm for drawing an Office file's pages with Office or LibreOffice, or None (no card). A card only when the file is
        an Office file that the scanner passes and that is none of: this run's own (write_file made it, bytes unchanged), inside a folder
        the person listed under "Open with Office without asking", or opened under Braveheart. A file the scanner fails is never opened
        (the tool answers with text only), so there is nothing to ask. The same four rules are enforced again by the tool itself at copy time
        (docview.py), which is the real control: this only decides when the card appears."""
        target = self._resolved(args.get("path"))
        if not _is_office_path(args.get("path"), target):
            return None
        home = getattr(self.hard, "home", None) or config_home()
        if self.settings.braveheart and officetrust.get_mode(home) != "ask":
            return None  # Braveheart "open all" / "open only files that pass": no card (the tool applies the scanner as the mode says)
        if target is None:
            return None  # nothing resolves to open: the tool answers with an error
        try:
            if not target.is_file() or target.stat().st_size > officeconv.MAX_SOURCE_BYTES:
                return None
            own = False
            if callable(self.office_own):
                try:
                    own = bool(self.office_own(target))
                except Exception:  # noqa: BLE001
                    own = False
            if officeconv.inspect_source(target.suffix.lower(), target, own=own):
                return None  # fails the scanner: never opened, so no card
            if own:
                return None
            if officetrust.is_trusted(home, target, self.hard):
                return None
        except Exception:  # noqa: BLE001
            pass  # cannot tell: ask
        # An Office file from elsewhere is opened by a program (Word, Excel, PowerPoint or LibreOffice) to draw its pages. A document can
        # make that program contact the internet or another computer, and Trigami's scan of the file is a second line, not the control. So
        # it is a LOCKED confirm: the person says yes every time (no auto-allow list, "stop asking", remembered answer or hook answers it).
        # Under Braveheart the card still appears, and the broker answers it by the "Ask before opening an outside Office file" line.
        why = ("opening this Word, Excel or PowerPoint file with Office or LibreOffice runs that program on it to draw its pages, and a "
               "document can make it contact the internet or another computer; this file was not made by the assistant in this task and is "
               "not in a folder you trust for this, so it needs your approval (a PDF does not)")
        return Decision(CONFIRM, why, locked=True, rule="doc.office_foreign")

    def _look(self, args: dict) -> Decision:
        """look(image, question) (build 46): reads a picture the user attached or a page tool made, through the vision
        model. Read-only and local: allowed like read_file, but only for a picture directly inside .trigami/attachments or
        .trigami/pages (the same strict shape check the file route uses)."""
        for k in args:
            if k not in ("image", "question"):
                return Decision(DENY, f"unexpected argument '{k}'", rule="look.bad_args")
        img, q = args.get("image"), args.get("question", "")
        if not isinstance(img, str) or not isinstance(q, str) or len(q) > 2000:
            return Decision(DENY, "image and question must be text", rule="look.bad_args")
        from .attachments import FOLDERS
        rel = img.replace("\\", "/")
        parts = rel.split("/")
        if (rel.startswith("/") or ":" in rel or len(rel) > 300 or any(p in ("", ".", "..") for p in parts)
                or "/".join(parts[:-1]) not in FOLDERS):
            return Decision(DENY, "look reads only a picture in .trigami/attachments or .trigami/pages", rule="look.refused")
        return Decision(ALLOW, rule="look.picture")

    def browse_level(self) -> str:
        """What the browse tool may do right now: off, look or full. Off becomes look once the person said yes in this
        session; a worker run uses its own switch (look at least)."""
        lv = self.settings.browse_level
        if lv == "full":  # Full browsing is a Pro feature: without it the level is Look (never a looser rule)
            from . import licensing
            if not licensing.allows("browse_full"):
                lv = "look"
        if self.browse_worker == "allow":
            return lv if lv != "off" else "look"
        if lv == "off" and self.browse_asked:
            return "look"
        return lv

    def _browse_sensitive(self, args: dict) -> str:
        """Why a Full-level action must ask the person every time, or '' when it need not: typing into a password field,
        and anything that may spend money (a payment field, a page with payment fields, a button that says pay, buy,
        purchase, place order, checkout, subscribe, donate or confirm payment)."""
        from .browser import MONEY_RE
        probe = self.browse_probe
        info = (probe(args) if probe is not None else {}) or {}
        site = info.get("site") or "this page"
        action = args.get("action")
        if action == "fill":
            if info.get("password"):
                return f"type into a password field on {site}"
            if info.get("payment"):
                return f"type into a payment field on {site}"
            return ""
        for text in (info.get("text", ""), info.get("form_submit", "")):
            if text and MONEY_RE.search(str(text)):
                return f"press '{str(text)[:60]}' on {site}, which may spend money"
        if info.get("form_payment"):
            return f"send a form with payment fields on {site}, which may spend money"
        if info.get("page_payment") and (info.get("button") or action == "submit"):
            return f"press a button on a page with payment fields on {site}, which may spend money"
        return ""

    def _browse_sensitive_decision(self, args: dict) -> Decision | None:
        """The locked card (or, for a worker run, the refusal) for a browse action that types a password, may spend money or,
        in the person's own browser (the Trigami extension), may post, send, change something or send what was read somewhere
        else; None for everything else. Braveheart reaches this too: the card is shown and the broker answers it by the browser restriction line."""
        from .browser import FULL_ACTIONS
        action = args.get("action")
        info = self._probe_info(args)
        ext = bool(info.get("ext"))
        if action not in FULL_ACTIONS and not (ext and action in ("open", "link", "search")):
            return None
        ext_what, ext_deny = self._browse_ext_sensitive(args, info) if ext else ("", "")
        if ext_deny:
            return Decision(DENY, ext_deny, rule="browse.ext_password")
        what = self._browse_sensitive(args) if action in FULL_ACTIONS else ""
        rule = "browse.sensitive"
        if not what and ext_what:
            what, rule = ext_what, "browse.ext_sensitive"
        if not what and ext:
            leak = self._browse_exfil(args, info)
            if leak:
                return self._exfil_decision(leak)
        if not what:
            return None
        if self.browse_worker is not None:
            return Decision(DENY, f"a worker task may not {what}; this always needs a person", rule="browse.worker_sensitive")
        return Decision(CONFIRM, f"The assistant wants to {what}. This always needs your OK.", locked=True, rule=rule)

    def _probe_info(self, args: dict) -> dict:
        probe = self.browse_probe
        try:
            return (probe(args) if probe is not None else {}) or {}
        except Exception:
            return {"ext": True, "ambiguous": True}  # fail closed: a probe that breaks is treated as the strictest case

    def _browse_ext_sensitive(self, args: dict, info: dict | None = None) -> tuple[str, str]:
        """Build 51 (review H3, M1, M2). In the person's OWN browser (the Trigami extension) a password is never typed, and a
        click asks unless it is plainly harmless: EVERY button asks except a short list (next, more, show, expand, close, sort,
        filter and the like), every button or submit that sends a form asks except a plain search form (the owner's decision), a
        form with a password field asks, a link or address with delete/remove/unsubscribe/sign out words in its text or its
        address asks (and the card shows the address), and filling in a checkbox, radio button or list asks like a click.
        Returns (what to ask about, '') or ('', why this is refused)."""
        from .browser import EXT_LINK_RE, safe_button
        info = info if info is not None else self._probe_info(args)
        if not info.get("ext"):
            return "", ""
        site = info.get("site") or "this page"
        action = args.get("action")
        href = str(info.get("href") or "")
        text = str(info.get("text") or "")
        if info.get("ambiguous"):
            return f"do something the assistant did not name clearly on {site}", ""
        if action == "fill":
            if info.get("password"):
                return "", ("typing into a password field is never done in your own browser; the person signs in themselves "
                            "in the Trigami browser tab")
            if info.get("field_type") in ("checkbox", "radio", "select", "select-one", "select-multiple"):
                return f"change a {info.get('field_type')} '{text[:60]}' on {site}", ""
            return "", ""
        if action in ("open", "link", "click") and info.get("button") is not True and (action != "click" or href):
            blob = f"{text} {href}"
            if EXT_LINK_RE.search(blob):
                return f"{'open' if action == 'open' else 'follow'} '{text[:60]}' ({href[:200]}) on {site}, which may delete or change something", ""
            return "", ""
        # build 78 (item 187): the sign-in step the vault just filled (same document, same https origin, a post form to that site, no money
        # or delete words, the login's level allows it here) is sent without this card. vault.after_decision and the tool's _after_login
        # still apply, and a password form the vault did not fill, or any other change, still asks. The probe decides; only an exact True counts.
        if info.get("vault_signin") is True and action in ("click", "submit"):
            return "", ""
        if info.get("form_password"):
            return f"send a sign-in or password form on {site}", ""
        sends = action == "submit" or (action == "click" and info.get("button") and info.get("in_form"))
        if sends:
            if info.get("simple_search"):
                return "", ""  # a plain search form goes through
            return f"send a form on {site} (button '{text[:60]}')", ""
        if action == "click" and info.get("button"):
            if safe_button(text):
                return "", ""
            return f"press '{text[:60] or 'a button with no text'}' on {site}, which may post, send or change something", ""
        return "", ""

    def _browse_exfil(self, args: dict, info: dict) -> str:
        """Build 51 (review H4). After the run has read ANY page through the extension, the sites it read are SOURCES, never safe
        places to send things (the attacker's own site becomes a "read" site the moment it is opened). So: an open or link to a
        host other than the page being looked at asks, whatever was read before, with the full address; an address that carries
        another address in its query string asks (an open redirector); a search asks (the words go to the search engine); and a
        fill or a form send asks whenever the page being looked at is not the only site read in this task, or the form posts
        to another site (its action, or the clicked button's formaction). Returns what to ask about, or ''."""
        if not info.get("ext_read"):
            return ""
        from urllib.parse import unquote
        action = args.get("action")
        read = {str(h) for h in (info.get("read_hosts") or [])}
        site = str(info.get("site") or "")
        host = str(info.get("target_host") or "")
        href = str(info.get("href") or "")
        if action in ("open", "link") or (action == "click" and href and info.get("button") is not True):
            if host and host != site:
                return f"open {href or host} (a different site from the page being read, {site or 'none'}; read so far: {', '.join(sorted(read))[:200]})"
            if href and re.search(r"(?i)(https?:|%3a%2f%2f|://)", unquote(urlsplit(href).query)):
                return f"open {href} (its address carries another address, which a site may use to pass what it knows on)"
            return ""
        if action == "search":
            return f"search the web for '{str(args.get('query', ''))[:300]}' (the words go to {host or 'the search engine'})"
        if action in ("fill", "submit") or (action == "click" and info.get("in_form")):
            others = sorted(read - {site})
            if info.get("form_xhost"):
                return "fill in or send a form that posts to another site"
            if others:
                return f"fill in or send a form on {site}, after this task also read {', '.join(others)[:200]}"
        return ""

    def _resolved(self, path: object):
        """The file a path resolves to under the guard, or None (never raises)."""
        try:
            return self.guard.resolve(path)[0]
        except Exception:  # noqa: BLE001
            return None

    def _exfil_decision(self, what: str) -> Decision:
        reason = (f"The assistant read a page in your own browser and now wants to {what}. This could send what it read to someone else. "
                  "This always needs your OK.")[:2400]
        if self.browse_worker is not None:
            return Decision(DENY, "a worker task may not " + what[:300] + " after reading a page in the person's own browser", rule="exfil.worker")
        return Decision(CONFIRM, reason, locked=True, rule="exfil.after_read")

    def _exfil_guard(self, tool: str, args: dict) -> Decision | None:
        """Build 51 (review H4). Once a run has read a page through the extension, every other way out asks, with the full
        address, words or command on the card: fetch_url, web_search, a shell command that is not on the read-only list (any
        command with a chain or redirect counts), a tool-server (MCP) tool, and a command on another machine. Not covered:
        the fallback hand-offs (their own locked cards), and extension tools."""
        hosts = self.ext_read_hosts
        if not any(not str(h).endswith(OUTSIDE_SUFFIX) for h in hosts):  # B8 labels (outside content) have their own, lighter rule
            return None
        what = ""
        if tool == "fetch_url":
            what = "fetch " + f"{args.get('method', 'GET')} {args.get('url', '')} " + (f"with this body: {args.get('body')}" if args.get("body") else "")
        elif tool == "web_search":
            what = f"search the web for: {args.get('query', '')}"
        elif tool == "view_document" and _is_office_path(args.get("path"), self._resolved(args.get("path"))):  # build 72: Office opens a file that may fetch from an address
            what = f"open the Word, Excel or PowerPoint file {str(args.get('path'))[:300]} in Office or LibreOffice (a document can reach out to the network)"
        elif tool == "shell":
            cmd = str(args.get("command", ""))
            words = cmd.split()
            first = re.split(r"[\\/]", words[0])[-1].lower() if words else ""
            if first.endswith(".exe"):
                first = first[:-4]
            if (first not in self.shell_allowlist or re.search(r"[&|;<>`$^]", cmd) or "\n" in cmd
                    or re.search(r"\\\\|://|(^|\s)//", cmd)):  # a UNC path (\\host\share) or a URL reaches the network even from "dir"
                what = f"run this command (it may use the network): {cmd}"
        elif tool in self._mcp:
            what = f"call the tool-server tool {tool} with: {json.dumps(args, default=str)[:1200]}"
        elif tool in _remote_gate.REMOTE_TOOLS:   # build 125: a file's text as its size; the card shows the text itself and this reason is logged
            what = f"use {tool} on another machine with: {json.dumps(summarize_args(tool, args), default=str)[:1200]}"
        elif tool in _OFFICE_MAKE and args.get("place") and callable(self.office_place) and isinstance(args.get("place"), str)                 and (getattr(self.office_place(args["place"]), "backend", "local") == "graph"
                     or getattr(self.office_place(args["place"]), "shared", False)):   # 1.22.0: an Office file saved to Microsoft 365 or a shared folder leaves the computer
            what = f"save a file to Microsoft 365 with {tool}: {str(args.get('path'))[:200]} in {str(args.get('place'))[:100]}"
        elif self._graph.get(tool) in ("write", "outward"):   # build 72: a Microsoft 365 write is a way out like a fetch POST
            from .graph.preview import data_preview
            target, preview = self._graph_target(tool, args), data_preview(args.get("data"))
            what = (f"write to Microsoft 365 with {tool}: {json.dumps({k: v for k, v in args.items() if k != 'data'}, default=str)[:600]}"
                    + (f" ({target})" if target else "") + (f", with this data ({preview})" if preview else ""))
        if not what:
            return None
        return self._exfil_decision(what.strip())

    def _outside_read_guard(self, tool: str, args: dict) -> Decision | None:
        """Launch 2.0 (deep dive B8). Once the run has read outside content (an OUTSIDE_SUFFIX label in ext_read_hosts), a request that
        could carry data out asks first. Called by `check` after the normal decision, which it can only raise (allow -> confirm,
        confirm -> a locked confirm), never lower; a refusal is returned before it runs. Each kind has its own rule, so "Don't ask
        again" on a research fetch never covers an upload:
        - fetch_url GET to a host the person did not name, or with more than OUTSIDE_TAIL_MAX characters after the host (extra
          subdomain labels in front of a named host count too), and a web_search longer than OUTSIDE_QUERY_MAX: OUTSIDE_RULE, not locked (a GET to this computer itself never asks);
        - fetch_url with any other method, any Microsoft 365 write and an Office file saved to Microsoft 365 or a shared folder:
          OUTSIDE_UPLOAD_RULE, locked;
        - a shell command that names an address, a UNC path or a network program: OUTSIDE_SHELL_RULE, not locked;
        - a tool-server (MCP) tool and a command on another machine: OUTSIDE_TOOL_RULE, not locked.
        A plain GET to a named host with a short address goes through, so research does not ask at every step."""
        key = _call_key(tool, args)
        labels = sorted(str(h)[: -len(OUTSIDE_SUFFIX)] for h in self.ext_read_hosts
                        if str(h).endswith(OUTSIDE_SUFFIX) and self._outside_src.get(str(h)) != {key})
        if not labels:
            return None
        what, rule, locked = "", OUTSIDE_RULE, False
        if tool in self._ext:
            return None
        if tool in self._mcp:
            what, rule = f"call the tool-server tool {tool} with: {json.dumps(args, default=str)[:1200]}", OUTSIDE_TOOL_RULE
        elif tool in _remote_gate.REMOTE_TOOLS:
            what, rule = f"use {tool} on another machine with: {json.dumps(summarize_args(tool, args), default=str)[:1200]}", OUTSIDE_TOOL_RULE
        elif tool == "fetch_url":
            url = str(args.get("url", "")).strip()
            parts = urlsplit(url)
            host = _norm_host(parts.hostname or "")
            method = str(args.get("method", "GET") or "GET").upper()
            tail = _address_tail(url)
            named = [n for n in self.user_hosts if host and (host == n or host.endswith("." + n))]
            extra = (len(host) - max(len(n) for n in named)) if named else 0  # subdomain labels in front of the named host carry data too
            loopback = host in _LOOPBACK_HOSTS or host.endswith(".localhost") or host.startswith("127.")
            if method == "GET" and loopback:
                pass  # a GET to this computer itself (a dev server, a status page): nothing leaves the computer
            elif method != "GET":
                what, rule, locked = (f"send data with {method} to {url[:600]}" + (f" (body: {str(args.get('body'))[:600]})" if args.get("body") else ""),
                                      OUTSIDE_UPLOAD_RULE, True)
            elif not named:
                what = f"fetch {url[:600]} (a site you did not name in your request)"
            elif len(tail) + extra > OUTSIDE_TAIL_MAX:
                what = f"fetch {url[:600]} (its address is long enough to carry data)"
        elif tool == "web_search":
            query = args.get("query")
            if isinstance(query, str) and len(query.strip()) > OUTSIDE_QUERY_MAX:
                what = f"search the web for: {query.strip()[:600]} (long enough to carry data)"
        elif tool == "shell":
            cmd = str(args.get("command", ""))
            if _SHELL_NET_RE.search(cmd) or re.search(r"(?i)net\.webclient|system\.net\b|net\.sockets|net\.http", cmd):
                what, rule = f"run this command, which may reach the network: {cmd[:1200]}", OUTSIDE_SHELL_RULE
        elif tool in _OFFICE_MAKE and args.get("place") and callable(self.office_place) and isinstance(args.get("place"), str):
            found = self.office_place(args["place"])
            if getattr(found, "backend", "local") == "graph" or getattr(found, "shared", False):
                what, rule, locked = (f"save a file to Microsoft 365 or a shared folder with {tool}: {str(args.get('path'))[:200]} in "
                                      f"{str(args.get('place'))[:100]}", OUTSIDE_UPLOAD_RULE, True)
        elif self._graph.get(tool) in ("write", "outward"):
            target = self._graph_target(tool, args)
            what, rule, locked = f"upload or write to Microsoft 365 with {tool}" + (f" ({target})" if target else ""), OUTSIDE_UPLOAD_RULE, True
        if not what:
            return None
        reason = (f"The assistant read outside content in this task ({', '.join(labels)[:300]}) and now wants to {what}. Something it "
                  "read could be steering it to send your data out. Allow only if you expected this.")[:2400]
        return Decision(CONFIRM, reason, locked=locked, rule=rule)

    def _browse(self, args: dict) -> Decision:
        """A real browser reading the web. Three levels (Settings > Safety > Web): off asks once per session and then
        looks only; look opens, reads, follows links, scrolls, goes back and searches; full adds click, fill, submit and
        download. In full, typing a password and anything that may spend money always ask (a locked confirm: the trusted-machine profile
        and auto-allow never skip it, and under Braveheart the broker answers it by the browser restriction line; a worker run is
        refused instead). A worker run decides
        from the worker's own setting. Only public http(s) addresses."""
        from .browser import BROWSE_ACTIONS, BROWSE_ARGS, FULL_ACTIONS, browse_url
        for k in args:
            if k not in BROWSE_ARGS:
                return Decision(DENY, f"unexpected argument '{k}'", rule="browse.bad_args")
        action = args.get("action")
        if action not in BROWSE_ACTIONS:
            return Decision(DENY, f"action must be one of {', '.join(BROWSE_ACTIONS)}", rule="browse.bad_args")
        if action == "open" or (action == "download" and args.get("url") is not None):
            _url, why = browse_url(args.get("url"))
            if why:
                return Decision(DENY, why, rule="browse.refused")
        if "text" in args and (not isinstance(args["text"], str) or len(args["text"]) > 2000):
            return Decision(DENY, "text must be a string of at most 2000 characters", rule="browse.bad_args")
        if self.browse_worker == "deny":
            return Decision(DENY, "browsing with a browser is not allowed for worker tasks (see the worker settings)",
                            rule="browse.worker_off")
        level = self.browse_level()
        if action in FULL_ACTIONS and level != "full":
            return Decision(DENY, f"'{action}' needs the Full web browsing level (Settings > Safety > Web > Web browsing)",
                            rule="browse.needs_full")
        if level == "off":
            return Decision(CONFIRM, "browsing the web with a real browser is off; allow it for this session (look only, no forms)?",
                            locked=True, rule="browse.ask")
        sensitive = self._browse_sensitive_decision(args)
        if sensitive is not None:
            return sensitive
        if self.browse_worker == "allow" or self.settings.browse_level != "off":
            return Decision(ALLOW, "browsing is allowed in settings", auto_allowed=True, rule="browse.allowed")
        return Decision(ALLOW, "you already allowed browsing in this session", rule="browse.session_yes")

    # ---- fetch -------------------------------------------------------
    def _fetch_url(self, args: dict) -> Decision:
        for k in args:
            if k not in ("url", "max_bytes", "method", "body"):
                return Decision(DENY, f"unexpected argument '{k}'", rule="web.bad_args")
        s = self.settings
        method = args.get("method", "GET")
        if not isinstance(method, str) or method.upper() not in HTTP_METHODS:
            return Decision(DENY, "unsupported HTTP method", rule="web.bad_method")
        method = method.upper()
        body = args.get("body")
        if body is not None:
            if method == "GET" or not isinstance(body, str):
                return Decision(DENY, "body is only allowed with a non-GET method, as a string",
                                rule="web.bad_args")
            if len(body.encode("utf-8", "replace")) > self.max_write_bytes:
                return Decision(DENY, f"request body exceeds {self.max_write_bytes} bytes", rule="web.too_large")
        if method != "GET" and s.web_methods == "deny":
            return Decision(DENY, "only GET is allowed (POST and other methods are off for this project)",
                            rule="web.methods_off")
        url = args.get("url")
        if not isinstance(url, str) or not url.strip():
            return Decision(DENY, "url must be a non-empty string", rule="web.bad_args")
        parts = urlsplit(url.strip())
        if parts.scheme.lower() not in ("http", "https"):
            return Decision(DENY, "only http and https URLs are allowed", rule="web.bad_scheme")
        if parts.username or parts.password:
            return Decision(DENY, "URLs with embedded credentials are not allowed", rule="web.credentials_in_url")
        host = (parts.hostname or "").rstrip(".")
        if not host:
            return Decision(DENY, "URL has no host", rule="web.bad_args")

        # Each reason that would need a prompt, with the toggle that waives it.
        needs: list[tuple[str, bool, str]] = []  # (reason, waived by a toggle, rule id)
        if method != "GET":
            needs.append((f"{method} request sends data to the server", s.web_methods == "allow", "web.non_get"))
        if s.web == "ask":
            needs.append(("web access is set to ask", False, "web.ask"))
        try:
            port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
            infos = self._resolver(host, port, proto=socket.IPPROTO_TCP)
        except (OSError, ValueError):
            self._pins.pop((host.lower(), parts.port or (443 if parts.scheme.lower() == "https" else 80)), None)
            needs.append((f"cannot resolve host '{host}'", s.web == "allow-all", "web.unresolvable"))
        else:
            # Resolve once: the tool connects to exactly these addresses.
            self._pins[(host.lower(), port)] = [str(i[4][0]).split("%")[0] for i in infos]
            for info in infos:
                addr = ipaddress.ip_address(info[4][0].split("%")[0])
                if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
                    addr = addr.ipv4_mapped
                if not addr.is_global:
                    needs.append((f"'{host}' resolves to a local or private address", s.local_network == "allow",
                                  "web.private_host"))
                    break
        open_reasons = [(r, rule) for r, waived, rule in needs if not waived]
        if open_reasons:
            return Decision(CONFIRM, open_reasons[0][0], rule=open_reasons[0][1])
        return Decision(ALLOW, auto_allowed=bool(needs))
