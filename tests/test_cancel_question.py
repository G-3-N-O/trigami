"""Build 60, items 3 and 4: Cancel always ends a run, and a waiting question is always answerable (page, phone, chat)."""

import threading
import unittest

from trigami.ui.runner import Runner

from .test_phone import CHAT, OTHER, PhoneCase
from .ui_harness import GuiCase, wait_for


def _fake_wait(runner, **extra):
    wait = {"event": threading.Event(), "note": "", "canceled": False, "title": "Milestone two", "index": 2, "total": 4, **extra}
    runner._checkin = wait
    return wait


class CancelTests(GuiCase):
    def tearDown(self):
        """Build 71: Cancel starts a stop watchdog thread. It must not outlive its test (it used to fire during a later test on the
        same worker): end any run these tests left active, which makes the watchdog leave, then join it and fail if it stays."""
        app = self.inst.app
        if app.run_id is not None:
            app.end_run({"run": app.run_id, "status": "canceled", "final": ""})
        watchdog = getattr(app.runner, "_watchdog", None)
        if watchdog is not None:
            watchdog.join(10)
            self.assertFalse(watchdog.is_alive(), "the stop watchdog outlived its test")
        super().tearDown()

    def test_cancel_wakes_a_waiting_question(self):
        runner = self.inst.app.runner
        wait = _fake_wait(runner)
        runner.cancel()
        self.assertTrue(wait["event"].is_set())
        self.assertTrue(wait["canceled"])

    def test_state_shows_the_waiting_question(self):
        runner = self.inst.app.runner
        self.assertIsNone(self.state()["question"])
        _fake_wait(runner)
        q = self.state()["question"]
        self.assertEqual((q["title"], q["index"], q["total"]), ("Milestone two", 2, 4))

    def test_a_chat_message_answers_the_question(self):
        runner = self.inst.app.runner
        wait = _fake_wait(runner)
        status, _h, body = self.c.post("/api/run", {"task": "use blue"})
        self.assertEqual((status, body), (200, {"checkin": True}))
        self.assertEqual(wait["note"], "use blue")
        self.assertTrue(wait["event"].is_set())

    def test_cancel_ends_a_run_whose_thread_ignores_it(self):
        app = self.inst.app
        runner = app.runner
        runner.CANCEL_WAIT_S = 0.2
        app.begin_run("stuck1")
        self.assertTrue(self.state()["running"])
        status, _h, body = self.c.post("/api/cancel", {})
        self.assertEqual(status, 200)
        self.assertTrue(body["forced"] and body["idle"])
        self.assertFalse(self.state()["running"])
        self.assertEqual(self.state()["last_run"]["status"], "canceled")
        # a new run can start, and the stuck thread's late ending does not touch it
        app.begin_run("fresh2")
        self.assertEqual(runner._abandoned_runs(), {"stuck1"})
        self.assertEqual(app.run_id, "fresh2")

    def test_cancel_stops_the_extension_browser_wait(self):
        app = self.inst.app
        stopped = []

        class Hub:
            def stop(self, who="x"):
                stopped.append(who)

        app._ext_hub = Hub()
        app.begin_run("r1")
        app.runner.cancel()
        self.assertEqual(stopped, ["Trigami"])
        app.end_run({"run": "r1", "status": "canceled", "final": ""})


class StalledRunTests(GuiCase):
    """A run stuck before its agent exists, force-ended, must not wake up later and run beside the next run."""

    def test_a_force_ended_run_never_comes_back(self):
        from unittest import mock
        from trigami.ui import runner as runner_mod
        from .ui_harness import OPENAI_PATH, oa_text
        app = self.inst.app
        app.runner.CANCEL_WAIT_S = 0.2
        gate, entered = threading.Event(), threading.Event()
        real_tune = runner_mod.tune_session
        calls = []

        def tune(session, **kw):
            calls.append(1)
            if len(calls) == 1:  # only the first run blocks
                entered.set()
                gate.wait(10)
            return real_tune(session, **kw)

        made = []
        real_make = runner_mod.make_agent

        def make(session, tuning, **kw):
            made.append(1)
            return real_make(session, tuning, **kw)

        self.stub.queue(OPENAI_PATH, oa_text("b answer"), oa_text("PASS"))
        with mock.patch.object(runner_mod, "tune_session", tune), mock.patch.object(runner_mod, "make_agent", make):
            run_a = self.run_task("task a")
            self.assertTrue(entered.wait(5))
            status, _h, body = self.c.post("/api/cancel", {})
            self.assertTrue(body.get("forced"))
            self.assertIn(run_a, app.runner._abandoned_runs())
            run_b = self.run_task("task b")
            self.assertNotEqual(run_a, run_b)
            wait_for(lambda: len(made) >= 1)
            gate.set()  # A wakes up now
            self.finish_run()
            import time
            time.sleep(0.5)
        self.assertEqual(len(made), 1)  # only B built an agent
        self.assertIsNone(app.run_id)
        self.assertEqual(app.last_run["run"], run_b)
        self.assertFalse(app.runner._runlock.held)


class PhoneReplyTests(PhoneCase):
    def setUp(self):
        super().setUp()
        self.pair()
        self.listening()

    def test_text_from_the_paired_phone_answers_the_question(self):
        wait = _fake_wait(self.app.runner)
        self.fake.say("make it shorter")
        wait_for(lambda: wait["event"].is_set())
        self.assertEqual(wait["note"], "make it shorter")

    def test_other_chats_and_empty_waits_are_ignored(self):
        import time
        self.fake.say("hello")  # nothing waits: ignored
        time.sleep(0.5)
        wait = _fake_wait(self.app.runner)
        self.fake.say("from a stranger", chat=OTHER, sender=OTHER)
        self.fake.say("spoofed", chat=CHAT, sender=OTHER)
        time.sleep(0.5)
        self.assertFalse(wait["event"].is_set())


if __name__ == "__main__":
    unittest.main()
