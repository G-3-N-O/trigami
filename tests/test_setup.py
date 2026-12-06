"""Model & Engine Setup, phase 1 (ARCHITECTURE 1.13, 1.15): hardware scan parsing from recorded outputs,
catalog schema, fit math, engine recommendation, detection of existing installs, registry entries.

Nothing here touches the real machine, the network or a model: the scan runs against recorded outputs
(tests/fixtures/setup, captured on DEVBOX) through a fake `Probes`."""

import copy
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami.setup import catalog as C
from trigami.setup import detect as D
from trigami.setup import fit as F
from trigami.setup import recommend as R
from trigami.setup import register as G
from trigami.setup import rig as RG
from trigami.setup import scan as S
from trigami.ui.store import clean_entry

FIX = Path(__file__).parent / "fixtures" / "setup"
GIB = 2 ** 30


def fixture(name):
    return (FIX / name).read_text(encoding="utf-8")


class FakeProbes(S.Probes):
    """The scan's whole view of the machine, from recorded text."""

    def __init__(self, *, system="windows", nvidia=None, win_json=None, wslconfig=None, distros=None, ram=None,
                 flags=None, drives=None, usage=None, files=None, cmds=None, wsl_exe=None):
        super().__init__(home=Path("C:/Users/test"))
        self._system, self.nvidia, self.win_json = system, nvidia, win_json
        self.wslconfig, self.distros = wslconfig, ([{"name": "Ubuntu", "version": 2}] if distros is None else distros)
        self.ram = ram or {"ram_total": 68542812160, "ram_free": 59912318976}
        self.flags = flags or {"avx2": True, "avx512": False}
        self.drives = drives if drives is not None else ["C:\\", "D:\\"]
        self.usage = usage or {"C:\\": (1999231823872, 914310967296), "D:\\": (1000202039296, 822219493376)}
        self.files, self.cmds, self.wsl_exe = files or {}, cmds or {}, wsl_exe

    system = property(lambda self: self._system)

    def run(self, args, timeout=15.0):
        return self.cmds.get(args[0])

    def windows_json(self):
        return self.win_json

    def nvidia_csv(self):
        return self.nvidia

    def read_text(self, path):
        if path.endswith(".wslconfig"):
            return self.wslconfig
        return self.files.get(path)

    def windows_ram(self):
        return self.ram

    def windows_cpu_flags(self):
        return self.flags

    def fixed_drives(self):
        return self.drives

    def disk_usage(self, path):
        return self.usage.get(path)

    def wsl_distros(self):
        return self.distros

    def wsl_installed(self):
        return bool(self.distros) if self.wsl_exe is None else self.wsl_exe


def devbox(wslconfig=None, *, with_wslconfig=True):
    cfg = fixture("wslconfig_devbox.txt") if with_wslconfig and wslconfig is None else wslconfig
    return S.scan_hardware(FakeProbes(nvidia=fixture("nvidia_smi_devbox.csv"), win_json=fixture("windows_devbox.json"),
                                      wslconfig=cfg), now=1.0)


def synthetic(*, vram_gib=(), ram_gib=32, name="NVIDIA GeForce RTX 4090", cc=8.9, system="windows", wsl=False, ssd=True, unified=False,
              wsl_cap=None):
    gpus = [{"index": i, "name": name, "vendor": "nvidia" if not unified else "apple", "vram_total": int(v * GIB), "vram_free": None,
             "compute_cap": cc, "unified": unified} for i, v in enumerate(vram_gib)]
    return {"os": {"system": system}, "ram": {"total": int(ram_gib * GIB), "free": int(ram_gib * GIB / 2)}, "gpus": gpus,
            "disks": [{"drive": "C:", "total": 2000 * GIB, "free": 900 * GIB, "kind": "ssd" if ssd else "hdd"}],
            "wsl": {"available": wsl, "memory_cap_bytes": wsl_cap, "cap_source": "wslconfig" if wsl_cap else "none"}}


def entry(cat, mid, qid=None):
    m = C.find_model(cat, mid)
    return m, (C.find_quant(m, qid) if qid else m["quants"][0])


class ParserTests(unittest.TestCase):
    def test_nvidia_smi_recorded_output(self):
        g = S.parse_nvidia_smi(fixture("nvidia_smi_devbox.csv"))
        self.assertEqual(len(g), 2)
        self.assertEqual(g[0]["name"], "NVIDIA GeForce RTX 5060 Ti")
        self.assertEqual(g[0]["vram_total"], 16311 * 1024 * 1024)
        self.assertEqual((g[0]["pcie_gen_max"], g[0]["pcie_width_max"], g[0]["compute_cap"]), (5, 16, 12.0))
        self.assertEqual(g[1]["pcie_width"], 4)  # the idle link is lower than the maximum, and both are kept

    def test_nvidia_smi_not_available_fields(self):
        g = S.parse_nvidia_smi("0, Tesla T4, 15360, 15000, [N/A], [N/A], [Not Supported], [N/A], 535.1, 7.5\n")
        self.assertEqual(g[0]["pcie_gen"], None)
        self.assertEqual(g[0]["pcie_width"], None)
        self.assertEqual(g[0]["vram_total"], 15360 * 1024 * 1024)
        self.assertEqual(S.parse_nvidia_smi(""), [])
        self.assertEqual(S.parse_nvidia_smi("garbage"), [])

    def test_windows_json_recorded_output(self):
        w = S.parse_windows_json(fixture("windows_devbox.json"))
        self.assertEqual(w["cpu_name"], "12th Gen Intel(R) Core(TM) i7-12700K")
        self.assertEqual((w["cores"], w["threads"]), (12, 20))
        self.assertEqual(w["drive_kinds"], {"D": "hdd", "C": "ssd"})
        self.assertEqual(w["video"][0]["name"], "NVIDIA GeForce RTX 5060 Ti")

    def test_windows_json_single_objects_and_junk(self):
        one = json.dumps({"cpu": {"Name": "X  CPU", "NumberOfCores": 4, "NumberOfLogicalProcessors": 8},
                          "volumes": {"letter": "E", "disk": "2", "media": "Unspecified"}, "video": {"Name": "Intel UHD", "AdapterRAM": 1}})
        w = S.parse_windows_json(one)
        self.assertEqual(w["cpu_name"], "X CPU")
        self.assertEqual(w["drive_kinds"], {"E": "unknown"})
        self.assertEqual(w["video"][0]["name"], "Intel UHD")
        self.assertEqual(S.parse_windows_json("not json"), {})
        self.assertEqual(S.parse_windows_json("[1,2]"), {})

    def test_wslconfig(self):
        self.assertEqual(S.parse_wslconfig(fixture("wslconfig_devbox.txt")), {"memory_cap_bytes": 56 * GIB})
        self.assertEqual(S.parse_wslconfig("[wsl2]\nmemory=4096MB")["memory_cap_bytes"], 4 * GIB)
        self.assertEqual(S.parse_wslconfig("[experimental]\nmemory=9GB"), {})  # wrong section
        self.assertEqual(S.parse_wslconfig("[wsl2]\n# memory=9GB"), {})
        self.assertEqual(S.parse_wslconfig("[wsl2]\nmemory=lots"), {})

    def test_linux_text(self):
        self.assertEqual(S.parse_meminfo("MemTotal:       32768000 kB\nMemAvailable:   16000000 kB\n"),
                         {"ram_total": 32768000 * 1024, "ram_free": 16000000 * 1024})
        c = S.parse_cpuinfo("processor : 0\nmodel name : AMD Ryzen 9 7950X 16-Core\nflags : fpu avx2 avx512f\nprocessor : 1\n")
        self.assertEqual((c["cpu_name"], c["threads"], c["avx2"], c["avx512"]), ("AMD Ryzen 9 7950X 16-Core", 2, True, True))


class ScanTests(unittest.TestCase):
    def test_devbox_scan_from_recordings(self):
        sc = devbox()
        self.assertEqual([g["name"] for g in sc["gpus"]], ["NVIDIA GeForce RTX 5060 Ti"] * 2)
        self.assertEqual(sc["cpu"]["model"], "12th Gen Intel(R) Core(TM) i7-12700K")
        self.assertEqual((sc["cpu"]["avx2"], sc["cpu"]["avx512"]), (True, False))
        self.assertEqual(sc["ram"]["total"], 68542812160)
        self.assertEqual({d["drive"]: d["kind"] for d in sc["disks"]}, {"C:": "ssd", "D:": "hdd"})
        self.assertTrue(sc["wsl"]["available"])
        self.assertEqual((sc["wsl"]["memory_cap_bytes"], sc["wsl"]["cap_source"]), (56 * GIB, "wslconfig"))
        text = "\n".join(S.describe(sc))
        self.assertIn("RTX 5060 Ti", text)
        self.assertIn("AVX-512 no", text)

    def test_default_wsl_cap_is_half_of_ram_and_labeled(self):
        sc = devbox(with_wslconfig=False, wslconfig="")
        self.assertEqual(sc["wsl"]["cap_source"], "default")
        self.assertEqual(sc["wsl"]["memory_cap_bytes"], sc["ram"]["total"] // 2)

    def test_no_wsl_and_no_nvidia(self):
        sc = S.scan_hardware(FakeProbes(nvidia=None, win_json=fixture("windows_devbox.json"), distros=[]), now=1.0)
        self.assertFalse(sc["wsl"]["available"])
        self.assertTrue(all(g["vendor"] == "other" and g["vram_total"] is None for g in sc["gpus"]))
        self.assertTrue(any("video memory is unknown" in n for n in sc["notes"]))

    def test_wsl_exe_without_a_distribution_is_not_wsl2(self):
        # Windows 11 ships wsl.exe even when WSL was never set up: that must not count as "available".
        sc = S.scan_hardware(FakeProbes(nvidia=fixture("nvidia_smi_devbox.csv"), win_json=fixture("windows_devbox.json"), distros=[], wsl_exe=True), now=1.0)
        self.assertFalse(sc["wsl"]["available"])
        self.assertTrue(sc["wsl"]["installed"])
        self.assertTrue(any("wsl --install" in n for n in sc["notes"]))
        self.assertIn("WSL2: not set up yet", "\n".join(S.describe(sc)))
        cat = C.load_catalog()
        rec = R.recommend_engines(sc, cat)
        basalt = next(e for e in rec["engines"] if e["id"] == "basalt")
        self.assertFalse(basalt["supported"])
        self.assertIn("wsl --install", " ".join(basalt["blockers"]))
        self.assertNotEqual(rec["recommended"], "basalt")
        m, q = entry(cat, "qwen3.8-flash-next-basalt", "IQ3_S")
        self.assertEqual(F.evaluate(m, q, sc)["fit"], "unsupported")

    def test_one_failing_probe_becomes_a_note_not_an_error(self):
        p = FakeProbes(nvidia=fixture("nvidia_smi_devbox.csv"), win_json=fixture("windows_devbox.json"))

        def boom():
            raise OSError("denied")
        p.fixed_drives, p.wsl_distros, p.windows_cpu_flags = boom, boom, boom
        sc = S.scan_hardware(p, now=1.0)
        self.assertEqual(sc["disks"], [])
        self.assertEqual(len(sc["gpus"]), 2)
        self.assertGreaterEqual(sum(1 for n in sc["notes"] if n.startswith("Could not read")), 3)

    def test_powershell_failure_is_survived(self):
        sc = S.scan_hardware(FakeProbes(win_json=None), now=1.0)
        self.assertTrue(any("could not be read" in n for n in sc["notes"]))
        self.assertEqual(sc["ram"]["total"], 68542812160)

    def test_linux_scan(self):
        files = {"/proc/cpuinfo": "processor : 0\nmodel name : Test CPU\nflags : avx2\n", "/proc/meminfo": "MemTotal: 16777216 kB\nMemAvailable: 8388608 kB\n",
                 "/etc/os-release": 'PRETTY_NAME="Ubuntu 24.04 LTS"\n', "/proc/version": "Linux version 6 (microsoft-standard-WSL2)"}
        p = FakeProbes(system="linux", files=files, usage={str(Path("C:/Users/test")): (100, 50)})
        sc = S.scan_hardware(p, now=1.0)
        self.assertEqual(sc["os"]["name"], "Ubuntu 24.04 LTS")
        self.assertEqual(sc["ram"]["total"], 16 * GIB)
        self.assertTrue(sc["cpu"]["avx2"] and not sc["cpu"]["avx512"])
        self.assertIn("Running inside WSL2.", sc["notes"])

    def test_mac_scan_unified_memory(self):
        cmds = {"sysctl": "17179869184\n"}
        p = FakeProbes(system="mac", cmds=cmds, usage={str(Path("C:/Users/test")): (10, 5)})
        with mock.patch.object(p, "run", side_effect=lambda a, t=15.0: {"hw.memsize": "17179869184\n", "machdep.cpu.brand_string": "Apple M2\n",
                                                                         "hw.optional.arm64": "1\n", "hw.physicalcpu": "8\n", "hw.logicalcpu": "8\n"}.get(a[2])):
            sc = S.scan_hardware(p, now=1.0)
        self.assertTrue(sc["gpus"][0]["unified"])
        self.assertEqual(sc["gpus"][0]["vram_total"], int(16 * GIB * 0.75))

    def test_cache_roundtrip_and_rescan(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            self.assertIsNone(S.load_cached(home))
            calls = []
            probes = FakeProbes(nvidia=fixture("nvidia_smi_devbox.csv"), win_json=fixture("windows_devbox.json"))
            probes.nvidia_csv = lambda: calls.append(1) or fixture("nvidia_smi_devbox.csv")
            S.get_scan(home, probes=probes)
            S.get_scan(home, probes=probes)
            self.assertEqual(len(calls), 1)  # second call is served from the cache
            S.get_scan(home, rescan=True, probes=probes)
            self.assertEqual(len(calls), 2)
            (home / "hardware.json").write_text("{bad")
            self.assertIsNone(S.load_cached(home))

    def test_scan_never_starts_a_model_or_engine(self):
        # The only commands the scan may ask for are nvidia-smi and the one PowerShell/sysctl read.
        asked = []
        p = FakeProbes(nvidia=None, win_json=None)
        p.run = lambda args, timeout=15.0: asked.append(args[0])
        S.scan_hardware(p, now=1.0)
        self.assertEqual(asked, [])  # the fake overrides the typed probes; the real ones are fixed commands
        banned = ("ollama", "lms", "llama-server", "wsl")
        for name in ("nvidia_csv", "windows_json"):
            self.assertFalse(any(b in repr(getattr(S.Probes, name).__code__.co_consts) for b in banned))


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.cat = C.load_catalog()

    def test_bundled_catalog_is_valid_and_has_the_required_entries(self):
        ids = {e["id"] for e in self.cat["engines"]}
        self.assertTrue({"ollama", "lmstudio", "llamacpp", "basalt"} <= ids)
        m = C.find_model(self.cat, "qwen3.8-flash-next-basalt")
        self.assertEqual([q["id"] for q in m["quants"]], ["IQ3_S", "IQ3_XXS", "Q2_0", "NVFP4", "UD-Q4_K_XL"])
        want = {"IQ3_S": (86.9, 46.8, 87.25), "IQ3_XXS": (79.9, 40.0, 83.96), "Q2_0": (69.7, 31.6, 78.21),
                "NVFP4": (131.0, 63.3, 91.46), "UD-Q4_K_XL": (114.6, 71.7, 92.16)}
        for q in m["quants"]:
            f, e, top1 = want[q["id"]]
            self.assertEqual(q["file_bytes"], int(f * 10 ** 9))  # file sizes are decimal GB
            self.assertEqual(q["experts_bytes"], int(e * GIB))  # expert sizes are GiB
            self.assertEqual(q["quality"]["same_top1_vs_q8"], top1)
        self.assertTrue(any("70-85" in n for n in m["notes"]))
        self.assertTrue(len(self.cat["models"]) >= 9)

    def test_every_entry_has_plain_words_and_no_invented_url(self):
        for item in self.cat["engines"] + self.cat["models"]:
            for k in ("pros", "cons", "best_for"):
                self.assertTrue(item[k].strip().endswith("."), (item["id"], k))
            self.assertLess(len(item[k]), 260)
        urls = {i["source"]["url"] for i in self.cat["engines"] + self.cat["models"] if i["source"]["url"]}
        self.assertEqual(urls, {"https://huggingface.co/jesdga/Qwen3.8-Flash-Next-Basalt"})

    def test_schema_rejects_bad_entries(self):
        def broken(mutate):
            d = copy.deepcopy(self.cat)
            mutate(d)
            with self.assertRaises(C.CatalogError):
                C.validate_catalog(d)
        broken(lambda d: d["models"][0]["quants"][0].pop("file_bytes"))
        broken(lambda d: d["models"][0].update(active_fraction=0))
        broken(lambda d: d["models"][0]["source"].update(url="http://insecure.example"))
        broken(lambda d: d["models"][0].update(pros=""))
        broken(lambda d: d["models"][0]["quants"][0].update(rule="magic"))
        broken(lambda d: d["models"][0].update(engines=["nope"]))
        broken(lambda d: d["engines"].append(copy.deepcopy(d["engines"][0])))
        broken(lambda d: d["engines"][0]["registry"].update(base_url="https://elsewhere.example/v1"))

    def test_custom_catalog_adds_valid_entries_and_reports_bad_ones(self):
        good = copy.deepcopy(C.find_model(self.cat, "qwen3-8b"))
        good.update(id="my-model", name="My model")
        bad = copy.deepcopy(good)
        bad.update(id="bad-one", active_fraction=5)
        dup = copy.deepcopy(good)
        dup.update(id="qwen3-4b")
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / C.CUSTOM_NAME).write_text(json.dumps({"models": [good, bad, dup]}))
            cat = C.load_catalog(Path(d))
            self.assertIn("my-model", [m["id"] for m in cat["models"]])
            self.assertTrue(C.find_model(cat, "my-model")["custom"])
            self.assertNotIn("bad-one", [m["id"] for m in cat["models"]])
            self.assertEqual(len(cat["custom_errors"]), 2)
            (Path(d) / C.CUSTOM_NAME).write_text("{oops")
            self.assertEqual(len(C.load_catalog(Path(d))["custom_errors"]), 1)

    def test_package_data_is_declared(self):
        text = (Path(__file__).parent.parent / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('"trigami.setup" = ["catalog.json", "basalt_engine.json", "recommended.json"]', text)
        # 2.0.0 (B5): packages are found automatically (trigami.setup and trigami.rigscore included); tools/check_wheel.py
        # checks the built wheel.
        self.assertIn('include = ["trigami", "trigami.*"]', text)


class FitTests(unittest.TestCase):
    def setUp(self):
        self.cat = C.load_catalog()
        self.q = devbox()

    def run_fit(self, mid, qid, scan, ctx=32768):
        m, q = entry(self.cat, mid, qid)
        return F.evaluate(m, q, scan, ctx)

    def test_devbox_calibration_against_the_measured_rig(self):
        iq3 = self.run_fit("qwen3.8-flash-next-basalt", "IQ3_S", self.q)
        self.assertEqual(iq3["fit"], "offload")
        self.assertEqual(iq3["speed"]["kind"], "measured")
        self.assertIn("70-85", iq3["speed"]["text"])
        nv = self.run_fit("qwen3.8-flash-next-basalt", "NVFP4", self.q)
        self.assertEqual(nv["fit"], "none")
        self.assertIn("headroom", nv["reason"])
        self.assertNotIn("resident", nv["reason"])  # the measured note carries the resident figure, the reason must not contradict it
        self.assertIsNone(nv["speed"])
        for qid in ("IQ3_XXS", "Q2_0"):
            self.assertEqual(self.run_fit("qwen3.8-flash-next-basalt", qid, self.q)["fit"], "offload")
        self.assertEqual(self.run_fit("qwen3.8-flash-next-basalt", "UD-Q4_K_XL", self.q)["fit"], "none")

    def test_one_gpu_matches_the_measured_single_card_line(self):
        sc = copy.deepcopy(self.q)
        sc["gpus"] = sc["gpus"][:1]
        r = self.run_fit("qwen3.8-flash-next-basalt", "IQ3_S", sc)
        self.assertEqual(r["fit"], "offload")
        self.assertIn("40-50", r["speed"]["text"])

    def test_measured_data_is_not_claimed_for_a_different_pc(self):
        sc = synthetic(vram_gib=(16, 16), ram_gib=128, name="NVIDIA GeForce RTX 5070 Ti", cc=12.0, system="linux")
        r = self.run_fit("qwen3.8-flash-next-basalt", "IQ3_S", sc)
        self.assertEqual(r["speed"]["kind"], "estimate")
        self.assertIn("(estimate)", r["speed"]["text"])

    def test_wsl_default_cap_warns_but_an_explicit_low_cap_blocks(self):
        sc = devbox(with_wslconfig=False, wslconfig="")
        r = self.run_fit("qwen3.8-flash-next-basalt", "IQ3_S", sc)
        self.assertEqual(r["fit"], "offload")
        self.assertTrue(any(".wslconfig" in w for w in r["warnings"]))
        low = devbox(wslconfig="[wsl2]\nmemory=40GB\n")
        r = self.run_fit("qwen3.8-flash-next-basalt", "IQ3_S", low)
        self.assertEqual(r["fit"], "none")
        self.assertIn(".wslconfig", r["reason"])

    def test_basalt_needs_blackwell_and_wsl(self):
        ada = synthetic(vram_gib=(24,), ram_gib=64, cc=8.9, system="linux")
        self.assertEqual(self.run_fit("qwen3.8-flash-next-basalt", "IQ3_S", ada)["fit"], "unsupported")
        nowsl = synthetic(vram_gib=(16, 16), ram_gib=64, name="RTX 5060 Ti", cc=12.0, system="windows", wsl=False)
        r = self.run_fit("qwen3.8-flash-next-basalt", "IQ3_S", nowsl)
        self.assertEqual(r["fit"], "unsupported")
        self.assertIn("WSL2", r["reason"])

    def test_small_gpu_and_ram_classes(self):
        sc = synthetic(vram_gib=(16,), ram_gib=32)
        self.assertEqual(self.run_fit("qwen3-8b", None, sc)["fit"], "gpu")
        self.assertEqual(self.run_fit("qwen3-30b-a3b", None, sc)["fit"], "offload")  # 19+ GB into 16 GB plus RAM
        self.assertEqual(self.run_fit("qwen3-32b", None, sc)["fit"], "offload")
        huge = self.run_fit("gpt-oss-120b", None, sc)
        self.assertEqual(huge["fit"], "ssd")  # a mixture model can stream from an SSD
        self.assertIn("SSD", huge["label"])
        hdd = synthetic(vram_gib=(16,), ram_gib=32, ssd=False)
        r = self.run_fit("gpt-oss-120b", None, hdd)
        self.assertEqual(r["fit"], "none")
        self.assertIn("SSD", r["reason"])
        dense = synthetic(vram_gib=(8,), ram_gib=16)
        self.assertEqual(self.run_fit("qwen3-32b", None, dense)["fit"], "none")  # a dense model never "streams"

    def test_cpu_only(self):
        sc = synthetic(vram_gib=(), ram_gib=16)
        self.assertEqual(self.run_fit("qwen3-4b", None, sc)["fit"], "cpu")
        self.assertEqual(self.run_fit("qwen3-14b", None, sc)["fit"], "none")
        self.assertIn("No graphics card", self.run_fit("qwen3-4b", None, sc)["reason"])

    def test_mac_unified_memory(self):
        sc = synthetic(vram_gib=(24,), ram_gib=32, name="Apple M2 Max", system="mac", unified=True)
        self.assertEqual(self.run_fit("qwen3-32b", None, sc, 8192)["fit"], "gpu")
        small = synthetic(vram_gib=(6,), ram_gib=8, name="Apple M1", system="mac", unified=True)
        self.assertEqual(self.run_fit("qwen3-32b", None, small)["fit"], "none")

    def test_context_slider_changes_the_answer(self):
        sc = synthetic(vram_gib=(24,), ram_gib=16)
        m, q = entry(self.cat, "qwen3-coder-30b-a3b")
        short = F.evaluate(m, q, sc, 4096)
        longc = F.evaluate(m, q, sc, 262144)
        self.assertEqual(short["fit"], "gpu")
        self.assertNotEqual(longc["fit"], "gpu")
        self.assertGreater(longc["kv_bytes"], short["kv_bytes"] * 60)
        self.assertEqual(F.evaluate(m, q, sc, 9_999_999)["ctx"], m["context_max"])  # clamped to what the model supports
        q8 = F.evaluate(m, q, sc, 262144, kv_quant="q8_0")
        self.assertLess(q8["kv_bytes"], longc["kv_bytes"])

    def test_speed_is_always_labeled(self):
        for r in F.evaluate_all(self.cat, self.q, 32768):
            if r["speed"]:
                self.assertIn(r["speed"]["kind"], ("estimate", "measured"))
                self.assertTrue("(estimate)" in r["speed"]["text"] or "measured" in r["speed"]["text"])

    def test_evaluate_all_is_sorted_best_first(self):
        rows = F.evaluate_all(self.cat, self.q, 32768)
        ranks = [F.CLASS_RANK[r["fit"]] for r in rows]
        self.assertEqual(ranks, sorted(ranks))
        self.assertEqual(len(rows), sum(len(m["quants"]) for m in self.cat["models"]))

    def test_no_unit_mix_up_between_gb_and_gib(self):
        m, q = entry(self.cat, "qwen3.8-flash-next-basalt", "IQ3_S")
        self.assertAlmostEqual(q["experts_bytes"] / 10 ** 9, 50.25, places=1)  # 46.8 GiB is 50.2 GB
        self.assertEqual(q["file_bytes"], 86_900_000_000)


class RecommendTests(unittest.TestCase):
    def setUp(self):
        self.cat = C.load_catalog()

    def test_devbox_gets_basalt_with_reasons_and_ollama_as_easiest(self):
        rec = R.recommend_engines(devbox(), self.cat)
        self.assertEqual(rec["recommended"], "basalt")
        self.assertEqual(rec["easiest"], "ollama")
        basalt = next(e for e in rec["engines"] if e["id"] == "basalt")
        self.assertTrue(basalt["supported"])
        self.assertTrue(any("Blackwell" in r for r in basalt["reasons"]))
        self.assertTrue(any("WSL2" in r for r in basalt["reasons"]))
        vllm = next(e for e in rec["engines"] if e["id"] == "vllm")
        self.assertFalse(vllm["supported"])
        self.assertIn("Needs Linux. On Windows, use WSL2.", vllm["blockers"])

    def test_mac_gets_mlx(self):
        sc = synthetic(vram_gib=(12,), ram_gib=16, name="Apple M2", system="mac", unified=True)
        rec = R.recommend_engines(sc, self.cat)
        self.assertEqual(rec["recommended"], "mlx")
        self.assertFalse(next(e for e in rec["engines"] if e["id"] == "basalt")["supported"])

    def test_no_gpu_laptop_gets_a_beginner_engine(self):
        sc = synthetic(vram_gib=(), ram_gib=16, system="windows", wsl=False)
        rec = R.recommend_engines(sc, self.cat)
        self.assertEqual(rec["recommended"], "ollama")
        self.assertTrue(any("without a graphics card" in r for r in rec["engines"][0]["reasons"]))

    def test_amd_card_favors_llamacpp(self):
        sc = synthetic(vram_gib=(), ram_gib=32)
        sc["gpus"] = [{"index": 0, "name": "AMD Radeon RX 7900", "vendor": "other", "vram_total": None}]
        rec = R.recommend_engines(sc, self.cat)
        self.assertEqual(rec["recommended"], "llamacpp")

    def test_every_engine_row_has_reasons_or_blockers(self):
        for e in R.recommend_engines(devbox(), self.cat)["engines"]:
            self.assertTrue(e["reasons"] or e["blockers"], e["id"])

    def test_starter_picks_follow_the_hardware(self):
        picks = R.starter_picks(self.cat, devbox())
        self.assertEqual(picks["tier"], "24gb-plus")
        titles = {p["title"]: p for p in picks["picks"]}
        self.assertEqual(titles["Strongest this PC can run"]["quant"], "IQ3_S")
        small = R.starter_picks(self.cat, synthetic(vram_gib=(), ram_gib=16))
        self.assertEqual(small["tier"], "cpu")
        self.assertEqual(small["picks"][0]["model"], "qwen3-4b")
        self.assertEqual(R.starter_picks(self.cat, synthetic(vram_gib=(12,), ram_gib=32))["tier"], "8-16gb")


class DetectTests(unittest.TestCase):
    def make_home(self, d):
        home = Path(d)
        man = home / ".ollama" / "models" / "manifests" / "registry.ollama.ai" / "library" / "qwen3"
        man.mkdir(parents=True)
        (man / "8b").write_text(json.dumps({"layers": [{"mediaType": "application/vnd.ollama.image.model", "size": 5_200_000_000},
                                                      {"mediaType": "application/vnd.ollama.image.params", "size": 10}]}))
        other = home / ".ollama" / "models" / "manifests" / "hf.co" / "someone" / "repo"
        other.mkdir(parents=True)
        (other / "q4").write_text(json.dumps({"layers": [{"mediaType": "application/vnd.ollama.image.model", "size": 3}]}))
        (man / "junk").write_text("not json")
        lm = home / ".lmstudio" / "models" / "lmstudio-community" / "Qwen3-8B-GGUF"
        lm.mkdir(parents=True)
        (lm / "Qwen3-8B-Q4_K_M.gguf").write_bytes(b"x" * 100)
        (lm / "mmproj-F16.gguf").write_bytes(b"x")
        (lm / "readme.md").write_text("hi")
        return home

    def test_finds_models_on_disk_without_any_server(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(socket.socket, "connect", side_effect=AssertionError("network")), \
                mock.patch("subprocess.run", side_effect=AssertionError("process")), mock.patch("subprocess.Popen", side_effect=AssertionError("process")):
            home = self.make_home(d)
            found = D.detect_installs(home=home, env={}, system="windows", which=lambda n: None)
        self.assertTrue(found["ollama"]["found"])
        names = {m["name"]: m["size_bytes"] for m in found["ollama"]["models"]}
        self.assertEqual(names["qwen3:8b"], 5_200_000_000)
        self.assertIn("hf.co/someone/repo:q4", names)
        self.assertEqual(len(names), 2)  # junk and non-model files ignored
        lm = found["lmstudio"]
        self.assertTrue(lm["found"])
        self.assertEqual([m["file"] for m in lm["models"]], ["Qwen3-8B-Q4_K_M.gguf"])
        self.assertEqual(lm["models"][0]["name"], "lmstudio-community/Qwen3-8B-GGUF")
        self.assertFalse(found["llamacpp"]["found"])

    def test_ollama_models_env_override_and_nothing_found(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d) / "home"
            home.mkdir()
            alt = Path(d) / "alt"
            man = alt / "manifests" / "registry.ollama.ai" / "library" / "llama3" / "latest"
            man.parent.mkdir(parents=True)
            man.write_text(json.dumps({"layers": [{"mediaType": "application/vnd.ollama.image.model", "size": 9}]}))
            found = D.detect_installs(home=home, env={"OLLAMA_MODELS": str(alt)}, system="linux", which=lambda n: None)
            self.assertEqual([m["name"] for m in found["ollama"]["models"]], ["llama3:latest"])
            empty = D.detect_installs(home=home / "none", env={}, system="linux", which=lambda n: None)
            self.assertFalse(empty["ollama"]["found"] or empty["lmstudio"]["found"])

    def test_install_detected_by_known_path(self):
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / "Programs" / "Ollama" / "ollama.exe"
            exe.parent.mkdir(parents=True)
            exe.write_text("")
            found = D.detect_installs(home=Path(d) / "home", env={"LOCALAPPDATA": d}, system="windows", which=lambda n: None)
            self.assertTrue(found["ollama"]["found"])
            self.assertEqual(found["ollama"]["models"], [])

    def test_safe_name(self):
        self.assertEqual(D.safe_name("hf.co/user/repo:q4"), "hf.co-user-repo-q4")
        self.assertEqual(D.safe_name("///"), "model")
        self.assertLessEqual(len(D.safe_name("x" * 200)), 64)


class RegisterEntryTests(unittest.TestCase):
    def setUp(self):
        self.cat = C.load_catalog()

    def test_catalog_picks_make_valid_entries(self):
        name, e = G.build_entry({"source": "catalog", "model": "qwen3-8b", "quant": "Q4_K_M", "engine": "ollama", "ctx": 16384}, self.cat)
        self.assertEqual(name, "qwen3-8b-q4_k_m")
        self.assertEqual((e["protocol"], e["model"], e["context_window"]), ("ollama", "qwen3:8b", 16384))
        clean_entry(e)
        name, e = G.build_entry({"source": "catalog", "model": "qwen3.8-flash-next-basalt", "quant": "IQ3_S"}, self.cat)
        self.assertEqual((e["base_url"], e["reasoning"], e["tool_mode"]), ("http://127.0.0.1:8090/v1", "budget_tokens", "text"))
        clean_entry(e)

    def test_registry_accepts_the_entries(self):
        from trigami.registry import load_registry, RegistryError
        with tempfile.TemporaryDirectory() as d:
            from trigami.ui.store import write_registry
            data = {"models": {}}
            for pick in ({"source": "catalog", "model": "gpt-oss-20b", "engine": "llamacpp"},
                         {"source": "catalog", "model": "gpt-oss-20b", "engine": "ollama"},
                         {"source": "catalog", "model": "qwen3.8-flash-next-basalt", "quant": "NVFP4"}):
                n, e = G.build_entry({**pick, "name": f"m{len(data['models'])}"}, self.cat)
                data["models"][n] = clean_entry(e)
            path = Path(d) / "models.toml"
            write_registry(path, data)
            reg = load_registry(path)
            self.assertEqual(reg["m0"].protocol, "openai")
            self.assertEqual(reg["m1"].protocol, "ollama")

    def test_wrong_engine_unknown_and_bad_context_are_refused(self):
        for pick in ({"source": "catalog", "model": "qwen3.8-flash-next-basalt", "quant": "IQ3_S", "engine": "ollama"},
                     {"source": "catalog", "model": "nope"}, {"source": "catalog", "model": "qwen3-8b", "quant": "Q9"},
                     {"source": "catalog", "model": "qwen3-8b", "ctx": 5}, {"source": "weird"},
                     {"source": "catalog", "model": "qwen3-8b", "engine": "mlx"}):
            with self.assertRaises(G.PickError, msg=pick):
                G.build_entry(pick, self.cat)

    def test_existing_installs_must_really_be_there(self):
        det = {"ollama": {"models": [{"name": "qwen3:8b"}]}, "lmstudio": {"models": [{"name": "pub/Repo-GGUF"}]}}
        n, e = G.build_entry({"source": "ollama", "model": "qwen3:8b"}, self.cat, detected=det)
        self.assertEqual((n, e["engine"], e["num_ctx"]), ("qwen3-8b", "ollama", 16384))
        n, e = G.build_entry({"source": "lmstudio", "model": "pub/Repo-GGUF"}, self.cat, detected=det)
        self.assertEqual((e["base_url"], e["protocol"]), ("http://127.0.0.1:1234/v1", "openai"))
        with self.assertRaises(G.PickError):
            G.build_entry({"source": "ollama", "model": "ghost:1b"}, self.cat, detected=det)


class RigViewTests(unittest.TestCase):
    def view(self, e):
        return RG.rig_view(entry=e, version="0.1.0", build="1", product="Trigami", profile="safe", braveheart=False, labels={})

    def test_no_model(self):
        v = self.view(None)
        self.assertFalse(v["configured"])
        self.assertEqual(v["model"]["label"], "No model chosen yet")
        self.assertEqual(v["harness"]["label"], "Trigami 0.1.0, safe profile")

    def test_engine_names_and_guess_flags(self):
        from trigami.registry import ModelEntry
        ollama = ModelEntry("a", "http://127.0.0.1:11434", protocol="ollama", model="qwen3:8b", context_window=32768)
        v = self.view(ollama)
        self.assertEqual((v["engine"]["name"], v["engine"]["known"]), ("Ollama", True))
        self.assertEqual(v["model"]["label"], "qwen3:8b, 32k context")
        guess = self.view(ModelEntry("b", "http://127.0.0.1:8090/v1"))
        self.assertEqual((guess["engine"]["name"], guess["engine"]["known"]), ("Basalt", False))
        self.assertIn("a guess", guess["engine"]["label"])
        cloud = self.view(ModelEntry("c", "https://api.anthropic.com", protocol="anthropic"))
        self.assertEqual(cloud["engine"]["name"], "Online service")

    def test_download_plan_shows_everything_and_downloads_nothing(self):
        cat = C.load_catalog()
        plan = RG.download_plan(cat, devbox(), {"model": "qwen3.8-flash-next-basalt", "quant": "IQ3_S"})
        self.assertEqual(plan["size_bytes"], 86_900_000_000)
        self.assertEqual(plan["source"]["url"], "https://huggingface.co/jesdga/Qwen3.8-Flash-Next-Basalt")
        self.assertIn("model page", plan["license"])
        self.assertTrue(plan["enough_space"])
        self.assertTrue(any("Nothing is downloaded or started by Trigami" in s for s in plan["steps"]))
        self.assertTrue(plan["drives"][0]["enough"])
        ollama = RG.download_plan(cat, devbox(), {"model": "qwen3-8b", "engine": "ollama"})
        self.assertEqual(ollama["commands"], ["ollama pull qwen3:8b"])
        self.assertTrue(ollama["size_estimate"])
        tiny = synthetic(vram_gib=(16,))
        tiny["disks"][0]["free"] = 10 * GIB
        self.assertFalse(RG.download_plan(cat, tiny, {"model": "gpt-oss-120b", "engine": "llamacpp"})["enough_space"])
        with self.assertRaises(KeyError):
            RG.download_plan(cat, devbox(), {"model": "nope"})


if __name__ == "__main__":
    unittest.main()
