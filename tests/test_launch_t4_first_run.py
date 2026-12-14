"""2.0 first run (deep dive S1, S2/U6, S10): detect a model server already running (mocked HTTP only), the "could not reach the
model" fields on a failed run (a closed loopback port, no model), the engine-waking ticks and the wake progress fields."""

import shutil
import socket
import subprocess
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from trigami.setup import detect
from trigami.ui import runner as R
from trigami.ui import wake_api

from .stub_server import OPENAI_PATH, oa_text
from .test_setup_api import SetupCase
from .ui_harness import GuiCase, wait_for

ROOT = Path(__file__).resolve().parent.parent


def fake_http(routes: dict, calls: list | None = None):
    """routes: {(method, url): (status, json) | Exception}. Anything else: a refused connection."""
    def http(method, url, body=None):
        if calls is not None:
            calls.append((method, url, body))
        r = routes.get((method, url))
        if r is None:
            raise ConnectionRefusedError("refused")
        if isinstance(r, Exception):
            raise r
        return r
    return http


O, L = detect.OLLAMA_ADDRESS, detect.LMSTUDIO_ADDRESS


def show(ctx):
    return (200, {"model_info": {"general.architecture": "qwen3", "qwen3.context_length": ctx}})


class ProbeTests(unittest.TestCase):
    def test_nothing_running(self):
        calls = []
        p = detect.probe_running(fake_http({}, calls))
        self.assertFalse(p["ollama"]["running"])
        self.assertFalse(p["lmstudio"]["running"])
        self.assertEqual({c[1] for c in calls}, {O + "/api/tags", L + "/v1/models"})  # one try each, nothing else
        self.assertTrue(all(u.startswith(("http://127.0.0.1:11434/", "http://127.0.0.1:1234/")) for _m, u, _b in calls))

    def test_ollama_models_and_context_warning(self):
        routes = {("GET", O + "/api/tags"): (200, {"models": [{"name": "qwen3:8b"}, {"name": "tiny:1b"}, {"name": "nomic-embed-text:latest"}]}),
                  ("POST", O + "/api/show"): None}
        def http(method, url, body=None):
            if url == O + "/api/show":
                return show(40960) if body["model"] == "qwen3:8b" else show(8192)
            return fake_http(routes)(method, url, body)
        p = detect.probe_running(http)["ollama"]
        self.assertTrue(p["running"])
        by = {m["name"]: m for m in p["models"]}
        self.assertEqual(set(by), {"qwen3:8b", "tiny:1b"})  # an embedding model is not a chat model
        self.assertEqual(by["qwen3:8b"]["warning"], "")
        self.assertEqual(by["qwen3:8b"]["suggested_ctx"], 16384)
        self.assertIn("8,192", by["tiny:1b"]["warning"])
        self.assertIn("16k", by["tiny:1b"]["warning"])
        self.assertEqual(by["tiny:1b"]["suggested_ctx"], 8192)

    def test_ollama_unknown_context_says_so(self):
        p = detect.probe_running(fake_http({("GET", O + "/api/tags"): (200, {"models": [{"name": "a:1"}]}),
                                            ("POST", O + "/api/show"): (500, None)}))
        m = p["ollama"]["models"][0]
        self.assertIsNone(m["ctx"])
        self.assertIn("Could not tell", m["warning"])

    def test_lmstudio_loaded_context(self):
        routes = {("GET", L + "/v1/models"): (200, {"data": [{"id": "qwen/qwen3-8b"}, {"id": "other/model"}, {"id": "text-embedding-x"}]}),
                  ("GET", L + "/api/v0/models"): (200, {"data": [
                      {"id": "qwen/qwen3-8b", "state": "loaded", "loaded_context_length": 4096, "max_context_length": 40960},
                      {"id": "other/model", "state": "not-loaded", "max_context_length": 131072}]})}
        p = detect.probe_running(fake_http(routes))["lmstudio"]
        by = {m["name"]: m for m in p["models"]}
        self.assertEqual(set(by), {"qwen/qwen3-8b", "other/model"})
        self.assertEqual(by["qwen/qwen3-8b"]["ctx"], 4096)
        self.assertIn("Context Length", by["qwen/qwen3-8b"]["warning"])
        self.assertEqual(by["qwen/qwen3-8b"]["suggested_ctx"], 4096)  # never ask for more than the server holds
        self.assertIn("Could not tell", by["other/model"]["warning"])

    def test_lmstudio_big_context_no_warning(self):
        routes = {("GET", L + "/v1/models"): (200, {"data": [{"id": "m"}]}),
                  ("GET", L + "/api/v0/models"): (200, {"data": [{"id": "m", "state": "loaded", "loaded_context_length": 32768}]})}
        m = detect.probe_running(fake_http(routes))["lmstudio"]["models"][0]
        self.assertEqual((m["warning"], m["suggested_ctx"]), ("", 32768))

    def test_something_else_on_the_port(self):
        p = detect.probe_running(fake_http({("GET", O + "/api/tags"): (404, None)}))
        self.assertFalse(p["ollama"]["running"])
        self.assertIn("not like Ollama", p["ollama"]["error"])

    def test_default_http_skips_proxies(self):
        src = Path(detect.__file__).read_text(encoding="utf-8")
        self.assertIn("trust_env=False", src)


class DetectRouteTests(SetupCase):
    def test_plain_detect_contacts_nothing(self):
        calls = []
        self.inst.app.setup_http = fake_http({}, calls)
        found = self.c.get("/api/setup/detect")[2]
        self.assertNotIn("running", found)
        self.assertEqual(calls, [])

    def test_running_then_use_it_registers_and_selects(self):
        self.inst.app.setup_http = fake_http({("GET", L + "/v1/models"): (200, {"data": [{"id": "qwen/qwen3-8b"}]}),
                                              ("GET", L + "/api/v0/models"): (200, {"data": [
                                                  {"id": "qwen/qwen3-8b", "state": "loaded", "loaded_context_length": 32768}]})})
        found = self.c.get("/api/setup/detect?running=1")[2]
        self.assertTrue(found["running"]["lmstudio"]["running"])
        m = found["running"]["lmstudio"]["models"][0]
        pick = {"source": "lmstudio", "model": m["name"], "ctx": m["suggested_ctx"], "running": True}
        s, _h, body = self.c.post("/api/setup/register", {"pick": pick, "confirmed": True})
        self.assertEqual(s, 200, body)
        self.assertEqual(body["entry"]["base_url"], "http://127.0.0.1:1234/v1")
        self.assertEqual(body["entry"]["context_window"], 32768)
        self.assertIn(body["name"], {x["name"] if isinstance(x, dict) else x for x in self.state()["models"]})

    def test_running_pick_must_be_served(self):
        self.inst.app.setup_http = fake_http({})
        pick = {"source": "ollama", "model": "made-up:1b", "running": True}
        s, _h, _b = self.c.post("/api/setup/register", {"pick": pick, "confirmed": True})
        self.assertEqual(s, 400)


class UnreachableWordsTests(unittest.TestCase):
    def test_kinds(self):
        yes = ["could not connect to dead. Is the server running, and is the address right?",
               "dead did not accept the connection within 5 s. Is the server running at that address?",
               "request to dead failed: ConnectError", "request to dead failed: ConnectTimeout",
               "The model is not running on this computer.", "The model took too long to start.",
               "The start command ended before the model came up."]
        no = ["dead sent no reply within 300 s. The model may be too slow", "dead returned HTTP 401 (authentication failed; check the API key)",
              "dead returned HTTP 500: boom"]
        for t in yes:
            self.assertEqual(R.unreachable_kind("provider_error", t), "model_unreachable", t)
        for t in no:
            self.assertEqual(R.unreachable_kind("provider_error", t), "", t)
        self.assertEqual(R.unreachable_kind("done", yes[0]), "")

    def test_address_has_no_credentials_or_path(self):
        class E:
            base_url = "http://user:secret@192.168.1.5:8080/v1?key=x"
        self.assertEqual(R.model_address(E), "http://192.168.1.5:8080")
        E.base_url = "https://api.example.com/v1"
        self.assertEqual(R.model_address(E), "https://api.example.com")
        E.base_url = ""
        self.assertEqual(R.model_address(E), "")


class TickerTests(unittest.TestCase):
    def test_ticks_then_done(self):
        got, lock = [], threading.Lock()
        def pub(kind, data):
            with lock:
                got.append((kind, data))
        t = R.WakeTicker(pub, "r1", lambda: "starting_engine", after_s=0.0, every_s=0.0, tick_s=0.01)
        t.begin()
        wait_for(lambda: len(got) >= 2, 5)
        t.stop()
        n = len(got)
        time.sleep(0.05)
        self.assertEqual(len(got), n)  # nothing after the stop
        self.assertTrue(all(k == "engine_waking" and d["run"] == "r1" for k, d in got))
        self.assertTrue(got[-1][1]["done"])
        self.assertFalse(any(d["done"] for _k, d in got[:-1]))
        self.assertEqual(got[0][1]["label"], "Starting the engine")

    def test_quick_answer_sends_nothing(self):
        got = []
        t = R.WakeTicker(lambda k, d: got.append(d), "r", None, after_s=15.0, tick_s=0.01)
        t.begin()
        t.stop()
        self.assertEqual(got, [])

    def test_runner_hooks_start_and_stop(self):
        got = []
        class Bus:
            def publish(self, k, d):
                got.append((k, d))
        class App:
            bus = Bus()
        r = R.Runner.__new__(R.Runner)
        r.app = App()
        r._first_run_begin("x", None)
        r._first_tickers["x"].every_s, r._first_tickers["x"].tick_s = 0.0, 0.01
        r._first_run_event("x", "step")  # a step alone (a warm model, a slow prefill) shows nothing
        time.sleep(0.1)
        self.assertEqual(got, [])
        r._first_run_event("x", "model_waiting")  # the agent's "cold model, 15 s quiet" signal
        wait_for(lambda: got, 5)
        self.assertGreaterEqual(got[0][1]["elapsed_s"], 15)
        r._first_run_event("x", "model")
        self.assertTrue(got[-1][1]["done"])
        r._first_run_event("x", "model")
        self.assertEqual(r._first_run_end("x"), 2)
        self.assertEqual(r._first_run_end("x"), 0)


class ForceEndTests(unittest.TestCase):
    def test_force_end_stops_the_ticker(self):
        src = Path(R.__file__).read_text(encoding="utf-8")
        i = src.index("self._abandoned_runs().add(run_id)")
        self.assertIn("self._first_run_end(run_id)", src[i:i + 200])


class WakeProgressTests(unittest.TestCase):
    # The synthetic clock has its own epoch. Keep prior wakes out and restore them on exit.
    @patch.object(wake_api, "_WAKE_SINCE", new_callable=dict)
    def test_elapsed_counts_while_waking_and_resets(self, wake_times):
        class E:
            name, wake_start = "m", ()
        t = [100.0]
        clock = lambda: t[0]  # noqa: E731
        a = wake_api._with_progress(E, {"needs_wake": True, "state": "waking", "eta_s": 200}, clock)
        self.assertEqual((a["elapsed_s"], a["label"]), (0, "Loading the model"))
        t[0] = 145.0
        self.assertEqual(wake_api._with_progress(E, {"state": "waking"}, clock)["elapsed_s"], 45)
        self.assertNotIn("elapsed_s", wake_api._with_progress(E, {"state": "ready"}, clock))
        self.assertNotIn(E.name, wake_times)
        t[0] = 300.0
        self.assertEqual(wake_api._with_progress(E, {"state": "waking"}, clock)["elapsed_s"], 0)


def _closed_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class RunFieldsTests(GuiCase):
    def setUp(self):
        super().setUp()
        port = _closed_port()
        self.models.write_text(self.models.read_text(encoding="utf-8")
                               + f'[models.dead]\nbase_url = "http://127.0.0.1:{port}/v1"\ntool_mode = "native"\nmodel = "x"\ntimeout = 5\n',
                               encoding="utf-8")
        self.port = port

    def test_dead_address_is_model_unreachable(self):
        self.run_task("say hi", model="dead")
        last = self.finish_run(60)
        self.assertEqual(last["status"], "provider_error")
        self.assertEqual(last["error_kind"], "model_unreachable")
        self.assertEqual(last["address"], f"http://127.0.0.1:{self.port}")
        self.assertEqual(last["model_calls"], 0)

    def test_answered_run_counts_calls(self):
        self.stub.queue(OPENAI_PATH, oa_text("Hello. Finished."))
        self.run_task("say hi")
        last = self.finish_run(30)
        self.assertNotIn("error_kind", last)
        self.assertGreaterEqual(last["model_calls"], 1)


class JsSuite(unittest.TestCase):
    def test_firstrun_suite_passes(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not on PATH")
        r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "firstrun.test.js")], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-1500:])


if __name__ == "__main__":
    unittest.main()
