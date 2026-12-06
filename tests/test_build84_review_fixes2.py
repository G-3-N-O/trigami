"""Build 84 review fixes, round 2: Braveheart's saved-login opening belongs to Braveheart runs only, upgrade detection counts any
existing file, a hostile lines file never stops startup, lines changes are one locked step, and the broker says how a card ended."""
from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

from trigami import bhlines
from trigami.bhlines import KEYS, BHLines
from trigami.session import login_context_for
from trigami.ui import api
from trigami.ui.broker import ConfirmBroker
from trigami.ui.state import GuiApp


def _app(tmp_path, *, braveheart: bool):
    lines = BHLines({k: k != "ask_logins" for k in KEYS})  # the line "Ask before using a saved login" is OFF
    broker = SimpleNamespace(braveheart=braveheart, lines=lines)
    return SimpleNamespace(home=tmp_path, broker=broker, chats=SimpleNamespace(record=None))


def _open(app, origin, job=False):
    return login_context_for(app, "run1", origin, job, lambda: False)().bh_open()


# ---- H1 ----------------------------------------------------------------------------------------------------------------------
def test_a_braveheart_run_at_the_screen_gets_the_opening(tmp_path):
    assert _open(_app(tmp_path, braveheart=True), "ui") is True


def test_a_worker_run_never_gets_the_opening_even_with_braveheart_on(tmp_path):
    app = _app(tmp_path, braveheart=True)
    assert _open(app, "mcp") is False
    assert _open(app, "something-nobody-knows") is False  # kind "unknown"


def test_a_run_that_started_with_braveheart_off_never_gets_it_later(tmp_path):
    app = _app(tmp_path, braveheart=False)
    ctx = login_context_for(app, "run1", "ui", False, lambda: False)()
    app.broker.braveheart = True  # turned on after the run began
    assert ctx.bh_open() is False
    ctx2 = login_context_for(app, "run2", "ui", False, lambda: False)()  # a new run does start as a Braveheart run
    assert ctx2.bh_open() is True


def test_the_opening_closes_when_braveheart_goes_off_mid_run(tmp_path):
    app = _app(tmp_path, braveheart=True)
    ctx = login_context_for(app, "run1", "ui", False, lambda: False)()
    app.broker.braveheart = False
    assert ctx.bh_open() is False


# ---- M1 ----------------------------------------------------------------------------------------------------------------------
def _gui(tmp_path, files):
    home, ws = tmp_path / "home", tmp_path / "ws"
    home.mkdir()
    ws.mkdir()
    for name in files:
        (home / name).write_text("", encoding="utf-8")
    return GuiApp(home=home, models_arg=None, model=None, workspace=ws, trust_env=False, token="t" * 20)


@pytest.mark.parametrize("name", ["gui.json", "audit.jsonl", "something.else"])
def test_an_install_with_only_gui_json_or_any_file_gets_the_upgrade_defaults(tmp_path, name):
    a = _gui(tmp_path, [name])
    try:
        assert a.lines.lines["ask_installs"] is True and a.lines.lines["ask_logins"] is True
        assert a.lines.unanswered == "approve"
    finally:
        a.shutdown()


def test_an_empty_home_is_fresh_and_unanswered_stays_approve(tmp_path):
    a = _gui(tmp_path, [])
    try:
        assert a.lines.lines["ask_installs"] is False and a.lines.unanswered == "approve"
    finally:
        a.shutdown()


# ---- L3 ----------------------------------------------------------------------------------------------------------------------
def test_a_deeply_nested_lines_file_gives_safe_defaults(tmp_path):
    (tmp_path / bhlines.FILE_NAME).write_text("[" * 200000 + "]" * 200000, encoding="utf-8")
    out = bhlines.load(tmp_path, existing_install=False)
    assert out.lines == bhlines.FRESH_DEFAULTS and all(out.on(k) for k in bhlines.PROTECT_KEYS)


def test_non_utf8_bytes_in_the_lines_file_give_safe_defaults(tmp_path):
    (tmp_path / bhlines.FILE_NAME).write_bytes(b"\xff\xfe\x00{")
    assert bhlines.load(tmp_path, existing_install=True).lines["ask_logins"] is True


def test_concurrent_changes_leave_the_file_and_the_broker_agreeing(tmp_path):
    a = _gui(tmp_path, [])
    try:
        errs: list = []

        def flip(key, val):
            try:
                for _ in range(15):
                    a.update_lines(lambda n: n.lines.__setitem__(key, val))
                    a.update_lines(lambda n: n.lines.__setitem__(key, not val))
            except Exception as e:  # noqa: BLE001
                errs.append(e)
        ts = [threading.Thread(target=flip, args=(k, i % 2 == 0)) for i, k in enumerate(KEYS)]
        [t.start() for t in ts]
        [t.join(20) for t in ts]
        assert not errs
        saved = json.loads((a.home / bhlines.FILE_NAME).read_text(encoding="utf-8"))["lines"]
        assert saved == a.lines.lines == a.broker.lines.lines
    finally:
        a.shutdown()


def test_put_uses_the_locked_update(tmp_path):
    a = _gui(tmp_path, [])
    try:
        seen = []
        orig = a.update_lines
        a.update_lines = lambda fn: (seen.append(1), orig(fn))[1]
        api.put_bh_lines(a, api.Request("PUT", "/api/braveheart/lines", body={"wait_s": 30}))
        assert seen and a.lines.wait_s == 30 and a.broker.lines.wait_s == 30
    finally:
        a.shutdown()


# ---- broker.last_by ---------------------------------------------------------------------------------------------------------------
def test_ask_records_how_the_card_ended():
    b = ConfirmBroker(lambda k, d: None, timeout_s=0.2)
    try:
        assert b.ask("r1", "install", "why", "stack.install") is False  # nobody answers: timeout
        assert b.last_by_for("r1") == "timeout"
        b.set_braveheart(True)
        b.set_lines(BHLines({k: k != "ask_installs" for k in KEYS}))
        assert b.ask("r2", "install", "why", "stack.install") is True
        assert b.last_by_for("r2") == "braveheart"
        b.set_lines(BHLines({k: True for k in KEYS}, wait_s=10))
        b.lines.wait_s = 0.05  # a short wait for the test
        t0 = time.monotonic()
        assert b.ask("r3", "install", "why", "stack.install") is True
        assert b.last_by_for("r3") == "braveheart-wait" and time.monotonic() - t0 < 2
        assert b.last_by_for("nobody") == ""
    finally:
        b.shutdown()
