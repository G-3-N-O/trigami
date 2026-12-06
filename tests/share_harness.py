"""Helpers for the model-sharing tests. Everything binds 127.0.0.1 on random ports; the only
"model" is tests/stub_server.py. Nothing here touches a real engine or a non-loopback address."""

from __future__ import annotations

import tempfile
import threading
from pathlib import Path

import httpx

from .stub_server import StubServer
from trigami.share import certs
from trigami.share.service import ShareService
from trigami.share.store import ShareStore


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, s: float) -> None:
        self.t += s


class FakeSecrets:
    kind = "fake"

    def __init__(self):
        self.data: dict[str, str] = {}

    def get(self, account):
        return self.data.get(account)

    def set(self, account, value):
        self.data[account] = value

    def delete(self, account):
        self.data.pop(account, None)


MODELS = {"object": "list", "data": [{"id": "stub-model"}]}
CHAT = {"choices": [{"message": {"role": "assistant", "content": "OK"}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 20}}


class Rig:
    """A stub engine, a temp home and a running share service."""

    def __init__(self, testcase, **service_kwargs):
        self.tmp = tempfile.TemporaryDirectory()
        testcase.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.stub = StubServer().start()
        self.stub.get_json["/v1/models"] = MODELS
        self.clock = Clock()
        self.store = ShareStore(self.home)
        kw = dict(upstream_base=self.stub.url + "/v1", model_name="stub-model", binds=["127.0.0.1"], port=0,
                  label="TESTBOX", clock=self.clock)
        kw.update(service_kwargs)
        self.svc = ShareService(self.store, **kw)
        (self.addr, self.port), = self.svc.start()
        testcase.addCleanup(self.svc.stop)
        testcase.addCleanup(self.stub.stop)
        self.cert_pem = self.store.cert_path.read_text()

    def http(self, token: str = "", pin: str | None = None, timeout: float = 15.0) -> httpx.Client:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return httpx.Client(base_url=f"https://127.0.0.1:{self.port}", verify=certs.pinned_context(pin or self.cert_pem),
                            trust_env=False, timeout=timeout, headers=headers)

    def pair(self, name: str = "TESTBOX-TEST"):
        """Pair with the right code; returns the PairResult."""
        from trigami.share.pairing import client_pair
        code = self.svc.pairing.show_code()
        return client_pair("127.0.0.1", self.port, code, name)


def wrong_code(code: str) -> str:
    return f"{(int(code) + 1) % 1_000_000:06d}"


class TlsRelay:
    """A man in the middle: terminates TLS with its OWN certificate and forwards each request, byte
    for byte, to the real host over a second TLS connection (verification off)."""

    def __init__(self, testcase, target_port: int):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        cert_pem, key_pem = certs.generate("evil", ["127.0.0.1"])
        self.tmp = tempfile.TemporaryDirectory()
        testcase.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        (d / "c.pem").write_text(cert_pem)
        (d / "k.pem").write_text(key_pem)
        self.cert_pem = cert_pem
        up = httpx.Client(base_url=f"https://127.0.0.1:{target_port}", verify=False, trust_env=False, timeout=15)
        testcase.addCleanup(up.close)

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def _fwd(self):
                n = int(self.headers.get("Content-Length", 0) or 0)
                body = self.rfile.read(n) if n else None
                r = up.request(self.command, self.path, content=body, headers={"Content-Type": "application/json"})
                self.send_response(r.status_code)
                self.send_header("Content-Length", str(len(r.content)))
                self.end_headers()
                self.wfile.write(r.content)

            do_GET = do_POST = _fwd

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.srv.socket = certs.server_context(d / "c.pem", d / "k.pem").wrap_socket(self.srv.socket, server_side=True)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        testcase.addCleanup(self._close)

    def _close(self):
        self.srv.shutdown()
        self.srv.server_close()
