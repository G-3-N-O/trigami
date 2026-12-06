"""Build 69, package B2: start tasks from Telegram. A fake Telegram API only: nothing here contacts Telegram or a real model."""

import json
import threading
import time
from unittest import mock

from trigami.config import audit_log_path
from trigami.ui import api, telegram_api
from trigami.ui.telegram_api import BRAVEHEART_WARNING, run_origin

from .test_phone import CHAT, OTHER, TOKEN, PhoneCase
from .ui_harness import wait_for


class IntakeCase(PhoneCase):
    def setUp(self):
        super().setUp()
        self.starts = []
        self.origins = []

        def fake_start(app, item, origin="ui"):
            self.starts.append(item["task"])
            self.origins.append(origin)
            app.runner._last_origin = origin  # what the real runner does
            app.run_id = f"run{len(self.starts)}"
            app.runner.run_origins[app.run_id] = origin  # what the real runner does
            return app.run_id

        p = mock.patch.object(api, "start_queued", fake_start)
        p.start()
        self.addCleanup(p.stop)

    def intake_on(self):
        self.pair()
        self.bridge.intake.turn_on()
        self.assertTrue(self.bridge.intake_on())

    def texts(self):
        return [m["text"] for m in self.fake.sent]

    def wait_text(self, needle, n=1):
        wait_for(lambda: len([t for t in self.texts() if needle in t]) >= n)

    def audit_tools(self):
        path = audit_log_path(self.app.home)
        if not path.exists():
            return []
        return [json.loads(line).get("tool") for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def end_run(self, run, final="All done."):
        self.app.last_run = {"run": run, "status": "done", "final": final, "steps": 3,
                              "origin": self.app.runner.run_origins.get(run, "")}  # the real summary names who asked
        self.app.run_id = None


class OffByDefaultTests(IntakeCase):
    def test_off_until_turned_on(self):
        self.pair()
        self.assertFalse(self.bridge.intake_on())
        self.listening()
        self.fake.say("please tidy the notes")
        time.sleep(0.4)
        self.assertEqual(self.starts, [])
        self.assertEqual(self.c.get("/api/telegram/intake")[2]["enabled"], False)

    def test_needs_approvals_on_first(self):
        self.pair(enable=False)
        status, _h, body = self.c.request("POST", "/api/telegram/intake", {"enabled": True})
        self.assertEqual(status, 400)
        self.assertFalse(self.bridge.intake.enabled())

    def test_turn_on_is_refused_over_a_remote_gui(self):
        self.pair()
        self.app.bind_host = "0.0.0.0"
        status, _h, _b = self.c.request("POST", "/api/telegram/intake", {"enabled": True})
        self.assertEqual(status, 403)
        status, _h, _b = self.c.request("GET", "/api/telegram/intake")
        self.assertEqual(status, 403)
        self.assertFalse(self.bridge.intake.enabled())

    def test_turn_on_at_the_computers_own_screen(self):
        self.pair()
        status, _h, body = self.c.request("POST", "/api/telegram/intake", {"enabled": True})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["enabled"])
        self.assertIn("telegram_intake_on", self.audit_tools())

    def test_forgetting_the_phone_turns_it_off(self):
        self.intake_on()
        self.bridge.forget()
        self.assertFalse(self.bridge.intake.enabled())
        self.pair()
        self.assertFalse(self.bridge.intake_on())  # a new pairing never inherits "on"


class IntakeTests(IntakeCase):
    def test_unpaired_chat_is_ignored_and_logged(self):
        self.intake_on()
        self.listening()
        before = len(self.fake.sent)
        self.fake.say("do something bad", chat=OTHER, sender=OTHER)
        self.fake.say("do something bad", chat=CHAT, sender=OTHER)  # right chat id in a group, wrong sender
        wait_for(lambda: "telegram_ignored" in self.audit_tools())
        time.sleep(0.2)
        self.assertEqual(self.starts, [])
        self.assertEqual(len(self.fake.sent), before)
        self.assertEqual(self.audit_tools().count("telegram_ignored"), 1)  # coalesced: one line a minute

    def test_task_started_and_answer_sent(self):
        self.intake_on()
        self.listening()
        self.fake.say("tidy the notes folder")
        self.wait_text("Started")
        self.assertEqual(self.starts, ["tidy the notes folder"])
        self.assertEqual(run_origin(self.app), "telegram")
        self.end_run("run1", "Done. The token " + TOKEN + " is not shown.")
        self.wait_text("Done.", 1)
        final = [t for t in self.texts() if t.startswith("Done.")][0]
        self.assertNotIn(TOKEN, final)
        wait_for(lambda: run_origin(self.app) == "")

    def test_origin_is_not_telegram_for_a_typed_task(self):
        self.intake_on()
        self.app.run_id = "typed1"
        self.assertEqual(run_origin(self.app), "")
        telegram_api.refuse_schedule(self.app)  # a typed task is not refused

    def test_schedule_refused_for_a_telegram_run(self):
        self.intake_on()
        self.listening()
        self.fake.say("hello")
        self.wait_text("Started")
        with self.assertRaises(api.ApiError) as cm:
            telegram_api.refuse_schedule(self.app)
        self.assertEqual(cm.exception.status, 403)

    def test_a_telegram_task_starts_with_the_telegram_origin_and_a_queued_typed_task_after_it_is_not_telegram(self):
        from trigami import vault
        self.intake_on()
        self.listening()
        self.fake.say("hello")
        self.wait_text("Started")
        self.assertEqual(self.origins, ["telegram"])
        self.assertEqual(vault.kind_for_run(self.app, "telegram"), "phone")
        self.assertEqual(run_origin(self.app), "telegram")
        self.app.runner._last_origin = "ui"  # the queued typed task started next: the runner records its own origin
        self.assertEqual(run_origin(self.app), "")
        self.assertFalse(self.bridge.intake._origin)
        self.assertEqual(vault.kind_for_run(self.app, "ui"), "screen")

    def test_the_switch_route_is_refused_while_a_schedule_runs(self):
        self.intake_on()
        req = type("R", (), {"body": {"enabled": False}})()
        from trigami import schedule
        with mock.patch.object(schedule.Scheduler, "run_is_active", return_value=True):
            with self.assertRaises(api.ApiError) as cm:
                telegram_api.post_intake(self.app, req)
        self.assertEqual(cm.exception.status, 403)

    def test_safe_text_cuts_before_it_scrubs(self):
        from trigami import redact
        seen = []
        real = redact.scrub
        with mock.patch.object(redact, "scrub", lambda t: seen.append(len(t)) or real(t)):
            telegram_api.safe_text("x" * 500000)
        self.assertLess(seen[0], 100000)

    def test_safe_text_drops_the_tail_after_a_cut(self):
        from trigami.ui.phone import MAX_TEXT
        from trigami import redact
        with mock.patch.object(redact, "scrub", lambda t: t):
            out = telegram_api.safe_text("a" * (MAX_TEXT * 2 + 100))
        self.assertEqual(len(out), MAX_TEXT)
        with mock.patch.object(redact, "scrub", lambda t: t) as _:
            seen = []
            from trigami.ui import phone
            with mock.patch.object(phone, "phone_clean", lambda t: seen.append(len(t)) or t):
                telegram_api.safe_text("a" * (MAX_TEXT * 2 + 100))
                telegram_api.safe_text("a" * 100)
        self.assertEqual(seen, [MAX_TEXT * 2 - 512, 100])

    def test_the_switch_route_fails_closed_when_the_scheduler_cannot_be_asked(self):
        self.intake_on()
        from trigami import schedule
        with mock.patch.object(schedule, "scheduler", side_effect=RuntimeError("x")):
            with self.assertRaises(api.ApiError) as cm:
                telegram_api.refuse_switch(self.app)
        self.assertEqual(cm.exception.status, 403)

    def test_stop_cancels(self):
        self.intake_on()
        self.listening()
        self.app.run_id = "run9"
        with mock.patch.object(api, "post_cancel", return_value=(200, {"ok": True})) as cancel:
            self.fake.say("/stop")
            self.wait_text("Stopped")
        cancel.assert_called_once()

    def test_stop_with_nothing_running(self):
        self.intake_on()
        self.listening()
        self.fake.say("/stop")
        self.wait_text("Nothing is running")

    def test_rate_limit(self):
        self.intake_on()
        self.listening()
        with mock.patch.object(telegram_api, "MAX_TASKS_PER_HOUR", 2):
            for i in range(3):
                self.fake.say(f"task {i}")
                if i < 2:
                    self.wait_text("Started", i + 1)
                    self.end_run(f"run{i + 1}")
                    self.wait_for_idle()
            self.wait_text("tasks in the last hour")
        self.assertEqual(len(self.starts), 2)
        self.assertIn("telegram_rate_limited", self.audit_tools())

    def wait_for_idle(self):
        wait_for(lambda: not self.bridge.intake.origin_active())

    def test_size_cap_and_commands_never_become_tasks(self):
        self.intake_on()
        self.listening()
        self.fake.say("x" * (telegram_api.MAX_INCOMING_CHARS + 1))
        self.wait_text("too long")
        self.fake.say("/job build me an empire")
        self.fake.say("/compact")
        self.wait_text("Trigami commands", 2)
        self.assertEqual(self.starts, [])

    def test_new_status_projects(self):
        self.intake_on()
        self.listening()
        with mock.patch.object(api, "post_chat_new", return_value=(200, {"ok": True})) as fresh:
            self.fake.say("/new write a poem")
            self.wait_text("Started")
        fresh.assert_called_once()
        self.assertEqual(self.starts, ["write a poem"])
        self.end_run("run1")
        self.fake.say("/status")
        self.wait_text("Nothing is running")
        self.fake.say("/projects")
        self.wait_text("Projects (* is current)")

    def test_text_while_a_task_works_is_still_a_hint(self):
        self.intake_on()
        self.listening()
        self.app.run_id = "typed1"
        with mock.patch.object(self.app.runner, "send_hint", return_value={"hint": True}) as hint:
            self.fake.say("also check the readme")
            self.wait_text("hint")
        hint.assert_called_once_with("also check the readme")
        self.assertEqual(self.starts, [])


class BraveheartTests(IntakeCase):
    def test_warning_words(self):
        self.assertEqual(BRAVEHEART_WARNING, "Tasks started this way run with Braveheart's allow-all setting, like tasks you type.")
        self.pair()
        self.app.braveheart = True
        v = self.c.get("/api/telegram/intake")[2]
        self.assertTrue(v["braveheart"])
        self.assertEqual(v["warning"], BRAVEHEART_WARNING)

    def test_runs_while_braveheart_is_on_and_says_so(self):
        self.intake_on()
        self.app.braveheart = True
        self.assertTrue(self.bridge.blocked_reason())  # approvals are paused under Braveheart
        self.assertTrue(self.bridge.intake_on())       # but intake stays on: the owner's ruling
        self.listening()
        self.fake.say("run it")
        self.wait_text("Braveheart is on")
        self.assertIn(BRAVEHEART_WARNING, [t for t in self.texts() if "Started" in t][0])
        self.assertEqual(self.starts, ["run it"])

    def test_braveheart_off_unanswered_question_is_no(self):
        self.intake_on()
        self.assertFalse(self.app.braveheart)
        self.app.broker.timeout_s = 0.4
        cid, out, t = self.ask()
        self.card()  # the approval card goes to the chat first, as before
        t.join(10)
        self.assertEqual(out.get("ok"), False)


class SecurityFixTests(IntakeCase):
    """Build 69 S3: Braveheart is the only blocking reason intake may ignore; old messages never become tasks."""

    def test_braveheart_alone_keeps_intake_on(self):
        self.intake_on()
        self.app.braveheart = True
        self.assertTrue(self.bridge.blocked_reason())
        self.assertTrue(self.bridge.braveheart_is_only_block())
        self.assertTrue(self.bridge.intake_on())

    def test_another_reason_keeps_intake_off_even_with_braveheart(self):
        self.intake_on()
        self.app.braveheart = True
        self.set_policy(shell="allow-all")  # the saved settings themselves are blocked, apart from Braveheart
        self.assertTrue(self.bridge.blocked_reason())
        self.assertFalse(self.bridge.braveheart_is_only_block())
        self.assertFalse(self.bridge.intake_on())

    def test_another_reason_without_braveheart_keeps_intake_off(self):
        self.intake_on()
        self.set_policy(shell="allow-all")
        self.assertFalse(self.app.braveheart)
        self.assertTrue(self.bridge.blocked_reason())
        self.assertFalse(self.bridge.intake_on())

    def test_unreadable_settings_keep_intake_off_with_braveheart(self):
        self.intake_on()
        self.app.braveheart = True
        with mock.patch.object(self.app, "settings_for", lambda *a, **k: None):
            self.assertTrue(self.bridge.blocked_reason())
            self.assertFalse(self.bridge.braveheart_is_only_block())
            self.assertFalse(self.bridge.intake_on())

    def test_a_message_from_before_the_switch_never_becomes_a_task(self):
        self.pair()
        self.listening()
        self.fake.say("said while the switch was off")
        # The poller thread must be done with that message before the switch goes on. Without this, the one poll that has already
        # fetched it can reach its "is intake on?" check after turn_on and run it as a task (a real, narrow race in the poller; it
        # showed up about once in fifty runs on a loaded machine). Wait until the message was taken and two more polls have started.
        wait_for(lambda: (self.bridge._offset or 0) >= self.fake.next_update)
        seen = self.fake.calls.count("getUpdates")
        wait_for(lambda: self.fake.calls.count("getUpdates") >= seen + 2)
        self.bridge.intake.turn_on()  # turning on skips to the latest update
        self.listening()
        time.sleep(0.4)
        self.assertEqual(self.starts, [])
        self.fake.say("said after")
        self.wait_text("Started")
        self.assertEqual(self.starts, ["said after"])

    def test_a_batch_fetched_before_the_switch_is_never_a_task_even_if_handled_after_it(self):
        """Deterministic: the switch turns on between the fetch and the intake check (the race that failed under load)."""
        self.pair()
        self.listening()
        b = self.bridge
        msg = {"text": "fetched before the switch", "date": int(time.time()), "chat": {"id": CHAT, "type": "private"},
               "from": {"id": CHAT, "first_name": "Max"}}
        flipped = []
        real = b.handle_update  # noqa: F841

        def flip_then_handle(u, intake_ok=None):
            if not flipped:
                flipped.append(1)
                b.intake.turn_on()  # the owner flips the switch after the batch was fetched
                self.assertTrue(b.intake_on())
            real_handle(u, intake_ok)

        here = threading.current_thread()
        real_call, real_handle = b._call, b.handle_update

        def call(method, params=None, timeout=15.0):  # the test thread gets the batch; the real poller thread is left alone
            if threading.current_thread() is here:
                return [{"update_id": 10**9, "message": msg}]
            return real_call(method, params, timeout)

        def handle(u, intake_ok=None):
            if threading.current_thread() is here:
                flip_then_handle(u, intake_ok)
            else:
                real_handle(u, intake_ok)

        b._offset = 10**9  # an ordinary poll, not the first one
        with mock.patch.object(b, "_call", call), mock.patch.object(b, "handle_update", handle):
            b._poll_once(mock.Mock(is_set=lambda: False))
        self.assertEqual(flipped, [1])
        self.assertEqual(self.starts, [])

    def test_messages_sent_while_paused_are_dropped_when_it_clears(self):
        self.intake_on()
        self.listening()
        self.set_policy(shell="allow-all")  # approvals paused for a reason that is not Braveheart: intake is paused too
        self.assertFalse(self.bridge.intake_on())
        wait_for(lambda: not self.bridge._listening)
        self.fake.say("said while paused")
        self.set_policy()  # back to normal
        wait_for(lambda: self.bridge._listening, timeout=30)
        time.sleep(0.5)
        self.assertEqual(self.starts, [])
        self.fake.say("said after")
        self.wait_text("Started")
        self.assertEqual(self.starts, ["said after"])

    def test_a_stale_message_is_ignored_without_a_reply(self):
        self.intake_on()
        self.listening()
        before = len(self.fake.sent)
        self.fake.say("old news", age=600)
        time.sleep(0.6)
        self.assertEqual(self.starts, [])
        self.assertEqual(len(self.fake.sent), before)  # no reply, so no reply loop

    def test_a_message_without_a_date_is_ignored(self):
        self.intake_on()
        self.listening()
        self.fake.push(message={"text": "no date", "chat": {"id": CHAT, "type": "private"}, "from": {"id": CHAT}})
        time.sleep(0.5)
        self.assertEqual(self.starts, [])

    def test_the_switch_route_is_refused_while_a_telegram_run_works(self):
        self.intake_on()
        self.listening()
        self.fake.say("hello")
        self.wait_text("Started")
        req = type("R", (), {"body": {"enabled": False}})()
        with self.assertRaises(api.ApiError) as cm:
            telegram_api.post_intake(self.app, req)
        self.assertEqual(cm.exception.status, 403)
        self.assertTrue(self.bridge.intake.enabled())
        self.end_run("run1")
        wait_for(lambda: run_origin(self.app) == "")
        telegram_api.post_intake(self.app, req)
        self.assertFalse(self.bridge.intake.enabled())

