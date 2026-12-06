"""Build 67 (section C): the "lessons or skills wait for your OK" notice. Fakes only: the push transport, the SMTP object and
the in-memory secret store of test_build44_notify; a fake clock for the window and the 10-minute limit. Nothing here touches the
network or a real push service."""

import json
from unittest import mock

from trigami import pending_signal, skills, tripwire, wisdom
from trigami.notify import notifier as nmod
from trigami.notify.notifier import JOB_GREW, KINDS, WAITING, waiting_title

from . import test_build44_notify as t44

BODY = ("# Rotating a log folder\n\nWhen to use: a log folder grows too large.\nSteps\n1. Open the log folder.\n"
        "2. Move old files into an archive folder.\n\nHow to check: it is smaller.\n")
SECRET_WRONG = "ZEBRAQUILL tried frobnicating the gizmo registry"
SECRET_WORKS = "ZEBRAQUILL use the gizmo flag instead of frobnicating"


class WaitingCase(t44.NotifierCase):
    def setUp(self):
        super().setUp()
        self.now = 1000.0
        self.n._clock = lambda: self.now
        self.n.attach_pending()
        self.addCleanup(self.n.shutdown)
        self.home = self.app.home
        self.w = wisdom.Wisdom(self.home)
        self.n_saved = 0

    def save(self, wrong=SECRET_WRONG, works=SECRET_WORKS, kw=None):
        self.n_saved += 1
        trigger = {"keywords": [f"zzkey{self.n_saved}x", "gizmo"]}
        reason, lesson = self.w.add(scope="global", trigger=trigger, wrong=f"{wrong} {self.n_saved}", works=f"{works} {self.n_saved}",
                                    source="retry", **(kw or {}))
        self.assertEqual(reason, "")
        return lesson

    def draft(self, name):
        ok, why = skills.SkillStore(self.home).save_draft(name, f"desc for {name}", BODY)
        self.assertTrue(ok, why)

    def pushes(self):
        return [json.loads(t44.decrypt(c[2], self.priv, self.auth)) for c in self.transport.calls if "ntfy.sh" not in c[0]]

    def ntfy(self):
        return [c for c in self.transport.calls if "ntfy.sh" in c[0]]


class BatchingTests(WaitingCase):
    def test_three_saves_one_notice_with_the_right_title(self):
        for _ in range(3):
            self.save()
        self.assertEqual(self.transport.calls, [])  # nothing until the window ends
        self.assertEqual(self.n.flush_waiting(), "3 lessons wait for your OK")
        self.assertEqual(self.pushes(), [{"t": "3 lessons wait for your OK", "u": "/#wisdom"}])
        self.assertIsNone(self.n.flush_waiting())  # the batch is spent
        self.assertEqual(len(self.transport.calls), 1)

    def test_titles_for_each_mix(self):
        self.assertEqual(waiting_title(1, 0), "1 lesson waits for your OK")
        self.assertEqual(waiting_title(2, 0), "2 lessons wait for your OK")
        self.assertEqual(waiting_title(0, 1), "1 skill waits for your OK")
        self.assertEqual(waiting_title(0, 3), "3 skills wait for your OK")
        self.assertEqual(waiting_title(2, 1), "2 lessons and 1 skill wait for your OK")
        self.assertEqual(waiting_title(1, 1), "1 lesson and 1 skill wait for your OK")

    def test_one_lesson_and_skills_end_to_end(self):
        self.save()
        self.assertEqual(self.n.flush_waiting(), "1 lesson waits for your OK")
        self.now += 700
        self.draft("rotate-logs")
        self.assertEqual(self.n.flush_waiting(), "1 skill waits for your OK")
        self.now += 700
        self.save()
        self.save()
        self.draft("rotate-logs-two")
        self.assertEqual(self.n.flush_waiting(), "2 lessons and 1 skill wait for your OK")

    def test_window_timer_starts_on_the_first_item_only(self):
        self.n.synchronous = False
        with mock.patch.object(nmod.threading, "Timer") as timer:
            timer.return_value = mock.Mock()
            self.save()
            self.save()
            self.assertEqual(timer.call_count, 1)
            self.assertEqual(timer.call_args[0][0], nmod.WAITING_WINDOW_S)
            self.assertTrue(timer.return_value.start.called)
        self.n._timer = None
        self.n.synchronous = True

    def test_typed_pending_and_imported_lessons_count(self):
        reason, _x = self.w.add_user("typed problem text", "typed fix text for it", pending=True)
        self.assertEqual(reason, "")
        pack = {"format": wisdom.PACK_FORMAT, "version": 1,
                "lessons": [{"problem": "pack problem one text", "fix": "pack fix one text"},
                            {"problem": "pack problem two text", "fix": "pack fix two text"}]}
        self.assertEqual(self.w.import_pack(pack)["added"], 2)
        self.assertEqual(self.n.flush_waiting(), "3 lessons wait for your OK")

    def test_imported_skill_counts(self):
        src = self.dir / "incoming" / "imp-skill"
        src.mkdir(parents=True)
        (src / "SKILL.md").write_text("---\nname: imp-skill\ndescription: imported rotate\n---\n" + BODY, encoding="utf-8")
        ok, why, _name = skills.SkillStore(self.home).import_path(src)
        self.assertTrue(ok, why)
        self.assertEqual(self.n.flush_waiting(), "1 skill waits for your OK")


class LimitTests(WaitingCase):
    def test_at_most_one_notice_per_ten_minutes(self):
        self.save()
        self.assertEqual(self.n.flush_waiting(), "1 lesson waits for your OK")
        self.now += 100
        self.save()
        self.assertIsNone(self.n.flush_waiting())  # too soon: kept, nothing sent
        self.assertEqual(len(self.pushes()), 1)
        self.now += 100
        self.save()
        self.assertIsNone(self.n.flush_waiting())
        self.now = 1000.0 + 600.0  # exactly ten minutes after the first notice
        self.assertEqual(self.n.flush_waiting(), "2 lessons wait for your OK")  # one later notice covers everything kept
        self.assertEqual(len(self.pushes()), 2)

    def test_next_window_waits_out_the_limit(self):
        self.n.synchronous = False
        self.n._last_waiting = self.now - 100
        with mock.patch.object(nmod.threading, "Timer") as timer:
            timer.return_value = mock.Mock()
            self.save()
            self.assertAlmostEqual(timer.call_args[0][0], 500.0)
        self.n._timer = None
        self.n.synchronous = True

    def test_other_kinds_are_not_limited_or_counted(self):
        self.save()
        self.n.flush_waiting()
        self.n.run_ended({"status": "done"}, "c1", "P")
        self.n.run_ended({"status": "done"}, "c2", "P")
        self.assertEqual(len(self.pushes()), 3)


class PayloadTests(WaitingCase):
    def test_no_text_name_or_id_on_any_channel_and_no_token_or_actions(self):
        topic = self.n.update_settings({"ntfy": {"enabled": True}})["ntfy"]["topic"]
        self.n.update_settings({"email": {"enabled": True, "host": "smtp.example.com", "from": "a@example.com", "to": "b@example.com"}})
        lesson = self.save(kw={"tags": "gizmotag"})
        self.draft("zebra-quill-skill")
        title = self.n.flush_waiting()
        self.assertEqual(title, "1 lesson and 1 skill wait for your OK")
        forbidden = ["ZEBRAQUILL", "gizmo", "frobnicating", lesson["id"], "zebra-quill-skill", "zebra", "rotate", "Rotating"]
        # web push: decrypted payload
        push = self.pushes()
        self.assertEqual(push, [{"t": title, "u": "/#wisdom"}])
        blob = json.dumps(push)
        # ntfy: body, url and headers
        (url, headers, body), = self.ntfy()
        self.assertEqual(url, "https://ntfy.sh/" + topic)
        self.assertEqual(body.decode(), title)
        self.assertEqual(set(headers), {"Title", "Content-Type"})  # no Click, Actions, Attach or Tags header
        blob += url + json.dumps(headers) + body.decode()
        # email: the whole message
        self.assertEqual(len(self.smtp.sent), 1)
        mail = self.smtp.sent[0]
        self.assertEqual(mail["Subject"], title)
        blob += mail.as_string()
        for bad in forbidden:
            self.assertNotIn(bad.lower(), blob.lower(), bad)
        for bad in ("?t=", "?p=", "token", "http://", "actions"):
            self.assertNotIn(bad, push[0]["u"] + body.decode() + json.dumps(headers).lower() + mail.get_content().lower())
        self.assertTrue(push[0]["u"].startswith("/#wisdom"))

    def test_in_app_event_has_no_chat_or_text(self):
        seen = []
        self.app.bus.publish = lambda kind, data: seen.append((kind, data))
        self.save()
        self.n.flush_waiting()
        self.assertEqual(seen, [("notice", {"kind": WAITING, "title": "1 lesson waits for your OK", "chat": "", "run": ""})])


class SwitchTests(WaitingCase):
    def test_setting_off_sends_nothing_and_keeps_nothing(self):
        self.n.update_settings({"kinds": {WAITING: False}})
        self.save()
        self.draft("some-skill")
        self.assertEqual(self.n._waiting, {"lesson": set(), "skill": set()})
        self.assertIsNone(self.n.flush_waiting())
        self.assertEqual(self.transport.calls, [])

    def test_turned_off_during_the_window(self):
        self.save()
        self.n.update_settings({"kinds": {WAITING: False}})
        self.assertIsNone(self.n.flush_waiting())
        self.assertEqual(self.transport.calls, [])

    def test_old_saved_settings_load_and_get_the_new_kind_on(self):
        old = {"notify": {"webpush": {"enabled": True, "sub": "mailto:x@example.com"},
                          "ntfy": {"enabled": True, "topic": "trigami-" + "a" * 22},
                          "email": {"enabled": False, "host": "smtp.example.com", "port": 465, "starttls": False, "user": "u", "from": "", "to": ""}}}
        (self.home / "gui.json").write_text(json.dumps({**json.loads(self.gui_json() or "{}"), **old}), encoding="utf-8")
        s = self.n.settings()
        self.assertEqual(s["kinds"], {WAITING: True, JOB_GREW: True})
        self.assertEqual(s["ntfy"], {"enabled": True, "topic": "trigami-" + "a" * 22})
        self.assertEqual((s["email"]["host"], s["email"]["port"], s["email"]["user"]), ("smtp.example.com", 465, "u"))
        self.assertEqual(s["webpush"]["sub"], "mailto:x@example.com")
        self.assertTrue(self.n.view()["kinds"][WAITING])
        # the channels already set up get the notice with no action from the user
        self.save()
        self.assertEqual(self.n.flush_waiting(), "1 lesson waits for your OK")
        self.assertEqual(len(self.pushes()), 1)
        self.assertEqual(len(self.ntfy()), 1)

    def test_garbage_in_saved_kinds_reads_as_default(self):
        for junk in ("x", [], {WAITING: "no"}, {WAITING: None}, 5):
            (self.home / "gui.json").write_text(json.dumps({"notify": {"kinds": junk}}), encoding="utf-8")
            self.assertEqual(self.n.settings()["kinds"], {WAITING: True, JOB_GREW: True}, junk)

    def test_saving_the_switch_keeps_the_rest(self):
        self.n.update_settings({"ntfy": {"enabled": True}})
        topic = self.n.settings()["ntfy"]["topic"]
        out = self.n.update_settings({"kinds": {WAITING: False, "run_finished": False, "nonsense": True}})
        self.assertEqual(out["kinds"], {WAITING: False, JOB_GREW: True})
        self.assertEqual(self.n.settings()["ntfy"], {"enabled": True, "topic": topic})
        self.assertEqual(self.n.update_settings({"kinds": {WAITING: True}})["kinds"], {WAITING: True, JOB_GREW: True})

    def test_route_round_trip(self):
        status, _h, body = self.c.post("/api/notify/settings", {"kinds": {WAITING: False}})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.c.get("/api/notify/settings")[2]["kinds"], {WAITING: False, JOB_GREW: True})

    def test_kind_is_registered(self):
        self.assertIn(WAITING, KINDS)


class NothingToSayTests(WaitingCase):
    def test_private_mode_sends_nothing(self):
        run = wisdom.WisdomRun(self.w, "proj", set(), private=True)
        run.fixed, run.fixed_source = {"tool": "bash"}, "retry"
        self.assertIn("Private mode", run.save("it failed with a gizmo", "use the gizmo flag instead"))
        self.assertEqual(self.n._waiting, {"lesson": set(), "skill": set()})
        self.assertIsNone(self.n.flush_waiting())
        self.assertEqual(self.transport.calls, [])

    def test_held_items_send_nothing(self):
        lesson = self.save()
        self.draft("held-skill")
        with mock.patch.object(tripwire, "held", side_effect=lambda home, kind: {lesson["id"]: "added outside"} if kind == "lesson" else {"held-skill": "changed"}):
            self.assertIsNone(self.n.flush_waiting())
        self.assertEqual(self.transport.calls, [])

    def test_everything_held_sends_nothing(self):
        self.save()
        self.draft("held-skill")
        with mock.patch.object(tripwire, "held", return_value={tripwire.HOLD_ALL: "restore"}):
            self.assertIsNone(self.n.flush_waiting())
        self.assertEqual(self.transport.calls, [])

    def test_a_held_one_does_not_hide_the_others(self):
        a = self.save()
        self.save()
        with mock.patch.object(tripwire, "held", return_value={a["id"]: "added outside"}):
            self.assertEqual(self.n.flush_waiting(), "1 lesson waits for your OK")

    def test_saved_already_approved_sends_nothing(self):
        reason, lesson = self.w.add_user("typed on this screen", "typed fix on this screen")
        self.assertEqual((reason, lesson["status"]), ("", "verified"))
        ok, _why = skills.SkillStore(self.home).add_user("own-skill", "my skill", BODY, local=True)
        self.assertTrue(ok)
        self.assertEqual(self.n._waiting, {"lesson": set(), "skill": set()})
        self.assertIsNone(self.n.flush_waiting())
        self.assertEqual(self.transport.calls, [])

    def test_approved_or_removed_inside_the_window_sends_nothing(self):
        a = self.save()
        b = self.save()
        c = self.save()
        self.assertTrue(self.w.approve(a["id"]))
        self.w.auto_approve(b["id"], "test", "evidence")
        self.assertTrue(self.w.delete(c["id"]))
        self.assertIsNone(self.n.flush_waiting())
        self.assertEqual(self.transport.calls, [])

    def test_a_skill_that_waits_for_approve_because_of_code_counts(self):
        ok, _why = skills.SkillStore(self.home).add_user("code-skill", "mine", BODY + "\n```\nrm -rf old\n```\n", local=True)
        self.assertTrue(ok)
        self.assertEqual(self.n.flush_waiting(), "1 skill waits for your OK")

    def test_another_home_is_ignored(self):
        pending_signal.emit(self.home.parent / "other-home", "lesson", "abc")
        self.assertEqual(self.n._waiting, {"lesson": set(), "skill": set()})

    def test_a_listener_that_raises_never_reaches_the_store(self):
        undo = pending_signal.subscribe(lambda *a: 1 / 0)
        self.addCleanup(undo)
        self.save()  # no exception
        self.assertEqual(self.n.flush_waiting(), "1 lesson waits for your OK")
