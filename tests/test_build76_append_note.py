"""Build 76 (item 165): say "append=true for every later part" up front, in the write_file description and in the resume note."""
import tempfile
import unittest
from pathlib import Path

from trigami.tools import Toolbox

from .test_build58 import BUDGET, PLAN, make_runner

SENTENCE = "write the first part, then send every later part with append=true (without it the file is replaced)"


class AppendNoteTests(unittest.TestCase):
    def test_write_file_description(self):
        with tempfile.TemporaryDirectory() as d:
            desc = Toolbox(Path(d), trust_env=False).specs["write_file"].description
        self.assertIn(SENTENCE, desc)
        self.assertEqual(desc.count("append=true"), 1)

    def test_resume_note_says_it_once(self):
        r, app, _ = make_runner()
        r._task_files = ["big.py"]
        task = r._decide_resume(app, dict(BUDGET), dict(PLAN))["task"]
        self.assertIn(SENTENCE, task)
        self.assertEqual(task.count("append=true"), 1)
        self.assertIn(SENTENCE, r._files_note())


if __name__ == "__main__":
    unittest.main()
