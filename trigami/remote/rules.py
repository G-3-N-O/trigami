"""Pure rules for network machines (ARCHITECTURE 1.21): remote path normalizing, credential and
reboot detection, output scrubbing. No I/O and no import of `policy` at module level (policy
imports this module), so every function here is plain text in, answer out.

All of this is lexical. A remote path is judged by its spelling, never by asking the remote
machine, so a remote symlink or junction can still lead somewhere else: that limit is documented
and the real boundary is the rights of the remote account (use a low-rights account)."""

from __future__ import annotations

import re

MAX_PATH = 1024
MAX_COMMAND = 8000

_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_GLOB = re.compile(r"[*?\[\]]")
_DRIVE = re.compile(r"^/?([A-Za-z]):(?:[\\/]|$)")
_SHORT_NAME = re.compile(r"~\d")
_DEVICE = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\..*)?$", re.I)


def normalize_path(raw: object, windows: bool | None = None) -> tuple[str, str]:
    """Return (canonical path, "") or ("", why). The canonical form is what sftp speaks: POSIX
    `/a/b`, Windows `/E:/a/b` (drive letter upper case). `..` and `.` are folded lexically and
    may not climb above the anchor. `windows=None` guesses from the spelling (a drive letter)."""
    if not isinstance(raw, str) or not raw.strip():
        return "", "the path must be a non-empty string"
    if len(raw) > MAX_PATH:
        return "", "the path is too long"
    if _CTRL.search(raw) or '"' in raw:
        return "", "the path has characters that are not allowed"
    if _GLOB.search(raw):
        return "", "wildcards are not allowed in a path"
    p = raw.strip()
    drive = _DRIVE.match(p)
    is_win = bool(drive) if windows is None else windows
    if is_win:
        p = p.replace("\\", "/")
        if p.startswith("//"):
            return "", "network share paths (UNC) are not allowed"
        drive = _DRIVE.match(p)
        if not drive:
            return "", "use a full path that starts with a drive letter, for example C:\\folder"
        letter = drive.group(1).upper()
        rest = p[p.index(":") + 1:]
        prefix = f"/{letter}:"
    else:
        if "\\" in p:
            return "", "a backslash is not allowed in a path on this machine"
        if not p.startswith("/"):
            return "", "use a full path that starts with /"
        rest = p
        prefix = ""
    parts: list[str] = []
    for comp in rest.split("/"):
        if comp in ("", "."):
            continue
        if comp == "..":
            if not parts:
                return "", "the path climbs above the top folder"
            parts.pop()
            continue
        if is_win:
            if any(ord(c) > 127 and (c.upper().isascii() or c.lower().isascii()) for c in comp):
                return "", "a name with a letter that Windows may treat as a plain letter is not allowed; use plain letters"
            if ":" in comp:
                return "", "alternate data streams are not allowed"
            if _SHORT_NAME.search(comp):
                return "", "short (8.3) names are not allowed; spell the full name"
            if comp != comp.rstrip(" ."):
                return "", "a name may not end with a dot or a space"
            if _DEVICE.match(comp):
                return "", "device names are not allowed"
        parts.append(comp)
    return prefix + "/" + "/".join(parts) if parts else (prefix + "/"), ""


def _key(path: str, windows: bool) -> str:
    return path.lower() if windows else path


def inside(path: str, root: str, windows: bool) -> bool:
    """Both arguments canonical (see normalize_path)."""
    p, r = _key(path, windows).rstrip("/"), _key(root, windows).rstrip("/")
    return p == r or p.startswith(r + "/") or (r == "" and p.startswith("/"))


# ---- credential stores ---------------------------------------------------------------------
# Folder names (any depth) that hold logins, keys or tokens.
_CRED_DIRS = frozenset({
    ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".password-store", ".pki", ".oci",
    "credentials", "vault", "protect",  # Windows: AppData\Microsoft\Credentials, Vault, Protect
    "keyrings",
})
_CRED_NAMES = frozenset({
    ".netrc", "_netrc", ".git-credentials", ".npmrc", ".pypirc", ".pgpass", ".my.cnf", ".htpasswd",
    "shadow", "gshadow", "ntds.dit", "login data", "logins.json", "key4.db", "cookies", "web data",
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "known_hosts", "authorized_keys",
    "wallet.dat", "secrets.json", "secrets.yml", "secrets.yaml", "terraform.tfstate",
    "administrators_authorized_keys", "authorized_keys2", ".vault-token", "rclone.conf", "sshd_config",
})
_CRED_SUFFIXES = (".pem", ".key", ".pfx", ".p12", ".kdbx", ".ppk", ".jks", ".keystore", ".gpg", ".asc")
# Path fragments (lower case, forward slashes).
_CRED_FRAGMENTS = (
    "windows/system32/config/", "/etc/ssh/ssh_host", "/etc/shadow", "/etc/sudoers", "/proc/", "/.docker/config.json",
    "/.config/gcloud", "/.config/gh/", "/.config/git/credentials", "/microsoft/credentials", "/microsoft/protect",
    "/microsoft/vault", "/library/keychains", "/.mozilla/", "/google/chrome/user data", "/microsoft/edge/user data",
    "/programdata/ssh/", "/.local/share/keyrings", "/.config/rclone/",
)


def credential_path(canonical: str) -> str:
    """Why a canonical remote path is a credential store ("" when it is not). Applies to reads,
    writes and listings, on every host and under braveheart."""
    low = canonical.lower()
    parts = [c for c in low.split("/") if c]
    name = parts[-1] if parts else ""
    if any(c in _CRED_DIRS for c in parts):
        return "is inside a folder that holds logins or keys"
    if name in _CRED_NAMES or name.startswith("id_") and not name.endswith(".pub"):
        return "looks like a login, key or password file"
    if name.endswith(_CRED_SUFFIXES):
        return "looks like a key or certificate file"
    wrapped = "/" + "/".join(parts)
    if any(f in wrapped + "/" for f in _CRED_FRAGMENTS):
        return "is a system credential store"
    return ""


def env_file(canonical: str) -> bool:
    name = canonical.rsplit("/", 1)[-1].lower()
    return name.startswith(".env") or name.endswith(".env")


# ---- command text ---------------------------------------------------------------------------
_REBOOT = re.compile(
    r"(?i)(?<![\w.-])(?:shutdown|reboot|poweroff|halt|restart-computer|stop-computer|"
    r"psshutdown|win32shutdown|setsuspendstate|telinit|"
    r"init\s+[0-6]\b|systemctl\s+(?:-\S+\s+)*(?:(?:start|isolate)\s+)?(?:reboot|poweroff|halt|kexec|suspend|hibernate|soft-reboot)(?:\.target)?|"
    r"sysrq-trigger|"
    r"wmic\b[^|;&]*\b(?:reboot|shutdown)|rundll32\b[^|;&]*\b(?:shutdown|exitwindows|setsuspendstate)|"
    r"logoff|diskpart|format\s+[a-z]:|mkfs(?:\.\w+)?|bcdedit)(?:\.exe|\.com)?(?![\w.-])"
)
# Things that make a command hard to read statically: it asks, always, when reboot is off.
_OBFUSCATED = re.compile(r"""(?ix)
    \w(?:''|"")\w | \$'\\x | \\x[0-9a-f]{2} | base64 | frombase64 | -e(?:nc(?:odedcommand)?)?\s+[a-z0-9+/=]{20,}
    | \[char\]\s*\d | \bchr\( | \$\{\w*\} | \$ifs\b | `\w | \w\^\w | %\w*:~ | %\w+:[^%\s=]+=[^%\s]*%
""")
# A glob in a dot-name or a credential-looking name hides which file is meant: always ask.
_GLOB_CRED = re.compile(
    r"(?i)(?:^|[\s/\\\"'=:])(?:\.[^\s/\\\"']*|(?:id_|cred|authoriz|known_|shadow|secret|passw|token|ssh)[^\s/\\\"']*)[*?\[{]")
_HOP = re.compile(
    r"(?i)(?<![\w.-])(?:ssh|scp|sftp|ssh-add|ssh-agent|ssh-copy-id|plink|pscp|psftp|putty|psexec|paexec|"
    r"winrs|mstsc|smbclient|rsync|telnet|enter-pssession|new-pssession|invoke-command|"
    r"net\s+use|cmdkey|vaultcmd|nc|ncat|netcat)(?![\w-])|\\\\[\w.-]+\\|proxyjump|proxycommand"
)
_CRED_CMD = re.compile(
    r"(?ix)(?:^|[\s\"'=:;|&(/\\])(?:\.ssh|\.gnupg|\.aws|\.azure|\.kube|\.netrc|\.git-credentials|\.npmrc|\.pypirc|\.pgpass|"
    r"id_rsa|id_dsa|id_ecdsa|id_ed25519|authorized_keys|known_hosts|ntds\.dit|"
    r"etc/shadow|etc/sudoers|system32/config/(?:sam|system|security)|reg(?:\.exe)?\s+save|"
    r"mimikatz|lsass|procdump|credman|get-storedcredential|secret-tool|find-generic-password|find-internet-password|"
    r"login\s+data|logins\.json|wallet\.dat|/proc/\S*environ|"
    r"microsoft/(?:credentials|protect|vault)|\.password-store|keychain)"
)
_CRED_SUFFIX_CMD = re.compile(r"(?i)\.(?:kdbx|pfx|p12|pem|ppk|jks|keystore)(?![\w])")
_ENV_FILE = re.compile(r"(?i)(?:^|[\s\"'=:;|&(/\\])\.env(?:[.\w-]*)(?=$|[\s\"';|&)])")
_RECURSIVE_DELETE = re.compile(r"(?i)(?<![\w.-])(?:rm|rmdir|rd|remove-item|ri|del|erase|deltree)(?![\w-])")
_ROOTISH = re.compile(r"""(?ix)
    (?:^|\s)["']?(?: / | /\* | ~/?\*? | \$home\b\S* | %userprofile%\S* | %systemroot%\S* | %windir%\S* | [a-z]:[\\/]?\*? )["']?(?=\s|$)
""")


def _flat(command: str) -> str:
    return command.replace("\\", "/").lower()


def reboot_label(command: str) -> str:
    """'power control' when the text names a reboot, shutdown or similar command, else ''."""
    m = _REBOOT.search(command)
    return "power or disk control" if m else ""


def obfuscated(command: str) -> bool:
    return bool(_OBFUSCATED.search(command)) or _encoded_ps(command)


def _encoded_ps(command: str) -> bool:
    try:
        from ..policy import _encoded  # lazy: policy imports this module
    except Exception:  # pragma: no cover
        return False
    return _encoded(command)


def hop_label(command: str) -> str:
    return "reaches out to another machine" if _HOP.search(command) else ""


def credential_command(command: str) -> str:
    flat = _flat(command)
    if _CRED_CMD.search(flat) or _CRED_SUFFIX_CMD.search(flat):
        return "names a login, key or password store"
    if _GLOB_CRED.search(flat):
        return "uses a wildcard that could match a login or key file"
    return ""


_LOCAL_SSH = re.compile(
    r"(?i)(?<![\w.-])(?:ssh|scp|sftp|ssh-add|ssh-agent|ssh-keygen|ssh-keyscan|ssh-copy-id|plink|pscp|psftp|putty|puttygen|"
    r"psexec|paexec|winrs|rsync|enter-pssession|new-pssession|invoke-command|mstsc)(?:\.exe)?(?![\w-])")


def local_ssh_label(command: str) -> str:
    """For the LOCAL shell tool while network machines exist: a command that runs an ssh-family program
    could use the user's agent or default keys to reach a machine and so go around the per-machine
    policy, so it always asks (a locked confirm)."""
    return "runs an ssh-family program" if _LOCAL_SSH.search(command) else ""


def env_file_command(command: str) -> bool:
    return bool(_ENV_FILE.search(_flat(command)))


def destructive_label(command: str) -> tuple[str, str]:
    """(deny label, confirm label) for plainly destructive text. A recursive delete of a drive
    root, system folder or the home folder is denied; the same delete of anything else needs a
    confirm that no setting waives (checked lexically, nothing on this computer is resolved)."""
    flat = command.replace("\\", "/")
    if re.search(r"(?i)(?<![\w.-])find\s+(?:-\S+\s+)*(?:/|~|[a-z]:)[^|;&]*\s-delete\b", flat):
        return "a recursive delete of a drive, system folder or home folder", ""
    if re.search(r"(?i)(?<![\w.-])dd\b[^|;&]*\bof=/dev/", flat):
        return "a raw write to a disk device", ""
    if not _RECURSIVE_DELETE.search(flat):
        return "", ""
    recursive = re.search(r"(?i)(?:\s-[a-z]*r[a-z]*\b|--recursive|-recurse\b|\s/s\b|\sdeltree\b)", flat) or re.search(
        r"(?i)\b(?:rd|rmdir|deltree)\b[^|;&]*\s/s\b", flat)
    if not recursive and not re.search(r"(?i)\b(?:remove-item|ri)\b[^|;&]*-re", flat):
        return "", ""
    for seg in re.split(r"[;&|]+", flat):
        if _RECURSIVE_DELETE.search(seg) and _ROOTISH.search(" " + seg + " "):
            return "a recursive delete of a drive, system folder or home folder", ""
    return "", "a recursive delete"


# ---- scrubbing ------------------------------------------------------------------------------
_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|\Z)",
                          re.S)
_PUTTY_KEY = re.compile(r"(?s)PuTTY-User-Key-File-\d:.*?(?:Private-MAC:\s*\S+|\Z)")
# Token formats that are secrets wherever they appear (the same shapes the audit log redacts).
_TOKEN_FORMAT = re.compile(r"\b(?:sk-[A-Za-z0-9_\-]{8,}|gh[pousr]_[A-Za-z0-9]{16,}|xox[abprs]-[A-Za-z0-9\-]{8,}|AKIA[0-9A-Z]{12,})")
_AWS_SECRET = re.compile(r"(?i)(aws_secret_access_key|aws_session_token)(\s*[=:]\s*)\S+")


def scrub(text: str, secrets=(), keep_lines: bool = False) -> str:
    """Remove private key blocks and every non-trivial secret value (a stored password) from text
    that is about to go to the model, the audit log or the screen. `keep_lines`: a key gives one marker for each of its lines, so
    line numbers stay right."""
    marker = "[private key removed]"
    gone = (lambda m: "\n".join([marker] * (m.group(0).count("\n") + 1))) if keep_lines else marker
    text = _PRIVATE_KEY.sub(gone, text)
    text = _PUTTY_KEY.sub(gone, text)
    text = _TOKEN_FORMAT.sub("[secret removed]", text)
    text = _AWS_SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}[secret removed]", text)
    for s in sorted({x for x in secrets if isinstance(x, str) and len(x) >= 4}, key=len, reverse=True):
        text = text.replace(s, "[secret removed]")
    return text


__all__ = [
    "MAX_COMMAND", "MAX_PATH", "credential_command", "credential_path", "destructive_label", "env_file",
    "env_file_command", "hop_label", "local_ssh_label", "inside", "normalize_path", "obfuscated", "reboot_label", "scrub",
]
