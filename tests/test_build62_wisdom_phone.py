"""Build 62: approving Wisdom lessons from another device. Off by default, switched on only from this computer's own screen,
and each approval needs a tap on the paired phone that lists what is being approved. A fake phone stands in; no real phone
was used."""

import json
import threading
import unittest

from trigami.remote.store import read_settings, read_wisdom_setting, write_settings
from trigami.ui import wisdom_api
from trigami.wisdom import Wisdom, _approved, content_hash

from .test_remote_setup import FakePhone
from .ui_harness import GuiCase, wait_for
from ._pro import needs_pro


class WisdomPhoneCase(GuiCase):
    def setUp(self):
        super().setUp()
        self.inst.app._phone = FakePhone()
        self.addCleanup(setattr, wisdom_api, "APPROVAL_S", wisdom_api.APPROVAL_S)

    def add(self, wrong="it broke", works="do the thing", n=0):
        w = Wisdom(self.home)
        reason, x = w.add(scope="global", trigger={"keywords": [f"zork{n}"]}, wrong=wrong, works=works, source="retry")
        self.assertEqual(reason, "")
        return x

    def shown(self, x):
        return {"id": x["id"], "hash": content_hash(x)}

    def remote(self):
        self.inst.app.bind_host = "0.0.0.0"
        self.addCleanup(setattr, self.inst.app, "bind_host", "127.0.0.1")

    def local(self):
        self.inst.app.bind_host = "127.0.0.1"

    def allow(self, on=True):
        self.local()
        self.assertEqual(self.c.post("/api/wisdom/remote-approve", {"enabled": on})[0], 200)

    def answer_when_pending(self, approve, by, before=None):
        out = {}

        def go():
            payload = wait_for(lambda: next(iter(self.inst.app.broker.pending_payloads()), None))
            out["payload"] = payload
            if before:
                before()
            self.inst.app.broker.answer(payload["id"], approve, by=by)
        t = threading.Thread(target=go, daemon=True)
        t.start()
        return t, out

    def pending(self, lid):
        return next(x for x in Wisdom(self.home).all() if x["id"] == lid)

    def is_approved(self, lid):
        return _approved(self.pending(lid))

    def audit_lines(self):
        p = self.home / "audit.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


class SettingTests(WisdomPhoneCase):
    def test_default_off_and_unreadable_means_off(self):
        self.assertFalse(read_wisdom_setting(self.home))
        self.assertFalse(self.c.get("/api/wisdom")[2]["allow_remote_approve"])
        (self.home / "remote").mkdir(parents=True, exist_ok=True)
        (self.home / "remote" / "settings.json").write_text("{not json", encoding="utf-8")
        self.assertFalse(read_wisdom_setting(self.home))
        (self.home / "remote" / "settings.json").write_text('{"allow_remote_wisdom": "yes"}', encoding="utf-8")
        self.assertFalse(read_wisdom_setting(self.home))

    @needs_pro
    def test_on_only_from_this_computer_off_from_anywhere_and_audited(self):
        self.remote()
        self.assertEqual(self.c.post("/api/wisdom/remote-approve", {"enabled": True})[0], 403)
        self.assertFalse(read_wisdom_setting(self.home))
        self.local()
        self.assertEqual(self.c.post("/api/wisdom/remote-approve", {"enabled": True})[2], {"allow_remote_approve": True})
        self.assertEqual(self.c.post("/api/wisdom/remote-approve", {"enabled": "yes"})[0], 400)
        self.remote()
        self.assertEqual(self.c.post("/api/wisdom/remote-approve", {"enabled": False})[2], {"allow_remote_approve": False})
        tools = [(a["tool"], a["verdict"]) for a in self.audit_lines()]
        self.assertIn(("mcp_wisdom_remote_setting", "deny"), tools)
        self.assertIn(("wisdom_remote_setting", "allow"), tools)

    def test_the_two_settings_do_not_overwrite_each_other(self):
        self.allow()
        write_settings(self.home, True)
        self.assertTrue(read_wisdom_setting(self.home))
        self.assertTrue(read_settings(self.home)["allow_remote_enable"])
        self.assertEqual(self.c.post("/api/wisdom/remote-approve", {"enabled": False})[0], 200)
        self.assertTrue(read_settings(self.home)["allow_remote_enable"])
        self.assertEqual(read_settings(self.home), {"allow_remote_enable": True})


class ApproveTests(WisdomPhoneCase):
    def test_local_approval_is_unchanged(self):
        x = self.add()
        self.assertEqual(self.c.post("/api/wisdom/approve", {"id": x["id"]})[0], 200)
        self.assertTrue(self.is_approved(x["id"]))
        self.assertEqual(self.c.post("/api/wisdom/approve", {"id": x["id"]})[0], 404)

    @needs_pro
    def test_setting_off_is_403_and_nothing_is_asked(self):
        x = self.add()
        self.remote()
        status, _h, _b = self.c.post("/api/wisdom/approve", {"lessons": [self.shown(x)]})
        self.assertEqual(status, 403)
        self.assertEqual(list(self.inst.app.broker.pending_payloads()), [])
        self.assertFalse(self.is_approved(x["id"]))
        self.assertTrue(any(a["tool"] == "wisdom_approve" and a["verdict"] == "deny" for a in self.audit_lines()))
        status, _h, _b = self.c.post("/api/wisdom/approve", {"id": x["id"]})  # the old body is refused the same way
        self.assertEqual(status, 403)

    @needs_pro
    def test_on_but_no_phone_is_409(self):
        x = self.add()
        self.allow()
        self.inst.app._phone = FakePhone(active=False)
        self.remote()
        status, _h, err = self.c.post("/api/wisdom/approve", {"lessons": [self.shown(x)]})
        self.assertEqual(status, 409)
        self.assertIn("phone", err["error"])
        self.assertFalse(self.is_approved(x["id"]))

    @needs_pro
    def test_phone_approves_and_the_lesson_is_signed_and_the_card_lists_it(self):
        a, b = self.add("first wrong", "first works", 1), self.add("second wrong", "second works", 2)
        self.allow()
        self.remote()
        t, seen = self.answer_when_pending(True, "phone")
        status, _h, body = self.c.post("/api/wisdom/approve", {"lessons": [self.shown(a), self.shown(b)]})
        t.join(5)
        self.assertEqual(status, 200, body)
        self.assertEqual(sorted(body["approved"]), sorted([a["id"], b["id"]]))
        self.assertTrue(self.is_approved(a["id"]) and self.is_approved(b["id"]))
        card = seen["payload"]["args_text"]
        self.assertIn("first wrong", card)
        self.assertIn("second works", card)
        self.assertEqual(seen["payload"]["rule"], "wisdom.approve_device")
        tools = [(x["tool"], x["verdict"]) for x in self.audit_lines()]
        self.assertIn(("wisdom_approve_request", "allow"), tools)
        self.assertIn(("wisdom_approve", "allow"), tools)

    def test_phone_denies_lesson_stays_pending(self):
        x = self.add()
        self.allow()
        self.remote()
        t, _s = self.answer_when_pending(False, "phone")
        self.assertEqual(self.c.post("/api/wisdom/approve", {"lessons": [self.shown(x)]})[0], 403)
        t.join(5)
        self.assertFalse(self.is_approved(x["id"]))

    def test_no_answer_times_out(self):
        x = self.add()
        self.allow()
        self.remote()
        wisdom_api.APPROVAL_S = 0.3
        self.assertEqual(self.c.post("/api/wisdom/approve", {"lessons": [self.shown(x)]})[0], 403)
        self.assertFalse(self.is_approved(x["id"]))

    def test_an_answer_from_a_gui_counts_as_no(self):
        x = self.add()
        self.allow()
        self.remote()
        t, _s = self.answer_when_pending(True, "user")
        self.assertEqual(self.c.post("/api/wisdom/approve", {"lessons": [self.shown(x)]})[0], 403)
        t.join(5)
        self.assertFalse(self.is_approved(x["id"]))

    def test_braveheart_does_not_answer_it(self):
        x = self.add()
        self.allow()
        self.inst.app.broker.set_braveheart(True)
        self.addCleanup(self.inst.app.broker.set_braveheart, False)
        wisdom_api.APPROVAL_S = 0.3
        self.remote()
        self.assertEqual(self.c.post("/api/wisdom/approve", {"lessons": [self.shown(x)]})[0], 403)
        self.assertFalse(self.is_approved(x["id"]))

    @needs_pro
    def test_content_changed_while_waiting_stays_unapproved(self):
        a, b = self.add("keep wrong", "keep works", 1), self.add("edit wrong", "edit works", 2)
        self.allow()
        self.remote()

        def edit_b():
            Wisdom(self.home)._mut(b["id"], works="changed after it was shown")  # edited on disk, not signed
        t, _s = self.answer_when_pending(True, "phone", before=edit_b)
        status, _h, body = self.c.post("/api/wisdom/approve", {"lessons": [self.shown(a), self.shown(b)]})
        t.join(5)
        self.assertEqual(status, 200)
        self.assertEqual(body["approved"], [a["id"]])
        self.assertEqual(body["skipped"], [b["id"]])
        self.assertTrue(self.is_approved(a["id"]))
        self.assertFalse(self.is_approved(b["id"]))

    @needs_pro
    def test_a_wrong_hash_is_refused_before_the_phone_is_asked(self):
        a = self.add("one", "one works", 1)
        self.allow()
        self.remote()
        status, _h, _b = self.c.post("/api/wisdom/approve", {"lessons": [{"id": a["id"], "hash": "0" * 64}]})
        self.assertEqual(status, 409)  # review M2: the card only ever shows text the hash covers
        self.assertEqual(list(self.inst.app.broker.pending_payloads()), [])
        self.assertFalse(self.is_approved(a["id"]))

    @needs_pro
    def test_a_lesson_added_while_waiting_is_not_covered(self):
        a = self.add("one", "one works", 1)
        self.allow()
        self.remote()
        late = {}

        def add_late():
            late["x"] = self.add("late wrong", "late works", 9)
        t, out = self.answer_when_pending(True, "phone", before=add_late)
        status, _h, body = self.c.post("/api/wisdom/approve", {"lessons": [self.shown(a)]})
        t.join(5)
        self.assertEqual((status, body["approved"]), (200, [a["id"]]))
        self.assertTrue(self.is_approved(a["id"]))
        self.assertFalse(self.is_approved(late["x"]["id"]))

    @needs_pro
    def test_the_card_shows_the_whole_lesson_and_its_scope_on_one_line_each(self):
        long_works = "w" * 250 + " END"
        a = self.add("line one\nline two", long_works, 2)
        self.allow()
        self.remote()
        t, out = self.answer_when_pending(False, "phone")
        self.c.post("/api/wisdom/approve", {"lessons": [self.shown(a)]})
        t.join(5)
        text = str(out["payload"])
        self.assertIn("END", text)  # review M1: never cut
        self.assertIn("for: global", text)

    @needs_pro
    def test_the_setting_turned_off_while_waiting_refuses(self):
        x = self.add()
        self.allow()
        self.remote()
        t, _s = self.answer_when_pending(True, "phone", before=lambda: __import__("trigami.remote.store", fromlist=["x"]).write_wisdom_setting(self.home, False))
        status, _h, _b = self.c.post("/api/wisdom/approve", {"lessons": [self.shown(x)]})
        t.join(5)
        self.assertEqual(status, 409)
        self.assertFalse(self.is_approved(x["id"]))

    @needs_pro
    def test_a_second_request_for_the_same_lesson_is_refused(self):
        x = self.add()
        self.allow()
        self.remote()
        first = {}

        def go():
            first["r"] = self.c.post("/api/wisdom/approve", {"lessons": [self.shown(x)]})
        t0 = threading.Thread(target=go, daemon=True)
        t0.start()
        wait_for(lambda: next(iter(self.inst.app.broker.pending_payloads()), None))
        self.assertEqual(self.c.post("/api/wisdom/approve", {"lessons": [self.shown(x)]})[0], 409)
        payload = next(iter(self.inst.app.broker.pending_payloads()))
        self.inst.app.broker.answer(payload["id"], True, by="phone")
        t0.join(5)
        self.assertEqual(first["r"][0], 200)
        self.assertTrue(self.is_approved(x["id"]))

    @needs_pro
    def test_batch_cap_and_bad_bodies(self):
        self.allow()
        self.remote()
        many = [{"id": f"id{i}", "hash": "a" * 16} for i in range(wisdom_api.MAX_BATCH + 1)]
        self.assertEqual(self.c.post("/api/wisdom/approve", {"lessons": many})[0], 400)
        self.assertEqual(self.c.post("/api/wisdom/approve", {"lessons": []})[0], 400)
        self.assertEqual(self.c.post("/api/wisdom/approve", {"lessons": [{"id": "x"}]})[0], 400)
        self.assertEqual(list(self.inst.app.broker.pending_payloads()), [])

    @needs_pro
    def test_builtin_lessons_are_never_approved(self):
        self.allow()
        self.remote()
        status, _h, _b = self.c.post("/api/wisdom/approve", {"lessons": [{"id": "builtin:robocopy", "hash": "b" * 64}]})
        self.assertEqual(status, 409)  # not waiting for an OK: nothing is asked

    def test_the_list_carries_the_hash_and_the_setting(self):
        x = self.add()
        body = self.c.get("/api/wisdom")[2]
        row = next(r for r in body["lessons"] if r["id"] == x["id"])
        self.assertEqual(row["hash"], content_hash(next(y for y in Wisdom(self.home).all() if y["id"] == x["id"])))
        self.assertEqual((body["allow_remote_approve"], body["max_batch"]), (False, wisdom_api.MAX_BATCH))


if __name__ == "__main__":
    unittest.main()
