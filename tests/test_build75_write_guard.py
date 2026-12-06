"""Build 75 (item 158): write_file warns, but still writes, when it replaces an existing code file with much less and the
new text drops import lines or top-level names the old file had."""

import tempfile
import unittest
from pathlib import Path

from trigami import tools

OLD = "import os\nimport json\nfrom pathlib import Path\n\n\nclass ImportReport:\n    pass\n\n\ndef load(p):\n    return p\n\n" + \
      "".join(f"# filler line {i}\n" for i in range(60))
TAIL = "def run():\n    return 1\n"


class WriteGuardTests(unittest.TestCase):
    def setUp(self):
        Path("C:/tmp/trigami-scratch/b75").mkdir(parents=True, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(dir="C:/tmp/trigami-scratch/b75")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.tb = tools.Toolbox(self.root, trust_env=False)

    def _put(self, name, text):
        (self.root / name).write_text(text, encoding="utf-8")
        self.tb.read_file({"path": name})

    def test_a_shortened_code_file_that_drops_imports_and_a_class_warns_and_still_writes(self):
        self._put("importer.py", OLD)
        out = self.tb.write_file({"path": "importer.py", "content": TAIL})
        self.assertIn("Warning", out)
        self.assertIn("3 import lines", out)
        self.assertIn("ImportReport", out)
        self.assertIn("read_file", out)
        self.assertEqual((self.root / "importer.py").read_text(encoding="utf-8"), TAIL)

    def test_a_normal_small_edit_does_not_warn(self):
        self._put("a.py", OLD)
        out = self.tb.write_file({"path": "a.py", "content": OLD.replace("return p", "return p + 1")})
        self.assertNotIn("Warning", out)

    def test_a_shorter_file_that_keeps_imports_and_names_does_not_warn(self):
        self._put("a.py", OLD)
        out = self.tb.write_file({"path": "a.py", "content": OLD.split("# filler")[0]})
        self.assertNotIn("Warning", out)

    def test_a_new_file_does_not_warn(self):
        out = self.tb.write_file({"path": "new.py", "content": TAIL})
        self.assertNotIn("Warning", out)

    def test_a_non_code_file_does_not_warn(self):
        self._put("notes.txt", OLD)
        out = self.tb.write_file({"path": "notes.txt", "content": TAIL})
        self.assertNotIn("Warning", out)

    def test_a_small_old_file_does_not_warn(self):
        self._put("s.py", "import os\n\nclass A:\n    pass\n")
        self.assertNotIn("Warning", self.tb.write_file({"path": "s.py", "content": "x = 1\n"}))

    def test_an_old_file_that_does_not_parse_does_not_crash(self):
        broken = "import os\nclass (:\n  def ((\n" + "".join(f"x {i} =\n" for i in range(60))
        self._put("b.py", broken)
        out = self.tb.write_file({"path": "b.py", "content": "y = 1\n"})
        self.assertIn("wrote", out)

    def test_an_old_file_with_bad_bytes_does_not_crash(self):
        (self.root / "c.py").write_bytes(b"import os\n" + b"\xff\xfe\x00\n" * 80)
        self.tb.read_file({"path": "c.py"})
        self.assertIn("wrote", self.tb.write_file({"path": "c.py", "content": "z = 1\n"}))

    def test_a_prose_line_starting_with_use_in_a_python_docstring_is_not_an_import(self):
        imports, _names = tools._code_outline('"""\nuse the cache\nrequire(x) is prose here\n"""\nimport os\n', ".py")
        self.assertEqual(imports, {"import os"})

    def test_imports_are_chosen_by_file_suffix(self):
        self.assertEqual(tools._code_outline("use std::fs;\nuse the cache\n", ".rs")[0], {"use std::fs;"})
        self.assertEqual(tools._code_outline("const a = require('a');\nexport { b } from './b';\nimport c from 'c';\nuse the cache\n", ".js")[0],
                         {"const a = require('a');", "export { b } from './b';", "import c from 'c';"})
        self.assertEqual(tools._code_outline("using System;\nusing the cache\n", ".cs")[0], {"using System;"})

    def test_a_docstring_use_line_does_not_make_a_dropped_import_count(self):
        old = '"""\nuse the cache\n"""\nimport os\nimport json\n' + "".join(f"# filler {i}\n" for i in range(60))
        self._put("d.py", old)
        out = self.tb.write_file({"path": "d.py", "content": '"""\nuse the cache\n"""\nimport os\nimport json\n'})
        self.assertNotIn("Warning", out)

    def test_an_append_never_warns(self):
        self._put("a.py", OLD)
        self.assertNotIn("Warning", self.tb.write_file({"path": "a.py", "content": TAIL, "append": True}))

    def test_a_continuation_part_written_without_append_warns(self):
        self._put("a.py", OLD)
        part2 = "def more():\n    return 2\n" * 3 + "# pad\n" * 5
        out = self.tb.write_file({"path": "a.py", "content": part2})
        self.assertIn("append=true", out)


if __name__ == "__main__":
    unittest.main()
