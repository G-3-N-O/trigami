"""Build 98 (fix 2): a failing throwaway script of the model's own under .scratch is never the run's main failing check.

TinyRegex 1 (1.21.12) ended `stall` with the question "What should I do about t1.py?": t1.py was a smoke script under .scratch, run four times.
Its failures held the run (new edits stopped counting as progress), named the problem, and ran the ladder to its end while 27 of 30 daily help
questions were left. Now `Tracker._is_probe` (build 92: never set aside) is also applied where the run holds, stalls and names its problem:
`_holding()`, `_problem_words()` (and with it `helpsteps.need()`), the "Stuck:" line and the stuck declaration.

What does not change: the probe's streak is still recorded (`_streaks`, `_open_streak`, `_note_failure`), and the end holds and stale checks
(which read the judge's records, never the tracker's streaks) are untouched: test_build98_end_rows.py pins their rows for the earlier runs,
among them PocketLedger 3, whose end hold is on `.scratch\\run_tests.ps1`.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from trigami import track
from trigami.helpsteps import HelpSteps
from trigami.ladder import Ladder, LadderConfig
from trigami.track import ToolCallCtx

from .test_b85_stuck import Clock

BS = chr(92)
PLAN = ["Probe the python environment", "Write the package", "Write the tests"]
PROBE = "python .scratch" + BS + "t1.py 2>&1 | Select-Object -First 40"
REAL = "python checks" + BS + "t_btree.py"
FAIL = "exit code 1" + chr(10) + "Traceback (most recent call last):" + chr(10) + "TypeError: object of type 'int' has no len()"
FAIL_B = "exit code 1" + chr(10) + "Traceback (most recent call last):" + chr(10) + "KeyError: 'x'"


class Coach:
    def coach_on(self, spend=True):
        return True


def tracker():
    clock = Clock()
    lad = Ladder(LadderConfig(research=False, escalation=False, can_switch_mode=False), lambda k, d: None, escalator=Coach())
    tr = track.Tracker("Build a regex engine", 600, track.TrackConfig(stall_steps=6), lambda k, d: None, lad)
    tr.clock = clock
    tr.plan.steps, tr.plan.done = list(PLAN), [False] * len(PLAN)
    return tr, clock, lad


def write(tr, step, path="pkg/mod.py"):
    return tr.after_tool_call(ToolCallCtx(step, "write_file", {"path": path, "content": f"V = {step}" + chr(10)}, "ok", "wrote " + path))


def run(tr, step, cmd, out=FAIL):
    return tr.after_tool_call(ToolCallCtx(step, "shell", {"command": cmd}, "ok", out))


def fail_n(tr, cmd, times, out=FAIL, step0=1):
    """`times` failing runs of `cmd`, a file change in front of each (so each one counts)."""
    step = step0
    for i in range(times):
        write(tr, step, f"pkg/m{i}.py")
        run(tr, step + 1, cmd, out)
        step += 2
    return step


class ProbeIsNotTheMainCheck(unittest.TestCase):
    def test_the_probe_streak_is_still_recorded(self):
        tr, clock, lad = tracker()
        fail_n(tr, PROBE, 3)
        self.assertIn("t1.py", tr._streaks)
        self.assertEqual(tr._open_streak().key, "t1.py", "the open streak still sees the probe (the records are untouched)")
        self.assertEqual(tr._open_streak().n, 3)
        self.assertIsNone(tr._main_streak(), "but it is not the main failing check")

    def test_a_probe_does_not_hold_but_a_real_check_does(self):
        tr, clock, lad = tracker()
        fail_n(tr, PROBE, 3)
        self.assertFalse(tr._holding())
        tr, clock, lad = tracker()
        fail_n(tr, REAL, 2)
        self.assertTrue(tr._holding())
        tr, clock, lad = tracker()
        fail_n(tr, PROBE, 3)
        fail_n(tr, REAL, 2, FAIL_B, step0=20)
        self.assertTrue(tr._holding(), "a real check next to the probe holds as before")

    def test_new_edits_count_as_progress_while_only_a_probe_fails(self):
        tr, clock, lad = tracker()
        step = fail_n(tr, PROBE, 3)
        before = tr._last_progress_step
        write(tr, step, "pkg/new_module.py")
        self.assertEqual(tr._last_progress_step, step, "a new file change is progress (it was only activity before)")
        self.assertGreater(step, before)
        tr, clock, lad = tracker()
        step = fail_n(tr, REAL, 3)
        before = tr._last_progress_step
        write(tr, step, "pkg/new_module.py")
        self.assertEqual(tr._last_progress_step, before, "with a real check failing it is still only activity")
        self.assertEqual(tr._last_activity_step, step)

    def test_the_problem_is_the_main_check_else_the_plan_step_never_the_probe(self):
        tr, clock, lad = tracker()
        fail_n(tr, PROBE, 5)
        words = tr._problem_words()
        self.assertNotIn("t1.py", words)
        self.assertNotIn(".scratch", words)
        self.assertEqual(words, tr.working_text()[:120])
        fail_n(tr, REAL, 2, FAIL_B, step0=30)
        self.assertTrue(tr._problem_words().startswith("t_btree.py"), tr._problem_words())

    def test_the_final_question_names_the_plan_step_or_the_real_check(self):
        tr, clock, lad = tracker()
        fail_n(tr, PROBE, 5)
        agent = SimpleNamespace(ladder=lad, _tracker=tr, provider=SimpleNamespace(cfg=None))
        ask = HelpSteps.need(SimpleNamespace(agent=agent))
        self.assertNotIn("t1.py", ask)
        self.assertNotIn(".scratch", ask)
        self.assertTrue(ask.startswith("What should I do about "), ask)
        fail_n(tr, REAL, 2, FAIL_B, step0=30)
        self.assertIn("t_btree.py", HelpSteps.need(SimpleNamespace(agent=agent)))

    def test_a_probe_that_fails_six_times_does_not_declare_the_run_stuck(self):
        tr, clock, lad = tracker()
        fail_n(tr, PROBE, track.STUCK_FAILS + 2)
        self.assertFalse(tr._climb_due)
        self.assertFalse(tr._stuck_declared)
        self.assertEqual(lad.used, [], "no help step was taken for it")
        tr, clock, lad = tracker()
        fail_n(tr, REAL, track.STUCK_FAILS)
        self.assertTrue(tr._stuck_declared, "a real check still does (the climb is taken at once, so the flag is already used up)")

    def test_the_stuck_line_never_names_a_probe(self):
        tr, clock, lad = tracker()
        fail_n(tr, PROBE, 4)
        fail_n(tr, REAL, 2, FAIL_B, step0=30)
        tr._stuck_declared = False
        lines = []
        tr._emit = lambda kind, data: lines.append(data.get("message", "")) if kind == "warning" else None
        tr._stuck_climb(60)
        self.assertTrue(lines and lines[0].startswith("Stuck: t_btree.py has failed 2 times"), lines)


if __name__ == "__main__":
    unittest.main()
