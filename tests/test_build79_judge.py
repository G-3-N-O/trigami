"""Build 79 (NEXT_BUILD 198): the evidence judge refuses cheap or fake signals (code review H1, H2, M1)."""

import tempfile
import unittest
from pathlib import Path

from trigami.growth import EvidenceJudge
from trigami.track import ToolCallCtx


class JudgeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        (self.root / "app.py").write_text("v0", encoding="utf-8")
        self.j = EvidenceJudge(self.root)
        self.j.start(0)
        self.step = 0

    def call(self, name, args, text="ok", status="ok"):
        self.step += 1
        self.j.after_tool_call(ToolCallCtx(self.step, name, args, status, text))

    def write(self, rel, content):
        (self.root / rel).write_text(content, encoding="utf-8")
        self.call("write_file", {"path": rel, "content": content})

    def raise_now(self, plan_done=0):
        self.j.mark(plan_done, self.step)

    def test_printed_test_summary_is_not_a_check(self):
        self.write("app.py", "v1")
        self.raise_now()
        self.call("shell", {"command": "echo 5 passed in 0.1s"}, "exit code 0\n5 passed in 0.1s")
        self.call("shell", {"command": "echo 6 passed in 0.1s"}, "exit code 0\n6 passed in 0.1s")
        self.assertFalse(self.j.verdict(0, 5).ok)

    def test_a_new_test_filter_without_edits_since_the_raise_earns_nothing(self):
        self.write("app.py", "v1")
        self.call("shell", {"command": "python -m pytest"}, "exit code 0\n5 passed in 0.1s")
        self.assertTrue(self.j.verdict(0, 5).ok)
        self.raise_now()
        for k in "abc":
            self.call("shell", {"command": f"python -m pytest -k {k}"}, "exit code 0\n2 passed in 0.1s")
        self.assertFalse(self.j.verdict(0, 5).ok)

    def test_a_checks_own_output_is_not_work(self):
        self.write("app.py", "v1")
        self.raise_now()
        for n in range(3):
            (self.root / "junit.xml").write_text(f"run {n}", encoding="utf-8")
            self.call("shell", {"command": "python -m pytest --junitxml=junit.xml"}, "exit code 0\n5 passed in 0.1s")
        v = self.j.verdict(0, 5)
        self.assertFalse(v.ok, v.reason)

    def test_the_same_script_run_again_is_not_new_work(self):
        self.raise_now(1)
        (self.root / "out.txt").write_text("1", encoding="utf-8")
        self.call("shell", {"command": "python gen.py"}, "exit code 0\n")
        self.assertTrue(self.j.verdict(2, 5).ok, "a generator's first run changed a file")
        self.raise_now(2)
        (self.root / "out.txt").write_text("22", encoding="utf-8")
        self.call("shell", {"command": "python gen.py"}, "exit code 0\n")
        (self.root / "out.txt").write_text("333", encoding="utf-8")
        self.call("shell", {"command": "python gen.py"}, "exit code 0\n")
        self.assertFalse(self.j.verdict(3, 5).ok, "the same command run again since the raise: its output is not new work")

    def test_file_changes_alone_need_a_check_or_a_tick_since_the_last_raise(self):
        self.write("app.py", "v1")
        self.call("shell", {"command": "python -m pytest"}, "exit code 0\n5 passed in 0.1s")
        self.raise_now(0)
        self.write("junk.txt", "unique junk")
        self.assertFalse(self.j.verdict(0, 5).ok, "a check earlier in the run does not carry over the raise")
        self.assertTrue(self.j.verdict(1, 5).ok, "with a ticked plan step it does")

    def test_a_judge_without_a_folder_never_breaks(self):
        j = EvidenceJudge(None)
        j.start(0)
        j.after_tool_call(ToolCallCtx(1, "write_file", {"path": "x"}, "ok", "ok"))
        j.after_tool_call(ToolCallCtx(2, "shell", None, "ok", None))
        self.assertFalse(j.verdict(1, 2).ok)


if __name__ == "__main__":
    unittest.main()
