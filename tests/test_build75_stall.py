"""Build 75, item 162: a round of many shell calls and writes that ended "no file was written" (the test agent's HelpDesk run).

The last call of that round was a write_file, and the stop was decided on that very call: it was the sixth call with no
progress after the fallback model's step, so the write itself was judged "not new work". The only writes the tracker
does not count are the same bytes again; the fix makes "the same bytes" mean what the file holds now, so going back to an
older version (A, B, A) is a change and counts."""

import unittest

from trigami.track import STATUS_STALL

from . import test_agent


class Turn5Shape(test_agent.Base):
    def agent(self, help_state="spent"):
        a = self.make_agent()
        self.hints = 0

        def hint():
            self.hints += 1

        a.provider.note_stuck_hint = hint
        a.provider.next_stuck_help = lambda: help_state
        a.provider.run_help_summary = lambda: "1 hint and 1 step by the fallback model"
        a.executor.toolbox.specs.pop("web_search", None)  # no look-up nudges: the help states alone decide
        return a

    def shells(self, a, n):
        for i in range(n):
            a._note_progress("shell", "ok", f"output line {i}", {"command": f"python -m pytest t{i}"})

    def write(self, a, path, content):
        a._note_progress("write_file", "ok", f"wrote {len(content)} bytes", {"path": path, "content": content})

    def test_a_new_write_after_six_failing_shells_resets_the_count(self):
        a = self.agent()
        self.write(a, "tests/test_rules.py", "v1")
        self.shells(a, 5)
        self.write(a, "tests/conftest.py", "c1")  # new file: progress even though it is the sixth call
        self.assertIsNone(a._stop)
        self.assertEqual(a._since_progress, 0)

    def test_going_back_to_an_older_version_of_a_file_is_a_change(self):
        a = self.agent()
        self.write(a, "tests/test_rules.py", "A")
        self.write(a, "tests/test_rules.py", "B")
        self.shells(a, 5)
        self.write(a, "tests/test_rules.py", "A")  # the file changes back: that is work, not a repeat
        self.assertEqual(a._since_progress, 0)
        self.assertIsNone(a._stop)

    def test_the_same_bytes_again_still_do_not_count_and_a_true_stall_still_stops(self):
        a = self.agent()
        self.write(a, "tests/test_rules.py", "A")
        self.shells(a, 5)
        self.write(a, "tests/test_rules.py", "A")  # identical to what the file holds: not progress
        self.assertIsNotNone(a._stop)
        self.assertEqual(a._stop[0], STATUS_STALL)
        self.assertIn("used up", a._stop[1])

    def test_a_long_stretch_with_a_write_in_the_middle_does_not_stop_while_help_is_left(self):
        a = self.agent("question")
        self.shells(a, 10)
        self.write(a, "tests/test_rules.py", "A")
        self.shells(a, 5)
        self.assertIsNone(a._stop)

    def test_append_after_a_full_write_is_a_change(self):
        a = self.agent()
        self.write(a, "f.py", "A")
        self.shells(a, 5)
        a._note_progress("write_file", "ok", "wrote", {"path": "f.py", "content": "A", "append": True})
        self.assertEqual(a._since_progress, 0)
        self.shells(a, 5)
        self.write(a, "f.py", "A")  # a full write of text the file no longer holds
        self.assertEqual(a._since_progress, 0)


if __name__ == "__main__":
    unittest.main()
