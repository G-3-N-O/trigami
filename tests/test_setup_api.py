"""Setup, My rig and Rig Score through the GUI API, and the terminal commands. Stub model and recorded
hardware only: no real model, no real scan, no download, no port 8080/8081/8090."""

import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock


from .stub_server import OPENAI_PATH, Sse, oa_calls, oa_chunk, oa_text
from .test_setup import FakeProbes, DetectTests, fixture
from .ui_harness import GuiCase, wait_for


class SetupCase(GuiCase):
    def setUp(self):
        super().setUp()
        self.fake_home = self.dir / "userhome"
        self.fake_home.mkdir()
        self.inst.app.setup_probes = FakeProbes(nvidia=fixture("nvidia_smi_devbox.csv"), win_json=fixture("windows_devbox.json"),
                                                wslconfig=fixture("wslconfig_devbox.txt"))
        self.inst.app.setup_detect_home = self.fake_home
        self.inst.app.setup_env, self.inst.app.setup_which = {}, (lambda name: None)  # never look at the real profile or PATH


class SetupApiTests(SetupCase):
    def test_scan_is_cached_and_rescan_is_explicit(self):
        s, _h, body = self.c.get("/api/setup/scan")
        self.assertEqual(s, 200)
        self.assertEqual(len(body["gpus"]), 2)
        self.assertTrue(any("RTX 5060 Ti" in line for line in body["lines"]))
        self.assertTrue((self.home / "hardware.json").is_file())
        calls = []
        self.inst.app.setup_probes.nvidia_csv = lambda: calls.append(1) or fixture("nvidia_smi_devbox.csv")
        self.c.get("/api/setup/scan")
        self.assertEqual(calls, [])
        self.c.post("/api/setup/scan", {})
        self.assertEqual(calls, [1])

    def test_nothing_in_setup_wakes_a_model(self):
        for path in ("/api/rig", "/api/setup/scan", "/api/setup/catalog", "/api/setup/fit?ctx=8192", "/api/setup/engines",
                     "/api/setup/picks", "/api/setup/detect"):
            self.assertEqual(self.c.get(path)[0], 200, path)
        self.c.post("/api/setup/plan", {"model": "qwen3-8b"})
        self.assertEqual(self.chat_requests(), [])
        self.assertEqual([r for r in self.stub.requests], [])  # not even a probe GET

    def test_fit_follows_the_slider(self):
        s, _h, short = self.c.get("/api/setup/fit?ctx=4096")
        s2, _h, longc = self.c.get("/api/setup/fit?ctx=262144")
        self.assertEqual((s, s2), (200, 200))
        key = lambda body, m, q: next(r for r in body["rows"] if r["model"] == m and r["quant"] == q)
        self.assertEqual(key(short, "qwen3.8-flash-next-basalt", "IQ3_S")["fit"], "offload")
        self.assertGreater(key(longc, "qwen3-coder-30b-a3b", "Q4_K_M")["kv_bytes"], key(short, "qwen3-coder-30b-a3b", "Q4_K_M")["kv_bytes"])
        self.assertEqual(key(short, "qwen3.8-flash-next-basalt", "NVFP4")["fit"], "none")
        for bad in ("abc", "10", "99999999999"):
            self.assertEqual(self.c.get(f"/api/setup/fit?ctx={bad}")[0], 400)
        self.assertEqual(self.c.get("/api/setup/fit?kv=weird")[0], 400)

    def test_catalog_engines_picks(self):
        cat = self.c.get("/api/setup/catalog")[2]
        self.assertIn("basalt", [e["id"] for e in cat["engines"]])
        self.assertEqual(cat["custom_errors"], [])
        eng = self.c.get("/api/setup/engines")[2]
        self.assertEqual(eng["recommended"], "basalt")
        picks = self.c.get("/api/setup/picks")[2]
        self.assertTrue(picks["picks"])

    def test_detect_reads_folders_only(self):
        DetectTests().make_home(str(self.fake_home))
        found = self.c.get("/api/setup/detect")[2]
        self.assertEqual({m["name"] for m in found["ollama"]["models"]}, {"qwen3:8b", "hf.co/someone/repo:q4"})
        self.assertNotIn("path", found["lmstudio"]["models"][0])  # full paths are not sent to the page

    def test_plan_shows_source_size_and_license_and_downloads_nothing(self):
        s, _h, plan = self.c.post("/api/setup/plan", {"model": "qwen3.8-flash-next-basalt", "quant": "IQ3_S"})
        self.assertEqual(s, 200)
        self.assertEqual(plan["size_bytes"], 86_900_000_000)
        self.assertTrue(plan["source"]["url"].startswith("https://huggingface.co/jesdga/"))
        self.assertEqual(self.c.post("/api/setup/plan", {"model": "nope"})[0], 400)

    def test_register_needs_confirm_then_writes_with_backup(self):
        pick = {"source": "catalog", "model": "qwen3-8b", "quant": "Q4_K_M", "engine": "ollama"}
        before = self.models.read_text(encoding="utf-8")
        s, _h, prev = self.c.post("/api/setup/register", {"pick": pick})
        self.assertEqual(s, 200)
        self.assertTrue(prev["needs_confirm"])
        self.assertEqual(prev["entry"]["model"], "qwen3:8b")
        self.assertIn("Nothing is downloaded or started", prev["warning"])
        self.assertEqual(self.models.read_text(encoding="utf-8"), before)  # preview wrote nothing
        s, _h, ok = self.c.post("/api/setup/register", {"pick": pick, "confirmed": True})
        self.assertEqual((s, ok["ok"], ok["name"]), (200, True, "qwen3-8b-q4_k_m"))
        names = [e["name"] for e in self.c.get("/api/models")[2]["entries"]]
        self.assertIn("qwen3-8b-q4_k_m", names)
        self.assertEqual(Path(str(self.models) + ".bak").read_text(encoding="utf-8"), before)
        self.assertEqual(self.chat_requests(), [])
        audit = (self.home / "audit.jsonl").read_text(encoding="utf-8")
        self.assertIn("setup_register", audit)
        # the same name again needs an explicit replace
        again = self.c.post("/api/setup/register", {"pick": pick, "confirmed": True})
        self.assertEqual(again[0], 409)
        self.assertTrue(self.c.post("/api/setup/register", {"pick": pick})[2]["exists"])
        self.assertEqual(self.c.post("/api/setup/register", {"pick": pick, "confirmed": True, "replace": True})[0], 200)

    def test_register_existing_ollama_model_and_bad_picks(self):
        DetectTests().make_home(str(self.fake_home))
        s, _h, ok = self.c.post("/api/setup/register", {"pick": {"source": "ollama", "model": "qwen3:8b"}, "confirmed": True})
        self.assertEqual((s, ok["name"]), (200, "qwen3-8b"))
        for bad in ({"source": "ollama", "model": "ghost:1b"}, {"source": "catalog", "model": "x"}, "text", {}):
            self.assertEqual(self.c.post("/api/setup/register", {"pick": bad, "confirmed": True})[0], 400)
        self.assertEqual(self.c.post("/api/setup/register", {"confirmed": True})[0], 400)

    def test_rig_view_names_the_parts(self):
        rig = self.c.get("/api/rig")[2]
        self.assertTrue(rig["configured"])
        self.assertFalse(rig["first_run"])
        self.assertEqual(rig["model"]["name"], "stub")
        self.assertIn("safe profile", rig["harness"]["label"])
        self.assertEqual(rig["labels"]["screen"], "My rig")
        self.assertEqual(rig["labels"]["score_version"], "Score v2 (public suite)")

    def test_auth_required(self):
        from .ui_harness import Client
        anon = Client(self.inst, cookie=False, header=False)
        self.assertEqual(anon.get("/api/rig")[0], 401)
        self.assertEqual(Client(self.inst, header=False).post("/api/setup/register", {})[0], 403)


class FirstRunTests(GuiCase):
    """No models.toml at all: the wizard registers the first model and creates the file."""

    def setUp(self):
        super().setUp()
        self.models.unlink()
        self.inst.stop()
        self.inst = self.start()
        self.c = type(self.c)(self.inst)
        self.inst.app.setup_probes = FakeProbes(nvidia=None, win_json=fixture("windows_devbox.json"))
        self.inst.app.setup_detect_home = self.dir
        self.inst.app.setup_env, self.inst.app.setup_which = {}, (lambda name: None)

    def test_first_run_flag_and_first_registration(self):
        rig = self.c.get("/api/rig")[2]
        self.assertTrue(rig["first_run"])
        self.assertFalse(rig["configured"])
        self.assertFalse(self.models.exists())
        s, _h, ok = self.c.post("/api/setup/register", {"pick": {"source": "catalog", "model": "qwen3-4b", "engine": "ollama"}, "confirmed": True})
        self.assertEqual(s, 200, ok)
        self.assertTrue(self.models.is_file())
        rig = self.c.get("/api/rig")[2]
        self.assertFalse(rig["first_run"])
        self.assertTrue(rig["configured"])


if __name__ == "__main__":
    unittest.main()
