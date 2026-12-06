"""Build 69 review round 2 (worker R5-D): desktop-read refusals, resume carry, tripwire adoption, origins. Fakes only."""
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from trigami import desktop as pkg, session as sess
from trigami.desktop import tool as dtool
from trigami.desktop.session import Ctx
from trigami.policy import Policy
from trigami.tools import Toolbox

NAME = "ext-trigami-desktop__desktop"


@pytest.fixture
def screen(tmp_path, monkeypatch):
    pkg._sessions.clear()
    pkg._ended.clear()
    pkg._switch_on = True
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(dtool, "run", lambda home, ctx, args, ask: ("Window title: X", ""))
    policy, tb = Policy(tmp_path), Toolbox(tmp_path)
    sess._attach_desktop(tmp_path, policy, tb, (), lambda: (Ctx(chat_id="c", run_id="r", context="screen"), lambda *a: ""))
    yield policy, tb
    pkg._switch_on = False
    pkg._sessions.clear()
    pkg._ended.clear()


def test_ask_for_help_is_refused_after_a_screen_read_and_provider_is_told(screen):
    _, tb = screen
    calls = []
    provider = SimpleNamespace(ask_for_help=lambda args: calls.append(args) or "answer")
    tb.desktop_provider = provider
    spec = sess._ask_for_help_spec(provider, tb)
    assert spec.func({"question": "q"}) == "answer"
    tb.specs[NAME].func({"action": "tree", "window": "w1"})
    assert tb.desktop_read is True
    assert provider.desktop_read is True
    assert spec.func({"question": "q"}) == sess.DESKTOP_REFUSAL
    assert len(calls) == 1


# ---- 2. automatic resume keeps "ended" and "read" ----
def _runner_pieces():
    from trigami.ui.runner import Runner
    fake = SimpleNamespace(_desktop_carry=(False, False))
    fake._note_desktop_carry = lambda rid, s: Runner._note_desktop_carry(fake, rid, s)
    fake._apply_desktop_carry = lambda rid, s: Runner._apply_desktop_carry(fake, rid, s)
    return fake


def test_resume_after_the_stop_key_keeps_control_ended(screen, tmp_path, monkeypatch):
    policy, tb = screen
    fake = _runner_pieces()
    pkg.mark_ended("r")  # the stop key
    fake._note_desktop_carry("r", SimpleNamespace(toolbox=tb, policy=policy))
    sess.end_desktop_run("r", "run")
    assert fake._desktop_carry == (True, False)
    tb2 = Toolbox(tmp_path)  # the resumed run: a new id and a new toolbox
    s2 = SimpleNamespace(toolbox=tb2, policy=Policy(tmp_path))
    fake._apply_desktop_carry("r2", s2)
    assert pkg.was_ended("r2")
    sess._attach_desktop(tmp_path, s2.policy, tb2, (), lambda: (Ctx(chat_id="c", run_id="r2", context="screen"), lambda *a: ""))
    monkeypatch.undo()  # the real tool, not the fixture's fake; the ended run answers before any session or input exists
    monkeypatch.setattr(sys, "platform", "win32")
    out = dtool.run(tmp_path, Ctx(chat_id="c", run_id="r2", context="screen"), {"action": "windows"}, lambda *a: "")[0]
    assert pkg.session_for("r2") is None
    assert out == dtool.ENDED_SENTENCE


def test_resume_after_a_read_keeps_the_advisor_refusing(screen, tmp_path):
    from trigami import advisor
    policy, tb = screen
    tb.specs[NAME].func({"action": "tree", "window": "w1"})
    fake = _runner_pieces()
    fake._note_desktop_carry("r", SimpleNamespace(toolbox=tb, policy=policy))
    assert fake._desktop_carry[1] is True
    tb2 = Toolbox(tmp_path)
    provider = SimpleNamespace()
    tb2.desktop_provider = provider
    fake._apply_desktop_carry("r2", SimpleNamespace(toolbox=tb2, policy=Policy(tmp_path)))
    assert tb2.desktop_read is True and provider.desktop_read is True
    ask = advisor.make_runner(provider, SimpleNamespace(executor=SimpleNamespace(toolbox=tb2)))
    assert ask({"question": "q"}) == advisor.DESKTOP_REFUSAL


def test_a_fresh_user_start_clears_the_carry():
    import inspect
    from trigami.ui.runner import Runner
    assert "self._desktop_carry = (False, False)" in inspect.getsource(Runner.note_user_start)


# ---- 4 and 5. origins ----
def _queue_runner():
    from trigami.ui.runner import Runner
    real = Runner.__new__(Runner)
    real.app = SimpleNamespace(bus=SimpleNamespace(publish=lambda *a, **k: None), chats=SimpleNamespace(record=None))
    return real


def test_an_edit_from_another_device_makes_a_queued_message_remote():
    real = _queue_runner()
    qid = real.queue_add("at the screen", None, origin="ui")
    assert real._queues()[""][0]["origin"] == "ui"
    real.queue_edit(qid, "same, edited at the screen", "ui")
    assert real._queues()[""][0]["origin"] == "ui"
    real.queue_edit(qid, "changed from a phone", "remote_ui")
    item = real._queues()[""][0]
    assert item["task"] == "changed from a phone" and item["origin"] == "remote_ui"


def test_post_queue_edit_passes_the_request_origin(monkeypatch):
    from trigami.ui import api
    seen = []
    app = SimpleNamespace(runner=SimpleNamespace(queue_edit=lambda *a: seen.append(a)))
    monkeypatch.setattr(api, "_body", lambda req: {"id": "q", "task": "t"})
    monkeypatch.setattr(api, "_request_origin", lambda a: "remote_ui")
    api.post_queue_edit(app, None)
    assert seen == [("q", "t", "remote_ui")]


def test_unknown_queue_origins_are_remote_and_there_are_no_defaults():
    import inspect
    from trigami.ui import api
    from trigami.ui.runner import Runner
    real = _queue_runner()
    real.queue_add("x", None, origin="")
    real.queue_add("y", None, origin="telegramish")
    assert [i["origin"] for i in real._queues()[""]] == ["remote_ui", "remote_ui"]
    assert inspect.signature(Runner.start).parameters["origin"].default is inspect.Parameter.empty
    assert inspect.signature(Runner.queue_add).parameters["origin"].default is inspect.Parameter.empty
    assert 'item.get("origin") or "remote_ui"' in inspect.getsource(api.start_queued)


def test_the_run_is_built_with_its_own_origin_not_last_origin():
    import inspect
    from trigami.ui.runner import Runner
    src = inspect.getsource(Runner.start)
    assert "self._build(model, max_steps, tools_off, stream, origin=origin)" in src
    r = SimpleNamespace(job_active=False, _job_thread=None, _last_origin="ui", _cancel_requested=SimpleNamespace(is_set=lambda: False))
    seen = []
    import trigami.session as s
    orig = s.login_context_for
    s.login_context_for = lambda app, run_id, origin, job, c: seen.append(origin)
    try:
        Runner._login_context(r, None, "run1", "remote_ui")  # another start already wrote "ui" into _last_origin
    finally:
        s.login_context_for = orig
    assert seen == ["remote_ui"]
