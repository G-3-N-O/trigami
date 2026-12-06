"""Build 77 (W4): saved logins through the browser extension. The vault_fill op: AES-256-GCM payload under a per-poll key, the plaintext's
short life in the command queue, delivery at most once, the old-extension answer, and no log sink ever seeing a value or a vault_fill body."""

from __future__ import annotations

import base64
import copy
import json
import logging
import pickle
import secrets
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from trigami import extbridge, redact
from trigami.browser import BrowserError
from trigami.ui import ext_api

ROOT = Path(__file__).resolve().parent.parent
VECTOR = ROOT / "tests" / "js" / "ext_vault_vector.json"
PW = "Correct-Horse-Practice-7731"          # made up
ORIGIN = "https://login.example.test"


class _App:
    def __init__(self, home, hub):
        self.home = home
        self.lock = threading.RLock()
        self.bus = mock.Mock()
        self._ext_hub = hub


class FakeExtClient:
    """What the extension does, in Python: signed calls through ext_api.device_call, and the same decryption the JS does."""

    def __init__(self, app, hub, dev, key):
        self.app, self.hub, self.dev, self.key = app, hub, dev, key
        self.last = {}

    def call(self, sub, body=None, challenge=None):
        raw = json.dumps(body or {}).encode()
        path = "/api/ext/" + sub
        ch = challenge or self.hub.challenges.issue(self.dev)
        cn = secrets.token_hex(16)
        mac = extbridge.request_mac(self.key, self.dev, ch, cn, "POST", path, raw)
        headers = {"Content-Type": "application/json", "X-Trigami-Device": self.dev, "X-Trigami-Challenge": ch, "X-Trigami-Nonce": cn, "X-Trigami-Mac": mac}
        status, data, hdr = ext_api.device_call(self.app, "POST", path, headers, raw, secure=True, local=True)
        self.last = {"challenge": ch, "cnonce": cn, "raw_response": data}
        return status, json.loads(data), hdr

    def open(self, cmd, **override):
        a = cmd["args"]
        return extbridge.vault_open(override.get("key", self.key), override.get("device", self.dev), override.get("challenge", self.last["challenge"]),
                                    override.get("cnonce", self.last["cnonce"]), override.get("origin", a["origin"]), override.get("part", a["part"]), a["enc"])


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name).resolve()
        self.hub = extbridge.ExtHub(self.home, secrets_store=extbridge.MemorySecrets())
        self.dev, hexkey = self.hub.store.add("Edge on DEVBOX", "Edge", "1.16.0 (build 77)")
        self.key = bytes.fromhex(hexkey)
        self.hub.store.set_enabled(True)
        self.audit_rows = []
        self.hub.audit = lambda kind, args, verdict, reason: self.audit_rows.append((kind, args, verdict, reason))
        self.app = _App(str(self.home), self.hub)
        self.client = FakeExtClient(self.app, self.hub, self.dev, self.key)
        for target, val in ((ext_api, None),):
            p = mock.patch.object(ext_api, "blocked_reason", return_value="")
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(extbridge, "POLL_WAIT_S", 0.2)
        p.start()
        self.addCleanup(p.stop)
        self.made = []
        orig = extbridge.VaultSecret.__init__

        def spy(me, *a, **k):
            orig(me, *a, **k)
            self.made.append(me)
        p = mock.patch.object(extbridge.VaultSecret, "__init__", spy)
        p.start()
        self.addCleanup(p.stop)
        self.seen("1.16.0 (build 77)")
        self.addCleanup(redact.clear_registered)

    def seen(self, version):
        self.hub.note_seen(self.dev, {"sites": ["login.example.test"], "version": version})

    def browser(self, url=ORIGIN + "/signin"):
        b = extbridge.ExtensionBrowser(self.hub, self.dev)
        b.reported_url = url
        return b

    def fill_in_thread(self, b, part="sign_in", code=""):
        out = {}
        t = threading.Thread(target=lambda: out.update(r=b.vault_fill(ORIGIN, part, "practice-user", PW, code)), daemon=True)
        t.start()
        return t, out

    def next_command(self, tries=40):
        for _ in range(tries):
            self.seen("1.16.0 (build 77)")
            st, r, _h = self.client.call("poll", {"state": {"sites": [], "version": "1.16.0 (build 77)"}})
            self.assertEqual(st, 200)
            if r.get("command"):
                return r["command"]
        self.fail("no command arrived")


class WireFormatTests(Base):
    def test_the_vector_file_opens_in_python(self):
        v = json.loads(VECTOR.read_text(encoding="utf-8"))
        got = extbridge.vault_open(bytes.fromhex(v["key_hex"]), v["device"], v["challenge"], v["cnonce"], v["origin"], v["part"], v["enc"])
        self.assertEqual(got, v["plain"])
        again = extbridge.vault_seal(bytes.fromhex(v["key_hex"]), v["device"], v["challenge"], v["cnonce"], v["origin"], v["part"], v["plain"],
                                     _iv=base64.b64decode(v["enc"])[:12])
        self.assertEqual(again, v["enc"])   # the Python side still makes exactly the committed bytes

    def test_round_trip_and_random_iv(self):
        a = extbridge.vault_seal(self.key, self.dev, "c" * 20, "n" * 32, ORIGIN, "sign_in", {"username": "u", "password": PW, "code": ""})
        b = extbridge.vault_seal(self.key, self.dev, "c" * 20, "n" * 32, ORIGIN, "sign_in", {"username": "u", "password": PW, "code": ""})
        self.assertNotEqual(a, b)
        self.assertNotIn(PW, a)
        self.assertEqual(extbridge.vault_open(self.key, self.dev, "c" * 20, "n" * 32, ORIGIN, "sign_in", a)["password"], PW)

    def test_wrong_device_challenge_nonce_origin_part_key_or_tampering_is_refused(self):
        enc = extbridge.vault_seal(self.key, self.dev, "c" * 20, "n" * 32, ORIGIN, "sign_in", {"username": "u", "password": PW, "code": ""})
        good = (self.key, self.dev, "c" * 20, "n" * 32, ORIGIN, "sign_in", enc)
        for i, bad in ((1, "otherdevice"), (2, "d" * 20), (3, "m" * 32), (4, "https://evil.example.test"), (5, "code"), (0, bytes(32))):
            args = list(good)
            args[i] = bad
            with self.assertRaises(ValueError, msg=str(i)):
                extbridge.vault_open(*args)
        raw = bytearray(base64.b64decode(enc))
        for pos in (0, 12, len(raw) - 1):   # the IV, the ciphertext, the tag
            t = bytearray(raw)
            t[pos] ^= 1
            args = list(good)
            args[6] = base64.b64encode(bytes(t)).decode()
            with self.assertRaises(ValueError, msg=f"byte {pos}"):
                extbridge.vault_open(*args)

    def test_the_key_is_per_message(self):
        k1 = extbridge.vault_wrap_key(self.key, self.dev, "a" * 20, "b" * 32)
        self.assertEqual(len(k1), 32)
        self.assertNotEqual(k1, extbridge.vault_wrap_key(self.key, self.dev, "a" * 20, "c" * 32))
        self.assertNotEqual(k1, extbridge.vault_wrap_key(self.key, self.dev, "d" * 20, "b" * 32))


class SecretObjectTests(Base):
    def test_repr_str_format_copy_and_pickle_never_show_or_copy_the_values(self):
        s = extbridge.VaultSecret("practice-user", PW, "123456")
        for text in (repr(s), str(s), f"{s}", "%s" % s, format(s), repr([s]), repr({"secret": s})):
            self.assertNotIn(PW, text)
            self.assertNotIn("practice-user", text)
            self.assertNotIn("123456", text)
        for fn in (copy.copy, copy.deepcopy, pickle.dumps):
            with self.assertRaises(TypeError):
                fn(s)
        self.assertFalse(hasattr(s, "__dict__"))

    def test_a_queued_command_shows_no_values_and_sealing_removes_them(self):
        sec = extbridge.VaultSecret("practice-user", PW, "")
        self.hub._queue[self.dev] = __import__("collections").deque([{"id": "c1", "op": "vault_fill", "args": {"origin": ORIGIN, "part": "sign_in", "secret": sec}}])
        text = repr(self.hub._queue) + str(self.hub._queue[self.dev][0]) + json.dumps(self.hub._queue[self.dev][0], default=str)
        self.assertNotIn(PW, text)
        enc = sec.seal(self.key, self.dev, "c" * 20, "n" * 32, ORIGIN, "sign_in")
        self.assertNotIn(PW, enc)
        self.assertFalse(sec.alive)
        with self.assertRaises(ValueError):
            sec.seal(self.key, self.dev, "c" * 20, "n" * 32, ORIGIN, "sign_in")   # at most once


class RoundTripTests(Base):
    def test_a_fill_is_delivered_encrypted_once_and_answered_without_values(self):
        b = self.browser()
        t, out = self.fill_in_thread(b)
        cmd = self.next_command()
        self.assertEqual(cmd["op"], "vault_fill")
        self.assertEqual(set(cmd["args"]), {"origin", "part", "enc"})
        self.assertNotIn(PW, json.dumps(cmd))
        self.assertNotIn(PW, self.client.last["raw_response"].decode())
        plain = self.client.open(cmd)
        self.assertEqual((plain["username"], plain["password"]), ("practice-user", PW))
        st, _r, _h = self.client.call("result", {"id": cmd["id"], "result": {"ok": True, "data": {"ok": True, "filled": ["username", "password"]}}})
        self.assertEqual(st, 200)
        t.join(5)
        self.assertEqual(out["r"], {"ok": True, "filled": ["username", "password"]})
        self.assertFalse(b.vault_signed_in)   # signed in only once a later action finishes
        self.assertTrue(b.doc_filled)
        self.assertEqual(len(b.filled), 1)
        # delivered once: the next poll has nothing, and nothing is left anywhere
        st, r, _h = self.client.call("poll", {"state": {}})
        self.assertIsNone(r["command"])
        self.assertEqual((self.hub._issued, self.hub._results, list(self.hub._queue.get(self.dev, []))), ({}, {}, []))
        self.assertTrue(self.made and not any(s.alive for s in self.made))

    def test_the_payload_cannot_be_opened_under_another_polls_challenge_or_nonce(self):
        b = self.browser()
        t, out = self.fill_in_thread(b)
        cmd = self.next_command()
        with self.assertRaises(ValueError):
            self.client.open(cmd, challenge=self.hub.challenges.issue(self.dev))
        with self.assertRaises(ValueError):
            self.client.open(cmd, cnonce="ab" * 16)
        self.client.call("result", {"id": cmd["id"], "result": {"ok": True, "data": {"ok": False, "reason": "no_field"}}})
        t.join(5)
        self.assertEqual(out["r"], {"ok": False, "reason": "no_field"})
        self.assertFalse(b.vault_signed_in)

    def test_a_reason_the_extension_made_up_reads_as_failed(self):
        b = self.browser()
        t, out = self.fill_in_thread(b)
        cmd = self.next_command()
        self.client.call("result", {"id": cmd["id"], "result": {"ok": True, "data": {"ok": False, "reason": "<script>" + PW}}})
        t.join(5)
        self.assertEqual(out["r"], {"ok": False, "reason": "failed"})

    def test_a_wrong_decrypt_is_a_failed_fill_and_an_audit_row(self):
        b = self.browser()
        t, out = self.fill_in_thread(b)
        cmd = self.next_command()
        self.client.call("result", {"id": cmd["id"], "result": {"ok": True, "data": {"ok": False, "reason": "failed", "wrap_bad": True}}})
        t.join(5)
        self.assertEqual(out["r"], {"ok": False, "reason": "failed"})
        self.assertEqual([r[0] for r in self.audit_rows], ["vault_ext_wrap_bad"])
        self.assertNotIn(PW, json.dumps(self.audit_rows))

    def test_a_lost_delivery_is_a_failed_fill_and_is_never_redelivered(self):
        b = self.browser()
        with mock.patch.object(extbridge, "VAULT_FILL_TIMEOUT_S", 1.0):
            t, out = self.fill_in_thread(b)
            cmd = self.next_command()          # the poll answer "got lost": the extension never answers
            self.assertEqual(cmd["op"], "vault_fill")
            t.join(8)
        self.assertEqual(out["r"], {"ok": False, "reason": "failed"})
        for _ in range(3):                    # an extension retry finds nothing
            self.assertIsNone(self.client.call("poll", {"state": {}})[1]["command"])
        self.assertFalse(any(s.alive for s in self.made))
        self.assertEqual((self.hub._issued, self.hub._results), ({}, {}))

    def test_a_timeout_before_any_poll_drops_the_plaintext(self):
        b = self.browser()
        with mock.patch.object(extbridge, "VAULT_FILL_TIMEOUT_S", 0.3):
            self.assertEqual(b.vault_fill(ORIGIN, "sign_in", "practice-user", PW, ""), {"ok": False, "reason": "failed"})
        self.assertFalse(any(s.alive for s in self.made))
        self.assertEqual(list(self.hub._queue.get(self.dev, [])), [])
        self.assertIsNone(self.client.call("poll", {"state": {}})[1]["command"])

    def test_stop_and_forget_drop_queued_plaintext(self):
        b = self.browser()
        t, out = self.fill_in_thread(b)
        for _ in range(100):
            if self.made and list(self.hub._queue.get(self.dev, [])):
                break
            threading.Event().wait(0.02)
        self.assertTrue(any(s.alive for s in self.made))
        self.hub.stop("test")
        t.join(5)
        self.assertEqual(out["r"]["ok"], False)
        self.assertFalse(any(s.alive for s in self.made))

    def test_a_poll_without_a_wrap_never_sends_the_command(self):
        b = self.browser()
        t, out = self.fill_in_thread(b)
        for _ in range(100):
            if list(self.hub._queue.get(self.dev, [])):
                break
            threading.Event().wait(0.02)
        r = self.hub.poll(self.dev, {}, wait=0.1)          # a caller that has no proof values to wrap under
        self.assertIsNone(r["command"])
        t.join(5)
        self.assertEqual(out["r"], {"ok": False, "reason": "failed"})
        self.assertFalse(any(s.alive for s in self.made))


class VersionAndPathTests(Base):
    def test_an_old_extension_gets_ext_unpaired_and_nothing_is_queued(self):
        for ver in ("1.15.2 (build 76)", "1.15.2", "", "garbage"):
            self.hub.store._save({**self.hub.store._load(), "browsers": {self.dev: {**self.hub.store.browsers()[self.dev], "version": ver}}})
            self.seen(ver)
            b = self.browser()
            self.assertEqual(b.vault_path(), "ext")
            self.assertEqual(b.vault_fill(ORIGIN, "sign_in", "practice-user", PW, ""), {"ok": False, "reason": "ext_unpaired"}, ver)
            self.assertEqual(list(self.hub._queue.get(self.dev, [])), [])
            self.assertEqual(self.made, [])
            self.assertFalse(b.vault_signed_in)

    def test_the_version_comparison(self):
        self.assertTrue(extbridge.ext_new_enough("1.16.0"))
        self.assertTrue(extbridge.ext_new_enough("1.16.0 (build 77)"))
        self.assertTrue(extbridge.ext_new_enough("1.16.1"))
        self.assertTrue(extbridge.ext_new_enough("2.0.0"))
        self.assertFalse(extbridge.ext_new_enough("1.15.9"))
        self.assertFalse(extbridge.ext_new_enough("1.9.0 (build 51)"))
        self.assertFalse(extbridge.ext_new_enough(None))

    def test_a_browser_that_is_not_paired_or_not_connected(self):
        gone = extbridge.ExtensionBrowser(self.hub, "ffffffffffff")
        self.assertEqual(gone.vault_path(), "")
        self.assertEqual(gone.vault_fill(ORIGIN, "sign_in", "u", PW, ""), {"ok": False, "reason": "ext_unpaired"})
        with mock.patch.object(self.hub, "_clock", return_value=1e9):   # last seen long ago: not connected
            b = self.browser()
            self.assertEqual(b.vault_fill(ORIGIN, "sign_in", "u", PW, "")["reason"], "ext_unpaired")
        self.assertFalse(any(s.alive for s in self.made))

    def test_vault_origin_is_plain_https_443_only(self):
        for url, want in ((ORIGIN + "/x?y=1", ORIGIN), ("https://login.example.test:443/", ORIGIN), ("https://LOGIN.example.test/", ORIGIN),
                          ("http://login.example.test/", ""), ("https://login.example.test:8443/", ""), ("https://u:p@login.example.test/", ""),
                          ("https://[::1]/", ""), ("", ""), ("about:blank", ""), ("https://bücher.example/", "")):
            self.assertEqual(self.browser(url).vault_origin(), want, url)

    def test_a_bad_origin_or_part_is_refused_before_anything_is_sent(self):
        b = self.browser()
        self.assertEqual(b.vault_fill("http://login.example.test", "sign_in", "u", PW, "")["reason"], "failed")
        self.assertEqual(b.vault_fill(ORIGIN, "evil", "u", PW, "")["reason"], "failed")
        self.assertEqual(self.made, [])


class LogSinkTests(Base):
    def test_no_log_sink_sees_a_value_or_a_vault_fill_body(self):
        from trigami import diaglog
        records = []

        class H(logging.Handler):
            def emit(self, rec):
                records.append(rec.getMessage())
        h = H(level=logging.DEBUG)
        root = logging.getLogger()
        old = root.level
        root.setLevel(logging.DEBUG)
        root.addHandler(h)
        self.addCleanup(root.removeHandler, h)
        self.addCleanup(root.setLevel, old)
        try:
            diaglog.set_enabled(self.home, True)    # the detailed log, writing to a file under the temp home
        except Exception:
            pass
        self.addCleanup(diaglog.reset_for_tests)
        redact.register(PW)
        b = self.browser()
        t, out = self.fill_in_thread(b, code="123456")
        cmd = self.next_command()
        self.client.call("result", {"id": cmd["id"], "result": {"ok": True, "data": {"ok": True, "filled": ["username", "password"]}}})
        self.client.call("event", {"kind": "started", "site": "", "note": "typed " + PW})   # an extension note that quotes the value
        t.join(5)
        self.assertTrue(out["r"]["ok"])
        self.client.call("poll", {"state": {}})   # an empty poll
        for h2 in list(logging.getLogger().handlers):
            try:
                h2.flush()
            except Exception:
                pass
        texts = list(records)
        for p in sorted(self.home.rglob("*")):
            if p.is_file():
                texts.append(p.read_text(encoding="utf-8", errors="replace"))
        blob = "\n".join(texts)
        self.assertNotIn(PW, blob)
        self.assertNotIn("123456", blob)
        self.assertNotIn(cmd["args"]["enc"], blob)
        self.assertNotIn("vault_fill", blob)

    def test_an_error_built_from_an_extension_answer_is_scrubbed(self):
        redact.register(PW)
        out = {}

        def go():
            try:
                self.hub.call(self.dev, "goto", {"url": "https://example.com/"}, self.hub.epoch, timeout=5)
            except BrowserError as exc:
                out["msg"] = str(exc)
        t = threading.Thread(target=go, daemon=True)
        t.start()
        cmd = self.next_command()
        self.client.call("result", {"id": cmd["id"], "result": {"ok": False, "error": "could not use " + PW}})
        t.join(5)
        self.assertIn("msg", out)
        self.assertNotIn(PW, out["msg"])

    def test_the_extension_routes_log_nothing(self):
        # the ui package never logs (test_ui_hygiene); /api/ext has no request log at all, so no vault_fill body can reach one
        src = (ROOT / "trigami" / "ui" / "ext_api.py").read_text(encoding="utf-8")
        self.assertNotIn("import logging", src)
        self.assertFalse(hasattr(ext_api, "_trace") or hasattr(ext_api, "_log"))


class PackageTests(unittest.TestCase):
    def _tool(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("build_extension_w4", ROOT / "tools" / "build_extension.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_package_holds_vault_fill_js_byte_for_byte(self):
        mod = self._tool()
        self.assertIn("vault_fill.js", [p.name for p in mod.package_files()])
        with tempfile.TemporaryDirectory() as d:
            ok = Path(d) / "ok.zip"
            with zipfile.ZipFile(ok, "w") as z:
                z.write(mod.EXT / "vault_fill.js", "vault_fill.js")
            self.assertEqual(mod.check_package(ok), "")
            bad = Path(d) / "bad.zip"
            with zipfile.ZipFile(bad, "w") as z:
                z.writestr("vault_fill.js", (mod.EXT / "vault_fill.js").read_bytes() + b"\n// x")
            self.assertIn("differs", mod.check_package(bad))
            none = Path(d) / "none.zip"
            with zipfile.ZipFile(none, "w") as z:
                z.writestr("background.js", "x")
            self.assertIn("does not contain", mod.check_package(none))

    def test_background_loads_the_shared_function_and_the_op_is_listed_on_both_sides(self):
        bg = (ROOT / "trigami" / "browser_ext" / "background.js").read_text(encoding="utf-8")
        self.assertIn("importScripts('vault_fill.js');", bg)
        self.assertIn("async vault_fill(args, gen, ctx)", bg)
        self.assertIn("vault_fill", extbridge.OPS)
        self.assertEqual(extbridge.VAULT_MIN_EXT_VERSION, "1.16.0")
        page = (ROOT / "trigami" / "browser_ext" / "page.js").read_text(encoding="utf-8")
        self.assertIn("vault_marked:", page)


if __name__ == "__main__":
    unittest.main()
