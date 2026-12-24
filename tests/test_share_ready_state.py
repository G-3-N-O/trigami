""""Ready" means the weights are loaded, not that the engine's port answers. Local only: a pretend engine on 127.0.0.1 that, like Basalt,
answers at once and completes nothing until its weights are in."""

from __future__ import annotations

import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest import mock

from trigami.providers import make_provider
from trigami.providers.waking import WakingProvider
from trigami.share import client
from trigami.share.wake import Wake, WakeError
from trigami.ui import wake_api

from .share_harness import Clock, Rig
from .test_share_client import Env
from .ui_harness import wait_for

MESSAGES = [{"role": "user", "content": "hi"}]


class LoadingEngine:
    """`up`: the port answers. `loaded` (an event): completions work. `asked` counts completions."""

    def __init__(self, testcase):
        self.up, self.dead, self.starts, self.probes, self.asked = False, False, 0, 0, 0
        self.loaded = threading.Event()
        eng = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                stream = json.loads(self.rfile.read(int(self.headers["Content-Length"]))).get("stream")
                eng.asked += 1
                while not eng.loaded.wait(0.01):
                    if eng.dead:
                        return  # the connection closes without an answer
                part = {"role": "assistant", "content": "OK"}
                answer = json.dumps({"choices": [{"index": 0, "delta" if stream else "message": part, "finish_reason": "stop"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
                self.end_headers()
                self.wfile.write(b"data: " + answer + b"\n\ndata: [DONE]\n\n" if stream else answer)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        threading.Thread(target=self.httpd.serve_forever, args=(0.05,), daemon=True).start()
        testcase.addCleanup(self.httpd.server_close)
        testcase.addCleanup(self.httpd.shutdown)
        testcase.addCleanup(self.loaded.set)

    def probe(self):
        self.probes += 1
        return self.up

    def spawn(self, _argv):
        self.loaded.clear()
        self.up, self.dead = True, False
        self.starts += 1
        return SimpleNamespace(poll=lambda: 1 if self.dead else None, terminate=self.die)

    def die(self):
        self.up, self.dead = False, True


class ShareStateTests(Env):
    """What another computer sees, over the real listener."""

    def setUp(self):
        super().setUp()
        self.eng = LoadingEngine(self)
        self.wake = Wake(self.eng.probe, ["engine"], None, spawn=self.eng.spawn, poll_s=0.01)
        self.rig = Rig(self, wake=self.wake, upstream_base=self.eng.url)  # the service adds the real ready_check
        _res, _key, self.entry = self.pair_and_register()

    def state(self):
        return client.remote_status(self.entry)["state"]

    def page(self):
        app = SimpleNamespace(model="m", registry=lambda: ({"m": self.entry}, "", None))
        return wake_api.get_wake(app, SimpleNamespace(query={}))[1]

    def chat(self, stream=False):
        """A message on its own thread; returns (thread, answers)."""
        provider, got = make_provider(self.entry), []
        self.addCleanup(provider.close)
        kw = {"on_delta": lambda _t: None} if stream else {}

        def run():
            try:
                got.append(provider.chat(MESSAGES, None, **kw).text)
            except Exception as exc:
                got.append(exc)
        t = threading.Thread(target=run, daemon=True)
        t.start()
        self.addCleanup(t.join, 10)
        return t, got

    def test_a_picked_model_is_ready_only_when_it_is_loaded(self):
        self.assertEqual(self.state(), "off")
        self.assertEqual(client.remote_status(self.entry, wake=True, select=True)["state"], "waking")
        wait_for(lambda: self.eng.asked == 1)  # the port answers, the weights are still loading
        self.assertFalse(self.wake.waking)
        self.assertEqual((self.state(), self.wake.state()), ("waking", "waking"))
        page = self.page()
        self.assertEqual((page["state"], page["label"]), ("waking", "Loading the model"))
        self.assertGreater(page["eta_s"], 5)
        self.eng.loaded.set()
        wait_for(lambda: self.state() == "ready")
        self.assertEqual((self.page()["state"], self.eng.starts, self.eng.asked), ("ready", 1, 1))

    def test_a_message_that_wakes_the_model(self):
        for stream in (False, True):
            with self.subTest(stream=stream):
                t, got = self.chat(stream)
                wait_for(lambda: self.eng.up and not self.wake.waking and self.wake.active)
                self.assertEqual(self.state(), "waking")
                self.eng.loaded.set()
                t.join(10)
                self.assertEqual((got, self.state()), (["OK"], "ready"))
                asked = self.eng.asked
                self.assertEqual(client.remote_status(self.entry, wake=True)["state"], "ready")
                self.assertEqual(self.eng.asked, asked)  # loaded is known: a page that opens asks the model nothing
                self.wake.stop_now()
                self.assertEqual(self.state(), "off")

    def test_reading_the_state_never_wakes_never_counts_as_use_and_asks_the_model_nothing(self):
        used, probes = self.wake.last_used, self.eng.probes
        self.assertEqual(self.state(), "off")
        self.assertEqual((self.eng.starts, self.eng.asked, self.wake.active, self.wake.last_used), (0, 0, 0, used))
        self.assertEqual(self.eng.probes, probes + 1)

    def test_an_engine_that_dies_while_it_loads(self):
        client.remote_status(self.entry, wake=True, select=True)
        wait_for(lambda: self.eng.asked)
        self.eng.die()
        wait_for(lambda: self.state() == "off")
        self.assertEqual(client.remote_status(self.entry)["text"], "The model stopped while it was loading.")
        self.assertEqual(self.wake.active, 0)  # so a host with several models can give the cards to another one
        client.remote_status(self.entry, wake=True, select=True)
        self.eng.loaded.set()
        wait_for(lambda: self.state() == "ready")

    def test_an_engine_that_dies_under_a_message_and_loads_again(self):
        t, got = self.chat()
        wait_for(lambda: self.eng.asked)
        self.eng.die()
        t.join(10)
        self.assertEqual((type(got[0]).__name__, self.state()), ("ProviderError", "off"))
        t, got = self.chat()
        wait_for(lambda: self.eng.asked >= 2 and not self.wake.waking)
        self.assertEqual(self.state(), "waking")
        self.eng.loaded.set()
        t.join(10)
        self.assertEqual((got, self.state()), (["OK"], "ready"))
        self.eng.die()
        self.assertEqual(self.state(), "off")

    def test_an_engine_that_somebody_else_started(self):
        self.eng.up = True
        self.eng.loaded.set()
        self.assertEqual((self.state(), self.eng.asked), ("ready", 0))
        client.remote_status(self.entry, wake=True, select=True)
        wait_for(lambda: self.wake._loaded and self.state() == "ready")
        self.assertEqual((self.eng.starts, self.eng.asked), (0, 1))

    def test_an_answer_says_loaded_while_an_early_wake_still_asks(self):
        self.chat()
        wait_for(lambda: self.eng.asked == 1)
        self.wake.ready_check = lambda: time.sleep(0.02)  # its own question has no answer yet
        client.remote_status(self.entry, wake=True)
        self.assertEqual(self.state(), "waking")
        self.eng.loaded.set()
        wait_for(lambda: self.state() == "ready")

    def test_the_owners_screen_says_the_same(self):
        from trigami.share.host import ShareHost
        host = ShareHost(self.rig.home)
        host.service, host.addresses = self.rig.svc, [("127.0.0.1", self.rig.port)]
        self.wake.wake_early()
        wait_for(lambda: self.eng.asked)
        self.assertEqual(host.view()["state"], "waking")
        self.eng.loaded.set()
        wait_for(lambda: host.view()["state"] == "ready")


class WakeStateTests(unittest.TestCase):
    def make(self, check=lambda: False, **kw):
        self.up = False

        def spawn(_argv):
            self.up = True
            return SimpleNamespace(poll=lambda: None, terminate=lambda: setattr(self, "up", False))
        w = Wake(lambda: self.up, ["engine"], None, spawn=spawn, **kw)
        w.ready_check = check
        return w

    def states(self, w):
        self.assertEqual(w.state(), w.info()["state"])
        return w.state()

    def test_without_a_ready_check_an_answering_port_is_ready(self):
        w = self.make(None)
        self.assertEqual(self.states(w), "off")
        w.begin()
        self.assertEqual(self.states(w), "ready")

    def test_a_message_that_was_given_up_does_not_leave_it_waking_forever(self):
        clock = Clock()
        w = self.make(clock=clock, idle_s=None)
        w.begin()
        w.end()  # the person left before the first word
        self.assertEqual(self.states(w), "waking")
        clock.advance(w.wake_timeout_s)
        self.assertEqual(self.states(w), "ready")

    def test_each_load_counts_its_own_time(self):
        clock = Clock()
        w = self.make(clock=clock)
        for _ in range(2):
            w.begin()
            clock.advance(40)
            self.assertEqual(w.info(), {"state": "waking", "eta_s": 200})
            w.answered()
            w.end()
            self.assertEqual(w.info(), {"state": "ready", "eta_s": 0})
            clock.advance(5000)
            self.assertTrue(w.stop_now())

    def test_a_model_on_this_computer_that_a_message_woke(self):
        w = self.make()
        inner = mock.Mock()
        inner.chat.side_effect = lambda *a, **k: self.states(w)
        self.assertEqual(WakingProvider(inner, w).chat([], None), "waking")
        self.assertEqual(self.states(w), "ready")
        w.stop_now()
        inner.chat.side_effect = WakeError("no")
        with self.assertRaises(WakeError):
            WakingProvider(inner, w).chat([], None)
        self.assertEqual(self.states(w), "waking")  # an error says nothing about the weights


if __name__ == "__main__":
    unittest.main()
