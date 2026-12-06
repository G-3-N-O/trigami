"""Build 50: per-run limits on help from the fallback model, the call-format nudge before a bad-steps hand-off,
the ledger count of hand-offs, and the locked card for a hand-off where the fallback model sees the chat."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from trigami.agent import Agent, FORMAT_NUDGE
from trigami.executor import Executor
from trigami.fallback import (DayCounter, FALLBACK_STEP_RULE, FallbackConfig, FallbackEscalator, FallbackProvider,
                              RUN_MAX_HINTS, RUN_MAX_STEPS)
from trigami.ladder import EscalationRequest
from trigami.policy import CONFIRM, Decision, Policy
from trigami.providers.base import AssistantTurn, ToolCall
from trigami.tools import Toolbox
from trigami.track import STATUS_STALL
from trigami.ui.broker import NEVER_AUTO_RULES, ConfirmBroker
from trigami.usage import Recorder
from tests import test_agent


class Fake:
    supports_stream = False

    def __init__(self, script=()):
        self.script, self.calls, self.sampling, self.seen = list(script), 0, {}, []

    def chat(self, messages, tools, **kw):
        self.calls += 1
        self.seen.append(list(messages))
        item = self.script.pop(0) if self.script else "ok"
        return item if isinstance(item, AssistantTurn) else AssistantTurn(text=item)

    def close(self):
        pass


def req():
    return EscalationRequest("make the tests pass", "run the tests", "stuck", 12)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        self.asked, self.events = [], []
        self.fb = Fake(["advice"] * 20)
        self.primary = Fake(["local"] * 20)

    def confirm(self, tool, args, reason):
        self.asked.append((tool, dict(args), reason))
        return True

    def make(self, **cfg):
        c = FallbackConfig(model="claude", **{"on_stuck": True, **cfg})
        w = FallbackProvider(self.primary, "local", lambda: self.fb, "claude", c, DayCounter(self.home), self.confirm)
        w.on_event = lambda k, d: self.events.append((k, d))
        w.nudge_format = True  # an agent sets this
        return w


class RunLimitTests(Base):
    def test_hints_are_capped_at_two_a_run_whatever_asked(self):
        w = self.make(mode="auto")
        self.assertTrue(w._question_handoff("q1", "stuck"))
        self.assertTrue(w._question_handoff("q2", "stalled"))
        self.assertIsNone(w._question_handoff("q3", "stuck"))
        self.assertEqual(w.last_outcome, "run_limit")
        self.assertEqual(self.fb.calls, RUN_MAX_HINTS)
        self.assertTrue(any(k == "warning" and "limit for this run" in d["message"] for k, d in self.events))
        self.assertFalse(any("limit for today" in d.get("message", "") for k, d in self.events))

    def test_one_step_a_run_whatever_asked(self):
        w = self.make(mode="auto")
        msgs = [{"role": "user", "content": "chat"}]
        self.assertIsNotNone(w._fallback(msgs, None, {}, "x", None, "stuck"))
        self.assertIsNone(w._fallback(msgs, None, {}, "x", None, "stalled"))
        self.assertEqual((w.last_outcome, self.fb.calls), ("run_limit", RUN_MAX_STEPS))

    def test_the_main_model_being_down_is_never_limited(self):
        w = self.make(mode="auto")
        msgs = [{"role": "user", "content": "chat"}]
        for _ in range(4):
            self.assertIsNotNone(w._fallback(msgs, None, {}, "down", None, "down"))
        self.assertEqual(self.fb.calls, 4)

    def test_a_new_run_starts_over_including_the_question_first_rule(self):
        w = self.make(mode="auto")
        w._question_handoff("q1", "stuck")
        w._fallback([{"role": "user", "content": "c"}], None, {}, "x", None, "stuck")
        self.assertEqual(w.next_stuck_help(), "spent")
        w.new_run()
        self.assertEqual(w.next_stuck_help(), "question")
        self.assertEqual((w._run_hints, w._run_steps, w._question_sent, w.calls), (0, 0, False, 0))

    def test_next_stuck_help_follows_the_order_the_provider_uses(self):
        w = self.make(mode="auto")
        self.assertEqual(w.next_stuck_help(), "question")
        w._question_handoff("q1", "stuck")
        self.assertEqual(w.next_stuck_help(), "step")
        w._fallback([{"role": "user", "content": "c"}], None, {}, "x", None, "stuck")
        self.assertEqual(w.next_stuck_help(), "spent")
        self.assertEqual(self.make(on_stuck=False).next_stuck_help(), "none")

    def test_the_ladder_sees_hints_used_on_the_no_progress_path(self):
        w = self.make(mode="auto")
        esc = FallbackEscalator(w)
        w._question_handoff("q1", "stuck")
        w._question_handoff("q2", "stuck")
        self.assertIsNone(esc.escalate(req()))
        self.assertEqual(esc.last_outcome, "run limit reached")
        self.assertEqual(self.fb.calls, 2)

    def test_the_ladder_step_counts_against_the_stuck_path_step(self):
        w = self.make(mode="auto")
        esc = FallbackEscalator(w)
        self.assertTrue(esc.handoff(req()))
        w.chat([{"role": "user", "content": "chat"}], None)  # the armed step goes out
        w._question_sent = True
        w._bad = w.cfg.stuck_after
        w.chat([{"role": "user", "content": "chat"}], None)  # the stuck path would send the chat: over the limit
        self.assertEqual(self.fb.calls, 1)
        self.assertEqual(self.primary.calls, 1)

    def test_stuck_chat_over_the_limit_asks_once_and_then_goes_on_with_the_main_model(self):
        w = self.make(mode="auto")
        w._run_hints = w._run_steps = 9
        w._bad = w.cfg.stuck_after
        for _ in range(3):
            w.chat([{"role": "user", "content": "chat"}], None)
        self.assertEqual(self.fb.calls, 0)
        self.assertGreaterEqual(self.primary.calls, 3)
        self.assertEqual(sum(1 for k, d in self.events if k == "warning" and "limit for this run" in d["message"]), 1)


class AuditAndRememberTests(Base):
    def test_a_refused_hand_off_is_audited_as_run_limit_and_denied(self):
        from trigami.audit import AuditLog
        log = self.home / "audit.jsonl"
        w = self.make(mode="auto")
        w.audit = AuditLog(log, {"profile": "safe"})
        w._question_handoff("q1", "stuck")
        w._question_handoff("q2", "stalled")
        w._question_handoff("q3", "stuck")
        rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
        last = rows[-1]
        self.assertEqual((last["tool"], last["verdict"]), ("model_fallback", "deny"))
        self.assertEqual((last["args"]["trigger"], last["args"]["outcome"], last["args"]["calls_this_run"]), ("stuck", "run_limit", 2))
        self.assertEqual([r["args"]["outcome"] for r in rows[:2]], ["answered", "answered"])


class FormatNudgeTests(Base):
    def test_three_bad_steps_nudge_first_and_the_fourth_hands_off(self):
        w = self.make()
        w.note_outcome("bad"), w.note_outcome("bad")
        self.assertFalse(w.take_format_nudge())
        w.note_outcome("bad")
        self.assertTrue(w.take_format_nudge())
        self.assertFalse(w.take_format_nudge())  # once
        self.assertFalse(w._stuck())
        w.note_outcome("bad")
        self.assertTrue(w._stuck())

    def test_a_good_step_after_the_nudge_ends_the_episode(self):
        w = self.make()
        for _ in range(3):
            w.note_outcome("bad")
        w.take_format_nudge()
        w.note_outcome("ok")
        self.assertEqual(w._bad, 0)
        for _ in range(3):
            w.note_outcome("bad")
        self.assertTrue(w.take_format_nudge())  # a later episode gets its own nudge

    def test_nudges_are_capped_per_run(self):
        w = self.make()
        n = 0
        for _ in range(5):
            for _ in range(3):
                w.note_outcome("bad")
            n += int(w.take_format_nudge())
            w.note_outcome("ok")
        self.assertEqual(n, 2)

    def test_a_no_progress_hint_is_not_held_back_by_the_format_nudge(self):
        w = self.make()
        w.note_stuck_hint()
        w.note_outcome("bad")
        self.assertFalse(w.take_format_nudge())
        self.assertTrue(w._stuck())

    def run_agent(self, script):
        self.primary = Fake(script)
        w = self.make(mode="auto")
        ex = Executor(Policy(self.home), Toolbox(self.home, trust_env=False), lambda *a: False)
        return Agent(w, ex, tool_mode="native", max_steps=12).run("do a thing")

    BAD = AssistantTurn(tool_calls=[ToolCall("c1", "shell", {}, parse_error="not JSON")])

    def test_the_agent_sends_the_nudge_on_the_next_call_and_the_run_goes_on_instead_of_ending(self):
        res = self.run_agent([self.BAD, self.BAD, self.BAD, AssistantTurn(text="done: fixed")])
        self.assertEqual(self.fb.calls, 0, "the format nudge came first and the model then recovered")
        sent = json.dumps(self.primary.seen[3])
        self.assertIn("not valid tool calls", sent)
        self.assertNotIn("not valid tool calls", json.dumps(self.primary.seen[2]))
        self.assertEqual(res.status, "done")

    def test_the_hand_off_comes_only_after_the_nudge_failed_too(self):
        res = self.run_agent([self.BAD, self.BAD, self.BAD, self.BAD, "what is the right call format?", "ok",
                              AssistantTurn(text="done")])
        self.assertEqual(self.fb.calls, 1, "one short question went to the fallback model")
        self.assertIn("not valid tool calls", json.dumps(self.primary.seen[3]))
        self.assertEqual(res.status, "done")


    def test_bad_replies_and_an_empty_question_still_end_the_run(self):
        res = self.run_agent([self.BAD] * 4 + [""] + [self.BAD] * 8)
        self.assertEqual(res.status, "parse_failed")
        self.assertEqual(self.fb.calls, 0)
        self.assertLessEqual(self.primary.calls, 8)

    def test_bad_replies_when_the_question_call_fails_still_end_the_run(self):
        from trigami.providers.base import ProviderError

        class Broken(Fake):
            def chat(self, messages, tools, **kw):
                if tools is None:
                    raise ProviderError("no tools, no reply")
                return super().chat(messages, tools, **kw)
        self.primary = Broken([self.BAD] * 20)
        w = self.make(mode="auto")
        ex = Executor(Policy(self.home), Toolbox(self.home, trust_env=False), lambda *a: False)
        res = Agent(w, ex, tool_mode="native", max_steps=12).run("do a thing")
        self.assertEqual(res.status, "parse_failed")
        self.assertLessEqual(self.primary.calls, 8)


class NoProgressStopTests(test_agent.Base):
    def agent(self, state):
        a = self.make_agent()
        a.provider.note_stuck_hint = lambda: None
        a.provider.next_stuck_help = lambda: state
        a.provider.run_help_summary = lambda: "2 hints and 1 step by the fallback model"
        return a

    def fail(self, a, n):
        for _ in range(n):
            a._note_progress("shell", "error", "error: boom")

    def test_when_the_run_limits_are_spent_the_stall_ends_the_run_and_says_what_was_tried(self):
        a = self.agent("spent")
        a._note_progress("web_search", "ok", "1. x")
        self.fail(a, 3)
        self.assertIsNotNone(a._stop)
        status, text = a._stop
        self.assertEqual(status, STATUS_STALL)
        self.assertIn("tried:", text)
        self.assertIn("2 hints and 1 step", text)

    def test_while_help_is_left_the_run_goes_on(self):
        a = self.agent("step")
        a._note_progress("web_search", "ok", "1. x")
        self.fail(a, 3)
        self.assertIsNone(a._stop)


class LedgerCountTests(Base):
    def test_fbs_counts_a_question_and_a_step(self):
        w = self.make(mode="auto")
        rec = Recorder(self.home, run="r1", caller="you", project="", model="local", cloud=False)
        w.usage = rec
        w._question_handoff("a short question", "stuck")
        w._fallback([{"role": "user", "content": "chat"}], None, {}, "x", None, "stuck")
        self.assertEqual(rec.fallbacks, 2)


class LockedCardTests(unittest.TestCase):
    def test_the_rule_is_on_the_never_auto_list(self):
        self.assertIn(FALLBACK_STEP_RULE, NEVER_AUTO_RULES)

    def _card(self, broker, args, decision):
        """Raise a model_fallback card from a thread; return (thread, result list)."""
        out = []
        ex = type("E", (), {"last_decision": decision})()
        cb = broker.make_callback("r1", ex)
        t = threading.Thread(target=lambda: out.append(cb("model_fallback", dict(args), "why")), daemon=True)
        t.start()
        return t, out

    def setUp(self):
        self.published = []
        self.broker = ConfirmBroker(lambda k, p: self.published.append((k, p)), timeout_s=5)
        self.addCleanup(self.broker.shutdown)
        self.step = Decision(CONFIRM, "x", locked=True, rule=FALLBACK_STEP_RULE)

    def test_braveheart_answers_a_one_question_card_but_never_a_step_card(self):
        from trigami.bhlines import BHLines, upgrade_defaults
        self.broker.set_lines(BHLines(upgrade_defaults(False), unanswered="refuse"))  # build 84: the paid-model line is on, nobody answering means no
        self.broker.set_braveheart(True)
        t, out = self._card(self.broker, {"from": "a", "to": "b", "sent": "q", "question": True}, None)
        t.join(2)
        self.assertEqual(out, [True])
        t2, out2 = self._card(self.broker, {"from": "a", "to": "b"}, self.step)
        time.sleep(0.4)
        self.assertEqual(out2, [], "the whole-conversation card is waiting for a click")
        pend = [p for k, p in self.published if k == "confirm" and p["rule"] == FALLBACK_STEP_RULE]
        self.assertEqual(len(pend), 1)
        self.assertTrue(pend[0]["locked"])
        self.broker.answer(pend[0]["id"], True)
        t2.join(2)
        self.assertEqual(out2, [True])

    def test_turning_braveheart_on_does_not_answer_a_waiting_step_card(self):
        from trigami.bhlines import BHLines, upgrade_defaults
        self.broker.set_lines(BHLines(upgrade_defaults(False), unanswered="refuse"))
        t, out = self._card(self.broker, {"from": "a", "to": "b"}, self.step)
        time.sleep(0.3)
        self.broker.set_braveheart(True)
        time.sleep(0.3)
        self.assertEqual(out, [])
        pend = [p for k, p in self.published if k == "confirm"][0]
        self.broker.answer(pend["id"], False)
        t.join(2)
        self.assertEqual(out, [False])

    def test_ticking_dont_ask_again_on_a_step_card_does_not_skip_the_next_one(self):
        step_args = {"from": "a", "to": "b"}
        t, out = self._card(self.broker, step_args, self.step)
        time.sleep(0.3)
        pend = [p for k, p in self.published if k == "confirm"][0]
        self.broker.answer(pend["id"], True, remember_rule=True)
        t.join(2)
        self.assertEqual(out, [True])
        t2, out2 = self._card(self.broker, step_args, self.step)
        time.sleep(0.4)
        self.assertEqual(out2, [], "asked again")
        pend2 = [p for k, p in self.published if k == "confirm"][1]
        self.broker.answer(pend2["id"], False)
        t2.join(2)

    def test_allow_all_and_remembered_answers_do_not_skip_it(self):
        self.broker.auto_all = True
        self.broker.auto_rules.add(FALLBACK_STEP_RULE)
        t, out = self._card(self.broker, {"from": "a", "to": "b"}, self.step)
        time.sleep(0.3)
        self.assertEqual(out, [])
        pend = [p for k, p in self.published if k == "confirm"][0]
        self.broker.answer(pend["id"], False)
        t.join(2)

    def test_session_wiring_sets_the_rule_for_step_cards_only(self):
        from trigami.config import Settings
        from trigami.fallback import save_config
        from trigami.registry import ModelEntry
        from trigami.session import open_session
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home, ws = Path(tmp.name) / "h", Path(tmp.name) / "ws"
        home.mkdir()
        ws.mkdir()
        main = ModelEntry(name="m", base_url="http://127.0.0.1:9/v1")
        fb = ModelEntry(name="claude", base_url="https://api.anthropic.com", protocol="anthropic", hosted=True,
                        probe=False, api_key_env="ANTHROPIC_API_KEY")
        save_config(home, FallbackConfig(model="claude"))
        seen = []

        def confirm(tool, args, reason):
            d = s.executor.last_decision
            seen.append((args.get("question"), getattr(d, "rule", None), getattr(d, "locked", None)))
            return True

        s = open_session(entry=main, registry={"m": main, "claude": fb}, reg_path=home / "models.toml", workspace=ws,
                         home=home, settings=Settings(), confirm=confirm)
        self.addCleanup(s.close)
        s.provider.confirm("model_fallback", {"from": "a", "to": "b", "question": True}, "r")
        s.provider.confirm("model_fallback", {"from": "a", "to": "b"}, "r")
        self.assertEqual(seen, [(True, None, None), (None, FALLBACK_STEP_RULE, True)])
        self.assertIsNone(s.executor.last_decision)


if __name__ == "__main__":
    unittest.main()
