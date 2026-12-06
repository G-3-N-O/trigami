"""Build 69 D4 item 5: a run posted from a phone or another browser is a phone run for the vault and for desktop control."""
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from trigami import desktop as pkg, session as sess, vault
from trigami.desktop import tool as dtool
from trigami.ui import api, localaccess
from trigami.ui.runner import Runner


class FakeRunner:
    def __init__(self):
        self.started = []
        self.queued = []
        self.stopping = False

    def answer_checkin(self, task): return False
    def wait_if_stopping(self): pass

    def start(self, *a, **kw):
        self.started.append(kw)
        return "run1"

    def queue_add(self, task, model=None, origin="ui"):
        self.queued.append(origin)
        return "q1"


def fake_app(runner):
    chats = SimpleNamespace(context=lambda: "", begin=lambda t: None, restore=lambda p: None, record={"id": "chat1"})
    return SimpleNamespace(runner=runner, run_id=None, pending_resume=False, chats=chats, workspace=".", _eyes_cloud_ok=False)


@pytest.fixture
def post(monkeypatch):
    monkeypatch.setattr(api._models, "check_costly", lambda *a, **k: None)
    monkeypatch.setattr(api, "_use_named_project", lambda *a, **k: None)
    monkeypatch.setattr(api._mainmodel, "sync_saved", lambda *a, **k: None)
    monkeypatch.setattr(api._models, "model_for_run", lambda app, m: "model")
    monkeypatch.setattr(api, "_body", lambda req: {"task": "hello", "queue": req.get("queue")})

    def go(remote, queue=False):
        monkeypatch.setattr(localaccess, "physically_remote", lambda app: remote)
        runner = FakeRunner()
        api.post_run(fake_app(runner), {"queue": queue})
        return runner
    return go


def test_a_remote_post_is_a_phone_run_and_the_desktop_tool_is_not_registered(post, tmp_path, monkeypatch):
    runner = post(True)
    origin = runner.started[0]["origin"]
    assert origin == "remote_ui" and vault.kind_for_run(SimpleNamespace(), origin) == "phone"
    monkeypatch.setattr(sys, "platform", "win32")
    pkg._switch_on = True
    try:
        from trigami.policy import Policy
        from trigami.tools import Toolbox
        policy, tb = Policy(tmp_path), Toolbox(tmp_path)
        sess._attach_desktop(tmp_path, policy, tb, (), sess.desktop_context_for(fake_app(runner), "run1", origin, False, lambda: False, SimpleNamespace(
            pair="", base_url="http://127.0.0.1:1/v1", name="m", hosted=False)))
        assert dtool.TOOL_NAME not in tb.specs
    finally:
        pkg._switch_on = False


def test_a_local_post_is_unchanged(post):
    runner = post(False)
    assert runner.started[0]["origin"] == "ui" and vault.kind_for_run(SimpleNamespace(), "ui") == "screen"


def test_a_remote_message_in_the_queue_starts_as_a_remote_run(monkeypatch):
    app = fake_app(None)
    app.bus = SimpleNamespace(publish=lambda *a, **k: None)
    real = Runner.__new__(Runner)
    real.app = app
    app.runner = real
    real.queue_add("from the phone", None, origin="remote_ui")
    real.queue_add("at the screen", None, origin="ui")
    seen = []
    fake = FakeRunner()
    fake.start = lambda *a, **kw: seen.append(kw["origin"]) or "run1"
    app.runner = fake
    monkeypatch.setattr(api._models, "model_for_run", lambda app, m: "model")
    app.chats.begin = lambda t: None
    for _ in range(2):
        api.start_queued(app, real.queue_pop())
    assert seen == ["remote_ui", "ui"]


def test_the_agent_still_sees_a_typed_task_for_a_remote_run():
    import pathlib
    src = (pathlib.Path(api.__file__).parent / "runner.py").read_text(encoding="utf-8")
    assert 'origin="job" if job else origin' in src and '"remote_ui"' in src
