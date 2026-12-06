"""Fixes from the security review of model sharing, plus the idle-shutdown setting.
Every test is local: stub engine, listener on 127.0.0.1, fake clocks, fake zeroconf, fake secret stores."""

from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import ssl
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx

from trigami.share import certs, discovery, pairing, secret_store
from trigami.share.pairing import MAX_TRIES, PairingError, PairingHost, client_pair
from trigami.share.store import ShareError, ShareStore
from trigami.share.wake import Wake, WakeError

from .share_harness import CHAT, MODELS, Clock, FakeSecrets, Rig, wrong_code
from .test_share_cli import free_port as cli_free_port
from .test_share_host import FakeEngine
from .ui_harness import GuiCase
from ._pro import needs_pro


def host_for_unit(clock=None):
    clock = clock or Clock()
    return PairingHost(b"\x01" * 32, lambda name: ("dev1", "tok1"), clock=clock), clock


def spake_msg(host: PairingHost, code: str) -> bytes:
    from spake2 import SPAKE2_A
    id_a, id_b = pairing.identities(host.fp)
    return SPAKE2_A(code.encode(), idA=id_a, idB=id_b).start()


class PairingLimitTests(unittest.TestCase):
    def test_lockout_hides_the_code_and_does_not_issue_another(self):
        rig = Rig(self)
        code = rig.svc.pairing.show_code()
        for _ in range(MAX_TRIES):
            with self.assertRaises(pairing.PairError):
                client_pair("127.0.0.1", rig.port, wrong_code(code), "X")
        self.assertIsNone(rig.svc.pairing.current())  # no fresh code with fresh tries
        self.assertTrue(any("locked out" in e or "closed" in e for e in rig.svc.pairing.events))
        with rig.http() as h:  # the routes do not exist until the owner shows a code again
            self.assertEqual(h.post("/pair/start", json={"msg": "00"}).status_code, 404)
        self.assertEqual(rig.store.devices(), [])

    def test_owner_must_wait_a_growing_cooldown_before_showing_another_code(self):
        host, clock = host_for_unit()
        for round_no, wait in enumerate((30, 60, 120)):
            code = host.show_code()
            for i in range(MAX_TRIES):
                clock.advance(10)  # stay under the rate caps
                host.start(spake_msg(host, wrong_code(code)), f"s{round_no}-{i}")
            clock.advance(10)
            with self.assertRaises(PairingError) as cm:
                host.start(spake_msg(host, wrong_code(code)), "s")
            self.assertEqual(cm.exception.status, 429)
            self.assertIsNone(host.current())
            clock.advance(wait - 1)
            with self.assertRaises(PairingError):
                host.show_code()
            clock.advance(2)
        host.show_code()  # waited long enough

    def test_guesses_cannot_exceed_five_per_owner_click(self):
        host, clock = host_for_unit()
        code = host.show_code()
        spent = 0
        for i in range(500):  # an attacker hammering for a long time without the owner doing anything
            clock.advance(7)
            try:
                host.start(spake_msg(host, wrong_code(code)), f"ip{i % 50}")
                spent += 1
            except PairingError:
                pass
        self.assertEqual(spent, MAX_TRIES)
        self.assertIsNone(host.current())

    def test_malformed_starts_neither_spend_tries_nor_rotate_the_code(self):
        host, clock = host_for_unit()
        code = host.show_code()
        for _ in range(5):
            with self.assertRaises(PairingError) as cm:
                host.start(b"", "a")
            self.assertEqual(cm.exception.status, 400)
        self.assertEqual(host.current()["code"], code)
        self.assertEqual(host.current()["tries_left"], MAX_TRIES)

    def test_malformed_starts_still_count_against_the_rate_cap(self):
        host, clock = host_for_unit()
        host.show_code()
        for _ in range(pairing.SOURCE_PER_MINUTE):
            with self.assertRaises(PairingError) as cm:
                host.start(b"", "a")
            self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(PairingError) as cm:
            host.start(b"", "a")
        self.assertEqual(cm.exception.status, 429)
        clock.advance(61)
        with self.assertRaises(PairingError) as cm:
            host.start(b"", "a")
        self.assertEqual(cm.exception.status, 400)  # the window moved on

    def test_malformed_http_requests_count_too(self):
        rig = Rig(self)
        rig.svc.pairing.show_code()
        with rig.http() as h:
            codes = [h.post("/pair/start", json={"msg": "zz"}).status_code for _ in range(pairing.SOURCE_PER_MINUTE + 2)]
        self.assertEqual(codes[:pairing.SOURCE_PER_MINUTE], [400] * pairing.SOURCE_PER_MINUTE)
        self.assertEqual(codes[pairing.SOURCE_PER_MINUTE:], [429, 429])

    def test_global_cap_holds_across_sources(self):
        host, clock = host_for_unit()
        host.show_code()
        for i in range(pairing.GLOBAL_PER_MINUTE):
            with self.assertRaises(PairingError) as cm:
                host.start(b"", f"src{i}")
            self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(PairingError) as cm:
            host.start(b"", "fresh-source")
        self.assertEqual(cm.exception.status, 429)

    def test_hourly_caps(self):
        host, clock = host_for_unit()
        statuses = []
        for _ in range(pairing.SOURCE_PER_HOUR + 1):
            clock.advance(61)  # never more than one a minute, so only the hourly cap can bite
            host.show_code()
            try:
                host.start(b"", "a")
            except PairingError as exc:
                statuses.append(exc.status)
        self.assertEqual(statuses.count(429), 1)
        self.assertEqual(statuses[-1], 429)

    def test_events_stay_bounded(self):
        host, clock = host_for_unit()
        for _ in range(80):
            host.show_code()
            clock.advance(pairing.CODE_LIFETIME_S + 1)
            host.current()
        self.assertEqual(len(host.events), 20)
        self.assertEqual(host.event_seq, 80)
        lines, seq = host.events_since(host.event_seq - 3)
        self.assertEqual((len(lines), seq), (3, 80))

    def test_pairing_window_closes_after_a_success(self):
        rig = Rig(self)
        rig.pair()
        self.assertIsNone(rig.svc.pairing.current())
        with rig.http() as h:
            self.assertEqual(h.post("/pair/start", json={"msg": "00"}).status_code, 404)

    def test_a_name_cut_at_60_characters_still_pairs(self):
        rig = Rig(self)
        code = rig.svc.pairing.show_code()
        client_pair("127.0.0.1", rig.port, code, "A" * 59 + " B" * 5)  # the cut lands on a space
        self.assertEqual(len(rig.store.devices()), 1)

    def test_device_names_lose_control_characters(self):
        rig = Rig(self)
        code = rig.svc.pairing.show_code()
        client_pair("127.0.0.1", rig.port, code, "EVIL\x1b[31m\u202e\nBOX\x07\u2028x")
        (dev,) = rig.store.devices()
        self.assertEqual(dev["name"], "EVIL[31m BOX x")
        for ch in dev["name"]:
            self.assertFalse(ord(ch) < 32 or ch == "\u202e", repr(dev["name"]))
        self.assertNotIn("\x1b", "".join(rig.svc.pairing.events))

    def test_cli_does_not_reshow_a_code_and_enter_does(self):
        from trigami.share import cli
        from trigami.share.host import ShareHost
        from trigami.share.cli import share_main

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        from .stub_server import StubServer
        stub = StubServer().start()
        self.addCleanup(stub.stop)
        reg = Path(tmp.name) / "models.toml"
        reg.write_text(f'[models.local]\nbase_url = "{stub.url}/v1"\nmodel = "m"\n', encoding="utf-8")
        hosts: list = []

        class Spy(ShareHost):
            def __init__(self, home):
                super().__init__(home)
                hosts.append(self)

        presses, quiet = [], []

        def key():
            if not presses and hosts and hosts[0].service and hosts[0].service.pairing.current() is None \
                    and any("Paired" in e for e in hosts[0].service.pairing.events):
                quiet.append(1)  # a few quiet loops go by first: nothing may re-show on its own
                if len(quiet) >= 5:
                    presses.append(1)
                    return True
            return False

        port = cli_free_port()

        def pair_once():
            end = time.monotonic() + 5
            while time.monotonic() < end:
                if hosts and hosts[0].service and hosts[0].service.pairing.current():
                    code = hosts[0].service.pairing.current()["code"]
                    client_pair("127.0.0.1", port, code, "LAPTOP")
                    return
                time.sleep(0.02)
        t = threading.Thread(target=pair_once)
        t.start()
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"TRIGAMI_HOME": str(Path(tmp.name) / "home")}), \
                mock.patch.object(cli, "ShareHost", Spy), contextlib.redirect_stdout(out):
            share_main(["--models", str(reg), "--model", "local", "--bind", "127.0.0.1", "--port", str(port)],
                       sleep=lambda s: time.sleep(0.05), stop_after=time.monotonic() + 2.5, poll_key=key)
        t.join()
        text = out.getvalue()
        self.assertIn("Paired LAPTOP.", text)
        self.assertIn("Pairing is closed", text)
        # one code at the start, one after the Enter press; none appeared by itself in between
        self.assertEqual(text.count("Pairing code:"), 2, text)
        self.assertEqual(presses, [1])


class FilteredBody(unittest.TestCase):
    def post(self, rig, token, body):
        with rig.http(token) as h:
            return h.post("/v1/chat/completions", json=body)

    def test_only_allowlisted_fields_reach_the_engine(self):
        from trigami.share.chatfilter import MAX_TOKENS_CAP
        rig = Rig(self)
        res = rig.pair()
        rig.stub.queue("/v1/chat/completions", CHAT)
        r = self.post(rig, res.token, {
            "model": "gpt-evil", "n": 8, "grammar": "root ::= x", "logit_bias": {"1": 100}, "chat_template_kwargs": {"a": 1},
            "max_tokens": 10 ** 9, "temperature": 0.2, "stream": False, "cache_prompt": True, "user": "x",
            "messages": [{"role": "user", "content": "hi", "extra": 1}]})
        self.assertEqual(r.status_code, 200)
        sent = [q for q in rig.stub.requests if q["path"] == "/v1/chat/completions"][0]["body"]
        self.assertEqual(sorted(sent), ["max_tokens", "messages", "model", "stream", "temperature"])
        self.assertEqual(sent["model"], "stub-model")
        self.assertEqual(sent["max_tokens"], MAX_TOKENS_CAP)
        self.assertEqual(sent["messages"], [{"role": "user", "content": "hi"}])

    def test_content_parts(self):
        rig = Rig(self)
        res = rig.pair()
        rig.stub.queue("/v1/chat/completions", CHAT)
        ok = [{"type": "text", "text": "what is this"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]
        self.assertEqual(self.post(rig, res.token, {"messages": [{"role": "user", "content": ok}]}).status_code, 200)
        for bad in ([{"type": "image_url", "image_url": {"url": "http://169.254.169.254/x"}}],
                    [{"type": "image_url", "image_url": {"url": "file:///etc/passwd"}}],
                    [{"type": "input_audio", "input_audio": {}}],
                    [{"type": "file", "file": {"file_id": "x"}}],
                    [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * (5 * 1024 * 1024)}}]):
            r = self.post(rig, res.token, {"messages": [{"role": "user", "content": bad}]})
            self.assertEqual(r.status_code, 400, bad[0]["type"])
        self.assertEqual(len([q for q in rig.stub.requests if q["path"] == "/v1/chat/completions"]), 1)

    def test_tools_and_streaming_options_survive(self):
        from trigami.share.chatfilter import ChatRefused, sanitize_chat
        body = sanitize_chat({"messages": [{"role": "assistant", "content": None, "tool_calls": [{"id": "1"}]},
                                           {"role": "tool", "content": "r", "tool_call_id": "1"}],
                              "tools": [{"type": "function", "function": {"name": "f"}}], "tool_choice": "auto",
                              "stream": True, "stream_options": {"include_usage": True, "x": 1}, "stop": ["a"],
                              "response_format": {"type": "json_object"}, "seed": 3, "top_p": 0.9}, "m")
        self.assertEqual(body["stream_options"], {"include_usage": True})
        self.assertEqual(body["model"], "m")
        self.assertIn("tools", body)
        with self.assertRaises(ChatRefused):
            sanitize_chat({"messages": "no"}, "m")
        with self.assertRaises(ChatRefused):
            sanitize_chat({"messages": [{"role": "root", "content": "x"}]}, "m")
        self.assertEqual(sanitize_chat({"max_tokens": 5.9}, "m")["max_tokens"], 5)


def raw_tls(rig, timeout=4.0):
    ctx = certs.pinned_context(rig.cert_pem)
    s = socket.create_connection(("127.0.0.1", rig.port), timeout=timeout)
    return ctx.wrap_socket(s, server_hostname="127.0.0.1")


class ExhaustionTests(unittest.TestCase):
    def test_connection_cap_closes_the_extra_sockets(self):
        rig = Rig(self, max_connections=2, request_deadline_s=6)
        held = [socket.create_connection(("127.0.0.1", rig.port)) for _ in range(2)]
        self.addCleanup(lambda: [s.close() for s in held])
        time.sleep(0.4)
        extra = socket.create_connection(("127.0.0.1", rig.port), timeout=3)
        self.addCleanup(extra.close)
        try:
            self.assertEqual(extra.recv(1), b"")  # closed by the server at once
        except (ConnectionResetError, ConnectionAbortedError):
            pass
        held[0].close()  # a free slot: a normal request works again
        time.sleep(0.3)
        res = None
        for _ in range(20):
            try:
                with rig.http() as h:
                    res = h.get("/status")
                break
            except httpx.HTTPError:
                time.sleep(0.2)
        self.assertEqual(res.status_code, 401)

    def test_silent_connection_is_dropped_at_the_deadline(self):
        rig = Rig(self, request_deadline_s=0.6)
        s = socket.create_connection(("127.0.0.1", rig.port), timeout=5)
        self.addCleanup(s.close)
        t0 = time.monotonic()
        try:
            self.assertEqual(s.recv(1), b"")
        except (ConnectionResetError, ConnectionAbortedError):
            pass
        self.assertLess(time.monotonic() - t0, 4.0)

    def test_trickled_headers_are_cut_off_by_one_clock(self):
        rig = Rig(self, request_deadline_s=1.0)
        tls = raw_tls(rig, timeout=6)
        self.addCleanup(tls.close)
        t0 = time.monotonic()
        dead = False
        try:
            tls.sendall(b"GET /status HTTP/1.1\r\n")
            for _ in range(40):  # one byte every 0.2 s would outlast any per-read timeout
                time.sleep(0.2)
                tls.sendall(b"X")
        except (OSError, ssl.SSLError):
            dead = True
        self.assertTrue(dead)
        self.assertLess(time.monotonic() - t0, 5.0)

    def test_pair_bodies_are_capped_at_4_kib(self):
        rig = Rig(self)
        rig.svc.pairing.show_code()
        with rig.http() as h:
            r = h.post("/pair/start", content=b"{" + b" " * 5000 + b"}")
            self.assertEqual(r.status_code, 413)
            r = h.post("/pair/finish", content=b"{" + b" " * 5000 + b"}")
            self.assertEqual(r.status_code, 413)
            r = h.post("/nope", content=b" " * 5000)
            self.assertEqual(r.status_code, 413)
        self.assertEqual(rig.svc.pairing.current()["tries_left"], MAX_TRIES)

    def test_unauthenticated_chat_is_refused_before_the_body_is_read(self):
        rig = Rig(self)
        tls = raw_tls(rig, timeout=3)
        self.addCleanup(tls.close)
        tls.sendall(b"POST /v1/chat/completions HTTP/1.0\r\nHost: x\r\nContent-Length: 8000000\r\n\r\n")  # no body follows
        t0 = time.monotonic()
        reply = b""
        while b"\r\n\r\n" not in reply:
            chunk = tls.recv(4096)
            if not chunk:
                break
            reply += chunk
        self.assertTrue(reply.startswith(b"HTTP/1.0 401"), reply[:40])
        self.assertLess(time.monotonic() - t0, 2.0)

    def test_authenticated_chat_still_works_and_bad_token_with_a_body_gets_401(self):
        rig = Rig(self)
        res = rig.pair()
        rig.stub.queue("/v1/chat/completions", CHAT)
        with rig.http("wrong") as h:
            self.assertEqual(h.post("/v1/chat/completions", json={"messages": []}).status_code, 401)
        with rig.http(res.token) as h:
            self.assertEqual(h.post("/v1/chat/completions", json={"messages": []}).status_code, 200)


class WakeFixes(unittest.TestCase):
    def test_an_exited_start_process_means_the_engine_is_not_ours(self):
        clock = Clock()
        up = {"v": False}
        stopped = []

        class Dead:
            def poll(self):
                return 1

        def spawn(argv):
            up["v"] = True  # the engine was already coming up from somewhere else
            return Dead()
        w = Wake(lambda: up["v"], ["e"], ["s"], idle_s=5, clock=clock, sleep=lambda s: clock.advance(s), spawn=spawn,
                 run_stop=stopped.append)
        w.begin()
        w.end()
        self.assertFalse(w.started_by_us)
        clock.advance(10_000)
        self.assertFalse(w.tick())
        w.close()
        self.assertEqual(stopped, [])

    def test_a_start_command_that_dies_fails_fast(self):
        clock = Clock()

        class Dead:
            def poll(self):
                return 3
        w = Wake(lambda: False, ["e"], [], clock=clock, sleep=lambda s: clock.advance(s), spawn=lambda a: Dead(),
                 wake_timeout_s=300)
        with self.assertRaises(WakeError) as cm:
            w.begin()
        self.assertIn("ended", str(cm.exception))
        self.assertLess(clock() - 1000.0, 5.0)

    def test_a_live_start_process_is_ours(self):
        clock = Clock()
        n = {"i": 0}

        class Live:
            def poll(self):
                return None

            def terminate(self):
                n["i"] = -1

        def probe():
            n["i"] += 1
            return n["i"] > 2
        w = Wake(probe, ["e"], [], idle_s=5, clock=clock, sleep=lambda s: clock.advance(s), spawn=lambda a: Live())
        w.begin()
        w.end()
        self.assertTrue(w.started_by_us)
        clock.advance(10)
        self.assertTrue(w.tick())
        self.assertEqual(n["i"], -1)  # terminated

    def test_a_busy_engine_that_times_out_is_up_and_is_not_started_twice(self):
        rig = Rig(self)
        spawned = []
        rig.svc.wake = Wake(rig.svc._probe, ["engine"], [], spawn=spawned.append)
        with mock.patch.object(rig.svc._probe_client, "get", side_effect=httpx.ReadTimeout("slow")):
            self.assertTrue(rig.svc._probe())
            rig.svc.wake.begin()
            rig.svc.wake.end()
        with mock.patch.object(rig.svc._probe_client, "get", side_effect=httpx.ConnectError("down")):
            self.assertFalse(rig.svc._probe())
        self.assertEqual(spawned, [])

    def test_a_request_arriving_during_the_stop_waits_and_wakes_the_engine_again(self):
        clock = Clock()
        eng = FakeEngine(None, delay=1)
        in_stop, go = threading.Event(), threading.Event()

        def slow_stop(argv):
            in_stop.set()
            go.wait(5)
            eng.stop(argv)
        w = Wake(eng.probe, ["engine"], ["stop"], idle_s=60, clock=clock, sleep=lambda s: time.sleep(0.01),
                 spawn=eng.spawn, run_stop=slow_stop)
        w.begin()
        w.end()
        clock.advance(61)
        ticker = threading.Thread(target=w.tick)
        ticker.start()
        self.assertTrue(in_stop.wait(3))
        done = threading.Event()

        def late():
            w.begin()
            done.set()
        rider = threading.Thread(target=late)
        rider.start()
        self.assertFalse(done.wait(0.4))  # it must not slip through while the engine is going down
        go.set()
        ticker.join(5)
        rider.join(5)
        self.assertTrue(done.is_set())
        self.assertEqual(w.starts, 2)  # woken again, not served by a dying engine
        self.assertEqual(w.active, 1)
        self.assertTrue(w.started_by_us)

    def test_a_request_that_started_first_keeps_the_engine(self):
        clock = Clock()
        eng = FakeEngine(None, delay=0)
        w = Wake(eng.probe, ["engine"], ["stop"], idle_s=60, clock=clock, sleep=lambda s: clock.advance(s),
                 spawn=eng.spawn, run_stop=eng.stop)
        w.begin()
        w.end()
        clock.advance(500)
        w.begin()  # counted before the idle decision
        self.assertFalse(w.tick())
        self.assertEqual(eng.stopped, [])


class IdleSetting(unittest.TestCase):
    def make(self, idle_s):
        clock = Clock()
        eng = FakeEngine(None, delay=0)
        w = Wake(eng.probe, ["engine"], ["stop"], idle_s=idle_s, clock=clock, sleep=lambda s: clock.advance(s),
                 spawn=eng.spawn, run_stop=eng.stop)
        w.begin()
        w.end()
        return w, eng, clock

    def test_the_default_is_ten_minutes(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(ShareStore(Path(d)).config()["idle_minutes"], 10)
            self.assertEqual(ShareService_default_idle(), 600.0)

    def test_a_new_value_applies_to_a_running_wake_at_once(self):
        w, eng, clock = self.make(600)
        clock.advance(300)
        self.assertFalse(w.tick())
        w.set_idle(120)  # shorter than the time already idle: due now
        self.assertTrue(w.tick())
        self.assertEqual(eng.stopped, [["stop"]])

    def test_never(self):
        w, eng, clock = self.make(600)
        w.set_idle(None)
        clock.advance(10 ** 7)
        self.assertFalse(w.tick())
        w.set_idle(60)  # and back again
        self.assertTrue(w.tick())

    def test_only_an_engine_sharing_started_is_stopped(self):
        clock = Clock()
        stopped = []
        w = Wake(lambda: True, ["engine"], ["stop"], idle_s=1, clock=clock, run_stop=stopped.append)
        w.begin()
        w.end()
        w.set_idle(1)
        clock.advance(1000)
        self.assertFalse(w.tick())
        self.assertEqual(stopped, [])

    def test_the_poke_wakes_the_timer_thread(self):
        w, eng, clock = self.make(600)
        clock.advance(300)
        w.start_timer(every_s=30)  # would not look again for 30 s
        self.addCleanup(w.close)
        w.set_idle(60)
        end = time.monotonic() + 3
        while time.monotonic() < end and not eng.stopped:
            time.sleep(0.02)
        self.assertEqual(eng.stopped, [["stop"]])

    def test_saved_in_the_share_config_and_validated(self):
        with tempfile.TemporaryDirectory() as d:
            store = ShareStore(Path(d))
            for v in (1, 25, 120, 0):
                store.save_config({"idle_minutes": v})
                self.assertEqual(ShareStore(Path(d)).config()["idle_minutes"], v)  # survives a restart
            for bad in (-1, 121, 1.5, "never", True, None):
                with self.assertRaises(ShareError, msg=repr(bad)):
                    store.save_config({"idle_minutes": bad})
            self.assertEqual(store.config()["idle_minutes"], 0)

    def test_service_and_host_follow_the_setting(self):
        rig = Rig(self, idle_s=600.0)
        rig.svc.set_idle_minutes(7)
        self.assertEqual(rig.svc.wake.idle_s, 420.0)
        rig.svc.set_idle_minutes(0)
        self.assertIsNone(rig.svc.wake.idle_s)

    def test_cli_flag(self):
        from trigami.share.cli import share_main
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        from .stub_server import StubServer
        stub = StubServer().start()
        self.addCleanup(stub.stop)
        reg = Path(tmp.name) / "models.toml"
        reg.write_text(f'[models.local]\nbase_url = "{stub.url}/v1"\nmodel = "m"\n', encoding="utf-8")
        with mock.patch.dict(os.environ, {"TRIGAMI_HOME": str(Path(tmp.name) / "home")}):
            def run(*a):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    try:
                        code = share_main(["--models", str(reg), *a], sleep=lambda s: time.sleep(0.02),
                                          stop_after=time.monotonic() + 0.15, poll_key=lambda: False)
                    except SystemExit as exc:
                        code = exc.code
                return code, err.getvalue()
            def base():
                return ["--model", "local", "--bind", "127.0.0.1", "--port", str(cli_free_port())]
            self.assertEqual(run(*base(), "--idle-minutes", "never")[0], 0)
            self.assertEqual(ShareStore(Path(tmp.name) / "home").config()["idle_minutes"], 0)
            self.assertEqual(run(*base(), "--idle-minutes", "25")[0], 0)
            self.assertEqual(ShareStore(Path(tmp.name) / "home").config()["idle_minutes"], 25)
            code, err = run(*base(), "--idle-minutes", "500")
            self.assertEqual(code, 2)
            self.assertIn("120", err)
            self.assertNotEqual(run(*base(), "--idle-minutes", "soon")[0], 0)


def ShareService_default_idle():
    import inspect

    from trigami.share.service import ShareService
    return inspect.signature(ShareService.__init__).parameters["idle_s"].default


class ShareGuiTests(GuiCase):
    def setUp(self):
        super().setUp()
        self.secrets = FakeSecrets()
        from trigami.share import client
        client.use_secret_store(self.secrets)
        self.addCleanup(client.use_secret_store, None)
        self.stub.get_json["/v1/models"] = MODELS
        self.addCleanup(self.stub.get_json.clear)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.base = {"model": "stub", "bind": ["127.0.0.1"], "port": self.port, "label": "T"}

    def audit(self):
        from trigami.config import audit_log_path
        p = audit_log_path(self.home)
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

    def test_wake_command_changes_need_confirmation_and_are_audited(self):
        wake = {"wake_start": ["C:\\tools\\server.exe", "-m", "x.gguf"], "wake_stop": []}
        s, _h, b = self.c.put("/api/share", {**self.base, **wake})
        self.assertEqual(s, 400)
        self.assertIn("confirmation", b["error"])
        self.assertEqual(self.c.get("/api/share")[2]["config"].get("wake_start"), [])
        s, _h, b = self.c.put("/api/share", {**self.base, **wake, "confirmed": True})
        self.assertEqual(s, 200, b)
        self.assertEqual(b["config"]["wake_start"], wake["wake_start"])
        entries = [e for e in self.audit() if e["tool"] == "share_config"]
        self.assertEqual([e["verdict"] for e in entries], ["deny", "allow"])
        self.assertIn("server.exe", entries[-1]["args"]["wake_start"])
        self.assertTrue(entries[-1]["confirmed"])
        # Saving the same commands again is not a change: no prompt needed.
        s, _h, b = self.c.put("/api/share", {**self.base, **wake})
        self.assertEqual(s, 200, b)

    def test_every_change_is_audited_even_without_wake_commands(self):
        self.assertEqual(self.c.put("/api/share", {"idle_minutes": 33})[0], 200)
        entries = [e for e in self.audit() if e["tool"] == "share_config"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["args"]["idle_minutes"], 33)

    @needs_pro
    def test_wake_commands_cannot_be_changed_over_a_remote_gui(self):
        self.inst.app.bind_host = "100.64.1.2"
        s, _h, b = self.c.put("/api/share", {"wake_start": ["calc.exe"], "confirmed": True})
        self.assertEqual(s, 403)
        self.assertEqual(self.c.get("/api/share")[2]["config"]["wake_start"], [])
        self.assertEqual(self.audit()[-1]["verdict"], "deny")
        self.assertEqual(self.c.put("/api/share", {"idle_minutes": 5})[0], 200)  # other settings are fine

    def test_idle_minutes_follow_a_running_share_without_a_restart(self):
        self.assertEqual(self.c.put("/api/share", self.base)[0], 200)
        self.assertEqual(self.c.post("/api/share/start")[0], 200)
        self.addCleanup(lambda: self.c.post("/api/share/stop"))
        svc = self.inst.app._share_host.service
        self.assertEqual(svc.wake.idle_s, 600.0)
        s, _h, b = self.c.put("/api/share", {"idle_minutes": 45})
        self.assertEqual((s, b["config"]["idle_minutes"], svc.wake.idle_s), (200, 45, 2700.0))
        self.c.put("/api/share", {"idle_minutes": 0})
        self.assertIsNone(svc.wake.idle_s)
        self.assertEqual(self.c.put("/api/share", {"idle_minutes": 121})[0], 400)

    def test_show_code_during_cooldown_is_a_plain_429(self):
        self.c.put("/api/share", self.base)
        self.c.post("/api/share/start")
        self.addCleanup(lambda: self.c.post("/api/share/stop"))
        pr = self.inst.app._share_host.service.pairing
        pr._cooldown_until = pr._clock() + 100
        s, _h, b = self.c.post("/api/share/code")
        self.assertEqual(s, 429)
        self.assertIn("Wait", b["error"])

    def test_pair_host_must_be_an_address_or_a_name(self):
        with mock.patch("trigami.share.pairing.client_pair", side_effect=AssertionError("must not connect")):
            for bad in ("a b", "x/y", "http://h", "h:80", "-bad.com", "a..b", "u@h", "a\x1b[31m", ""):
                s, _h, r = self.c.post("/api/pair", {"host": bad, "code": "123456"})
                self.assertEqual(s, 400, bad)
                self.assertIn("address", r["error"], bad)

    def test_the_slider_is_on_the_share_screen(self):
        js = self.c.get("/app.js")[2].decode("utf-8")
        for needle in ('type: "range"', 'id: "sh-idle"', "Shut down the model after", "Never shut the model down",
                       "askTyped(", "confirmed = true"):
            self.assertIn(needle, js)

    # ---- (i) shared token kept while anything still uses it ----------------------------------------------
    def pair_as(self, name):
        self.c.put("/api/share", self.base)
        b = self.c.post("/api/share/start")[2]
        self.addCleanup(lambda: self.c.post("/api/share/stop"))
        self.stub.queue("/v1/chat/completions", CHAT)
        s, _h, r = self.c.post("/api/pair", {"host": "127.0.0.1", "port": self.port, "code": b["pairing"]["code"], "name": name})
        self.assertEqual(s, 200, r)

    def test_deleting_one_pair_entry_keeps_the_token_while_another_registry_uses_it(self):
        self.pair_as("first")
        entry = [e for e in self.c.get("/api/models")[2]["entries"] if e["name"] == "first"][0]
        # another project's own models.toml refers to the same paired computer
        project = self.dir / "other-project"
        project.mkdir()
        (project / "models.toml").write_text(
            f'[models.theirs]\nbase_url = "{entry["base_url"]}"\nmodel = "{entry["model"]}"\npair = "{entry["pair"]}"\n',
            encoding="utf-8")
        self.inst.app.projects.add("other", str(project))
        self.assertEqual(self.c.delete("/api/models/first")[0], 200)
        self.assertTrue(self.secrets.data, "the token was deleted while another project still uses it")

    def test_deleting_the_last_user_of_a_pair_forgets_the_token(self):
        self.pair_as("first")
        entry = [e for e in self.c.get("/api/models")[2]["entries"] if e["name"] == "first"][0]
        body = {k: entry[k] for k in ("base_url", "protocol", "model", "pair", "timeout", "max_tokens")}
        self.assertEqual(self.c.put("/api/models/second", body)[0], 200)
        self.assertEqual(self.c.delete("/api/models/first")[0], 200)
        self.assertTrue(self.secrets.data)
        self.assertEqual(self.c.delete("/api/models/second")[0], 200)
        self.assertEqual(self.secrets.data, {})


class LowItems(unittest.TestCase):
    def test_certificate_is_not_a_certificate_authority(self):
        from cryptography import x509
        cert_pem, _k = certs.generate("T", ["127.0.0.1"])
        cert = x509.load_pem_x509_certificate(cert_pem.encode())
        self.assertFalse(cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
        self.assertFalse(cert.extensions.get_extension_for_class(x509.KeyUsage).value.key_cert_sign)

    def test_pinned_context_still_connects_to_the_pinned_host(self):
        rig = Rig(self)
        with rig.http() as h:
            self.assertEqual(h.get("/status").status_code, 401)  # TLS worked; no token

    def test_the_fingerprint_is_compared_after_every_handshake(self):
        a, b = Rig(self), Rig(self)
        ctx = certs.pinned_context(a.cert_pem)
        ctx.load_verify_locations(cadata=b.cert_pem)  # the chain check alone would now accept B
        with httpx.Client(base_url=f"https://127.0.0.1:{b.port}", verify=ctx, trust_env=False, timeout=5) as h:
            with self.assertRaises(httpx.ConnectError):
                h.get("/status")
        ok = certs.pinned_context(a.cert_pem)
        with httpx.Client(base_url=f"https://127.0.0.1:{a.port}", verify=ok, trust_env=False, timeout=5) as h:
            self.assertEqual(h.get("/status").status_code, 401)

    def test_the_secret_store_probe_cannot_collide_with_a_host_id(self):
        seen = []

        class Rec:
            kind = "rec"

            def __init__(self):
                self.d = {}

            def get(self, account):
                seen.append(("get", account))
                return self.d.get(account)

            def set(self, account, value):
                seen.append(("set", account))
                self.d[account] = value

            def delete(self, account):
                seen.append(("delete", account))
                self.d.pop(account, None)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(secret_store.sys, "platform", "win32"), \
                mock.patch.object(secret_store, "WindowsCredentials", Rec):
            store = secret_store.default_store(Path(d))
        self.assertIsInstance(store.primary, Rec)  # layered over the private file
        self.assertEqual({a for _op, a in seen}, {"__probe__"})
        from trigami.share.store import valid_host_id
        self.assertFalse(valid_host_id("__probe__"))

    def fake_zeroconf(self):
        calls = {"zeroconf": [], "info": [], "registered": []}

        class FakeZc:
            def __init__(self, **kw):
                calls["zeroconf"].append(kw)

            def register_service(self, info):
                calls["registered"].append(info)

            def unregister_service(self, info):
                pass

            def close(self):
                pass

            def get_service_info(self, type_, name, timeout=3000):
                if name.startswith("bad"):
                    return None
                if name.startswith("boom"):
                    raise RuntimeError("odd record")
                return FakeInfo(name)

        class FakeInfo:
            port = 8765
            properties = {b"name": b"DEVBOX", b"id": b"AB12-CD34"}

            def __init__(self, name):
                self.name = name

            def parsed_addresses(self):
                return ["192.168.1.9", "fd00::9"] if self.name.startswith("ok") else ["10.0.0.7"]

            @property
            def addresses(self):  # the old way: must not be used
                raise AssertionError("use parsed_addresses()")

        class FakeBrowser:
            def __init__(self, zc, type_, listener):
                for n in ("bad._x", "boom._x", "ok._x", "plain._x"):
                    listener.add_service(zc, type_, n)

            def cancel(self):
                pass

        class FakeServiceInfo:
            def __init__(self, *a, **kw):
                calls["info"].append(kw)

        z = SimpleNamespace(Zeroconf=FakeZc, ServiceBrowser=FakeBrowser, ServiceInfo=FakeServiceInfo)
        backend = discovery._ZeroconfBackend.__new__(discovery._ZeroconfBackend)
        backend.z = z
        return backend, calls

    def test_zeroconf_announces_only_on_the_bound_interfaces(self):
        backend, calls = self.fake_zeroconf()
        handle = discovery.advertise("DEVBOX", ["127.0.0.1", "192.168.1.20"], 8765, "AB12-CD34", backend=backend)
        self.assertEqual(calls["zeroconf"], [{"interfaces": ["192.168.1.20"]}])
        self.assertEqual(len(calls["registered"]), 1)
        handle.close()
        self.assertIsNone(discovery.advertise("Q", ["127.0.0.1", "::1"], 1, "x", backend=backend))
        self.assertEqual(len(calls["zeroconf"]), 1)  # loopback only: nothing started

    def test_browse_uses_parsed_addresses_and_survives_a_bad_record(self):
        backend, calls = self.fake_zeroconf()
        found = backend.browse(0)
        self.assertEqual(sorted(h["address"] for h in found), ["10.0.0.7", "192.168.1.9", "fd00::9"])
        self.assertTrue(all(h["port"] == 8765 and h["name"] == "DEVBOX" for h in found))

    def test_host_names_are_checked(self):
        from trigami.share.store import check_host
        for good in ("100.64.1.2", "::1", "[fe80::1]", "devbox", "host-1.example.com", "localhost", "a.b."):
            check_host(good)
        for bad in ("", "a b", "x/y", "http://h", "h:80", "-bad.com", "a..b", "u@h", "a\x1b[31m", "a" * 300,
                    "bad_name", "1.2.3.999.x_"):
            with self.assertRaises(ShareError, msg=repr(bad)):
                check_host(bad)

    def test_pair_command_refuses_a_bad_host(self):
        from trigami.share.cli import pair_main
        err = io.StringIO()
        with contextlib.redirect_stderr(err), \
                mock.patch("trigami.share.pairing.client_pair", side_effect=AssertionError("must not connect")):
            code = pair_main(["bad_host.example", "--code", "123456"])
        self.assertEqual(code, 2)
        self.assertIn("address", err.getvalue())

    def test_plain_text_filter_strips_escapes_and_bidi(self):
        from trigami.share.cli import _plain
        self.assertEqual(_plain("a\x1b[31mb\u202ec\nd\x07"), "a[31mbc\nd")

    def test_dependencies_are_pinned(self):
        data = tomllib.loads((Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8"))
        extra = data["project"]["optional-dependencies"]["share"]
        self.assertIn("spake2>=0.9,<0.10", extra)
        self.assertIn("cryptography>=42", extra)



class ThinkingControlsThroughTheShareTests(unittest.TestCase):
    def test_budget_and_effort_pass_through_bounded(self):
        from trigami.share.chatfilter import ChatRefused, sanitize_chat
        out = sanitize_chat({"messages": [], "reasoning_budget_tokens": 4096, "reasoning_effort": "high", "max_tokens": 6144}, "m")
        self.assertEqual(out["reasoning_budget_tokens"], 4096)
        self.assertEqual(out["reasoning_effort"], "high")
        self.assertEqual(sanitize_chat({"messages": [], "reasoning_budget_tokens": 10 ** 9}, "m")["reasoning_budget_tokens"], 65536)
        with self.assertRaises(ChatRefused):
            sanitize_chat({"messages": [], "reasoning_effort": "max"}, "m")

    def test_a_paired_entry_may_declare_a_reasoning_mode(self):
        from trigami.registry import _parse_entry as parse_entry
        e = parse_entry("shared", {"base_url": "https://192.0.2.20:8765/v1", "protocol": "openai", "model": "m",
                                   "pair": "devbox", "reasoning": "budget_tokens"})
        self.assertEqual(e.reasoning, "budget_tokens")

if __name__ == "__main__":
    unittest.main()
