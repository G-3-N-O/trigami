"""Build 91: edit_file no longer refuses a known file because it changed since it was read (a shell patch in between)."""

from __future__ import annotations

from .test_build81_edit_file import Base, edit


class EditAfterOutsideChange(Base):
    def setUp(self):
        super().setUp()
        self.ex = self.executor()

    def _make(self):
        self.ex.run("write_file", {"path": "m.py", "content": "alpha\nbeta\ngamma\n"})
        return self.ws / "m.py"

    def test_edit_succeeds_after_an_outside_change_elsewhere_in_the_file(self):
        p = self._make()
        p.write_text("ALPHA\nbeta\ngamma\n", encoding="utf-8")  # a shell patch changed another part
        r = self.ex.run("edit_file", edit("m.py", old="gamma", new="delta"))
        self.assertEqual(r.status, "ok")
        self.assertEqual(p.read_text(encoding="utf-8"), "ALPHA\nbeta\ndelta\n")
        again = self.ex.run("edit_file", edit("m.py", old="beta", new="b2"))  # and edit_file stays usable
        self.assertEqual(p.read_text(encoding="utf-8"), "ALPHA\nb2\ndelta\n", again.text)

    def test_old_text_from_before_the_change_is_refused_as_not_found(self):
        p = self._make()
        p.write_text("ALPHA\nbeta\ngamma\n", encoding="utf-8")
        r = self.ex.run("edit_file", edit("m.py", old="alpha", new="x"))
        self.assertIn("was not found", r.text)
        self.assertIn("start_line and end_line", r.text)
        self.assertEqual(p.read_text(encoding="utf-8"), "ALPHA\nbeta\ngamma\n")

    def test_a_file_never_read_is_refused_until_a_ranged_read(self):
        p = self.put("pre.py", "".join(f"line {i}\n" for i in range(1, 31)))
        r = self.ex.run("edit_file", edit("pre.py", old="line 5\n", new="five\n"))
        self.assertIn("has not been read in this run", r.text)
        self.assertIn("start_line and end_line", r.text)
        self.assertNotIn("five", p.read_text(encoding="utf-8"))
        self.ex.run("read_file", {"path": "pre.py", "start_line": 3, "end_line": 8})
        self.assertEqual(self.ex.run("edit_file", edit("pre.py", old="line 5\n", new="five\n")).status, "ok")
        self.assertIn("five\n", p.read_text(encoding="utf-8"))

    def test_write_file_after_an_outside_change_is_still_refused(self):
        p = self._make()
        p.write_text("ALPHA\nbeta\ngamma\n", encoding="utf-8")
        w = self.ex.run("write_file", {"path": "m.py", "content": "x\n"})
        self.assertIn("changed since it was last read", w.text)
        self.assertEqual(p.read_text(encoding="utf-8"), "ALPHA\nbeta\ngamma\n")
