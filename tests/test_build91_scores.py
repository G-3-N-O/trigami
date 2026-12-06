"""Build 91: two rare harness notes about a scored check (grade.py with a pass rate): the task's percent target is met, and the score fell
since the check's last run after a file changed. Pure Tracker tests: no model, no network."""

import unittest

from trigami.track import ToolCallCtx, Tracker

TASK = "Build MiniSQL. Keep running python grade.py 520 7 and fix mismatches until at least 98% pass."
GRADE = "python grade.py 520 7 > .scratch/g1.txt 2>&1; Get-Content .scratch/g1.txt"
OTHER = "python check_speed.py 100"


def out(pct):
    return f"exit code 0\nmatched {round(536 * pct / 100)}/536 = {pct:g}%\n"


class Run:
    def __init__(self, task=TASK):
        self.tr = Tracker(task, 200, ladder=None, emit=lambda k, d: None)
        self.step = 0

    def call(self, name, args, text):
        self.step += 1
        res = self.tr.after_tool_call(ToolCallCtx(self.step, name, args, "ok", text))
        return res.nudge or ""

    def edit(self, path="exec_.py"):
        return self.call("edit_file", {"path": path, "old_text": "a", "new_text": "b"}, "edited " + path)

    def grade(self, pct, cmd=GRADE):
        return self.call("shell", {"command": cmd}, out(pct))


MINISQL = ("Build \"MiniSQL\". 5. A grader script, grade.py, that generates at least 500 random queries over random tables, runs each "
           "one on MiniSQL and on Python's built-in sqlite3, and compares the results. 6. A speed test: insert 100,000 rows, then look up "
           "1,000 of them by an indexed column. Keep running grade.py and fixing mismatches until at least 98% pass.")


def grader_out(cases, passed):
    return (f"exit code 0\nseed            : 3\ncases           : {cases}\npassed          : {passed}\n"
            f"pass rate       : {100 * passed / cases:.2f}%\n")


class RealTask(unittest.TestCase):
    """The fixed MiniSQL task states two sizes (500 queries, 100,000 rows): the grader run needs the smaller one, not the speed test's."""

    def test_full_size_run_gets_the_note(self):
        r = Run(MINISQL)
        r.edit()
        note = r.call("shell", {"command": "python grade.py 3 600 2>&1 | Select-Object -Last 6"}, grader_out(600, 593))
        self.assertIn("target of 98% is met", note)

    def test_small_run_gets_none(self):
        r = Run(MINISQL)
        r.edit()
        note = r.call("shell", {"command": "python grade.py 1 40"}, grader_out(40, 40))
        self.assertNotIn("is met", note)


class TargetMet(unittest.TestCase):
    def test_fires_once(self):
        r = Run()
        r.edit()
        note = r.grade(98.5)
        self.assertIn("grade.py shows 98.5%; the task's target of 98% is met", note)
        self.assertIn("Harness note", note)
        r.edit()
        self.assertNotIn("is met", r.grade(98.9))

    def test_again_after_a_drop_and_return(self):
        r = Run()
        r.edit()
        r.grade(98.5)
        r.edit()
        r.grade(90)
        r.edit()
        self.assertIn("is met", r.grade(99))

    def test_not_when_the_target_is_unstated(self):
        r = Run("Build MiniSQL and run python grade.py until it passes.")
        r.edit()
        self.assertNotIn("is met", r.grade(100))

    def test_not_while_another_scored_check_is_below_target(self):
        r = Run("Build MiniSQL. Keep running grade.py and check_speed.py until at least 98% pass.")
        r.edit()
        r.grade(90, OTHER)
        r.edit()
        self.assertNotIn("is met", r.grade(99))


class TargetMetSize(unittest.TestCase):
    SIZED = "Build MiniSQL with a grade.py that runs at least 500 random queries. Keep running it until at least 98% pass."

    def test_a_small_run_at_100_sends_no_note(self):
        r = Run(self.SIZED)
        r.edit()
        self.assertNotIn("is met", r.grade(100, "python grade.py 1 40"))

    def test_a_full_size_run_sends_it(self):
        r = Run(self.SIZED)
        r.edit()
        self.assertIn("is met", r.grade(99, "python grade.py 600"))


class ScoreFell(unittest.TestCase):
    def test_names_the_edited_path(self):
        r = Run()
        r.edit("a.py")
        r.grade(97.5)
        r.edit("b.py")
        r.edit("c.py")
        note = r.grade(95.0)
        self.assertIn("grade.py fell from 97.5% to 95% since its last run", note)
        self.assertIn("b.py, c.py", note)
        self.assertNotIn("a.py", note)
        self.assertIn("Undo that change", note)

    def test_fall_from_above_target(self):
        r = Run()
        r.edit()
        r.grade(99)
        r.edit("exec_.py")
        self.assertIn("fell from 99% to 97%", r.grade(97))

    def test_shell_edit_only(self):
        r = Run()
        r.edit()
        r.grade(97.5)
        r.call("shell", {"command": "sed -i s/a/b/ exec_.py"}, "exit code 0\n")
        self.assertIn("Changed since then: a command that edited files", r.grade(95))

    def test_no_note_when_no_file_changed(self):
        r = Run()
        r.edit()
        r.grade(97.5)
        self.assertNotIn("fell", r.grade(95))

    def test_no_note_within_the_noise_margin(self):
        r = Run()
        r.edit()
        r.grade(97.5)
        r.edit()
        self.assertNotIn("fell", r.grade(97.45))

    def test_a_rise_has_no_fall_note(self):
        r = Run()
        r.edit()
        r.grade(95)
        r.edit()
        self.assertNotIn("fell", r.grade(97.5))


if __name__ == "__main__":
    unittest.main()


class SizePerUnit(unittest.TestCase):
    """Build 91 review: the run meets a stated size in that size's own unit."""

    def test_a_number_of_another_unit_does_not_count(self):
        task = "Keep running grade.py until at least 98% pass. The grader runs at least 500 queries; the speed test inserts at least 1,000 rows."
        r = Run(task)
        r.edit()
        note = r.call("shell", {"command": "python grade.py"}, "exit code 0\nloaded 1,000 rows\nmatched 99 of 100 queries = 99%\n")
        self.assertIn("is met", note)  # 1,000 rows meets the rows size: one stated size is met in its own unit
        r2 = Run(task)
        r2.edit()
        note2 = r2.call("shell", {"command": "python grade.py"}, "exit code 0\nmatched 99 of 100 queries = 99%\n")
        self.assertNotIn("is met", note2)
