"""The share listener: an HTTPS server that answers questions with the owner's local model.

It speaks four things and nothing else: the pairing routes (404 unless a code is on screen),
GET /status, GET /v1/models and POST /v1/chat/completions (streaming included). It never runs a
tool, never reads a file, never opens a shell and never forwards a caller's credentials upstream.
Every other path is a 404. See ARCHITECTURE 1.24 for why this listener is exempt from
`ensure_remote_safe`: there are no tools and no confirms behind it, only model calls.

Request order: check Content-Length (413 and drain), authenticate chat posts, read the body, route.
Answering a POST early while its body is unread makes Windows reset the connection, hence the drain.

Waiting for the engine: the 15-second clock covers only the TLS handshake and headers (where strangers
cost resources). Once a paired, authenticated request reaches the upstream stage the wait is long: the
upstream client allows 300 s to connect and 900 s to read, so a standby proxy that needs a minute to wake
the engine is tolerated, and a streaming caller gets an SSE comment every 10 s meanwhile.

Hardening: at most 32 open connections; one 15-second clock covers the TLS handshake and the headers
(and any small unauthenticated body); a chat POST is authenticated BEFORE its body is read, so a stranger
costs one small refusal and never 8 MiB of memory; every other body is at most 4 KiB; a refusal that
leaves a body unread still drains a bounded amount first."""

from __future__ import annotations

import hmac
import select
import json
import socket
import socketserver
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import httpx

from . import certs
from ..netcheck import is_loopback
from .chatfilter import ChatRefused, sanitize_chat
from .pairing import PairingError, PairingHost
from .store import ShareError, ShareStore, check_bind
from .wake import Wake, WakeError

MAX_BODY = 8 * 1024 * 1024
SMALL_BODY = 4 * 1024  # pairing and every other route that is not a chat
MAX_CONCURRENT = 4
MAX_CONNECTIONS = 32  # open sockets (each has a thread); more are closed at once
REQUEST_DEADLINE_S = 15.0  # TLS handshake plus headers (plus a small body), in total
CHAT_PATH = "/v1/chat/completions"
KEEPALIVE = b": waking\n\n"
KEEPALIVE_S = 10.0  # while a stream waits for the engine's first byte, a comment this often keeps the line warm
UPSTREAM_CONNECT_S = 300.0  # a standby proxy in front of the engine may take minutes to wake it
UPSTREAM_READ_S = 900.0
PAIR_PATHS = ("/pair/start", "/pair/finish")
AUTH_PATHS = {("GET", "/status"), ("GET", "/v1/models"), ("POST", "/v1/chat/completions"), ("POST", "/wake")}
KNOWN_PATHS = {p for _m, p in AUTH_PATHS} | set(PAIR_PATHS)
OWNER_NOTE = "This computer only answers questions. It never runs the AI's tools."


_loopback = is_loopback  # old name, kept for tests and callers


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = False
    request_queue_size = 64

    def __init__(self, bind, service, ctx):
        self.service, self.ctx = service, ctx
        self._conns = threading.BoundedSemaphore(service.max_connections)
        if ":" in bind[0]:
            self.address_family = socket.AF_INET6
        super().__init__(bind, _Handler)

    def process_request(self, request, client_address) -> None:
        if not self._conns.acquire(blocking=False):
            self.shutdown_request(request)  # too many open connections: close without a thread
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._conns.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._conns.release()

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)  # skip getfqdn(), which can stall
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address) -> None:
        pass  # a failed handshake or a dropped client is not worth a line anywhere


class _Handler(BaseHTTPRequestHandler):
    server_version = "trigami-share"
    sys_version = ""
    protocol_version = "HTTP/1.0"
    timeout = 30

    _timer: threading.Timer | None = None
    _sent = False
    _tls = None

    def _arm(self, seconds: float) -> None:
        """Close the connection if the current stage is not done in `seconds` (a trickling client
        defeats per-read timeouts, so the whole stage gets one clock)."""
        self._disarm()
        t = threading.Timer(seconds, self._kill)
        t.daemon = True
        self._timer = t
        t.start()

    def _disarm(self) -> None:
        t, self._timer = self._timer, None
        if t is not None:
            t.cancel()

    def _kill(self) -> None:
        tls = self._tls
        if tls is None:
            return
        for step in (lambda: tls.shutdown(socket.SHUT_RDWR), tls.close):
            try:
                step()
            except (OSError, ssl.SSLError, ValueError):
                pass

    def setup(self) -> None:
        self.request.settimeout(10)
        tls = self.server.ctx.wrap_socket(self.request, server_side=True, do_handshake_on_connect=False)
        self._tls = tls
        self._arm(self.server.service.request_deadline_s)
        try:
            tls.do_handshake()  # TLS happens in this thread, so a slow client never stalls accept()
        except BaseException:
            self._disarm()
            tls.close()
            raise
        self.request = tls
        self.request.settimeout(self.timeout)
        super().setup()

    def finish(self) -> None:
        self._disarm()
        try:
            super().finish()
        finally:
            try:
                self.request.close()  # the wrapped socket is ours to close; socketserver holds the raw one
            except OSError:
                pass

    def log_message(self, *a) -> None:
        pass

    def log_error(self, *a) -> None:
        pass

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = lambda self: self._handle("OTHER")

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    # ---- replies -------------------------------------------------------------------------------------------
    def _send(self, status: int, data: bytes, ctype: str = "application/json; charset=utf-8") -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            pass

    def _json(self, status: int, obj) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=True).encode("ascii"))

    # ---- the pipeline ------------------------------------------------------------------------------------
    def _handle(self, method: str) -> None:
        svc: ShareService = self.server.service
        path = urlsplit(self.path).path
        self._disarm()  # the headers arrived in time
        body = b""
        if method == "POST":
            if self.headers.get("Transfer-Encoding"):
                return self._json(411, {"error": "send a Content-Length"})
            try:
                n = int(self.headers.get("Content-Length", "0") or "0")
            except ValueError:
                return self._json(400, {"error": "bad Content-Length"})
            if n < 0:
                return self._json(400, {"error": "bad Content-Length"})
            chat = path == CHAT_PATH
            if chat and not svc.device_for(self.headers.get("Authorization", "")):
                return self._refuse(401, b'{"error": "unauthorized"}')  # before any of the body is read
            if n > (svc.max_body if chat else SMALL_BODY):
                return self._refuse(413, b'{"error": "body is too large"}')
            if n:
                if not chat:
                    self._arm(svc.request_deadline_s)  # a small unauthenticated body gets one clock too
                try:
                    body = self.rfile.read(n)
                except OSError:
                    return
                finally:
                    self._disarm()
        if path not in KNOWN_PATHS:
            return self._json(404, {"error": "not found"})
        if path in PAIR_PATHS:
            return self._pair(svc, method, path, body)
        if method == "OTHER" or (method, path) not in AUTH_PATHS:
            # The path exists; this verb does not. Answer the same 401 to anyone without a token.
            if not svc.device_for(self.headers.get("Authorization", "")):
                return self._json(401, {"error": "unauthorized"})
            return self._json(405, {"error": "method not allowed"})
        if not svc.device_for(self.headers.get("Authorization", "")):
            return self._json(401, {"error": "unauthorized"})
        try:
            if path == "/status":
                return self._json(200, svc.status())
            if path == "/v1/models":
                return self._json(200, svc.models())
            if path == "/wake":  # build 61: wake the model ahead of the first request; answers at once
                return self._json(200, dict(svc.status(), **svc.wake.wake_early()))
            return self._chat(svc, body)
        except Exception:
            return self._json(500, {"error": "internal error"})

    def _refuse(self, status: int, data: bytes) -> None:
        """Answer without reading the body, then drain a bounded amount so the client sees the answer."""
        self.close_connection = True
        self._send(status, data)
        try:
            self.connection.shutdown(socket.SHUT_WR)
        except (OSError, ssl.SSLError):
            pass
        try:
            self.connection.settimeout(0.3)
            end = time.monotonic() + 1.0
            while time.monotonic() < end and self.connection.recv(65536):
                pass
        except (OSError, ssl.SSLError):
            pass

    # ---- pairing -----------------------------------------------------------------------------------------------
    def _pair(self, svc: "ShareService", method: str, path: str, body: bytes) -> None:
        if method != "POST":
            return self._json(404, {"error": "not found"})
        try:
            req = json.loads(body.decode("utf-8")) if body else {}
            if not isinstance(req, dict):
                raise ValueError
            if path == "/pair/start":
                sid, b_msg = svc.pairing.start(bytes.fromhex(str(req.get("msg", ""))), self.client_address[0])
                return self._json(200, {"sid": sid, "msg": b_msg.hex()})
            device_id, token, proof = svc.pairing.finish(
                str(req.get("sid", "")), str(req.get("name", "")), bytes.fromhex(str(req.get("proof", ""))))
            return self._json(200, {"device_id": device_id, "token": token, "proof": proof.hex(),
                                    "host_name": svc.label, "model": svc.model_name,
                                    "context_window": svc.context_window, "reasoning": svc.reasoning,
                                    **({"constrain": "always"} if svc.constrain else {})})
        except PairingError as exc:
            return self._json(exc.status, {"error": exc.message})
        except (ValueError, UnicodeDecodeError):
            if path == "/pair/start":  # a malformed start still counts against the rate caps
                try:
                    svc.pairing.note_malformed_start(self.client_address[0])
                except PairingError as exc:
                    return self._json(exc.status, {"error": exc.message})
            return self._json(400, {"error": "bad request"})

    # ---- chat ---------------------------------------------------------------------------------------------------
    def _chat(self, svc: "ShareService", raw: bytes) -> None:
        try:
            body = json.loads(raw.decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError
        except (ValueError, UnicodeDecodeError):
            return self._json(400, {"error": "body must be a JSON object"})
        try:
            body = sanitize_chat(body, svc.model_name)  # an allowlist, and the caller cannot pick another model
        except ChatRefused as exc:
            return self._json(400, {"error": str(exc)})
        stream = body.get("stream") is True
        if not svc.slots.acquire(blocking=False):
            return self._json(429, {"error": "this computer is busy answering other questions"})
        sent = False
        began = False
        self._sent = False
        try:
            def head() -> None:
                nonlocal sent
                if not sent:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True
                    sent = True
                    self._sent = True

            def keepalive() -> None:
                head()
                self.wfile.write(KEEPALIVE)
                self.wfile.flush()

            try:
                if stream and not svc.wake.probe():
                    head()  # answer 200 now and keep the line warm while the engine starts
                    svc.wake.begin(keepalive)
                else:
                    svc.wake.begin(None)
                began = True
            except WakeError as exc:
                if sent:
                    return self._frame_error(str(exc))
                return self._json(503, {"error": str(exc)})
            if stream:
                return self._relay_stream(svc, body, head, lambda: sent)
            resp = self._open_upstream(svc, body, head, stream=False)
            if resp is None:
                return  # the caller left, or an error answer was already sent
            try:
                content = resp.read()
            except httpx.HTTPError:
                return self._json(502, {"error": "the model did not answer"})
            finally:
                resp.close()
            if resp.status_code != 200:
                return self._json(502, {"error": self._upstream_error(svc, resp.status_code, content)})
            self._send(200, content, resp.headers.get("content-type", "application/json"))
        finally:
            if began:
                svc.wake.end()
            svc.slots.release()

    def _frame_error(self, message: str) -> None:
        try:
            self.wfile.write(b"data: " + json.dumps({"error": {"message": message}}).encode("ascii") + b"\n\n")
            self.wfile.flush()
        except OSError:
            pass

    def _caller_gone(self) -> bool:
        """True when the caller closed its side. The request is fully read and the connection is
        HTTP/1.0, so anything readable now is a close (or reset), never more request."""
        try:
            readable, _w, _x = select.select([self.connection], [], [], 0)
        except (OSError, ValueError):
            return True
        return bool(readable)

    def _open_upstream(self, svc, body, head, *, stream: bool):
        """Send the request upstream from a helper thread and wait for the response head. While
        waiting: a streaming caller gets an SSE comment every `keepalive_s`, and every caller is
        watched, so one that gives up (its own timeout, a closed window) frees its slot and its
        place in the engine's busy count at once instead of after the 900 s read clock.
        Returns the open response, or None when the caller left or an error answer was sent."""
        box: dict = {}
        ready = threading.Event()
        abandoned = threading.Event()

        def opener() -> None:
            try:
                req = svc.upstream.build_request("POST", svc.upstream_url + "/chat/completions", json=body,
                                                 headers=svc.up_headers)
                box["resp"] = svc.upstream.send(req, stream=True)
            except BaseException as exc:  # reported to the waiting thread
                box["error"] = exc
            finally:
                if abandoned.is_set() and "resp" in box:
                    box["resp"].close()
                ready.set()

        threading.Thread(target=opener, daemon=True, name="share-upstream").start()
        next_ping = time.monotonic() + svc.keepalive_s
        while not ready.wait(min(0.25, svc.keepalive_s)):
            if self._caller_gone():
                abandoned.set()
                if ready.is_set() and "resp" in box:
                    box["resp"].close()
                return None
            if stream and time.monotonic() >= next_ping:
                next_ping = time.monotonic() + svc.keepalive_s
                try:
                    head()
                    self.wfile.write(KEEPALIVE)
                    self.wfile.flush()
                except (OSError, ssl.SSLError):
                    abandoned.set()
                    if ready.is_set() and "resp" in box:
                        box["resp"].close()
                    return None
        err = box.get("error")
        if err is not None:
            if not isinstance(err, httpx.HTTPError):
                raise err
            if self._sent:
                self._frame_error("the model stopped answering")
            else:
                self._json(502, {"error": "the model did not answer"})
            return None
        return box["resp"]

    @staticmethod
    def _upstream_error(svc, status: int, raw: bytes) -> str:
        """The 502 text for a non-200 upstream answer: the status plus the upstream's own message, clipped, key removed."""
        text = ""
        try:
            text = raw.decode("utf-8", "replace").strip()
            obj = json.loads(text)
            err = obj.get("error") if isinstance(obj, dict) else None
            if isinstance(err, dict) and isinstance(err.get("message"), str):
                text = err["message"]
            elif isinstance(err, str):
                text = err
        except (ValueError, AttributeError):
            pass
        text = " ".join(text.split())
        key = svc.up_headers.get("Authorization", "").removeprefix("Bearer ")
        if key and len(key) >= 4:
            text = text.replace(key, "[redacted]")
        from ..providers.base import gist
        text = gist(text, 420)  # keeps the start and the end: an engine often states the cause last
        msg = f"the model returned HTTP {status}"
        return f"{msg}: {text}" if text else msg

    def _relay_stream(self, svc, body, head, was_sent) -> None:
        resp = self._open_upstream(svc, body, head, stream=True)
        if resp is None:
            return
        try:
            try:
                if resp.status_code != 200:
                    try:
                        raw = resp.read()
                    except httpx.HTTPError:
                        raw = b""
                    msg = self._upstream_error(svc, resp.status_code, raw)
                    if was_sent():
                        return self._frame_error(msg)
                    return self._json(502, {"error": msg})
                head()
                for chunk in resp.iter_raw():
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except httpx.HTTPError:
                if was_sent():
                    self._frame_error("the model stopped answering")
                else:
                    self._json(502, {"error": "the model did not answer"})
            except (OSError, ssl.SSLError):
                pass  # the caller left
        finally:
            resp.close()


class ShareService:
    """Everything the listener needs. Build it, `start()` it, `stop()` it."""

    def __init__(self, store: ShareStore, *, upstream_base: str, model_name: str, upstream_key: str = "",
                 binds: list[str], port: int, label: str, wake_start: list[str] | None = None,
                 wake_stop: list[str] | None = None, idle_s: float | None = 600.0, wake: Wake | None = None,
                 context_window: int | None = None, reasoning: str = "none", constrain: bool = False, max_body: int = MAX_BODY, max_concurrent: int = MAX_CONCURRENT,
                 max_connections: int = MAX_CONNECTIONS, request_deadline_s: float = REQUEST_DEADLINE_S,
                 keepalive_s: float = KEEPALIVE_S, upstream_connect_s: float = UPSTREAM_CONNECT_S,
                 clock=time.monotonic):
        host = urlsplit(upstream_base).hostname or ""
        if not _loopback(host):
            raise ShareError("Only a model running on this computer can be shared (its address must be local).")
        self.store = store
        self.model_name, self.label = model_name, label
        self.context_window = context_window
        self.reasoning = reasoning if reasoning in ("none", "budget_tokens", "effort") else "none"
        self.constrain = constrain is True  # advertised at pairing: the engine takes a JSON schema for tool calls
        self.max_body = max_body
        self.max_connections = max_connections
        self.request_deadline_s = request_deadline_s
        self.keepalive_s = keepalive_s
        self.binds = [check_bind(b) for b in binds]
        if not self.binds:
            raise ShareError("Choose at least one address to listen on.")
        self.port = port
        self.upstream_url = upstream_base.rstrip("/")
        self.up_headers = {"Content-Type": "application/json"}
        if upstream_key:
            self.up_headers["Authorization"] = f"Bearer {upstream_key}"
        self.upstream = httpx.Client(trust_env=False, timeout=httpx.Timeout(upstream_connect_s, read=UPSTREAM_READ_S),
                                     limits=httpx.Limits(max_keepalive_connections=0))
        self._probe_client = httpx.Client(trust_env=False, timeout=2.0, limits=httpx.Limits(max_keepalive_connections=0))
        self.wake = wake or Wake(self._probe, wake_start, wake_stop, idle_s=idle_s)
        if getattr(self.wake, "ready_check", 1) is None:  # build 61: "ready" for an early wake means a real completion worked
            from .wake import tiny_completion_check
            self.wake.ready_check = tiny_completion_check(self.upstream_url, model_name, self.up_headers)
        self.slots = threading.BoundedSemaphore(max_concurrent)
        cert_pem = store.ensure_cert(label, self.binds)
        self.fingerprint = certs.fingerprint_pem(cert_pem)
        self.pairing = PairingHost(self.fingerprint, store.issue_device, clock=clock)
        self._ctx = certs.server_context(store.cert_path, store.key_path)
        self._servers: list[_Server] = []
        self._running: list[_Server] = []

    # ---- helpers the handler uses -----------------------------------------------------------------------
    def _probe(self) -> bool:
        try:
            return self._probe_client.get(self.upstream_url + "/models").status_code == 200
        except httpx.ReadTimeout:
            return True  # it accepted the connection but is busy: it is up, so never start a second copy
        except httpx.HTTPError:
            return False

    def set_idle_minutes(self, minutes: int) -> None:
        """Change the idle shutdown while sharing (0 means never). Takes effect at once."""
        self.wake.set_idle(None if not minutes else minutes * 60.0)

    def device_for(self, header: str) -> str | None:
        scheme, _, token = (header or "").partition(" ")
        if scheme.lower() != "bearer":
            return None
        return self.store.check_token(token.strip())

    def status(self) -> dict:
        return {"name": self.label, "model": self.model_name, "state": self.wake.state(), "eta_s": self.wake.info()["eta_s"],
                "context_window": self.context_window, "reasoning": self.reasoning, "note": OWNER_NOTE}

    def models(self) -> dict:
        return {"object": "list", "data": [{"id": self.model_name, "object": "model", "owned_by": self.label}]}

    # ---- lifecycle ------------------------------------------------------------------------------------------
    def start(self) -> list[tuple[str, int]]:
        """Listen on every chosen address. Returns the (address, port) pairs actually bound."""
        try:
            for addr in self.binds:
                srv = _Server((addr, self.port), self, self._ctx)
                self._servers.append(srv)
        except OSError as exc:
            self.stop()
            raise ShareError(f"Could not listen on that address and port ({exc.strerror or 'in use'}).") from None
        for srv in self._servers:
            threading.Thread(target=srv.serve_forever, args=(0.1,), daemon=True, name="share-listener").start()
            self._running.append(srv)
        self.wake.start_timer()
        return [(s.server_address[0], s.server_address[1]) for s in self._servers]

    def stop(self) -> None:
        for srv in self._servers:
            if srv in self._running:
                try:
                    srv.shutdown()
                except Exception:
                    pass
            srv.server_close()
        self._servers, self._running = [], []
        self.wake.close()
        self.upstream.close()
        self._probe_client.close()
