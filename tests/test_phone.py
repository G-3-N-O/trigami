"""Phone approvals (ARCHITECTURE M6): a fake Telegram API only. Nothing here contacts Telegram, a real
model, or the real OS secret store."""

import json
import threading
import time
import unittest
import urllib.error
from unittest import mock

from trigami.config import Settings, project_policy_path, save_settings
from trigami.ui import launch, phone
from trigami.ui.phone import PhoneBridge, PhoneError, build_message, phone_clean

from .ui_harness import Client, GuiCase, wait_for
from ._pro import needs_pro

TOKEN = "123456789:AAH-fake_token_for_tests_0123456789abc"
CHAT = 424242
OTHER = 999


class MemSecrets:
    kind = "memory"

    def __init__(self):
        self.d = {}

    def get(self, account):
        return self.d.get(account)

    def set(self, account, value):
        self.d[account] = value

    def delete(self, account):
        self.d.pop(account, None)


class FakeTelegram:
    """Just enough of the Bot API: getMe, getUpdates, sendMessage, editMessageText, answerCallbackQuery."""

    def __init__(self):
        self.lock = threading.Lock()
        self.updates, self.next_update, self.next_message = [], 1, 5000
        self.sent, self.edits, self.answers, self.tokens = [], [], [], []
        self.calls = []
        self.fail = None  # an exception to raise on every call

    def factory(self, token):
        self.tokens.append(token)
        return _FakeClient(self)

    def push(self, **update):
        with self.lock:
            update["update_id"] = self.next_update
            self.next_update += 1
            self.updates.append(update)

    def say(self, text, *, chat=CHAT, sender=CHAT, ctype="private", first="Max", age=0):
        self.push(message={"text": text, "date": int(time.time()) - age, "chat": {"id": chat, "type": ctype},
                           "from": {"id": sender, "first_name": first, "username": "max"}})

    def tap(self, cid, approve=True, *, chat=CHAT, sender=CHAT, message_id=None):
        mid = message_id if message_id is not None else self.sent[-1]["message_id"]
        self.push(callback_query={"id": f"q{self.next_update}", "data": f"{'a' if approve else 'd'}:{cid}",
                                  "from": {"id": sender}, "message": {"message_id": mid, "chat": {"id": chat}}})


class _FakeClient:
    def __init__(self, fake):
        self.f = fake

    def call(self, method, params=None, timeout=15.0):
        f, params = self.f, params or {}
        if f.fail is not None:
            raise f.fail
        with f.lock:
            f.calls.append(method)
        if method == "getMe":
            return {"username": "trigami_test_bot"}
        if method == "getUpdates":
            off = params.get("offset")
            with f.lock:
                if off == -1:
                    return f.updates[-1:]
                got = [u for u in f.updates if off is None or u["update_id"] >= off]
            if not got:
                time.sleep(0.02)
            return got
        with f.lock:
            if method == "sendMessage":
                f.next_message += 1
                rec = dict(params, message_id=f.next_message)
                f.sent.append(rec)
                return {"message_id": f.next_message}
            if method == "editMessageText":
                f.edits.append(params)
            elif method == "answerCallbackQuery":
                f.answers.append(params)
        return True


class PhoneCase(GuiCase):
    def setUp(self):
        super().setUp()
        self.fake = FakeTelegram()
        self.secrets = MemSecrets()
        self.app = self.inst.app
        self.bridge = PhoneBridge(self.app, secrets=self.secrets, api_factory=self.fake.factory, poll_timeout=0)
        self.app._phone = self.bridge
        self.addCleanup(self.bridge.shutdown)

    def listening(self):
        """The poller has done its first pass (anything older was dropped), so what is said next is seen."""
        wait_for(lambda: self.bridge._offset is not None)

    def pair(self, enable=True):
        self.bridge.save_token(TOKEN)
        code = self.bridge.start_pairing()["pairing"]["code"]
        self.listening()
        self.fake.say(f"/start {code}")
        wait_for(lambda: (self.bridge.view()["pairing"] or {}).get("state") == "found")
        self.bridge.confirm_pairing()
        if enable:
            self.bridge.enable()

    def ask(self, tool="shell", shown='{"command": "dir C:\\\\work"}', reason="shell commands ask first",
            locked=False, rule="shell.confirm"):
        out = {}
        t = threading.Thread(target=lambda: out.update(ok=self.app.broker._ask(
            "run1", lambda: False, tool, shown, reason, rule, locked, None)), daemon=True)
        t.start()
        wait_for(lambda: self.app.broker.pending_payloads())
        self.addCleanup(t.join, 5)
        return self.app.broker.pending_payloads()[0]["id"], out, t

    def card(self, n=1):
        """The nth message that carries buttons."""
        wait_for(lambda: len([m for m in self.fake.sent if "reply_markup" in m]) >= n)
        return [m for m in self.fake.sent if "reply_markup" in m][n - 1]

    def set_policy(self, **kw):
        save_settings(project_policy_path(self.ws, self.home), Settings(**kw))


class OffByDefaultTests(PhoneCase):
    def test_nothing_runs_or_connects_until_set_up(self):
        v = self.c.get("/api/phone")[2]
        self.assertEqual((v["enabled"], v["paired"], v["token_saved"], v["running"], v["pairing"]),
                         (False, False, False, False, None))
        self.assertEqual(self.fake.calls, [])
        self.assertIsNone(self.bridge._poller)
        self.assertFalse([t for t in threading.enumerate() if t.name.startswith("trigami-phone")])

    def test_launch_autostart_is_a_no_op_when_off(self):
        inst = self.start(home=self.home)
        self.assertIsNone(inst.app._phone._poller)

    def test_the_real_store_is_never_a_file(self):
        with mock.patch("trigami.share.secret_store.default_store") as ds:
            phone.open_phone_secrets(self.home)
        self.assertIs(ds.call_args.kwargs["allow_file"], False)
        self.assertEqual(ds.call_args.kwargs["service"], "Trigami phone")


class TokenTests(PhoneCase):
    def test_bad_token_shape_is_a_plain_400(self):
        status, _h, err = self.c.put("/api/phone/token", {"token": "not a token"})
        self.assertEqual(status, 400)
        self.assertIn("BotFather", err["error"])
        self.assertEqual(self.fake.tokens, [])

    def test_token_goes_to_the_secret_store_only(self):
        status, _h, body = self.c.put("/api/phone/token", {"token": TOKEN})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.secrets.d, {phone.ACCOUNT: TOKEN})
        self.assertEqual(body["bot"], "trigami_test_bot")
        self.assertTrue(body["token_saved"])
        self.assertNotIn(TOKEN, json.dumps(body))
        self.assertNotIn(TOKEN, json.dumps(self.c.get("/api/phone")[2]))
        self.assertNotIn(TOKEN, json.dumps(self.c.get("/api/state")[2]))
        for f in self.home.rglob("*"):
            if f.is_file():
                self.assertNotIn(TOKEN, f.read_text(encoding="utf-8", errors="ignore"), f.name)

    def test_errors_never_carry_the_token(self):
        self.fake.fail = RuntimeError(f"https://api.telegram.org/bot{TOKEN}/getMe failed")
        status, _h, err = self.c.put("/api/phone/token", {"token": TOKEN})
        self.assertEqual(status, 400)
        self.assertNotIn(TOKEN, err["error"])
        self.assertNotIn("AAH-fake", err["error"])

    def test_the_real_transport_scrubs_urls_from_errors(self):
        api = phone.TelegramApi(TOKEN)
        with mock.patch("urllib.request.urlopen",
                        side_effect=urllib.error.URLError(f"bad url .../bot{TOKEN}/getMe")):
            with self.assertRaises(PhoneError) as cm:
                api.call("getMe")
        self.assertNotIn(TOKEN, str(cm.exception))
        self.assertNotIn("AAH-fake", str(cm.exception))

    def test_forget_removes_the_token(self):
        self.pair()
        self.assertEqual(self.c.delete("/api/phone")[0], 200)
        self.assertEqual(self.secrets.d, {})
        v = self.c.get("/api/phone")[2]
        self.assertEqual((v["token_saved"], v["paired"], v["enabled"]), (False, False, False))


class RunEndNoticeTests(PhoneCase):
    def test_a_stopped_run_is_told_to_the_phone_and_a_finished_one_is_not(self):
        from trigami.ui.runner import _tell_phone_how_it_ended
        self.pair()
        before = len(self.fake.sent)
        _tell_phone_how_it_ended(self.app, {"status": "done", "final": "All good.", "steps": 3})
        time.sleep(0.3)
        self.assertEqual(len(self.fake.sent), before)
        _tell_phone_how_it_ended(self.app, {"status": "budget", "final": "", "steps": 20})
        wait_for(lambda: len(self.fake.sent) > before)
        self.assertIn("step limit", self.fake.sent[-1]["text"])
        self.assertNotIn("reply_markup", self.fake.sent[-1])


class RemoteGuiRefusalTests(PhoneCase):
    @needs_pro
    def test_setup_is_refused_over_a_remote_gui(self):
        self.app.bind_host = "0.0.0.0"  # as if the GUI were reachable from the network
        for method, path, body in (("PUT", "/api/phone/token", {"token": TOKEN}), ("POST", "/api/phone/pair", {}),
                                   ("PUT", "/api/phone", {"enabled": True}), ("DELETE", "/api/phone", None),
                                   ("POST", "/api/phone/test", {}), ("POST", "/api/phone/pair/confirm", {})):
            status, _h, _err = self.c.request(method, path, body)
            self.assertEqual(status, 403, (method, path))
        self.assertEqual(self.secrets.d, {})
        self.assertEqual(self.c.get("/api/phone")[0], 200)  # looking is fine

    def test_phone_routes_need_the_session_token(self):
        anon = Client(self.inst, cookie=False, header=False)
        self.assertEqual(anon.get("/api/phone")[0], 401)
        self.assertEqual(anon.put("/api/phone/token", {"token": TOKEN})[0], 401)


class PairingTests(PhoneCase):
    def begin(self):
        self.bridge.save_token(TOKEN)
        p = self.bridge.start_pairing()["pairing"]
        self.listening()
        return p

    def test_link_and_code(self):
        p = self.begin()
        self.assertEqual(p["link"], f"https://t.me/trigami_test_bot?start={p['code']}")
        self.assertGreaterEqual(len(p["code"]), 8)

    def test_wrong_code_bare_start_and_groups_are_ignored(self):
        p = self.begin()
        self.fake.say("/start")
        self.fake.say("/start wrongcode1")
        self.fake.say(f"/start {p['code']}", ctype="group", chat=-100)
        self.fake.say("hello " + p["code"])
        time.sleep(0.4)
        self.assertEqual(self.bridge.view()["pairing"]["state"], "waiting")
        self.assertFalse(self.bridge.view()["paired"])
        self.assertEqual(self.fake.sent, [])  # no reply to strangers

    def test_good_code_shows_the_account_and_needs_a_yes(self):
        p = self.begin()
        self.fake.say(f"/start {p['code']}", first="Max")
        found = wait_for(lambda: self.bridge.view()["pairing"]["state"] == "found" and self.bridge.view()["pairing"])
        self.assertIn("Max", found["found"])
        self.assertFalse(self.bridge.view()["paired"])
        view = self.bridge.confirm_pairing()
        self.assertTrue(view["paired"])
        self.assertFalse(view["enabled"])  # pairing never turns it on
        self.assertEqual(self.c.get("/api/phone")[2]["phone"], view["phone"])
        wait_for(lambda: self.fake.sent)  # the "connected" note
        self.assertNotIn("reply_markup", self.fake.sent[0])

    def test_messages_from_before_pairing_started_are_dropped(self):
        self.bridge.save_token(TOKEN)
        self.fake.say("/start oldcode12345")
        code = self.bridge.start_pairing()["pairing"]["code"]
        self.listening()
        self.fake.say(f"/start {code}")
        wait_for(lambda: self.bridge.view()["pairing"]["state"] == "found")

    def test_too_many_wrong_tries_cancel_the_pairing(self):
        self.begin()
        for i in range(phone.MAX_PAIRING_FAILS):
            self.fake.say(f"/start nope{i}nope")
        wait_for(lambda: self.bridge.view()["pairing"] is None)

    def test_expired_code_is_dead(self):
        p = self.begin()
        with self.bridge._lock:
            self.bridge._pairing["expires"] = time.monotonic() - 1
        self.fake.say(f"/start {p['code']}")
        time.sleep(0.3)
        self.assertIsNone(self.bridge.view()["pairing"])
        self.assertFalse(self.bridge.view()["paired"])

    def test_cancel(self):
        self.begin()
        self.assertEqual(self.c.delete("/api/phone/pair")[0], 200)
        self.assertIsNone(self.c.get("/api/phone")[2]["pairing"])


class ApprovalTests(PhoneCase):
    def setUp(self):
        super().setUp()
        self.pair()

    def test_message_says_exactly_what_will_run(self):
        cid, _out, _t = self.ask()
        msg = self.card()
        text = msg["text"]
        for want in ("Tool: shell", '{"command": "dir C:\\\\work"}', "Project: ", "shell commands ask first", "10 minutes"):
            self.assertIn(want, text)
        self.assertNotIn("parse_mode", msg)
        buttons = [b["text"] for b in msg["reply_markup"]["inline_keyboard"][0]]
        self.assertEqual(buttons, ["Approve", "Deny"])
        self.assertEqual(msg["chat_id"], CHAT)
        self.app.broker.answer(cid, False)

    def test_project_machine_and_server_are_named(self):
        name = self.app.projects.active()["name"]
        payload = {"id": "x", "tool": "mcp__fs__read", "args_text": "{}", "reason": "r", "machine": "box as claude",
                   "server": "fs", "timeout_s": 120}
        text, ok = build_message(payload, name)
        self.assertTrue(ok)
        for want in (f"Project: {name}", "Network machine: box as claude", "Tool server: fs"):
            self.assertIn(want, text)

    def test_approve_tap_answers_the_same_confirm(self):
        cid, out, t = self.ask()
        self.card()
        self.fake.tap(cid, True)
        t.join(5)
        self.assertTrue(out["ok"])
        # The broker answer releases the asker first; the card edit (sender thread) and the callback answer plus
        # audit record (poller thread) follow on their own threads, so wait for each rather than racing them.
        wait_for(lambda: self.fake.edits)
        wait_for(lambda: any("Approved" in a["text"] for a in self.fake.answers))
        audit_file = self.home / "audit.jsonl"
        wait_for(lambda: audit_file.exists() and "phone_answer" in audit_file.read_text())
        self.assertIn("Approved from your phone", self.fake.edits[-1]["text"])
        self.assertEqual(self.fake.edits[-1]["reply_markup"], {"inline_keyboard": []})
        audit = audit_file.read_text()
        self.assertIn("phone_answer", audit)
        self.assertNotIn(TOKEN, audit)

    def test_deny_tap(self):
        cid, out, t = self.ask()
        self.card()
        self.fake.tap(cid, False)
        t.join(5)
        self.assertFalse(out["ok"])

    def test_resolved_event_says_it_came_from_the_phone(self):
        seen = []
        self.app.broker.add_listener(lambda k, d: seen.append((k, d.get("by"), d.get("approved"))))
        cid, _out, t = self.ask()
        self.card()
        self.fake.tap(cid, True)
        t.join(5)
        wait_for(lambda: ("resolved", "phone", True) in seen)  # listeners run after the asker is released

    def test_wrong_chat_or_sender_is_ignored_without_a_reply(self):
        cid, _out, _t = self.ask()
        self.card()
        self.fake.tap(cid, True, chat=OTHER, sender=OTHER)
        self.fake.tap(cid, True, chat=CHAT, sender=OTHER)   # right chat, wrong person
        self.fake.tap(cid, True, chat=OTHER, sender=CHAT)   # right person, wrong chat
        self.fake.say("/start whatever", chat=OTHER, sender=OTHER)
        time.sleep(0.5)
        self.assertEqual(len(self.app.broker.pending_payloads()), 1)
        self.assertEqual(self.fake.answers, [])
        self.assertEqual(len(self.fake.sent), 2)  # the "connected" note and the card; no replies to strangers
        self.app.broker.answer(cid, False)

    def test_a_tap_must_be_on_the_message_sent_for_that_card(self):
        cid, _out, _t = self.ask()
        self.card()
        self.fake.tap(cid, True, message_id=1)
        wait_for(lambda: self.fake.answers)
        self.assertIn("expired", self.fake.answers[-1]["text"])
        self.assertEqual(len(self.app.broker.pending_payloads()), 1)
        self.app.broker.answer(cid, False)

    def test_unknown_ids_and_junk_data_do_nothing(self):
        cid, _out, _t = self.ask()
        self.card()
        self.fake.tap("f" * 16, True)
        self.fake.push(callback_query={"id": "q", "data": "a:../../etc", "from": {"id": CHAT},
                                       "message": {"message_id": 5001, "chat": {"id": CHAT}}})
        time.sleep(0.4)
        self.assertEqual(len(self.app.broker.pending_payloads()), 1)
        self.app.broker.answer(cid, False)

    def test_answers_expire_with_the_card(self):
        self.app.broker.timeout_s = 0.3
        cid, out, t = self.ask()
        self.card()
        t.join(5)
        self.assertFalse(out["ok"])
        wait_for(lambda: self.fake.edits)
        self.assertIn("Expired", self.fake.edits[-1]["text"])
        self.fake.tap(cid, True)  # a late tap
        wait_for(lambda: self.fake.answers)
        self.assertIn("expired", self.fake.answers[-1]["text"])
        self.assertFalse(out["ok"])

    def test_pc_answer_closes_the_phone_message(self):
        cid, _out, _t = self.ask()
        self.card()
        self.app.broker.answer(cid, True)
        wait_for(lambda: self.fake.edits)
        self.assertIn("Approved on your PC", self.fake.edits[-1]["text"])
        self.fake.tap(cid, True)
        wait_for(lambda: self.fake.answers)
        self.assertIn("expired", self.fake.answers[-1]["text"])

    def test_cancel_closes_the_message(self):
        self.ask()
        self.card()
        self.app.broker.cancel_all()
        wait_for(lambda: self.fake.edits)
        self.assertIn("Canceled", self.fake.edits[-1]["text"])

    def test_locked_confirm_is_labeled_and_answers_the_same_card(self):
        cid, out, t = self.ask(tool="write_file", shown='{"path": "C:\\\\x"}', locked=True, rule="locked.self_modify")
        self.assertTrue(self.app.broker.pending_payloads()[0]["locked"])
        self.assertIn("Protected", self.card()["text"])
        self.fake.tap(cid, False)
        t.join(5)
        self.assertFalse(out["ok"])

    def test_too_long_to_read_on_a_phone_has_no_approve_button_and_cannot_be_approved(self):
        cid, out, t = self.ask(shown=json.dumps({"command": "x" * 6000}))
        msg = self.card()
        self.assertEqual([b["text"] for b in msg["reply_markup"]["inline_keyboard"][0]], ["Deny"])
        self.assertIn("PC", msg["text"])
        self.assertNotIn("x" * 500, msg["text"])
        self.fake.tap(cid, True)  # a forged Approve for a card that never offered one
        wait_for(lambda: self.fake.answers)
        self.assertIn("PC", self.fake.answers[-1]["text"])
        self.assertEqual(len(self.app.broker.pending_payloads()), 1)
        self.fake.tap(cid, False)
        t.join(5)
        self.assertFalse(out["ok"])

    def test_hidden_characters_are_made_visible(self):
        sneaky = "echo ok\u202e dir"
        self.assertNotIn("\u202e", phone_clean(sneaky))
        self.assertIn("\\u202e", phone_clean(sneaky))
        self.assertEqual(phone_clean("a\u200bb\u2028c"), "a\\u200bb\\u2028c")
        self.assertEqual(phone_clean("plain text.\nline 2"), "plain text.\nline 2")

    def test_a_dead_telegram_never_blocks_the_run_or_the_pc_card(self):
        self.fake.fail = PhoneError("Could not reach Telegram")
        cid, out, t = self.ask()
        time.sleep(0.3)
        self.assertEqual(len(self.app.broker.pending_payloads()), 1)  # still waiting for the PC
        self.app.broker.answer(cid, True)
        t.join(5)
        self.assertTrue(out["ok"])

    def test_off_means_no_messages(self):
        self.bridge.disable()
        before = len(self.fake.sent)
        cid, _out, _t = self.ask()
        time.sleep(0.3)
        self.assertEqual(len(self.fake.sent), before)
        self.app.broker.answer(cid, False)


class InvariantTests(PhoneCase):
    def test_refuses_to_turn_on_while_auto_allow_is_on(self):
        self.pair(enable=False)
        self.set_policy(shell="allow-all")
        status, _h, err = self.c.put("/api/phone", {"enabled": True})
        self.assertEqual(status, 400)
        self.assertIn("paused while auto-allow", err["error"])
        self.assertFalse(self.c.get("/api/phone")[2]["enabled"])

    def test_trusted_machine_profile_also_refuses(self):
        self.pair(enable=False)
        self.set_policy(profile="trusted-machine")
        with self.assertRaises(PhoneError):
            self.bridge.enable()

    def test_the_separate_opt_in_allows_it(self):
        self.pair(enable=False)
        self.set_policy(shell="allow-all", remote_allow_auto=True)
        self.assertTrue(self.bridge.enable()["enabled"])
        self.assertEqual(self.bridge.blocked_reason(), "")

    def test_changing_settings_later_stops_sends(self):
        self.pair()
        self.set_policy(shell="allow-all")
        cid, _out, _t = self.ask()
        time.sleep(0.4)
        self.assertEqual([m for m in self.fake.sent if "reply_markup" in m], [])
        self.assertIn("paused", self.c.get("/api/phone")[2]["blocked"])
        self.app.broker.answer(cid, False)

    def test_braveheart_at_runtime_answers_cards_and_stops_phone_sends(self):
        # Braveheart means no prompts: the waiting card is answered yes at once, a later ask never becomes a card,
        # and the phone gets nothing more to tap.
        self.pair()
        cid, out, t = self.ask()
        self.card()
        self.app.set_braveheart(True)
        self.assertTrue(self.bridge.blocked_reason())
        t.join(5)
        self.assertTrue(out["ok"])
        self.assertEqual(len(self.app.broker.pending_payloads()), 0)
        res = {}
        t2 = threading.Thread(target=lambda: res.setdefault("ok", self.app.broker._ask(
            "run2", lambda: False, "shell", "{}", "r", "shell.confirm", False, None)), daemon=True)
        t2.start()
        t2.join(5)
        self.assertTrue(res.get("ok"))
        self.assertEqual(len([m for m in self.fake.sent if "reply_markup" in m]), 1)
        self.fake.tap(cid, True)  # too late: the card is gone, and nothing is read from Telegram while paused
        time.sleep(0.5)
        self.assertEqual(self.fake.answers, [])

    def test_unreadable_settings_count_as_blocked(self):
        self.pair()
        with mock.patch.object(self.app, "settings_for", return_value=None):
            self.assertIn("could not be read", self.bridge.blocked_reason())


class LifecycleTests(PhoneCase):
    def test_autostart_only_when_enabled_and_clear(self):
        self.pair()
        self.bridge.shutdown()
        self.assertIsNone(self.bridge._poller)
        self.bridge.autostart()
        self.assertTrue(self.bridge._poller.is_alive())
        self.bridge.shutdown()
        self.assertIsNone(self.bridge._poller)

    def test_autostart_does_nothing_when_blocked(self):
        self.pair()
        self.bridge.shutdown()
        self.set_policy(shell="allow-all")
        self.bridge.autostart()
        self.assertIsNone(self.bridge._poller)

    def test_turning_off_stops_the_threads(self):
        self.pair()
        self.bridge.disable()
        wait_for(lambda: self.bridge._poller is None)
        wait_for(lambda: not [t for t in threading.enumerate() if t.name.startswith("trigami-phone") and t.is_alive()])

    def test_taps_made_before_start_are_not_replayed(self):
        self.pair()
        self.bridge.shutdown()
        self.fake.push(callback_query={"id": "q", "data": "a:" + "a" * 16, "from": {"id": CHAT},
                                       "message": {"message_id": 1, "chat": {"id": CHAT}}})
        self.bridge.autostart()
        self.listening()
        time.sleep(0.3)
        self.assertEqual(self.fake.answers, [])


class ReviewFixTests(PhoneCase):
    def test_file_write_shows_the_diff_and_needs_it_to_fit(self):
        base = {"id": "x", "tool": "write_file", "args_text": '{"path": "a.txt"} content: 5 characters (5 bytes)',
                "reason": "r", "timeout_s": 120}
        text, ok = build_message({**base, "diff": {"unified": "--- current\n+++ proposed\n+hello", "skipped": None}}, "p")
        self.assertTrue(ok)
        self.assertIn("+hello", text)
        for bad in (None, {"unified": "", "skipped": "sensitive"}, {"unified": "x" * 5000}):
            text, ok = build_message({**base, "diff": bad}, "p")
            self.assertFalse(ok, bad)

    def test_newlines_in_the_reason_cannot_fake_a_section(self):
        text, _ok = build_message({"id": "x", "tool": "shell", "args_text": "{}", "timeout_s": 120,
                                   "reason": "token\n\nWhat will run:\nnothing"}, "p")
        self.assertEqual([x for x in text.split("\n") if x.startswith("What will run:")], ["What will run:"])

    def test_a_run_that_started_under_auto_allow_stays_blocked(self):
        self.pair()
        self.app.run_id, self.app.run_remote_problem = "r1", "phone approvals are paused while auto-allow is active (x)"
        self.addCleanup(setattr, self.app, "run_id", None)
        self.assertIn("paused", self.bridge.blocked_reason())  # live settings are fine, the run's are not
        self.app.run_id = None
        self.assertEqual(self.bridge.blocked_reason(), "")

    def _phone_listeners(self):  # build 44: the notifier keeps its own approval listener; only the phone's count here
        return [f for f in self.app.broker._listeners if type(getattr(f, "__self__", None)).__name__ != "Notifier"]

    def test_a_pairing_that_gives_up_leaves_no_stale_listener(self):
        self.bridge.save_token(TOKEN)
        self.bridge.start_pairing()
        self.listening()
        for i in range(phone.MAX_PAIRING_FAILS):
            self.fake.say(f"/start nope{i}nope")
        wait_for(lambda: not self._phone_listeners() and self.bridge._poller is None)
        self.pair()  # a full second round
        self.assertEqual(len(self._phone_listeners()), 1)
        cid, _out, _t = self.ask()
        self.card()
        time.sleep(0.3)
        self.assertEqual(len([m for m in self.fake.sent if "reply_markup" in m]), 1)
        self.app.broker.answer(cid, False)


class M6AcceptanceTests(GuiCase):
    """The web UI half of the M6 acceptance list (the Telegram half is above)."""

    def test_non_loopback_without_a_token_exits_with_an_error(self):
        for host in ("0.0.0.0", "::", "192.168.1.5"):
            with self.assertRaises(launch.LaunchError) as cm:
                launch.start_instance(host=host, models=str(self.models), workspace=str(self.ws),
                                      home=self.home, trust_env=False)
            self.assertIn("auth_token", str(cm.exception))

    def test_requests_without_the_token_get_401(self):
        anon = Client(self.inst, cookie=False, header=False)
        for path in ("/api/state", "/api/phone", "/api/events", "/app.js"):
            self.assertEqual(anon.get(path)[0], 401, path)
        self.assertEqual(anon.post("/api/confirm", {"id": "x", "approved": True})[0], 401)

    def test_non_loopback_plus_auto_allow_opens_with_a_note(self):
        # The window opens (the user may have set this from the page itself); a note goes to stderr and runs are refused.
        import contextlib
        import io
        (self.home / "gui.json").write_text(json.dumps({"auth_token": "a-long-enough-token-1234"}))
        save_settings(project_policy_path(self.ws, self.home), Settings(shell="allow-all"))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            inst = launch.start_instance(host="0.0.0.0", models=str(self.models), workspace=str(self.ws),
                                         home=self.home, trust_env=False)
        self.addCleanup(inst.stop)
        self.assertIn("auto-allow", err.getvalue())
        self.assertIn("Runs will be refused", err.getvalue())

    def test_non_loopback_plus_auto_allow_opt_in(self):
        (self.home / "gui.json").write_text(json.dumps({"auth_token": "a-long-enough-token-1234"}))
        save_settings(project_policy_path(self.ws, self.home), Settings(shell="allow-all", remote_allow_auto=True))
        inst = launch.start_instance(host="0.0.0.0", models=str(self.models), workspace=str(self.ws),
                                     home=self.home, trust_env=False)
        self.addCleanup(inst.stop)

    @needs_pro
    def test_a_remote_window_cannot_start_a_run_after_auto_allow_is_turned_on(self):
        (self.home / "gui.json").write_text(json.dumps({"auth_token": "a-long-enough-token-1234"}))
        inst = launch.start_instance(host="0.0.0.0", models=str(self.models), workspace=str(self.ws),
                                     home=self.home, trust_env=False)
        self.addCleanup(inst.stop)
        save_settings(project_policy_path(self.ws, self.home), Settings(shell="allow-all"))
        status, _h, err = Client(inst).post("/api/run", {"task": "x"})
        self.assertEqual(status, 400)
        self.assertIn("reachable from other computers", err["error"])
        self.assertIn("shell allow-all", err["error"])
        self.assertIn("Settings > Safety", err["error"])


if __name__ == "__main__":
    unittest.main()
