"""Build 76, item 169: a Live work lesson line is a reminder ("Remembered from an earlier task: ..."); raw error text shows in plain words."""
import unittest

from trigami import wisdom
from trigami.wisdom import USED_PREFIX, _lesson_line_text, _short


class TestLessonLines(unittest.TestCase):
    def test_prefix_is_a_reminder(self):
        self.assertEqual(USED_PREFIX, "Remembered from an earlier task: ")
        self.assertNotIn("Used a lesson", USED_PREFIX)

    def test_raw_error_text_shows_in_plain_words(self):
        raw = "get-childitem failed with: categoryinfo parsererror parentcontainserrorrecordexception"
        out = _lesson_line_text(raw)
        self.assertEqual(out, "get-childitem failed once before, and a fix is known")
        self.assertNotIn("categoryinfo", out)

    def test_ordinary_problem_unchanged(self):
        t = "a copy stops because the file is locked by another process"
        self.assertEqual(_lesson_line_text(t), t)

    def test_long_line_cut_at_word_break_with_ellipsis(self):
        body = _short(_lesson_line_text("word " * 60), 110)
        self.assertTrue(body.endswith("word…"))
        self.assertLessEqual(len(body), 110)

    def test_record_builds_the_message(self):
        r = wisdom.WisdomRun.__new__(wisdom.WisdomRun)
        r.used, r._uses, r.private, r.run_id = set(), [], True, ""
        r._record([{"id": "x1", "wrong": "powershell failed with: parsererror unexpected token"}], "failure")
        m = r._uses[0]["message"]
        self.assertTrue(m.startswith(USED_PREFIX + "powershell failed once before"), m)
        self.assertTrue(m.endswith("(after a failed step)"))


if __name__ == "__main__":
    unittest.main()
