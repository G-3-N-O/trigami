"""Build 85: edit_file shows the changed lines, read_file takes a line range, write_file counts lines added and removed.
Temp folders only; no network, no real config home."""

from __future__ import annotations

import unittest

from tests.test_build81_edit_file import Base, edit


def body(n):
    return "".join(f"line {i}\n" for i in range(1, n + 1))


class EditResult(Base):
    def setUp(self):
        super().setUp()
        self.ex = self.executor()

    def go(self, rel, **kw):
        self.ex.run("read_file", {"path": rel})
        return self.ex.run("edit_file", edit(rel, **kw))

    def test_small_edit_shows_context_numbered(self):
        self.put("a.py", body(20))
        r = self.go("a.py", old="line 10\n", new="ten a\nten b\n")
        self.assertEqual(r.status, "ok", r.text)
        self.assertEqual(r.text.splitlines(), [
            "Edited a.py: lines 10-11 (+2 -1)",
            "   7| line 7", "   8| line 8", "   9| line 9", "  10| ten a", "  11| ten b",
            "  12| line 11", "  13| line 12", "  14| line 13"])

    def test_single_line_wording(self):
        self.put("a.py", body(5))
        r = self.go("a.py", old="line 3", new="three")
        self.assertEqual(r.text.splitlines()[0], "Edited a.py: line 3 (+1 -1)")

    def test_near_file_start_and_end(self):
        self.put("a.py", body(6))
        r = self.go("a.py", old="line 1\n", new="one\n").text.splitlines()
        self.assertEqual(r[1], "   1| one")
        self.assertEqual(r[-1], "   4| line 4")
        r = self.go("a.py", old="line 6\n", new="six\n").text.splitlines()
        self.assertEqual(r[1], "   3| line 3")
        self.assertEqual(r[-1], "   6| six")

    def test_big_region_is_capped_with_first_and_last_lines(self):
        self.put("a.py", body(80))
        new = "".join(f"new {i}\n" for i in range(1, 61))
        old = "".join(f"line {i}\n" for i in range(10, 20))
        r = self.go("a.py", old=old, new=new).text.splitlines()
        self.assertEqual(r[0], "Edited a.py: lines 10-69 (+60 -10)")
        self.assertEqual(len(r), 1 + 31)
        self.assertEqual(r[1], "   7| line 7")
        self.assertIn("... (36 lines not shown) ...", r)
        self.assertEqual(r[-1], "  72| line 22")

    def test_long_lines_are_cut(self):
        self.put("a.py", "x" * 5000 + "\nold\n")
        r = self.go("a.py", old="old", new="new").text
        self.assertLess(len(r), 600)

    def test_failures_stay_as_they_were(self):
        self.put("a.py", "a\na\n")
        self.ex.run("read_file", {"path": "a.py"})
        self.assertIn("matches 2 places", self.ex.run("edit_file", edit("a.py", old="a", new="b")).text)
        self.assertIn("was not found", self.ex.run("edit_file", edit("a.py", old="zzz", new="b")).text)

    def test_replace_all_stays_one_line(self):
        self.put("a.py", "a\na\n")
        r = self.go("a.py", old="a", new="b", replace_all=True)
        self.assertEqual(len(r.text.splitlines()), 1)
        self.assertTrue(r.text.startswith("Edited a.py: replaced 2 matches"))


class RangedRead(Base):
    def setUp(self):
        super().setUp()
        self.ex = self.executor()

    def test_ranged_read(self):
        self.put("a.py", body(30))
        r = self.ex.run("read_file", {"path": "a.py", "start_line": 5, "end_line": 7})
        self.assertEqual(r.text, "a.py: lines 5-7 of 30\n   5| line 5\n   6| line 6\n   7| line 7")

    def test_open_ends_and_clamping(self):
        self.put("a.py", body(4))
        self.assertEqual(self.ex.run("read_file", {"path": "a.py", "start_line": 3}).text,
                         "a.py: lines 3-4 of 4\n   3| line 3\n   4| line 4")
        self.assertEqual(self.ex.run("read_file", {"path": "a.py", "end_line": 99}).text.splitlines()[0], "a.py: lines 1-4 of 4")
        self.assertIn("past the end", self.ex.run("read_file", {"path": "a.py", "start_line": 9}).text)
        self.assertIn("before start_line", self.ex.run("read_file", {"path": "a.py", "start_line": 3, "end_line": 2}).text)
        self.assertIn("whole number", self.ex.run("read_file", {"path": "a.py", "start_line": 0}).text)

    def test_a_refused_ranged_read_does_not_count_as_reading(self):
        self.put("a.py", body(5))
        self.assertIn("past the end", self.ex.run("read_file", {"path": "a.py", "start_line": 999999}).text)
        self.assertIn("read a.py first", self.ex.run("write_file", {"path": "a.py", "content": "x"}).text)

    def test_no_trailing_newline_and_crlf(self):
        self.put("a.py", b"one\r\ntwo\r\nthree")
        self.assertEqual(self.ex.run("read_file", {"path": "a.py", "start_line": 2}).text, "a.py: lines 2-3 of 3\n   2| two\n   3| three")

    def test_unranged_read_is_unchanged(self):
        self.put("a.py", body(3))
        self.assertEqual(self.ex.run("read_file", {"path": "a.py"}).text, body(3))

    def test_ranged_read_satisfies_read_before_edit_and_write(self):
        p = self.put("a.py", body(10))
        self.assertIn("read a.py first", self.ex.run("edit_file", edit("a.py", old="line 2", new="two")).text)
        self.ex.run("read_file", {"path": "a.py", "start_line": 1, "end_line": 2})
        self.assertEqual(self.ex.run("edit_file", edit("a.py", old="line 2", new="two")).status, "ok")
        q = self.put("b.py", body(3))
        self.assertIn("read b.py first", self.ex.run("write_file", {"path": "b.py", "content": "x"}).text)
        self.ex.run("read_file", {"path": "b.py", "start_line": 2})  # 2.0 (S9): a part read is not enough for a whole write
        self.assertIn("only part of it was read", self.ex.run("write_file", {"path": "b.py", "content": "x"}).text)
        self.ex.run("read_file", {"path": "b.py", "start_line": 1, "end_line": 1})  # now every line was shown
        self.assertEqual(self.ex.run("write_file", {"path": "b.py", "content": "x"}).status, "ok")
        self.assertEqual(q.read_text(), "x")
        self.assertIn("two", p.read_text())


class WriteCounts(Base):
    def setUp(self):
        super().setUp()
        self.ex = self.executor()

    def test_replacing_a_file_counts_lines(self):
        self.put("a.py", body(10))
        self.ex.run("read_file", {"path": "a.py"})
        r = self.ex.run("write_file", {"path": "a.py", "content": body(8) + "extra\n"})
        self.assertIn("to a.py (+1 -2)", r.text)

    def test_new_file_and_append_have_no_counts(self):
        self.assertNotIn("(+", self.ex.run("write_file", {"path": "n.py", "content": "x\n"}).text)
        self.ex.run("read_file", {"path": "n.py"})
        self.assertNotIn("(+", self.ex.run("write_file", {"path": "n.py", "content": "y\n", "append": True}).text)

    def test_big_file_skips_the_count(self):
        self.put("big.txt", "x\n" * 600_000)
        self.ex.run("read_file", {"path": "big.txt"})
        self.assertNotIn("(+", self.ex.run("write_file", {"path": "big.txt", "content": "y\n"}).text)


if __name__ == "__main__":
    unittest.main()
