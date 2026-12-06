"""Build 87: a score that stops rising is "stuck" (the MiniSQL 4 run sat at 97.57% with exit code 0 and was never helped).

A check that exits 0 but prints a pass rate below the task's target counts as a failing run, keyed on the whole command. A rising
score is progress; a falling or equal one is not. Three runs with file changes between and no better score start the help steps
(SCORE_STUCK_RUNS); ordinary failures still need STUCK_FAILS. Pure Tracker tests: no model, no network.
"""

import unittest

from trigami import track
from trigami.ladder import Ladder, LadderConfig, SearchOutcome
from trigami.track import ToolCallCtx, Tracker

TASK = "Build MiniSQL. Keep running python grade.py 520 7 and fix mismatches until at least 98% pass."
GRADE = "python grade.py 520 7 > .scratch" + chr(92) + "g1.txt 2>&1; Get-Content .scratch" + chr(92) + "g1.txt"
RESULT = "1. Fix" + chr(10) + "   https://example.test/x" + chr(10) + "   hint"
GRADE500 = "python grade.py 500"
FAILS_BY = "failures by kind: NOT with NULL (3), LIKE (2)"


def out(pct, extra=""):
    ok = round(536 * pct / 100)
    return f"exit code 0\nmatched {ok}/536 = {pct:g}%\n{extra}"


class Run:
    """A tracker with a real ladder (a stub search) and a step counter."""

    def __init__(self, task=TASK, ladder=True):
        self.events = []
        lad = Ladder(LadderConfig(research=True), emit=lambda k, d: self.events.append((k, d))) if ladder else None
        self.searches = []
        if lad is not None:
            lad.search_fn = lambda **kw: (self.searches.append(kw), SearchOutcome(text=RESULT, query="sql null"))[1]
        self.tr = Tracker(task, 200, ladder=lad, emit=lambda k, d: self.events.append((k, d)))
        self.step = 0
        self.edits = 0

    def call(self, name, args, text):
        self.step += 1
        return self.tr.after_tool_call(ToolCallCtx(self.step, name, args, "ok", text))

    def edit(self):
        self.edits += 1
        self.call("edit_file", {"path": "exec_.py", "old_text": str(self.edits), "new_text": str(self.edits + 1)}, "edited exec_.py")

    def grade(self, pct, cmd=GRADE, extra=""):
        return self.call("shell", {"command": cmd}, out(pct, extra))

    def streak(self, cmd=GRADE):
        return self.tr._streaks.get(self.tr._score_key(cmd))


class PlateauTests(unittest.TestCase):
    def test_a_clean_exit_with_a_score_below_the_target_is_a_failing_run(self):
        r = Run()
        r.edit()
        r.grade(97.57)
        st = r.streak()
        self.assertIsNotNone(st)
        self.assertEqual(st.n, 1)
        self.assertIn("grade.py stays at 97.57% (target 98%)", st.err)

    def test_three_flat_runs_with_edits_between_are_stuck_and_start_the_help(self):
        r = Run()
        for _ in range(3):
            r.edit()
            r.grade(97.57, extra=FAILS_BY)
        self.assertTrue(r.tr._stuck_declared, "stuck after SCORE_STUCK_RUNS flat runs")
        self.assertEqual(track.SCORE_STUCK_RUNS, 3)
        lines = [d["line"] for k, d in r.events if k == "help_step"]
        self.assertTrue(any(ln.startswith("Searched the web") for ln in lines), lines)
        warn = [d["message"] for k, d in r.events if k == "warning" and "Stuck" in d.get("message", "")]
        self.assertTrue(any("grade.py stays at 97.57% (target 98%)" in m for m in warn), warn)

    def test_the_stuck_problem_names_the_failing_classes_not_the_pasted_output(self):
        r = Run()
        for _ in range(3):
            r.edit()
            r.grade(97.57, extra=FAILS_BY)
        err = r.tr.stuck_error()
        self.assertIn("grade.py stays at 97.57% (target 98%)", err)
        self.assertIn("failing: NOT with NULL (3), LIKE (2)", err)
        self.assertNotIn("matched 523/536", err)
        self.assertEqual(r.tr.scored_problem(), "NOT with NULL (3), LIKE (2)")

    def test_two_flat_runs_are_not_stuck_yet(self):
        r = Run()
        for _ in range(2):
            r.edit()
            r.grade(97.57)
        self.assertFalse(r.tr._stuck_declared)

    def test_a_rising_score_is_progress_and_never_stuck(self):
        r = Run()
        for pct in (93.0, 93.6, 94.6, 96.1, 96.3, 97.0, 97.5):
            r.edit()
            r.grade(pct)
            self.assertFalse(r.tr._stuck_declared, pct)
        self.assertEqual(r.streak().n, 1, "every better score starts the count again")

    def test_a_falling_score_does_not_reset_the_count(self):
        r = Run()
        for pct in (93.47, 93.47, 77.24):
            r.edit()
            r.grade(pct)
        self.assertEqual(r.streak().n, 3, "the fall counted as one more run without improvement")
        self.assertTrue(r.tr._stuck_declared)

    def test_the_old_high_is_not_progress_when_it_comes_back(self):
        r = Run()
        for pct in (97.57, 90.0, 97.57):
            r.edit()
            r.grade(pct)
        self.assertEqual(r.streak().n, 3)

    def test_a_rise_after_a_fall_starts_over(self):
        r = Run()
        for pct in (93.47, 93.47, 77.24, 97.57):
            r.edit()
            r.grade(pct)
        self.assertEqual(r.streak().n, 1)
        self.assertFalse(r.tr._stuck_declared)

    def test_a_rerun_with_nothing_changed_adds_nothing(self):
        r = Run()
        r.edit()
        for _ in range(4):
            r.grade(97.57)
        self.assertEqual(r.streak().n, 1)

    def test_different_commands_are_different_measures(self):
        r = Run()
        for i in range(2):
            r.edit()
            r.grade(93.0, cmd=GRADE500)
            r.edit()
            r.grade(97.57, cmd=GRADE)
        a, b = r.streak(GRADE500), r.streak(GRADE)
        self.assertEqual((a.n, b.n), (2, 2))
        self.assertNotEqual(r.tr._score_key(GRADE500), r.tr._score_key(GRADE))
        self.assertFalse(r.tr._stuck_declared, "neither measure alone reached three runs")

    def test_the_output_file_name_does_not_make_a_new_measure(self):
        r = Run()
        for i in range(3):
            r.edit()
            r.grade(97.57, cmd=f"python grade.py 520 7 > .scratch{chr(92)}g{i}.txt 2>&1")
        self.assertEqual(len(r.tr._streaks), 1)
        self.assertTrue(r.tr._stuck_declared)

    def test_reaching_the_target_ends_the_streak_like_a_pass(self):
        r = Run()
        for _ in range(2):
            r.edit()
            r.grade(97.57)
        self.assertIsNotNone(r.streak())
        r.edit()
        r.grade(98.1)
        self.assertIsNone(r.streak())
        self.assertFalse(r.tr._stuck_declared)

    def test_with_no_percent_target_a_score_below_100_counts(self):
        r = Run(task="Make grade.py pass on every query.")
        r.edit()
        r.grade(99.0)
        self.assertEqual(r.streak().n, 1)
        self.assertIn("(target 100%)", r.streak().err)
        r.edit()
        r.grade(100.0)
        self.assertIsNone(r.streak())

    def test_with_no_percent_target_accuracy_or_benchmark_output_is_not_a_failing_check(self):
        r = Run(task="Build a classifier and report how well it does.")
        r.edit()
        r.call("shell", {"command": "python model.py"}, "exit code 0\naccuracy: 91.2% correct")
        r.call("shell", {"command": "python bench.py"}, "exit code 0\nsuccess rate 80% ok")
        self.assertEqual(r.tr._streaks, {})
        r.call("shell", {"command": "python verify.py"}, "exit code 0\nmatched 91.2% of cases")
        self.assertEqual(len(r.tr._streaks), 1, "a script that looks like a check still counts")

    def test_a_stated_target_counts_for_any_script_name(self):
        r = Run()
        r.edit()
        r.call("shell", {"command": "python compare.py"}, out(97.0))
        self.assertEqual(len(r.tr._streaks), 1)

    def test_a_tiny_rise_is_flat_and_cannot_defeat_the_reset_cap(self):
        r = Run()
        for i in range(12):
            r.edit()
            r.grade(93.0 + 0.01 * i)
        self.assertEqual(r.streak().n, 12, "wiggles below 0.1 points never start the count again")
        self.assertTrue(r.tr._stuck_declared)

    def test_a_rise_of_one_tenth_is_progress_and_one_more_case_in_a_big_run_too(self):
        r = Run()
        r.edit()
        r.grade(93.0)
        r.edit()
        r.grade(93.1)
        self.assertEqual(r.streak().n, 1)
        self.assertEqual(track._min_rise("matched 5000 of 100000"), 0.0005)
        self.assertEqual(track._min_rise("no fraction"), track.SCORE_MIN_RISE)

    def test_a_failing_exit_code_is_still_an_ordinary_failure(self):
        r = Run()
        r.edit()
        r.call("shell", {"command": GRADE}, "exit code 1\nTraceback (most recent call last):\nValueError: boom")
        self.assertIsNone(r.streak())
        self.assertIsNotNone(r.tr._streaks.get(r.tr._streak_key(GRADE)))

    def test_a_progress_bar_or_coverage_line_is_not_a_score(self):
        r = Run()
        r.edit()
        r.call("shell", {"command": "python run_all.py"}, "exit code 0\n 45%|####      | 9/20\ncoverage 60%\n")
        self.assertEqual(r.tr._streaks, {})

    def test_ordinary_failures_still_need_six(self):
        r = Run()
        cmd = "python checks" + chr(92) + "t_btree.py"  # build 98: not under .scratch (a failing probe never declares the run stuck)
        fail = "exit code 1\nTraceback (most recent call last):\nAssertionError: node missing"
        for i in range(5):
            r.edit()
            r.call("shell", {"command": cmd}, fail)
            self.assertFalse(r.tr._stuck_declared, i)
        r.edit()
        r.call("shell", {"command": cmd}, fail)
        self.assertTrue(r.tr._stuck_declared)
        self.assertEqual(track.STUCK_FAILS, 6)


class ScoreKey(unittest.TestCase):
    """The key of a scored check: the script and its own arguments, not the output file a run writes to (the replay of the real run)."""

    REAL = (r'cd "C:\Users\x y\MiniSQL 4"; python grade.py 520 7 > "C:\Users\x y\ws\.scratch\{n}.txt" 2>&1; '
            r'Get-Content "C:\Users\x y\ws\.scratch\{n}.txt" | Select-String -Pattern ' + "'PASS|FAIL'")

    def test_runs_that_differ_only_in_their_output_file_are_one_key(self):
        keys = {Tracker._score_key(self.REAL.format(n=n)) for n in ("g10", "g11", "g12", "gfinal", "g13")}
        self.assertEqual(keys, {"score:grade.py 520 7"})

    def test_other_arguments_are_another_measure(self):
        a = Tracker._score_key(self.REAL.format(n="g1"))
        b = Tracker._score_key(r'cd "C:\w"; python grade.py 500 > .scratch\g2.txt 2>&1; Get-Content .scratch\g2.txt -Tail 6')
        self.assertEqual(b, "score:grade.py 500")
        self.assertNotEqual(a, b)

    def test_the_audit_forms(self):
        key = Tracker._score_key
        self.assertEqual(key("python grade.py 500 2>&1 | Select-Object -Last 14"), "score:grade.py 500")
        self.assertEqual(key("cd MiniSQL; python grade.py 1 150 2>&1 | Select-Object -Last 16"), "score:grade.py 1 150")
        self.assertEqual(key("python grade.py 520 7 >> out.txt 2>&1 && echo done"), "score:grade.py 520 7")
        self.assertEqual(key("python  Grade.PY   520\n7"), "score:grade.py 520")  # a newline ends the statement
        self.assertEqual(key(r'python "C:\my dir\Grade.py" --n 5 > "a b.txt"'), "score:grade.py --n 5")

    def test_a_command_with_no_script_is_keyed_on_its_first_statement(self):
        self.assertEqual(Tracker._score_key("pytest -q tests 2>&1 | Select-Object -Last 3"), "score:pytest -q tests")


if __name__ == "__main__":
    unittest.main()
