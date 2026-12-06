"""Private mode (ARCHITECTURE 1.30): only a scrubbed question leaves on a fallback hand-off. Fake providers and a
real confirm broker; no real model, no network."""

import json
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path

from trigami import cli as cli_mod
from trigami.audit import AuditLog
from trigami.config import ConfigError, Settings, dump_toml, load_settings
from trigami.fallback import (
    PRIVATE_SYSTEM, DayCounter, FallbackConfig, FallbackProvider, PrivateMode, save_config, wrap_provider,
)
from trigami.providers.base import AssistantTurn, ProviderError
from trigami.registry import ModelEntry
from trigami.session import effective_settings
from trigami.ui.broker import ConfirmBroker
from trigami.usage import Recorder

from .test_fallback import Fake, entry
from .ui_harness import GuiCase

HISTORY = [{"role": "system", "content": "SYSTEMSENTINEL"},
           {"role": "user", "content": "fix the billing job for Hendersons in C:\\Clients\\Acme\\billing.py"},
           {"role": "tool", "content": "TOOLOUTPUTSENTINEL password=hunter2 file contents here"}]
SENTINELS = ("SYSTEMSENTINEL", "TOOLOUTPUTSENTINEL", "hunter2", "Hendersons", "Acme", "billing.py", "Clients")


class Spy(Fake):
    """A scripted provider that keeps every request it was sent."""

    def __init__(self, script):
        super().__init__(script)
        self.requests = []

    def chat(self, messages, tools, **kw):
        self.requests.append((json.loads(json.dumps(messages)), tools, dict(kw)))
        return super().chat(messages, tools, **kw)


class PrivateBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.asked = []
        self.answer = True
        self.edit = None
        self.tick = False
        self.skipped = False
        self.remembered = 0
        self.fb = Spy(["use a retry with backoff"] * 10)
        self.audit = AuditLog(self.home / "audit.jsonl", {})

    def confirm(self, tool, args, reason):
        self.asked.append((tool, dict(args), reason))
        if self.edit is not None:
            args["edited"] = self.edit
        if self.tick:
            args["skip_chat"] = True
        return self.answer

    def remember(self):
        self.remembered += 1
        self.skipped = True

    def make(self, primary, mode="ask", **cfg):
        c = FallbackConfig(model="claude", **{"on_down": True, "mode": mode, **cfg})
        pm = PrivateMode(words=("Hendersons",), names=("Acme", "billing-svc"), skip=lambda: self.skipped,
                         remember_skip=self.remember)
        w = FallbackProvider(primary, "local", lambda: self.fb, "claude", c, DayCounter(self.home), self.confirm,
                             self.audit, private=pm)
        self.events = []
        w.on_event = lambda k, d: self.events.append((k, d))
        return w

    def audit_lines(self):
        p = self.home / "audit.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


class PrivatePathTests(PrivateBase):
    def test_ask_for_help_sends_only_the_scrubbed_question(self):
        w = self.make(Spy([]))
        w._last_messages = list(HISTORY)
        out = w.ask_for_help({"question": r"How do I retry a failed job in C:\Clients\Acme\billing.py for the Hendersons? "
                                          "key sk-abcdef1234567890"})
        self.assertEqual(out, "Advice from claude (a suggestion, not verified):\nuse a retry with backoff")
        messages, tools, kw = self.fb.requests[0]
        self.assertEqual([m["role"] for m in messages], ["system", "user"])
        self.assertEqual(messages[0]["content"], PRIVATE_SYSTEM)
        self.assertIsNone(tools)
        self.assertNotIn("schema", kw)
        body = json.dumps(messages)
        for s in SENTINELS + ("sk-abcdef", "C:\\\\Clients"):
            self.assertNotIn(s, body)
        self.assertIn("retry a failed job", messages[1]["content"])

    def test_the_card_shows_the_exact_text_and_a_fixed_reason(self):
        w = self.make(Spy([]))
        w.ask_for_help({"question": "Why does pat@example.com bounce? Hendersons asked."})
        tool, args, reason = self.asked[0]
        self.assertEqual(tool, "model_fallback")
        self.assertTrue(args["private"])
        self.assertEqual(args["sent"], self.fb.requests[0][0][1]["content"])
        self.assertNotIn("pat@example.com", args["sent"])
        self.assertEqual(args["scrubbed"], "Scrubbed: 1 email, 1 private word")
        self.assertEqual(reason, "Private mode: only this text will be sent to claude.")

    def test_auto_mode_is_ignored_while_private(self):
        reg = {"local": ModelEntry("local", "http://127.0.0.1:1/v1"), "claude": entry(name="claude")}
        save_config(self.home, FallbackConfig(model="claude", mode="auto", on_down=True))
        pm = PrivateMode()
        w = wrap_provider(Spy([]), reg["local"], reg, self.home, self.confirm, private=pm)
        self.assertEqual(w.cfg.mode, "ask")
        w._make = lambda: self.fb
        w.ask_for_help({"question": "which way?"})
        self.assertEqual(len(self.asked), 1)  # the card was shown although the setting said auto
        # and without private mode, auto still means no card
        self.asked.clear()
        w2 = wrap_provider(Spy([]), reg["local"], reg, self.home, self.confirm)
        self.assertEqual(w2.cfg.mode, "auto")

    def test_declined_sends_nothing(self):
        self.answer = False
        w = self.make(Spy([]))
        out = w.ask_for_help({"question": "which way?"})
        self.assertTrue(out.startswith("error: help was not available"))
        self.assertEqual((self.fb.calls, DayCounter(self.home).used()), (0, 0))

    def test_stuck_asks_the_local_model_for_a_question_and_sends_only_that(self):
        primary = Spy(["How should I handle a retry loop that never succeeds?", "fixed it"])
        w = self.make(primary)
        for _ in range(3):
            w.note_outcome("bad")
        tools = [{"name": "read_file"}]
        turn = w.chat(list(HISTORY), tools)
        # the fallback saw one system line and the scrubbed question, nothing from the conversation
        messages, ftools, _ = self.fb.requests[0]
        self.assertEqual(len(messages), 2)
        self.assertIsNone(ftools)
        body = json.dumps(messages)
        for s in SENTINELS:
            self.assertNotIn(s, body)
        self.assertIn("retry loop", messages[1]["content"])
        # the local model wrote the question (an extra call without tools) and then took the advice as data
        (q_msgs, q_tools, _), (a_msgs, a_tools, _) = primary.requests
        self.assertIsNone(q_tools)
        self.assertIn("stuck", q_msgs[-1]["content"])
        self.assertEqual(a_tools, tools)
        self.assertIn("use a retry with backoff", a_msgs[-1]["content"])
        self.assertIn("data", a_msgs[-1]["content"])
        self.assertEqual((turn.text, turn.model), ("fixed it", "local"))  # the run goes on with the local model's step

    def test_down_fails_closed_when_the_local_model_cannot_write_a_question(self):
        w = self.make(Spy([ProviderError("connection refused"), ProviderError("connection refused")]))
        with self.assertRaises(ProviderError) as cm:
            w.chat(list(HISTORY), None)
        self.assertIn("connection refused", str(cm.exception))
        self.assertEqual((self.fb.calls, self.asked), (0, []))

    def test_down_that_recovers_long_enough_for_a_question_still_goes_through_the_card(self):
        w = self.make(Spy([ProviderError("down"), "What is the best retry policy?", "ok after advice"]))
        turn = w.chat(list(HISTORY), None)
        self.assertEqual(turn.text, "ok after advice")
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(len(self.fb.requests[0][0]), 2)

    def test_stuck_ignores_the_trigger_when_off(self):
        w = self.make(Spy(["x"]), on_stuck=False)
        for _ in range(5):
            w.note_outcome("bad")
        self.assertEqual(w.chat([], None).text, "x")
        self.assertEqual(self.asked, [])

    def test_edit_changes_what_is_sent_and_is_scrubbed_again(self):
        self.edit = "Better question about D:\\secret\\plans.txt and the Hendersons"
        w = self.make(Spy([]))
        w.ask_for_help({"question": "original question"})
        sent = self.fb.requests[0][0][1]["content"]
        self.assertNotIn("original", sent)
        self.assertNotIn("secret", sent)
        self.assertNotIn("Hendersons", sent)
        self.assertIn("Better question", sent)

    def test_dont_ask_again_is_remembered_and_then_skips_the_card(self):
        self.tick = True
        w = self.make(Spy([]))
        w.ask_for_help({"question": "first question"})
        self.assertEqual((len(self.asked), self.remembered), (1, 1))
        w._help_used = False
        w.ask_for_help({"question": "second question"})
        self.assertEqual(len(self.asked), 1)  # no second card
        self.assertEqual(self.fb.requests[1][0][1]["content"], "second question")  # still scrubbed text only
        self.skipped = False  # a new chat, or private mode toggled
        w._help_used = False
        w.new_run()  # build 51: ask_for_help counts with the other hand-offs for the whole task (two questions), so this is a new task
        self.tick = False
        w.ask_for_help({"question": "third question"})
        self.assertEqual(len(self.asked), 2)

    def test_audit_has_private_categories_and_count_but_never_the_text(self):
        w = self.make(Spy([]))
        w.ask_for_help({"question": "Mail pat@example.com about Hendersons in /srv/app/x.py"})
        e = [x for x in self.audit_lines() if x["tool"] == "model_fallback"][-1]
        sent = self.fb.requests[0][0][1]["content"]
        self.assertIs(e["args"]["private"], True)
        self.assertEqual(e["args"]["scrubbed"], "email, path, private word")
        self.assertEqual(e["args"]["chars"], len(sent))
        self.assertEqual(e["args"]["trigger"], "unsure")
        raw = json.dumps(e)
        self.assertNotIn(sent, raw)
        self.assertNotIn("pat@", raw)
        self.assertNotIn("Hendersons", raw)

    def test_a_normal_audit_line_has_no_private_fields(self):
        c = FallbackConfig(model="claude", on_down=True)
        w = FallbackProvider(Spy([ProviderError("down")]), "local", lambda: self.fb, "claude", c,
                             DayCounter(self.home), self.confirm, self.audit)
        w.chat([], None)
        e = self.audit_lines()[-1]
        self.assertNotIn("private", e["args"])

    def test_ledger_line_is_marked_private(self):
        rec = Recorder(self.home, run="r1", caller="you", project="p", model="local", cloud=False)
        w = self.make(Spy([]))
        w.usage = rec
        w.ask_for_help({"question": "which way?"})
        lines = [json.loads(x) for x in (self.home / "usage-ledger.jsonl").read_text().splitlines()]
        call = [x for x in lines if x["t"] == "call"][0]
        self.assertIs(call["private"], True)
        self.assertEqual((call["model"], call["fb"], call["cloud"]), ("claude", True, True))
        self.assertNotIn("which way", json.dumps(lines))
        self.assertEqual(rec.fallbacks, 1)

    def test_nothing_left_after_scrubbing_sends_nothing(self):
        w = self.make(Spy([]))
        out = w.ask_for_help({"question": "Hendersons"})
        self.assertTrue(out.startswith("error"))
        self.assertEqual(self.fb.calls, 0)


class SystemPromptTests(PrivateBase):
    def test_the_agent_prompt_has_the_one_private_line_only_in_private_mode(self):
        from trigami.agent import Agent

        class Ex:
            toolbox = type("T", (), {"specs": {}, "schemas": lambda self: []})()

        line = "Private mode is on: if you ask for help, describe the shape of the problem in general terms."
        a = Agent(self.make(Spy([])), Ex(), tool_mode="native")
        self.assertIn(line, a._mode_setup()[0])
        plain = FallbackProvider(Spy([]), "local", lambda: self.fb, "claude", FallbackConfig(model="claude"),
                                 DayCounter(self.home))
        self.assertNotIn("Private mode", Agent(plain, Ex(), tool_mode="native")._mode_setup()[0])
        self.assertNotIn("Private mode", Agent(Spy([]), Ex(), tool_mode="native")._mode_setup()[0])


class BrokerTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.broker = ConfirmBroker(lambda k, d: self.events.append((k, d)), timeout_s=5)
        self.addCleanup(self.broker.shutdown)
        self.cb = self.broker.make_callback("run1", type("E", (), {"last_decision": None})())

    def ask(self, tool, args):
        result = {}
        t = threading.Thread(target=lambda: result.update(ok=self.cb(tool, args, "why")))
        t.start()
        end = time.time() + 5
        while not [p for p in self.broker.pending_payloads()] and time.time() < end:
            time.sleep(0.01)
        return t, result, self.broker.pending_payloads()[0]

    def test_edit_and_skip_come_back_through_the_args_dict(self):
        args = {"from": "a", "to": "b", "private": True, "sent": "text"}
        t, result, payload = self.ask("model_fallback", args)
        self.assertTrue(payload["private"])
        self.broker.answer(payload["id"], True, text="edited text", skip_chat=True)
        t.join(5)
        self.assertTrue(result["ok"])
        self.assertEqual((args["edited"], args["skip_chat"]), ("edited text", True))

    def test_other_cards_refuse_an_edit(self):
        t, result, payload = self.ask("shell", {"command": "ls"})
        with self.assertRaises(ValueError):
            self.broker.answer(payload["id"], True, text="x")
        # a normal fallback card too
        self.broker.answer(payload["id"], False)
        t.join(5)
        args = {"from": "a", "to": "b"}
        t, result, payload = self.ask("model_fallback", args)
        self.assertNotIn("private", payload)
        with self.assertRaises(ValueError):
            self.broker.answer(payload["id"], True, skip_chat=True)
        self.broker.answer(payload["id"], False)
        t.join(5)

    def test_denied_answer_ignores_the_extras(self):
        args = {"from": "a", "to": "b", "private": True, "sent": "t"}
        t, result, payload = self.ask("model_fallback", args)
        self.broker.answer(payload["id"], False, text="x", skip_chat=True)
        t.join(5)
        self.assertFalse(result["ok"])
        self.assertNotIn("edited", args)
        self.assertNotIn("skip_chat", args)

    def test_long_edit_is_capped(self):
        args = {"from": "a", "to": "b", "private": True, "sent": "t"}
        t, _result, payload = self.ask("model_fallback", args)
        self.broker.answer(payload["id"], True, text="x" * 9000)
        t.join(5)
        self.assertLessEqual(len(args["edited"]), 1500)


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name).resolve()
        self.addCleanup(self._tmp.cleanup)
        self.home = self.dir / "home"
        self.ws = self.dir / "ws"
        self.home.mkdir()
        self.ws.mkdir()

    def test_defaults_and_round_trip(self):
        s = Settings()
        self.assertFalse(s.private_mode)
        again = Settings.from_dict(replace(s, private_mode=True, private_words=("Acme", "Bolt")).to_dict())
        self.assertTrue(again.private_mode)
        self.assertEqual(again.private_words, ("Acme", "Bolt"))

    def test_project_file_round_trip_through_toml(self):
        import tomllib
        text = dump_toml(replace(Settings(), private_mode=True, private_words=("Acme Corp", 'Q"uote')))
        back = Settings.from_dict(tomllib.loads(text))
        self.assertEqual((back.private_mode, back.private_words), (True, ("Acme Corp", 'Q"uote')))

    def test_global_default_and_project_override(self):
        from trigami.config import project_policy_path
        (self.home / "config.toml").write_text('private_mode = true\nprivate_words = ["Acme"]\n', encoding="utf-8")
        s = load_settings(self.ws, self.home)
        self.assertEqual((s.private_mode, s.private_words), (True, ("Acme",)))
        p = project_policy_path(self.ws, self.home)
        p.parent.mkdir(parents=True)
        p.write_text("private_mode = false\n", encoding="utf-8")
        s = load_settings(self.ws, self.home)
        self.assertFalse(s.private_mode)
        self.assertEqual(s.private_words, ("Acme",))

    def test_bad_values_are_refused(self):
        for bad in ({"private_mode": "yes"}, {"private_words": "Acme"}, {"private_words": [1]},
                    {"private_words": ["x"] * 201}):
            with self.assertRaises(ConfigError):
                Settings.from_dict(bad)

    def test_the_cli_flag_and_the_effective_settings(self):
        self.assertFalse(effective_settings(self.ws, self.home).private_mode)
        self.assertTrue(effective_settings(self.ws, self.home, private=True).private_mode)
        args = cli_mod.build_parser().parse_args(["--private", "do a thing"])
        self.assertTrue(args.private)
        self.assertTrue(cli_mod._effective_settings(args, self.ws, self.home).private_mode)
        self.assertFalse(cli_mod._effective_settings(cli_mod.build_parser().parse_args(["do a thing"]),
                                                    self.ws, self.home).private_mode)

    def test_private_is_not_an_auto_allow_flag(self):
        from trigami.config import auto_allow_flags, banner_lines
        s = replace(Settings(), private_mode=True)
        self.assertEqual((auto_allow_flags(s), banner_lines(s)), ([], []))  # calm: no red banner


class GuiTests(GuiCase):
    def test_policy_api_and_snapshot(self):
        st, _h, pol = self.c.request("GET", "/api/policy")
        self.assertFalse(pol["settings"]["private_mode"])
        self.assertFalse(self.c.request("GET", "/api/state")[2]["private"])
        body = dict(pol["settings"], private_mode=True, private_words=["Acme", "Bolt"])
        st, _h, r = self.c.request("PUT", "/api/policy", {"settings": body, "confirmed": True})
        self.assertEqual(st, 200, r)
        pol = self.c.request("GET", "/api/policy")[2]
        self.assertTrue(pol["settings"]["private_mode"])
        self.assertEqual(pol["settings"]["private_words"], ["Acme", "Bolt"])
        self.assertTrue(self.c.request("GET", "/api/state")[2]["private"])
        self.assertEqual(self.c.request("GET", "/api/state")[2]["banner"], [])

    def test_project_access_route_takes_the_switch(self):
        proj = self.c.request("GET", "/api/projects")[2]["projects"][0]
        st, _h, r = self.c.request("PUT", f"/api/projects/{proj['id']}/access", {"private_mode": True, "private_words": ["Zed"]})
        self.assertEqual(st, 200, r)
        pol = self.c.request("GET", "/api/policy")[2]["settings"]
        self.assertEqual((pol["private_mode"], pol["private_words"]), (True, ["Zed"]))
        st, _h, r = self.c.request("PUT", f"/api/projects/{proj['id']}/access", {"private_mode": "yes"})
        self.assertEqual(st, 400)

    def test_confirm_route_refuses_text_for_a_normal_card(self):
        st, _h, r = self.c.request("POST", "/api/confirm", {"id": "nope", "approved": True, "text": 5})
        self.assertEqual(st, 400)

    def test_toggling_private_resets_dont_ask_again(self):
        self.inst.app.private_skip = "chat1"
        pol = self.c.request("GET", "/api/policy")[2]
        self.c.request("PUT", "/api/policy", {"settings": dict(pol["settings"], private_mode=True), "confirmed": True})
        self.assertEqual(self.inst.app.private_skip, "")
        self.inst.app.private_skip = "chat1"
        self.c.request("PUT", "/api/policy", {"settings": dict(pol["settings"], private_mode=True), "confirmed": True})
        self.assertEqual(self.inst.app.private_skip, "chat1")  # saved again with the same choice: unchanged

    def test_new_chat_resets_dont_ask_again(self):
        self.inst.app.private_skip = "chat1"
        self.inst.app.chats.reset()
        self.assertEqual(self.inst.app.private_skip, "")


if __name__ == "__main__":
    unittest.main()
