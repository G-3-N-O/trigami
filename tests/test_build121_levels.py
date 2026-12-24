"""Build 121 (2.2.0), B5: a reasoning level per model, and the reasoning mode that sends the budget and the level's word together."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import reasoning
from trigami.mcpserver.engine import WorkerEngine
from trigami.providers import make_provider
from trigami.registry import _parse_entry
from trigami.share.chatfilter import sanitize_chat
from trigami.ui.store import ApiError, GuiConfig, check_advanced

from .share_harness import Rig
from .stub_server import OPENAI_PATH, StubServer, oa_calls, oa_text
from .test_build121_share import raw_entry
from .test_share_client import Env
from .test_tui import HAVE_TEXTUAL, TuiCase
from .ui_harness import Client, GuiCase

ROOT = Path(__file__).resolve().parent.parent


class BothModeTests(unittest.TestCase):
    def test_the_budget_is_exactly_the_budget_modes_and_the_word_is_the_level(self):
        for level in reasoning.LEVELS:
            for window in (None, 8192, 32768, 65536):
                for cap in (None, 1024, 4096):
                    for base in (4096, 20000):
                        with self.subTest(level=level, window=window, cap=cap, base=base):
                            a = reasoning.plan("budget_tokens", level, base, window, cap)
                            b = reasoning.plan("both", level, base, window, cap)
                            self.assertEqual((b.max_tokens, b.budget, b.room), (a.max_tokens, a.budget, a.room))
                            self.assertEqual(b.fields, {**a.fields, "reasoning_effort": level} if a.fields else {})

    def test_model_default_sends_neither(self):
        self.assertEqual(reasoning.plan("both", "default", 4096, 65536), reasoning.NOTHING)
        self.assertEqual(reasoning.describe("both", "default"), "reasoning: model default")

    def test_the_words_on_the_screen_are_the_budget_modes(self):
        self.assertEqual(reasoning.describe("both", "high"), reasoning.describe("budget_tokens", "high"))


class RequestTests(unittest.TestCase):
    def test_the_word_is_the_same_on_every_step(self):
        """What the engine puts into the prompt must not change between two steps, or it reads the whole prompt again."""
        stub = StubServer().start()
        self.addCleanup(stub.stop)
        p = make_provider(_parse_entry("m", {"base_url": stub.url + "/v1", "tool_mode": "native", "reasoning": "both"}), trust_env=False)
        self.addCleanup(p.close)
        p.set_reasoning("high")
        budgets = []
        for step, failed in ((1, False), (2, False), (3, True), (4, False)):
            stub.queue(OPENAI_PATH, oa_text("ok"))
            p.set_thinking_cap(reasoning.step_cap(step, failed))
            p.chat([{"role": "user", "content": "x"}], None)
            body = stub.requests[-1]["body"]
            self.assertEqual(body["reasoning_effort"], "high", step)
            self.assertGreaterEqual(body["max_tokens"], body["reasoning_budget_tokens"] + reasoning.ANSWER_ROOM)
            budgets.append(body["reasoning_budget_tokens"])
        self.assertEqual(budgets, [16384, 1024, 4096, 1024])


class PairingTests(Env):
    def test_a_host_may_say_both(self):
        self.rig = Rig(self, reasoning="both")
        _res, key, entry = self.pair_and_register()
        self.assertEqual((entry.reasoning, raw_entry(self.models, key)["reasoning"]), ("both", "both"))

    def test_a_mode_this_version_does_not_know_is_none(self):
        self.rig = Rig(self)
        self.rig.svc.reasoning = "later"  # a newer host
        _res, key, entry = self.pair_and_register()
        self.assertEqual(entry.reasoning, "none")
        self.assertNotIn("reasoning", raw_entry(self.models, key))

    def test_both_fields_reach_the_hosts_engine(self):
        out = sanitize_chat({"messages": [], "reasoning_budget_tokens": 4096, "reasoning_effort": "medium"}, "m")
        self.assertEqual((out["reasoning_budget_tokens"], out["reasoning_effort"]), (4096, "medium"))


class StoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.cfg = GuiConfig(self.home)

    def raw(self):
        return json.loads(self.cfg.path.read_text(encoding="utf-8"))

    def test_the_models_own_level_else_the_general_one(self):
        self.assertIsNone(self.cfg.reasoning_for("a"))
        self.cfg.update("advanced", {"reasoning_level": "low"})
        self.cfg.update("advanced", {"reasoning_levels": {"a": "high", "b": "default"}})
        self.assertEqual([self.cfg.reasoning_for(n) for n in "abc"], ["high", "default", "low"])

    def test_a_change_touches_only_the_models_it_names(self):
        self.cfg.update("advanced", {"reasoning_levels": {"a": "high", "b": "low"}})
        self.cfg.update("advanced", {"reasoning_levels": {"b": None, "c": "medium"}, "max_steps": 90, "grow_jobs": "off"})
        adv = self.cfg.advanced()
        self.assertEqual((adv["reasoning_levels"], adv["max_steps"], adv["grow_jobs"]), ({"a": "high", "c": "medium"}, 90, "off"))

    def test_an_older_version_keeps_its_other_settings(self):
        """2.1.4 drops the whole advanced section when it holds a key it does not know, so the levels are beside it."""
        self.cfg.update("advanced", {"max_steps": 90, "reasoning_level": "low"})
        self.cfg.update("advanced", {"reasoning_levels": {"a": "high"}})
        self.assertEqual(self.raw(), {"advanced": {"max_steps": 90, "reasoning_level": "low"}, "reasoning_levels": {"a": "high"}})

    def test_a_file_edited_by_hand_cannot_break_it(self):
        for bad in ("high", ["a"], 7, None):
            self.cfg.set_value("reasoning_levels", bad)
            self.assertEqual((self.cfg.advanced()["reasoning_levels"], self.cfg.reasoning_for("a")), ({}, None))
        self.cfg.set_value("reasoning_levels", {"a": "high", "b": "loud", "c": ["low"], "d": None})
        self.assertEqual(self.cfg.advanced()["reasoning_levels"], {"a": "high"})

    def test_what_a_request_may_carry(self):
        ok = {"a": "low", "b": None}
        self.assertEqual(check_advanced({"reasoning_levels": ok}), {"reasoning_levels": ok})
        for bad in ("low", ["a"], None, {"a": "loud"}, {"a": 1}, {"a": ["low"]}, {"": "low"}, {"x" * 101: "low"}, {str(i): "low" for i in range(501)}):
            with self.subTest(bad=str(bad)[:40]), self.assertRaises(ApiError):
                check_advanced({"reasoning_levels": bad})

    def test_a_worker_task_asks_the_same_place(self):
        self.cfg.update("advanced", {"reasoning_level": "low"})
        self.cfg.update("advanced", {"reasoning_levels": {"a": "high"}})
        eng = WorkerEngine.__new__(WorkerEngine)
        eng.home = self.home
        self.assertEqual([eng._adv_reasoning(n) for n in "ab"], ["high", "low"])

    def test_nothing_else_reads_the_general_level_for_a_run(self):
        for name in ("ui/runner.py", "mcpserver/engine.py", "rigscore/live.py"):
            src = (ROOT / "trigami" / name).read_text(encoding="utf-8")
            self.assertIn("reasoning_for(", src, name)
            self.assertNotIn('["reasoning_level"]', src, name)


def two_models(url):
    body = f'base_url = "{url}/v1"\ntool_mode = "native"\ncontext_window = 65536\nreasoning = "both"\n'
    return f'[models.stub]\nmodel = "stub-model"\n{body}[models.other]\nmodel = "other-model"\n{body}'


class GuiTests(GuiCase):
    def setUp(self):
        super().setUp()
        self.models.write_text(two_models(self.stub.url) + f'[models.plain]\nbase_url = "{self.stub.url}/v1"\n', encoding="utf-8")
        self.inst.stop()
        self.inst = self.start()
        self.c = Client(self.inst)

    def put(self, **patch):
        status, _h, body = self.c.put("/api/advanced", patch)
        self.assertEqual(status, 200, body)
        return body

    def sent(self, *replies):
        n = len(self.chat_requests())
        for r in replies or (oa_text("done"),):
            self.stub.queue(OPENAI_PATH, r)
        self.run_task()
        self.finish_run()
        return [(b["model"], b.get("reasoning_effort"), b.get("reasoning_budget_tokens")) for b in (x["body"] for x in self.chat_requests()[n:])]

    def test_each_model_runs_at_its_own_level(self):
        self.put(reasoning_level="low", reasoning_levels={"other": "high"})
        self.assertEqual(self.sent(), [("stub-model", "low", 1024)])
        self.c.post("/api/model", {"name": "other"})
        self.assertEqual(self.sent(), [("other-model", "high", 16384)])
        self.put(reasoning_levels={"other": "default"})
        self.assertEqual(self.sent(), [("other-model", None, None)])
        self.put(reasoning_levels={"other": None})
        self.assertEqual(self.sent(), [("other-model", "low", 1024)])

    def test_a_run_with_tool_steps_keeps_the_word(self):
        self.put(reasoning_levels={"stub": "high"})
        got = self.sent(oa_calls(("c1", "read_file", {"path": "a.txt"})), oa_text("It says hello."))
        self.assertGreaterEqual(len(got), 2)
        self.assertEqual({w for _m, w, _b in got}, {"high"})
        self.assertEqual([b for _m, _w, b in got][:2], [16384, 1024])

    def test_state_has_the_level_of_every_model(self):
        self.put(reasoning_level="low", reasoning_levels={"other": "high"})
        st = self.state()
        self.assertEqual({n: (v["level"], v["label"], v["own"]) for n, v in st["model_reasoning"].items()},
                         {"stub": ("low", "Low", False), "other": ("high", "High", True)})  # "plain" has no such option
        self.assertEqual((st["reasoning"]["general"], st["reasoning"]["own"], st["reasoning"]["level"]), ("low", False, "low"))
        self.c.post("/api/model", {"name": "other"})
        r = self.state()["reasoning"]
        self.assertEqual((r["general"], r["own"], r["level"], r["choice"]), ("low", True, "high", "high"))
        self.c.post("/api/model", {"name": "plain"})
        r = self.state()["reasoning"]
        self.assertEqual((r["supported"], r["general"], r["level"]), (False, "low", "default"))

    def test_nothing_chosen_is_medium_as_before(self):
        r = self.state()["reasoning"]
        self.assertEqual((r["level"], r["choice"], r["general"], r["own"]), ("medium", None, "medium", False))

    def test_a_name_that_is_not_in_the_list_is_refused(self):
        self.assertEqual(self.c.put("/api/advanced", {"reasoning_levels": {"nope": "low"}, "max_steps": 77})[0], 404)
        adv = self.c.get("/api/advanced")[2]
        self.assertEqual(adv["reasoning_levels"], {})
        self.assertNotEqual(adv["max_steps"], 77)  # nothing of a refused request is saved
        self.put(reasoning_levels={"nope": None})  # returning an unknown one to the general level is harmless
        self.assertEqual(self.c.put("/api/advanced", {"reasoning_levels": {"stub": "loud"}})[0], 400)

    def test_a_deleted_model_takes_its_level_with_it(self):
        self.put(reasoning_levels={"other": "high", "stub": "low"})
        self.assertEqual(self.c.delete("/api/models/other")[0], 200)
        self.assertEqual(self.c.get("/api/advanced")[2]["reasoning_levels"], {"stub": "low"})

    def test_saving_a_model_again_keeps_its_level(self):
        self.put(reasoning_levels={"other": "high"})
        self.assertEqual(self.c.put("/api/models/other", {"base_url": self.stub.url + "/v1", "tool_mode": "native", "reasoning": "effort"})[0], 200)
        self.assertEqual(self.state()["model_reasoning"]["other"]["level"], "high")

    def test_the_rig_score_uses_the_models_level(self):
        from trigami.rigscore import live
        self.put(reasoning_level="low", reasoning_levels={"other": "high"})
        seen = []

        def stop(**kw):
            seen.append((kw["entry"].name, kw["reasoning"]))
            raise RuntimeError("far enough")
        with mock.patch.object(live, "open_session", stop):
            for name in ("other", "stub"):
                job = live.ScoreJob(self.inst.app, name)
                job._run()
                self.assertEqual((job.state, job.error), ("error", "far enough"))
        self.assertEqual(seen, [("other", "high"), ("stub", "low")])


@unittest.skipUnless(HAVE_TEXTUAL, "the optional tui extra is not installed")
class TerminalTests(TuiCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.backend.shutdown()
        self.models.write_text(two_models(self.stub.url), encoding="utf-8")
        self.backend = self.make_backend()
        self.addCleanup(self.backend.shutdown)

    def adv(self):
        a = self.backend.api("GET", "/api/advanced")
        return a["reasoning_level"], a["reasoning_levels"]

    async def test_the_command_sets_the_model_in_use(self):
        self.backend.api("PUT", "/api/advanced", {"reasoning_level": "low"})  # saved by an older version, for every model
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await self.send(pilot, "/reasoning")
            await self.until(pilot, lambda: any("Reasoning level: Low" in t for t in app.chat_texts()))
            await self.send(pilot, "/reasoning high")
            await self.until(pilot, lambda: self.adv() == ("low", {"stub": "high"}))
            await self.send(pilot, "/model other")
            await self.until(pilot, lambda: self.backend.snapshot()["model"] == "other")
            self.assertEqual(self.backend.snapshot()["reasoning"]["level"], "low")
            await self.send(pilot, "/reasoning general")
            await self.until(pilot, lambda: any("Use /reasoning low, medium, high or default." in t for t in app.chat_texts()))
            self.assertEqual(self.adv(), ("low", {"stub": "high"}))

    async def test_the_settings_screen_has_no_second_place_for_it(self):
        from trigami.tui.app import SettingsScreen
        app = self.make_app()
        async with app.run_test(size=(120, 44)) as pilot:
            await self.send(pilot, "/settings")
            await self.until(pilot, lambda: isinstance(app.screen, SettingsScreen) and bool(app.screen.query("#set-advanced")))
            self.assertFalse(app.screen.query("#set-reasoning"))


class PageTests(unittest.TestCase):
    def test_the_page_code(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not on PATH")
        r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "build121_levels.test.js")], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-1500:])


if __name__ == "__main__":
    unittest.main()
