"""Build 61, 9d: pre-flight warnings for commands that wait forever."""
import tempfile
import unittest
from pathlib import Path

from trigami.executor import Executor
from trigami.policy import Policy
from trigami.preflight import warning_line, warnings
from trigami.tools import Toolbox


class PreflightTests(unittest.TestCase):
    def test_known_waits_are_flagged_with_the_fix(self):
        cases = {
            "robocopy C:\\a D:\\b /E": "/R:1 /W:1",
            "cmd /c pause": "pause",
            "choice /c yn": "choice",
            "powershell -c \"Read-Host 'x'\"": "Read-Host",
            "msiexec /i app.msi": "/qn",
            "apt-get install foo": "-y",
            "git clone https://example.com/x.git": "GIT_TERMINAL_PROMPT",
            "ssh host ls": "BatchMode",
            "npm init": "-y",
        }
        for cmd, fix in cases.items():
            w = " ".join(warnings(cmd))
            self.assertIn(fix, w, cmd)

    def test_good_commands_are_not_flagged(self):
        for cmd in ("robocopy a b /E /R:1 /W:1", "msiexec /i a.msi /qn", "apt-get install -y foo", "git status",
                    "ssh -o BatchMode=yes host ls", "python -m pytest", "dir", "echo paused", "GIT_TERMINAL_PROMPT=0 git pull https://x/y"):
            self.assertEqual(warnings(cmd), [], cmd)
        self.assertEqual(warning_line(None), "")

    def test_the_warning_is_one_line_and_copies_nothing_from_the_command(self):
        line = warning_line("robocopy secret-name-123 b")
        self.assertNotIn("\n", line)
        self.assertNotIn("secret-name-123", line)

    def test_executor_adds_the_line_to_a_result_that_ran(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ex = Executor(Policy(root), Toolbox(root, trust_env=False), lambda *a: True)
            ex.toolbox.sandbox = "off"
            res = ex.run("shell", {"command": "echo robocopy"})
            self.assertEqual(res.status, "ok")
            self.assertIn("Pre-flight warning", res.text)
            self.assertIn("exit code", res.text)  # it ran


if __name__ == "__main__":
    unittest.main()
