"""Build 69 (Hermes gap item 6): OpenAI-compatible API-key presets and local-server starting points.
No provider is contacted; the key store is in memory."""

import json
import os
import unittest
from unittest import mock

from trigami.providers import keystore
from trigami.providers.presets import CLOUD_NOTICE, LOCAL_SERVERS, PRESETS, preset
from trigami.registry import load_registry
from trigami.ui import mainmodel

from . import MemoryKeyStore
from .test_build69_models import SECRET, MainModelCase

NEW_IDS = ["openrouter-api", "gemini-api", "mistral-api", "deepseek-api", "groq-api", "xai-api", "qwen-api"]


class DataTests(unittest.TestCase):
    def test_each_new_preset_is_a_capped_cloud_api_key_preset(self):
        for pid in NEW_IDS:
            p = preset(pid)
            self.assertIsNotNone(p, pid)
            e = p["entry"]
            self.assertEqual(p["kind"], "api")
            self.assertEqual(p["notice"], CLOUD_NOTICE)
            self.assertEqual(e["protocol"], "openai")
            self.assertTrue(e["base_url"].startswith("https://"))
            self.assertEqual(e["api_key_env"], p["env"])
            self.assertTrue(e["hosted"])
            self.assertTrue(e["model"])
            self.assertTrue(p["steps"][0].startswith("1. ") and p["steps"][1].startswith("2. "))
            self.assertTrue(keystore.host_allowed(p["env"], e["base_url"]), pid)

    def test_ids_envs_and_entry_names_are_unique(self):
        for k in ("id", "env", "entry_name"):
            vals = [p[k] for p in PRESETS if k in p]
            self.assertEqual(len(vals), len(set(vals)), k)

    def test_a_key_goes_only_to_its_own_host(self):
        self.assertFalse(keystore.host_allowed("GROQ_API_KEY", "https://api.x.ai/v1"))
        self.assertFalse(keystore.host_allowed("XAI_API_KEY", "https://evil.example/v1"))
        self.assertFalse(keystore.host_allowed("DASHSCOPE_API_KEY", "https://ap-southeast-1.maas.aliyuncs.com/v1"))
        self.assertFalse(keystore.host_allowed("DASHSCOPE_API_KEY", "https://x.ap-southeast-1.maas.aliyuncs.com.evil.io/v1"))
        self.assertTrue(keystore.host_allowed("DASHSCOPE_API_KEY",
                                              "https://ws1.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"))
        self.assertTrue(keystore.host_allowed("ANTHROPIC_API_KEY", "https://api.anthropic.com"))

    def test_qwen_has_a_model_id_and_no_secret(self):
        e = preset("qwen-api")["entry"]
        self.assertEqual(e["model"], "qwen4-max")  # shown in Alibaba's current docs (2026-11-15)
        self.assertNotIn(SECRET, json.dumps(PRESETS))

    def test_local_servers_have_no_key(self):
        self.assertEqual({s["id"] for s in LOCAL_SERVERS}, {"lmstudio-server", "vllm-server"})
        for s in LOCAL_SERVERS:
            self.assertNotIn("api_key_env", s["entry"])
            self.assertTrue(s["entry"]["base_url"].startswith("http://127.0.0.1:"))


class SetupTests(MainModelCase):
    def setUp(self):
        super().setUp()
        for p in PRESETS:
            if p["kind"] == "api":
                os.environ.pop(p["env"], None)

    def test_setup_needs_a_key_first(self):
        s, _h, body = self.c.post("/api/fallback/setup/groq-api", {})
        self.assertEqual(s, 400, body)
        self.assertNotIn("groq-api", load_registry(self.models))

    def test_the_view_shows_the_notice_and_off_until_a_key(self):
        s, _h, body = self.c.get("/api/fallback")
        self.assertEqual(s, 200)
        by = {p["id"]: p for p in body["presets"]}
        for pid in NEW_IDS:
            self.assertEqual(by[pid]["notice"], CLOUD_NOTICE)
            self.assertFalse(by[pid]["added"])
            self.assertFalse(by[pid]["key_saved"])

    def test_setup_adds_a_fallback_only_entry_registry_loads_with_cap_and_keeps_main(self):
        for pid in NEW_IDS:
            env = preset(pid)["env"]
            self.assertEqual(self.c.put(f"/api/fallback/keys/{env}", {"key": SECRET})[0], 200)
            s, _h, body = self.c.post(f"/api/fallback/setup/{pid}", {})
            self.assertEqual(s, 200, body)
            self.assertEqual(body["config"]["model"], pid)
            self.assertEqual(body["config"]["daily_cap"], 30)
            self.assertEqual(body["config"]["mode"], "ask")
            self.assertEqual(self.state()["model"], "stub")
        reg = load_registry(self.models)  # 1.12.3's key set: no unknown keys
        for pid in NEW_IDS:
            self.assertIn(pid, reg)
            self.assertIn(pid, mainmodel.marked(self.inst.app.config))
            self.assertEqual(reg[pid].api_key(), SECRET)
        names = [m["name"] for m in self.state()["models"]]
        self.assertFalse(set(NEW_IDS) & set(names))

    def test_adding_as_an_ordinary_preset_with_no_main_does_not_make_it_main(self):
        self.inst.app.model = None
        self.c.put("/api/fallback/keys/MISTRAL_API_KEY", {"key": SECRET})
        s, _h, body = self.c.post("/api/fallback/presets/mistral-api", {})
        self.assertEqual(s, 200, body)
        self.assertIsNone(self.inst.app.model)
        self.assertIn("mistral-api", mainmodel.marked(self.inst.app.config))

    def test_a_stored_key_is_not_sent_to_a_changed_address(self):
        self.c.put("/api/fallback/keys/XAI_API_KEY", {"key": SECRET})
        self.c.post("/api/fallback/setup/xai-api", {})
        e = load_registry(self.models)["xai-api"]
        e = type(e)(**{**e.__dict__, "base_url": "https://evil.example/v1"})
        self.assertEqual(e.api_key(), "")

    def test_a_pasted_key_is_accepted_only_for_known_variables(self):
        s, _h, _b = self.c.put("/api/fallback/keys/NOT_A_PRESET_KEY", {"key": SECRET})
        self.assertEqual(s, 400)


if __name__ == "__main__":
    unittest.main()
