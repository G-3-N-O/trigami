"""Build 77, W8: a worker task that browses through the running app (ui/worker_browse.py) gets the saved-login vault context of kind
"worker" (origin "mcp"), with its own run id and a cancel check. Only made-up logins; nothing leaves this machine."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from tests import test_build69_vault as T
from ._pro import needs_pro  # open core: these tests exercise Trigami Pro code
from trigami import browser as B
from trigami import redact, vault
from trigami.providers import keystore
from trigami.ui import worker_browse as WB

PW = "Correct-Horse-Practice-7731"
ORIGIN = T.ORIGIN


@pytest.fixture
def store():
    st = T.FakeStore([])
    keystore.use_vault_store(st)
    yield st
    keystore.use_vault_store(None, probed=False)


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    vault.clear_memory()
    vault._drop_cache()
    vault._notified.clear()
    vault._desktop_on = False
    redact._registered.clear()
    redact._pinned.clear()
    monkeypatch.setattr(vault, "shell_busy", lambda: False)
    yield
    vault.clear_memory()
    vault._notified.clear()
    redact._registered.clear()
    redact._pinned.clear()
    vault._browsers.clear()


class Spy:
    def __init__(self):
        self.cards, self.notes = [], []
        self.braveheart = False

    def _ask_pending(self, *a, **k):
        self.cards.append(a)
        return None

    def vault_needs_ok(self, text, chat_id=""):
        self.notes.append(text)


def make(tmp_path, *, use, unattended):
    home = tmp_path / "home"
    home.mkdir()
    assert vault.set_enabled(home, True) is True
    if unattended:
        assert vault.set_switch(home, "vault_unattended", True) is True
    vault.add_entry(ORIGIN, "sam", PW, "", "", use=use)
    spy = Spy()
    app = SimpleNamespace(home=home, broker=spy, notifier=spy, chats=SimpleNamespace(record=None), lock=threading.Lock())
    ws = tmp_path / "ws"
    ws.mkdir()
    from trigami.session import effective_settings
    sess = WB.Service(app)._make("job1", {"path": str(ws), "name": "p"}, "dev1", effective_settings(ws, home))
    bt = sess.toolbox.browser
    br = B.Browser("exe", tmp_path / "prof", "web")
    br.cdp, br.sid = T.FakeCdp(origin=ORIGIN), "S"
    br.vault_path = lambda: "headless"
    br.fills = []

    def vault_fill(*a, **k):
        br.fills.append(a)
        return {"ok": True, "filled": ["username", "password"]}
    br.vault_fill = vault_fill
    bt._browser = br
    bt.level_fn, bt.full_tools = (lambda: "full"), True
    return SimpleNamespace(bt=bt, br=br, spy=spy, sess=sess, home=home)


def test_a_worker_run_reads_as_kind_worker_with_its_own_run_id(tmp_path, store):
    h = make(tmp_path, use="unattended", unattended=True)
    c = vault.get_context(h.bt)
    assert c is not None and c.kind == "worker" and c.origin == "mcp" and c.run_id == "worker-job1"


@needs_pro
def test_switch_off_refuses_with_unattended(tmp_path, store):
    h = make(tmp_path, use="unattended", unattended=False)
    out = h.bt.browse({"action": "login"})
    assert out == "error: " + vault.REASONS["unattended"] and not h.br.fills and not h.spy.cards


@pytest.mark.parametrize("use", ["ask", "present"])
@needs_pro
def test_switch_on_ask_or_present_is_needs_ok_without_a_card(tmp_path, store, use):
    h = make(tmp_path, use=use, unattended=True)
    out = h.bt.browse({"action": "login"})
    assert out == "error: " + vault.REASONS["needs_ok"] and not h.br.fills
    assert h.spy.cards == [] and len(h.spy.notes) == 1 and PW not in h.spy.notes[0]
    h.bt.browse({"action": "login"})
    assert len(h.spy.notes) == 1   # one notice per run per login


@needs_pro
def test_an_unattended_login_fills_and_the_answer_has_no_password(tmp_path, store):
    h = make(tmp_path, use="unattended", unattended=True)
    out = h.bt.browse({"action": "login"})
    assert out.startswith("Filled") and len(h.br.fills) == 1 and h.spy.cards == [] and h.spy.notes == []
    assert PW not in out


def test_closing_the_task_cancels_its_context(tmp_path, store):
    h = make(tmp_path, use="unattended", unattended=True)
    assert not h.sess.ended.is_set()
    WB.Service._close(h.sess)
    assert h.sess.ended.is_set()
