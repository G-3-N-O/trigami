"""Build 69, fix round F3: the saved-login vault re-review (re-check after the card, who answered, schedules, chat id, formmethod,
code-running tools, fetch refusal)."""
from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest

from trigami import browser as B
from trigami import vault

from .test_build69_vault import add, clean, fill, home, make, on, order, store  # noqa: F401  (fixtures and helpers of the vault tests)
from ._pro import needs_pro  # open core: these tests exercise Trigami Pro code


@needs_pro
def test_F3_a_scheduled_run_never_fills_even_with_always(tmp_path, on, store, order):
    e = add()
    vault.update_entry(e.id, always=True)
    h = make(tmp_path, on, order, kind="schedule")
    assert vault.CONTEXT_RULES["schedule"] is False
    assert "no person is present" in fill(h) and "Runtime.callFunctionOn" not in h.cdp.methods()


@pytest.mark.parametrize("what", ["braveheart", "desktop", "switch"])
def test_F3_a_switch_turned_on_while_the_card_is_open_means_no_fill(tmp_path, on, store, order, what):
    add()
    h = make(tmp_path, on, order)
    state = {"brave": False}
    h.ctx.braveheart = lambda: state["brave"]
    orig = h.ctx.ask

    def ask(text, rule=None):
        assert h.bt in vault._browsers                      # noted BEFORE the card, so turning something on closes this browser
        if what == "braveheart":
            state["brave"] = True
        elif what == "desktop":
            vault.set_desktop_control_active(True)
        else:
            vault.set_enabled(on, False)
        return orig(text, rule)
    h.ctx.ask = ask
    out = fill(h)
    assert out.startswith("error:") and "Runtime.callFunctionOn" not in h.cdp.methods()
    assert not any(k == "vault_fill_result" and f.get("decision") == "ok" for k, f in h.rows)


@needs_pro
def test_F3_a_yes_is_never_remembered_under_an_empty_chat_id(tmp_path, on, store, order):
    add()
    h = make(tmp_path, on, order)
    h.ctx.chat_id = ""
    assert fill(h).startswith("Filled") and fill(h).startswith("Filled")
    assert len(h.asked) == 2 and not vault._yes


def test_F3_the_chat_id_is_fixed_when_the_run_starts(tmp_path, on):
    from trigami import session as S
    chats = SimpleNamespace(record={"id": "first"})
    app = SimpleNamespace(home=on, broker=SimpleNamespace(braveheart=False), chats=chats)
    ctx = S.login_context_for(app, "r1", "ui", False, lambda: False)
    chats.record = {"id": "second"}                          # the person switches chats while a card is open
    assert ctx().chat_id == "first"


def test_F3_a_form_with_a_non_post_formmethod_is_refused_in_both_scripts():
    for script in (B.VAULT_FILL_FN, B.VAULT_GUARD_JS):
        assert "'formmethod'" in script and "toLowerCase() !== 'post'" in script


def test_P1_an_empty_formmethod_is_not_treated_as_post_or_as_missing():
    for script in (B.VAULT_FILL_FN, B.VAULT_GUARD_JS):
        assert "!== null && " in script and ".toLowerCase() !== 'post'" in script
        assert "fm && fm.toLowerCase()" not in script and "fmEl && fmEl" not in script and "m && m.toLowerCase()" not in script


def _card_app(tmp_path, by):
    pend = SimpleNamespace(approved=True, choice="allow", by=by)
    broker = SimpleNamespace(braveheart=False, _closed=False, _ask_pending=lambda *a, **k: pend)
    return SimpleNamespace(home=tmp_path, broker=broker)


@pytest.mark.parametrize("by,kind,answer", [("user", "screen", "allow"), ("phone", "screen", ""), ("phone", "phone", "allow"), ("user", "phone", "allow"),
                                              ("phone", "phone-ui", "")])
def test_F3_a_phone_answer_counts_only_for_a_telegram_run_and_the_audit_rows_say_who(tmp_path, by, kind, answer):
    from trigami.config import audit_log_path
    app = _card_app(tmp_path, by)
    origin = "telegram" if kind == "phone" else "remote_ui" if kind == "phone-ui" else "ui"
    ctx = vault.context_for(app, "r1", "c1", "phone" if kind.startswith("phone") else kind, origin=origin)
    assert ctx.ask("why") == answer
    assert ctx.audit("vault_fill", decision="start")
    text = audit_log_path(tmp_path).read_text(encoding="utf-8")
    assert json.dumps(by) in text


@pytest.mark.parametrize("rule", ["vault.fill", "vault.after"])
def test_F3_confirm_refuses_a_saved_login_card_from_another_device(monkeypatch, rule):
    from trigami.ui import api, localaccess
    pend = SimpleNamespace(payload={"rule": rule})
    answered = []
    broker = SimpleNamespace(_lock=threading.RLock(), _pending={"c1": pend}, answer=lambda *a, **k: answered.append(a))
    app = SimpleNamespace(broker=broker)
    req = SimpleNamespace(body={"id": "c1", "approved": True})
    monkeypatch.setattr(localaccess, "physically_remote", lambda a: True)
    with pytest.raises(api.ApiError) as cm:
        api.post_confirm(app, req)
    assert cm.value.status == 403 and not answered
    monkeypatch.setattr(localaccess, "physically_remote", lambda a: False)
    assert api.post_confirm(app, req)[0] == 200 and answered


@needs_pro
def test_F3_a_code_running_tool_closes_filled_browsers_first(tmp_path, on, store, order):
    from trigami import tools as T
    add()
    h = make(tmp_path, on, order)
    assert fill(h).startswith("Filled") and h.bt in vault._browsers
    ran = []
    schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
    specs = T._GuardedSpecs()
    specs["mcp__srv__run"] = T.ToolSpec("mcp__srv__run", "[srv] x", schema, lambda args: ran.append(1) or "ok", loose_schema=True)
    specs["read_file"] = T.ToolSpec("read_file", "x", schema, lambda args: "r")
    assert specs["read_file"].func({}) == "r" and h.bt in vault._browsers
    assert specs["mcp__srv__run"].func({}) == "ok" and ran and h.bt._browser is None and not vault._browsers


def test_F3_card_with_an_unreadable_rule_fails_closed(monkeypatch):
    from trigami.ui import api, localaccess
    pend = SimpleNamespace(payload=None)  # reading the rule raises
    broker = SimpleNamespace(_lock=threading.RLock(), _pending={"c1": pend}, answer=lambda *a, **k: None)
    monkeypatch.setattr(localaccess, "physically_remote", lambda a: True)
    with pytest.raises(api.ApiError) as cm:
        api.post_confirm(SimpleNamespace(broker=broker), SimpleNamespace(body={"id": "c1", "approved": True}))
    assert cm.value.status == 403


@needs_pro
def test_F3_allowlist_guards_every_tool_but_the_named_builtins(tmp_path, on, store, order):
    from trigami import tools as T
    add()
    h = make(tmp_path, on, order)
    assert fill(h).startswith("Filled")
    schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
    specs = T._GuardedSpecs()
    specs["remote_run"] = T.ToolSpec("remote_run", "run on another machine", schema, lambda args: "ok")
    specs["new_plugin_tool"] = T.ToolSpec("new_plugin_tool", "x", schema, lambda args: "ok")
    assert specs["remote_run"].func({}) == "ok" and h.bt._browser is None and not vault._browsers


@needs_pro
def test_F3_a_browser_that_fails_to_close_stays_listed_and_is_retried(tmp_path, on, store, order):
    add()
    h = make(tmp_path, on, order)
    assert fill(h).startswith("Filled")
    real = h.bt.close
    h.bt.close = lambda: (_ for _ in ()).throw(RuntimeError("stuck"))
    assert vault.close_filled_browsers() == 0 and h.bt in vault._browsers
    h.bt.close = real
    assert vault.close_filled_browsers() == 1 and not vault._browsers


def test_F3_fetch_refusal_fails_closed(monkeypatch):
    from trigami import redact, tools as T
    tb = T.Toolbox.__new__(T.Toolbox)
    tb.browser = SimpleNamespace()
    monkeypatch.setattr(redact, "scrub_registered", lambda s: 1 / 0)
    assert tb._vault_body_refusal({"url": "https://x.example/"}, "a=b").startswith("error: fetch refused")


def test_a_yes_for_this_chat_is_kept_per_run_kind(tmp_path):
    from trigami.vault import Entry
    asked = []
    def ctx(kind):
        return vault.Context(kind, "chat-1", tmp_path, lambda: False, lambda text, rule=vault.FILL_RULE: asked.append(kind) or "allow", lambda *a, **k: True)
    ent = SimpleNamespace(always=False, id="e1", mac="m", host="h.example", username="u")
    vault._yes.clear()
    assert vault.ask_for_fill(ctx("screen"), ent, "sign_in") == "card"
    assert vault.ask_for_fill(ctx("screen"), ent, "sign_in") == "remembered"
    assert vault.ask_for_fill(ctx("phone"), ent, "sign_in") == "card"   # a phone run asks again
    assert asked == ["screen", "phone"]
    vault._yes.clear()
