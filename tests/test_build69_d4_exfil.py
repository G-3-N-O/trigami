"""Build 69 D4 item 4: a read of the screen arms the policy's exfiltration guard. Fakes only."""
from __future__ import annotations

import sys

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


def test_a_screen_read_arms_the_exfiltration_guard(screen):
    policy, tb = screen
    assert policy.check("web_search", {"query": "weather"}).rule != "exfil.after_read"
    tb.specs[NAME].func({"action": "tree", "window": "w1"})
    d = policy.check("web_search", {"query": "weather"})
    assert d.rule == "exfil.after_read" and d.locked
    assert "weather" in d.reason
