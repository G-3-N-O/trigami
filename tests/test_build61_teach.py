"""Build 61, 9b: tool results that teach (a closing "Next:" line; a timeout shows the last output)."""
import sys
import tempfile
import unittest
from pathlib import Path

from trigami.executor import Executor
from trigami.nextstep import add_next, next_line
from trigami.policy import Policy
from trigami.tools import Toolbox


class NextLineTests(unittest.TestCase):
    def test_every_failure_kind_gets_one_line(self):
        for status, kind, text in (("denied", "", "DENIED: rule x"), ("declined", "", "DECLINED: no"),
                                   ("invalid", "unknown_tool", "error: unknown tool 'x'"), ("invalid", "bad_args", "error: bad"),
                                   ("ok", "", "error: command timed out after 30s"), ("ok", "", "error: something odd")):
            out = add_next(status, kind, text)
            self.assertEqual(out.count("[Harness note] Next: "), 1, (status, text))
            self.assertTrue(out.startswith(text))

    def test_good_results_are_left_alone_and_a_failed_command_gets_a_line(self):
        self.assertEqual(next_line("ok", "", "exit code 0\nfine"), "")
        self.assertIn("failed", next_line("ok", "", "exit code 1\nboom"))
        self.assertEqual(next_line("ok", "", "plain output"), "")

    def test_denied_line_says_do_not_retry(self):
        self.assertIn("Do not retry", add_next("denied", "", "DENIED: x"))


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()

    def executor(self, **kw):
        return Executor(Policy(self.root), Toolbox(self.root, trust_env=False, **kw), lambda *a: False)

    def test_unknown_tool_and_declined_calls_end_with_next(self):
        ex = self.executor()
        self.assertIn("[Harness note] Next: ", ex.run("no_such_tool", {}).text)
        res = ex.run("write_file", {"path": "../outside-the-project.txt", "content": "hi"})
        self.assertIn(res.status, ("declined", "denied"))
        self.assertIn("[Harness note] Next: ", res.text)

    def test_timeout_names_the_ended_program_and_shows_its_last_output(self):
        box = Toolbox(self.root, trust_env=False, shell_timeout=1.0)
        box.sandbox = "off"
        script = self.root / "wait.py"
        script.write_text("import time\nprint('waiting for the lock', flush=True)\ntime.sleep(30)\n")
        text = box.shell({"command": f'& "{sys.executable}" -u wait.py', "timeout_seconds": 1})
        self.assertIn("timed out", text)
        self.assertIn("program was ended", text)
        self.assertIn("waiting for the lock", text)


if __name__ == "__main__":
    unittest.main()
