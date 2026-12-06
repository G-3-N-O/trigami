"""Build 87: the plain run-end words for a run that stopped short of the task's own target."""
import unittest

from trigami.ui.runner import run_end_words


class RunEndWordsTargetTests(unittest.TestCase):
    def test_a_stall_that_missed_the_target_says_so(self):
        final = "Not finished: grade.py shows 97.6%, the task asks at least 98%.\n\nI could not finish this."
        self.assertEqual(run_end_words("stall", 120, final), "Not finished: grade.py shows 97.6%, the task asks at least 98%.")

    def test_an_ordinary_stall_keeps_its_wording(self):
        self.assertTrue(run_end_words("stall", 9, "I could not finish this.").startswith("Stopped: it was stuck"))
        self.assertTrue(run_end_words("stall", 9, "").startswith("Stopped: it was stuck"))

    def test_other_statuses_ignore_the_line(self):
        self.assertTrue(run_end_words("budget", 9, "Not finished: x").startswith("Stopped: it reached the step limit"))
