"""Build 48: how stuck runs end. Plan revisions, the stall clock, the research rung, the hint and the bounded hand-off."""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from trigami.fallback import (DayCounter, FallbackConfig, FallbackEscalator, FallbackProvider, STALL_SYSTEM)
from trigami.gate import Gate, plan_key
from trigami.ladder import EscalationRequest, Ladder, LadderConfig
from trigami.providers.base import AssistantTurn
from trigami.track import MAX_FREE_REFUSALS, PlanState, ToolCallCtx, TrackConfig, Tracker
from trigami.ui.broker import ConfirmBroker


def tc(step, name, args, text="out", status="ok"):
    return ToolCallCtx(step, name, args, status, text)


class Fake:
    supports_stream = False

    def __init__(self, script=()):
        self.script, self.calls, self.sampling, self.seen = list(script), 0, {}, []

    def chat(self, messages, tools, **kw):
        self.calls += 1
        self.seen.append(list(messages))
        item = self.script.pop(0) if self.script else "ok"
        return AssistantTurn(text=item)

    def close(self):
        pass


# ---- plan revisions ---------------------------------------------------------------------------

class PlanRevisionTests(unittest.TestCase):
    def setUp(self):
        self.gate = Gate()
        self.events = []
        self.plan = PlanState(lambda k, d: self.events.append((k, d)), self.gate)

    def test_plan_key_ignores_numbers_case_and_punctuation(self):
        self.assertEqual(plan_key("3. Fix the Tests!"), plan_key("fix  the tests"))

    def test_reworded_plan_is_accepted_and_keeps_ticks_of_reworded_done_steps(self):
        self.plan.call({"action": "set", "steps": "Make the board\nFix the tests\nWrite the README"})
        self.plan.done[0] = True
        out = self.plan.call({"action": "set", "steps": "1. make the board.\n2. Repair failing tests and run them\n3. Write README file"})
        self.assertTrue(out.startswith("Plan set"), out)
        self.assertEqual(self.plan.done, [True, False, False])

    def test_dropping_work_is_refused_with_instructions_and_drop_with_why_is_accepted(self):
        self.plan.call({"action": "set", "steps": "Make the board\nFix the tests\nWrite the README"})
        out = self.plan.call({"action": "set", "steps": "Make the board"})
        self.assertTrue(out.startswith("error: the new plan drops open steps 2, 3"), out)
        self.assertIn("drop:", out)
        self.assertIn("why:", out)
        self.assertEqual(self.plan.total, 3)
        no_why = self.plan.call({"action": "set", "steps": "Make the board", "drop": "2,3"})
        self.assertIn("'why'", no_why)
        ok = self.plan.call({"action": "set", "steps": "Make the board", "drop": "2,3", "why": "the user changed the goal"})
        self.assertTrue(ok.startswith("Plan set: 1 steps"), ok)

    def test_a_refused_plan_call_does_not_count_toward_the_stall(self):
        t = Tracker("g", 60, TrackConfig(stall_steps=4), None, None, self.gate)
        t.plan.call({"action": "set", "steps": "one\ntwo\nthree"})
        t._last_progress_step = 0
        t.plan.progressed = False
        for step in range(1, 3):
            t.after_tool_call(tc(step, "plan", {"action": "set"}, "error: the new plan drops open steps 2"))
        # two refused calls were free: the clock moved with them (up to MAX_FREE_REFUSALS)
        self.assertEqual(t._last_progress_step, MAX_FREE_REFUSALS)
        t.after_tool_call(tc(3, "plan", {"action": "set"}, "error: the new plan drops open steps 2"))
        self.assertEqual(t._last_progress_step, MAX_FREE_REFUSALS)  # but not without limit


# ---- the stall clock --------------------------------------------------------------------------

class ActivityTests(unittest.TestCase):
    def tracker(self, stall=4):
        t = Tracker("g", 100, TrackConfig(stall_steps=stall), None, None, None)
        t.plan.call({"action": "set", "steps": "one\ntwo"})
        return t

    def test_changing_test_results_keep_a_run_from_stalling_but_a_loop_still_stalls(self):
        t = self.tracker()
        stops = []
        for i in range(1, 9):
            # each run fails a different number of tests: that is work, not a loop
            r = t.after_tool_call(tc(i, "shell", {"command": f"node --test a{i}"}, f"tests {20 - i} passed, {i} failed"))
            stops.append(r.stop_status)
        self.assertFalse(any(stops), stops)
        # the same result again and again: stall
        t2 = self.tracker()
        res = [t2.after_tool_call(tc(i, "read_file", {"path": f"f{i}"}, "same")).stop_status for i in range(1, 12)]
        self.assertTrue(any(res), res)

    def test_activity_is_capped(self):
        t = self.tracker(stall=3)
        res = [t.after_tool_call(tc(i, "web_search", {"query": f"q{i}"}, f"r{i}")).stop_status for i in range(1, 30)]
        self.assertTrue(any(res), "endless new look-ups must still stall in the end")


# ---- the ladder order -------------------------------------------------------------------------

class SpyEscalator:
    def __init__(self, hint="try X"):
        self.hint, self.order, self.last_outcome = hint, [], ""

    def escalate(self, req):
        from trigami.ladder import EscalationResult
        self.order.append("escalate")
        return EscalationResult(self.hint) if self.hint else None

    def handoff(self, req):
        self.order.append("handoff")
        return True


class LadderOrderTests(unittest.TestCase):
    def climb(self, ladder, n=14):
        fired = []
        for step in range(1, n):
            out = ladder.on_stall(step * 4, 12, "goal", "fix the test")
            if out.kind == "act":
                fired.append((out.rungs, out.nudge))
            if out.kind == "exhausted":
                fired.append((("exhausted",), ""))
                break
        return fired

    def test_research_comes_before_any_help_from_another_model(self):
        spy = SpyEscalator()
        lad = Ladder(LadderConfig(can_switch_mode=False, research=True, escalation=True, handoff=True),
                     escalator=spy)
        lad.error_hint = lambda: "Cannot find module 'test'"
        fired = self.climb(lad)
        names = [r for rungs, _ in fired for r in rungs]
        self.assertEqual(names, ["reanchor", "research", "escalate", "handback", "handoff", "split", "ask_user", "exhausted"])
        research_nudge = next(n for rungs, n in fired if "research" in rungs)
        self.assertIn("web_search", research_nudge)
        self.assertIn("Cannot find module 'test'", research_nudge)
        self.assertEqual(spy.order, ["escalate", "handoff"])

    def test_no_research_without_web_search_and_no_help_without_a_fallback(self):
        lad = Ladder(LadderConfig(can_switch_mode=False))
        names = [r for rungs, _ in self.climb(lad) for r in rungs]
        self.assertEqual(names, ["reanchor", "split", "ask_user", "exhausted"])

    def test_final_message_says_what_was_tried(self):
        spy = SpyEscalator(hint="")
        spy.last_outcome = "declined"
        lad = Ladder(LadderConfig(can_switch_mode=False, research=True, escalation=True, handoff=True), escalator=spy)
        self.climb(lad)
        text = lad.summary()
        self.assertIn("searching the web", text)
        self.assertIn("asking the fallback model for a hint: declined", text)


# ---- the fallback side ------------------------------------------------------------------------

class FallbackStallTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        self.asked, self.answer, self.events = [], True, []
        self.fb = Fake(["Use `node --test` without the folder: it finds test files itself."] * 6)
        self.primary = Fake(["local"] * 10)

    def confirm(self, tool, args, reason):
        self.asked.append((tool, dict(args), reason))
        return self.answer

    def make(self, **cfg):
        c = FallbackConfig(model="claude", **{"on_stuck": True, **cfg})
        w = FallbackProvider(self.primary, "local", lambda: self.fb, "claude", c, DayCounter(self.home), self.confirm)
        w.on_event = lambda k, d: self.events.append((k, d))
        return w

    def req(self):
        return EscalationRequest("make the tests pass", "run the tests", "stuck", 12)

    def test_the_hint_is_one_short_question_asking_for_guidance_not_the_chat(self):
        w = self.make()
        esc = FallbackEscalator(w, lambda: "Cannot find module 'C:\\x\\test'")
        res = esc.escalate(self.req())
        self.assertIn("Advice from claude", res.text)
        sent = self.fb.seen[0]
        self.assertEqual(sent[0]["content"], STALL_SYSTEM)
        self.assertIn("Cannot find module", sent[1]["content"])
        self.assertIn("make the tests pass", sent[1]["content"])
        self.assertEqual(len(sent), 2)  # system + one question: no conversation
        self.assertTrue(self.asked[0][1].get("question"))

    def test_at_most_two_hints_a_run_and_a_new_run_starts_over(self):
        esc = FallbackEscalator(self.make(mode="auto"))
        got = [esc.escalate(self.req()) for _ in range(3)]
        self.assertEqual([bool(g) for g in got], [True, True, False])
        esc.new_run()
        self.assertTrue(esc.escalate(self.req()))

    def test_declined_hint_means_no_hand_off_and_no_second_card(self):
        self.answer = False
        w = self.make()
        esc = FallbackEscalator(w)
        self.assertIsNone(esc.escalate(self.req()))
        self.assertFalse(esc.handoff(self.req()))
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(esc.last_outcome, "declined")
        self.assertEqual(self.fb.calls, 0)

    def test_a_card_nobody_answers_ends_as_a_timeout_and_the_run_can_stop(self):
        broker = ConfirmBroker(lambda k, p: None, timeout_s=0.3)
        w = self.make()
        w.confirm = broker.make_callback("r", type("E", (), {"last_decision": None})())
        esc = FallbackEscalator(w)
        self.assertIsNone(esc.escalate(self.req()))
        self.assertEqual(esc.last_outcome, "timeout")
        self.assertTrue(any(k == "warning" and "Nobody answered" in d["message"] for k, d in self.events))

    def test_hand_off_is_one_turn_then_the_next_call_goes_to_the_main_model(self):
        w = self.make(mode="auto")
        esc = FallbackEscalator(w)
        self.assertTrue(esc.handoff(self.req()))
        t1 = w.chat([{"role": "user", "content": "the chat"}], None)
        t2 = w.chat([{"role": "user", "content": "the chat"}], None)
        t3 = w.chat([{"role": "user", "content": "the chat"}], None)
        self.assertEqual([t1.model, t2.model, t3.model], ["claude", "local", "local"])
        self.assertEqual(self.fb.calls, 1)
        self.assertTrue(any(k == "fallback_return" for k, _ in self.events))
        self.assertFalse(esc.handoff(self.req()))  # one per run

    def test_an_armed_hand_off_does_not_survive_into_the_next_run(self):
        w = self.make(mode="auto")
        esc = FallbackEscalator(w)
        self.assertTrue(esc.handoff(self.req()))  # armed, then the run ended before the next model call
        esc.new_run()  # the next run starts
        self.assertEqual(w.chat([{"role": "user", "content": "other task"}], None).model, "local")
        self.assertEqual(self.fb.calls, 0)

    def test_an_armed_hand_off_with_pictures_in_history_goes_without_them(self):
        w = self.make(mode="auto")
        esc = FallbackEscalator(w)
        self.assertTrue(esc.handoff(self.req()))
        msgs = [{"role": "user", "content": [{"type": "text", "text": "see"},
                                            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}]
        t = w.chat(msgs, None)
        self.assertEqual(t.model, "claude")
        self.assertNotIn("image_url", str(self.fb.seen[0]))
        self.assertEqual(w.chat(msgs, None).model, "local")

    def test_no_hand_off_in_private_mode_or_when_stuck_help_is_off(self):
        w = self.make(mode="auto")
        w.private = object()
        self.assertFalse(FallbackEscalator(w).handoff(self.req()))
        w2 = self.make(mode="auto", on_stuck=False)
        self.assertFalse(FallbackEscalator(w2).handoff(self.req()))

    def test_the_stuck_hint_survives_the_step_that_raised_it(self):
        w = self.make(mode="auto")
        w.note_stuck_hint()
        w.note_outcome("ok")  # the same step ends well; the hint must still be there
        self.assertTrue(w._stuck())
        w.note_outcome("ok")  # a later good step clears it as before
        self.assertFalse(w._stuck())

    def test_hand_off_card_appears_only_after_research_in_the_ladder(self):
        w = self.make()
        esc = FallbackEscalator(w)
        lad = Ladder(LadderConfig(can_switch_mode=False, research=True, escalation=True, handoff=True), escalator=esc)
        seen = []
        for step in range(1, 12):
            out = lad.on_stall(step * 4, 12, "goal", "step")
            if out.kind == "act":
                seen.append((out.rungs, len(self.asked)))
        research_at = next(i for i, (r, _n) in enumerate(seen) if "research" in r)
        first_card = next(i for i, (_r, n) in enumerate(seen) if n > 0)
        self.assertLess(research_at, first_card)


from tests import test_agent  # noqa: E402


class StuckPathResearchFirstTests(test_agent.Base):
    """The bad-steps / no-progress path (agent._note_progress) sends the model to the web first, and only a web_search that
    really ran, or a nudge ignored twice, lets the hand-off happen."""

    def agent(self):
        a = self.make_agent()
        self.hints = []
        a.provider.note_stuck_hint = lambda: self.hints.append(1)
        return a

    def fail(self, a, n):
        for _ in range(n):
            a._note_progress("shell", "error", "error: boom")

    def test_ignored_nudges_do_not_skip_the_web_but_do_not_block_help_forever(self):
        a = self.agent()
        self.fail(a, 3)
        self.assertEqual((len(a._nudges), self.hints), (1, []))   # nudge 1
        self.fail(a, 3)
        self.assertEqual((len(a._nudges), self.hints), (2, []))   # still no search: nudge 2, not the fallback yet
        self.fail(a, 3)
        self.assertEqual(len(self.hints), 1)                       # ignored twice: help is allowed

    def test_a_real_search_after_the_nudge_goes_to_the_hint_at_once(self):
        a = self.agent()
        self.fail(a, 3)
        a._note_progress("web_search", "ok", "1. x")
        self.fail(a, 3)
        self.assertEqual((len(a._nudges), len(self.hints)), (1, 1))


if __name__ == "__main__":
    unittest.main()
