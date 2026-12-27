"""Windows privilege state for the GUI. A setting requests access. Only Windows grants it."""
from __future__ import annotations

import ipaddress
import json
import re
import sys
import unicodedata
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

from .. import uacwatch

_BOX_TITLE = "Trigami administrator access"
_BOX_MAIN = "Start the network dashboard as administrator?"
_BOX_TEXT = "Anyone who can use this dashboard could change the whole PC. Choose No to cancel startup."
_BOX_TICK = "Don't ask again on this computer"
_BOX_NOTE = "If you tick this, Trigami starts as administrator after every restart and update without asking."
_NETWORK_QUESTION = f"{_BOX_MAIN} {_BOX_TEXT}"  # the plain Yes/No box, when the one with the tick cannot be drawn


@dataclass(frozen=True)
class AdminState:
    supported: bool
    braveheart: bool
    standalone: bool
    elevated: bool
    remembered: str = ""  # the date of the "Don't ask again" answer that covers this start, or ""

    @property
    def requested(self) -> bool:
        return self.supported and (self.braveheart or self.standalone)

    @property
    def ready(self) -> bool:
        return not self.supported or self.requested == self.elevated

    def view(self) -> dict:
        return {**asdict(self), "requested": self.requested, "ready": self.ready}


def status(app, *, braveheart: bool) -> AdminState:
    return AdminState(sys.platform == "win32", bool(braveheart),
                      getattr(app, "admin_standalone", False) is True,
                      uacwatch.running_elevated(), getattr(app, "admin_remembered", ""))


def set_standalone(app, body: dict, *, work_busy) -> dict:
    from .store import ApiError

    if sys.platform != "win32":
        raise ApiError(400, "Windows administrator mode is available on Windows only.")
    if not isinstance(body, dict) or set(body) - {"enabled", "confirm"} or type(body.get("enabled")) is not bool:
        raise ApiError(400, "Choose on or off for Windows administrator mode.")
    if body["enabled"] and body.get("confirm") is not True:
        raise ApiError(400, "Confirm Windows administrator mode on this computer first.")
    with app.runner.lock:
        if work_busy(app) or getattr(app, "update_launching", False):
            raise ApiError(409, "Finish the current task and clear queued tasks first.")
        settings = app.settings_for()
        if app.braveheart or (settings and settings.braveheart):
            raise ApiError(409, "Turn Braveheart off before changing the separate administrator option.")
        app.config.set_value("windows_admin", body["enabled"])
        app.admin_standalone = body["enabled"]
    if not body["enabled"]:
        drop_remembered(app)
    app.bus.publish("settings_changed", {"section": "windows_admin"})
    return status(app, braveheart=False).view()


def require_ready(app, settings) -> None:
    """Do not let a new task silently run with the wrong access token."""
    from .store import ApiError

    if not getattr(app, "windows_admin_control", False):
        return
    mode = status(app, braveheart=app.braveheart or settings.braveheart)
    if mode.ready:
        return
    if mode.requested:
        raise ApiError(409, "Administrator access is pending. Close Trigami and open it as administrator on this PC, "
                            "or turn off Braveheart and Windows administrator mode in Settings > Safety.")
    raise ApiError(409, "Windows still has Trigami running as administrator. Close it and reopen normally before sending a task.")


def startup_requested(home) -> bool:
    """Only user-level GUI settings may request the prompt. Never consult project files or HTTP input."""
    from .store import GuiConfig

    if GuiConfig(home).load().get("windows_admin") is True:
        return True
    try:
        flag = (Path(home) / "braveheart.on").read_text(encoding="utf-8").strip()
        return not flag.startswith("{") or isinstance(json.loads(flag), dict)
    except (OSError, ValueError):
        return False


def offer_desktop_start(home, args) -> bool:
    """Hand off an ordinary packaged desktop launch to Windows, with explicit local consent.

    Never forward a workspace path, command, token, bind address or environment override.
    Declining keeps Settings reachable in the ordinary GUI. An internal flag prevents a loop.
    """
    from .. import frozen

    if (sys.platform != "win32" or not frozen.is_frozen() or args.no_window or args.host != "127.0.0.1"
            or args.port or args.models or args.model or args.workspace or args.http or args.print_url
            or args.admin_launch or uacwatch.running_elevated() or not startup_requested(home)):
        return False
    return _request_windows_start()


def _local_confirmation(message: str) -> bool:
    import ctypes
    from ctypes import wintypes as w

    try:
        ask = ctypes.WinDLL("user32", use_last_error=True).MessageBoxW
        ask.argtypes = [w.HWND, w.LPCWSTR, w.LPCWSTR, w.UINT]
        ask.restype = ctypes.c_int
        return ask(None, message, "Trigami administrator access", 0x00000134) == 6  # Yes / No, default No
    except (OSError, AttributeError):
        return False


# ---- the box at the start of a network dashboard with administrator rights (build 126) -------------------------------
def _winreg():
    import winreg
    return winreg


class AdminStartKey:
    """The remembered Yes. HKLM only: a program without administrator rights cannot write there, so it cannot approve itself."""

    PATH = r"SOFTWARE\G3NO SYSTEMS\Trigami\AdminStart"

    def read(self, name: str) -> str:
        reg = _winreg()
        with reg.OpenKeyEx(reg.HKEY_LOCAL_MACHINE, self.PATH, 0, reg.KEY_QUERY_VALUE | reg.KEY_WOW64_64KEY) as key:
            data, kind = reg.QueryValueEx(key, name)
        if kind != reg.REG_SZ:
            raise ValueError("not a text value")
        return data

    def write(self, name: str, text: str) -> None:
        reg = _winreg()
        with reg.CreateKeyEx(reg.HKEY_LOCAL_MACHINE, self.PATH, 0, reg.KEY_SET_VALUE | reg.KEY_WOW64_64KEY) as key:
            reg.SetValueEx(key, name, 0, reg.REG_SZ, text)

    def names(self) -> list[str]:
        reg = _winreg()
        with reg.OpenKeyEx(reg.HKEY_LOCAL_MACHINE, self.PATH, 0, reg.KEY_QUERY_VALUE | reg.KEY_WOW64_64KEY) as key:
            return [reg.EnumValue(key, i)[0] for i in range(reg.QueryInfoKey(key)[1])]

    def delete(self, name: str) -> bool:
        """True when a value was there. Gone already is fine (False); any other failure raises."""
        reg = _winreg()
        try:
            with reg.OpenKeyEx(reg.HKEY_LOCAL_MACHINE, self.PATH, 0, reg.KEY_SET_VALUE | reg.KEY_WOW64_64KEY) as key:
                reg.DeleteValue(key, name)
        except FileNotFoundError:
            return False
        return True


def _user_sid() -> str:
    """The Windows user this process runs as, from its own token."""
    import ctypes
    from ctypes import wintypes as w

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32.GetCurrentProcess.restype = w.HANDLE
    k32.CloseHandle.argtypes = [w.HANDLE]
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    adv.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
    adv.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]
    adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    token = w.HANDLE()
    if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
        raise OSError("no process token")
    try:
        buf = ctypes.create_string_buffer(512)  # TOKEN_USER: a pointer to the SID, then the SID itself
        size = w.DWORD()
        if not adv.GetTokenInformation(token, 1, buf, len(buf), ctypes.byref(size)):  # TokenUser
            raise OSError("no user in the token")
        text = ctypes.c_void_p()
        if not adv.ConvertSidToStringSidW(ctypes.c_void_p.from_buffer(buf), ctypes.byref(text)):
            raise OSError("the user id cannot be read")
        try:
            return ctypes.wstring_at(text)
        finally:
            k32.LocalFree(text)
    finally:
        k32.CloseHandle(token)


def _identity(home) -> tuple[str, str]:
    """(user SID, Trigami folder): one remembered answer for each pair."""
    sid = _user_sid()
    if not sid.startswith("S-"):
        raise ValueError("no user id")
    return sid, str(Path(home).resolve()).lower()


def _can_remember(host: str) -> bool:
    """Only an address: a name can point somewhere else later. An IPv6 zone ("%...") names a local interface, also not kept."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return "%" not in host


def _remembered_since(registry, sid: str, folder: str, host: str, plain_http: bool) -> str:
    """The date of a stored Yes for exactly this start, else "". Every doubt is "", which means: ask."""
    try:
        if not _can_remember(host):
            return ""
        data = registry.read(f"{sid}|{folder}")
        if not isinstance(data, str) or len(data) > 4096:
            return ""
        entry = json.loads(data)
        if (not isinstance(entry, dict) or set(entry) != {"v", "sid", "folder", "host", "plain_http", "date"}
                or type(entry["v"]) is not int or entry["v"] != 1 or entry["sid"] != sid or entry["folder"] != folder
                or entry["host"] != host or entry["plain_http"] is not plain_http):
            return ""
        since = entry["date"]
        if not isinstance(since, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", since):
            return ""
        date.fromisoformat(since)
        return since
    except Exception:
        return ""


def remembered_date(home, host: str, plain_http: bool, *, registry=None) -> str:
    """For the Settings page. "" unless this elevated start is covered by a remembered Yes."""
    if sys.platform != "win32" or not uacwatch.running_elevated():
        return ""
    try:
        sid, folder = _identity(home)
    except Exception:
        return ""
    return _remembered_since(registry or AdminStartKey(), sid, folder, host, bool(plain_http))


def _audit(home, args: dict, *, verdict: str, auto_allowed: bool = False, confirmed: bool | None = None,
           tool: str = "windows_admin_start") -> None:
    try:
        from ..audit import AuditLog
        from ..config import audit_log_path
        AuditLog(audit_log_path(Path(home))).record(tool, args, verdict=verdict, auto_allowed=auto_allowed, confirmed=confirmed)
    except Exception:
        pass  # the log never changes the answer


def _shown(value: str, limit: int = 90) -> str:
    """One harmless line for the box: no control or direction characters, a long value cut in the middle."""
    text = "".join("?" if unicodedata.category(c)[0] == "C" or unicodedata.category(c) in ("Zl", "Zp") else c for c in str(value))
    if len(text) > limit:
        head = limit // 3
        text = text[:head] + "..." + text[-(limit - head - 3):]
    return text


def _details(home, host: str, plain_http: bool) -> str:
    try:
        folder = str(Path(home).resolve())
    except (OSError, RuntimeError, ValueError):
        folder = str(home)
    return f"Address: {_shown(host, 60)}{' (not encrypted)' if plain_http else ''}\nFolder: {_shown(folder, 70)}"  # short enough that Windows does not shorten it again


def _task_config_type():
    """TASKDIALOGCONFIG. commctrl.h packs it to single bytes."""
    import ctypes

    ptr, text, i32, u32 = ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint32
    fields = [("cbSize", u32), ("hwndParent", ptr), ("hInstance", ptr), ("dwFlags", i32), ("dwCommonButtons", i32),
              ("pszWindowTitle", text), ("pszMainIcon", ptr), ("pszMainInstruction", text), ("pszContent", text),
              ("cButtons", u32), ("pButtons", ptr), ("nDefaultButton", i32), ("cRadioButtons", u32),
              ("pRadioButtons", ptr), ("nDefaultRadioButton", i32), ("pszVerificationText", text),
              ("pszExpandedInformation", text), ("pszExpandedControlText", text), ("pszCollapsedControlText", text),
              ("pszFooterIcon", ptr), ("pszFooter", text), ("pfCallback", ptr), ("lpCallbackData", ctypes.c_ssize_t),
              ("cxWidth", u32)]
    return type("TASKDIALOGCONFIG", (ctypes.Structure,), {"_pack_": 1, "_layout_": "ms", "_fields_": fields})


def _task_dialog(details: str, tick: bool) -> tuple[bool, bool]:
    """The Windows box, with a tick when the answer can be remembered. Returns (Yes, ticked); raises when it cannot be drawn.

    TaskDialogIndirect exists only in common controls version 6, which this turns on itself instead of relying on the
    program's manifest. The manifest comes out of shell32.dll in the system folder: a manifest file in a temp folder
    could be swapped by a program without administrator rights."""
    import ctypes
    from ctypes import wintypes as w

    class ACTCTXW(ctypes.Structure):
        _fields_ = [("cbSize", w.ULONG), ("dwFlags", w.DWORD), ("lpSource", w.LPCWSTR), ("wProcessorArchitecture", w.USHORT),
                    ("wLangId", w.USHORT), ("lpAssemblyDirectory", w.LPCWSTR), ("lpResourceName", ctypes.c_void_p),
                    ("lpApplicationName", w.LPCWSTR), ("hModule", w.HMODULE)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetSystemDirectoryW.argtypes = [w.LPWSTR, w.UINT]
    k32.CreateActCtxW.argtypes = [ctypes.POINTER(ACTCTXW)]
    k32.CreateActCtxW.restype = ctypes.c_void_p
    k32.ActivateActCtx.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t)]
    k32.DeactivateActCtx.argtypes = [w.DWORD, ctypes.c_size_t]
    k32.ReleaseActCtx.argtypes = [ctypes.c_void_p]
    system = ctypes.create_unicode_buffer(260)
    if not 0 < k32.GetSystemDirectoryW(system, len(system)) < len(system):
        raise OSError("no system folder")
    act = ACTCTXW(cbSize=ctypes.sizeof(ACTCTXW), dwFlags=0x008, lpSource=system.value + "\\shell32.dll",
                  lpResourceName=124)  # ACTCTX_FLAG_RESOURCE_NAME_VALID
    context = k32.CreateActCtxW(ctypes.byref(act))
    if context in (None, ctypes.c_void_p(-1).value):
        raise OSError("no activation context")
    try:
        cookie = ctypes.c_size_t()
        if not k32.ActivateActCtx(context, ctypes.byref(cookie)):
            raise OSError("activation failed")
        try:
            return _show_task_dialog(ctypes.WinDLL("comctl32.dll"), details, tick)
        finally:
            k32.DeactivateActCtx(0, cookie.value)
    finally:
        k32.ReleaseActCtx(context)


def _show_task_dialog(comctl, details: str, tick: bool) -> tuple[bool, bool]:
    import ctypes
    from ctypes import wintypes as w

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.ShowWindow.argtypes = [w.HWND, ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [w.HWND]
    user32.SetWindowPos.argtypes = [w.HWND, w.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.UINT]

    @ctypes.WINFUNCTYPE(ctypes.c_long, w.HWND, w.UINT, w.WPARAM, w.LPARAM, ctypes.c_ssize_t)
    def created(hwnd, message, _wparam, _lparam, _data):
        if message == 0:  # TDN_CREATED
            # A start with a hidden first window (Start-Process -WindowStyle Hidden) hides the first ShowWindow of the process.
            user32.ShowWindow(hwnd, 1)  # SW_SHOWNORMAL: this one may be swallowed
            user32.ShowWindow(hwnd, 5)  # SW_SHOW
            user32.SetWindowPos(hwnd, w.HWND(-1), 0, 0, 0, 0, 0x0043)  # topmost, same place and size, shown
            user32.SetForegroundWindow(hwnd)
        return 0

    kind = _task_config_type()
    config = kind(cbSize=ctypes.sizeof(kind), dwFlags=0x0008 | 0x01000000,  # Esc and X work; wide enough for the folder
                  dwCommonButtons=0x0002 | 0x0004, nDefaultButton=7,  # Yes and No; No is the default
                  pszWindowTitle=_BOX_TITLE, pszMainIcon=0xFFFF,  # TD_WARNING_ICON
                  pszMainInstruction=_BOX_MAIN, pszContent=f"{_BOX_TEXT}\n\n{details}",  # no hyperlinks: text only
                  pszVerificationText=_BOX_TICK if tick else None, pszFooter=_BOX_NOTE if tick else None,
                  pfCallback=ctypes.cast(created, ctypes.c_void_p))
    draw = comctl.TaskDialogIndirect
    draw.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.c_void_p, ctypes.POINTER(w.BOOL)]
    draw.restype = ctypes.c_long
    button, ticked = ctypes.c_int(), w.BOOL()
    result = draw(ctypes.byref(config), ctypes.byref(button), None, ctypes.byref(ticked))
    if result != 0:
        raise OSError(f"the box could not be drawn ({result & 0xFFFFFFFF:#010x})")
    yes = button.value == 6  # IDYES; No, Esc and the close button all count as No
    return yes, bool(ticked.value)  # a tick counts only with Yes: allow_network_start sees to that


def _ask_network_start(dialog, details: str, tick: bool, *, plain: bool = False) -> tuple[bool, bool, str]:
    """(Yes, ticked, which box). Any doubt is No. `plain` goes straight to the box without a tick."""
    if not plain:
        try:
            yes, ticked = (dialog or _task_dialog)(details, tick)
            return yes is True, tick and ticked is True, "task_dialog"
        except Exception:
            pass
    try:
        return _local_confirmation(f"{_NETWORK_QUESTION}\n\n{details}") is True, False, "message_box"
    except Exception:
        return False, False, "message_box"


def allow_network_start(home, host: str, plain_http: bool, *, registry=None, dialog=None) -> bool:
    """No unattended elevated network listener, unless a Yes for exactly this start was remembered at this PC.
    Never triggered by a browser request."""
    if sys.platform != "win32":
        return True
    elevated = uacwatch.elevation()  # read once: only a clear "not elevated" passes without asking
    if elevated is False:
        return True
    unknown = elevated is None  # Windows did not say: ask, and neither read nor store an approval
    registry = registry or AdminStartKey()
    plain_http = bool(plain_http)
    try:
        sid, folder = _identity(home)
    except Exception:
        sid = folder = ""  # nothing can be looked up or remembered
    since = _remembered_since(registry, sid, folder, host, plain_http) if sid and not unknown else ""
    if since:
        _audit(home, {"asked": "no", "remembered_since": since, "address": host}, verdict="allow", auto_allowed=True)
        return True
    keep = bool(sid) and not unknown and _can_remember(host)  # no tick when it would not be kept
    yes, ticked, box = _ask_network_start(dialog, _details(home, host, plain_http), keep, plain=unknown)
    stored = removed = False
    if yes and ticked and keep:
        try:
            registry.write(f"{sid}|{folder}", json.dumps({"v": 1, "sid": sid, "folder": folder, "host": host,
                                                          "plain_http": plain_http, "date": date.today().isoformat()}))
            stored = bool(_remembered_since(registry, sid, folder, host, plain_http))
        except Exception:
            pass  # the start was answered Yes; the box comes again next time
    elif sid:
        try:
            removed = registry.delete(f"{sid}|{folder}")  # an older Yes must not outlive this answer
        except Exception:
            pass
    _audit(home, {"answer": "yes" if yes else "no", "tick": "yes" if ticked else "no", "stored": "yes" if stored else "no",
                  "box": box, "address": host, **({"removed": "yes"} if removed else {}),
                  **({"elevation": "unknown"} if unknown else {})},
           verdict="allow" if yes else "deny", confirmed=yes)
    return yes


def drop_remembered(app, *, registry=None) -> None:
    """The administrator choice or Braveheart was turned off: forget the remembered answer too. Best effort."""
    if sys.platform != "win32" or not uacwatch.running_elevated():
        return
    try:
        sid, folder = _identity(app.home)
        removed = (registry or AdminStartKey()).delete(f"{sid}|{folder}")
    except Exception:
        return  # it is still there, so the page keeps saying so
    app.admin_remembered = ""
    if removed:
        _audit(app.home, {"remembered": "removed"}, verdict="allow", tool="windows_admin_forget")


def forget_all_of_this_user(*, registry=None) -> None:
    """Uninstall, in a process that is already elevated: this user's answers for every Trigami folder. Never raises."""
    try:
        registry = registry or AdminStartKey()
        prefix = _user_sid() + "|"
        for name in registry.names():
            if prefix.startswith("S-") and name.startswith(prefix):
                registry.delete(name)
    except Exception:
        pass


def forget_remembered(app, *, registry=None) -> dict:
    """Ask again next time. It only lowers the rights, so any signed-in page may do it."""
    from .store import ApiError

    if sys.platform != "win32" or not uacwatch.running_elevated():
        raise ApiError(409, "Trigami is not running as administrator, so it cannot change this now.")
    try:
        sid, folder = _identity(app.home)
        (registry or AdminStartKey()).delete(f"{sid}|{folder}")
    except Exception:
        raise ApiError(409, "Windows did not remove the saved answer. Try again.") from None
    app.admin_remembered = ""
    _audit(app.home, {"remembered": "removed"}, verdict="allow", confirmed=True, tool="windows_admin_forget")
    app.bus.publish("settings_changed", {"section": "windows_admin"})
    return {"remembered": ""}


def _signed_app(sig: dict) -> bool:
    from .. import __version__, brand, update

    ekus = sig.get("ekus") or []
    return (sig.get("status") == "Valid" and sig.get("signer_cn") == update.PUBLISHER
            and str(sig.get("issuer_cn") or "").startswith(update.ISSUER_PREFIX)
            and update.CODE_SIGNING_EKU in ekus and any(e in ekus for e in update.IDENTITY_EKUS)
            and sig.get("product_name") == update.PRODUCT_NAME
            and sig.get("file_description") == "Trigami, the safe-by-default local AI agent harness"
            and sig.get("file_version") == f"{__version__}.{brand.BUILD}")


def _request_windows_start() -> bool:
    from pathlib import Path
    from .. import update

    try:
        # The packaged entry point is argv[0]. Ignore helper executable overrides.
        original = Path(sys.argv[0])
        if not original.is_absolute() or original.drive.startswith("\\\\"):
            return False
        exe = original.resolve(strict=True)
        if exe.name.lower() != "trigami.exe" or not exe.is_file() or exe.drive.startswith("\\\\"):
            return False
        with update._open_locked(exe):
            if not _signed_app(update.authenticode_check(exe)):
                return False
            if not _local_confirmation(
                    "Braveheart or Windows administrator mode is enabled. Open Trigami as administrator? "
                    "Tasks can change this entire PC. Only continue if you trust the projects and tools. "
                    "Choose No to open Settings with standard access."):
                return False
            return _launch_signed_app(exe)
    except (OSError, ValueError, RuntimeError):
        return False


def _launch_signed_app(exe) -> bool:
    import ctypes
    from ctypes import wintypes as w

    launch = ctypes.WinDLL("shell32", use_last_error=True).ShellExecuteW
    launch.argtypes = [w.HWND, w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, ctypes.c_int]
    launch.restype = w.HINSTANCE
    return int(launch(None, "runas", str(exe), "gui --admin-launch", str(exe.parent), 1) or 0) > 32
