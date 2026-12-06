"""The optional admin helper (build 38a, item 4d): Trigami's side.

The helper is a small Windows service (private/adminhelper/TrigamiAdminHelper.cs, Trigami Pro) that the person installs once from
Settings (one Windows prompt). It installs a FIXED list of tools for everyone on this PC (the allowlist is compiled into
the service, with pinned download URLs and SHA-256 hashes), and only when Trigami asks it to after the person clicked a
locked card ("admin.helper" in ui/broker.py NEVER_AUTO_RULES). This module only:

  * reports the status (installed, running, version, installed for this account),
  * starts the elevated install / remove step (one Windows prompt each),
  * sends a request over the service's named pipe. The request carries ONLY a package id and a nonce: never a path, a
    URL, an argument or a command. Anything not on ALLOWED_IDS is refused here before the pipe is touched.

Honest limits: the click is a user-experience gate, not a security boundary against other code running as the same
user. The real bounds are the allowlist plus hash pinning in the service, and the pipe: it is open only to the account
that installed the helper, and the service turns away restricted tokens, so a command running in Trigami's command
sandbox cannot use it.

Open core (2.0): installing the helper and asking it for an install (the pipe protocol) are Trigami Pro and live in the private
package `trigami_pro.adminhelper`; this public module keeps the status, the removal (an uninstall works on every edition) and the
elevation helper. Without the Pro package the helper is reported as a Pro feature and nothing is installed or asked.

Every outside effect (the sc.exe and whoami calls, file reads, the elevation, the pipe) is a field of `Deps`, so tests
use fakes and never touch the real machine.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

SERVICE_NAME = "TrigamiAdminHelper"
PIPE_PATH = r"\\.\pipe\TrigamiAdminHelper"
FOLDER = "Trigami Admin Helper"
EXE_NAME = "TrigamiAdminHelper.exe"
RULE = "admin.helper"
# The same four ids as private/adminhelper/allowlist.txt (a test keeps the two lists equal).
ALLOWED_IDS = ("Microsoft.DotNet.SDK.8", "OpenJS.NodeJS.LTS", "JRSoftware.InnoSetup", "Git.Git")

SETTINGS_LABEL = "Admin helper"
SETTINGS_HINT = ("Lets Trigami install a short list of tools for everyone on this PC after you click, without a Windows prompt each "
                 "time. Installing or removing it asks Windows once.")

PRO_ONLY = "The admin helper is a Pro feature. See Settings > About."
REQUEST_TIMEOUT_S = 35 * 60  # the .NET SDK is large; the service itself stops an install after 30 minutes
ELEVATE_TIMEOUT_S = 300.0

# Exit codes of `TrigamiAdminHelper.exe --install` and `--remove`, in plain words.
EXIT_TEXT = {
    2: "the helper program refused its arguments",
    3: "the step did not get administrator rights",
    4: "the helper program is not validly signed, so it was not installed",
    5: "this account could not be recorded as the helper's user",
    6: "the helper's folders could not be set up",
    7: "the service could not be registered or started",
    8: "some files could not be removed (close the helper's folder and try again)",
}



@dataclass
class Status:
    registered: bool = False  # Windows knows the service (sc.exe found it)
    installed: bool = False   # the service is registered and its Program Files folder is there
    running: bool = False
    version: str = ""
    mine: bool = False        # installed for the account that is running Trigami
    service_pid: int = 0
    detail: str = ""

    @property
    def ready(self) -> bool:
        return self.installed and self.running and self.mine

    def as_dict(self) -> dict:
        return {"installed": self.installed, "running": self.running, "version": self.version, "mine": self.mine,
                "ready": self.ready, "detail": self.detail, "ids": list(ALLOWED_IDS)}


@dataclass
class Result:
    ok: bool
    why: str = ""
    code: int | None = None
    restart: bool = False       # the installer finished but Windows wants a restart (exit 3010 / 1641)
    unreachable: bool = False   # the helper could not be reached at all: nothing was asked of it


# ---- the real outside world ---------------------------------------------------------------------------------------------
def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _system32(name: str) -> str:
    return str(Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32" / name)


def _run(argv: list[str], timeout: float = 20.0) -> tuple[int, str]:
    p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, creationflags=_no_window(),
                       stdin=subprocess.DEVNULL, errors="replace")
    return p.returncode, p.stdout or ""


def _read_text(path: str) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")[:400]
    except OSError:
        return None


def _program_files() -> str:
    return os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles") or r"C:\Program Files"


def _packaged() -> bool:
    try:
        from . import frozen
        return bool(frozen.is_frozen())
    except Exception:
        return False


def _own_exe() -> str:
    try:
        from . import frozen
        return frozen.executable_path()
    except Exception:
        return sys.executable


def _signer(path: str) -> str:
    """The subject of a VALID Authenticode signature on `path`, or "" (unsigned, invalid, or it could not be read)."""
    ps = _system32(r"WindowsPowerShell\v1.0\powershell.exe")
    script = ("$s = Get-AuthenticodeSignature -LiteralPath $env:TRIGAMI_SIG_PATH; "
              "if ($s.Status -eq 'Valid' -and $s.SignerCertificate) { $s.SignerCertificate.Subject }")
    try:
        p = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True,
                           timeout=30, creationflags=_no_window(), stdin=subprocess.DEVNULL, errors="replace",
                           env={**os.environ, "TRIGAMI_SIG_PATH": str(path)})
    except (OSError, subprocess.SubprocessError):
        return ""
    return (p.stdout or "").strip() if p.returncode == 0 else ""


def source_exe() -> str | None:
    """The helper program that ships with this install (`admin-helper\\TrigamiAdminHelper.exe` next to trigami.exe), or a
    development copy named by TRIGAMI_ADMIN_HELPER_EXE. The elevated install copies it into Program Files."""
    env = os.environ.get("TRIGAMI_ADMIN_HELPER_EXE")
    if env and Path(env).is_file() and not _packaged():  # a development copy: never in an installed build
        return str(Path(env).resolve())
    try:
        from . import frozen
        base = frozen.install_dir()
    except Exception:
        base = None
    if base is not None:
        p = Path(base) / "admin-helper" / EXE_NAME
        if p.is_file():
            return str(p)
    return None


def _elevate(exe: str, args: list[str], timeout: float = ELEVATE_TIMEOUT_S) -> tuple[bool, int, str]:
    """Run exe with args as administrator (ShellExecute "runas": one Windows prompt) and wait. (started, exit code, message)."""
    if sys.platform != "win32":
        return False, -1, "Windows only"
    import ctypes
    from ctypes import wintypes as w

    class SEI(ctypes.Structure):
        _fields_ = [("cbSize", w.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", w.HWND), ("lpVerb", w.LPCWSTR),
                    ("lpFile", w.LPCWSTR), ("lpParameters", w.LPCWSTR), ("lpDirectory", w.LPCWSTR), ("nShow", ctypes.c_int),
                    ("hInstApp", w.HINSTANCE), ("lpIDList", ctypes.c_void_p), ("lpClass", w.LPCWSTR), ("hkeyClass", w.HKEY),
                    ("dwHotKey", w.DWORD), ("hIcon", w.HANDLE), ("hProcess", w.HANDLE)]
    sei = SEI()
    sei.cbSize = ctypes.sizeof(SEI)
    sei.fMask = 0x40  # SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    sei.lpFile = exe
    sei.lpParameters = subprocess.list2cmdline(args)
    sei.lpDirectory = str(Path(exe).parent)
    sei.nShow = 0
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SEI)]
    k32 = ctypes.WinDLL("kernel32")
    k32.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    k32.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    k32.CloseHandle.argtypes = [w.HANDLE]
    if not shell32.ShellExecuteExW(ctypes.byref(sei)):
        err = ctypes.get_last_error()
        return False, -1, ("You declined the Windows prompt." if err == 1223 else f"Could not ask Windows for administrator rights (error {err}).")
    try:
        if k32.WaitForSingleObject(sei.hProcess, int(timeout * 1000)) != 0:
            return False, -1, "The administrator step did not finish in time."
        code = w.DWORD(0)
        k32.GetExitCodeProcess(sei.hProcess, ctypes.byref(code))
        return True, int(code.value), ""
    finally:
        k32.CloseHandle(sei.hProcess)


def _pipe_exchange(line: str, timeout: float, service_pid: int) -> tuple[str, str]:
    """Open the service's pipe, send one line, read one line: (reply, "") or ("", reason). The pipe code is part of Trigami Pro
    (trigami_pro.adminhelper); without it nothing is opened."""
    pro = _pro()
    if pro is None:
        return "", PRO_ONLY
    return pro.pipe_exchange(line, timeout, service_pid)


def _copy_private(src: str) -> tuple[str, Callable[[], None]]:
    """Copy `src` into a fresh private temp folder. Returns (the copy's path, a function that deletes the folder)."""
    import tempfile
    folder = tempfile.mkdtemp(prefix="trigami-helper-")
    try:
        dest = shutil.copy2(src, os.path.join(folder, os.path.basename(src)))
    except OSError:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return str(dest), lambda: shutil.rmtree(folder, ignore_errors=True)


@dataclass
class Deps:
    run: Callable[[list[str], float], tuple[int, str]] = _run
    read_text: Callable[[str], str | None] = _read_text
    program_files: Callable[[], str] = _program_files
    source_exe: Callable[[], str | None] = source_exe
    elevate: Callable[[str, list[str], float], tuple[bool, int, str]] = _elevate
    pipe: Callable[[str, float, int], tuple[str, str]] = _pipe_exchange
    nonce: Callable[[], str] = lambda: secrets.token_hex(16)
    environ: dict | None = None  # None: os.environ
    packaged: Callable[[], bool] = lambda: _packaged()
    signer: Callable[[str], str] = lambda path: _signer(path)
    copy_private: Callable[[str], tuple[str, Callable[[], None]]] = _copy_private
    is_file: Callable[[str], bool] = os.path.isfile


# ---- status --------------------------------------------------------------------------------------------------------------
def current_user_sid(deps: Deps) -> str:
    """The SID of the account running Trigami, from `whoami /user` (no shell, absolute path)."""
    try:
        code, out = deps.run([_system32("whoami.exe"), "/user", "/fo", "csv", "/nh"], 15.0)
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(r'"(S-1-[0-9-]+)"\s*$', out.strip())
    return m.group(1) if code == 0 and m else ""


def status(deps: Deps | None = None) -> Status:
    deps = deps or Deps()
    st = Status()
    try:
        code, out = deps.run([_system32("sc.exe"), "queryex", SERVICE_NAME], 15.0)
    except (OSError, subprocess.SubprocessError) as e:
        st.detail = f"could not ask Windows about the service ({type(e).__name__})"
        return st
    if code != 0:
        st.detail = "not installed"
        return st
    st.registered = True
    folder = str(Path(deps.program_files()) / FOLDER)
    st.installed = deps.read_text(str(Path(folder) / "version.txt")) is not None
    m = re.search(r"STATE\s*:\s*\d+\s+(\w+)", out)
    st.running = bool(m and m.group(1).upper() == "RUNNING")
    p = re.search(r"PID\s*:\s*(\d+)", out)
    st.service_pid = int(p.group(1)) if p else 0
    st.version = (deps.read_text(str(Path(folder) / "version.txt")) or "").strip()[:20]
    recorded = (deps.read_text(str(Path(folder) / "installer-sid.txt")) or "").strip()
    me = current_user_sid(deps)
    st.mine = bool(recorded and me and recorded.lower() == me.lower())
    if not st.installed:
        st.detail = "the service exists but its folder is missing"
    elif not st.running:
        st.detail = "installed, not running"
    elif not st.mine:
        st.detail = "installed for another Windows account"
    else:
        st.detail = "installed and ready"
    return st


def usable_for(pid: str, deps: Deps | None = None) -> bool:
    """True when the helper is ready for this account and this package id is on its list (never without Trigami Pro)."""
    if pid not in ALLOWED_IDS or _pro() is None:
        return False
    try:
        return status(deps).ready
    except Exception:
        return False


# ---- install / remove (one Windows prompt each) --------------------------------------------------------------------------
def _step(args: list[str], deps: Deps, exe: str | None) -> tuple[bool, str]:
    if not exe:
        return False, "The helper program is not part of this install."
    ok, code, msg = deps.elevate(exe, args, ELEVATE_TIMEOUT_S)
    if not ok:
        return False, msg
    if code == 0:
        return True, ""
    return False, EXIT_TEXT.get(code, f"the administrator step failed (code {code})")


def _pro():
    """trigami_pro.adminhelper, or None (this copy runs as Free)."""
    from . import pro_hook
    return pro_hook.module("adminhelper")


def _pro_off() -> str:
    """The administrator helper is a Pro feature (docs/LICENSING.md). Only setting it up and asking it for an install
    are gated; removing it never is, and nothing about the confirm cards changes."""
    from . import licensing
    if _pro() is None:
        return licensing.why_not("admin_helper") or PRO_ONLY
    return "" if licensing.allows("admin_helper") else licensing.why_not("admin_helper")


def pro_available() -> bool:
    """True when this copy includes the Pro half (the page shows the row as a Pro feature otherwise)."""
    return _pro() is not None


def install(deps: Deps | None = None) -> tuple[bool, str]:
    off = _pro_off()
    if off:
        return False, off
    return _pro().install(deps or Deps())


def _run_staged(args: list[str], deps: Deps, exe: str) -> tuple[bool, str]:
    """Copy the program to a private temp folder, check the signature of the COPY (when packaged), elevate the copy, and
    delete the folder. The per-user program folder is writable by this account, so a check on the original would leave a
    window between the check and the elevated start; the copy has no such window."""
    try:
        copy, cleanup = deps.copy_private(exe)
    except OSError:
        return False, "Could not prepare the helper program."
    try:
        if deps.packaged():
            # Check it is signed by the same publisher as trigami.exe itself, before asking Windows to run it as
            # administrator. (A swapped file would also show an unknown publisher in the prompt; this refuses first.)
            # The installed trigami.exe, not sys.executable: in a onefile build that is the unpacked inner program,
            # which is not signed separately (found in the build-38 QA).
            mine, theirs = deps.signer(_own_exe()), deps.signer(copy)
            if not mine or mine != theirs:
                return False, "The helper program is not signed by Trigami's publisher, so it was not installed."
        return _step(args, deps, copy)
    finally:
        cleanup()


def remove(deps: Deps | None = None) -> tuple[bool, str]:
    deps = deps or Deps()
    # The copy in Program Files is writable only by administrators, so it is the source. It runs from a staged private
    # copy (checked like an install when packaged): a program started from that folder cannot delete its own file,
    # and the build-38 QA found the folder left behind when it ran in place.
    installed = str(Path(deps.program_files()) / FOLDER / EXE_NAME)
    exe = installed if deps.is_file(installed) else deps.source_exe()
    if not exe:
        return _step(["--remove"], deps, None)
    return _run_staged(["--remove"], deps, exe)


# ---- one request ---------------------------------------------------------------------------------------------------------
def request(pid: str, deps: Deps | None = None, timeout: float = REQUEST_TIMEOUT_S) -> Result:
    """Ask the helper to install `pid`. Only the id and a nonce go over the pipe (trigami_pro.adminhelper)."""
    off = _pro_off()
    if off:
        return Result(False, off, unreachable=True)
    return _pro().request(pid, deps or Deps(), timeout)


def parse_reply(reply: str) -> Result:
    pro = _pro()
    if pro is None:
        return Result(False, PRO_ONLY, unreachable=True)
    return pro.parse_reply(reply)
