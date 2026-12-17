"""Windows privilege state for the GUI. A setting requests access. Only Windows grants it."""
from __future__ import annotations

import sys
from dataclasses import asdict, dataclass

from .. import uacwatch


@dataclass(frozen=True)
class AdminState:
    supported: bool
    braveheart: bool
    standalone: bool
    elevated: bool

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
                      uacwatch.running_elevated())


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
    import json
    from pathlib import Path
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


def allow_network_start() -> bool:
    """No unattended elevated network listener. Never triggered by a browser request."""
    if sys.platform != "win32" or not uacwatch.running_elevated():
        return True
    return _local_confirmation(
        "Start the network dashboard as administrator? Anyone who can use this dashboard could change "
        "the whole PC. Choose No to cancel startup.")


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
