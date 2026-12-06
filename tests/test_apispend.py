"""The monthly Claude API cap (build 31 piece 2): the ledger, the wrapper, the planner gate, the config key, the
Braveheart guard and the GUI routes. A temporary config home throughout; no real API and no real key."""

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from trigami import apispend, usage
from trigami.config import (
    ConfigError, Settings, api_monthly_dollars, load_settings, save_api_monthly_dollars, with_braveheart,
)
from trigami.guard import HardDeny
from trigami.job import planner as pl
from trigami.policy import DENY, Policy
from trigami.providers import make_provider
from trigami.providers.base import AssistantTurn, ProviderError
from trigami.providers.metered import MeteredProvider
from trigami.registry import ModelEntry

from .ui_harness import GuiCase


def claude(model="claude-sonnet-5-5", url="https://api.anthropic.com"):
    return ModelEntry(name="claude-api", base_url=url, protocol="anthropic", model=model, api_key_env="ANTHROPIC_API_KEY",
                      hosted=True)


class Tmp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        apispend._floor.clear()
        self.addCleanup(apispend._floor.clear)

    def set_cap(self, v):
        save_api_monthly_dollars(v, self.home)


class Stub:
    """A provider that answers with fixed token counts, remembers how often it was called."""

    supports_stream = True

    def __init__(self, tin=1000, tout=500, report=True):
        self.calls, self.closed, self.sampling, self.tin, self.tout, self.report = 0, False, {"temperature": 0.2}, tin, tout, report
        self.extra = "extra"

    def chat(self, messages, tools, **kw):
        self.calls += 1
        if not self.report:
            return AssistantTurn(text="x" * 300)
        return AssistantTurn(text="hi", prompt_tokens=self.tin, timings={"completion_tokens": self.tout})

    def set_reasoning(self, v):
        return v

    def close(self):
        self.closed = True


class LedgerTests(Tmp):
    def test_a_missing_file_is_zero_and_charge_math_uses_the_price_table(self):
        self.assertEqual(apispend.month_total(self.home), 0.0)
        got = apispend.charge(self.home, "claude-haiku-5-5", 1_000_000, 1_000_000)
        self.assertAlmostEqual(got, 0.60, places=6)  # 0.10 in + 0.50 out
        self.assertAlmostEqual(apispend.charge(self.home, "claude-opus-9", 500_000, 100_000), 4.0 * 0.5 + 20.0 * 0.1, places=6)
        self.assertAlmostEqual(apispend.month_total(self.home), 0.60 + 4.0, places=5)
        d = json.loads((self.home / "api-spend.json").read_text())
        self.assertEqual((d["tokens_in"], d["tokens_out"]), (1_500_000, 1_100_000))
        self.assertEqual(d["month"], apispend._month())

    def test_an_unknown_model_counts_at_the_sonnet_price_and_an_edited_table_is_used(self):
        self.assertAlmostEqual(apispend.price("mystery", 1_000_000, 1_000_000, self.home), 12.0)
        table = usage.load_prices(self.home)
        for r in table["models"]:
            if r["id"] == "claude-sonnet":
                r["in"], r["out"] = 3.0, 15.0
        usage.save_prices(self.home, table)
        self.assertAlmostEqual(apispend.price("claude-sonnet-5-5", 1_000_000, 0, self.home), 3.0)
        self.assertAlmostEqual(apispend.price("mystery", 0, 1_000_000, self.home), 15.0)

    def test_a_new_month_starts_at_zero(self):
        with mock.patch.object(apispend, "_month", return_value="2026-10"):
            apispend.charge(self.home, "claude-sonnet-5-5", 1_000_000, 0)
            self.assertAlmostEqual(apispend.month_total(self.home), 2.0)
        with mock.patch.object(apispend, "_month", return_value="2026-11"):
            self.assertEqual(apispend.month_total(self.home), 0.0)
            apispend.charge(self.home, "claude-sonnet-5-5", 500_000, 0)
            self.assertAlmostEqual(apispend.month_total(self.home), 1.0)
            d = json.loads((self.home / "api-spend.json").read_text())
            self.assertEqual((d["month"], d["tokens_in"]), ("2026-11", 500_000))

    def test_allowed_refuses_at_the_cap_with_the_plain_message(self):
        with mock.patch.object(apispend, "_month", return_value="2026-11"):
            apispend.charge(self.home, "claude-sonnet-5-5", 2_510_000, 0)  # $5.02
            ok, msg = apispend.allowed(self.home, 5.0)
            self.assertFalse(ok)
            self.assertEqual(msg, "The Claude API monthly cap is reached ($5.02 of $5.00 in November). Raise it in Settings > "
                                  "Models next to the Claude key, or wait until next month.")
            self.assertEqual(apispend.allowed(self.home, 6.0), (True, ""))
            self.assertEqual(apispend.allowed(self.home, 5.02)[0], False, "reaching the cap exactly is the cap")

    def test_cap_zero_refuses_everything(self):
        ok, msg = apispend.allowed(self.home, 0)
        self.assertFalse(ok)
        self.assertIn("cap is reached", msg)

    def test_a_damaged_record_refuses_until_it_is_deleted(self):
        (self.home / "api-spend.json").write_text("{not json", encoding="utf-8")
        ok, msg = apispend.allowed(self.home, 5.0)
        self.assertFalse(ok)
        self.assertIn("api-spend.json", msg)
        (self.home / "api-spend.json").unlink()
        self.assertTrue(apispend.allowed(self.home, 5.0)[0])

    def test_this_programs_floor_stops_a_deleted_file_from_lowering_the_total(self):
        apispend.charge(self.home, "claude-sonnet-5-5", 1_000_000, 0)
        (self.home / "api-spend.json").unlink()
        self.assertAlmostEqual(apispend.month_total(self.home), 2.0)

    def test_many_threads_charging_at_once_lose_nothing_under_the_lock(self):
        def work():
            for _ in range(10):
                apispend.charge(self.home, "claude-sonnet-5-5", 1000, 0)
        threads = [threading.Thread(target=work) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        d = json.loads((self.home / "api-spend.json").read_text())
        self.assertEqual(d["tokens_in"], 60_000)
        self.assertTrue((self.home / "api-spend.lock").exists(), "the OS lock file is api-spend.lock")

    def test_charge_never_raises_when_the_lock_cannot_be_had(self):
        with mock.patch.object(apispend, "exclusive", side_effect=TimeoutError("busy")):
            self.assertGreater(apispend.charge(self.home, "claude-sonnet-5-5", 1000, 1000), 0)

    def test_view(self):
        self.set_cap(7)
        apispend.charge(self.home, "claude-sonnet-5-5", 1_000_000, 0)
        v = apispend.view(self.home)
        self.assertEqual((v["cap"], v["dollars"], v["tokens_in"], v["damaged"]), (7.0, 2.0, 1_000_000, False))


class MeteredProviderTests(Tmp):
    def wrap(self, inner=None, model="claude-sonnet-5-5"):
        inner = inner or Stub()
        return MeteredProvider(inner, model, self.home), inner

    def test_a_call_is_charged_from_the_reported_tokens(self):
        p, inner = self.wrap(Stub(1_000_000, 100_000))
        turn = p.chat([{"role": "user", "content": "hi"}], None)
        self.assertEqual(turn.text, "hi")
        self.assertAlmostEqual(apispend.month_total(self.home), 2.0 + 1.0)  # Sonnet row: 2 in, 10 out per million

    def test_missing_counts_are_estimated_from_text(self):
        p, _ = self.wrap(Stub(report=False))
        p.chat([{"role": "user", "content": "y" * 3000}], None)
        d = json.loads((self.home / "api-spend.json").read_text())
        self.assertGreater(d["tokens_in"], 900)
        self.assertGreater(d["tokens_out"], 90)

    def test_refuses_at_the_cap_before_calling_and_the_cap_is_read_each_time(self):
        self.set_cap(1.0)
        p, inner = self.wrap(Stub(1_000_000, 0))  # one call costs $2: over the $1 cap
        p.chat([], None)
        self.assertEqual(inner.calls, 1, "the call that crosses the cap is paid")
        with self.assertRaises(ProviderError) as cm:
            p.chat([], None)
        self.assertIn("monthly cap is reached", str(cm.exception))
        self.assertEqual(inner.calls, 1, "refused before it reached the model")
        self.set_cap(100)  # raised in Settings: applies at once
        p.chat([], None)
        self.assertEqual(inner.calls, 2)

    def test_cap_zero_means_no_calls_at_all(self):
        self.set_cap(0)
        p, inner = self.wrap()
        with self.assertRaises(ProviderError):
            p.chat([], None)
        self.assertEqual(inner.calls, 0)

    def test_an_unreadable_config_means_the_default_cap(self):
        (self.home / "config.toml").write_text("this is [ not toml", encoding="utf-8")
        self.assertEqual(api_monthly_dollars(self.home), 5.0)
        p, inner = self.wrap()
        p.chat([], None)
        self.assertEqual(inner.calls, 1)

    def test_everything_else_passes_through(self):
        p, inner = self.wrap()
        self.assertTrue(p.supports_stream)
        self.assertEqual(p.sampling, {"temperature": 0.2})
        self.assertEqual(p.extra, "extra")
        self.assertEqual(p.set_reasoning("low"), "low")
        with self.assertRaises(AttributeError):
            p._nothing_here
        p.close()
        self.assertTrue(inner.closed)

    def test_a_failed_call_is_not_charged(self):
        inner = Stub()
        inner.chat = mock.Mock(side_effect=ProviderError("down"))
        p, _ = self.wrap(inner)
        with self.assertRaises(ProviderError):
            p.chat([], None)
        self.assertEqual(apispend.month_total(self.home), 0.0)

    def test_make_provider_wraps_only_hosted_claude_entries(self):
        with mock.patch.dict(os.environ, {"TRIGAMI_HOME": str(self.home)}):
            hosted = make_provider(claude())
            local = make_provider(claude(url="http://127.0.0.1:9999"))
            lan = make_provider(claude(url="http://192.168.1.20:8080"))
            other = make_provider(ModelEntry(name="o", base_url="https://api.openai.com/v1", model="gpt"))
        try:
            self.assertIsInstance(hosted, MeteredProvider)
            for p in (local, lan, other):
                self.assertNotIsInstance(p, MeteredProvider)
            self.assertTrue(apispend.is_metered(claude()))
            self.assertFalse(apispend.is_metered(claude(url="http://localhost:1")))
        finally:
            for p in (hosted, local, lan, other):
                p.close()


class PlannerCapTests(Tmp):
    def choose(self):
        reg = {"claude-api": claude()}
        adv = {"job_planner": "api", "planner_model": "claude-api", "planner_model_id": "claude-haiku-5-5"}
        with mock.patch.dict(os.environ, {"TRIGAMI_HOME": str(self.home)}), mock.patch.object(ModelEntry, "api_key", return_value="k"):
            return pl.choose(reg, ModelEntry(name="local", base_url="http://127.0.0.1:1/v1", model="q"), adv,
                             private=False, cloud_allowed=True)

    def test_api_planner_turns_local_when_the_cap_is_reached(self):
        c = self.choose()
        self.assertEqual((c.kind, c.local), ("api", False))
        self.set_cap(0.01)
        apispend.charge(self.home, "claude-sonnet-5-5", 1_000_000, 0)
        c = self.choose()
        self.assertEqual((c.kind, c.local), ("local", True))
        self.assertIn("the monthly Claude API cap is reached", c.why)

    def test_the_planner_price_comes_from_the_usage_table(self):
        with mock.patch.dict(os.environ, {"TRIGAMI_HOME": str(self.home)}):
            self.assertEqual(pl.price_for(claude("claude-haiku-5-5")), (0.10, 0.50))
            table = usage.load_prices(self.home)
            for r in table["models"]:
                if r["id"] == "claude-haiku":
                    r["in"] = 0.25
            usage.save_prices(self.home, table)
            self.assertEqual(pl.price_for(claude("claude-haiku-5-5"))[0], 0.25)


class ConfigTests(Tmp):
    def test_default_range_and_roundtrip(self):
        self.assertEqual(api_monthly_dollars(self.home), 5.0)
        self.assertEqual(save_api_monthly_dollars(12.5, self.home), 12.5)
        self.assertEqual(api_monthly_dollars(self.home), 12.5)
        self.set_cap(0)
        self.assertEqual(api_monthly_dollars(self.home), 0.0)
        for bad in (-1, 1000.01, "5", True, None, float("nan")):
            with self.assertRaises(ConfigError, msg=repr(bad)):
                save_api_monthly_dollars(bad, self.home)

    def test_saving_keeps_the_other_lines_and_puts_the_key_above_any_table(self):
        cfg = self.home / "config.toml"
        cfg.write_text('# mine\nprofile = "safe"\n\n[auto_allow]\nshell = false\n', encoding="utf-8")
        self.set_cap(9)
        text = cfg.read_text(encoding="utf-8")
        self.assertIn("# mine", text)
        self.assertLess(text.index("api_monthly_dollars"), text.index("[auto_allow]"))
        self.set_cap(3)  # replaced, not repeated
        self.assertEqual(cfg.read_text(encoding="utf-8").count("api_monthly_dollars"), 1)
        self.assertEqual(api_monthly_dollars(self.home), 3.0)
        load_settings(self.home / "ws", self.home)  # the global file still loads as policy

    def test_global_only(self):
        (self.home / "config.toml").write_text("api_monthly_dollars = 8\n", encoding="utf-8")
        ws = self.home / "ws"
        ws.mkdir()
        load_settings(ws, self.home)  # fine in the global file
        with self.assertRaises(ConfigError):  # a project policy file may not set it
            Settings.from_dict({"api_monthly_dollars": 99})
        from trigami.config import project_policy_path
        p = project_policy_path(ws, self.home)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("api_monthly_dollars = 99\n", encoding="utf-8")
        with self.assertRaises(ConfigError) as cm:
            load_settings(ws, self.home)
        self.assertIn("api_monthly_dollars", str(cm.exception))
        self.assertEqual(api_monthly_dollars(self.home), 8.0, "the project file did not change the cap")

    def test_a_bad_value_in_the_global_file_is_a_config_error_at_load(self):
        (self.home / "config.toml").write_text("api_monthly_dollars = -3\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_settings(self.home / "ws", self.home)
        self.assertEqual(api_monthly_dollars(self.home), 5.0)


class GuardTests(Tmp):
    def setUp(self):
        super().setUp()
        self.ws = self.home / "ws"
        self.ws.mkdir()
        self.hard = HardDeny.build(self.home)

    def policy(self, brave=True):
        return Policy(self.ws, settings=with_braveheart(Settings()) if brave else Settings(), hard_deny=self.hard)

    def test_braveheart_still_refuses_writes_to_the_total_and_its_lock(self):
        p = self.policy()
        for name in ("api-spend.json", "api-spend.lock", "API-SPEND.JSON", "api-spend.json.bak", "api-spend.json::$DATA"):
            d = p.check("write_file", {"path": str(self.home / name), "content": "{}"})
            self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.spend_cap"), name)

    def test_shell_commands_naming_it_are_refused_under_braveheart(self):
        p = self.policy()
        for cmd in ("del api-spend.json", 'echo {} > "%s"' % (self.home / "api-spend.json"), "rm ~/.trigami/API-SPEND.JSON"):
            d = p.check("shell", {"command": cmd})
            self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.spend_cap"), cmd)
        self.assertTrue(self.hard.mentions_spend_file("cat api-spend.lock"))

    def test_the_same_name_in_the_workspace_is_unaffected(self):
        d = self.policy().check("write_file", {"path": str(self.ws / "api-spend.json"), "content": "x"})
        self.assertNotEqual(d.rule, "braveheart.spend_cap")

    def test_config_toml_under_braveheart_is_protected_by_the_config_file_guard(self):
        """The cap VALUE lives in config.toml: build 33 puts it (and gui.json, worker.json, logs/gui.log) out of reach
        of a tool under Braveheart. A config.toml in a project folder is unaffected."""
        self.assertFalse(self.hard.is_spend_path(self.home / "config.toml"))
        self.assertTrue(self.hard.is_config_path(self.home / "config.toml"))
        d = self.policy().check("write_file", {"path": str(self.home / "config.toml"), "content": "api_monthly_dollars = 999"})
        self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.config_file"))
        d = self.policy().check("shell", {"command": f'echo api_monthly_dollars = 999 >> "{self.home / "config.toml"}"'})
        self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.config_file"))
        self.assertEqual(self.policy().check("shell", {"command": "echo x >> config.toml"}).verdict, "allow")
        self.assertEqual(self.policy(False).check("write_file", {"path": str(self.home / "config.toml"), "content": "x"}).verdict, DENY)


class RoutesTests(GuiCase):
    def setUp(self):
        super().setUp()
        apispend._floor.clear()
        self.addCleanup(apispend._floor.clear)

    def test_get_and_put_the_cap(self):
        s, _h, body = self.c.get("/api/api-spend")
        self.assertEqual(s, 200, body)
        self.assertEqual((body["cap"], body["dollars"]), (5.0, 0.0))
        s, _h, body = self.c.put("/api/api-spend", {"cap": 12.5})
        self.assertEqual((s, body["cap"]), (200, 12.5))
        self.assertEqual(api_monthly_dollars(self.home), 12.5)
        self.assertEqual(self.c.put("/api/api-spend", {"cap": -1})[0], 400)
        self.assertEqual(self.c.put("/api/api-spend", {"cap": "lots"})[0], 400)
        self.assertEqual(self.c.put("/api/api-spend", {})[0], 400)
        self.assertEqual(api_monthly_dollars(self.home), 12.5)

    def test_fallback_and_usage_views_carry_the_month(self):
        apispend.charge(self.home, "claude-sonnet-5-5", 1_000_000, 0)
        s, _h, fb = self.c.get("/api/fallback")
        self.assertEqual(s, 200)
        self.assertAlmostEqual(fb["api_spend"]["dollars"], 2.0)
        s, _h, us = self.c.get("/api/usage?period=month&slice=model")
        self.assertEqual(s, 200)
        self.assertEqual((us["api_spend"]["cap"], round(us["api_spend"]["dollars"], 2)), (5.0, 2.0))


if __name__ == "__main__":
    unittest.main()
