"""Build 88: the end of a run. Failing end-of-run tests are work (not an ending) on a run with no ceiling, the first line and the card say what
was reached and what was not, no wrap-up pressure while the limit will be raised, and a report step is not ticked while earlier steps are open.
Real Agent loop, Tracker, Ladder and Gate; the model, the shell result and the fallback model are stand-ins. No network, no real model."""

from __future__ import annotations

import types
import unittest
from unittest import mock

from trigami import gate as gate_mod
from trigami import runcard
from trigami.gate import Gate
from trigami.track import Tracker

from .gate_helpers import call, plan_set, say, standard_check
from .test_b85_stuck import FakeFallback, Model, Stuck, seen

GRADE_TASK = "Write tx.py and keep running grade.py until at least 98% pass. Then run a speed test with 100,000 rows."
PLAIN_TASK = "Write tx.py so that the tests pass."
NARROW = "python -m pytest tests/test_tx.py -q"
FAIL_4 = ("exit code 1\nFAILED tests/test_transactions.py::test_a - AssertionError: 1 != 2\n"
          "FAILED tests/test_transactions.py::test_b - KeyError: 'x'\nFAILED tests/test_transactions.py::test_c\n"
          "FAILED tests/test_transactions.py::test_d\n4 failed, 15 passed in 0.5s")
PASS_19 = "exit code 0\n19 passed in 0.5s"
PASS_15 = "exit code 0\n15 passed in 0.4s"
GRADE_OK = "exit code 0\nqueries run: 536   matched: 530   (98.80%)"
SPEED_OK = "exit code 0\ninserted 100,000 rows in 1.2 s"


def script(*turns):
    turns = list(turns)
    return lambda messages, n: turns[min(n - 1, len(turns) - 1)]


def code(text="x = 1\n"):
    return call("write_file", path="tx.py", content=text)


class EndCase(Stuck):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch("trigami.finishcheck.FinishCheck.skip_reason", return_value="off in these tests"))  # not what is tested here
        standard_check(self.home)

    def make(self, rule, results, **attrs):
        self.shell_result = lambda k: results[min(k - 1, len(results) - 1)]
        self.model = Model(rule)
        (self.root / "tests").mkdir(exist_ok=True)
        (self.root / "tests" / "test_tx.py").write_text("def test_a():\n    assert True\n" * 3)
        kw = {"max_steps": attrs.pop("max_steps", 120)}
        agent = self.build(self.model, fallback=FakeFallback(["Try a different approach."] * 8), gate=Gate(self.root), **kw)
        agent.unmetered, agent.grow_mode = True, "on"
        agent._verify_nudged = True  # the run command comes from the script, not from the nudge
        for k, v in attrs.items():
            setattr(agent, k, v)
        return agent

    def sent(self):
        return list(dict.fromkeys(str(m.get("content")) for call_ in self.model.calls for m in call_ if m.get("role") == "user"))


class EndTestsHoldTests(EndCase):
    def test_failing_end_tests_are_sent_back_fixed_and_the_run_ends_done(self):
        # model's own narrow run passes, it writes code, answers; the harness's whole-folder rerun fails; the model fixes the code
        agent = self.make(script(code(), call("shell", command=NARROW), code("x = 1\n\n"), say("Done."), code("x = 2\n"),
                                 call("shell", command=NARROW), say("Fixed it.")), [PASS_19, FAIL_4, PASS_19])
        res = self.run_agent(agent, PLAIN_TASK)
        self.assertEqual(res.status, "done", res.final[:300])
        back = [t for t in self.sent() if "The project's tests fail" in t]
        self.assertEqual(len(back), 1)
        self.assertIn("python -m pytest tests -q", back[0], "the whole test folder was rerun, not the one file")
        self.assertIn("4 failed, 15 passed", back[0])
        self.assertIn("test_transactions.py::test_a", back[0])
        self.assertIn("do not delete, skip or weaken", back[0])
        self.assertNotIn("Next: the command failed", back[0], "the rerun is the harness's own, the model's command did not fail")
        self.assertLessEqual(len(back[0]), 1900)
        self.assertEqual(res.final, "Fixed it.")

    def test_unfixable_end_tests_end_with_targets_met_then_not_finished_first_line_and_card(self):
        def rule(messages, n):
            return {1: code(), 2: call("shell", command="python grade.py"), 3: call("shell", command="python speed.py --rows 100000"),
                    4: call("shell", command=NARROW), 5: code("x = 3\n")}.get(n, say("Done."))
        agent = self.make(rule, [GRADE_OK, SPEED_OK, PASS_19, FAIL_4])
        res = self.run_agent(agent, GRADE_TASK)
        self.assertEqual(res.status, "stall", res.final[:300])
        first = res.final.splitlines()[0]
        self.assertEqual(first, "Targets met: grade 98.8%, speed test 100,000 rows. Not finished: 4 of 19 project tests fail (transactions).")
        self.assertTrue(agent._tracker.honest_end)
        self.assertTrue([d for k, d in self.events if k == "help_step"], "the help steps ran before the honest end")
        facts = res.facts
        self.assertEqual(facts.get("tests"), "failed")
        card = runcard.build_card(res.status, res.steps, 1.0, None, facts)
        self.assertTrue(any("Not finished: 4 of 19 project tests fail" in s for s in card["not_verified"]), card)
        self.assertTrue(any(s.startswith("Targets met: grade 98.8%, speed test 100,000 rows") for s in card["verified"]), card)
        self.assertEqual(res.final.count("Not finished: 4 of 19"), 1, "the first line is not repeated in the body")

    def test_deleting_the_failing_tests_is_not_accepted_as_a_fix(self):
        def rule(messages, n):
            return {1: code(), 2: call("shell", command=NARROW), 3: code("x = 3\n"), 4: say("Done."),
                    5: call("write_file", path="tests/test_tx.py", content="def test_a():\n    assert True\n"),
                    6: call("shell", command=NARROW)}.get(n, say("Fixed."))
        agent = self.make(rule, [PASS_19, FAIL_4, PASS_15])
        res = self.run_agent(agent, PLAIN_TASK)
        self.assertNotEqual(res.status, "done", res.final[:300])
        self.assertTrue([t for t in self.sent() if "not accepted as a fix" in t])
        self.assertTrue([r for r in self.gate_rows() if "not accepted as fixed" in str(r)])
        self.assertTrue(res.final.splitlines()[0].startswith("Not finished:"), res.final[:200])
        self.assertIn("removed or changed", res.final.splitlines()[0])
        card = runcard.build_card(res.status, res.steps, 1.0, None, res.facts)
        self.assertTrue(any("removed or changed" in s for s in card["not_verified"]), card)

    def test_a_final_at_the_step_limit_with_failing_tests_raises_the_limit_instead_of_ending(self):
        agent = self.make(script(code(), call("shell", command=NARROW), code("x = 3\n"), say("Done."), code("x = 4\n"),
                                 call("shell", command=NARROW), say("Fixed.")), [PASS_19, FAIL_4, PASS_19], max_steps=4)
        res = self.run_agent(agent, PLAIN_TASK)
        self.assertEqual(res.status, "done", res.final[:300])
        self.assertTrue([d for k, d in self.events if k == "limit_raised"], "the limit went up so the failing tests could be fixed")

    def test_the_rerun_is_not_called_the_models_failed_command(self):
        agent = self.make(script(code(), call("shell", command=NARROW), code("x = 3\n"), say("Done."), code("x = 4\n"),
                                 call("shell", command=NARROW), say("Fixed.")), [PASS_19, FAIL_4, PASS_19])
        self.run_agent(agent, PLAIN_TASK)
        self.assertFalse([r for r in self.gate_rows() if r.get("reason") == "failed_shell"])

    def test_a_pass_with_only_test_files_changed_is_not_accepted_either(self):
        def rule(messages, n):
            return {1: code(), 2: call("shell", command=NARROW), 3: code("x = 3\n"), 4: say("Done."),
                    5: call("write_file", path="tests/test_tx.py", content="def test_a():\n    assert True\n" * 9),
                    6: call("shell", command=NARROW)}.get(n, say("Fixed."))
        agent = self.make(rule, [PASS_19, FAIL_4, PASS_19])
        res = self.run_agent(agent, PLAIN_TASK)
        self.assertNotEqual(res.status, "done", res.final[:300])
        self.assertTrue([t for t in self.sent() if "no code file changed" in t])

    def test_a_cloud_model_keeps_the_tests_failed_end(self):
        agent = self.make(script(code(), call("shell", command=NARROW), code("x = 3\n"), say("Done.")), [PASS_19, FAIL_4])
        agent.unmetered, agent.grow_mode = False, "off"
        res = self.run_agent(agent, PLAIN_TASK)
        self.assertEqual(res.status, "tests_failed")
        self.assertFalse([t for t in self.sent() if "The project's tests fail" in t], "no send-back on a run with a ceiling")
        self.assertEqual(res.final.splitlines()[0], "Not finished: 4 of 19 project tests fail (transactions).")
        self.assertIn("Not done: the project's tests do not pass", res.final)


class WrapUpNoteTests(EndCase):
    @staticmethod
    def reading(messages, n):
        if n == 1:
            return plan_set("read btree.py")
        if n <= 11:
            return call("read_file", path="btree.py")
        return call("plan", action="done", step=1) if n == 12 else say("done")

    def test_no_wrap_up_wording_reaches_a_model_whose_limit_will_be_raised(self):
        agent = self.make(self.reading, [PASS_19], max_steps=10)
        self.run_agent(agent, "Read btree.py.")
        notes = "\n".join(self.sent())
        self.assertNotIn("Start wrapping up now", notes)
        self.assertIn("More room will be given", notes)

    def test_a_cloud_run_still_gets_the_wrap_up_wording(self):
        agent = self.make(self.reading, [PASS_19], max_steps=10)
        agent.unmetered, agent.grow_mode = False, "off"
        self.run_agent(agent, "Read btree.py.")
        self.assertIn("Start wrapping up now", "\n".join(self.sent()))

    def test_tracker_note_says_it_once_and_never_at_a_raise(self):
        t = Tracker("goal", 40)
        t.limit_will_rise = True
        t.plan.steps, t.plan.done = ["a step"], [False]
        first = t.anchor(32)
        self.assertNotIn("Start wrapping up now", first)
        self.assertIn("More room will be given", first)
        self.assertIn("mark every plan step you completed as done", first)
        t.max_steps = 80
        self.assertNotIn("More room", t.anchor(64))
        self.assertNotIn("Start wrapping up now", t.anchor(64))

    def test_the_room_line_goes_out_once_per_run_not_in_every_refresh_note(self):
        t = Tracker("goal", 40)
        t.limit_will_rise = True
        t.plan.steps, t.plan.done = ["a step"], [False]
        notes = [t.anchor(s) for s in range(32, 41)]
        self.assertEqual(sum("More room will be given" in n for n in notes), 1)
        t.max_steps = 80
        later = [t.anchor(s) for s in range(64, 80, 8)]
        self.assertTrue(all("More room" not in n and "Start wrapping up now" not in n for n in later), later)

    def test_failing_end_tests_that_are_held_count_as_open_work(self):
        agent = self.make(script(call("shell", command=NARROW), say("Done.")), [PASS_19])
        tr = types.SimpleNamespace(honest_end=False)
        agent._no_ceiling = lambda: True
        agent._plan_open = False
        agent._target_open = lambda: False
        self.assertFalse(agent._limit_will_rise(tr))
        agent._etests_prev = ("fail", (), "4 failed")
        self.assertTrue(agent._limit_will_rise(tr), "the old wrap-up wording must not come back while the end tests are held")

    def test_the_limit_minus_one_line_still_goes_out_when_it_is_the_end(self):
        t = Tracker("goal", 40)
        t.limit_will_rise = True
        self.assertIn("Wrap up now", t.anchor(40))

    def test_time_note_keeps_the_wrap_up_wording_because_a_time_limit_cannot_be_raised(self):
        t = Tracker("goal", 400)
        t.limit_will_rise = True
        t.time_limit = (t.clock() - 90, 100)
        note = t.anchor(5)
        self.assertIn("Start wrapping up now", note)
        self.assertIn("minutes are left", note)
        self.assertNotIn("More room", note)


class ReportStepTests(EndCase):
    STEPS = ("write a.py", "write b.py", "Report the result")

    def test_the_report_step_is_refused_while_earlier_steps_are_open(self):
        g = Gate(self.root)
        g.plan_changed(list(self.STEPS), [False, False, False], "set")
        why = g.check_done(3, self.STEPS[2])
        self.assertIn("steps 1, 2 before it are still open", why)
        self.assertIn("Which of them are really done", why)
        self.assertLess(len(why), 500)

    def test_the_last_step_that_is_not_a_report_is_refused_too_and_a_batch_works(self):
        g = Gate(self.root)
        steps = ["Count the logs", "Count the zips", "List the folder"]
        g.plan_changed(steps, [False, False, False], "set")
        g.on_result("shell", {"command": "dir"}, "ok", "exit code 0\nfiles")
        self.assertIn("still open", g.check_done(3, steps[2]))
        self.assertIsNone(g.check_done(3, steps[2], also_done={1, 2}))

    def test_a_batch_tick_of_every_step_still_works(self):
        def rule(messages, n):
            return {1: plan_set(*self.STEPS), 2: call("write_file", path="a.py", content="a = 1\n"),
                    3: call("write_file", path="b.py", content="b = 1\n"), 4: call("plan", action="done", steps="1-3")}.get(n, say("done"))
        agent = self.make(rule, [PASS_19])
        res = self.run_agent(agent, "Write a.py and b.py and report.")
        self.assertEqual(res.status, "done")
        self.assertTrue(any(seen(c, "Steps 1, 2, 3 marked done") for c in self.model.calls))

    def test_ticking_only_the_report_step_through_the_plan_tool_is_refused(self):
        def rule(messages, n):
            return {1: plan_set(*self.STEPS), 2: call("plan", action="done", step=3)}.get(n, say("done"))
        agent = self.make(rule, [PASS_19])
        self.run_agent(agent, "Write a.py and b.py and report.")
        self.assertTrue(any(seen(c, "still open") for c in self.model.calls))

    def test_the_open_steps_question_with_no_help_available_is_bounded(self):
        agent = self.make(script(plan_set("write a.py", "write b.py"), code(), say("Done.")), [PASS_19], max_steps=40)
        agent.ladder = None
        self.run_agent(agent, "Write a.py and b.py.")
        self.assertLess(self.model.n, 25, "the question stops once there is no help left to give")

    def test_a_no_ceiling_run_keeps_asking_past_two_holds_and_gets_help_when_it_repeats(self):
        agent = self.make(script(plan_set("write a.py", "write b.py"), code(), say("Done.")), [PASS_19])
        self.run_agent(agent, "Write a.py and b.py.")
        asks = [t for t in self.sent() if "Which of them are really done" in t]
        self.assertGreater(len(asks), gate_mod.MAX_CORRECTIVES, "the hold went past the two-hold cap")
        self.assertTrue([d for k, d in self.events if k == "help_step"], "the same hold three times starts the help steps")


class ReviewFixes(EndCase):
    def test_help_started_by_the_hold_ends_when_the_tests_pass_and_the_run_ends_done(self):
        # fail, fail the same way (the help steps start), then fixed: the passing run takes no more help steps and ends done
        agent = self.make(script(code(), call("shell", command=NARROW), code("x = 1\n\n"), say("Done."), say("Done again."), code("x = 5\n"),
                                 call("shell", command=NARROW), say("Fixed it.")), [PASS_19, FAIL_4, FAIL_4, PASS_19, PASS_19])
        res = self.run_agent(agent, PLAIN_TASK)
        self.assertEqual(res.status, "done", res.final[:300])
        self.assertTrue([d for k, d in self.events if k == "help_step"], "the help steps did start while the tests failed the same way")
        self.assertFalse(agent._tracker.help_to_the_end, "the help the hold started ended with the passing tests")
        self.assertFalse(agent._tracker.honest_end)

    def test_a_cloud_run_reruns_the_command_as_the_model_ran_it(self):
        agent = self.make(script(code(), call("shell", command=NARROW), code("x = 3\n"), say("Done.")), [PASS_19, FAIL_4])
        agent.unmetered, agent.grow_mode = False, "off"
        res = self.run_agent(agent, PLAIN_TASK)
        self.assertIn("`" + NARROW + "` reported", res.final)
        self.assertFalse(self.gate_widened(agent))

    @staticmethod
    def gate_widened(agent):
        return bool(agent.gate.widen_suite)

    def test_the_whole_suite_command_leaves_a_command_that_changes_folder_first(self):
        (self.root / "tests").mkdir(exist_ok=True)
        g = Gate(self.root)
        self.assertEqual(g._whole_suite_command("python -m pytest tests/test_x.py -q"), "python -m pytest tests -q")
        sub = "cd sub && python -m pytest tests/test_x.py -q"
        self.assertEqual(g._whole_suite_command(sub), sub)

    def test_a_fix_in_a_data_file_is_accepted_and_a_suspect_pass_is_not_rerun_twice(self):
        agent = self.make(script(code(), call("shell", command=NARROW), code("x = 3\n"), say("Done."),
                                 call("write_file", path="config.json", content='{"fixed": true}'), call("shell", command=NARROW), say("Fixed.")),
                          [PASS_19, FAIL_4, PASS_19])
        res = self.run_agent(agent, PLAIN_TASK)
        self.assertEqual(res.status, "done", res.final[:300])
        self.assertFalse(agent.gate.end_suspect)
        g = Gate(self.root)
        g.widen_suite = True
        g.on_result("shell", {"command": NARROW}, "ok", PASS_19)
        g.last_end_fail = {"total": 19, "snap": g._snapshot_now(), "names": []}
        runs = []

        def run_shell(cmd):
            runs.append(cmd)
            return types.SimpleNamespace(status="ok", text=PASS_19)
        g.end_check(run_shell)
        self.assertTrue(g.end_suspect, "nothing but the test run changed: not accepted")
        g.end_check(run_shell)
        self.assertEqual(len(runs), 1, "the same pass at the same call count is judged once")
        self.assertTrue(g.end_suspect)

    def test_a_mid_plan_summary_step_is_not_held_by_the_steps_before_it(self):
        g = Gate(self.root)
        steps = ["Count the logs", "Implement summary table", "List the folder"]
        g.plan_changed(steps, [False, False, False], "set")
        self.assertEqual(g._earlier_open_why(2, steps[1]), "")
        self.assertIn("still open", g._earlier_open_why(3, steps[2]), "the last step still waits for the work before it")
        g.plan_changed(["Count the logs", "Implement it", "Report the result"], [False, False, False], "set")
        self.assertIn("still open", g._earlier_open_why(3, "Report the result"))


class UnitTests(unittest.TestCase):
    def test_counts_and_tail(self):
        self.assertEqual(gate_mod.test_counts("4 failed, 15 passed"), (4, 19))
        self.assertEqual(gate_mod.test_counts("Ran 19 tests: FAILED (failures=3, errors=1)"), (4, 19))
        self.assertEqual(gate_mod.test_counts("nothing"), (None, None))
        tail = gate_mod.failure_tail("x\n" * 400 + FAIL_4, 1200)
        self.assertLessEqual(len(tail), 1200)
        self.assertIn("FAILED tests/test_transactions.py::test_a", tail)
        self.assertIn("4 failed, 15 passed", tail)


if __name__ == "__main__":
    unittest.main()
