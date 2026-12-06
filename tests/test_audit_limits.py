import json
import tempfile
import unittest
from pathlib import Path

from trigami.audit import AuditLog, MAX_ARG, summarize_args


class AuditLimitTests(unittest.TestCase):
    def test_a_long_shell_command_is_kept_whole(self):
        cmd = "Stop-Process -Id 8556 -Force; " + "echo x; " * 400  # about 3,000 characters
        self.assertGreater(len(cmd), 2500)
        self.assertEqual(summarize_args("shell", {"command": cmd})["command"], cmd)
        with tempfile.TemporaryDirectory() as d:
            log = AuditLog(Path(d) / "audit.jsonl")
            log.record("shell", {"command": cmd}, verdict="allow", auto_allowed=True)
            line = json.loads((Path(d) / "audit.jsonl").read_text().splitlines()[0])
        self.assertIn("Stop-Process -Id 8556", line["args"]["command"])

    def test_a_huge_argument_is_capped(self):
        out = summarize_args("shell", {"command": "a" * (MAX_ARG + 100)})["command"]
        self.assertTrue(out.endswith("...[100 more]"))
        self.assertEqual(len(out), MAX_ARG + len("...[100 more]"))
