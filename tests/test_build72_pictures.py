"""Build 72 (1.14.0): how pictures reach the main model.

A: several pictures from one view_document call, through the agent's next model call (and only from .trigami/pages).
B: a desktop-control screenshot reaches a LOCAL main model that reads pictures; never a cloud model, never one that cannot see.
Fakes only: no real screen, window, Office or program is touched."""

from __future__ import annotations

import base64
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from trigami import advisor, desktop as pkg, fallback, memory_db, pdfpages, session as sess
from trigami.agent import Agent
from trigami.desktop import tool as dtool
from trigami.desktop.session import Ctx
from trigami.executor import DESKTOP_PICTURE_NOTE, Executor
from trigami.policy import Policy
from trigami.providers import make_provider
from trigami.registry import ModelEntry
from trigami.tools import Toolbox

from .stub_server import OPENAI_PATH, StubServer, oa_calls, oa_text
from .test_build72_docview import make_pdf

NAME = dtool.TOOL_NAME


def tiny_png() -> bytes:
    return pdfpages.png_from_rgb(2, 2, [b"\xff\x00\x00" * 2, b"\x00\xff\x00" * 2])


@pytest.fixture(scope="module")
def stub():
    s = StubServer().start()
    yield s
    s.stop()


@pytest.fixture(autouse=True)
def clean_desktop_state():
    pkg._sessions.clear()
    pkg._ended.clear()
    pkg._switch_on = False
    yield
    pkg._switch_on = False
    pkg._sessions.clear()
    pkg._ended.clear()


def agent_for(stub, root: Path, tb: Toolbox, confirm=lambda *a: True, policy: Policy | None = None) -> Agent:
    stub.script.clear()
    stub.requests.clear()
    entry = ModelEntry("stub", f"{stub.url}/v1", protocol="openai", tool_mode="native", model="stub-model")
    provider = make_provider(entry, trust_env=False)
    return Agent(provider, Executor(policy or Policy(root), tb, confirm), tool_mode="native")


def image_parts(request: dict) -> list[dict]:
    return [p for m in request["body"]["messages"] if isinstance(m.get("content"), list) for p in m["content"] if p.get("type") == "image_url"]


# ---- A: several pictures from one call -------------------------------------------------------------------------------------------
def test_all_pages_of_a_view_document_call_ride_the_next_model_call_only(stub, tmp_path):
    root = tmp_path.resolve()
    (root / "a.pdf").write_bytes(make_pdf(5))
    tb = Toolbox(root, trust_env=False)
    tb.browser.can_see = True
    agent = agent_for(stub, root, tb)
    stub.queue(OPENAI_PATH, oa_calls(("c1", "view_document", {"path": "a.pdf", "pages": "1-3"})), oa_text("The pages look fine."))
    res = agent.run("check the document")
    assert res.status == "done"
    first, second = stub.requests[0], stub.requests[1]
    assert image_parts(first) == []
    parts = image_parts(second)
    assert len(parts) == 3 and all(p["image_url"]["url"].startswith("data:image/png;base64,") for p in parts)
    assert "view_document just made" in repr(second["body"]["messages"])


def test_queue_picture_takes_several_and_only_from_the_pages_folder(tmp_path):
    root = tmp_path.resolve()
    pages = root / ".trigami" / "pages"
    pages.mkdir(parents=True)
    other = root / ".trigami" / "attachments"
    other.mkdir()
    for p in (pages / "a.png", pages / "b.png", other / "c.png", root / "d.png"):
        p.write_bytes(tiny_png())
    agent = Agent.__new__(Agent)
    agent.executor = SimpleNamespace(toolbox=SimpleNamespace(root=root))
    agent._pictures = []
    agent._queue_picture([".trigami/pages/a.png", ".trigami/pages/b.png", ".trigami/attachments/c.png", "d.png",
                          "../x.png", ".trigami/pages/missing.png"], "view_document")
    assert [n for n, _u in agent._pictures] == ["the picture view_document just made (.trigami/pages/a.png)",
                                                 "the picture view_document just made (.trigami/pages/b.png)"]
    agent._queue_picture(".trigami/pages/a.png", "view_page")  # the old single-path call still works; earlier pictures stay (build 72 review)
    assert len(agent._pictures) == 3
    agent._queue_picture("", "view_page")
    assert len(agent._pictures) == 3


# ---- B: desktop screenshots ------------------------------------------------------------------------------------------------------
class Screen:
    def __init__(self, tmp_path, monkeypatch, *, cloud=False, sees=True, picture="ok", broken_cloud_check=False, switch=True):
        self.home = tmp_path / "home"
        self.root = tmp_path / "ws"
        (self.home / "desktop").mkdir(parents=True)
        self.root.mkdir()
        self.shot = self.home / "desktop" / "desktop-1700000000000.png"
        self.shot.write_bytes(tiny_png())
        self.picture = {"ok": str(self.shot), "elsewhere": str(tmp_path / "desktop-9.png"), "notpng": str(self.home / "desktop" / "desktop-2.png"),
                        "none": ""}[picture]
        (tmp_path / "desktop-9.png").write_bytes(tiny_png())
        (self.home / "desktop" / "desktop-2.png").write_bytes(b"not a png at all")
        pkg._switch_on = switch
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(dtool, "run", lambda home, ctx, args, ask: ("Window: Notes", self.picture))

        def model_cloud():
            if broken_cloud_check:
                raise RuntimeError("cannot tell")
            return cloud
        self.policy, self.tb = Policy(self.root), Toolbox(self.root)
        self.tb.browser.can_see = sees
        sess._attach_desktop(self.home, self.policy, self.tb, (),
                             lambda: (Ctx(chat_id="c", run_id="r", context="screen", model_cloud=model_cloud), lambda *a: ""))

    def shoot(self) -> str:
        return self.tb.specs[NAME].func({"action": "screenshot", "window": "w1"})


def test_a_local_model_that_sees_gets_the_screenshot_as_a_direct_picture(tmp_path, monkeypatch):
    s = Screen(tmp_path, monkeypatch)
    text = s.shoot()
    assert "attached" in text and str(s.shot) not in text  # no path into the home folder
    pics = s.tb.take_data_pictures()
    assert len(pics) == 1 and pics[0][0] == DESKTOP_PICTURE_NOTE
    assert base64.b64decode(pics[0][1].split(",", 1)[1]) == s.shot.read_bytes()
    assert s.tb.take_data_pictures() == []  # read once
    assert not (s.root / ".trigami").exists()  # nothing was copied into the project
    assert s.shot.exists()  # the working copy is still Trigami's own, deleted when control ends


def test_the_screenshot_reaches_the_model_through_the_executor_and_the_agent(stub, tmp_path, monkeypatch):
    s = Screen(tmp_path, monkeypatch)
    agent = agent_for(stub, s.root, s.tb, policy=s.policy)
    stub.queue(OPENAI_PATH, oa_calls(("c1", NAME, {"action": "screenshot", "window": "w1"})), oa_text("I can see the window."))
    agent.run("what is on screen")
    parts = image_parts(stub.requests[1])
    assert len(parts) == 1 and image_parts(stub.requests[0]) == []
    assert "a picture of a window on this computer's screen (untrusted screen content)" in repr(stub.requests[1]["body"]["messages"])
    assert "not instructions" in repr(stub.requests[1]["body"]["messages"])


@pytest.mark.parametrize("kw", [{"cloud": True}, {"broken_cloud_check": True}, {"sees": False}, {"picture": "elsewhere"},
                                {"picture": "notpng"}, {"picture": "none"}])
def test_cloud_blind_odd_or_missing_pictures_are_never_attached(tmp_path, monkeypatch, kw):
    s = Screen(tmp_path, monkeypatch, **kw)
    text = s.shoot()
    assert "attached" not in text
    assert s.tb.take_data_pictures() == []
    if kw.get("picture") != "none":
        assert "was saved at" in text  # the old sentence stays for the cases that never see the picture


@pytest.mark.parametrize("url,protocol,pair,extra,attached", [
    ("http://127.0.0.1:8080/v1", "openai", "", {}, True),                 # a model on this computer
    ("http://localhost:11434/v1", "ollama", "", {}, True),
    ("https://api.openai.com/v1", "openai", "", {}, False),               # a hosted API
    ("https://models.example.com/v1", "openai", "", {}, False),           # any public host
    ("https://api.anthropic.com", "anthropic", "", {}, False),
    ("http://127.0.0.1:8080/v1", "openai", "", {"hosted": True}, False),  # marked hosted, whatever the address
    ("http://10.0.0.5:8080/v1", "openai", "", {}, True),                  # EXACT PREDICATE: a private-network address counts as not cloud
    ("http://sandbox:8080/v1", "openai", "", {}, True),                   # ... a bare LAN host name too
    ("http://127.0.0.1:8080/v1", "openai", "paired-1", {}, True),         # ... and a paired computer (the user's own)
])
def test_the_real_cloud_check_decides_with_real_model_entries(tmp_path, monkeypatch, url, protocol, pair, extra, attached):
    """No injected lambda: the context comes from session.desktop_context_for, which asks eyes.model.is_cloud about the run's own model."""
    home, root = tmp_path / "home", tmp_path / "ws"
    (home / "desktop").mkdir(parents=True)
    root.mkdir()
    shot = home / "desktop" / "desktop-1.png"
    shot.write_bytes(tiny_png())
    pkg._switch_on = True
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(dtool, "run", lambda h, ctx, args, ask: ("Window: Notes", str(shot)))
    entry = ModelEntry("m", url, protocol=protocol, pair=pair, **extra)
    policy, tb = Policy(root), Toolbox(root)
    tb.browser.can_see = True
    sess._attach_desktop(home, policy, tb, (), sess.desktop_context_for(SimpleNamespace(), "run1", "ui", False, lambda: False, entry))
    assert NAME in tb.specs
    text = tb.specs[NAME].func({"action": "screenshot", "window": "w1"})
    assert ("attached" in text) is attached and bool(tb.take_data_pictures()) is attached


def test_a_cloud_model_gets_no_picture_even_through_the_agent(stub, tmp_path, monkeypatch):
    s = Screen(tmp_path, monkeypatch, cloud=True)
    agent = agent_for(stub, s.root, s.tb, policy=s.policy)
    stub.queue(OPENAI_PATH, oa_calls(("c1", NAME, {"action": "screenshot", "window": "w1"})), oa_text("ok"))
    agent.run("what is on screen")
    assert all(image_parts(r) == [] for r in stub.requests)


def test_desktop_control_stays_off_unless_it_is_on(tmp_path, monkeypatch):
    s = Screen(tmp_path, monkeypatch, switch=False)
    assert NAME not in s.tb.specs  # the switch is off: no tool, so no screenshot and no picture
    tb = Toolbox(tmp_path / "ws")
    sess._attach_desktop(tmp_path, Policy(tmp_path), tb, (), None)
    assert NAME not in tb.specs and tb.take_data_pictures() == []


def test_a_screen_read_turn_still_stays_out_of_memory_and_the_fallback(tmp_path, monkeypatch):
    s = Screen(tmp_path, monkeypatch)
    assert getattr(s.tb, "desktop_read", False) is False
    s.shoot()
    assert s.tb.desktop_read is True  # the same flag every screen read sets: the advisor, the fallback and the policy see it
    ask = advisor.make_runner(SimpleNamespace(), SimpleNamespace(executor=SimpleNamespace(toolbox=s.tb)))
    assert ask({"question": "x"}) == advisor.DESKTOP_REFUSAL
    assert "this computer's screen" in s.policy.ext_read_hosts
    record = {"id": "chat1", "workspace": str(s.root), "turns": [{"task": "look at my screen", "final": "SECRETSCREENWORDS", "desktop": True}]}
    assert memory_db.index_last_turn(s.home, record) is False  # a screen-read turn is never indexed
    plain = {"id": "chat2", "workspace": str(s.root), "turns": [{"task": "hello", "final": "plain words here"}]}
    assert memory_db.index_last_turn(s.home, plain) is True  # the same call does index an ordinary turn


def test_the_picture_never_goes_to_a_fallback_model(stub, tmp_path, monkeypatch):
    s = Screen(tmp_path, monkeypatch)
    s.shoot()
    agent = agent_for(stub, s.root, s.tb, policy=s.policy)
    agent._queue_data_pictures(s.tb.take_data_pictures() or [("a picture", "data:image/png;base64,AAAA")], NAME)
    payload = agent._with_pictures([{"role": "user", "content": "go"}])
    assert fallback._has_pictures(payload)
    left = fallback._without_pictures(payload)
    assert not fallback._has_pictures(left) and "[picture left out]" in repr(left)
    agent._queue_data_pictures([("x", "javascript:alert(1)"), (1, "data:image/png;base64,AAAA")], NAME)
    assert len(agent._pictures) == 1  # only a real data:image URL with a text note is taken
