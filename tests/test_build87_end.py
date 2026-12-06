"""Build 87: the end of a run against the target the task states. Real Agent loop, real Tracker, Ladder and Gate; only the model (a scripted
rule), the shell result, the web search and the fallback model are stand-ins. Nothing here touches the network or a real model."""

from __future__ import annotations

import unittest
from unittest import mock

from trigami import growth
from trigami.gate import Gate

from .gate_helpers import call, plan_set, say
from .test_b85_stuck import FakeFallback, Model, Stuck, seen

TASK = "Write grade.py and keep running grade.py until at least 98% pass."
GRADE = "python grade.py"


def out(pct: float) -> str:
    n = round(536 * pct / 100)
    return f"exit code 0\nqueries run: 536   matched: {n}   ({n / 536 * 100:.2f}%)"


def grade():
    return call("shell", command=GRADE)


def script(*turns):
    """The model answers with the next turn of the list for each call; at the end it keeps repeating the last turn."""
    turns = list(turns)
    return lambda messages, n: turns[min(n - 1, len(turns) - 1)]


class End(Stuck):
    def make(self, rule, *, scores=(97.0,), **attrs):
        self.shell_result = lambda k: out(scores[min(k - 1, len(scores) - 1)])
        self.model = Model(rule)
        kw = {"max_steps": attrs.pop("max_steps", 120)}
        agent = self.build(self.model, fallback=FakeFallback(["Try a different approach."] * 6), gate=Gate(self.root), **kw)
        for k, v in attrs.items():
            setattr(agent, k, v)
        return agent

    def held(self):
        return [r for r in self.gate_rows() if r.get("verdict") == "final_held" and r.get("reason") == "target_missed"]

    def raised(self):
        return [d for k, d in self.events if k == "limit_raised"]


class SendBackTests(End):
    def test_a_97_percent_final_is_sent_back_and_not_marked_done(self):
        agent = self.make(script(grade(), say("All finished, it works."), grade(), say("Now it passes.")), scores=(97.0, 98.6))
        res = self.run_agent(agent, TASK)
        self.assertEqual(res.status, "done")
        self.assertEqual(len(self.held()), 1)
        hold = self.model.calls[2][-1]["content"]
        self.assertIn("98%", hold)
        self.assertIn("say so plainly", hold)
        self.assertEqual(res.final, "Now it passes.")
        self.assertEqual(self.model.n, 4, "sent back once, then accepted when the check showed 98.6%")

    def test_a_score_that_keeps_rising_keeps_being_sent_back_past_the_gate_cap(self):
        agent = self.make(script(grade(), say("done"), grade(), say("done"), grade(), say("done"), grade(), say("done"), grade(), say("OK")),
                          scores=(90.0, 93.0, 95.0, 97.0, 99.0))
        res = self.run_agent(agent, TASK)
        self.assertEqual(res.status, "done")
        self.assertEqual(len(self.held()), 4, "more holds than MAX_CORRECTIVES (2): its own counter")
        self.assertEqual([d for k, d in self.events if k == "help_step"], [], "a rising score is progress: no help steps")

    def test_a_flat_score_starts_the_help_steps_then_ends_honestly_as_stall(self):
        # the model checks and answers, over and over, always at 97.57%: every hold after the first is flat
        agent = self.make(lambda messages, n: grade() if n % 2 == 1 else say("It works now."), scores=(97.57,))
        res = self.run_agent(agent, TASK)
        self.assertEqual(res.status, "stall")
        self.assertTrue(res.final.startswith("Not finished:"), res.final[:200])
        self.assertIn("97.57", res.final.splitlines()[0])
        self.assertTrue(agent._tracker.honest_end)
        self.assertTrue([d for k, d in self.events if k == "help_step"], "the help steps ran before the end")
        self.assertGreater(len(self.held()), 1)

    def test_a_final_that_admits_the_miss_does_not_switch_the_check_off(self):
        agent = self.make(script(grade(), say("It is not finished: 97% is below the target."), grade(), say("Fixed, 98.6%.")),
                          scores=(97.0, 98.6))
        res = self.run_agent(agent, TASK)
        self.assertEqual(res.status, "done")
        self.assertEqual(len(self.held()), 1, "held although the answer said it was short")

    def test_a_measurement_run_is_not_held(self):
        agent = self.make(script(grade(), say("done")), scores=(50.0,), spec_check=False)
        res = self.run_agent(agent, TASK)
        self.assertEqual((res.status, self.held()), ("done", []))


class StepLimitTests(End):
    def test_a_ticked_plan_with_the_target_unmet_still_gets_a_raise_at_the_limit(self):
        # plan ticked 2 of 2 before the first score shows, then a grade run at 97%: the plan is full, the target is not
        agent = self.make(script(plan_set("write grade.py", "write the notes"), call("write_file", path="grade.py", content="print(1)\n"),
                                 call("plan", action="done", step=1), call("write_file", path="notes.md", content="notes\n"),
                                 call("plan", action="done", step=2), grade(), say("done"),
                                 grade(), say("98.6%, done")), scores=(97.0, 98.6), max_steps=6, unmetered=True, grow_mode="on")
        res = self.run_agent(agent, TASK)
        self.assertEqual(res.status, "done")
        self.assertTrue(self.raised(), "the limit went up although every plan step was ticked")
        self.assertGreater(agent.max_steps, 6)

    def test_an_unmetered_run_with_no_new_evidence_at_its_limit_gets_help_and_a_raise_not_the_end(self):
        def rule(messages, n):
            if n == 1:
                return plan_set("write grade.py", "write the notes")
            if n == 2:
                return call("write_file", path="grade.py", content="print(1)\n")
            return call("read_file", path="grade.py")
        agent = self.make(rule, max_steps=6, unmetered=True, grow_mode="on")
        res = self.run_agent(agent, "Write grade.py.")
        self.assertEqual(res.status, "stall", "the honest end, not budget")
        self.assertTrue(agent._tracker.honest_end)
        self.assertGreater(agent.max_steps, 6)
        self.assertTrue([d for k, d in self.events if k == "help_step"])
        self.assertTrue(any("help steps" in d["reason"] for d in self.raised()), self.raised())
        self.assertGreater(self.model.n, 6, "no step-limit end on a local model")

    def test_a_refused_raise_writes_an_audit_row(self):
        agent = self.make(script(call("write_file", path="a.txt", content="x\n"), say("Done.")), max_steps=3, grow_mode="on", unmetered=False)
        self.run_agent(agent, "Write a.txt.")
        self.assertTrue([r for r in self.audit_rows() if "limit_refused" in str(r)], self.audit_rows()[-3:])

    def test_a_paid_model_keeps_its_cap_and_says_not_finished(self):
        with mock.patch.object(growth, "CHAT_CEILING", 3):
            agent = self.make(script(grade(), grade(), say("All done.")), scores=(97.0,), max_steps=3, grow_mode="on", unmetered=False)
            res = self.run_agent(agent, TASK)
        self.assertNotEqual(res.status, "done")
        self.assertEqual(res.status, "stall", "no open plan step: budget would be auto-resumed with 'report the result' and end as done")
        self.assertTrue(res.final.startswith("Not finished:"), res.final[:200])
        self.assertEqual((agent.max_steps, self.model.n), (3, 3), "no raise")

    def test_a_paid_model_with_open_plan_steps_ends_as_stall(self):
        with mock.patch.object(growth, "CHAT_CEILING", 4):
            agent = self.make(script(plan_set("write grade.py", "reach 98%"), grade(), grade(), say("All done.")), scores=(97.0,),
                              max_steps=4, grow_mode="on", unmetered=False)
            res = self.run_agent(agent, TASK)
        self.assertEqual(res.status, "stall", "never budget: an auto-resume would spend more paid calls")
        self.assertTrue(res.final.startswith("Not finished:"), res.final[:200])

    def test_the_gate_knows_the_task_so_the_last_plan_step_is_not_ticked_at_97_percent(self):
        agent = self.make(script(plan_set("write grade.py", "reach the target"), grade(), call("plan", action="done", step=1),
                                 call("plan", action="done", step=2), grade(), call("plan", action="done", step=2), say("98.6%")),
                          scores=(97.0, 98.6))
        res = self.run_agent(agent, TASK)
        self.assertEqual(agent.gate.task, TASK)
        self.assertTrue(any(seen(c, "98%") for c in self.model.calls[3:5]), "the refusal of the tick names the target")
        self.assertEqual(res.status, "done")

    def test_a_run_that_gets_going_again_after_help_started_ends_done_not_stall(self):
        # one window with nothing new (the limit is near: help starts and the limit goes up), then new work, a passing check, a final
        def rule(messages, n):
            if n == 1:
                return plan_set("write the files", "write the notes")
            if n <= 5:
                return call("read_file", path="a.txt")
            if n == 6:
                return call("write_file", path="out1.txt", content="new work 1\n")
            if n == 7:
                return call("write_file", path="out2.txt", content="new work 22\n")
            if n == 8:
                return call("shell", command="python check.py")
            return say("Everything is written and the check passes.")
        agent = self.make(rule, max_steps=5, unmetered=True, grow_mode="on")
        res = self.run_agent(agent, "Write the files.")
        self.assertEqual(res.status, "done", res.final[:300])
        self.assertTrue(self.raised())

    def test_the_goldfish_review_runs_at_the_limit_on_an_unmetered_model_only(self):
        task = "Create x.txt:\n1. The file must contain the word hello.\n2. It must end with a newline.\n3. Nothing else may be in the folder."
        for unmetered, runs in ((True, 1), (False, 0)):
            with self.subTest(unmetered=unmetered), mock.patch("trigami.agent.goldfish.review", return_value=([], None)) as review:
                self.events.clear()
                agent = self.make(script(call("write_file", path="x.txt", content="hello\n"), call("read_file", path="x.txt"),
                                         say("Created x.txt with hello.")), max_steps=3, grow_mode="on", unmetered=unmetered)
                res = self.run_agent(agent, task)
                self.assertEqual(review.call_count, runs)
                self.assertEqual(res.status, "done")
                if unmetered:
                    self.assertTrue(any("review" in d["reason"] for d in self.raised()), self.raised())
                else:
                    self.assertEqual(self.raised(), [])


class ReviewFixTests(End):
    def test_a_size_target_with_no_run_seen_is_one_send_back_line_per_run(self):
        task = "Write a speed test with 100,000 rows."
        agent = self.make(script(call("write_file", path="s.py", content="x"), say("Done."), say("Done again.")))
        res = self.run_agent(agent, task)
        self.assertEqual(res.status, "done")
        lines = [m["content"] for call_ in self.model.calls for m in call_ if m.get("role") == "user" and "no run at that size" in str(m.get("content"))]
        self.assertTrue(lines)
        self.assertEqual(len({str(x) for x in lines}), 1)
        self.assertEqual(max(sum("no run at that size" in str(m.get("content")) for m in c) for c in self.model.calls), 1, "said once in the whole run")
        self.assertEqual(self.held(), [], "not counted as a target hold")

    def test_the_help_raise_bound_holds_on_the_free_branch_of_help_extension(self):
        from trigami import agent as agent_mod
        agent = self.make(script(say("x")), unmetered=True, grow_mode="on")
        agent._help_raises = agent_mod.MAX_HELP_RAISES
        agent._run_task = TASK
        before = agent.max_steps
        agent._no_ceiling = lambda: True
        self.assertIsNone(agent._help_extension(mock.Mock(honest_end=False), 5))
        self.assertEqual(agent.max_steps, before)

    def test_a_paid_run_with_the_plan_ticked_and_the_target_open_has_no_work_left(self):
        agent = self.make(script(say("x")), unmetered=False, grow_mode="on")
        agent._run_task = TASK
        tracker = mock.Mock()
        tracker.plan.total, tracker.plan.done_count = 2, 2
        with mock.patch.object(agent, "_target_open", return_value=True) as t:
            self.assertFalse(agent._maybe_extend(tracker, 5))
            t.assert_not_called()

    def test_a_size_target_never_borrows_the_last_pass_rate(self):
        agent = self.make(script(say("x")))
        with mock.patch.object(agent.gate, "last_score", return_value=97.0):
            self.assertIsNone(agent._score(("size_short", "m", None)))
            self.assertEqual(agent._score(("target_short", "m", None)), 97.0)

    def test_a_step_with_some_other_percent_does_not_name_the_target(self):
        gate = Gate(self.root)
        gate.set_task(TASK)
        gate.on_result("shell", {"command": "python grade.py"}, "ok", out(97.0))
        gate.plan_changed(["Write grade.py", "Reach 50% of the docs", "Reach 98% pass"], [False, False, False], "set")
        self.assertEqual(gate._target_why(2, "Reach 50% of the docs"), "")
        self.assertIn("Target not met", gate._target_why(3, "Reach 98% pass"))


if __name__ == "__main__":
    unittest.main()
