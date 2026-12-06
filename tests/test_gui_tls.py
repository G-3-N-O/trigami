"""Build 38: HTTPS for the browser UI when it listens beyond loopback."""

from __future__ import annotations

import http.client
import json
import ssl
import unittest
from pathlib import Path

from tests.ui_harness import Client, GuiCase
from trigami.ui import launch, tls
from ._pro import needs_pro

try:
    import cryptography  # noqa: F401
    HAVE_CRYPTO = True
except ImportError:  # pragma: no cover
    HAVE_CRYPTO = False


@unittest.skipUnless(HAVE_CRYPTO, "needs the cryptography package")
class CertificateTests(GuiCase):
    def test_made_once_and_reused_for_the_same_address(self):
        a = tls.ensure(self.home, "192.168.1.20", names=["mypc", "localhost"])
        self.assertTrue(a.created)
        self.assertEqual(a.addresses, ["192.168.1.20"])
        b = tls.ensure(self.home, "192.168.1.20", names=["mypc", "localhost"])
        self.assertFalse(b.created)
        self.assertEqual(a.fingerprint, b.fingerprint)
        self.assertRegex(a.fingerprint, r"^([0-9A-F]{2}:){31}[0-9A-F]{2}$")

    def test_a_new_address_or_name_makes_a_new_certificate(self):
        a = tls.ensure(self.home, "192.168.1.20", names=["mypc", "localhost"])
        b = tls.ensure(self.home, "192.168.1.21", names=["mypc", "localhost"])
        c = tls.ensure(self.home, "192.168.1.21", names=["otherpc", "localhost"])
        self.assertTrue(b.created and c.created)
        self.assertEqual(len({a.fingerprint, b.fingerprint, c.fingerprint}), 3)

    def test_certificate_names_and_server_auth(self):
        from cryptography import x509
        info = tls.ensure(self.home, "10.1.2.3", names=["mypc", "mypc.home.arpa", "localhost"])
        cert = x509.load_pem_x509_certificate(info.cert_path.read_bytes())
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        self.assertEqual(san.get_values_for_type(x509.DNSName), ["mypc", "mypc.home.arpa", "localhost"])
        self.assertEqual([str(i) for i in san.get_values_for_type(x509.IPAddress)], ["10.1.2.3"])
        eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        self.assertIn(x509.oid.ExtendedKeyUsageOID.SERVER_AUTH, list(eku))

    def test_wildcard_bind_puts_no_address_in_the_certificate(self):
        self.assertEqual(tls.ensure(self.home, "0.0.0.0", names=["mypc", "localhost"]).addresses, [])

    def test_missing_cryptography_is_a_plain_error(self):
        def gen(names, addresses):
            raise ImportError("no")
        with self.assertRaises(tls.TlsError) as cm:
            tls.ensure(self.home, "192.168.1.20", names=["mypc"], generate=gen)
        self.assertIn("cryptography", str(cm.exception))

    def test_host_names_are_cleaned(self):
        self.assertEqual(tls.host_names(gethostname=lambda: "MyPC", getfqdn=lambda: "MyPC.Home.Arpa"),
                         ["mypc", "mypc.home.arpa", "localhost"])
        self.assertEqual(tls.host_names(gethostname=lambda: "bad name!", getfqdn=None), ["localhost"])


@unittest.skipUnless(HAVE_CRYPTO, "needs the cryptography package")
class NetworkBindTests(GuiCase):
    def _start(self, **kw):
        (self.home / "gui.json").write_text(json.dumps({"auth_token": "a-long-enough-token-1234"}))
        inst = launch.start_instance(host="0.0.0.0", models=str(self.models), workspace=str(self.ws),
                                     home=self.home, trust_env=False, **kw)
        self.addCleanup(inst.stop)
        return inst

    @needs_pro
    def test_network_bind_serves_https(self):
        inst = self._start()
        self.assertTrue(inst.server.tls)
        self.assertTrue(inst.base_url.startswith("https://"))
        status, _h, _b = Client(inst).get("/api/state")
        self.assertEqual(status, 200)

    def test_plain_http_to_the_https_port_gets_nothing(self):
        inst = self._start()
        conn = http.client.HTTPConnection("127.0.0.1", inst.port, timeout=10)
        with self.assertRaises((http.client.HTTPException, ConnectionError, OSError)):
            conn.request("GET", "/api/state")
            conn.getresponse().read()
        conn.close()

    def test_bootstrap_cookie_is_secure(self):
        inst = self._start()
        status, headers, _b = Client(inst, cookie=False, header=False).get(f"/?t={inst.token}")
        self.assertEqual(status, 303)
        cookie = dict((k.lower(), v) for k, v in headers.items()).get("set-cookie", "")
        self.assertIn("Secure", cookie)

    @needs_pro
    def test_the_computer_name_is_an_accepted_host(self):
        inst = self._start()
        name = [n for n in inst.tls.names if n != "localhost"]
        if not name:
            self.skipTest("this computer has no usable host name")
        status, _h, _b = Client(inst, host=f"{name[0]}:{inst.port}").get("/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(Client(inst, host=f"evil.example:{inst.port}").get("/api/state")[0], 403)

    def test_local_window_gets_its_own_loopback_http_listener(self):
        inst = self._start(local_window=True)
        self.assertIsNotNone(inst.local)
        self.assertTrue(inst.window_url.startswith(f"http://127.0.0.1:{inst.local.port}/?t="))
        conn = http.client.HTTPConnection("127.0.0.1", inst.local.port, timeout=10)
        conn.request("GET", "/api/state", headers={"Cookie": f"sh_session={inst.token}", "X-Trigami-Token": inst.token})
        self.assertEqual(conn.getresponse().status, 200)
        conn.close()
        self.assertIs(inst.app.server, inst.server)  # the loopback listener never replaces the app's own server

    def test_http_flag_keeps_plain_http(self):
        inst = self._start(plain_http=True)
        self.assertFalse(inst.server.tls)
        self.assertTrue(inst.base_url.startswith("http://"))

    @needs_pro
    def test_about_shows_the_fingerprint(self):
        inst = self._start()
        status, _h, body = Client(inst).get("/api/about")
        self.assertEqual(status, 200)
        self.assertEqual(body["https"]["fingerprint"], inst.tls.fingerprint)

    def test_loopback_stays_plain_http(self):
        self.assertFalse(self.inst.server.tls)
        self.assertIsNone(self.inst.tls)


if __name__ == "__main__":
    unittest.main()
