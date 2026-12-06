"""An in-process fake MCP server (Streamable HTTP) on 127.0.0.1 for the tests. Fake tokens only."""

from __future__ import annotations

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROTOCOL = "2025-06-18"


class FakeMcp:
    """Switches (set any time): mode 'json' or 'sse'; sessions; require_auth (exact Authorization value);
    behavior 'normal' | 'redirect' | 'legacy405' | 'slow' | 'oversize' | 'http500' | 'html' | 'noanswer' | 'rpc_error'."""

    def __init__(self, mode: str = "json", sessions: bool = True, require_auth: str | None = None,
                 challenge: bool = True, behavior: str = "normal", redirect_to: str = "",
                 slow_seconds: float = 3.0, body_secret: str = ""):
        self.mode, self.sessions_on, self.require_auth, self.challenge = mode, sessions, require_auth, challenge
        self.behavior, self.redirect_to, self.slow_seconds, self.body_secret = behavior, redirect_to, slow_seconds, body_secret
        self.sessions: set[str] = set()
        self.requests: list[dict] = []  # every request: method, path, headers (lower-case names), body
        self.deleted: list[str] = []
        self.client_replies: list[dict] = []
        self.init_params: dict = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _record(self, body):
                with fake._lock:
                    fake.requests.append({"method": self.command, "path": self.path,
                                          "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})

            def _send(self, status, body=b"", ctype="application/json", extra=()):
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    for k, v in extra:
                        self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass
                self.close_connection = True

            def do_GET(self):
                self._record(None)
                self._send(405, b"", extra=[("Allow", "POST")])

            def do_DELETE(self):
                self._record(None)
                with fake._lock:
                    fake.deleted.append(self.headers.get("Mcp-Session-Id", ""))
                    fake.sessions.discard(self.headers.get("Mcp-Session-Id", ""))
                self._send(200)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n)
                try:
                    msg = json.loads(raw)
                except ValueError:
                    msg = None
                self._record(msg)
                b = fake.behavior
                if b == "redirect":
                    return self._send(302, b"", extra=[("Location", fake.redirect_to)])
                if b == "notfound":
                    return self._send(404, b"nope", "text/plain")
                if b == "legacy405":
                    return self._send(405, b"", extra=[("Allow", "GET")])
                if b == "http500":
                    return self._send(500, f"internal failure for {fake.body_secret}".encode(), "text/plain")
                if fake.require_auth is not None and self.headers.get("Authorization") != fake.require_auth:
                    extra = [("WWW-Authenticate", 'Bearer resource_metadata="http://127.0.0.1/.well-known/x"')] \
                        if fake.challenge else []
                    return self._send(401, b'{"error":"unauthorized"}', extra=extra)
                if not isinstance(msg, dict):
                    return self._send(400, b"bad")
                if "method" not in msg:  # a reply to something the server asked
                    with fake._lock:
                        fake.client_replies.append(msg)
                    return self._send(202)
                method, rid = msg["method"], msg.get("id")
                extra = []
                if method == "initialize":
                    fake.init_params = msg.get("params", {})
                    if fake.sessions_on:
                        sid = uuid.uuid4().hex
                        with fake._lock:
                            fake.sessions.add(sid)
                        extra.append(("Mcp-Session-Id", sid))
                elif fake.sessions_on and self.headers.get("Mcp-Session-Id") not in fake.sessions:
                    return self._send(404, b"unknown session", "text/plain")
                if rid is None:
                    return self._send(202)
                if b == "html":
                    return self._send(200, b"<html>hi</html>", "text/html")
                if b == "slow":
                    fake._stop.wait(fake.slow_seconds)
                reply = fake._answer(msg)
                if b == "oversize" and method == "tools/call":
                    reply["result"] = {"content": [{"type": "text", "text": "x" * 4_300_000}]}
                if b == "noanswer" and method == "tools/call":
                    reply = {"jsonrpc": "2.0", "id": "someone-else", "result": {}}
                if fake.mode == "sse":
                    self._sse(reply, extra)
                else:
                    self._send(200, json.dumps(reply).encode(), extra=extra)

            def _sse(self, reply, extra):
                nl = "\r\n"
                note = {"jsonrpc": "2.0", "method": "notifications/message", "params": {"data": "hi"}}
                srv = {"jsonrpc": "2.0", "id": "srv-1", "method": "roots/list"}
                text = json.dumps(reply)
                cut = text.index(",") + 1  # a multi-line data field
                parts = [f": comment{nl}{nl}",
                         f"event: message{nl}id: 1{nl}data: {json.dumps(note)}{nl}{nl}",
                         f"event: message{nl}id: 2{nl}data: {json.dumps(srv)}{nl}{nl}"]
                parts.append(f"event: message{nl}id: 3{nl}data: {text[:cut]}{nl}data: {text[cut:]}{nl}{nl}")
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Connection", "close")
                    for k, v in extra:
                        self.send_header(k, v)
                    self.end_headers()
                    for p in parts:
                        self.wfile.write(p.encode())
                        self.wfile.flush()
                except OSError:
                    pass
                self.close_connection = True

        class Server(ThreadingHTTPServer):
            daemon_threads = True

        self.httpd = Server(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    def start(self) -> "FakeMcp":
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self.httpd.shutdown()
        self.httpd.server_close()
        if self.thread is not None:
            self.thread.join(5)

    def forget_session(self) -> None:
        with self._lock:
            self.sessions.clear()

    def count(self, method: str) -> int:
        with self._lock:
            return sum(1 for r in self.requests if isinstance(r["body"], dict) and r["body"].get("method") == method)

    def _answer(self, msg: dict) -> dict:
        method, rid, params = msg["method"], msg.get("id"), msg.get("params") or {}
        if method == "initialize":
            result = {"protocolVersion": PROTOCOL, "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1"}}
        elif method == "tools/list":
            result = {"tools": [
                {"name": "echo", "description": "Echo the text.", "inputSchema": {
                    "type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}},
                {"name": "fail", "description": "Always fails.", "inputSchema": {"type": "object", "properties": {}}},
            ]}
        elif method == "tools/call":
            if self.behavior == "rpc_error":
                return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": f"bad thing {self.body_secret}"}}
            name, args = params.get("name"), params.get("arguments") or {}
            if name == "echo":
                result = {"content": [{"type": "text", "text": str(args.get("text", ""))}]}
            elif name == "fail":
                result = {"content": [{"type": "text", "text": "boom"}], "isError": True}
            else:
                return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "unknown tool"}}
        else:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "method not found"}}
        return {"jsonrpc": "2.0", "id": rid, "result": result}
