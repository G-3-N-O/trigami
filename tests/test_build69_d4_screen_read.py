"""Build 69 D4 items 2 and 4: what was read from the screen stays on this computer. Fakes only."""
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from trigami import advisor, desktop as pkg, session as sess
from trigami.desktop import tool as dtool
from trigami.desktop.session import Ctx
from trigami.policy import Policy
from trigami.tools import Toolbox

NAME = "ext-trigami-desktop__desktop"


def _desktop_msgs():
    return [
        {"role": "user", "content": "do it"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": NAME, "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "Window title: SECRETWINDOW"},
        {"role": "user", "content": f"Result of {NAME} (windows): Window title: SECRETTEXT"},
    ]


def test_a_desktop_result_is_absent_from_a_cloud_handoff_but_kept_local():
    from trigami.fallback import _for_handoff
    out = repr(_for_handoff(_desktop_msgs(), local=False))
    assert "SECRETWINDOW" not in out and "SECRETTEXT" not in out
    assert "SECRETWINDOW" in repr(_for_handoff(_desktop_msgs(), local=True))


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


def test_the_advisor_refuses_after_a_screen_read(screen):
    policy, tb = screen
    ask = advisor.make_runner(SimpleNamespace(), SimpleNamespace(executor=SimpleNamespace(toolbox=tb)))
    assert ask({"question": "x"}) != advisor.DESKTOP_REFUSAL  # nothing read yet
    tb.specs[NAME].func({"action": "tree", "window": "w1"})
    assert ask({"question": "x"}) == advisor.DESKTOP_REFUSAL
