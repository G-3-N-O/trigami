"""Build 83 (1.19.0), W2: the update check and one-click update, server side (trigami/ui/update_api.py).

No real network, process or installer: update.fetch_detail / download / verify / launch are stubbed; every home is a temp folder.
"""
import ast
import json
import os
import re
import threading
import time
import types
from pathlib import Path

import pytest

from trigami import frozen, schedule as sc, update
from trigami.ui import api, console_link, localaccess, update_api
from trigami.ui.store import ApiError, GuiConfig

ROOT = Path(__file__).resolve().parent.parent
TEST_BASE = "http://127.0.0.1:9"
NEW_V, NEW_B = "2.99.0", 900


@pytest.fixture(autouse=True)
def _reset_request():
    yield
    console_link.set_request_remote(None)
    console_link.set_request_home(False)
    console_link.set_request_method("")


def at_screen():
    console_link.set_request_remote(False)
    console_link.set_request_home(False)
    console_link.set_request_method("POST")


def from_home():
    console_link.set_request_remote(True)
    console_link.set_request_home(True)
    console_link.set_request_method("POST")


def from_elsewhere():
    console_link.set_request_remote(True)
    console_link.set_request_home(False)
    console_link.set_request_method("POST")


class Env:
    def __init__(self, home: Path):
        self.home = home
        self.runner = types.SimpleNamespace(running=False, job_active=False, lock=threading.Lock(), _queue_lock=threading.Lock(),
                                            _queues=lambda: self.queues)
        self.queues: dict = {}
        self.app = types.SimpleNamespace(home=home, config=GuiConfig(home), run_id=None, pending_resume=False, runner=self.runner,
                                         bind_host="127.0.0.1", bus=types.SimpleNamespace(publish=lambda *a, **k: None),
                                         quit_calls=[])
        self.app.quit_for_update = lambda: self.app.quit_calls.append(1)
        self.mgr = update_api.manager(self.app)
        self.mgr.quit_delay_s = 0.01
        self.mgr.wait_poll_s = 0.02
        self.calls = {"download": 0, "verify": 0, "launch": 0}
        self.locked: list = []
        self.verify_error: update.UpdateError | None = None
        self.launch_error: Exception | None = None
        self.launch_args: dict = {}

    def manifest(self, base=TEST_BASE) -> update.Manifest:
        return update.Manifest(version=NEW_V, build=NEW_B, url=f"{base}/download/Trigami-Setup-{NEW_V}.exe", sha256="a" * 64,
                               size=2_097_152, notes="Faster start.\nTwo fixes.", min_version="1.19.0", date="2026-11-30")

    def offer(self, m=None, **extra):
        m = m or self.manifest()
        update.save_state(self.home, {"available": m.to_dict(), "last_check_at": "2026-11-30T10:00:00Z", "last_result": "available", **extra})
        return m

    def body(self, m=None, **extra):
        m = m or self.manifest()
        return {"version": m.version, "build": m.build, **extra}

    def wait_phase(self, *phases, timeout=5.0):
        end = time.time() + timeout
        while time.time() < end:
            if self.mgr.phase in phases:
                return self.mgr.phase
            time.sleep(0.01)
        raise AssertionError(f"phase stayed {self.mgr.phase!r}, wanted {phases}")

    def wait_not_active(self, timeout=5.0):
        end = time.time() + timeout
        while time.time() < end:
            if not self.mgr.active():
                return
            time.sleep(0.01)
        raise AssertionError(f"still {self.mgr.phase!r}")


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path)

    def fake_download(m, home, *, progress=None, cancel=None, **kw):
        e.calls["download"] += 1
        folder = Path(home) / update_api.update.UPDATES_DIR / f"d{e.calls['download']}"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"Trigami-Setup-{m.version}.exe"
        path.write_bytes(b"x")
        if progress:
            progress(m.size // 2, m.size)
            progress(m.size, m.size)
        if cancel is not None and getattr(e, "hold_download", None):
            e.hold_download.wait(5)
            if cancel.is_set():
                import shutil
                shutil.rmtree(folder, ignore_errors=True)
                raise update.UpdateError("the download was canceled", canceled=True)
        return path

    def fake_verify(path, m, cur=None, **kw):
        e.calls["verify"] += 1
        if e.verify_error is not None:
            import shutil
            shutil.rmtree(Path(path).parent, ignore_errors=True)
            raise e.verify_error
        lk = types.SimpleNamespace(path=Path(path), folder=Path(path).parent, closed=False)
        lk.close = lambda: setattr(lk, "closed", True)
        e.locked.append(lk)
        return lk

    def fake_launch(locked, m, **kw):
        e.calls["launch"] += 1
        e.launch_args = kw
        if e.launch_error is not None:
            raise e.launch_error

    monkeypatch.setattr(update, "download", fake_download)
    monkeypatch.setattr(update, "verify", fake_verify)
    monkeypatch.setattr(update, "launch", fake_launch)
    monkeypatch.delenv("TRIGAMI_SUPERVISOR_PAUSE", raising=False)
    monkeypatch.setenv("TRIGAMI_UPDATE_URL", TEST_BASE + "/none")
    return e


def fake_frozen(monkeypatch, env, *, hive="HKCU", registered=True, no_window=False, same_dir=True):
    """Pretend to be an installed copy. The test address then reads as production, so offers use the production host."""
    here = env.home / "install"
    here.mkdir(exist_ok=True)
    monkeypatch.setattr(frozen, "is_frozen", lambda: True)
    monkeypatch.setattr(frozen, "install_dir", lambda: here)
    monkeypatch.setattr(frozen, "executable_path", lambda: str(here / "trigami.exe"))
    reg = update.Registration((here if same_dir else env.home / "elsewhere") if registered else None, hive if registered else None)
    monkeypatch.setattr(update, "registered_install_dir", lambda: reg)
    env.app.started_no_window = no_window
    return here


PROD = "https://trigami.dev"


# ---- status ---------------------------------------------------------------------------------------------------------------
def test_status_shape(env):
    at_screen()
    code, s = update_api.get_update(env.app, None)
    assert code == 200
    assert set(s) == {"enabled", "test_mode", "current", "last_check", "available", "show_notice", "can_install", "why_not", "busy", "phase",
                      "progress", "message", "last_install", "download_page"}
    assert set(s["current"]) == {"version", "build"} and set(s["last_check"]) == {"at", "result", "text"}
    assert s["enabled"] is True and s["test_mode"] is True and s["available"] is None and s["show_notice"] is False
    assert s["last_check"]["result"] == "never" and s["phase"] == "idle" and s["progress"] == {"done": 0, "total": 0}
    assert s["download_page"] == "https://trigami.dev/download" and s["last_install"] is None and s["busy"] is False


def test_status_with_an_offer(env):
    at_screen()
    env.offer()
    s = update_api.get_update(env.app, None)[1]
    assert s["available"] == {"version": NEW_V, "build": str(NEW_B), "notes": "Faster start.\nTwo fixes.", "date": "2026-11-30", "size": 2_097_152,
                              "too_old": False, "min_version": "1.19.0"}
    assert s["show_notice"] is True and s["last_check"]["result"] == "available" and NEW_V in s["last_check"]["text"]
    update.save_state(env.home, {"last_install": {"from": "1.18.1", "to": "1.19.0", "ok": False, "code": 5, "at": "x"}})
    li = update_api.get_update(env.app, None)[1]["last_install"]
    assert li["ok"] is False and "did not finish (installer code 5)" in li["text"] and "You still have 1.18.1." in li["text"]


def test_an_offer_that_is_not_newer_is_not_shown(env):
    at_screen()
    old = update.Manifest(version="1.0.0", build=1, url=f"{TEST_BASE}/download/Trigami-Setup-1.0.0.exe", sha256="b" * 64, size=10)
    env.offer(old)
    assert update_api.get_update(env.app, None)[1]["available"] is None


def test_too_old(env, monkeypatch):
    at_screen()
    m = env.manifest()
    m = update.Manifest(**{**m.to_dict(), "min_version": "99.0.0"})
    env.offer(m)
    s = update_api.get_update(env.app, None)[1]
    assert s["available"]["too_old"] is True and s["can_install"] is False
    with pytest.raises(ApiError) as e:
        update_api.post_install(env.app, None, env.body(m))
    assert e.value.status == 409 and "too old" in e.value.message


def test_skip_and_later_hide_the_notice(env):
    at_screen()
    m = env.offer()
    assert update_api.post_later(env.app, None, {})[1]["show_notice"] is False
    update.save_state(env.home, {"later_until": None})
    assert update_api.get_update(env.app, None)[1]["show_notice"] is True
    assert update_api.post_skip(env.app, None, env.body(m))[1]["show_notice"] is False
    assert update.load_state(env.home)["skipped_version"] == f"{NEW_V}+{NEW_B}"
    with pytest.raises(ApiError) as e:
        update_api.post_skip(env.app, None, {"version": "9.9.9", "build": 1})
    assert e.value.status == 409


# ---- the checker and the switch -----------------------------------------------------------------------------------------------
def counting_fetch(monkeypatch, env):
    n = {"calls": 0}
    m = env.manifest()
    payload = json.dumps(m.to_dict()).encode()

    def fetch_detail(url, **kw):
        n["calls"] += 1
        return payload, "ok"

    monkeypatch.setattr(update, "fetch_detail", fetch_detail)
    return n


def test_switch_off_makes_no_request_at_all(env, monkeypatch):
    n = counting_fetch(monkeypatch, env)
    env.app.config.set_update_check(False)
    chk = update_api.UpdateChecker(env.app)
    for _ in range(4):
        assert chk.tick() is False
    assert n["calls"] == 0
    env.app.config.set_update_check(True)
    assert chk.tick() is True
    assert n["calls"] == 1
    assert update.load_state(env.home)["last_result"] == "available"


def test_the_switch_is_read_again_before_every_check(env, monkeypatch):
    n = counting_fetch(monkeypatch, env)
    chk = update_api.UpdateChecker(env.app)
    chk.tick()
    env.app.config.set_update_check(False)
    chk.tick()
    chk.tick()
    assert n["calls"] == 1


def test_the_thread_is_a_named_daemon_that_checks_after_its_delay_and_stops(env, monkeypatch):
    n = counting_fetch(monkeypatch, env)
    finished = []
    monkeypatch.setattr(update, "finish_pending", lambda home, cur=None: finished.append(home))
    chk = update_api.UpdateChecker(env.app, first_delay_s=0.05, interval_s=3600)
    chk.start()
    assert chk._thread.daemon and chk._thread.name == "trigami-update"
    end = time.time() + 5
    while n["calls"] < 1 and time.time() < end:
        time.sleep(0.01)
    assert n["calls"] == 1 and finished == [env.home]
    chk.stop()
    chk._thread.join(2)
    assert not chk._thread.is_alive()


def test_a_stop_before_the_first_delay_makes_no_request(env, monkeypatch):
    n = counting_fetch(monkeypatch, env)
    monkeypatch.setattr(update, "finish_pending", lambda *a, **k: None)
    chk = update_api.UpdateChecker(env.app, first_delay_s=60)
    chk.start()
    chk.stop()
    chk._thread.join(2)
    assert n["calls"] == 0


def test_check_now_works_with_the_switch_off(env, monkeypatch):
    n = counting_fetch(monkeypatch, env)
    env.app.config.set_update_check(False)
    at_screen()
    s = update_api.post_check(env.app, None)[1]
    assert n["calls"] == 1 and s["enabled"] is False and s["available"]["version"] == NEW_V and s["phase"] == "idle"


def test_check_now_from_a_remote_device_is_refused_but_a_home_device_may(env, monkeypatch):
    n = counting_fetch(monkeypatch, env)
    from trigami import home_trust
    from_elsewhere()
    with pytest.raises(ApiError) as e:
        update_api.post_check(env.app, None)
    assert e.value.status == 403 and n["calls"] == 0
    home_trust.set(env.home, True)
    from_home()
    update_api.post_check(env.app, None)
    assert n["calls"] == 1


def test_settings_switch(env):
    at_screen()
    s = update_api.put_settings(env.app, None, {"check": False})[1]
    assert s["enabled"] is False
    data = json.loads((env.home / "gui.json").read_text(encoding="utf-8"))
    assert data["update_check"] is False and "advanced" not in data  # a top-level key, never inside "advanced"
    assert update_api.put_settings(env.app, None, {"check": True})[1]["enabled"] is True
    for bad in ({}, {"check": "yes"}, {"check": 1}):
        with pytest.raises(ApiError) as e:
            update_api.put_settings(env.app, None, bad)
        assert e.value.status == 400
    from_elsewhere()
    with pytest.raises(ApiError) as e:
        update_api.put_settings(env.app, None, {"check": False})
    assert e.value.status == 403


def test_gui_json_key_is_top_level_and_older_readers_are_unaffected(env):
    cfg = env.app.config
    assert cfg.update_check() is True  # absent = on
    cfg.update("ui", {"theme": "light"})
    cfg.set_update_check(False)
    raw = json.loads((env.home / "gui.json").read_text(encoding="utf-8"))
    assert raw["update_check"] is False and raw["ui"]["theme"] == "light"
    # an older reader (one that knows only ui/advanced/model...) sees what it always saw
    assert GuiConfig(env.home).ui()["theme"] == "light" and "update_check" not in GuiConfig(env.home).advanced()
    cfg.update("ui", {"theme": "dark"})  # a save by something that does not touch the key keeps it
    assert json.loads((env.home / "gui.json").read_text(encoding="utf-8"))["update_check"] is False
    raw["update_check"] = "maybe"
    (env.home / "gui.json").write_text(json.dumps(raw), encoding="utf-8")
    assert GuiConfig(env.home).update_check() is True  # not a boolean: the default


# ---- who may install ----------------------------------------------------------------------------------------------------------
def test_install_names_are_in_the_strict_list():
    assert "update:install" in localaccess.STRICT_ALWAYS and "stays at {name}" in localaccess.STRICT_ALWAYS["update:install"]
    for what in ("check", "settings", "later", "skip", "cancel"):
        assert f"update:{what}" not in localaccess.STRICT_ALWAYS


def test_install_is_refused_from_a_remote_device_and_from_a_trusted_home_device(env, monkeypatch):
    from trigami import home_trust
    fake_frozen(monkeypatch, env)
    m = env.offer(env.manifest(PROD))
    from_elsewhere()
    with pytest.raises(ApiError) as e:
        update_api.post_install(env.app, None, env.body(m))
    assert e.value.status == 403
    home_trust.set(env.home, True)
    from_home()
    with pytest.raises(ApiError) as e:
        update_api.post_install(env.app, None, env.body(m))
    assert e.value.status == 403 and "stays at" in e.value.message
    assert env.calls["download"] == 0 and env.mgr.phase == "idle"
    assert update_api.get_update(env.app, None)[1]["can_install"] is False
    assert update_api.get_update(env.app, None)[1]["why_not"] == update_api.WHY_REMOTE


def test_install_from_the_screen_downloads_verifies_launches_and_quits(env, monkeypatch):
    here = fake_frozen(monkeypatch, env)
    m = env.offer(env.manifest(PROD))
    at_screen()
    s = update_api.get_update(env.app, None)[1]
    assert s["can_install"] is True and s["why_not"] == ""
    code, st = update_api.post_install(env.app, None, env.body(m))
    assert code == 200 and st["phase"] in ("downloading", "verifying", "installing")
    env.wait_phase("installing")
    end = time.time() + 5
    while not env.app.quit_calls and time.time() < end:
        time.sleep(0.01)
    assert env.app.quit_calls == [1]
    assert env.calls == {"download": 1, "verify": 1, "launch": 1}
    assert env.app.update_launching is True
    assert env.launch_args["mode"] == "desktop" and env.launch_args["exe"] == str(here / "trigami.exe") and env.launch_args["pause_file"] is None
    assert not env.locked[0].closed  # the handle stays open until the process exits
    assert env.mgr._held is env.locked[0]  # build 83 security review: held by the manager, not dropped with the worker thread
    assert "Starting the installer" in update_api.get_update(env.app, None)[1]["message"]


def test_a_launch_that_fails_changes_nothing(env, monkeypatch):
    fake_frozen(monkeypatch, env)
    m = env.offer(env.manifest(PROD))
    env.launch_error = update.UpdateError(update.R_NOT_STARTED)
    at_screen()
    update_api.post_install(env.app, None, env.body(m))
    env.wait_phase("failed")
    assert env.app.update_launching is False and env.app.quit_calls == []
    assert env.mgr.message == "The update was not installed: the installer could not be started. Nothing was changed."
    assert env.locked[0].closed and not list((env.home / update_api.update.UPDATES_DIR).iterdir())


def test_supervised_mode_passes_the_pause_file(env, monkeypatch):
    fake_frozen(monkeypatch, env, no_window=True)
    pause = env.home / "logs" / "gui-update.pause"
    monkeypatch.setenv("TRIGAMI_SUPERVISOR_PAUSE", str(pause))
    m = env.offer(env.manifest(PROD))
    at_screen()
    update_api.post_install(env.app, None, env.body(m))
    env.wait_phase("installing")
    assert env.launch_args["mode"] == "supervised" and Path(env.launch_args["pause_file"]) == pause


def test_supervised_launch_creates_the_pause_file_first_and_a_failed_launch_removes_it(env, monkeypatch):
    fake_frozen(monkeypatch, env, no_window=True)
    pause = env.home / "logs" / "gui-update.pause"
    monkeypatch.setenv("TRIGAMI_SUPERVISOR_PAUSE", str(pause))
    m = env.offer(env.manifest(PROD))
    seen = []

    def launch(locked, m_, **kw):
        seen.append(pause.exists())
        if env.launch_error is not None:
            raise env.launch_error

    monkeypatch.setattr(update, "launch", launch)
    at_screen()
    update_api.post_install(env.app, None, env.body(m))
    env.wait_phase("installing")
    assert seen == [True] and pause.exists()
    pause.unlink()
    env.app.update_launching = False
    env.mgr.phase = "idle"
    env.launch_error = update.UpdateError(update.R_NOT_STARTED)
    update_api.post_install(env.app, None, env.body(m))
    env.wait_phase("failed")
    assert seen == [True, True] and not pause.exists() and env.app.update_launching is False


# ---- why not ------------------------------------------------------------------------------------------------------------------
def test_why_not_from_source(env):
    at_screen()
    assert update_api.install_context(env.app) == (None, "This Trigami runs from source, so it cannot install updates.")


def test_why_not_not_registered_other_folder_or_all_users(env, monkeypatch):
    at_screen()
    fake_frozen(monkeypatch, env, registered=False)
    assert update_api.install_context(env.app) == (None, "This copy was not installed with the Trigami installer. Download the new version from trigami.dev.")
    fake_frozen(monkeypatch, env, same_dir=False)
    assert update_api.install_context(env.app)[1].startswith("This copy was not installed")
    fake_frozen(monkeypatch, env, hive="HKLM")
    assert update_api.install_context(env.app) == (None, "Trigami is installed for all users on this computer. Download the new version from trigami.dev.")


def test_why_not_no_window_without_a_valid_supervisor(env, monkeypatch, tmp_path):
    at_screen()
    fake_frozen(monkeypatch, env, no_window=True)
    assert update_api.install_context(env.app) == (None, "This Trigami was started without a window by a script or task, so it cannot restart itself. "
                                                       "Update it with the installer.")
    for bad in ("relative\\gui-update.pause", str(tmp_path / "other.pause"), str(env.home / "logs" / ".." / "x" / "gui-update.pause")):
        monkeypatch.setenv("TRIGAMI_SUPERVISOR_PAUSE", bad)
        assert update_api.install_context(env.app)[0] is None, bad
    good = str(env.home / "logs" / "gui-update.pause")
    monkeypatch.setenv("TRIGAMI_SUPERVISOR_PAUSE", good.upper() if os.name == "nt" else good)
    assert update_api.install_context(env.app) == ("supervised", "")


def test_a_window_with_a_bogus_supervisor_variable_is_desktop_mode(env, monkeypatch):
    fake_frozen(monkeypatch, env, no_window=False)
    monkeypatch.setenv("TRIGAMI_SUPERVISOR_PAUSE", str(env.home / "evil.pause"))
    assert update_api.install_context(env.app) == ("desktop", "")


def test_install_refused_when_not_installable(env, monkeypatch):
    fake_frozen(monkeypatch, env, hive="HKLM")
    m = env.offer(env.manifest(PROD))
    at_screen()
    s = update_api.get_update(env.app, None)[1]
    assert s["can_install"] is False and "installed for all users" in s["why_not"]
    with pytest.raises(ApiError) as e:
        update_api.post_install(env.app, None, env.body(m))
    assert e.value.status == 409 and "installed for all users" in e.value.message and env.calls["download"] == 0


# ---- stale page, busy, when idle, cancel -----------------------------------------------------------------------------------------
def test_version_or_build_mismatch_is_refused(env, monkeypatch):
    fake_frozen(monkeypatch, env)
    m = env.offer(env.manifest(PROD))
    at_screen()
    for body in ({"version": "2.99.1", "build": NEW_B}, {"version": NEW_V, "build": NEW_B + 1}, {"version": NEW_V, "build": str(NEW_B + 1)}):
        with pytest.raises(ApiError) as e:
            update_api.post_install(env.app, None, body)
        assert e.value.status == 409, body
    for body in ({}, {"version": NEW_V}, {"version": 5, "build": NEW_B}, {"version": NEW_V, "build": True}):
        with pytest.raises(ApiError) as e:
            update_api.post_install(env.app, None, body)
        assert e.value.status == 400, body
    with pytest.raises(ApiError) as e:
        update_api.post_install(env.app, None, env.body(m, when_idle="yes"))
    assert e.value.status == 400
    assert env.calls["download"] == 0


def test_no_offer_means_nothing_to_install(env, monkeypatch):
    fake_frozen(monkeypatch, env)
    at_screen()
    with pytest.raises(ApiError) as e:
        update_api.post_install(env.app, None, {"version": NEW_V, "build": NEW_B})
    assert e.value.status == 409


@pytest.mark.parametrize("how", ["run", "queue", "scheduler", "job", "resume", "run_id"])
def test_busy_is_refused_unless_when_idle(env, monkeypatch, how):
    fake_frozen(monkeypatch, env)
    m = env.offer(env.manifest(PROD))
    at_screen()
    if how == "run":
        env.runner.running = True
    elif how == "queue":
        env.queues["chat1"] = [{"id": "q1", "task": "later"}]
    elif how == "scheduler":
        env.app._scheduler = types.SimpleNamespace(_watch={"id": "s"}, _starting=False)
    elif how == "job":
        env.runner.job_active = True
    elif how == "resume":
        env.app.pending_resume = True
    else:
        env.app.run_id = "r1"
    assert update_api.get_update(env.app, None)[1]["busy"] is True
    assert update_api.get_update(env.app, None)[1]["can_install"] is True  # the page offers "Update when the task ends"
    with pytest.raises(ApiError) as e:
        update_api.post_install(env.app, None, env.body(m))
    assert e.value.status == 409 and "task is running" in e.value.message
    assert env.calls["download"] == 0 and env.mgr.phase == "idle"


def test_the_run_lock_held_elsewhere_counts_as_busy(env):
    from trigami.runlock import RunLock
    other = RunLock(env.home)
    assert update_api.work_busy(env.app) is False
    assert other.acquire("a worker")
    try:
        assert update_api.work_busy(env.app) is True
    finally:
        other.release()
    assert update_api.work_busy(env.app) is False
    assert not (env.home / "run.lock").exists() or (env.home / "run.lock").stat().st_size == 0


def test_when_idle_waits_then_offers_again_and_never_installs_by_itself(env, monkeypatch):
    fake_frozen(monkeypatch, env)
    m = env.offer(env.manifest(PROD))
    env.runner.running = True
    at_screen()
    st = update_api.post_install(env.app, None, env.body(m, when_idle=True))[1]
    assert st["phase"] == "waiting_for_run" and "when the task ends" in st["message"]
    time.sleep(0.15)
    assert env.calls["download"] == 0 and env.mgr.phase == "waiting_for_run"
    env.runner.running = False
    env.wait_phase("idle")
    time.sleep(0.15)
    # build 83 security review: the end of the task brings the offer back; nothing is downloaded or started without a new press
    assert env.calls == {"download": 0, "verify": 0, "launch": 0}
    st = update_api.get_update(env.app, None)[1]
    assert st["show_notice"] and st["can_install"] and "Press Update now" in st["message"]


def test_when_idle_is_canceled_by_cancel(env, monkeypatch):
    fake_frozen(monkeypatch, env)
    m = env.offer(env.manifest(PROD))
    env.runner.running = True
    at_screen()
    update_api.post_install(env.app, None, env.body(m, when_idle=True))
    st = update_api.post_cancel(env.app, None)[1]
    assert st["phase"] == "idle" and "Canceled" in st["message"]
    env.runner.running = False
    time.sleep(0.15)
    assert env.calls["download"] == 0


def test_when_idle_is_dropped_when_the_offer_changes(env, monkeypatch):
    fake_frozen(monkeypatch, env)
    m = env.offer(env.manifest(PROD))
    env.runner.running = True
    at_screen()
    update_api.post_install(env.app, None, env.body(m, when_idle=True))
    newer = update.Manifest(**{**m.to_dict(), "version": "2.99.1", "build": 901, "url": f"{PROD}/download/Trigami-Setup-2.99.1.exe"})
    env.offer(newer)
    env.wait_phase("idle")
    env.runner.running = False
    time.sleep(0.15)
    assert env.calls["download"] == 0 and "changed" in env.mgr.message


def test_a_second_install_while_one_runs_is_refused(env, monkeypatch):
    fake_frozen(monkeypatch, env)
    m = env.offer(env.manifest(PROD))
    env.hold_download = threading.Event()
    at_screen()
    update_api.post_install(env.app, None, env.body(m))
    env.wait_phase("downloading")
    with pytest.raises(ApiError) as e:
        update_api.post_install(env.app, None, env.body(m))
    assert e.value.status == 409 and "already running" in e.value.message
    assert update_api.get_update(env.app, None)[1]["busy"] is True
    update_api.post_cancel(env.app, None)
    env.hold_download.set()
    env.wait_phase("idle")
    assert env.mgr.message.startswith("Canceled") and env.calls["verify"] == 0 and not list((env.home / update_api.update.UPDATES_DIR).iterdir())


def test_busy_again_after_the_download_stops_before_launch(env, monkeypatch):
    fake_frozen(monkeypatch, env)
    m = env.offer(env.manifest(PROD))
    real_verify = update.verify

    def verify_then_a_task_starts(path, m_, cur=None, **kw):
        out = real_verify(path, m_, cur)
        env.runner.running = True
        return out

    monkeypatch.setattr(update, "verify", verify_then_a_task_starts)
    at_screen()
    update_api.post_install(env.app, None, env.body(m))
    env.wait_phase("failed")
    env.mgr.install_worker.join(timeout=5)
    assert not env.mgr.install_worker.is_alive()
    assert env.calls["launch"] == 0 and env.app.update_launching is False
    assert env.locked[0].closed and not list((env.home / update_api.update.UPDATES_DIR).iterdir())
    assert env.mgr.message.startswith("The update was not installed: a task started") and env.mgr.message.endswith("Nothing was changed.")


# ---- failures and source mode -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("reason", [update.R_CHECKSUM, update.R_NOT_SIGNED, update.R_BAD_SIGNATURE, update.R_NOT_NEWER])
def test_a_failed_check_leaves_nothing_changed(env, monkeypatch, reason):
    fake_frozen(monkeypatch, env)
    m = env.offer(env.manifest(PROD))
    env.verify_error = update.UpdateError(reason)
    at_screen()
    update_api.post_install(env.app, None, env.body(m))
    env.wait_phase("failed")
    assert env.mgr.message == f"The update was not installed: {reason}. Nothing was changed."
    assert env.calls["launch"] == 0 and not getattr(env.app, "update_launching", False) and env.app.quit_calls == []
    assert not list((env.home / update_api.update.UPDATES_DIR).iterdir())
    st = update_api.get_update(env.app, None)[1]
    assert st["phase"] == "failed" and st["message"] == env.mgr.message
    update_api.post_install(env.app, None, env.body(m))  # a new try starts again from failed
    env.wait_phase("failed")
    assert env.calls["download"] == 2


def test_a_download_failure_is_reported_plainly(env, monkeypatch):
    fake_frozen(monkeypatch, env)
    m = env.offer(env.manifest(PROD))

    def bad(*a, **k):
        raise update.UpdateError(update.R_UNREACHABLE)

    monkeypatch.setattr(update, "download", bad)
    at_screen()
    update_api.post_install(env.app, None, env.body(m))
    env.wait_phase("failed")
    assert env.mgr.message == "The update was not installed: trigami.dev could not be reached. Nothing was changed."


def test_from_source_in_test_mode_verifies_and_never_launches(env):
    m = env.offer()  # test address, not frozen
    at_screen()
    s = update_api.get_update(env.app, None)[1]
    assert s["test_mode"] is True and s["can_install"] is False and "runs from source" in s["why_not"]
    update_api.post_install(env.app, None, env.body(m))
    env.wait_not_active()
    assert env.calls == {"download": 1, "verify": 1, "launch": 0}
    assert env.mgr.message == "Verified. Not started: this Trigami runs from source."
    assert env.locked[0].closed and not list((env.home / update_api.update.UPDATES_DIR).iterdir())
    assert getattr(env.app, "update_launching", False) is False and env.app.quit_calls == []


def test_from_source_without_test_mode_is_refused(env, monkeypatch):
    monkeypatch.delenv("TRIGAMI_UPDATE_URL", raising=False)
    monkeypatch.setattr(update, "Manifest", update.Manifest)
    at_screen()
    m = env.manifest(PROD)
    update.save_state(env.home, {"available": m.to_dict()})
    with pytest.raises(ApiError) as e:
        update_api.post_install(env.app, None, env.body(m))
    assert e.value.status == 409 and "runs from source" in e.value.message and env.calls["download"] == 0


# ---- guards in the runner and the scheduler ---------------------------------------------------------------------------------------
def test_runner_refuses_to_start_while_update_launching(tmp_path):
    from trigami.ui.state import GuiApp
    ws = tmp_path / "ws"
    ws.mkdir()
    app = GuiApp(home=tmp_path / "home", workspace=ws, trust_env=False, token="t" * 20)
    app.update_launching = True
    with pytest.raises(ApiError) as e:
        app.runner.start("do a thing", origin="screen")
    assert e.value.status == 409 and e.value.message == "Trigami is updating"
    assert app.run_id is None


def test_scheduler_tick_skips_while_update_launching(tmp_path):
    from datetime import datetime
    from .test_build69_schedule import Clock, T0, make_app
    app = make_app()
    started = []
    sch = sc.Scheduler(app, clock=Clock(), starter=lambda a, it: started.append(it["id"]) or ("run1", "chat1"))
    sch.store.set_switch("on", True)
    sch.store.add({"name": "n", "task": "do it", "when": {"kind": "every_hours", "hours": 1}})
    later = datetime(2026, 11, 16, 10, 0)
    app.update_launching = True
    assert sch.tick(later) is None and started == []
    app.update_launching = False
    assert sch.tick(later) is not None and len(started) == 1


# ---- routes and the model's reach ---------------------------------------------------------------------------------------------------
def test_routes_are_registered():
    have = {(m, p.pattern) for m, p, _f, _n in api.ROUTES}
    for want in [("GET", "/api/update"), ("POST", "/api/update/check"), ("PUT", "/api/update/settings"), ("POST", "/api/update/later"),
                 ("POST", "/api/update/skip"), ("POST", "/api/update/install"), ("POST", "/api/update/cancel")]:
        assert want in have, want


def test_the_install_call_site_names_the_strict_entry():
    src = (ROOT / "trigami" / "ui" / "update_api.py").read_text(encoding="utf-8")
    calls = [n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "strict"]
    names = {f"{n.args[0].value}:{n.args[1].value}" for n in calls if len(n.args) == 2 and all(isinstance(a, ast.Constant) for a in n.args)}
    assert "update:install" in names


def test_the_model_has_no_way_to_start_an_update():
    """No tool, MCP server tool, CLI command, worker route or broker card for installing an update. Only ui/update_api.py, the route table,
    the launcher and the page may mention the install route."""
    hits = []
    pat = re.compile(r"update[_:/ -]?(install|now)|api/update|update_api", re.I)
    allowed = {"trigami/ui/update_api.py", "trigami/ui/api.py", "trigami/ui/launch.py", "trigami/ui/localaccess.py", "trigami/ui/server.py",
               "trigami/update.py"}
    for path in (ROOT / "trigami").rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        if rel in allowed:
            continue
        if pat.search(path.read_text(encoding="utf-8", errors="replace")):
            hits.append(rel)
    assert not hits, hits
    tools_src = (ROOT / "trigami" / "tools.py").read_text(encoding="utf-8")
    assert not re.search(r"update", tools_src.replace("update_", "").replace("_update", "").replace(".update(", ""), re.I) or "update_api" not in tools_src
    for name in ("mcpserver", "mcp"):
        for path in (ROOT / "trigami" / name).rglob("*.py"):
            assert "update.install" not in path.read_text(encoding="utf-8", errors="replace"), path
    worker = (ROOT / "trigami" / "ui" / "worker_api.py").read_text(encoding="utf-8")
    assert "/api/update" not in worker and "update_api" not in worker


def test_a_phone_page_and_the_cli_do_not_know_the_update_routes():
    for rel in ("trigami/ui/phone.py", "trigami/cli.py"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "api/update" not in text and "update_api" not in text, rel


def test_status_never_fails_a_page_load(env, monkeypatch):
    """Build 83: GET /api/update answers 200 with nothing on offer even when reading the state blows up."""
    def boom(self):
        raise RuntimeError("broken")
    monkeypatch.setattr(update_api.UpdateManager, "status", boom)
    code, st = update_api.get_update(env.app, None)
    assert code == 200 and st["available"] is None and st["show_notice"] is False and st["phase"] == "idle"


def test_status_with_switch_off_and_network_down_is_quiet(env):
    env.app.config.set_update_check(False)
    code, st = update_api.get_update(env.app, None)
    assert code == 200 and st["enabled"] is False and st["show_notice"] is False


def test_dismiss_clears_a_failure_and_check_keeps_it(env):
    """Build 83 review: a failure stays on screen through a check; Close clears it."""
    at_screen()
    env.mgr.phase, env.mgr.message = "failed", "The update was not installed: x. Nothing was changed."
    env.mgr.run_check()
    assert env.mgr.phase == "failed"
    st = update_api.post_dismiss(env.app, None)[1]
    assert st["phase"] == "idle" and st["message"] == ""


def test_unstick_releases_the_guard_and_the_pause_file(env, tmp_path):
    """Build 83 review: a process that could not close for the installer does not refuse tasks forever."""
    pause = tmp_path / "gui-update.pause"
    pause.write_bytes(b"")
    env.app.update_launching = True
    env.mgr._unstick(str(pause))
    assert env.app.update_launching is False and not pause.exists()
    assert env.mgr.phase == "failed" and "could not close" in env.mgr.message
