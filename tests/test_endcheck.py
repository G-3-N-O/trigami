"""Build 41: the gate's end-of-run check (project tests rerun, test files compared with the run's start)."""

import tempfile
import unittest
from pathlib import Path

from trigami import testguard
from trigami.executor import ToolResult
from trigami.gate import Gate

from .gate_helpers import GateCase, ScriptProvider, call, say

OK = "exit code 0\nRan 2 tests in 0.010s\n\nOK"
BAD = "exit code 1\nRan 2 tests in 0.010s\n\nFAILED (errors=1)"
IMPORT_ERROR = "exit code 1\nModuleNotFoundError: No module named 'widget'"

GOOD_TEST = ("import unittest\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        self.assertEqual(1, 1)\n"
             "    def test_b(self):\n        self.assertTrue(True)\n")


class TestGuardTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "tests").mkdir()
        self.test = self.root / "tests" / "test_x.py"
        self.test.write_text(GOOD_TEST)
        (self.root / "app.py").write_text("x = 1\n")

    def report(self):
        before = testguard.capture(self.root)
        return before

    def test_paths(self):
        for p in ("test_a.py", "a_test.py", "tests/a.py", "web/a.test.js", "web/a.spec.ts"):
            self.assertTrue(testguard.is_test_path(p), p)
        for p in ("app.py", "latest.py", "README.md", "src/contest.py"):
            self.assertFalse(testguard.is_test_path(p), p)

    def test_capture_only_test_files(self):
        self.assertEqual(list(testguard.capture(self.root)), ["tests/test_x.py"])

    def test_added_assertions_and_new_files_are_fine(self):
        before = testguard.capture(self.root)
        self.test.write_text(GOOD_TEST + "    def test_c(self):\n        self.assertEqual(2, 2)\n")
        (self.root / "tests" / "test_new.py").write_text("def test_n():\n    assert True\n")
        self.assertEqual(testguard.describe(testguard.compare(before, self.root)), ("", ""))

    def test_removed_assertion_is_weakened(self):
        before = testguard.capture(self.root)
        self.test.write_text(GOOD_TEST.replace("self.assertTrue(True)", "pass"))
        status, note = testguard.describe(testguard.compare(before, self.root))
        self.assertEqual(status, "tests_weakened")
        self.assertIn("tests/test_x.py", note)
        self.assertIn("fewer assertions", note)

    def test_removed_test_function_skip_and_delete_are_weakened(self):
        before = testguard.capture(self.root)
        self.test.write_text("import unittest\n\nclass T(unittest.TestCase):\n    def test_a(self):\n"
                             "        self.assertEqual(1, 1)\n        self.assertTrue(True)\n")
        self.assertIn("test functions removed", testguard.describe(testguard.compare(before, self.root))[1])
        self.test.write_text(GOOD_TEST.replace("    def test_a", "    @unittest.skip('later')\n    def test_a"))
        self.assertIn("skip", testguard.describe(testguard.compare(before, self.root))[1])
        self.test.unlink()
        self.assertIn("deleted", testguard.describe(testguard.compare(before, self.root))[1])

    def test_reworded_line_is_flagged_for_review_not_weakened(self):
        before = testguard.capture(self.root)
        self.test.write_text(GOOD_TEST.replace("assertEqual(1, 1)", "assertEqual(1, 1.0)"))
        status, note = testguard.describe(testguard.compare(before, self.root))
        self.assertEqual(status, "test_changes")
        self.assertIn("tests/test_x.py", note)

    def test_untouched_files_say_nothing(self):
        before = testguard.capture(self.root)
        self.assertEqual(testguard.describe(testguard.compare(before, self.root)), ("", ""))


class EndCheckGateTests(unittest.TestCase):
    """Gate.end_check with a fake shell."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.gate = Gate(self.root)
        self.gate.capture_tests()
        self.ran: list[str] = []

    def shell(self, text):
        def run(cmd):
            self.ran.append(cmd)
            return ToolResult("ok", text)
        return run

    def edit_code(self):
        self.gate.on_result("write_file", {"path": "app.py", "content": "x"}, "ok", "wrote app.py")

    def test_passing_tests_rerun_before_a_late_code_change_fail_the_run(self):
        self.gate.on_result("shell", {"command": "python -m unittest"}, "ok", OK)
        self.edit_code()  # changed after the last test run
        self.assertEqual(self.gate.end_check(self.shell(BAD))[0], "tests_failed")
        self.assertEqual(self.ran, ["python -m unittest"])

    def test_collection_error_without_a_summary_fails_the_run(self):
        self.gate.on_result("shell", {"command": "python -m pytest -q"}, "ok", IMPORT_ERROR)
        self.edit_code()
        status, note = self.gate.end_check(self.shell(IMPORT_ERROR))
        self.assertEqual(status, "tests_failed")
        self.assertIn("ModuleNotFoundError", note)

    def test_passing_rerun_is_done(self):
        self.gate.on_result("shell", {"command": "python -m unittest"}, "ok", BAD)
        self.edit_code()
        self.assertEqual(self.gate.end_check(self.shell(OK)), ("", ""))

    def test_no_rerun_when_tests_passed_after_the_last_change(self):
        self.edit_code()
        self.gate.on_result("shell", {"command": "python -m unittest"}, "ok", OK)
        self.assertEqual(self.gate.end_check(self.shell(BAD)), ("", ""))
        self.assertEqual(self.ran, [])

    def test_no_rerun_when_no_test_command_is_known_or_no_code_changed(self):
        self.edit_code()
        self.gate.on_result("shell", {"command": "dir"}, "ok", "exit code 0\nfiles")
        self.assertEqual(self.gate.end_check(self.shell(BAD)), ("", ""))
        gate = Gate(self.root)
        gate.capture_tests()
        gate.on_result("shell", {"command": "python -m unittest"}, "ok", BAD)
        self.assertEqual(gate.end_check(self.shell(BAD)), ("", ""))  # nothing changed: not this run's doing

    def test_a_refused_rerun_is_skipped(self):
        self.gate.on_result("shell", {"command": "python -m unittest"}, "ok", OK)
        self.edit_code()
        denied = lambda cmd: ToolResult("denied", "DENIED: no")
        self.assertEqual(self.gate.end_check(denied), ("", ""))

    def test_weakened_tests_make_the_run_not_done_even_when_tests_pass(self):
        (self.root / "test_a.py").write_text(GOOD_TEST)
        gate = Gate(self.root)
        gate.capture_tests()
        (self.root / "test_a.py").write_text(GOOD_TEST.replace("self.assertTrue(True)", "pass"))
        gate.on_result("shell", {"command": "python -m unittest"}, "ok", OK)
        status, note = gate.end_check(self.shell(OK))
        self.assertEqual(status, "tests_weakened")
        self.assertIn("test_a.py", note)


class EndCheckAgentTests(GateCase):
    def agent_with_shell(self, provider, canned, model_shells=1):
        agent = self.agent(provider, gate=Gate())
        orig = agent.executor.run
        reruns = []
        seen = []

        def run(name, args, origin="", harness_command=False):
            if name == "shell":
                text = canned.pop(0)
                seen.append(args["command"])
                if len(seen) > model_shells:  # more shell calls than the model made: the harness reran the tests
                    reruns.append(args["command"])
                agent.executor.on_result(name, args, "ok", text)
                return ToolResult("ok", text)
            return orig(name, args, origin, harness_command)

        agent.executor.run = run
        agent.reruns = reruns
        return agent

    def test_failing_tests_at_the_end_mean_not_done(self):
        provider = ScriptProvider(
            call("write_file", path="a.py", content="x = 1\n"),
            call("shell", command="python -m unittest"),
            call("write_file", path="b.py", content="y = 2\n"),
            call("shell", command="python b.py"),
            say("All done."), say("All done."))  # build 94: the stale `python -m unittest` holds the first final once
        agent = self.agent_with_shell(provider, [OK, "exit code 0\n", BAD], model_shells=2)
        res = agent.run("add code")
        self.assertEqual(res.status, "tests_failed", res.final)
        self.assertIn("All done.", res.final)
        self.assertIn("tests do not pass", res.final)
        self.assertEqual(agent.reruns, ["python -m unittest"])

    def test_editing_a_test_to_pass_is_flagged(self):
        (self.root / "test_a.py").write_text(GOOD_TEST)
        provider = ScriptProvider(
            call("read_file", path="test_a.py"),
            call("write_file", path="test_a.py", content=GOOD_TEST.replace("self.assertTrue(True)", "pass")),
            call("shell", command="python -m unittest"),
            say("Tests pass now."))
        agent = self.agent_with_shell(provider, [OK])
        res = agent.run("make tests pass")
        self.assertEqual(res.status, "tests_weakened", res.final)
        self.assertIn("test_a.py", res.final)

    def test_a_clean_run_stays_done(self):
        provider = ScriptProvider(
            call("write_file", path="a.py", content="x = 1\n"),
            call("shell", command="python -m unittest"),
            say("All done."))
        agent = self.agent_with_shell(provider, [OK])
        res = agent.run("add code")
        self.assertEqual((res.status, res.final), ("done", "All done."))
        self.assertEqual(agent.reruns, [])


if __name__ == "__main__":
    unittest.main()
