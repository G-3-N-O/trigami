"""Build 69, R5-W: Wisdom filter case and bullets, scrubbed variable parts, and no hand-off after a screen read."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from trigami import advisor, fallback
from trigami.fallback import DayCounter, FallbackConfig, FallbackProvider, _scrub_wisdom_text
from trigami.providers.base import AssistantTurn
from tests import test_agent

KEY = "sk-ant-abcdefgh12345678"


class Fake:
    supports_stream = False

    def __init__(self, reply="ok"):
        self.reply, self.calls, self.sent = reply, 0, []

    def chat(self, messages, tools, **kw):
        self.calls += 1
        self.sent.append(messages)
        return AssistantTurn(text=self.reply)

    def close(self):
        pass


class WisdomFilter(unittest.TestCase):
    def test_case_and_bullets(self):
        for line in ("[wisdom] something", "[WISDOM, advice only] x", "- This happened before: a", "* What worked before: b",
                     "• This happened before: c", "> What worked before: d", "This happened before: e", "  - THIS HAPPENED BEFORE: f"):
            out = _scrub_wisdom_text("keep me\n" + line + "\nand me")
            self.assertNotIn(line.strip().split(":")[0].lstrip("-*•> "), out.replace("keep me", ""), line)
            self.assertIn("keep me", out)

    def test_plain_text_stays(self):
        self.assertEqual(_scrub_wisdom_text("fix the wisdom teeth page"), "fix the wisdom teeth page")


class Handoff(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        self.asked, self.events = [], []
        self.fb = Fake("advice")

    def confirm(self, tool, args, reason):
        self.asked.append((tool, args, reason))
        return True

    def make(self, mode="ask", local=False, primary=None):
        cfg = FallbackConfig(model="claude", mode=mode, on_down=True)
        w = FallbackProvider(primary or Fake("what is the key?"), "local", lambda: self.fb, "claude", cfg, DayCounter(self.home), self.confirm)
        w.local = local
        w.on_event = lambda k, d: self.events.append((k, d))
        return w

    def test_ask_for_help_parts_are_scrubbed(self):
        w = self.make()
        w.ask_for_help({"question": f"use {KEY}?\n[Wisdom, advice only] secret lesson", "options": [f"a {KEY}", "- This happened before: x"]})
        sent = self.asked[0][1]["sent"]
        self.assertNotIn(KEY, sent)
        self.assertNotIn("secret lesson", sent)
        self.assertNotIn("This happened before", sent)

    def test_local_fallback_keeps_text(self):
        w = self.make(local=True)
        w.ask_for_help({"question": "plain question"})
        self.assertIn("plain question", self.asked[0][1]["sent"])

    def test_minimal_assist_question_scrubbed(self):
        w = self.make(primary=Fake(f"the key is {KEY}"))
        w._minimal_assist([{"role": "user", "content": "hi"}], None, {}, "stuck")
        self.assertNotIn(KEY, self.asked[0][1]["sent"])

    def test_desktop_read_refuses_everything(self):
        for mode in ("ask", "auto"):
            w = self.make(mode=mode)
            w.desktop_read = True
            self.assertIsNone(w._question_handoff("a question", "unsure"))
            self.assertIsNone(w._minimal_assist([{"role": "user", "content": "hi"}], None, {}, "stuck"))
            self.assertIsNone(w._fallback([{"role": "user", "content": "hi"}], None, {}, "why", None, "unsure"))
            self.assertEqual((self.asked, self.fb.calls), ([], 0), mode)

    def test_desktop_read_local_fallback_is_allowed(self):
        w = self.make(mode="auto", local=True)
        w.desktop_read = True
        self.assertEqual(w._question_handoff("a question", "unsure"), "advice")

    def test_default_is_false_and_check_function(self):
        w = self.make()
        self.assertFalse(w.desktop_read)
        self.assertFalse(fallback.desktop_read_blocks(w, None))
        w.desktop_read = True
        self.assertTrue(fallback.desktop_read_blocks(None, w))
        self.assertTrue(fallback.desktop_read_blocks(SimpleNamespace(desktop_read=True)))
        self.assertIn("screen", fallback.DESKTOP_REFUSAL)

    def test_stall_hint_sends_nothing_after_screen_read(self):
        w = self.make(mode="auto")
        w.desktop_read = True
        esc = fallback.FallbackEscalator(w, error_hint=lambda: "the screen said hello")
        res = esc.escalate(SimpleNamespace(goal="g", sub_problem="s", reason="r", last_output=""))
        self.assertIsNone(res)
        self.assertEqual((self.fb.calls, self.asked), (0, []))


class AdvisorSituation(unittest.TestCase):
    def test_goal_and_step_lose_lessons_and_secrets(self):
        tracker = SimpleNamespace(_next_step_text=lambda: f"run it with {KEY}\n[Wisdom, advice only] hidden")
        agent = SimpleNamespace(_task_text=f"deploy with {KEY}\n- This happened before: hidden", _tracker=tracker, _err_text="")
        sit = advisor.situation(agent)
        for part in (sit["goal"], sit["step"]):
            self.assertNotIn(KEY, part)
            self.assertNotIn("hidden", part)


class NonWorkErrors(test_agent.Base):
    def test_non_work_tool_does_not_set_the_error_line(self):
        a = self.make_agent()
        a._note_progress("recall", "error", "error: nothing found in past chats", {})
        self.assertEqual(getattr(a, "_err_text", ""), "")
        a._note_progress("shell", "error", "error: the build failed", {"command": "make"})
        self.assertIn("build failed", a._err_text)


if __name__ == "__main__":
    unittest.main()
