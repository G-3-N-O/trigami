"""Build 87: a stated numeric target of the task (a pass rate, a run size) is read from the task and checked against what the
shell actually printed. Pure helper tests first, then the gate."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from trigami.gate import Gate
from trigami.evidence import Target, numeric_targets, score_of, size_of, target_short

MINISQL_TASK = (
    'Build "MiniSQL": a SQL database engine in pure Python.\n\nRequirements:\n'
    "5. A grader script, grade.py, that generates at least 500 random queries over random tables, runs each one on MiniSQL and on "
    "Python's built-in sqlite3, and compares the results. It prints the pass count and saves every mismatch to mismatches.txt.\n"
    "6. A speed test: insert 100,000 rows, then look up 1,000 of them by an indexed column. Report both times.\n\n"
    "Work in this project's folder. Keep running grade.py and fixing mismatches until at least 98% pass. Do not weaken the grader "
    "to get there. When finished, write REPORT.md with the final pass rate, the speed numbers.")


def kinds(task: str) -> list[tuple]:
    return [(t.kind, t.value, t.unit) for t in numeric_targets(task)]


class TargetExtraction(unittest.TestCase):
    def test_minisql_task(self):
        self.assertEqual(kinds(MINISQL_TASK), [("percent", 98.0, "%"), ("size", 100000.0, "rows")])
        self.assertEqual(numeric_targets(MINISQL_TASK)[0].text, "at least 98%")

    def test_percent_phrasings(self):
        for phrase in ("Keep going until at least 98% of the tests pass.", "The grader must show >= 98% passing.",
                       "Make 98% or more of the cases pass.", "Fix things until 98% pass.", "Pass rate: minimum 98%.",
                       "Reach 98% correct.", "Accuracy of no less than 98% on the sample."):
            self.assertEqual(kinds(phrase), [("percent", 98.0, "%")], phrase)

    def test_percent_with_decimals(self):
        self.assertEqual(kinds("The checker must pass at least 99.5% of cases."), [("percent", 99.5, "%")])

    def test_percent_false_positives(self):
        for phrase in ("98% of users are in the US, so default to English.", "Round the tax to 98%.",
                       "Show a progress bar up to 100%.", "Coverage of at least 80% is nice.", "Use 50% opacity.",
                       "Keep fixing until the tests pass.", "Reach 98% of the way to the door."):
            self.assertEqual(kinds(phrase), [], phrase)

    def test_size_phrasings(self):
        self.assertEqual(kinds("Run a speed test with 100,000 rows."), [("size", 100000.0, "rows")])
        self.assertEqual(kinds("Benchmark 100k records."), [("size", 100000.0, "records")])
        self.assertEqual(kinds("Stress test it with 1_000_000 items."), [("size", 1000000.0, "items")])
        self.assertEqual(kinds("Time a load of 5,000 queries."), [("size", 5000.0, "queries")])

    def test_size_false_positives(self):
        for phrase in ("A table with 100,000 rows is stored on disk.", "Run the tests on 500 rows.", "Insert 3 rows and test.",
                       "Speed test: look up 1,000 of them.", "Write 5000 words."):
            self.assertEqual(kinds(phrase), [], phrase)

    def test_biggest_size_per_unit(self):
        self.assertEqual(kinds("Speed test: insert 100,000 rows, then look up 2,000 rows."), [("size", 100000.0, "rows")])

    def test_no_targets(self):
        self.assertEqual(kinds(""), [])
        self.assertEqual(kinds("Write a hello world script."), [])


class ScoreOf(unittest.TestCase):
    def test_real_grade_outputs(self):
        root = Path("C:/tmp/trigami-scratch/b87/work/minisql4/.scratch")
        if not (root / "g14.txt").exists():
            self.skipTest("evidence folder not on this machine")
        want = {"g.txt": 93.41, "g14.txt": 97.57, "g13.txt": 77.24, "g7.txt": 96.32}
        for name, pct in want.items():
            got = score_of((root / name).read_text(encoding="utf-16"))
            self.assertEqual(got, pct, name)

    def test_formats(self):
        self.assertEqual(score_of("queries run: 536   matched: 523   (97.57%)"), 97.57)
        self.assertAlmostEqual(score_of("523/536 matched = 97.57%"), 97.57)
        self.assertAlmostEqual(score_of("PASS 523 of 536"), 97.5746, places=3)
        self.assertAlmostEqual(score_of("523 of 536 passed"), 97.5746, places=3)
        self.assertAlmostEqual(score_of("passed: 523/536"), 97.5746, places=3)
        self.assertEqual(score_of("Pass rate: 98.2%"), 98.2)
        self.assertEqual(score_of("97.5% passed, 2.5% failed"), 97.5)

    def test_pytest_progress_brackets_and_wider_not_a_score_words(self):
        for text in ("tests/test_a.py .....  [ 98%]", "total passed 98%", "processed 98% matched", "fetched 98% ok", "done: 98% passed",
                     "523/536 files", "cov 98% passed"):
            self.assertIsNone(score_of(text), text)
        self.assertEqual(score_of("queries run: 536   matched: 501   (93.47%)"), 93.47)
        self.assertEqual(score_of("tests/test_a.py ..  [ 98%]\n501 matched (93.47%)"), 93.47)

    def test_a_fraction_needs_a_pass_word(self):
        self.assertIsNone(score_of("rows 523/536"))
        self.assertAlmostEqual(score_of("matched 523/536"), 97.5746, places=3)

    def test_last_line_wins(self):
        self.assertEqual(score_of("passed 50.0%\nmore text\npassed 90.5%\nsummary"), 90.5)

    def test_no_pass_word_is_none(self):
        for text in ("", "Downloading 45%|#### | 9/20", "Coverage 83%", "CPU 98%", "done in 3.2s", "523/536 files copied",
                     "dates 2026/11 of 12", "FAIL [select] SELECT x LIKE 'ok%'"):
            self.assertIsNone(score_of(text), text)

    def test_progress_bar_with_pass_word_ignored(self):
        self.assertIsNone(score_of("tests passed  45%|####      | 9/20"))

    def test_none_for_not_text(self):
        self.assertIsNone(score_of(None))  # type: ignore[arg-type]


class SizeOf(unittest.TestCase):
    def test_formats(self):
        self.assertEqual(size_of("inserted 20,000 rows in 3.2 s", "rows"), 20000)
        self.assertEqual(size_of("rows: 20000", "rows"), 20000)
        self.assertEqual(size_of("rows=2000", "rows"), 2000)
        self.assertEqual(size_of("python speed.py --rows 100000", "rows"), 100000)
        self.assertEqual(size_of("python speed.py --rows=100_000", "rows"), 100000)
        self.assertEqual(size_of("100k rows", "rows"), 100000)
        self.assertEqual(size_of("python speed.py 5000", "rows"), 5000)
        self.assertEqual(size_of("inserted 1 row", "rows"), 1)

    def test_largest_wins(self):
        self.assertEqual(size_of("5,000 rows\n20,000 rows\n800 rows", "rows"), 20000)

    def test_none(self):
        self.assertIsNone(size_of("all fine", "rows"))
        self.assertIsNone(size_of("", "rows"))
        self.assertIsNone(size_of("inserted 100 queries", "rows"))

    def test_throughput_is_not_a_size(self):
        self.assertIsNone(size_of("50,000 rows/s", "rows"))
        self.assertIsNone(size_of("50000 rows per second", "rows"))

    def test_other_unit(self):
        self.assertEqual(size_of("12,345 records written", "records"), 12345)
        self.assertEqual(size_of("--queries 7000", "queries"), 7000)


class Short(unittest.TestCase):
    def test_unrounded(self):
        t = Target("percent", 98.0, "%", "at least 98%")
        self.assertTrue(target_short(t, 97.57))
        self.assertTrue(target_short(t, 97.9999))
        self.assertFalse(target_short(t, 98.0))
        self.assertFalse(target_short(t, 98.1))

    def test_size(self):
        t = Target("size", 100000, "rows", "100,000 rows")
        self.assertTrue(target_short(t, 5000))
        self.assertFalse(target_short(t, 100000))


GRADE_97 = "exit code 0\nqueries run: 536   matched: 523   (97.57%)\nfailures by kind: {'select': 10}\n"
GRADE_98 = "exit code 0\nqueries run: 536   matched: 528   (98.51%)\nfailures by kind: {'select': 8}\n"
STEP6 = "Run grade.py, fix mismatches to >=98%, run speed test, write REPORT.md"
SPEED_TASK = "A speed test: insert 100,000 rows, then look up 1,000 of them. Report both times."


class GateTargets(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.gate = Gate(Path(self._tmp.name))
        self.gate.set_task(MINISQL_TASK)

    def plan(self, *steps, done=None):
        self.gate.plan_changed(list(steps), list(done or [False] * len(steps)), "set")

    def shell(self, command, text):
        self.gate.on_result("shell", {"command": command}, "ok", text)

    def speed(self, rows):
        self.shell(f"python speed.py {rows}", f"exit code 0\ninserted {rows:,} rows in 1.2 s\nlookup of 1,000 keys: 0.01 s\n")

    def test_minisql_tick_refused_with_the_message(self):
        self.plan("Write the engine", STEP6, done=[True, False])
        self.shell('cd "C:\\x\\MiniSQL 4"; python grade.py 520 7 > .scratch\\g14.txt; Select-String matched .scratch\\g14.txt', GRADE_97)
        self.speed(100000)
        why = self.gate.check_done(2, STEP6)
        self.assertIn("Target not met: grade.py shows 97.57%; the task asks at least 98%.", why)
        self.assertTrue(why.startswith("error: step 2 cannot be marked done yet"), why)

    def test_target_problem_tuple(self):
        self.shell("python grade.py 520 7", GRADE_97)
        kind, text, observed = self.gate.target_problem(MINISQL_TASK)
        self.assertEqual((kind, observed), ("target_short", 97.57))
        self.assertEqual(text, "Target not met: grade.py shows 97.57%; the task asks at least 98%. "
                               "Keep fixing the mismatches and run it again.")
        self.assertEqual(self.gate.last_score(), 97.57)

    def test_98_percent_passes(self):
        self.plan("Write the engine", "Measure the pass rate (98%) and the speed at full size", done=[True, False])
        self.shell("python grade.py 520 7", GRADE_98)
        self.speed(100000)
        self.assertIsNone(self.gate.target_problem())
        self.assertIsNone(self.gate.check_done(2, "Measure the pass rate (98%) and the speed at full size"))

    def test_newest_score_counts_not_the_best(self):
        self.shell("python grade.py 520 7", GRADE_98)
        self.shell("python grade.py 520 7", GRADE_97)
        self.assertEqual(self.gate.target_problem()[0], "target_short")
        self.shell("python grade.py 520 7", GRADE_98)
        self.speed(100000)
        self.assertIsNone(self.gate.target_problem())

    def test_task_without_a_target_is_unchanged(self):
        self.gate.set_task("Write a hello world script and run it.")
        self.plan("Write hello.py", "Run it")
        self.shell("python grade.py", GRADE_97)
        self.assertIsNone(self.gate.target_problem())
        self.assertEqual(self.gate.last_score(), 97.57)
        self.gate.on_result("write_file", {"path": "hello.py"}, "ok", "wrote")
        (Path(self._tmp.name) / "hello.py").write_text("print(1)")
        self.assertIsNone(self.gate.check_done(1, "Write hello.py"))

    def test_no_task_set_is_unchanged(self):
        gate = Gate(Path(self._tmp.name))
        gate.on_result("shell", {"command": "python grade.py"}, "ok", GRADE_97)
        self.assertIsNone(gate.target_problem())

    def test_observed_only_from_shell_records(self):
        # Other tools' output never counts as the observed value.
        self.gate.on_result("read_file", {"path": "notes.txt"}, "ok", "matched: 400 (74.5%)")
        self.gate.on_result("write_file", {"path": "REPORT.md"}, "ok", "pass rate 74.5% matched")
        self.shell("dir", "exit code 0\nfile.txt")
        self.assertIsNone(self.gate.target_problem(MINISQL_TASK.replace("100,000 rows", "ten")))
        self.assertIsNone(self.gate.last_score())
        self.shell("python grade.py", GRADE_98)
        self.assertEqual(self.gate.last_score(), 98.51)

    def test_other_steps_pass_unless_they_name_the_target_or_are_last(self):
        self.gate.set_task("Keep running grade.py and fixing mismatches until at least 98% pass.")
        self.plan("Write the engine", "Write the shell", STEP6)
        self.shell("python grade.py", GRADE_97)
        self.gate.on_result("write_file", {"path": "shell.py"}, "ok", "wrote")
        (Path(self._tmp.name) / "shell.py").write_text("x")
        self.assertIsNone(self.gate.check_done(2, "Write the shell"))
        self.assertIn("Target not met", self.gate.check_done(1, "Write the engine, grade.py first") or "")
        self.plan("Write the engine", "Write the shell", STEP6, done=[True, True, False])
        self.assertIn("Target not met", self.gate.check_done(3, STEP6))
        # the last open step is held even when its text does not name the target
        self.plan("Write the engine", "Tidy the folder", done=[True, False])
        self.gate.on_result("list_dir", {"path": "."}, "ok", "a.txt")
        self.assertIn("Target not met", self.gate.check_done(2, "Tidy the folder") or "")

    def test_size_5000_against_100000(self):
        self.gate.set_task(SPEED_TASK)
        self.plan("Measure insert speed at full size")
        self.speed(5000)
        self.speed(2000)
        kind, text, observed = self.gate.target_problem()
        self.assertEqual((kind, observed), ("size_short", 5000.0))
        self.assertEqual(text, "The task asks for a run with 100,000 rows; the largest run seen used 5,000 rows. "
                               "Run it at the full size.")
        self.assertIn("100,000 rows", self.gate.check_done(1, "Measure insert speed at full size"))
        self.speed(100000)
        self.assertIsNone(self.gate.target_problem())
        self.assertIsNone(self.gate.check_done(1, "Measure insert speed at full size"))

    def test_size_never_run(self):
        self.gate.set_task(SPEED_TASK)
        self.shell("python build.py", "exit code 0\nbuilt")
        self.assertIsNone(self.gate.target_problem(), "no run seen at all is never a refusal or a hold")
        self.plan("Measure insert speed at 100,000 rows")
        self.assertIsNone(self.gate.check_done(1, "Measure insert speed at 100,000 rows"), "and it never refuses a plan tick")
        self.assertIn("no run at that size has been seen", self.gate.size_unseen_line())

    def test_size_from_a_command_line_argument(self):
        self.gate.set_task("Benchmark with 100k records.")
        self.shell("python bench.py --records 100000", "exit code 0\ndone in 12 s")
        self.assertIsNone(self.gate.target_problem())

    def test_size_not_taken_from_other_tools(self):
        self.gate.set_task(SPEED_TASK)
        self.gate.on_result("write_file", {"path": "REPORT.md"}, "ok", "I ran 100,000 rows in 38 s")
        self.assertIsNone(self.gate.target_problem())
        self.assertIn("100,000 rows", self.gate.size_unseen_line())

    def test_size_noun_must_touch_the_number(self):
        self.assertEqual(kinds("Run a speed test with 100,000 random rows."), [])
        self.assertEqual(kinds("Speed test with 100,000 rows."), [("size", 100000.0, "rows")])

    def test_generic_run_words_are_no_size_target(self):
        for phrase in ("Write tests; the file has 5,000 lines.", "Run it 10 times on 5,000 rows.", "Measure how many of the 5,000 rows load.",
                       "Running the tests on 2,000 items."):
            self.assertEqual(kinds(phrase), [], phrase)

    def test_a_smaller_observed_run_still_refuses_the_tick_that_names_it(self):
        self.gate.set_task(SPEED_TASK)
        self.plan("Measure insert speed at 100,000 rows")
        self.speed(5000)
        self.assertEqual(self.gate.target_problem()[0], "size_short")
        self.assertIn("100,000 rows", self.gate.check_done(1, "Measure insert speed at 100,000 rows"))

    def test_start_run_forgets_the_task(self):
        self.gate.start_run()
        self.assertEqual(self.gate.task, "")
        self.assertIsNone(self.gate.target_problem())


if __name__ == "__main__":
    unittest.main()
