"""A fake OpenAI for the Continue with ChatGPT tests: authorize hand-off, token endpoint, revoke, JWKS, models and
Responses, all on one 127.0.0.1 server with an OS-picked port. Nothing here talks to OpenAI or a real model."""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import secrets
import threading
import time
import urllib.parse
import urllib.request

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from trigami.providers.chatgpt_auth import PLAN_SCOPE, Endpoints

ISSUER = "https://issuer.test"
FULL_SCOPE = "openid profile email offline_access resource.invoke " + PLAN_SCOPE


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def int_b64(n: int) -> str:
    return b64(n.to_bytes((n.bit_length() + 7) // 8, "big"))


class FakeStore:
    """An OS-secret-store stand-in that enforces Credential Manager's size limit (2560 bytes, UTF-16)."""

    kind = "fake"
    LIMIT_CHARS = 1280

    def __init__(self):
        self.data: dict[str, str] = {}
        self.fail_on: str | None = None

    def get(self, account):
        return self.data.get(account)

    def set(self, account, value):
        if len(value) > self.LIMIT_CHARS:
            raise OSError("secret too large for the store")
        if self.fail_on is not None and account == self.fail_on:
            raise OSError("simulated crash")
        self.data[account] = value

    def delete(self, account):
        self.data.pop(account, None)


class FakeOpenAI:
    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "k1"
        self.sub = "user-1"
        self.email = "sam@example.test"
        self.issue_client = "oaiapp_test1"
        self.scope = FULL_SCOPE
        self.issuer = ISSUER
        self.expires_in = 3600
        self.aud_override: str | None = None
        self.nonce_override: str | None = None
        self.sign_key = self.key  # swap to a different key to forge a signature
        self.codes: dict[str, dict] = {}
        self.valid_rt: dict[str, str] = {}
        self.access_ok: set[str] = set()
        self.refresh_status = 200
        self.refresh_error = "refresh_token_reused"
        self.revoke_status = 200
        self.requests: list[dict] = []  # {path, method, headers, form|json}
        self.authorizations: list[dict] = []
        self.responses_queue: list = []  # "ok" | ("failed", code) | "incomplete" | "cut" | ("http", status, body) | "401"
        self.reply_text = "hello from the fake plan"
        self.callback_extra: dict = {}
        self.state_override: str | None = None
        self._n = 0
        self._lock = threading.Lock()
        fx = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def _send(self, status, obj=None, raw=None, ctype="application/json"):
                body = raw if raw is not None else json.dumps(obj if obj is not None else {}).encode()
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(n).decode() if n else ""

            def do_GET(self):
                fx.requests.append({"path": self.path, "method": "GET", "headers": dict(self.headers)})
                if self.path == "/jwks":
                    pn = fx.key.public_key().public_numbers()
                    return self._send(200, {"keys": [{"kty": "RSA", "use": "sig", "alg": "RS256", "kid": fx.kid,
                                                      "n": int_b64(pn.n), "e": int_b64(pn.e)}]})
                if self.path == "/v1/models":
                    if not fx.bearer_ok(self.headers):
                        return self._send(401, {"detail": "no"})
                    return self._send(200, {"models": [
                        {"slug": "gpt-test", "display_name": "GPT Test", "visibility": "list"},
                        {"slug": "hidden-one", "display_name": "Hidden", "visibility": "hide"},
                        {"slug": "gpt-second", "display_name": "Second", "visibility": "list"}]})
                self._send(404, {})

            def do_POST(self):
                raw = self._body()
                if self.path == "/v1/responses":
                    return self._responses(raw)
                form = {k: v[0] for k, v in urllib.parse.parse_qs(raw).items()}
                fx.requests.append({"path": self.path, "method": "POST", "headers": dict(self.headers), "form": form})
                if self.path == "/oauth/token":
                    return self._token(form)
                if self.path == "/oauth/revoke":
                    if fx.revoke_status == 200:
                        fx.valid_rt.pop(form.get("token", ""), None)
                    return self._send(fx.revoke_status, raw=b"")
                self._send(404, {})

            def _token(self, f):
                if f.get("grant_type") == "authorization_code":
                    info = fx.codes.pop(f.get("code", ""), None)
                    ok = (info is not None and f.get("client_id") == info["cid"]
                          and b64(hashlib.sha256(f.get("code_verifier", "").encode()).digest()) == info["challenge"]
                          and f.get("redirect_uri") == info["redirect"] and f.get("resource") == fx.api)
                    if not ok:
                        return self._send(400, {"error": "invalid_grant"})
                    return self._send(200, fx.issue(info["cid"], info["nonce"]))
                if f.get("grant_type") == "refresh_token":
                    if fx.refresh_status != 200:
                        return self._send(fx.refresh_status, {"error": fx.refresh_error})
                    cid = fx.valid_rt.pop(f.get("refresh_token", ""), None)
                    if cid is None or cid != f.get("client_id") or "scope" in f or f.get("resource") != fx.api:
                        return self._send(400, {"error": fx.refresh_error})
                    return self._send(200, fx.issue(cid, None))
                self._send(400, {"error": "unsupported_grant_type"})

            def _responses(self, raw):
                try:
                    body = json.loads(raw)
                except ValueError:
                    body = {}
                fx.requests.append({"path": "/v1/responses", "method": "POST", "headers": dict(self.headers),
                                    "json": body})
                if not fx.bearer_ok(self.headers):
                    return self._send(401, {"detail": "unauthorized"})
                step = fx.responses_queue.pop(0) if fx.responses_queue else "ok"
                if isinstance(step, tuple) and step[0] == "http":
                    return self._send(step[1], raw=step[2].encode())
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                def ev(obj):
                    self.wfile.write(f"event: {obj['type']}\ndata: {json.dumps(obj)}\n\n".encode())
                    self.wfile.flush()
                ev({"type": "response.created", "response": {}})
                if step == "ok" or step == "cut" or step == "incomplete":
                    for piece in (fx.reply_text[:5], fx.reply_text[5:]):
                        ev({"type": "response.output_text.delta", "delta": piece})
                if step == "ok":
                    ev({"type": "response.completed", "response": {"usage": {"input_tokens": 42}}})
                elif step == "incomplete":
                    ev({"type": "response.incomplete", "response": {}})
                elif isinstance(step, tuple) and step[0] == "failed":
                    ev({"type": "response.failed", "response": {"error": {"code": step[1], "message": "SECRET-detail"}}})

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.api = self.base + "/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def endpoints(self) -> Endpoints:
        return Endpoints(authorize=self.base + "/authorize", token=self.base + "/oauth/token",
                         revoke=self.base + "/oauth/revoke", jwks=self.base + "/jwks", issuer=self.issuer,
                         api=self.api)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def bearer_ok(self, headers) -> bool:
        return (headers.get("Authorization") or "") in {"Bearer " + t for t in self.access_ok}

    def _jwt(self, claims: dict) -> str:
        head = b64(json.dumps({"alg": "RS256", "kid": self.kid, "typ": "JWT"}).encode())
        body = b64(json.dumps(claims).encode())
        sig = self.sign_key.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
        return f"{head}.{body}.{b64(sig)}"

    def issue(self, cid: str, nonce: str | None) -> dict:
        with self._lock:
            self._n += 1
            n = self._n
        at, rt = f"AT-{n}-SECRET", f"RT-{n}-SECRET"
        self.access_ok.add(at)
        self.valid_rt[rt] = cid
        out = {"access_token": at, "refresh_token": rt, "token_type": "Bearer", "expires_in": self.expires_in,
               "scope": self.scope}
        if nonce is not None:
            now = int(time.time())
            out["id_token"] = self._jwt({
                "iss": self.issuer, "aud": self.aud_override or cid, "sub": self.sub, "email": self.email,
                "nonce": self.nonce_override or nonce, "iat": now, "exp": now + 3600}) + ""
            out["id_token"] = out["id_token"]
        return out

    def opener(self, *, first: bool | None = None):
        """The stand-in for the system browser: reads the authorize URL, then plays OpenAI's redirect."""
        def open_browser(url: str) -> bool:
            q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()}
            self.authorizations.append(q)
            fresh = q["client_id"] == "dynamic_agent_client"
            cid = self.issue_client if fresh else q["client_id"]
            code = "code-" + secrets.token_hex(6)
            self.codes[code] = {"cid": cid, "nonce": q["nonce"], "challenge": q["code_challenge"],
                                "redirect": q["redirect_uri"]}
            params = {"code": code, "state": self.state_override or q["state"]}
            if fresh:
                params["client_id"] = cid
            params.update(self.callback_extra)
            cb = q["redirect_uri"] + "?" + urllib.parse.urlencode(params)

            def go():
                try:
                    urllib.request.build_opener(urllib.request.ProxyHandler({})).open(cb, timeout=10).read()
                except Exception:
                    pass
            threading.Thread(target=go, daemon=True).start()
            return True
        return open_browser

    def of(self, path: str) -> list[dict]:
        return [r for r in self.requests if r["path"] == path]
