"""One-click fallback setup, pasted API keys in the OS secret store, and the clearer local-only refusal.
No real model, no real secret store (tests/__init__.py installs an in-memory one)."""

import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami.audit import AuditLog
from trigami.config import Settings
from trigami.fallback import (
    DayCounter, FallbackConfig, FallbackError, FallbackProvider, load_config, save_config,
)
from trigami.providers import keystore
from trigami.providers.base import AssistantTurn
from trigami.registry import ModelEntry
from trigami.session import open_session

from . import MemoryKeyStore
from .ui_harness import GuiCase
from ._pro import needs_pro

SECRET = "sk-test-0123456789abcdef"


def entry(env="ANTHROPIC_API_KEY", url="https://api.anthropic.com"):
    return ModelEntry(name="m", base_url=url, protocol="anthropic", api_key_env=env)


class Fake:
    """A scripted provider that remembers the messages of its last call."""

    supports_stream = False

    def __init__(self, script):
        self.script, self.calls, self.sampling, self.last_messages = list(script), 0, {}, []

    def chat(self, messages, tools, **kw):
        self.calls += 1
        self.last_messages = list(messages)
        return AssistantTurn(text=self.script.pop(0) if self.script else "ok")

    def close(self):
        pass


class KeyResolutionTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryKeyStore()
        keystore.use_store(self.store)
        self.addCleanup(keystore.use_store, MemoryKeyStore())

    def test_environment_wins_then_the_store(self):
        e = entry()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            self.assertEqual(e.api_key(), "")
            self.store.set("api-key:ANTHROPIC_API_KEY", "from-store")
            self.assertEqual(e.api_key(), "from-store")
            os.environ["ANTHROPIC_API_KEY"] = "from-env"
            self.assertEqual(e.api_key(), "from-env")

    def test_a_stored_key_goes_only_to_its_own_host(self):
        self.store.set("api-key:ANTHROPIC_API_KEY", "from-store")
        self.store.set("api-key:OPENAI_API_KEY", "openai-store")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            os.environ.pop("OPENAI_API_KEY", None)
            self.assertEqual(entry().api_key(), "from-store")
            for url in ("https://evil.example.com", "http://127.0.0.1:9999", "https://api.openai.com/v1",
                        "https://api.anthropic.com.evil.example", ""):
                self.assertEqual(entry(url=url).api_key(), "", url)
            self.assertEqual(entry("OPENAI_API_KEY", "https://api.openai.com/v1").api_key(), "openai-store")
            self.assertEqual(entry("OPENAI_API_KEY", "https://api.anthropic.com").api_key(), "")
            os.environ["ANTHROPIC_API_KEY"] = "from-env"  # the user's own environment variable is not restricted
            self.assertEqual(entry(url="https://evil.example.com").api_key(), "from-env")

    def test_no_store_and_no_env_variable_name(self):
        keystore.use_store(None)
        self.assertEqual(entry().api_key(), "")
        self.assertEqual(entry("").api_key(), "")


class SetupApiTests(GuiCase):
    def setUp(self):
        super().setUp()
        self.store = MemoryKeyStore()
        keystore.use_store(self.store)
        self.addCleanup(keystore.use_store, MemoryKeyStore())
        self._env = mock.patch.dict(os.environ, {}, clear=False)
        self._env.start()
        self.addCleanup(self._env.stop)
        os.environ.pop("ANTHROPIC_API_KEY", None)
        os.environ.pop("OPENAI_API_KEY", None)

    def test_key_store_refuses_when_only_a_file_fallback_exists(self):
        keystore.use_store(None)  # default_store(allow_file=False) gives None when there is no OS store
        s, _h, err = self.c.put("/api/fallback/keys/ANTHROPIC_API_KEY", {"key": SECRET})
        self.assertEqual(s, 400)
        self.assertIn("environment variable ANTHROPIC_API_KEY", err["error"])
        self.assertNotIn(SECRET, json.dumps(err))
        self.assertFalse(self.home.joinpath("keys").exists())

    def test_key_is_stored_never_echoed_and_can_be_removed(self):
        s, _h, body = self.c.put("/api/fallback/keys/ANTHROPIC_API_KEY", {"key": f"  {SECRET}  "})
        self.assertEqual(s, 200, body)
        self.assertEqual(self.store.data["api-key:ANTHROPIC_API_KEY"], SECRET)
        self.assertNotIn(SECRET, json.dumps(body))
        card = next(p for p in body["presets"] if p["id"] == "claude-api")
        self.assertTrue(card["key_saved"])
        self.assertNotIn(SECRET, json.dumps(self.c.get("/api/fallback")[2]))
        audit = (self.home / "audit.jsonl")
        if audit.exists():
            self.assertNotIn(SECRET, audit.read_text(encoding="utf-8"))
        s, _h, body = self.c.request("DELETE", "/api/fallback/keys/ANTHROPIC_API_KEY")
        self.assertEqual(s, 200, body)
        self.assertEqual(self.store.data, {})

    def test_key_names_and_values_are_checked(self):
        self.assertEqual(self.c.put("/api/fallback/keys/PATH", {"key": SECRET})[0], 400)
        self.assertEqual(self.c.put("/api/fallback/keys/OPENAI_API_KEY", {"key": "has a space in it"})[0], 400)
        self.assertEqual(self.c.put("/api/fallback/keys/OPENAI_API_KEY", {"key": 5})[0], 400)
        self.assertEqual(self.store.data, {})

    @needs_pro
    def test_remote_gui_cannot_save_a_key(self):
        self.inst.app.bind_host = "0.0.0.0"
        s, _h, err = self.c.put("/api/fallback/keys/OPENAI_API_KEY", {"key": SECRET})
        self.assertEqual(s, 403)
        self.assertEqual(self.store.data, {})
        self.assertIn(socket.gethostname(), err["error"])
        self.assertIn("own screen", err["error"])

    def test_one_click_setup_creates_the_entry_and_sets_the_fallback(self):
        s, _h, err = self.c.post("/api/fallback/setup/claude-api", {})
        self.assertEqual(s, 400)  # no key yet
        self.assertIn("paste your key", err["error"])
        self.c.put("/api/fallback/keys/ANTHROPIC_API_KEY", {"key": SECRET})
        s, _h, body = self.c.post("/api/fallback/setup/claude-api", {})
        self.assertEqual(s, 200, body)
        cfg = load_config(self.home)
        self.assertEqual((cfg.model, cfg.on_down, cfg.on_stuck, cfg.on_unsure, cfg.mode, cfg.daily_cap),
                         ("claude-api", False, True, True, "ask", 30))  # an API key starts capped
        self.c.post("/api/fallback/setup/claude-cli", {"accept": True})
        self.assertEqual(load_config(self.home).model, "claude-code")
        self.assertEqual(load_config(self.home).daily_cap, 30)  # an existing setup keeps its limit
        self.c.post("/api/fallback/setup/claude-api", {})
        os.remove(self.home / "fallback.json")
        self.c.post("/api/fallback/setup/claude-cli", {"accept": True})
        self.assertIsNone(load_config(self.home).daily_cap)  # a first sign-in setup is unlimited
        self.assertIn("claude-api", body["models"])
        saved = self.models.read_text(encoding="utf-8")
        self.assertIn("claude-sonnet-5-5", saved)
        self.assertNotIn(SECRET, saved)
        self.assertNotIn(SECRET, json.dumps(body))
        # a second click is fine, and an already configured mode stays
        self.c.post("/api/fallback/setup/claude-api", {})  # the fallback is a key entry now
        self.c.put("/api/fallback", {"mode": "auto"})
        s, _h, _b = self.c.post("/api/fallback/setup/claude-api", {})
        self.assertEqual(s, 200)
        self.assertEqual(load_config(self.home).mode, "auto")

    def test_one_click_setup_keeps_the_gates(self):
        self.assertEqual(self.c.post("/api/fallback/setup/claude-cli", {})[0], 400)  # notice not accepted
        self.assertEqual(self.c.post("/api/fallback/setup/chatgpt-signin", {})[0], 400)  # not signed in
        self.assertEqual(self.c.post("/api/fallback/setup/nope", {})[0], 400)
        s, _h, body = self.c.post("/api/fallback/setup/claude-cli", {"accept": True})
        self.assertEqual(s, 200, body)
        self.assertEqual(load_config(self.home).model, "claude-code")

    def test_the_key_is_not_in_the_shell_environment(self):
        from trigami.tools import Toolbox
        self.store.set("api-key:ANTHROPIC_API_KEY", SECRET)
        self.assertEqual(entry("ANTHROPIC_API_KEY").api_key(), SECRET)
        self.assertNotIn(SECRET, os.environ.values())
        t = Toolbox(self.ws, secret_env_names=["ANTHROPIC_API_KEY"])
        self.assertNotIn(SECRET, t._shell_env().values())


class LocalOnlyMessageTests(GuiCase):
    def test_this_computers_own_screen_is_local_even_on_a_lan_bind(self):
        # The GUI listens on a LAN address, but this request has no proxy headers and comes from this computer
        # (the harness adds X-Forwarded-For for a LAN bind; an empty value removes it): it counts as local.
        self.inst.app.bind_host = "0.0.0.0"
        s, _h, _b = self.c.request("PUT", "/api/fallback", {"model": "", "mode": "ask"}, headers={"X-Forwarded-For": ""})
        self.assertEqual(s, 200)

    @needs_pro
    def test_refusal_names_the_computer_and_the_address(self):
        self.inst.app.bind_host = "0.0.0.0"
        s, _h, err = self.c.request("PUT", "/api/fallback", {})
        self.assertEqual(s, 403)
        self.assertIn(socket.gethostname(), err["error"])
        self.assertIn("Trust devices on my home network", err["error"])  # build 73: the refusal points at home trust
        self.assertIn("own screen", err["error"])


class DailyLimitTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)

    def write(self, **raw):
        (self.home / "fallback.json").write_text(json.dumps(raw), encoding="utf-8")

    def test_new_defaults_stuck_and_unsure_on_down_off(self):
        cfg = FallbackConfig()
        self.assertEqual((cfg.on_down, cfg.on_stuck, cfg.on_unsure, cfg.stuck_after), (False, True, True, 3))

    def test_old_zero_cap_with_a_model_becomes_unlimited_but_a_new_zero_stays(self):
        self.write(model="claude-code", daily_cap=0)  # a file from before the change (no version)
        self.assertIsNone(load_config(self.home).daily_cap)
        self.write(model="", daily_cap=0)
        self.assertEqual(load_config(self.home).daily_cap, 0)
        save_config(self.home, FallbackConfig(model="claude-code", daily_cap=0))  # chosen now: zero hand-offs
        self.assertEqual(load_config(self.home).daily_cap, 0)

    def test_unlimited_round_trips_and_is_still_counted(self):
        save_config(self.home, FallbackConfig(model="x", daily_cap=None))
        self.assertIsNone(load_config(self.home).daily_cap)
        c = DayCounter(self.home)
        for _ in range(40):
            self.assertTrue(c.take(None))
        self.assertGreaterEqual(c.used(), 40)
        self.assertFalse(c.take(0))
        with self.assertRaises(FallbackError):
            FallbackConfig.from_dict({"daily_cap": -1})


class AskForHelpTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        self.audit = AuditLog(self.home / "audit.jsonl")
        self.cards = []
        self.card_args = []
        self.fb = Fake(["Take approach B."] * 5)
        self.main = Fake(["ok"] * 5)

    def make(self, **cfg):
        def confirm(tool, args, reason):
            self.cards.append(reason)
            self.card_args.append(args)
            return True
        c = FallbackConfig(model="claude", **cfg)
        w = FallbackProvider(self.main, "local", lambda: self.fb, "claude", c, DayCounter(self.home), confirm, self.audit)
        w.chat([{"role": "user", "content": "do the task"}], None)
        return w

    def test_one_hand_off_with_trigger_unsure_and_the_question_on_the_card(self):
        w = self.make()
        out = w.ask_for_help({"question": "Which parser?", "options": "regex\nreal parser"})
        self.assertIn("Take approach B.", out)
        self.assertEqual(self.fb.calls, 1)
        self.assertNotIn("Which parser?", self.cards[0])  # the card's own sentence is fixed
        self.assertTrue(self.card_args[0]["sent"].startswith("Which parser?"))  # the question alone goes, in its own field
        entries = [json.loads(x) for x in (self.home / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(e["args"]["trigger"], e["args"]["outcome"]) for e in entries], [("unsure", "answered")])
        sent = self.fb.last_messages[-1]["content"]
        self.assertIn("Which parser?", sent)
        self.assertIn("- real parser", sent)
        # Question first: the chat itself never goes; the fallback sees the fixed system line and the question only.
        self.assertEqual(self.fb.last_messages[0]["role"], "system")
        self.assertFalse(any("do the task" in str(m.get("content", "")) for m in self.fb.last_messages))

    def test_two_in_a_row_are_refused_until_the_main_model_does_a_step(self):
        w = self.make(mode="auto")
        self.assertIn("Take approach B.", w.ask_for_help({"question": "q1"}))
        w.note_outcome("ok")  # the step that asked for help ends
        again = w.ask_for_help({"question": "q2"})
        self.assertIn("you already asked for help on this step", again)
        self.assertEqual(self.fb.calls, 1)
        w.note_outcome("ok")  # the main model did a step of its own
        self.assertIn("Take approach B.", w.ask_for_help({"question": "q3"}))
        self.assertEqual(self.fb.calls, 2)

    def test_declined_and_capped_come_back_as_errors_not_hand_offs(self):
        w = self.make(mode="ask", daily_cap=0)
        self.assertTrue(w.ask_for_help({"question": "q"}).startswith("error: help was not available"))
        self.assertEqual(self.fb.calls, 0)

    def test_the_tool_exists_only_when_a_fallback_is_configured_with_the_trigger_on(self):
        ws, home = self.home / "ws", self.home / "h"
        ws.mkdir()
        home.mkdir()
        main = ModelEntry(name="m", base_url="http://127.0.0.1:9/v1")
        fb = ModelEntry(name="claude", base_url="https://api.anthropic.com", protocol="anthropic", hosted=True,
                        probe=False, api_key_env="ANTHROPIC_API_KEY")
        reg = {"m": main, "claude": fb}

        def names(**kw):
            s = open_session(entry=main, registry=reg, reg_path=home / "models.toml", workspace=ws, home=home,
                             settings=Settings(), confirm=lambda *a: True, **kw)
            self.addCleanup(s.close)
            return s.toolbox.specs

        self.assertNotIn("ask_for_help", names())  # no fallback model set
        save_config(home, FallbackConfig(model="claude"))
        specs = names()
        self.assertIn("ask_for_help", specs)
        self.assertIn("Hands this step to a stronger fallback model", specs["ask_for_help"].description)
        self.assertNotIn("ask_for_help", names(tools_off=("ask_for_help",)))
        self.assertNotIn("ask_for_help", names(fallback=False))
        save_config(home, FallbackConfig(model="claude", on_unsure=False))
        self.assertNotIn("ask_for_help", names())

    def test_the_system_prompt_gets_one_line_only_when_the_tool_is_there(self):
        class Box:
            specs = {"ask_for_help": object()}

            @staticmethod
            def schemas():
                return []
        from trigami.agent import Agent
        ag = Agent.__new__(Agent)
        ag.executor = mock.Mock(toolbox=Box())
        ag.tool_mode, ag.project_instructions, ag.memory = "native", "", ""
        ag.batch, ag._batch_refused = False, False  # set by Agent.__init__ (build 42)
        self.assertIn("call ask_for_help instead of guessing", ag._mode_setup()[0])
        Box.specs = {}
        self.assertNotIn("ask_for_help", ag._mode_setup()[0])


if __name__ == "__main__":
    unittest.main()
