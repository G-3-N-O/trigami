"""Build 85 (item 239): a run that is stuck in an edit-and-test loop gets the help steps.

Real Agent loop, real Tracker, real Ladder, real FallbackProvider and FallbackEscalator; only the local model (a scripted
`Model`), the shell result (a stub that fails with an AssertionError), the web search (a fake) and the fallback model (a
`FakeFallback`) are stand-ins. Nothing here touches the network, an engine or the real config home. The fake clock stands
still, so the streak rule (not the 8-minute time rule) is what fires, and `stall_steps` is large for the same reason.
"""

from __future__ import annotations

import dataclasses
import socket
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trigami import helplog, hooks, track
from trigami.agent import Agent
from trigami.audit import AuditLog
from trigami.executor import Executor
from trigami.fallback import DayCounter, FallbackConfig, FallbackEscalator, FallbackProvider
from trigami.ladder import Ladder, LadderConfig
from trigami.policy import Policy
from trigami.providers import AssistantTurn
from trigami.providers.base import ToolCall
from trigami.tools import Toolbox

from .gate_helpers import GateCase, call, plan_set, say

PUBLIC = lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]  # noqa: E731
SEARCH_RESULTS = "1. B-tree split fix\n   https://example.test/fix\n   Split the node before inserting"
CHECK = "python checks" + chr(92) + "t_btree.py"  # the owner's failing script: NOT a name growth._test_command knows (build 92: not under .scratch, a probe there is never set aside)
FAIL = "exit code 1\nTraceback (most recent call last):\n  File \"btree.py\", line 9\nAssertionError: node 1034 missing"
PASS = "exit code 0\n12 passed in 0.4s"


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


class Model:
    """The local model: `rule(messages, n)` picks the turn for model call n. `at` records n when something is looked at."""

    def __init__(self, rule):
        self.rule, self.n, self.calls = rule, 0, []

    def chat(self, messages, tools, **kw):
        self.calls.append(list(messages))
        self.n += 1
        return self.rule(messages, self.n)

    def close(self):
        pass


class FakeFallback:
    def __init__(self, answers=("Split the node before inserting the key, then re-run.",)):
        self.answers, self.calls = list(answers), []

    def chat(self, messages, tools, **kw):
        self.calls.append(list(messages))
        return AssistantTurn(text=self.answers.pop(0) if self.answers else "no idea")

    def close(self):
        pass


def seen(messages, text):
    return any(text in str(m.get("content")) for m in messages)


def edit(i):
    return call("edit_file", path="btree.py", old_text=f"VALUE = {i}", new_text=f"VALUE = {i + 1}")


def check():
    return call("shell", command=CHECK)


def both(i):
    """One reply with an edit and a check (two tool calls in one model call)."""
    return AssistantTurn(tool_calls=[ToolCall(f"e{i}", "edit_file", {"path": "btree.py", "old_text": f"VALUE = {i}", "new_text": f"VALUE = {i + 1}"}),
                                     ToolCall(f"s{i}", "shell", {"command": CHECK})])


class Stuck(GateCase):
    def setUp(self):
        super().setUp()
        self._home = tempfile.TemporaryDirectory()
        self.addCleanup(self._home.cleanup)
        self.home = Path(self._home.name)
        (self.root / "btree.py").write_text("VALUE = 0\n")
        self.clock = Clock()
        self.searches: list[str] = []
        self.shell_calls = 0
        self.shell_result = lambda k: FAIL  # k: how many times the check ran
        self.marks: list[tuple[str, int]] = []  # (what, model call number) for events the tests look at
        hooks.clear()
        self.addCleanup(hooks.clear)
        self.enterContext(mock.patch.object(track, "EARLY_SEARCH", False))  # build 87: these tests are about the help ladder alone (the early search has its own tests)

    def build(self, model, *, fallback=None, search=True, job=False, ladder=True, **kw):
        tb = Toolbox(self.root, trust_env=False)
        for n in ("make_spreadsheet", "make_document", "make_slides"):
            tb.specs.pop(n, None)  # 1.22.0: these tests' budgets are tuned to the size of the older tool list (the Office tools have their own tests)
        if search:
            def fake(args):
                self.searches.append(str(args.get("query")))
                return SEARCH_RESULTS
            tb.specs["web_search"] = dataclasses.replace(tb.specs["web_search"], func=fake)
        else:
            tb.specs.pop("web_search", None)

        def shell(args):
            self.shell_calls += 1
            return self.shell_result(self.shell_calls)
        tb.specs["shell"] = dataclasses.replace(tb.specs["shell"], func=shell)
        provider, escalator = model, None
        if fallback is not None:
            cfg = FallbackConfig(model="claude", on_stuck=True, mode="auto", daily_cap=30)
            provider = FallbackProvider(model, "local", lambda: fallback, "Claude", cfg, DayCounter(self.home), None)
            escalator = FallbackEscalator(provider)
        executor = Executor(Policy(self.root, resolver=PUBLIC), tb, lambda *a: True, audit=AuditLog(self.audit_path))
        lad = LadderConfig(can_switch_mode=False, research=search, escalation=escalator is not None, handoff=False) if ladder else None

        def on_event(kind, data):
            self.events.append((kind, data))
            if kind == "warning" and str(data.get("message", "")).startswith(("Stuck:", "Help step skipped")):
                self.marks.append((str(data["message"]), model.n if hasattr(model, "n") else -1))
        agent = Agent(provider, executor, tool_mode="native", on_event=on_event, ladder=lad, escalator=escalator,
                      **{"max_steps": 60, "stall_steps": 80, **kw})
        agent.help_home = self.home
        agent.is_job = job
        return agent

    def run_agent(self, agent, task="make the B-tree stress test pass"):
        with mock.patch("trigami.track.time", SimpleNamespace(monotonic=self.clock)):
            return agent.run(task)

    def stuck_lines(self):
        return [m for m, _n in self.marks if m.startswith("Stuck:")]


def loop_rule(extra_final_at=40):
    """plan, read the file, then edit/check pairs forever (one call per step)."""
    def rule(messages, n):
        if n == 1:
            return plan_set("fix the B+ tree internal node split", "write the notes")
        if n == 2:
            return call("read_file", path="btree.py")
        if n >= extra_final_at:
            return say("I give up for now.")
        k = (n - 3) // 2
        return edit(k) if n % 2 == 1 else check()
    return rule


class StreakTests(Stuck):
    def test_a_loop_of_different_edits_around_one_failing_check_is_stuck_then_searches_then_escalates(self):
        fb = FakeFallback()
        model = Model(loop_rule())
        agent = self.build(model, fallback=fb)
        res = self.run_agent(agent)
        # build 86: the help steps are taken in two full rounds on the same failing output (research, escalate, a different approach; then
        # again, ending with the question to the person), and only then does the run end with the honest stop
        self.assertEqual(res.status, "stall")
        self.assertIn("every recovery step was tried", res.final)
        self.assertIn("I could not finish this", res.final)
        self.assertEqual(model.n, 26, "two full rounds, then the honest end (build 91: the same search is not made again in round 2)")
        # one edit and one check per pair of model calls: call 1 plan, 2 read, then edit (odd) + check (even); the 6th failure is call 14
        lines = self.stuck_lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0], "Stuck: t_btree.py has failed 6 times in a row on plan step 1 while the code kept changing. Trying the help steps.")
        at = dict((m, n) for m, n in self.marks)
        self.assertEqual(at[lines[0]], 14)
        # research ran at that moment (the harness made the search itself), escalation at the NEXT failing check (call 16), not before;
        # the second round does both once more (build 86: help is per round, not per run)
        self.assertEqual(len(self.searches), 1)
        self.assertEqual(len(fb.calls), 2)
        first_advice = next(i for i, c in enumerate(model.calls, 1) if seen(c, "Advice from Claude"))
        self.assertEqual(first_advice, 17, "the advice reaches the model on the call after the 7th failing check (call 16)")
        search_seen = next(i for i, c in enumerate(model.calls, 1) if seen(c, "web search. Trigami searched the web"))
        self.assertEqual(search_seen, 15)
        # build 88: the query is the failing check in words (language, error type and message, the newest changed file), no literal data (the
        # number); the plan step is in it only because it agrees with the failure (it names the file's topic, btree)
        q = self.searches[0]
        self.assertTrue(q.startswith("python AssertionError node missing"), q)
        self.assertNotIn("btree.py", q)  # build 91: no file names in a search query
        self.assertIn("AssertionError", q)
        self.assertFalse(any(ch.isdigit() for ch in q), q)
        # the card's "Got stuck and tried" list has the steps
        self.assertIn("research", [r for r in agent._rungs_used])
        self.assertIn("escalate", [r for r in agent._rungs_used])
        # reanchor was skipped: the model is not told to "read the real error" again
        self.assertFalse(any(seen(c, "Rung 1 of 6") for c in model.calls))
        # the fallback question carries the failing check and its output tail
        sent = str(fb.calls[0])
        self.assertIn("t_btree.py", sent)
        self.assertIn("AssertionError", sent)

    def test_the_eight_minute_rule_measures_from_the_last_real_progress_inside_a_failing_loop(self):
        clock = self.clock

        def rule(messages, n):
            clock.t += 100.0  # a slow model: 100 seconds a reply
            return loop_rule()(messages, n)
        model = Model(rule)
        agent = self.build(model, max_steps=60)
        self.run_agent(agent)
        first = next(i for i, c in enumerate(model.calls, 1) if seen(c, "Rung 1 of 6"))
        self.assertLess(first, 14, "the old time rule fires before six failures; edits no longer restart its clock")

    def test_one_failed_command_then_new_files_is_a_healthy_run(self):
        def rule(messages, n):
            if n == 1:
                return plan_set("build the thing", "write the notes")
            if n == 2:
                return check()  # one failure
            if n <= 12:
                return call("write_file", path=f"new_{n}.py", content=f"x = {n}")
            return say("Done: the files are written.")
        model = Model(rule)
        agent = self.build(model, fallback=FakeFallback(), stall_steps=6)
        res = self.run_agent(agent)
        self.assertEqual(res.status, "done")
        self.assertEqual([d for k, d in self.events if k in ("loop", "ladder")], [])
        self.assertEqual(self.stuck_lines(), [])
        self.assertEqual(agent._rungs_used, [])

    def test_inside_a_loop_no_help_step_fires_before_the_stuck_line(self):
        model = Model(loop_rule())
        agent = self.build(model, fallback=FakeFallback(), stall_steps=6)
        self.run_agent(agent)
        kinds = [(k, d) for k, d in self.events if (k == "ladder" and d.get("status") == "fired") or (k == "warning" and str(d.get("message", "")).startswith("Stuck:"))]
        self.assertTrue(kinds[0][0] == "warning", kinds[:2])
        self.assertTrue(any(k == "ladder" for k, _d in kinds))

    def test_the_pace_is_the_same_with_the_default_stall_length(self):
        # production uses stall_steps 6: the old step-count rule must not take help steps between failing checks
        fb = FakeFallback()
        model = Model(loop_rule())
        agent = self.build(model, fallback=fb, stall_steps=6)
        self.run_agent(agent)
        at = dict(self.marks)
        self.assertEqual(at[self.stuck_lines()[0]], 14)
        first_advice = next(i for i, c in enumerate(model.calls, 1) if seen(c, "Advice from Claude"))
        self.assertEqual(first_advice, 17)
        self.assertEqual(model.n, 26)  # build 91: no second identical search

    def test_with_an_edit_and_a_check_in_one_reply_the_sixth_failure_lands_on_call_8(self):
        fb = FakeFallback()

        def rule(messages, n):
            if n == 1:
                return plan_set("fix the B+ tree internal node split", "write the notes")
            if n == 2:
                return call("read_file", path="btree.py")
            if n >= 25:
                return say("I give up for now.")
            return both(n - 3)
        model = Model(rule)
        agent = self.build(model, fallback=fb)
        self.run_agent(agent)
        at = dict(self.marks)
        line = self.stuck_lines()[0]
        self.assertEqual(at[line], 8)  # call 3 is the first failure, call 8 the sixth
        self.assertEqual(len(self.searches), 1)  # one per round (build 86)
        self.assertEqual(len(fb.calls), 2)  # the seventh failure (call 9) escalated, and the second round asked again

    def test_a_run_whose_checks_pass_now_and_then_never_triggers(self):
        self.shell_result = lambda k: PASS if k % 5 == 0 else FAIL
        fb = FakeFallback()
        model = Model(loop_rule(extra_final_at=62))
        agent = self.build(model, fallback=fb, max_steps=80)
        self.run_agent(agent)
        self.assertEqual(self.stuck_lines(), [])
        self.assertEqual(self.searches, [])
        self.assertEqual(fb.calls, [])
        self.assertGreater(self.shell_calls, 20)

    def test_a_check_rerun_with_nothing_changed_adds_nothing(self):
        # 20 failing runs of the same check with no edit between them: one failure counts, so the run is not "stuck"
        def rule(messages, n):
            if n == 1:
                return plan_set("fix it", "write the notes")
            if n > 20:
                return say("done")
            return check() if n % 2 == 0 else call("read_file", path=f"btree.py")
        agent = self.build(Model(rule))
        self.run_agent(agent)
        self.assertEqual(self.stuck_lines(), [])
        tr = agent._tracker
        self.assertEqual(max((s.n for s in tr._streaks.values()), default=0), 1)

    def test_a_passing_rerun_with_nothing_changed_does_not_end_the_streak(self):
        tr = track.Tracker("goal", 50, ladder=None)
        ctx = lambda step, name, args, text: track.ToolCallCtx(step, name, args, "ok", text)  # noqa: E731
        tr.after_tool_call(ctx(1, "edit_file", {"path": "a.py", "old_text": "1", "new_text": "2"}, "edited a.py"))
        tr.after_tool_call(ctx(2, "shell", {"command": CHECK}, FAIL))
        self.assertEqual(tr._open_streak().n, 1)
        tr.after_tool_call(ctx(3, "shell", {"command": CHECK}, PASS))  # nothing changed since its last run: proves nothing
        self.assertEqual(tr._open_streak().n, 1)
        tr.after_tool_call(ctx(4, "edit_file", {"path": "a.py", "old_text": "2", "new_text": "3"}, "edited a.py"))
        tr.after_tool_call(ctx(5, "shell", {"command": CHECK}, PASS))  # new evidence
        self.assertIsNone(tr._open_streak())

    def test_without_a_failing_check_new_writes_are_still_progress(self):
        tr = track.Tracker("goal", 50, ladder=None)
        tr.after_tool_call(track.ToolCallCtx(1, "write_file", {"path": "a.py", "content": "1"}, "ok", "wrote a.py"))
        self.assertEqual(tr._last_progress_step, 1)
        tr.after_tool_call(track.ToolCallCtx(2, "shell", {"command": CHECK}, "ok", FAIL))
        tr.after_tool_call(track.ToolCallCtx(3, "write_file", {"path": "a.py", "content": "2"}, "ok", "wrote a.py"))
        self.assertEqual(tr._last_progress_step, 3, "one failure is not a loop: a new edit is still progress")
        tr.after_tool_call(track.ToolCallCtx(4, "shell", {"command": CHECK}, "ok", FAIL))  # failed, a change, failed again
        tr.after_tool_call(track.ToolCallCtx(5, "write_file", {"path": "a.py", "content": "3"}, "ok", "wrote a.py"))
        self.assertEqual(tr._last_progress_step, 3, "inside a failing loop a new edit is activity, not progress")

    def test_a_run_that_repeats_itself_exactly_still_stops_as_before(self):
        def rule(messages, n):
            if n == 1:
                return plan_set("fix the split", "write the notes")
            return check()  # the very same call and result, over and over
        model = Model(rule)
        agent = self.build(model, ladder=False)
        res = self.run_agent(agent)
        self.assertEqual(res.status, "loop")
        self.assertEqual(self.stuck_lines(), [])
        self.assertLess(model.n, 10)

    def test_with_no_fallback_the_escalation_is_skipped_and_says_so(self):
        model = Model(loop_rule())
        agent = self.build(model)  # no fallback model set up
        self.run_agent(agent)
        lines = [d["line"] for k, d in self.events if k == "help_step"]  # build 86: one help_step line per help step replaces the "Help step skipped" warning
        self.assertTrue(any("No fallback model is set up" in m and "smaller approach" in m for m in lines), lines)
        ladder_skips = [d for k, d in self.events if k == "ladder" and d.get("rung") == "escalate" and d.get("status") == "skipped"]
        self.assertTrue(ladder_skips)
        self.assertTrue(any("Skipped asking the fallback model" in t for t in agent.ladder.tried_lines()))
        self.assertEqual(len(self.searches), 1, "the web search still ran, once per run (build 91: never the same query twice)")


class KeyTests(Stuck):
    def test_the_failing_script_is_not_a_recognized_test_name(self):
        from trigami import growth
        self.assertFalse(growth._test_command(CHECK))

    def test_a_debug_script_that_exits_0_between_failures_does_not_reset_the_streak(self):
        dbg = "python .scratch" + chr(92) + "t_dbg.py"

        def rule(messages, n):
            if n == 1:
                return plan_set("fix the B+ tree internal node split", "write the notes")
            if n == 2:
                return call("read_file", path="btree.py")
            if n >= 30:
                return say("I give up for now.")
            k, phase = divmod(n - 3, 3)
            return edit(k) if phase == 0 else check() if phase == 1 else call("shell", command=dbg)
        model = Model(rule)
        # shell results alternate: the failing script, then the debug script that prints FAIL but exits 0
        self.shell_result = lambda k: FAIL if k % 2 == 1 else "exit code 0\ncheck FAIL: node 1034 missing"
        agent = self.build(model, fallback=FakeFallback())
        self.run_agent(agent)
        lines = self.stuck_lines()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("Stuck: t_btree.py has failed 6 times"))
        self.assertEqual(dict(self.marks)[lines[0]], 19)  # the 6th t_btree failure: checks at calls 4, 7, 10, 13, 16, 19

    def test_a_script_that_exits_0_after_a_change_ends_its_streak(self):
        tr = track.Tracker("goal", 50, ladder=None)
        ctx = lambda step, name, args, text: track.ToolCallCtx(step, name, args, "ok", text)  # noqa: E731
        for i in range(1, 5):
            tr.after_tool_call(ctx(2 * i, "edit_file", {"path": "a.py", "old_text": str(i), "new_text": str(i + 1)}, "edited a.py"))
            tr.after_tool_call(ctx(2 * i + 1, "shell", {"command": CHECK}, FAIL))
        self.assertEqual(tr._open_streak().n, 4)
        before = tr._last_progress_step
        tr.after_tool_call(ctx(20, "edit_file", {"path": "a.py", "old_text": "9", "new_text": "10"}, "edited a.py"))
        self.assertEqual(tr._last_progress_step, before)
        tr.after_tool_call(ctx(21, "shell", {"command": CHECK}, "exit code 0\nall good"))
        self.assertIsNone(tr._open_streak())
        self.assertEqual(tr._last_progress_step, 21, "the fix is real progress")

    def test_a_different_script_exiting_0_does_not_end_the_streak_and_a_plan_tick_does(self):
        tr = track.Tracker("goal", 50, ladder=None)
        tr.plan.steps, tr.plan.done = ["one", "two"], [False, False]
        ctx = lambda step, name, args, text: track.ToolCallCtx(step, name, args, "ok", text)  # noqa: E731
        tr.after_tool_call(ctx(1, "edit_file", {"path": "a.py", "old_text": "1", "new_text": "2"}, "edited a.py"))
        tr.after_tool_call(ctx(2, "shell", {"command": CHECK}, FAIL))
        tr.after_tool_call(ctx(3, "edit_file", {"path": "a.py", "old_text": "2", "new_text": "3"}, "edited a.py"))
        tr.after_tool_call(ctx(4, "shell", {"command": "python .scratch" + chr(92) + "t_dbg.py"}, "exit code 0\ncheck FAIL"))
        self.assertEqual(tr._open_streak().n, 1)
        tr.plan.done[0] = True
        tr.after_tool_call(ctx(5, "read_file", {"path": "a.py"}, "x"))
        self.assertIsNone(tr._open_streak())


class ReviewFixTests(Stuck):
    def ctx(self, step, name, args, text, status="ok"):
        return track.ToolCallCtx(step, name, args, status, text)

    def test_a_check_that_writes_a_file_or_quotes_a_greater_than_is_not_its_own_file_change(self):
        tr = track.Tracker("goal", 50, ladder=None)
        cmd = CHECK + " > out.txt"
        tr.after_tool_call(self.ctx(1, "edit_file", {"path": "a.py"}, "edited a.py"))
        tr.after_tool_call(self.ctx(2, "shell", {"command": cmd}, FAIL))
        tr.after_tool_call(self.ctx(3, "shell", {"command": cmd}, FAIL))  # nothing changed: not counted again
        self.assertEqual(tr._open_streak().n, 1)
        tr.after_tool_call(self.ctx(4, "shell", {"command": cmd}, "exit code 0\nok"))  # a clean rerun with nothing changed proves nothing
        self.assertEqual(tr._open_streak().n, 1)
        before = tr._files
        tr.after_tool_call(self.ctx(5, "shell", {"command": 'python -c "assert 2>1"'}, "exit code 0\nok"))
        self.assertEqual(tr._files, before, "a quoted > is not a redirect")

    def test_a_holding_streak_still_climbs_after_three_stall_lengths_with_no_help(self):
        clock = Clock()
        steps = []
        lad = Ladder(LadderConfig(research=False, escalation=False, can_switch_mode=False), lambda k, d: None)
        tr = track.Tracker("goal", 200, track.TrackConfig(stall_steps=6), None, lad)
        tr.clock = clock
        tr.plan.steps, tr.plan.done = ["fix it", "notes"], [False, False]
        for i in (1, 2):  # two failures with a change between: the streak holds
            tr.after_tool_call(self.ctx(2 * i - 1, "edit_file", {"path": "a.py", "old_text": str(i)}, "edited a.py"))
            tr.after_tool_call(self.ctx(2 * i, "shell", {"command": CHECK}, FAIL))
        self.assertEqual(tr._open_streak().n, 2)
        for step in range(5, 80):  # then only reads of new files (activity, no progress)
            tr.after_tool_call(self.ctx(step, "read_file", {"path": f"f{step}.py"}, f"text {step}"))
            if lad.used and not steps:
                steps.append(step)
        self.assertTrue(steps, "the backstop climbed")
        self.assertGreaterEqual(steps[0], 3 + 12 + 18, "not before idle reaches three stall lengths (18) past the activity credit")

    def test_the_streak_table_is_capped_and_a_test_runner_is_keyed_on_the_runner_alone(self):
        tr = track.Tracker("goal", 500, ladder=None)
        for i in range(20):
            tr.after_tool_call(self.ctx(2 * i, "edit_file", {"path": "a.py", "old_text": str(i)}, "edited a.py"))
            tr.after_tool_call(self.ctx(2 * i + 1, "shell", {"command": f"python s{i}.py"}, FAIL))
        self.assertLessEqual(len(tr._streaks), track.MAX_STREAK_KEYS)
        self.assertEqual(track.Tracker._streak_key("pytest tests -k alpha"), track.Tracker._streak_key("pytest tests/x.py -k beta"))
        self.assertEqual(track.Tracker._streak_key("python -m pytest -k a 2>&1 | tail"), "python -m pytest")
        tr2 = track.Tracker("goal", 500, ladder=None)
        for i, k in enumerate(("a", "b", "c")):  # varying -k does not dodge the streak
            tr2.after_tool_call(self.ctx(2 * i, "edit_file", {"path": "a.py", "old_text": str(i)}, "edited a.py"))
            tr2.after_tool_call(self.ctx(2 * i + 1, "shell", {"command": f"pytest -k {k}"}, "exit code 1\n1 failed in 0.1s"))
        self.assertEqual(tr2._open_streak().n, 3)

    def test_bad_saved_state_and_a_bug_in_the_check_tracking_never_crash(self):
        tr = track.Tracker("goal", 50, ladder=None)
        tr.restore_stuck({"n": float("inf")})
        tr.restore_stuck({"n": "x"})
        tr.restore_stuck(None)
        self.assertIsNone(tr._open_streak())
        with mock.patch.object(track.Tracker, "_track_checks_inner", side_effect=OverflowError):
            tr.after_tool_call(self.ctx(1, "shell", {"command": CHECK}, FAIL))

    def test_a_run_declared_stuck_earns_no_room_from_the_evidence_rule(self):
        agent = self.build(Model(lambda m, n: say("x")))

        class Judge:
            def verdict(self, *a):
                raise AssertionError("the evidence rule must not be asked")
        tracker = SimpleNamespace(plan=SimpleNamespace(total=2, done_count=0), is_stuck=lambda: True, max_steps=10)
        agent._judge = Judge()
        agent.max_steps = 10
        self.assertFalse(agent._maybe_extend(tracker, 9))
        self.assertEqual(agent.max_steps, 10)
        self.assertTrue([d for k, d in self.events if k == "warning" and "stuck on a failing check" in d.get("message", "")])

    def test_a_long_error_line_is_searched_alone_and_a_short_one_gets_the_plan_step(self):
        long_fail = "exit code 1\nAssertionError: the B+ tree lost key 1034 after splitting an internal node at depth 3"
        self.shell_result = lambda k: long_fail
        agent = self.build(Model(loop_rule()), fallback=FakeFallback())
        self.run_agent(agent)
        self.assertTrue(self.searches)
        self.assertNotIn("fix the B+ tree internal node split", self.searches[0])
        self.assertIn("AssertionError", self.searches[0])

    def test_the_fallback_is_told_the_error_line_first(self):
        tr = track.Tracker("goal", 50, ladder=None)
        tr.after_tool_call(self.ctx(1, "edit_file", {"path": "a.py"}, "edited a.py"))
        tr.after_tool_call(self.ctx(2, "shell", {"command": CHECK}, FAIL))
        self.assertTrue(tr.stuck_output().startswith("AssertionError: node 1034 missing"))


class ResumeTests(Stuck):
    def test_an_auto_resumed_run_starts_with_the_next_help_step(self):
        fb = FakeFallback()

        def first(messages, n):
            if n == 1:
                return plan_set("fix the B+ tree internal node split", "write the notes")
            if n == 2:
                return call("read_file", path="btree.py")
            if n >= 15:
                return say("Progress report: the check still fails.")
            return edit((n - 3) // 2) if n % 2 == 1 else check()
        m1 = Model(first)
        a1 = self.build(m1, fallback=fb)
        self.run_agent(a1)
        self.assertEqual(len(self.searches), 1)  # research fired at the 6th failure
        self.assertEqual(len(fb.calls), 0)
        state = a1.stuck_state()
        self.assertEqual(state["n"], 6)
        self.assertTrue(state["declared"])
        # the front end copies the state to the next Agent
        m2 = Model(lambda messages, n: say("Report: still failing.") if n > 1 else call("read_file", path="btree.py"))
        a2 = self.build(m2, fallback=fb)
        a2.stuck_carry = state
        a2.initial_plan = [{"text": "fix the B+ tree internal node split", "done": False}, {"text": "write the notes", "done": False}]
        self.run_agent(a2, "Continue: 2 of 2 plan steps are still open.")
        resumed = [m for m, _n in self.marks if m.startswith("Stuck: the last run ended")]
        self.assertEqual(len(resumed), 1)
        # the very first request already carries the next help step (the fallback's advice), and the web was not searched again
        self.assertTrue(seen(m2.calls[0], "Advice from Claude"), "help step on the first model call")
        self.assertEqual(len(fb.calls), 1)
        self.assertEqual(len(self.searches), 1)

    def test_no_state_is_carried_when_no_check_was_failing(self):
        model = Model(lambda messages, n: say("Done: nothing to do."))
        agent = self.build(model)
        self.run_agent(agent)
        self.assertIsNone(agent.stuck_state())


class JobTests(Stuck):
    def test_the_same_rule_applies_inside_a_job_run(self):
        # a job run is the same Agent and the same Tracker with is_job set (headless.SessionRunner.run_once)
        fb = FakeFallback()
        model = Model(loop_rule())
        agent = self.build(model, fallback=fb, job=True)
        self.run_agent(agent)
        self.assertEqual(len(self.stuck_lines()), 1)
        self.assertEqual(len(self.searches), 1)
        self.assertEqual(len(fb.calls), 2)


if __name__ == "__main__":
    unittest.main()
