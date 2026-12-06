"""Single-instance lock: gui.lock in the config home holds {pid, port, focus_nonce}.

Build 69 adds where the running copy listens ({host, scheme}), whether it has its own window ({window}) and how to name it to a
person ({where}). A copy bound to a LAN address with no window is not on loopback, so a second launch used to find nothing,
call the lock stale and start a second copy on the same config home (item 84).

The lock never holds the session token. The focus nonce can do one thing: POST /api/focus with
the X-Trigami-Focus header asks the running window to come to the front. A second launch
calls it; if the process is gone or the answer is not ours, the lock is stale (a crash) and the
new instance takes it over."""

from __future__ import annotations

import json
import os
import socket
import ssl
import time
import urllib.error
import urllib.request
from pathlib import Path

from .store import atomic_write_text

LOCK_NAME = "gui.lock"
START_NAME = "gui.starting"  # held for the few seconds a copy takes to start, so two starts at once cannot both win
START_STALE_S = 90.0
FOCUS_HEADER = "X-Trigami-Focus"
APP_ID = "trigami"


def lock_path(home: Path) -> Path:
    return Path(home) / LOCK_NAME


def read_lock(home: Path) -> dict | None:
    try:
        data = json.loads(lock_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (isinstance(data, dict) and isinstance(data.get("port"), int) and isinstance(data.get("focus_nonce"), str)
            and isinstance(data.get("pid"), int) and not isinstance(data.get("pid"), bool)):
        return data
    return None


def write_lock(home: Path, port: int, focus_nonce: str, *, host: str = "127.0.0.1", scheme: str = "http",
               window: bool = True, where: str = "") -> None:
    """`host`, `scheme` and `port` say where a second launch can reach this copy. `window` is whether it has its own window;
    `where` is the address a person would open."""
    atomic_write_text(lock_path(home), json.dumps({
        "pid": os.getpid(), "port": port, "focus_nonce": focus_nonce, "host": str(host), "scheme": str(scheme),
        "window": bool(window), "where": str(where)}))


def remove_lock(home: Path) -> None:
    """Remove the lock only when it is ours."""
    held = read_lock(home)
    if held and held["pid"] == os.getpid():
        try:
            lock_path(home).unlink()
        except OSError:
            pass


def pid_alive(pid: int) -> bool:
    """True when a process with this id exists. Never signals the process."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # access denied: it exists
        try:
            code = wintypes.DWORD()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == 259  # STILL_ACTIVE
            return True
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True  # PermissionError: it exists
    return True


def focus_answer(pid: int | None = None) -> dict:
    """The body /api/focus sends, which lets a caller tell this server from any other."""
    return {"ok": True, "app": APP_ID, "pid": os.getpid() if pid is None else pid}


# ---- where is the running copy ----------------------------------------------------------------
def probe_addresses(lock: dict) -> list[tuple[str, str, int]]:
    """Where to ask a running copy to focus: the address it recorded (an older lock has none: plain loopback, as before). One
    address only: a refused connection takes about two seconds to fail on Windows, so more guesses would slow every start."""
    host = str(lock.get("host") or "127.0.0.1").strip("[]")
    scheme = "https" if lock.get("scheme") == "https" else "http"
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    return [(scheme, host, lock["port"])]


def where_text(lock: dict) -> str:
    """Where the running copy is, for a message: the address it recorded for people, else its own address."""
    where = str(lock.get("where") or "").strip()
    if where:
        return where
    scheme, host, port = probe_addresses(lock)[0]
    return f"{scheme}://[{host}]:{port}/" if ":" in host else f"{scheme}://{host}:{port}/"


def has_window(lock: dict) -> bool:
    """True when the running copy has its own window. An older lock never said, and a copy without the field had a window."""
    return lock.get("window") is not False


def port_open(lock: dict, timeout: float = 0.5) -> bool:
    """True when something accepts a connection where the lock says the copy listens (no request is sent)."""
    _scheme, host, port = probe_addresses(lock)[0]
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _opener(scheme: str):
    handlers: list = [urllib.request.ProxyHandler({})]  # never through a proxy
    if scheme == "https":
        # The copy's own certificate is self-signed. This call only asks the copy named in our own lock file to come to the front;
        # the answer is checked by the app id and the pid in the lock, so the certificate would prove nothing extra here.
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    return urllib.request.build_opener(*handlers)


def try_focus(lock: dict, timeout: float = 2.0) -> bool:
    """Ask the running instance to focus. True only when its process is alive and the answer
    proves it is our server (app id and the pid from the lock). The copy is asked where it said it listens (a copy on a LAN
    address is not on loopback), then on loopback. `lock["reached"]` is set to the address that answered."""
    if not pid_alive(lock["pid"]):
        return False
    for scheme, host, port in probe_addresses(lock):
        bracket = f"[{host}]" if ":" in host else host
        req = urllib.request.Request(
            f"{scheme}://{bracket}:{port}/api/focus", data=b"{}", method="POST",
            headers={FOCUS_HEADER: lock["focus_nonce"], "Content-Type": "application/json"})
        opener = _opener(scheme)
        body = None
        for attempt in (0, 1):  # one retry: a reset or refused connection under load is not a stale lock
            try:
                with opener.open(req, timeout=timeout) as resp:
                    if resp.status != 200:
                        break
                    body = json.loads(resp.read(4096).decode("utf-8", "replace"))
                break
            except (urllib.error.HTTPError, ValueError):
                break
            except (urllib.error.URLError, OSError) as exc:
                refused = isinstance(getattr(exc, "reason", exc), ConnectionRefusedError)
                if attempt or refused:  # a refusal means nothing listens there (and takes two seconds on Windows): no second try
                    break
        if (isinstance(body, dict) and body.get("ok") is True and body.get("app") == APP_ID
                and body.get("pid") == lock["pid"]):
            lock["reached"] = f"{scheme}://{bracket}:{port}/"
            return True
    return False


class StartGuard:
    """`with StartGuard(home) as g:` makes the start of a copy exclusive. `g.held` is False when another copy is starting right now
    (its file is fresh and its process alive). A guard file a crash left behind is taken over."""

    def __init__(self, home: Path):
        self.path = Path(home) / START_NAME
        self.held = False

    def __enter__(self) -> "StartGuard":
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                try:
                    pid = int(self.path.read_text(encoding="utf-8").strip() or 0)
                    fresh = time.time() - self.path.stat().st_mtime < START_STALE_S
                except (OSError, ValueError):
                    pid, fresh = 0, False
                if pid and pid != os.getpid() and fresh and pid_alive(pid):
                    return self  # another copy is starting: not held
                try:
                    self.path.unlink()
                except OSError:
                    return self
                continue
            except OSError:
                self.held = True  # the folder cannot hold the file: do not block a start over it
                return self
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(str(os.getpid()))
            self.held = True
            return self
        return self

    def __exit__(self, *exc) -> None:
        if self.held:
            try:
                self.path.unlink()
            except OSError:
                pass
