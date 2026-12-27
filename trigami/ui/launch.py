"""Start the GUI: `trigami gui` or `python -m trigami.ui`.

The server runs on a background thread. The window (pywebview, imported lazily) or the default
browser is opened by an injectable function, so tests never open anything."""

from __future__ import annotations

import argparse
import re
import secrets
import ssl
import os
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass, replace
from pathlib import Path

from .. import brand
from ..cli import clean, default_workspace, workspace_problem
from ..config import ConfigError, config_home, ensure_remote_safe, load_settings
from .lock import StartGuard, has_window, pid_alive, port_open, read_lock, remove_lock, try_focus, where_text, write_lock
from .server import GuiServer, is_loopback_host
from .state import GuiApp
from .store import GuiConfig, ensure_private_dir

TITLE = brand.PRODUCT_NAME
_TOKEN_OK = re.compile(r"[A-Za-z0-9._~-]{16,200}")


class LaunchError(Exception):
    pass


@dataclass
class Instance:
    app: GuiApp
    server: GuiServer
    thread: threading.Thread
    home: Path
    host: str
    tls: object = None  # tls.TlsInfo when the network listener serves HTTPS
    local: object = None  # the extra loopback listener for this computer's own window (a network bind only)

    @property
    def port(self) -> int:
        return self.server.port

    @property
    def token(self) -> str:
        return self.server.token

    @property
    def url(self) -> str:
        """The address to open, with the one-time bootstrap token."""
        return f"{self.base_url}/?t={self.token}"

    @property
    def window_url(self) -> str:
        """What this computer's own window opens: the loopback listener when there is one."""
        if self.local is not None:
            return f"http://127.0.0.1:{self.local.port}/?t={self.token}"
        return self.url

    @property
    def base_url(self) -> str:
        host = self.host if not is_loopback_host(self.host) else "127.0.0.1"
        if self.tls is not None and host in ("0.0.0.0", "::"):
            names = [n for n in getattr(self.tls, "names", []) if n != "localhost"]
            host = names[0] if names else host
        scheme = "https" if self.tls is not None else "http"
        return f"{scheme}://[{host}]:{self.port}" if ":" in host else f"{scheme}://{host}:{self.port}"

    def stop(self) -> None:
        """Window closed or process ending: pending confirms resolve as deny, the run is canceled."""
        try:
            from . import update_api  # build 83: the daily update checker thread stops with the instance
            update_api.stop_checker(self.app)
        except Exception:
            pass
        try:
            self.app.shutdown()
        finally:
            if self.local is not None:
                try:
                    self.local.stop()
                except Exception:
                    pass
            trusted = getattr(self.app, "tailscale_cert", None)
            if trusted is not None:
                trusted.stop()
            self.server.stop()
            remove_lock(self.home)


def _start_firewall_check(home, port: int | None = None) -> None:
    """A packaged Windows build that listens on the network makes sure the firewall lets it in (one administrator prompt, only
    when a change is needed, once per exe path and version). Never stops or slows the window: a background thread."""
    import sys
    if sys.platform != "win32":
        return
    try:
        from .. import frozen
        if not frozen.is_frozen():
            return
        exe = frozen.executable_path()
    except Exception:
        return
    from .. import __version__, firewall
    threading.Thread(target=lambda: firewall.ensure(Path(home), exe, __version__, port=port), name="trigami-firewall", daemon=True).start()


def start_instance(*, host: str = "127.0.0.1", port: int = 0, models: str | None = None, model: str | None = None,
                   workspace: str | None = None, home: Path | None = None, trust_env: bool = True,
                   plain_http: bool = False, local_window: bool = False) -> Instance:
    """Check, bind and start serving. Raises LaunchError with a message fit to print."""
    home = Path(home) if home else config_home()
    ensure_private_dir(home)
    configured = GuiConfig(home).auth_token()
    if not is_loopback_host(host):
        # 0.0.0.0, :: and any real address count as remote. A configured token is the gate.
        if not _TOKEN_OK.fullmatch(configured):
            raise LaunchError(
                f"refusing to listen on {host}: only a loopback address is allowed unless gui.json in "
                f"{home} sets auth_token (16 or more letters, digits, dot, dash, underscore or tilde).")
    # Loopback: a fresh random token per launch. Only a non-loopback bind uses the configured one.
    token = configured if (not is_loopback_host(host) and _TOKEN_OK.fullmatch(configured)) else secrets.token_urlsafe(32)
    from . import windows_admin
    if not is_loopback_host(host) and not windows_admin.allow_network_start(home, host, plain_http):
        raise LaunchError("Starting a network dashboard with administrator privileges requires approval on this PC.")
    app = GuiApp(home=home, models_arg=models, model=model, workspace=workspace, trust_env=trust_env, token=token,
                 windows_admin_control=sys.platform == "win32")
    app.bind_host = host
    if not is_loopback_host(host):
        app.admin_remembered = windows_admin.remembered_date(home, host, plain_http)
    if getattr(app, "notifier", None) is not None:
        app.notifier.attach_broker()  # build 44: approval notices
    try:
        app.restore_braveheart()  # build 60: settings are left alone between updates and restarts
    except Exception:
        pass
    problem = workspace_problem(app.workspace)
    if problem:
        raise LaunchError(f"refusing to use {problem} as the workspace. Pick a dedicated folder.")
    try:
        # Before listening: the same remote-safety check the CLI makes before a run. It never stops the window:
        # the user may have turned these settings on from this very page, and a window that will not open gives
        # them no way back. Each run makes the same check and refuses with the reason; Settings > Safety has the
        # opt-in (`remote_allow_auto`) and the switches.
        # Build 33: the note is written only when it is true of every project, that is, when no run could start from
        # this page at all. A project that is blocked while another one is not was a stale line at every start; the
        # run itself says why it was refused (runner._remote_gui_check).
        blocked, passing = "", False
        paths = [app.workspace, *(Path(p["path"]) for p in app.projects.all() if p.get("path"))]
        for ws in dict.fromkeys(paths):
            try:
                loaded = load_settings(ws, home)
                # Listening beyond loopback IS remote access, whatever the policy file's own `remote` flag says.
                ensure_remote_safe(replace(loaded, remote=True) if not is_loopback_host(host) else loaded)
                passing = True
            except ConfigError as exc:
                if "remote" in str(exc):
                    blocked = blocked or str(exc)
                else:
                    passing = True  # a policy file that cannot be read does not stop the window; the next run reports it
        if blocked and not passing:
            print("note: " + clean(blocked).replace("remote is on while", "this window is reachable over the network while", 1)
                  + " Runs will be refused until then.", file=sys.stderr, flush=True)
    except (OSError, ValueError, KeyError, TypeError):
        pass  # the project list could not be read: say nothing; each run makes its own check
    # Build 38: a window on the network serves HTTPS with this computer's own certificate; plain HTTP stays on
    # loopback only, unless the person asked for it by name (--http).
    info = None
    if not is_loopback_host(host) and not plain_http:
        from . import tls
        try:
            info = tls.ensure(home, host)
        except tls.TlsError as exc:
            raise LaunchError(str(exc)) from None
    app.tls_info = info
    # Build 45: a real (Let's Encrypt) certificate for the *.ts.net name when Tailscale can make one, chosen by SNI;
    # the window's own certificate above is untouched and still serves every other name and address.
    trusted = None
    if info is not None and os.environ.get("TRIGAMI_NO_TAILSCALE_CERT") != "1":
        from .tscert import TailscaleCert
        trusted = TailscaleCert(home)
    app.tailscale_cert = trusted
    # Build 51 (review H2): `trigami gui` listens on a free port, which changes every launch. A browser extension paired with this
    # app finds it at the address it was paired with, so while any browser is paired the last port is tried first (a program that
    # took the port in the meantime cannot answer the extension's proofs anyway, but the extension would not find Trigami).
    port_file = Path(home) / "gui-port.txt"
    paired = False
    try:
        from ..extbridge import ExtStore
        paired = bool(ExtStore(home).browsers())
    except Exception:
        paired = False
    wanted_port = 0
    if paired and port == 0:
        try:
            wanted_port = int(port_file.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            wanted_port = 0
        if not 1024 <= wanted_port <= 65535:
            wanted_port = 0
    server = None
    last_exc: Exception | None = None
    for try_port in ((wanted_port, 0) if wanted_port else (port,)):
        try:
            server = GuiServer((host, try_port), app, token, ssl_context=info.context(trusted) if info else None,
                               tls_names=info.names if info else ())
            break
        except (OSError, ssl.SSLError) as exc:
            last_exc = exc
    if server is None:
        raise LaunchError(f"cannot listen on {host}:{port}: {clean(last_exc)}") from None
    app.ext_port_warning = ""
    if port == 0 and is_loopback_host(host):
        # The port is ALWAYS recorded (not only once a browser is paired): the first restart after pairing must find the port that
        # was in use when the browser was paired. It is only TRIED first while a browser is paired.
        if paired and wanted_port and server.port != wanted_port:
            app.ext_port_warning = (f"Trigami could not use its earlier port {wanted_port} (another program has it), so a paired browser "
                                    f"will not find it. Close that program and restart Trigami, or pair the browser again with the new address.")
            try:
                from ..audit import AuditLog
                from ..config import audit_log_path
                AuditLog(audit_log_path(home)).record("browser_ext_port_changed", {"wanted": wanted_port, "got": server.port},
                                                      verdict="deny", auto_allowed=False, confirmed=True,
                                                      reason="the port a paired browser knows was taken by another program")
            except Exception:
                pass
        try:
            port_file.write_text(str(server.port), encoding="utf-8")
        except OSError:
            pass
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2},
                              name="trigami-gui-server", daemon=True)
    thread.start()
    try:
        from .. import tripwire  # build 66 (D2): the full check on start, in the background; a run never waits for it
        tripwire.start_check(home)
    except Exception:
        pass
    app.server, app.port = server, server.port  # the phone console page needs both
    if trusted is not None:
        trusted.start(server)  # background: the first `tailscale cert` can take a while
    local = None
    if local_window and not is_loopback_host(host):
        # The window on this computer uses its own loopback listener over plain HTTP: the embedded browser would
        # refuse the self-signed certificate, and the traffic never leaves the computer anyway.
        # Build 51: the port is remembered (gui-local-port.txt) and tried first, so a browser extension paired on this
        # same computer finds Trigami at the same address after a restart.
        port_file = Path(home) / "gui-local-port.txt"
        try:
            wanted = int(port_file.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            wanted = 0
        for try_port in ((wanted, 0) if 1024 <= wanted <= 65535 else (0,)):
            try:
                local = GuiServer(("127.0.0.1", try_port), app, token, primary=False)
                break
            except OSError:
                local = None
        if local is not None:
            threading.Thread(target=local.serve_forever, kwargs={"poll_interval": 0.2},
                             name="trigami-gui-local", daemon=True).start()
            app.local_port = local.port  # a browser extension on this same computer pairs over this plain-http listener
            if local.port != wanted:
                try:
                    port_file.write_text(str(local.port), encoding="utf-8")
                except OSError:
                    pass
    from . import phone_api
    phone_api.bridge(app).autostart()  # does nothing unless the user turned phone approvals on
    try:  # build 69 (B1): the schedule timer; it waits 45 s, then does nothing unless the person turned schedules on at this screen
        from .. import schedule as _schedule
        _schedule.start_scheduler(app)
    except Exception:  # noqa: BLE001  (a timer problem must never stop the app)
        pass
    app.started_no_window = not local_window  # build 83: the update API reads this (a copy with no window must be supervised to update itself)
    try:  # build 83: finish a pending update, then check for a new version 90 s after start and every 24 h (only when "Check for updates" is on)
        from . import update_api
        update_api.start_checker(app)
    except Exception:  # noqa: BLE001  (a timer problem must never stop the app)
        pass
    from . import ext_api
    ext_api.hub(app)  # build 51: the browser extension bridge exists from the start (no thread, no network until a browser is paired and on)
    ext_api.allow_paired_hosts(app)  # ... and a Tailscale name a paired browser uses is a known Host again after a restart
    inst = Instance(app, server, thread, home, host, tls=info, local=local)

    def _quit_for_update() -> None:  # build 83: called ~1.5 s after the installer helper started; the helper waits for this process to exit
        try:
            inst.stop()
        finally:
            os._exit(0)
    app.quit_for_update = _quit_for_update
    # Build 69 (item 84): the lock says where this copy can be reached and whether it has a window, so a second launch finds a
    # copy that is bound to a LAN address (no loopback listener) instead of calling the lock stale.
    if local is not None:
        write_lock(home, local.port, app.focus_nonce, host="127.0.0.1", scheme="http", window=True,
                   where=f"http://127.0.0.1:{local.port}/")
    else:
        write_lock(home, server.port, app.focus_nonce, host=host.strip("[]"), scheme="https" if info is not None else "http",
                   window=local_window, where=inst.base_url + "/")
    if not is_loopback_host(host):
        _start_firewall_check(home, (server.port or None))  # build 60: the allow rule for this exe (and no stale Block rules)
    return inst


# ---- windows --------------------------------------------------------------------------------
DWMWA_WINDOW_CORNER_PREFERENCE = 33  # Windows 11: how a window's corners are drawn
DWMWCP_ROUND = 2


def _native_hwnd(window) -> int | None:
    """The Win32 window handle of a pywebview (WinForms) window, None when there is none yet."""
    native = getattr(window, "native", None)
    handle = getattr(native, "Handle", None)
    if handle is None:
        return None
    try:
        value = int(handle.ToInt64()) if hasattr(handle, "ToInt64") else int(handle)
    except Exception:
        return None
    return value or None


def _dwm_set_attribute(hwnd: int, attribute: int, value: int) -> int:
    import ctypes
    from ctypes import wintypes
    data = ctypes.c_int(value)
    return int(ctypes.windll.dwmapi.DwmSetWindowAttribute(wintypes.HWND(hwnd), wintypes.DWORD(attribute), ctypes.byref(data),
                                                           wintypes.DWORD(ctypes.sizeof(data))))


def round_window_corners(window, hwnd_of=None, set_attribute=None, is_windows=None) -> bool:
    """Build 69 (C2): ask Windows 11 to round this window's corners (DWMWCP_ROUND). Windows does it by itself for normal windows,
    but not in a virtual machine or a remote session without graphics acceleration. Harmless where it is not supported (older
    Windows, other systems): every problem is ignored and False comes back. The three callables are for tests."""
    try:
        if not (sys.platform == "win32" if is_windows is None else is_windows):
            return False
        hwnd = (hwnd_of or _native_hwnd)(window)
        if not hwnd:
            return False
        (set_attribute or _dwm_set_attribute)(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND)
        return True
    except Exception:
        return False


def pywebview_window(url: str, title: str = TITLE, on_window=None) -> bool:
    """Open a native window with pywebview. False when it is not installed or cannot start.

    The window just loads the URL: no js_api bridge, so the page has no way into Python."""
    try:
        import webview  # type: ignore[import-not-found]  (optional extra: pip install trigami[gui])
    except ImportError:
        return False
    try:
        window = webview.create_window(title, url, width=1240, height=820, min_size=(480, 480))
        try:  # build 69 (C2): round the corners once the native window exists
            window.events.shown += lambda *_a: round_window_corners(window)
        except Exception:
            pass
        if on_window is not None:
            on_window(window)
        webview.start()  # blocks until the window is closed
        return True
    except Exception:
        return False


def _drive_kind(path: str) -> str:
    """"local", "network" or "unknown" for the drive a path is on (Windows only; elsewhere a path is local). Asks the drive type,
    which never waits on a disconnected network share."""
    if sys.platform != "win32":
        return "local"
    p = str(path)
    if p.startswith("\\\\") or p.startswith("//"):
        return "network"
    import ctypes
    root = os.path.splitdrive(p)[0]
    if not root:
        return "unknown"
    kind = ctypes.windll.kernel32.GetDriveTypeW(root + "\\")
    if kind in (2, 3, 6):  # removable, fixed, RAM disk
        return "local"
    return "network" if kind == 4 else "unknown"  # remote; or missing, unknown, CD


def _exists_quickly(path: str, timeout: float = 0.3) -> bool:
    """os.path.isdir on a thread, so a path that hangs (a sleeping disk) costs at most `timeout` seconds."""
    box: list = []
    t = threading.Thread(target=lambda: box.append(os.path.isdir(path)), daemon=True)
    t.start()
    t.join(timeout)
    return bool(box and box[0])


def safe_start_folder(*candidates, drive_kind=None, exists=None) -> str:
    """The first candidate folder that is on a local drive and exists, or "" (never a network or offline path). The folder dialog
    starts here; without one it used to start at a path pywebview made up (the current drive's \\Users\\name), and a check of a
    path on a disconnected share can wait for many seconds."""
    drive_kind, exists = drive_kind or _drive_kind, exists or _exists_quickly
    for raw in candidates:
        if not raw:
            continue
        p = str(raw)
        try:
            if drive_kind(p) == "local" and exists(p):
                return p
        except Exception:
            continue
    return ""


def project_start_folder(app) -> str:
    """Where the folder dialog should open: the current project's parent folder, else the project folder, else the home folder."""
    path = ""
    try:
        proj = app.projects.active()
        path = str((proj or {}).get("path") or "") or str(getattr(app, "workspace", "") or "")
    except Exception:
        path = ""
    parent = str(Path(path).parent) if path else ""
    return safe_start_folder(parent, path, str(Path.home()))


def native_folder_dialog(window_ref: dict, start_dir=None):
    """A function that shows the app window's own folder dialog (pywebview) and returns the chosen path,
    None when it was canceled, or False when there is no such window (a browser tab, or pywebview missing).

    The dialog opens from this side, so the page needs no bridge into Python. The path it returns is
    only a suggestion: the page sends it through the same folder checks as a typed one.

    Build 69 (item 86): `start_dir()` names a local folder to open in (see `project_start_folder`). It is chosen before the dialog is
    asked for, with no wait on a network drive. `pick.last_timing` keeps the milliseconds of the last call: "prepare" (everything
    before the dialog was asked for) and "dialog" (asking for it until the person answers)."""
    def pick():
        t0 = time.perf_counter()
        timing = {"prepare_ms": 0.0, "dialog_ms": 0.0, "start_dir": ""}
        pick.last_timing = timing
        window = window_ref.get("window")
        if window is None:
            return False
        try:
            import webview  # type: ignore[import-not-found]
        except ImportError:
            return False
        # pywebview 6 names it FileDialog.FOLDER and prints a deprecation notice for the old constant.
        kind = getattr(getattr(webview, "FileDialog", None), "FOLDER", None)
        if kind is None:
            kind = getattr(webview, "FOLDER_DIALOG", None)
        if kind is None:
            return False
        try:
            directory = start_dir() if callable(start_dir) else ""
        except Exception:
            directory = ""
        t1 = time.perf_counter()
        timing["prepare_ms"] = round((t1 - t0) * 1000, 1)
        timing["start_dir"] = directory
        result = window.create_file_dialog(kind, directory=directory) if directory else window.create_file_dialog(kind)
        timing["dialog_ms"] = round((time.perf_counter() - t1) * 1000, 1)
        if not result:
            return None
        return str(result[0] if isinstance(result, (list, tuple)) else result)
    pick.last_timing = {}
    return pick


def lock_exists(home) -> bool:
    return read_lock(home) is not None


def _attach_url(home, lock: dict) -> str | None:
    """The address that opens the page of a running copy that has no window, or None when it cannot be known. Only a copy on a
    network address has a sign-in code a second launch may read (the one in gui.json); the random code of a loopback copy
    lives only in that process, and the lock file never holds a token."""
    from .store import GuiConfig
    host = str(lock.get("host") or "127.0.0.1").strip("[]")
    if is_loopback_host(host):
        return None
    token = GuiConfig(home).auth_token()
    if not _TOKEN_OK.fullmatch(token or ""):
        return None
    base = str(lock.get("where") or lock.get("reached") or where_text(lock)).rstrip("/")
    return f"{base}/?t={token}"


def attach_to_running(home, *, no_window: bool, out, window_opener, browser_opener) -> int | None:
    """One running Trigami per user and config home (build 69, item 84). Returns an exit code when a copy is already running and this
    launch is dealt with (focus its window, open a window on its address, or say plainly where it runs), or None when no copy is
    running (no lock, or a stale one whose process is gone): the caller starts and takes the lock over."""
    name = brand.PRODUCT_NAME
    lock = read_lock(home)
    if not lock:
        return None
    if try_focus(lock):
        where = str(lock.get("reached") or where_text(lock))
        if has_window(lock):
            print(f"{name} is already running at {where} (asked its window to focus)", file=out)
            return 0
        if no_window:
            print(f"{name} is already running at {where} (it runs without a window). This second copy was not started.", file=out)
            return 0
        url = _attach_url(home, lock)
        if url is None:
            print(f"{name} is already running at {where}, and it has no window. This second copy was not started. "
                  "Open that address in a browser, or close the running copy first.", file=out)
            return 0
        opened = False
        if url.startswith("http://"):
            opened = bool(window_opener(url, TITLE, None))  # a plain-http page opens in the app's own window
        if not opened:
            browser_opener(url)  # a page with its own (self-signed) certificate opens in the browser
        print(f"{name} is already running at {where} without a window. Opened it for you; no second copy was started.", file=out)
        return 0
    if pid_alive(lock["pid"]) and port_open(lock):
        # The process lives and its port accepts connections, but it did not answer the focus call (busy, or not ours any more
        # in a way that proves it): do not start a second copy beside it.
        print(f"{name} is already running at {where_text(lock)} (process {lock['pid']}) but did not answer just now. "
              "This second copy was not started. Wait a moment and try again.", file=out)
        return 0
    return None


def default_browser(url: str) -> bool:
    try:
        return bool(webbrowser.open(url))
    except Exception:
        return False


def _interactive(stream) -> bool:
    try:
        return bool(stream.isatty())
    except Exception:
        return False


def _wait_forever(inst: Instance) -> None:
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=f"{brand.PRODUCT_NAME} gui", description="Local GUI for the harness.")
    p.add_argument("--host", default="127.0.0.1", help="address to listen on (default 127.0.0.1)")
    p.add_argument("--port", type=int, default=0, help="port to listen on (default: a free one)")
    p.add_argument("--admin-launch", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--no-window", action="store_true", help="serve only; do not open a window or the browser")
    p.add_argument("--print-url", action="store_true", help="print the address to open, with its token")
    p.add_argument("--model", help="model name from the registry to preselect")
    p.add_argument("--models", help="path to models.toml or models.json")
    p.add_argument("--workspace", help="folder the file tools and shell are confined to")
    p.add_argument("--http", action="store_true",
                   help="serve plain HTTP even on a network address (not recommended; HTTPS is the default there)")
    return p


def main(argv: list[str] | None = None, *, window_opener=None, browser_opener=None, wait=None,
         trust_env: bool = True, out=None) -> int:
    """`window_opener(url, title, on_window) -> bool` and `browser_opener(url) -> bool` are injectable.
    `wait(instance)` blocks until the instance should stop; the default waits for Ctrl+C."""
    out = out or sys.stdout
    args = build_parser().parse_args(argv)
    if not 0 <= args.port <= 65535:
        print("error: --port must be from 0 to 65535", file=sys.stderr)
        return 2
    home = config_home()
    window_opener = window_opener or pywebview_window
    browser_opener = browser_opener or default_browser
    handled = attach_to_running(home, no_window=args.no_window, out=out, window_opener=window_opener, browser_opener=browser_opener)
    if handled is not None:
        return handled
    from . import windows_admin
    if windows_admin.offer_desktop_start(home, args):
        return 0
    # No lock, or a stale one (the process is gone): carry on and take it over. The guard makes two starts at the same moment
    # take turns; the second one then finds the first one's lock above.
    guard = StartGuard(home).__enter__()
    if not guard.held:
        for _ in range(40):  # another copy is starting right now: give it a few seconds, then look again
            time.sleep(0.25)
            if lock_exists(home):
                break
        handled = attach_to_running(home, no_window=args.no_window, out=out, window_opener=window_opener, browser_opener=browser_opener)
        if handled is not None:
            return handled
        print(f"Another copy of {brand.PRODUCT_NAME} is starting right now. Wait a moment, then open {brand.PRODUCT_NAME} again.", file=out)
        return 0
    lock = read_lock(home)
    try:
        inst = start_instance(host=args.host, port=args.port, models=args.models, model=args.model,
                              workspace=args.workspace, home=home, trust_env=trust_env,
                              plain_http=args.http, local_window=not args.no_window)
    except LaunchError as exc:
        guard.__exit__(None, None, None)
        if lock and str(exc).startswith("cannot listen") and lock["pid"] != os.getpid() and pid_alive(lock["pid"]):
            # A window that serves only HTTPS on the network cannot be asked to focus over loopback, but its lock is
            # live: say it is already running instead of reporting a port problem (build 40).
            print(f"{brand.PRODUCT_NAME} is already running (process {lock['pid']}); this second copy was not started.",
                  file=out)
            return 0
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except BaseException:
        guard.__exit__(None, None, None)
        raise
    guard.__exit__(None, None, None)
    from .. import autostart
    autostart.record_launch(home, args)  # build 67: this start really happened; record how (never creates a start entry)
    try:  # build 69 (B3): tidy the hidden undo copies in the background; prune_all swallows its own errors
        from .. import undo as _undo
        threading.Thread(target=_undo.prune_all, name="undo-prune", daemon=True).start()
    except Exception:
        pass
    try:  # build 104: QuantLink's installer choice, what is queued to share, PC sync; every part guarded, never blocks the start
        from .. import afterrun
        afterrun.on_start(home)
    except Exception:
        pass
    try:
        if args.print_url or (args.no_window and _interactive(out)):
            # The only place the token is ever printed: asked for with --print-url, or served in a terminal the
            # person is looking at. A redirected stdout (the installed web UI writes logs\gui.log) never gets it.
            print(inst.url, file=out, flush=True)
        elif args.no_window:
            print(f"{brand.PRODUCT_NAME} GUI is running at {inst.base_url}/ (use --print-url for the address with its sign-in code)",
                  file=out, flush=True)
        else:
            print(f"{brand.PRODUCT_NAME} GUI is running at {inst.base_url}/", file=out, flush=True)
        if inst.tls is not None:
            # Not a secret: the fingerprint is what a person compares when the browser shows the certificate.
            names = [n for n in inst.tls.names if n != "localhost"]
            print(f"HTTPS certificate SHA-256 fingerprint: {inst.tls.fingerprint}", file=out, flush=True)
            print(f"Windows thumbprint (shown when you trust it): {inst.tls.thumb_sha1}", file=out, flush=True)
            if names:
                print(f"Open it from another computer as https://{names[0]}:{inst.port}/ (trust the certificate once; "
                      "see the Remote access help page)", file=out, flush=True)
        if args.no_window:
            (wait or _wait_forever)(inst)
            return 0
        window_ref: dict = {}
        inst.app.focus = lambda: _focus(window_ref, browser_opener, inst)
        inst.app.pick_folder = native_folder_dialog(window_ref, start_dir=lambda: project_start_folder(inst.app))
        if window_opener(inst.window_url, TITLE, lambda w: window_ref.update(window=w)):
            return 0  # the window was closed
        # pywebview is not installed (or could not start): fall back to the default browser.
        browser_opener(inst.window_url)
        (wait or _wait_forever)(inst)
        return 0
    finally:
        inst.stop()


def _focus(window_ref: dict, browser_opener, inst: Instance) -> None:
    window = window_ref.get("window")
    if window is not None:
        for name in ("restore", "show"):
            fn = getattr(window, name, None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass
        return
    browser_opener(inst.window_url)


__all__ = ["Instance", "LaunchError", "main", "start_instance", "default_workspace"]
