"""Build 84 W4 (NEXT_BUILD 225 rule 6, item 177a): job runs go through the Notifier, and Telegram alert text is not blocked by
Braveheart alone. Fakes only: a fake Telegram API and a mock notifier; nothing real is sent."""

from __future__ import annotations

import time
import unittest
from types import SimpleNamespace
from unittest import mock

from trigami.notify.notifier import kind_for
from trigami.ui import runner as runner_mod

from . import test_phone as tp
from .test_phone import PhoneCase


def _runner(app):
    r = runner_mod.Runner.__new__(runner_mod.Runner)
    r.app = app
    return r


class JobNoticeTests(PhoneCase):
    def packet(self, state, reason=""):
        return SimpleNamespace(id="job1", state=state, reason=reason, goal="SECRET GOAL")

    def test_each_end_state_reaches_the_notifier_with_the_right_kind(self):
        n = self.app.notifier
        seen = []
        n.run_ended = lambda summary, chat, proj: seen.append(kind_for(summary))
        r = _runner(self.app)
        for state in ("done", "failed", "stopped"):
            r._job_notice(self.packet(state))
        self.assertEqual(seen, ["run_finished", "run_failed", "run_stopped"])

    def test_live_states_send_nothing(self):
        self.app.notifier.run_ended = mock.Mock()
        r = _runner(self.app)
        for state in ("planning", "running", "waiting"):
            r._job_notice(self.packet(state))
        self.app.notifier.run_ended.assert_not_called()

    def test_notice_text_has_no_goal_or_reason(self):
        self.app.notifier.synchronous = True
        events = []
        orig = self.app.bus.publish
        self.app.bus.publish = lambda k, d=None, *a, **kw: (events.append((k, d)), orig(k, d, *a, **kw))[1]
        _runner(self.app)._job_notice(self.packet("failed", "secret reason"))
        notices = [d for k, d in events if k == "notice"]
        self.assertEqual(len(notices), 1)
        self.assertNotIn("SECRET", str(notices))
        self.assertNotIn("secret reason", str(notices))
        self.assertEqual(notices[0]["kind"], "run_failed")

    def test_no_double_telegram(self):
        self.pair()
        self.app.notifier.synchronous = True
        base = len(self.fake.sent)  # the pairing's own "Connected" message
        r = _runner(self.app)
        r._job_notice(self.packet("done"))
        time.sleep(0.3)
        self.assertEqual(len(self.fake.sent), base)  # the notifier's Telegram channel sends nothing itself
        r._job_phone(self.packet("done"))
        tp.wait_for(lambda: len(self.fake.sent) == base + 1)
        time.sleep(0.2)
        self.assertEqual(len(self.fake.sent), base + 1)


class AlertsUnderBraveheartTests(PhoneCase):
    def texts(self):
        return [m for m in self.fake.sent if "reply_markup" not in m and "stopped" in m.get("text", "")]

    def test_braveheart_alone_does_not_block_alert_text(self):
        self.pair()
        self.app.set_braveheart(True)
        self.assertTrue(self.bridge.blocked_reason())  # cards stay paused
        self.assertTrue(self.bridge.notify_text("P: the job stopped."))
        tp.wait_for(lambda: self.texts())

    def test_another_auto_allow_flag_still_blocks_alert_text(self):
        self.pair()
        self.set_policy(shell="allow-all")
        self.assertFalse(self.bridge.notify_text("P: the job stopped."))
        time.sleep(0.3)
        self.assertEqual(self.texts(), [])

    def test_another_flag_plus_braveheart_still_blocks(self):
        self.pair()
        self.set_policy(shell="allow-all")
        self.app.set_braveheart(True)
        self.assertFalse(self.bridge.notify_text("P: the job stopped."))

    def test_cards_and_taps_stay_gated_under_braveheart(self):
        self.pair()
        cid, _out, _t = self.ask()
        self.card()
        self.app.set_braveheart(True)
        before = len([m for m in self.fake.sent if "reply_markup" in m])
        self.bridge._do_send({"id": "other", "tool": "shell", "shown": "{}", "reason": "r", "rule": "shell.confirm"})
        self.assertEqual(len([m for m in self.fake.sent if "reply_markup" in m]), before)
        self.fake.tap(cid, True)
        time.sleep(0.4)
        self.assertEqual(self.fake.answers, [])

    def test_autostart_runs_the_sender_under_braveheart(self):
        self.pair()
        self.bridge.shutdown()
        self.app.set_braveheart(True)
        self.bridge.autostart()
        self.assertIsNotNone(self.bridge._poller)
        self.assertTrue(self.bridge.notify_text("P: the job stopped."))
        tp.wait_for(lambda: self.texts())


if __name__ == "__main__":
    unittest.main()
