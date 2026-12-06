"""Build 82: MCP jobs (NEXT_BUILD 199, 200).

199: the owner's per-run time limit stays exactly as set for a run with no raise; a run whose step limit grew gets the matching
share of time, never past what the job has left. 200: a job started over MCP sends the one "A job got more room" notice from the
worker process (headless Notifier), with the switch respected and nothing else sent. Fake timers and transports only.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami.mcpserver import engine as eng
from trigami.notify import notifier as nt
from trigami.ui.store import GuiConfig

TOPIC = "a" * 24


class FakeTimer:
    made: list = []

    def __init__(self, seconds, fn):
        self.seconds, self.fn, self.daemon = seconds, fn, False
        self.started = self.canceled = False
        FakeTimer.made.append(self)

    def start(self):
        self.started = True

    def cancel(self):
        self.canceled = True


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make_timer(owner=10, base=40, left=None, unit=0.01):
    FakeTimer.made = []
    clock = Clock()
    fired = []
    t = eng.RunTimer(owner, base, lambda: fired.append(1), left, unit=unit, timer=FakeTimer, clock=clock)
    return t, clock, fired


class RunTimerTests(unittest.TestCase):
    def test_no_raise_keeps_the_owners_minutes_exactly(self):
        t, _, _ = make_timer(owner=10, left=3)  # even a job with little left: the owner's limit is not cut here
        t.start()
        self.assertEqual(len(FakeTimer.made), 1)
        self.assertAlmostEqual(FakeTimer.made[0].seconds, 0.1)
        self.assertTrue(FakeTimer.made[0].started and FakeTimer.made[0].daemon)

    def test_a_raise_scales_the_total_and_counts_from_the_run_start(self):
        t, clock, _ = make_timer(owner=10, base=40, left=1000)
        t.start()
        clock.t = 0.03  # 3 "minutes" in (unit 0.01 s)
        t.raised(80)  # twice the steps: 20 minutes in all, 17 left
        self.assertTrue(FakeTimer.made[0].canceled)
        self.assertAlmostEqual(FakeTimer.made[1].seconds, 0.2 - 0.03)
        t.raised(120)  # a second raise: 30 minutes in all
        self.assertTrue(FakeTimer.made[1].canceled)
        self.assertAlmostEqual(FakeTimer.made[2].seconds, 0.3 - 0.03)

    def test_never_past_what_the_job_has_left_and_never_below_the_owners_minutes(self):
        t, _, _ = make_timer(owner=10, base=40, left=15)
        t.start()
        t.raised(160)  # would be 40 minutes; the job has 15 left
        self.assertAlmostEqual(FakeTimer.made[1].seconds, 0.15)
        t2, _, _ = make_timer(owner=10, base=40, left=4)  # less left than the owner's own minutes: the owner's limit stays
        t2.start()
        t2.raised(160)
        self.assertAlmostEqual(FakeTimer.made[-1].seconds, 0.1)

    def test_a_limit_that_did_not_go_up_or_junk_changes_nothing(self):
        t, _, _ = make_timer()
        t.start()
        for junk in (40, 10, None, "x", 0):
            t.raised(junk)
        self.assertEqual(len(FakeTimer.made), 1)
        self.assertFalse(FakeTimer.made[0].canceled)

    def test_stop_cancels_and_a_late_raise_is_ignored(self):
        t, _, _ = make_timer()
        t.start()
        t.stop()
        self.assertTrue(FakeTimer.made[0].canceled)
        t.raised(400)
        self.assertEqual(len(FakeTimer.made), 1)

    def test_the_timer_calls_cancel_when_it_fires(self):
        t, _, fired = make_timer()
        t.start()
        FakeTimer.made[0].fn()
        self.assertEqual(fired, [1])

    def test_a_limit_raised_event_reaches_the_runs_timer(self):
        t, _, _ = make_timer(owner=10, base=40, left=1000)
        t.start()
        jr = eng.JobRun("j1", "g", {"name": "P"}, "m", "c")
        jr.run_timer = t
        e = eng.WorkerEngine.__new__(eng.WorkerEngine)
        e._on_job_event(jr, "limit_raised", {"from": 40, "to": 60, "job": True})
        self.assertAlmostEqual(FakeTimer.made[1].seconds, 0.15)
        jr.run_timer = None
        e._on_job_event(jr, "limit_raised", {"to": 90})  # no run going: nothing breaks

    def test_job_left_minutes_counts_time_since_the_last_tick(self):
        loop = mock.Mock()
        loop.limits.return_value = (100, 60.0)
        loop.packet.spent = {"minutes": 20.0}
        loop.clock = lambda: 130.0
        loop._last_tick = 70.0  # one minute since the last tick
        self.assertAlmostEqual(eng.WorkerEngine._job_left_minutes(loop), 39.0)
        loop.limits.side_effect = RuntimeError("x")
        self.assertIsNone(eng.WorkerEngine._job_left_minutes(loop))


class GrowNoticeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        self.calls: list = []

        def post(url, headers, body, timeout):
            self.calls.append((url, body.decode("utf-8")))
            return 200
        self.post = post
        p = mock.patch.object(nt.webpush, "http_post", post)
        p.start()
        self.addCleanup(p.stop)

    def config(self, **kinds):
        GuiConfig(self.home).update("notify", {"webpush": {"enabled": False}, "ntfy": {"enabled": True, "topic": TOPIC},
                                               "email": {"enabled": False}, "kinds": kinds})

    def engine(self):
        e = eng.WorkerEngine.__new__(eng.WorkerEngine)
        e.home = self.home
        return e

    SENTENCE = "The job's limit was raised from 800 to 1000 steps because 1 milestone is done."

    def test_a_raise_sends_one_job_grew_notice_on_ntfy(self):
        self.config()
        self.engine()._job_grew("My Project", self.SENTENCE)
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(self.calls[0][0].endswith("/" + TOPIC))
        self.assertEqual(self.calls[0][1], f"My Project: {self.SENTENCE}")

    def test_the_switch_off_sends_nothing(self):
        self.config(job_grew=False)
        self.engine()._job_grew("My Project", self.SENTENCE)
        self.assertEqual(self.calls, [])

    def test_no_channel_set_up_sends_nothing(self):
        self.engine()._job_grew("My Project", self.SENTENCE)
        self.assertEqual(self.calls, [])

    def test_only_the_job_grew_kind_goes_out(self):
        self.config()
        n = nt.headless_notifier(self.home)
        self.assertTrue(n.synchronous)
        kinds = []
        real = n._deliver
        n._deliver = lambda kind, title, link: (kinds.append(kind), real(kind, title, link))[1]
        n.job_grew("P", self.SENTENCE)
        self.assertEqual(kinds, ["job_grew"])
        self.assertIsNone(n.app.broker)  # no card listener, no waiting-items listener
        self.assertIsNone(n._unsub)

    def test_the_job_loop_hook_is_set_by_start_job_wiring(self):
        import inspect
        src = inspect.getsource(eng.WorkerEngine.start_job)
        self.assertIn("loop.on_grow", src)


if __name__ == "__main__":
    unittest.main()
