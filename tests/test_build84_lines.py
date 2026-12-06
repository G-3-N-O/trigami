"""Build 84, item 225: Braveheart "allow all" with restriction lines, end to end through the real pieces: the line list and its file
(trigami/bhlines.py), the ConfirmBroker, the app state, the four routes (through api.dispatch and localaccess), the saved-login gate,
the activity record, and the fallback's daily limit.

Nothing here runs a command, touches the real config home, Credential Manager or the network: temp homes, stub executors, an in-memory
login store, tiny timeouts."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from trigami import bhlines, vault
from trigami.bhlines import (ASK_KEYS, FRESH_DEFAULTS, GO_AHEAD, GROUPS, KEYS, LINES, NO_WAIT_APPROVE, PHONE_ONLY, PROTECT_KEYS,
                             BHLines, line_for_rule, upgrade_defaults)
from trigami.policy import CONFIRM, Decision
from trigami.ui import api, console_link, localaccess
from trigami.ui.broker import ConfirmBroker
from trigami.ui.state import GuiApp
from trigami.ui.store import ApiError

# fixtures and helpers of the saved-login tests (an in-memory Credential Manager and a fake DevTools page)
from tests.test_build69_vault import (ORIGIN, FakeCdp, FakeStore, FakeTb, add, clean, fill, home, make, on, order,  # noqa: F401
                                      store)
from ._pro import needs_pro  # open core: these tests exercise Trigami Pro code


# ---- helpers --------------------------------------------------------------------------------------------------------------------------
class StubExecutor:
    def __init__(self, decision=None) -> None:
        self.last_decision = decision


def locked(rule: str) -> Decision:
    return Decision(CONFIRM, f"test reason for {rule}", locked=True, rule=rule)


def asking(*, unanswered="approve", wait_s=0.3, off=()) -> BHLines:
    return BHLines({k: k not in off for k in KEYS}, unanswered=unanswered, wait_s=wait_s)


class Rig:
    def __init__(self, timeout_s=1.0, audit=True):
        self.events: list = []
        self.notes: list = []
        self.audit_rows: list = []
        self.broker = ConfirmBroker(lambda k, d: self.events.append((k, dict(d))), timeout_s=timeout_s,
                                    audit_fn=self.audit_rows.append if audit else None)
        self.broker.add_listener(lambda k, d: self.notes.append((k, dict(d))))

    def confirms(self):
        return [d for k, d in self.events if k == "confirm"]

    def resolved(self):
        return [d for k, d in self.events if k == "confirm_resolved"]

    def card(self, rule="doc.office_foreign", locked_=True):
        """Raise a confirm card on a thread. Returns (thread, out) where out collects [answer, seconds]."""
        out: list = []
        cb = self.broker.make_callback("run1", StubExecutor(locked(rule) if locked_ else None))
        t0 = time.monotonic()
        t = threading.Thread(target=lambda: out.extend([cb("shell", {"command": "x"}, "reason"), time.monotonic() - t0]), daemon=True)
        t.start()
        return t, out

    def spin(self, cond, seconds=3.0):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if cond():
                return True
            time.sleep(0.01)
        raise AssertionError("condition not reached")


@pytest.fixture
def rig():
    r = Rig()
    yield r
    r.broker.shutdown()


# ---- the line list and its file --------------------------------------------------------------------------------------------------------
def test_the_eleven_lines_groups_and_the_required_sentences():
    assert [l.key for l in LINES] == ["ask_installs", "ask_admin", "ask_desktop", "ask_office", "ask_browser", "ask_logins",
                                      "ask_other_machines", "ask_paid_model", "protect_settings", "protect_program", "protect_destructive"]
    assert GROUPS == (("computer", "This computer"), ("browser", "Browser and sign-ins"), ("machines", "Other machines and models"),
                      ("protections", "Trigami's own protections"))
    assert {l.group for l in LINES} == {g for g, _t in GROUPS}
    assert ASK_KEYS == tuple(k for k in KEYS if k.startswith("ask_")) and PROTECT_KEYS == tuple(k for k in KEYS if k.startswith("protect_"))
    by = {l.key: l for l in LINES}
    assert by["ask_logins"].label == "Ask before using a saved login"
    assert by["protect_destructive"].label == "Block commands that wipe a drive, and very large writes"
    assert "a login card is never approved by the wait" in by["ask_logins"].help
    assert "Off: Braveheart may use any saved login without asking." in by["ask_logins"].help
    assert "Turning this off lets a run change every switch on this page, the spending limits and the activity record." in by["protect_settings"].help
    assert "The daily limit and the monthly dollar cap always hold." in by["ask_paid_model"].help
    assert all(l.label and l.help for l in LINES)


def test_defaults_fresh_and_upgrade():
    assert FRESH_DEFAULTS == {**{k: False for k in ASK_KEYS}, **{k: True for k in PROTECT_KEYS}}
    up = upgrade_defaults(False)
    assert up["ask_installs"] is True and up["ask_other_machines"] is False
    assert all(up[k] for k in KEYS if k not in ("ask_other_machines",))
    assert upgrade_defaults(True)["ask_installs"] is False and upgrade_defaults(True)["ask_admin"] is True


def test_from_dict_validates():
    ln = BHLines.from_dict({"lines": {"ask_office": True, "nope": True, "ask_admin": "yes"}, "unanswered": "sometimes", "wait_s": 5})
    assert ln.lines["ask_office"] is True and "nope" not in ln.lines
    assert ln.lines["ask_admin"] is FRESH_DEFAULTS["ask_admin"]            # not a boolean: the fresh default
    assert ln.lines["protect_settings"] is True                           # missing: the fresh default
    assert (ln.unanswered, ln.wait_s) == ("approve", 10)                  # unknown value -> approve; wait clamped up
    assert BHLines.from_dict({"wait_s": 99999}).wait_s == 600 and BHLines.from_dict({"wait_s": "x"}).wait_s == 60
    assert BHLines.from_dict("junk") == BHLines()
    assert BHLines.from_dict({"unanswered": "refuse"}).unanswered == "refuse"


def test_derived_lists():
    ln = BHLines({**FRESH_DEFAULTS, "protect_program": False, "ask_office": True})
    assert ln.protect_on() == frozenset({"protect_settings", "protect_destructive"})
    assert ln.protections_off() == ["protect_program"]
    assert "ask_office" not in ln.off_keys() and "protect_program" in ln.off_keys() and "ask_admin" in ln.off_keys()
    assert json.loads(json.dumps(ln.to_dict()))["lines"]["ask_office"] is True and ln.to_dict()["version"] == 1


def test_save_and_load_roundtrip_is_atomic(tmp_path):
    ln = BHLines({**FRESH_DEFAULTS, "ask_office": True}, unanswered="refuse", wait_s=90)
    assert bhlines.save(tmp_path, ln) is True
    assert sorted(p.name for p in tmp_path.iterdir()) == ["braveheart-lines.json"]    # no temp file left behind
    got = bhlines.load(tmp_path, existing_install=True, approve_installs=True)         # the file wins over any default
    assert got == ln


@pytest.mark.parametrize("existing,approve,installs,admin", [(False, False, False, False), (False, True, False, False),
                                                             (True, False, True, True), (True, True, False, True)])
def test_load_without_a_file_picks_fresh_or_upgrade_defaults_and_writes_them_down(tmp_path, existing, approve, installs, admin):
    got = bhlines.load(tmp_path, existing_install=existing, approve_installs=approve)
    assert got.lines["ask_installs"] is installs and got.lines["ask_admin"] is admin
    assert got.lines["protect_settings"] and got.lines["protect_program"] and got.lines["protect_destructive"]
    assert (got.unanswered, got.wait_s) == ("approve", 60)
    # written down at once: a later start that finds config.toml does not read this fresh install as an old one
    again = bhlines.load(tmp_path, existing_install=not existing, approve_installs=approve)
    assert again == got


def test_a_broken_file_gives_the_defaults(tmp_path):
    (tmp_path / "braveheart-lines.json").write_text("{not json", encoding="utf-8")
    got = bhlines.load(tmp_path, existing_install=True)
    assert got.lines == upgrade_defaults(False)


def test_line_for_rule_table():
    table = {
        "stack.install": "ask_installs", "admin.prompt": "ask_admin", "admin.helper": "ask_admin", "desktop.act": "ask_desktop",
        "doc.office_foreign": "ask_office", "browse.sensitive": "ask_browser", "browse.ext_sensitive": "ask_browser",
        "exfil.after_read": "ask_browser", "vault.fill": "ask_logins", "fallback.step": "ask_paid_model", "fallback.full": "ask_paid_model",
    }
    for rule, line in table.items():
        assert line_for_rule(rule, True) == line and line_for_rule(rule, False) == line
    for rule in ("remote.reboot", "remote.credentials_cmd", "remote.recursive_delete", "remote.env_file", "remote.unreadable"):
        assert line_for_rule(rule, True) == "ask_other_machines" and line_for_rule(rule, False) is None
    assert line_for_rule("", False, "model_fallback", True) == "ask_paid_model"
    assert line_for_rule("", False, "model_fallback", False) is None          # a one-question hand-off has no line
    for rule in ("shell.recursive_delete", "locked.harness_path", "ext.hook_confirm", "mcp.tool", "tuning.recall", "browse.ask", "livecheck"):
        assert line_for_rule(rule, True) is None
    for rule in PHONE_ONLY:
        assert line_for_rule(rule, True) is None
    assert PHONE_ONLY == {"remote.enable_device", "wisdom.approve_device"} and NO_WAIT_APPROVE >= {"vault.fill"}
    assert GO_AHEAD["admin.prompt"] == "pc" and GO_AHEAD["admin.helper"] == "helper" and GO_AHEAD["desktop.act"] == "once"


# ---- the broker: the wait ------------------------------------------------------------------------------------------------------------------
def test_wait_approves_by_braveheart_wait_and_says_so_in_the_payload_and_audit(rig):
    b = rig.broker
    b.set_lines(asking(wait_s=0.3))
    b.set_braveheart(True)
    t, out = rig.card("doc.office_foreign")
    t.join(5)
    assert out[0] is True and 0.25 < out[1] < 1.0
    card = rig.confirms()[0]
    assert card["bh_wait"] is True and card["timeout_s"] == pytest.approx(0.3) and card["locked"] is True
    assert rig.resolved()[-1]["by"] == "braveheart-wait"
    assert rig.audit_rows == [{"event": "confirm_auto", "run": "run1", "rule": "doc.office_foreign", "tool": "shell",
                               "by": "braveheart-wait", "approved": True}]


def test_wait_refuse_denies_at_the_normal_timeout(rig):
    b = rig.broker
    b.timeout_s = 0.5
    b.set_lines(asking(unanswered="refuse", wait_s=0.1))
    b.set_braveheart(True)
    t, out = rig.card("doc.office_foreign")
    t.join(5)
    assert out[0] is False and out[1] >= 0.45
    assert rig.confirms()[0]["bh_wait"] is False
    assert rig.resolved()[-1]["by"] == "timeout" and rig.audit_rows == []


def test_a_saved_login_card_is_never_approved_by_the_wait(rig):
    b = rig.broker
    b.timeout_s = 0.6
    b.set_lines(asking(wait_s=0.1))
    b.set_braveheart(True)
    out = {}
    t = threading.Thread(target=lambda: out.update(got=b.ask_choice("run1", "browse", "why", "vault.fill", [("allow", "Allow"), ("no", "No")])), daemon=True)
    t0 = time.monotonic()
    t.start()
    t.join(5)
    assert out["got"] == "" and time.monotonic() - t0 >= 0.55
    assert rig.confirms()[0]["bh_wait"] is False and rig.resolved()[-1]["by"] == "timeout"


def test_a_choice_card_with_no_known_go_ahead_button_is_never_pressed(rig):
    b = rig.broker
    b.timeout_s = 0.4
    b.set_lines(asking(wait_s=0.1))
    b.set_braveheart(True)
    assert b.ask_choice("run1", "install", "why", "stack.install", [("a", "A"), ("b", "B")]) == ""
    assert rig.resolved()[-1]["by"] == "timeout"
    b.set_lines(BHLines())  # line off, but the card has no go-ahead button to press
    assert b.ask_choice("run1", "install", "why", "stack.install", [("a", "A"), ("b", "B")]) == ""


def test_allow_and_deny_still_work_on_a_card_that_would_be_approved_by_the_wait(rig):
    b = rig.broker
    b.timeout_s = 5.0
    b.set_lines(asking(wait_s=5))
    b.set_braveheart(True)
    t, out = rig.card()
    rig.spin(lambda: rig.confirms())
    b.answer(rig.confirms()[0]["id"], False)
    t.join(3)
    assert out[0] is False and rig.resolved()[-1]["by"] == "user" and rig.audit_rows == []


def test_braveheart_off_mid_wait_denies_only_at_the_normal_timeout(rig):
    b = rig.broker
    b.timeout_s = 1.2
    b.set_lines(asking(wait_s=0.3))
    b.set_braveheart(True)
    t, out = rig.card()
    rig.spin(lambda: rig.confirms())
    time.sleep(0.1)
    b.set_braveheart(False)
    t.join(5)
    assert out[0] is False and out[1] >= 1.1                                    # not at the 0.3 s wait: at the 1.2 s timeout
    assert rig.resolved()[-1]["by"] == "timeout" and rig.audit_rows == []
    again = rig.confirms()[-1]
    assert again["id"] == rig.confirms()[0]["id"] and again["bh_wait"] is False and again["timeout_s"] == pytest.approx(1.2)


def test_braveheart_on_mid_wait_gives_a_line_on_card_the_short_deadline(rig):
    b = rig.broker
    b.timeout_s = 3.0
    b.set_lines(asking(wait_s=0.4))
    t, out = rig.card()
    rig.spin(lambda: rig.confirms())
    assert rig.confirms()[0]["bh_wait"] is False and rig.confirms()[0]["timeout_s"] == pytest.approx(3.0)
    b.set_braveheart(True)
    t.join(5)
    assert out[0] is True and out[1] < 2.0
    assert rig.resolved()[-1]["by"] == "braveheart-wait"
    assert len(rig.confirms()) == 2 and rig.confirms()[1]["bh_wait"] is True      # the card was published again with the short deadline


def test_braveheart_on_mid_wait_answers_a_line_off_card_yes_now(rig):
    b = rig.broker
    b.timeout_s = 3.0
    t, out = rig.card("stack.install")
    rig.spin(lambda: rig.confirms())
    t0 = time.monotonic()
    b.set_braveheart(True)                                                      # the fresh defaults: the install line is off
    t.join(5)
    assert out[0] is True and time.monotonic() - t0 < 1.0
    assert rig.resolved()[-1]["by"] == "braveheart"
    assert rig.audit_rows[0]["by"] == "braveheart" and rig.audit_rows[0]["rule"] == "stack.install"


def test_a_line_turned_off_mid_wait_answers_the_card_yes_now(rig):
    b = rig.broker
    b.timeout_s = 5.0
    b.set_lines(asking(wait_s=5))
    b.set_braveheart(True)
    t, out = rig.card("doc.office_foreign")
    rig.spin(lambda: rig.confirms())
    b.set_lines(asking(wait_s=5, off=("ask_office",)))
    t.join(3)
    assert out[0] is True and rig.resolved()[-1]["by"] == "braveheart"


def test_a_shorter_wait_or_refuse_set_mid_wait_changes_the_deadline(rig):
    b = rig.broker
    b.timeout_s = 1.0
    b.set_lines(asking(wait_s=30))
    b.set_braveheart(True)
    t, out = rig.card()
    rig.spin(lambda: rig.confirms())
    b.set_lines(asking(wait_s=0.2))
    t.join(3)
    assert out[0] is True and out[1] < 1.0 and rig.resolved()[-1]["by"] == "braveheart-wait"
    # and the other way: "approve" turned into "refuse" while waiting means the normal timeout, then no
    rig.events.clear()
    b.set_lines(asking(wait_s=0.3))
    t, out = rig.card()
    rig.spin(lambda: rig.confirms())
    b.set_lines(asking(unanswered="refuse", wait_s=0.3))
    t.join(5)
    assert out[0] is False and out[1] >= 0.9 and rig.resolved()[-1]["by"] == "timeout"


def test_phone_only_cards_are_unchanged_by_the_lines(rig):
    b = rig.broker
    b.set_lines(asking(wait_s=0.05))
    b.set_braveheart(True)
    for rule in sorted(PHONE_ONLY):
        rig.events.clear()
        assert b.ask_phone_only("run1", "remote_enable", "shown", "why", rule, "BOX", timeout_s=0.3) is False
        assert rig.confirms()[0]["bh_wait"] is False and rig.confirms()[0]["timeout_s"] == pytest.approx(0.3)
        assert rig.resolved()[-1]["by"] == "timeout"
    assert rig.audit_rows == []


def test_phone_card_answered_by_the_phone_still_counts(rig):
    b = rig.broker
    b.set_braveheart(True)
    out = {}
    t = threading.Thread(target=lambda: out.update(ok=b.ask_phone_only("run1", "remote_enable", "shown", "why", "remote.enable_device", "BOX", timeout_s=3.0)), daemon=True)
    t.start()
    rig.spin(lambda: rig.confirms())
    b.answer(rig.confirms()[0]["id"], True, by="phone")
    t.join(3)
    assert out["ok"] is True


def test_screen_choice_accepts_braveheart_and_braveheart_wait_and_a_remote_answer_never_counts(rig):
    b = rig.broker
    for by, want in (("screen", "once"), ("braveheart", "once"), ("braveheart-wait", "once"), ("phone", ""), ("user", ""), ("remote", "")):
        b2 = Rig(timeout_s=3.0)
        out = {}
        t = threading.Thread(target=lambda: out.update(r=b2.broker.ask_screen_choice("run1", "desktop", "why", "desktop.act", [("once", "Once"), ("no", "No")])), daemon=True)
        t.start()
        b2.spin(lambda: b2.confirms())
        b2.broker.answer(b2.confirms()[0]["id"], True, by=by, choice="once")
        t.join(3)
        assert out["r"] == want, by
        b2.broker.shutdown()


def test_remembered_answers_with_braveheart_off_are_as_before(rig):
    b = rig.broker
    b.auto_rules.add("shell.run")
    assert b.ask("run1", "shell", "why", "shell.run") is True
    assert rig.notes[-1][1]["by"] == "remembered" and rig.audit_rows == []


def test_every_braveheart_approval_writes_an_audit_row(rig):
    b = rig.broker
    b.set_braveheart(True)
    assert b.ask("run1", "recall", "why", "tuning.recall") is True              # no line at all
    assert rig.audit_rows[-1] == {"event": "confirm_auto", "run": "run1", "rule": "tuning.recall", "tool": "recall", "by": "braveheart", "approved": True}
    assert b.ask_choice("run1", "admin_prompt", "why", "admin.prompt", [("pc", "PC"), ("skip", "Skip")]) == "pc"
    assert rig.audit_rows[-1]["rule"] == "admin.prompt" and rig.audit_rows[-1]["by"] == "braveheart"


def test_a_failing_audit_hook_never_breaks_a_card(rig):
    def boom(row):
        raise RuntimeError("disk full")
    rig.broker.audit_fn = boom
    rig.broker.set_braveheart(True)
    assert rig.broker.ask("run1", "shell", "why", "shell.run") is True


# ---- the fallback: the daily limit holds whatever Braveheart answers -------------------------------------------------------------------------------
def test_braveheart_answers_the_paid_model_card_but_the_daily_limit_still_holds(tmp_path):
    from trigami.fallback import DayCounter, FallbackConfig, FallbackProvider
    from trigami.providers import ProviderError
    from tests.test_fallback import Fake

    r = Rig()
    r.broker.set_braveheart(True)  # fresh defaults: "Ask before sending text to a paid model" is off
    ex = StubExecutor()

    def confirm(tool, args, reason):
        ex.last_decision = Decision(CONFIRM, reason, locked=True, rule="fallback.step") if tool == "model_fallback" else None
        try:
            return r.broker.make_callback("run1", ex)(tool, args, reason)
        finally:
            ex.last_decision = None

    fb = Fake(["from fallback"] * 5)
    cfg = FallbackConfig(model="claude", on_down=True, mode="ask", daily_cap=1)
    w = FallbackProvider(Fake([ProviderError("down")] * 5), "local", lambda: fb, "claude", cfg, DayCounter(tmp_path), confirm)
    events = []
    w.on_event = lambda k, d: events.append((k, d))
    w.chat([], None)
    assert fb.calls == 1 and r.notes[-1][1]["by"] == "braveheart"            # Braveheart said yes at once, no card shown
    with pytest.raises(ProviderError):
        w.chat([], None)                                                       # the second call is stopped by the daily limit, not by a card
    assert fb.calls == 1 and DayCounter(tmp_path).used() == 1
    assert any("limit for today" in d["message"] for k, d in events if k == "warning")
    r.broker.shutdown()


# ---- the app: state, file, banner, routes ------------------------------------------------------------------------------------------------------
def new_app(tmp_path, *, config_toml=False, marker=None, name="home"):
    home, ws = tmp_path / name, tmp_path / "ws"
    home.mkdir(exist_ok=True)
    ws.mkdir(exist_ok=True)
    if config_toml:
        (home / "config.toml").write_text("", encoding="utf-8")
    if marker is not None:
        (home / "braveheart.on").write_text(marker, encoding="utf-8")
    return GuiApp(home=home, models_arg=None, model=None, workspace=ws, trust_env=False, token="t" * 20)


@pytest.fixture
def app(tmp_path):
    a = new_app(tmp_path)
    yield a
    a.shutdown()


def call(app, method, path, body=None):
    return api.dispatch(app, api.Request(method, path, body=body if body is not None else ({} if method != "GET" else None)))


def as_remote(monkeypatch, *, switch=False):
    """The request came from another device: not on this computer's screen (and, with `switch`, from the home network with the switch on)."""
    monkeypatch.setattr(localaccess, "physically_remote", lambda a: True)
    monkeypatch.setattr(console_link, "request_on_home_network", lambda: switch)
    monkeypatch.setattr(localaccess, "switch_on", lambda a: switch)


def test_a_fresh_install_starts_with_the_fresh_defaults_and_writes_the_file(app):
    assert app.lines.lines == FRESH_DEFAULTS and app.braveheart is False
    saved = json.loads((app.home / "braveheart-lines.json").read_text(encoding="utf-8"))
    assert saved["lines"] == FRESH_DEFAULTS and saved["unanswered"] == "approve" and saved["wait_s"] == 60 and saved["version"] == 1
    assert app.broker.lines.lines == FRESH_DEFAULTS


def test_an_existing_install_starts_with_the_upgrade_defaults(tmp_path):
    for kwargs, installs in (({"config_toml": True}, True), ({"marker": "on"}, True), ({"marker": json.dumps({"approve_installs": False})}, True),
                             ({"marker": json.dumps({"approve_installs": True})}, False)):
        a = new_app(tmp_path, name="h" + str(len(kwargs)) + str(installs) + str(hash(json.dumps(kwargs)) % 1000), **kwargs)
        try:
            assert a.lines.lines["ask_installs"] is installs, kwargs
            assert a.lines.lines["ask_admin"] and a.lines.lines["ask_desktop"] and a.lines.lines["ask_logins"] and a.lines.lines["ask_paid_model"]
            assert a.lines.lines["ask_other_machines"] is False and all(a.lines.lines[k] for k in PROTECT_KEYS)
        finally:
            a.shutdown()


def test_the_snapshot_carries_the_lines_for_the_screen(app):
    snap = app.snapshot()["bh_lines"]
    assert snap["lines"] == FRESH_DEFAULTS and snap["unanswered"] == "approve" and snap["wait_s"] == 60
    assert [i["key"] for i in snap["items"]] == list(KEYS) and snap["protections_off"] == []
    assert [g["id"] for g in snap["groups"]] == [g for g, _t in GROUPS]
    assert snap["items"][5]["label"] == "Ask before using a saved login" and "never approved by the wait" in snap["items"][5]["help"]


def test_get_route_returns_the_same_view(app):
    st, body = call(app, "GET", "/api/braveheart/lines")
    assert st == 200 and body == app.lines_view()


def test_put_changes_lines_at_once_in_the_broker_the_file_and_the_flag(app):
    app.set_braveheart(True)
    st, body = call(app, "PUT", "/api/braveheart/lines", {"lines": {"ask_installs": True, "ask_office": True}, "unanswered": "refuse", "wait_s": 120})
    assert st == 200 and body["lines"]["ask_installs"] is True and body["unanswered"] == "refuse" and body["wait_s"] == 120
    assert app.broker.lines.lines["ask_office"] is True and app.broker.lines.unanswered == "refuse"
    saved = json.loads((app.home / "braveheart-lines.json").read_text(encoding="utf-8"))
    assert saved["lines"]["ask_office"] is True and saved["wait_s"] == 120
    assert json.loads((app.home / "braveheart.on").read_text(encoding="utf-8")) == {"approve_installs": False}   # a rollback to 1.19.0 reads this
    call(app, "PUT", "/api/braveheart/lines", {"lines": {"ask_installs": False}})
    assert json.loads((app.home / "braveheart.on").read_text(encoding="utf-8")) == {"approve_installs": True}
    assert app.snapshot()["approve_installs"] is True


@pytest.mark.parametrize("body", [
    {"lines": {"nope": True}}, {"lines": {"ask_office": "yes"}}, {"lines": []}, {"extra": 1}, {"unanswered": "maybe"},
    {"wait_s": "soon"}, {"wait_s": True}, {"lines": {"ask_office": True, "typo_line": False}},
])
def test_put_rejects_bad_input_and_changes_nothing(app, body):
    before = app.lines.to_dict()
    with pytest.raises(ApiError) as ei:
        call(app, "PUT", "/api/braveheart/lines", body)
    assert ei.value.status == 400 and app.lines.to_dict() == before and app.broker.lines.to_dict() == before


def test_put_clamps_the_wait(app):
    assert call(app, "PUT", "/api/braveheart/lines", {"wait_s": 1})[1]["wait_s"] == 10
    assert call(app, "PUT", "/api/braveheart/lines", {"wait_s": 100000})[1]["wait_s"] == 600
    assert call(app, "PUT", "/api/braveheart/lines", {"wait_s": 45.9})[1]["wait_s"] == 45


def test_allow_all_needs_confirm_then_turns_every_line_off_and_defaults_restore_them(app):
    with pytest.raises(ApiError) as ei:
        call(app, "POST", "/api/braveheart/lines/allow_all", {})
    assert ei.value.status == 400 and app.lines.lines == FRESH_DEFAULTS
    with pytest.raises(ApiError):
        call(app, "POST", "/api/braveheart/lines/allow_all", {"confirm": "yes"})
    st, body = call(app, "POST", "/api/braveheart/lines/allow_all", {"confirm": True})
    assert st == 200 and not any(body["lines"].values()) and body["protections_off"] == list(PROTECT_KEYS)
    st, body = call(app, "POST", "/api/braveheart/lines/defaults", {})
    assert body["lines"] == FRESH_DEFAULTS and body["protections_off"] == []
    with pytest.raises(ApiError):
        call(app, "POST", "/api/braveheart/lines/defaults", {"x": 1})


def test_protections_off_banner_shows_while_braveheart_is_on(app):
    call(app, "POST", "/api/braveheart", {"confirm": True})
    assert not any("PROTECTIONS OFF" in x for x in app.banner())
    events = []
    app.bus.subscribe = getattr(app.bus, "subscribe", None)
    call(app, "PUT", "/api/braveheart/lines", {"lines": {"protect_program": False, "protect_settings": False}, "confirm": True})
    text = " ".join(app.banner())
    assert "PROTECTIONS OFF" in text and "program files" in text
    assert "PROTECTIONS OFF" in " ".join(app.snapshot()["banner"])
    call(app, "DELETE", "/api/braveheart")
    assert not any("PROTECTIONS OFF" in x for x in app.banner())
    del events


def test_lines_are_kept_when_braveheart_goes_off_and_after_a_restart(tmp_path):
    a = new_app(tmp_path)
    a.set_braveheart(True)
    call(a, "PUT", "/api/braveheart/lines", {"lines": {"ask_desktop": True, "protect_destructive": False}, "wait_s": 90, "confirm": True})
    a.set_braveheart(False)
    assert a.lines.lines["ask_desktop"] is True and not (a.home / "braveheart.on").exists()
    a.shutdown()
    b = new_app(tmp_path)   # a restart: the config home now holds the file, so it wins over any default
    try:
        assert b.lines.lines["ask_desktop"] is True and b.lines.lines["protect_destructive"] is False and b.lines.wait_s == 90
        assert b.braveheart is False
    finally:
        b.shutdown()


def test_old_installs_alias_is_the_ask_installs_line(app):
    call(app, "PUT", "/api/braveheart/lines", {"lines": {"ask_installs": True}})
    with pytest.raises(ApiError) as ei:
        call(app, "POST", "/api/braveheart/installs", {"confirm": True})
    assert ei.value.status == 409
    call(app, "POST", "/api/braveheart", {"confirm": True})
    assert call(app, "POST", "/api/braveheart/installs", {"confirm": True})[0] == 200
    assert app.lines.lines["ask_installs"] is False and app.snapshot()["approve_installs"] is True
    call(app, "DELETE", "/api/braveheart/installs")
    assert app.lines.lines["ask_installs"] is True and app.snapshot()["approve_installs"] is False


def test_the_routes_that_change_braveheart_stay_at_this_computers_screen(app, monkeypatch):
    as_remote(monkeypatch)
    for method, path, body in (("POST", "/api/braveheart", {"confirm": True}), ("PUT", "/api/braveheart/lines", {"lines": {"ask_office": True}}),
                               ("POST", "/api/braveheart/lines/allow_all", {"confirm": True}), ("POST", "/api/braveheart/lines/defaults", {}),
                               ("POST", "/api/braveheart/installs", {"confirm": True}), ("DELETE", "/api/braveheart/installs", {})):
        with pytest.raises(ApiError) as ei:
            call(app, method, path, body)
        assert ei.value.status == 403, (method, path)
    assert app.braveheart is False and app.lines.lines == FRESH_DEFAULTS
    assert app.broker.lines.lines == FRESH_DEFAULTS


def test_a_trusted_home_network_device_is_refused_too(app, monkeypatch):
    as_remote(monkeypatch, switch=True)       # the home-trust switch is on and the request is from the home network
    for method, path, body in (("POST", "/api/braveheart", {"confirm": True}), ("PUT", "/api/braveheart/lines", {"wait_s": 30}),
                               ("POST", "/api/braveheart/lines/allow_all", {"confirm": True})):
        with pytest.raises(ApiError) as ei:
            call(app, method, path, body)
        assert ei.value.status == 403 and "own screen" in str(ei.value)
    assert {"braveheart:on", "braveheart:lines"} <= set(localaccess.STRICT_ALWAYS)
    assert app.lines.wait_s == 60 and app.braveheart is False


def test_turning_braveheart_off_works_from_anywhere(app, monkeypatch):
    call(app, "POST", "/api/braveheart", {"confirm": True})
    assert app.braveheart is True
    as_remote(monkeypatch)
    assert call(app, "DELETE", "/api/braveheart")[0] == 200
    assert app.braveheart is False


def test_reading_the_lines_works_from_anywhere(app, monkeypatch):
    as_remote(monkeypatch)
    assert call(app, "GET", "/api/braveheart/lines")[0] == 200


def test_a_refused_change_is_audited_and_an_accepted_one_leaves_the_flag_and_banner(app, monkeypatch):
    as_remote(monkeypatch)
    with pytest.raises(ApiError):
        call(app, "PUT", "/api/braveheart/lines", {"wait_s": 30})
    from trigami.config import audit_log_path
    rows = [json.loads(x) for x in Path(audit_log_path(app.home)).read_text(encoding="utf-8").splitlines() if x.strip()]
    assert any(r.get("tool") == "local_only_lines" for r in rows)


def test_the_apps_broker_writes_confirm_auto_rows_to_the_activity_record(app):
    from trigami.config import audit_log_path
    app.set_braveheart(True)
    assert app.broker.ask("run7", "shell", "why", "tuning.recall") is True
    rows = [json.loads(x) for x in Path(audit_log_path(app.home)).read_text(encoding="utf-8").splitlines() if x.strip()]
    mine = [r for r in rows if r.get("tool") == "confirm_auto"]
    assert mine and mine[-1]["args"] == {"rule": "tuning.recall", "tool": "shell", "by": "braveheart"} and mine[-1]["run"] == "run7"
    assert mine[-1]["verdict"] == "allow" and mine[-1]["auto_allowed"] is True


def test_the_apps_overlay_keeps_the_protections_the_lines_keep(app):
    app.set_braveheart(True)
    s = app.settings_for()
    assert s.braveheart and s.bh_protect == frozenset(PROTECT_KEYS)
    call(app, "PUT", "/api/braveheart/lines", {"lines": {"protect_program": False}, "confirm": True})
    assert app.settings_for().bh_protect == frozenset({"protect_settings", "protect_destructive"})


# ---- a run: the callback hands the lines to the session, and the audit header lists the lines that were off ---------------------------------------------
def _open(tmp_path, broker, *, braveheart):
    from trigami.registry import ModelEntry
    from trigami.config import Settings
    from trigami.session import open_session
    home, ws = tmp_path / "rhome", tmp_path / "rws"
    home.mkdir(exist_ok=True)
    ws.mkdir(exist_ok=True)
    main = ModelEntry(name="m", base_url="http://127.0.0.1:9/v1")
    s = open_session(entry=main, registry={"m": main}, reg_path=home / "models.toml", workspace=ws, home=home, settings=Settings(),
                     confirm=broker.make_callback("run1", StubExecutor()), braveheart=braveheart, fallback=False, recall=False)
    return s


def test_a_run_starts_with_the_protections_the_lines_keep_and_the_header_lists_the_lines_off(tmp_path):
    r = Rig()
    r.broker.set_lines(BHLines({**FRESH_DEFAULTS, "ask_office": True, "protect_program": False}))
    s = _open(tmp_path, r.broker, braveheart=True)
    try:
        assert s.settings.braveheart and s.settings.bh_protect == frozenset({"protect_settings", "protect_destructive"})
        off = s.audit.context["braveheart_lines_off"]
        assert "protect_program" in off and "ask_office" not in off and "ask_admin" in off
        assert list(off) == r.broker.lines.off_keys()
    finally:
        s.close()
        r.broker.shutdown()


def test_the_header_list_is_empty_with_braveheart_off(tmp_path):
    r = Rig()
    r.broker.set_lines(BHLines({k: False for k in KEYS}))
    s = _open(tmp_path, r.broker, braveheart=False)
    try:
        assert s.audit.context["braveheart_lines_off"] == [] and not s.settings.braveheart
    finally:
        s.close()
        r.broker.shutdown()


# ---- saved logins: the line "Ask before using a saved login" ------------------------------------------------------------------------------------------
@needs_pro
def test_ask_logins_on_changes_nothing_braveheart_still_refuses_without_the_login_switch(tmp_path, on, store, order):
    add()
    h = make(tmp_path, on, order, brave=True)             # Context.bh_open is not set: the line is on
    assert "not used while Braveheart is on" in fill(h) or "Braveheart" in fill(h)
    assert "Runtime.callFunctionOn" not in h.cdp.methods() and h.asked == []


@pytest.mark.parametrize("kind", ["screen", "phone", "job", "schedule", "worker"])
@needs_pro
def test_ask_logins_off_lets_braveheart_use_any_saved_login_without_a_card_and_audits_it(tmp_path, on, store, order, kind):
    e = add()
    assert e.use == "ask"      # the login's own level would otherwise make a card (screen, phone) or a refusal (job, schedule, worker)
    h = make(tmp_path, on, order, kind=kind, brave=True)
    h.ctx.bh_open = lambda: True
    assert fill(h).startswith("Filled"), kind
    assert h.asked == []                                                    # no card
    starts = [f for k, f in h.rows if k == "vault_fill" and f.get("decision") == "start"]
    assert starts and starts[0]["by"] == "braveheart" and "braveheart_line" in starts[0]["allowed_by"]
    assert all(f.get("by") == "braveheart" for k, f in h.rows if k.startswith("vault_fill"))


@needs_pro
def test_ask_logins_off_still_needs_the_master_switch_the_site_match_and_no_desktop_control(tmp_path, on, store, order):
    add()
    h = make(tmp_path, on, order, brave=True, origin="https://other.example")
    h.ctx.bh_open = lambda: True
    assert "Runtime.callFunctionOn" not in h.cdp.methods() and not fill(h).startswith("Filled")     # no saved login for this site
    h2 = make(tmp_path, on, order, brave=True)
    h2.ctx.bh_open = lambda: True
    vault.set_desktop_control_active(True)
    try:
        assert "desktop control" in fill(h2)
    finally:
        vault.set_desktop_control_active(False)
    vault.set_enabled(on, False)                                            # the master switch "Saved logins"
    h3 = make(tmp_path, on, order, brave=True)
    h3.ctx.bh_open = lambda: True
    assert not fill(h3).startswith("Filled") and "Runtime.callFunctionOn" not in h3.cdp.methods()


def test_ask_logins_off_after_decision_lets_an_unattended_run_act_and_audits_it(tmp_path, on, store, order):
    e = add()
    h = make(tmp_path, on, order, kind="job", brave=True)
    h.br.vault_signed_in = True
    h.bt.vault_signed_by = e.id
    assert vault.after_decision(h.bt, "download a file").startswith("error:")          # as today: this login has no act tick
    h.ctx.bh_open = lambda: True
    assert vault.after_decision(h.bt, "download a file") == ""
    rows = [f for k, f in h.rows if k == "vault_after"]
    assert rows and rows[-1]["by"] == "braveheart" and rows[-1]["decision"] == "auto"


def test_context_for_reads_the_line_live_from_the_apps_broker(tmp_path, on, store):
    r = Rig()
    app_like = SimpleNamespace(home=on, broker=r.broker)
    ctx = vault.context_for(app_like, "run1", "chat1", "screen", bh_run=True)  # a run that started as a Braveheart run
    assert ctx.bh_open() is False                                          # Braveheart is off
    r.broker.set_braveheart(True)
    assert ctx.bh_open() is True                                           # fresh defaults: the line is off
    r.broker.set_lines(BHLines({**FRESH_DEFAULTS, "ask_logins": True}))
    assert ctx.bh_open() is False
    r.broker.shutdown()


def test_a_login_card_with_the_line_on_waits_for_a_person_and_the_wait_never_answers_it(tmp_path, on, store):
    r = Rig(timeout_s=0.5)
    r.broker.set_lines(BHLines({**FRESH_DEFAULTS, "ask_logins": True}, unanswered="approve", wait_s=0.1))
    r.broker.set_braveheart(True)
    app_like = SimpleNamespace(home=on, broker=r.broker, notifier=SimpleNamespace(vault_needs_ok=lambda *a: None))
    ctx = vault.context_for(app_like, "run1", "chat1", "screen")
    assert ctx.ask("Sign in to example.com as sam?") == ""
    assert r.resolved()[-1]["by"] == "timeout" and r.confirms()[0]["bh_wait"] is False
    r.broker.shutdown()


def test_a_login_card_pressed_by_braveheart_after_the_line_goes_off_is_not_remembered_as_a_persons_yes(tmp_path, on, store):
    """A card opened with the line ON, then the line turned OFF: Braveheart presses it, this fill goes ahead, but no "yes for this chat" is
    kept, so with Braveheart off the next fill asks again (a per-login "no" is never undone silently)."""
    r = Rig(timeout_s=5.0)
    r.broker.set_lines(BHLines({**FRESH_DEFAULTS, "ask_logins": True}, unanswered="refuse"))
    r.broker.set_braveheart(True)
    app_like = SimpleNamespace(home=on, broker=r.broker, notifier=SimpleNamespace(vault_needs_ok=lambda *a: None))
    ctx = vault.context_for(app_like, "run1", "chat1", "screen")
    e = add()
    out = {}
    t = threading.Thread(target=lambda: out.update(mode=vault._card(ctx, e, "sign_in")), daemon=True)
    t.start()
    r.spin(lambda: r.confirms())
    r.broker.set_lines(BHLines({**FRESH_DEFAULTS, "ask_logins": False}))        # the person turned the line off while the card was open
    t.join(5)
    assert out["mode"] == "card" and r.resolved()[-1]["by"] == "braveheart"
    assert vault._yes == {}                                                     # nothing remembered
    r.broker.set_braveheart(False)
    assert vault._level_mode(ctx, e) == "card"                                  # Braveheart off: the login asks again
    r.broker.shutdown()


def test_a_persons_yes_on_a_login_card_is_still_remembered_for_the_chat(tmp_path, on, store):
    r = Rig(timeout_s=5.0)
    app_like = SimpleNamespace(home=on, broker=r.broker, notifier=SimpleNamespace(vault_needs_ok=lambda *a: None))
    ctx = vault.context_for(app_like, "run1", "chat1", "screen")
    e = add()
    out = {}
    t = threading.Thread(target=lambda: out.update(mode=vault._card(ctx, e, "sign_in")), daemon=True)
    t.start()
    r.spin(lambda: r.confirms())
    r.broker.answer(r.confirms()[0]["id"], True, by="screen", choice="allow")
    t.join(5)
    assert out["mode"] == "card" and vault._level_mode(ctx, e) == "remembered"
    r.broker.shutdown()


def test_the_header_of_a_run_without_the_gui_broker_lists_only_the_protections_the_policy_enforces(tmp_path):
    from trigami.config import Settings, with_braveheart
    from trigami.registry import ModelEntry
    from trigami.session import open_session
    home, ws = tmp_path / "rhome2", tmp_path / "rws2"
    home.mkdir()
    ws.mkdir()
    main = ModelEntry(name="m", base_url="http://127.0.0.1:9/v1")
    for prot, want in ((None, []), (frozenset({"protect_settings"}), ["protect_program", "protect_destructive"])):
        settings = with_braveheart(Settings(), protect=prot) if prot is not None else Settings()
        s = open_session(entry=main, registry={"m": main}, reg_path=home / "models.toml", workspace=ws, home=home, settings=settings,
                         confirm=lambda tool, args, reason: False, braveheart=prot is None, fallback=False, recall=False)
        try:
            # braveheart=True with a plain callback (no lines): nothing about the ask lines is claimed
            assert s.audit.context["braveheart_lines_off"] == want
        finally:
            s.close()


def test_wait_s_that_is_not_a_finite_number_is_rejected(app):
    for bad in (float("inf"), float("-inf"), float("nan")):
        with pytest.raises(ApiError) as ei:
            call(app, "PUT", "/api/braveheart/lines", {"wait_s": bad})
        assert ei.value.status == 400
    assert bhlines.clamp_wait(float("inf")) == 60 and bhlines.clamp_wait(float("nan")) == 60


def test_turning_a_protection_off_needs_confirm(app):
    call(app, "POST", "/api/braveheart", {"confirm": True})
    with pytest.raises(ApiError) as e:
        call(app, "PUT", "/api/braveheart/lines", {"lines": {"protect_program": False}})
    assert e.value.status == 400 and app.lines.on("protect_program")


def test_a_failed_save_changes_nothing(app, monkeypatch):
    from trigami import bhlines
    call(app, "POST", "/api/braveheart", {"confirm": True})
    monkeypatch.setattr(bhlines, "save", lambda *a, **k: False)
    with pytest.raises(ApiError) as e:
        call(app, "PUT", "/api/braveheart/lines", {"lines": {"ask_office": True}})
    assert e.value.status == 500 and not app.lines.on("ask_office")
