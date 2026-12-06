"""A local stand-in for the QuantLink submit endpoint (same JSON contract as the design), for tests. Loopback only; no network."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer


FIELD_LIMITS = {"problem": 2000, "fix": 3000, "error": 1000}
KINDS = ("", "coding", "file", "shell", "test")


def shape_problem(l) -> str:
    """The type, length and required-field rules of the real server (supabase/functions/_shared/quantlink_scan.js `checkLesson`):
    "" when the lesson passes, else the reason the server would give ("shape" or "too_big"). Kept in step with that file so a
    client/server mismatch (build 104 review H2: tags sent as a string) fails in the tests instead of in the field."""
    if not isinstance(l, dict):
        return "shape"
    cid = l.get("client_id")
    if not isinstance(cid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", cid):
        return "shape"
    vals = {}
    for f in ("problem", "fix", "error"):
        v = l.get(f)
        v = "" if v is None else v
        if not isinstance(v, str):
            return "shape"
        if len(v) > FIELD_LIMITS[f]:
            return "too_big"
        vals[f] = v.strip()
    if not vals["problem"] or not vals["fix"]:
        return "shape"
    for f, mx in (("software", 80), ("version", 40), ("model_family", 40)):
        v = l.get(f)
        v = "" if v is None else v
        if not isinstance(v, str) or len(v) > mx:
            return "shape"
        vals[f] = v.strip()
    kind = l.get("kind")
    kind = "" if kind is None else kind
    if not isinstance(kind, str) or kind not in KINDS:
        return "shape"
    tags = l.get("tags")
    tags = [] if tags is None else tags
    if isinstance(tags, str):  # the server also reads a string as a list (split on comma, semicolon, space)
        tags = [t for t in re.split(r"[,;\s]+", tags) if t]
    if not isinstance(tags, list) or len(tags) > 8:
        return "shape"
    for t in tags:
        if not isinstance(t, str) or not t or len(t) > 40:
            return "shape"
    size = len("".join([vals["problem"], vals["fix"], vals["error"], vals["software"], vals["version"], vals["model_family"],
                        *[t.strip() for t in tags]]).encode("utf-8"))
    return "too_big" if size > 4096 else ""


class MockQuantLink:
    def __init__(self, *, fail_status: int = 0, reject_ids: tuple = (), per_day: int = 50, reject_reason: str = "scrub") -> None:
        self.keys: dict[str, str] = {}          # install_id -> sha256(install_key)
        self.rows: dict[str, list] = {}         # install_id -> stored lessons
        self.requests: list[dict] = []          # every decoded body, in order
        self.fail_status = fail_status
        self.reject_ids = set(reject_ids)
        self.reject_reason = reject_reason
        self.per_day = per_day
        owner = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # silence
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n)
                try:
                    body = json.loads(raw)
                except ValueError:
                    return self._send(400, {"error": "bad shape"})
                owner.requests.append(body)
                if owner.fail_status:
                    return self._send(owner.fail_status, {"error": "try later", "retry_after": 60})
                iid, ikey = body.get("install_id"), body.get("install_key")
                if not isinstance(iid, str) or not isinstance(ikey, str):
                    return self._send(400, {"error": "bad shape"})
                h = hashlib.sha256(ikey.encode()).hexdigest()
                if owner.keys.setdefault(iid, h) != h:
                    return self._send(401, {"error": "install_key mismatch"})
                act = body.get("action")
                if act == "submit":
                    lessons = body.get("lessons")
                    if not isinstance(lessons, list) or len(lessons) > 10:
                        return self._send(400, {"error": "bad shape"})
                    stored = owner.rows.setdefault(iid, [])
                    if len(stored) + len(lessons) > owner.per_day:
                        return self._send(429, {"error": "rate", "retry_after": 3600})
                    acc, rej = [], []
                    for x in lessons:
                        cid = x.get("client_id") if isinstance(x, dict) else None
                        bad = shape_problem(x)
                        if bad:
                            rej.append({"client_id": cid, "reason": bad})
                        elif cid in owner.reject_ids:
                            rej.append({"client_id": cid, "reason": owner.reject_reason})
                        else:
                            stored.append(x)
                            acc.append(cid)
                    return self._send(200, {"accepted": acc, "rejected": rej})
                if act == "delete":
                    n = len(owner.rows.pop(iid, []))
                    return self._send(200, {"deleted": n})
                self._send(400, {"error": "bad shape"})

            def _send(self, code, doc):
                data = json.dumps(doc).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/functions/v1/quantlink-submit"
        self._t = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._t.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self._t.join(5)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.stop()

    @property
    def stored(self) -> list:
        return [x for rows in self.rows.values() for x in rows]
