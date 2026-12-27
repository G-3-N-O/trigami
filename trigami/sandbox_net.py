"""Windows network block for the OS sandbox (ARCHITECTURE 1.23).

A confined command whose network is blocked carries one extra restricting SID, `sandbox.NET_MARKER_SID`.
Windows Filtering Platform (WFP) filters keyed on that SID cut its sockets. A firewall rule cannot do this: a
rule matches the tokens a security descriptor *grants*, and a restricted token is only ever granted less than
the normal one, so "the sandbox" cannot be named. WFP lets a filter match a descriptor with a deny entry, so the
set is a trio per layer (in a sublayer of its own, weights high to low):

  1. permit loopback (this PC's own services and the PC's own addresses stay reachable; see the note below)
  2. permit any token that is NOT restricted with the marker   SDDL D:(D;;CC;;;marker)(A;;CC;;;WD)
  3. block any token that passes an Everyone check              SDDL D:(A;;CC;;;WD)

The third filter alone would block everything, so the second is installed in the same transaction and shares the
first check; a token that fails the Everyone check (an AppContainer, another program's own restricted token)
matches neither 2 nor 3 and is untouched. Filters apply at connect and at accept, IPv4 and IPv6. They are
persistent (survive a reboot) and need an administrator once to install or remove (`run_elevated`); reading
them needs none. Leftover filters affect only a token that carries the marker SID, which nothing else has, so
they are harmless if Trigami is removed without cleaning up. Nothing here touches Windows Firewall rules."""

from __future__ import annotations

import sys
import threading
import uuid

IS_WINDOWS = sys.platform == "win32"

PROVIDER_KEY = uuid.UUID("7a1c0b54-3f6e-4d52-9a07-5b2f4e7d1001")
SUBLAYER_KEY = uuid.UUID("7a1c0b54-3f6e-4d52-9a07-5b2f4e7d1002")
_COND_USER_ID = uuid.UUID("af043a0a-b34d-4f86-979c-c90371af6e66")
_COND_FLAGS = uuid.UUID("632ce23b-5167-435c-86d7-e903684aa80c")
_LAYERS = (
    uuid.UUID("c38d57d1-05a7-4c33-904f-7fbceee60e82"),  # ALE_AUTH_CONNECT_V4
    uuid.UUID("4a72393b-319f-44bc-84c3-ba54dcb3b6b4"),  # ALE_AUTH_CONNECT_V6
    uuid.UUID("e1cd9fe7-f4b5-4273-96c0-592e487b8650"),  # ALE_AUTH_RECV_ACCEPT_V4
    uuid.UUID("a3b42c97-9f04-4672-b87e-cee9c483257f"),  # ALE_AUTH_RECV_ACCEPT_V6
)
_ACT_BLOCK, _ACT_PERMIT = 0x1001, 0x1002  # FWP_ACTION_FLAG_TERMINATING | block / permit
_FWP_UINT8, _FWP_UINT32, _FWP_SD = 1, 3, 14
_MATCH_EQUAL, _MATCH_FLAGS_ALL_SET = 0, 6
_FLAG_LOOPBACK = 1
_AUTHN_WINNT = 10

SDDL_PERMIT = "D:(D;;CC;;;{marker})(A;;CC;;;WD)"
SDDL_BLOCK = "D:(A;;CC;;;WD)"

ERR_OK, ERR_FAILED, ERR_NOT_ADMIN = 0, 2, 5  # exit codes of the elevated helper


class NetError(Exception):
    pass


def _filter_key(layer: int, n: int) -> uuid.UUID:
    return uuid.UUID("7a1c0b54-3f6e-4d52-9a07-5b2f4e7d%04x" % (0x2000 + layer * 16 + n))


def filter_keys() -> list[uuid.UUID]:
    """Keys of the filters whose presence means 'the block is on' (the loopback permit is optional)."""
    return [_filter_key(i, n) for i in range(len(_LAYERS)) for n in (2, 3)]


def _api():
    import ctypes
    from ctypes import wintypes as w

    class GUID(ctypes.Structure):
        _fields_ = [("b", ctypes.c_ubyte * 16)]

    def guid(u: uuid.UUID) -> "GUID":
        g = GUID()
        ctypes.memmove(g.b, u.bytes_le, 16)
        return g

    class Display(ctypes.Structure):
        _fields_ = [("name", ctypes.c_wchar_p), ("desc", ctypes.c_wchar_p)]

    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]

    class Value(ctypes.Structure):
        _fields_ = [("type", ctypes.c_int), ("v", ctypes.c_void_p)]

    class Provider(ctypes.Structure):
        _fields_ = [("key", GUID), ("disp", Display), ("flags", ctypes.c_uint32), ("pdata", Blob), ("service", ctypes.c_void_p)]

    class SubLayer(ctypes.Structure):
        _fields_ = [("key", GUID), ("disp", Display), ("flags", ctypes.c_uint16), ("providerKey", ctypes.c_void_p),
                    ("pdata", Blob), ("weight", ctypes.c_uint16)]

    class Cond(ctypes.Structure):
        _fields_ = [("field", GUID), ("match", ctypes.c_int), ("val", Value)]

    class Action(ctypes.Structure):
        _fields_ = [("type", ctypes.c_uint32), ("callout", GUID)]

    class Filter(ctypes.Structure):
        _fields_ = [("key", GUID), ("disp", Display), ("flags", ctypes.c_uint32), ("providerKey", ctypes.c_void_p),
                    ("pdata", Blob), ("layer", GUID), ("sublayer", GUID), ("weight", Value), ("nconds", ctypes.c_uint32),
                    ("conds", ctypes.c_void_p), ("action", Action), ("raw1", ctypes.c_uint64), ("raw2", ctypes.c_uint64),
                    ("reserved", ctypes.c_void_p), ("id", ctypes.c_uint64), ("eff", Value)]

    fw = ctypes.WinDLL("fwpuclnt")
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32")
    for name in ("FwpmEngineOpen0", "FwpmEngineClose0", "FwpmTransactionBegin0", "FwpmTransactionCommit0",
                 "FwpmTransactionAbort0", "FwpmProviderAdd0", "FwpmSubLayerAdd0", "FwpmFilterAdd0",
                 "FwpmFilterDeleteByKey0", "FwpmSubLayerDeleteByKey0", "FwpmProviderDeleteByKey0", "FwpmFilterGetByKey0"):
        getattr(fw, name).restype = ctypes.c_uint32
    fw.FwpmEngineOpen0.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    fw.FwpmEngineClose0.argtypes = [ctypes.c_void_p]
    for name in ("FwpmTransactionBegin0",):
        getattr(fw, name).argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    for name in ("FwpmTransactionCommit0", "FwpmTransactionAbort0"):
        getattr(fw, name).argtypes = [ctypes.c_void_p]
    fw.FwpmProviderAdd0.argtypes = [ctypes.c_void_p, ctypes.POINTER(Provider), ctypes.c_void_p]
    fw.FwpmSubLayerAdd0.argtypes = [ctypes.c_void_p, ctypes.POINTER(SubLayer), ctypes.c_void_p]
    fw.FwpmFilterAdd0.argtypes = [ctypes.c_void_p, ctypes.POINTER(Filter), ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint64)]
    for name in ("FwpmFilterDeleteByKey0", "FwpmSubLayerDeleteByKey0", "FwpmProviderDeleteByKey0"):
        getattr(fw, name).argtypes = [ctypes.c_void_p, ctypes.POINTER(GUID)]
    fw.FwpmFilterGetByKey0.argtypes = [ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
    fw.FwpmFreeMemory0.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    adv.GetSecurityDescriptorLength.argtypes = [ctypes.c_void_p]
    adv.GetSecurityDescriptorLength.restype = ctypes.c_uint32
    k32.LocalFree.argtypes = [ctypes.c_void_p]

    class Api:
        pass

    a = Api()
    a.ctypes, a.fw, a.adv, a.k32 = ctypes, fw, adv, k32
    a.GUID, a.guid, a.Display, a.Blob, a.Value = GUID, guid, Display, Blob, Value
    a.Provider, a.SubLayer, a.Cond, a.Action, a.Filter, a.w = Provider, SubLayer, Cond, Action, Filter, w
    return a


def _check(rc: int, what: str) -> None:
    if rc == 0:
        return
    if rc in (0x80320009, 5, 0x80070005):  # FWP_E_ACCESS_DENIED / ERROR_ACCESS_DENIED / E_ACCESSDENIED
        raise PermissionError(what)
    raise NetError(f"{what} failed (0x{rc & 0xFFFFFFFF:08x})")


def _open(a):
    h = a.ctypes.c_void_p()
    _check(a.fw.FwpmEngineOpen0(None, _AUTHN_WINNT, None, None, a.ctypes.byref(h)), "opening the Windows filtering engine")
    return h


def installed() -> bool | None:
    """True when every filter of the block is present, False when some are missing, None when this cannot be
    read (not Windows, or the filtering engine is not reachable). Reading needs no administrator."""
    if not IS_WINDOWS:
        return None
    try:
        a = _api()
        h = _open(a)
    except (OSError, NetError, PermissionError):
        return None
    try:
        for k in filter_keys():
            out = a.ctypes.c_void_p()
            rc = a.fw.FwpmFilterGetByKey0(h, a.ctypes.byref(a.guid(k)), a.ctypes.byref(out))
            if rc == 0:
                a.fw.FwpmFreeMemory0(a.ctypes.byref(out))
            elif rc in (0x80320009, 5, 0x80070005):
                return None
            else:
                return False
        return True
    finally:
        a.fw.FwpmEngineClose0(h)


def _sd_blob(a, sddl: str, keep: list):
    c = a.ctypes
    p = c.c_void_p()
    if not a.adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, c.byref(p), None):
        raise NetError("could not build a security descriptor")
    n = a.adv.GetSecurityDescriptorLength(p)
    buf = c.create_string_buffer(c.string_at(p, n), n)
    a.k32.LocalFree(p)
    blob = a.Blob(n, c.cast(buf, c.c_void_p))
    keep.extend([buf, blob])
    return c.addressof(blob)


def _delete_all(a, h) -> None:
    c = a.ctypes
    for i in range(len(_LAYERS)):
        for n in (1, 2, 3):
            a.fw.FwpmFilterDeleteByKey0(h, c.byref(a.guid(_filter_key(i, n))))  # missing is fine
    a.fw.FwpmSubLayerDeleteByKey0(h, c.byref(a.guid(SUBLAYER_KEY)))
    a.fw.FwpmProviderDeleteByKey0(h, c.byref(a.guid(PROVIDER_KEY)))


def install(marker: str) -> None:
    """Add (or replace) the filter set, all or nothing. Needs an administrator."""
    a = _api()
    c = a.ctypes
    h = _open(a)
    keep: list = []
    try:
        _check(a.fw.FwpmTransactionBegin0(h, 0), "starting a filter transaction")
        try:
            _delete_all(a, h)
            prov = a.Provider(a.guid(PROVIDER_KEY), a.Display("Trigami sandbox network block", None), 1)
            _check(a.fw.FwpmProviderAdd0(h, c.byref(prov), None), "adding the Trigami provider")
            pkey = a.guid(PROVIDER_KEY)
            keep.append(pkey)
            sub = a.SubLayer(a.guid(SUBLAYER_KEY), a.Display("Trigami sandbox network block", None), 1, c.addressof(pkey),
                             weight=0x7000)
            _check(a.fw.FwpmSubLayerAdd0(h, c.byref(sub), None), "adding the Trigami sublayer")
            sd_permit = _sd_blob(a, SDDL_PERMIT.format(marker=marker), keep)
            sd_block = _sd_blob(a, SDDL_BLOCK, keep)

            def add(key, name, layer, weight, action, conds):
                arr = (a.Cond * len(conds))(*conds)
                keep.append(arr)
                f = a.Filter()
                f.key = a.guid(key)
                f.disp = a.Display(name, None)
                f.flags = 1  # persistent
                f.providerKey = c.addressof(pkey)
                f.layer = a.guid(layer)
                f.sublayer = a.guid(SUBLAYER_KEY)
                f.weight = a.Value(_FWP_UINT8, weight)
                f.nconds = len(conds)
                f.conds = c.addressof(arr)
                f.action = a.Action(action, a.guid(uuid.UUID(int=0)))
                fid = c.c_uint64()
                _check(a.fw.FwpmFilterAdd0(h, c.byref(f), None, c.byref(fid)), "adding filter " + name)

            for i, layer in enumerate(_LAYERS):
                add(_filter_key(i, 1), "Trigami: loopback stays open", layer, 14, _ACT_PERMIT,
                    [a.Cond(a.guid(_COND_FLAGS), _MATCH_FLAGS_ALL_SET, a.Value(_FWP_UINT32, _FLAG_LOOPBACK))])
                add(_filter_key(i, 2), "Trigami: other programs pass", layer, 12, _ACT_PERMIT,
                    [a.Cond(a.guid(_COND_USER_ID), _MATCH_EQUAL, a.Value(_FWP_SD, sd_permit))])
                add(_filter_key(i, 3), "Trigami: block sandboxed commands", layer, 4, _ACT_BLOCK,
                    [a.Cond(a.guid(_COND_USER_ID), _MATCH_EQUAL, a.Value(_FWP_SD, sd_block))])
            _check(a.fw.FwpmTransactionCommit0(h), "committing the filters")
        except BaseException:
            a.fw.FwpmTransactionAbort0(h)
            raise
    finally:
        a.fw.FwpmEngineClose0(h)


def remove() -> None:
    """Delete every Trigami filter, the sublayer and the provider. Needs an administrator. Idempotent."""
    a = _api()
    h = _open(a)
    try:
        _check(a.fw.FwpmTransactionBegin0(h, 0), "starting a filter transaction")
        try:
            _delete_all(a, h)
            _check(a.fw.FwpmTransactionCommit0(h), "committing the removal")
        except BaseException:
            a.fw.FwpmTransactionAbort0(h)
            raise
    finally:
        a.fw.FwpmEngineClose0(h)


# ---- is it really on? ------------------------------------------------------------------------
# Reading the filters needs an administrator (tested: a medium-integrity token gets access denied), so the
# check is functional and needs no rights: a connect from a thread wearing a token with the marker SID must
# be refused (WSAEACCES, 10013) while the same connect with an unmarked token is not. The target is a
# documentation address (RFC 5737), so no real host is contacted; an unmarked connect just times out.
_PROBE_ADDR = ("192.0.2.1", 9)
_WSAEACCES = 10013
_probe_cache: list = []  # [(time, result)]


def _connect_refused(sids: list[str]) -> bool | None:
    """True if a connect under a token restricted with `sids` is refused with 10013, False if it fails or
    works another way, None if the probe itself could not run."""
    import ctypes
    import socket
    from ctypes import wintypes as w
    from . import sandbox
    a = sandbox._win_api()
    adv = a.advapi
    token, owned = sandbox._restricted_token(sids)
    imp = w.HANDLE()
    try:
        adv.DuplicateTokenEx.argtypes = [w.HANDLE, w.DWORD, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.POINTER(w.HANDLE)]
        adv.ImpersonateLoggedOnUser.argtypes = [w.HANDLE]
        if not adv.DuplicateTokenEx(token, 0xF01FF, None, 2, 2, ctypes.byref(imp)):
            return None
        out: list = []

        def work():
            try:
                if not adv.ImpersonateLoggedOnUser(imp):
                    return
                try:
                    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    s.settimeout(1.5)
                    try:
                        s.connect(_PROBE_ADDR)
                        out.append(False)
                    except OSError as exc:
                        out.append(getattr(exc, "winerror", None) == _WSAEACCES or exc.errno == _WSAEACCES)
                    finally:
                        s.close()
                finally:
                    adv.RevertToSelf()
            except Exception:
                pass

        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(10)
        return out[0] if out else None
    finally:
        if imp:
            a.k32.CloseHandle(imp)
        a.k32.CloseHandle(token)
        for p in owned:
            a.k32.LocalFree(p)


CHECKING = "checking"
_probe_lock = threading.Lock()


def _probe_now() -> bool | None:
    import time
    from . import sandbox
    try:
        neutral = sandbox._new_sid()
        marked = _connect_refused(sandbox.restricting_sids(neutral, True))
        plain = _connect_refused(sandbox.restricting_sids(neutral, False))
    except Exception:
        marked = plain = None
    result = None if (marked is None or plain is None or plain) else marked
    _probe_cache[:] = [(time.time(), result)]
    return result


def probe(max_age: float = 30.0, wait: bool = True):
    """True: a marked command's connections are refused by the filters on this PC right now. False: they are
    not (the block is not set up). None: could not tell (not Windows, no route to the probe address, or the
    unmarked control was refused too). With wait=False the last answer comes back at once (a stale one is
    refreshed in the background) and CHECKING stands for 'no answer yet'."""
    import time
    if not IS_WINDOWS:
        return None
    fresh = bool(_probe_cache) and time.time() - _probe_cache[0][0] < max_age
    if fresh:
        return _probe_cache[0][1]
    if wait:
        with _probe_lock:
            if _probe_cache and time.time() - _probe_cache[0][0] < max_age:
                return _probe_cache[0][1]
            return _probe_now()
    if _probe_lock.acquire(blocking=False):
        def refresh():
            try:
                _probe_now()
            finally:
                _probe_lock.release()
        threading.Thread(target=refresh, daemon=True).start()
    return _probe_cache[0][1] if _probe_cache else CHECKING


def forget_probe() -> None:
    _probe_cache.clear()


# ---- elevation ------------------------------------------------------------------------------
def _cli(action: str, out_path: str = "") -> int:
    """Entry point of the elevated helper: `install` or `remove`. Writes a short message to out_path."""
    from . import sandbox
    try:
        if action == "install":
            install(sandbox.NET_MARKER_SID)
        elif action == "remove":
            remove()
        elif action == "uninstall":
            from .ui import windows_admin
            windows_admin.forget_all_of_this_user()  # build 126; never raises
            remove()
        else:
            raise NetError("unknown action")
        msg, rc = "ok", ERR_OK
    except PermissionError:
        msg, rc = "this needs an administrator", ERR_NOT_ADMIN
    except Exception as exc:  # report, never leave the caller guessing
        msg, rc = f"{type(exc).__name__}: {exc}", ERR_FAILED
    if out_path:
        try:
            with open(out_path, "w", encoding="utf-8") as fh:
                fh.write(msg[:300])
        except OSError:
            pass
    return rc


def run_elevated(action: str, timeout: float = 180.0) -> tuple[bool, str]:
    """Run install, remove or uninstall in an administrator process (one UAC prompt). Returns (ok, message). The prompt
    shows the Python program of this install; declining it returns (False, ...)."""
    import os
    import tempfile
    if not IS_WINDOWS:
        return False, "Windows only"
    if action not in ("install", "remove", "uninstall"):
        raise ValueError(action)
    import ctypes
    from ctypes import wintypes as w
    from pathlib import Path

    fd, out_path = tempfile.mkstemp(prefix="trigami-net-", suffix=".txt")
    os.close(fd)
    root = str(Path(__file__).resolve().parent.parent)
    boot = "import sys; sys.path.insert(0, %r); from trigami import sandbox_net; sys.exit(sandbox_net._cli(%r, %r))" % (root, action, out_path)

    class SEI(ctypes.Structure):
        _fields_ = [("cbSize", w.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", w.HWND), ("lpVerb", w.LPCWSTR),
                    ("lpFile", w.LPCWSTR), ("lpParameters", w.LPCWSTR), ("lpDirectory", w.LPCWSTR), ("nShow", ctypes.c_int),
                    ("hInstApp", w.HINSTANCE), ("lpIDList", ctypes.c_void_p), ("lpClass", w.LPCWSTR), ("hkeyClass", w.HKEY),
                    ("dwHotKey", w.DWORD), ("hIcon", w.HANDLE), ("hProcess", w.HANDLE)]

    import subprocess
    sei = SEI()
    sei.cbSize = ctypes.sizeof(SEI)
    sei.fMask = 0x40  # SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    from . import frozen
    if frozen.is_frozen():  # a packaged exe has no Python: it runs the helper itself
        sei.lpFile = frozen.executable_path()
        sei.lpParameters = subprocess.list2cmdline([frozen.NET_HELPER, action, out_path])
    else:
        sei.lpFile = sys.executable
        sei.lpParameters = subprocess.list2cmdline(["-I", "-c", boot])
    sei.lpDirectory = os.environ.get("SystemRoot") or r"C:\Windows"
    sei.nShow = 0
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SEI)]
    k32 = ctypes.WinDLL("kernel32")
    k32.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    k32.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    k32.CloseHandle.argtypes = [w.HANDLE]
    try:
        if not shell32.ShellExecuteExW(ctypes.byref(sei)):
            err = ctypes.get_last_error()
            return False, ("You declined the administrator prompt." if err == 1223 else f"Could not ask for administrator rights (Windows error {err}).")
        if k32.WaitForSingleObject(sei.hProcess, int(timeout * 1000)) != 0:
            return False, "The administrator step did not finish."
        code = w.DWORD(0)
        k32.GetExitCodeProcess(sei.hProcess, ctypes.byref(code))
        k32.CloseHandle(sei.hProcess)
        try:
            msg = Path(out_path).read_text(encoding="utf-8")[:300]
        except OSError:
            msg = ""
        return code.value == ERR_OK, ("" if code.value == ERR_OK else (msg or f"The administrator step failed (code {code.value})."))
    finally:
        try:
            os.unlink(out_path)
        except OSError:
            pass
