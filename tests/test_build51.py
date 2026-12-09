"""Build 51: the Trigami browser extension (pairing, device token, hub, ExtensionBrowser, the never-auto rules, the
extension package), plus the leftover fixes: step budget raise, fallback limits per task, release date, attachments cap,
Clip race and overlay stop, and the test-running lines in the coding prompt."""

from __future__ import annotations

import http.client
import json
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from ._pro import needs_pro

from trigami import brand, extbridge, speed
from trigami import browser as B
from trigami.config import Settings
from trigami.executor import Executor
from trigami.policy import ALLOW, CONFIRM, DENY, Policy
from trigami.tools import Toolbox
from trigami.ui import broker

from ._rmtree_wait import cleanup_wait
from .test_build36_browsing import LOGIN, PAGES, PLAIN, SHOP
from .ui_harness import Client, GuiCase

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "trigami" / "browser_ext"


# ---- a stand-in for the extension: answers the hub's commands from the pages of the build 36 tests ---------------------
class FakeExtension(threading.Thread):
    def __init__(self, hub, dev, pages=PAGES, allowed=None):
        super().__init__(daemon=True)
        self.hub, self.dev, self.pages = hub, dev, pages
        self.allowed = set(allowed) if allowed is not None else None
        self.stopped = False
        self.url = ""
        self.did: list[tuple] = []
        self.seen_ops: list[str] = []
        self.paused = False

    def run(self):
        while not self.stopped:
            r = self.hub.poll(self.dev, {"sites": ["example.com"], "active": False, "paused": self.paused}, wait=0.1)
            cmd = r.get("command")
            if not cmd:
                continue
            self.seen_ops.append(cmd["op"])
            try:
                data = self.handle(cmd["op"], cmd["args"])
                self.hub.submit_result(self.dev, cmd["id"], {"ok": True, "data": data})
            except Exception as exc:  # the test's own errors come back like the extension's
                self.hub.submit_result(self.dev, cmd["id"], {"ok": False, "error": str(exc), "changed": getattr(exc, "changed", False)})

    def handle(self, op, a):
        if op == "goto":
            if a["url"] not in self.pages:
                raise RuntimeError("the page could not be loaded")
            self.url = a["url"]
            return {}
        if op == "snapshot":
            return {"page": json.dumps({"url": self.url, **self.pages[self.url]})}
        if op == "act":
            if self.pages[self.url] is None:
                raise RuntimeError("x")
            self.did.append((a["kind"], a["tag"], a.get("text", "")))
            return {}
        if op == "screenshot":
            import base64
            return {"png": base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 64).decode(), "width": 1100, "height": 700}
        return {}

    def stop(self):
        self.stopped = True


class HubCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_wait, self._tmp)
        self.home = Path(self._tmp.name).resolve() / "home"
        self.home.mkdir()
        self.root = Path(self._tmp.name).resolve() / "proj"
        self.root.mkdir()
        self.hub = extbridge.ExtHub(self.home, secrets_store=extbridge.MemorySecrets())
        self.dev, self.key = self.hub.store.add("Edge on a Windows test PC", "Edge", "1.9.0 (build 51)")
        self.hub.store.set_enabled(True)
        self.ext = FakeExtension(self.hub, self.dev)
        self.ext.start()
        self.addCleanup(self.ext.stop)
        end = time.monotonic() + 3
        while not self.hub.find(self.dev)["connected"] and time.monotonic() < end:
            time.sleep(0.02)

        def resolve(host, *a, **k):
            if str(host).endswith("example.com"):
                return [(2, 1, 6, "", ("93.184.216.34", 0))]
            raise OSError("no such host")
        p = mock.patch.object(B.socket, "getaddrinfo", resolve)
        p.start()
        self.addCleanup(p.stop)

    def stack(self, level="full", choice=None, **settings):
        pol = Policy(self.root, settings=Settings(browse_level=level, **settings))
        tb = Toolbox(self.root, sandbox_home=self.home)
        tb.browser.full_tools = level == "full"
        tb.specs["browse"] = tb.browser._browse_spec()
        tb.browser.level_fn = pol.browse_level
        pol.browse_probe = tb.browser.probe
        pol.ext_read_hosts = tb.browser.ext_read_hosts
        tb.browser.profile_choice = choice or ("ext:" + self.dev)
        tb.browser.ext_hub = self.hub
        return pol, tb

    def open(self, tb, url):
        out = tb.browser.browse({"action": "open", "url": url})
        self.assertIn("UNTRUSTED WEB PAGE", out, out)
        return out


# ---- pairing and the token ---------------------------------------------------------------------------------------------
class PairingTests(unittest.TestCase):
    def test_code_is_eight_unambiguous_characters_single_use(self):
        p = extbridge.ExtPairing()
        code, ttl = p.create()
        self.assertEqual(len(code), 8)
        self.assertTrue(set(code) <= set(extbridge.ALPHABET))
        self.assertEqual(ttl, 600.0)
        self.assertFalse(p.consume("WRONG123"))
        self.assertTrue(p.consume(code[:4].lower() + "-" + code[4:]))  # dash and case do not matter
        self.assertFalse(p.consume(code))

    def test_ten_wrong_tries_lock_the_code(self):
        p = extbridge.ExtPairing()
        code, _ = p.create()
        for _i in range(extbridge.MAX_FAILS):
            self.assertFalse(p.consume("AAAAAAAA"))
        self.assertFalse(p.consume(code))

    def test_code_expires(self):
        now = [0.0]
        p = extbridge.ExtPairing(clock=lambda: now[0])
        code, _ = p.create()
        now[0] = 601
        self.assertFalse(p.consume(code))

    def test_the_key_is_in_the_secret_store_never_in_the_file(self):
        with tempfile.TemporaryDirectory() as d:
            mem = extbridge.MemorySecrets()
            store = extbridge.ExtStore(d, mem)
            dev, key = store.add("Edge", "Edge", "1.9.0")
            text = (Path(d) / extbridge.STORE_FILE).read_text(encoding="utf-8")
            self.assertNotIn(key, text)
            self.assertNotIn("token", text)
            self.assertEqual(mem.get(dev), key)
            self.assertEqual(store.key_for(dev), bytes.fromhex(key))
            self.assertIsNone(store.key_for("0" * 12))
            self.assertTrue(store.remove(dev))
            self.assertIsNone(mem.get(dev))
            self.assertIsNone(store.key_for(dev))

    def test_no_secret_store_means_no_pairing_and_no_file_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            store = extbridge.ExtStore(d)
            store._secrets, store._secrets_opened = None, True    # this computer has no OS secret store
            with self.assertRaises(ValueError) as cm:
                store.add("Edge", "Edge", "1")
            self.assertIn("secure place", str(cm.exception))
            self.assertEqual(store.browsers(), {})
            self.assertFalse(list(Path(d).glob("*secret*")))

    def test_challenges_are_single_use_expire_and_are_per_device(self):
        now = [0.0]
        pool = extbridge.ChallengePool(clock=lambda: now[0])
        c = pool.issue("aa")
        self.assertFalse(pool.consume("bb", c))
        self.assertTrue(pool.consume("aa", c))
        self.assertFalse(pool.consume("aa", c))
        c2 = pool.issue("aa")
        now[0] = extbridge.CHALLENGE_TTL_S + 1
        self.assertFalse(pool.consume("aa", c2))
        for _i in range(extbridge.CHALLENGE_POOL + 5):
            pool.issue("aa")
        self.assertLessEqual(len(pool._pool["aa"]), extbridge.CHALLENGE_POOL)

    def test_the_proofs_bind_everything(self):
        key = bytes(range(32))
        base = ("dev", "chal", "nonce", "POST", "/api/ext/poll", b"{}")
        m = extbridge.request_mac(key, *base)
        for i, other in enumerate(("dev2", "chal2", "nonce2", "GET", "/api/ext/stop", b"{ }")):
            changed = list(base)
            changed[i] = other
            self.assertNotEqual(m, extbridge.request_mac(key, *changed), i)
        self.assertNotEqual(m, extbridge.request_mac(bytes(32), *base))
        r = extbridge.response_mac(key, "dev", "nonce", 200, b'{"a": 1}')
        self.assertNotEqual(r, extbridge.response_mac(key, "dev", "nonce", 200, b'{"a": 2}'))
        self.assertNotEqual(r, extbridge.response_mac(key, "dev", "nonce2", 200, b'{"a": 1}'))     # not replayable for another request
        self.assertNotEqual(r, extbridge.response_mac(key, "dev", "nonce", 401, b'{"a": 1}'))
        self.assertNotEqual(m, r)

    def test_off_by_default_and_a_limit_of_browsers(self):
        with tempfile.TemporaryDirectory() as d:
            store = extbridge.ExtStore(d, extbridge.MemorySecrets())
            self.assertFalse(store.enabled())
            for i in range(extbridge.MAX_BROWSERS):
                store.add(f"b{i}", "Edge", "1")
            with self.assertRaises(ValueError):
                store.add("one more", "Edge", "1")

    def test_choice_ids(self):
        self.assertEqual(extbridge.choice_id("ext:0123456789ab"), "0123456789ab")
        for bad in ("ext:", "ext:XYZ", "ext:../x", "edge", "", None, "ext:" + "a" * 40):
            self.assertEqual(extbridge.choice_id(bad), "", bad)


# ---- the hub and the browser object --------------------------------------------------------------------------------------
class HubTests(HubCase):
    @needs_pro
    def test_a_page_is_read_through_the_extension(self):
        pol, tb = self.stack()
        out = self.open(tb, PLAIN)
        self.assertIn("A form", out)
        self.assertEqual(self.ext.seen_ops[:2], ["goto", "snapshot"])

    @needs_pro
    def test_no_connected_browser_says_so_and_never_falls_back(self):
        self.ext.stop()
        time.sleep(0.3)
        self.hub._seen.clear()
        pol, tb = self.stack()
        started = []
        tb.browser.factory = lambda **kw: started.append(kw)  # Trigami's own browser must not be started
        out = tb.browser.browse({"action": "open", "url": PLAIN})
        self.assertTrue(out.startswith("error"), out)
        self.assertIn("not connected", out)
        self.assertIn("will not fall back", out)
        self.assertEqual(started, [])

    @needs_pro
    def test_switched_off_or_paused_or_removed(self):
        pol, tb = self.stack()
        self.hub.store.set_enabled(False)
        self.assertIn("switched off", tb.browser.browse({"action": "open", "url": PLAIN}))
        self.hub.store.set_enabled(True)
        def until(cond):                      # the fake browser reports its state on its next poll: wait for that, not a fixed time
            end = time.monotonic() + 10
            while time.monotonic() < end and not cond():
                time.sleep(0.05)
        self.ext.paused = True
        until(lambda: (self.hub.find(self.dev) or {}).get("paused"))
        self.assertIn("paused", tb.browser.browse({"action": "open", "url": PLAIN}))
        self.ext.paused = False
        until(lambda: not (self.hub.find(self.dev) or {}).get("paused"))
        self.hub.forget(self.dev)
        self.assertIn("no longer paired", tb.browser.browse({"action": "open", "url": PLAIN}))

    @needs_pro
    def test_stop_ends_the_runs_browsing_but_a_new_run_works(self):
        pol, tb = self.stack()
        self.open(tb, PLAIN)
        self.hub.stop("test")
        out = tb.browser.browse({"action": "open", "url": PLAIN})
        self.assertIn("pressed Stop", out)
        pol2, tb2 = self.stack()  # a new run reads the new epoch
        self.open(tb2, PLAIN)

    def test_a_worker_run_never_uses_the_extension(self):
        pol, tb = self.stack()
        tb.browser.forced_own = True
        self.assertEqual(tb.browser.uses_extension(), "")

    @needs_pro
    def test_no_hub_at_all_gives_a_plain_message(self):
        pol, tb = self.stack()
        tb.browser.ext_hub = None
        with mock.patch.object(extbridge, "_HUB", None):
            out = tb.browser.browse({"action": "open", "url": PLAIN})
        self.assertIn("app window", out)

    def test_pro_gate(self):
        pol, tb = self.stack()
        with mock.patch("trigami.licensing.allows", lambda f: f != "browse_full"):
            out = tb.browser.browse({"action": "open", "url": PLAIN})
        self.assertIn("Pro feature", out)

    def test_download_and_scripts_are_not_offered(self):
        eb = extbridge.ExtensionBrowser(self.hub, self.dev)
        with self.assertRaises(B.BrowserError):
            eb.download("https://x", Path("."), 1)
        with self.assertRaises(B.BrowserError):
            eb.evaluate("alert(1)")
        with self.assertRaises(B.BrowserError):
            self.hub.call(self.dev, "eval", {"code": "1"}, self.hub.epoch)

    def test_a_changed_page_comes_back_as_page_changed(self):
        eb = extbridge.ExtensionBrowser(self.hub, self.dev)
        eb.goto(PLAIN)
        eb.snapshot()
        orig = self.ext.handle

        def boom(op, a):
            if op == "act":
                e = RuntimeError("the page changed since it was read, so nothing was done")
                e.changed = True
                raise e
            return orig(op, a)
        self.ext.handle = boom
        with self.assertRaises(B.PageChanged):
            eb.click_tag("c1", '["c","Send"]')

    def test_the_audit_callback_hears_stop_and_forget(self):
        got = []
        self.hub.audit = lambda kind, args, verdict, reason: got.append(kind)
        self.hub.stop("test")
        self.hub.forget(self.dev)
        self.assertEqual(got, ["browser_ext_stop", "browser_ext_forget"])


# ---- the rules that always ask --------------------------------------------------------------------------------------------
class NeverAutoTests(HubCase):
    def variants(self):
        yield "full", {}
        yield "trusted-machine", dict(profile="trusted-machine")
        yield "auto-allow", dict(auto_allow=frozenset(__import__("trigami.config", fromlist=["x"]).AUTO_TOOLS))

    def test_the_rule_is_on_the_never_auto_list(self):
        self.assertIn("browse.ext_sensitive", broker.NEVER_AUTO_RULES)
        self.assertIsNone(broker.setting_for("browse.ext_sensitive"))

    @needs_pro
    def test_a_password_is_refused_not_asked(self):
        for name, kw in self.variants():
            pol, tb = self.stack(**kw)
            self.open(tb, LOGIN)
            d = pol.check("browse", {"action": "fill", "field": 2, "text": "pw"})
            self.assertEqual((d.verdict, d.rule), (DENY, "browse.ext_password"), name)
        # and the tool itself refuses, in case anything ever lets it through
        out = tb.browser.browse({"action": "fill", "field": 2, "text": "pw"})
        self.assertIn("never types into a password field", out)
        self.assertEqual([x for x in self.ext.did if x[0] == "fill"], [])

    @needs_pro
    def test_a_sign_in_form_and_every_submit_ask(self):
        for name, kw in self.variants():
            pol, tb = self.stack(**kw)
            self.open(tb, LOGIN)
            d = pol.check("browse", {"action": "click", "control": 1})
            self.assertEqual((d.verdict, d.locked, d.rule), (CONFIRM, True, "browse.ext_sensitive"), name)
            self.open(tb, PLAIN)
            d = pol.check("browse", {"action": "submit", "field": 1})
            self.assertEqual((d.verdict, d.locked, d.rule), (CONFIRM, True, "browse.ext_sensitive"), name)
            d = pol.check("browse", {"action": "click", "control": 1})  # "Send"
            self.assertEqual((d.verdict, d.locked, d.rule), (CONFIRM, True, "browse.ext_sensitive"), name)

    @needs_pro
    def test_any_button_in_a_form_sends_the_form_and_asks_whatever_it_says(self):
        url = "https://icons.example.com/"
        self.ext.pages = {**PAGES, url: {
            "title": "Icons", "text": "x", "links": [{"href": url + "d", "text": "Delete my account"}, {"href": url + "a", "text": "About us"}],
            "fields": [{"n": 1, "type": "text", "label": "q", "form": 0, "payment": False, "password": False}],
            "controls": [{"n": 1, "text": "→", "form": 0}, {"n": 2, "text": "Go", "form": 0}, {"n": 3, "text": "Next", "form": -1}],
            "forms": [{"i": 0, "submit": "→", "payment": False, "password": False}]}}
        for name, kw in self.variants():
            pol, tb = self.stack(**kw)
            self.open(tb, url)
            for n in (1, 2):
                d = pol.check("browse", {"action": "click", "control": n})
                self.assertEqual((d.verdict, d.locked, d.rule), (CONFIRM, True, "browse.ext_sensitive"), (name, n))
            self.assertEqual(pol.check("browse", {"action": "click", "control": 3}).verdict, ALLOW)    # not in a form
            d = pol.check("browse", {"action": "click", "link": 1})                                    # a link that deletes
            self.assertEqual((d.verdict, d.locked, d.rule), (CONFIRM, True, "browse.ext_sensitive"), name)
            self.assertEqual(pol.check("browse", {"action": "click", "link": 2}).verdict, ALLOW)

    @needs_pro
    def test_money_still_uses_the_older_rule_and_a_harmless_click_is_allowed(self):
        pol, tb = self.stack()
        self.open(tb, SHOP)
        self.assertEqual(pol.check("browse", {"action": "click", "control": 1}).rule, "browse.sensitive")  # Place order
        self.assertEqual(pol.check("browse", {"action": "click", "control": 3}).verdict, ALLOW)           # Menu
        self.assertEqual(pol.check("browse", {"action": "click", "link": 2}).verdict, ALLOW)              # About

    @needs_pro
    def test_in_trigamis_own_browser_nothing_changed(self):
        pol, tb = self.stack(choice="own")
        tb.browser.factory = lambda mode, **kw: __import__("tests.test_build36_browsing", fromlist=["x"]).StubFull(**kw)
        self.open(tb, PLAIN)
        d = pol.check("browse", {"action": "submit", "field": 1})
        self.assertEqual(d.verdict, ALLOW)

    def test_the_words_that_ask(self):
        for word in ("Post", "Tweet", "Send message", "Publish", "Delete account", "Sign in", "Log in", "Save changes", "Change password", "Reply"):
            self.assertTrue(B.EXT_SENSITIVE_RE.search(word), word)
        for word in ("Menu", "Next", "Search", "More", "Read more", "Show all"):
            self.assertFalse(B.EXT_SENSITIVE_RE.search(word), word)

    @needs_pro
    def test_the_executor_hides_a_typed_password_in_the_card(self):
        pol, tb = self.stack()
        self.open(tb, LOGIN)
        asked = []
        ex = Executor(pol, tb, lambda t, a, r: asked.append(r) or False)
        res = ex.run("browse", {"action": "fill", "field": 2, "text": "hunter2"})
        self.assertNotEqual(res.status, "ok")
        self.assertEqual([x for x in self.ext.did if x[0] == "fill"], [])


# ---- the server side, over HTTP ------------------------------------------------------------------------------------------
class SignedDevice:
    """What the real extension does: a signed call with a single-use challenge, and a check of the answer's proof."""

    def __init__(self, port, device, key_hex, origin=None):
        self.port, self.device, self.key = port, device, bytes.fromhex(key_hex)
        self.origin = origin
        self.challenges: list[str] = []

    def raw(self, method, path, body, headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            conn.request(method, path, body, headers)
            r = conn.getresponse()
            return r.status, r.read(), {k.lower(): v for k, v in r.getheaders()}
        finally:
            conn.close()

    def hello(self):
        st, data, _h = self.raw("POST", "/api/ext/hello", json.dumps({"device": self.device}), {"Content-Type": "application/json"})
        return json.loads(data)["challenge"]

    def call(self, path, obj=None, *, method="POST", mutate=None, content_type="application/json"):
        """(status, parsed answer, answer_proof_is_valid)"""
        body = json.dumps(obj if obj is not None else {})
        ch = self.challenges.pop() if self.challenges else self.hello()
        cn = "ab" * 8 + "%016x" % len(body)
        mac = extbridge.request_mac(self.key, self.device, ch, cn, method, path, body.encode())
        h = {"Content-Type": content_type, "X-Trigami-Device": self.device, "X-Trigami-Challenge": ch, "X-Trigami-Nonce": cn, "X-Trigami-Mac": mac}
        if self.origin:
            h["Origin"] = self.origin
        if mutate:
            mutate(h)
        st, data, hdr = self.raw(method, path, body, h)
        theirs = hdr.get("x-trigami-mac", "")
        valid = bool(theirs) and theirs == extbridge.response_mac(self.key, self.device, cn, st, data)
        parsed = json.loads(data) if data else {}
        if valid and parsed.get("next_challenge"):
            self.challenges.append(parsed["next_challenge"])
        return st, parsed, valid


class ServerTests(GuiCase):
    def gui(self, method, path, body=None):
        st, _h, b = self.c.request(method, path, body if body is not None else ({} if method in ("POST", "PUT") else None))
        return st, b

    def plain(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.inst.port, timeout=15)
        h = {"Content-Type": "application/json", **(headers or {})}
        try:
            conn.request(method, path, json.dumps(body if body is not None else {}), h)
            r = conn.getresponse()
            data = r.read()
            return r.status, (json.loads(data) if data else {})
        finally:
            conn.close()

    def pair(self):
        st, b = self.gui("POST", "/api/browsers/pair")
        self.assertEqual(st, 200, b)
        code = b["code"]
        self.assertRegex(code, r"^[A-Z2-9]{4}-[A-Z2-9]{4}$")
        st, got = self.plain("POST", "/api/ext/pair", {"code": code, "name": "Edge test", "browser": "Edge", "version": "1.9.0"})
        self.assertEqual(st, 200, got)
        self.assertEqual(len(got["key"]), 64)
        self.assertNotIn("token", got)
        return got

    def signed(self, got=None, origin=None):
        got = got or self.pair()
        d = SignedDevice(self.inst.port, got["device"], got["key"], origin)
        d.info = got
        return d

    @needs_pro
    def test_pair_poll_and_run_a_command(self):
        patcher = mock.patch.object(extbridge, "POLL_WAIT_S", 0.3)
        patcher.start()
        self.addCleanup(patcher.stop)
        dev = self.signed()
        self.assertEqual(self.plain("POST", "/api/ext/pair", {"code": "AAAA-AAAA"})[0], 401)   # the code was single use
        st, view = self.gui("GET", "/api/browsers")
        self.assertEqual(len(view["browsers"]), 1)
        self.assertNotIn(dev.info["key"], json.dumps(view))
        self.assertFalse(view["enabled"])
        self.assertEqual(self.gui("PUT", "/api/browsers", {"enabled": True})[0], 400)  # needs confirmed
        self.assertEqual(self.gui("PUT", "/api/browsers", {"enabled": True, "confirmed": True})[0], 200)
        hub = self.inst.app._ext_hub
        result = {}

        def ask():
            try:
                result["data"] = hub.call(dev.device, "goto", {"url": "https://example.com/"}, hub.epoch, timeout=10)
            except Exception as exc:
                result["err"] = exc
        t = threading.Thread(target=ask)
        st, r, valid = dev.call("/api/ext/poll", {"state": {"sites": ["example.com"]}})
        self.assertEqual((st, r["command"], r["enabled"], valid), (200, None, True, True))
        t.start()
        for _i in range(50):
            st, r, valid = dev.call("/api/ext/poll", {"state": {}})
            self.assertTrue(valid)
            if r.get("command"):
                break
        self.assertEqual(r["command"]["op"], "goto")
        st, r2, valid = dev.call("/api/ext/result", {"id": r["command"]["id"], "result": {"ok": True, "data": {}}})
        self.assertEqual((st, valid), (200, True))
        t.join(5)
        self.assertEqual(result.get("data"), {}, result)

    @needs_pro
    def test_unsigned_wrong_replayed_and_stale_requests_are_refused(self):
        dev = self.signed()
        self.assertEqual(self.plain("POST", "/api/ext/poll", {"state": {}})[0], 401)                      # no proof
        st, body, valid = dev.call("/api/ext/stop", mutate=lambda h: h.__setitem__("X-Trigami-Mac", "0" * 64))
        self.assertEqual((st, valid), (401, False))                                                      # wrong proof
        self.assertIn("challenge", body)                                                                 # ... with a new challenge to retry
        # a captured request is useless a second time: the challenge was used
        captured = {}
        orig = dev.raw

        def spy(method, path, body, headers):
            captured.update(method=method, path=path, body=body, headers=dict(headers))
            return orig(method, path, body, headers)
        dev.raw = spy
        self.assertEqual(dev.call("/api/ext/event", {"kind": "started", "site": ""})[0], 200)
        dev.raw = orig
        st, data, _h = orig(captured["method"], captured["path"], captured["body"], captured["headers"])
        self.assertEqual(st, 401)
        self.assertIn("challenge", json.loads(data))
        # a body changed on the way does not match its proof
        ch = dev.hello()
        cn = "cd" * 8
        mac = extbridge.request_mac(dev.key, dev.device, ch, cn, "POST", "/api/ext/stop", b"{}")
        st, data, _h = orig("POST", "/api/ext/stop", '{"x": 1}', {"Content-Type": "application/json", "X-Trigami-Device": dev.device,
                                                                "X-Trigami-Challenge": ch, "X-Trigami-Nonce": cn, "X-Trigami-Mac": mac})
        self.assertEqual(st, 401)
        # a proof made with another key
        other = SignedDevice(self.inst.port, dev.device, "11" * 32)
        self.assertEqual(other.call("/api/ext/stop")[0], 401)

    @needs_pro
    def test_the_answer_proof_belongs_to_one_request(self):
        dev = self.signed()
        st, body, valid = dev.call("/api/ext/event", {"kind": "started", "site": ""})
        self.assertEqual((st, valid), (200, True))
        hub = self.inst.app._ext_hub
        key = hub.store.key_for(dev.device)
        good = extbridge.response_mac(key, dev.device, "ee" * 8, 200, b'{"a": 1}')
        self.assertNotEqual(good, extbridge.response_mac(key, dev.device, "ff" * 8, 200, b'{"a": 1}'))

    @needs_pro
    def test_the_gui_session_does_not_work_on_ext_routes_and_the_pairing_key_nowhere_else(self):
        dev = self.signed()
        st, _h, _b = self.c.request("POST", "/api/ext/poll", {"state": {}})   # cookie and header of the GUI
        self.assertEqual(st, 401)
        for path in ("/api/state", "/api/browsers", "/api/projects"):
            conn = http.client.HTTPConnection("127.0.0.1", self.inst.port, timeout=10)
            conn.request("GET", path, headers={"Authorization": "Bearer " + dev.info["key"], "X-Trigami-Device": dev.device})
            self.assertEqual(conn.getresponse().status, 401, path)
            conn.close()
        self.assertEqual(dev.call("/api/ext/poll", method="GET")[0], 405)

    @needs_pro
    def test_content_type_origin_and_transport(self):
        from trigami.ui import ext_api
        dev = self.signed()
        self.assertEqual(dev.call("/api/ext/stop", content_type="text/plain")[0], 415)
        self.assertEqual(self.plain("POST", "/api/ext/hello", {"device": dev.device}, {"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.plain("POST", "/api/ext/hello", {"device": dev.device}, {"Origin": "https://evil.example.com"})[0], 403)
        self.assertEqual(self.plain("POST", "/api/ext/hello", {"device": dev.device}, {"Origin": "chrome-extension://" + "a" * 32})[0], 403)
        ok_origin = "chrome-extension://" + extbridge.extension_id()
        self.assertEqual(self.plain("POST", "/api/ext/hello", {"device": dev.device}, {"Origin": ok_origin})[0], 200)
        self.assertEqual(self.signed(dev.info, origin=ok_origin).call("/api/ext/event", {"kind": "started", "site": ""})[0], 200)
        # plain http from another computer is refused (HTTPS, or this computer only)
        status, body, _h = ext_api.device_call(self.inst.app, "POST", "/api/ext/hello", {"Content-Type": "application/json"},
                                               json.dumps({"device": dev.device}).encode(), secure=False)
        self.assertEqual(status, 403)
        self.assertIn("HTTPS", json.loads(body)["error"])

    def test_the_server_decides_secure_from_the_peer_and_tls(self):
        text = (ROOT / "trigami" / "ui" / "server.py").read_text(encoding="utf-8")
        self.assertIn("secure = srv.tls or from_here or via_https_proxy", text)

    @needs_pro
    def test_a_result_must_answer_a_command_handed_to_that_device(self):
        patcher = mock.patch.object(extbridge, "POLL_WAIT_S", 0.3)
        patcher.start()
        self.addCleanup(patcher.stop)
        a = self.signed()
        b = self.signed()
        self.assertEqual(self.gui("PUT", "/api/browsers", {"enabled": True, "confirmed": True})[0], 200)
        hub = self.inst.app._ext_hub
        out = {}
        a.call("/api/ext/poll", {"state": {}})
        t = threading.Thread(target=lambda: out.update(r=self._try(hub, a.device)))
        t.start()
        cmd = None
        for _i in range(50):
            st, r, _v = a.call("/api/ext/poll", {"state": {}})
            if r.get("command"):
                cmd = r["command"]
                break
        self.assertIsNotNone(cmd)
        self.assertEqual(b.call("/api/ext/result", {"id": cmd["id"], "result": {"ok": True, "data": {}}})[0], 400)    # another device
        self.assertEqual(a.call("/api/ext/result", {"id": "nope", "result": {"ok": True}})[0], 400)                  # an id never issued
        self.assertEqual(a.call("/api/ext/result", {"id": cmd["id"], "result": {"ok": True, "data": {}}})[0], 200)
        self.assertEqual(a.call("/api/ext/result", {"id": cmd["id"], "result": {"ok": True, "data": {}}})[0], 400)   # only once
        t.join(5)
        self.assertEqual(out["r"], "ok")
        self.assertEqual(hub._issued, {})

    @staticmethod
    def _try(hub, dev):
        try:
            hub.call(dev, "goto", {"url": "https://example.com/"}, hub.epoch, timeout=10)
            return "ok"
        except Exception as exc:
            return str(exc)

    def test_a_finished_call_leaves_nothing_behind(self):
        hub = extbridge.ExtHub(Path(tempfile.mkdtemp()), secrets_store=extbridge.MemorySecrets())
        dev, _k = hub.store.add("x", "Edge", "1")
        hub.store.set_enabled(True)
        hub.note_seen(dev, {})
        with self.assertRaises(B.BrowserError):
            hub.call(dev, "goto", {"url": "https://example.com/"}, hub.epoch, timeout=0.2)
        self.assertEqual((hub._issued, hub._results, list(hub._queue.get(dev, []))), ({}, {}, []))

    @needs_pro
    def test_stop_reaches_a_command_in_flight_through_the_watch_call(self):
        patcher = mock.patch.object(extbridge, "POLL_WAIT_S", 0.3)
        patcher.start()
        self.addCleanup(patcher.stop)
        dev = self.signed()
        hub = self.inst.app._ext_hub
        e0 = hub.epoch
        res = {}
        t = threading.Thread(target=lambda: res.update(r=dev.call("/api/ext/watch", {"epoch": e0})))
        t.start()
        time.sleep(0.3)
        self.gui("POST", "/api/browsers/stop")
        t.join(10)
        self.assertEqual(res["r"][1]["epoch"], e0 + 1)
        self.assertTrue(res["r"][2])

    @needs_pro
    def test_stop_and_forget(self):
        dev = self.signed()
        hub = self.inst.app._ext_hub
        e0 = hub.epoch
        self.assertEqual(self.gui("POST", "/api/browsers/stop")[0], 200)
        self.assertEqual(hub.epoch, e0 + 1)
        self.assertEqual(dev.call("/api/ext/stop")[0], 200)
        self.assertEqual(hub.epoch, e0 + 2)
        self.assertEqual(self.gui("DELETE", "/api/browsers/" + dev.device)[0], 200)
        self.assertEqual(dev.call("/api/ext/poll", {})[0], 401)
        self.assertIsNone(hub.store.key_for(dev.device))

    def test_pairing_and_switching_are_pro_only(self):
        with mock.patch("trigami.licensing.allows", lambda f: f != "browse_full"):
            st, b = self.gui("POST", "/api/browsers/pair")
            self.assertEqual(st, 409)
            self.assertIn("Pro", b["error"])
            self.assertEqual(self.plain("POST", "/api/ext/pair", {"code": "AAAA-AAAA"})[0], 403)
            self.assertEqual(self.gui("POST", "/api/browsers/save-extension")[0], 409)

    @needs_pro
    def test_a_project_can_choose_a_paired_browser_only(self):
        got = self.pair()
        pid = self.inst.app.projects.active_id()
        st, b = self.gui("PUT", f"/api/projects/{pid}", {"browser_profile": "ext:" + got["device"], "confirmed": True})
        self.assertEqual(st, 200, b)
        self.assertIn("Edge test", b["project"]["browser_profile_words"])
        st, b = self.gui("PUT", f"/api/projects/{pid}", {"browser_profile": "ext:aaaaaaaaaaaa", "confirmed": True})
        self.assertEqual(st, 400)
        st, b = self.gui("PUT", f"/api/projects/{pid}", {"browser_profile": "ext:" + got["device"]})
        self.assertEqual(st, 200)  # already chosen: no new confirmation needed
        st, b = self.gui("PUT", f"/api/projects/{pid}", {"browser_profile": "own"})
        self.assertEqual(st, 200)

    def test_the_same_pc_address_is_the_plain_http_listener_when_there_is_one(self):
        from trigami.ui import ext_api
        app = self.inst.app
        app.local_port = 54321
        self.assertEqual(ext_api._addresses(app)["same_pc"], "http://127.0.0.1:54321")
        del app.local_port
        self.assertEqual(ext_api._addresses(app)["same_pc"], f"http://127.0.0.1:{self.inst.port}")

    @needs_pro
    def test_hosts_are_re_allowed_in_the_background_only_when_a_browser_is_paired(self):
        from trigami.ui import ext_api
        app = self.inst.app
        with mock.patch("trigami.ui.console_link.address") as addr:
            ext_api.allow_paired_hosts(app)
            time.sleep(0.3)
            addr.assert_not_called()
            self.pair()
            addr.reset_mock()                      # showing the code asked for the address once already
            ext_api.allow_paired_hosts(app)
            for _i in range(50):
                if addr.called:
                    break
                time.sleep(0.05)
            addr.assert_called_once()

    @needs_pro
    def test_the_extension_is_saved_to_a_stable_folder_by_the_pcs_own_window_only(self):
        from trigami.ui import ext_api
        with tempfile.TemporaryDirectory() as d:
            dest = ext_api.save_extension(Path(d) / "browser-extension")
            names = {p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()}
            for need in ("manifest.json", "background.js", "page.js", "popup.html", "allow.html", "icons/icon128.png"):
                self.assertIn(need, names)
            ext_api.save_extension(dest)   # saving again (an update) replaces the files
        self.assertEqual(ext_api.extension_folder().name, "browser-extension")
        self.assertEqual(ext_api.extension_folder().parent.name, "Trigami")
        with mock.patch.object(ext_api, "save_extension", lambda target=None: Path("X:/saved")):
            st, b = self.gui("POST", "/api/browsers/save-extension")
        self.assertEqual((st, b["folder"]), (200, str(Path("X:/saved"))))
        conn = http.client.HTTPConnection("127.0.0.1", self.inst.port, timeout=10)
        conn.request("POST", "/api/browsers/save-extension", "{}", {"Content-Type": "application/json"})
        self.assertEqual(conn.getresponse().status, 401)
        conn.close()
        text = (ROOT / "trigami" / "ui" / "ext_api.py").read_text(encoding="utf-8")
        self.assertIn('_local_only(app, "browser_ext_save"', text)

    def test_the_manifest_key_pins_the_extension_id(self):
        m = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
        import base64
        import hashlib
        der = base64.b64decode(m["key"])
        want = "".join(chr(ord("a") + int(c, 16)) for c in hashlib.sha256(der).hexdigest()[:32])
        self.assertEqual(extbridge.extension_id(), want)
        self.assertRegex(want, r"^[a-p]{32}$")


# ---- the extension package -----------------------------------------------------------------------------------------------
class PackageTests(unittest.TestCase):
    def test_page_script_is_generated_from_browsers_strings(self):
        import subprocess
        import sys
        p = subprocess.run([sys.executable, str(ROOT / "tools" / "build_extension.py"), "--check"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        text = (EXT / "page.js").read_text(encoding="utf-8")
        self.assertIn(B.FACTS_JS, text)
        self.assertIn(B.CLICK_BODY, text)
        self.assertIn(B.SUBMIT_BODY, text)

    def test_manifest_is_mv3_with_the_product_version_and_narrow_permissions(self):
        m = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
        from trigami import __version__
        self.assertEqual(m["manifest_version"], 3)
        self.assertEqual(m["version"], __version__)
        self.assertEqual(m["version_name"], f"{__version__} (build {brand.BUILD})")
        self.assertEqual(sorted(m["permissions"]), ["alarms", "scripting", "storage", "tabGroups"])
        self.assertIn("key", m)
        for bad in ("tabs", "cookies", "history", "debugger", "webRequest", "webNavigation", "nativeMessaging", "downloads",
                    "management", "browsingData", "<all_urls>", "activeTab", "clipboardRead", "passwords"):
            self.assertNotIn(bad, m["permissions"])
        self.assertNotIn("host_permissions", m)         # no site is granted up front
        self.assertNotIn("content_scripts", m)         # nothing is injected into pages on its own
        # one declared pattern, so any single site pattern the user is asked about is a subset of it (it grants nothing by itself)
        self.assertEqual(m["optional_host_permissions"], ["*://*/*", "<all_urls>"])

    def test_no_remote_code_and_no_dangerous_apis_in_the_extension(self):
        for p in EXT.glob("*.js"):
            text = p.read_text(encoding="utf-8")
            if p.name == "page.js":
                # the page script reads the page; it must never touch cookies, storage or password VALUES
                self.assertNotRegex(text, r"document\.cookie|localStorage|sessionStorage|indexedDB", p.name)
                continue
            if p.name == "background.js":   # build 77: the one allowed importScripts is the package's own vault_fill.js (the shared fill function)
                self.assertEqual(text.count("importScripts"), 1)
                text = text.replace("importScripts('vault_fill.js');", "")
            if p.name == "vault_fill.js":   # its header comment says how the extension loads it
                text = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("//"))
            self.assertNotRegex(text, r"\beval\s*\(|new Function|importScripts|document\.write|innerHTML", p.name)
            self.assertNotRegex(text, r"chrome\.(cookies|history|downloads|debugger|webRequest|tabs\.query|tabs\.executeScript|management|identity)", p.name)
            if p.name == "background.js":
                self.assertNotRegex(text, r"\.value\b", p.name)  # the background worker never reads a field value

    def test_the_snapshot_never_reads_a_field_value(self):
        # build 69 (B5, Q3): the live `.value` is read nowhere; a button's label comes from the value ATTRIBUTE (GA(el, 'value')), so a
        # filled password box that a page turned into a button can never be read back through controlText.
        text = B.EXTRACT_JS  # it already contains FACTS_JS
        self.assertEqual(re.findall(r"[\w.]+\.value\b", text), [])
        self.assertIn("GA(el, 'value')", text)
        self.assertIn("function controlText(el)", text)
        self.assertNotIn("node.value", text)

    def test_page_script_refuses_password_fill(self):
        self.assertIn("kind === 'fill' && isPw(el)) return 'password'", (EXT / "page.js").read_text(encoding="utf-8"))

    def test_the_extension_files_reference_only_what_ships(self):
        html = (EXT / "popup.html").read_text(encoding="utf-8")
        for ref in re.findall(r'(?:src|href)="([^"]+)"', html):
            self.assertTrue((EXT / ref).is_file(), ref)
        self.assertNotRegex(html + (EXT / "allow.html").read_text(encoding="utf-8"), r"<script>[^<]|src=\"https?:")

    def test_javascript_parses(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        for p in EXT.glob("*.js"):
            r = subprocess.run([node, "--check", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, p.name + r.stderr)

    def test_help_pages_and_docs_exist(self):
        help_dir = ROOT / "trigami" / "ui" / "help"
        self.assertTrue((help_dir / "browser-extension.md").is_file())
        idx = json.loads((help_dir / "index.json").read_text(encoding="utf-8"))
        self.assertIn("browser-extension", json.dumps(idx))
        if (ROOT / "docs" / "builds").is_dir():   # the per-build QA records are private: the public export leaves them out
            self.assertTrue((ROOT / "docs" / "builds" / "BUILD51_QA_2026-11-06.md").is_file())


# ---- the leftover fixes -------------------------------------------------------------------------------------------------
from .test_agent import Base as AgentBase  # noqa: E402
from .stub_server import OPENAI_PATH, oa_calls, oa_text  # noqa: E402


class StepBudgetTests(AgentBase):
    PLAN = oa_calls(("p1", "plan", {"action": "set", "steps": "one\ntwo\nthree\nfour"}))

    def test_a_moving_plan_with_real_work_raises_the_limit(self):
        done = lambda n: oa_calls((f"d{n}", "plan", {"action": "done", "step": n}))  # noqa: E731
        write = lambda n: oa_calls((f"w{n}", "write_file", {"path": f"out{n}.txt", "content": "new work " * n}))  # noqa: E731
        read = oa_calls(("r", "read_file", {"path": "a.txt"}))
        # build 79: plan ticks alone earn nothing, every raise needs a real change on disk too
        self.stub.queue(OPENAI_PATH, self.PLAN, write(1), done(1), write(2), done(2), write(3), done(3), read, read,
                        oa_text("All steps are done."))
        agent = self.make_agent(max_steps=4)
        res = agent.run("do it")
        self.assertEqual(res.status, "done", res.final)
        self.assertGreater(len(self.stub.requests), 4)
        self.assertGreater(agent.max_steps, 4)
        self.assertGreaterEqual(agent._ext_count, 1)

    def test_plan_ticks_alone_no_longer_raise_the_limit(self):
        done = lambda n: oa_calls((f"d{n}", "plan", {"action": "done", "step": n}))  # noqa: E731
        read = oa_calls(("r", "read_file", {"path": "a.txt"}))
        self.stub.queue(OPENAI_PATH, self.PLAN, done(1), read, read, done(2), read, read, done(3), read, oa_text("All steps are done."))
        agent = self.make_agent(max_steps=4)
        res = agent.run("do it")
        self.assertEqual(res.status, "budget")
        self.assertEqual(agent._ext_count, 0)

    def test_a_plan_that_is_not_moving_keeps_the_limit(self):
        read = oa_calls(("r", "read_file", {"path": "a.txt"}))
        self.stub.queue(OPENAI_PATH, self.PLAN, *[read] * 30)
        agent = self.make_agent(max_steps=4)
        res = agent.run("do it")
        self.assertEqual(res.status, "budget")
        self.assertEqual(len(self.stub.requests), 4)

    def test_no_plan_no_raise_and_workers_and_jobs_opt_out(self):
        read = oa_calls(("r", "read_file", {"path": "a.txt"}))
        self.stub.queue(OPENAI_PATH, *[read] * 30)
        self.assertEqual(self.make_agent(max_steps=3).run("x").status, "budget")
        done = lambda n: oa_calls((f"d{n}", "plan", {"action": "done", "step": n}))  # noqa: E731
        self.stub.requests.clear()
        self.stub.script.clear()
        self.stub.queue(OPENAI_PATH, self.PLAN, done(1), read, *[read] * 30)
        agent = self.make_agent(max_steps=4)
        agent.extend_budget = False
        self.assertEqual(agent.run("do it").status, "budget")
        self.assertEqual(len(self.stub.requests), 4)

    def test_the_raise_is_capped_and_lasts_one_run(self):
        agent = self.make_agent(max_steps=10)
        self.assertEqual(agent._configured_steps, 10)
        self.assertEqual(agent.grow_mode, "on")  # build 79: no fixed count of raises any more
        self.assertFalse(hasattr(agent, "BUDGET_EXTENSIONS"))
        agent.max_steps = 99
        self.stub.queue(OPENAI_PATH, oa_text("ok"))
        agent.run("x")
        self.assertEqual(agent.max_steps, 10)

    def test_the_worker_engine_turns_the_raise_off(self):
        text = (ROOT / "trigami" / "mcpserver" / "engine.py").read_text(encoding="utf-8")
        self.assertIn("agent.extend_budget = False", text)


from tests.test_build50 import Base as FbBase  # noqa: E402
from trigami.fallback import LIMIT_WORDS, RUN_COUNTED, RUN_MAX_HINTS, RUN_MAX_STEPS  # noqa: E402


class FallbackTaskLimitTests(FbBase):
    def test_ask_for_help_is_counted_with_the_rest(self):
        self.assertIn("unsure", RUN_COUNTED)
        self.assertNotIn("down", RUN_COUNTED)
        w = self.make(mode="auto")
        outs = []
        for _i in range(4):
            w._help_used = False
            outs.append(w.ask_for_help({"question": "which way?"}))
        self.assertIn("Advice", outs[0])           # the first is the short question
        self.assertIn("Advice", outs[1])           # the next sends the chat: the one step
        self.assertEqual(outs[2], LIMIT_WORDS)     # nothing left for this task
        self.assertEqual(outs[3], LIMIT_WORDS)
        self.assertEqual(w.task_counts(), (1, RUN_MAX_STEPS))
        self.assertEqual(self.fb.calls, 2)

    def test_a_resumed_run_keeps_the_task_counts(self):
        w = self.make(mode="auto")
        w._help_used = False
        w.ask_for_help({"question": "q1"})
        self.assertEqual(w.task_counts(), (1, 0))
        counts = w.task_counts()
        w2 = self.make(mode="auto")   # the next run builds a new provider
        w2.new_run()
        self.assertEqual(w2.task_counts(), (0, 0))
        w2.restore_counts(*counts)
        self.assertEqual(w2.task_counts(), (1, 0))
        w2.restore_counts(5, 5)       # never above the limits
        self.assertEqual(w2.task_counts(), (RUN_MAX_HINTS, RUN_MAX_STEPS))
        w2.new_run()                  # a plain new run (not a resume) still starts over
        self.assertEqual(w2.task_counts(), (0, 0))

    def test_the_agent_restores_counts_after_new_run_and_reports_them(self):
        w = self.make(mode="auto")
        agent_like = mock.Mock()
        from trigami.agent import Agent
        self.assertTrue(hasattr(Agent, "task_help_counts"))
        a = Agent.__new__(Agent)
        a.provider, a.help_counts = w, (2, 1)
        self.assertEqual(a.task_help_counts(), (0, 0))
        w.restore_counts(2, 1)
        self.assertEqual(a.task_help_counts(), (2, 1))
        del agent_like

    def test_job_base_carries_the_counts(self):
        from trigami.job.headless import apply_base, pack_base
        w = self.make(mode="auto")
        w.restore_counts(2, 1)
        a = mock.Mock()
        a.base, a.review_cycles, a.provider = {"sha": "x", "snap": None}, 1, w
        from trigami.agent import Agent
        a.task_help_counts = lambda: Agent.task_help_counts(a)
        packed = pack_base(a)
        self.assertEqual(packed["help_counts"], [2, 1])
        b = mock.Mock()
        apply_base(b, packed)
        self.assertEqual(b.help_counts, (2, 1))


class SmallFixTests(unittest.TestCase):
    def test_release_date_is_this_builds_and_the_checklist_names_it(self):
        self.assertEqual(brand.RELEASE_DATE, "2026-12-08")
        self.assertRegex(brand.RELEASE_DATE, r"^\d{4}-\d{2}-\d{2}$")
        packaging = ROOT / "docs" / "PACKAGING.md"   # private (signing account, build machines): not in the public export
        if packaging.is_file():
            self.assertIn("RELEASE_DATE", packaging.read_text(encoding="utf-8"))
        self.assertEqual(brand.BUILD, "106")

    def test_release_date_goes_with_the_build_and_the_qa_doc(self):
        # Build 74 (item 144): the date was left stale for two builds. (BUILD, RELEASE_DATE) are pinned together here, so bumping
        # one means looking at the other; and when the build's QA doc exists its file name date must be the release date.
        self.assertEqual((brand.BUILD, brand.RELEASE_DATE), ("106", "2026-12-08"))
        docs = sorted((ROOT / "docs" / "builds").glob("BUILD%s_QA_*.md" % brand.BUILD))
        if not docs:
            self.skipTest("docs/BUILD%s_QA_<date>.md does not exist yet; write it, then this checks its date" % brand.BUILD)
        self.assertEqual(docs[-1].stem.rsplit("_", 1)[-1], brand.RELEASE_DATE)

    def test_attachments_have_a_total_cap_oldest_first(self):
        from trigami import attachments
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            now = time.time()
            names = []
            for i in range(5):
                p = folder / f"2026010{i}-000000-aaaa000{i}.png"
                p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 1000)
                import os
                os.utime(p, (now - 100000 + i * 10, now - 100000 + i * 10))
                names.append(p.name)
            (folder / "notes.txt").write_text("not ours")
            removed = attachments.prune(folder, keep=names[4], cap=2500, now=now)
            left = sorted(p.name for p in folder.iterdir())
            self.assertEqual(removed, 3)
            self.assertEqual(left, sorted(["notes.txt", names[3], names[4]]))
            # recent pictures and the one just saved are never removed, even over the cap
            fresh = folder / "20260201-000000-bbbb0000.png"
            fresh.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 5000)
            self.assertEqual(attachments.prune(folder, keep=fresh.name, cap=10, now=time.time()), 2)
            self.assertTrue(fresh.exists())

    def test_save_prunes(self):
        from trigami import attachments
        with tempfile.TemporaryDirectory() as d, mock.patch.object(attachments, "prune", wraps=attachments.prune) as pr:
            png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
            out = attachments.save(Path(d), png, "paste")
            self.assertEqual(pr.call_count, 1)
            self.assertEqual(pr.call_args.kwargs["keep"], Path(out["path"]).name)

    def test_stopping_the_overlay_ends_a_waiting_flow_at_once(self):
        import concurrent.futures
        from trigami.clip.overlay import TkOverlay
        o = TkOverlay()
        fut = concurrent.futures.Future()
        o._pending.add(fut)
        t0 = time.monotonic()
        o.stop()
        self.assertTrue(fut.done())
        self.assertIsNone(fut.result())
        self.assertLess(time.monotonic() - t0, 2)

    def test_the_coding_prompt_has_the_test_lines_in_both_styles(self):
        from trigami.agent import NATIVE_SYSTEM
        from trigami import textmode
        tb = Toolbox(Path(tempfile.gettempdir()))
        for text in (NATIVE_SYSTEM, textmode.system_prompt(tb)):
            self.assertIn("pytest -n auto", text)
            self.assertIn("only the tests that cover the code you changed", text)
            self.assertIn("Cannot find module", text)
            self.assertIn("node --test", text)
            self.assertIn('"test/**/*.test.js"', text)
        self.assertIn("Node 22", speed.TEST_HELP)


class ClipRaceTests(GuiCase):
    def png(self):
        return b"\x89PNG\r\n\x1a\n" + b"\x00" * 64

    def test_a_clip_with_no_run_going_really_starts_one(self):
        # pre_start runs chats.begin and chats.context under the start lock: this proves there is no deadlock and the run goes
        from trigami.ui import models_api
        app = self.inst.app
        notes = []
        self.stub.queue(OPENAI_PATH, oa_text("It is a small picture."))
        with mock.patch.object(models_api, "_note", lambda app_, text: notes.append(text)), \
                mock.patch.object(models_api, "check_run_pictures", lambda *a, **k: None):
            t = threading.Thread(target=lambda: models_api.deliver_clip(app, self.png(), "what is this?"))
            t.start()
            t.join(20)
            self.assertFalse(t.is_alive(), "deliver_clip hung (a deadlock on the start lock?)")
        last = self.finish_run()
        self.assertEqual(last["status"], "done")
        self.assertEqual(notes, [])
        self.assertTrue(any("what is this?" in str(r["body"]) for r in self.chat_requests()))

    def test_a_run_started_at_the_same_moment_wins_and_the_clip_only_notes_it(self):
        # The user's own run begins exactly between the clip's first "is anything running" look and its start: the picture check
        # in the middle is where the two meet, so that is where the run is begun.
        from trigami.ui import models_api
        app = self.inst.app
        notes = []
        before = (app.chats.record, app.chats.context())

        def user_starts_a_run(*a, **k):
            app.begin_run("userrun00001")
            return None
        try:
            with mock.patch.object(models_api, "_note", lambda app_, text: notes.append(text)), \
                    mock.patch.object(models_api, "check_run_pictures", user_starts_a_run):
                models_api.deliver_clip(app, self.png(), "what is this?")
        finally:
            app.end_run({"run": "userrun00001", "status": "done", "final": "", "steps": 0})
        self.assertEqual(len(notes), 1)
        self.assertIn("busy", notes[0])
        self.assertIn(".trigami/attachments/", notes[0])          # the picture is kept and its path told
        self.assertEqual((app.chats.record, app.chats.context()), before)   # the chat was not touched, so the user's run is not mixed up with the clip

    def test_start_runs_pre_start_inside_its_lock_after_the_busy_check(self):
        app = self.inst.app
        calls = []
        app.begin_run("userrun00002")
        try:
            from trigami.ui.store import ApiError
            with self.assertRaises(ApiError) as cm:
                app.runner.start("hello", pre_start=lambda: calls.append("called") or "ctx", origin="ui")
            self.assertEqual(cm.exception.status, 409)
            self.assertEqual(calls, [])                 # nothing in the chat was touched
        finally:
            app.end_run({"run": "userrun00002", "status": "done", "final": "", "steps": 0})

    def test_a_refused_start_does_not_reset_the_running_tasks_resume_count(self):
        app = self.inst.app
        app.runner._auto_resumes["chatx"] = 2
        app.begin_run("userrun00003")
        try:
            from trigami.ui.store import ApiError
            rec = app.chats.record
            key = rec["id"] if rec else ""
            app.runner._auto_resumes[key] = 2
            with self.assertRaises(ApiError):
                app.runner.start("hello", pre_start=lambda: "ctx", origin="ui")
            self.assertEqual(app.runner._auto_resumes.get(key), 2)
        finally:
            app.end_run({"run": "userrun00003", "status": "done", "final": "", "steps": 0})


if __name__ == "__main__":
    unittest.main()
