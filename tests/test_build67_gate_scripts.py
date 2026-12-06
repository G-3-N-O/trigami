"""Build 67 (item 43), supervisor fix after the full suite: a passing test-like script (smoke test, validator, test_*.py) counts as a
test run for a "run the tests" step, and a blocked one is remembered; running the program itself still does not count."""

import tempfile
import unittest
from pathlib import Path

from trigami.gate import Gate


class TestScripts(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.gate = Gate(Path(self._tmp.name).resolve())

    def plan(self, step):
        self.gate.plan_changed([step], [False], "set")

    def test_a_passing_test_script_counts(self):
        for cmd in ("python test_invoice.py", "node app.test.js", "pwsh -File validate.ps1", "python tools/check_outputs.py"):
            with self.subTest(cmd=cmd):
                self.setUp()
                self.plan("Run tool + tests, verify outputs")
                self.gate.on_result("shell", {"command": cmd}, "ok", "exit code 0\nall good")
                self.assertIsNone(self.gate.check_done(1, "Run tool + tests, verify outputs"))

    def test_the_program_itself_still_does_not_count(self):
        self.plan("Run tool + tests, verify outputs")
        self.gate.on_result("shell", {"command": "python invoice.py"}, "ok", "exit code 0\nPASS: invoice written")
        self.assertIn("no passing test run", self.gate.check_done(1, "Run tool + tests, verify outputs") or "")

    def test_a_blocked_test_script_is_named(self):
        self.plan("Run the tests")
        self.gate.note_blocked("shell", {"command": "python test_invoice.py"}, "denied", "DENIED: not allowed")
        self.assertIn("test_invoice.py", self.gate.check_done(1, "Run the tests") or "")


if __name__ == "__main__":
    unittest.main()
