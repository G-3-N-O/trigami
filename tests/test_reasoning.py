"""Reasoning level: request building per registry mode, the max_tokens rule, the saved setting, the GUI API
and the terminal front end. Stub servers only: nothing here contacts a real model."""

import tempfile
import unittest
from pathlib import Path

from trigami import reasoning
from trigami.providers import make_provider
from trigami.registry import ModelEntry, RegistryError, load_registry
from trigami.tuning import Tuning, tuning_details, tuning_line

from .stub_server import OPENAI_PATH, Sse, StubServer, oa_chunk, oa_text
from .test_tui import HAVE_TEXTUAL, TuiCase
from .ui_harness import Client, GuiCase

if HAVE_TEXTUAL:
    from trigami.tui.app import SettingsScreen


def entry(url="http://127.0.0.1:1/v1", **kw):
    return ModelEntry(name="m", base_url=url, model="m", **kw)


class PlanTests(unittest.TestCase):
    def test_none_and_default_send_nothing(self):
        for mode in ("none", "budget_tokens", "effort"):
            self.assertEqual(reasoning.plan(mode, "default", 4096), reasoning.NOTHING)
        for level in reasoning.BUDGETS:
            self.assertEqual(reasoning.plan("none", level, 4096), reasoning.NOTHING)

    def test_budget_tokens_values(self):
        self.assertEqual(reasoning.plan("budget_tokens", "low", 4096).fields, {"reasoning_budget_tokens": 1024})
        self.assertEqual(reasoning.plan("budget_tokens", "medium", 4096).fields, {"reasoning_budget_tokens": 4096})
        self.assertEqual(reasoning.plan("budget_tokens", "high", 4096).fields, {"reasoning_budget_tokens": 16384})

    def test_effort_values_and_no_max_tokens_change(self):
        for level in reasoning.BUDGETS:
            p = reasoning.plan("effort", level, 4096)
            self.assertEqual(p.fields, {"reasoning_effort": level})
            self.assertIsNone(p.max_tokens)

    def test_max_tokens_always_leaves_room_after_the_budget(self):
        for window in (None, 2048, 4096, 8192, 32768, 65536, 262144):
            for level in reasoning.BUDGETS:
                for base in (256, 4096, 30000):
                    p = reasoning.plan("budget_tokens", level, base, window)
                    self.assertGreaterEqual(p.max_tokens, p.budget + p.room, (window, level, base))
                    if window and window >= 8192:
                        self.assertLessEqual(p.max_tokens, window // 2)

    def test_answer_room_holds_a_whole_file(self):
        """Build 36: Medium thinking leaves 8192 answer tokens (12,288 in all), enough for a file over 8 KB in one call."""
        self.assertEqual(reasoning.ANSWER_ROOM, 8192)
        for level, budget in (("low", 1024), ("medium", 4096), ("high", 16384)):
            p = reasoning.plan("budget_tokens", level, 4096)
            self.assertEqual((p.budget, p.room, p.max_tokens), (budget, 8192, budget + 8192))
        self.assertEqual(reasoning.plan("budget_tokens", "medium", 4096).max_tokens, 12288)

    def test_the_window_cap_is_half_the_window_and_trades_budget_first(self):
        p = reasoning.plan("budget_tokens", "medium", 4096, 32768)  # half = 16384: both fit
        self.assertEqual((p.budget, p.max_tokens), (4096, 12288))
        p = reasoning.plan("budget_tokens", "high", 4096, 32768)  # high would need 24,576: the budget gives way
        self.assertEqual((p.budget, p.room, p.max_tokens), (8192, 8192, 16384))
        p = reasoning.plan("budget_tokens", "medium", 4096, 16384)  # half = 8192: the room halves, never below 2048
        self.assertLessEqual(p.max_tokens, 8192)
        self.assertGreaterEqual(p.room, reasoning.SMALL_ROOM)
        self.assertEqual(p.max_tokens, p.budget + p.room)

    def test_a_big_registry_max_tokens_is_kept(self):
        self.assertEqual(reasoning.plan("budget_tokens", "low", 20000, 65536).max_tokens, 20000)

    def test_small_window_lowers_the_budget(self):
        p = reasoning.plan("budget_tokens", "high", 4096, 8192)
        self.assertEqual((p.budget, p.max_tokens, p.room), (4096 - reasoning.SMALL_ROOM, 4096, reasoning.SMALL_ROOM))

    def test_resolve(self):
        plain, basalt = entry(), entry(reasoning="budget_tokens")
        self.assertEqual(reasoning.resolve(plain, None), "default")
        self.assertEqual(reasoning.resolve(plain, "high"), "default")
        self.assertEqual(reasoning.resolve(basalt, None), "medium")
        self.assertEqual(reasoning.resolve(basalt, "low"), "low")
        self.assertEqual(reasoning.resolve(basalt, "default"), "default")
        self.assertEqual(reasoning.resolve(basalt, "bogus"), "medium")

    def test_describe(self):
        self.assertEqual(reasoning.describe("none", "high"), "")
        self.assertEqual(reasoning.describe("budget_tokens", "default"), "reasoning: model default")
        self.assertEqual(reasoning.describe("budget_tokens", "medium"), "Medium reasoning (4,096 thinking tokens)")
        self.assertEqual(reasoning.describe("effort", "low"), "Low reasoning")

    def test_tuning_line_and_details_show_it(self):
        t = Tuning(window=65536, reasoning="Medium reasoning (4,096 thinking tokens)")
        self.assertIn("Medium reasoning", tuning_line(t))
        self.assertTrue(any(x.startswith("reasoning: Medium") for x in tuning_details(t)))
        self.assertNotIn("reasoning", tuning_line(Tuning(window=65536)))


class RegistryTests(unittest.TestCase):
    def load(self, body):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "models.toml"
            p.write_text('[models.m]\nbase_url = "http://127.0.0.1:1/v1"\n' + body, encoding="utf-8")
            return load_registry(p)["m"]

    def test_default_is_none(self):
        self.assertEqual(self.load("").reasoning, "none")

    def test_modes(self):
        for mode in ("none", "budget_tokens", "effort"):
            self.assertEqual(self.load(f'reasoning = "{mode}"\n').reasoning, mode)

    def test_bad_values(self):
        with self.assertRaises(RegistryError):
            self.load('reasoning = "lots"\n')
        with self.assertRaises(RegistryError):
            self.load('reasoning = "effort"\nprotocol = "ollama"\n')
        with self.assertRaises(RegistryError):
            self.load('reasoning = "effort"\nprotocol = "anthropic"\n')


class RequestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = StubServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.stub.stop()

    def body(self, mode, level, **kw):
        self.stub.requests.clear()
        self.stub.queue(OPENAI_PATH, oa_text("hi"))
        p = make_provider(entry(self.stub.url + "/v1", reasoning=mode, **kw), trust_env=False)
        self.addCleanup(p.close)
        p.set_reasoning(level)
        p.chat([{"role": "user", "content": "x"}], None)
        return [r for r in self.stub.requests if r["path"] == OPENAI_PATH][0]["body"]

    def test_budget_tokens_medium(self):
        b = self.body("budget_tokens", "medium")
        self.assertEqual(b["reasoning_budget_tokens"], 4096)
        self.assertGreaterEqual(b["max_tokens"], 4096 + reasoning.ANSWER_ROOM)
        self.assertNotIn("reasoning_effort", b)

    def test_budget_tokens_high_raises_max_tokens(self):
        b = self.body("budget_tokens", "high")
        self.assertEqual(b["reasoning_budget_tokens"], 16384)
        self.assertEqual(b["max_tokens"], 16384 + reasoning.ANSWER_ROOM)

    def test_budget_tokens_with_a_big_registry_max_tokens(self):
        self.assertEqual(self.body("budget_tokens", "low", max_tokens=12000)["max_tokens"], 12000)

    def test_effort(self):
        b = self.body("effort", "high")
        self.assertEqual(b["reasoning_effort"], "high")
        self.assertNotIn("reasoning_budget_tokens", b)
        self.assertEqual(b["max_tokens"], 4096)  # the reply room is always sent; only a budget raises it

    def test_default_level_sends_nothing(self):
        b = self.body("budget_tokens", "default")
        self.assertFalse([k for k in b if k.startswith("reasoning")])
        self.assertEqual(b["max_tokens"], 4096)  # the reply room is always sent; only a budget raises it

    def test_none_mode_sends_nothing_whatever_the_level(self):
        b = self.body("none", "high")
        self.assertFalse([k for k in b if k.startswith("reasoning")])
        self.assertEqual(b["max_tokens"], 4096)  # the reply room is always sent; only a budget raises it

    def test_streaming_request_carries_it_too(self):
        self.stub.requests.clear()
        self.stub.queue(OPENAI_PATH, Sse([("", oa_chunk("ok")), ("", oa_chunk(finish="stop")), ("", "[DONE]")]))
        p = make_provider(entry(self.stub.url + "/v1", reasoning="budget_tokens"), trust_env=False)
        self.addCleanup(p.close)
        p.set_reasoning("low")
        p.chat([{"role": "user", "content": "x"}], None, on_delta=lambda s: None)
        b = [r for r in self.stub.requests if r["path"] == OPENAI_PATH][0]["body"]
        self.assertEqual((b["stream"], b["reasoning_budget_tokens"]), (True, 1024))


class GuiTests(GuiCase):
    def setUp(self):
        super().setUp()
        self.models.write_text(
            f'[models.stub]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\nmodel = "stub-model"\n'
            f'reasoning = "budget_tokens"\ncontext_window = 65536\n'
            f'[models.other]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\nmodel = "other-model"\n',
            encoding="utf-8")
        self.inst.stop()
        self.inst = self.start()
        self.c = Client(self.inst)

    def sent(self):
        return self.chat_requests()[-1]["body"]

    def test_state_reports_the_level(self):
        r = self.state()["reasoning"]
        self.assertTrue(r["supported"])
        self.assertEqual((r["mode"], r["level"], r["choice"], r["label"]), ("budget_tokens", "medium", None, "Medium"))
        self.assertEqual([o["value"] for o in r["options"]], ["low", "medium", "high", "default"])

    def test_unsupported_model_has_no_option(self):
        self.c.post("/api/model", {"name": "other"})
        r = self.state()["reasoning"]
        self.assertEqual((r["supported"], r["level"], r["mode"]), (False, "default", "none"))

    def test_put_persists_across_restart(self):
        status, _h, body = self.c.put("/api/advanced", {"reasoning_level": "high"})
        self.assertEqual((status, body["reasoning_level"]), (200, "high"))
        self.assertEqual(self.state()["reasoning"]["level"], "high")
        self.inst.stop()
        self.inst = self.start()
        self.c = Client(self.inst)
        self.assertEqual(self.state()["reasoning"]["level"], "high")
        self.assertEqual(self.c.get("/api/advanced")[2]["reasoning_level"], "high")
        self.c.put("/api/advanced", {"reasoning_level": None})
        self.assertEqual(self.state()["reasoning"]["level"], "medium")

    def test_put_rejects_bad_values(self):
        for bad in ("extreme", 3, True, ""):
            self.assertEqual(self.c.put("/api/advanced", {"reasoning_level": bad})[0], 400, bad)
        self.assertEqual(self.state()["reasoning"]["level"], "medium")

    def test_run_sends_the_saved_level(self):
        for level, budget in (("low", 1024), ("high", 16384)):
            self.c.put("/api/advanced", {"reasoning_level": level})
            self.stub.queue(OPENAI_PATH, oa_text("done"))
            self.run_task()
            self.finish_run()
            b = self.sent()
            self.assertEqual(b["reasoning_budget_tokens"], budget)
            self.assertGreaterEqual(b["max_tokens"], budget + reasoning.ANSWER_ROOM)

    def test_default_is_medium_when_nothing_was_chosen(self):
        self.stub.queue(OPENAI_PATH, oa_text("done"))
        self.run_task()
        self.finish_run()
        self.assertEqual(self.sent()["reasoning_budget_tokens"], 4096)

    def test_model_default_sends_nothing(self):
        self.c.put("/api/advanced", {"reasoning_level": "default"})
        self.stub.queue(OPENAI_PATH, oa_text("done"))
        self.run_task()
        self.finish_run()
        self.assertFalse([k for k in self.sent() if k.startswith("reasoning")])

    def test_unsupported_model_never_sends_it(self):
        self.c.put("/api/advanced", {"reasoning_level": "high"})
        self.c.post("/api/model", {"name": "other"})
        self.stub.queue(OPENAI_PATH, oa_text("done"))
        self.run_task()
        self.finish_run()
        self.assertFalse([k for k in self.sent() if k.startswith("reasoning")])

    def test_tuning_line_names_the_level(self):
        self.c.put("/api/advanced", {"reasoning_level": "low"})
        self.stub.queue(OPENAI_PATH, oa_text("done"))
        self.run_task()
        self.finish_run()
        self.assertIn("Low reasoning (1,024 thinking tokens)", self.state()["tuning_line"])
        self.assertTrue(any("reasoning: Low" in x for x in self.c.get("/api/advanced")[2]["tuning"]))

    def test_registry_entry_roundtrip(self):
        status, _h, body = self.c.put("/api/models/third", {"base_url": self.stub.url + "/v1", "reasoning": "effort"})
        self.assertEqual(status, 200, body)
        entries = {e["name"]: e for e in self.c.get("/api/models")[2]["entries"]}
        self.assertEqual((entries["third"]["reasoning"], entries["stub"]["reasoning"], entries["other"]["reasoning"]),
                         ("effort", "budget_tokens", "none"))
        self.assertEqual(self.c.put("/api/models/fourth", {"base_url": self.stub.url + "/v1", "reasoning": "x"})[0], 400)

    def test_page_has_the_pickers(self):
        _status, _h, html = self.c.get("/")
        self.assertIn(b'id="reasoning-select"', html)
        js = self.c.get("/app.js")[2]
        self.assertIn(b"reasoning_level", js)
        self.assertNotIn(b"innerHTML", js)


@unittest.skipUnless(HAVE_TEXTUAL, "the optional tui extra is not installed")
class TuiReasoningTests(TuiCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.backend.shutdown()
        self.models.write_text(
            f'[models.stub]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\nmodel = "stub-model"\n'
            f'reasoning = "budget_tokens"\n'
            f'[models.other]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\nmodel = "other-model"\n',
            encoding="utf-8")
        self.backend = self.make_backend()
        self.addCleanup(self.backend.shutdown)

    def level(self):
        return self.backend.snapshot()["reasoning"]["level"]

    async def test_slash_command_shows_and_sets(self):
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await self.send(pilot, "/reasoning")
            await self.until(pilot, lambda: any("Reasoning level: Medium" in t for t in app.chat_texts()))
            await self.send(pilot, "/reasoning high")
            await self.until(pilot, lambda: self.level() == "high")
            await self.send(pilot, "/reasoning model default")
            await self.send(pilot, "/reasoning default")
            await self.until(pilot, lambda: self.level() == "default")
            await self.send(pilot, "/reasoning nonsense")
            await self.until(pilot, lambda: any("Use /reasoning low" in t for t in app.chat_texts()))
            self.assertEqual(self.level(), "default")

    async def test_slash_command_on_a_model_without_the_option(self):
        self.backend.api("POST", "/api/model", {"name": "other"})
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await self.send(pilot, "/reasoning low")
            await self.until(pilot, lambda: any("no reasoning option" in t for t in app.chat_texts()))
            self.assertIsNone(self.backend.api("GET", "/api/advanced")["reasoning_level"])

    async def test_settings_select_saves(self):
        app = self.make_app()
        async with app.run_test(size=(120, 44)) as pilot:
            await self.send(pilot, "/settings")
            await self.until(pilot, lambda: isinstance(app.screen, SettingsScreen) and bool(app.screen.query("#set-reasoning")))  # the screen and its widgets are mounted
            sel = app.screen.query_one("#set-reasoning")
            self.assertFalse(sel.disabled)
            self.assertEqual(sel.value, "medium")
            sel.value = "low"
            await self.until(pilot, lambda: self.level() == "low")

    async def test_status_bar_names_the_level(self):
        app = self.make_app()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause(0.2)
            self.assertIn("Medium reasoning", app.query_one("#status").render().plain)
