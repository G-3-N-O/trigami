"""2.0 (T6): read_file counts as read only what it showed (S9), and edit_file accepts a whitespace-only mismatch at exactly one place.
Temp folders only; no network, no real config home."""

from __future__ import annotations

from trigami import nextstep
from trigami.executor import Executor
from trigami.tools import Toolbox

from tests.test_build81_edit_file import Base, edit


def body(n):
    return "".join(f"line {i}\n" for i in range(1, n + 1))


class KeepFormat(Base):
    """2.1.4: a whole-file write keeps the line endings and the byte order mark the file has. A model sends plain LF, and a write used to
    turn a Windows file into LF with no way back."""

    def write(self, before: bytes | None, content, **kw):
        ex = self.executor()
        if before is not None:
            self.put("a.js", before)
            ex.run("read_file", {"path": "a.js"})
        res = ex.run("write_file", {"path": "a.js", "content": content, **kw})
        self.assertTrue(res.text.startswith(("wrote", "appended")), res.text)
        return (self.ws / "a.js").read_bytes(), res.text

    def test_a_crlf_file_stays_crlf(self):
        for sent in ("// keep\ntwo\nthree\n", "// keep\r\ntwo\r\nthree\r\n", "// keep\ntwo\r\nthree\n"):
            with self.subTest(sent=sent):
                data, text = self.write(b"// keep\r\nold\r\n", sent)
                self.assertEqual(data, b"// keep\r\ntwo\r\nthree\r\n")
                self.assertIn(f"wrote {len(data)} bytes to a.js (+2 -1)", text)
                self.assertEqual("kept the file's line endings" in text, data != sent.encode())

    def test_an_lf_file_stays_lf(self):
        self.assertEqual(self.write(b"one\nold\n", "one\r\ntwo\n")[0], b"one\ntwo\n")
        data, text = self.write(b"one\nold\n", "one\ntwo")
        self.assertEqual(data, b"one\ntwo")
        self.assertNotIn("kept", text)

    def test_text_that_is_crlf_throughout_is_written_as_sent(self):
        for before in (b"one\nold\n", b"one\nold\r\n"):
            data, text = self.write(before, "one\r\ntwo\r\n")
            self.assertEqual(data, b"one\r\ntwo\r\n")
            self.assertNotIn("kept", text)

    def test_doubled_carriage_returns_are_written_as_one(self):
        """2.1.4: a Glimmer run wrote "\\r\\r\\n" through a whole file, and its tests then read an empty line after every line."""
        for before, sent, want in (
                (b"one\r\nold\r\n", "one\r\r\ntwo\r\r\n", b"one\r\ntwo\r\n"),
                (b"one\r\nold\r\n", "one\ntwo\r\r\r\n", b"one\r\ntwo\r\n"),
                (b"one\nold\n", "one\ntwo\r\r\n", b"one\ntwo\n"),
                (b"one\nold\n", "one\r\r\ntwo\r\n", b"one\r\ntwo\r\n"),  # CRLF throughout once it is read as meant: as sent
                (b"one", "one\r\r\ntwo\r\r\n", b"one\r\ntwo\r\n"),
                (None, "one\r\r\ntwo\r\r\n", b"one\r\ntwo\r\n")):
            with self.subTest(before=before, sent=sent):
                (self.ws / "a.js").unlink(missing_ok=True)
                data, text = self.write(before, sent)
                self.assertEqual(data, want)
                self.assertIn("doubled carriage returns were written as one", text)
                if before and b"\n" in before:
                    self.assertIn("(+1 -1)", text)
        self.assertEqual(self.write(b"one\r\n", "two\r\r\n", append=True)[0], b"one\r\ntwo\r\n")
        self.assertEqual(self.write(b"one\r\n", "a\rb\r\r\n")[0], b"a\rb\r\n")  # a lone CR is not a line break

    def test_a_file_that_has_doubled_carriage_returns_keeps_them(self):
        old = b"one\r\r\nold\r\r\n"
        data, text = self.write(old, "one\r\r\ntwo\r\r\n")
        self.assertEqual(data, b"one\r\r\ntwo\r\r\n")
        self.assertNotIn("doubled", text)
        self.assertEqual(self.write(old, "one\r\ntwo\r\n")[0], b"one\r\ntwo\r\n")  # and they can be taken out
        self.assertEqual(self.edited(old, "old\r\r\n", "new\r\r\n")[0], b"one\r\r\nnew\r\r\n")

    def edited(self, before, old, new):
        ex = self.executor()
        self.put("a.js", before)
        ex.run("read_file", {"path": "a.js"})
        res = ex.run("edit_file", edit("a.js", old=old, new=new))
        self.assertEqual(res.status, "ok", res.text)
        return (self.ws / "a.js").read_bytes(), res.text

    def test_an_edit_writes_doubled_carriage_returns_as_one(self):
        for before, want in ((b"one\r\nold\r\nend\r\n", b"one\r\nnew\r\nmore\r\nend\r\n"), (b"one\nold\nend\n", b"one\nnew\nmore\nend\n")):
            for old in ("old\n", "old\r\r\n"):
                with self.subTest(before=before, old=old):
                    data, text = self.edited(before, old, "new\r\r\nmore\r\r\n")
                    self.assertEqual(data, want)
                    self.assertIn("doubled carriage returns were written as one", text)

    def test_a_mark_that_was_kept_can_be_removed_by_a_command_for_good(self):
        p, ex = self.put("a.js", b"\xef\xbb\xbfone\n"), self.executor()
        ex.run("read_file", {"path": "a.js"})
        res = ex.run("write_file", {"path": "a.js", "content": "one"})
        self.assertIn("(kept the file's byte order mark; a shell command can change that)", res.text)
        p.write_bytes(b"one")
        ex.run("read_file", {"path": "a.js"})
        ex.run("write_file", {"path": "a.js", "content": "two\n"})
        self.assertEqual(p.read_bytes(), b"two\n")

    def test_a_mixed_file_keeps_unchanged_lines_and_uses_the_common_ending_for_the_rest(self):
        old = b"a\r\nb\nc\r\nd\r\n"
        self.assertEqual(self.write(old, "a\nb\nc\nd\n")[0], old)
        self.assertEqual(self.write(old, "a\nb\nnew\nd\nlast")[0], b"a\r\nb\nnew\r\nd\r\nlast")
        self.assertEqual(self.write(b"a\nb\r\nc\n", "x\nb\ny\n")[0], b"x\nb\r\ny\n")

    def test_the_byte_order_mark_stays_and_is_not_doubled(self):
        bom = b"\xef\xbb\xbf"
        data, text = self.write(bom + b"one\r\n", "two\n")
        self.assertEqual(data, bom + b"two\r\n")
        self.assertIn("kept the file's line endings and byte order mark", text)
        self.assertEqual(self.write(bom + b"one\n", "\ufefftwo\n")[0], bom + b"two\n")

    def test_new_files_and_files_without_a_line_break_are_written_as_sent(self):
        self.assertEqual(self.write(None, "one\r\ntwo\n")[0], b"one\r\ntwo\n")
        self.assertEqual(self.write(b"one", "one\r\ntwo\n")[0], b"one\r\ntwo\n")

    def test_an_added_part_takes_the_endings_of_the_file(self):
        self.assertEqual(self.write(b"\xef\xbb\xbfone\r\n", "two\nthree\n", append=True)[0], b"\xef\xbb\xbfone\r\ntwo\r\nthree\r\n")

    def test_the_file_can_be_written_again_and_undone(self):
        """The bookkeeping works on the bytes that were written, not on the text that was sent."""
        p, ex = self.put("a.js", b"one\r\n"), self.executor()
        ex.run("read_file", {"path": "a.js"})
        for text in ("two\n", "three\n"):
            self.assertTrue(ex.run("write_file", {"path": "a.js", "content": text}).text.startswith("wrote"))
        self.assertEqual(p.read_bytes(), b"three\r\n")
        self.assertEqual(ex.run("edit_file", edit("a.js", old="three\n", new="four\nfive\n")).status, "ok")
        self.assertEqual(p.read_bytes(), b"four\r\nfive\r\n")

    def test_a_write_never_grows_past_the_size_limit(self):
        self.put("a.js", b"one\r\n")
        tb = Toolbox(self.ws, guard=self.policy().guard)
        tb.read_file({"path": "a.js"})
        tb.max_edit_bytes = 10
        self.assertTrue(tb.write_file({"path": "a.js", "content": "1234\n1234\n"}).startswith("wrote 10 bytes"))

    CRLF = b"// keep\r\nold\r\n"

    def test_a_file_that_lost_its_line_breaks_gets_its_own_endings_back(self):
        """A model wrote "\\n" out as two characters, so the file on disk was one long line with no ending left to go by."""
        for old, end in ((self.CRLF, b"\r\n"), (b"\xef\xbb\xbf" + self.CRLF, b"\r\n"), (b"// keep\nold\n", b"\n")):
            for how in ("write_file", "edit_file", "append"):
                with self.subTest(old=old, how=how):
                    p, ex = self.put("a.js", old), self.executor()
                    ex.run("read_file", {"path": "a.js"})
                    self.assertTrue(ex.run("write_file", {"path": "a.js", "content": "// keep\\nnew\\n"}).text.startswith("wrote"))
                    self.assertNotIn(b"\n", p.read_bytes())
                    if how == "edit_file":
                        res = ex.run("edit_file", edit("a.js", old="// keep\\nnew\\n", new="// keep\nnew\n"))
                        self.assertNotIn("line endings back", res.text)
                    else:
                        res = ex.run("write_file", {"path": "a.js", "content": "// keep\nnew\n", "append": how == "append"})
                        self.assertEqual("kept the file's line endings" in res.text, end == b"\r\n", res.text)
                    self.assertTrue(p.read_bytes().endswith(b"// keep" + end + b"new" + end), p.read_bytes())
                    self.assertEqual(p.read_bytes().startswith(b"\xef\xbb\xbf"), old.startswith(b"\xef"))

    def test_a_file_that_became_lf_goes_back_to_crlf_when_the_model_sends_it(self):
        for tool, args in (("edit_file", edit("a.js", old="// keep\nold", new="// keep\r\nold")),
                           ("write_file", {"path": "a.js", "content": "// keep\r\nold\n"})):
            with self.subTest(tool=tool):
                p, ex = self.put("a.js", self.CRLF), self.executor()
                ex.run("read_file", {"path": "a.js"})
                p.write_bytes(b"// keep\nold\n")  # a command of the run did this
                ex.run("read_file", {"path": "a.js"})
                res = ex.run(tool, args)
                self.assertEqual(p.read_bytes(), self.CRLF, res.text)
                if tool == "edit_file":
                    self.assertRegex(res.text, r"^Edited a\.js: lines 1-2 \(\+2 -2\); the whole file has its CRLF line endings back")

    def test_a_file_turned_to_lf_on_purpose_stays_lf(self):
        p, ex = self.put("a.js", self.CRLF), self.executor()
        ex.run("read_file", {"path": "a.js"})
        p.write_bytes(b"// keep\nold\n")
        ex.run("read_file", {"path": "a.js"})
        ex.run("edit_file", edit("a.js", old="old\n", new="new\nmore\n"))
        self.assertEqual(p.read_bytes(), b"// keep\nnew\nmore\n")
        ex.run("write_file", {"path": "a.js", "content": "// keep\nlast\n"})
        self.assertEqual(p.read_bytes(), b"// keep\nlast\n")

    def test_a_file_that_started_as_lf_does_not_turn_into_crlf(self):
        p, ex = self.put("a.js", b"// keep\nold\n"), self.executor()
        ex.run("read_file", {"path": "a.js"})
        ex.run("edit_file", edit("a.js", old="// keep\nold", new="// keep\r\nnew"))
        self.assertEqual(p.read_bytes(), b"// keep\nnew\n")

    def test_edit_file_keeps_the_mark_and_the_endings_of_a_mixed_file(self):
        ex = self.executor()
        p = self.put("a.js", b"\xef\xbb\xbfone\r\ntwo\nthree\r\nfour\r\n")
        ex.run("read_file", {"path": "a.js"})
        self.assertEqual(ex.run("edit_file", edit("a.js", old="one", new="1")).status, "ok")
        self.assertEqual(p.read_bytes(), b"\xef\xbb\xbf1\r\ntwo\nthree\r\nfour\r\n")
        self.assertEqual(ex.run("edit_file", edit("a.js", old="two\nthree\nfour", new="two\n3\nfour")).status, "ok")  # old_text spans both kinds
        self.assertEqual(p.read_bytes(), b"\xef\xbb\xbf1\r\ntwo\n3\r\nfour\r\n")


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
