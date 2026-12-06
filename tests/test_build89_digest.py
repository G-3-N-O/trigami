"""Build 89: the failure digest (3 or more failing cases in one compact note) and the failing code (the function that raised, the failing test).

The grouping is a pure function (tables of real-shaped outputs). The note is then checked through the real Tracker with a scripted tool result,
and through the real Agent loop with a stub model and a stub shell (the pattern of test_build88_end.py). Nothing here touches the network, a real
model, the real home folder or the real config home.
"""

from __future__ import annotations

import os
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from trigami import digest, helpsteps, track
from trigami.tools import Toolbox

from .gate_helpers import call, say
from .test_b85_stuck import Model, Stuck

PYTEST_TAIL = (
    "exit code 1\n"
    "FAILED tests/test_tx.py::TxTest::test_commit - KeyError: 'x'\n"
    "FAILED tests/test_tx.py::TxTest::test_rollback - KeyError: 'y'\n"
    "FAILED tests/test_tx.py::TxTest::test_nested - AssertionError: 3 != 4\n"
    "FAILED tests/test_btree.py::test_split - AssertionError: 7 != 8\n"
    "FAILED tests/test_btree.py::test_merge - AssertionError: 1 != 2\n"
    "5 failed, 14 passed in 0.5s\n")

TRACEBACKS = "".join(
    'Traceback (most recent call last):\n  File "x.py", line %d, in run\n    go()\n%s\n' % (i, msg)
    for i, msg in ((3, "ValueError: bad value 12"), (4, "ValueError: bad value 99"), (5, "ValueError: bad value 7"), (6, "KeyError: 'a'")))

MISMATCHES = """MiniSQL grader mismatches (seed 20240501, 600 queries)
passed 550/600 (91.67%)

query 2: UPDATE t2 SET id = 'q9' WHERE EXISTS (SELECT 1 FROM t1 WHERE t1.b = t1.b)
  minisql: changes 6
  sqlite3: error IntegrityError

query 6: SELECT COUNT(*), AVG(t2.v) FROM t2 WHERE t2.id IS 2.749 ORDER BY 1 DESC, 2 DESC
  minisql: rows[0]
  sqlite3: rows[1] (0, None)

query 42: SELECT DISTINCT t2.id FROM t2
  minisql: rows[6] ('q9',); (109,)
  sqlite3: rows[11] (4,); (109,)

query 51: BEGIN
  minisql: changes 0
  sqlite3: changes -1

query 56: SELECT * FROM t2 ORDER BY 1 DESC
  minisql: rows[12] ('q9', 10, 'alpha', 1.5)
  sqlite3: rows[12] (229, -1, '', 6.084)

query 77: SELECT * FROM t2 ORDER BY 1 DESC LIMIT 8 OFFSET 3
  minisql: rows[8] ('q9', None, 'gamma', 4.5)
  sqlite3: rows[8] (202, None, 'alpha', 13.242)

query 99: COMMIT
  minisql: changes 0
  sqlite3: error OperationalError

query 120: COMMIT
  minisql: changes 0
  sqlite3: error OperationalError

query 130: ROLLBACK
  minisql: changes 0
  sqlite3: error OperationalError
"""

SRC = "def helper(x):\n    return x + 1\n\n\ndef compute(a, b):\n    total = helper(a)\n    return total / b\n"
TEST_SRC = "from tx import compute\n\n\ndef test_compute():\n    assert compute(1, 0) == 1\n"
TB_ZERO = ('exit code 1\nTraceback (most recent call last):\n  File "tests/test_tx.py", line 5, in test_compute\n'
           '  File "tx.py", line 7, in compute\nZeroDivisionError: division by zero\n')


def tail(n):
    """The pytest failure list with another run time, so it is not an identical result."""
    return PYTEST_TAIL.replace("in 0.5s", f"in 0.{n}s")


def ctx(step, text, cmd="python -m pytest tests -q", name="shell", secs=0.0):
    return track.ToolCallCtx(step, name, {"command": cmd}, "ok", text, secs)


class GroupingTable(unittest.TestCase):
    def groups(self, text):
        cases = digest.parse_cases(text)
        return [(g.key, g.count) for g in digest.group_cases(cases)] if cases else []

    def test_pytest_failed_lines_group_by_the_exception_type_then_the_test_prefix(self):
        got = self.groups(PYTEST_TAIL)
        self.assertEqual(got, [("AssertionError", 3), ("KeyError", 2)], "the type splits the cases and no group holds more than 60 percent")

    def test_one_type_in_many_files_is_split_by_the_prefix(self):
        text = "".join(f"FAILED tests/test_{n}.py::test_{i} - AssertionError: x\n" for i, n in enumerate("aaabbc"))
        self.assertEqual(self.groups(text), [("tests/test_a.py", 3), ("tests/test_b.py", 2), ("tests/test_c.py", 1)])

    def test_a_traceback_set_groups_by_type_and_the_message_shape_has_no_digits_or_quoted_values(self):
        self.assertEqual(self.groups(TRACEBACKS), [("ValueError: bad value N", 3), ("KeyError: ''", 1)])
        text = TRACEBACKS.replace("KeyError: 'a'", "ValueError: other thing")
        self.assertEqual(self.groups(text), [("ValueError: bad value N", 3), ("ValueError: other thing", 1)])

    def test_pytest_case_blocks_use_the_E_lines(self):
        text = "".join(f"____ test_{i} ____\n\n    def test_{i}():\n>       boom()\nE       RuntimeError: boom {i}\n\ntests/test_z.py:{i}: RuntimeError\n"
                       for i in range(1, 4)) + "3 failed in 0.1s\n"
        self.assertEqual(self.groups(text), [("RuntimeError in tests/test_z.py", 3)], "one group at every key: the finest is shown")

    def test_a_mismatch_file_groups_by_the_first_word_of_the_case(self):
        got = self.groups(MISMATCHES)
        self.assertEqual(got[0], ("SELECT", 4))
        self.assertEqual(dict(got), {"SELECT": 4, "COMMIT": 2, "UPDATE": 1, "BEGIN": 1, "ROLLBACK": 1})

    def test_a_mismatch_file_whose_first_word_does_not_split_uses_the_error_side(self):
        text = "".join(f"--- case {i}: SELECT a FROM t{i}\n  expected [1]\n  got ERROR OperationalError\n" for i in range(4)) \
            + "--- case 9: SELECT b FROM t\n  expected [1]\n  got [2]\n"
        cases = digest.parse_cases(text)
        self.assertEqual([(g.key, g.count) for g in digest.group_cases(cases)], [("SELECT, OperationalError", 4), ("SELECT, results differ", 1)])

    def test_passing_records_and_plain_lists_are_not_cases(self):
        text = "".join(f"case {i}: ok\n" for i in range(5)) + "step 1: install\nstep 2: run\nstep 3: finish\n"
        self.assertEqual(digest.parse_cases(text), [])

    def test_case_records_with_a_negative_number_are_cases(self):
        text = "".join(f"query {n}: SELECT {n} FROM t -- failed: results differ\n    expected 1\n" for n in (-1, 2, 3, 4, -5))
        self.assertEqual(len(digest.parse_cases(text)), 5)

    def test_one_group_is_no_digest(self):
        text = "".join(f"FAILED tests/t.py::test_{i} - KeyError: {i}\n" for i in range(6))
        self.assertEqual(digest.failure_note("pytest", text, None), "")

    def test_fewer_than_three_cases_are_no_digest(self):
        self.assertEqual(digest.parse_cases("FAILED tests/a.py::t1 - KeyError: 1\nFAILED tests/a.py::t2 - KeyError: 2\n2 failed"), [])

    def test_the_note_has_at_most_seven_lines_and_cuts_the_example(self):
        text = "".join(f"FAILED tests/t{i}.py::test_{i} - Error{i}: " + "x" * 400 + "\n" for i in range(9))
        note = digest.failure_note("pytest", text, None)
        self.assertLessEqual(len(note.splitlines()), 7)
        self.assertTrue(all(len(ln) <= 190 for ln in note.splitlines()), note)
        self.assertTrue(note.startswith("Failure digest: 9 failing cases"), note)
        self.assertTrue(note.endswith("Fix a whole group, then rerun."), note)


class Root(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "tests").mkdir()
        (self.root / "tx.py").write_text(SRC)
        (self.root / "tests" / "test_tx.py").write_text(TEST_SRC)
        self.guard = Toolbox(self.root, trust_env=False).guard

    def tracker(self):
        tr = track.Tracker("goal", 100, emit=lambda k, d: None)
        tr.file_context = lambda: (self.root, [], self.guard)
        return tr

    def run_step(self, tr, step, text, **kw):
        return tr.after_tool_call(ctx(step, text, **kw)).nudge


class TrackerNote(Root):
    def test_a_failing_check_with_five_cases_gets_one_digest_and_the_same_set_gets_a_short_line(self):
        tr = self.tracker()
        first = self.run_step(tr, 1, PYTEST_TAIL)
        self.assertIn("Failure digest: 5 failing cases in 2 groups:", first)
        self.assertIn("Fix a whole group, then rerun.", first)
        again = self.run_step(tr, 2, tail(2))
        self.assertEqual(again, "Same 5 failures in the same groups as before.")
        fewer = self.run_step(tr, 3, tail(3).replace("FAILED tests/test_btree.py::test_merge - AssertionError: 1 != 2\n", ""))
        self.assertIn("Failure digest: 4 failing cases", fewer)

    def test_one_or_two_cases_get_no_digest_and_a_pass_or_a_normal_step_gets_nothing(self):
        tr = self.tracker()
        two = self.run_step(tr, 1, "exit code 1\nFAILED tests/a.py::t1 - KeyError: 1\nFAILED tests/a.py::t2 - KeyError: 2\n2 failed, 3 passed in 0.1s\n")
        self.assertNotIn("Failure digest", two)
        self.assertEqual(self.run_step(tr, 2, "exit code 0\n5 passed in 0.1s\n"), "")
        read = tr.after_tool_call(track.ToolCallCtx(3, "read_file", {"path": "tx.py"}, "ok", SRC, 0.0))
        self.assertEqual(read.nudge, "")

    def test_a_check_that_passes_ends_the_digest_so_the_next_failure_is_a_fresh_one(self):
        tr = self.tracker()
        self.run_step(tr, 1, PYTEST_TAIL)
        self.assertEqual(self.run_step(tr, 2, "exit code 0\n19 passed in 0.5s\n"), "")
        self.assertIn("Failure digest: 5 failing cases", self.run_step(tr, 3, tail(3)))

    def test_a_mismatch_file_the_command_wrote_is_read_through_the_guard(self):
        tr = self.tracker()
        (self.root / "mismatches.txt").write_text(MISMATCHES)
        note = self.run_step(tr, 1, "exit code 0\nqueries run: 600   matched: 550   (91.67%)\n", cmd="python grade.py", secs=1.0)
        self.assertIn("Failure digest: 9 failing cases", note)
        self.assertIn("4 x SELECT", note)

    def test_a_file_older_than_the_command_or_in_a_denied_folder_or_named_outside_is_not_read(self):
        tr = self.tracker()
        old = self.root / "mismatches.txt"
        old.write_text(MISMATCHES)
        os.utime(old, (time.time() - 3600, time.time() - 3600))
        self.assertNotIn("Failure digest", self.run_step(tr, 1, "exit code 1\nqueries: 3 bad\n", cmd="python grade.py", secs=1.0))
        old.unlink()
        (self.root / ".scratch").mkdir()
        (self.root / ".scratch" / "mismatches.txt").write_text(MISMATCHES)
        self.assertNotIn("Failure digest", self.run_step(tr, 2, "exit code 1\nsee .scratch/mismatches.txt\n", cmd="python grade.py", secs=1.0))
        with tempfile.TemporaryDirectory() as other:
            f = Path(other) / "mismatches.txt"
            f.write_text(MISMATCHES)
            self.assertNotIn("Failure digest", self.run_step(tr, 3, f"exit code 1\nsee {f}\n", cmd="python grade.py", secs=1.0))

    def test_the_help_query_is_about_the_group_that_survived_two_reruns(self):
        tr = self.tracker()
        self.run_step(tr, 1, PYTEST_TAIL)
        self.assertEqual(tr.digest_focus(), {})
        self.run_step(tr, 2, tail(2))
        self.assertEqual(tr.digest_focus(), {}, "two digests are not enough")
        self.run_step(tr, 3, tail(3))
        focus = tr.digest_focus()
        self.assertEqual(focus["name"], "AssertionError")
        self.assertIn("AssertionError", focus["err"])
        hs = helpsteps.HelpSteps(types.SimpleNamespace(_tracker=tr, _err_text=""))
        q = hs._query()
        self.assertIn("AssertionError", q)
        self.assertIn("test_nested", q)
        # a different top group on the next run starts the count again
        self.run_step(tr, 4, tail(4).replace("AssertionError", "TypeError"))
        self.assertEqual(tr.digest_focus(), {})

    def test_a_shrinking_top_group_gets_no_help_query_but_a_steady_one_does(self):
        def lines(n_assert):
            out = ["exit code 1"]
            out += [f"FAILED tests/test_b.py::test_a{i} - AssertionError: {i} != 9" for i in range(n_assert)]
            out += [f"FAILED tests/test_t.py::test_k{i} - KeyError: 'x'" for i in range(3)]
            out += [f"FAILED tests/test_v.py::test_v{i} - ValueError: v" for i in range(3)]
            return chr(10).join(out) + chr(10) + f"{n_assert + 6} failed in 0.{n_assert}s" + chr(10)
        tr = self.tracker()
        for step, n in enumerate((6, 5, 4), 1):  # the same group leads, but it keeps losing cases: the model is getting somewhere
            self.run_step(tr, step, lines(n))
        self.assertEqual(len(set(tr._digest.tops)), 1)  # the same group led all three
        self.assertEqual(tr.digest_focus(), {})
        tr2 = self.tracker()
        for step, n in enumerate((6, 6, 6), 1):
            self.run_step(tr2, step, lines(n).replace("in 0.6s", f"in 0.{step}s"))
        self.assertEqual(tr2.digest_focus().get("name"), "AssertionError")

    def test_the_scan_skips_an_unreadable_folder_and_stats_before_the_guard(self):
        (self.root / "locked").mkdir()
        (self.root / "locked" / "m.txt").write_text(MISMATCHES)
        (self.root / "ok").mkdir()
        (self.root / "ok" / "mismatches.txt").write_text(MISMATCHES)
        old = self.root / "ok" / "old.txt"
        old.write_text(MISMATCHES)
        os.utime(old, (time.time() - 3600, time.time() - 3600))
        real = os.scandir
        seen = []

        def scandir(path="."):
            if Path(path).name == "locked":
                raise PermissionError("denied")
            return real(path)

        orig = digest.handfile.project_file

        def spy(root, rel, guard):
            seen.append(rel)
            return orig(root, rel, guard)

        since = time.time() - 60
        with mock.patch("trigami.digest.os.scandir", scandir), mock.patch("trigami.digest.handfile.project_file", spy):
            found = digest._case_files(self.root, self.guard, "python grade.py", "nothing named", since)
        self.assertEqual([p.name for p in found], ["mismatches.txt"])  # the folder after the unreadable one was still scanned
        self.assertNotIn("ok/old.txt", seen)  # an old file never reaches the guard

    def test_a_scored_check_keeps_its_query_form_with_the_group_name(self):
        tr = self.tracker()
        (self.root / "mismatches.txt").write_text(MISMATCHES)
        for step in (1, 2, 3):
            self.run_step(tr, step, "exit code 0\nqueries run: 600   matched: 550   (91.67%)\n", cmd="python grade.py", secs=1.0)
        self.assertEqual(tr.digest_focus(), {"name": "SELECT"})
        hs = helpsteps.HelpSteps(types.SimpleNamespace(_tracker=tr, _err_text=""))
        self.assertIn("failing SELECT", hs._query())
        self.run_step(tr, 4, "exit code 0\nqueries run: 600   matched: 600   (100.00%)\n", cmd="python grade.py", secs=1.0)
        self.assertEqual(tr._digest.tops, [], "a scored check that reaches its target ends the digest of that check")


class CodeNote(Root):
    def test_the_function_that_raised_and_the_failing_test_are_attached_once_per_function(self):
        tr = self.tracker()
        first = self.run_step(tr, 1, TB_ZERO)
        self.assertNotIn("Failure digest", first, "one failure is not a digest")
        self.assertIn("=== tx.py lines 5-7 (function compute", first)
        self.assertIn(">>    7|     return total / b", first)
        self.assertIn("=== tests/test_tx.py lines 4-5 (function test_compute", first)
        self.assertEqual(self.run_step(tr, 2, TB_ZERO + "again\n"), "", "the same functions, no file changed: nothing is sent again")
        (self.root / "tx.py").write_text(SRC + "\n\ndef other():\n    return 1\n")  # the file changed
        third = self.run_step(tr, 3, TB_ZERO + "third\n")
        self.assertIn("=== tx.py lines 5-7", third)
        self.assertNotIn("=== tests/test_tx.py", third, "the test file did not change")

    def test_the_code_follows_the_digest_in_the_same_note(self):
        tr = self.tracker()
        text = TB_ZERO + PYTEST_TAIL
        note = self.run_step(tr, 1, text)
        self.assertLess(note.index("Failure digest"), note.index("=== tx.py"))

    def test_a_named_failing_test_with_no_frame_is_found_by_name(self):
        tr = self.tracker()
        note = self.run_step(tr, 1, "exit code 1\nFAILED tests/test_tx.py::test_compute - ZeroDivisionError: division by zero\n1 failed\n")
        self.assertIn("function test_compute", note)

    def test_a_long_function_is_cut_to_sixty_lines_around_the_failing_line(self):
        body = "".join(f"    v{i} = {i}\n" for i in range(150))
        (self.root / "big.py").write_text("def big():\n" + body + "    return 1 / 0\n")
        tb = 'exit code 1\nTraceback (most recent call last):\n  File "big.py", line 80, in big\nZeroDivisionError: x\n'
        note = self.run_step(self.tracker(), 1, tb)
        shown = [ln for ln in note.splitlines() if "| " in ln]
        self.assertLessEqual(len(shown), 63, len(shown))
        self.assertIn(">>   80|", note)
        self.assertIn("def big():", note, "the def line stays")

    def test_files_the_guard_refuses_and_files_outside_the_project_are_never_attached(self):
        (self.root / ".env").write_text("TOKEN = 'abc123'\n\n\ndef f():\n    return 1\n")
        with tempfile.TemporaryDirectory() as other:
            out = Path(other) / "outside.py"
            out.write_text("def g():\n    return 1\n")
            tb = ('exit code 1\nTraceback (most recent call last):\n  File ".env", line 5, in f\n  File "%s", line 2, in g\n'
                  'RuntimeError: x\n' % out)
            self.assertEqual(self.run_step(self.tracker(), 1, tb), "")

    def test_no_attachment_without_a_guard(self):
        tr = track.Tracker("goal", 100, emit=lambda k, d: None)
        self.assertEqual(tr.after_tool_call(ctx(1, TB_ZERO)).nudge, "")


class ThroughTheAgent(Stuck):
    def setUp(self):
        super().setUp()
        (self.root / "tests").mkdir(exist_ok=True)

    def run_with(self, results):
        self.shell_result = lambda k: results[min(k - 1, len(results) - 1)]
        turns = [call("shell", command="python -m pytest tests -q")] * len(results) + [say("Done.")]
        self.model = Model(lambda messages, n: turns[min(n - 1, len(turns) - 1)])
        agent = self.build(self.model, max_steps=30)
        return self.run_agent(agent, "Make the tests pass.")

    def sent(self):
        return [str(m.get("content")) for call_ in self.model.calls for m in call_ if m.get("role") == "user"]

    def test_the_model_is_shown_the_digest_once_and_a_short_line_for_the_same_set(self):
        self.run_with([PYTEST_TAIL, tail(2)])
        sent = "\n".join(dict.fromkeys(self.sent()))
        self.assertEqual(sent.count("Failure digest: 5 failing cases in 2 groups"), 1)
        self.assertEqual(sent.count("Same 5 failures in the same groups as before."), 1)

    def test_a_check_with_two_failures_shows_nothing_extra(self):
        self.run_with(["exit code 1\nFAILED tests/a.py::t1 - KeyError: 1\nFAILED tests/a.py::t2 - KeyError: 2\n2 failed\n"])
        self.assertNotIn("Failure digest", "\n".join(self.sent()))


if __name__ == "__main__":
    unittest.main()
