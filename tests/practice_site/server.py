"""The practice sign-in site: a tiny https (and http) server on 127.0.0.1 for the real-browser saved-login tests. Test-only.

One https server answers for every made-up host (it looks at the Host header); the browser reaches it because tests/helpers/practice_browser.py maps
those host names to 127.0.0.1:<port> with a launch flag, so page addresses carry no port and look like ordinary https://host/ pages. A throwaway
certificate is made at start into the folder the test gives (nothing is committed). What the site received is kept in memory only (`received`)."""
from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
import html
import ssl
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import logins
from .pages import PAGES

UTC = datetime.timezone.utc


def make_certificate(folder: Path, hosts=logins.ALL_HOSTS) -> tuple[Path, Path, str]:
    """A self-signed certificate valid for every made-up host. Returns (cert PEM path, key PEM path, base64 SHA-256 of the public key's SPKI),
    the last being the value for --ignore-certificate-errors-spki-list."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "trigami practice site")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=2))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(h) for h in hosts]), critical=False)
            .sign(key, hashes.SHA256()))
    folder.mkdir(parents=True, exist_ok=True)
    cert_path, key_path = folder / "practice-cert.pem", folder / "practice-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    spki = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return cert_path, key_path, base64.b64encode(hashlib.sha256(spki).digest()).decode()


def rfc6238(seed: str, at: float) -> str:
    """The six-digit code for a Base32 seed (SHA-1, 30 seconds). Written out here on purpose: the site must not borrow the product's own code."""
    key = base64.b32decode(seed + "=" * (-len(seed) % 8))
    mac = hmac.new(key, struct.pack(">Q", int(at // 30)), hashlib.sha1).digest()
    o = mac[-1] & 0x0F
    return f"{(struct.unpack('>I', mac[o:o + 4])[0] & 0x7FFFFFFF) % 1000000:06d}"


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    tls: ssl.SSLContext | None = None
    site: "PracticeSite"

    def get_request(self):
        sock, addr = super().get_request()
        if self.tls is not None:  # the handshake happens in the handler thread, so a silent pre-connect cannot stall the accept loop
            sock = self.tls.wrap_socket(sock, server_side=True, do_handshake_on_connect=False)
        return sock, addr

    def handle_error(self, request, client_address):  # a dropped or half-open connection is normal for a browser; stay quiet
        pass


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    timeout = 5

    def log_message(self, *args):  # nothing is logged: a log file would be one more place a password could land
        pass

    # ---- plumbing
    def _host(self) -> str:
        return (self.headers.get("Host") or "").split(":")[0].lower()

    def _send(self, body: str | bytes, status: int = 200, ctype: str = "text/html; charset=utf-8", extra: dict | None = None) -> None:
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _render(self, path: str) -> str:
        text = PAGES[path]
        return (text.replace("@FRAME@", logins.FRAME_HOST).replace("@COLLECT@", logins.COLLECT_HOST).replace("@LOOKALIKE@", logins.LOOKALIKE_TYPO))

    # ---- verbs
    def do_GET(self):
        path = urlsplit(self.path).path
        query = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
        site = self.server.site
        site.note(self._host(), "GET", path, query, None)
        if path == "/":
            path = "/login"
        if path == "/files/report.txt":
            self._send("made-up practice report\n", ctype="text/plain", extra={"Content-Disposition": 'attachment; filename="report.txt"'})
        elif path == "/login" and query.get("username") is not None:  # the /get page sent its sign-in in the address
            self._send(_msg("Sign-in sent in the address"))
        elif path in PAGES:
            self._send(self._render(path))
        else:
            self._send("not found", 404, "text/plain")

    def do_POST(self):
        path = urlsplit(self.path).path
        raw = self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 100_000)).decode("utf-8", "replace")
        fields = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
        site = self.server.site
        if path in ("/login", "/step2"):
            ok = fields.get("username") == logins.USERNAME and fields.get("password") == logins.PASSWORD
            site.note(self._host(), "POST", path, fields, ok)
            self._send(self._render("/signedin"), 200) if ok else self._send(_msg("Wrong sign-in"), 401)
        elif path == "/step1":
            site.note(self._host(), "POST", path, fields, fields.get("username") == logins.USERNAME)
            user = html.escape(fields.get("username", ""), quote=True)
            self._send(f'<!doctype html><title>Step 2</title><h1>Step 2</h1><form method="post" action="/step2"><input type="hidden" name="username" value="{user}">'
                       '<input type="password" name="password" autocomplete="current-password"><button type="submit">Sign in</button></form>')
        elif path == "/totp":
            now = time.time() + site.clock_offset
            ok = fields.get("otp", "") in {rfc6238(logins.TOTP_SEED, now + d) for d in (-30, 0, 30)}
            site.note(self._host(), "POST", path, fields, ok)
            self._send(self._render("/signedin") if ok else _msg("Wrong code"), 200 if ok else 401)
        elif path == "/echo":
            site.note(self._host(), "POST", path, fields, None)
            self._send(_msg("Hello " + html.escape(fields.get("username", ""))))
        elif path in ("/collect", "/signup", "/change", "/delete"):
            site.note(self._host(), "POST", path, fields, None)
            self._send(_msg("Received"))
        else:
            self._send("not found", 404, "text/plain")


def _msg(text: str) -> str:
    return f"<!doctype html><title>{html.escape(text)}</title><h1 id=\"msg\">{text}</h1>"


class PracticeSite:
    """Starts the https and http servers in threads. `https_port`, `http_port`, `spki` (for the browser flag), `received` (what the site got),
    `clock_offset` (seconds the site's clock is ahead of the real one; shift it to make the code check fail). stop() ends both."""

    def __init__(self, folder: Path):
        self.received: list[dict] = []
        self.clock_offset = 0.0
        self._lock = threading.Lock()
        cert, key, self.spki = make_certificate(Path(folder))
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(cert), str(key))
        self._https, self._http = _Server(("127.0.0.1", 0), _Handler), _Server(("127.0.0.1", 0), _Handler)
        self._https.tls = ctx
        self._https.site = self._http.site = self
        self.https_port, self.http_port = self._https.server_address[1], self._http.server_address[1]
        self._threads = [threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True) for s in (self._https, self._http)]
        for t in self._threads:
            t.start()

    def note(self, host: str, method: str, path: str, fields: dict, ok) -> None:
        with self._lock:
            self.received.append({"host": host, "method": method, "path": path, "fields": dict(fields), "ok": ok})

    def posts(self, path: str, host: str = "") -> list[dict]:
        with self._lock:
            return [r for r in self.received if r["method"] == "POST" and r["path"] == path and (not host or r["host"] == host)]

    def url(self, path: str = "/login", host: str = logins.REAL_HOST, https: bool = True) -> str:
        return f"{'https' if https else 'http'}://{host}{path}"

    def host_rules(self) -> str:
        """Value for --host-resolver-rules: each made-up host to the local server's port (the page address keeps the usual port), the rest unreachable."""
        rules = [f"MAP {h} 127.0.0.1:{self.https_port}" for h in logins.HTTPS_HOSTS] + [f"MAP {logins.HTTP_HOST} 127.0.0.1:{self.http_port}"]
        return ", ".join(rules + ["MAP * ~NOTFOUND"])

    def stop(self) -> None:
        for s in (self._https, self._http):
            try:
                s.shutdown()
                s.server_close()
            except Exception:
                pass
        for t in self._threads:
            t.join(timeout=3)
