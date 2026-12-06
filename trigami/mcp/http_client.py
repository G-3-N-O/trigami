"""A small MCP client for the Streamable HTTP transport (spec 2025-06-18), standard library only.

Each JSON-RPC request is its own HTTP POST on its own connection, so any thread may call `request`.
The client advertises NO capabilities; a request from the server is answered with "method not found".
Everything the server sends is untrusted. Header values are secrets: they are sent only to the
configured address, never followed to a redirect, and never put in the log or in an error message.
No proxy is used, no cookies are kept, redirects are never followed, and certificates are always checked.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import socket
import ssl
import threading
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

from .client import (MAX_LINE_BYTES, MAX_TOOLS_PAGES, PROTOCOL_VERSION, STDERR_LOG_BYTES, McpAuthRequired, McpError,
                     McpTimeout)
from .store import BLOCKED_HEADERS, McpConfigError, validate_url

MAX_REQUEST_BYTES = 1_000_000
MAX_RESPONSE_BYTES = 4_000_000
MAX_EVENT_BYTES = 4_000_000
SUPPORTED_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
USER_AGENT = "Trigami/1 (MCP client)"
EXCERPT_CHARS = 200
OAUTH_MESSAGE = ("This server needs you to sign in with a browser (OAuth), which Trigami does not support yet. "
                 "If the service gives you an access token, add it as an Authorization header with the value "
                 "'Bearer <token>' in this server's settings.")
REJECTED_MESSAGE = ("The server rejected the credentials in your headers (HTTP 401). Check the token and that it "
                    "has the needed permissions.")
LEGACY_MESSAGE = ("This server may use the older SSE connection, which Trigami does not support. Try its address "
                  "without /sse, often /mcp.")
_NO_ANSWER = object()


def _clean(text: object, limit: int) -> str:
    """Printable text only, on one line, capped."""
    out = []
    for ch in str(text):
        if ch in "\r\n\t":
            out.append(" ")
        elif unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"):
            out.append(ch)
    s = " ".join("".join(out).split())
    return s if len(s) <= limit else s[:limit] + "..."


class HttpClient:
    """One remote server. Thread-safe: any thread may call `request`."""

    def __init__(self, name: str, url: str, headers: dict[str, str], log_path: Path | None = None, redact=None):
        self.name = name
        self.redact = redact or (lambda t: t)
        try:
            self.url = validate_url(url)
        except McpConfigError as exc:
            raise McpError(str(exc)) from None
        parts = urlsplit(self.url)
        self._https = parts.scheme == "https"
        self._host = parts.hostname or ""
        self._port = parts.port or (443 if self._https else 80)
        shown = f"[{self._host}]" if ":" in self._host else self._host
        default = 443 if self._https else 80
        self._hostport = shown if self._port == default else f"{shown}:{self._port}"
        self._path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        self._user_headers: list[tuple[str, str]] = []
        self._has_auth = False
        for k, v in (headers or {}).items():
            if not isinstance(k, str) or not isinstance(v, str) or k.lower() in BLOCKED_HEADERS:
                continue
            if any(ord(c) < 32 and c != "\t" or ord(c) in (127,) or ord(c) > 255 for c in v):
                raise McpError(f"the value for the header {_clean(k, 40)} is not usable")
            self._user_headers.append((k, v))
            if k.lower() == "authorization":
                self._has_auth = True
        self._has_other_headers = bool(self._user_headers) and not self._has_auth
        self.log_path = log_path
        self.server_info: dict = {}
        self.protocol_version = ""
        self._session_id = ""
        self._fatal = ""
        self._session_gone = False
        self._closed = False
        self._next_id = 1
        self._lock = threading.Lock()
        self._conns: set = set()
        self._log_lines: list[str] = []
        self._log_size = 0
        self._last_save = 0.0
        self._ctx = ssl.create_default_context() if self._https else None

    # ---- log ----------------------------------------------------------------------------
    def _log(self, line: str, force: bool = False) -> None:
        text = self.redact(f"{time.strftime('%H:%M:%S')} {_clean(line, 400)}") + "\n"
        with self._lock:
            self._log_lines.append(text)
            self._log_size += len(text)
            while self._log_size > STDERR_LOG_BYTES and len(self._log_lines) > 1:
                self._log_size -= len(self._log_lines.pop(0))
            now = time.monotonic()
            due = force or now - self._last_save > 1.0
            if due:
                self._last_save = now
            snapshot = "".join(self._log_lines) if due else None
        if snapshot is not None:
            self._save(snapshot)

    def _save(self, text: str) -> None:
        if self.log_path is None:
            return
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_text(text[-STDERR_LOG_BYTES:], encoding="utf-8")
        except OSError:
            pass

    def stderr_tail_text(self, lines: int = 40, limit: int = 4000) -> str:
        with self._lock:
            text = "".join(self._log_lines)
        out = "\n".join(self.redact(text).splitlines()[-lines:])
        return out[-limit:]

    def why_stopped(self) -> str:
        return ""

    @property
    def alive(self) -> bool:
        return not self._closed and not self._fatal

    # ---- start / stop -------------------------------------------------------------------
    def start(self, timeout: float = 20.0) -> None:
        try:
            result = self.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "trigami", "version": "1"},
            }, timeout)
            if not isinstance(result, dict):
                raise McpError("the server's start-up reply was not understood")
            version = result.get("protocolVersion")
            if version not in SUPPORTED_VERSIONS:
                raise McpError("the server uses a protocol version Trigami does not support")
            self.protocol_version = version
            info = result.get("serverInfo")
            self.server_info = info if isinstance(info, dict) else {}
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, "notifications/initialized",
                       None, timeout)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            sid, conns = self._session_id, list(self._conns)
            gone = self._session_gone
        for c in conns:  # wake threads that are waiting on the network
            try:
                c._tg_sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                c.close()
            except Exception:
                pass
        if sid and not gone and not self._fatal:
            self._delete(sid)
        self._log("closed", force=True)

    def _delete(self, sid: str) -> None:
        deadline = time.monotonic() + 5.0
        try:
            conn = self._connect(deadline, 5.0, closing=True)
        except Exception:
            return
        try:
            hdrs = self._headers(0, session=sid)
            hdrs.pop("Content-Type", None)
            hdrs.pop("Content-Length", None)
            conn.request("DELETE", self._path, None, hdrs)
            conn._tg_sock.settimeout(max(0.1, deadline - time.monotonic()))
            resp = conn.getresponse()
            self._log(f"DELETE session -> {resp.status}", force=True)
        except Exception:
            pass
        finally:
            self._release(conn)

    # ---- connections --------------------------------------------------------------------
    def _remaining(self, deadline: float, wait: float) -> float:
        left = deadline - time.monotonic()
        if left <= 0:
            raise McpTimeout(f"the server did not answer within {wait:g} seconds")
        return left

    def _connect(self, deadline: float, wait: float = 5.0, closing: bool = False) -> http.client.HTTPConnection:
        left = self._remaining(deadline, wait)
        host = self._host
        if self._https:
            sock = socket.create_connection((host, self._port), timeout=left)
            try:
                sock.settimeout(max(0.05, deadline - time.monotonic()))
                sock = self._ctx.wrap_socket(sock, server_hostname=host)
            except BaseException:
                sock.close()
                raise
        else:
            try:
                infos = socket.getaddrinfo(host, self._port, type=socket.SOCK_STREAM)
            except socket.gaierror:
                raise McpError(f"could not find the server {_clean(host, 80)}") from None
            addrs = [i[4][0] for i in infos]
            if not addrs or not all(ipaddress.ip_address(a.split("%")[0]).is_loopback for a in addrs):
                raise McpError("that name does not point to this computer")
            last: Exception | None = None
            sock = None
            for a in addrs:
                try:
                    sock = socket.create_connection((a, self._port), timeout=max(0.05, deadline - time.monotonic()))
                    break
                except OSError as exc:
                    last = exc
            if sock is None:
                raise last or OSError("no address")
        conn = http.client.HTTPConnection(host, self._port)  # the socket is already connected (and wrapped for https)
        conn.sock = sock
        conn._tg_sock = sock  # http.client forgets conn.sock once a "Connection: close" reply starts
        with self._lock:
            if self._closed and not closing:
                conn.close()
                raise McpError("the server is not running")
            self._conns.add(conn)
        return conn

    def _release(self, conn) -> None:
        with self._lock:
            self._conns.discard(conn)
        for closer in (conn.close, conn._tg_sock.close):
            try:
                closer()
            except Exception:
                pass

    def _headers(self, length: int, session: str | None = None) -> dict[str, str]:
        out: dict[str, tuple[str, str]] = {}
        for k, v in self._user_headers:
            out[k.lower()] = (k, v)
        framing = {
            "Host": self._hostport, "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream", "Connection": "close",
            "Content-Length": str(length),
        }
        if "user-agent" not in out:
            framing["User-Agent"] = USER_AGENT
        if self.protocol_version:
            framing["MCP-Protocol-Version"] = self.protocol_version
        sid = session if session is not None else self._session_id
        if sid:
            framing["Mcp-Session-Id"] = sid
        for k, v in framing.items():
            out[k.lower()] = (k, v)
        return {k: v for k, v in out.values()}

    # ---- errors -------------------------------------------------------------------------
    def _fail(self, reason: str) -> None:
        with self._lock:
            if not self._fatal:
                self._fatal = reason

    def _where(self) -> str:
        return _clean(self._host, 80)

    def _network_error(self, exc: BaseException, wait: float):
        """Turn a socket, TLS or http.client problem into a plain McpError (or McpTimeout)."""
        if isinstance(exc, McpError):
            return exc
        if self._closed:
            return McpError("the server stopped")
        host = self._where()
        if isinstance(exc, ssl.SSLCertVerificationError):
            why = _clean(getattr(exc, "verify_message", "") or "not trusted", 80)
            return McpError(f"the server's certificate could not be verified ({why})")
        if isinstance(exc, ssl.SSLError):
            why = _clean(getattr(exc, "reason", "") or "handshake failed", 60).lower()
            return McpError(f"could not set up a secure connection to {host} ({why})")
        if isinstance(exc, TimeoutError):
            return McpTimeout(f"the server at {host} did not answer within {wait:g} seconds")
        if isinstance(exc, socket.gaierror):
            return McpError(f"could not find the server {host}")
        if isinstance(exc, ConnectionRefusedError):
            return McpError(f"{host} refused the connection; is the server running?")
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError,
                            http.client.RemoteDisconnected, http.client.IncompleteRead)):
            return McpError(f"the connection to {host} was closed unexpectedly")
        if isinstance(exc, (http.client.HTTPException, ValueError)):
            return McpError(f"{host} sent a reply Trigami could not read")
        if isinstance(exc, OSError):
            return McpError(f"could not reach {host} ({type(exc).__name__})")
        return McpError(f"could not talk to {host} ({type(exc).__name__})")

    def _excerpt(self, resp, deadline: float, conn) -> str:
        try:
            conn._tg_sock.settimeout(max(0.05, min(2.0, deadline - time.monotonic())))
            raw = resp.read(2000)
        except Exception:
            return ""
        return _clean(self.redact(raw.decode("utf-8", "replace")), EXCERPT_CHARS)

    def _status_error(self, status: int, resp, is_init: bool, deadline: float, conn) -> McpError:
        if 300 <= status < 400:
            loc = resp.getheader("Location") or ""
            try:
                p = urlsplit(loc)
                target = f" ({p.scheme}://{_clean(p.hostname or '', 80)})" if p.scheme and p.hostname else ""
            except ValueError:
                target = ""
            self._log(f"redirect refused (HTTP {status}){target}")
            return McpError("the server redirected to another address" + self.redact(target)
                            + "; add the final address instead")
        if status == 401:
            challenge = (resp.getheader("WWW-Authenticate") or "").lower()
            oauth = any(w in challenge for w in ("bearer", "resource_metadata", "oauth"))
            self._fail("sign-in needed")
            if self._has_auth or (self._has_other_headers and not oauth):
                self._log("rejected credentials (HTTP 401)")
                return McpError(REJECTED_MESSAGE)
            self._log("sign-in with a browser needed (HTTP 401)")
            return McpAuthRequired(OAUTH_MESSAGE)
        if status == 403:
            self._log("access refused (HTTP 403)")
            extra = " Check that your credentials have the needed permissions." if self._user_headers else ""
            return McpError(f"The server refused access (HTTP 403).{extra}")
        if status == 404:
            if is_init:
                self._log("nothing at that address (HTTP 404)")
                return McpError("nothing answers at that address (HTTP 404). Check the address.")
            self._fail("session gone")
            self._session_gone = True
            self._log("session no longer known (HTTP 404)")
            return McpError("the server forgot this session; it will reconnect on the next run")
        if is_init and status in (400, 405):
            self._log(f"POST not accepted (HTTP {status}); maybe the older SSE transport")
            return McpError(LEGACY_MESSAGE)
        if status == 429:
            self._log("rate limited (HTTP 429)")
            return McpError("the server says you are sending too many requests (rate limited, HTTP 429); try again later")
        text = self._excerpt(resp, deadline, conn)
        tail = f": {text}" if text else ""
        if status >= 500:
            self._log(f"server error (HTTP {status})")
            return McpError(f"the server reported an error (HTTP {status}){tail}")
        self._log(f"request refused (HTTP {status})")
        return McpError(f"the server did not accept the request (HTTP {status}){tail}")

    # ---- one POST -----------------------------------------------------------------------
    def request(self, method: str, params: dict | None, timeout: float):
        if self._closed:
            raise McpError("the server is not running")
        if self._fatal:
            raise McpError("the server connection ended; it will reconnect on the next run")
        with self._lock:
            rid = self._next_id
            self._next_id += 1
        msg: dict = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        return self._post(msg, method, rid, timeout)

    def _post(self, msg: dict, label: str, rid: int | None, timeout: float, best_effort: bool = False):
        try:
            body = json.dumps(msg, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError):
            raise McpError("the request could not be encoded") from None
        if len(body) > MAX_REQUEST_BYTES:
            raise McpError("the request is too large to send")
        deadline = time.monotonic() + timeout
        is_init = label == "initialize"
        conn = None
        try:
            conn = self._connect(deadline, timeout)
            conn.request("POST", self._path, body, self._headers(len(body)), encode_chunked=False)
            conn._tg_sock.settimeout(self._remaining(deadline, timeout))
            resp = conn.getresponse()
            return self._handle(resp, label, rid, is_init, deadline, timeout, conn)
        except McpError as exc:
            if best_effort:
                return None
            if isinstance(exc, McpTimeout):
                self._log(f"POST {label} -> timed out")
            raise
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            err = self._network_error(exc, timeout)
            self._log(f"POST {label} -> failed: {err}")
            if best_effort:
                return None
            raise err from None
        finally:
            if conn is not None:
                self._release(conn)

    def _handle(self, resp, label, rid, is_init, deadline, timeout, conn):
        status = resp.status
        if status >= 300:
            raise self._status_error(status, resp, is_init, deadline, conn)
        enc = (resp.getheader("Content-Encoding") or "identity").strip().lower()
        if enc not in ("", "identity"):
            raise McpError("the server sent a compressed reply, which Trigami did not ask for")
        if is_init:
            sid = (resp.getheader("Mcp-Session-Id") or "").strip()
            if sid and len(sid) <= 256 and all(32 < ord(c) < 127 for c in sid):
                self._session_id = sid
        if rid is None:  # a notification or a reply to the server: any 2xx will do
            self._log(f"POST {label} -> {status}")
            return None
        if status != 200:
            raise McpError(f"the server did not answer the request (HTTP {status})")
        ctype = (resp.getheader("Content-Type") or "").split(";")[0].strip().lower()
        if ctype == "application/json":
            return self._read_json(resp, label, rid, deadline, timeout, conn)
        if ctype == "text/event-stream":
            return self._read_sse(resp, label, rid, deadline, timeout, conn)
        self._log(f"POST {label} -> {status} (unexpected content type)")
        raise McpError("the server answered with something other than JSON")

    def _arm(self, conn, deadline: float, timeout: float) -> None:
        left = self._remaining(deadline, timeout)
        try:
            conn._tg_sock.settimeout(left)
        except OSError:
            pass  # the reply was fully read and http.client already closed the socket; reads return b""

    def _read_json(self, resp, label, rid, deadline, timeout, conn):
        try:
            declared = int(resp.getheader("Content-Length") or 0)
        except ValueError:
            declared = 0
        if declared > MAX_RESPONSE_BYTES:
            raise McpError("the server's reply is too large")
        chunks: list[bytes] = []
        total = 0
        while True:
            self._arm(conn, deadline, timeout)
            chunk = resp.read(min(65536, MAX_RESPONSE_BYTES + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            chunks.append(chunk)
            if total > MAX_RESPONSE_BYTES:
                raise McpError("the server's reply is too large")
        try:
            data = json.loads(b"".join(chunks))
        except ValueError:
            raise McpError("the server's reply was not understood") from None
        self._log(f"POST {label} -> 200 (JSON)")
        found = _NO_ANSWER
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict):
                got = self._on_message(item, rid, deadline)
                if got is not _NO_ANSWER:
                    found = got
        if found is _NO_ANSWER:
            raise McpError("the server's reply did not answer the request")
        return found

    def _read_sse(self, resp, label, rid, deadline, timeout, conn):
        total = 0
        events = 0
        data_lines: list[str] = []
        size = 0
        first = True
        while True:
            self._arm(conn, deadline, timeout)
            line = resp.readline(MAX_LINE_BYTES + 2)
            if not line:
                if data_lines:  # a stream that ends without the blank line still delivers its last event
                    line = b"\n"
                else:
                    break
            total += len(line)
            if total > MAX_RESPONSE_BYTES + 2:
                raise McpError("the server's reply is too large")
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            if first:
                text = text.lstrip("﻿")
                first = False
            if text == "":
                if data_lines:
                    payload = "\n".join(data_lines)
                    data_lines, size = [], 0
                    events += 1
                    try:
                        item = json.loads(payload)
                    except ValueError:
                        item = None
                    if isinstance(item, dict):
                        got = self._on_message(item, rid, deadline)
                        if got is not _NO_ANSWER:
                            self._log(f"POST {label} -> 200 (SSE, {events} events)")
                            return got
                    elif isinstance(item, list):
                        for sub in item:
                            if isinstance(sub, dict):
                                got = self._on_message(sub, rid, deadline)
                                if got is not _NO_ANSWER:
                                    self._log(f"POST {label} -> 200 (SSE, {events} events)")
                                    return got
                if not line.endswith(b"\n") and not line.endswith(b"\r"):
                    break
                continue
            if text.startswith(":"):
                continue
            field, _, value = text.partition(":")
            if value.startswith(" "):
                value = value[1:]
            if field == "data":
                size += len(value) + 1
                if size > MAX_EVENT_BYTES:
                    raise McpError("the server's reply is too large")
                data_lines.append(value)
            elif field == "event" and value not in ("message", ""):
                # a named event other than "message" (for example "endpoint") is not an answer; drop its data
                pass
        self._log(f"POST {label} -> 200 (SSE, {events} events, no answer)")
        raise McpTimeout("the server ended its reply without answering")

    def _on_message(self, msg: dict, rid: int, deadline: float):
        """_NO_ANSWER for anything that is not our response; the result for ours; raises for an error response."""
        if "method" in msg:
            if "id" in msg and isinstance(msg["id"], (int, str)) and not isinstance(msg["id"], bool):
                reply = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "method not found"}}
                left = deadline - time.monotonic()
                if left > 0:
                    self._post(reply, "reply to server request", None, min(5.0, left), best_effort=True)
            return _NO_ANSWER
        if msg.get("id") != rid or isinstance(msg.get("id"), bool):
            return _NO_ANSWER
        if "error" in msg:
            err = msg["error"] if isinstance(msg["error"], dict) else {}
            text = _clean(self.redact(str(err.get("message", ""))), EXCERPT_CHARS)
            base = f"the server reported an error (code {str(err.get('code', '?'))[:12]})"
            self._log(base)
            raise McpError(f"{base}: {text}" if text else base)
        return msg.get("result")

    # ---- the two calls we use -----------------------------------------------------------
    def list_tools(self, timeout: float) -> list[dict]:
        tools: list[dict] = []
        cursor = None
        for _ in range(MAX_TOOLS_PAGES):
            result = self.request("tools/list", {"cursor": cursor} if cursor else {}, timeout)
            if not isinstance(result, dict):
                raise McpError("the tool list was not understood")
            page = result.get("tools")
            if isinstance(page, list):
                tools.extend(t for t in page if isinstance(t, dict))
            cursor = result.get("nextCursor")
            if not isinstance(cursor, str) or not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: dict, timeout: float) -> dict:
        result = self.request("tools/call", {"name": name, "arguments": arguments}, timeout)
        if not isinstance(result, dict):
            raise McpError("the tool result was not understood")
        return result
