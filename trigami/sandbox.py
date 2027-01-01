"""OS sandbox for the shell tool (ARCHITECTURE 1.23).

The shell, and everything it starts, can run inside a confinement the operating system enforces,
so a command that gets past Trigami's text rules still cannot touch what the system refuses.

Windows: the command runs under a restricted copy of the user's own token. Windows then checks every
file access twice, once for the user and once for a short list of restricting SIDs: a random SID of the
project (made once, kept in the grants record), Users, Everyone, RESTRICTED and the logon session. Both
checks must pass, so:

  * writes outside the folders we grant (the workspace, the other rw roots and a temp folder of our own)
    fail, because only those folders carry an entry for the project's SID (or are world-writable);
  * reads of the user profile (~/.ssh, browser profiles, credential stores, other projects) fail, because
    those ACLs name only the user, Administrators and SYSTEM;
  * another project's granted folders mean nothing to this project's SID;
  * every privilege except change-notify is dropped.

The command runs on a desktop of its own (CreateDesktop on the user's window station, with an access list
naming only the user, SYSTEM and the project's SID) and the user's real desktop and the Trigami process
carry a DENY entry for the project's SID, so it cannot read or drive the user's windows or read the
harness's memory. It is started by a small helper process with a hidden console of its own, so it never
shares the harness's console. It is put in a Job object that kills the whole tree when the handle closes
and blocks clipboard, system-parameter and logoff calls. Everything is ctypes plus icacls.exe.

Folder grants are real ACL entries for the project's SID, recorded in <config home>/sandbox_grants.json
and removed after IDLE_REVOKE_SECONDS without a command, at exit, and (for a crashed run) at the next
start (`sweep`). The config home is never granted. A junction or link is never granted or hidden through.

Linux: bubblewrap (read-only root, hidden home folder, /tmp, /run and on WSL /mnt, granted folders bound
back, secret-named files covered, no network namespace access when web access is limited).

macOS (Seatbelt) is not built yet: `availability()` says so and the callers show it. Nothing here ever
falls back to running unsandboxed.

Known limits (also in ARCHITECTURE 1.23):
  * Only the shell is confined. read_file, write_file and fetch_url run in the harness process and MCP
    servers are separate processes, so those stay under policy rules only.
  * Network is NOT blocked on Windows (a restricted token cannot block sockets and a firewall rule cannot
    single it out; see 1.23 for the tests). It is blocked on Linux when web access is not "allow all".
  * The user registry (HKCU) and folders every Windows user can read are readable; other programs of the
    same user keep the default access that the logon session SID grants (memory read, terminate).
  * A secret-named file created after the grant is not hidden until the next run.
  * A program installed under the user profile is invisible until its folder is granted read-only; PATH
    entries under the profile are granted automatically.
"""

from __future__ import annotations

import atexit
import json
import os
import re
import secrets
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

from .fsutil import read_json, write_atomic

IS_WINDOWS = sys.platform == "win32"

# Secret-looking names in a granted folder get hidden (existing files only).
_SECRET_NAMES = {"id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", ".netrc", ".npmrc", ".pypirc",
                 "credentials", "credentials.json", "secrets.json", "token.json"}
_SECRET_SUFFIXES = (".pem", ".key", ".pfx", ".p12", ".ppk", ".kdbx")
_SKIP_DIRS = {"node_modules", ".git", ".venv", "venv", "__pycache__", ".tox", "site-packages"}
_SCAN_DEPTH = 4
_SCAN_LIMIT = 20000
# Job UI limits: USER handles of processes outside the job (0x1), desktops (0x40), read and write clipboard
# (0x2, 0x4), system parameters (0x8), global atoms (0x20), ExitWindows (0x80).
_JOB_UI = 0x1 | 0x40 | 0x2 | 0x4 | 0x8 | 0x20 | 0x80
MAX_CAPTURE = 4_000_000  # bytes kept per stream

# The project's own restricting SID is a random logon-session-style SID kept in the grants record (a restricting
# SID need not be a group the user belongs to). A folder is open to the sandbox only if its ACL names it, or
# names Users or Everyone (see restricting_sids for why those stay).
IDLE_REVOKE_SECONDS = 90  # grants are removed this long after the last command (and on exit, and at next start)
_REPARSE = 0x400


class SandboxError(Exception):
    """The sandbox could not be set up. The command was NOT run."""


@dataclass
class Result:
    returncode: int
    stdout: bytes = b""
    stderr: bytes = b""
    timed_out: bool = False


@dataclass(frozen=True)
class Availability:
    ok: bool
    platform: str
    reason: str = ""


def availability() -> Availability:
    if IS_WINDOWS:
        try:
            _win_api()
        except Exception as exc:
            return Availability(False, "windows", f"the Windows security API could not be loaded ({type(exc).__name__})")
        return Availability(True, "windows", "Windows restricted token with a Job object")
    if sys.platform.startswith("linux"):
        return _linux_availability()
    name = "macOS" if sys.platform == "darwin" else "Linux" if sys.platform.startswith("linux") else sys.platform
    return Availability(False, name.lower(), f"The OS sandbox is not available on {name} yet. "
                        "Turn it off in Settings, Safety to run commands without it.")


def is_secret_name(name: str) -> bool:
    low = name.lower()
    if low == ".env" or (low.startswith(".env.") and not low.endswith((".example", ".sample", ".template"))):
        return True
    return low in _SECRET_NAMES or low.endswith(_SECRET_SUFFIXES)


def find_secret_files(root: Path) -> list[Path]:
    """Existing secret-looking files under a granted folder (bounded depth and count)."""
    found: list[Path] = []
    seen = 0
    stack = [(Path(root), 0)]
    while stack:
        d, depth = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    seen += 1
                    if seen > _SCAN_LIMIT:
                        return found
                    try:
                        if is_reparse_point(e.path) or e.is_symlink():
                            continue  # a junction could lead out of the granted folder
                        if e.is_dir(follow_symlinks=False):
                            if depth < _SCAN_DEPTH and e.name.lower() not in _SKIP_DIRS:
                                stack.append((Path(e.path), depth + 1))
                        elif is_secret_name(e.name):
                            found.append(Path(e.path))
                    except OSError:
                        continue
        except OSError:
            continue
    return found


# ---- grants record ------------------------------------------------------------------------------
# <config home>/sandbox_grants.json, version 2:
#   {"version": 2, "projects": {<key>: {"sid": <the project's restricting SID>, "pids": [<harness pids using it>],
#                                       "paths": {<path>: "rw" | "ro" | "list"}, "denied": [<hidden files>]}}}
# Written before an ACL is changed, so a crash part way is still revocable. A record with no live pid is
# stale: the next Trigami start removes its ACL entries (`sweep`).
def _grants_path(home: Path) -> Path:
    return Path(home) / "sandbox_grants.json"


_lock = threading.RLock()


def _empty() -> dict:
    return {"version": 2, "projects": {}}


def _load_grants(home: Path) -> dict:
    data = read_json(_grants_path(home), expect=dict)
    if data is None:
        return _empty()
    if data.get("version") == 2 and isinstance(data.get("projects"), dict):
        return data
    # phase 1 format: {<sid>: {key, paths, denied}}. Kept as a stale project so sweep() removes its entries.
    projects = {}
    for sid, mine in data.items():
        if isinstance(mine, dict):
            projects[f"old-{sid}"] = {"sid": sid, "pids": [], "paths": mine.get("paths", {}),
                                      "denied": mine.get("denied", [])}
    return {"version": 2, "projects": projects}


def _save_grants(home: Path, data: dict) -> None:
    # written whole, then swapped in: a crash cannot leave half a record (build 37)
    write_atomic(_grants_path(home), json.dumps(data, indent=1), mode=None, newline=None)


def _new_sid() -> str:
    # A logon-session-style SID (S-1-5-5-<x>-<y>) with large random parts. Of the SIDs nothing on the computer
    # owns, this style is accepted both by icacls (in an ACL) and by CreateRestrictedToken (as a restricting SID);
    # domain-style SIDs are refused by icacls and capability or package SIDs by CreateRestrictedToken.
    return "S-1-5-5-" + "-".join(str(secrets.randbelow(2**31) + 2**31) for _ in range(2))


def project_sid(home: Path, key: str) -> str:
    """The restricting SID of one project: random, made once, kept in the grants record. A grant made for
    project A therefore means nothing to a command confined for project B."""
    with _lock:
        rec = _load_grants(home)
        proj = rec["projects"].setdefault(key, {"sid": "", "pids": [], "paths": {}, "denied": []})
        if not proj.get("sid"):
            proj["sid"] = _new_sid()
            _save_grants(home, rec)
        return proj["sid"]


def guard_sid(home: Path, key: str) -> str:
    """The project's second SID (build 36): only a command that runs without a click carries it, and the files other
    programs run by themselves (protect.py) carry a deny entry for it, so such a command cannot change them."""
    with _lock:
        rec = _load_grants(home)
        proj = rec["projects"].setdefault(key, {"sid": "", "pids": [], "paths": {}, "denied": []})
        if not proj.get("guard_sid"):
            proj["guard_sid"] = _new_sid()
            _save_grants(home, rec)
        return proj["guard_sid"]


def _pid_alive(pid: int) -> bool:
    if pid == os.getpid():
        return True
    if not IS_WINDOWS:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong(0)
    ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
    k32.CloseHandle(h)
    return bool(ok) and code.value == 259  # STILL_ACTIVE


def is_reparse_point(path) -> bool:
    """A junction or symlink (or any reparse point). The sandbox never grants or hides through one."""
    try:
        return bool(os.lstat(path).st_file_attributes & _REPARSE)
    except (OSError, AttributeError):
        return False


# ---- Windows ------------------------------------------------------------------------------------
_api = None


def _win_api():
    """Load and describe every Windows call once."""
    global _api
    if _api is not None:
        return _api
    import ctypes
    from ctypes import wintypes as w

    class SID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", w.DWORD)]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [("cb", w.DWORD), ("lpReserved", w.LPWSTR), ("lpDesktop", w.LPWSTR), ("lpTitle", w.LPWSTR),
                    ("dwX", w.DWORD), ("dwY", w.DWORD), ("dwXSize", w.DWORD), ("dwYSize", w.DWORD),
                    ("dwXCountChars", w.DWORD), ("dwYCountChars", w.DWORD), ("dwFillAttribute", w.DWORD),
                    ("dwFlags", w.DWORD), ("wShowWindow", w.WORD), ("cbReserved2", w.WORD),
                    ("lpReserved2", ctypes.c_void_p), ("hStdInput", w.HANDLE), ("hStdOutput", w.HANDLE),
                    ("hStdError", w.HANDLE)]

    class STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", w.HANDLE), ("hThread", w.HANDLE), ("dwProcessId", w.DWORD), ("dwThreadId", w.DWORD)]

    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("nLength", w.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", w.BOOL)]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob")]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", w.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION), ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    class JOBOBJECT_BASIC_UI_RESTRICTIONS(ctypes.Structure):
        _fields_ = [("UIRestrictionsClass", w.DWORD)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)

    k32.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.c_size_t)]
    k32.InitializeProcThreadAttributeList.restype = w.BOOL
    k32.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, w.DWORD, ctypes.c_size_t, ctypes.c_void_p,
                                              ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
    k32.UpdateProcThreadAttribute.restype = w.BOOL
    k32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    k32.CreatePipe.argtypes = [ctypes.POINTER(w.HANDLE), ctypes.POINTER(w.HANDLE), ctypes.POINTER(SECURITY_ATTRIBUTES), w.DWORD]
    k32.CreatePipe.restype = w.BOOL
    k32.SetHandleInformation.argtypes = [w.HANDLE, w.DWORD, w.DWORD]
    k32.CloseHandle.argtypes = [w.HANDLE]
    k32.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
    k32.CreateFileW.restype = w.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, w.LPCWSTR]
    k32.CreateJobObjectW.restype = w.HANDLE
    k32.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    k32.SetInformationJobObject.restype = w.BOOL
    k32.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    k32.AssignProcessToJobObject.restype = w.BOOL
    k32.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
    k32.TerminateProcess.argtypes = [w.HANDLE, w.UINT]
    k32.ResumeThread.argtypes = [w.HANDLE]
    k32.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    k32.WaitForSingleObject.restype = w.DWORD
    k32.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    k32.GetCurrentProcess.restype = w.HANDLE
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    k32.LocalFree.restype = ctypes.c_void_p
    advapi.ConvertStringSidToSidW.argtypes = [w.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    advapi.ConvertStringSidToSidW.restype = w.BOOL
    advapi.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
    advapi.OpenProcessToken.restype = w.BOOL
    advapi.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]
    advapi.GetTokenInformation.restype = w.BOOL
    advapi.CreateRestrictedToken.argtypes = [w.HANDLE, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, ctypes.c_void_p,
                                             w.DWORD, ctypes.c_void_p, ctypes.POINTER(w.HANDLE)]
    advapi.CreateRestrictedToken.restype = w.BOOL
    advapi.SetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    advapi.SetTokenInformation.restype = w.BOOL
    advapi.GetLengthSid.argtypes = [ctypes.c_void_p]
    advapi.GetLengthSid.restype = w.DWORD
    advapi.AddAccessAllowedAce.argtypes = [ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.c_void_p]
    advapi.AddAccessAllowedAce.restype = w.BOOL
    advapi.CreateProcessAsUserW.argtypes = [w.HANDLE, w.LPCWSTR, w.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, w.BOOL,
                                            w.DWORD, ctypes.c_void_p, w.LPCWSTR, ctypes.c_void_p,
                                            ctypes.POINTER(PROCESS_INFORMATION)]
    advapi.CreateProcessAsUserW.restype = w.BOOL
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.CreateDesktopW.argtypes = [w.LPCWSTR, w.LPCWSTR, ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.c_void_p]
    user32.CreateDesktopW.restype = ctypes.c_void_p
    user32.CloseDesktop.argtypes = [ctypes.c_void_p]
    user32.OpenDesktopW.argtypes = [w.LPCWSTR, w.DWORD, w.BOOL, w.DWORD]
    user32.OpenDesktopW.restype = ctypes.c_void_p
    user32.OpenWindowStationW.argtypes = [w.LPCWSTR, w.BOOL, w.DWORD]
    user32.OpenWindowStationW.restype = ctypes.c_void_p
    user32.CloseWindowStation.argtypes = [ctypes.c_void_p]
    user32.GetUserObjectSecurity.argtypes = [ctypes.c_void_p, ctypes.POINTER(w.DWORD), ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]
    user32.GetUserObjectSecurity.restype = w.BOOL
    user32.SetUserObjectSecurity.restype = w.BOOL
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = w.BOOL
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [w.LPCWSTR, w.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = w.BOOL
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    advapi.ConvertSidToStringSidW.restype = w.BOOL

    class Api:  # a plain namespace
        pass

    a = Api()
    a.ctypes, a.w = ctypes, w
    a.k32, a.advapi, a.user32 = k32, advapi, user32
    a.SID_AND_ATTRIBUTES = SID_AND_ATTRIBUTES
    a.STARTUPINFOEXW, a.PROCESS_INFORMATION, a.SECURITY_ATTRIBUTES = STARTUPINFOEXW, PROCESS_INFORMATION, SECURITY_ATTRIBUTES
    a.JOBOBJECT_EXTENDED_LIMIT_INFORMATION, a.JOBOBJECT_BASIC_UI_RESTRICTIONS = (
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOBOBJECT_BASIC_UI_RESTRICTIONS)
    _api = a
    return a


def _system_exe(name: str) -> str:
    return os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", name)


def _icacls(*args: str) -> tuple[int, str]:
    import subprocess
    try:
        p = subprocess.run([_system_exe("icacls.exe"), *args], capture_output=True, stdin=subprocess.DEVNULL,
                           timeout=300, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise SandboxError("changing folder access took too long; the command was not run") from None
    return p.returncode, (p.stdout + p.stderr).decode("mbcs", "replace")


def _names_sid(acl_text: str, sid_str: str) -> bool:
    """Does an `icacls path` listing mention this SID (icacls prints RESTRICTED by name)?"""
    low = acl_text.lower()
    if sid_str.lower() in low:
        return True
    parts = sid_str.split("-")  # icacls prints S-1-5-5-<x>-<y> as NT AUTHORITY\\LogonSessionId_<x>_<y>
    return len(parts) == 6 and parts[:4] == ["S", "1", "5", "5"] and f"logonsessionid_{parts[4]}_{parts[5]}" in low


def _has_ace_fast(path: Path, sid_str: str) -> bool:
    """Build 81: True only when the folder's own access list (read in this process, no icacls) has an entry for the SID. Any
    other outcome (no entry, an error, not Windows) is False and the caller asks icacls, so a wrong "no" can never happen
    and the answer for a yes is the same one icacls gives. Each sandboxed command checked about 20 paths through icacls (about
    16 ms each, more on a profile whose folders hold many old entries)."""
    if not IS_WINDOWS:
        return False
    try:
        return f";;;{sid_str})".lower() in _dacl_sddl(path).lower()
    except Exception:
        return False


def _has_ace(path: Path, sid_str: str) -> bool:
    if _has_ace_fast(path, sid_str):
        return True
    rc, out = _icacls(str(path))
    return rc == 0 and _names_sid(out, sid_str)


def _grant(path: Path, sid_str: str, mode: str) -> None:
    perm = "M" if mode == "rw" else "RX"
    flags = "(OI)(CI)" if path.is_dir() else ""
    rc, out = _icacls(str(path), "/grant:r", f"*{sid_str}:{flags}({perm})")
    if rc != 0:
        if "access is denied" in out.lower():
            # Build 33: the usual cause in plain words. Changing a folder's permissions needs its owner (or an
            # administrator), and a folder made by an administrator's window is not owned by this account.
            raise SandboxError(f"could not set up the sandbox for {path}: this Windows account does not own that folder "
                               "(an administrator's window probably made it), so its permissions cannot be changed. "
                               "Use a project folder you made yourself, for example one inside your user folder")
        raise SandboxError(f"could not grant the sandbox access to {path}: {out.strip()[:200]}")


_LIST_MASK = "0x1200a9"  # read + execute on the folder itself (list names, traverse): what icacls calls (RX)


def _dacl_sddl(path: Path) -> str:
    a = _win_api()
    c, w = a.ctypes, a.w
    a.advapi.GetFileSecurityW.argtypes = [w.LPCWSTR, w.DWORD, c.c_void_p, w.DWORD, c.POINTER(w.DWORD)]
    need = w.DWORD(0)
    a.advapi.GetFileSecurityW(str(path), 4, None, 0, c.byref(need))
    buf = c.create_string_buffer(max(need.value, 1))
    if not a.advapi.GetFileSecurityW(str(path), 4, buf, need, c.byref(need)):
        raise SandboxError(f"could not read the access list of {path} (Windows error {c.get_last_error()})")
    out = c.c_void_p()
    if not a.advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(buf, 1, 4, c.byref(out), None):
        raise SandboxError("could not read an access list")
    try:
        return c.wstring_at(out.value)
    finally:
        a.k32.LocalFree(out)


def _set_dacl_sddl(path: Path, sddl: str) -> None:
    a = _win_api()
    c, w = a.ctypes, a.w
    a.advapi.SetFileSecurityW.argtypes = [w.LPCWSTR, w.DWORD, c.c_void_p]
    psd = _sd_from_sddl(sddl)
    try:
        if not a.advapi.SetFileSecurityW(str(path), 4, psd):
            raise SandboxError(f"could not change the access list of {path} (Windows error {c.get_last_error()})")
    finally:
        a.k32.LocalFree(psd)


_ACE = re.compile(r"\(([^()]*)\)")


def edit_list_ace(sddl: str, sid_str: str, add: bool) -> str:
    """The folder's DACL (as SDDL) with the sandbox's list-only entry added (before the inherited entries, so the order stays
    canonical) or removed. Raises ValueError for a DACL this does not understand (a conditional entry, no DACL)."""
    if not sddl.startswith("D:"):
        raise ValueError("no DACL")
    first = sddl.find("(")
    head, body = (sddl[2:], "") if first < 0 else (sddl[2:first], sddl[first:])
    if "NO_ACCESS_CONTROL" in head:
        raise ValueError("a null DACL")  # build 62 review L3: adding one entry would close a folder open to everyone; icacls handles it
    if "S:" in body or "((" in body or _ACE.sub("", body):
        raise ValueError("an access list this does not edit")  # a SACL or a conditional entry: leave it to icacls
    aces = [m.group(1) for m in _ACE.finditer(body)]
    mine = f"A;;{_LIST_MASK};;;{sid_str}"
    if add:
        if mine in aces:
            return sddl
        at = next((i for i, x in enumerate(aces) if "ID" in (x.split(";")[1:2] or [""])[0]), len(aces))
        aces.insert(at, mine)
    else:
        # grants only, like icacls /remove:g (review L3): a deny entry for the SID stays
        aces = [x for x in aces if not (x.startswith("A;") and x.endswith(";;;" + sid_str) and "ID" not in (x.split(";")[1:2] or [""])[0])]
    return "D:" + head + "".join(f"({x})" for x in aces)


def _list_ace(path: Path, sid_str: str, add: bool) -> bool:
    """Add or remove the folder-only list entry for the sandbox SID on one folder WITHOUT Windows walking the folder's
    children (build 62): icacls (SetNamedSecurityInfo) re-applies inheritance to every file below, which took about 3
    minutes on a user profile; SetFileSecurity changes only this folder's own list, and this entry is not inherited
    anyway. Falls back to icacls when the list is not in a shape this edits. True when the change is in place."""
    try:
        old = _dacl_sddl(path)
        new = edit_list_ace(old, sid_str, add)
        if new != old:
            _set_dacl_sddl(path, new)
        return True
    except (SandboxError, ValueError, OSError):
        pass
    if add:
        rc, _o = _icacls(str(path), "/grant", f"*{sid_str}:(RX)")
    else:
        rc, _o = _icacls(str(path), "/remove:g", f"*{sid_str}")
    return rc == 0


def _hide_file(path: Path, sid_str: str) -> bool:
    """Take the sandbox's access to one file away: cut inheritance (the entries are copied) and remove
    the sandbox SID's entry. A deny entry would not do: the folder's inherited allow still wins."""
    rc, _out = _icacls(str(path), "/inheritance:d")
    if rc != 0:
        return False
    rc, _out = _icacls(str(path), "/remove:g", f"*{sid_str}")
    return rc == 0


def too_broad(p: Path) -> str:
    """Why a folder must never be opened to the sandbox, or ''. Whole drives, the profile and its parents,
    the per-user data folders, and the system folders."""
    if len(p.parts) <= 1:
        return "a whole drive"
    n = os.path.normcase(str(p))
    names = {"your user profile": os.environ.get("USERPROFILE"), "the AppData folder": os.environ.get("APPDATA"),
             "the Local AppData folder": os.environ.get("LOCALAPPDATA"), "the Windows folder": os.environ.get("SystemRoot"),
             "Program Files": os.environ.get("ProgramFiles"), "Program Files (x86)": os.environ.get("ProgramFiles(x86)"),
             "ProgramData": os.environ.get("ProgramData")}
    for label, v in names.items():
        if not v:
            continue
        vn = os.path.normcase(str(Path(v)))
        if n == vn or vn.startswith(n + os.sep):  # the folder itself, or a parent of it
            return label if n == vn else f"a parent of {label}"
    prof = os.environ.get("USERPROFILE")
    if prof:
        pn = os.path.normcase(str(Path(prof)))
        for sub in (".ssh", ".aws", ".azure", ".gnupg", "appdata" + os.sep + "roaming", "appdata" + os.sep + "local"):
            if n == pn + os.sep + sub or n.startswith(pn + os.sep + sub + os.sep) and sub in (".ssh", ".aws", ".azure", ".gnupg"):
                return "a folder of credentials or per-user program data"
    return ""


def prepare_grants(home: Path, key: str, sid_str: str, rw: list[Path], ro: list[Path],
                   tools: list[Path] | tuple = ()) -> list[str]:
    """Make sure the project's SID can use the given folders. Returns notes about anything skipped.
    `tools` are tool folders (piece 5): read and execute only, recorded and revoked like the others, scanned
    for secret files like the others, and a folder that cannot be opened is a note, not a failure of the command."""
    notes: list[str] = []
    home_r = os.path.normcase(str(Path(home).resolve()))
    from . import pyhook
    hook = [os.path.normcase(str(f)) for f in pyhook.folders()]
    with _lock:
        rec = _load_grants(home)
        mine = rec["projects"].setdefault(key, {"sid": sid_str, "pids": [], "paths": {}, "denied": []})
        mine["sid"] = sid_str
        granted: list[Path] = []
        for mode, paths in (("rw", rw), ("ro", ro), ("ro", tools)):
            is_tool = paths is tools and bool(tools)
            for p in paths:
                try:
                    p = Path(p).resolve()  # the real folder: a junction or link is followed here, once, and judged as what it is
                except OSError:
                    continue
                n = os.path.normcase(str(p))
                if not p.exists():
                    continue
                if is_reparse_point(p):
                    notes.append(f"{p} is a link, so it was not opened to the sandbox")
                    continue
                if n == home_r or home_r.startswith(n + os.sep) or n.startswith(home_r + os.sep):
                    notes.append(f"{p} holds the Trigami settings folder, so it was not opened to the sandbox")
                    continue
                broad = too_broad(p)
                if broad:
                    notes.append(f"{p} is {broad}, so it was not opened to the sandbox")
                    continue
                if mode == "rw" and any(n == h or n.startswith(h + os.sep) or h.startswith(n + os.sep) for h in hook):
                    notes.append(f"{p} holds Trigami's Python helper, so it was not opened to the sandbox for writing")
                    continue
                if not (mine["paths"].get(str(p)) == mode and _has_ace(p, sid_str)):
                    mine["paths"][str(p)] = mode  # recorded first, so a failure part way is still revocable
                    _save_grants(home, rec)
                    try:
                        _grant(p, sid_str, mode)
                    except SandboxError as exc:
                        if not is_tool:
                            raise
                        notes.append(f"{p} could not be opened for reading ({str(exc)[:80]}), so programs there may not start")
                        continue
                granted.append(p)
                # A program finds a folder through its parent, which needs the right to list each
                # ancestor (names only; no inheritance, so nothing inside the ancestor is opened).
                if _GRANT_ANCESTORS:
                    for anc in p.parents:
                        if len(anc.parts) <= 1:
                            continue
                        have = mine["paths"].get(str(anc))
                        if have is not None and (have != "list" or _has_ace(anc, sid_str)):
                            continue  # a folder granted in full, or a list entry still in place (they stand across idle releases)
                        mine["paths"][str(anc)] = "list"
                        _save_grants(home, rec)
                        if not _list_ace(anc, sid_str, True):  # build 62: no walk over the folder's children
                            del mine["paths"][str(anc)]
        for p in granted:
            if not p.is_dir():
                continue
            for f in find_secret_files(p):
                if _has_ace(f, sid_str) and _hide_file(f, sid_str) and str(f) not in mine["denied"]:
                    mine["denied"].append(str(f))
        _save_grants(home, rec)
    return notes


_GRANT_ANCESTORS = True
# What a guarded run may not do to a protected path: write or append data, add files or folders, write attributes or
# extended attributes, delete or rename it, or change its permissions or owner. The rights are named one by one: W
# carries SYNCHRONIZE, and a deny of that blocks reads too. Inside a protected folder, delete (D) is denied for the
# folder itself only: a DELETE deny on a program file stops Windows from starting it (an embedded Python, found
# in testing), and without the right to add files a deleted file cannot be replaced, only lost. Git's and the editors' own
# folders hold no program the command has to start, and losing a file there (.git/config, .git/HEAD) matters, so delete is
# denied for everything in them too (build 127): DE, the delete right alone, since a deny of D also stops them being read.
_GUARD_DENY = "(WD,AD,WEA,WA,D,DC,WDAC,WO)"
_GUARD_DENY_TREE = "(OI)(CI)(WD,AD,WEA,WA,DC,WDAC,WO) (D)"
_GUARD_DENY_KEPT_TREE = "(OI)(CI)(WD,AD,WEA,WA,DE,DC,WDAC,WO) (D)"
_KEPT_FOLDERS = frozenset({".git", ".hg", ".githooks", ".husky", ".vscode", ".idea", ".devcontainer", ".fleet", ".zed", ".vs",
                           ".cursor", ".claude"})


def prepare_guard(home: Path, key: str, gsid: str, root: Path, paths: list[Path]) -> None:
    """Deny the guard SID writes to each protected path and new folders at the top of the project. Fails closed: a
    protected path that is a link, or that cannot be changed, raises SandboxError and the command is not run."""
    root = Path(root).resolve()
    with _lock:
        rec = _load_grants(home)
        mine = rec["projects"].setdefault(key, {"sid": "", "pids": [], "paths": {}, "denied": []})
        mine["guard_sid"] = gsid
        guarded = mine.setdefault("guard", {})
        # The top folder only: no new folder there (.git, .vscode), and no delete-child right that could remove a
        # protected file despite its own deny. The same delete-child deny on the folder holding each protected item.
        wanted: list[tuple[Path, str]] = [(root, "(AD,DC)")]
        for p in paths:
            p = Path(p)
            if is_reparse_point(p):
                raise SandboxError(f"{p.name} in the project is a link, so it cannot be protected; the command was not run")
            try:
                real = p.resolve()
                real.relative_to(root)
            except (OSError, ValueError, RuntimeError):
                raise SandboxError(f"{p} could not be protected; the command was not run") from None
            tree = _GUARD_DENY_KEPT_TREE if real.name.lower() in _KEPT_FOLDERS else _GUARD_DENY_TREE
            wanted.append((real, tree if real.is_dir() else _GUARD_DENY))
            if real.parent != root and all(w[0] != real.parent for w in wanted):
                wanted.append((real.parent, "(DC)"))
        for p, rights in wanted:
            if not p.exists():
                continue
            if guarded.get(str(p)) == rights and _has_ace(p, gsid):
                continue
            guarded[str(p)] = rights  # recorded first, so a failure part way is still revocable
            _save_grants(home, rec)
            _icacls(str(p), "/remove:d", f"*{gsid}")  # an older entry with other rights must not stay beside the new one
            rc, out = _icacls(str(p), "/deny", *(f"*{gsid}:{r}" for r in rights.split()))
            if rc != 0:
                raise SandboxError(f"could not protect {p.name} in the project ({out.strip()[:120]}); the command was not run")
        _save_grants(home, rec)


def _revoke_project(mine: dict, keep_standing: bool = False) -> int:
    """Take back the project's grants. `keep_standing` (build 37; the idle release, the exit hook and the start-up
    sweep) leaves two kinds of entry on, because putting them back is what made the first command of every cycle take
    15 to 20 seconds (a change to a folder's permissions is copied to every file below it, and the ancestors of a
    project under the user profile hold thousands of files):
      * the guard SID's deny entries on the protected paths: only guarded runs carry that SID, so they change nothing
        for the user or an approved command; a new file in a protected folder inherits the deny by itself;
      * the list-only entries on the ancestors of the project folder (no inheritance: they open no file).
    `prepare_guard` and `prepare_grants` check each of them and apply only the missing ones. A full `revoke`
    (uninstall, a project forgotten) removes everything."""
    count = 0
    gsid = mine.get("guard_sid", "")
    if not keep_standing:
        for p in mine.get("guard", {}):
            try:
                if gsid and os.path.exists(p) and not is_reparse_point(p):
                    _icacls(p, "/remove:d", f"*{gsid}")
                    count += 1
            except Exception:
                pass
        mine["guard"] = {}
    sid_str = mine.get("sid", "")
    if not sid_str:
        return count
    for p in mine.get("denied", []):
        try:
            if os.path.exists(p) and not is_reparse_point(p):
                _icacls(p, "/inheritance:e")  # the file takes its folder's entries again
                count += 1
        except Exception:
            pass
    for p, mode in list(mine.get("paths", {}).items()):
        if keep_standing and mode == "list":
            continue
        try:
            if os.path.exists(p):
                if mode == "list":
                    _list_ace(Path(p), sid_str, False)
                else:
                    _icacls(p, "/remove:g", f"*{sid_str}")
                count += 1
        except Exception:
            pass
    if keep_standing:
        mine["paths"] = {p: m for p, m in mine.get("paths", {}).items() if m == "list"}
        mine["denied"] = []
    return count


def revoke(home: Path, key: str | None = None) -> int:
    """Remove every ACL entry this module added (for one project, or all). Returns how many paths were touched. The
    permission changes run outside the module lock (a big folder takes 15 seconds, and every other project's sandboxed
    commands would wait); the record stays until they are done, so a crash part way is still revocable."""
    import copy
    with _lock:
        rec = _load_grants(home)
        keys = [key] if key is not None else list(rec["projects"])
        taken = {k: copy.deepcopy(rec["projects"][k]) for k in keys if k in rec["projects"]}
    count = 0
    for mine in taken.values():
        count += _revoke_project(mine)
    with _lock:
        rec = _load_grants(home)
        for k in taken:
            rec["projects"].pop(k, None)
        if rec["projects"]:
            _save_grants(home, rec)
        else:
            try:
                _grants_path(home).unlink()
            except OSError:
                pass
    return count


def revoke_path(home: Path, path) -> int:
    """Take the sandbox's access to one folder away from every project that was given it (a tool folder the
    user removed). Returns how many projects were touched."""
    count = 0
    want = os.path.normcase(str(path))
    with _lock:
        rec = _load_grants(home)
        for mine in rec["projects"].values():
            for p in [p for p in mine.get("paths", {}) if os.path.normcase(p) == want]:
                if mine.get("sid") and os.path.exists(p):
                    _icacls(p, "/remove:g", f"*{mine['sid']}")
                mine["paths"].pop(p, None)
                count += 1
        if count:
            _save_grants(home, rec)
    return count


def sweep(home: Path) -> int:
    """Remove the grants of every project that no live Trigami process is using (a crash or kill left them).
    Called when the sandbox is first used in a process, so a crashed run never leaves entries for long."""
    count = 0
    with _lock:
        rec = _load_grants(home)
        for k, mine in list(rec["projects"].items()):
            mine["pids"] = [p for p in mine.get("pids", []) if isinstance(p, int) and _pid_alive(p)]
            stale = any(m != "list" for m in mine.get("paths", {}).values()) or bool(mine.get("denied"))
            if not mine["pids"] and stale:
                count += _revoke_project(mine, keep_standing=True)
            if not mine["pids"] and not mine.get("paths"):
                if not k.startswith("old-"):
                    continue  # a project's SID is kept so its folder grants stay the same next time
                rec["projects"].pop(k, None)
        _save_grants(home, rec)
    return count


_active: dict[tuple, int] = {}
_timers: dict[tuple, threading.Timer] = {}
_swept: set = set()
_exit_hooked = False


def _begin(home: Path, key: str) -> None:
    global _exit_hooked
    h = str(Path(home).resolve())
    with _lock:
        if h not in _swept:
            _swept.add(h)
            sweep(home)
        t = _timers.pop((h, key), None)
        if t:
            t.cancel()
        _active[(h, key)] = _active.get((h, key), 0) + 1
        rec = _load_grants(home)
        mine = rec["projects"].setdefault(key, {"sid": "", "pids": [], "paths": {}, "denied": []})
        if os.getpid() not in mine["pids"]:
            mine["pids"].append(os.getpid())
        _save_grants(home, rec)
        if not _exit_hooked:
            _exit_hooked = True
            atexit.register(release_all)


def _release(home: Path, key: str) -> None:
    """This process is done with the project's grants: if no other live Trigami process uses them, remove them."""
    with _lock:
        rec = _load_grants(home)
        mine = rec["projects"].get(key)
        if mine is None:
            return
        mine["pids"] = [p for p in mine.get("pids", []) if p != os.getpid() and _pid_alive(p)]
        if not mine["pids"]:
            _revoke_project(mine, keep_standing=True)
        _save_grants(home, rec)


def _end(home: Path, key: str) -> None:
    h = str(Path(home).resolve())
    with _lock:
        _active[(h, key)] = max(0, _active.get((h, key), 1) - 1)
        if _active[(h, key)] == 0:
            t = threading.Timer(IDLE_REVOKE_SECONDS, _idle_release, args=(home, key))
            t.daemon = True
            _timers[(h, key)] = t
            t.start()


def _idle_release(home: Path, key: str) -> None:
    h = str(Path(home).resolve())
    with _lock:
        if _active.get((h, key), 0) == 0:
            _timers.pop((h, key), None)
            _release(home, key)


def release_all() -> None:
    """At exit: give back every grant this process still holds."""
    with _lock:
        for (h, key), t in list(_timers.items()):
            t.cancel()
        keys = {(h, k) for (h, k) in list(_active) + list(_timers)}
        _timers.clear()
        for h, key in keys:
            try:
                _release(Path(h), key)
            except Exception:
                pass


def _tool_dirs(path_value: str) -> list[Path]:
    """PATH entries under the user profile: programs the sandbox could not otherwise start."""
    prof = os.environ.get("USERPROFILE") if IS_WINDOWS else os.path.expanduser("~")
    out: list[Path] = []
    if not prof:
        return out
    prof_n = os.path.normcase(str(Path(prof).resolve()))
    for entry in path_value.split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        try:
            e = Path(entry).resolve()
        except OSError:
            continue
        n = os.path.normcase(str(e))
        if n != prof_n and n.startswith(prof_n + os.sep) and e.is_dir():
            if any(seg in n.replace("/", "\\") for seg in ("\\.ssh", "\\.aws", "\\.azure", "\\.gnupg", "\\credentials")):
                continue
            out.append(e)
    return out


def _env_block(env: dict):
    import ctypes
    items = sorted(env.items(), key=lambda kv: kv[0].upper())
    text = "".join(f"{k}={v}\0" for k, v in items) + "\0"
    return ctypes.create_unicode_buffer(text, len(text))


_user_sid_cache: list = []


def _current_user_sid() -> str:
    """The SID string of the user this process runs as."""
    if _user_sid_cache:
        return _user_sid_cache[0]
    a = _win_api()
    c, w = a.ctypes, a.w
    tok = w.HANDLE()
    if not a.advapi.OpenProcessToken(a.k32.GetCurrentProcess(), 0x8, c.byref(tok)):
        raise SandboxError("could not read the current token")
    try:
        need = w.DWORD(0)
        a.advapi.GetTokenInformation(tok, 1, None, 0, c.byref(need))  # TokenUser
        buf = c.create_string_buffer(need.value)
        if not a.advapi.GetTokenInformation(tok, 1, buf, need, c.byref(need)):
            raise SandboxError("could not read the token user")
        sid_ptr = c.cast(buf, c.POINTER(c.c_void_p))[0]
        out = c.c_void_p()
        if not a.advapi.ConvertSidToStringSidW(sid_ptr, c.byref(out)):
            raise SandboxError("could not read the user SID")
        text = c.wstring_at(out.value)
        a.k32.LocalFree(out)
        _user_sid_cache.append(text)
        return text
    finally:
        a.k32.CloseHandle(tok)


# A fixed restricting SID that marks a confined command whose network is blocked. The Windows network block
# (trigami/sandbox_net.py) is a set of WFP filters keyed on it; nothing else ever carries it.
NET_MARKER_SID = "S-1-5-5-1414089031-1095649536"


def restricting_sids(proj_sid: str, block_network: bool = False) -> list[str]:
    """The restricting SID list of the confined token. Windows checks every access a second time against
    these, so a file is open only if its ACL names one of them. Users and Everyone stay (system folders,
    Program Files and most of HKLM grant only those, and a program cannot start without them). RESTRICTED
    and the logon session SID stay because PowerShell and .NET fail to start without them (the window station
    and the session's named-object folder grant only those; see _fence_user_desktop and _protect_process)."""
    sids = [proj_sid, "S-1-5-32-545", "S-1-1-0", "S-1-5-12", _logon_sid()]
    return sids + [NET_MARKER_SID] if block_network else sids


def _open_new_objects(token, sid) -> None:
    """Add one entry, full access for `sid`, to the token's default access list, which pipes, processes and other objects get
    when a program makes them without naming a list. Without it the second check finds no restricting SID with write access,
    so a confined program cannot open the write end of its own pipe and cannot capture another program's output (build 127).
    `sid` must be this one run's own: with a SID that two runs share, one could write into the other's processes. Only this
    token is changed. Named pipes get Windows' own list instead (ARCHITECTURE 1.23)."""
    a = _win_api()
    c, w = a.ctypes, a.w
    need = w.DWORD(0)
    a.advapi.GetTokenInformation(token, 6, None, 0, c.byref(need))  # TokenDefaultDacl
    buf = c.create_string_buffer(max(need.value, c.sizeof(c.c_void_p)))
    if not a.advapi.GetTokenInformation(token, 6, buf, len(buf), c.byref(need)):
        raise SandboxError(f"could not read the token's access list (Windows error {c.get_last_error()})")
    old = c.cast(buf, c.POINTER(c.c_void_p))[0]
    if not old:
        return  # no list at all: new objects are open already
    size = c.cast(old, c.POINTER(w.WORD))[1]  # ACL.AclSize
    grown = size + 8 + a.advapi.GetLengthSid(sid)  # ACCESS_ALLOWED_ACE without its SID is 8 bytes
    acl = c.create_string_buffer(grown)
    c.memmove(acl, old, size)
    c.cast(acl, c.POINTER(w.WORD))[1] = grown
    info = c.c_void_p(c.addressof(acl))
    if not (a.advapi.AddAccessAllowedAce(acl, c.cast(old, c.POINTER(c.c_ubyte))[0], 0x10000000, sid)  # GENERIC_ALL
            and a.advapi.SetTokenInformation(token, 6, c.byref(info), c.sizeof(info))):
        raise SandboxError(f"could not set the token's access list (Windows error {c.get_last_error()})")


def _restricted_token(sid_strings: list[str], own: str = ""):
    """A copy of this process's token with most privileges dropped and the restricting SIDs set: every
    access check must then pass for the user AND for the restricting SIDs. `own`, one of them, is the run's SID, which
    the pipes the command makes are opened to. It is not the project's: that would let a guarded command open an
    unguarded one. Returns (handle, SIDs to free)."""
    a = _win_api()
    c, w = a.ctypes, a.w
    tok = w.HANDLE()
    if not a.advapi.OpenProcessToken(a.k32.GetCurrentProcess(), 0x2 | 0x8 | 0x1 | 0x80, c.byref(tok)):
        raise SandboxError("could not read the current token")
    owned = []
    try:
        sids = []
        for n in sid_strings:
            p = c.c_void_p()
            if not a.advapi.ConvertStringSidToSidW(n, c.byref(p)):
                raise SandboxError("could not build a restricting SID")
            owned.append(p)
            sids.append(a.SID_AND_ATTRIBUTES(p, 0))
        sarr = (a.SID_AND_ATTRIBUTES * len(sids))(*sids)
        new = w.HANDLE()
        # DISABLE_MAX_PRIVILEGE (1): drop every privilege except change-notify.
        if not a.advapi.CreateRestrictedToken(tok, 1, 0, None, 0, None, len(sids), sarr, c.byref(new)):
            raise SandboxError(f"could not restrict the token (Windows error {c.get_last_error()})")
        if own:
            try:
                _open_new_objects(new, owned[sid_strings.index(own)])
            except Exception:
                a.k32.CloseHandle(new)
                raise
        return new, owned
    except Exception:
        for p in owned:
            a.k32.LocalFree(p)
        raise
    finally:
        a.k32.CloseHandle(tok)


def _logon_sid() -> str:
    """The SID string of this process's logon session (the group the user's own window station and desktop grant)."""
    a = _win_api()
    c, w = a.ctypes, a.w
    tok = w.HANDLE()
    if not a.advapi.OpenProcessToken(a.k32.GetCurrentProcess(), 0x8, c.byref(tok)):
        raise SandboxError("could not read the current token")
    try:
        need = w.DWORD(0)
        a.advapi.GetTokenInformation(tok, 2, None, 0, c.byref(need))  # TokenGroups
        buf = c.create_string_buffer(need.value)
        if not a.advapi.GetTokenInformation(tok, 2, buf, need, c.byref(need)):
            raise SandboxError("could not read the token groups")
        count = c.cast(buf, c.POINTER(w.DWORD))[0]
        arr = c.cast(c.addressof(buf) + c.sizeof(c.c_void_p), c.POINTER(a.SID_AND_ATTRIBUTES))
        for i in range(count):
            if arr[i].Attributes & 0xC0000000 == 0xC0000000:  # SE_GROUP_LOGON_ID
                out = c.c_void_p()
                if a.advapi.ConvertSidToStringSidW(arr[i].Sid, c.byref(out)):
                    text = c.wstring_at(out.value)
                    a.k32.LocalFree(out)
                    return text
    finally:
        a.k32.CloseHandle(tok)
    raise SandboxError("this sign-in has no logon session SID")


def _sd_from_sddl(sddl: str):
    a = _win_api()
    psd = a.ctypes.c_void_p()
    if not a.advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, a.ctypes.byref(psd), None):
        raise SandboxError("could not describe an access list")
    return psd


def _user_object_sddl(handle) -> str:
    a = _win_api()
    c, w = a.ctypes, a.w
    info = w.DWORD(4)  # DACL_SECURITY_INFORMATION
    need = w.DWORD(0)
    a.user32.GetUserObjectSecurity(handle, c.byref(info), None, 0, c.byref(need))
    buf = c.create_string_buffer(max(need.value, 1))
    if not a.user32.GetUserObjectSecurity(handle, c.byref(info), buf, need, c.byref(need)):
        raise SandboxError(f"could not read an access list (Windows error {c.get_last_error()})")
    out = c.c_void_p()
    if not a.advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(buf, 1, 4, c.byref(out), None):
        raise SandboxError("could not read an access list")
    text = c.wstring_at(out.value)
    a.k32.LocalFree(out)
    return text


_fenced: set = set()


def _fence_user_desktop(proj_sid: str) -> None:
    """The restricted token has to carry the logon SID, or user32 will not start in the command (the
    user's window station grants only that and RESTRICTED). The user's own desktop grants the logon SID
    too, so the command would be able to open it. A DENY entry for the project's SID closes that: Windows
    checks the restricting SIDs against the deny, and the project SID is one of them. Done once per
    project, on the live desktop object only (no file or registry change; it is gone at sign-out). The user's
    own window station is left alone: denying anything on it stops PowerShell from starting. Without the
    deny the command is NOT started."""
    if proj_sid in _fenced:
        return
    a = _win_api()
    c = a.ctypes
    for kind, handle, mask in (("desktop", None, "0xf01ff"),):
        if kind == "desktop":
            handle = a.user32.OpenDesktopW("Default", 0, False, 0x20000 | 0x40000)  # READ_CONTROL | WRITE_DAC
        else:
            handle = a.user32.OpenWindowStationW("WinSta0", False, 0x20000 | 0x40000)
        if not handle:
            raise SandboxError(f"could not protect your {kind} from the command (Windows error {c.get_last_error()})")
        try:
            cur = _user_object_sddl(handle)
            if not cur.startswith("D:"):
                raise SandboxError("unexpected access list on your desktop")
            entry = f"(D;;{mask};;;{proj_sid})"
            if f";;;{proj_sid})" in cur:
                continue  # already fenced (Windows prints the rights as letters, so compare by SID)
            psd = _sd_from_sddl("D:" + entry + cur[2:])
            try:
                info = a.w.DWORD(4)
                a.user32.SetUserObjectSecurity.argtypes = [c.c_void_p, c.POINTER(a.w.DWORD), c.c_void_p]
                if not a.user32.SetUserObjectSecurity(handle, c.byref(info), psd):
                    raise SandboxError(f"could not protect your {kind} from the command (Windows error {c.get_last_error()})")
            finally:
                a.k32.LocalFree(psd)
        finally:
            (a.user32.CloseDesktop if kind == "desktop" else a.user32.CloseWindowStation)(handle)
    _fenced.add(proj_sid)


_protected: set = set()


def _protect_process(proj_sid: str) -> None:
    """The logon session SID is in the restricting list, and every process of the user's session grants it
    read-memory and terminate rights. A DENY entry for the project's SID on this process (the harness, which
    holds the keys) closes that for the harness; other programs of the user keep their default access (open
    gap, ARCHITECTURE 1.23). Done once per project per process."""
    if proj_sid in _protected:
        return
    a = _win_api()
    c, w = a.ctypes, a.w
    a.k32.OpenProcess.restype = c.c_void_p
    a.k32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    a.advapi.GetKernelObjectSecurity.argtypes = [c.c_void_p, w.DWORD, c.c_void_p, w.DWORD, c.POINTER(w.DWORD)]
    a.advapi.SetKernelObjectSecurity.argtypes = [c.c_void_p, w.DWORD, c.c_void_p]
    h = a.k32.OpenProcess(0x20000 | 0x40000, False, os.getpid())  # READ_CONTROL | WRITE_DAC
    if not h:
        raise SandboxError(f"could not protect the Trigami process from the command (Windows error {c.get_last_error()})")
    try:
        need = w.DWORD(0)
        a.advapi.GetKernelObjectSecurity(h, 4, None, 0, c.byref(need))
        buf = c.create_string_buffer(max(need.value, 1))
        if not a.advapi.GetKernelObjectSecurity(h, 4, buf, need, c.byref(need)):
            raise SandboxError("could not read the Trigami process's access list")
        out = c.c_void_p()
        if not a.advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(buf, 1, 4, c.byref(out), None):
            raise SandboxError("could not read the Trigami process's access list")
        cur = c.wstring_at(out.value)
        a.k32.LocalFree(out)
        if f";;;{proj_sid})" not in cur:
            psd = _sd_from_sddl(f"D:(D;;0x1fffff;;;{proj_sid})" + cur[2:])
            try:
                if not a.advapi.SetKernelObjectSecurity(h, 4, psd):
                    raise SandboxError(f"could not protect the Trigami process from the command (Windows error {c.get_last_error()})")
            finally:
                a.k32.LocalFree(psd)
    finally:
        a.k32.CloseHandle(h)
    _protected.add(proj_sid)


def _create_desktop(proj_sid: str):
    """A desktop of the command's own, on the user's window station (a new window station is not allowed
    without an administrator). Its access list names only the user, SYSTEM and the project's SID. Returns
    (None, desktop handle, the "WinSta0\name" string for lpDesktop)."""
    a = _win_api()
    c = a.ctypes
    name = "trigami-" + secrets.token_hex(6)
    psd = _sd_from_sddl(f"D:(A;;0xf01ff;;;{_current_user_sid()})(A;;0xf01ff;;;{proj_sid})(A;;0xf01ff;;;SY)")
    try:
        sa = a.SECURITY_ATTRIBUTES(c.sizeof(a.SECURITY_ATTRIBUTES), psd, False)
        h = a.user32.CreateDesktopW(name, None, None, 0, 0x10000000, c.byref(sa))
        if not h:
            raise SandboxError(f"could not create the command's desktop (Windows error {c.get_last_error()})")
        return None, h, "WinSta0\\" + name
    finally:
        a.k32.LocalFree(psd)


def temp_dir(key: str) -> Path:
    """The only temp folder a confined command gets: a folder of its own that the sandbox may write."""
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Temp" / f"trigami-sandbox-{key[:16]}"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _add_python_hook(env: dict, home: Path, key: str, sid: str) -> None:
    """Put `pyhook`'s folder, readable to this project, in front of the command's PYTHONPATH (`python -I` and `-E` ignore it).
    Best effort and silent: without it only Python's private temporary folders do not work."""
    from . import pyhook
    hook = pyhook.folder()
    if hook is None:
        return
    try:
        if prepare_grants(home, key, sid, rw=[], ro=[hook]):
            return  # a note: the folder was not opened
    except SandboxError:
        return
    name = next((k for k in env if k.upper() == "PYTHONPATH"), "PYTHONPATH")
    env[name] = os.pathsep.join([str(hook), *([env[name]] if env.get(name) else [])])


def run_windows(argv: list[str], *, cwd: str, env: dict, timeout: float, rw: list[Path], ro: list[Path],
                network: bool, home: Path, key: str, tools: list[Path] | tuple = (),
                guard: list[Path] | None = None, guard_root: Path | None = None, on_started=None, spool: str | None = None) -> Result:
    """Run argv under a restricted token inside a Job object, on a desktop of its own. Raises SandboxError if
    it could not be set up; the command is not run in that case. `network` only decides whether the token
    carries the marker the optional firewall rule exempts (see network_block_status). `guard` (a list, maybe empty)
    makes this a guarded run: the token also carries the guard SID, and the listed paths and new top-level folders
    of `guard_root` are denied to it (protect.py)."""
    import base64
    import subprocess

    _win_api()
    tmp = temp_dir(key)
    tool_dirs = _tool_dirs(env.get("PATH") or env.get("Path") or "")
    sid = project_sid(home, key)
    _begin(home, key)
    try:
        _protect_process(sid)
        notes = prepare_grants(home, key, sid, rw=[Path(p) for p in rw] + [tmp], ro=[Path(p) for p in ro] + tool_dirs,
                               tools=[Path(p) for p in tools])
        env = dict(env)
        env["TEMP"] = env["TMP"] = str(tmp)
        _add_python_hook(env, home, key, sid)
        sids = restricting_sids(sid, block_network=not network)
        if guard is not None:
            gsid = guard_sid(home, key)
            prepare_guard(home, key, gsid, Path(guard_root or cwd), list(guard))
            sids = sids + [gsid]
        own = _new_sid()  # this run's alone, a new one each time: on no file and not in the grants record
        sids = sids + [own]
        spec = {"argv": argv, "cwd": cwd, "env": env, "timeout": timeout, "proj_sid": sid, "sids": sids, "own_sid": own,
                "spool": spool}  # spool: the helper copies the output to <spool>.out/.err as it arrives (build 69)
        # The launch happens in a helper process with a console of its own (hidden): the restricted token
        # cannot start a console host, and without this the command would share the harness's console and
        # could type into it. The helper is not confined itself; it only starts the confined command.
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        boot = ("import sys; sys.path.insert(0, %r); from trigami import sandbox; sandbox._helper_main()"
                % str(Path(__file__).resolve().parent.parent))
        try:
            # -I: no current folder, PYTHONPATH or user site on sys.path (a file planted in the workspace must
            # not be importable by this unconfined helper); minimal environment (no keys); a safe cwd.
            safe_env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT")}
            from . import frozen
            cmd = ([frozen.executable_path(), frozen.SANDBOX_HELPER] if frozen.is_frozen()
                   else [sys.executable, "-I", "-c", boot])  # a packaged exe has no Python: it is its own helper
            p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, startupinfo=si, creationflags=0x10, close_fds=True,
                                 env=safe_env, cwd=os.environ.get("SystemRoot") or r"C:\Windows")
            from . import proctrack  # build 71: the helper is this run's own program
            proctrack.track(p)
        except OSError as exc:
            raise SandboxError(f"could not start the sandbox helper ({type(exc).__name__})") from None
        if on_started is not None:  # the caller may stop the command by killing the helper (its job object kills the tree)
            try:
                on_started(p)
            except Exception:
                pass
        try:
            raw, _ = p.communicate(json.dumps(spec).encode("utf-8"), timeout=timeout + 60)
        except subprocess.TimeoutExpired:
            p.kill()
            raise SandboxError("the sandbox helper did not answer; the command was stopped") from None
        try:
            res = json.loads(raw.decode("utf-8", "replace").strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise SandboxError("the sandbox helper gave no answer") from None
        if res.get("error"):
            raise SandboxError(res["error"])
        stderr = base64.b64decode(res["err"])
        if notes:
            stderr += ("\n[sandbox] " + "; ".join(notes)).encode()
        return Result(int(res["rc"]), base64.b64decode(res["out"]), stderr, bool(res["timed_out"]))
    finally:
        _end(home, key)


def _helper_main() -> None:
    """Entry point of the helper process (see run_windows): read the job from stdin, run it, print one JSON line."""
    import base64
    try:
        # a command sharing this console must not be able to stop the helper with Ctrl+C or Ctrl+Break
        import ctypes
        ctypes.WinDLL("kernel32").SetConsoleCtrlHandler(None, True)
        spec = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        r = _launch(spec)
        out = {"rc": r.returncode, "out": base64.b64encode(r.stdout).decode(), "err": base64.b64encode(r.stderr).decode(),
               "timed_out": r.timed_out}
    except SandboxError as exc:
        out = {"error": str(exc)}
    except BaseException as exc:  # never leave the parent waiting
        out = {"error": f"the sandbox helper failed ({type(exc).__name__}: {exc})"}
    sys.stdout.write("\n" + json.dumps(out) + "\n")
    sys.stdout.flush()


def _launch(spec: dict) -> Result:
    import msvcrt
    import subprocess

    a = _win_api()
    c, w = a.ctypes, a.w
    argv, cwd, env, timeout, sid = spec["argv"], spec["cwd"], spec["env"], spec["timeout"], spec["proj_sid"]
    _fence_user_desktop(sid)
    _protect_process(sid)  # this helper holds nothing secret, but a command that ended it would end itself with it
    station, desktop, desktop_name = _create_desktop(sid)
    try:
        token, owned = _restricted_token(spec["sids"], own=spec.get("own_sid", ""))
    except Exception:
        a.user32.CloseDesktop(desktop)
        raise
    try:
        sa = a.SECURITY_ATTRIBUTES(c.sizeof(a.SECURITY_ATTRIBUTES), None, True)
        out_r, out_w, err_r, err_w = w.HANDLE(), w.HANDLE(), w.HANDLE(), w.HANDLE()
        if not a.k32.CreatePipe(c.byref(out_r), c.byref(out_w), c.byref(sa), 0) or \
                not a.k32.CreatePipe(c.byref(err_r), c.byref(err_w), c.byref(sa), 0):
            raise SandboxError("could not create the output pipes")
        a.k32.SetHandleInformation(out_r, 1, 0)  # our read ends are not inherited
        a.k32.SetHandleInformation(err_r, 1, 0)
        nul = a.k32.CreateFileW("NUL", 0x80000000, 3, c.byref(sa), 3, 0x80, None)
        inherit = (w.HANDLE * 3)(nul, out_w, err_w)

        size = c.c_size_t(0)
        a.k32.InitializeProcThreadAttributeList(None, 1, 0, c.byref(size))
        attr_buf = c.create_string_buffer(size.value)
        if not a.k32.InitializeProcThreadAttributeList(attr_buf, 1, 0, c.byref(size)) or \
                not a.k32.UpdateProcThreadAttribute(attr_buf, 0, 0x20002, inherit, c.sizeof(inherit), None, None):
            raise SandboxError("could not prepare the process attributes")

        si = a.STARTUPINFOEXW()
        si.StartupInfo.cb = c.sizeof(a.STARTUPINFOEXW)
        si.StartupInfo.dwFlags = 0x100 | 0x1  # STARTF_USESTDHANDLES | STARTF_USESHOWWINDOW (wShowWindow 0 = SW_HIDE)
        si.StartupInfo.hStdInput, si.StartupInfo.hStdOutput, si.StartupInfo.hStdError = nul, out_w, err_w
        si.StartupInfo.lpDesktop = desktop_name
        si.lpAttributeList = c.cast(attr_buf, c.c_void_p)
        pi = a.PROCESS_INFORMATION()
        cmdline = subprocess.list2cmdline(argv)
        flags = 0x80000 | 0x4 | 0x400  # EXTENDED_STARTUPINFO_PRESENT, SUSPENDED, UNICODE_ENV; no console flag: it uses this helper's own
        ok = a.advapi.CreateProcessAsUserW(token, argv[0], c.create_unicode_buffer(cmdline), None, None, True, flags,
                                           c.cast(_env_block(env), c.c_void_p), cwd, c.byref(si), c.byref(pi))
        err_code = c.get_last_error()
        for h in (nul, out_w, err_w):
            a.k32.CloseHandle(h)
        a.k32.DeleteProcThreadAttributeList(attr_buf)
        if not ok:
            for h in (out_r, err_r):
                a.k32.CloseHandle(h)
            raise SandboxError(f"the sandbox could not start the command (Windows error {err_code})")

        job = a.k32.CreateJobObjectW(None, None)
        info = a.JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
        ui = a.JOBOBJECT_BASIC_UI_RESTRICTIONS(_JOB_UI)
        if not job or not a.k32.SetInformationJobObject(job, 9, c.byref(info), c.sizeof(info)) or \
                not a.k32.AssignProcessToJobObject(job, pi.hProcess):
            a.k32.TerminateProcess(pi.hProcess, 1)
            raise SandboxError("could not put the command in a job; it was not run")
        if not a.k32.SetInformationJobObject(job, 4, c.byref(ui), c.sizeof(ui)):
            a.k32.TerminateProcess(pi.hProcess, 1)
            raise SandboxError("could not limit the command's windows and clipboard; it was not run")
        a.k32.ResumeThread(pi.hThread)
        a.k32.CloseHandle(pi.hThread)

        bufs: dict[str, bytearray] = {"out": bytearray(), "err": bytearray()}
        spool = spec.get("spool")
        spools = {}
        if spool:  # build 69: the parent watches a long command's output through these files (this helper is not confined)
            try:
                spools = {k: open(f"{spool}.{k}", "ab", buffering=0) for k in ("out", "err")}
            except OSError:
                spools = {}

        def pump(handle, which: str) -> None:
            fd = msvcrt.open_osfhandle(handle.value, os.O_RDONLY)
            with os.fdopen(fd, "rb", buffering=0) as f:
                while True:
                    try:
                        chunk = f.read(65536)
                    except OSError:
                        break
                    if not chunk:
                        break
                    if which in spools:
                        try:
                            spools[which].write(chunk)
                        except OSError:
                            pass
                    if len(bufs[which]) < MAX_CAPTURE:
                        bufs[which] += chunk[: MAX_CAPTURE - len(bufs[which])]

        threads = [threading.Thread(target=pump, args=(out_r, "out"), daemon=True),
                   threading.Thread(target=pump, args=(err_r, "err"), daemon=True)]
        for t in threads:
            t.start()
        timed_out = a.k32.WaitForSingleObject(pi.hProcess, int(timeout * 1000)) != 0
        if timed_out:
            a.k32.TerminateJobObject(job, 1)
            a.k32.WaitForSingleObject(pi.hProcess, 5000)
        code = w.DWORD(0)
        a.k32.GetExitCodeProcess(pi.hProcess, c.byref(code))
        a.k32.CloseHandle(job)  # kills anything the command left running, which also ends the pipes
        for t in threads:
            t.join(5)
        a.k32.CloseHandle(pi.hProcess)
        return Result(int(code.value), bytes(bufs["out"]), bytes(bufs["err"]), timed_out)
    finally:
        a.k32.CloseHandle(token)
        for p in owned:
            a.k32.LocalFree(p)
        a.user32.CloseDesktop(desktop)


# ---- Linux (bubblewrap) -------------------------------------------------------------------------
# bubblewrap makes a new mount namespace for the command: the root is read-only, the home folder, /tmp,
# /run (sockets: ssh-agent, docker) and on WSL /mnt (the Windows drives) are replaced by empty tmpfs,
# and only the granted folders are bound back (read-write or read-only). Secret-named files inside a
# granted folder are covered with /dev/null. With network off the command gets a network namespace of
# its own (no interfaces), the process, IPC and hostname namespaces are new, and the session is new
# (no terminal keystroke injection). Needs no root where the kernel allows user namespaces.
_LINUX_SYSTEM_DIRS = ("/etc", "/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/boot", "/proc", "/sys", "/dev",
                      "/run", "/var", "/opt", "/srv", "/snap", "/root")
_linux_cache: dict = {}


def _bwrap() -> str:
    import shutil
    return shutil.which("bwrap") or ""


def _linux_availability() -> Availability:
    import subprocess
    import time
    exe = _bwrap()
    if not exe:
        return Availability(False, "linux", "The OS sandbox on Linux needs bubblewrap (bwrap), which is not installed. "
                            "Install it (for example: sudo apt install bubblewrap) or turn the sandbox off in Settings, Safety.")
    hit = _linux_cache.get(exe)
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1]
    try:
        p = subprocess.run([exe, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--unshare-pid", "--unshare-net", "true"],
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=15)
        if p.returncode == 0:
            av = Availability(True, "linux", "bubblewrap (read-only system, hidden home folder, no network when web access is limited)")
        else:
            why = (p.stderr.decode("utf-8", "replace").strip().splitlines() or ["unknown error"])[-1][:200]
            av = Availability(False, "linux", f"bubblewrap is installed but cannot start here ({why}). On Ubuntu 24.04 an "
                              "AppArmor rule can block it for normal users. Turn the sandbox off in Settings, Safety to run commands without it.")
    except (OSError, subprocess.TimeoutExpired) as exc:
        av = Availability(False, "linux", f"bubblewrap could not be started ({type(exc).__name__})")
    _linux_cache[exe] = (time.monotonic(), av)
    return av


def too_broad_linux(p: Path) -> str:
    """Why a folder must never be opened (writable or readable) to the sandbox on Linux, or ''."""
    n = os.path.normpath(str(p))
    if n == "/":
        return "the whole system"
    home = os.path.normpath(os.path.expanduser("~"))
    if n == home or home.startswith(n + "/"):
        return "your home folder or a parent of it"
    for sub in (".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".config", ".local/share/keyrings"):
        full = os.path.join(home, sub)
        if n == full or n.startswith(full + "/"):
            return "a folder of credentials or per-user program data"
    for d in _LINUX_SYSTEM_DIRS:
        if n == d or (n.startswith(d + "/") and d in ("/etc", "/proc", "/sys", "/dev", "/run", "/boot", "/root")):
            return "a system folder"
    return ""


def _is_wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/sys/kernel/osrelease").read_text().lower()
    except OSError:
        return False


def linux_bwrap_args(*, rw: list[Path], ro: list[Path], network: bool, home: Path, cwd: str, tool_dirs: list[Path],
                     guard: list[Path] | None = None) -> tuple[list[str], list[str]]:
    """The bubblewrap argument list (without the program), and notes about any folder that was skipped."""
    notes: list[str] = []
    cfg = os.path.normpath(str(Path(home).resolve()))
    binds: list[tuple[str, str]] = []  # (mode, path)
    seen: set = set()
    for mode, paths in (("rw", rw), ("ro", list(ro) + list(tool_dirs))):
        for p in paths:
            try:
                p = Path(p).resolve()
            except OSError:
                continue
            n = os.path.normpath(str(p))
            if not p.exists() or n in seen:
                continue
            if n == cfg or cfg.startswith(n + "/") or n.startswith(cfg + "/"):
                notes.append(f"{p} holds the Trigami settings folder, so it was not opened to the sandbox")
                continue
            broad = too_broad_linux(p)
            if broad and not (mode == "ro" and n.startswith(("/usr", "/opt", "/snap"))):
                notes.append(f"{p} is {broad}, so it was not opened to the sandbox")
                continue
            seen.add(n)
            binds.append((mode, n))
    args = ["--die-with-parent", "--new-session", "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-cgroup-try"]
    if not network:
        args.append("--unshare-net")
    args += ["--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    hide = ["/tmp", "/var/tmp", "/run", "/root", "/home", "/media"]
    if _is_wsl():
        hide.append("/mnt")
    for d in hide:
        if os.path.isdir(d):
            args += ["--tmpfs", d]
    # DNS: /etc/resolv.conf often points into /run, which is now empty
    try:
        rc = Path("/etc/resolv.conf")
        if rc.is_symlink():
            target = rc.resolve()
            if target.is_file():
                args += ["--ro-bind-try", str(target), str(target)]
    except OSError:
        pass
    h = os.path.expanduser("~")
    if os.path.isdir(h) and not any(h == d or h.startswith(d + "/") for d in hide):
        args += ["--tmpfs", h]
    for mode, n in sorted(binds, key=lambda b: (b[1].count("/"), b[1])):
        args += ["--bind" if mode == "rw" else "--ro-bind", n, n]
    for p in guard or ():  # a guarded run (protect.py): the protected paths are bound read-only over the project
        if os.path.islink(p):
            raise SandboxError(f"{Path(p).name} in the project is a link, so it cannot be protected; the command was not run")
        if os.path.exists(p):
            n = os.path.normpath(str(Path(p).resolve()))
            args += ["--ro-bind", n, n]
    for _mode, n in binds:
        if os.path.isdir(n):
            for f in find_secret_files(Path(n)):
                args += ["--ro-bind", "/dev/null", str(f)]
    args += ["--setenv", "TMPDIR", "/tmp", "--chdir", cwd]
    return args, notes


def run_linux(argv: list[str], *, cwd: str, env: dict, timeout: float, rw: list[Path], ro: list[Path],
              network: bool, home: Path, key: str, guard: list[Path] | None = None, guard_root: Path | None = None,
              on_started=None, spool: str | None = None) -> Result:
    """Run argv inside bubblewrap. Raises SandboxError if it could not be set up; the command is not run then."""
    import signal
    import subprocess
    av = _linux_availability()
    if not av.ok:
        raise SandboxError(av.reason)
    args, notes = linux_bwrap_args(rw=[Path(p) for p in rw], ro=[Path(p) for p in ro], network=network, home=home,
                                   cwd=cwd, tool_dirs=_tool_dirs(env.get("PATH") or ""), guard=guard)
    try:
        p = subprocess.Popen([_bwrap(), *args, "--", *argv], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, start_new_session=True)
        from . import proctrack  # build 71: the command is this run's own program
        proctrack.track(p)
    except OSError as exc:
        raise SandboxError(f"could not start bubblewrap ({type(exc).__name__})") from None
    if on_started is not None:  # build 69: the caller ends the command by ending this process group
        try:
            on_started(p)
        except Exception:
            pass
    timed_out = False
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            p.kill()
        out, err = p.communicate()
    err = err[:MAX_CAPTURE]
    if notes:
        err += ("\n[sandbox] " + "; ".join(notes)).encode()
    return Result(p.returncode if p.returncode is not None else -1, out[:MAX_CAPTURE], err, timed_out)


def run(argv: list[str], **kw) -> Result:
    """Run argv confined, on whichever platform has a sandbox. Raises SandboxError when it cannot (never runs unconfined)."""
    if IS_WINDOWS:
        return run_windows(argv, **kw)
    if sys.platform.startswith("linux"):
        return run_linux(argv, **kw)
    raise SandboxError(availability().reason)


WINDOWS_BLOCK_NOTE = ("Commands cannot open network connections to the internet or to other computers. Still open: this PC's "
                      "own services (127.0.0.1), and Windows helpers that act for a command, such as the name lookup (DNS) "
                      "and ping, so a determined command could leak a little data that way.")


def network_status(mode="block", fresh: bool = True) -> dict:
    """Whether the sandbox really blocks the shell's network on this computer, for the Safety screen.
    `mode` is the sandbox_network setting, "block" or "allow" (a bool is read as 'network wanted').
    Linux: a network namespace of its own when the mode is block. Windows: WFP filters keyed on a marker SID
    in the command's token (trigami/sandbox_net.py), reported as blocked only when a live probe shows it
    (fresh=False answers from the last probe without waiting, for the polled status); the
    filters need a one-time administrator step. macOS: not built."""
    allow = mode is True or mode == "allow"
    out = {"mode": "allow" if allow else "block"}
    if sys.platform.startswith("linux") and availability().ok:
        return {**out, "blocked": not allow, "can_block": True, "needs_setup": False,
                "note": "Commands have no network at all." if not allow else "Commands can use the network."}
    if IS_WINDOWS:
        if allow:
            return {**out, "blocked": False, "can_block": True, "needs_setup": False, "note": "Commands can use the network."}
        from . import sandbox_net
        state = sandbox_net.probe(wait=fresh)
        if state == sandbox_net.CHECKING:
            return {**out, "blocked": False, "can_block": True, "needs_setup": False, "checking": True,
                    "note": "Checking whether network blocking is on..."}
        if state:
            return {**out, "blocked": True, "can_block": True, "needs_setup": False, "note": WINDOWS_BLOCK_NOTE}
        why = ("Network blocking is not set up on this PC yet. It needs one administrator approval, once. Until then commands "
               "can reach the network; only files are confined." if state is False else
               "Could not check whether network blocking is on (no route to test with). Commands may be able to reach the network.")
        return {**out, "blocked": False, "can_block": True, "needs_setup": True, "note": why}
    return {**out, "blocked": False, "can_block": False, "needs_setup": False,
            "note": "Network blocking is not available on this computer yet. Commands can reach the network; only files are confined."}


# ---- blocked-by-sandbox detection ---------------------------------------------------------------
_DENIED_MARKERS = ("access is denied", "is denied", "unauthorizedaccessexception", "permission denied", "access denied",
                   "operation not permitted")


_NET_MARKERS = ("could not resolve host", "network is unreachable", "temporary failure in name resolution",
                "name or service not known", "failed to establish a new connection", "no route to host",
                "getaddrinfo failed", "connection refused", "forbidden by its access permissions", "winerror 10013",
                "wsaeacces")


def has_net_marker(output: str) -> bool:
    low = output.lower()
    return any(m in low for m in _NET_MARKERS)


def blocked_hint(returncode: int, output: str, network_blocked: bool = False) -> str:
    """A plain sentence when a non-zero run looks like the sandbox refused something, else ''."""
    if returncode == 0:
        return ""
    low = output.lower()
    if network_blocked and any(m in low for m in _NET_MARKERS):
        return "Blocked by the sandbox: the command has no network (Settings > Safety > Block network for sandboxed commands)"
    if not any(m in low for m in _DENIED_MARKERS):
        return ""
    import re
    m = re.search(r"(?:path|file|folder|directory)\s+['\"]([^'\"\r\n]{3,260})['\"]", output, re.IGNORECASE) or \
        re.search(r"['\"]([A-Za-z]:\\[^'\"\r\n]{2,260})['\"]", output)
    if m:
        return f"Blocked by the sandbox: the command tried to use {m.group(1)}"
    return "Blocked by the sandbox: the command was refused access to something outside the folders it may use"
