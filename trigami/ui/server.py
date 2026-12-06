"""HTTP plumbing for the GUI server: auth, Host check, headers, static files and SSE.

Stdlib only. Every route, static files and /api/events included, needs the session token
(cookie `sh_session`, or the X-Trigami-Token header). POST/PUT/DELETE need the header too.
Nothing here logs request lines: the first request of a launch carries the token in its URL."""

from __future__ import annotations

import hmac
import json
import queue
import re
import socket
import socketserver
import ssl
import sys
import threading
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from urllib.parse import parse_qs, urlsplit

from .. import netcheck
from . import api, console_link
from .lock import FOCUS_HEADER, focus_answer
from .sse import KEEPALIVE_S
from .store import MAX_BODY, ApiError

CATALOG_MAX_BODY = 20 * 1024 * 1024   # build 69: only these two routes; both stay token-gated and local-only (checked by their handlers)
CATALOG_BODY_PATHS = ("/api/catalog/inspect", "/api/catalog/install")

COOKIE_NAME = "sh_session"
HEADER_NAME = "X-Trigami-Token"
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; object-src 'none'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".webmanifest": "application/manifest+json",
}
# Top-level files served from static/ (index.html is "/" and fonts/ is handled separately). The logo
# is the owner's mark, as PNGs at 1x/2x sizes plus a multi-size .ico; see docs/GUI_API.md.
STATIC_FILES = ("app.js", "app.css", "help.js", "markdown.js", "rig.js", "basalt.js", "admin.js", "adminhelper.js", "eyes.js", "usage.js", "welcome.js", "meters.js", "ctxbreakdown.js", "projtokens.js", "wake.js", "pause.js", "activity.js", "topsearch.js", "notifyui.js", "machinesetup.js", "wisdom.js", "skillsui.js", "tripwire.js", "update.js", "diag.js", "offers.js", "schedule.js", "undo.js", "voice.js", "vault.js", "desktop.js", "graph.js", "office.js", "catalog.js", "projectfiles.js", "runfiles.js", "shelf.js", "copy.js", "firstrun.js", "firstrun.css", "logo-mark-32.png", "logo-mark-64.png",
                "logo-mark-128.png", "logo-mark-256.png", "trigami.ico")
# Phone console as an installed app: the manifest, the service worker (which caches nothing) and the
# 192/512 icons it needs. Served like every other file here: with the session cookie only.
PWA_FILES = ("manifest.webmanifest", "sw.js", "logo-mark-192.png", "logo-mark-512.png", "notify.js", "notify.css")
STATIC_FILES = STATIC_FILES + PWA_FILES
# 2.0.0 build 103: another computer on the network uses the normal GUI and API on Free (as in 1.22.1). The phone console is
# Pro: changing anything under these API paths (pairing a phone) from another device needs the "phone" feature. Reading the
# view stays open, so Settings > Phone and alerts on another computer shows the plain "part of Trigami Pro" line.
PHONE_CONSOLE_PATHS = ("/api/phone/console",)


def is_phone_console_path(path: str) -> bool:
    """True for the phone console's own routes (its view and pairing): exact path or a subfolder of it."""
    return any(path == p or path.startswith(p + "/") for p in PHONE_CONSOLE_PATHS)


PLACEHOLDER_INDEX = (
    "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Trigami</title>"
    "<meta name=\"sh-token\" content=\"{{TOKEN}}\"></head><body><p>Trigami is running, but its "
    "page files are missing from this install.</p></body></html>"
)
_TOKEN_META = re.compile(r"""<meta\s+name=["']sh-token["']\s+content=["'][^"']*["']\s*/?>""", re.I)


def load_static() -> dict[str, tuple[bytes, str]]:
    """The static allowlist: request path -> (bytes, content type). Built once at startup from the
    package files; a request path is only ever looked up in this dict, never joined to a folder."""
    out: dict[str, tuple[bytes, str]] = {}
    root = resources.files("trigami.ui").joinpath("static")

    def add(url: str, node) -> None:
        suffix = "." + node.name.rsplit(".", 1)[-1].lower() if "." in node.name else ""
        ctype = CONTENT_TYPES.get(suffix)
        if ctype is not None:
            out[url] = (node.read_bytes(), ctype)

    try:
        for node in root.iterdir():
            if node.is_file() and node.name in STATIC_FILES:
                add("/" + node.name, node)
            elif node.is_file() and node.name == "index.html":
                add("/", node)
            elif node.is_file() and node.name == "notify.html":
                add("/notify", node)
            elif node.is_dir() and node.name == "fonts":
                for f in node.iterdir():
                    if f.is_file() and f.name.endswith(".woff2"):
                        add("/fonts/" + f.name, f)
    except (OSError, FileNotFoundError, ModuleNotFoundError):
        pass
    if "/" not in out:
        out["/"] = (PLACEHOLDER_INDEX.encode("utf-8"), CONTENT_TYPES[".html"])
    if "/trigami.ico" in out:
        out["/favicon.ico"] = out["/trigami.ico"]
    return out


is_loopback_host = netcheck.is_loopback  # the GUI's Host check: "localhost" or a loopback address, no "*.localhost"


def allowed_hosts_for(bind_host: str, port: int) -> set[str]:
    """Host headers the server answers to: always the localhost names. A specific non-loopback
    address adds itself. 0.0.0.0 and :: add nothing: they are bind-all wildcards, not names a
    client uses, so such a bind answers localhost names only (remote use needs a specific
    address, or a tunnel to localhost)."""
    import ipaddress
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    h = bind_host.strip("[]").lower()
    if not is_loopback_host(bind_host):
        try:
            wildcard = ipaddress.ip_address(h).is_unspecified
        except ValueError:
            wildcard = False
        if not wildcard:
            hosts.add(f"[{h}]:{port}" if ":" in h else f"{h}:{port}")
    return hosts


class GuiServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = False
    request_queue_size = 128  # the default of 5 refuses connections when several arrive at once

    def __init__(self, bind: tuple[str, int], app, token: str, *, ssl_context=None, tls_names=(), primary: bool = True):
        """`ssl_context` serves HTTPS (build 38: every bind beyond loopback). `tls_names` are this computer's names
        in the certificate; with HTTPS they are accepted as Host headers too. `primary` is False for the extra
        loopback listener of the local window, which must not replace the app's own server."""
        self.app = app
        self.token = token
        self.static = load_static()
        self.closing = threading.Event()
        self.ssl_context = ssl_context
        if ":" in bind[0]:
            self.address_family = socket.AF_INET6
        super().__init__(bind, Handler)
        port = self.server_address[1]
        self.allowed_hosts = allowed_hosts_for(bind[0], port)
        if ssl_context is not None:
            for n in tls_names:
                n = str(n).strip().lower()
                if n and n != "localhost" and all(c.isalnum() or c in ".-" for c in n):
                    self.allowed_hosts.add(f"{n}:{port}")
        self.extra_hosts: set[str] = set()  # names the phone console is reached by (a *.ts.net name behind Tailscale Serve)
        if primary:
            app.server = self
            app.port = port

    @property
    def tls(self) -> bool:
        return self.ssl_context is not None

    def allow_host(self, name: str) -> None:
        n = name.strip().lower()
        if n and not any(c in n for c in (" ", "/", "\\", "@")):
            self.extra_hosts.update({n, n + ":443"})

    def server_bind(self) -> None:
        # HTTPServer.server_bind also calls getfqdn(), which can stall for seconds on some networks.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]
        if self.ssl_context is not None:
            # The handshake is NOT done in accept (one slow client would hold up every other one): finish_request
            # does it on the connection's own thread, with a time limit.
            self.socket = self.ssl_context.wrap_socket(self.socket, server_side=True, do_handshake_on_connect=False)

    def finish_request(self, request, client_address) -> None:
        if self.ssl_context is not None:
            try:
                request.settimeout(15)
                request.do_handshake()
                request.settimeout(None)
            except (ssl.SSLError, OSError):
                return  # plain http sent to the https port, a bad client or a timeout: drop it quietly
        super().finish_request(request, client_address)

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ssl.SSLError, ConnectionError, TimeoutError)):
            return  # a client that went away mid-request; not worth a traceback in gui.log
        super().handle_error(request, client_address)

    @property
    def port(self) -> int:
        return self.server_address[1]

    def stop(self) -> None:
        self.closing.set()
        try:
            self.shutdown()
        finally:
            self.server_close()


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8", "replace"), b.encode("utf-8", "replace"))


class Handler(BaseHTTPRequestHandler):
    server_version = "trigami"
    sys_version = ""
    protocol_version = "HTTP/1.0"  # one request per connection; SSE streams until the client leaves
    timeout = 30

    # ---- no request logging (URLs can carry the token) ----------------------------
    def log_message(self, *args) -> None:
        pass

    def log_error(self, *args) -> None:
        pass

    def end_headers(self) -> None:
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    # ---- verbs ---------------------------------------------------------------------------
    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_PUT(self) -> None:
        self._handle("PUT")

    def do_DELETE(self) -> None:
        self._handle("DELETE")

    def do_HEAD(self) -> None:
        self._handle("HEAD")  # Host and token checks first, then 405

    do_PATCH = do_OPTIONS = do_HEAD

    # ---- responses -----------------------------------------------------------------------
    def _send(self, status: int, data: bytes, ctype: str, extra: dict | None = None) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            pass

    def _send_stream(self, result) -> None:
        """A big download (build 76): headers with the full length, then the first chunk and the rest piece by piece."""
        try:
            self.send_response(result.status)
            self.send_header("Content-Type", result.ctype)
            self.send_header("Content-Length", str(result.length))
            self.send_header("Connection", "close")  # a dropped or short stream must never leave a keep-alive connection out of step
            for k, v in (result.extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(result.data)
            for piece in result.stream:
                self.wfile.write(piece)
        except OSError:
            pass
        finally:
            # closing a generator that never started does not run its own finally, so the file is closed through `result.close`
            for close in (getattr(result, "close", None), getattr(result.stream, "close", None)):
                if callable(close):
                    try:
                        close()
                    except Exception:
                        pass

    def _send_head(self, status: int, data: bytes, ctype: str) -> None:
        """Headers of the GET answer and no body (HEAD)."""
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
        except OSError:
            pass

    def _unauthorized(self, method: str, path: str) -> None:
        """401 without the cookie or header. A browser asking for a page gets a plain sentence (no token in it);
        the API keeps the JSON."""
        from . import pairpages
        if method == "GET" and not path.startswith("/api/") and pairpages.wants_html(self.headers.get("Accept", "")):
            return self._send(401, pairpages.reopen_page(), CONTENT_TYPES[".html"])
        return self._json(401, {"error": "unauthorized"})

    def _json(self, status: int, obj, extra: dict | None = None) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=True, default=str).encode("utf-8"),
                   "application/json; charset=utf-8", extra)

    # ---- the pipeline ----------------------------------------------------------------------
    def _cookie_token(self) -> str:
        raw = self.headers.get("Cookie", "")
        if not raw:
            return ""
        try:
            jar = SimpleCookie()
            jar.load(raw)
        except CookieError:
            return ""
        morsel = jar.get(COOKIE_NAME)
        return morsel.value if morsel else ""

    def _handle(self, method: str) -> None:
        srv: GuiServer = self.server  # type: ignore[assignment]
        console_link.set_request_home(False)  # build 67: never carried over from an earlier request on this thread; set below, after the token check
        console_link.set_request_method(method)
        console_link.set_request_tls(getattr(srv, "ssl_context", None) is not None)  # build 77: secrets from a home device only over https
        # Read the whole body before any reply: answering a POST early (401/403/405, focus) while
        # bytes are unread makes Windows reset the connection, and the caller sees an error instead
        # of the answer.
        self._raw: bytes | None = None
        self._body_error: ApiError | None = None
        if method != "GET":
            try:
                self._raw = self._slurp_body()
            except ApiError as exc:
                if exc.status == 413:
                    return self._refuse_oversized(exc)
                self._body_error = exc
        else:
            self._discard_get_body()
        host = (self.headers.get("Host") or "").lower()
        if host not in srv.allowed_hosts and host not in srv.extra_hosts:
            return self._json(403, {"error": "bad host"})
        local_ip = self.connection.getsockname()[0] if hasattr(self.connection, "getsockname") else ""
        console_link.set_request_remote(console_link.peer_is_remote(self.client_address[0], local_ip, host, self.headers))
        parts = urlsplit(self.path)
        path, query = parts.path, {k: v[0] for k, v in parse_qs(parts.query).items()}
        header_token = self.headers.get(HEADER_NAME, "")
        cookie_ok = bool(self._cookie_token()) and _same(self._cookie_token(), srv.token)
        header_ok = bool(header_token) and _same(header_token, srv.token)

        # Single-instance focus: the lock file's nonce may do this one thing and nothing else.
        focus_nonce = self.headers.get(FOCUS_HEADER, "")
        if method == "POST" and path == "/api/focus" and focus_nonce:
            if _same(focus_nonce, srv.app.focus_nonce):
                try:
                    srv.app.focus()
                except Exception:
                    pass
                return self._json(200, focus_answer())
            return self._json(401, {"error": "unauthorized"})

        # The browser extension (build 51): its own routes, its own signed envelope (ext_api.device_call). The GUI cookie and the
        # GUI token are NOT accepted here, and what the extension holds is accepted nowhere else.
        if path.startswith("/api/ext/"):
            if self._body_error is not None:
                return self._json(self._body_error.status, {"error": self._body_error.message})
            peer = (self.client_address[0] or "").split("%")[0]
            proxied = console_link._has_proxy_header(self.headers)
            from_here = is_loopback_host(peer) and not proxied
            via_https_proxy = is_loopback_host(peer) and (self.headers.get("X-Forwarded-Proto") or "").lower() == "https"
            secure = srv.tls or from_here or via_https_proxy  # plain http only from this computer
            try:
                from . import ext_api
                status, data, extra = ext_api.device_call(srv.app, method, path, self.headers, self._raw, secure=secure, local=from_here)
                return self._send(status, data, "application/json; charset=utf-8", extra)
            except Exception:
                return self._json(500, {"error": "internal error"})

        # Bootstrap: /?t=TOKEN sets the cookie and goes back to / without the token in the URL.
        if method == "GET" and path == "/" and "t" in query:
            if not _same(query["t"], srv.token):
                return self._unauthorized(method, path)
            return self._send(303, b"", "text/plain", {
                "Location": "/", "Set-Cookie": f"{COOKIE_NAME}={srv.token}; HttpOnly; SameSite=Strict; Path=/"
                                              + ("; Secure" if srv.tls else "")})
        # Phone pairing (build 67): /?p=CODE is a one-time code (10 minutes) swapped for the session cookie. The camera
        # app that opens a QR link starts a cross-site navigation, and a SameSite=Strict cookie set on its redirect is
        # not sent on the next request. So the GET only shows a confirm page (it never uses the code, so a link preview
        # or HEAD cannot burn it), the button is a same-origin form POST, and that answer sets the cookie.
        from . import pairpages
        if path == "/" and "p" in query and "t" not in query and method in ("GET", "HEAD"):
            if method == "HEAD":
                return self._send_head(200, pairpages.confirm_page(query["p"]), CONTENT_TYPES[".html"])
            return self._send(200, pairpages.confirm_page(query["p"]), CONTENT_TYPES[".html"])
        if method == "POST" and path == "/" and not query:
            scheme = "https" if (srv.tls or (self.headers.get("X-Forwarded-Proto") or "").lower() == "https") else "http"
            code = pairpages.form_code(self.headers, self._raw)
            if self._body_error is not None or code is None or not pairpages.same_origin_post(self.headers, scheme, host):
                return self._send(403, pairpages.refused_page(), CONTENT_TYPES[".html"])
            from .. import licensing  # pairing a phone is the phone console (Pro); a code left from a lapsed Pro is not swapped
            if not licensing.allows("phone"):
                return self._send(403, pairpages.pro_page(), CONTENT_TYPES[".html"])
            if not console_link.codes(srv.app).consume(code):
                return self._send(401, pairpages.expired_page(), CONTENT_TYPES[".html"])
            secure = "; Secure" if scheme == "https" else ""
            return self._send(200, pairpages.connected_page(), CONTENT_TYPES[".html"], {"Set-Cookie": (
                f"{COOKIE_NAME}={srv.token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={console_link.COOKIE_MAX_AGE}{secure}")})
        if not (cookie_ok or header_ok):
            return self._unauthorized(method, path)
        if method not in ("GET", "HEAD") and not header_ok:
            return self._json(403, {"error": f"missing or wrong {HEADER_NAME} header"})
        # Build 67: the token is good, so now (and only now) say whether this device is on the home network. The decision that
        # uses it is ui/localaccess.py; with the switch off it changes nothing.
        console_link.set_request_home(console_link.peer_on_home_network(
            self.client_address[0], local_ip, host, self.headers, bind_host=srv.server_address[0],
            allowed_hosts=srv.allowed_hosts, extra_hosts=srv.extra_hosts))
        # 2.0.0 build 103: opening Trigami from another computer is Free, as in 1.22.1 (the token, cookie, header and home-trust
        # checks above and in ui/localaccess.py still apply). Only the phone console is Pro: changes on its routes from another device
        # (pairing) are refused without it, and the pairing code swap (POST /, above) checks the license too. The window on this PC is never
        # affected. Open core: licensing.allows("phone") is False in a copy without the Pro package (trigami_pro).
        if console_link.request_is_remote() and method not in ("GET", "HEAD") and is_phone_console_path(path):
            from .. import licensing
            if not licensing.allows("phone"):
                return self._json(403, {"error": licensing.why_not("phone") or "The phone console is a Pro feature."})

        if method not in ("GET", "POST", "PUT", "DELETE"):
            return self._json(405, {"error": "method not allowed"})
        body = None
        if method != "GET":
            try:
                body = self._read_body()
            except ApiError as exc:
                return self._json(exc.status, {"error": exc.message})

        try:
            if method == "GET" and path == "/api/events":
                return self._events(srv)
            if method == "GET" and path in srv.static:
                return self._static(srv, path)
            if path.startswith("/api/"):
                result = api.dispatch(srv.app, api.Request(method, path, query, body))
                if isinstance(result, api.Raw):
                    if result.stream is not None:
                        return self._send_stream(result)
                    return self._send(result.status, result.data, result.ctype, result.extra or None)
                return self._json(result[0], result[1])
            return self._json(404, {"error": "not found"})
        except ApiError as exc:
            return self._json(exc.status, exc.body())
        except Exception:
            return self._json(500, {"error": "internal error"})

    def _slurp_body(self) -> bytes | None:
        """Read Content-Length bytes off the socket (nothing is parsed or judged here)."""
        if self.headers.get("Transfer-Encoding"):
            raise ApiError(411, "send a Content-Length")
        raw_len = self.headers.get("Content-Length", "0") or "0"
        try:
            n = int(raw_len)
        except ValueError:
            raise ApiError(400, "bad Content-Length") from None
        if n < 0:
            raise ApiError(400, "bad Content-Length")
        limit = MAX_BODY
        if self.command == "POST" and urlsplit(self.path).path == "/":  # the pairing form is a few dozen bytes
            from .pairpages import MAX_FORM_BYTES
            limit = MAX_FORM_BYTES
        if urlsplit(self.path).path == "/api/skills/import":  # build 65: a skill zip (4 MB) travels as base64
            from .skills_api import MAX_UPLOAD_BODY
            limit = MAX_UPLOAD_BODY
        if self.command == "POST" and urlsplit(self.path).path in CATALOG_BODY_PATHS:  # build 69: a pack zip (8 MB) travels as base64
            limit = CATALOG_MAX_BODY
        if n > limit:
            raise ApiError(413, "body is too large")
        if n == 0:
            return None
        return self.rfile.read(n)

    def _discard_get_body(self) -> None:
        """Build 71: a GET that carries a body (some clients send `{}`) has it read and dropped before any reply, for the same
        reason as above: a 401 sent while those bytes are unread made Windows reset the connection, and the caller saw
        "connection aborted" instead of the 401. Nothing is kept, so GET handlers see no body, as before. A missing,
        invalid or oversized length is left alone (nothing is read)."""
        try:
            n = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            return
        if 0 < n <= MAX_BODY and not self.headers.get("Transfer-Encoding"):
            try:
                self.rfile.read(n)
            except OSError:
                pass

    def _refuse_oversized(self, exc: ApiError) -> None:
        """413 without reading the body: close, half-close so the client sees the answer, and drain
        briefly so unread bytes do not turn the close into a reset."""
        self.close_connection = True
        self._send(exc.status, json.dumps({"error": exc.message}).encode("utf-8"),
                   "application/json; charset=utf-8", {"Connection": "close"})
        try:
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(0.3)
            end = time.monotonic() + 1.0
            while time.monotonic() < end and self.connection.recv(65536):
                pass
        except OSError:
            pass

    def _read_body(self):
        """Parse the bytes read at the top of _handle."""
        if self._body_error is not None:
            raise self._body_error
        if not self._raw:
            return None
        try:
            return json.loads(self._raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "body must be JSON") from None

    def _static(self, srv: GuiServer, path: str) -> None:
        data, ctype = srv.static[path]
        if path in ("/", "/notify"):
            html = data.decode("utf-8")
            meta = f'<meta name="sh-token" content="{srv.token}">'
            if "{{TOKEN}}" in html:
                html = html.replace('<meta name="sh-token" content="{{TOKEN}}">', meta).replace("{{TOKEN}}", srv.token)
            elif _TOKEN_META.search(html):
                html = _TOKEN_META.sub(lambda _m: meta, html, count=1)
            else:
                html = html.replace("</head>", meta + "</head>", 1)
            data = html.encode("utf-8")
        self._send(200, data, ctype)

    # ---- server-sent events ----------------------------------------------------------------------
    def _events(self, srv: GuiServer) -> None:
        from .sse import format_event
        last = None
        raw = self.headers.get("Last-Event-ID", "")
        if raw.strip().isdigit():
            last = int(raw.strip())
        bus = srv.app.bus
        # Subscribe and snapshot under one lock hold: no event can fall between them or appear in both.
        client, replay, _newest, state = bus.subscribe_with_snapshot(last, lambda: (srv.app.snapshot(), bus.backlog_locked() if last is None else []))   # a reconnect is replayed from the ring instead
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            state, backlog = state   # build 86 (item 241 b): a page that joins mid-run also gets the run so far
            hello = json.dumps({"state": state, **({"backlog": backlog} if backlog else {})}, ensure_ascii=True, default=str)
            # No id on hello: a connection that drops mid-replay must resume from the last replayed frame.
            self.wfile.write(format_event(None, "hello", hello))
            for frame in replay:
                self.wfile.write(frame)
            self.wfile.flush()
            last_write = time.monotonic()
            while not srv.closing.is_set():
                try:
                    frame = client.queue.get(timeout=1.0)
                except queue.Empty:
                    if client.dropped:
                        break
                    if time.monotonic() - last_write >= KEEPALIVE_S:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                        last_write = time.monotonic()
                    continue
                self.wfile.write(frame)
                self.wfile.flush()
                last_write = time.monotonic()
        except (OSError, ValueError):
            pass
        finally:
            bus.unsubscribe(client)
