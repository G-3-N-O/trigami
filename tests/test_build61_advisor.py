"""Build 61, 9c: ask_advisor (budget, what leaves, private mode, Braveheart)."""
import unittest
from types import SimpleNamespace

from trigami import advisor


class FakeFallback:
    fallback_name = "big-model"

    def __init__(self, mode="ask", private=None, answer="Use the second way."):
        self.cfg = SimpleNamespace(mode=mode)
        self.private = private
        self.answer = answer
        self.sent = []
        self.budget = 2

    def _question_handoff(self, text, trigger, cancel=None, system=""):
        if self.budget <= 0:
            return None  # the fallback's own task limit
        self.budget -= 1
        self.sent.append((text, trigger))
        return self.answer


class FakeTracker:
    def _next_step_text(self):
        return "fix the backup script"


def agent():
    return SimpleNamespace(_task_text="back up the bot", _err_text="Access is denied", _tracker=FakeTracker())


class AdvisorTests(unittest.TestCase):
    def test_sends_only_the_question_and_a_compact_summary_and_says_data_leaves(self):
        fb = FakeFallback()
        out = advisor.make_runner(fb, agent())({"question": "Which folder should I copy?"})
        text, trigger = fb.sent[0]
        self.assertEqual(trigger, "unsure")  # counted with the fallback's other short questions
        for part in ("Which folder should I copy?", "back up the bot", "fix the backup script", "Access is denied"):
            self.assertIn(part, text)
        self.assertIn("sent to it", out)
        self.assertIn("advice only", out)
        self.assertIn("Use the second way.", out)

    def test_secrets_are_scrubbed_and_a_secret_question_is_not_sent(self):
        fb = FakeFallback()
        a = agent()
        a._err_text = "failed with token=abcdef1234567890abcdef1234567890"
        advisor.make_runner(fb, a)({"question": "why?"})
        self.assertNotIn("abcdef1234567890abcdef1234567890", fb.sent[0][0])
        fb2 = FakeFallback()
        out = advisor.make_runner(fb2, agent())({"question": "use api_key=sk-abcdef1234567890abcdef to log in?"})
        self.assertIn("not sent", out)
        self.assertEqual(fb2.sent, [])

    def test_refused_in_private_mode_and_not_offered(self):
        fb = FakeFallback(private=object())
        self.assertEqual(advisor.make_runner(fb, agent())({"question": "x"}), advisor.PRIVATE_REFUSAL)
        self.assertEqual(fb.sent, [])
        self.assertFalse(advisor.offered(fb, braveheart=False))

    def test_braveheart_needs_the_users_own_auto_choice(self):
        self.assertFalse(advisor.offered(FakeFallback(mode="ask"), braveheart=True))
        self.assertTrue(advisor.offered(FakeFallback(mode="auto"), braveheart=True))
        self.assertTrue(advisor.offered(FakeFallback(mode="ask"), braveheart=False))
        fb = FakeFallback(mode="ask")
        out = advisor.make_runner(fb, agent(), braveheart=True)({"question": "x"})
        self.assertIn("Braveheart", out)
        self.assertEqual(fb.sent, [])

    def test_budget_two_per_task_and_the_fallbacks_own_limit(self):
        fb = FakeFallback()
        ask = advisor.make_runner(fb, agent())
        ask({"question": "one"})
        ask({"question": "two"})
        self.assertIn("already asked", ask({"question": "three"}))
        fb2 = FakeFallback()
        fb2.budget = 0
        self.assertEqual(advisor.make_runner(fb2, agent())({"question": "x"}), advisor.NO_ADVICE)

    def test_no_fallback_no_tool(self):
        self.assertFalse(advisor.offered(None, braveheart=False))
        self.assertFalse(advisor.offered(object(), braveheart=False))

    def test_bad_arguments(self):
        out = advisor.make_runner(FakeFallback(), agent())({"question": " "})
        self.assertTrue(out.startswith("error"))

    def test_tool_text_says_data_leaves(self):
        sp = advisor.spec(FakeFallback(), agent())
        self.assertIn("SENT OFF this computer", sp.description)


if __name__ == "__main__":
    unittest.main()
