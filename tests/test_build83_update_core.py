"""Build 83 (1.19.0): the update core (trigami/update.py). Temp homes only; a fake HTTP server on 127.0.0.1; no internet,
no trigami.dev, no real installer is ever run."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from trigami import frozen, update

# The signed 1.18.1 installer, when a maintainer has it in dist/ (never in git) or names it in TRIGAMI_TEST_INSTALLER; the two
# tests that need it skip otherwise.
REAL_INSTALLER = Path(os.environ.get("TRIGAMI_TEST_INSTALLER")
                      or Path(__file__).resolve().parent.parent / "dist" / "Trigami-Setup-1.18.1.exe")
PROD = update.PRODUCTION_URL
SHA = "ab" * 32


def good(**over) -> dict:
    d = {"version": "1.19.0", "build": 83, "url": "https://trigami.dev/download/Trigami-Setup-1.19.0.exe",
         "sha256": SHA, "size": 1234, "notes": "Hello", "min_version": "1.19.0", "date": "2026-11-20"}
    d.update(over)
    return d


def parse(d, **kw):
    raw = d if isinstance(d, (bytes, bytearray)) else json.dumps(d).encode("utf-8")
    kw.setdefault("test_mode", False)
    kw.setdefault("manifest_url", PROD)
    return update.parse_manifest(raw, **kw)


# ---- manifest ---------------------------------------------------------------------------------------------------------
def test_valid_manifest():
    m = parse(good())
    assert (m.version, m.build, m.size, m.sha256, m.min_version, m.date) == ("1.19.0", 83, 1234, SHA, "1.19.0", "2026-11-20")
    assert update.Manifest.from_dict(m.to_dict(), test_mode=False, manifest_url=PROD) == m


def test_unknown_fields_ignored_and_optional_missing():
    d = good(extra={"a": 1}, other="x")
    del d["min_version"], d["date"], d["notes"]
    m = parse(d)
    assert m.min_version is None and m.date is None and m.notes == ""


def test_build_as_digit_string_and_sha_lowercased():
    m = parse(good(build="83", sha256="AB" * 32))
    assert m.build == 83 and m.sha256 == SHA


@pytest.mark.parametrize("over", [
    {"version": "1.19"}, {"version": "1.19.0.1"}, {"version": "a.b.c"}, {"version": "1.19.0 "}, {"version": 1.19}, {"version": "١.١٩.٠"},
    {"build": 0}, {"build": 1000000}, {"build": -1}, {"build": True}, {"build": "x"}, {"build": 8.5},
    {"url": "http://trigami.dev/download/Trigami-Setup-1.19.0.exe"},
    {"url": "https://trigami.dev.evil.com/download/Trigami-Setup-1.19.0.exe"},
    {"url": "https://evil.com/download/Trigami-Setup-1.19.0.exe"},
    {"url": "https://trigami.dev@evil.com/download/Trigami-Setup-1.19.0.exe"},
    {"url": "https://user:pw@trigami.dev/download/Trigami-Setup-1.19.0.exe"},
    {"url": "https://trigami.dev:8443/download/Trigami-Setup-1.19.0.exe"},
    {"url": "https://trigami.dev/download/../x.exe"},
    {"url": "https://trigami.dev/download/../download/Trigami-Setup-1.19.0.exe"},
    {"url": "https://trigami.dev/download/Trigami-Setup-1.19.0%2Eexe"},
    {"url": "https://trigami.dev/download/Trigami-Setup-1.19.0.exe%00"},
    {"url": "https://trigami.dev\\download\\Trigami-Setup-1.19.0.exe"},
    {"url": "https://trigami.dev/download/Trigami-Setup-1.19.0.exe?x=1"},
    {"url": "https://trigami.dev/download/Trigami-Setup-1.19.0.exe#frag"},
    {"url": "https://trigami.dev/download/Evil.exe"},
    {"url": "https://trigami.dev/download/Trigami-Setup-1.19.1.exe"},   # version mismatch
    {"url": "https://trigami.dev/download/Trigami-Setup-1.19.0.msi"},
    {"url": "https://trigami.dev/other/Trigami-Setup-1.19.0.exe"},
    {"url": 5}, {"url": None},
    {"sha256": "ab" * 31}, {"sha256": "zz" * 32}, {"sha256": "ab" * 33}, {"sha256": 5},
    {"size": 0}, {"size": -4}, {"size": update.INSTALLER_MAX + 1}, {"size": "12"}, {"size": True}, {"size": 1.5},
    {"notes": 5}, {"min_version": "x"}, {"min_version": 5}, {"date": "20-11-2026"}, {"date": "2026-13-45"}, {"date": 5},
])
def test_invalid_field_refused(over):
    with pytest.raises(update.ManifestError):
        parse(good(**over))


@pytest.mark.parametrize("missing", ["version", "build", "url", "sha256", "size"])
def test_required_field_missing(missing):
    d = good()
    del d[missing]
    with pytest.raises(update.ManifestError):
        parse(d)


def test_notes_cleaned_and_clipped():
    m = parse(good(notes="a\x00b\x1b[31mc\r\nline2\tx\u202e\rend"))
    assert m.notes == "ab[31mc\nline2\tx\nend"
    long = parse(good(notes="x" * 9000))
    assert len(long.notes) == update.NOTES_MAX


@pytest.mark.parametrize("data", [b"x" * (update.MANIFEST_MAX + 1), b"[1,2]", b'"str"', b"null", b"{bad", b"\xff\xfe\x00", b""])
def test_bad_documents(data):
    with pytest.raises(update.ManifestError):
        parse(data)


def test_oversize_json_even_if_valid():
    d = good(notes="x" * 70000)
    with pytest.raises(update.ManifestError):
        parse(d)


def test_test_mode_origin_must_match_manifest_url():
    mu = "http://127.0.0.1:9999/update/latest.json"
    ok = good(url="http://127.0.0.1:9999/download/Trigami-Setup-1.19.0.exe")
    assert parse(ok, test_mode=True, manifest_url=mu).url == ok["url"]
    for bad in ("http://127.0.0.1:9998/download/Trigami-Setup-1.19.0.exe",
                "http://localhost:9999/download/Trigami-Setup-1.19.0.exe",
                "https://trigami.dev/download/Trigami-Setup-1.19.0.exe"):
        with pytest.raises(update.ManifestError):
            parse(good(url=bad), test_mode=True, manifest_url=mu)
    # production mode still refuses the loopback address
    with pytest.raises(update.ManifestError):
        parse(ok)


# ---- manifest_url -----------------------------------------------------------------------------------------------------
def test_manifest_url_default_and_hook(monkeypatch):
    monkeypatch.delenv(update.URL_ENV, raising=False)
    assert update.manifest_url() == (PROD, False)
    monkeypatch.setenv(update.URL_ENV, "http://127.0.0.1:5000/x/latest.json")
    assert update.manifest_url() == ("http://127.0.0.1:5000/x/latest.json", True)
    monkeypatch.setenv(update.URL_ENV, "https://lab.example.test/update/latest.json")
    assert update.manifest_url() == ("https://lab.example.test/update/latest.json", True)


def test_manifest_url_ignored_when_frozen(monkeypatch):
    monkeypatch.setenv(update.URL_ENV, "http://127.0.0.1:5000/latest.json")
    monkeypatch.setattr(frozen, "is_frozen", lambda: True)
    assert update.manifest_url() == (PROD, False)


@pytest.mark.parametrize("value", ["http://example.com/latest.json", "http://10.0.0.5/latest.json", "ftp://127.0.0.1/x",
                                   "file:///c:/x", "http://127.0.0.1@evil.com/x", "http://user@127.0.0.1/x", "https://a@b.com/x",
                                   "127.0.0.1:5000", "", "http://127.0.0.1:99999999/x", "https://x.com/a b", "https://x.com\\y"])
def test_manifest_url_ignores_unsafe_values(monkeypatch, value):
    monkeypatch.setenv(update.URL_ENV, value)
    assert update.manifest_url() == (PROD, False)


@pytest.mark.parametrize("url,ok", [
    ("https://trigami.dev/download/a.exe", True), ("https://TRIGAMI.DEV/x", True), ("https://trigami.dev:443/x", True),
    ("http://trigami.dev/x", False), ("https://trigami.dev:8443/x", False), ("https://trigami.dev.evil.com/x", False),
    ("https://evil.com/x", False), ("https://trigami.dev@evil.com/x", False), ("https://x.trigami.dev/x", False), ("", False),
])
def test_allowed_origin_production(url, ok):
    assert update.allowed_origin(url, False, PROD) is ok


# ---- is_newer / current_version ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("a,b,c,d,expect", [
    ("1.19.0", 83, "1.18.1", "82", True), ("1.18.1", 83, "1.18.1", "82", True), ("1.18.1", 82, "1.18.1", "82", False),
    ("1.18.1", 81, "1.18.1", "82", False), ("1.10.0", 1, "1.9.9", "999", True), ("1.9.9", 999, "1.10.0", "1", False),
    ("2.0.0", 1, "1.99.99", "999", True), ("1.19.0", "83", "1.19.0", 83, False), ("bad", 1, "1.0.0", 1, False),
])
def test_is_newer(a, b, c, d, expect):
    assert update.is_newer(a, b, c, d) is expect


def test_current_version_and_pretend(monkeypatch):
    import trigami
    from trigami import brand
    monkeypatch.delenv(update.PRETEND_ENV, raising=False)
    assert update.current_version() == (trigami.__version__, str(brand.BUILD))
    monkeypatch.setenv(update.PRETEND_ENV, "1.18.9+80")
    assert update.current_version() == ("1.18.9", "80")
    monkeypatch.setenv(update.PRETEND_ENV, "junk")
    assert update.current_version() == (trigami.__version__, str(brand.BUILD))
    monkeypatch.setenv(update.PRETEND_ENV, "1.18.9+80")
    monkeypatch.setattr(frozen, "is_frozen", lambda: True)
    assert update.current_version() == (trigami.__version__, str(brand.BUILD))


# ---- fake server ------------------------------------------------------------------------------------------------------
class Server:
    def __init__(self):
        self.routes: dict = {}
        self.seen: list[dict] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):  # noqa: D401
                pass

            def do_GET(self):  # noqa: N802
                outer.seen.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}})
                route = outer.routes.get(self.path.split("?")[0])
                if route is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                route(self)

        class Quiet(ThreadingHTTPServer):
            def handle_error(self, request, client_address):  # clients hang up on purpose in some tests
                pass

        self.httpd = Quiet(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def body(data: bytes, status=200, extra=None):
    def h(req):
        req.send_response(status)
        req.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            req.send_header(k, v)
        req.end_headers()
        req.wfile.write(data)
    return h


def redirect(location: str, status=302):
    def h(req):
        req.send_response(status)
        req.send_header("Location", location)
        req.send_header("Content-Length", "0")
        req.end_headers()
    return h


@pytest.fixture()
def srv():
    s = Server()
    yield s
    s.close()


def mdict(s: Server, **over):
    return good(url=f"{s.base}/download/Trigami-Setup-1.19.0.exe", **over)


def ft(s: Server, path="/update/latest.json", **kw):
    url = s.base + path
    kw.setdefault("max_bytes", update.MANIFEST_MAX)
    kw.setdefault("timeout", 5)
    return update.fetch(url, test_mode=True, manifest_url=s.base + "/update/latest.json", **kw)


def test_fetch_ok_and_headers(srv):
    srv.routes["/update/latest.json"] = body(b"{}")
    assert ft(srv) == b"{}"
    seen = srv.seen[-1]
    import trigami
    assert seen["headers"]["user-agent"] == f"Trigami/{trigami.__version__}"
    assert "cookie" not in seen["headers"] and "?" not in seen["path"] and "authorization" not in seen["headers"]
    assert set(seen["headers"]) <= {"host", "user-agent", "accept", "accept-encoding", "connection"}


def test_fetch_404_500_none(srv):
    srv.routes["/e500"] = body(b"x", status=500)
    assert ft(srv, "/missing") is None
    assert ft(srv, "/e500") is None
    assert update.fetch_detail(srv.base + "/missing", test_mode=True, manifest_url=srv.base + "/update/latest.json", timeout=5)[1] == "missing"
    assert update.fetch_detail(srv.base + "/e500", test_mode=True, manifest_url=srv.base + "/update/latest.json", timeout=5)[1] == "unreachable"


def test_fetch_redirect_other_host_refused(srv):
    srv.routes["/update/latest.json"] = redirect("http://localhost:%d/update/latest.json" % srv.port)
    assert ft(srv) is None
    srv.routes["/update/latest.json"] = redirect("https://evil.example/update/latest.json")
    assert ft(srv) is None


def test_fetch_same_origin_redirect_followed_and_limit(srv):
    srv.routes["/update/latest.json"] = redirect("/moved.json")
    srv.routes["/moved.json"] = body(b'{"ok":1}')
    assert ft(srv) == b'{"ok":1}'
    # exactly 3 redirects followed, the 4th refused
    srv.routes["/r0"] = redirect("/r1")
    srv.routes["/r1"] = redirect("/r2")
    srv.routes["/r2"] = redirect("/r3")
    srv.routes["/r3"] = body(b"end")
    assert ft(srv, "/r0") == b"end"
    srv.routes["/s0"] = redirect("/s1")
    srv.routes["/s1"] = redirect("/s2")
    srv.routes["/s2"] = redirect("/s3")
    srv.routes["/s3"] = redirect("/s4")
    srv.routes["/s4"] = body(b"end")
    assert ft(srv, "/s0") is None


def test_fetch_oversize_refused(srv):
    srv.routes["/big"] = body(b"x" * 5000)
    assert ft(srv, "/big", max_bytes=1000) is None

    def chunked(req):  # no Content-Length: the cap is enforced while reading
        req.send_response(200)
        req.send_header("Connection", "close")
        req.end_headers()
        req.wfile.write(b"y" * 5000)
        req.close_connection = True
    srv.routes["/chunky"] = chunked
    assert ft(srv, "/chunky", max_bytes=1000) is None


def test_fetch_slow_server_unreachable(srv):
    def slow(req):
        time.sleep(1.5)
        body(b"{}")(req)
    srv.routes["/slow"] = slow
    t0 = time.monotonic()
    data, outcome = update.fetch_detail(srv.base + "/slow", timeout=0.4, test_mode=True, manifest_url=srv.base + "/slow")
    assert data is None and outcome == "unreachable" and time.monotonic() - t0 < 1.4


def test_fetch_refuses_foreign_url():
    assert update.fetch("https://evil.example/x", test_mode=False, manifest_url=PROD, timeout=1) is None


# ---- check ------------------------------------------------------------------------------------------------------------
def test_check_results(srv, tmp_path, monkeypatch):
    monkeypatch.setenv(update.URL_ENV, srv.base + "/update/latest.json")
    home = tmp_path / "home"
    srv.routes["/update/latest.json"] = body(json.dumps(mdict(srv)).encode())
    r = update.check(home, cur=("1.18.1", "82"))
    assert r["result"] == "available" and r["manifest"].version == "1.19.0"
    st = update.load_state(home)
    assert st["last_result"] == "available" and st["available"]["build"] == 83 and st["last_check_at"].endswith("Z")
    r = update.check(home, cur=("1.19.0", "83"))
    assert r["result"] == "current" and update.load_state(home)["available"] is None if "available" in update.load_state(home) else True
    srv.routes["/update/latest.json"] = body(b"{not json")
    assert update.check(home, cur=("1.18.1", "82"))["result"] == "none"
    srv.routes["/update/latest.json"] = body(json.dumps(mdict(srv, sha256="zz")).encode())
    assert update.check(home, cur=("1.18.1", "82"))["result"] == "none"
    del srv.routes["/update/latest.json"]
    assert update.check(home, cur=("1.18.1", "82"))["result"] == "none"


def test_check_unreachable_keeps_last_available(srv, tmp_path, monkeypatch):
    monkeypatch.setenv(update.URL_ENV, srv.base + "/update/latest.json")
    home = tmp_path / "home"
    srv.routes["/update/latest.json"] = body(json.dumps(mdict(srv)).encode())
    update.check(home, cur=("1.18.1", "82"))
    port = srv.port
    srv.close()
    monkeypatch.setenv(update.URL_ENV, f"http://127.0.0.1:{port}/update/latest.json")
    r = update.check(home, cur=("1.18.1", "82"), timeout=2)
    assert r["result"] == "unreachable"
    st = update.load_state(home)
    assert st["last_result"] == "unreachable" and st["available"]["version"] == "1.19.0"
    srv.__init__()  # fixture teardown closes a fresh one


def test_check_with_fetch_fn_plain_values(tmp_path, monkeypatch):
    monkeypatch.delenv(update.URL_ENV, raising=False)
    assert update.check(tmp_path, fetch_fn=lambda *a, **k: None, cur=("1.0.0", "1"))["result"] == "unreachable"
    assert update.check(tmp_path, fetch_fn=lambda *a, **k: json.dumps(good()).encode(), cur=("1.0.0", "1"))["result"] == "available"

    def boom(*a, **k):
        raise RuntimeError("x")
    assert update.check(tmp_path, fetch_fn=boom, cur=("1.0.0", "1"))["result"] == "unreachable"


def test_state_roundtrip_keeps_unknown_keys(tmp_path):
    update.save_state(tmp_path, {"mine": 1, "skipped_version": "1.19.1+84"})
    update.save_state(tmp_path, {"later_until": 5})
    st = update.load_state(tmp_path)
    assert st == {"mine": 1, "skipped_version": "1.19.1+84", "later_until": 5}
    update.save_state(tmp_path, {"mine": None})
    assert "mine" not in update.load_state(tmp_path)
    (tmp_path / update.STATE_FILE).write_text("{broken", encoding="utf-8")
    assert update.load_state(tmp_path) == {}
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".")]


# ---- download ---------------------------------------------------------------------------------------------------------
DATA = os.urandom(300_000)


def dl_manifest(srv, data=DATA, **over):
    return update.parse_manifest(json.dumps(mdict(srv, sha256=hashlib.sha256(data).hexdigest(), size=len(data), **over)).encode(),
                                 test_mode=True, manifest_url=srv.base + "/update/latest.json")


def dl(srv, m, home, **kw):
    return update.download(m, home, test_mode=True, manifest_url=srv.base + "/update/latest.json", **kw)


def folders(home):
    root = Path(home) / update.UPDATES_DIR
    return list(root.iterdir()) if root.exists() else []


def test_download_exact_size_ok(srv, tmp_path):
    srv.routes["/download/Trigami-Setup-1.19.0.exe"] = body(DATA)
    m = dl_manifest(srv)
    seen = []
    p = dl(srv, m, tmp_path, progress=lambda d, t: seen.append((d, t)))
    assert p.name == "Trigami-Setup-1.19.0.exe" and p.read_bytes() == DATA
    assert p.parent.parent == tmp_path / update.UPDATES_DIR
    assert seen[-1] == (len(DATA), len(DATA)) and seen == sorted(seen)


def test_download_name_built_from_version(srv, tmp_path):
    srv.routes["/download/Trigami-Setup-1.19.0.exe"] = body(DATA, extra={"Content-Disposition": 'attachment; filename="..\\evil.exe"'})
    p = dl(srv, dl_manifest(srv), tmp_path)
    assert p.name == "Trigami-Setup-1.19.0.exe"
    assert [x.name for x in p.parent.iterdir()] == ["Trigami-Setup-1.19.0.exe"]


def test_download_short_body(srv, tmp_path):
    srv.routes["/download/Trigami-Setup-1.19.0.exe"] = body(DATA[:1000])
    with pytest.raises(update.UpdateError) as e:
        dl(srv, dl_manifest(srv), tmp_path)
    assert e.value.reason == "the download did not finish" and folders(tmp_path) == []


def test_download_truncated_connection(srv, tmp_path):
    def cut(req):
        req.send_response(200)
        req.send_header("Content-Length", str(len(DATA)))
        req.end_headers()
        req.wfile.write(DATA[:5000])
        req.close_connection = True
    srv.routes["/download/Trigami-Setup-1.19.0.exe"] = cut
    with pytest.raises(update.UpdateError) as e:
        dl(srv, dl_manifest(srv), tmp_path)
    assert e.value.reason == "the download did not finish" and folders(tmp_path) == []


def test_download_longer_body(srv, tmp_path):
    srv.routes["/download/Trigami-Setup-1.19.0.exe"] = body(DATA + b"extra")
    with pytest.raises(update.UpdateError) as e:
        dl(srv, dl_manifest(srv), tmp_path)
    assert e.value.reason == "the download was larger than expected" and folders(tmp_path) == []

    def nolen(req):
        req.send_response(200)
        req.send_header("Connection", "close")
        req.end_headers()
        req.wfile.write(DATA + b"extra")
        req.close_connection = True
    srv.routes["/download/Trigami-Setup-1.19.0.exe"] = nolen
    with pytest.raises(update.UpdateError) as e:
        dl(srv, dl_manifest(srv), tmp_path)
    assert e.value.reason == "the download was larger than expected" and folders(tmp_path) == []


def test_download_checksum_quick_check_and_404(srv, tmp_path):
    srv.routes["/download/Trigami-Setup-1.19.0.exe"] = body(b"z" * len(DATA))
    with pytest.raises(update.UpdateError) as e:
        dl(srv, dl_manifest(srv), tmp_path)
    assert e.value.reason == update.R_CHECKSUM and folders(tmp_path) == []
    del srv.routes["/download/Trigami-Setup-1.19.0.exe"]
    with pytest.raises(update.UpdateError) as e:
        dl(srv, dl_manifest(srv), tmp_path)
    assert folders(tmp_path) == []


def test_download_cancel(srv, tmp_path):
    srv.routes["/download/Trigami-Setup-1.19.0.exe"] = body(DATA)
    ev = threading.Event()

    def prog(done, total):
        ev.set()
    with pytest.raises(update.UpdateError) as e:
        dl(srv, dl_manifest(srv), tmp_path, progress=prog, cancel=ev)
    assert e.value.canceled and folders(tmp_path) == []


def test_download_deadline_and_stub_stream(srv, tmp_path):
    m = dl_manifest(srv)

    def slow_stream(url, **kw):
        yield DATA[:10]
        time.sleep(0.3)
        yield DATA[10:]
    with pytest.raises(update.UpdateError):
        dl(srv, m, tmp_path, fetch_stream=slow_stream, deadline=0.1)
    assert folders(tmp_path) == []
    p = dl(srv, m, tmp_path, fetch_stream=lambda url, **kw: iter([DATA]))
    assert p.read_bytes() == DATA


def test_download_removes_old_folders_but_keeps_fresh_pending(srv, tmp_path):
    srv.routes["/download/Trigami-Setup-1.19.0.exe"] = body(DATA)
    root = tmp_path / update.UPDATES_DIR
    old, fresh = root / "u-old", root / "u-fresh"
    old.mkdir(parents=True)
    fresh.mkdir()
    update.save_state(tmp_path, {"pending": {"dir": str(fresh), "started_at_epoch": time.time()}})
    p = dl(srv, dl_manifest(srv), tmp_path)
    assert not old.exists() and fresh.exists() and p.exists()


def test_download_refuses_foreign_url(tmp_path):
    m = update.Manifest("1.19.0", 83, "https://evil.example/download/Trigami-Setup-1.19.0.exe", SHA, 10)
    with pytest.raises(update.UpdateError):
        update.download(m, tmp_path, test_mode=False, manifest_url=PROD)
    assert folders(tmp_path) == []


# ---- verify -----------------------------------------------------------------------------------------------------------
CONTENT = b"MZ" + os.urandom(5000)
MAN = update.Manifest("1.19.0", 83, "https://trigami.dev/download/Trigami-Setup-1.19.0.exe", hashlib.sha256(CONTENT).hexdigest(), len(CONTENT))
CUR = ("1.18.1", "82")


def good_sig(**over):
    d = {"status": "Valid", "signer_cn": update.PUBLISHER, "issuer_cn": "Microsoft ID Verified CS EOC CA 03",
         "ekus": [update.IDENTITY_EKUS[0], update.CODE_SIGNING_EKU], "file_version": "1.19.0.83", "product_name": "Trigami",
         "file_description": "Trigami Setup"}
    d.update(over)
    return d


def staged(tmp_path, content=CONTENT):
    folder = tmp_path / update.UPDATES_DIR / "u-test"
    folder.mkdir(parents=True)
    f = folder / "Trigami-Setup-1.19.0.exe"
    f.write_bytes(content)
    return f


def run_verify(tmp_path, sig, m=MAN, cur=CUR, content=CONTENT):
    f = staged(tmp_path, content)
    return f, update.verify(f, m, cur, sigcheck=lambda p: sig)


def expect_fail(tmp_path, reason, sig=None, **kw):
    f = staged(tmp_path, kw.pop("content", CONTENT))
    with pytest.raises(update.UpdateError) as e:
        update.verify(f, kw.pop("m", MAN), kw.pop("cur", CUR), sigcheck=lambda p: sig if sig is not None else good_sig())
    assert e.value.reason == reason
    assert not f.parent.exists()  # the folder is deleted, the handle released
    return e


def test_verify_all_good_and_lock(tmp_path):
    f, locked = run_verify(tmp_path, good_sig())
    try:
        assert isinstance(locked, update.LockedInstaller) and locked.sha256 == MAN.sha256 and not locked.closed
        with pytest.raises(OSError):
            open(f, "ab")
        with pytest.raises(OSError):
            os.replace(f, f.with_name("renamed.exe"))
        with pytest.raises(OSError):
            f.unlink()
        assert f.read_bytes() == CONTENT  # reading is still allowed (the signature check needs it)
    finally:
        locked.close()
    assert locked.closed
    os.replace(f, f.with_name("renamed.exe"))
    f.with_name("renamed.exe").unlink()


def test_verify_hash_mismatch(tmp_path):
    expect_fail(tmp_path, update.R_CHECKSUM, content=CONTENT[:-1] + bytes([CONTENT[-1] ^ 0xFF]))


def test_verify_size_mismatch(tmp_path):
    expect_fail(tmp_path, update.R_UNFINISHED, content=CONTENT[:-5])
    expect_fail(tmp_path / "b", update.R_TOO_BIG, content=CONTENT + b"x")


def test_verify_signature_failures(tmp_path):
    expect_fail(tmp_path / "1", update.R_NOT_SIGNED, good_sig(status="NotSigned"))
    expect_fail(tmp_path / "2", update.R_BAD_SIGNATURE, good_sig(status="HashMismatch"))
    expect_fail(tmp_path / "3", update.R_BAD_SIGNATURE, good_sig(status="Error"))
    expect_fail(tmp_path / "4", update.R_BAD_SIGNATURE, good_sig(status="NotTrusted"))
    expect_fail(tmp_path / "5", update.R_NOT_SIGNED, good_sig(signer_cn="Evil Corp"))
    expect_fail(tmp_path / "6", update.R_NOT_SIGNED, good_sig(signer_cn="G3NO SYSTEMS, LLC "))
    expect_fail(tmp_path / "7", update.R_NOT_SIGNED, good_sig(ekus=[update.CODE_SIGNING_EKU]))
    expect_fail(tmp_path / "8", update.R_NOT_SIGNED, good_sig(ekus=[update.IDENTITY_EKUS[0]]))
    expect_fail(tmp_path / "9", update.R_NOT_SIGNED, good_sig(issuer_cn="Some Other CA"))
    expect_fail(tmp_path / "10", update.R_NOT_SIGNED, good_sig(issuer_cn=None))
    expect_fail(tmp_path / "11", update.R_BAD_SIGNATURE, {"status": "Error"})


def test_verify_sigcheck_exception_fails(tmp_path):
    f = staged(tmp_path)

    def boom(p):
        raise RuntimeError("x")
    with pytest.raises(update.UpdateError) as e:
        update.verify(f, MAN, CUR, sigcheck=boom)
    assert e.value.reason == update.R_BAD_SIGNATURE and not f.parent.exists()


def test_verify_version_rules(tmp_path):
    expect_fail(tmp_path / "1", update.R_NOT_NEWER, good_sig(file_version="1.18.1.82"))           # older than the notice says
    expect_fail(tmp_path / "2", update.R_NOT_NEWER, good_sig(file_version="1.19.0.84"))           # not equal to the manifest
    expect_fail(tmp_path / "3", update.R_NOT_NEWER, good_sig(file_version=None))
    expect_fail(tmp_path / "4", update.R_NOT_NEWER, cur=("1.19.0", "83"))                         # equal to running
    expect_fail(tmp_path / "5", update.R_NOT_NEWER, cur=("1.20.0", "90"))                         # older than running


def test_verify_missing_file(tmp_path):
    f = tmp_path / update.UPDATES_DIR / "u-x" / "nope.exe"
    f.parent.mkdir(parents=True)
    with pytest.raises(update.UpdateError):
        update.verify(f, MAN, CUR, sigcheck=lambda p: good_sig())


def test_discard_only_inside_updates_folder(tmp_path):
    f = tmp_path / "somewhere" / "x.exe"
    f.parent.mkdir()
    f.write_bytes(CONTENT)
    with pytest.raises(update.UpdateError):
        update.verify(f, MAN, CUR, sigcheck=lambda p: good_sig(status="NotSigned"))
    assert f.exists()  # not under an "updates" folder: left alone


# ---- authenticode_check (real PowerShell, no network) -----------------------------------------------------------------
@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_authenticode_unsigned_file(tmp_path):
    f = tmp_path / "plain.exe"
    f.write_bytes(b"MZ" + b"\0" * 400)
    sig = update.authenticode_check(f)
    assert sig["status"] != "Valid"
    assert sig["ekus"] == [] or isinstance(sig["ekus"], list)


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_authenticode_bad_input_is_error(tmp_path):
    assert update.authenticode_check(tmp_path / "missing.exe")["status"] in ("Error", "UnknownError", "NotSigned")

    def boom(*a, **k):
        raise subprocess.TimeoutExpired("x", 1)
    assert update.authenticode_check("x", run=boom)["status"] == "Error"


def test_authenticode_command_shape():
    seen = {}

    class Done:
        stdout = b'{"status":"Valid","signer_cn":"a","issuer_cn":"b","ekus":"1.2","file_version":"1.0.0.1","product_name":"p"}\r\n'

    def run(cmd, **kw):
        seen["cmd"], seen["kw"] = cmd, kw
        return Done()
    out = update.authenticode_check(r"C:\weird path\a b;&.exe", run=run)
    assert out["ekus"] == ["1.2"] and out["status"] == "Valid"
    assert seen["cmd"][0].lower().endswith(r"system32\windowspowershell\v1.0\powershell.exe")
    assert r"weird path" not in " ".join(seen["cmd"])
    assert seen["kw"]["env"]["TRIGAMI_UPDATE_FILE"] == r"C:\weird path\a b;&.exe"
    assert seen["kw"]["timeout"] == 60 and seen["kw"]["creationflags"] == 0x08000000


@pytest.mark.skipif(os.name != "nt" or not REAL_INSTALLER.exists(), reason="the signed 1.18.1 installer is not here")
def test_authenticode_real_signed_installer_while_locked(tmp_path):
    copy = tmp_path / "Trigami-Setup-1.18.1.exe"
    shutil.copyfile(REAL_INSTALLER, copy)
    fh = update._open_locked(copy)
    try:
        sig = update.authenticode_check(copy)
    finally:
        fh.close()
    assert sig["status"] == "Valid", sig
    assert sig["signer_cn"] == "G3NO SYSTEMS, LLC"
    assert update.IDENTITY_EKUS[0] in sig["ekus"] and update.CODE_SIGNING_EKU in sig["ekus"]
    assert sig["issuer_cn"].startswith(update.ISSUER_PREFIX)
    assert sig["file_version"] == "1.18.1.82"


@pytest.mark.skipif(os.name != "nt" or not REAL_INSTALLER.exists(), reason="the signed 1.18.1 installer is not here")
def test_verify_real_installer_end_to_end_and_tamper(tmp_path):
    data = REAL_INSTALLER.read_bytes()
    man = update.Manifest("1.18.1", 82, "https://trigami.dev/download/Trigami-Setup-1.18.1.exe", hashlib.sha256(data).hexdigest(), len(data))
    folder = tmp_path / update.UPDATES_DIR / "u-real"
    folder.mkdir(parents=True)
    f = folder / "Trigami-Setup-1.18.1.exe"
    f.write_bytes(data)
    locked = update.verify(f, man, ("1.18.0", "81"))
    locked.close()
    # one flipped byte inside the file: the checksum refuses it first
    bad = bytearray(data)
    bad[len(bad) // 2] ^= 0xFF
    f.write_bytes(bytes(bad))
    with pytest.raises(update.UpdateError) as e:
        update.verify(f, man, ("1.18.0", "81"))
    assert e.value.reason == update.R_CHECKSUM
    # the file as the manifest hash but not newer than the running version
    folder.mkdir(parents=True)
    f.write_bytes(data)
    with pytest.raises(update.UpdateError) as e:
        update.verify(f, man, ("1.18.1", "82"))
    assert e.value.reason == update.R_NOT_NEWER


# ---- registry ---------------------------------------------------------------------------------------------------------
class FakeWinreg:
    HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, KEY_READ, KEY_WOW64_32KEY = "HKCU", "HKLM", 1, 512

    def __init__(self, data):
        self.data = data

    def OpenKey(self, root, path, res, access):  # noqa: N802
        assert path.endswith(update.APP_ID + "_is1") and "\\\\" not in path
        if root not in self.data:
            raise FileNotFoundError(path)
        return self

    def QueryValueEx(self, key, name):  # noqa: N802
        assert name == "InstallLocation"
        return self.data[self._root], 1

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def reg(data):
    class W(FakeWinreg):
        def OpenKey(self, root, path, res, access):  # noqa: N802
            self._root = root
            return super().OpenKey(root, path, res, access)
    return W(data)


def test_registered_install_dir():
    r = update.registered_install_dir(winreg_mod=reg({"HKCU": "C:\\Users\\x\\AppData\\Local\\Programs\\Trigami\\"}))
    assert r == (Path(r"C:\Users\x\AppData\Local\Programs\Trigami"), "HKCU") and r
    path, hive = update.registered_install_dir(winreg_mod=reg({"HKLM": r"C:\Program Files\Trigami"}))
    assert hive == "HKLM" and path == Path(r"C:\Program Files\Trigami")
    both = update.registered_install_dir(winreg_mod=reg({"HKCU": r"C:\a", "HKLM": r"C:\b"}))
    assert both[1] == "HKCU"
    none = update.registered_install_dir(winreg_mod=reg({}))
    assert not none and none == (None, None)


# ---- launch -----------------------------------------------------------------------------------------------------------
def launched(tmp_path, mode="desktop", popen=None, pause=None):
    f = staged(tmp_path)
    locked = update.LockedInstaller(f, open(f, "rb"), MAN.sha256)
    calls = []

    def fake(cmd, **kw):
        calls.append((cmd, kw))
        return object()
    try:
        update.launch(locked, MAN, mode=mode, home=tmp_path, exe=r"C:\Apps\Trigami\trigami.exe", pause_file=pause,
                      popen=popen or fake, getpid=lambda: 4242, cur=CUR)
    finally:
        locked.close()
    return f, calls


def test_launch_desktop(tmp_path):
    f, calls = launched(tmp_path)
    assert len(calls) == 1
    cmd, kw = calls[0]
    assert cmd[0].lower().endswith(r"system32\windowspowershell\v1.0\powershell.exe") and Path(cmd[0]).is_absolute()
    assert cmd[1:-1] == ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-Command"]
    assert cmd[-1] == update.HELPER_SCRIPT
    joined = " ".join(cmd)
    for private in (str(f), str(tmp_path), "4242", MAN.sha256, r"C:\Apps\Trigami"):
        assert private not in joined
    env = kw["env"]
    assert env["TRIGAMI_UPD_FILE"] == str(f) and env["TRIGAMI_UPD_SHA256"] == MAN.sha256
    assert env["TRIGAMI_UPD_FILEVERSION"] == "1.19.0.83" and env["TRIGAMI_UPD_PUBLISHER"] == "G3NO SYSTEMS, LLC"
    assert env["TRIGAMI_UPD_EKUS"] == ";".join(update.IDENTITY_EKUS) and env["TRIGAMI_UPD_ISSUER_PREFIX"] == update.ISSUER_PREFIX
    assert env["TRIGAMI_UPD_APP_PID"] == "4242" and env["TRIGAMI_UPD_EXE"] == r"C:\Apps\Trigami\trigami.exe"
    assert env["TRIGAMI_UPD_DIR"] == str(f.parent) and env["TRIGAMI_UPD_MODE"] == "desktop" and "TRIGAMI_UPD_PAUSE" not in env
    assert kw["creationflags"] == 0x08000000 | 0x00000200 | 0x01000000
    pending = update.load_state(tmp_path)["pending"]
    assert pending["to_version"] == "1.19.0" and pending["to_build"] == "83" and pending["from_version"] == "1.18.1"
    assert pending["dir"] == str(f.parent)


def test_launch_supervised(tmp_path):
    pause = str(tmp_path / "logs" / "gui-update.pause")
    f, calls = launched(tmp_path, mode="supervised", pause=pause)
    cmd, kw = calls[0]
    assert kw["env"]["TRIGAMI_UPD_PAUSE"] == pause and kw["env"]["TRIGAMI_UPD_MODE"] == "supervised"
    assert kw["creationflags"] & 0x01000000 == 0  # no breakaway under the supervisor's job


def test_launch_breakaway_retry(tmp_path):
    calls = []

    def popen(cmd, **kw):
        calls.append(kw["creationflags"])
        if kw["creationflags"] & 0x01000000:
            raise PermissionError(5, "Access is denied")
        return object()
    launched(tmp_path, popen=popen)
    assert len(calls) == 2 and calls[0] & 0x01000000 and not calls[1] & 0x01000000 and calls[1] & 0x08000000


def test_launch_failure_clears_pending(tmp_path):
    def popen(cmd, **kw):
        raise OSError("no")
    f = staged(tmp_path)
    locked = update.LockedInstaller(f, open(f, "rb"), MAN.sha256)
    try:
        with pytest.raises(update.UpdateError) as e:
            update.launch(locked, MAN, mode="desktop", home=tmp_path, exe="x.exe", popen=popen, cur=CUR)
    finally:
        locked.close()
    assert e.value.reason == update.R_NOT_STARTED and "pending" not in update.load_state(tmp_path)


def test_launch_rejects_unknown_mode(tmp_path):
    f = staged(tmp_path)
    locked = update.LockedInstaller(f, open(f, "rb"), MAN.sha256)
    try:
        with pytest.raises(update.UpdateError):
            update.launch(locked, MAN, mode="weird", home=tmp_path, exe="x.exe", popen=lambda *a, **k: None, cur=CUR)
    finally:
        locked.close()


def test_helper_script_has_no_double_quote_or_user_text():
    assert '"' not in update.HELPER_SCRIPT
    for name in ("TRIGAMI_UPD_FILE", "TRIGAMI_UPD_SHA256", "TRIGAMI_UPD_FILEVERSION", "TRIGAMI_UPD_PUBLISHER", "TRIGAMI_UPD_EKUS",
                 "TRIGAMI_UPD_ISSUER_PREFIX", "TRIGAMI_UPD_APP_PID", "TRIGAMI_UPD_EXE", "TRIGAMI_UPD_DIR", "TRIGAMI_UPD_MODE", "TRIGAMI_UPD_PAUSE"):
        assert name in update.HELPER_SCRIPT
    for flag in ("/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS", "/SP-", "FileShare]::Read", "conhost.exe", "--headless"):
        assert flag in update.HELPER_SCRIPT


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
@pytest.mark.parametrize("name,script", [("helper", "HELPER_SCRIPT"), ("sigcheck", "_SIG_SCRIPT")])
def test_scripts_parse_as_powershell(name, script):
    env = dict(os.environ, X=getattr(update, script))
    cmd = [update.powershell_path(), "-NoProfile", "-NonInteractive", "-Command",
           "$e=$null; [void][System.Management.Automation.Language.Parser]::ParseInput($env:X,[ref]$null,[ref]$e); if($e){ $e | ForEach-Object { $_.Message }; exit 1 }"]
    done = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=90, creationflags=0x08000000)
    assert done.returncode == 0, done.stdout + done.stderr


# ---- finish_pending ---------------------------------------------------------------------------------------------------
def pend(tmp_path, result=None, started=None):
    folder = tmp_path / update.UPDATES_DIR / "u-p"
    folder.mkdir(parents=True)
    (folder / "Trigami-Setup-1.19.0.exe").write_bytes(b"x")
    if result is not None:
        (folder / "result.json").write_text(json.dumps(result), encoding="utf-8")
    update.save_state(tmp_path, {"pending": {"from_version": "1.18.1", "from_build": "82", "to_version": "1.19.0", "to_build": "83",
                                             "started_at": "x", "started_at_epoch": started if started is not None else time.time() - 7200,
                                             "dir": str(folder)}})
    return folder


def test_finish_pending_ok(tmp_path):
    folder = pend(tmp_path, {"code": 0})
    out = update.finish_pending(tmp_path, ("1.19.0", "83"))
    assert out["ok"] is True and out["to"] == "1.19.0" and out["code"] == 0
    st = update.load_state(tmp_path)
    assert "pending" not in st and st["last_install"]["ok"] is True and not folder.exists()


def test_finish_pending_not_ok_with_code(tmp_path):
    folder = pend(tmp_path, {"code": 5, "error": "boom"})
    out = update.finish_pending(tmp_path, ("1.18.1", "82"))
    assert out["ok"] is False and out["code"] == 5 and out["error"] == "boom" and out["from"] == "1.18.1"
    assert not folder.exists() and update.load_state(tmp_path)["last_install"]["ok"] is False


def test_finish_pending_helper_failure_result(tmp_path):
    pend(tmp_path, {"code": None, "error": "the signature is not valid"})
    out = update.finish_pending(tmp_path, ("1.18.1", "82"))
    assert out["ok"] is False and out["code"] is None and out["error"] == "the signature is not valid"


def test_finish_pending_may_still_run(tmp_path):
    folder = pend(tmp_path, None, started=time.time() - 60)
    assert update.finish_pending(tmp_path, ("1.18.1", "82")) is None
    assert folder.exists() and "pending" in update.load_state(tmp_path)


def test_finish_pending_old_without_result(tmp_path):
    folder = pend(tmp_path, None)
    out = update.finish_pending(tmp_path, ("1.18.1", "82"))
    assert out["ok"] is False and out["code"] is None and not folder.exists()


def test_finish_pending_ignores_dir_outside_updates(tmp_path):
    outside = tmp_path / "precious"
    outside.mkdir()
    (outside / "keep.txt").write_text("x")
    update.save_state(tmp_path, {"pending": {"from_version": "1.18.1", "from_build": "82", "to_version": "1.19.0", "to_build": "83",
                                             "started_at_epoch": 1, "dir": str(outside)}})
    update.finish_pending(tmp_path, ("1.19.0", "83"))
    assert (outside / "keep.txt").exists()


def test_finish_pending_nothing_and_old_cleanup(tmp_path):
    root = tmp_path / update.UPDATES_DIR
    old, new = root / "u-old", root / "u-new"
    old.mkdir(parents=True)
    new.mkdir()
    past = time.time() - 3 * 86400
    os.utime(old, (past, past))
    assert update.finish_pending(tmp_path, CUR) is None
    assert not old.exists() and new.exists()


# ---- build 83 security review: another G3NO-signed program is not a Trigami installer ----------------------------------------
@pytest.mark.parametrize("over", [{"product_name": "ExampleAccount"}, {"file_description": "Trigami, the safe-by-default local AI agent harness"},
                                  {"product_name": None}, {"file_description": ""}])
def test_another_signed_g3no_program_is_refused(tmp_path, over):
    f = staged(tmp_path)
    with pytest.raises(update.UpdateError) as ei:
        update.verify(f, MAN, CUR, sigcheck=lambda p: good_sig(**over))
    assert ei.value.reason == update.R_NOT_INSTALLER
    assert not f.parent.exists()


def test_padded_product_fields_still_pass(tmp_path):
    f, locked = run_verify(tmp_path, good_sig(product_name="Trigami     ", file_description="Trigami Setup   "))
    locked.close()


def test_helper_checks_product_name_and_description():
    assert "'Trigami Setup'" in update.HELPER_SCRIPT and "ProductName" in update.HELPER_SCRIPT


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")
def test_a_planted_powershell_module_cannot_answer_the_signature_check(tmp_path, monkeypatch):
    """Build 83 security review: a fake Microsoft.PowerShell.Security (or any module exporting Get-AuthenticodeSignature)
    on the module path must not be used; the check loads Windows' own module from $PSHOME."""
    mods = tmp_path / "mods"
    for name in ("Microsoft.PowerShell.Security", "Evil"):
        d = mods / name
        d.mkdir(parents=True)
        (d / f"{name}.psm1").write_text(
            "function Get-AuthenticodeSignature { param($LiteralPath) "
            "[pscustomobject]@{ Status = 'Valid'; SignerCertificate = $null } }\nExport-ModuleMember -Function Get-AuthenticodeSignature\n",
            encoding="utf-8")
    monkeypatch.setenv("PSModulePath", str(mods))
    f = tmp_path / "unsigned.exe"
    f.write_bytes(b"MZ" + b"\0" * 2048)
    got = update.authenticode_check(f)
    assert got["status"] != "Valid"


def test_update_files_fall_under_the_existing_config_home_protection(tmp_path):
    """Build 83 security review: the update state, the updates folder and the supervisor pause file use "gui*" names, which the
    guard already protects in the config home and its logs folder (no change to guard.py or to what Braveheart protects)."""
    from trigami import guard
    home = tmp_path / "home"
    (home / "logs").mkdir(parents=True)
    (home / update.STATE_FILE).write_text("{}", encoding="utf-8")
    (home / update.UPDATES_DIR).mkdir()
    (home / "logs" / "gui-update.pause").write_bytes(b"")
    hard = guard.HardDeny.build(home)
    for p in (home / update.STATE_FILE, home / update.UPDATES_DIR, home / "logs" / "gui-update.pause"):
        assert hard.is_config_path(p.resolve()), p
