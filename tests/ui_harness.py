"""Shared helpers for the GUI server tests. Stub servers only: nothing here talks to a real model."""

from __future__ import annotations

import os
import http.client
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

from trigami.ui.launch import start_instance

from .stub_server import OPENAI_PATH, StubServer, oa_calls, oa_text  # noqa: F401  (re-exported)


def wait_for(cond, timeout: float = 30.0, step: float = 0.02):  # generous: the parallel suite starves a worker for seconds
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = cond()
        if v:
            return v
        time.sleep(step)
    raise AssertionError("timed out waiting for a condition")


class Client:
    """A tiny HTTP client for one running instance. By default it sends the cookie and the header."""

    def __init__(self, inst, *, cookie: bool = True, header: bool = True, host: str | None = None):
        self.inst = inst
        self.cookie, self.header, self.host = cookie, header, host

    def request(self, method: str, path: str, body=None, *, headers: dict | None = None, cookie=None, header=None,
                raw_body: bytes | None = None):
        if getattr(getattr(self.inst, "server", None), "tls", False):
            import ssl
            ctx = ssl.create_default_context(cafile=str(self.inst.tls.cert_path))
            ctx.check_hostname = False  # tests reach it by 127.0.0.1; the certificate itself is checked
            ctx.verify_flags |= getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
            conn = http.client.HTTPSConnection("127.0.0.1", self.inst.port, timeout=15, context=ctx)
        else:
            conn = http.client.HTTPConnection("127.0.0.1", self.inst.port, timeout=15)
        h: dict = {}
        use_cookie = self.cookie if cookie is None else cookie
        use_header = self.header if header is None else header
        if use_cookie:
            h["Cookie"] = f"sh_session={self.inst.token}"
        if use_header:
            h["X-Trigami-Token"] = self.inst.token
        if self.host:
            h["Host"] = self.host
        from trigami.ui.server import is_loopback_host
        if not is_loopback_host(getattr(self.inst.app, "bind_host", "127.0.0.1")):
            h.setdefault("X-Forwarded-For", "10.0.0.9")  # a test that sets a LAN bind means "reached over the network"
        h.update(headers or {})
        if h.get("X-Forwarded-For") == "":  # build 67: an empty proxy header still counts as one, so "empty" means "send none"
            del h["X-Forwarded-For"]
        data = raw_body
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        try:
            conn.request(method, path, body=data, headers=h)
            resp = conn.getresponse()
            payload = resp.read()
            ctype = resp.getheader("Content-Type") or ""
            parsed = json.loads(payload) if "json" in ctype and payload else payload
            return resp.status, dict(resp.getheaders()), parsed
        finally:
            conn.close()

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.request("POST", path, {} if body is None else body, **kw)

    def put(self, path, body=None, **kw):
        return self.request("PUT", path, {} if body is None else body, **kw)

    def delete(self, path, **kw):
        return self.request("DELETE", path, **kw)


class SseReader:
    """Reads /api/events on a raw socket and collects frames as dicts {id, event, data}."""

    def __init__(self, inst, last_event_id: int | None = None):
        self.frames: list[dict] = []
        self.comments: list[str] = []
        self._sock = socket.create_connection(("127.0.0.1", inst.port), timeout=15)
        lines = [f"GET /api/events HTTP/1.1", f"Host: 127.0.0.1:{inst.port}", f"Cookie: sh_session={inst.token}"]
        if last_event_id is not None:
            lines.append(f"Last-Event-ID: {last_event_id}")
        self._sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        self.head = b""
        self._stop = False
        self._thread = threading.Thread(target=self._pump, daemon=True)
        self._thread.start()

    def _pump(self) -> None:
        buf = b""
        try:
            while not self._stop:
                chunk = self._sock.recv(65536)
                if not chunk:
                    return
                buf += chunk
                if not self.head and b"\r\n\r\n" in buf:
                    self.head, _, buf = buf.partition(b"\r\n\r\n")
                while b"\n\n" in buf and self.head:
                    raw, _, buf = buf.partition(b"\n\n")
                    frame: dict = {}
                    for line in raw.decode("utf-8").split("\n"):
                        if line.startswith(":"):
                            self.comments.append(line)
                        elif ": " in line:
                            k, _, v = line.partition(": ")
                            frame[k] = v
                    if "event" in frame:
                        frame["data"] = json.loads(frame["data"])
                        self.frames.append(frame)
        except OSError:
            return

    def events(self, kind: str | None = None) -> list[dict]:
        return [f for f in list(self.frames) if kind is None or f["event"] == kind]

    def close(self) -> None:
        self._stop = True
        try:
            self._sock.close()
        except OSError:
            pass


def isolate_setup(app) -> None:
    """Setup routes must never look at the real machine, profile or PATH in a test: recorded hardware, an empty home."""
    from .test_setup import FakeProbes, fixture
    app.setup_probes = FakeProbes(nvidia=fixture("nvidia_smi_devbox.csv"), win_json=fixture("windows_devbox.json"),
                                  wslconfig=fixture("wslconfig_devbox.txt"))
    app.setup_detect_home = Path(tempfile.gettempdir()) / "trigami-test-no-such-home"
    app.setup_env, app.setup_which = {}, (lambda name: None)


os.environ.setdefault("TRIGAMI_NO_TAILSCALE_CERT", "1")  # tests never ask a real Tailscale for a certificate


class GuiCase(unittest.TestCase):
    """A running GUI instance on a free loopback port, a stub model server, a temp config home and workspace."""

    @classmethod
    def setUpClass(cls):
        cls.stub = StubServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.stub.stop()

    warm_on_run = False  # build 70: a run warms its engine in the background; that extra request would eat a scripted reply, so it is off here

    def setUp(self):
        self.stub.script.clear()
        self.stub.requests.clear()
        if not self.warm_on_run:
            from unittest import mock as _mock
            from trigami.ui.runner import Runner as _Runner
            _p = _mock.patch.object(_Runner, "_warm_engine", lambda self_, entry: None)
            _p.start()
            self.addCleanup(_p.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name).resolve()
        self.home = self.dir / "home"
        self.home.mkdir()
        self.ws = self.dir / "ws"
        self.ws.mkdir()
        (self.ws / "a.txt").write_text("hello a", encoding="utf-8")
        self.models = self.dir / "models.toml"
        self.models.write_text(
            f'[models.stub]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\nmodel = "stub-model"\n'
            f'[models.other]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\nmodel = "other-model"\n',
            encoding="utf-8")
        self.inst = self.start()
        self.c = Client(self.inst)

    def start(self, **kw):
        opts = dict(models=str(self.models), model="stub", workspace=str(self.ws), home=self.home, trust_env=False)
        opts.update(kw)
        inst = start_instance(**opts)
        self.addCleanup(inst.stop)
        isolate_setup(inst.app)
        return inst

    def chat_requests(self) -> list[dict]:
        return [r for r in self.stub.requests if r["path"] == OPENAI_PATH]

    def state(self) -> dict:
        status, _h, body = self.c.get("/api/state")
        self.assertEqual(status, 200)
        return body

    def finish_run(self, timeout: float = 15.0) -> dict:
        wait_for(lambda: not self.state()["running"], timeout)
        return self.state()["last_run"]

    def run_task(self, task="do it", **extra) -> str:
        status, _h, body = self.c.post("/api/run", {"task": task, **extra})
        self.assertEqual(status, 200, body)
        return body["run"]


# Tests never run the real `tailscale` program, whatever is installed on the machine running them.
from trigami.ui import console_link as _console_link  # noqa: E402

_console_link.run_tailscale = lambda args: None
