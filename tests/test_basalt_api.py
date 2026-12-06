"""The Basalt setup and Recommended models through the GUI API (build 38a). Recorded hardware, fake deps and a fake
fetcher: no real scan, no network, no engine, no port 8090."""

import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path

from trigami.setup import basalt_setup as B

from .test_basalt_setup import FakeDeps, FakeFetcher
from .test_setup import FakeProbes, fixture
from .test_setup_api import SetupCase
from trigami.setup import catalog as _catalog


class BasaltApiCase(SetupCase):
    def setUp(self):
        super().setUp()
        self.deps_dir = self.dir / "deps"
        self.deps_dir.mkdir()
        root = self.dir / "Basalt"
        for rel in ("bin", "serve", "data/profiles"):
            (root / rel).mkdir(parents=True)
        (root / "serve" / "server.py").write_text("x")
        (root / "requirements.txt").write_text("numpy==1\n")
        (root / "bin" / "basalt.exe").write_bytes(b"\x00" + str(root).replace("\\", "/").encode() + b"\x00")
        self.root = root
        deps = FakeDeps(self.deps_dir, FakeFetcher(b""), cuda_dir="C:\\cuda")
        deps.env["PATH"] = "C:\\cuda"
        self.inst.app.basalt_deps = deps
        self.inst.app.basalt_cuda_manifest = {}
        self.deps = deps


class BasaltApiTests(BasaltApiCase):
    def test_status_on_a_fitting_pc(self):
        s, _h, body = self.c.get("/api/basalt?basalt_dir=" + str(self.root).replace("\\", "%5C"))
        self.assertEqual(s, 200)
        self.assertTrue(body["plan"]["ok"], body["plan"]["problems"])
        self.assertEqual(body["plan"]["engine"]["kind"], "local")
        self.assertEqual(body["progress"]["state"], "idle")
        self.assertFalse(body["running"])

    def test_status_reads_only(self):
        self.c.get("/api/basalt")
        self.assertEqual(self.deps.streams, [])
        self.assertEqual(self.chat_requests(), [])

    def test_start_needs_a_confirm_that_shows_the_licenses(self):
        s, _h, body = self.c.post("/api/basalt/start", {"basalt_dir": str(self.root)})
        self.assertEqual(s, 200, body)
        self.assertTrue(body["needs_confirm"])
        self.assertTrue(any("Qwen Community License" in t for t in body["licenses"]))
        self.assertTrue(any("NVIDIA" in t for t in body["licenses"]))
        self.assertEqual(self.deps.streams, [])  # nothing ran

    def test_start_refused_when_the_pc_does_not_fit(self):
        self.inst.app.setup_probes = FakeProbes(nvidia=None, win_json=fixture("windows_testbox2.json"))
        self.c.post("/api/setup/scan", {})
        s, _h, body = self.c.post("/api/basalt/start", {"confirmed": True})
        self.assertEqual(s, 400)
        self.assertIn("cannot run Basalt", json.dumps(body))
        s, _h, st = self.c.get("/api/basalt")
        self.assertFalse(st["plan"]["ok"])

    def test_recommended_endpoint_marks_this_pcs_tier(self):
        s, _h, body = self.c.get("/api/setup/recommended")
        self.assertEqual(s, 200)
        self.assertEqual(body["pc_tier"], "16gb")  # the recorded PC has two 16 GB cards
        self.assertTrue(body["basalt_fits"])
        self.assertTrue(all(m["provisional"] for m in body["models"]))

    def test_the_editor_cannot_set_wake_fields_but_keeps_them_on_save(self):
        s, _h, _b = self.c.put("/api/models/evil", {"protocol": "openai", "base_url": "http://127.0.0.1:1/v1", "wake_start": ["calc.exe"]})
        self.assertEqual(s, 400)
        reg = self.registry_file()
        name, entry = B.build_registry_entry(B.PACKS[1], 8091, Path("C:/u/run-basalt.ps1"), _catalog.load_catalog(None))
        B.register_entry(reg, name, entry)
        s, _h, body = self.c.get("/api/models")
        self.assertIn(name, [e["name"] for e in body["entries"]])
        edited = {k: v for k, v in entry.items() if not k.startswith("wake_")}
        edited["timeout"] = 700
        s, _h, _b = self.c.put("/api/models/" + name, edited)
        self.assertEqual(s, 200)
        from trigami.registry import load_registry
        e = load_registry(reg)[name]
        self.assertEqual(e.timeout, 700)
        self.assertTrue(e.wake_start)

    def registry_file(self):
        p = self.inst.app.registry_path()
        return Path(p) if p else Path(self.inst.app.models_arg)

    def test_run_through_the_api_with_a_tiny_pack(self):
        body = b"model" * 200
        pack = {"id": "3bit", "bits": 3, "quant": "IQ3_S", "name": "tiny", "file": "m.basalt", "size": len(body),
                "sha256": hashlib.sha256(body).hexdigest()}
        self.deps._fetcher = FakeFetcher(body)
        old = B.PACKS
        B.PACKS = (pack,)
        try:
            s, _h, st = self.c.get(f"/api/basalt?basalt_dir={self.root}&target={self.dir / 'big'}".replace("\\", "%5C"))
            self.assertTrue(st["plan"]["ok"], st["plan"]["problems"])
            plan = st["plan"]
            self.assertEqual(plan["pack"]["file"], "m.basalt")
            # the plan's own small folder is the fake LOCALAPPDATA, so nothing lands in the real profile
            self.assertTrue(plan["small_dir"].startswith(str(self.deps_dir)))
            s, _h, r = self.c.post("/api/basalt/start", {"basalt_dir": str(self.root), "target": str(self.dir / "big"), "confirmed": True})
            self.assertEqual(s, 200, r)
            for _ in range(100):
                s, _h, st = self.c.get("/api/basalt")
                if not st["running"]:
                    break
                time.sleep(0.05)
            self.assertEqual(st["progress"]["state"], "done", st["progress"])
            self.assertEqual((self.dir / "big" / "models" / "m.basalt").read_bytes(), body)
            self.assertEqual(st["model_name"], "qwen3.8-flash-next-3bit")
        finally:
            B.PACKS = old
        s, _h, models = self.c.get("/api/models")
        self.assertIn("qwen3.8-flash-next-3bit", [e["name"] for e in models["entries"]])

    def test_light_status_and_full_status(self):
        s, _h, light = self.c.get("/api/basalt")
        self.assertTrue(light["plan"]["light"])
        self.assertTrue(light["plan"]["python"]["deferred"])
        s, _h, full = self.c.get("/api/basalt?full=1&basalt_dir=" + str(self.root).replace("\\", "%5C"))
        self.assertFalse(full["plan"]["light"])
        self.assertEqual(full["plan"]["python"]["found"]["version"], "3.12.1")
        s, _h, prog = self.c.get("/api/basalt?progress=1")
        self.assertEqual(set(prog), {"progress", "running"})

    def test_a_broken_models_file_is_refused_before_any_download(self):
        self.registry_file().write_text("not toml [[[")
        s, _h, body = self.c.post("/api/basalt/start", {"basalt_dir": str(self.root), "confirmed": True})
        self.assertEqual(s, 400)
        self.assertIn("models file has a problem", json.dumps(body))
        self.assertEqual(self.deps.streams, [])

    def test_cancel_when_nothing_runs(self):
        s, _h, body = self.c.post("/api/basalt/cancel", {})
        self.assertEqual((s, body["running"]), (200, False))


class StartLockTests(unittest.TestCase):
    def test_two_simultaneous_starts_never_overlap(self):
        import threading
        from unittest import mock
        from trigami.ui import setup_api
        inside, worst, lock = [0], [0], threading.Lock()

        def slow(app, req, body):
            with lock:
                inside[0] += 1
                worst[0] = max(worst[0], inside[0])
            time.sleep(0.05)
            with lock:
                inside[0] -= 1
            return 200, {}

        with mock.patch.object(setup_api, "_post_basalt_start", slow):
            ts = [threading.Thread(target=setup_api.post_basalt_start, args=(None, None, {})) for _ in range(4)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        self.assertEqual(worst[0], 1)


if __name__ == "__main__":
    unittest.main()
