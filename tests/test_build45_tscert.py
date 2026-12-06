"""Build 45 (1.7.2): a trusted Tailscale certificate for the *.ts.net name, chosen by SNI; the window's own
self-signed certificate is never touched. No real Tailscale and no network: a fake `tailscale` writes certificates
made here (a leaf signed by a small test CA, saved as a full chain like the real one)."""

from __future__ import annotations

import datetime
import json
import socket
import ssl
import tempfile
import threading
import unittest
from pathlib import Path

from trigami.ui import tls, tscert

try:
    import cryptography  # noqa: F401
    HAVE_CRYPTO = True
except ImportError:  # pragma: no cover
    HAVE_CRYPTO = False

DOMAIN = "box.tail1234.ts.net"
UTC = datetime.timezone.utc


def make_chain(domain: str = DOMAIN, days: int = 89, started_ago: int = 1) -> tuple[str, str, str]:
    """(full-chain PEM: leaf then CA, leaf key PEM, CA PEM)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    now = datetime.datetime.now(UTC)
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=365))
          .not_valid_after(now + datetime.timedelta(days=3650))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .sign(ca_key, hashes.SHA256()))
    leaf = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, domain)]))
            .issuer_name(ca_name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=started_ago))
            .not_valid_after(now + datetime.timedelta(days=days))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(domain)]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    enc = serialization.Encoding.PEM
    leaf_pem, ca_pem = leaf.public_bytes(enc).decode(), ca.public_bytes(enc).decode()
    key_pem = key.private_bytes(enc, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    return leaf_pem + ca_pem, key_pem, ca_pem


class FakeTailscale:
    """Stands in for the tailscale program. `domain` None means the tailnet has HTTPS off."""

    def __init__(self, domain=DOMAIN, cert_days: int = 89, fail: str = "", down: bool = False) -> None:
        self.domain, self.cert_days, self.fail, self.down = domain, cert_days, fail, down
        self.calls: list[list[str]] = []
        self.certs = 0

    def __call__(self, args, timeout=8):
        self.calls.append(list(args))
        if self.down:
            return -1, "", "Tailscale is not installed"
        if args[:2] == ["status", "--json"]:
            return 0, json.dumps({"CertDomains": [self.domain] if self.domain else []}), ""
        if args[0] == "cert":
            if self.fail:
                return 1, "", self.fail
            chain, key, _ = make_chain(args[-1], self.cert_days)
            Path(args[args.index("--cert-file") + 1]).write_text(chain, encoding="ascii")
            Path(args[args.index("--key-file") + 1]).write_text(key, encoding="ascii")
            self.certs += 1
            return 0, "", ""
        return 1, "", "unknown"


@unittest.skipUnless(HAVE_CRYPTO, "needs the cryptography package")
class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        self.logged: list[str] = []

    def make(self, fake: FakeTailscale, **kw) -> tscert.TailscaleCert:
        return tscert.TailscaleCert(self.home, run=fake, log=self.logged.append, **kw)


class ChainParsing(Base):
    def test_split_and_leaf(self):
        chain, _key, ca = make_chain()
        blocks = tscert.split_pem(chain)
        self.assertEqual(len(blocks), 2)
        self.assertEqual(tscert.leaf_of(chain), blocks[0])
        self.assertEqual(blocks[1].strip(), ca.strip())
        self.assertEqual(tscert.leaf_of("not a certificate"), "")

    def test_fingerprints_use_the_leaf_of_a_full_chain(self):
        chain, _key, _ca = make_chain()
        leaf = tscert.leaf_of(chain)
        self.assertEqual(tls.fingerprint_of(chain), tls.fingerprint_of(leaf))
        self.assertEqual(tls.thumbprint_of(chain), tls.thumbprint_of(leaf))
        self.assertRegex(tls.fingerprint_of(chain), r"^([0-9A-F]{2}:){31}[0-9A-F]{2}$")

    def test_a_corrupt_leaf_still_raises_value_error(self):
        with self.assertRaises(ValueError):
            tls.fingerprint_of("-----BEGIN CERTIFICATE-----\nnot base64!\n-----END CERTIFICATE-----\n")
        with self.assertRaises(ValueError):
            tls.fingerprint_of("")

    def test_validity_and_names_come_from_the_leaf(self):
        chain, _k, _c = make_chain(days=40)
        end, names = tscert.cert_facts(chain)
        self.assertEqual(names, [DOMAIN])
        self.assertTrue(39 < tscert.days_left(chain) < 41)
        self.assertTrue(tls._still_valid(chain, 30))
        self.assertFalse(tls._still_valid(chain, 45))

    def test_self_signed_file_replaced_by_a_chain_is_kept_not_regenerated(self):
        a = tls.ensure(self.home, "10.0.0.5", names=["mypc", "localhost"])
        chain, _k, _c = make_chain("mypc")
        a.cert_path.write_text(chain, encoding="ascii")  # a chain in the window's own file: parsed, not discarded
        b = tls.ensure(self.home, "10.0.0.5", names=["mypc", "localhost"])
        self.assertFalse(b.created)
        self.assertEqual(b.fingerprint, tls.fingerprint_of(chain))


class Domain(Base):
    def test_cert_domain(self):
        self.assertEqual(tscert.cert_domain(json.dumps({"CertDomains": ["Box.Tail1.ts.net."]})), "box.tail1.ts.net")
        self.assertEqual(tscert.cert_domain(json.dumps({"CertDomains": []})), "")
        self.assertEqual(tscert.cert_domain(json.dumps({"CertDomains": ["evil.example.com"]})), "")
        self.assertEqual(tscert.cert_domain("{"), "")
        self.assertEqual(tscert.cert_domain(None), "")


class Renewal(Base):
    def test_fetched_when_missing_then_reused(self):
        fake = FakeTailscale()
        tc = self.make(fake)
        tc.port = 8780
        st = tc.refresh()
        self.assertEqual(st["state"], "ready")
        self.assertEqual(fake.certs, 1)
        self.assertTrue(tc.cert_path.is_file() and tc.key_path.is_file())
        self.assertEqual(st["url"], f"https://{DOMAIN}:8780")
        self.assertEqual(st["line"], f"Trusted address: https://{DOMAIN}:8780")
        tc2 = self.make(fake)  # a restart: the files are fine, no second fetch
        tc2.port = 8780
        self.assertEqual(tc2.refresh()["state"], "ready")
        self.assertEqual(fake.certs, 1)

    def test_renewed_when_30_days_or_fewer_remain(self):
        fake = FakeTailscale(cert_days=89)
        tc = self.make(fake)
        tc.refresh()
        self.assertEqual(fake.certs, 1)
        later = datetime.datetime.now(UTC) + datetime.timedelta(days=58)  # 31 days left: not yet
        tc.clock = lambda: later
        tc.refresh()
        self.assertEqual(fake.certs, 1)
        later = datetime.datetime.now(UTC) + datetime.timedelta(days=60)  # 29 days left: renew
        tc.clock = lambda: later
        tc.refresh()
        self.assertEqual(fake.certs, 2)

    def test_needs_renewal_boundaries(self):
        chain, _k, _c = make_chain(days=31)
        now = datetime.datetime.now(UTC)
        self.assertFalse(tscert.needs_renewal(chain, DOMAIN, now))
        self.assertTrue(tscert.needs_renewal(chain, DOMAIN, now + datetime.timedelta(days=2)))
        self.assertTrue(tscert.needs_renewal(chain, "other.ts.net", now))  # not the name we serve
        self.assertTrue(tscert.needs_renewal("junk", DOMAIN, now))

    def test_failed_renewal_keeps_the_valid_certificate_and_logs_once(self):
        fake = FakeTailscale(cert_days=89)
        tc = self.make(fake)
        tc.refresh()
        before = tc.cert_path.read_bytes()
        fake.fail = "HTTPS not enabled"
        tc.clock = lambda: datetime.datetime.now(UTC) + datetime.timedelta(days=70)  # 19 days left, still valid
        self.assertEqual(tc.refresh()["state"], "ready")
        self.assertEqual(tc.refresh()["state"], "ready")
        self.assertEqual(tc.cert_path.read_bytes(), before)
        self.assertEqual(len(self.logged), 1)


class Failure(Base):
    def test_cert_command_fails_so_self_signed_only(self):
        fake = FakeTailscale(fail="HTTPS is not enabled for your tailnet")
        tc = self.make(fake)
        tc.port = 8780
        st = tc.refresh()
        tc.refresh()
        self.assertEqual(st["state"], "unavailable")
        self.assertIn("HTTPS is not enabled", st["line"])
        self.assertTrue(st["line"].startswith("No trusted address: "))
        self.assertEqual(st["url"], "")
        self.assertEqual(len(self.logged), 1)  # logged once, not at each check
        self.assertIsNone(tc.context_for(DOMAIN))
        self.assertFalse(tc.cert_path.exists())
        self.assertEqual(list(tc.dir.glob("new-*")), [])  # no half-written files left

    def test_no_cert_domain_and_no_tailscale(self):
        tc = self.make(FakeTailscale(domain=None))
        self.assertEqual(tc.refresh()["state"], "unavailable")
        self.assertIn("HTTPS certificates", tc.status()["reason"])
        tc = self.make(FakeTailscale(down=True))
        st = tc.refresh()
        self.assertEqual(st["state"], "unavailable")
        self.assertIn("not installed", st["reason"])

    def test_nothing_raises(self):
        def boom(args, timeout=8):
            raise RuntimeError("boom")
        tc = tscert.TailscaleCert(self.home, run=boom, log=self.logged.append)
        self.assertEqual(tc.refresh()["state"], "unavailable")

    def test_garbage_certificate_from_tailscale_is_refused(self):
        class Bad(FakeTailscale):
            def __call__(self, args, timeout=8):
                if args[0] == "cert":
                    Path(args[args.index("--cert-file") + 1]).write_text("junk", encoding="ascii")
                    Path(args[args.index("--key-file") + 1]).write_text("junk", encoding="ascii")
                    return 0, "", ""
                return super().__call__(args, timeout)
        tc = self.make(Bad())
        self.assertEqual(tc.refresh()["state"], "unavailable")
        self.assertFalse(tc.cert_path.exists())


class Sni(Base):
    def _serve(self, ctx):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        stop = threading.Event()

        def run():
            srv.settimeout(0.2)
            while not stop.is_set():
                try:
                    conn, _ = srv.accept()
                except OSError:
                    continue
                try:
                    with ctx.wrap_socket(conn, server_side=True) as s:
                        s.recv(1)
                except (ssl.SSLError, OSError):
                    pass
        t = threading.Thread(target=run, daemon=True)
        t.start()

        def close():
            stop.set()
            t.join(2)
            srv.close()
        self.addCleanup(close)
        return srv.getsockname()[1]

    def _peer_der(self, port, name):
        c = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        c.check_hostname = False
        c.verify_mode = ssl.CERT_NONE
        with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
            with c.wrap_socket(raw, server_hostname=name) as s:
                der = s.getpeercert(binary_form=True)
                s.send(b"x")
                return der

    def test_ts_net_name_gets_the_tailscale_certificate_everything_else_the_old_one(self):
        info = tls.ensure(self.home, "127.0.0.1", names=["mypc", "localhost"])
        old_fp = info.fingerprint
        old_bytes = info.cert_path.read_bytes()
        tc = self.make(FakeTailscale())
        ctx = info.context(tc)
        port = self._serve(ctx)
        # Before the certificate is fetched, even the ts.net name gets the window's own certificate.
        import hashlib
        fp = lambda der: ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest())
        self.assertEqual(fp(self._peer_der(port, DOMAIN)), old_fp)
        tc.refresh()
        want = tls.fingerprint_of(tc.cert_path.read_text(encoding="ascii"))
        self.assertNotEqual(want, old_fp)
        self.assertEqual(fp(self._peer_der(port, DOMAIN)), want)
        self.assertEqual(fp(self._peer_der(port, DOMAIN.upper())), want)
        self.assertEqual(fp(self._peer_der(port, "mypc")), old_fp)
        self.assertEqual(fp(self._peer_der(port, "192.0.2.30")), old_fp)  # an IP sends no SNI at all
        self.assertEqual(fp(self._peer_der(port, "other.ts.net")), old_fp)
        # The window's own certificate was never regenerated or rewritten.
        self.assertEqual(info.cert_path.read_bytes(), old_bytes)
        again = tls.ensure(self.home, "127.0.0.1", names=["mypc", "localhost"])
        self.assertFalse(again.created)
        self.assertEqual(again.fingerprint, old_fp)

    def test_the_full_chain_is_sent_and_verifies(self):
        info = tls.ensure(self.home, "127.0.0.1", names=["mypc", "localhost"])
        tc = self.make(FakeTailscale())
        port = self._serve(info.context(tc))
        tc.refresh()
        ca = tscert.split_pem(tc.cert_path.read_text(encoding="ascii"))[1]
        c = ssl.create_default_context(cadata=ca)
        c.verify_flags &= ~ssl.VERIFY_X509_STRICT
        with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
            with c.wrap_socket(raw, server_hostname=DOMAIN) as s:  # verifies the name and the chain
                self.assertEqual(s.getpeercert()["subjectAltName"], (("DNS", DOMAIN),))
                s.send(b"x")

    def test_a_context_with_no_tailscale_object_is_the_old_behavior(self):
        info = tls.ensure(self.home, "127.0.0.1", names=["mypc", "localhost"])
        self.assertIsNone(info.context().sni_callback)


class HostAndStatus(Base):
    class Srv:
        port = 8780

        def __init__(self):
            self.extra_hosts = set()

        def allow_host(self, name):
            self.extra_hosts.update({name, name + ":443"})

    def test_host_header_accepts_the_ts_net_name_with_the_port(self):
        tc = self.make(FakeTailscale())
        srv = self.Srv()
        tc.server, tc.port = srv, srv.port
        tc.refresh()
        tc._accept_name()
        self.assertIn(f"{DOMAIN}:8780", srv.extra_hosts)
        self.assertIn(DOMAIN, srv.extra_hosts)

    def test_host_not_accepted_when_there_is_no_certificate(self):
        tc = self.make(FakeTailscale(fail="no"))
        srv = self.Srv()
        tc.server, tc.port = srv, srv.port
        tc.refresh()
        tc._accept_name()
        self.assertEqual(srv.extra_hosts, set())

    def test_status_text_before_during_and_without_tls(self):
        tc = self.make(FakeTailscale())
        self.assertIn("checking", tc.status()["line"])
        class App:  # loopback window: nothing to do
            tls_info = None
        self.assertEqual(tscert.trusted_status(App())["state"], "off")
        self.assertIn("this computer only", tscert.trusted_status(App())["line"])

    def test_pairing_address_prefers_the_trusted_name(self):
        from trigami.ui import console_link
        tc = self.make(FakeTailscale())
        tc.port = 8780
        tc.refresh()

        class Cfg:
            def load(self):
                return {}

        class App:
            config = Cfg()
            port = 8780
            bind_host = "192.0.2.30"
            tls_info = object()
            tailscale_cert = tc
            tailscale_run = staticmethod(lambda args: None)
            server = None
        a = console_link.address(App())
        self.assertEqual(a["kind"], "https")
        self.assertEqual(a["base"], f"https://{DOMAIN}:8780")


if __name__ == "__main__":
    unittest.main()
