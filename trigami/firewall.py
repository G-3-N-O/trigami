"""Build 60: Windows Firewall rule for the installed trigami.exe.

After an install, Windows' "allow access?" prompt can leave inbound Block rules for the new exe ("Query User" rules). A Block
rule overrides any Allow rule and the web page then times out when opened from another computer. This module:

* reads the inbound rules that name a trigami program WITHOUT administrator rights (PowerShell `Get-NetFirewallRule`, language
  independent: the values are enums, not translated words),
* plans what is missing or in the way: an inbound Allow rule for THIS exe on the Private profile, and removal of inbound Block
  rules that point at Trigami's own exe paths (never anyone else's program),
* applies it in one elevated step (one Windows administrator prompt), at most twice per exe path, version and port.

Security: a rule's name and program come from other software (a "Query User" rule is named after the exe's file description), so
NOTHING read from a rule is ever put into code. The only data in the elevated script is our own exe path and port, both checked.
The elevated code enumerates and removes rules by itself, by their unique rule name, and the script is passed with
-EncodedCommand, so no file exists on disk that could be swapped while the Windows prompt is open.

Pure parts (`plan`, `check_exe`, `script_for`) are tested without Windows."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

RULE_NAME = "Trigami"
STATE_FILE = "firewall.json"
MAX_ATTEMPTS = 2
MAX_ENCODED_CHARS = 8000  # a command line tops out near 32k characters; this stays far below it

# Quote characters that PowerShell treats like ' (U+2018 to U+201B), controls, and the double quote.
_BAD_CHARS = {chr(c) for c in range(0, 32)} | {chr(127), '"', "\u2018", "\u2019", "\u201a", "\u201b"}


class FirewallError(Exception):
    pass


def check_exe(exe: str) -> str:
    """The exe path as it may be embedded in the elevated script, or FirewallError."""
    if not isinstance(exe, str) or not exe.lower().endswith(".exe") or not os.path.isabs(exe):
        raise FirewallError("the program path must be an absolute path to an .exe")
    if any(ch in _BAD_CHARS for ch in exe):
        raise FirewallError("the program path has a character that cannot be put in the firewall script")
    return exe


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.expandvars((path or "").strip().strip('"'))))


def is_trigami_path(program: str, exe: str) -> bool:
    """True for this exe, and for any trigami.exe inside a folder named Trigami (an older install or the unpack cache).
    The elevated script applies the same test (see `script_for`)."""
    prog = _norm(program)
    if not prog or prog in (".", "any", "system"):
        return False
    if prog == _norm(exe):
        return True
    p = Path(prog)
    return p.name.lower() == "trigami.exe" and any(part.lower() == "trigami" for part in p.parent.parts)


def plan(rules: list[dict], exe: str) -> dict:
    """What would change: {"delete": [rule names...], "add": bool}. `rules` come from `read_rules` (Name, Action, Enabled, Profile,
    Program). Stale = an enabled inbound Block rule for a Trigami exe. Used only to decide whether to ask for rights, and to check
    the result afterwards: the names are never put into code."""
    delete = []
    allowed = False
    for r in rules:
        if not is_trigami_path(str(r.get("Program") or ""), exe):
            continue
        action = str(r.get("Action") or "").lower()
        if action == "block":
            delete.append(str(r.get("Name") or ""))
        elif action == "allow" and _norm(str(r.get("Program") or "")) == _norm(exe) and str(r.get("Enabled")).lower() == "true":
            prof = str(r.get("Profile") or "").lower()
            if not prof or "private" in prof or "any" in prof or "all" in prof:
                allowed = True
    return {"delete": list(dict.fromkeys(delete)), "add": not allowed}


def _ps_quote(text: str) -> str:
    """Single-quote a checked string for PowerShell (only `'` needs doubling once the bad characters are refused)."""
    return "'" + text.replace("'", "''") + "'"


def script_for(exe: str, port: int | None = None) -> str:
    """The elevated PowerShell code. It finds the rules itself (a Program that is our exe, or a trigami.exe in a folder named
    Trigami, on an inbound Block rule), removes them by rule Name, then adds the allow rule for the exe."""
    exe = check_exe(exe)
    extra = ""
    if port is not None:
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise FirewallError("the port must be a number from 1 to 65535")
        extra = f" -Protocol TCP -LocalPort {port}"
    return "\n".join([
        "$ErrorActionPreference = 'Stop'",
        f"$exe = {_ps_quote(exe)}",
        "$ok = $true",
        "function Mine([string]$p) {",
        "  try { $n = [IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($p)) } catch { return $false }",
        "  if ($n -ieq $exe) { return $true }",
        "  if ([IO.Path]::GetFileName($n) -ine 'trigami.exe') { return $false }",
        "  return (([IO.Path]::GetDirectoryName($n) -split '[\\\\/]') -icontains 'Trigami')",
        "}",
        "try {",
        "  Get-NetFirewallApplicationFilter | Where-Object { $_.Program -like '*trigami*' } | ForEach-Object {",
        "    if (Mine ([string]$_.Program)) {",
        "      $r = $_ | Get-NetFirewallRule",
        "      if ([string]$r.Direction -eq 'Inbound' -and [string]$r.Action -eq 'Block') {",
        "        try { Remove-NetFirewallRule -Name $r.Name } catch { $script:ok = $false }",
        "      }",
        "    }",
        "  }",
        f"  Get-NetFirewallRule -DisplayName {_ps_quote(RULE_NAME)} -ErrorAction SilentlyContinue | Where-Object {{",
        "    ([string](($_ | Get-NetFirewallApplicationFilter).Program)) -ieq $exe",
        "  } | ForEach-Object { try { Remove-NetFirewallRule -Name $_.Name } catch { $script:ok = $false } }",
        f"  New-NetFirewallRule -DisplayName {_ps_quote(RULE_NAME)} -Direction Inbound -Action Allow -Program $exe -Profile Private{extra} | Out-Null",
        "} catch { exit 4 }",
        "if ($ok) { exit 0 } else { exit 3 }",
        "",
    ])


def encoded_command(script: str) -> str:
    """PowerShell's -EncodedCommand form: base64 of the UTF-16LE text (so quotes and non-ASCII survive intact)."""
    enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    if len(enc) > MAX_ENCODED_CHARS:
        raise FirewallError("the firewall script is too long to pass on a command line")
    return enc


def _powershell() -> str:
    return str(Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")


_READ_SCRIPT = (
    "$ErrorActionPreference='Stop'; "
    "$out = @(Get-NetFirewallApplicationFilter | Where-Object { $_.Program -like '*trigami*' } | ForEach-Object { "
    "$r = $_ | Get-NetFirewallRule; [pscustomobject]@{Name=[string]$r.Name; Direction=[string]$r.Direction; Action=[string]$r.Action; "
    "Enabled=[string]$r.Enabled; Profile=[string]$r.Profile; Program=[string]$_.Program} } | Where-Object { $_.Direction -eq 'Inbound' }); "
    "ConvertTo-Json -InputObject $out -Compress"
)


def read_rules() -> list[dict]:
    """Inbound rules that name a trigami program (no administrator rights needed)."""
    p = subprocess.run([_powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand",
                        base64.b64encode(_READ_SCRIPT.encode("utf-16-le")).decode("ascii")],
                       capture_output=True, text=True, timeout=60, errors="replace",
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        raise FirewallError("could not read the firewall rules")
    text = (p.stdout or "").strip()
    data = json.loads(text) if text else []
    if isinstance(data, dict):
        data = [data]
    return [d for d in data if isinstance(d, dict)]


# ---- remembering what was done: once per exe path, version and port; a failed try may repeat once ------------------------
def _key(exe: str, version: str, port: int | None) -> str:
    return f"{_norm(exe)}|{version}|{port or 0}"


def _load(home: Path) -> dict:
    try:
        d = json.loads((Path(home) / STATE_FILE).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(home: Path, key: str, result: str, attempts: int) -> None:
    try:
        (Path(home) / STATE_FILE).write_text(json.dumps({"key": key, "result": result, "attempts": attempts}), encoding="utf-8")
    except OSError:
        pass


def ensure(home: Path, exe: str, version: str, *, port: int | None = None, read=read_rules, elevate=None) -> str:
    """Make sure the firewall lets the installed exe listen. Returns "ok" (nothing to do), "fixed", "declined", "failed" or
    "skipped". Asks Windows for administrator rights only when a change is needed. "fixed" is returned only when a second read
    shows the rules are right; a timeout or error is "failed", never "declined" or "fixed"."""
    if sys.platform != "win32":
        return "skipped"
    home = Path(home)
    key = _key(exe, version, port)
    state = _load(home)
    attempts = 0
    if state.get("key") == key:
        if state.get("result") in ("ok", "fixed", "declined") or int(state.get("attempts") or 0) >= MAX_ATTEMPTS:
            return "skipped"
        attempts = int(state.get("attempts") or 0)
    try:
        encoded = encoded_command(script_for(exe, port))
        changes = plan(read(), exe)
    except Exception:
        return "failed"
    if not changes["delete"] and not changes["add"]:
        _save(home, key, "ok", 0)
        return "ok"
    if elevate is None:
        from . import adminhelper
        elevate = adminhelper._elevate
    try:
        started, code, msg = elevate(_powershell(), ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                                     "-EncodedCommand", encoded])
    except Exception:
        started, code, msg = False, -1, "error"
    if not started:
        if "declined" in str(msg).lower():
            _save(home, key, "declined", attempts + 1)
            return "declined"
        _save(home, key, "failed", attempts + 1)
        return "failed"
    try:
        left = plan(read(), exe)
    except Exception:
        left = {"delete": ["?"], "add": True}
    if code == 0 and not left["delete"] and not left["add"]:
        _save(home, key, "fixed", 0)
        return "fixed"
    _save(home, key, "failed", attempts + 1)
    return "failed"
