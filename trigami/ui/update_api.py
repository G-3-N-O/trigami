"""Build 83 (1.19.0): the update check and the one-click update, server side (build 83 design, section 5).

GET  /api/update            status (any signed-in device)
POST /api/update/check      check now (this computer's screen or a trusted home device; works with the switch off)
PUT  /api/update/settings   {check: bool}  the "Check for updates" switch (screen or home device)
POST /api/update/later      hide the notice for a day (screen or home device)
POST /api/update/skip       {version, build}  hide this one version (screen or home device)
POST /api/update/install    {version, build, when_idle?}  THIS COMPUTER'S OWN SCREEN ONLY ("update:install" is in
                            localaccess.STRICT_ALWAYS: a trusted home device is refused too)
POST /api/update/cancel     cancel a download or the armed "when the task ends" (screen or home device)

What this file does NOT do: it never decides what is trusted. `trigami.update` fetches, downloads and verifies (hash, Authenticode
identity, version) and starts the installer helper; this file decides WHO may start it and WHEN (not during a task). There is no
command-line command, no MCP or worker route, no tool and no approval card for installing an update: the model has no way to start it.
"""
from __future__ import annotations

import os
import shutil
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .. import brand, frozen, update
from . import localaccess
from .store import ApiError

FIRST_CHECK_DELAY_S = 90.0
CHECK_INTERVAL_S = 24 * 3600.0
LATER_S = 24 * 3600.0
WAIT_POLL_S = 5.0
QUIT_DELAY_S = 1.5
STUCK_AFTER_S = 180.0  # build 83 review: the helper waits at most 120 s for this process to exit


ACTIVE_PHASES = ("checking", "downloading", "verifying", "installing", "waiting_for_run")

WHY_REMOTE = "Updates can be started only at this computer's own screen."
WHY_SOURCE = "This Trigami runs from source, so it cannot install updates."
WHY_NOT_INSTALLED = "This copy was not installed with the Trigami installer. Download the new version from trigami.dev."
WHY_ALL_USERS = "Trigami is installed for all users on this computer. Download the new version from trigami.dev."
WHY_NO_WINDOW = ("This Trigami was started without a window by a script or task, so it cannot restart itself. "
                 "Update it with the installer.")
WHY_BUSY = "A task is running or waiting."
WHY_RUNNING = "An update is already running."

LAST_CHECK_TEXT = {
    "current": "you have the latest version.",
    "none": "no update found.",
    "unreachable": "trigami.dev could not be reached.",
}
UNREACHABLE_BOTH = "neither trigami.dev nor GitHub could be reached."


def _audit(app, what: str, args: dict, *, verdict: str = "allow", reason: str = "") -> None:
    try:
        from ..audit import AuditLog
        from ..config import audit_log_path
        AuditLog(audit_log_path(app.home)).record(f"update_{what}", args, verdict=verdict, auto_allowed=False, confirmed=verdict == "allow", reason=reason)
    except Exception:
        pass


def _local(app, what: str, args: dict | None = None) -> str:
    """Non-strict: this computer's screen or a trusted home device (a remote one is refused with the usual message)."""
    return localaccess.require_local(app, localaccess.strict("update", what), args or {}, audit=_audit)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _vtuple(v) -> tuple:
    try:
        return tuple(int(p) for p in str(v).split("."))
    except ValueError:
        return (0, 0, 0)


def current() -> tuple[str, str]:
    """(version, build) of the running Trigami (W1's `update.current_version`, which also honors the source-only pretend variable)."""
    try:
        v = update.current_version()
        if isinstance(v, (tuple, list)) and len(v) == 2:
            return str(v[0]), str(v[1])
        if isinstance(v, str) and "+" in v:
            a, b = v.split("+", 1)
            return a, b
    except Exception:
        pass
    from .. import __version__
    return __version__, str(brand.BUILD)


# ---- the install context ----------------------------------------------------------------------------------------------------
def _same_path(a, b) -> bool:
    try:
        return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))
    except OSError:
        return False


def supervisor_pause_file(app) -> str | None:
    """The pause file named by TRIGAMI_SUPERVISOR_PAUSE, only when it is an absolute path equal to <config home>\\logs\\gui-update.pause
    (resolved, case-insensitive). Anything else (a relative path, another file) counts as not set."""
    raw = os.environ.get("TRIGAMI_SUPERVISOR_PAUSE", "")
    if not raw or not os.path.isabs(raw):
        return None
    return raw if _same_path(raw, Path(app.home) / "logs" / "gui-update.pause") else None


def install_context(app) -> tuple[str | None, str]:
    """(mode, why_not): mode is "desktop" or "supervised" when this copy can update itself, else None and one plain line."""
    if not frozen.is_frozen():
        return None, WHY_SOURCE
    here = frozen.install_dir()
    try:
        reg, hive = update.registered_install_dir()
    except Exception:
        reg, hive = None, None
    if here is None or not reg or not _same_path(reg, here):
        return None, WHY_NOT_INSTALLED
    hive_s = str(hive or "").upper()
    if "LM" in hive_s or "MACHINE" in hive_s:
        return None, WHY_ALL_USERS
    if "CU" not in hive_s and "USER" not in hive_s:
        return None, WHY_NOT_INSTALLED
    if supervisor_pause_file(app):
        return "supervised", ""
    if getattr(app, "started_no_window", False):
        return None, WHY_NO_WINDOW
    return "desktop", ""


# ---- busy ---------------------------------------------------------------------------------------------------------------
def _run_lock_held_elsewhere(app) -> bool:
    """True when the cross-process run lock (runlock.py) is held. A read of its first byte tells without taking the lock: on Windows
    that byte is locked for the length of a run and a second handle cannot read it. Nothing is held or written here."""
    path = Path(app.home) / "run.lock"
    if os.name != "nt":
        try:
            from ..runlock import RunLock
            probe = RunLock(app.home)
            if probe.acquire("update check"):
                probe.release()
                return False
            return True
        except Exception:
            return False
    try:
        with open(path, "rb") as fh:
            fh.read(1)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return False


def work_busy(app) -> bool:
    """A task is running or queued, a scheduled task is going, a job is going, or another program holds the run lock."""
    runner = getattr(app, "runner", None)
    if runner is not None:
        if getattr(runner, "running", False) or getattr(runner, "job_active", False):
            return True
        try:
            with runner._queue_lock:
                if any(runner._queues().values()):
                    return True
        except Exception:
            pass
    if getattr(app, "run_id", None) is not None or getattr(app, "pending_resume", False):
        return True
    sch = getattr(app, "_scheduler", None)
    if sch is not None and (getattr(sch, "_watch", None) is not None or getattr(sch, "_starting", False)):
        return True
    return _run_lock_held_elsewhere(app)


# ---- the manager (one per app) ------------------------------------------------------------------------------------------
class UpdateManager:
    def __init__(self, app) -> None:
        self.app = app
        self._lock = threading.RLock()
        self._check_lock = threading.Lock()
        self.phase = "idle"
        self.message = ""
        self.progress = (0, 0)
        self._cancel = threading.Event()
        self._target: tuple[str, str] | None = None
        self.wait_poll_s = WAIT_POLL_S
        self.quit_delay_s = QUIT_DELAY_S
        self.stuck_after_s = STUCK_AFTER_S

    # -- reading
    def _state(self) -> dict:
        try:
            s = update.load_state(self.app.home)
            return s if isinstance(s, dict) else {}
        except Exception:
            return {}

    def available(self):
        """The manifest on offer (re-validated from the state file), only when it is newer than this version; else None."""
        d = self._state().get("available")
        if not isinstance(d, dict):
            return None
        try:
            m = update.Manifest.from_dict(d)
            ver, bld = current()
            if not update.is_newer(m.version, int(m.build), ver, int(bld)):
                return None
            return m
        except Exception:
            return None

    def active(self) -> bool:
        return self.phase in ACTIVE_PHASES

    def busy(self) -> bool:
        return self.active() or work_busy(self.app)

    def _message(self) -> str:
        p = self.phase
        if p == "checking":
            return "Checking for updates..."
        if p == "downloading":
            done, total = self.progress
            if total:
                return f"Downloading: {done / 1_048_576:.0f} of {total / 1_048_576:.0f} MB"
            return "Downloading..."
        if p == "verifying":
            return "Checking the download..."
        if p == "installing":
            return "Starting the installer. Trigami will close and open again in about a minute."
        if p == "waiting_for_run":
            return "Trigami will ask you again when the task ends."
        return self.message

    def status(self) -> dict:
        app = self.app
        st = self._state()
        ver, bld = current()
        try:
            _url, test_mode = update.manifest_url()
        except Exception:
            test_mode = False
        try:
            enabled = app.config.update_check()
        except Exception:
            enabled = True
        res = st.get("last_result") if st.get("last_result") in ("current", "available", "none", "unreachable") else "never"
        if not st.get("last_check_at"):
            res = "never"
        m = self.available()
        avail = None
        show = False
        too_old = False
        if m is not None:
            mv = getattr(m, "min_version", None)
            too_old = bool(mv) and _vtuple(ver) < _vtuple(mv)
            avail = {"version": m.version, "build": str(m.build), "notes": m.notes, "date": m.date, "size": m.size,
                     "too_old": too_old, "min_version": mv}
            later = st.get("later_until")
            show = (st.get("skipped_version") != f"{m.version}+{m.build}"
                    and not (isinstance(later, (int, float)) and later > time.time()))
        text = (f"Trigami {m.version} is available." if m is not None else LAST_CHECK_TEXT.get(res, "")) if res != "never" else ""
        if res == "unreachable" and update.github_enabled() and not test_mode:
            text = UNREACHABLE_BOTH  # 2.0.0 (B3): the GitHub Releases mirror was asked too
        if res == "available" and m is None:
            text = LAST_CHECK_TEXT["current"]  # the offer in the file is not newer than this version (an update was installed)
        can, why = self._can_install(m, too_old)
        with self._lock:
            phase, prog = self.phase, self.progress
            message = self._message()
        return {
            "enabled": enabled, "test_mode": bool(test_mode),
            "current": {"version": ver, "build": bld},
            "last_check": {"at": st.get("last_check_at") or None, "result": res, "text": text},
            "available": avail, "show_notice": show,
            "can_install": can, "why_not": why,
            "busy": self.busy(),
            "phase": phase, "progress": {"done": int(prog[0]), "total": int(prog[1])}, "message": message,
            "last_install": self._last_install(st.get("last_install")),
            "download_page": update.DOWNLOAD_PAGE,
        }

    @staticmethod
    def _last_install(li) -> dict | None:
        if not isinstance(li, dict):
            return None
        frm, to, code = str(li.get("from", "")), str(li.get("to", "")), li.get("code")
        ok = li.get("ok") is True
        if ok:
            text = f"Updated to Trigami {to}."
        else:
            why = f" (installer code {code})" if code is not None else ""
            if code is None and isinstance(li.get("error"), str) and li["error"]:
                why = f" ({li['error'][:120]})"
            text = f"The update to {to} did not finish{why}. You still have {frm}."
        return {"from": frm, "to": to, "ok": ok, "text": text, "at": li.get("at")}

    def _can_install(self, m, too_old: bool) -> tuple[bool, str]:
        """Per request: this computer's own screen, an update on offer that is not too old, a copy that can install itself.
        A task being busy does NOT clear this: the page offers "Update when the task ends" then (the `busy` field says so)."""
        if localaccess.via(self.app, localaccess.strict("update", "install")) != "screen":
            return False, WHY_REMOTE
        if m is None or too_old:
            return False, ""
        if self.active():
            return False, WHY_RUNNING
        mode, why = install_context(self.app)
        if mode is None:
            return False, why
        return True, ""

    # -- checking
    def run_check(self, *, auto: bool = False) -> None:
        """One check, synchronous. Refused quietly (nothing happens) while an update phase is active or another check is going."""
        if not self._check_lock.acquire(blocking=False):
            return
        try:
            with self._lock:
                if self.active():
                    return
                failed = self.phase == "failed"  # build 83 review: keep a failure on screen; the check runs underneath
                if not failed:
                    self.phase = "checking"
            try:
                update.check(self.app.home)
            except Exception as exc:  # noqa: BLE001  (a check never raises to a person)
                update.log.info(f"update check failed: {type(exc).__name__}")
            finally:
                with self._lock:
                    if self.phase == "checking":
                        self.phase = "idle"
                        self.message = ""
        finally:
            self._check_lock.release()

    # -- installing
    def start_install(self, m, *, when_idle: bool) -> None:
        mode, _why = install_context(self.app)
        with self._lock:
            if self.active():
                raise ApiError(409, WHY_RUNNING)
            self._cancel = threading.Event()
            self._target = (m.version, str(m.build))
            self.message = ""
            if when_idle and work_busy(self.app):
                self.phase = "waiting_for_run"
                cancel = self._cancel
                threading.Thread(target=self._wait_loop, args=(m, mode, cancel), name="trigami-update-wait", daemon=True).start()
                return
            if work_busy(self.app):
                self.phase = "idle"
                raise ApiError(409, WHY_BUSY + " Wait for it to finish, or choose to update when the task ends.")
            self.phase = "downloading"
            self.progress = (0, int(m.size))
            cancel = self._cancel
        self.install_worker = threading.Thread(target=self._work, args=(m, mode, cancel), name="trigami-update-install", daemon=True)
        self.install_worker.start()

    def _wait_loop(self, m, mode, cancel: threading.Event) -> None:
        """Build 83 security review: when the task ends this does NOT start the update. It goes back to idle with the offer shown
        again, so a person presses Update now at a time no task runs. (A script from a run under Braveheart that reads gui.json can
        call the API as this screen, the known D2 risk; it must not be able to arm an install that then starts on its own.)"""
        while not cancel.wait(self.wait_poll_s):
            now = self.available()
            if now is None or (now.version, str(now.build)) != (m.version, str(m.build)):
                with self._lock:
                    if cancel.is_set() or self.phase != "waiting_for_run":
                        return
                    self.phase, self.message = "idle", "The update on offer changed, so nothing was installed."
                return
            if work_busy(self.app):
                continue
            with self._lock:
                if cancel.is_set() or self.phase != "waiting_for_run":
                    return
                self.phase, self.message = "idle", "The task has ended. Press Update now to update."
            try:  # show the notice again even if "Later" was pressed meanwhile
                update.save_state(self.app.home, {"later_until": None})
            except Exception:  # noqa: BLE001
                pass
            return

    def cancel(self) -> None:
        with self._lock:
            if self.phase in ("downloading", "waiting_for_run"):
                self._cancel.set()
                if self.phase == "waiting_for_run":
                    self.phase, self.message = "idle", "Canceled. Nothing was changed."
            elif self.phase in ("verifying", "installing"):
                raise ApiError(409, "Too late to cancel: the update is being checked or started.")

    def _progress(self, done: int, total: int) -> None:
        self.progress = (int(done), int(total))

    def _unstick(self, pause) -> None:
        app = self.app
        app.update_launching = False
        held, self._held = getattr(self, "_held", None), None
        if held is not None:
            try:
                held.close()
            except Exception:  # noqa: BLE001
                pass
        if pause:
            try:
                Path(pause).unlink()
            except OSError:
                pass
        self._fail("Trigami could not close for the installer")

    def _fail(self, reason: str) -> None:
        with self._lock:
            self.phase = "failed"
            self.message = f"The update was not installed: {reason}. Nothing was changed."

    def _work(self, m, mode, cancel: threading.Event) -> None:
        """Download -> verify -> busy re-check -> launch -> quit. Every failure leaves nothing changed and the folder removed."""
        app = self.app
        home = app.home
        path = None
        locked = None
        pause = None
        launched = False
        try:
            try:
                url, test_mode = update.manifest_url()
            except Exception:
                url, test_mode = update.PRODUCTION_URL, False
            try:
                path = update.download(m, home, progress=self._progress, cancel=cancel, test_mode=test_mode, manifest_url=url)
            except update.UpdateError as exc:
                if cancel.is_set() or getattr(exc, "canceled", False):
                    with self._lock:
                        self.phase, self.message = "idle", "Canceled. Nothing was changed."
                else:
                    self._fail(_reason(exc))
                return
            if cancel.is_set():
                with self._lock:
                    self.phase, self.message = "idle", "Canceled. Nothing was changed."
                return
            with self._lock:
                self.phase = "verifying"
            try:
                locked = update.verify(path, m, current())
            except update.UpdateError as exc:
                self._fail(_reason(exc))
                return
            dry = not frozen.is_frozen()
            if dry:
                with self._lock:
                    self.phase, self.message = "idle", "Verified. Not started: this Trigami runs from source."
                return
            if mode is None:
                self._fail("this copy cannot install updates")
                return
            # The flag is set under the runner's lock (runner.start checks it under the same lock), then work is checked again:
            # a task that began before this point is seen here, one that begins later is refused with "Trigami is updating".
            runner = getattr(app, "runner", None)
            guard = getattr(runner, "lock", None)
            if guard is not None:
                guard.acquire()
            try:
                app.update_launching = True
                if work_busy(app):
                    app.update_launching = False
                    self._fail("a task started while the update was downloading")
                    return
            finally:
                if guard is not None:
                    guard.release()
            pause = None
            try:
                if mode == "supervised":
                    # build 83: the supervisor restarts trigami.exe 5 s after it exits unless this file exists; create it BEFORE the helper starts
                    pause = supervisor_pause_file(app)
                    if not pause:
                        raise update.UpdateError(update.R_NOT_STARTED)
                    Path(pause).parent.mkdir(parents=True, exist_ok=True)
                    Path(pause).write_bytes(b"")
                update.launch(locked, m, mode=mode, home=home, exe=frozen.executable_path(), pause_file=pause, cur=current())
            except Exception as exc:  # noqa: BLE001
                app.update_launching = False
                _remove_pause(pause)
                self._fail(_reason(exc) if isinstance(exc, update.UpdateError) else "the installer could not be started")
                return
            launched = True
            self._held = locked  # build 83 security review: keep the deny-write handle open until this process exits
            with self._lock:
                self.phase = "installing"
            _audit(app, "install", {"from": "%s+%s" % current(), "to": f"{m.version}+{m.build}", "mode": mode})
            quit_fn = getattr(app, "quit_for_update", None)
            if callable(quit_fn):
                threading.Timer(self.quit_delay_s, quit_fn).start()
            # Build 83 review: if this process is somehow still alive long after the helper gave up waiting for it (120 s),
            # undo the launch state so tasks are not refused forever and the supervisor is not left paused.
            w = threading.Timer(self.stuck_after_s, self._unstick, args=(pause,))
            w.daemon = True
            w.start()
        except Exception as exc:  # noqa: BLE001
            update.log.info(f"update failed: {type(exc).__name__}")
            if not launched:
                app.update_launching = False
                _remove_pause(pause)
                self._fail("something unexpected went wrong")
        finally:
            if not launched:
                if locked is not None:
                    try:
                        locked.close()
                    except Exception:
                        pass
                if path is not None:
                    shutil.rmtree(Path(path).parent, ignore_errors=True)
            # when launched, the handle stays open until this process exits (update.launch's helper opens its own)


def _remove_pause(pause) -> None:
    if pause:
        try:
            Path(pause).unlink()
        except OSError:
            pass


def _reason(exc: Exception) -> str:
    r = getattr(exc, "reason", None) or (exc.args[0] if exc.args else "") or "something unexpected went wrong"
    r = str(r).strip().rstrip(".")
    return r[:200] or "something unexpected went wrong"


def manager(app) -> UpdateManager:
    mgr = getattr(app, "_update_mgr", None)
    if mgr is None:
        mgr = app._update_mgr = UpdateManager(app)
    return mgr


# ---- the daily checker ----------------------------------------------------------------------------------------------------
class UpdateChecker:
    """Daemon thread "trigami-update": finishes a pending update once, then checks 90 s after start and every 24 hours. The switch is
    read again before every automatic check; when it is off no request is made at all."""

    def __init__(self, app, *, first_delay_s: float = FIRST_CHECK_DELAY_S, interval_s: float = CHECK_INTERVAL_S) -> None:
        self.app = app
        self.first_delay_s = first_delay_s
        self.interval_s = interval_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="trigami-update", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        try:
            update.finish_pending(self.app.home, current())
        except Exception:  # noqa: BLE001
            pass
        if self._stop.wait(self.first_delay_s):
            return
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001  (a timer must never stop the app)
                pass
            if self._stop.wait(self.interval_s):
                return

    def tick(self) -> bool:
        """One automatic check. False (and no request) when the switch is off."""
        try:
            on = self.app.config.update_check()
        except Exception:
            on = True
        if not on:
            return False
        manager(self.app).run_check(auto=True)
        return True


def start_checker(app, **kw) -> UpdateChecker:
    c = getattr(app, "_update_checker", None)
    if c is None:
        c = app._update_checker = UpdateChecker(app, **kw)
    c.start()
    return c


def stop_checker(app) -> None:
    c = getattr(app, "_update_checker", None)
    if c is not None:
        c.stop()


# ---- routes -------------------------------------------------------------------------------------------------------------
def get_update(app, req):
    """Never fails a page load (build 83): any problem reading the state answers a quiet status with nothing on offer."""
    try:
        return 200, manager(app).status()
    except Exception as exc:  # noqa: BLE001
        update.log.info(f"update status failed: {type(exc).__name__}")
        ver, bld = current()
        return 200, {"enabled": True, "test_mode": False, "current": {"version": ver, "build": bld},
                     "last_check": {"at": None, "result": "never", "text": ""}, "available": None, "show_notice": False,
                     "can_install": False, "why_not": "", "busy": False, "phase": "idle", "progress": {"done": 0, "total": 0},
                     "message": "", "last_install": None, "download_page": update.DOWNLOAD_PAGE}


MIN_MANUAL_CHECK_S = 10.0  # build 83 review: repeated "Check now" presses (or a home device looping) ask trigami.dev at most this often


def post_check(app, req):
    _local(app, "check")
    mgr = manager(app)
    last = getattr(mgr, "_last_manual_check", 0.0)
    if time.monotonic() - last >= MIN_MANUAL_CHECK_S:
        mgr._last_manual_check = time.monotonic()
        mgr.run_check()
    return 200, mgr.status()


def put_settings(app, req, b: dict):
    _local(app, "settings", {"check": b.get("check") if isinstance(b.get("check"), bool) else None})
    on = b.get("check")
    if not isinstance(on, bool):
        raise ApiError(400, "check must be true or false")
    app.config.set_update_check(on)
    _audit(app, "settings", {"check": on})
    return 200, manager(app).status()


def _wanted(mgr: UpdateManager, b: dict):
    """The manifest on offer, only when the body names exactly it (a stale page is refused, never guessed)."""
    v, bl = b.get("version"), b.get("build")
    if not isinstance(v, str) or isinstance(bl, bool) or not isinstance(bl, (str, int)):
        raise ApiError(400, "send the version and build of the update as the notice showed them")
    m = mgr.available()
    if m is None or m.version != v or str(m.build) != str(bl):
        raise ApiError(409, "That is not the update on offer any more. The notice is reloaded.")
    return m


def post_later(app, req, b: dict):
    _local(app, "later")
    update.save_state(app.home, {"later_until": time.time() + LATER_S})
    return 200, manager(app).status()


def post_skip(app, req, b: dict):
    _local(app, "skip")
    m = _wanted(manager(app), b)
    update.save_state(app.home, {"skipped_version": f"{m.version}+{m.build}"})
    return 200, manager(app).status()


def post_dismiss(app, req):
    """Build 83 review: Close on a failed update clears the failure (the offer stays)."""
    _local(app, "dismiss")
    mgr = manager(app)
    with mgr._lock:
        if mgr.phase == "failed" or (mgr.phase == "idle" and mgr.message):
            mgr.phase, mgr.message = "idle", ""
    return 200, mgr.status()


def post_cancel(app, req):
    _local(app, "cancel")
    mgr = manager(app)
    mgr.cancel()
    return 200, mgr.status()


def post_install(app, req, b: dict):
    """STRICT: this computer's own screen only (localaccess.STRICT_ALWAYS names "update:install")."""
    localaccess.require_local(app, localaccess.strict("update", "install"), {"version": str(b.get("version"))[:20]}, audit=_audit)
    mgr = manager(app)
    when_idle = b.get("when_idle", False)
    if not isinstance(when_idle, bool):
        raise ApiError(400, "when_idle must be true or false")
    m = _wanted(mgr, b)
    if mgr.active():
        raise ApiError(409, WHY_RUNNING)
    ver, _bld = current()
    mv = getattr(m, "min_version", None)
    if mv and _vtuple(ver) < _vtuple(mv):
        raise ApiError(409, f"This version is too old to update from here. Download Trigami {m.version} from trigami.dev.")
    mode, why = install_context(app)
    try:
        _url, test_mode = update.manifest_url()
    except Exception:
        test_mode = False
    if mode is None and not (not frozen.is_frozen() and test_mode):
        raise ApiError(409, why)
    with mgr._lock:
        if mgr.phase == "failed":
            mgr.phase, mgr.message = "idle", ""
    mgr.start_install(m, when_idle=when_idle)
    return 200, mgr.status()
