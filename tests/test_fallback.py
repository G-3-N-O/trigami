"""Fallback to Claude or ChatGPT: the program providers (against a fake program), the wrapper
(triggers, ask or auto, daily cap), the settings API and the registry entries. No real model,
no real Claude or Codex, no network."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami.fallback import (
    DayCounter, FallbackConfig, FallbackError, FallbackProvider, load_config, save_config, wrap_provider,
)
from trigami.providers import cli as cli_mod
from trigami.providers import make_provider
from trigami.providers.base import AssistantTurn, ProviderError
from trigami.registry import ModelEntry, RegistryError, load_registry

from .ui_harness import GuiCase

FAKE = str(Path(__file__).with_name("fake_ai_cli.py"))
TOOLS = [{"name": "read_file", "description": "Read a file.", "parameters": {"properties": {"path": {"type": "string"}}}}]


def entry(protocol="claude-cli", model="default", terms_ok=True, name="cli", timeout=30.0):
    return ModelEntry(name, "cli://" + protocol[:-4], protocol=protocol, model=model, hosted=True, probe=False,
                      engine="none", terms_ok=terms_ok, timeout=timeout)


class CliCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.log = self.dir / "log.jsonl"
        env = {"FAKE_CLI_LOG": str(self.log), "FAKE_CLI_MODE": "ok", "FAKE_CLI_KIND": "claude",
               "ANTHROPIC_API_KEY": "sk-test-not-real", "OPENAI_API_KEY": "sk-test-not-real"}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("TRIGAMI_NESTED_DEPTH", None)
        k = mock.patch.object(cli_mod, "_ENV_KEEP", cli_mod._ENV_KEEP | {"FAKE_CLI_LOG", "FAKE_CLI_MODE", "FAKE_CLI_KIND",
                                                                       "FAKE_CLI_REPLY", "SOME_OTHER_SECRET"})
        k.start()
        self.addCleanup(k.stop)
        q = mock.patch.object(cli_mod, "find_program", lambda name: [sys.executable, FAKE])
        q.start()
        self.addCleanup(q.stop)

    def calls(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()]

    MSGS = [{"role": "system", "content": "SYSTEM RULES"}, {"role": "user", "content": "say hi"}]


class ClaudeCliTests(CliCase):
    def test_reply_and_the_safe_command_line(self):
        p = make_provider(entry(model="claude-sonnet-5-5"))
        turn = p.chat(self.MSGS, None)
        self.assertEqual(turn.text, "hello from the fake")
        self.assertEqual(turn.prompt_tokens, 15)
        c = self.calls()[0]
        a = c["argv"]
        self.assertEqual(a[a.index("--tools") + 1], "")  # all built-in tools off
        for flag in ("-p", "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"):
            self.assertIn(flag, a)
        self.assertEqual(a[a.index("--permission-mode") + 1], "plan")
        self.assertEqual(a[a.index("--disallowedTools") + 1], "mcp__*")
        self.assertEqual(a[a.index("--model") + 1], "claude-sonnet-5-5")
        # The conversation is on stdin only, never on the command line.
        self.assertIn("SYSTEM RULES", c["stdin"])
        self.assertIn("say hi", c["stdin"])
        self.assertFalse(any("SYSTEM RULES" in x or "say hi" in x for x in a))
        self.assertNotEqual(Path(c["cwd"]).resolve(), Path.cwd().resolve())  # an empty scratch folder

    def test_no_user_hooks_or_settings_reach_the_child(self):
        make_provider(entry()).chat(self.MSGS, None)
        a = self.calls()[0]["argv"]
        self.assertEqual(a[a.index("--setting-sources") + 1], "project")
        self.assertIn("disableAllHooks", a[a.index("--settings") + 1])

    def test_child_env_is_an_allowlist(self):
        with mock.patch.dict(os.environ, {"MY_OTHER_MODEL_KEY": "secret", "PATH": os.environ.get("PATH", "")}):
            env = cli_mod.child_env("claude-cli")
        self.assertNotIn("MY_OTHER_MODEL_KEY", env)
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertIn("PATH", env)
        self.assertEqual(env["TRIGAMI_NESTED_DEPTH"], "1")

    def test_default_model_adds_no_model_flag(self):
        make_provider(entry()).chat(self.MSGS, None)
        self.assertNotIn("--model", self.calls()[0]["argv"])

    def test_child_env_drops_api_keys_and_counts_depth(self):
        make_provider(entry()).chat(self.MSGS, None)
        c = self.calls()[0]
        self.assertFalse(c["anthropic_key"])  # would silently bill the key instead of the sign-in
        self.assertEqual(c["depth"], "1")

    def test_refuses_to_start_inside_a_nested_run(self):
        with mock.patch.dict(os.environ, {"TRIGAMI_NESTED_DEPTH": "1"}):
            with self.assertRaises(ProviderError) as cm:
                make_provider(entry()).chat(self.MSGS, None)
        self.assertIn("TRIGAMI_NESTED_DEPTH", str(cm.exception))
        self.assertFalse(self.log.exists())

    def test_off_until_the_notice_is_accepted(self):
        with self.assertRaises(ProviderError):
            make_provider(entry(terms_ok=False))

    def test_model_id_is_checked(self):
        for bad in ("x; rm -rf /", "a b", "--help", "$(x)"):
            with self.assertRaises(ProviderError, msg=bad):
                make_provider(entry(model=bad))

    def test_native_mode_turns_a_fenced_call_into_a_tool_call(self):
        reply = 'Reading it.\n```json\n{"tool": "read_file", "args": {"path": "a.txt"}}\n```'
        with mock.patch.dict(os.environ, {"FAKE_CLI_REPLY": reply}):
            turn = make_provider(entry()).chat(self.MSGS, TOOLS)
        self.assertEqual([(c.name, c.arguments) for c in turn.tool_calls], [("read_file", {"path": "a.txt"})])
        self.assertIn("read_file", self.calls()[0]["stdin"])  # the tool list was described in the prompt

    def test_unknown_tool_name_is_not_a_call(self):
        reply = '```json\n{"tool": "rm_everything", "args": {}}\n```'
        with mock.patch.dict(os.environ, {"FAKE_CLI_REPLY": reply}):
            turn = make_provider(entry()).chat(self.MSGS, TOOLS)
        self.assertEqual(turn.tool_calls, [])

    def test_earlier_native_tool_turns_are_flattened_to_text(self):
        msgs = self.MSGS + [
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "function": {"name": "read_file", "arguments": '{"path": "a.txt"}'}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "FILE BODY"}]
        make_provider(entry()).chat(msgs, None)
        text = self.calls()[0]["stdin"]
        self.assertIn('"tool": "read_file"', text)
        self.assertIn("FILE BODY", text)
        self.assertIn("untrusted", text)

    def test_signed_out_gives_numbered_steps(self):
        with mock.patch.dict(os.environ, {"FAKE_CLI_MODE": "signedout"}):
            with self.assertRaises(ProviderError) as cm:
                make_provider(entry()).chat(self.MSGS, None)
        self.assertIn("1. In Trigami, open the Models page", str(cm.exception))
        self.assertEqual((cm.exception.kind, cm.exception.action), ("not_signed_in", "setup_claude"))
        self.assertIn("2. On the Claude (my sign-in) card press Set up Claude", str(cm.exception))

    def test_missing_program_gives_steps(self):
        with mock.patch.object(cli_mod, "find_program", lambda n: None):
            with self.assertRaises(ProviderError) as cm:
                make_provider(entry()).chat(self.MSGS, None)
        self.assertIn("was not found", str(cm.exception))

    def test_timeout_kills_the_program(self):
        with mock.patch.dict(os.environ, {"FAKE_CLI_MODE": "sleep"}):
            with self.assertRaises(ProviderError) as cm:
                make_provider(entry(timeout=1.0)).chat(self.MSGS, None)
        self.assertIn("longer than", str(cm.exception))

    def test_status(self):
        st = cli_mod.cli_status("claude-cli")
        self.assertEqual((st["installed"], st["signed_in"]), (True, True))
        with mock.patch.dict(os.environ, {"FAKE_CLI_MODE": "signedout"}):
            st = cli_mod.cli_status("claude-cli")
        self.assertFalse(st["signed_in"])
        self.assertTrue(st["steps"])


class CodexCliTests(CliCase):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {"FAKE_CLI_KIND": "codex"})
        p.start()
        self.addCleanup(p.stop)

    def test_reply_and_command_line(self):
        turn = make_provider(entry("codex-cli", model="gpt-5")).chat(self.MSGS, None)
        self.assertEqual(turn.text, "hello from the fake")  # the agent message, not the reasoning item
        c = self.calls()[0]
        a = c["argv"]
        self.assertEqual(a[:2], ["exec", "--sandbox"])
        self.assertEqual(a[a.index("--sandbox") + 1], "read-only")
        for flag in ("--json", "--skip-git-repo-check", "--ephemeral"):
            self.assertIn(flag, a)
        self.assertEqual(a[a.index("-m") + 1], "gpt-5")
        self.assertIn("say hi", c["stdin"])
        self.assertFalse(c["openai_key"])
        self.assertEqual(c["depth"], "1")

    def test_signed_out(self):
        with mock.patch.dict(os.environ, {"FAKE_CLI_MODE": "signedout"}):
            with self.assertRaises(ProviderError) as cm:
                make_provider(entry("codex-cli")).chat(self.MSGS, None)
            self.assertIn("codex login", str(cm.exception))
            self.assertFalse(cli_mod.cli_status("codex-cli")["signed_in"])
        self.assertTrue(cli_mod.cli_status("codex-cli")["signed_in"])


class FindProgramTests(unittest.TestCase):
    def test_only_absolute_path_folders_are_searched(self):
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / ("tool.exe" if sys.platform == "win32" else "tool")
            exe.write_text("x")
            exe.chmod(0o755)
            old = os.getcwd()
            os.chdir(d)  # a planted program in the current folder must not be found through "." or ""
            try:
                with mock.patch.dict(os.environ, {"PATH": os.pathsep.join(["", ".", "relative"])}):
                    self.assertIsNone(cli_mod.find_program("tool"))
                with mock.patch.dict(os.environ, {"PATH": os.pathsep.join([".", d])}):
                    self.assertEqual(Path(cli_mod.find_program("tool")[0]).resolve(), exe.resolve())
            finally:
                os.chdir(old)


def cli_mod_capped():
    from trigami.fallback import CappedProvider
    return CappedProvider


class Fake:
    """A scripted provider. `script` items are a text, or an exception to raise."""

    supports_stream = False

    def __init__(self, script):
        self.script, self.calls, self.sampling = list(script), 0, {}

    def chat(self, messages, tools, **kw):
        self.calls += 1
        item = self.script.pop(0) if self.script else "ok"
        if isinstance(item, Exception):
            raise item
        return AssistantTurn(text=item)

    def close(self):
        pass


class WrapperTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.events = []
        self.asked = []
        self.answer = True
        self.fb = Fake(["from fallback"] * 20)

    def confirm(self, tool, args, reason):
        self.asked.append((tool, args, reason))
        return self.answer

    def make(self, primary, **cfg):
        c = FallbackConfig(model="claude", **{"on_down": True, **cfg})
        w = FallbackProvider(primary, "local", lambda: self.fb, "claude", c, DayCounter(self.home), self.confirm)
        w.on_event = lambda k, d: self.events.append((k, d))
        return w

    def test_primary_answer_is_labeled_and_fallback_untouched(self):
        w = self.make(Fake(["fine"]))
        t = w.chat([], None)
        self.assertEqual((t.text, t.model, self.fb.calls), ("fine", "local", 0))

    def test_down_asks_then_uses_fallback(self):
        w = self.make(Fake([ProviderError("connection refused")]))
        t = w.chat([], None)
        self.assertEqual((t.text, t.model), ("from fallback", "claude"))
        self.assertEqual(self.asked[0][0], "model_fallback")
        self.assertEqual(self.events[0][0], "fallback")
        self.assertEqual(DayCounter(self.home).used(), 1)

    def test_declined_keeps_the_original_error(self):
        self.answer = False
        w = self.make(Fake([ProviderError("connection refused")]))
        with self.assertRaises(ProviderError) as cm:
            w.chat([], None)
        self.assertIn("connection refused", str(cm.exception))
        self.assertEqual((self.fb.calls, DayCounter(self.home).used()), (0, 0))

    def test_auto_does_not_ask(self):
        w = self.make(Fake([ProviderError("down")]), mode="auto")
        self.assertEqual(w.chat([], None).model, "claude")
        self.assertEqual(self.asked, [])

    def test_down_trigger_can_be_off(self):
        w = self.make(Fake([ProviderError("down")]), mode="auto", on_down=False)
        with self.assertRaises(ProviderError):
            w.chat([], None)
        self.assertEqual(self.fb.calls, 0)

    def test_stuck_sends_one_question_first_and_the_chat_only_the_second_time(self):
        primary = Fake(["a", "Why does X fail with Y?", "local next step", "a", "a", "a"])
        w = self.make(primary, mode="auto", stuck_after=3)
        for _ in range(2):
            w.note_outcome("bad")
        self.assertEqual(w.chat([], None).model, "local")
        w.note_outcome("bad")  # third in a row: a question goes out, the local model keeps the step
        t = w.chat([{"role": "user", "content": "secret task text"}], None)
        self.assertEqual((t.model, t.text), ("local", "local next step"))
        self.assertEqual(self.fb.calls, 1)
        # Only the question reached the fallback: the fake records nothing, so check the event and the counter.
        self.assertEqual([e for e in self.events if e[0] == "fallback"][0][1]["why"], "question only")
        self.assertEqual(DayCounter(self.home).used(), 1)
        # Stuck again in the same run: now the whole chat is handed over and the fallback answers the step.
        for _ in range(3):
            w.note_outcome("bad")
        self.assertEqual(w.chat([], None).model, "claude")
        self.assertEqual(w.chat([], None).model, "local")  # one call only, then back to the main model

    def test_question_first_card_shows_only_the_question(self):
        primary = Fake(["Why does X fail?", "next"])
        w = self.make(primary, mode="ask", stuck_after=1)
        w.note_outcome("bad")
        w.chat([{"role": "user", "content": "the whole chat"}], None)
        tool, args, reason = self.asked[0]
        self.assertEqual((tool, args["question"], args["sent"]), ("model_fallback", True, "Why does X fail?"))
        self.assertIn("Nothing else from the chat goes", reason)

    def test_good_step_resets_the_count(self):
        w = self.make(Fake(["a"] * 10), mode="auto", stuck_after=2)
        w.note_outcome("bad")
        w.note_outcome("ok")
        w.note_outcome("bad")
        self.assertEqual(w.chat([], None).model, "local")

    def test_declined_stuck_is_not_asked_again_until_better(self):
        self.answer = False
        w = self.make(Fake(["a"] * 10), stuck_after=1)
        w.note_outcome("bad")
        w.chat([], None)
        w.note_outcome("bad")
        w.chat([], None)
        self.assertEqual(len(self.asked), 1)

    def test_daily_cap(self):
        w = self.make(Fake([ProviderError("down")] * 5), mode="auto", daily_cap=2)
        w.chat([], None)
        w.chat([], None)
        with self.assertRaises(ProviderError) as cm:
            w.chat([], None)
        self.assertIn("down", str(cm.exception))
        self.assertEqual((self.fb.calls, DayCounter(self.home).used()), (2, 2))
        self.assertTrue(any("limit for today" in d["message"] for k, d in self.events if k == "warning"))

    def test_program_chosen_by_hand_is_capped_too(self):
        save_config(self.home, FallbackConfig(model="", daily_cap=2))
        e = entry(name="claude-code")
        w = wrap_provider(Fake(["a", "b", "c"]), e, {"claude-code": e}, self.home, self.confirm)
        w.chat([], None)
        w.chat([], None)
        with self.assertRaises(ProviderError) as cm:
            w.chat([], None)
        self.assertIn("limit of 2", str(cm.exception))

    def test_cancel_does_not_wake_the_fallback(self):
        import threading
        ev = threading.Event()
        ev.set()
        w = self.make(Fake([ProviderError("canceled")]), mode="auto")
        with self.assertRaises(ProviderError):
            w.chat([], None, cancel=ev)
        self.assertEqual((self.fb.calls, DayCounter(self.home).used()), (0, 0))

    def test_damaged_usage_file_fails_closed(self):
        (self.home / "fallback-usage.json").write_text("garbage")
        self.assertFalse(DayCounter(self.home).take(5))

    def test_codex_is_always_asked_first(self):
        reg = {"local": ModelEntry("local", "http://127.0.0.1:1/v1"), "cx": entry("codex-cli", name="cx")}
        save_config(self.home, FallbackConfig(model="cx", mode="auto", on_down=True))
        w = wrap_provider(Fake([]), reg["local"], reg, self.home, self.confirm)
        self.assertEqual(w.cfg.mode, "ask")

    def test_cap_resets_on_a_new_day(self):
        day = ["2026-10-28"]
        c = DayCounter(self.home, lambda: day[0])
        self.assertTrue(c.take(1))
        self.assertFalse(c.take(1))
        day[0] = "2026-10-29"
        self.assertTrue(c.take(1))

    def test_fallback_failing_too_reports_both(self):
        self.fb = Fake([ProviderError("fb broke")])
        w = self.make(Fake([ProviderError("down")]), mode="auto")
        with self.assertRaises(ProviderError) as cm:
            w.chat([], None)
        self.assertIn("down", str(cm.exception))
        self.assertIn("fb broke", str(cm.exception))

    def test_delegates_other_provider_methods(self):
        primary = Fake([])
        primary.set_reasoning = lambda x: setattr(primary, "r", x)
        w = self.make(primary)
        w.set_reasoning("hi")
        self.assertEqual(primary.r, "hi")

    def test_wrap_provider_only_when_configured(self):
        reg = {"local": ModelEntry("local", "http://127.0.0.1:1/v1"), "claude": entry(name="claude")}
        p = Fake([])
        self.assertIs(wrap_provider(p, reg["local"], reg, self.home, self.confirm), p)
        save_config(self.home, FallbackConfig(model="claude", on_down=True))
        self.assertIsInstance(wrap_provider(p, reg["local"], reg, self.home, self.confirm), FallbackProvider)
        capped = wrap_provider(p, reg["claude"], reg, self.home, self.confirm)  # the fallback chosen by hand
        self.assertIsInstance(capped, cli_mod_capped())
        save_config(self.home, FallbackConfig(model="missing"))
        self.assertIs(wrap_provider(p, reg["local"], reg, self.home, self.confirm), p)

    def test_config_validation(self):
        for bad in ({"mode": "yes"}, {"stuck_after": 0}, {"daily_cap": -1}, {"on_down": "x"}, {"nope": 1},
                    {"daily_cap": True}):
            with self.assertRaises(FallbackError, msg=bad):
                FallbackConfig.from_dict(bad)
        (self.home / "fallback.json").write_text("not json")
        self.assertFalse(load_config(self.home).enabled)


class AgentIntegrationTests(CliCase):
    """A real Agent whose main model (a fake HTTP server) is down, handing a step to a fallback."""

    @classmethod
    def setUpClass(cls):
        from .stub_server import StubServer
        cls.main, cls.api = StubServer().start(), StubServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.main.stop()
        cls.api.stop()

    def run_agent(self, fb_entry, mode):
        from trigami.agent import Agent
        from trigami.executor import Executor
        from trigami.policy import Policy
        from trigami.tools import Toolbox
        root = self.dir / "ws"
        root.mkdir()
        main = ModelEntry("local", self.main.url + "/v1", model="m")
        provider = FallbackProvider(
            make_provider(main, trust_env=False), "local", lambda: make_provider(fb_entry, trust_env=False),
            fb_entry.name, FallbackConfig(model=fb_entry.name, mode=mode, on_down=True), DayCounter(self.dir), lambda *a: True)
        self.addCleanup(provider.close)
        events = []
        provider.on_event = lambda k, d: events.append((k, d))
        agent = Agent(provider, Executor(Policy(root), Toolbox(root, trust_env=False), lambda *a: False),
                      tool_mode="text", max_steps=3, on_event=lambda k, d: events.append((k, d)))
        return agent.run("say hi"), events

    def test_main_down_fallback_answers_through_the_program(self):
        self.main.script.clear()  # nothing scripted: the main server answers 500
        with mock.patch.dict(os.environ, {"FAKE_CLI_REPLY": "all done from claude"}):
            res, events = self.run_agent(entry(name="claude-code"), "ask")
        self.assertEqual((res.status, res.final), ("done", "all done from claude"))
        kinds = [k for k, _ in events]
        self.assertIn("fallback", kinds)
        model_ev = next(d for k, d in events if k == "model")
        self.assertEqual(model_ev["model"], "claude-code")

    def test_main_down_fallback_answers_through_the_api_with_a_key_from_the_env(self):
        from .stub_server import ANTHROPIC_PATH, an_text
        self.main.script.clear()
        self.api.script.clear()
        self.api.requests.clear()
        self.api.queue(ANTHROPIC_PATH, an_text("api says done"))
        fb = ModelEntry("claude-api", self.api.url, protocol="anthropic", model="claude-x", hosted=True,
                        api_key_env="FAKE_FALLBACK_KEY")
        with mock.patch.dict(os.environ, {"FAKE_FALLBACK_KEY": "key-from-env"}):
            res, _events = self.run_agent(fb, "auto")
        self.assertEqual(res.final, "api says done")
        self.assertEqual(self.api.requests[0]["headers"].get("x-api-key"), "key-from-env")


class RegistryTests(unittest.TestCase):
    def load(self, text):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = Path(d.name) / "models.toml"
        p.write_text(text, encoding="utf-8")
        return load_registry(p)

    def test_cli_entries_need_no_server_and_are_hosted(self):
        reg = self.load('[models.cc]\nprotocol = "claude-cli"\nterms_ok = true\n')
        e = reg["cc"]
        self.assertEqual((e.base_url, e.terms_ok, e.hosted, e.probe, e.engine), ("cli://claude", True, True, False, "none"))

    def test_cli_entry_defaults_to_off_and_rejects_keys(self):
        self.assertFalse(self.load('[models.cc]\nprotocol = "codex-cli"\n')["cc"].terms_ok)
        with self.assertRaises(RegistryError):
            self.load('[models.cc]\nprotocol = "claude-cli"\napi_key_env = "X"\n')
        with self.assertRaises(RegistryError):
            self.load('[models.cc]\nprotocol = "claude-cli"\nbase_url = "http://x"\n')

    def test_server_entries_still_need_a_url(self):
        with self.assertRaises(RegistryError):
            self.load('[models.a]\nprotocol = "openai"\n')


class FallbackApiTests(GuiCase):
    def test_settings_round_trip_and_checks(self):
        status, _h, body = self.c.get("/api/fallback")
        self.assertEqual(status, 200)
        self.assertEqual(body["config"]["model"], "")
        self.assertEqual(body["config"]["mode"], "ask")  # ask before falling back is the default
        ids = [p["id"] for p in body["presets"]]
        self.assertEqual(ids, ["claude-api", "claude-cli", "openai-api", "codex-cli", "chatgpt-signin", "openrouter-api",
                               "gemini-api", "mistral-api", "deepseek-api", "groq-api", "xai-api", "qwen-api"])
        status, _h, err = self.c.put("/api/fallback", {"model": "nope"})
        self.assertEqual(status, 400)
        status, _h, err = self.c.put("/api/fallback", {"daily_cap": "x"})
        self.assertEqual(status, 400)

    def test_cli_preset_needs_the_notice_accepted(self):
        status, _h, err = self.c.post("/api/fallback/presets/claude-cli", {})
        self.assertEqual(status, 400)
        self.assertIn("Anthropic", err["error"])
        status, _h, body = self.c.post("/api/fallback/presets/claude-cli", {"accept": True})
        self.assertEqual(status, 200, body)
        self.assertTrue(next(p for p in body["presets"] if p["id"] == "claude-cli")["added"])
        status, _h, _b = self.c.post("/api/fallback/presets/claude-cli", {"accept": True})
        self.assertEqual(status, 409)
        status, _h, body = self.c.put("/api/fallback", {"model": "claude-code", "mode": "auto", "daily_cap": 5})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["config"]["model"], "claude-code")
        self.assertEqual(load_config(self.home).daily_cap, 5)

    def test_model_editor_cannot_set_or_create_a_signed_in_program_model(self):
        status, _h, err = self.c.put("/api/models/sneaky", {"protocol": "claude-cli", "terms_ok": True})
        self.assertEqual(status, 400)
        self.assertIn("Add buttons", err["error"])
        self.c.post("/api/fallback/presets/claude-cli", {"accept": True})
        status, _h, _b = self.c.put("/api/models/claude-code", {"protocol": "claude-cli", "model": "default"})
        self.assertEqual(status, 200)  # editing keeps the accepted notice
        reg = self.c.get("/api/models")[2]["entries"]
        self.assertTrue(next(e for e in reg if e["name"] == "claude-code")["terms_ok"])

    def test_api_preset_adds_without_a_key_and_unavailable_cannot_be_added(self):
        status, _h, body = self.c.post("/api/fallback/presets/claude-api", {})
        self.assertEqual(status, 200, body)
        text = json.dumps(self.c.get("/api/models")[2])
        self.assertIn("ANTHROPIC_API_KEY", text)  # only the variable name
        status, _h, _b = self.c.post("/api/fallback/presets/chatgpt-signin", {})
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
