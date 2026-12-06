"""Build 76 (item 174): the hand-over card nobody answers. (a) plain wording, (b) the phone alert for a waiting card, (c) a timed-out
card does not count as asked (at most 2 per run). Fakes only: no network, no real push service."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from trigami.fallback import (CARD_TIMEOUTS_PER_TASK, DayCounter, FALLBACK_STEP_RULE, FallbackConfig, FallbackProvider)
from trigami.providers.base import AssistantTurn

from . import test_build44_notify as t44


class Fake:
    supports_stream = False

    def __init__(self, *replies):
        self.replies = list(replies) or ["ok"]
        self.calls = 0

    def chat(self, messages, tools, **kw):
        r = self.replies[min(self.calls, len(self.replies) - 1)]
        self.calls += 1
        return AssistantTurn(text=r)

    def close(self):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name).resolve()
        self.events, self.cards = [], []
        self.resolution = "timeout"  # what the next card ends as: "timeout", "no" or "yes"

    def confirm(self, tool, args, reason):
        self.cards.append(args)
        if self.resolution == "yes":
            return True
        args["_resolved_by"] = "timeout" if self.resolution == "timeout" else "user"
        return False

    def make(self, fb=None, mode="ask"):
        cfg = FallbackConfig(model="claude-code", mode=mode, on_down=True)
        w = FallbackProvider(Fake("a question"), "local", lambda: fb or Fake("use return 0"), "claude-code", cfg,
                             DayCounter(self.home), self.confirm)
        w.on_event = lambda kind, data: self.events.append((kind, data))
        return w

    def warnings(self):
        return [d["message"] for k, d in self.events if k == "warning"]


class WordingTests(Base):
    def test_timed_out_question_card_says_nobody_answered_and_nothing_was_sent(self):
        w = self.make()
        w.ask_for_help({"question": "Why does the import fail?"})
        msg = self.warnings()[0]
        self.assertIn("Nobody answered the question on the page in time", msg)
        self.assertIn("nothing was sent to claude-code", msg)
        self.assertIn("set Before handing over to Do it automatically in Settings", msg)
        self.assertNotIn("got no answer to its card", msg)
        self.assertEqual(w.last_outcome, "timeout")

    def test_a_no_keeps_the_old_declined_wording(self):
        self.resolution = "no"
        w = self.make()
        w.ask_for_help({"question": "Why does the import fail?"})
        self.assertEqual(self.warnings()[0], "fallback to claude-code declined")

    def test_settings_label_is_the_real_one(self):
        js = (Path(__file__).resolve().parent.parent / "trigami" / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn('selectField("Before handing over", "fb-mode", [["ask", "Ask me first"], ["auto", "Do it automatically"]]', js)

    def test_display_for_this_card_kind_only(self):
        js = (Path(__file__).resolve().parent.parent / "trigami" / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn('"No answer in time (nothing was sent)"', js)
        self.assertIn('q.c.tool === "model_fallback"', js)
        self.assertIn('" (no answer in time)"', js)  # every other card kind keeps "Denied (no answer in time)"
        tui = (Path(__file__).resolve().parent.parent / "trigami" / "tui" / "app.py").read_text(encoding="utf-8")
        self.assertIn("No answer in time (nothing was sent)", tui)
        self.assertIn("Denied ({'no answer in time' if by == 'timeout' else by})", tui)


class StuckAskedTests(Base):
    def test_first_timeout_does_not_count_as_asked_second_does(self):
        w = self.make()
        w.ask_for_help({"question": "q1?"})
        self.assertFalse(w._stuck_asked)
        w._help_used = False  # the next step
        w.ask_for_help({"question": "q2?"})
        self.assertEqual(CARD_TIMEOUTS_PER_TASK, 2)
        self.assertTrue(w._stuck_asked)

    def test_step_card_timeout_follows_the_same_rule(self):
        w = self.make()
        msgs = [{"role": "user", "content": "do it"}]
        self.assertIsNone(w._fallback(msgs, None, {}, "stuck here", None, "stuck"))
        self.assertFalse(w._stuck_asked)
        self.assertIsNone(w._fallback(msgs, None, {}, "stuck here", None, "stuck"))
        self.assertTrue(w._stuck_asked)

    def test_a_no_counts_as_asked_at_once(self):
        self.resolution = "no"
        w = self.make()
        w.ask_for_help({"question": "q1?"})
        self.assertTrue(w._stuck_asked)

    def test_an_answered_card_is_unchanged(self):
        self.resolution = "yes"
        w = self.make()
        out = w.ask_for_help({"question": "q1?"})
        self.assertIn("use return 0", out)
        self.assertFalse(w._stuck_asked)

    def test_a_resume_carries_the_timeout_count(self):
        w = self.make()
        w.ask_for_help({"question": "q1?"})
        w._help_used = False
        w.ask_for_help({"question": "q2?"})
        self.assertTrue(w._stuck_asked)
        count = w.task_card_timeouts()
        self.assertEqual(count, 2)
        w.new_run()  # a resumed run is a new run, then the runner restores the task's count
        w.restore_card_timeouts(count)
        self.assertEqual(w._card_timeouts, 2)
        self.assertTrue(w._stuck_asked)  # run 2 counts as asked: no 3rd card waits

    def test_one_timeout_carries_and_the_next_one_in_the_resume_counts_as_asked(self):
        w = self.make()
        w.ask_for_help({"question": "q1?"})
        w.new_run()
        w.restore_card_timeouts(1)
        self.assertEqual(w._card_timeouts, 1)
        self.assertFalse(w._stuck_asked)
        w.ask_for_help({"question": "q2?"})
        self.assertTrue(w._stuck_asked)

    def test_a_new_task_starts_at_zero(self):
        w = self.make()
        w.ask_for_help({"question": "q1?"})
        w.new_run()  # no restore: the person started a new task
        self.assertEqual(w.task_card_timeouts(), 0)
        self.assertFalse(w._stuck_asked)

    def test_the_count_is_packed_and_applied_for_jobs(self):
        from trigami.job.headless import apply_base, pack_base
        from trigami.agent import Agent
        a = Agent.__new__(Agent)
        a.provider, a.card_timeouts, a.help_counts, a.base, a.review_cycles = None, 2, None, None, 0
        self.assertEqual(a.task_card_timeouts(), 2)
        packed = pack_base(a)
        self.assertEqual(packed["card_timeouts"], 2)
        b = Agent.__new__(Agent)
        apply_base(b, packed)
        self.assertEqual(b.card_timeouts, 2)


class WaitingCardAlertTests(t44.NotifierCase):
    def test_a_waiting_hand_over_card_sends_the_phone_alert_without_its_text(self):
        """The broker's own path: a model_fallback card raised by ask mode reaches the phone as "<project> needs your OK"."""
        self.n.attach_broker()
        secret = "FILETEXT-ZEBRA-do-not-send def hidden(): pass"
        result = {}
        card = {"from": "local", "to": "claude-code", "sent": secret, "files": ["a.py"]}
        pending = self.app.broker._ask_pending("run1", lambda: False, "model_fallback", secret, "Send this to claude-code?",
                                               FALLBACK_STEP_RULE, True, None, args=card, timeout_s=0.3)
        result["by"] = pending.by
        self.assertEqual(result["by"], "timeout")  # nobody answered
        self.assertEqual(card["_resolved_by"], "timeout")
        self.assertEqual(len(self.transport.calls), 1)
        plain = t44.decrypt(self.transport.calls[0][2], self.priv, self.auth)
        self.assertIn(b"needs your OK", plain)
        self.assertNotIn(b"ZEBRA", plain)
        self.assertNotIn(b"a.py", plain)
        self.assertNotIn(b"claude-code", plain)

    def test_the_card_waits_the_configured_confirm_timeout(self):
        from trigami.ui.broker import DEFAULT_TIMEOUT_S
        from trigami.ui.store import ADVANCED_DEFAULTS
        self.assertEqual(DEFAULT_TIMEOUT_S, 600.0)
        self.assertEqual(ADVANCED_DEFAULTS["confirm_timeout_s"], 600.0)


class BraveheartAlertTests(t44.NotifierCase):
    """Build 76: under braveheart the broker still leaves hand-over cards (locked, never auto-answered) waiting 600 s; the alert must go."""

    def setUp(self):
        super().setUp()
        self.n.attach_broker()
        from trigami.bhlines import BHLines, upgrade_defaults
        self.app.broker.set_lines(BHLines(upgrade_defaults(False), unanswered="refuse"))  # build 84: the line "Ask before sending text to a paid model" is on
        self.app.broker.braveheart = True
        self.app.braveheart = True
        self.addCleanup(setattr, self.app.broker, "braveheart", False)
        self.addCleanup(setattr, self.app, "braveheart", False)

    def test_braveheart_on_hand_over_card_still_alerts_without_its_text(self):
        card = {"from": "local", "to": "claude-code", "sent": "FILETEXT-ZEBRA", "files": ["a.py"]}
        pending = self.app.broker._ask_pending("run1", lambda: False, "model_fallback", "FILETEXT-ZEBRA", "Send?",
                                               FALLBACK_STEP_RULE, True, None, args=card, timeout_s=0.3)
        self.assertEqual(pending.by, "timeout")  # braveheart did not press it
        self.assertEqual(len(self.transport.calls), 1)
        plain = t44.decrypt(self.transport.calls[0][2], self.priv, self.auth)
        self.assertIn(b"needs your OK", plain)
        self.assertNotIn(b"ZEBRA", plain)
        self.assertNotIn(b"a.py", plain)

    def test_braveheart_on_ordinary_card_is_auto_answered_and_silent(self):
        pending = self.app.broker._ask_pending("run1", lambda: False, "run_shell", "echo hi", "run it", "shell.run", False, None,
                                               timeout_s=0.3)
        self.assertTrue(pending.approved)
        self.assertEqual(self.transport.calls, [])


if __name__ == "__main__":
    unittest.main()
