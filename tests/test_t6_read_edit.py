"""2.0 (T6): read_file counts as read only what it showed (S9), and edit_file accepts a whitespace-only mismatch at exactly one place.
Temp folders only; no network, no real config home."""

from __future__ import annotations

from trigami import nextstep
from trigami.executor import Executor
from trigami.tools import Toolbox

from tests.test_build81_edit_file import Base, edit


def body(n):
    return "".join(f"line {i}\n" for i in range(1, n + 1))


class CutRead(Base):
    def setUp(self):
        super().setUp()
        pol = self.policy()
        self.ex = Executor(pol, Toolbox(self.ws, guard=pol.guard, read_max_bytes=200), confirm=lambda n, a, r: True)

    def test_cut_read_is_numbered_and_names_the_range_arguments(self):
        self.put("big.py", body(100))
        t = self.ex.run("read_file", {"path": "big.py"}).text
        first = t.splitlines()
        self.assertTrue(first[0].startswith("big.py: lines 1-"), t)
        self.assertEqual(first[1], "   1| line 1")
        self.assertIn("[file truncated: 100 lines total", t)
        self.assertIn("start_line and end_line", t)
        self.assertNotIn("line 100", t)

    def test_cut_read_allows_edit_but_not_a_whole_write(self):
        p = self.put("big.py", body(100))
        self.ex.run("read_file", {"path": "big.py"})
        w = self.ex.run("write_file", {"path": "big.py", "content": "x\n"})
        self.assertIn("read big.py first: only part of it was read", w.text)
        self.assertIn(nextstep.MARK + "read the lines not yet shown", w.text)
        self.assertEqual(p.read_text(), body(100))
        r = self.ex.run("edit_file", edit("big.py", old="line 3\n", new="three\n"))
        self.assertEqual(r.status, "ok", r.text)
        self.assertIn("three", p.read_text())
        w = self.ex.run("write_file", {"path": "big.py", "content": "x\n"})  # an edit does not make the rest "seen"
        self.assertIn("only part of it was read", w.text)

    def test_ranges_that_cover_every_line_count_as_a_whole_read(self):
        p = self.put("big.py", body(30))
        self.ex.run("read_file", {"path": "big.py", "start_line": 11, "end_line": 20})  # each range fits the 200-byte cap
        self.ex.run("read_file", {"path": "big.py", "start_line": 1, "end_line": 10})
        self.assertIn("only part", self.ex.run("write_file", {"path": "big.py", "content": "x\n"}).text)
        self.assertNotIn("truncated", self.ex.run("read_file", {"path": "big.py", "start_line": 21, "end_line": 30}).text)
        self.assertTrue(self.ex.run("write_file", {"path": "big.py", "content": "x\n"}).text.startswith("wrote"))
        self.assertEqual(p.read_text(), "x\n")

    def test_ranges_of_different_bytes_do_not_add_up(self):
        p = self.put("big.py", body(30))
        self.ex.run("read_file", {"path": "big.py", "start_line": 1, "end_line": 10})
        self.ex.run("read_file", {"path": "big.py", "start_line": 11, "end_line": 20})
        p.write_text(body(30).replace("line 2\n", "LINE 2\n"))
        self.ex.run("read_file", {"path": "big.py", "start_line": 21, "end_line": 30})
        self.assertIn("only part", self.ex.run("write_file", {"path": "big.py", "content": "x\n"}).text)

    def test_a_range_read_cut_by_bytes_counts_only_the_lines_shown(self):
        self.put("big.py", body(100))
        t = self.ex.run("read_file", {"path": "big.py", "start_line": 1, "end_line": 100}).text
        self.assertIn("100 lines total. Use read_file with start_line=", t)
        self.assertIn("only part", self.ex.run("write_file", {"path": "big.py", "content": "x\n"}).text)

    def test_one_very_long_line_is_cut_and_counts_as_a_part_read(self):
        for name, data in (("min.js", "x" * 1000), ("two.js", "x" * 1000 + "\ny\n")):
            self.put(name, data)
            t = self.ex.run("read_file", {"path": name}).text
            self.assertLess(len(t.encode("utf-8")), 400, t)
            self.assertIn("[file truncated: line 1 is longer than 200 bytes", t)
            self.assertIn("only part of it was read", self.ex.run("write_file", {"path": name, "content": "z\n"}).text)
            self.assertEqual(self.ex.run("edit_file", edit(name, old="xxx" * 333 + "x", new="q")).status, "ok")


class FullRead(Base):
    def setUp(self):
        super().setUp()
        self.ex = self.executor()

    def test_whole_read_is_unchanged_and_allows_a_write(self):
        p = self.put("a.py", body(5))
        self.assertEqual(self.ex.run("read_file", {"path": "a.py"}).text, body(5))
        self.assertEqual(self.ex.run("write_file", {"path": "a.py", "content": "x\n"}).status, "ok")
        self.assertEqual(p.read_text(), "x\n")

    def test_a_range_covering_every_line_allows_a_write(self):
        self.put("a.py", body(5))
        self.ex.run("read_file", {"path": "a.py", "start_line": 1})
        self.assertEqual(self.ex.run("write_file", {"path": "a.py", "content": "x\n"}).status, "ok")

    def test_unread_file_keeps_the_old_refusal(self):
        self.put("a.py", body(5))
        self.assertIn("has not been read in this run", self.ex.run("write_file", {"path": "a.py", "content": "x\n"}).text)

    def test_schema_describes_the_range_arguments(self):
        spec = Toolbox(self.ws).specs["read_file"].schema()
        props = str(spec)
        self.assertIn("first line, 1-based", props)
        self.assertIn("last line, inclusive", props)


PY = "def f(x):\n    if x:\n        return 1\n    return 0\n"


class WhitespaceEdit(Base):
    def setUp(self):
        super().setUp()
        self.ex = self.executor()

    def go(self, rel, **kw):
        self.ex.run("read_file", {"path": rel})
        return self.ex.run("edit_file", edit(rel, **kw))

    def test_wrong_indentation_one_match_is_applied_and_reindented(self):
        p = self.put("a.py", PY)
        r = self.go("a.py", old="if x:\n    return 1\n", new="if x:\n    return 2\nprint(x)\n")
        self.assertEqual(r.status, "ok", r.text)
        self.assertIn("matched line 2 only after ignoring indentation", r.text)
        self.assertIn("re-indented", r.text)
        self.assertEqual(p.read_text(), "def f(x):\n    if x:\n        return 2\n    print(x)\n    return 0\n")

    def test_too_much_indentation_is_taken_off_new_text(self):
        p = self.put("a.py", PY)
        r = self.go("a.py", old="        if x:\n            return 1", new="        if x:\n            return 3")
        self.assertEqual(r.status, "ok", r.text)
        self.assertEqual(p.read_text(), PY.replace("return 1", "return 3"))

    def test_trailing_spaces_and_crlf(self):
        p = self.put("c.py", "a = 1   \r\nb = 2\r\nc = 3\r\n")
        r = self.go("c.py", old="a = 1\nb = 2\n", new="a = 10\nb = 20\n")
        self.assertEqual(r.status, "ok", r.text)
        self.assertNotIn("re-indented", r.text)
        self.assertEqual(p.read_bytes(), b"a = 10\r\nb = 20\r\nc = 3\r\n")

    def test_preview_matches_the_real_edit(self):
        p = self.put("a.py", PY)
        self.ex.run("read_file", {"path": "a.py"})
        args = edit("a.py", old="if x:\n    return 1\n", new="if x:\n    return 5\n")
        preview = self.ex.toolbox.edit_preview(args)
        self.assertIsNotNone(preview)
        self.assertEqual(self.ex.run("edit_file", args).status, "ok")
        self.assertEqual(preview, p.read_text())

    def test_several_whitespace_matches_keep_todays_answer(self):
        p = self.put("a.py", "  x = 1\n    x = 1\n")
        r = self.go("a.py", old="x = 1 \n", new="y\n")
        self.assertIn("old_text was not found", r.text)
        self.assertIn("spaces, tabs or line breaks differ", r.text)
        self.assertEqual(p.read_text(), "  x = 1\n    x = 1\n")

    def test_an_uneven_indent_shift_is_refused(self):
        src = "if x:\n    do_it()\n    more()\n"
        p = self.put("a.py", src)
        r = self.go("a.py", old="if x:\n  do_it()", new="if x:\n  done()")
        self.assertIn("old_text was not found", r.text)
        self.assertEqual(p.read_text(), src)

    def test_no_match_keeps_todays_answer(self):
        p = self.put("a.py", PY)
        r = self.go("a.py", old="    if y:\n", new="if z:\n")
        self.assertIn("old_text was not found", r.text)
        self.assertEqual(p.read_text(), PY)

    def test_text_inside_a_line_must_still_match(self):
        p = self.put("a.py", "a  =  1\n")
        r = self.go("a.py", old="a = 1\n", new="a = 2\n")
        self.assertIn("old_text was not found", r.text)
        self.assertEqual(p.read_text(), "a  =  1\n")

    def test_exact_match_is_unchanged(self):
        self.put("a.py", PY)
        r = self.go("a.py", old="return 0", new="return 9")
        self.assertEqual(r.text.splitlines()[0], "Edited a.py: line 4 (+1 -1)")
