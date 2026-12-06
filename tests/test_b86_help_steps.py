"""Build 86 (items 239, 240): help does not run out, and it is judged at once.

Real Agent loop, real Tracker, real Ladder, real FallbackProvider and FallbackEscalator; only the local model (a scripted `Model`), the shell
result (a stub), the web search (a fake) and the fallback model (a `FakeFallback`) are stand-ins. Nothing here touches the network, an engine or
the real config home. The fake clock (patched into trigami.track) only moves when a test moves it.
"""

from __future__ import annotations

import dataclasses
import unittest
from types import SimpleNamespace

from trigami import track
from trigami.helpsteps import HelpSteps
from trigami.providers import AssistantTurn

from .gate_helpers import call, plan_set, say
from .test_b85_stuck import CHECK, FAIL, PASS, FakeFallback, Model, Stuck, check, edit, loop_rule, seen

QUIET = ("error: command stopped after 8 minutes: it printed nothing new for that long, so the program and everything it started were ended. "
         "Print progress as it works, or split the work into smaller commands.")


def words_error(word: str) -> str:
    return f"exit code 1\nTraceback (most recent call last):\n  File \"btree.py\", line 9\nAssertionError: {word} broke the split"


def help_lines(events):
    return [d["line"] for k, d in events if k == "help_step"]


def say_tool(agent, fn):
    """Swap the fake web search's function (the agent's toolbox keeps the spec)."""
    tb = agent.executor.toolbox
    tb.specs["web_search"] = dataclasses.replace(tb.specs["web_search"], func=fn)


class ClockTests(Stuck):
    def test_time_inside_one_long_command_is_not_time_with_nothing_moving(self):
        clock = self.clock

        def long_command(k):
            clock.t += 700.0  # one command that ran 11 minutes (the no-movement limit is 8) and was ended for silence, as in run C
            return QUIET
        self.shell_result = long_command

        def rule(messages, n):
            if n == 1:
                return plan_set("run the speed test", "write the notes")
            if n == 2:
                return call("shell", command="python -u speed_test.py")
            if n == 3:
                return call("read_file", path="btree.py")
            return say("Progress report.")
        model = Model(rule)
        agent = self.build(model, fallback=FakeFallback())
        self.run_agent(agent)
        self.assertEqual([d for k, d in self.events if k in ("loop", "ladder")], [])
        self.assertEqual(self.searches, [])
        self.assertFalse(any(seen(c, "nothing has moved") for c in model.calls))

    def test_the_clock_starts_again_when_the_command_returns_but_idle_time_before_it_still_counts(self):
        clock = Clock2()
        lad = None
        tr = track.Tracker("goal", 50, track.TrackConfig(no_progress_seconds=480.0), None, lad)
        tr.clock = clock
        tr.before_model_call(track.ModelCallCtx(1, 50, [], None))
        clock.t += 400.0  # the model thought for 400 seconds first
        tr.tool_started()
        clock.t += 300.0  # then a command ran 300 seconds
        tr.after_tool_call(track.ToolCallCtx(1, "list_files", {"path": "."}, "ok", "a.py", 300.0))
        self.assertEqual(tr._no_progress_reason(clock.t, 2), "", "400 s idle + 300 s inside the command: only 400 s count")
        clock.t += 100.0
        self.assertTrue(tr._no_progress_reason(clock.t, 3).startswith("nothing has moved"))


class Clock2:
    t = 1000.0

    def __call__(self):
        return self.t


class RoundsTests(Stuck):
    def rule_three_problems(self, per_problem=9):
        """edit/check pairs; problem i fails `per_problem - 1` times with its own word, then passes once."""
        def rule(messages, n):
            if n == 1:
                return plan_set("fix the B+ tree internal node split", "write the notes")
            if n == 2:
                return call("read_file", path="btree.py")
            if n >= 2 + 2 * per_problem * 3 + 2:
                return say("Done: all three problems are fixed.")
            k = (n - 3) // 2
            return edit(k) if n % 2 == 1 else check()
        return rule

    def test_a_second_and_third_different_problem_each_get_the_full_help_sequence(self):
        word = ["alpha", "beta", "gamma"]
        self.shell_result = lambda k: PASS if (k - 1) % 9 == 8 else words_error(word[((k - 1) // 9) % 3])
        fb = FakeFallback(["Hint one.", "Hint two.", "Hint three.", "Hint four.", "Hint five."])
        model = Model(self.rule_three_problems())
        agent = self.build(model, fallback=fb, max_steps=200)
        res = self.run_agent(agent)
        self.assertEqual(res.status, "done", res.final)
        self.assertNotIn("every recovery step", res.final)
        # old code: the fallback was good for 2 short questions a run and the third problem found nothing left
        self.assertEqual(len(self.searches), 3, "each problem searched the web once")
        self.assertEqual(len(fb.calls), 3, "each problem asked the fallback model once")
        self.assertEqual(sum(1 for m in self.stuck_lines()), 3)

    def test_a_run_cannot_end_as_every_recovery_step_tried_while_a_step_is_untried_on_the_current_problem(self):
        # problem alpha uses a whole round and starts the second; then the failure changes to beta: beta gets two full rounds of its own
        def result(k):
            return words_error("alpha") if k <= 11 else words_error("beta")
        self.shell_result = result
        fb = FakeFallback(["h1", "h2", "h3", "h4", "h5", "h6"])
        model = Model(loop_rule(extra_final_at=200))
        agent = self.build(model, fallback=fb, max_steps=200)
        res = self.run_agent(agent)
        self.assertEqual(res.status, "stall")
        self.assertIn("every recovery step was tried", res.final)
        self.assertIn("beta", res.final + str(agent._tracker._problem_words()) + agent.helpsteps.end_note())
        # alpha: round 1 + the start of round 2 (research, escalate, ... ); beta: two complete rounds of its own
        self.assertEqual(len(fb.calls), 4)
        self.assertEqual(len(self.searches), 2)  # build 91: a repeated query is never searched twice (alpha once, beta once)
        self.assertEqual(agent._tracker._rounds, 2)

    def test_the_honest_end_comes_only_after_two_full_rounds_on_the_same_output(self):
        fb = FakeFallback(["h1", "h2", "h3"])
        model = Model(loop_rule(extra_final_at=200))
        agent = self.build(model, fallback=fb, max_steps=200)
        res = self.run_agent(agent)
        lines = help_lines(self.events)
        again = [i for i, ln in enumerate(lines) if "starting the help steps again (round 2 of 2)" in ln]
        self.assertEqual(len(again), 1)
        stops = [d for k, d in self.events if k == "loop" and d.get("action") == "stop"]
        self.assertEqual(len(stops), 1)
        self.assertEqual(res.status, "stall")
        # both rounds took their web search and their question to the fallback model before the end
        self.assertEqual(len(self.searches), 1)  # build 91: round 2 asks the same query: not searched again
        self.assertEqual(len(fb.calls), 2)
        self.assertTrue(agent._tracker.honest_end)

    def test_a_fix_during_the_second_round_ends_it_without_a_stop(self):
        self.shell_result = lambda k: PASS if k >= 11 else FAIL
        fb = FakeFallback(["h1", "h2"])
        model = Model(loop_rule(extra_final_at=60))
        agent = self.build(model, fallback=fb, max_steps=200)
        self.run_agent(agent)
        self.assertEqual([d for k, d in self.events if k == "loop" and d.get("action") == "stop"], [])
        self.assertFalse(agent._tracker.honest_end)

    def test_the_run_reaches_its_honest_end_before_the_step_limit_ends_it(self):
        model = Model(loop_rule(extra_final_at=300))
        agent = self.build(model, fallback=FakeFallback(["h1", "h2"]), max_steps=22)
        res = self.run_agent(agent)
        self.assertEqual(res.status, "stall", "not the step limit (budget)")
        self.assertIn("every recovery step was tried", res.final)
        self.assertTrue([d for k, d in self.events if k == "limit_raised"])

    def test_a_big_suite_fixed_one_test_at_a_time_is_moving_not_stuck(self):
        def result(k):
            left = max(1, 14 - k)
            names = "".join(f"\nFAILED tests/test_x.py::test_case_{i}" for i in range(left))
            return f"exit code 1{names}\n{left} failed, {40 - left} passed in 2.1s"
        self.shell_result = result
        fb = FakeFallback()
        model = Model(loop_rule(extra_final_at=34))
        agent = self.build(model, fallback=fb, max_steps=60)
        self.run_agent(agent)
        self.assertEqual(self.stuck_lines(), [])
        self.assertEqual(self.searches, [])
        self.assertEqual(fb.calls, [])

    def test_the_same_count_with_other_numbers_is_the_same_problem_but_a_lower_count_is_not(self):
        a = track.fingerprint("pytest", "exit code 1\nAssertionError: node 1034 missing", "3 failed, 37 passed in 1.2s")
        b = track.fingerprint("pytest", "exit code 1\nAssertionError: node 2999 missing", "3 failed, 37 passed in 9.9s")
        c = track.fingerprint("pytest", "exit code 1\nAssertionError: node 2999 missing", "2 failed, 38 passed in 9.9s")
        self.assertEqual(a, b)
        self.assertNotEqual(b, c)


class SearchJudgedAtOnce(Stuck):
    def test_a_search_with_no_results_asks_the_fallback_in_the_same_step(self):
        fb = FakeFallback(["Split the node."])
        model = Model(loop_rule(extra_final_at=40))
        agent = self.build(model, fallback=fb)
        say_tool(agent, lambda args: "no results for that query")
        self.run_agent(agent)
        at = dict(self.marks)
        stuck_call = at[self.stuck_lines()[0]]
        first_advice = next(i for i, c in enumerate(model.calls, 1) if seen(c, "Advice from Claude"))
        self.assertEqual(first_advice, stuck_call + 1, "advice arrives with the very next call, not one failing check later")
        lines = help_lines(self.events)
        self.assertTrue(lines[0].startswith("Searched the web for 'python AssertionError node missing"), lines[0])  # build 88: what was searched
        self.assertTrue(lines[0].endswith("': nothing useful."), lines[0])
        self.assertTrue(lines[1].startswith("Asked Claude: "), lines[:3])

    def test_a_search_with_results_is_judged_by_the_very_next_failing_check(self):
        fb = FakeFallback(["Split the node."])
        model = Model(loop_rule(extra_final_at=40))
        agent = self.build(model, fallback=fb)
        self.run_agent(agent)
        lines = help_lines(self.events)
        self.assertTrue(lines[0].startswith("Searched the web for 'python AssertionError node missing"), lines[0])
        self.assertIn("': found B-tree split fix. Judging it on the next check.", lines[0])  # build 88: what was searched and what was found
        self.assertTrue(lines[1].startswith("Asked Claude: Split the node"), lines[1])
        self.assertEqual(self.marks[0][1], 14)
        first_advice = next(i for i, c in enumerate(model.calls, 1) if seen(c, "Advice from Claude"))
        self.assertEqual(first_advice, 17)

    def test_with_no_fallback_it_goes_straight_to_the_smaller_approach_and_says_so(self):
        model = Model(loop_rule(extra_final_at=40))
        agent = self.build(model)
        say_tool(agent, lambda args: "no results for that query")
        self.run_agent(agent)
        lines = help_lines(self.events)
        self.assertTrue(lines[0].startswith("Searched the web for '") and lines[0].endswith("': nothing useful."), lines[0])
        self.assertIn("No fallback model is set up, so trying a smaller approach next.", lines[1])
        self.assertTrue(any("smaller approach" in ln for ln in lines[1:3]))
        first = next(i for i, c in enumerate(model.calls, 1) if seen(c, "different approach"))
        self.assertEqual(first, self.marks[0][1] + 1, "the smaller approach arrives in the same climb")

    def test_each_help_step_emits_one_help_step_event_with_the_documented_fields(self):
        model = Model(loop_rule(extra_final_at=40))
        agent = self.build(model, fallback=FakeFallback())
        self.run_agent(agent)
        evs = [d for k, d in self.events if k == "help_step"]
        self.assertTrue(evs)
        for d in evs:
            self.assertTrue(d["line"])
            self.assertIn(d["rung"], ("wisdom", "research", "escalate", "handoff", "split", "switch_mode", "reanchor", "ask_user", "round"))
            self.assertIsInstance(d["round"], int)
            self.assertIsInstance(d["step"], int)


class EndedCommandTests(Stuck):
    def test_a_command_ended_by_trigami_is_diagnosed_and_never_searched(self):
        clock = self.clock
        self.shell_result = lambda k: QUIET

        def rule(messages, n):
            if n == 1:
                return plan_set("run the speed test", "write the notes")
            if n == 2:
                return call("shell", command="python -u speed_test.py")
            clock.t += 100.0  # a slow model: 100 seconds a reply; the 8-minute no-movement limit passes after the command
            return call("read_file", path=f"notes_{n}.txt")
        fb = FakeFallback(["Measure a smaller case."])
        model = Model(rule)
        agent = self.build(model, fallback=fb, max_steps=40)
        agent.executor.toolbox.specs["read_file"] = dataclasses.replace(agent.executor.toolbox.specs["read_file"], func=lambda a: "some text " + str(a))
        self.run_agent(agent)
        self.assertEqual(self.searches, [], "Trigami's own message is never a search query")
        self.assertTrue(any(seen(c, "Diagnosis, not a search") for c in model.calls))
        lines = help_lines(self.events)
        self.assertTrue(any(ln.startswith("Did not search the web (Trigami ended that command itself") for ln in lines), lines)
        diag = next(c for c in model.calls if seen(c, "Diagnosis, not a search"))
        self.assertTrue(seen(diag, "Measure a much smaller case first"))
        # and the fallback is asked at the next help step, with a plain description of what happened, not Trigami's raw message
        self.assertTrue(fb.calls)
        self.assertNotIn("printed nothing new for that long, so the program", str(fb.calls[0]))

    def test_the_query_is_never_trigamis_own_note(self):
        agent = self.build(Model(lambda m, n: say("x")))
        agent._err_text = QUIET
        agent.helpsteps.start("r1")
        self.assertEqual(agent.helpsteps._query(), "")
        self.assertEqual(HelpSteps.describe_error(QUIET), "")
        self.assertEqual(HelpSteps.describe_error("AssertionError: [3, 6, 9, 12, 15, 18, 21] != [1, 2]"), "AssertionError")
        # build 88: the data stripped from the one error line leaves a bare type; the search query no longer stops there: it reads the real
        # message from the output kept as lines (and never starts from the plan step)
        from trigami.helpsteps import help_query
        self.assertEqual(help_query({"cmd": "pytest", "err": "AssertionError", "raw": "E   AssertionError: node missing after split"}),
                         "python AssertionError node missing after split")
        self.assertEqual(HelpSteps.describe_error("KeyError: 'abc'"), "KeyError: 'abc'")


class TestOnlyEditTests(Stuck):
    def ctx(self, step, name, args, text):
        return track.ToolCallCtx(step, name, args, "ok", text)

    def failing(self, tr, n=3):
        for i in range(n):
            tr.after_tool_call(self.ctx(2 * i, "edit_file", {"path": "btree.py", "old_text": str(i)}, "edited btree.py"))
            tr.after_tool_call(self.ctx(2 * i + 1, "shell", {"command": CHECK}, FAIL))

    def test_a_check_that_passes_after_only_its_test_was_edited_is_not_progress(self):
        tr = track.Tracker("goal", 50, ladder=None)
        self.failing(tr)
        before = tr._last_progress_step
        tr.after_tool_call(self.ctx(20, "edit_file", {"path": "tests/test_btree.py", "old_text": "1", "new_text": "2"}, "edited tests/test_btree.py"))
        tr.after_tool_call(self.ctx(21, "shell", {"command": CHECK}, "exit code 0\nall good"))
        self.assertTrue(tr.test_only_pass)
        self.assertIsNotNone(tr._open_streak(), "the streak is still open: it is not unstuck")
        self.assertEqual(tr._last_progress_step, before)

    def test_editing_the_checks_own_script_is_editing_the_test(self):
        tr = track.Tracker("goal", 50, ladder=None)
        self.failing(tr)
        tr.after_tool_call(self.ctx(20, "edit_file", {"path": ".scratch/t_btree.py", "old_text": "1", "new_text": "2"}, "edited"))
        tr.after_tool_call(self.ctx(21, "shell", {"command": CHECK}, "exit code 0\nall good"))
        self.assertTrue(tr.test_only_pass)

    def test_a_reason_in_the_models_reply_makes_the_pass_count(self):
        tr = track.Tracker("goal", 50, ladder=None)
        self.failing(tr)
        tr.note_reply("The test is wrong: it expects the old value, so I fix the assertion.")
        tr.after_tool_call(self.ctx(20, "edit_file", {"path": "tests/test_btree.py", "old_text": "1", "new_text": "2"}, "edited"))
        tr.after_tool_call(self.ctx(21, "shell", {"command": CHECK}, "exit code 0\nall good"))
        self.assertFalse(tr.test_only_pass)
        self.assertIsNone(tr._open_streak())
        self.assertEqual(tr._last_progress_step, 21)

    def test_a_code_change_and_a_test_change_together_count(self):
        tr = track.Tracker("goal", 50, ladder=None)
        self.failing(tr)
        tr.after_tool_call(self.ctx(20, "edit_file", {"path": "btree.py", "old_text": "1", "new_text": "2"}, "edited"))
        tr.after_tool_call(self.ctx(21, "edit_file", {"path": "tests/test_btree.py", "old_text": "1", "new_text": "2"}, "edited"))
        tr.after_tool_call(self.ctx(22, "shell", {"command": CHECK}, "exit code 0\nall good"))
        self.assertFalse(tr.test_only_pass)
        self.assertIsNone(tr._open_streak())

    def test_a_test_only_pass_earns_no_raise(self):
        agent = self.build(Model(lambda m, n: say("x")))

        class Judge:
            def verdict(self, *a):
                raise AssertionError("the evidence rule must not be asked")
        tracker = SimpleNamespace(plan=SimpleNamespace(total=2, done_count=0), is_stuck=lambda: False, test_only_pass=True, max_steps=10)
        agent._judge = Judge()
        agent.max_steps = 10
        self.assertFalse(agent._maybe_extend(tracker, 9))
        self.assertTrue([d for k, d in self.events if k == "warning" and "only passes because its test was changed" in d.get("message", "")])


class FallbackSeesTheProblem(Stuck):
    def test_the_fallback_question_has_the_command_the_output_and_the_code(self):
        fb = FakeFallback(["Split the node."])
        model = Model(loop_rule(extra_final_at=40))
        agent = self.build(model, fallback=fb)
        self.run_agent(agent)
        sent = str(fb.calls[0])
        self.assertIn("t_btree.py", sent, "the failing command")
        self.assertIn("Traceback (most recent call last)", sent, "the tail of its output, not just one line")
        self.assertIn("AssertionError: node 1034 missing", sent)
        self.assertIn("btree.py lines", sent, "the code the run edited (a numbered region in the structured brief), though it never read it with read_file")
        self.assertIn("VALUE = ", sent)

    def test_the_last_output_a_stalled_question_carries_is_long_enough_to_be_useful(self):
        from trigami import fallback
        self.assertGreaterEqual(fallback.LAST_OUTPUT_CHARS, 1000)
        self.assertGreater(fallback.STALL_QUESTION_CHARS, fallback.LAST_OUTPUT_CHARS)


class ContinueAfterTheHonestStop(Stuck):
    def test_the_final_text_says_how_to_go_on_and_continue_picks_it_up(self):
        fb = FakeFallback(["h1", "h2", "h3", "h4"])
        m1 = Model(loop_rule(extra_final_at=300))
        a1 = self.build(m1, fallback=fb, max_steps=200)
        res = self.run_agent(a1)
        self.assertEqual(res.status, "stall")
        self.assertIn("type continue", res.final)
        self.assertIn("What should I do about t_btree.py", res.final)
        state = a1.stuck_state()
        self.assertTrue(state["ended"])
        self.assertEqual((state["used"], state["fired"], state["rounds"]), ([], [], 0), "nothing of the spent rounds is carried")
        searches_before, asks_before = len(self.searches), len(fb.calls)
        # the person types continue: the same task, the same chat. The model gets the first try; the help starts again at the next failing check
        m2 = Model(loop_rule(extra_final_at=30))
        a2 = self.build(m2, fallback=fb, max_steps=200)
        a2.stuck_carry = state
        a2.initial_plan = [{"text": "fix the B+ tree internal node split", "done": False}, {"text": "write the notes", "done": False}]
        res2 = self.run_agent(a2, "continue")
        self.assertGreater(m2.n, 10, "the second run does not end on its first call")
        self.assertFalse(seen(m2.calls[0], "Advice from Claude"), "the model gets the first try")
        self.assertGreater(len(self.searches), searches_before, "the help sequence starts again")
        self.assertGreater(len(fb.calls), asks_before)



class DamagedStateTests(unittest.TestCase):
    def test_a_saved_state_with_non_list_rungs_restores_fresh(self):
        from trigami.ladder import Ladder, LadderConfig
        from trigami.track import Tracker
        for bad in ({"n": 3, "used": 5}, {"n": 3, "fired": "split"}, {"n": 3, "used": [1, None, "split"]}):
            t = Tracker("goal", 50, ladder=Ladder(LadderConfig()))
            t.restore_stuck(bad)  # must not raise
            self.assertTrue(all(isinstance(r, str) for r in t.ladder.used + t.ladder.fired))


if __name__ == "__main__":
    unittest.main()


class CapsStaySaid(Stuck):
    def test_a_reached_daily_limit_is_said_plainly_and_the_run_goes_on_to_the_smaller_approach(self):
        fb = FakeFallback(["never asked"])
        model = Model(loop_rule(extra_final_at=40))
        agent = self.build(model, fallback=fb)
        agent.provider.cfg = dataclasses.replace(agent.provider.cfg, daily_cap=0)
        self.run_agent(agent)
        self.assertEqual(fb.calls, [])
        lines = help_lines(self.events)
        capped = [ln for ln in lines if ln.startswith("Did not ask Claude: your limit for today is used up (0 calls)")]
        self.assertTrue(capped, lines)
        self.assertIn("You can raise it in Settings", capped[0])
        self.assertTrue(any("smaller approach" in ln for ln in lines))


class AdvisorFollowUps(Stuck):
    def test_a_check_that_alternates_between_two_errors_is_one_problem_and_reaches_the_honest_end(self):
        self.shell_result = lambda k: words_error("alpha" if k % 2 else "beta")
        fb = FakeFallback(["h1", "h2", "h3"])
        model = Model(loop_rule(extra_final_at=300))
        agent = self.build(model, fallback=fb, max_steps=200)
        res = self.run_agent(agent)
        self.assertEqual(len(self.stuck_lines()), 1, "one Stuck: line, not one per failing check")
        self.assertEqual(len(self.searches), 2)
        self.assertGreaterEqual(len(fb.calls), 1)
        self.assertEqual(res.status, "stall")
        self.assertTrue(agent._tracker.honest_end)

    def test_a_run_that_answers_the_ask_user_nudge_resumes_with_continue_and_the_model_goes_first(self):
        fb = FakeFallback(["h1", "h2", "h3", "h4"])

        def first(messages, n):
            if seen(messages, "ask the user: stop working now") and n > 3:
                return say("I am stuck on the split. What should I do? Answer here, or type continue and I will try again.")
            return loop_rule(extra_final_at=300)(messages, n)
        m1 = Model(first)
        a1 = self.build(m1, fallback=fb, max_steps=200)
        res = self.run_agent(a1)
        self.assertEqual(res.status, "done")
        state = a1.stuck_state()
        self.assertTrue(state["ended"], "asking the person is the honest end")
        self.assertEqual(state["used"], [])
        before = len(self.searches)
        m2 = Model(loop_rule(extra_final_at=30))
        a2 = self.build(m2, fallback=fb, max_steps=200)
        a2.stuck_carry = state
        a2.initial_plan = [{"text": "fix the B+ tree internal node split", "done": False}, {"text": "write the notes", "done": False}]
        self.run_agent(a2, "continue")
        self.assertGreater(m2.n, 3, "not stopped at once")
        self.assertFalse(any(seen(c, "Trigami searched the web") for c in m2.calls[:4]), "plan, read, edit and the first failing check come before any help")
        self.assertGreater(len(self.searches), before)

    def test_a_test_only_pass_does_not_stop_a_stuck_run_from_getting_room_for_its_help_rounds(self):
        agent = self.build(Model(lambda m, n: say("x")))
        tracker = SimpleNamespace(plan=SimpleNamespace(total=2, done_count=0), is_stuck=lambda: True, test_only_pass=True,
                                  may_raise_for_help=lambda: True, max_steps=10)
        agent._judge = SimpleNamespace(verdict=lambda *a: (_ for _ in ()).throw(AssertionError("not asked")))
        agent.max_steps = 10
        self.assertTrue(agent._maybe_extend(tracker, 9))
        self.assertGreater(agent.max_steps, 10)

    def test_a_loop_of_slightly_different_slow_commands_still_gets_a_diagnosis_by_about_the_sixth(self):
        clock = self.clock
        runs = {"n": 0}

        def quiet(k):
            clock.t += 500.0  # each run is ended after 8 minutes: the clock does not count it
            runs["n"] += 1
            return QUIET
        self.shell_result = quiet

        def rule(messages, n):
            if n == 1:
                return plan_set("run the speed test", "write the notes")
            if n == 2:
                return call("read_file", path="btree.py")
            k = (n - 3) // 2
            return edit(k) if n % 2 == 1 else call("shell", command=f"python -u speed_test.py --rows {1000 * (k + 1)}")
        fb = FakeFallback(["Measure a smaller case."])
        model = Model(rule)
        agent = self.build(model, fallback=fb, max_steps=60)
        self.run_agent(agent)
        self.assertEqual(self.searches, [], "Trigami's own words are never a query")
        first = next(i for i, c in enumerate(model.calls, 1) if seen(c, "Diagnosis, not a search"))
        self.assertLessEqual(first, 18, "by about the sixth run (two model calls each)")
        self.assertNotIn("printed nothing new for that long, so the program", str(fb.calls))

    def test_private_mode_keeps_its_short_scrubbed_question(self):
        from trigami.fallback import FallbackEscalator
        from trigami.ladder import EscalationRequest
        asked = []
        p = SimpleNamespace(private=SimpleNamespace(), fallback_name="Claude", _run_hints=0, _run_steps=0, last_outcome="", last_failure=None,
                            _advice=lambda t: t, local=False, new_run=lambda: None, new_round=lambda: None,
                            _brief_on=lambda trigger: False)  # private mode never gets the structured brief (the real _brief_on says False)
        p._private_handoff = lambda text, trigger, cancel=None: asked.append(text) or "hint"
        esc = FallbackEscalator(p)
        esc.escalate(EscalationRequest("goal", "step", "stuck", 5, "tried", "x" * 1500))
        self.assertLess(len(asked[0]), 1000)
        self.assertNotIn("x" * 300, asked[0])


class ReviewFixTests(Stuck):
    def ctx(self, step, name, args, text):
        return track.ToolCallCtx(step, name, args, "ok", text)

    def test_a_flaky_check_whose_failing_names_change_every_run_still_reaches_the_honest_end(self):
        def result(k):
            return f"exit code 1\nFAILED tests/test_x.py::test_case_{'abcdefghijklmnopqrstuvwxyz'[k % 26]}{'xyzuvw'[k % 6]}\n1 failed in 0.1s"
        self.shell_result = result
        fb = FakeFallback(["h1", "h2", "h3", "h4"])
        model = Model(loop_rule(extra_final_at=400))
        agent = self.build(model, fallback=fb, max_steps=300)
        res = self.run_agent(agent)
        self.assertEqual(res.status, "stall")
        self.assertTrue(agent._tracker.honest_end)
        self.assertLess(model.n, 150)

    def test_a_real_pass_gives_the_reset_allowance_back(self):
        tr = track.Tracker("goal", 500, ladder=None)
        for i in range(track.MAX_FRESH_RESETS + 3):
            tr.after_tool_call(self.ctx(3 * i, "edit_file", {"path": "a.py", "old_text": str(i)}, "edited a.py"))
            tr.after_tool_call(self.ctx(3 * i + 1, "shell", {"command": CHECK}, f"exit code 1\nFAILED tests/t.py::test_{'abcdefghijkl'[i]}\n1 failed in 1s"))
        self.assertFalse(tr._may_reset(), "the allowance is used up")
        tr.after_tool_call(self.ctx(100, "edit_file", {"path": "a.py", "old_text": "z", "new_text": "y"}, "edited a.py"))
        tr.after_tool_call(self.ctx(101, "shell", {"command": CHECK}, "exit code 0\nall good"))
        self.assertTrue(tr._may_reset(), "a check that passes is real progress")

    def test_quoted_values_and_uuids_make_the_same_fingerprint(self):
        a = track.fingerprint("t.py", "exit code 1\nKeyError: 'tmp_8f3a'", "")
        b = track.fingerprint("t.py", "exit code 1\nKeyError: 'tmp_c21d'", "")
        c = track.fingerprint("t.py", "exit code 1\nValueError: bad id 3f2504e0-4f89-11d3-9a0c-0305e82c3301", "")
        d = track.fingerprint("t.py", "exit code 1\nValueError: bad id 9b2d1c7e-1111-4a2b-8c3d-aabbccddeeff", "")
        self.assertEqual(a, b)
        self.assertEqual(c, d)
        self.assertNotEqual(a, c)

    def test_a_command_that_prints_settings_sends_no_error_line_or_tail(self):
        tr = track.Tracker("goal", 50, ladder=None)
        tr.after_tool_call(self.ctx(1, "edit_file", {"path": "a.py", "old_text": "1"}, "edited a.py"))
        tr.after_tool_call(self.ctx(2, "shell", {"command": "printenv | sort"}, "exit code 1\nAPI_KEY=hunter2hunter2\nPATH=/usr/bin"))
        st = tr._open_streak()
        self.assertEqual(st.err, "")
        self.assertNotIn("hunter2", st.tail)
        self.assertNotIn("hunter2", tr.stuck_output())

    def test_a_tool_that_raises_leaves_no_stale_clock_start(self):
        agent = self.build(Model(lambda m, n: say("x")))
        agent._tracker = track.Tracker("goal", 50, ladder=None)

        def boom(tool, args):
            raise RuntimeError("tool crashed")
        agent.executor.run = boom
        with self.assertRaises(RuntimeError):
            agent._timed_run("read_file", {"path": "btree.py"})
        self.assertIsNone(agent._tracker._tool_t0)
