"""The share host: pairing, authentication, the proxy, limits and wake on demand.
Local only: stub engine and listener on random 127.0.0.1 ports, a temp home."""

from __future__ import annotations

import json
import time
import unittest

import httpx

from .stub_server import Sse
from trigami.share import certs
from trigami.share.pairing import MAX_TRIES, PairError, client_pair
from trigami.share.service import ShareService
from trigami.share.store import ShareError, ShareStore, check_bind
from trigami.share.wake import Wake, WakeError

from .share_harness import CHAT, MODELS, Rig, TlsRelay, wrong_code


class PairingTests(unittest.TestCase):
    def test_right_code_pairs_and_token_works(self):
        rig = Rig(self)
        res = rig.pair()
        self.assertEqual(res.host_name, "TESTBOX")
        self.assertEqual(res.model, "stub-model")
        self.assertEqual(certs.fingerprint_pem(res.cert_pem), rig.svc.fingerprint)
        with rig.http(res.token) as h:
            r = h.get("/status")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["model"], "stub-model")
        self.assertEqual(len(rig.store.devices()), 1)

    def test_only_the_hash_is_stored(self):
        rig = Rig(self)
        res = rig.pair()
        raw = (rig.store.dir / "devices.json").read_text()
        self.assertNotIn(res.token, raw)
        self.assertIn("hash", raw)
        for f in rig.store.dir.iterdir():
            self.assertNotIn(res.token.encode(), f.read_bytes(), f.name)

    def test_wrong_code_is_refused_and_spends_a_try(self):
        rig = Rig(self)
        code = rig.svc.pairing.show_code()
        with self.assertRaises(PairError):
            client_pair("127.0.0.1", rig.port, wrong_code(code), "X")
        self.assertEqual(rig.svc.pairing.current()["tries_left"], MAX_TRIES - 1)
        self.assertEqual(rig.store.devices(), [])

    def test_no_code_on_screen_means_404(self):
        rig = Rig(self)
        with rig.http() as h:
            self.assertEqual(h.post("/pair/start", json={"msg": "00"}).status_code, 404)
            self.assertEqual(h.post("/pair/finish", json={}).status_code, 404)
        with self.assertRaises(PairError) as cm:
            client_pair("127.0.0.1", rig.port, "123456", "X")
        self.assertIn("not showing a pairing code", str(cm.exception))

    def test_expired_code(self):
        rig = Rig(self)
        code = rig.svc.pairing.show_code()
        rig.clock.advance(301)
        with self.assertRaises(PairError):
            client_pair("127.0.0.1", rig.port, code, "X")
        self.assertIsNone(rig.svc.pairing.current())

    def test_code_is_single_use(self):
        rig = Rig(self)
        code = rig.svc.pairing.show_code()
        client_pair("127.0.0.1", rig.port, code, "FIRST")
        with self.assertRaises(PairError):
            client_pair("127.0.0.1", rig.port, code, "SECOND")
        self.assertEqual(len(rig.store.devices()), 1)

    def test_lockout_after_five_wrong_tries_closes_pairing_until_the_owner_asks(self):
        rig = Rig(self)
        code = rig.svc.pairing.show_code()
        for _ in range(MAX_TRIES):
            with self.assertRaises(PairError):
                client_pair("127.0.0.1", rig.port, wrong_code(code), "X")
        self.assertIsNone(rig.svc.pairing.current())  # nothing on screen: no fresh tries for the guesser
        self.assertTrue(any("Too many wrong tries" in e for e in rig.svc.pairing.events))
        with self.assertRaises(PairError):  # the old code is dead even when typed right
            client_pair("127.0.0.1", rig.port, code, "X")
        self.assertEqual(rig.store.devices(), [])

    def test_abandoned_starts_count_toward_the_lockout(self):
        from spake2 import SPAKE2_A

        from trigami.share.pairing import identities
        rig = Rig(self)
        code = rig.svc.pairing.show_code()
        id_a, id_b = identities(rig.svc.fingerprint)
        with rig.http() as h:
            for _ in range(MAX_TRIES):
                a = SPAKE2_A(wrong_code(code).encode(), idA=id_a, idB=id_b)
                self.assertEqual(h.post("/pair/start", json={"msg": a.start().hex()}).status_code, 200)
            a = SPAKE2_A(wrong_code(code).encode(), idA=id_a, idB=id_b)
            r = h.post("/pair/start", json={"msg": a.start().hex()})
            self.assertEqual(r.status_code, 429)
        self.assertIsNone(rig.svc.pairing.current())  # locked out: closed until the owner shows a code

    def test_man_in_the_middle_cannot_pair_even_with_the_right_code(self):
        rig = Rig(self)
        relay = TlsRelay(self, rig.port)
        code = rig.svc.pairing.show_code()
        with self.assertRaises(PairError):
            client_pair("127.0.0.1", relay.port, code, "VICTIM")
        self.assertEqual(rig.store.devices(), [])
        self.assertEqual(rig.svc.pairing.current()["tries_left"], MAX_TRIES - 1)

    def test_bad_messages_do_not_crash_or_leak(self):
        rig = Rig(self)
        rig.svc.pairing.show_code()
        with rig.http() as h:
            for body in ({}, {"msg": "zz"}, {"msg": "41"}, {"msg": "41" + "00" * 32}):
                r = h.post("/pair/start", json=body)
                self.assertIn(r.status_code, (400, 200))
            r = h.post("/pair/finish", json={"sid": "nope", "name": "x", "proof": "00"})
            self.assertEqual(r.status_code, 404)


class AuthAndRoutesTests(unittest.TestCase):
    def test_missing_or_bad_token_is_401_with_nothing_leaked(self):
        rig = Rig(self)
        rig.pair()
        bodies = set()
        for token in ("", "wrong", "x" * 300):
            with rig.http(token) as h:
                for method, path in (("GET", "/status"), ("GET", "/v1/models"), ("POST", "/v1/chat/completions")):
                    r = h.request(method, path, json={"messages": []} if method == "POST" else None)
                    self.assertEqual(r.status_code, 401, (token[:5], path))
                    bodies.add(r.content)
        self.assertEqual(bodies, {b'{"error": "unauthorized"}'})
        self.assertEqual(rig.stub.requests, [])  # nothing reached the engine

    def test_basic_scheme_is_not_accepted(self):
        rig = Rig(self)
        res = rig.pair()
        with rig.http() as h:
            r = h.get("/status", headers={"Authorization": f"Basic {res.token}"})
        self.assertEqual(r.status_code, 401)

    def test_other_paths_are_404(self):
        rig = Rig(self)
        res = rig.pair()
        with rig.http(res.token) as h:
            for method, path in (("GET", "/"), ("GET", "/api/state"), ("POST", "/v1/completions"),
                                 ("POST", "/v1/embeddings"), ("GET", "/v1/files"), ("GET", "/../etc/passwd"),
                                 ("POST", "/v1/chat/completions/x")):
                r = h.request(method, path, content=b"{}" if method == "POST" else None)
                self.assertEqual(r.status_code, 404, path)
        with rig.http() as h:  # without a token too: unknown paths do not even reveal auth behavior
            self.assertEqual(h.get("/v1/embeddings").status_code, 404)

    def test_wrong_verb_on_a_known_path(self):
        rig = Rig(self)
        res = rig.pair()
        with rig.http(res.token) as h:
            self.assertEqual(h.post("/status", content=b"{}").status_code, 405)
            self.assertEqual(h.get("/v1/chat/completions").status_code, 405)

    def test_fingerprint_mismatch_is_refused(self):
        rig = Rig(self)
        other_cert, _ = certs.generate("other", ["127.0.0.1"])
        with rig.http("t", pin=other_cert) as h:
            with self.assertRaises(httpx.ConnectError):
                h.get("/status")

    def test_unpair_revokes_immediately(self):
        rig = Rig(self)
        res = rig.pair()
        with rig.http(res.token) as h:
            self.assertEqual(h.get("/status").status_code, 200)
            self.assertTrue(rig.store.unpair(res.device_id))
            self.assertEqual(h.get("/status").status_code, 401)
            self.assertEqual(h.get("/v1/models").status_code, 401)

    def test_models_lists_only_the_shared_model_without_waking_anything(self):
        rig = Rig(self)
        res = rig.pair()
        rig.stub.requests.clear()
        with rig.http(res.token) as h:
            r = h.get("/v1/models")
        self.assertEqual([m["id"] for m in r.json()["data"]], ["stub-model"])
        self.assertEqual([q for q in rig.stub.requests if q["path"] != "/v1/models"], [])


class ProxyTests(unittest.TestCase):
    def test_chat_is_proxied_with_model_overridden_and_no_credentials_forwarded(self):
        rig = Rig(self, upstream_key="UPSTREAM-KEY")
        res = rig.pair()
        rig.stub.queue("/v1/chat/completions", CHAT)
        with rig.http(res.token) as h:
            r = h.post("/v1/chat/completions", json={"model": "gpt-evil", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["choices"][0]["message"]["content"], "OK")
        sent = [q for q in rig.stub.requests if q["path"] == "/v1/chat/completions"][0]
        self.assertEqual(sent["body"]["model"], "stub-model")
        self.assertEqual(sent["headers"].get("Authorization"), "Bearer UPSTREAM-KEY")
        self.assertNotIn(res.token, json.dumps(sent["headers"]))

    def test_streaming_is_proxied_chunk_by_chunk(self):
        rig = Rig(self)
        res = rig.pair()
        frames = [("", {"choices": [{"delta": {"content": "he"}}]}),
                  ("", {"choices": [{"delta": {"content": "llo"}, "finish_reason": "stop"}]}), ("", "[DONE]")]
        rig.stub.queue("/v1/chat/completions", Sse(frames, stall_after=1))
        got = []
        with rig.http(res.token) as h:
            with h.stream("POST", "/v1/chat/completions", json={"messages": [], "stream": True}) as r:
                self.assertEqual(r.status_code, 200)
                self.assertIn("event-stream", r.headers["content-type"])
                it = r.iter_text()
                got.append(next(it))  # the first frame arrives while the engine is still stalled
                rig.stub.release.set()
                got.extend(it)
        text = "".join(got)
        self.assertIn('"he"', text)
        self.assertIn('"llo"', text)
        self.assertIn("[DONE]", text)

    def test_size_limit(self):
        rig = Rig(self, max_body=2000)
        res = rig.pair()
        with rig.http(res.token) as h:
            r = h.post("/v1/chat/completions", content=b"{" + b" " * 5000 + b"}")
        self.assertEqual(r.status_code, 413)
        self.assertEqual([q for q in rig.stub.requests if q["path"] == "/v1/chat/completions"], [])

    def test_bad_json_is_400(self):
        rig = Rig(self)
        res = rig.pair()
        with rig.http(res.token) as h:
            self.assertEqual(h.post("/v1/chat/completions", content=b"not json").status_code, 400)
            self.assertEqual(h.post("/v1/chat/completions", content=b"[1]").status_code, 400)

    def test_concurrency_limit(self):
        rig = Rig(self, max_concurrent=1)
        res = rig.pair()
        rig.stub.queue("/v1/chat/completions", Sse([("", {"choices": [{"delta": {"content": "a"}}]}),
                                                    ("", "[DONE]")], stall_after=1))
        with rig.http(res.token) as first, rig.http(res.token) as second:
            with first.stream("POST", "/v1/chat/completions", json={"messages": [], "stream": True}) as r:
                it = r.iter_text()
                next(it)
                busy = second.post("/v1/chat/completions", json={"messages": []})
                self.assertEqual(busy.status_code, 429)
                rig.stub.release.set()
                list(it)

    def test_upstream_error_text_is_passed_on_clipped_and_without_the_key(self):
        rig = Rig(self, upstream_key="UPSTREAM-KEY")
        res = rig.pair()
        rig.stub.queue("/v1/chat/completions",
                       (400, {"error": {"message": "malformed tool call: {oops UPSTREAM-KEY " + "x" * 400}}),
                       (500, {"error": "plain detail"}))
        with rig.http(res.token) as h:
            r = h.post("/v1/chat/completions", json={"messages": []})
            r2 = h.post("/v1/chat/completions", json={"messages": []})
        self.assertEqual(r.status_code, 502)
        msg = r.json()["error"]
        self.assertTrue(msg.startswith("the model returned HTTP 400: malformed tool call: {oops"), msg)
        self.assertNotIn("UPSTREAM-KEY", msg)
        self.assertLess(len(msg), 480)  # build 40: the middle is cut, the start and the end are kept
        self.assertEqual(r2.json()["error"], "the model returned HTTP 500: plain detail")

    def test_upstream_error_text_is_passed_on_when_streaming(self):
        rig = Rig(self)
        res = rig.pair()
        rig.stub.queue("/v1/chat/completions", (400, {"error": {"message": "malformed tool call: {bad"}}))
        with rig.http(res.token) as h:
            r = h.post("/v1/chat/completions", json={"messages": [], "stream": True})
        self.assertEqual(r.status_code, 502)
        self.assertEqual(r.json()["error"], "the model returned HTTP 400: malformed tool call: {bad")

    def test_engine_off_without_wake_is_a_plain_503(self):
        rig = Rig(self)
        res = rig.pair()
        rig.stub.get_json.clear()  # the engine stops answering
        with rig.http(res.token) as h:
            r = h.post("/v1/chat/completions", json={"messages": []})
            self.assertEqual(r.status_code, 503)
            self.assertEqual(h.get("/status").json()["state"], "off")


class ConfigTests(unittest.TestCase):
    def test_bind_all_and_names_are_refused(self):
        for bad in ("0.0.0.0", "::", "", "localhost", "example.com", "224.0.0.1"):
            with self.assertRaises(ShareError, msg=bad):
                check_bind(bad)
        self.assertEqual(check_bind("192.168.1.20"), "192.168.1.20")
        self.assertEqual(check_bind("100.64.1.2"), "100.64.1.2")

    def test_only_a_local_engine_can_be_shared(self):
        rig = Rig(self)
        with self.assertRaises(ShareError):
            ShareService(rig.store, upstream_base="https://api.example.com/v1", model_name="m",
                         binds=["127.0.0.1"], port=0, label="x")
        with self.assertRaises(ShareError):
            ShareService(rig.store, upstream_base=rig.stub.url + "/v1", model_name="m", binds=[], port=0, label="x")

    def test_argv_must_be_a_list_of_strings(self):
        s = ShareStore(Rig(self).home)
        with self.assertRaises(ShareError):
            s.save_config({"wake_start": "echo hi && del x"})
        self.assertEqual(s.save_config({"wake_start": ["prog", "--flag"]})["wake_start"], ["prog", "--flag"])

    def test_certificate_is_stable_across_restarts(self):
        rig = Rig(self)
        first = rig.svc.fingerprint
        again = ShareService(rig.store, upstream_base=rig.stub.url + "/v1", model_name="m", binds=["127.0.0.1"],
                             port=0, label="x")
        self.addCleanup(again.stop)
        self.assertEqual(again.fingerprint, first)


class FakeEngine:
    """Fake start and stop commands: starting makes the stub answer after `delay` probe polls."""

    def __init__(self, stub, delay=2):
        self.stub, self.delay = stub, delay
        self.spawned: list[list[str]] = []
        self.stopped: list[list[str]] = []
        self.polls = 0

    def probe(self) -> bool:
        if self.spawned:
            self.polls += 1
            return self.polls > self.delay
        return False

    def spawn(self, argv):
        self.spawned.append(argv)

    def stop(self, argv):
        self.stopped.append(argv)
        self.spawned = []
        self.polls = 0


class WakeTests(unittest.TestCase):
    def make(self, **kw):
        from .share_harness import Clock
        clock = Clock()
        eng = FakeEngine(None, kw.pop("delay", 2))
        w = Wake(eng.probe, ["engine", "--serve"], ["engine", "--stop"], idle_s=600, clock=clock,
                 sleep=lambda s: clock.advance(s), spawn=eng.spawn, run_stop=eng.stop, **kw)
        return w, eng, clock

    def test_wakes_once_and_reuses(self):
        w, eng, clock = self.make()
        pings = []
        w.begin(lambda: pings.append(1))
        w.end()
        w.begin()
        w.end()
        self.assertEqual(eng.spawned, [["engine", "--serve"]])
        self.assertEqual(w.starts, 1)
        self.assertGreaterEqual(len(pings), 1)  # keepalives went out while it woke

    def test_concurrent_requests_start_it_once(self):
        import threading
        w, eng, clock = self.make(delay=3)
        w._sleep = lambda s: time.sleep(0.01) or clock.advance(s)
        errs = []

        def go():
            try:
                w.begin()
                w.end()
            except Exception as exc:  # pragma: no cover
                errs.append(exc)
        ts = [threading.Thread(target=go) for _ in range(5)]
        [t.start() for t in ts]
        [t.join(10) for t in ts]
        self.assertEqual(errs, [])
        self.assertEqual(w.starts, 1)

    def test_idle_stop_only_after_the_idle_time_and_only_if_we_started_it(self):
        w, eng, clock = self.make()
        w.begin()
        w.end()
        clock.advance(599)
        self.assertFalse(w.tick())
        clock.advance(2)
        self.assertTrue(w.tick())
        self.assertEqual(eng.stopped, [["engine", "--stop"]])
        self.assertFalse(w.tick())  # nothing left to stop

    def test_busy_engine_is_not_stopped(self):
        w, eng, clock = self.make()
        w.begin()
        clock.advance(10_000)
        self.assertFalse(w.tick())
        w.end()
        clock.advance(601)
        self.assertTrue(w.tick())

    def test_an_engine_that_was_already_running_is_never_stopped(self):
        from .share_harness import Clock
        clock = Clock()
        stopped = []
        w = Wake(lambda: True, ["engine"], ["stop"], idle_s=5, clock=clock, run_stop=stopped.append)
        w.begin()
        w.end()
        clock.advance(10_000)
        self.assertFalse(w.tick())
        w.close()
        self.assertEqual(stopped, [])

    def test_no_start_command_is_a_plain_error(self):
        w = Wake(lambda: False)
        with self.assertRaises(WakeError):
            w.begin()

    def test_wake_timeout(self):
        from .share_harness import Clock
        clock = Clock()
        w = Wake(lambda: False, ["engine"], [], clock=clock, sleep=lambda s: clock.advance(s),
                 spawn=lambda a: None, wake_timeout_s=30)
        with self.assertRaises(WakeError):
            w.begin()

    def test_wake_through_the_service_sends_keepalives_then_the_answer(self):
        rig = Rig(self)
        res = rig.pair()
        eng = FakeEngine(rig.stub, delay=3)
        stub = rig.stub
        stub.get_json.clear()

        def spawn(argv):
            eng.spawn(argv)
            stub.get_json["/v1/models"] = MODELS  # the engine "comes up"
        wake = Wake(lambda: bool(stub.get_json.get("/v1/models")) and bool(eng.spawned), ["engine"], ["stop"],
                    idle_s=0.2, spawn=spawn, run_stop=eng.stop, sleep=lambda s: time.sleep(0.05), poll_s=0.05)
        rig.svc.wake = wake
        stub.queue("/v1/chat/completions", Sse([("", {"choices": [{"delta": {"content": "up"}, "finish_reason": "stop"}]}),
                                                ("", "[DONE]")]))
        with rig.http(res.token) as h:
            with h.stream("POST", "/v1/chat/completions", json={"messages": [], "stream": True}) as r:
                text = "".join(r.iter_text())
        self.assertIn('"up"', text)
        self.assertEqual(len(eng.spawned), 1)

    def test_failed_wake_after_200_is_an_sse_error_frame(self):
        rig = Rig(self)
        res = rig.pair()
        rig.stub.get_json.clear()
        rig.svc.wake = Wake(lambda: False, ["engine"], [], spawn=lambda a: None, sleep=lambda s: time.sleep(0.01),
                            poll_s=0.01, wake_timeout_s=0.1)
        with rig.http(res.token) as h:
            with h.stream("POST", "/v1/chat/completions", json={"messages": [], "stream": True}) as r:
                self.assertEqual(r.status_code, 200)
                text = "".join(r.iter_text())
        self.assertIn('"error"', text)
        self.assertIn(": waking", text)


class SlowEngineTests(unittest.TestCase):
    """A standby proxy in front of the engine holds the first byte for a long time (about 45 s on the
    real machine; scaled down here). Neither the host's clocks nor the caller may drop the request."""

    FRAME = Sse([("", {"choices": [{"delta": {"content": "up"}, "finish_reason": "stop"}]}), ("", "[DONE]")])

    def test_slow_first_byte_streams_keepalives_and_then_the_answer(self):
        rig = Rig(self, keepalive_s=0.2, request_deadline_s=0.4)
        res = rig.pair()
        rig.stub.first_byte_delay = 1.5
        rig.stub.queue("/v1/chat/completions", self.FRAME)
        t0 = time.monotonic()
        # the caller's read clock (0.8 s) is shorter than the wait: only the keep-alives save it
        with rig.http(res.token, timeout=0.8) as h:
            with h.stream("POST", "/v1/chat/completions", json={"messages": [], "stream": True}) as r:
                self.assertEqual(r.status_code, 200)
                text = "".join(r.iter_text())
        self.assertGreater(time.monotonic() - t0, 1.4)
        self.assertGreaterEqual(text.count(": waking"), 3)
        self.assertIn('"up"', text)

    def test_quick_answer_sends_no_keepalive(self):
        rig = Rig(self, keepalive_s=5.0)
        res = rig.pair()
        rig.stub.queue("/v1/chat/completions", self.FRAME)
        with rig.http(res.token) as h:
            with h.stream("POST", "/v1/chat/completions", json={"messages": [], "stream": True}) as r:
                text = "".join(r.iter_text())
        self.assertNotIn("waking", text)
        self.assertIn('"up"', text)

    def test_slow_first_byte_without_streaming_is_not_cut_by_the_stage_clock(self):
        rig = Rig(self, request_deadline_s=0.4)
        res = rig.pair()
        rig.stub.first_byte_delay = 1.2
        rig.stub.queue("/v1/chat/completions", CHAT)
        with rig.http(res.token, timeout=10) as h:
            r = h.post("/v1/chat/completions", json={"messages": []})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["choices"][0]["message"]["content"], "OK")

    def _settled(self, rig, what):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            if rig.svc.slots._value == 4 and rig.svc.wake.active == 0:
                return
            time.sleep(0.05)
        self.fail(f"{what}: slot or busy count was left behind (slots={rig.svc.slots._value}, active={rig.svc.wake.active})")

    def test_a_caller_that_gives_up_mid_wait_leaves_nothing_behind(self):
        for stream in (False, True):
            with self.subTest(stream=stream):
                rig = Rig(self, keepalive_s=0.2)
                res = rig.pair()
                rig.stub.first_byte_delay = 3.0  # far longer than the caller will wait
                rig.stub.queue("/v1/chat/completions", self.FRAME if stream else CHAT)
                with rig.http(res.token, timeout=0.4) as h:
                    if stream:  # keep-alives hold the line, so this caller closes the window instead
                        with h.stream("POST", "/v1/chat/completions", json={"messages": [], "stream": True}) as r:
                            next(r.iter_text())
                    else:
                        with self.assertRaises(httpx.TimeoutException):
                            h.post("/v1/chat/completions", json={"messages": []})
                # the host notices the caller left and frees its slot long before the engine answers
                t0 = time.monotonic()
                self._settled(rig, "after giving up")
                self.assertLess(time.monotonic() - t0, 2.0)
                # the next request is not affected
                rig.stub.first_byte_delay = 0.0
                rig.stub.queue("/v1/chat/completions", self.FRAME if stream else CHAT)
                with rig.http(res.token, timeout=5) as h:
                    if stream:
                        with h.stream("POST", "/v1/chat/completions", json={"messages": [], "stream": True}) as r:
                            self.assertIn('"up"', "".join(r.iter_text()))
                    else:
                        self.assertEqual(h.post("/v1/chat/completions", json={"messages": []}).status_code, 200)
                self._settled(rig, "after the next request")

    def test_upstream_connections_are_not_pooled(self):
        rig = Rig(self)
        self.assertEqual(rig.svc.upstream._transport._pool._max_keepalive_connections, 0)

    def test_upstream_clocks_allow_a_long_wake(self):
        rig = Rig(self)
        t = rig.svc.upstream.timeout
        self.assertGreaterEqual(t.connect, 300.0)
        self.assertGreaterEqual(t.read, 900.0)

    def test_paired_registry_entry_defaults_to_a_long_timeout(self):
        from trigami.registry import _parse_entry as parse_entry
        raw = {"base_url": "https://h:1/v1", "protocol": "openai", "model": "m", "pair": "box"}
        self.assertEqual(parse_entry("x", raw).timeout, 600.0)
        self.assertEqual(parse_entry("x", {**raw, "timeout": 90}).timeout, 90.0)


if __name__ == "__main__":
    unittest.main()
