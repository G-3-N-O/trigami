"""Open the console on a phone (Settings > Phone): pairing codes, the QR code, the address choice, the
service worker files and the request-locality rule. Fakes only: no Tailscale, Telegram, push service,
model, or fixed local port."""

import base64
import json
import re
import unittest

from trigami.ui import console_link
from trigami.ui._qrcodegen import QrCode
from trigami.ui.console_link import peer_is_remote, tailscale_info

from ._pro import needs_pro
from .ui_harness import Client, GuiCase


def PairingCodes(clock):  # open core: the class lives in the private Pro package
    from trigami_pro.console import PairingCodes as P
    return P(clock)

STATUS = json.dumps({"Self": {"DNSName": "devbox.tail1234.ts.net.", "TailscaleIPs": ["100.64.1.2", "fd7a::1"]}})
NAME = "devbox.tail1234.ts.net"


def fake_tailscale(serve_port=None, present=True):
    def run(args):
        if not present:
            return None
        if args[:2] == ["status", "--json"]:
            return STATUS
        if args[:2] == ["serve", "status"]:
            if not serve_port:
                return "{}"
            return json.dumps({"Web": {NAME + ":443": {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{serve_port}"}}}}})
        return None
    return run


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@needs_pro
class CodeTests(unittest.TestCase):
    def test_single_use_and_expiry(self):
        clock = Clock()
        c = PairingCodes(clock)
        code, ttl = c.create()
        self.assertEqual(ttl, 600.0)
        self.assertGreaterEqual(len(code), 24)
        self.assertTrue(c.consume(code))
        self.assertFalse(c.consume(code))  # used
        code, _ = c.create()
        clock.t += 601
        self.assertFalse(c.consume(code))  # expired

    def test_only_one_active_code_and_guessing_locks(self):
        c = PairingCodes(Clock())
        first, _ = c.create()
        second, _ = c.create()
        self.assertFalse(c.consume(first))
        for _ in range(console_link.MAX_FAILS):
            c.consume("wrong")
        self.assertFalse(c.consume(second))


class QrTests(unittest.TestCase):
    def test_data_uri_is_an_svg(self):
        uri = console_link.qr_data_uri("https://" + NAME + "/?p=" + "x" * 32)
        self.assertTrue(uri.startswith("data:image/svg+xml;base64,"))
        svg = base64.b64decode(uri.split(",", 1)[1]).decode()
        self.assertIn("<svg", svg)
        self.assertNotIn("script", svg)

    def test_encoder_gives_the_spec_size(self):
        self.assertEqual(QrCode.encode_text("HELLO", QrCode.Ecc.LOW).get_size(), 21)  # version 1


class LocalityTests(unittest.TestCase):
    def test_rules(self):
        self.assertFalse(peer_is_remote("127.0.0.1", "127.0.0.1", "127.0.0.1:80", {}))
        self.assertFalse(peer_is_remote("100.64.1.2", "100.64.1.2", "100.64.1.2:80", {}))  # own window on a Tailscale bind
        self.assertTrue(peer_is_remote("100.64.9.9", "100.64.1.2", "100.64.1.2:80", {}))  # another machine
        self.assertTrue(peer_is_remote("127.0.0.1", "127.0.0.1", "127.0.0.1:80", {"x-forwarded-for": "100.1.1.1"}))
        self.assertTrue(peer_is_remote("127.0.0.1", "127.0.0.1", NAME, {}))  # Serve's name in Host


class TailscaleTests(unittest.TestCase):
    def test_info(self):
        info = tailscale_info(fake_tailscale())
        self.assertEqual((info["found"], info["name"], info["ip"]), (True, NAME, "100.64.1.2"))
        self.assertFalse(tailscale_info(fake_tailscale(present=False))["found"])
        self.assertFalse(tailscale_info(lambda a: "not json")["found"])


class ConsoleCase(GuiCase):
    def setUp(self):
        super().setUp()
        self.app = self.inst.app
        self.app.tailscale_run = fake_tailscale()

    def pair(self):
        self.app.tailscale_run = fake_tailscale(self.inst.port)
        return self.c.post("/api/phone/console/pair")[2]


class AddressTests(ConsoleCase):
    @needs_pro
    def test_nothing_until_serve_points_here(self):
        v = self.c.get("/api/phone/console")[2]
        self.assertEqual(v["kind"], "none")
        self.assertIn(f"http://127.0.0.1:{self.inst.port}", v["serve_command"])
        self.assertEqual(self.c.post("/api/phone/console/pair")[0], 409)

    @needs_pro
    def test_https_when_serve_points_here(self):
        self.app.tailscale_run = fake_tailscale(self.inst.port)
        v = self.c.get("/api/phone/console")[2]
        self.assertEqual((v["kind"], v["host"]), ("https", NAME))
        out = self.c.post("/api/phone/console/pair")[2]
        self.assertTrue(out["link"].startswith("https://" + NAME + "/?p="))
        self.assertNotIn(self.inst.token, json.dumps(out))
        self.assertNotIn(self.inst.token, json.dumps(v))
        # the Host the phone sends is now answered
        self.assertEqual(Client(self.inst, host=NAME).get("/manifest.webmanifest")[0], 200)


class PairingFlowTests(ConsoleCase):
    def _post(self, code, **extra):
        anon = Client(self.inst, cookie=False, header=False, host=NAME)
        h = {"Content-Type": "application/x-www-form-urlencoded", "Sec-Fetch-Site": "same-origin"}
        h.update(extra)
        return anon.request("POST", "/", headers=h, raw_body=f"p={code}".encode())

    @needs_pro
    def test_exchange_sets_the_cookie_once(self):
        code = re.search(r"\?p=(.+)$", self.pair()["link"]).group(1)
        anon = Client(self.inst, cookie=False, header=False, host=NAME)
        status, headers, _ = anon.get(f"/?p={code}")  # build 67: the link only shows the confirm page
        self.assertEqual(status, 200)
        self.assertNotIn("Set-Cookie", headers)
        status, headers, _ = self._post(code)
        self.assertEqual(status, 200)
        cookie = headers["Set-Cookie"]
        self.assertIn(f"sh_session={self.inst.token}", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("Max-Age=", cookie)
        self.assertEqual(self._post(code)[0], 401)  # single use

    @needs_pro
    def test_wrong_code_gets_no_cookie(self):
        self.pair()
        status, headers, _ = self._post("nope")
        self.assertEqual(status, 401)
        self.assertNotIn("Set-Cookie", headers)

    @needs_pro
    def test_secure_flag_behind_https_proxy(self):
        code = re.search(r"\?p=(.+)$", self.pair()["link"]).group(1)
        _s, headers, _ = self._post(code, **{"X-Forwarded-Proto": "https"})
        self.assertIn("Secure", headers["Set-Cookie"])

    @needs_pro
    def test_proxied_request_cannot_mint_a_code_or_set_up_telegram(self):
        self.app.tailscale_run = fake_tailscale(self.inst.port)
        fwd = {"X-Forwarded-For": "100.64.9.9"}
        self.assertEqual(self.c.request("POST", "/api/phone/console/pair", {}, headers=fwd)[0], 403)
        self.assertEqual(self.c.request("POST", "/api/phone/pair", {}, headers=fwd)[0], 403)
        self.assertEqual(self.c.get("/api/phone/console", headers=fwd)[0], 200)  # looking is fine

    @needs_pro
    def test_cancel(self):
        code = re.search(r"\?p=(.+)$", self.pair()["link"]).group(1)
        self.assertEqual(self.c.delete("/api/phone/console/pair")[0], 200)
        self.assertEqual(self._post(code)[0], 401)

    @needs_pro
    def test_paused_while_auto_allow_is_on(self):
        self.app.tailscale_run = fake_tailscale(self.inst.port)
        self.app.braveheart = True
        status, _h, body = self.c.post("/api/phone/console/pair")
        self.assertEqual(status, 409)
        self.assertIn("phone access is paused", body["error"])


class PwaFileTests(GuiCase):
    def test_files_need_the_cookie_only(self):
        for path, ctype in (("/manifest.webmanifest", "application/manifest+json"), ("/sw.js", "text/javascript"),
                            ("/logo-mark-192.png", "image/png"), ("/logo-mark-512.png", "image/png")):
            status, headers, _ = Client(self.inst, header=False).get(path)
            self.assertEqual(status, 200, path)
            self.assertTrue(headers["Content-Type"].startswith(ctype), path)
            self.assertEqual(Client(self.inst, cookie=False, header=False).get(path)[0], 401, path)

    def test_manifest_and_worker_content(self):
        m = self.c.get("/manifest.webmanifest")[2]
        self.assertEqual((m["display"], m["start_url"]), ("standalone", "/"))
        self.assertEqual({i["sizes"] for i in m["icons"]}, {"192x192", "512x512"})
        sw = self.c.get("/sw.js")[2].decode()
        self.assertNotIn("caches.", sw)  # the worker stores nothing
        index = self.c.get("/")[2].decode()
        self.assertIn('rel="manifest" href="/manifest.webmanifest" crossorigin="use-credentials"', index)
        self.assertNotIn("serviceWorker", index)  # registration lives in app.js and only runs in a secure context

class PhoneConsoleLicenseGateTests(ConsoleCase):
    """2.0.0 build 103: opening Trigami from another computer is Free (the token, cookie and header checks still apply); the
    phone console (its routes and the pairing code swap) is Pro. The window on this PC is never gated. Telegram approvals are
    not part of this gate."""

    def setUp(self):
        super().setUp()
        from unittest import mock
        import os
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from trigami import licensing
        from trigami.licensing import buildflags, keys as K
        from trigami.licensing.token import b64u_encode
        pub = b64u_encode(Ed25519PrivateKey.generate().public_key().public_bytes_raw())
        for p in (mock.patch.object(buildflags, "ALLOW_TEST_KEYS", True), mock.patch.dict(os.environ, {K.LICENSE_TEST_ENV: pub})):
            p.start()
            self.addCleanup(p.stop)
        licensing.install(self.app.home, post=mock.Mock(), mid="0" * 32)
        self.addCleanup(licensing.uninstall)

    def test_another_computer_uses_the_gui_on_free(self):
        fwd = {"X-Forwarded-For": "100.64.9.9"}
        for path in ("/api/state", "/api/projects", "/app.js", "/"):
            self.assertEqual(self.c.get(path, headers=fwd)[0], 200, path)

    def test_auth_still_applies_to_another_computer(self):
        fwd = {"X-Forwarded-For": "100.64.9.9"}
        bare = Client(self.inst, cookie=False, header=False)
        for path in ("/api/state", "/api/projects", "/app.js"):
            self.assertEqual(bare.get(path, headers=fwd)[0], 401, path)
        self.assertEqual(Client(self.inst, cookie=False, header=False).get("/?t=wrong", headers=fwd)[0], 401)
        no_header = Client(self.inst, header=False)  # a cookie alone may read but not write
        self.assertEqual(no_header.get("/api/state", headers=fwd)[0], 200)
        self.assertEqual(no_header.request("POST", "/api/run", {}, headers=fwd)[0], 403)

    def test_the_phone_console_is_refused_from_another_device_without_pro(self):
        fwd = {"X-Forwarded-For": "100.64.9.9"}
        status, _h, body = self.c.get("/api/phone/console", headers=fwd)  # the view loads and says why pairing is off
        self.assertEqual(status, 200)
        self.assertIn("Pro", body["blocked"])
        self.assertEqual(body["pairing_seconds"], 0)
        status, _h, body = self.c.request("POST", "/api/phone/console/pair", {}, headers=fwd)
        self.assertEqual(status, 403)
        self.assertIn("Pro", body["error"])

    def test_a_pairing_code_is_not_swapped_without_pro(self):
        from trigami.ui import pairpages
        anon = Client(self.inst, cookie=False, header=False)
        h = {"Content-Type": "application/x-www-form-urlencoded", "Sec-Fetch-Site": "same-origin"}
        status, headers, body = anon.request("POST", "/", headers=h, raw_body=b"p=" + b"x" * 32)
        self.assertEqual(status, 403)
        self.assertNotIn("Set-Cookie", headers)
        self.assertEqual(body, pairpages.pro_page())

    def test_the_window_on_this_pc_is_never_gated(self):
        self.assertEqual(self.c.get("/api/phone/console")[0], 200)
        self.assertEqual(self.c.get("/")[0], 200)


if __name__ == "__main__":
    unittest.main()
