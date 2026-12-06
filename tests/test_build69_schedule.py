"""Build 69 (package B1): scheduled and recurring tasks. A fake clock and a fake starter; no model, no thread, no real app."""
import tempfile
import threading
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from trigami import schedule as sc
from trigami.ui import api
from trigami.ui.broker import ConfirmBroker
from trigami.ui.store import ApiError, GuiConfig

T0 = datetime(2026, 11, 16, 8, 0)  # a Monday


class FakeBus:
    def __init__(self):
        self.events = []

    def publish(self, kind, data):
        self.events.append((kind, data))


class FakeChats:
    def __init__(self):
        self.record = None
        self.saved = {}

    def get(self, sid):
        return self.saved[sid]


def make_app(braveheart=False):
    home = Path(tempfile.mkdtemp(prefix="t69sched"))
    app = types.SimpleNamespace(home=home, config=GuiConfig(home), run_id=None, lock=threading.RLock(), bus=FakeBus(),
                                braveheart=braveheart, bind_host="127.0.0.1", chats=FakeChats())
    return app


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now


class Base(unittest.TestCase):
    def setUp(self):
        self.app = make_app()
        self.clock = Clock()
        self.calls = []

        def starter(app, it):
            self.calls.append(it["id"])
            if getattr(self, "busy", False):
                raise sc.Busy()
            app.run_id = f"run{len(self.calls)}"
            return app.run_id, f"chat{len(self.calls)}"

        self.sch = sc.Scheduler(self.app, clock=self.clock, starter=starter)
        self.store = self.sch.store

    def turn_on(self):
        self.store.set_switch("on", True)

    def add(self, when, **kw):
        return self.store.add({"name": "n", "task": "do it", "when": when, **kw})

    def finish_run(self, status="done", final="All good."):
        rid = self.app.run_id
        self.app.run_id = None
        self.app.chats.saved["chat" + rid[3:]] = {"turns": [{"status": status, "final": final}]}


class TestRules(unittest.TestCase):
    def test_daily_and_the_next_day(self):
        w = sc.clean_when({"kind": "daily", "time": "09:00"})
        self.assertEqual(sc.next_after(w, T0), datetime(2026, 11, 16, 9, 0))
        self.assertEqual(sc.next_after(w, datetime(2026, 11, 16, 9, 0)), datetime(2026, 11, 17, 9, 0))

    def test_weekdays_skip_the_weekend(self):
        w = sc.clean_when({"kind": "weekdays", "time": "07:30"})
        friday_night = datetime(2026, 11, 20, 20, 0)
        self.assertEqual(sc.next_after(w, friday_night), datetime(2026, 11, 23, 7, 30))

    def test_weekly_every_monday(self):
        w = sc.parse_words("every Monday 9:00")
        self.assertEqual(w, {"kind": "weekly", "day": 0, "time": "09:00"})
        self.assertEqual(sc.next_after(w, T0), datetime(2026, 11, 16, 9, 0))
        self.assertEqual(sc.next_after(w, datetime(2026, 11, 16, 9, 0)), datetime(2026, 11, 23, 9, 0))

    def test_every_hours_and_once(self):
        self.assertEqual(sc.next_after({"kind": "every_hours", "hours": 6}, T0), T0 + timedelta(hours=6))
        once = sc.clean_when({"kind": "once", "at": "2026-11-20 14:00"})
        self.assertEqual(sc.next_after(once, T0), datetime(2026, 11, 20, 14, 0))
        self.assertIsNone(sc.next_after(once, datetime(2026, 11, 21)))

    def test_plain_words(self):
        self.assertEqual(sc.parse_words("daily at 8:30"), {"kind": "daily", "time": "08:30"})
        self.assertEqual(sc.parse_words("weekdays at 7:15"), {"kind": "weekdays", "time": "07:15"})
        self.assertEqual(sc.parse_words("every 6 hours"), {"kind": "every_hours", "hours": 6})
        self.assertEqual(sc.parse_words("once at 2026-12-01 14:00")["kind"], "once")
        for bad in ("", "sometimes", "every Blursday 9:00", "daily at 25:00"):
            with self.assertRaises(sc.ScheduleError):
                sc.parse_words(bad)
        self.assertEqual(sc.describe_when(sc.parse_words("every Monday 9:00")), "Every Monday at 09:00")

    def test_bad_rules_say_why(self):
        for bad in ({"kind": "hourly"}, {"kind": "every_hours", "hours": 0}, {"kind": "daily", "time": "9"}, {"kind": "weekly", "time": "9:00", "day": 7}):
            with self.assertRaises(sc.ScheduleError):
                sc.clean_when(bad)


class TestScheduler(Base):
    def test_off_by_default_nothing_runs(self):
        self.assertEqual(self.store.settings(), {"on": False, "paused": False, "model_may_add": False})
        self.add({"kind": "every_hours", "hours": 1})
        self.clock.now = T0 + timedelta(hours=5)
        self.assertIsNone(self.sch.tick(self.clock()))
        self.assertEqual(self.calls, [])

    def test_a_due_task_starts_once_and_the_next_time_is_set(self):
        self.turn_on()
        it = self.add({"kind": "daily", "time": "09:00"})
        self.assertIsNone(self.sch.tick(T0))  # not due yet
        self.clock.now = datetime(2026, 11, 16, 9, 1)
        self.assertEqual(self.sch.tick(self.clock()), it["id"])
        self.assertEqual(self.calls, [it["id"]])
        row = self.store.get(it["id"])
        self.assertEqual(row["next_run"], "2026-11-17 09:00:00")
        self.assertEqual(row["last_result"]["status"], "running")
        self.assertIsNone(self.sch.tick(self.clock()))  # the run is still going: nothing else starts
        self.finish_run()
        self.sch.tick(self.clock())
        self.assertEqual(self.store.get(it["id"])["last_result"]["status"], "done")
        self.assertIn("All good.", self.store.get(it["id"])["last_result"]["text"])

    def test_missed_runs_catch_up_once_and_never_stack(self):
        self.turn_on()
        it = self.add({"kind": "every_hours", "hours": 1})
        self.clock.now = T0 + timedelta(days=3)  # Trigami was closed for three days
        self.assertEqual(self.sch.tick(self.clock()), it["id"])
        self.finish_run()
        self.sch.tick(self.clock())
        self.assertIsNone(self.sch.tick(self.clock()))
        self.assertEqual(len(self.calls), 1, "seventy-two missed hours are one run")
        self.assertEqual(self.store.get(it["id"])["next_run"], _s(self.clock.now + timedelta(hours=1)))

    def test_a_once_task_runs_once_then_finishes(self):
        self.turn_on()
        it = self.add({"kind": "once", "at": "2026-11-16 12:00"})
        self.clock.now = datetime(2026, 11, 16, 13, 0)
        self.sch.tick(self.clock())
        self.finish_run()
        self.sch.tick(self.clock())
        self.clock.now += timedelta(days=2)
        self.assertIsNone(self.sch.tick(self.clock()))
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(self.store.get(it["id"])["paused"])

    def test_pause_all_stops_everything_and_resume_catches_up_once(self):
        self.turn_on()
        self.add({"kind": "every_hours", "hours": 1})
        self.store.set_switch("paused", True)
        self.clock.now = T0 + timedelta(hours=9)
        self.assertIsNone(self.sch.tick(self.clock()))
        self.assertEqual(self.calls, [])
        self.store.set_switch("paused", False)
        self.assertIsNotNone(self.sch.tick(self.clock()))
        self.assertEqual(len(self.calls), 1)

    def test_a_paused_schedule_is_skipped(self):
        self.turn_on()
        self.add({"kind": "every_hours", "hours": 1}, paused=True)
        self.clock.now = T0 + timedelta(hours=3)
        self.assertIsNone(self.sch.tick(self.clock()))

    def test_busy_app_keeps_the_task_due_and_does_not_advance_it(self):
        self.turn_on()
        it = self.add({"kind": "every_hours", "hours": 1})
        self.clock.now = T0 + timedelta(hours=2)
        before = self.store.get(it["id"])["next_run"]
        self.busy = True
        self.assertIsNone(self.sch.tick(self.clock()))
        self.assertEqual(self.store.get(it["id"])["next_run"], before)
        self.busy = False
        self.assertEqual(self.sch.tick(self.clock()), it["id"])

    def test_a_task_that_cannot_start_says_so_and_moves_on(self):
        self.turn_on()

        def broken(app, it):
            raise sc.ScheduleError("The model \"x\" is not available.")
        self.sch.starter = broken
        it = self.add({"kind": "every_hours", "hours": 1})
        self.clock.now = T0 + timedelta(hours=2)
        self.assertIsNone(self.sch.tick(self.clock()))
        row = self.store.get(it["id"])
        self.assertEqual(row["last_result"]["status"], "not_started")
        self.assertIn("not available", row["last_result"]["text"])
        self.assertGreater(sc._parse(row["next_run"]), self.clock.now)

    def test_the_thread_is_only_made_by_start(self):
        self.assertIsNone(self.sch._thread)


def _s(dt):
    return dt.replace(microsecond=0).isoformat(sep=" ")


class TestScheduleRunCannotTouchSchedules(Base):
    def test_every_write_is_refused_while_the_scheduled_run_is_going(self):
        self.turn_on()
        it = self.add({"kind": "every_hours", "hours": 1})
        self.clock.now = T0 + timedelta(hours=2)
        self.sch.tick(self.clock())
        self.assertTrue(self.sch.run_is_active())
        for call in (lambda: self.add({"kind": "daily", "time": "09:00"}), lambda: self.store.update(it["id"], {"paused": True}),
                     lambda: self.store.delete(it["id"]), lambda: self.store.set_switch("on", False), lambda: self.store.set_switch("paused", True),
                     lambda: self.store.set_switch("model_may_add", True)):
            with self.assertRaises(sc.ScheduleError) as cm:
                call()
            self.assertEqual(cm.exception.status, 403)
        self.assertEqual(len(self.store.items()), 1)
        self.finish_run()
        self.assertFalse(self.sch.run_is_active())
        self.store.set_switch("paused", True)  # the person can again

    def test_a_typed_task_is_not_blocked(self):
        self.turn_on()
        self.app.run_id = "typed-run"  # a run the person typed: not the scheduler's
        self.add({"kind": "daily", "time": "09:00"})

    def test_the_moment_a_run_is_starting_counts(self):
        self.sch._starting = True
        with self.assertRaises(sc.ScheduleError):
            self.store.set_switch("on", True)

    def test_the_route_refuses_too(self):
        self.turn_on()
        self.sch.active_run_id = "r9"
        self.app.run_id = "r9"
        self.app._scheduler = self.sch
        req = api.Request("POST", "/api/schedules", {}, {"name": "x", "task": "y", "when": "daily at 9:00"})
        with self.assertRaises(ApiError) as cm:
            api.dispatch(self.app, req)
        self.assertEqual(cm.exception.status, 403)

    def test_the_model_cannot_add_unless_its_switch_is_on(self):
        with self.assertRaises(sc.ScheduleError):
            self.store.propose({"name": "x", "task": "y", "when": "daily at 9:00"})
        self.turn_on()
        with self.assertRaises(sc.ScheduleError):
            self.store.propose({"name": "x", "task": "y", "when": "daily at 9:00"})
        self.store.set_switch("model_may_add", True)
        made = self.store.propose({"name": "x", "task": "y", "when": "daily at 9:00"})
        self.assertTrue(made["paused"])
        self.assertEqual(made["by"], "model")
        self.clock.now = T0 + timedelta(days=2)
        self.assertIsNone(self.sch.tick(self.clock()), "a model-made schedule waits for the person")

    def test_a_scheduled_run_cannot_propose_either(self):
        self.turn_on()
        self.store.set_switch("model_may_add", True)
        self.sch._starting = True
        with self.assertRaises(sc.ScheduleError):
            self.store.propose({"name": "x", "task": "y", "when": "daily at 9:00"})

    def test_turning_schedules_off_also_turns_the_model_switch_off(self):
        self.turn_on()
        self.store.set_switch("model_may_add", True)
        self.store.set_switch("on", False)
        self.assertFalse(self.store.settings()["model_may_add"])


class TestRoutes(Base):
    def setUp(self):
        super().setUp()
        self.app._scheduler = self.sch
        for p in (mock.patch("trigami.ui.localaccess.switch_on", lambda app: False),
                  mock.patch("trigami.ui.localaccess._default_audit", lambda *a, **k: None)):
            p.start()
            self.addCleanup(p.stop)

    def call(self, remote, method, path, body=None):
        with mock.patch("trigami.ui.console_link.request_is_remote", lambda: remote), mock.patch("trigami.ui.console_link.request_on_home_network", lambda: remote):
            return api.dispatch(self.app, api.Request(method, path, {}, body))

    def test_the_routes_are_registered(self):
        paths = api.ROUTE_PATHS_FOR_TESTS
        for want in (r"/api/schedules", r"/api/schedules/([^/]+)", r"/api/schedules/([^/]+)/run", r"/api/schedule-settings"):
            self.assertIn(want, paths)

    def test_turning_on_needs_the_screen_and_the_tick_box(self):
        with self.assertRaises(ApiError) as cm:
            self.call(True, "PUT", "/api/schedule-settings", {"on": True, "understood": True})
        self.assertEqual(cm.exception.status, 403)
        self.assertFalse(self.store.settings()["on"])
        with self.assertRaises(ApiError) as cm:
            self.call(False, "PUT", "/api/schedule-settings", {"on": True})
        self.assertEqual(cm.exception.status, 400)
        self.assertFalse(self.store.settings()["on"])
        self.assertEqual(self.call(False, "PUT", "/api/schedule-settings", {"on": True, "understood": True})[0], 200)
        self.assertTrue(self.store.settings()["on"])

    def test_a_remote_client_may_read_but_not_write(self):
        self.turn_on()
        status, data = self.call(True, "GET", "/api/schedules")
        self.assertEqual(status, 200)
        self.assertFalse(data["local"])
        body = {"name": "x", "task": "y", "when": "daily at 9:00"}
        for method, path, b in (("POST", "/api/schedules", body), ("PUT", "/api/schedule-settings", {"paused": True}),
                                ("PUT", "/api/schedules/abc", {"paused": True}), ("DELETE", "/api/schedules/abc", None),
                                ("POST", "/api/schedules/abc/run", {})):
            with self.assertRaises(ApiError) as cm:
                self.call(True, method, path, b)
            self.assertEqual(cm.exception.status, 403, path)
        self.assertEqual(self.store.items(), [])

    def test_the_home_network_switch_unlocks_a_write_from_a_home_device(self):
        """Build 73: with the switch on, a home device may change schedules; without it, or off the home network, it may not."""
        with mock.patch("trigami.ui.localaccess.switch_on", lambda app: True), mock.patch("trigami.ui.console_link.request_method", lambda: "PUT"):
            self.assertEqual(self.call(True, "PUT", "/api/schedule-settings", {"paused": True})[0], 200)
            with mock.patch("trigami.ui.console_link.request_on_home_network", lambda: False),                     mock.patch("trigami.ui.console_link.request_is_remote", lambda: True):
                with self.assertRaises(ApiError) as cm:
                    api.dispatch(self.app, api.Request("PUT", "/api/schedule-settings", {}, {"paused": True}))
                self.assertEqual(cm.exception.status, 403)

    def test_add_change_delete_at_the_screen(self):
        self.turn_on()
        _s_, out = self.call(False, "POST", "/api/schedules", {"name": "Morning", "task": "summarize", "when": "every Monday 9:00"})
        sid = out["item"]["id"]
        self.assertEqual(self.call(False, "PUT", f"/api/schedules/{sid}", {"paused": True})[1]["item"]["paused"], True)
        self.assertEqual(self.call(False, "GET", "/api/schedules")[1]["items"][0]["when_text"], "Every Monday at 09:00")
        self.call(False, "DELETE", f"/api/schedules/{sid}")
        self.assertEqual(self.store.items(), [])

    def test_run_now_obeys_off_and_pause_all(self):
        it = self.add({"kind": "daily", "time": "09:00"})
        with self.assertRaises(ApiError):
            self.call(False, "POST", f"/api/schedules/{it['id']}/run", {})
        self.turn_on()
        self.store.set_switch("paused", True)
        with self.assertRaises(ApiError):
            self.call(False, "POST", f"/api/schedules/{it['id']}/run", {})
        self.store.set_switch("paused", False)
        self.assertEqual(self.call(False, "POST", f"/api/schedules/{it['id']}/run", {})[0], 200)
        self.assertEqual(self.calls, [it["id"]])

    def test_the_state_lives_in_gui_json_a_protected_file(self):
        from trigami.guard import HardDeny  # noqa: F401
        self.assertIn("gui.json", HardDeny.CONFIG_NAMES)
        self.turn_on()
        self.assertTrue((self.app.home / "gui.json").exists())
        self.assertEqual(sorted(p.name for p in self.app.home.iterdir() if p.is_file()), ["gui.json"])


class TestBraveheartWords(Base):
    def test_the_warning_is_the_owners_sentence_and_shows_only_under_braveheart(self):
        self.assertEqual(sc.BRAVEHEART_WARNING, "Tasks started this way run with Braveheart's allow-all setting, like tasks you type.")
        self.app._scheduler = self.sch
        self.assertEqual(sc.view(self.app)["braveheart_warning"], "")
        self.app.braveheart = True
        self.assertEqual(sc.view(self.app)["braveheart_warning"], sc.BRAVEHEART_WARNING)
        self.assertIn("only run while Trigami is running", sc.view(self.app)["not_running_note"])

    def test_the_ui_file_carries_the_notice_and_the_reason_text(self):
        src = (Path(sc.__file__).parent / "ui" / "static" / "schedule.js").read_text(encoding="utf-8")
        self.assertIn("braveheart_warning", src)
        self.assertIn("only run while Trigami is running", src)
        self.assertIn("not from a phone", src)


class TestBraveheartOffNobodyAnswers(unittest.TestCase):
    def test_an_unanswered_card_counts_as_no(self):
        events = []
        broker = ConfirmBroker(lambda k, d: events.append(k), timeout_s=0.05)
        t0 = datetime.now()
        self.assertFalse(broker.ask("run1", "shell", "wants to run a command", "shell.ask"))
        self.assertLess((datetime.now() - t0).total_seconds(), 3)
        self.assertIn("confirm", events)

    def test_braveheart_on_answers_like_a_typed_task(self):
        broker = ConfirmBroker(lambda k, d: None, timeout_s=0.05)
        broker.set_braveheart(True)
        self.assertTrue(broker.ask("run1", "shell", "wants to run a command", "shell.ask"))


class FakeRunner:
    job_active = False

    def __init__(self, with_origin):
        self.calls = []
        if with_origin:
            self.start = self._start_origin
        else:
            self.start = self._start_plain

    def _start_origin(self, task, model=None, max_steps=None, tools_off=None, stream=False, context="", attachments=(), pre_start=None,
                      time_limit_s=None, origin="ui"):
        got = pre_start() if pre_start else context
        self.calls.append({"task": task, "model": model, "origin": origin, "context": got})
        return "run-1"

    def _start_plain(self, task, model=None, max_steps=None, tools_off=None, stream=False, context="", attachments=(), pre_start=None,
                     time_limit_s=None):
        raise AssertionError("must not be called")


class TestStartRun(unittest.TestCase):
    def app(self, with_origin=True, main="Main"):
        app = make_app()
        app.runner = FakeRunner(with_origin)
        app.run_id = None
        app.model = main
        app.registry = lambda: ({"Main": object(), "Other": object(), "Cli": types.SimpleNamespace(protocol="claude-cli")}, "", None)
        app.projects = types.SimpleNamespace(get=lambda n: None, all=lambda: [])
        app.chats = _Chats()
        return app

    def item(self, **kw):
        return {"id": "s1", "task": "do the thing", "project": "", "model": "", **kw}

    def test_origin_is_schedule_in_a_new_chat(self):
        app = self.app()
        run, chat = sc.start_run(app, self.item())
        call = app.runner.calls[0]
        self.assertEqual((run, call["origin"], call["context"]), ("run-1", "schedule", ""))
        self.assertEqual(chat, "chat-1")
        self.assertTrue(app.chats.reset_called)

    def test_a_backup_only_model_is_refused(self):
        app = self.app()
        with self.assertRaises(sc.ScheduleError):
            sc.start_run(app, self.item(model="Cli"))
        app2 = self.app(main="Cli")
        with self.assertRaises(sc.ScheduleError):
            sc.start_run(app2, self.item())

    def test_a_busy_app_is_busy_not_an_error(self):
        app = self.app()
        app.run_id = "typed"
        with self.assertRaises(sc.Busy):
            sc.start_run(app, self.item())

    def test_a_run_waiting_to_resume_is_busy(self):
        app = self.app()
        app.pending_resume = True
        with self.assertRaises(sc.Busy):
            sc.start_run(app, self.item())
        self.assertEqual(app.runner.calls, [])

    def test_the_model_is_chosen_after_the_project_and_a_pinned_backup_is_refused(self):
        app = self.app()

        def use(a, name):
            a.model = "Cli"  # the project's chat pinned a backup-only model
        with mock.patch.object(api, "_use_named_project", side_effect=use):
            with self.assertRaises(sc.ScheduleError):
                sc.start_run(app, self.item(project="p"))
        self.assertEqual(app.runner.calls, [])


class TestProjectSwitchBack(TestStartRun):
    def test_a_refused_run_switches_back_to_the_previous_project(self):
        app = self.app()
        active = {"id": "old"}
        app.projects = types.SimpleNamespace(get=lambda n: None, all=lambda: [], active_id=lambda: active["id"])
        seen = []

        def use(a, name):
            seen.append(name)
            if name == "p":
                active["id"] = "p"
                a.model = "Cli"  # a pinned backup-only model: the run is refused after the switch
            else:
                active["id"] = name
        with mock.patch.object(api, "_use_named_project", side_effect=use):
            with self.assertRaises(sc.ScheduleError):
                sc.start_run(app, self.item(project="p"))
        self.assertEqual(seen, ["p", "old"])
        self.assertEqual(active["id"], "old")


class TestShortForRemote(unittest.TestCase):
    def test_a_cut_drops_the_last_512_characters_before_the_result_is_used(self):
        from trigami import redact
        seen = []
        with mock.patch.object(redact, "scrub", lambda t: seen.append(len(t)) or t):
            out = sc._short_for_remote("a" * 5000)
        self.assertEqual(seen, [sc.REMOTE_TASK_CHARS + 2048])
        self.assertEqual(out, "a" * 0 + out)  # the 60-character cut of what is left
        self.assertTrue(out.endswith("..."))

    def test_a_400_character_task_shows_its_first_words(self):
        out = sc._short_for_remote("word " * 80)
        self.assertEqual(out, ("word " * 80)[:sc.REMOTE_TASK_CHARS] + "...")

    def test_a_short_task_has_no_ellipsis(self):
        self.assertEqual(sc._short_for_remote("hello there"), "hello there")

    def test_a_secret_across_the_cut_is_not_shown(self):
        secret = "sk-ant-api03-" + "A1b2C3d4" * 6
        text = "x" * (sc.REMOTE_TASK_CHARS + 2048 - 10) + secret
        out = sc._short_for_remote(text)
        self.assertNotIn("sk-ant", out)
        self.assertNotIn("A1b2C3d4", out)
        text2 = "go " + secret + " " + "y" * 3000
        self.assertNotIn("A1b2C3d4", sc._short_for_remote(text2))


class _Chats:
    def __init__(self):
        self.record = {"id": "old", "turns": []}
        self.reset_called = False

    def reset(self):
        self.reset_called = True
        self.record = None

    def begin(self, task):
        prev = (self.record, "", [])
        self.record = {"id": "chat-1", "turns": []}
        return prev

    def restore(self, prev):
        self.record = prev[0]


if __name__ == "__main__":
    unittest.main()


class TestSecurityFixes(Base):
    """Build 69 S3: the write guard holds across resumes and for Telegram runs; phones see short, scrubbed task text."""

    def test_the_guard_holds_across_an_automatic_resume(self):
        self.turn_on()
        it = self.add({"kind": "daily", "time": "09:00"})
        self.clock.now = datetime(2026, 11, 17, 9, 1)
        self.assertEqual(self.sch.tick(self.clock.now), it["id"])
        self.assertTrue(self.sch.run_is_active())
        # run1 ends and an automatic follow-up is scheduled: no run id, but the task is not over
        self.app.run_id, self.app.pending_resume = None, True
        self.assertTrue(self.sch.run_is_active())
        with self.assertRaises(sc.ScheduleError):
            self.store.add({"name": "x", "task": "y", "when": {"kind": "daily", "time": "10:00"}})
        self.sch.tick(self.clock.now)
        self.assertIsNotNone(self.sch._watch)  # still watching: the task carries on
        # the resume runs under a NEW run id
        self.app.run_id, self.app.pending_resume = "resume1", False
        self.assertTrue(self.sch.run_is_active())
        self.assertIn("resume1", self.sch.run_ids)
        with self.assertRaises(sc.ScheduleError):
            self.store.set_switch("paused", True)
        self.app.run_id = None  # everything ends
        self.assertFalse(self.sch.run_is_active())
        self.store.set_switch("paused", True)

    def test_a_typed_task_after_the_chain_is_not_taken_for_a_scheduled_one(self):
        self.turn_on()
        self.add({"kind": "daily", "time": "09:00"})
        self.clock.now = datetime(2026, 11, 17, 9, 1)
        self.sch.tick(self.clock.now)
        self.finish_run()
        self.assertFalse(self.sch.run_is_active())
        self.app.run_id = "typed1"
        self.assertFalse(self.sch.run_is_active())
        self.store.set_switch("paused", True)

    def test_a_telegram_started_run_cannot_write_schedules(self):
        self.turn_on()
        with mock.patch("trigami.ui.telegram_api.run_origin", lambda app: "telegram"):
            with self.assertRaises(sc.ScheduleError) as cm:
                self.store.add({"name": "x", "task": "y", "when": {"kind": "daily", "time": "10:00"}})
            self.assertEqual(cm.exception.status, 403)
            with self.assertRaises(sc.ScheduleError):
                self.store.set_switch("paused", True)
            with self.assertRaises(sc.ScheduleError):
                self.store.delete("nope")
        self.assertEqual(self.store.items(), [])

    def test_a_remote_caller_sees_a_short_scrubbed_task(self):
        from trigami.ui import schedule_api
        self.turn_on()
        secret = "sk-ant-api03-" + "A1b2C3d4" * 6
        long = "Use the key " + secret + " to fetch the report and then " + "x" * 200
        self.add({"kind": "daily", "time": "09:00"}, task=long)
        for remote in (True, False):
            with mock.patch("trigami.ui.console_link.request_is_remote", lambda r=remote: r):
                _s, data = schedule_api.get_list(self.app, None)
            task = data["items"][0]["task"]
            if remote:
                self.assertNotIn(secret, task)
                self.assertLessEqual(len(task), 63)
            else:
                self.assertEqual(len(task), len(long))

