"""Build 84, item 176 and item 225: which locked cards Braveheart answers, through the real ConfirmBroker.

Originally the record of 1.19.0 (item 221a); now the contract of the restriction lines (docs: Braveheart = allow all, with a line for each
kind of question). The rows with Braveheart OFF are exactly the old ones. Nothing here runs a command: the executor is a stub whose
last_decision is a real policy Decision.
"""
from __future__ import annotations

import pytest

from trigami.bhlines import GO_AHEAD, KEYS, PHONE_ONLY, BHLines
from trigami.policy import CONFIRM, Decision
from trigami.ui.broker import DESKTOP_RULE, NEVER_AUTO_RULES, ConfirmBroker

TIMEOUT = 0.3

# Locked rules that are NOT in NEVER_AUTO_RULES. With Braveheart off they show a card; with Braveheart on the remote ones are governed by
# ask_other_machines and the rest have no line (answered yes at once).
REMOTE_RULES = ["remote.reboot", "remote.credentials_cmd", "remote.recursive_delete", "remote.env_file", "remote.unreadable"]
NO_LINE_RULES = ["shell.recursive_delete", "locked.harness_path", "ext.hook_confirm"]
LOCKED_RULES = REMOTE_RULES + NO_LINE_RULES

CHOICES = [("a", "Choice A"), ("b", "Choice B")]
PHONE_RULES = set(PHONE_ONLY)

# Every card with a line: (rule, line, how it is raised, the button Braveheart presses ("" = a plain yes))
CARDS = [
    ("stack.install", "ask_installs", "confirm", ""),
    ("admin.prompt", "ask_admin", "choice", "pc"),
    ("admin.helper", "ask_admin", "choice", "helper"),
    (DESKTOP_RULE, "ask_desktop", "screen", "once"),
    ("doc.office_foreign", "ask_office", "confirm", ""),
    ("browse.sensitive", "ask_browser", "confirm", ""),
    ("browse.ext_sensitive", "ask_browser", "confirm", ""),
    ("exfil.after_read", "ask_browser", "confirm", ""),
    ("vault.fill", "ask_logins", "choice", "allow"),
    *[(r, "ask_other_machines", "confirm", "") for r in REMOTE_RULES],
    ("fallback.step", "ask_paid_model", "confirm", ""),
    ("fallback.full", "ask_paid_model", "confirm", ""),
]
IDS = [c[0] for c in CARDS]


class StubExecutor:
    def __init__(self, decision: Decision | None) -> None:
        self.last_decision = decision


def _locked(rule: str) -> Decision:
    # ext.hook_confirm mirrors executor._tighten: Decision(CONFIRM, why, locked=True, rule="ext.hook_confirm")
    return Decision(CONFIRM, f"test reason for {rule}", locked=True, rule=rule)


def asking(*, unanswered: str = "refuse", wait_s: float = 10, only: tuple = (), off: tuple = ()) -> BHLines:
    """Every line ON (or just those in `only`), except those in `off`; an unanswered card is refused by default."""
    on = set(only) if only else set(KEYS)
    return BHLines({k: (k in on and k not in off) for k in KEYS}, unanswered=unanswered, wait_s=wait_s)


@pytest.fixture
def rig():
    events: list[tuple[str, dict]] = []
    notes: list[tuple[str, dict]] = []
    broker = ConfirmBroker(lambda kind, data: events.append((kind, dict(data))), timeout_s=TIMEOUT)
    broker.add_listener(lambda kind, data: notes.append((kind, dict(data))))
    yield broker, events, notes
    broker.shutdown()


def _confirm(broker, rule: str, tool: str = "shell", args: dict | None = None) -> bool:
    cb = broker.make_callback("run1", StubExecutor(_locked(rule)))
    return cb(tool, args if args is not None else {"command": "x"}, "remote: test reason")


def _raise(broker, rule: str, how: str):
    """Raise one card of `rule` the way the product does. Returns (answered yes, the pressed button id)."""
    if how == "choice":
        go = GO_AHEAD[rule]
        got = broker.ask_choice("run1", "tool", "why", rule, [(go, "Go"), ("no", "No")])
        return bool(got), got
    if how == "screen":
        got = broker.ask_screen_choice("run1", "desktop_click", "why", rule, [("once", "Once"), ("app", "App"), ("no", "No")])
        return bool(got), got
    if rule.startswith("fallback."):
        cb = broker.make_callback("run1", StubExecutor(_locked(rule)))
        return cb("model_fallback", {"from": "a", "to": "b"}, "send"), ""
    if rule == "stack.install":
        return broker.ask("run1", "install_tools", "why", rule), ""
    return _confirm(broker, rule), ""


def _kinds(events):
    return [k for k, _ in events]


def _resolved_by(notes):
    return [d.get("by") for k, d in notes if k == "resolved"]


# ---- Braveheart OFF: every row is exactly what 1.19.0 did --------------------------------------------------------------------------------
@pytest.mark.parametrize("rule", LOCKED_RULES)
def test_braveheart_off_shows_locked_card_and_times_out(rig, rule):
    broker, events, notes = rig
    assert _confirm(broker, rule) is False
    confirms = [d for k, d in events if k == "confirm"]
    assert len(confirms) == 1
    assert confirms[0]["rule"] == rule and confirms[0]["locked"] is True and confirms[0]["bh_wait"] is False
    assert _resolved_by(notes) == ["timeout"]


@pytest.mark.parametrize("lines", [None, "all_on", "all_off"], ids=["default", "all_on", "all_off"])
@pytest.mark.parametrize("rule,line,how,go", CARDS, ids=IDS)
def test_braveheart_off_never_changes_with_the_lines(rig, rule, line, how, go, lines):
    broker, events, notes = rig
    if lines == "all_on":
        broker.set_lines(asking())
    elif lines == "all_off":
        broker.set_lines(BHLines({k: False for k in KEYS}, unanswered="approve", wait_s=0.05))
    ok, _got = _raise(broker, rule, how)
    assert ok is False
    assert _kinds(events).count("confirm") == 1 and events[0][1]["bh_wait"] is False
    assert _resolved_by(notes) == ["timeout"]


@pytest.mark.parametrize("rule", sorted(NEVER_AUTO_RULES))
def test_braveheart_off_nothing_remembered_presses_a_never_auto_card(rig, rule):
    broker, events, notes = rig
    broker.auto_all = True
    broker.auto_rules.add(rule)
    if rule == DESKTOP_RULE:
        ok = broker.ask_screen_choice("run1", "desktop_click", "why", rule, CHOICES) == ""
    elif rule in PHONE_RULES:
        ok = broker.ask_phone_only("run1", "remote_enable", "shown", "why", rule, "BOX", timeout_s=TIMEOUT) is False
    elif rule in ("vault.fill", "vault.after", "admin.prompt", "admin.helper"):
        ok = broker.ask_choice("run1", "tool", "why", rule, [(GO_AHEAD[rule], "Go")]) == ""
    else:
        ok = _confirm(broker, rule) is False
    assert ok
    assert _kinds(events).count("confirm") == 1
    assert _resolved_by(notes) == ["timeout"]


@pytest.mark.parametrize("rule", LOCKED_RULES)
def test_braveheart_off_allow_all_for_this_chat_never_answers_a_locked_card(rig, rule):
    # Launch 2.0 (S8): one rule. A locked card is never answered by "Stop asking in this chat" or "Don't ask again" (it used to be,
    # for a locked rule that was not in NEVER_AUTO_RULES).
    broker, events, notes = rig
    broker.auto_all = True
    broker.auto_rules.add(rule)
    assert _confirm(broker, rule) is False
    assert _kinds(events).count("confirm") == 1
    assert _resolved_by(notes) == ["timeout"]


# ---- Braveheart ON, line OFF (the fresh defaults): allow all --------------------------------------------------------------------------------
@pytest.mark.parametrize("rule,line,how,go", CARDS, ids=IDS)
def test_line_off_answers_at_once_by_braveheart(rig, rule, line, how, go):
    broker, events, notes = rig
    broker.set_braveheart(True)  # the fresh defaults: every ask line off
    ok, got = _raise(broker, rule, how)
    assert ok is True and got == go
    assert "confirm" not in _kinds(events)
    assert _resolved_by(notes) == ["braveheart"]


@pytest.mark.parametrize("rule", NO_LINE_RULES)
def test_a_locked_card_with_no_line_is_answered_at_once_even_with_every_line_on(rig, rule):
    broker, events, notes = rig
    broker.set_lines(asking())
    broker.set_braveheart(True)
    assert _confirm(broker, rule) is True
    assert "confirm" not in _kinds(events)
    assert _resolved_by(notes) == ["braveheart"]


def test_a_non_locked_remote_rule_has_no_line(rig):
    broker, events, notes = rig
    broker.set_lines(asking())
    broker.set_braveheart(True)
    cb = broker.make_callback("run1", StubExecutor(Decision(CONFIRM, "r", locked=False, rule="remote.write")))
    assert cb("remote_run", {"command": "x"}, "BOX as me: write") is True
    assert "confirm" not in _kinds(events)


# ---- Braveheart ON, line ON, nobody answers and the setting is "refuse": the old Braveheart behavior -----------------------------------
@pytest.mark.parametrize("rule,line,how,go", CARDS, ids=IDS)
def test_line_on_with_refuse_shows_the_card_and_times_out(rig, rule, line, how, go):
    broker, events, notes = rig
    broker.set_lines(asking(only=(line,)))
    broker.set_braveheart(True)
    ok, _got = _raise(broker, rule, how)
    assert ok is False
    assert _kinds(events).count("confirm") == 1
    assert [d for k, d in events if k == "confirm"][0]["bh_wait"] is False
    assert _resolved_by(notes) == ["timeout"]


@pytest.mark.parametrize("rule", sorted(PHONE_RULES))
def test_phone_only_cards_stay_outside_braveheart(rig, rule):
    broker, events, notes = rig
    for lines in (BHLines(), asking(unanswered="approve", wait_s=0.05)):  # the fresh defaults, and every line on with a quick wait
        events.clear()
        notes.clear()
        broker.set_lines(lines)
        broker.set_braveheart(True)
        assert broker.ask_phone_only("run1", "remote_enable", "shown", "why", rule, "BOX", timeout_s=TIMEOUT) is False
        assert _kinds(events).count("confirm") == 1 and events[0][1]["bh_wait"] is False
        assert _resolved_by(notes) == ["timeout"]


def test_stack_install_with_the_old_switch_wrapper_is_answered_at_once(rig):
    broker, events, notes = rig
    broker.set_lines(asking())
    broker.set_braveheart(True)
    broker.set_approve_installs(True)  # 1.9.2 "Approve installs too" is the line ask_installs turned off
    assert _confirm(broker, "stack.install") is True
    assert "confirm" not in _kinds(events)
    assert _resolved_by(notes) == ["braveheart"]
    assert broker.installs_auto() is True


def test_stack_install_with_the_line_on_waits(rig):
    broker, events, notes = rig
    broker.set_lines(asking())
    broker.set_braveheart(True)
    assert _confirm(broker, "stack.install") is False
    assert _kinds(events).count("confirm") == 1
    assert _resolved_by(notes) == ["timeout"]


def test_private_mode_card_under_braveheart_with_the_line_on_times_out(rig):
    broker, events, notes = rig
    broker.set_lines(asking())
    broker.set_braveheart(True)
    cb = broker.make_callback("run1", StubExecutor(None))
    assert cb("model_fallback", {"private": True}, "private mode") is False
    confirms = [d for k, d in events if k == "confirm"]
    assert len(confirms) == 1 and confirms[0].get("private") is True
    assert _resolved_by(notes) == ["timeout"]


def test_private_mode_card_with_the_line_off_is_answered_at_once_with_the_text_as_shown(rig):
    broker, events, notes = rig
    broker.set_braveheart(True)
    args = {"private": True, "sent": "the text"}
    cb = broker.make_callback("run1", StubExecutor(None))
    assert cb("model_fallback", args, "private mode") is True
    assert "edited" not in args and args["sent"] == "the text"
    assert "confirm" not in _kinds(events)
    assert _resolved_by(notes) == ["braveheart"]
