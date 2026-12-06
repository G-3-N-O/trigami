"""A tiny fake model/HTTP server on 127.0.0.1 with a random port.

Tests script responses per path and inspect the recorded requests. Nothing here
ever talks to a real model endpoint.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Sse:
    """A scripted streaming reply. `frames` are (event name or "", JSON object or raw string);
    after `stall_after` frames the server stops sending until `StubServer.release` is set
    (or 15 seconds pass), to test cancel mid-stream."""

    def __init__(self, frames, *, stall_after: int | None = None, delay: float = 0.0):
        self.frames, self.stall_after, self.delay = list(frames), stall_after, delay


class StubServer:
    def __init__(self):
        self.release = threading.Event()
        self.stream_closed = threading.Event()  # set when a client hung up on a stream
        self.script: dict[str, list] = {}
        self.requests: list[dict] = []
        self.first_byte_delay = 0.0  # POST: sleep before sending anything (a standby proxy waking the engine)
        self.get_json: dict[str, object] = {}  # GET path -> JSON body or (status, body)
        self.render_check = None  # fn(request body) -> error message or ""; a 500 is sent for a message (tests/chat_templates.py)
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # silence
                pass

            def _send(self, status, body: bytes, ctype="application/json", extra=None):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

            def _send_sse(self, item):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                try:
                    for i, (event, obj) in enumerate(item.frames):
                        if item.stall_after is not None and i == item.stall_after:
                            stub.release.wait(15)
                        data = obj if isinstance(obj, str) else json.dumps(obj)
                        head = f"event: {event}\n" if event else ""
                        self.wfile.write(f"{head}data: {data}\n\n".encode())
                        self.wfile.flush()
                        if item.delay:
                            time.sleep(item.delay)
                except OSError:
                    stub.stream_closed.set()

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(n)
                try:
                    body = json.loads(raw)
                except ValueError:
                    body = None
                stub.requests.append(
                    {"path": self.path, "headers": dict(self.headers), "body": body}
                )
                if stub.first_byte_delay:
                    time.sleep(stub.first_byte_delay)
                if stub.render_check is not None and isinstance(body, dict) and body.get("messages") is not None:
                    problem = stub.render_check(body)  # a chat template that refuses the request, like llama.cpp
                    if problem:
                        self._send(500, json.dumps({"error": {"code": 500, "message": problem, "type": "server_error"}}).encode())
                        return
                queue = stub.script.get(self.path)
                if not queue:
                    self._send(500, b'{"error": "no scripted response"}')
                    return
                item = queue.pop(0)
                if isinstance(item, Sse):
                    self._send_sse(item)
                elif isinstance(item, tuple):  # (status, body)
                    self._send(item[0], json.dumps(item[1]).encode())
                else:
                    self._send(200, json.dumps(item).encode())

            def do_GET(self):
                stub.requests.append({"path": self.path, "headers": dict(self.headers), "body": None})
                if self.path in stub.get_json:  # scripted GET (probe tests)
                    item = stub.get_json[self.path]
                    status, obj = item if isinstance(item, tuple) else (200, item)
                    self._send(status, json.dumps(obj).encode())
                elif self.path == "/ok":
                    self._send(200, b"hello world", "text/plain")
                elif self.path == "/big":
                    self._send(200, b"a" * 500_000, "text/plain")
                elif self.path == "/slow":
                    time.sleep(2.0)
                    self._send(200, b"late", "text/plain")
                elif self.path == "/redirect":
                    self._send(302, b"", "text/plain", {"Location": "http://127.0.0.1:1/never"})
                else:
                    self._send(404, b"nope", "text/plain")

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> "StubServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def queue(self, path: str, *responses) -> None:
        self.script.setdefault(path, []).extend(responses)


OPENAI_PATH = "/v1/chat/completions"
ANTHROPIC_PATH = "/v1/messages"


def oa_text(text: str) -> dict:
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


def oa_calls(*calls: tuple[str, str, object], raw_args: bool = False) -> dict:
    """calls: (id, name, args). args dict is JSON-encoded unless raw_args."""
    tcs = [
        {
            "id": cid,
            "type": "function",
            "function": {"name": name, "arguments": args if raw_args else json.dumps(args)},
        }
        for cid, name, args in calls
    ]
    return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": tcs}}]}


def an_text(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn"}


def an_tool_use(tid: str, name: str, args: dict, text: str = "") -> dict:
    blocks = []
    if text:
        blocks.append({"type": "text", "text": text})
    blocks.append({"type": "tool_use", "id": tid, "name": name, "input": args})
    return {"content": blocks, "stop_reason": "tool_use"}


def oa_chunk(text: str | None = None, *, calls: list | None = None, finish: str | None = None) -> dict:
    """One chat.completion.chunk. calls: [(index, id or None, name or None, arguments piece)]."""
    delta: dict = {}
    if text is not None:
        delta["content"] = text
    if calls:
        delta["tool_calls"] = [
            {"index": i, **({"id": cid, "type": "function"} if cid else {}),
             "function": {**({"name": name} if name else {}), "arguments": args}}
            for i, cid, name, args in calls]
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def oa_stream_text(*pieces: str, usage: int | None = None) -> "Sse":
    frames = [("", oa_chunk(p)) for p in pieces] + [("", oa_chunk(finish="stop"))]
    if usage is not None:
        frames.append(("", {"choices": [], "usage": {"prompt_tokens": usage, "completion_tokens": 3}}))
    frames.append(("", "[DONE]"))
    return Sse(frames)
