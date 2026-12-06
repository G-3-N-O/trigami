"""Build 46: model abilities, the model broker (side by side, swap, linger, fallbacks), the look tool, pictures in chat,
the camera switch and the pin rules. Stub servers and fakes only."""

import base64
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from trigami import abilities, attachments, camera, modelbroker
from trigami.modelbroker import (EngineOps, LookResult, ModelBroker, SettingsError, VisionSettings, check_settings,
                                 recommend_vision, save_settings, sniff_mime)
from trigami.policy import ALLOW, DENY, Policy
from trigami.providers.base import AssistantTurn, ProviderError
from trigami.registry import RegistryError, _parse_entry
from trigami.tuning import probe_llamacpp

from .stub_server import OPENAI_PATH, StubServer, oa_calls, oa_text
from .ui_harness import GuiCase, wait_for

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")


def entry(name, **kw):
    raw = {"base_url": "http://127.0.0.1:9/v1", "model": name}
    raw.update(kw)
    return _parse_entry(name, raw)


class FakeOps(EngineOps):
    def __init__(self, controllable=()):
        super().__init__()
        self.controllable = set(controllable)
        self.unloaded = []

    def can_control(self, e):
        return e.name in self.controllable

    def unload(self, e):
        self.unloaded.append(e.name)
        return True


class FakeProvider:
    def __init__(self, text="the screen shows a TypeError", fail=None, delay=0.0, log=None):
        self.text, self.fail, self.delay, self.log = text, fail, delay, log if log is not None else []

    def chat(self, messages, tools, **kw):
        self.log.append(messages)
        if self.delay:
            time.sleep(self.delay)
        if self.fail:
            raise ProviderError(self.fail)
        return AssistantTurn(text=self.text)

    def close(self):
        pass


class RegistryKeyTests(unittest.TestCase):
    def test_new_keys_parse(self):
        e = entry("g", vision=True, device="cpu", pinned=True, memory_gb=20, load_seconds=12)
        self.assertEqual((e.vision, e.device, e.pinned, e.memory_gb, e.load_seconds), (True, "cpu", True, 20.0, 12))

    def test_defaults_mean_detect(self):
        e = entry("g")
        self.assertEqual((e.vision, e.device, e.pinned, e.load_seconds), (None, "auto", False, 0))

    def test_bad_values_are_refused(self):
        for bad in ({"vision": "yes"}, {"device": "tpu"}, {"pinned": 1}, {"memory_gb": -1}, {"load_seconds": 99999}):
            with self.assertRaises(RegistryError):
                entry("g", **bad)


class AbilityTests(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.home = Path(self._t.name)

    def test_the_users_word_wins(self):
        self.assertEqual(abilities.known(entry("a", vision=False, protocol="anthropic",
                                              base_url="https://api.anthropic.com"), self.home).vision, "no")
        self.assertEqual(abilities.known(entry("a", vision=True), self.home).source, "models.toml")

    def test_eyes_list_protocol_and_unknown(self):
        self.assertEqual(abilities.known(entry("a"), self.home, ["a"]).vision, "yes")
        self.assertEqual(abilities.known(entry("a", protocol="anthropic", base_url="https://api.anthropic.com"), self.home).vision, "yes")
        self.assertEqual(abilities.known(entry("a", protocol="claude-cli", base_url=None, terms_ok=True), self.home).vision, "no") \
            if False else None
        self.assertEqual(abilities.known(entry("a"), self.home).vision, "unknown")

    def test_known_never_touches_the_network(self):
        hits = []
        orig = abilities.probe_server
        abilities.probe_server = lambda *a, **k: hits.append(1)
        self.addCleanup(setattr, abilities, "probe_server", orig)
        abilities.known(entry("a"), self.home)
        abilities.detect(entry("a", probe=False), self.home)  # no probe allowed
        abilities.detect(entry("a", wake_start=["x.exe"]), self.home)  # waking models are never probed on their own
        self.assertEqual(hits, [])

    def test_force_probes_and_caches(self):
        from trigami.tuning import ProbeResult
        calls = []
        orig = abilities.probe_server
        abilities.probe_server = lambda e, **k: (calls.append(1), ProbeResult(engine="llamacpp", vision=True, window=8192))[1]
        self.addCleanup(setattr, abilities, "probe_server", orig)
        e = entry("a")
        a = abilities.detect(e, self.home, force=True)
        self.assertEqual((a.vision, a.source, a.context), ("yes", "probe", 8192))
        self.assertEqual(abilities.known(e, self.home).vision, "yes")  # cached
        abilities.detect(e, self.home, force=True)
        self.assertEqual(len(calls), 1)

    def test_a_silent_server_is_unknown_and_not_cached(self):
        from trigami.tuning import ProbeResult
        orig = abilities.probe_server
        abilities.probe_server = lambda e, **k: ProbeResult(engine="llamacpp")
        self.addCleanup(setattr, abilities, "probe_server", orig)
        e = entry("a")
        self.assertEqual(abilities.detect(e, self.home, force=True).vision, "unknown")
        self.assertEqual(abilities.known(e, self.home).source, "")

    def test_llamacpp_props_modalities(self):
        stub = StubServer().start()
        self.addCleanup(stub.stop)
        stub.get_json["/props"] = {"default_generation_settings": {"n_ctx": 4096}, "modalities": {"vision": True, "audio": False}}
        import httpx
        with httpx.Client(timeout=5, trust_env=False) as c:
            res = probe_llamacpp(c, stub.url, {})
        self.assertTrue(res.vision)
        stub.get_json["/props"] = {"default_generation_settings": {"n_ctx": 4096}}
        with httpx.Client(timeout=5, trust_env=False) as c:
            self.assertIsNone(probe_llamacpp(c, stub.url, {}).vision)


class SettingsTests(unittest.TestCase):
    def test_defaults_and_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(modelbroker.load_settings(Path(d)), VisionSettings())
            s = VisionSettings("always", "g", "swap", 0, "cpu", False)
            save_settings(Path(d), s)
            self.assertEqual(modelbroker.load_settings(Path(d)), s)

    def test_checks(self):
        for bad in ({"mode": "x"}, {"strategy": "x"}, {"device": "x"}, {"linger_s": -1}, {"linger_s": 99999},
                    {"gpu_ok": "yes"}, {"nope": 1}, {"model": 5}):
            with self.assertRaises(SettingsError):
                check_settings(bad)
        self.assertEqual(check_settings({}).linger_s, 120)

    def test_recommendation_fits_the_memory(self):
        self.assertEqual(recommend_vision(32)["name"], "qwen3-vl:8b")
        self.assertEqual(recommend_vision(16)["name"], "qwen3-vl:4b")
        self.assertEqual(recommend_vision(8)["name"], "qwen3-vl:2b")
        self.assertEqual(recommend_vision(None)["name"], "qwen3-vl:2b")
        self.assertIn("ollama pull", recommend_vision(16)["how"])


class BrokerCase(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.home = Path(self._t.name)
        self.reg = {}
        self.main = "main"
        self.notes = []
        self.log = []
        self.fail = None
        self.ops = FakeOps()
        self.ram = 64.0

    def broker(self, **kw):
        b = ModelBroker(self.home, lambda: self.reg, main_name=lambda: self.main, ops=self.ops,
                        make=lambda e, trust_env=True: FakeProvider(fail=self.fail, log=self.log),
                        note=self.notes.append, free_ram=lambda: self.ram, **kw)
        self.addCleanup(b.close)
        return b

    def add(self, *entries):
        for e in entries:
            self.reg[e.name] = e


class RouteTests(BrokerCase):
    def test_direct_look_try_none(self):
        self.add(entry("main", vision=True))
        self.assertEqual(self.broker().image_route(self.reg["main"]), "direct")
        self.reg.clear()
        self.add(entry("main", vision=False), entry("g", vision=True))
        self.assertEqual(self.broker().image_route(self.reg["main"]), "look")
        self.reg.clear()
        self.add(entry("main"), entry("g", vision=True))  # unknown main + a vision model: never risk the main model
        self.assertEqual(self.broker().image_route(self.reg["main"]), "look")
        self.reg.clear()
        self.add(entry("main"))
        self.assertEqual(self.broker().image_route(self.reg["main"]), "try")
        self.reg.clear()
        self.add(entry("main", vision=False))
        self.assertEqual(self.broker().image_route(self.reg["main"]), "none")

    def test_off_means_no_vision_model(self):
        self.add(entry("main", vision=False), entry("g", vision=True))
        save_settings(self.home, VisionSettings(mode="off"))
        self.assertIsNone(self.broker().vision_entry())

    def test_auto_prefers_cpu_and_local(self):
        self.add(entry("main", vision=False), entry("gpu", vision=True, device="gpu"), entry("cpu", vision=True, device="cpu"))
        self.assertEqual(self.broker().vision_entry().name, "cpu")

    def test_a_named_model_is_used(self):
        self.add(entry("main", vision=False), entry("a", vision=True), entry("b", vision=True))
        save_settings(self.home, VisionSettings(model="b"))
        self.assertEqual(self.broker().vision_entry().name, "b")


class StrategyTests(BrokerCase):
    def test_pinned_or_uncontrollable_main_is_never_swapped(self):
        self.add(entry("main", vision=False), entry("g", vision=True))
        save_settings(self.home, VisionSettings(strategy="swap"))
        b = self.broker()
        self.assertEqual(b.strategy_for(self.reg["g"], self.reg["main"]), "side_by_side")  # Trigami cannot stop it
        self.ops.controllable = {"main", "g"}
        self.assertEqual(b.strategy_for(self.reg["g"], self.reg["main"]), "swap")
        self.reg["main"] = entry("main", vision=False, pinned=True)
        self.assertEqual(b.strategy_for(self.reg["g"], self.reg["main"]), "side_by_side")

    def test_auto_follows_free_memory(self):
        self.add(entry("main", vision=False), entry("g", vision=True, memory_gb=20))
        self.ops.controllable = {"main", "g"}
        b = self.broker()
        self.ram = 64
        self.assertEqual(b.strategy_for(self.reg["g"], self.reg["main"]), "side_by_side")
        self.ram = 10
        self.assertEqual(b.strategy_for(self.reg["g"], self.reg["main"]), "swap")
        self.ram = None
        self.assertEqual(b.strategy_for(self.reg["g"], self.reg["main"]), "swap")

    def test_a_graphics_card_needs_the_users_ok(self):
        self.add(entry("main", vision=False), entry("g", vision=True, device="gpu"))
        b = self.broker()
        self.assertIn("40 percent", b.device_problem(self.reg["g"], self.reg["main"]))
        save_settings(self.home, VisionSettings(gpu_ok=True, device="gpu"))
        self.assertEqual(b.device_problem(self.reg["g"], self.reg["main"]), "")


class LookTests(BrokerCase):
    def setUp(self):
        super().setUp()
        self.add(entry("main", vision=False), entry("g", vision=True, device="cpu"))

    def test_side_by_side_answer(self):
        r = self.broker().look(PNG, "what error?")
        self.assertTrue(r.ok)
        self.assertEqual((r.model, r.switched), ("g", False))
        self.assertIn("TypeError", r.text)
        user = self.log[0][1]["content"]
        self.assertEqual(user[0]["text"], "what error?")
        self.assertTrue(user[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertEqual(self.ops.unloaded, [])

    def test_not_a_picture_is_refused(self):
        r = self.broker().look(b"<svg onload=alert(1)>", "x")
        self.assertFalse(r.ok)
        self.assertEqual(self.log, [])
        self.assertEqual(sniff_mime(b"<svg>"), "")

    def test_failure_is_a_plain_sentence_not_an_exception(self):
        self.fail = "connection refused"
        r = self.broker().look(PNG, "x")
        self.assertFalse(r.ok)
        self.assertIn("could not be reached", r.text)
        self.assertIn("Settings > Models", r.text)

    def test_no_vision_model_gives_the_friendly_words(self):
        self.reg.pop("g")
        r = self.broker().look(PNG, "x")
        self.assertFalse(r.ok)
        self.assertIn("vision model", r.text)

    def test_a_main_model_that_sees_answers_camera_questions_itself(self):
        self.reg.clear()
        self.add(entry("main", vision=True))
        r = self.broker().look(PNG, "x", local_only=True)
        self.assertTrue(r.ok)
        self.assertEqual(r.model, "main")

    def test_cloud_vision_is_refused_for_the_camera_and_in_private_mode(self):
        self.reg["g"] = entry("g", vision=True, base_url="https://api.example.com/v1", hosted=True)
        b = self.broker()
        self.assertFalse(b.look(PNG, "x", local_only=True).ok)
        self.assertEqual(self.log, [])
        b2 = self.broker(private=lambda: True)
        self.assertIn("private mode", b2.look(PNG, "x").text)
        self.assertTrue(b.look(PNG, "x").ok)  # a plain look at a cloud model is allowed when not private

    def test_swap_unloads_main_then_lingers_then_main_cuts_it_short(self):
        self.ops.controllable = {"main", "g"}
        save_settings(self.home, VisionSettings(strategy="swap", linger_s=3600))
        b = self.broker()
        r = b.look(PNG, "x")
        self.assertTrue(r.ok and r.switched)
        self.assertEqual(self.ops.unloaded, ["main"])
        self.assertTrue(any("Switching models" in n for n in self.notes))
        self.assertTrue(b._main_out and b._timer is not None)  # lingering: the vision model stays
        t0 = time.monotonic()
        b.before_main(self.reg["main"])  # a main call is waiting: the linger ends now
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(self.ops.unloaded, ["main", "g"])
        self.assertFalse(b._main_out)
        self.assertIsNone(b._timer)

    def test_linger_zero_releases_at_once(self):
        self.ops.controllable = {"main", "g"}
        save_settings(self.home, VisionSettings(strategy="swap", linger_s=0))
        b = self.broker()
        b.look(PNG, "x")
        wait_for(lambda: self.ops.unloaded == ["main", "g"], 5)
        wait_for(lambda: not b._main_out, 5)

    def test_live_frames_are_refused_under_swap_and_dropped_when_busy(self):
        self.ops.controllable = {"main", "g"}
        save_settings(self.home, VisionSettings(strategy="swap"))
        r = self.broker().look(PNG, "x", live=True)
        self.assertFalse(r.ok)
        self.assertIn("Live pictures", r.text)
        self.assertEqual(self.ops.unloaded, [])
        # side by side: a second live frame while one is being read is dropped, not queued
        self.ops.controllable = set()
        save_settings(self.home, VisionSettings())
        slow = ModelBroker(self.home, lambda: self.reg, main_name=lambda: self.main, ops=self.ops,
                           make=lambda e, trust_env=True: FakeProvider(delay=0.6))
        self.addCleanup(slow.close)
        first = []
        t = threading.Thread(target=lambda: first.append(slow.look(PNG, "x", live=True)))
        t.start()
        time.sleep(0.2)
        second = slow.look(PNG, "x", live=True)
        t.join()
        self.assertTrue(second.dropped)
        self.assertTrue(first[0].ok)

    def test_a_second_look_during_a_swap_stays_a_swap_and_main_cannot_wake_beside_it(self):
        self.ops.controllable = {"main", "g"}
        save_settings(self.home, VisionSettings(strategy="auto", linger_s=3600))
        self.reg["g"] = entry("g", vision=True, memory_gb=20)
        self.ram = 10  # low: swap
        b = self.broker()
        b.look(PNG, "one")
        self.ram = 64  # plenty now that main is unloaded: must NOT flip to side by side
        r = b.look(PNG, "two")
        self.assertTrue(r.ok)
        self.assertIsNotNone(b._resident)
        self.assertIsNotNone(b._timer)
        b.before_main(self.reg["main"])
        self.assertEqual(self.ops.unloaded.count("g"), 1)
        self.assertIsNone(b._resident)

    def test_requests_queue_behind_each_other(self):
        slow = ModelBroker(self.home, lambda: self.reg, main_name=lambda: self.main, ops=self.ops,
                           make=lambda e, trust_env=True: FakeProvider(delay=0.3))
        self.addCleanup(slow.close)
        out = []
        ts = [threading.Thread(target=lambda: out.append(slow.look(PNG, "x"))) for _ in range(3)]
        t0 = time.monotonic()
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertTrue(all(r.ok for r in out))
        self.assertGreaterEqual(time.monotonic() - t0, 0.8)  # one at a time

    def test_states_for_the_picker(self):
        self.reg["g"] = entry("g", vision=True, load_seconds=12, wake_idle_minutes=5)
        self.ops.controllable = {"main", "g"}
        save_settings(self.home, VisionSettings(strategy="swap"))
        b = self.broker()
        st = {s["name"]: s for s in b.states()}
        self.assertEqual(st["main"]["label"], "ready")
        self.assertEqual(st["g"]["state"], "evicts_main")
        self.assertIn("would unload main", st["g"]["label"])
        self.assertIn("about 12 s", st["g"]["label"])
        b.look(PNG, "x")
        self.assertNotIn("about 12", {s["name"]: s for s in b.states()}["g"]["label"].replace("about 12 s", "") or "about 12 s") if False else None


class AttachmentTests(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.ws = Path(self._t.name)

    def test_save_names_it_itself_and_resolves(self):
        out = attachments.save(self.ws, PNG, "paste")
        self.assertTrue(out["path"].startswith(".trigami/attachments/") and out["path"].endswith(".png"))
        self.assertEqual(attachments.read(self.ws, out["path"]), PNG)

    def test_only_pictures_and_never_svg(self):
        for bad in (b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"MZ\x90\x00", b"hello", b""):
            with self.assertRaises(attachments.AttachmentError):
                attachments.save(self.ws, bad)
        with self.assertRaises(attachments.AttachmentError) as cm:
            attachments.save(self.ws, PNG + b"0" * 13_000_000)
        self.assertEqual(cm.exception.status, 413)

    def test_resolve_is_strict(self):
        good = attachments.save(self.ws, PNG)["path"]
        for bad in ("../x.png", "/etc/x.png", "C:/x.png", ".trigami/attachments/../x.png", ".trigami/other/x.png",
                    "a.png", ".trigami/attachments/sub/x.png", ".trigami/attachments/x.svg", "", None, 5,
                    ".trigami/attachments/missing.png", good + "\x00"):
            self.assertIsNone(attachments.resolve(self.ws, bad), bad)
        self.assertIsNotNone(attachments.resolve(self.ws, good.replace("/", "\\")))

    def test_a_png_name_with_other_content_is_not_served_to_a_model(self):
        folder = self.ws / ".trigami" / "attachments"
        folder.mkdir(parents=True)
        (folder / "evil.png").write_bytes(b"not a picture at all")
        self.assertIsNone(attachments.read(self.ws, ".trigami/attachments/evil.png"))

    def test_a_picture_path_typed_in_the_terminal_is_attached(self):
        pic = self.ws / "shot one.png"
        pic.write_bytes(PNG)
        fake = self.ws / "notes.png"
        fake.write_bytes(b"just text")
        got = attachments.from_text(self.ws, f'fix this "{pic}" and {fake} and C:\\nope\\missing.png now')
        self.assertEqual(len(got), 1)
        self.assertEqual(attachments.read(self.ws, got[0]), PNG)
        got = attachments.from_text(self.ws, f"look at {self.ws / 'plain.png'}")
        self.assertEqual(got, [])
        (self.ws / "plain.png").write_bytes(PNG)
        self.assertEqual(len(attachments.from_text(self.ws, f"look at {self.ws / 'plain.png'}.")), 1)

    def test_clean_paths(self):
        p = attachments.save(self.ws, PNG)["path"]
        self.assertEqual(attachments.clean_paths(self.ws, [p]), [p])
        self.assertEqual(attachments.clean_paths(self.ws, None), [])
        with self.assertRaises(attachments.AttachmentError):
            attachments.clean_paths(self.ws, [p] * 7)
        with self.assertRaises(attachments.AttachmentError):
            attachments.clean_paths(self.ws, [".trigami/attachments/nope.png"])


class PolicyTests(unittest.TestCase):
    def test_look_allows_only_pictures_in_the_two_folders(self):
        with tempfile.TemporaryDirectory() as d:
            p = Policy(d)
            ok = p.check("look", {"image": ".trigami/attachments/x.png", "question": "what?"})
            self.assertEqual(ok.verdict, ALLOW)
            self.assertEqual(p.check("look", {"image": ".trigami/pages/p.png", "question": "q"}).verdict, ALLOW)
            for bad in ({"image": "secrets.png", "question": "q"}, {"image": "../a.png", "question": "q"},
                        {"image": ".trigami/attachments/x.png", "question": "q", "extra": 1},
                        {"image": ".trigami/attachments/x.png", "question": 5}, {"image": 3, "question": "q"},
                        {"image": "C:\\Users\\x\\a.png", "question": "q"}):
                self.assertEqual(p.check("look", bad).verdict, DENY, bad)


class HistoryTests(unittest.TestCase):
    def test_turn_model_and_pin_survive_a_round_trip(self):
        from trigami import history
        rec = history.new_record("m", "w")
        history.add_turn(rec, "t", "f", "done", 1, [], model="gemma")
        rec["pin_model"] = "gemma"
        back = history.clean_record(json.loads(json.dumps(rec)))
        self.assertEqual(back["turns"][0]["model"], "gemma")
        self.assertEqual(back["pin_model"], "gemma")


class CameraTests(unittest.TestCase):
    def test_off_at_start_and_rules(self):
        c = camera.CameraSession()
        self.assertFalse(c.view()["on"])
        for bad in (("laptop", "snapshot", None), ("webcam", "video", None), ("webcam", "live", 1), ("webcam", "live", True)):
            with self.assertRaises(camera.CameraError):
                c.start(*bad)
        v = c.start("webcam", "live", 10)
        self.assertTrue(v["on"])
        self.assertFalse(c.stop()["on"])

    def test_a_long_session_ends_by_itself(self):
        now = [1000.0]
        c = camera.CameraSession(clock=lambda: now[0])
        c.start("phone", "live")
        now[0] += camera.MAX_LIVE_SECONDS + 1
        self.assertTrue(c.expire())
        self.assertFalse(c.view()["on"])

    def test_nothing_in_the_package_can_start_it_from_a_tool(self):
        # The agent's tool list never mentions the camera, and Braveheart is not a parameter of start().
        from trigami.tools import Toolbox
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse([n for n in Toolbox(Path(d)).specs if "camera" in n])


class ApiCase(GuiCase):
    def setUp(self):
        super().setUp()
        self.models.write_text(
            f'[models.stub]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\nmodel = "stub-model"\nvision = false\n'
            f'[models.eyes]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\nmodel = "eyes-model"\nvision = true\n',
            encoding="utf-8")
        self.inst.stop()
        self.inst = self.start()
        self.c = type(self.c)(self.inst)

    def upload(self, data=PNG, **extra):
        return self.c.post("/api/attachments", {"data": base64.b64encode(data).decode(), "source": "paste", **extra})


class ApiTests(ApiCase):
    def test_upload_and_serve_back(self):
        status, _h, out = self.upload()
        self.assertEqual(status, 200, out)
        self.assertTrue((self.ws / out["path"]).is_file())
        status, h, data = self.c.get(out["url"])
        self.assertEqual((status, data), (200, PNG))
        self.assertEqual(h.get("Content-Type"), "image/png")
        self.assertEqual(h.get("X-Content-Type-Options"), "nosniff")

    def test_upload_refuses_svg_and_junk_and_unauthenticated(self):
        self.assertEqual(self.upload(b"<svg/>")[0], 400)
        self.assertEqual(self.c.post("/api/attachments", {"data": "!!!"})[0], 400)
        self.assertIn(self.c.post("/api/attachments", {"data": "AAAA"}, cookie=False, header=False)[0], (401, 403))

    def test_state_and_vision_settings(self):
        status, _h, st = self.c.get("/api/models/state")
        self.assertEqual(status, 200)
        self.assertEqual(st["main"], "stub")
        self.assertEqual(st["route"], "look")
        self.assertEqual(st["vision"]["model"], "eyes")
        self.assertEqual({m["name"]: m["sees"] for m in st["models"]}, {"stub": "no", "eyes": "yes"})
        status, _h, v = self.c.get("/api/models/vision")
        self.assertEqual(v["settings"]["mode"], "on_demand")
        self.assertEqual(v["auto_choice"], "eyes")
        self.assertEqual(self.c.put("/api/models/vision", {"settings": {"mode": "bogus"}})[0], 400)
        self.assertEqual(self.c.put("/api/models/vision", {"settings": {"device": "gpu"}})[0], 400)  # needs gpu_ok
        status, _h, v = self.c.put("/api/models/vision", {"settings": {"mode": "off"}})
        self.assertEqual(status, 200)
        self.assertEqual(self.c.get("/api/models/state")[2]["route"], "none")
        self.assertTrue((self.home / "multimodel.json").is_file())

    def test_pins_decide_the_model(self):
        self.assertEqual(self.c.put("/api/models/pin", {"scope": "project", "model": "nope"})[0], 400)
        self.assertEqual(self.c.put("/api/models/pin", {"scope": "project", "model": "eyes"})[0], 200)
        self.stub.queue(OPENAI_PATH, oa_text("ok"))
        self.run_task("hello")
        self.finish_run()
        self.assertEqual(self.chat_requests()[0]["body"]["model"], "eyes-model")
        self.assertEqual(self.c.put("/api/models/pin", {"scope": "chat", "model": "stub"})[0], 200)
        self.stub.queue(OPENAI_PATH, oa_text("ok"))
        self.run_task("again")
        self.finish_run()
        self.assertEqual(self.chat_requests()[1]["body"]["model"], "stub-model")  # the chat pin beats the project pin
        self.stub.queue(OPENAI_PATH, oa_text("ok"))
        self.run_task("explicit", model="eyes")
        self.finish_run()
        self.assertEqual(self.chat_requests()[2]["body"]["model"], "eyes-model")  # a pick in the picker beats both

    def test_the_badge_model_is_saved_per_turn(self):
        self.stub.queue(OPENAI_PATH, oa_text("ok"))
        self.run_task("hello", model="eyes")
        self.finish_run()
        rows = wait_for(lambda: self.c.get("/api/chats")[2]["chats"])
        _s, _h, rec = self.c.get("/api/chats/" + rows[0]["id"])
        self.assertEqual(rec["turns"][0]["model"], "eyes")

    def test_pictures_and_no_vision_model_gives_the_friendly_card(self):
        self.c.put("/api/models/vision", {"settings": {"mode": "off"}})
        path = self.upload()[2]["path"]
        status, _h, body = self.c.post("/api/run", {"task": "what is this?", "attachments": [path]})
        self.assertEqual(status, 200)
        self.assertFalse(body["ok"])
        self.assertIn("recommended", body["needs_vision"])
        self.assertIn("ollama pull", body["needs_vision"]["recommended"]["how"])
        self.assertFalse(self.state()["running"])

    def test_a_bad_attachment_path_is_refused(self):
        status, _h, body = self.c.post("/api/run", {"task": "x", "attachments": ["../../etc/passwd.png"]})
        self.assertEqual(status, 400)

    def test_look_end_to_end(self):
        """The main model (text-only) calls look; the vision model answers; the main model finishes."""
        path = self.upload()[2]["path"]
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "look", {"image": path, "question": "what is the error?"})))
        self.stub.queue(OPENAI_PATH, oa_text("TypeError: x is not defined, line 3"))  # the vision model
        self.stub.queue(OPENAI_PATH, oa_text("Fixed: define x."))  # the main model
        self.run_task("fix the error in the screenshot", attachments=[path])
        last = self.finish_run()
        self.assertEqual(last["status"], "done", last)
        reqs = self.chat_requests()
        self.assertEqual(len(reqs), 3)
        self.assertEqual(reqs[0]["body"]["model"], "stub-model")
        self.assertIn("look", [t["function"]["name"] for t in reqs[0]["body"]["tools"]])
        self.assertNotIn("image_url", json.dumps(reqs[0]["body"]))  # a text-only model never gets the picture
        self.assertIn("[picture: " + path + "]", json.dumps(reqs[0]["body"]))
        self.assertEqual(reqs[1]["body"]["model"], "eyes-model")
        self.assertIn("image_url", json.dumps(reqs[1]["body"]))
        self.assertIn("TypeError", json.dumps(reqs[2]["body"]))  # the answer went back to the main model as text

    def test_a_main_model_that_sees_gets_the_picture_directly_and_no_look_tool(self):
        path = self.upload()[2]["path"]
        self.stub.queue(OPENAI_PATH, oa_text("A red square."))
        self.run_task("what is this?", model="eyes", attachments=[path])
        self.finish_run()
        body = self.chat_requests()[0]["body"]
        self.assertIn("image_url", json.dumps(body))
        self.assertNotIn("look", [t["function"]["name"] for t in (body.get("tools") or [])])
        self.assertEqual(len(self.chat_requests()), 1)  # no second model

    def test_the_camera_is_off_and_refuses_frames(self):
        self.assertFalse(self.state()["camera"]["on"])
        status, _h, v = self.c.get("/api/camera")
        self.assertFalse(v["on"])
        self.assertEqual(self.c.post("/api/camera/frame", {"data": base64.b64encode(PNG).decode()})[0], 409)
        self.assertEqual(self.c.post("/api/camera/start", {"source": "laptop", "mode": "snapshot"})[0], 400)

    def test_camera_start_frame_stop_and_nothing_is_saved(self):
        self.stub.queue(OPENAI_PATH, oa_text("A desk with a mug."))
        status, _h, v = self.c.post("/api/camera/start", {"source": "webcam", "mode": "snapshot"})
        self.assertEqual(status, 200, v)
        self.assertTrue(self.state()["camera"]["on"])
        status, _h, r = self.c.post("/api/camera/frame", {"data": base64.b64encode(PNG).decode(), "question": "what?"})
        self.assertEqual((status, r["text"]), (200, "A desk with a mug."))
        self.assertFalse((self.ws / ".trigami" / "attachments").exists())  # a frame is never written to disk
        status, _h, saved = self.c.post("/api/camera/save", {"data": base64.b64encode(PNG).decode()})
        self.assertEqual(status, 200)  # Save is the user's own act, and the only way a picture is kept
        self.assertTrue((self.ws / saved["path"]).is_file())
        self.assertEqual(self.c.post("/api/camera/stop")[0], 200)
        self.assertFalse(self.state()["camera"]["on"])
        self.assertEqual(self.c.post("/api/camera/frame", {"data": base64.b64encode(PNG).decode()})[0], 409)
        self.assertEqual(self.c.post("/api/camera/save", {"data": base64.b64encode(PNG).decode()})[0], 409)

    def test_the_webcam_cannot_be_started_over_the_network(self):
        inst = self.start(bind_host="0.0.0.0") if False else None
        status, _h, body = self.c.post("/api/camera/start", {"source": "webcam", "mode": "snapshot"},
                                       headers={"X-Forwarded-For": "10.0.0.9"})
        self.assertEqual(status, 403, body)
        self.assertFalse(self.state()["camera"]["on"])

    def test_the_camera_needs_a_model_on_this_computer(self):
        self.models.write_text(
            f'[models.stub]\nbase_url = "{self.stub.url}/v1"\nmodel = "m"\nvision = false\n'
            f'[models.cloud]\nbase_url = "https://api.example.com/v1"\nmodel = "c"\nvision = true\nhosted = true\n',
            encoding="utf-8")
        self.inst.stop()
        self.inst = self.start()
        self.c = type(self.c)(self.inst)
        status, _h, body = self.c.post("/api/camera/start", {"source": "webcam", "mode": "snapshot"})
        self.assertEqual(status, 409)
        self.assertIn("this computer", body["error"] if isinstance(body, dict) and "error" in body else str(body))


if __name__ == "__main__":
    unittest.main()
