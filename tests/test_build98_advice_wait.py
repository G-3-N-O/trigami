"""Build 98 (fix 3): advice gets a chance to land.

TinyRegex 1 (1.21.12): the fallback model's second and third answers came 80 seconds apart with no shell command between them, and the run
ended 38 seconds after the third. Every rung waited only WAIT_STEPS (3 model calls) or RUNG_WAIT_SECONDS (45 s). Now, after an escalate rung that
delivered an answer, the next rung waits until the model has run a shell command or ADVICE_WAIT_STEPS (10) steps have passed; the seconds escape
does not release it. Other rungs keep 3 calls / 45 s. In fast mode (the limit was raised to make room for the help steps: 6 more model calls for a run
with a ceiling) the advice wait is not applied: ten steps do not fit in that room, and the run must still get through its rounds.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from trigami import run_tuning, track
from trigami.ladder import EscalationResult, Ladder, LadderConfig
from trigami.track import ToolCallCtx

from .gate_helpers import call, plan_set, say
from .test_b85_stuck import FakeFallback, Model, Stuck


class Esc:
    """An escalator that answers (or does not)."""

    def __init__(self, answers=True):
        self.answers, self.calls = answers, 0

    def escalate(self, request):
        self.calls += 1
        return EscalationResult("Advice from the fallback model: change the sort key.") if self.answers else None


def ladder(answers=True, **cfg):
    lad = Ladder(LadderConfig(research=False, escalation=True, handoff=False, can_switch_mode=False, **cfg), lambda k, d: None, escalator=Esc(answers))
    lad.now = 1000.0
    lad.rounds_total = 2
    return lad


def stall(lad, step, secs=0.0):
    lad.now = 1000.0 + secs
    return lad.on_stall(step, 6, "goal", "next step")


def at_the_answer(answers=True):
    """A ladder whose reanchor ran at step 10 and whose escalate rung answered at step 13."""
    lad = ladder(answers)
    first = stall(lad, 10)
    assert first.rungs == ("reanchor",), first
    second = stall(lad, 13, 5)
    return lad, second


class AdviceWaitTests(unittest.TestCase):
    def test_the_constant_is_ten_steps_and_the_old_waits_are_unchanged(self):
        self.assertEqual(run_tuning.ADVICE_WAIT_STEPS, 10)
        self.assertEqual((run_tuning.WAIT_STEPS, run_tuning.RUNG_WAIT_SECONDS), (3, 45.0))

    def test_after_an_answer_the_next_rung_waits_ten_steps_whatever_the_clock_says(self):
        lad, second = at_the_answer()
        self.assertEqual(second.rungs, ("escalate", "handback"))
        for step in range(14, 23):
            self.assertEqual(stall(lad, step, 5 + 1000 * (step - 13)).kind, "wait", step)  # a long time passes: the seconds escape does not release it
        out = stall(lad, 23, 20000)
        self.assertEqual((out.kind, out.rungs), ("act", ("split",)))

    def test_a_shell_command_after_the_answer_releases_the_next_rung_at_once(self):
        lad, second = at_the_answer()
        self.assertEqual(stall(lad, 14, 6).kind, "wait")
        lad.shell_runs += 1  # the tracker bumps this after any shell tool call
        out = stall(lad, 15, 7)
        self.assertEqual((out.kind, out.rungs), ("act", ("split",)))

    def test_a_shell_command_run_before_the_answer_does_not_count(self):
        lad = ladder()
        stall(lad, 10)
        lad.shell_runs += 3  # commands before the answer
        stall(lad, 13, 5)
        self.assertEqual(stall(lad, 14, 6).kind, "wait")
        self.assertEqual(stall(lad, 16, 8).kind, "wait")

    def test_an_answer_that_never_came_leaves_the_usual_wait(self):
        lad, second = at_the_answer(answers=False)
        self.assertNotIn("escalate", second.rungs, "the escalator gave nothing")
        # the rung that did run (a skipped escalate does not stop the climb: handback has nothing, split comes) waits 3 calls as before
        self.assertFalse(lad._advice_wait)
        self.assertEqual(stall(lad, 14, 6).kind, "wait")
        self.assertNotEqual(stall(lad, 16, 8).kind, "wait", "3 calls after the last rung, as before")

    def test_other_rungs_keep_three_calls_or_forty_five_seconds(self):
        lad = ladder()
        self.assertEqual(stall(lad, 10).rungs, ("reanchor",))
        self.assertEqual(stall(lad, 11, 1).kind, "wait")
        self.assertEqual(stall(lad, 12, 2).kind, "wait")
        self.assertEqual(stall(lad, 13, 3).kind, "act", "3 calls")
        lad = ladder()
        stall(lad, 10)
        self.assertEqual(stall(lad, 11, 10).kind, "wait")
        self.assertEqual(stall(lad, 11, 46).kind, "act", "45 seconds")

    def test_reset_clears_the_advice_wait_and_the_shell_count(self):
        lad, second = at_the_answer()
        lad.shell_runs = 4
        lad.reset()
        self.assertEqual((lad._advice_wait, lad.shell_runs), (False, 0))

    def test_a_new_round_starts_without_the_advice_wait(self):
        lad, second = at_the_answer()
        lad.begin_round()
        self.assertFalse(lad._advice_wait)
        self.assertEqual(stall(lad, 14, 6).kind, "act", "round 2 begins with its first rung at once")

    def test_a_run_with_a_ceiling_near_its_limit_keeps_the_usual_wait(self):
        lad, second = at_the_answer()
        lad.room = run_tuning.ADVICE_ROOM_STEPS - 1  # the agent sets it each step: steps left before the limit (None: a run with no ceiling)
        out = stall(lad, 14, 6)
        self.assertEqual((out.kind, out.rungs), ("wait", ()), "3 calls after the last rung (13) is step 16")
        self.assertEqual(stall(lad, 16, 8).kind, "act")
        lad, second = at_the_answer()
        lad.room = run_tuning.ADVICE_ROOM_STEPS
        self.assertEqual(stall(lad, 16, 8).kind, "wait", "enough room: the advice wait applies")
        lad, second = at_the_answer()
        lad.room = None
        self.assertEqual(stall(lad, 16, 8).kind, "wait", "no ceiling: it always applies")

    def test_fast_mode_keeps_the_one_call_wait(self):
        lad, second = at_the_answer()
        lad.fast = True  # the limit was raised for the help steps
        out = stall(lad, 14, 6)
        self.assertEqual((out.kind, out.rungs), ("act", ("split",)))


class TrackerCountsShellCalls(unittest.TestCase):
    def tracker(self):
        lad = ladder()
        tr = track.Tracker("goal", 100, track.TrackConfig(stall_steps=50), lambda k, d: None, lad)
        return tr, lad

    def test_any_shell_call_counts_and_nothing_else_does(self):
        tr, lad = self.tracker()
        tr.after_tool_call(ToolCallCtx(1, "read_file", {"path": "a.py"}, "ok", "text"))
        tr.after_tool_call(ToolCallCtx(2, "write_file", {"path": "a.py", "content": "x"}, "ok", "wrote a.py"))
        self.assertEqual(lad.shell_runs, 0)
        # read-only commands (cat, dir) are not progress, so they do not reset the ladder (a command that is progress resets it, like any progress)
        tr.after_tool_call(ToolCallCtx(3, "shell", {"command": "cat a.py"}, "ok", "exit code 0\nok"))
        tr.after_tool_call(ToolCallCtx(4, "shell", {"command": "dir"}, "ok", "exit code 0\na.py"))
        self.assertEqual(lad.shell_runs, 2)
        tr.after_tool_call(ToolCallCtx(5, "shell", {"command": "cat c.py"}, "invalid", "error: bad arguments"))
        self.assertEqual(lad.shell_runs, 2, "a call that never ran is not counted")
        tr.after_tool_call(ToolCallCtx(6, "shell", {"command": "python d.py"}, "ok", "exit code 0\nok"))
        self.assertEqual(lad.shell_runs, 0, "progress (a new command that ran) reset the ladder, which starts the count over")
        tr.after_tool_call(ToolCallCtx(7, "remote_run", {"command": "cat a.py"}, "ok", "exit code 0\nok"))
        self.assertEqual(lad.shell_runs, 1, "a command on the other machine is a command too")


class RunsAtTheirLimit(Stuck):
    """Runs that are stuck near their step limit. A run with a ceiling (a paid or hosted model) has no room for a ten-step wait there, and its first
    help step takes the one-time raise of 6 calls (fast mode): the advice wait is not applied, so it ends exactly as on the build 97 code (status
    and step count pinned from that code; without the room rule such runs ended `budget` where they used to end `stall`). An unmetered run (no
    ceiling) is raised as far as the honest end needs: it waits for the advice, ends a few steps later, and gets through its rounds to the question
    to the person where the build 97 code could run out of limit first."""

    def run_stuck(self, max_steps, stall_steps, unmetered):
        def rule(messages, n):
            if n == 1:
                return plan_set("write the module", "write the notes")
            if n == 2:
                return call("write_file", path="mod.py", content="X = 1" + chr(10))
            (self.root / f"f{n}.py").write_text("SAME" + chr(10))
            return call("read_file", path=f"f{n}.py")  # a new file each time, the same content: nothing new is learned
        model = Model(rule)
        agent = self.build(model, fallback=FakeFallback(["Change the sort key."] * 8), max_steps=max_steps, stall_steps=stall_steps)
        if unmetered:
            agent.unmetered = True
            agent.grow_mode = "on"
        res = self.run_agent(agent)
        rungs = [d.get("rung") for k, d in self.events if k == "help_step" and d.get("status") == "fired"]
        return agent, res, rungs

    CEILING_RUNS = ((10, 3, "budget", 16), (14, 3, "budget", 20), (18, 3, "stall", 23), (22, 4, "stall", 23), (26, 6, "stall", 26))  # build 97 numbers

    def check_ceiling_run(self, max_steps, stall_steps, status, steps):
        agent, res, rungs = self.run_stuck(max_steps, stall_steps, False)
        self.assertEqual((res.status, res.steps), (status, steps))
        self.assertIn("escalate", rungs)
        if status == "stall":
            self.assertIn("ask_user", rungs, "it still gets through its rounds to the question")

    def test_a_run_with_no_ceiling_gets_through_its_rounds_to_the_question(self):
        agent, res, rungs = self.run_stuck(18, 6, True)
        self.assertEqual(res.status, "stall", (res.status, res.final[:200]))  # the build 97 code ran out of limit first (`budget` at step 28)
        self.assertIn("ask_user", rungs)
        self.assertEqual(res.steps, 32)
        self.assertLessEqual(res.steps, agent.max_steps)


def _make(args):
    def test(self):
        self.check_ceiling_run(*args)
    return test


for _args in RunsAtTheirLimit.CEILING_RUNS:  # one test method (one fresh folder) per run
    setattr(RunsAtTheirLimit, "test_a_run_with_a_ceiling_ends_exactly_as_before_limit_%d_stall_%d" % _args[:2], _make(_args))


if __name__ == "__main__":
    unittest.main()
