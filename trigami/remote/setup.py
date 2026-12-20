"""The "Set up a machine" helper (build 61, item 2).

Trigami makes its own key for one machine and builds ONE command the person pastes on that machine. The command turns on
the SSH server if needed, creates the account if asked (the password is typed there, never in Trigami), puts the account in
the administrators group for the Full admin preset, installs the key for that ONE account only, sets file permissions and
prints a clear error if a step fails. Running it again changes nothing.

Injection argument (for the security review): the command embeds exactly two values that came from the user's side, and both
are checked against a strict allow-list here before they are placed inside single quotes (PowerShell single quotes and the
sh single-quoted heredoc never expand anything): the account name and the public key line Trigami itself generated. The
machine's address and the folder paths are NOT in the command at all (the script does not need them); they only go to
hosts.json through store.validate. No password is ever read, stored or sent by this module."""

from __future__ import annotations

import base64
import os
import re
import subprocess
import sys
from pathlib import Path

from . import rules
from .store import ACCESS_MODES, RemoteConfigError, remote_dir

PRESETS = ("look", "folders", "admin")  # Look only, Edit my folders, Full admin
OS_CHOICES = ("windows", "posix")

# Local accounts only: no domain part, no backslash, no leading dot or dash, no spaces.
_WIN_ACCOUNT = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,19}")
_POSIX_ACCOUNT = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,31}")
# Built-in accounts the key must never be able to open.
_BUILTIN = frozenset({"administrator", "guest", "defaultaccount", "wdagutilityaccount", "root", "system"})
_PUBKEY = re.compile(r"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5[A-Za-z0-9+/]{48}")
_KEY_DIR = "keys"


def keys_dir(home: Path) -> Path:
    return remote_dir(home) / _KEY_DIR


def key_file(home: Path, name: str) -> Path:
    return keys_dir(home) / name


def is_own_key(home: Path, key_path: str) -> bool:
    """True when `key_path` is a file directly inside Trigami's own keys folder (so it may be deleted with the machine)."""
    try:
        p = Path(key_path).resolve()
        return p.parent == keys_dir(home).resolve()
    except OSError:
        return False


def check_account(account, os_kind: str) -> str:
    if not isinstance(account, str):
        raise RemoteConfigError("the account name is not usable")
    account = account.strip()
    rx = _WIN_ACCOUNT if os_kind == "windows" else _POSIX_ACCOUNT
    if not rx.fullmatch(account):
        raise RemoteConfigError("the account must be a local account name: letters, digits, dash and underscore, "
                                "starting with a letter" + (" (up to 20 characters)" if os_kind == "windows" else ""))
    if account.lower() in _BUILTIN:
        raise RemoteConfigError("that is a built-in account; the helper never installs a key for it. Use a different account")
    return account


def check_pubkey(line: str, name: str) -> str:
    parts = line.strip().split(" ")
    if len(parts) < 2 or not _PUBKEY.fullmatch(" ".join(parts[:2])):
        raise RemoteConfigError("the key Trigami made is not in the expected form")
    try:
        base64.b64decode(parts[1], validate=True)
    except ValueError:
        raise RemoteConfigError("the key Trigami made is not in the expected form") from None
    return f"{parts[0]} {parts[1]} trigami-{name}"


# ---- the key ----------------------------------------------------------------------------------------
def _keygen_exe() -> str:
    from .ssh import _find
    return _find("ssh-keygen")


def _run(argv: list[str]) -> subprocess.CompletedProcess:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    return subprocess.run(argv, capture_output=True, text=True, timeout=60, creationflags=flags, stdin=subprocess.DEVNULL)


def ensure_key(home: Path, name: str) -> tuple[Path, str]:
    """This machine's own key: made once, reused after (so running the command again stays harmless). Returns the private key
    path and the canonical public line. The private key never leaves its file; only the public line is shown."""
    priv = key_file(home, name)
    pub = priv.with_name(priv.name + ".pub")
    if priv.is_file() and pub.is_file():
        try:
            return priv, check_pubkey(pub.read_text(encoding="ascii"), name)
        except (OSError, RemoteConfigError):
            pass
    priv.parent.mkdir(parents=True, exist_ok=True)
    _protect(priv.parent, folder=True)  # restricted before the key exists
    for p in (priv, pub):
        try:
            p.unlink()
        except OSError:
            pass
    res = _run([_keygen_exe(), "-q", "-t", "ed25519", "-N", "", "-C", f"trigami-{name}", "-f", str(priv)])
    if res.returncode != 0 or not priv.is_file() or not pub.is_file():
        raise RemoteConfigError("the key could not be made (ssh-keygen failed)")
    _protect(priv)
    return priv, check_pubkey(pub.read_text(encoding="ascii"), name)


def _user_sid() -> str:
    """The signed-in user's SID (works for local, domain and Azure AD accounts, unlike the bare user name)."""
    res = _run(["whoami", "/user", "/fo", "csv", "/nh"])
    m = re.search(r'"(S-1-[0-9-]+)"', res.stdout or "")
    if res.returncode != 0 or not m:
        raise RemoteConfigError("could not find the signed-in user to protect the key (whoami failed)")
    return m.group(1)


def _protect(path: Path, *, folder: bool = False) -> None:
    """Only the signed-in user (and SYSTEM on Windows) may use the key or its folder. posix: mode 600/700. Windows: grant by
    SID first, then drop inheritance; a failure stops the setup (a key left readable by others must not be used)."""
    if sys.platform == "win32":
        sid = _user_sid()
        perm = "(OI)(CI)F" if folder else "F"
        res = _run(["icacls", str(path), "/grant:r", f"*{sid}:{perm}", "*S-1-5-18:" + perm, "/inheritance:r"])
        if res.returncode != 0:
            raise RemoteConfigError("the key could not be protected (icacls failed), so it was not used")
    else:
        try:
            os.chmod(path, 0o700 if folder else 0o600)
        except OSError:
            raise RemoteConfigError("the key could not be protected (chmod failed), so it was not used") from None


def remove_key(home: Path, key_path: str) -> None:
    if not key_path or not is_own_key(home, key_path):
        return
    for p in (Path(key_path), Path(key_path + ".pub")):
        try:
            p.unlink()
        except OSError:
            pass


# ---- the Windows script -----------------------------------------------------------------------------
# Functions are kept separate so the tests can run the sshd_config edit against a sample file. No -Encoding UTF8 anywhere:
# Windows PowerShell 5.1 would write a byte-order mark and sshd could not read the first line.
PS_FUNCTIONS = r"""function Update-TrigamiSshdConfig([string]$Path, [string]$Acct, [string]$DefaultFile, [string]$Sshd) {
  $enc = New-Object System.Text.UTF8Encoding($false)
  $text = [System.IO.File]::ReadAllText($Path)
  $lines = @($text -split "\r?\n")
  $out = New-Object 'System.Collections.Generic.List[string]'
  $skip = $false
  foreach ($l in $lines) {
    if ($l -eq ('# BEGIN trigami:' + $Acct)) { $skip = $true; continue }
    if ($l -eq ('# END trigami:' + $Acct)) { $skip = $false; continue }
    if (-not $skip) { $out.Add($l) }
  }
  $own = $false
  for ($i = 0; $i -lt $out.Count; $i++) {
    if ($out[$i] -match '^\s*Match\s+User\s+(\S+)\s*$' -and $Matches[1] -ieq $Acct) {
      for ($j = $i + 1; $j -lt $out.Count -and $out[$j] -notmatch '^\s*Match\s'; $j++) {
        if ($out[$j] -match '^\s*AuthorizedKeysFile\s+(\S+)\s*$') {
          $f = $Matches[1].Replace('__PROGRAMDATA__', $env:ProgramData).Replace('/', '\')
          $root = (Join-Path $env:ProgramData 'ssh') + '\'
          # reused only when the block names exactly this one user and the file is a plain absolute path inside ProgramData\ssh
          if ($f -notmatch '%' -and $f -match '^[A-Za-z]:\\' -and $f -notmatch '\.\.' -and $f.StartsWith($root, [System.StringComparison]::OrdinalIgnoreCase)) { return $f }
        }
      }
    }
  }
  $idx = -1
  for ($i = 0; $i -lt $out.Count; $i++) { if ($out[$i] -match '^\s*Match\s') { $idx = $i; break } }
  $block = @(('# BEGIN trigami:' + $Acct), ('Match User ' + $Acct), ('    AuthorizedKeysFile ' + $DefaultFile.Replace('\', '/')), ('# END trigami:' + $Acct))
  if ($idx -lt 0) {
    while ($out.Count -gt 0 -and $out[$out.Count - 1] -eq '') { $out.RemoveAt($out.Count - 1) }
    $out.AddRange([string[]]$block)
    $out.Add('')
  } else {
    $out.InsertRange($idx, [string[]]$block)
  }
  $new = ($out -join "`r`n")
  if ($new -ne $text) {
    $stamp = Get-Date -Format 'yyyyMMddHHmmss'
    $bak = $Path + '.trigami-bak-' + $stamp
    Copy-Item -LiteralPath $Path -Destination $bak
    [System.IO.File]::WriteAllText($Path, $new, $enc)
    if ($Sshd) {
      & $Sshd -t -f $Path
      if ($LASTEXITCODE -ne 0) {
        try { Copy-Item -LiteralPath $bak -Destination $Path -Force } catch { throw ('The edited sshd_config did not pass the check and the backup could not be put back. The backup is ' + $bak) }
        throw 'The edited sshd_config did not pass the check, so the backup was put back. Nothing else was changed.'
      }
    }
  }
  return $DefaultFile
}
function Add-TrigamiKeyLine([string]$File, [string]$Key) {
  $enc = New-Object System.Text.UTF8Encoding($false)
  $existing = ''
  if (Test-Path -LiteralPath $File) { $existing = [System.IO.File]::ReadAllText($File) }
  $keep = @($existing -split "\r?\n" | Where-Object { $_.Trim() -ne '' })
  if ($keep -contains $Key) { return }
  $keep += $Key
  [System.IO.File]::WriteAllText($File, (($keep -join "`n") + "`n"), $enc)
}"""

_PS_MAIN = r"""try {
  $step = 'checking for administrator rights'
  $me = [Security.Principal.WindowsIdentity]::GetCurrent()
  if (-not (New-Object Security.Principal.WindowsPrincipal($me)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Close this window, open PowerShell with "Run as administrator", and paste the command again.' }
  $step = 'turning on the OpenSSH server'
  if (-not (Get-Service -Name sshd -ErrorAction SilentlyContinue)) {
    $cap = Get-WindowsCapability -Online -Name 'OpenSSH.Server*' | Select-Object -First 1
    if (-not $cap) { throw 'This Windows has no OpenSSH Server feature to install.' }
    Add-WindowsCapability -Online -Name $cap.Name | Out-Null
  }
  Set-Service -Name sshd -StartupType Automatic
  $step = 'opening the firewall for SSH'
  if (-not (Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -DisplayName 'OpenSSH Server (sshd)' -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22 | Out-Null
  }
  $step = ('checking the account ' + $acct)
  $u = Get-LocalUser -Name $acct -ErrorAction SilentlyContinue
  if (-not $u) {
    if (-not $createAccount) { throw ('There is no account named ' + $acct + ' on this computer. Create it first, or set up the machine again with "Create the account" ticked.') }
    $pw = Read-Host -AsSecureString ('Choose a password for the new account ' + $acct + ' (it is typed here only; Trigami never sees it)')
    New-LocalUser -Name $acct -Password $pw -PasswordNeverExpires -AccountNeverExpires | Out-Null
    Add-LocalGroupMember -SID 'S-1-5-32-545' -Member $acct
    $u = Get-LocalUser -Name $acct
  }
  if ($u.SID.Value -like '*-500') { throw 'That is the built-in Administrator account. The key is never installed for it.' }
  if (-not $u.Enabled) { throw ('The account ' + $acct + ' is turned off. Turn it on first.') }
  if ($makeAdmin) {
    $step = ('adding ' + $acct + ' to the Administrators group')
    try { Add-LocalGroupMember -SID 'S-1-5-32-544' -Member $acct } catch { if ($_.FullyQualifiedErrorId -notlike '*MemberExists*') { throw } }
  }
  $step = 'saving the key for this account only'
  $dir = Join-Path $env:ProgramData 'ssh'
  $cfg = Join-Path $dir 'sshd_config'
  if (-not (Test-Path -LiteralPath $cfg)) { Start-Service -Name sshd; Start-Sleep -Seconds 3 }
  if (-not (Test-Path -LiteralPath $cfg)) { throw 'The OpenSSH server did not create its configuration file.' }
  $before = (Get-FileHash -LiteralPath $cfg).Hash
  $sshdExe = Join-Path $env:WINDIR 'System32\OpenSSH\sshd.exe'
  try {
    $pn = (Get-CimInstance -ClassName Win32_Service -Filter "Name='sshd'").PathName
    if ($pn -match '^\s*"?([^"]+?sshd\.exe)"?') { if (Test-Path -LiteralPath $Matches[1]) { $sshdExe = $Matches[1] } }
  } catch { }
  $keyFile = Update-TrigamiSshdConfig -Path $cfg -Acct $acct.ToLower() -DefaultFile (Join-Path $dir ($acct.ToLower() + '_authorized_keys')) -Sshd $sshdExe
  Add-TrigamiKeyLine -File $keyFile -Key $key
  $step = 'setting the key file permissions'
  & icacls.exe $keyFile /inheritance:r /grant '*S-1-5-18:F' '*S-1-5-32-544:F' | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'icacls could not set the permissions on the key file.' }
  $step = 'starting the OpenSSH server'
  if ((Get-FileHash -LiteralPath $cfg).Hash -ne $before) { Restart-Service -Name sshd } else { if ((Get-Service -Name sshd).Status -ne 'Running') { Start-Service -Name sshd } }
  Write-Host ''
  Write-Host ('Done. The key for ' + $acct + ' is installed (only for that account). Back in Trigami, press Test.') -ForegroundColor Green
} catch {
  Write-Host ''
  Write-Host ('ERROR while ' + $step + ': ' + $_.Exception.Message) -ForegroundColor Red
  Write-Host 'Nothing after that step was done. You can paste the command again after fixing it.' -ForegroundColor Red
}"""


def windows_command(account: str, pubkey: str, *, create: bool, admin: bool) -> str:
    return "\n".join([
        "& {",
        "$ErrorActionPreference = 'Stop'",
        f"$acct = '{account}'",
        f"$key = '{pubkey}'",
        f"$createAccount = ${'true' if create else 'false'}",
        f"$makeAdmin = ${'true' if admin else 'false'}",
        "$step = 'starting'",
        PS_FUNCTIONS,
        _PS_MAIN,
        "}",
    ])


# ---- the Mac / Linux script -------------------------------------------------------------------------
SH_DELIMITER = "TRIGAMI_SETUP_END"
_SH_MAIN = r'''OK=0
STEP='starting'
trap 'if [ "$OK" != 1 ]; then echo "ERROR while $STEP. Nothing after that step was done; you can paste the command again." >&2; fi' EXIT
set -e
OS=$(uname -s)
STEP='checking for administrator rights'
[ "$(id -u)" = 0 ] || { echo "This must run as root: paste it as shown, starting with sudo." >&2; exit 1; }
STEP='turning on the SSH server'
if [ "$OS" = Darwin ]; then
  systemsetup -setremotelogin on || { echo "macOS refused. Turn on System Settings > General > Sharing > Remote Login, then paste the command again." >&2; exit 1; }
else
  if ! command -v sshd >/dev/null 2>&1 && [ ! -x /usr/sbin/sshd ]; then
    if command -v apt-get >/dev/null 2>&1; then apt-get install -y openssh-server
    elif command -v dnf >/dev/null 2>&1; then dnf install -y openssh-server
    elif command -v yum >/dev/null 2>&1; then yum install -y openssh-server
    elif command -v pacman >/dev/null 2>&1; then pacman -S --noconfirm openssh
    elif command -v zypper >/dev/null 2>&1; then zypper -n install openssh
    else echo "Install an OpenSSH server for this system, then paste the command again." >&2; exit 1; fi
  fi
  if command -v systemctl >/dev/null 2>&1; then
    systemctl enable --now ssh 2>/dev/null || systemctl enable --now sshd
  fi
fi
STEP="checking the account $ACCT"
if id "$ACCT" >/dev/null 2>&1; then
  :
elif [ "$CREATE" = 1 ]; then
  STEP="creating the account $ACCT (you will be asked for its password here)"
  if [ "$OS" = Darwin ]; then
    sysadminctl -addUser "$ACCT" -fullName "$ACCT" -home "/Users/$ACCT" -password - </dev/tty
  else
    useradd -m -s /bin/bash "$ACCT"
    passwd "$ACCT" </dev/tty
  fi
else
  echo "There is no account named $ACCT on this computer. Create it first, or set up the machine again with Create the account ticked." >&2
  exit 1
fi
[ "$(id -u "$ACCT")" != 0 ] || { echo "That account is root. The key is never installed for it." >&2; exit 1; }
if [ "$ADMIN" = 1 ]; then
  STEP="adding $ACCT to the administrators"
  if [ "$OS" = Darwin ]; then dseditgroup -o edit -a "$ACCT" -t user admin
  elif getent group sudo >/dev/null 2>&1; then usermod -aG sudo "$ACCT"
  else usermod -aG wheel "$ACCT"; fi
fi
STEP='saving the key for this account only'
if [ "$OS" = Darwin ]; then
  HOME_DIR=$(dscl . -read "/Users/$ACCT" NFSHomeDirectory | sed 's/^NFSHomeDirectory: //')
else
  HOME_DIR=$(getent passwd "$ACCT" | cut -d: -f6)
fi
[ -n "$HOME_DIR" ] && [ -d "$HOME_DIR" ] || { echo "The home folder of $ACCT was not found." >&2; exit 1; }
case "$HOME_DIR" in *[!A-Za-z0-9._/-]*) echo "The home folder path of $ACCT has unusual characters; refusing." >&2; exit 1;; esac
# The files are written AS THE ACCOUNT, never as root: a link the account plants in its own home cannot then reach anything the
# account could not already write (such as /etc/shadow or /root/.ssh). Links are also refused outright.
if [ "$OS" = Darwin ]; then
  run_as() { sudo -u "$ACCT" /bin/sh -s; }
else
  run_as() { su -s /bin/sh "$ACCT" -c '/bin/sh -s'; }
fi
run_as <<INSTALL_AS_ACCOUNT_END || { echo "Could not save the key in the home folder of $ACCT." >&2; exit 1; }
H='$HOME_DIR'
K='$KEY'
umask 077
[ ! -L "\$H/.ssh" ] || { echo "\$H/.ssh is a link; refusing." >&2; exit 1; }
mkdir -p "\$H/.ssh"
[ ! -L "\$H/.ssh/authorized_keys" ] || { echo "\$H/.ssh/authorized_keys is a link; refusing." >&2; exit 1; }
touch "\$H/.ssh/authorized_keys"
grep -qxF "\$K" "\$H/.ssh/authorized_keys" || printf '%s\n' "\$K" >> "\$H/.ssh/authorized_keys"
chmod 700 "\$H/.ssh"
chmod 600 "\$H/.ssh/authorized_keys"
chmod go-w "\$H"
INSTALL_AS_ACCOUNT_END
OK=1
echo
echo "Done. The key for $ACCT is installed (only for that account). Back in Trigami, press Test."'''


def posix_command(account: str, pubkey: str, *, create: bool, admin: bool) -> str:
    head = "\n".join([f"ACCT='{account}'", f"KEY='{pubkey}'", f"CREATE={1 if create else 0}", f"ADMIN={1 if admin else 0}"])
    body = _SH_MAIN
    assert SH_DELIMITER not in body
    return f"sudo sh <<'{SH_DELIMITER}'\n{head}\n{body}\n{SH_DELIMITER}"


def build_command(os_kind: str, account: str, pubkey: str, *, create: bool, admin: bool) -> tuple[str, str]:
    """(shell, command). Both inputs are checked here again, so a caller cannot hand in anything unvalidated."""
    account = check_account(account, os_kind)
    if not _PUBKEY.fullmatch(" ".join(pubkey.split(" ")[:2])) or not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]+ trigami-[a-z0-9-]{1,40}", pubkey):
        raise RemoteConfigError("the key is not in the expected form")
    if os_kind == "windows":
        return "powershell", windows_command(account, pubkey, create=bool(create), admin=bool(admin))
    return "sh", posix_command(account, pubkey, create=bool(create), admin=bool(admin))


# ---- the whole helper ---------------------------------------------------------------------------------
def setup_fields(body: dict) -> dict:
    """Check what the form sent. Returns clean values; raises RemoteConfigError with words for the screen."""
    if not isinstance(body, dict):
        raise RemoteConfigError("the form must be an object")
    unknown = set(body) - {"name", "address", "port", "account", "os", "new_account", "preset", "roots", "whole_machine"}
    if unknown:
        raise RemoteConfigError(f"unknown field '{sorted(unknown)[0][:40]}'")
    from .store import ADDRESS_RE, NAME_RE
    name = body.get("name")
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise RemoteConfigError("the name must be lowercase letters, digits and dashes (up to 40)")
    address = body.get("address")
    if not isinstance(address, str) or rules._CTRL.search(address) or not ADDRESS_RE.fullmatch(address.strip()):
        raise RemoteConfigError("the address must be a host name or IP address")
    port = body.get("port", 22)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise RemoteConfigError("the port must be a number from 1 to 65535")
    os_kind = body.get("os")
    if os_kind not in OS_CHOICES:
        raise RemoteConfigError("say whether the other machine is Windows or Mac/Linux")
    account = check_account(body.get("account"), os_kind)
    new_account = body.get("new_account", False)
    if not isinstance(new_account, bool):
        raise RemoteConfigError("new_account must be true or false")
    preset = body.get("preset")
    if preset not in PRESETS:
        raise RemoteConfigError("pick one of the three access levels")
    roots = body.get("roots", [])
    if not isinstance(roots, list) or not all(isinstance(r, str) for r in roots):
        raise RemoteConfigError("folders must be a list of full paths")
    whole = body.get("whole_machine", False)
    if type(whole) is not bool:
        raise RemoteConfigError("whole_machine must be true or false")
    if not whole and preset == "folders" and not [r for r in roots if r.strip()]:
        raise RemoteConfigError("Add at least one folder or choose Whole computer")
    return {"name": name, "address": address.strip(), "port": port, "os": os_kind, "account": account,
            "new_account": new_account, "preset": preset, "whole_machine": whole, "roots": [r.strip() for r in roots if r.strip()]}


def run_setup(mgr, body: dict) -> tuple[object, dict]:
    """Make the key, save the machine (stays off, no fingerprint yet) and build the command. Returns (host, info)."""
    f = setup_fields(body)
    access = "ro" if f["preset"] == "look" else "rw"
    assert access in ACCESS_MODES
    priv, pub = ensure_key(mgr.store.home, f["name"])
    host = mgr.store.put(f["name"], {"address": f["address"], "port": f["port"], "account": f["account"], "auth": "key",
                                     "key_path": str(priv), "os": f["os"], "access": access, "roots": f["roots"],
                                     "whole_machine": f["whole_machine"], "require_admin": f["preset"] == "admin",
                                     "confirm": "ask"})
    if host.enabled:  # setting a machine up again always leaves it off until the person turns it on
        host = mgr.store.set_enabled(host.name, False)
    shell, cmd = build_command(f["os"], f["account"], pub, create=f["new_account"], admin=f["preset"] == "admin")
    return host, {"shell": shell, "command": cmd, "public_key": pub,
                  "where": ("Open PowerShell with Run as administrator on that machine and paste this."
                            if shell == "powershell" else "Open a terminal on that machine and paste this.")}
