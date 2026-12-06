"""One-click Basalt setup (build 38a): detection verdicts from fixtures, pack choice, the config, free port, the
resumable downloader (fake fetcher, no network), the registry entry, wake on demand (no real processes), the
recommended models list, and the GUI API. Nothing here touches the real machine."""

import hashlib
import json
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

from trigami.providers import waking
from trigami.registry import RegistryError, load_registry
from trigami.setup import basalt_setup as B
from trigami.setup import catalog as C
from trigami.setup import fit as F
from trigami.setup import recommended as R
from trigami.share.wake import Wake, WakeError
from trigami.ui.store import ApiError, clean_entry, dump_registry, write_registry

from .test_setup import FakeProbes, fixture, devbox, synthetic

GIB = 2 ** 30
CAT = C.load_catalog(None)


def blackwell(vram=(32,), ram=64, driver="581.42", cc=12.0, name="NVIDIA GeForce RTX 5090", disks=None):
    sc = synthetic(vram_gib=vram, ram_gib=ram, name=name, cc=cc)
    for g in sc["gpus"]:
        g["driver"] = driver
    if disks:
        sc["disks"] = disks
    return sc


class FakeResp:
    def __init__(self, status, data, drop_after=None):
        self.status, self._data, self._drop = status, data, drop_after
        self.closed = False

    def iter_bytes(self, chunk=1 << 20):
        data = self._data
        for i in range(0, len(data), 7):
            if self._drop is not None and i >= self._drop:
                raise ConnectionError("dropped")
            yield data[i:i + 7]

    def close(self):
        self.closed = True


class FakeFetcher:
    """A server holding one body. `ranged=False` ignores Range (answers 200 with everything)."""

    def __init__(self, body, ranged=True, drops=(), status=None):
        self.body, self.ranged, self.drops, self.forced = body, ranged, list(drops), status
        self.calls = []

    def open(self, url, start=0):
        self.calls.append((url, start))
        if self.forced:
            return FakeResp(self.forced, b"")
        drop = self.drops.pop(0) if self.drops else None
        if start and self.ranged:
            return FakeResp(206, self.body[start:], drop)
        return FakeResp(200, self.body, drop)

    def get_text(self, url, limit=0):
        return "{}"


class DetectionTests(unittest.TestCase):
    def test_no_gpu(self):
        v = B.assess(synthetic(vram_gib=(), ram_gib=64), CAT)
        self.assertFalse(v["ok"])
        self.assertIn("No NVIDIA graphics card", " ".join(v["reasons"]))
        self.assertIn("Ollama or LM Studio", v["headline"])
        self.assertIn("Help page", v["alternatives"])
        self.assertNotIn("docs/", v["alternatives"])

    def test_not_blackwell(self):
        v = B.assess(blackwell(vram=(24,), cc=8.9, name="NVIDIA GeForce RTX 4090"), CAT)
        self.assertFalse(v["ok"])
        self.assertIn("RTX 50-series", " ".join(v["reasons"]))

    def test_datacenter_blackwell_is_not_consumer(self):
        # compute capability 10.0 is B200 / GB200: matched by the number, never by a card name
        v = B.assess(blackwell(vram=(180,), ram=512, cc=10.0, name="NVIDIA B200"), CAT)
        self.assertFalse(v["ok"])
        # and a consumer card is recognized by its number even when the name is unfamiliar
        self.assertTrue(B.blackwell_cards(blackwell(cc=12.0, name="NVIDIA Something New")))

    def test_blackwell_32gb_with_64gb_ram_fits_with_a_pack(self):
        v = B.assess(blackwell(vram=(32,), ram=64), CAT)
        self.assertTrue(v["ok"], v["reasons"])
        self.assertEqual(v["verdict"], "fits")
        self.assertIn(v["pack"]["id"], ("3bit", "4bit"))
        self.assertEqual(v["driver"], "581.42")

    def test_two_cards_like_devbox(self):
        sc = devbox()
        for g in sc["gpus"]:
            g["driver"] = "621.01"
        v = B.assess(sc, CAT)
        self.assertTrue(v["ok"], v["reasons"])
        self.assertEqual(len(v["cards"]), 2)
        self.assertEqual(B.gpu_arg(B.blackwell_cards(sc)), "0,1")

    def test_old_driver(self):
        v = B.assess(blackwell(driver="572.83"), CAT)
        self.assertFalse(v["ok"])
        self.assertIn("too old for CUDA 13", " ".join(v["reasons"]))

    def test_driver_compare_is_numeric(self):
        self.assertGreater(B.driver_tuple("1000.5"), B.driver_tuple("580.1"))
        self.assertLess(B.driver_tuple("99.9"), B.MIN_DRIVER)
        self.assertEqual(B.driver_tuple("[N/A]"), ())

    def test_too_little_memory(self):
        v = B.assess(blackwell(vram=(16,), ram=16), CAT)
        self.assertFalse(v["ok"])
        self.assertIn("Ollama", v["headline"])

    def test_not_windows(self):
        sc = blackwell()
        sc["os"]["system"] = "linux"
        self.assertFalse(B.assess(sc, CAT)["ok"])

    def test_missing_vc_runtime_is_a_note(self):
        v = B.assess(blackwell(), CAT, vc_runtime=False)
        self.assertTrue(v["ok"])
        self.assertTrue(any("Visual C++" in n for n in v["notes"]))

    def test_testbox2_fixture_has_no_nvidia_card(self):
        # Captured from a Windows test PC (Hyper-V VM, no GPU) on 2026-11-03: no nvidia-smi, a Hyper-V video adapter only.
        sc = __import__("trigami.setup.scan", fromlist=["scan_hardware"]).scan_hardware(
            FakeProbes(nvidia=None, win_json=fixture("windows_testbox2.json"), ram={"ram_total": 8 * GIB, "ram_free": 4 * GIB},
                       drives=["C:\\"], usage={"C:\\": (100 * GIB, 50 * GIB)}), now=1.0)
        v = B.assess(sc, CAT)
        self.assertFalse(v["ok"])
        self.assertIn("No NVIDIA graphics card", v["reasons"][0])
        self.assertIn("Ollama or LM Studio", v["headline"])


class PackAndFitTests(unittest.TestCase):
    def test_four_bit_when_memory_allows(self):
        pack, res, _ = B.choose_pack(blackwell(vram=(32, 32), ram=128), CAT)
        self.assertEqual(pack["id"], "4bit")
        self.assertIn(res["fit"], ("gpu", "offload"))

    def test_three_bit_when_the_four_bit_does_not_fit(self):
        pack, _res, notes = B.choose_pack(blackwell(vram=(16, 16), ram=64), CAT)
        self.assertEqual(pack["id"], "3bit")
        self.assertTrue(any("3-bit" in n for n in notes))

    def test_pack_constants_match_the_published_files(self):
        sizes = {p["id"]: (p["size"], p["sha256"]) for p in B.PACKS}
        self.assertEqual(sizes["4bit"][0], 131_681_979_197)
        self.assertEqual(sizes["3bit"][1], "a09867acc927928509baca0d6ef046fae176cb7af87b9b82a8d1e3c6775ff10a")
        for p in B.PACKS:
            self.assertTrue(C.find_quant(C.find_model(CAT, B.CATALOG_MODEL), p["quant"]))

    def test_native_windows_skips_the_wsl_rule_and_default_is_unchanged(self):
        sc = blackwell(vram=(32, 32), ram=128)
        sc["wsl"] = {"available": False, "installed": False}
        m = C.find_model(CAT, B.CATALOG_MODEL)
        q = C.find_quant(m, "IQ3_S")
        self.assertEqual(F.evaluate(m, q, sc, 32768)["fit"], "unsupported")  # as before: WSL2 is required in that mode
        self.assertIn(F.evaluate(m, q, sc, 32768, native_windows=True)["fit"], ("gpu", "offload"))

    def test_drive_pick_prefers_ssd_over_a_bigger_hdd(self):
        disks = [{"drive": "C:", "total": 1000 * GIB, "free": 500 * GIB, "kind": "ssd"},
                 {"drive": "D:", "total": 1000 * GIB, "free": 900 * GIB, "kind": "hdd"}]
        self.assertEqual(B.pick_drive({"disks": disks}, 150 * GIB)["drive"], "C:")
        self.assertEqual(B.pick_drive({"disks": disks}, 600 * GIB)["drive"], "D:")
        self.assertIsNone(B.pick_drive({"disks": disks}, 950 * GIB))

    def test_free_port_skips_busy_ones(self):
        self.assertEqual(B.free_port(8090, lambda p: p not in (8090, 8091)), 8092)
        self.assertEqual(B.free_port(8090, lambda p: True), 8090)
        with self.assertRaises(B.SetupError):
            B.free_port(8090, lambda p: False, limit=5)


class ConfigTests(unittest.TestCase):
    def test_config_has_no_personal_keys_or_paths(self):
        cfg = B.build_config(Path("E:/Trigami/Basalt/models/x.basalt"), 8091, "0,1")
        text = json.dumps(cfg)
        for bad in ("control-vector", "cvec", "D:/", "D:\\\\", "adapt-every"):
            self.assertNotIn(bad, text)
        s, e = cfg["server"], cfg["engine"]
        self.assertEqual((s["host"], s["port"], s["gpu"], s["alias"], s["reasoning-budget-tokens"]),
                         ("127.0.0.1", 8091, "0,1", "qwen3.8-flash-next", 8192))
        self.assertEqual((e["max-context"], e["kv"], e["expert-cache"], e["prefill"], e["resident-experts"]),
                         (65536, "int8", "auto", "auto", True))
        self.assertEqual(s["model"], "E:/Trigami/Basalt/models/x.basalt")

    def test_run_script(self):
        script = B.build_run_script(basalt_dir=Path("C:/Basalt"), config=Path("C:/u/cfg.json"), python=Path("C:/u/venv/Scripts/python.exe"),
                                    cuda_dir="C:/u/cuda", log=Path("C:/u/logs/serve.log"))
        self.assertIn("--python", script)
        self.assertIn("CUDA_DEVICE_ORDER", script)
        self.assertIn("C:\\u\\cuda", script.replace("/", "\\"))
        self.assertNotIn("D:", script)

    def test_registry_entry_loads_and_has_the_wake_fields(self):
        name, entry = B.build_registry_entry(B.PACKS[1], 8091, Path("C:/u/run-basalt.ps1"), CAT, env={"SystemRoot": "C:\\Windows"})
        self.assertEqual(name, "qwen3.8-flash-next-3bit")
        self.assertEqual((entry["constrain"], entry["reasoning"], entry["model"], entry["probe"]), ("always", "budget_tokens", "qwen3.8-flash-next", False))
        self.assertEqual(entry["base_url"], "http://127.0.0.1:8091/v1")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "models.toml"
            write_registry(p, {"models": {name: entry}})
            reg = load_registry(p)
        e = reg[name]
        self.assertEqual(e.constrain, "always")
        self.assertEqual(e.reasoning, "budget_tokens")
        self.assertEqual(e.wake_idle_minutes, 10)
        self.assertEqual(e.wake_start[-1].replace("\\", "/"), "C:/u/run-basalt.ps1")
        self.assertIn("-File", e.wake_start)
        self.assertIn("wake_start = [", B.toml_snippet(name, entry))

    def test_wake_start_only_for_a_local_server_and_not_from_the_editor(self):
        with self.assertRaises(RegistryError):
            with tempfile.TemporaryDirectory() as td:
                p = Path(td) / "models.toml"
                p.write_text('[models.x]\nprotocol = "openai"\nbase_url = "http://10.0.0.5:8090/v1"\nwake_start = ["calc.exe"]\n')
                load_registry(p)
        with self.assertRaises(ApiError):
            clean_entry({"base_url": "http://127.0.0.1:1/v1", "wake_start": ["calc.exe"]})


class EngineManifestTests(unittest.TestCase):
    def test_bundled_manifest_is_empty_today(self):
        m = B.load_engine_manifest()
        self.assertEqual(m["files"], [])

    def test_validation(self):
        ok = {"manifest_version": 1, "files": [{"path": "bin/basalt.exe", "url": "https://x.test/a", "sha256": "a" * 64, "size": 5}]}
        self.assertEqual(B.load_engine_manifest(json.dumps(ok))["files"][0]["path"], "bin/basalt.exe")
        for bad in ({"manifest_version": 1, "files": [{"path": "../x", "url": "https://x.test/a", "sha256": "a" * 64, "size": 5}]},
                    {"manifest_version": 1, "files": [{"path": "a", "url": "http://x.test/a", "sha256": "a" * 64, "size": 5}]},
                    {"manifest_version": 1, "files": [{"path": "a", "url": "https://x.test/a", "sha256": "zz", "size": 5}]},
                    {"manifest_version": 2, "files": []}):
            with self.assertRaises(B.SetupError):
                B.load_engine_manifest(json.dumps(bad))


class LocalDirTests(unittest.TestCase):
    def make(self, td, baked=True):
        root = Path(td) / "Basalt"
        for rel in ("bin", "serve", "data/profiles"):
            (root / rel).mkdir(parents=True)
        (root / "serve" / "server.py").write_text("x")
        (root / "requirements.txt").write_text("numpy==1\n")
        fwd = str(root).replace("\\", "/")
        (root / "bin" / "basalt.exe").write_bytes(b"MZ\x00" + (fwd.encode() if baked else b"C:/Elsewhere") + b"\x00rest")
        return root

    def test_good_folder(self):
        with tempfile.TemporaryDirectory() as td:
            r = B.check_basalt_dir(self.make(td))
            self.assertTrue(r["ok"], r["problems"])

    def test_moved_build_is_reported(self):
        with tempfile.TemporaryDirectory() as td:
            r = B.check_basalt_dir(self.make(td, baked=False))
            self.assertFalse(r["ok"])
            self.assertIn("built in a different folder", r["problems"][0])

    def test_missing_pieces(self):
        with tempfile.TemporaryDirectory() as td:
            r = B.check_basalt_dir(td)
            self.assertFalse(r["ok"])
            self.assertTrue(any("basalt.exe" in p for p in r["problems"]))
        self.assertFalse(B.check_basalt_dir(None)["ok"])


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.dir = Path(self.td.name)
        self.body = bytes(range(256)) * 40
        self.sha = hashlib.sha256(self.body).hexdigest()
        self.nosleep = lambda s: None

    def tearDown(self):
        self.td.cleanup()

    def dl(self, fetcher, **kw):
        return B.download_file("https://x.test/f", self.dir / "m" / "f.bin", size=len(self.body), sha256=self.sha,
                               fetcher=fetcher, sleep=self.nosleep, free_bytes=lambda p: 10 ** 12, **kw)

    def test_plain_download(self):
        prog = B.Progress()
        out = self.dl(FakeFetcher(self.body), progress=prog)
        self.assertEqual(out.read_bytes(), self.body)
        self.assertFalse((self.dir / "m" / "f.bin.part").exists())
        self.assertEqual(prog.snapshot()["done"], len(self.body))

    def test_resume_from_a_part_with_a_range_request(self):
        part = self.dir / "m" / "f.bin.part"
        part.parent.mkdir()
        part.write_bytes(self.body[:3000])
        prog = B.Progress()
        f = FakeFetcher(self.body)
        self.dl(f, progress=prog)
        self.assertEqual(f.calls, [("https://x.test/f", 3000)])
        self.assertEqual((self.dir / "m" / "f.bin").read_bytes(), self.body)

    def test_resume_says_it_is_checking_the_part(self):
        part = self.dir / "m" / "f.bin.part"
        part.parent.mkdir()
        part.write_bytes(self.body[:100])
        texts = []

        class P(B.Progress):
            def set(self, **kw):
                if "text" in kw:
                    texts.append(kw["text"])
                super().set(**kw)
        self.dl(FakeFetcher(self.body), progress=P())
        self.assertTrue(any("Checking the part of" in t for t in texts), texts)

    def test_server_that_ignores_range_restarts_cleanly(self):
        part = self.dir / "m" / "f.bin.part"
        part.parent.mkdir()
        part.write_bytes(self.body[:500])
        self.dl(FakeFetcher(self.body, ranged=False))
        self.assertEqual((self.dir / "m" / "f.bin").read_bytes(), self.body)

    def test_dropped_connection_is_retried_and_resumed(self):
        f = FakeFetcher(self.body, drops=[2000, 4000])
        self.dl(f)
        self.assertEqual((self.dir / "m" / "f.bin").read_bytes(), self.body)
        self.assertEqual(len(f.calls), 3)
        self.assertGreater(f.calls[1][1], 0)

    def test_many_recovered_drops_never_exhaust_the_retries(self):
        f = FakeFetcher(self.body, drops=[600] * 12)
        self.dl(f, retries=3)
        self.assertEqual((self.dir / "m" / "f.bin").read_bytes(), self.body)
        self.assertGreater(len(f.calls), 10)

    def test_gives_up_after_the_retries_and_keeps_the_part(self):
        part = self.dir / "m" / "f.bin.part"
        part.parent.mkdir()
        part.write_bytes(self.body[:100])
        f = FakeFetcher(self.body, drops=[0] * 20)  # every attempt drops before any byte arrives
        with self.assertRaises(B.SetupError):
            self.dl(f, retries=2)
        self.assertEqual(len(f.calls), 3)
        self.assertTrue((self.dir / "m" / "f.bin.part").exists())

    def test_hash_mismatch_deletes_the_part(self):
        bad = bytearray(self.body)
        bad[10] ^= 1
        with self.assertRaises(B.HashMismatch):
            self.dl(FakeFetcher(bytes(bad)))
        self.assertFalse((self.dir / "m" / "f.bin.part").exists())
        self.assertFalse((self.dir / "m" / "f.bin").exists())

    def test_cancel_keeps_the_part_and_a_second_run_finishes(self):
        cancel = threading.Event()
        seen = []

        class P(B.Progress):
            def bytes_done(self, done, total):
                super().bytes_done(done, total)
                seen.append(done)
                if done > 2000:
                    cancel.set()
        with self.assertRaises(B.Canceled):
            self.dl(FakeFetcher(self.body), progress=P(), cancel=cancel)
        part = self.dir / "m" / "f.bin.part"
        self.assertTrue(part.exists())
        self.assertLess(part.stat().st_size, len(self.body))
        self.dl(FakeFetcher(self.body))
        self.assertEqual((self.dir / "m" / "f.bin").read_bytes(), self.body)

    def test_not_enough_space_is_refused_before_downloading(self):
        f = FakeFetcher(self.body)
        with self.assertRaises(B.SetupError) as cm:
            B.download_file("https://x.test/f", self.dir / "f.bin", size=len(self.body), sha256=self.sha, fetcher=f,
                            free_bytes=lambda p: 100)
        self.assertIn("Not enough free space", str(cm.exception))
        self.assertEqual(f.calls, [])

    def test_a_finished_verified_file_is_not_fetched_again(self):
        self.dl(FakeFetcher(self.body))
        f = FakeFetcher(self.body)
        self.dl(f)
        self.assertEqual(f.calls, [])

    def test_refusal_is_not_retried(self):
        f = FakeFetcher(self.body, status=404)
        with self.assertRaises(B.SetupError):
            self.dl(f)
        self.assertEqual(len(f.calls), 1)

    def test_cuda_extract_takes_only_the_named_dlls(self):
        z = self.dir / "a.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("pkg/bin/x64/cublas64_13.dll", b"A")
            zf.writestr("pkg/bin/x64/cublasLt64_13.dll", b"B")
            zf.writestr("pkg/bin/x64/other.dll", b"C")
            zf.writestr("../evil.dll", b"D")
        out = self.dir / "cuda"
        B.extract_dlls(z, out, ["cublas64_13.dll", "cublasLt64_13.dll"])
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["cublas64_13.dll", "cublasLt64_13.dll"])
        with self.assertRaises(B.SetupError):
            B.extract_dlls(z, out, ["nothere.dll"])

    def test_cuda_plan_from_the_nvidia_manifest(self):
        win = lambda n: {"version": "1", "license_path": f"{n}/LICENSE.txt", "windows-x86_64": {
            "relative_path": f"{n}/windows-x86_64/{n}.zip", "sha256": "ab" * 32, "size": "123"}}
        items = B.plan_cuda_download({"cuda_cudart": win("cuda_cudart"), "libcublas": win("libcublas")})
        self.assertEqual([i["component"] for i in items], ["cuda_cudart", "libcublas"])
        self.assertTrue(items[1]["url"].startswith("https://developer.download.nvidia.com/compute/cuda/redist/libcublas/"))
        with self.assertRaises(B.SetupError):
            B.plan_cuda_download({"cuda_cudart": win("cuda_cudart")})

    def test_find_cuda_dir(self):
        have = {"C:\\c\\cublas64_13.dll", "C:\\c\\cublasLt64_13.dll"}
        isfile = lambda p: p in have
        self.assertEqual(B.find_cuda_dir({"PATH": "C:\\x;C:\\c"}, isfile=isfile), "C:\\c")
        self.assertEqual(B.find_cuda_dir({"PATH": "", "CUDA_PATH": "C:\\nowhere"}, isfile=isfile), None)


class FakeDeps(B.Deps):
    def __init__(self, td, fetcher, cuda_dir="C:\\cuda"):
        super().__init__(env={"LOCALAPPDATA": str(td), "PATH": "", "SystemRoot": "C:\\Windows"})
        self._fetcher, self.cuda_dir = fetcher, cuda_dir
        self.streams = []

    def run_text(self, argv, timeout=20.0):
        if argv[0] == "py":
            return " -V:3.12 *   C:\\Python312\\python.exe\n -V:3.9    C:\\Python39\\python.exe\n"
        if "C:\\Python312" in argv[0]:
            return "3.12.1\n"
        if "C:\\Python39" in argv[0]:
            return "3.9.0\n"
        if "WindowsApps" in argv[0]:
            return "3.13.0\n"
        return None

    def registry_pythons(self):
        return ["C:\\Users\\u\\AppData\\Local\\Microsoft\\WindowsApps\\python.exe"]

    def path_pythons(self):
        return []

    def run_stream(self, argv, on_line, cancel, cwd=None):
        self.streams.append(argv)
        if "venv" in argv:
            v = Path(argv[-1]) / "Scripts"
            v.mkdir(parents=True)
            (v / "python.exe").write_bytes(b"")
        on_line("ok")
        return 0

    def fetcher(self):
        return self._fetcher

    def free_port(self, start=8090):
        return B.free_port(start, lambda p: p != 8090)

    def vc_runtime(self):
        return True

    def disk_free(self, path):
        return 10 ** 13

    def isfile(self, p):
        return p.startswith(self.cuda_dir)


class PlanAndRunTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.dir = Path(self.td.name)
        root = self.dir / "Basalt"
        for rel in ("bin", "serve", "data/profiles"):
            (root / rel).mkdir(parents=True)
        (root / "serve" / "server.py").write_text("x")
        (root / "requirements.txt").write_text("numpy==1\n")
        (root / "bin" / "basalt.exe").write_bytes(b"\x00" + str(root).replace("\\", "/").encode() + b"\x00")
        self.root = root

    def tearDown(self):
        self.td.cleanup()

    def test_plan_for_a_fitting_pc(self):
        deps = FakeDeps(self.dir, FakeFetcher(b""), cuda_dir="C:\\cuda")
        deps.env["PATH"] = "C:\\cuda"
        deps.isfile = lambda p: p.startswith("C:\\cuda")
        sc = blackwell(vram=(16, 16), ram=64, disks=[
            {"drive": "C:", "total": 1000 * GIB, "free": 500 * GIB, "kind": "ssd"},
            {"drive": "D:", "total": 1000 * GIB, "free": 900 * GIB, "kind": "hdd"}])
        plan = B.make_plan(sc, deps, catalog=CAT, basalt_dir=str(self.root))
        self.assertTrue(plan["ready"], plan["problems"])
        self.assertTrue(plan["target"].startswith("C:"))  # the SSD, not the bigger HDD
        self.assertEqual(plan["port"], 8091)
        self.assertEqual(plan["gpu"], "0,1")
        self.assertEqual(plan["python"]["found"]["version"], "3.12.1")  # the Store alias stub and 3.9 are skipped
        self.assertEqual(plan["cuda"]["found"], "C:\\cuda")
        self.assertEqual(plan["engine"]["kind"], "local")
        self.assertTrue(any("Qwen Community License" in t for t in plan["licenses"]))
        text = "\n".join(B.describe_plan(plan))
        self.assertIn("Ready to start.", text)

    def test_plan_for_a_pc_that_does_not_fit_has_no_steps(self):
        plan = B.make_plan(synthetic(vram_gib=(), ram_gib=16), FakeDeps(self.dir, FakeFetcher(b"")), catalog=CAT)
        self.assertFalse(plan["ok"])
        self.assertNotIn("engine", plan)
        self.assertIn("Ollama", "\n".join(B.describe_plan(plan)))

    def test_plan_without_a_build_folder_says_what_is_needed(self):
        deps = FakeDeps(self.dir, FakeFetcher(b""))
        plan = B.make_plan(blackwell(vram=(16, 16), ram=64), deps, catalog=CAT, cuda_manifest={}, fetch_manifests=False)
        self.assertFalse(plan["ready"])
        self.assertTrue(any("build folder" in p for p in plan["problems"]))

    def test_run_setup_end_to_end_with_a_tiny_pack(self):
        body = b"basalt-model" * 50
        pack = {"id": "3bit", "bits": 3, "quant": "IQ3_S", "name": "tiny", "file": "m.basalt", "size": len(body),
                "sha256": hashlib.sha256(body).hexdigest()}
        deps = FakeDeps(self.dir, FakeFetcher(body))
        deps.env["PATH"] = "C:\\cuda"
        sc = blackwell(vram=(16, 16), ram=64)
        old = B.PACKS
        B.PACKS = (pack,)
        try:
            plan = B.make_plan(sc, deps, catalog=CAT, basalt_dir=str(self.root), target=str(self.dir / "big"))
        finally:
            B.PACKS = old
        # a plan for the tiny pack, hand-built because the real catalog sizes are for the real files
        plan["pack"], plan["ok"], plan["problems"] = pack, True, []
        plan["pack_url"] = "https://x.test/m.basalt"
        plan["model_path"] = str(self.dir / "big" / "models" / "m.basalt")
        plan["small_dir"] = str(self.dir / "small")
        plan["python"]["venv"] = str(self.dir / "small" / "venv")
        plan["cuda"] = {"found": "C:\\cuda", "download": []}
        reg = self.dir / "models.toml"
        prog = B.Progress()
        files = B.run_setup(plan, sc, deps, prog, threading.Event(), registry_path=reg, catalog=CAT)
        self.assertEqual(prog.snapshot()["state"], "done")
        self.assertEqual((self.dir / "big" / "models" / "m.basalt").read_bytes(), body)
        cfg = json.loads(Path(files["config"]).read_text())
        self.assertEqual(cfg["server"]["port"], plan["port"])
        self.assertNotIn("control-vector", json.dumps(cfg))
        entry = load_registry(reg)[files["name"]]
        self.assertTrue(entry.wake_start)
        self.assertEqual([a for a in deps.streams[0] if a == "venv"], ["venv"])
        self.assertIn("pip", deps.streams[1])
        # second run: nothing to do (venv stamp, verified file)
        n = len(deps.streams)
        B.run_setup(plan, sc, deps, B.Progress(), threading.Event(), registry_path=reg, catalog=CAT)
        self.assertEqual(len(deps.streams), n)

    def test_run_setup_reports_a_hash_mismatch_in_plain_words(self):
        body = b"abc" * 100
        pack = {"id": "3bit", "bits": 3, "quant": "IQ3_S", "name": "tiny", "file": "m.basalt", "size": len(body), "sha256": "0" * 64}
        deps = FakeDeps(self.dir, FakeFetcher(body))
        sc = blackwell(vram=(16, 16), ram=64)
        plan = B.make_plan(sc, deps, catalog=CAT, basalt_dir=str(self.root), target=str(self.dir / "big"))
        plan.update(pack=pack, pack_url="https://x.test/m", model_path=str(self.dir / "big" / "m.basalt"),
                    small_dir=str(self.dir / "small"), cuda={"found": "C:\\cuda", "download": []})
        plan["python"]["venv"] = str(self.dir / "small" / "venv")
        prog = B.Progress()
        with self.assertRaises(B.HashMismatch):
            B.run_setup(plan, sc, deps, prog, threading.Event(), registry_path=None, catalog=CAT)
        snap = prog.snapshot()
        self.assertEqual(snap["state"], "error")
        self.assertIn("SHA-256", snap["error"])

    def test_dry_run_writes_only_into_out(self):
        out = self.dir / "out"
        deps = FakeDeps(self.dir, FakeFetcher(b""))
        deps.env["PATH"] = "C:\\cuda"
        deps.isfile = lambda p: p.startswith("C:\\cuda")
        before = {p for p in self.dir.rglob("*")}
        plan, lines = B.dry_run(out, basalt_dir=str(self.root), target=None, deps=deps, scan=blackwell(vram=(16, 16), ram=64), catalog=CAT)
        self.assertTrue(plan["ok"])
        names = sorted(p.name for p in out.iterdir())
        for n in ("basalt_config.json", "run-basalt.ps1", "models-snippet.toml", "plan.txt"):
            self.assertIn(n, names)
        created = {p for p in self.dir.rglob("*")} - before
        self.assertTrue(all(out in p.parents or p == out for p in created), created)
        self.assertNotIn("control-vector", (out / "basalt_config.json").read_text())

    def run_cli(self, argv, ask, body=b"x" * 400, **kw):
        pack = {"id": "3bit", "bits": 3, "quant": "IQ3_S", "name": "tiny", "file": "m.basalt", "size": len(body),
                "sha256": hashlib.sha256(body).hexdigest()}
        deps = FakeDeps(self.dir, FakeFetcher(body))
        deps.env["PATH"] = "C:\\cuda"
        lines = []
        old = B.PACKS
        B.PACKS = (pack,)
        try:
            rc = B.main(argv, deps=deps, scan=blackwell(vram=(16, 16), ram=64), catalog=CAT, ask=ask,
                        registry_path=self.dir / "models.toml", out=lines.append, poll_s=0.01, **kw)
        finally:
            B.PACKS = old
        return rc, lines, deps

    def test_cli_argument_errors(self):
        self.assertEqual(B.main(["--dry-run"]), 2)
        self.assertEqual(B.main(["--out", "x"]), 2)

    def test_cli_real_run_asks_once_and_sets_up(self):
        asked = []
        rc, lines, deps = self.run_cli(["--basalt-dir", str(self.root), "--target", str(self.dir / "big")],
                                       lambda q: asked.append(q) or True)
        self.assertEqual(rc, 0, lines)
        self.assertEqual(len(asked), 1)
        self.assertIn("Qwen Community License", asked[0])
        self.assertTrue((self.dir / "big" / "models" / "m.basalt").is_file())
        self.assertIn("qwen3.8-flash-next-3bit", load_registry(self.dir / "models.toml"))
        self.assertTrue(any(l.startswith("Done.") for l in lines))

    def test_cli_declined_changes_nothing(self):
        rc, lines, deps = self.run_cli(["--basalt-dir", str(self.root), "--target", str(self.dir / "big")], lambda q: False)
        self.assertEqual(rc, 1)
        self.assertFalse((self.dir / "models.toml").exists())
        self.assertFalse((self.dir / "big").exists())
        self.assertEqual(deps.streams, [])

    def test_cli_refuses_a_broken_models_file_before_downloading(self):
        (self.dir / "models.toml").write_text("this is not toml [[[")
        rc, lines, deps = self.run_cli(["--basalt-dir", str(self.root), "--target", str(self.dir / "big")], lambda q: True)
        self.assertEqual(rc, 1)
        self.assertTrue(any("models file has a problem" in l for l in lines))
        self.assertFalse((self.dir / "big").exists())

    def test_light_plan_runs_no_programs_and_asks_nobody(self):
        deps = FakeDeps(self.dir, FakeFetcher(b""))
        deps.run_text = lambda *a, **k: self.fail("a program was run for the light look")
        deps.fetcher = lambda: self.fail("the network was used for the light look")
        plan = B.make_plan(blackwell(vram=(16, 16), ram=64), deps, catalog=CAT, basalt_dir=str(self.root), light=True)
        self.assertTrue(plan["light"])
        self.assertTrue(plan["python"]["deferred"])
        self.assertTrue(plan["cuda"]["deferred"])
        self.assertIsNone(plan["ready"])

    def test_baked_folder_check_ignores_case(self):
        baked = b"\x00" + str(self.root).replace("\\", "/").lower().encode() + b"\x00"
        r = B.check_basalt_dir(self.root, read_bytes=lambda p: baked)
        self.assertTrue(r["baked_ok"])


class WakeHookTests(unittest.TestCase):
    class Inner:
        def __init__(self):
            self.calls, self.sampling = 0, {}

        def chat(self, messages, tools, **kw):
            self.calls += 1
            return "reply"

        def close(self):
            pass

    class Proc:
        def __init__(self):
            self.terminated, self.pid = False, 4242

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

    def make(self, up, now):
        spawned = []

        def spawn(argv):
            p = self.Proc()
            spawned.append((argv, p))
            up[0] = True  # the engine "comes up" as soon as it is started
            return p
        w = Wake(lambda: up[0], ["pw", "-File", "x"], idle_s=600, clock=lambda: now[0], sleep=lambda s: None, spawn=spawn)
        return w, spawned

    def test_first_request_starts_the_engine_once_and_idle_stops_it(self):
        up, now = [False], [0.0]
        w, spawned = self.make(up, now)
        prov = waking.WakingProvider(self.Inner(), w)
        self.assertEqual(prov.chat([], None), "reply")
        self.assertEqual(prov.chat([], None), "reply")
        self.assertEqual(len(spawned), 1)
        self.assertEqual(w.active, 0)
        now[0] = 599.0
        self.assertFalse(w.tick())
        now[0] = 601.0
        self.assertTrue(w.tick())
        self.assertTrue(spawned[0][1].terminated)

    def test_an_engine_that_was_already_running_is_never_stopped(self):
        up, now = [True], [0.0]
        w, spawned = self.make(up, now)
        waking.WakingProvider(self.Inner(), w).chat([], None)
        now[0] = 10_000.0
        self.assertFalse(w.tick())
        self.assertEqual(spawned, [])

    def test_wake_failure_becomes_a_provider_error(self):
        w = Wake(lambda: False, [], idle_s=600)
        from trigami.providers.base import ProviderError
        with self.assertRaises(ProviderError):
            waking.WakingProvider(self.Inner(), w).chat([], None)

    def test_attribute_writes_reach_the_wrapped_provider(self):
        inner = self.Inner()
        prov = waking.WakingProvider(inner, Wake(lambda: True, ["x"]))
        prov.sampling = {"temperature": 0}
        self.assertEqual(inner.sampling, {"temperature": 0})

    def test_tree_kill_uses_the_process_id_not_the_name(self):
        calls = []
        tp = waking.TreeProc(self.Proc(), run=lambda argv, **kw: calls.append(argv))
        tp.terminate()
        import sys
        if sys.platform == "win32":
            self.assertEqual(calls, [["taskkill", "/T", "/F", "/PID", "4242"]])
            self.assertNotIn("/IM", calls[0])

    def test_make_provider_wraps_only_wake_entries(self):
        from trigami.providers import make_provider
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "models.toml"
            write_registry(p, {"models": {
                "plain": {"protocol": "openai", "base_url": "http://127.0.0.1:9/v1"},
                "waker": {"protocol": "openai", "base_url": "http://127.0.0.1:9/v1", "wake_start": ["pw", "-File", "x"]}}})
            reg = load_registry(p)
        try:
            self.assertNotIsInstance(make_provider(reg["plain"]), waking.WakingProvider)
            self.assertIsInstance(make_provider(reg["waker"]), waking.WakingProvider)
        finally:
            waking._WAKES.clear()


class RecommendedTests(unittest.TestCase):
    def test_loads_and_every_entry_is_provisional(self):
        d = R.load_recommended()
        self.assertTrue(all(m["provisional"] for m in d["models"]))
        ids = {m["id"] for m in d["models"]}
        self.assertTrue({"basalt-4bit", "basalt-3bit", "qwen3-8b", "qwen3-14b", "gpt-oss-20b", "qwen3-coder-30b", "qwen3-32b"} <= ids)

    def test_entries_exist_in_the_catalog(self):
        for m in R.load_recommended()["models"]:
            self.assertTrue(C.find_model(CAT, m["catalog_model"]), m["id"])
            if m["engine"] == "ollama":
                tag = next(q["download"]["tag"] for q in C.find_model(CAT, m["catalog_model"])["quants"] if q["download"].get("tag"))
                self.assertEqual(m["ollama_pull"], "ollama pull " + tag)

    def test_validation_rejects_bad_data(self):
        d = json.loads(json.dumps(R.load_recommended()))
        d["models"][2]["provisional"] = False
        with self.assertRaises(R.RecommendedError):
            R.validate(d)
        d = json.loads(json.dumps(R.load_recommended()))
        d["models"][2]["tier"] = "99gb"
        with self.assertRaises(R.RecommendedError):
            R.validate(d)
        with self.assertRaises(R.RecommendedError):
            R.validate({"recommended_version": 2})

    def test_tier_for_vram(self):
        self.assertIsNone(R.tier_for_vram(None))
        self.assertEqual(R.tier_for_vram(8 * GIB), "8gb")
        self.assertEqual(R.tier_for_vram(11 * GIB), "8gb")
        self.assertEqual(R.tier_for_vram(12 * GIB), "16gb")
        self.assertEqual(R.tier_for_vram(16 * GIB), "16gb")
        self.assertEqual(R.tier_for_vram(24 * GIB), "24gb")
        self.assertEqual(R.tier_for_vram(32 * GIB), "24gb")

    def test_view_highlights_the_matching_tier(self):
        v = R.view(synthetic(vram_gib=(16,)), basalt_ok=False)
        self.assertEqual(v["pc_tier"], "16gb")
        matched = {m["id"] for m in v["models"] if m["match"]}
        self.assertEqual(matched, {"qwen3-14b", "gpt-oss-20b"})
        v2 = R.view(blackwell(vram=(32,)), basalt_ok=True)
        self.assertTrue({"basalt-4bit", "basalt-3bit", "qwen3-coder-30b", "qwen3-32b"} <= {m["id"] for m in v2["models"] if m["match"]})
        self.assertIsNone(R.view(synthetic(vram_gib=()), basalt_ok=False)["pc_tier"])


if __name__ == "__main__":
    unittest.main()
