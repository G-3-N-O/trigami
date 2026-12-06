"""Build 92: the end of run 11 (1.21.6) and two smaller faults.

  * progress (a plan step ticked, a check that passes) ends the help the step limit forced; the stall by the forced help says why it was
    forced, never "the step limit was reached" before the limit;
  * the model's own probe script under .scratch is never set aside (a real check still is);
  * the early web search shows the Wisdom lesson it found instead of dropping it.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from trigami import track
from trigami.ladder import Ladder, LadderConfig
from trigami.track import ToolCallCtx

from .test_b85_stuck import Clock

PLAN = ["write the parser", "write the planner", "write the executor"]
LIMIT_WORDS = "the step limit was reached"
REASON = "the step limit is near and nothing new was shown"


class Coach:
    def coach_on(self, spend=True):
        return True


def tracker(done=(0,)):
    clock = Clock()
    lad = Ladder(LadderConfig(research=False, escalation=False, can_switch_mode=False), lambda k, d: None, escalator=Coach())
    tr = track.Tracker("Build a SQL engine", 600, track.TrackConfig(stall_steps=6), lambda k, d: None, lad)
    tr.clock = clock
    tr.plan.steps, tr.plan.done = list(PLAN), [i in done for i in range(len(PLAN))]
    return tr, clock, lad


def ctx(step, name="read_file", args=None, text=None, status="ok"):
    return ToolCallCtx(step, name, args or {"path": f"f{step}.py"}, status, text or f"text {step}")


class ForcedHelpTests(unittest.TestCase):
    def test_a_plan_tick_ends_the_forced_help(self):
        tr, clock, lad = tracker()
        tr.force_help(599, REASON)
        self.assertTrue(tr.help_to_the_end)
        clock.t += 100
        tr.plan.done[1] = True
        tr.plan.progressed = True
        tr.after_tool_call(ctx(601))
        self.assertFalse(tr.help_to_the_end)
        self.assertEqual(tr._force_reason, "")
        self.assertEqual(tr._no_progress_reason(clock(), 602), "", "a fresh clock: nothing is stuck right after progress")

    def test_a_passing_check_ends_the_forced_help(self):
        tr, clock, lad = tracker()
        tr.force_help(599, REASON)
        clock.t += 100
        tr.after_tool_call(ctx(600, "shell", {"command": "python -m pytest -q"}, "exit code 1\nFAILED test_a.py::t - AssertionError"))
        clock.t += 100
        tr.after_tool_call(ctx(601, "shell", {"command": "python -m pytest -q"}, "exit code 0\n12 passed"))
        self.assertFalse(tr.help_to_the_end)
        self.assertEqual(tr._force_reason, "")
        self.assertEqual(tr._no_progress_reason(clock(), 602), "")

    def test_the_forced_stall_names_the_reason_it_was_forced(self):
        tr, clock, lad = tracker()
        tr.force_help(599, REASON)
        self.assertEqual(tr._no_progress_reason(clock(), 600), REASON)
        self.assertNotIn(LIMIT_WORDS, tr._no_progress_reason(clock(), 600))
        tr.help_to_the_end, tr._force_reason = True, ""
        self.assertEqual(tr._no_progress_reason(clock(), 600), LIMIT_WORDS, "an unexplained force keeps the old words")


class ProbeTests(unittest.TestCase):
    @staticmethod
    def streak(tr, key, cmd):
        st = track._Streak()
        st.key, st.cmd, st.full_cmd, st.n, st.seq = key, cmd, cmd, track.STUCK_FAILS, 1
        tr._streaks[key] = st
        tr._tried.add(key)
        return st

    def test_a_probe_under_scratch_is_never_set_aside_but_a_real_check_is(self):
        for cmd in ("python .scratch" + chr(92) + "smoke.py", "python .scratch/dbg11.py"):
            tr, clock, lad = tracker()
            st = self.streak(tr, "smoke.py", cmd)
            self.assertFalse(tr._can_aside(st), cmd)
            self.assertIsNone(tr.aside_open(1))
            self.assertEqual((tr._aside, tr.unsolved), ({}, []))
        tr, clock, lad = tracker()
        st = self.streak(tr, "t_btree.py", "python checks" + chr(92) + "t_btree.py")
        self.assertTrue(tr._can_aside(st))
        self.assertIsNotNone(tr.aside_open(1))
        self.assertEqual([u["key"] for u in tr.unsolved], ["t_btree.py"])

    def test_only_the_script_counts_not_a_mention_of_scratch(self):
        for cmd in ("python grade.py > .scratch/out.txt", "python -m pytest tests --basetemp=.scratch/pt", "python foo.scratch/t.py"):
            self.assertFalse(track.Tracker._is_probe(SimpleNamespace(cmd=cmd, full_cmd=cmd)), cmd)
        for cmd in ("python E:" + chr(92) + "proj" + chr(92) + ".scratch" + chr(92) + "dbg11.py", 'python ".scratch/smoke.py" 5'):
            self.assertTrue(track.Tracker._is_probe(SimpleNamespace(cmd=cmd, full_cmd=cmd)), cmd)


class HonestEndTests(unittest.TestCase):
    def test_progress_clears_an_earlier_honest_end(self):
        tr, clock, lad = tracker()
        tr.honest_end = True  # an earlier help episode reached the ask-the-person rung
        clock.t += 100
        tr.plan.done[1] = True
        tr.plan.progressed = True
        tr.after_tool_call(ctx(10))
        self.assertFalse(tr.honest_end)


class CompactLabelTests(unittest.TestCase):
    def test_a_goal_that_quotes_the_summary_label_is_not_taken_as_the_summary(self):
        goal = "Do the task.\n\n@notes.md:\nquoted " + track.SUMMARY_LABEL + " inside a file"
        msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": goal}]
        for i in range(8):
            msgs += [{"role": "assistant", "content": f"a{i}"}, {"role": "user", "content": f"u{i}"}]
        seen = []
        out = track.compact_messages(msgs, goal, 1, lambda cut: seen.append(cut) or "SUM")
        self.assertIsNotNone(out)
        self.assertFalse(any(goal[:20] in str(m.get("content")) for m in seen[0]), "the goal is not fed to the summarizer")
        head = out[0][1]["content"]
        self.assertTrue(head.startswith(goal))
        self.assertEqual(head.count(track.SUMMARY_LABEL), 2, "the one quoted in the goal and the real one")
        self.assertTrue(head.endswith(track.SUMMARY_LABEL + "\nSUM"))


class EarlySearchTests(unittest.TestCase):
    def test_a_wisdom_lesson_is_shown_as_the_nudge_in_the_wisdom_rung_words(self):
        lad = Ladder(LadderConfig(research=True, escalation=False, can_switch_mode=False), lambda k, d: None)
        lad.search_fn = lambda **kw: self.fail("no search when a lesson fits")
        lad.wisdom_lookup = lambda: "Lesson: split the node before inserting."
        text = lad.early_search("second_failure", at_step=5)
        self.assertEqual(text, lad.WISDOM_NUDGE + "Lesson: split the node before inserting.")
        self.assertFalse(lad.early_made, "no search was made")
        self.assertIn("advice only", text)

    def test_no_lesson_keeps_the_search(self):
        lad = Ladder(LadderConfig(research=True, escalation=False, can_switch_mode=False), lambda k, d: None)
        lad.search_fn = lambda **kw: type("R", (), {"query": "", "text": ""})()
        lad.wisdom_lookup = lambda: ""
        self.assertEqual(lad.early_search("second_failure", at_step=5), "")
