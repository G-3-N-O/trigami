"""Build 38a: noticing a waiting Windows admin prompt (consent.exe in this session). A fake process list only."""

from __future__ import annotations

import threading
import time
import unittest

from trigami import uacwatch


class ProcFake:
    def __init__(self, rows):
        self.rows = rows

    def __call__(self):
        return list(self.rows)


class PromptOpenTests(unittest.TestCase):
    def test_consent_in_another_session_is_ignored(self):
        lister = ProcFake([("explorer.exe", 10, 1), ("consent.exe", 99, 3)])
        self.assertFalse(uacwatch.prompt_open(lister, session=1))

    def test_consent_in_my_session_is_found(self):
        lister = ProcFake([("explorer.exe", 10, 1), ("CONSENT.EXE", 99, 1)])
        self.assertTrue(uacwatch.prompt_open(lister, session=1))

    def test_other_programs_and_errors_are_not_a_prompt(self):
        self.assertFalse(uacwatch.prompt_open(ProcFake([("winget.exe", 1, 1)]), session=1))
        self.assertFalse(uacwatch.prompt_open(ProcFake([]), session=1))

        def boom():
            raise OSError("no")
        self.assertFalse(uacwatch.prompt_open(boom, session=1))

    def test_the_default_session_is_this_process(self):
        from unittest import mock
        with mock.patch.object(uacwatch, "my_session_id", return_value=6):
            self.assertTrue(uacwatch.prompt_open(ProcFake([("consent.exe", 1, 6)])))
            self.assertFalse(uacwatch.prompt_open(ProcFake([("consent.exe", 1, 7)])))
        with mock.patch.object(uacwatch, "my_session_id", return_value=None):
            self.assertFalse(uacwatch.prompt_open(ProcFake([("consent.exe", 1, 0)])))


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class WatcherStepTests(unittest.TestCase):
    """`step` is one poll; the clock is ours, so the 2 second delay costs nothing."""

    def make(self, rows, answer="", **kw):
        self.clock = Clock()
        self.rows = rows
        self.asked = []
        self.canceled = []
        self.waits = []

        def on_prompt(still_open):
            self.asked.append(still_open())
            return answer
        return uacwatch.PromptWatcher(on_prompt, lambda: self.canceled.append(1), on_wait=self.waits.append,
                                      lister=lambda: list(self.rows), session=1, clock=self.clock, **kw)

    def test_the_alert_waits_for_the_delay(self):
        w = self.make([("consent.exe", 5, 1)])
        seen = w.step(None)
        self.assertEqual((self.asked, w.waiting), ([], False))  # just appeared
        self.clock.t += 1.9
        seen = w.step(seen)
        self.assertEqual(self.asked, [])
        self.clock.t += 0.2
        w.step(seen)
        self.assertEqual(self.asked, [True])  # about 2 seconds: the alert is raised, once
        self.assertEqual(self.waits, [True])
        self.assertTrue(w.waiting)

    def test_a_prompt_in_another_session_never_alerts(self):
        w = self.make([("consent.exe", 5, 4)])
        seen = None
        for _ in range(10):
            self.clock.t += 1
            seen = w.step(seen)
        self.assertEqual((self.asked, self.waits), ([], []))

    def test_a_prompt_that_goes_away_before_the_delay_never_alerts(self):
        w = self.make([("consent.exe", 5, 1)])
        seen = w.step(None)
        self.rows.clear()
        self.clock.t += 5
        self.assertIsNone(w.step(seen))
        self.assertEqual(self.asked, [])

    def test_it_alerts_once_per_prompt_and_again_for_the_next_one(self):
        w = self.make([("consent.exe", 5, 1)])
        seen = w.step(None)
        for _ in range(4):
            self.clock.t += 1
            seen = w.step(seen)
        self.assertEqual(len(self.asked), 1)
        self.rows.clear()
        seen = w.step(seen)
        self.assertEqual(self.waits[-1], False)  # the status line is told the wait is over
        self.rows.append(("consent.exe", 6, 1))
        for _ in range(4):
            self.clock.t += 1
            seen = w.step(seen)
        self.assertEqual(len(self.asked), 2)

    def test_just_me_and_skip_cancel_the_command_and_pc_does_not(self):
        for answer, cancels in ((uacwatch.CHOICE_USER, 1), (uacwatch.CHOICE_SKIP, 1), (uacwatch.CHOICE_PC, 0), ("", 0)):
            w = self.make([("consent.exe", 5, 1)], answer=answer)
            seen = w.step(None)
            self.clock.t += 3
            w.step(seen)
            self.assertEqual(len(self.canceled), cancels, answer)
            self.assertEqual(w.decision, answer if cancels else "", answer)


class WatcherThreadTests(unittest.TestCase):
    def test_the_thread_raises_the_alert_with_a_short_delay(self):
        asked = threading.Event()
        rows = [("consent.exe", 7, 2)]
        w = uacwatch.PromptWatcher(lambda still_open: (asked.set(), "")[1], lambda: None, lister=lambda: list(rows),
                                   session=2, delay_s=0.05, poll_s=0.01)
        with w:
            self.assertTrue(asked.wait(5))
        self.assertFalse(w.waiting)  # leaving the block ends the wait

    def test_no_watcher_does_nothing(self):
        with uacwatch.NO_WATCH as w:
            self.assertEqual((w.decision, w.waiting), ("", False))


class ElevationTests(unittest.TestCase):
    def test_injected_checker(self):
        self.assertTrue(uacwatch.running_elevated(lambda: True))
        self.assertFalse(uacwatch.running_elevated(lambda: False))

        def boom():
            raise OSError
        self.assertFalse(uacwatch.running_elevated(boom))

    def test_the_warning_text(self):
        self.assertEqual(uacwatch.ELEVATED_WARNING, "Trigami is running as administrator; close it and start it normally.")


if __name__ == "__main__":
    unittest.main()
