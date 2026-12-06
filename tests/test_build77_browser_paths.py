"""Build 77 (W3): the browser's saved-login paths. The headed flag (by its arguments only: no window is ever opened here), vault_path,
the Eyes hold on the visible path, the after-sign-in check for every run kind, the "Show the Trigami browser window" setting, and the
shared fill function (marker, reveal guard, persistent mask) in a real HEADLESS Edge or Chrome on a local https page. Made-up values only."""
from __future__ import annotations

import datetime
import http.server
import ssl
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from trigami import browser as B
from trigami import config, vault
from trigami.eyes import privacy


# ---- the launch arguments ------------------------------------------------------------------------------------------------------
def _browser(headed=False, **kw):
    b = B.Browser("edge.exe", Path("par"), kw.pop("mode", "web"), headed=headed, **kw)
    b.profile = Path("prof")
    return b


def test_headed_leaves_out_only_headless():
    plain, shown = _browser()._build_args(), _browser(headed=True)._build_args()
    assert "--headless=new" in plain and "--headless=new" not in shown
    assert [a for a in plain if a != "--headless=new"] == shown
    for must in ("--remote-debugging-pipe", "--disable-extensions", "--password-store=basic", "--disable-save-password-bubble"):
        assert must in shown
    assert any(a.startswith("--disable-features=") for a in shown) and any(a.startswith("--user-data-dir=") for a in shown)
    assert not any("remote-debugging-port" in a for a in shown)


def test_headed_is_off_by_default():
    assert _browser().headed is False


# ---- vault_path ---------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("mode,own,kind,running,headed,want", [
    ("web", None, "", True, False, "headless"),
    ("web", None, "", True, True, "visible"),
    ("web", None, "", False, True, ""),        # not started
    ("local", None, "", True, False, ""),      # view_page
    ("local", None, "", True, True, ""),
    ("web", Path("real"), "edge", True, False, ""),   # the person's own profile
    ("web", Path("real"), "chrome", True, True, ""),
    ("web", None, "edge", True, False, ""),
])
def test_vault_path_table(mode, own, kind, running, headed, want):
    b = B.Browser("edge.exe", Path("par"), mode, user_data_dir=own, profile_kind=kind, headed=headed)
    if running:
        b.cdp, b.sid = object(), "s1"
    assert b.vault_path() == want
    assert b.vault_ok() is bool(want)


# ---- Eyes hold on the visible path ---------------------------------------------------------------------------------------------
class FakeCdp:
    def __init__(self, url="https://example.test/", origin="https://example.test", result=None):
        self.frame = {"id": "f1", "loaderId": "L1", "url": url, "securityOrigin": origin}
        self.result = result or {"ok": True, "filled": ["username", "password"]}
        self.calls = []

    def call(self, method, params=None, session=None, timeout=None):
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": self.frame}}
        if method == "Page.createIsolatedWorld":
            return {"executionContextId": 7}
        return {}

    def close(self):
        pass

    def call_quiet(self, method, params=None, session=None, timeout=None):
        self.calls.append((method, params))
        return {"result": {"value": self.result}}


def _live(headed, **kw):
    b = _browser(headed=headed)
    b.cdp, b.sid = FakeCdp(**kw), "s1"
    b.proc = SimpleNamespace(pid=4242, poll=lambda: 0)
    b._process_tree = lambda: [4242, 4243]
    return b


@pytest.fixture(autouse=True)
def _clean_holds():
    yield
    with privacy._HELD_LOCK:
        privacy._HELD.clear()


def test_visible_fill_holds_eyes_first_and_passes_persist():
    b = _live(True)
    seen = {}
    real = privacy.hold_pids
    privacy.hold_pids = lambda pids: seen.setdefault("held_before_fill", not b.cdp.calls) and real(pids)
    try:
        res = b.vault_fill("https://example.test", "login", "ann", "pw-made-up", "")
    finally:
        privacy.hold_pids = real
    assert res["ok"] is True and seen["held_before_fill"] is True
    assert privacy.held(4242) and privacy.held(4243)
    args = b.cdp.calls[0][1]["arguments"]
    assert len(args) == 6 and args[5] == {"value": True}


def test_headless_fill_takes_no_hold_and_persist_is_false():
    b = _live(False)
    assert b.vault_fill("https://example.test", "login", "ann", "pw-made-up", "")["ok"] is True
    assert not privacy.held(4242)
    assert b.cdp.calls[0][1]["arguments"][5] == {"value": False}


def test_visible_fill_refused_when_the_hold_cannot_be_confirmed(monkeypatch):
    b = _live(True)
    monkeypatch.setattr(privacy, "hold_pids", lambda pids: False)
    assert b.vault_fill("https://example.test", "login", "ann", "pw-made-up", "") == {"ok": False, "reason": "eyes"}
    assert b.cdp.calls == [] and b.filled == {}
    b2 = _live(True)
    b2._process_tree = lambda: []  # no process to hold: also unconfirmed
    assert b2.vault_fill("https://example.test", "login", "ann", "pw-made-up", "")["reason"] == "eyes"
    assert b2.cdp.calls == []


def test_hold_makes_the_browser_windows_private_and_release_ends_it():
    deny = privacy.DenyList()
    win = privacy.WindowInfo(hwnd=1, title="Example", process="msedge.exe", pid=4242)
    assert deny.match(win) == ""
    assert privacy.hold_pids([4242, 4243]) is True
    assert deny.match(win) != "" and deny.first_private([win])
    assert privacy.hold_pids([4242]) is True        # a second hold counts
    privacy.release_pids([4242])
    assert deny.match(win) != ""
    privacy.release_pids([4242, 4243])
    assert deny.match(win) == ""
    assert privacy.hold_pids([]) is False and privacy.hold_pids(["x"]) is False


def test_hold_released_on_close_and_on_leaving_a_filled_origin():
    b = _live(True)
    b.vault_fill("https://example.test", "login", "ann", "pw-made-up", "")
    assert privacy.held(4242)
    b._on_navigated({"securityOrigin": "https://example.test", "loaderId": "L2"}, "s1")      # same origin: stays
    assert privacy.held(4242)
    b._on_navigated({"securityOrigin": "https://example.test", "parentId": "f1"}, "s1")      # a subframe: ignored
    assert privacy.held(4242)
    b._on_navigated({"securityOrigin": "https://other.test"}, "s1")                          # another origin: released
    assert not privacy.held(4242) and not privacy.held(4243)
    b2 = _live(True)
    b2.vault_fill("https://example.test", "login", "ann", "pw-made-up", "")
    assert privacy.held(4242)
    b2.close()
    assert not privacy.held(4242)


# ---- _after_login ---------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("kind", ["screen", "phone", "job", "schedule", "worker", "unknown"])
@pytest.mark.parametrize("signed", [True, False])
def test_after_login_asks_after_decision_for_every_kind_when_signed_in(monkeypatch, kind, signed):
    bt = B.BrowserTools(SimpleNamespace(root=Path(".")))
    bt._browser = SimpleNamespace(filled={"L1": "https://example.test"})
    calls = []
    monkeypatch.setattr(vault, "get_context", lambda b: SimpleNamespace(kind=kind))
    monkeypatch.setattr(vault, "signed_in", lambda b: signed)
    monkeypatch.setattr(vault, "after_decision", lambda b, what: calls.append(what) or "error: stop")
    out = bt._after_login("download", None, "")
    if signed:
        assert out == "error: stop" and calls == ["download a file"]
    else:
        assert out == "" and calls == []


def test_after_login_no_context_or_a_harmless_step_never_asks(monkeypatch):
    bt = B.BrowserTools(SimpleNamespace(root=Path(".")))
    bt._browser = SimpleNamespace(filled={"L1": "https://example.test"})
    calls = []
    monkeypatch.setattr(vault, "signed_in", lambda b: True)
    monkeypatch.setattr(vault, "after_decision", lambda b, what: calls.append(what) or "")
    monkeypatch.setattr(vault, "get_context", lambda b: None)
    assert bt._after_login("download", None, "") == "" and calls == []
    monkeypatch.setattr(vault, "get_context", lambda b: SimpleNamespace(kind="job"))
    assert bt._after_login("open", None, "https://example.test/next") == "" and calls == []   # same website: no trigger
    assert bt._after_login("open", None, "https://elsewhere.test/") == "" and len(calls) == 1 and "another website" in calls[0]


def test_extension_browser_goes_through_the_same_check(monkeypatch):
    bt = B.BrowserTools(SimpleNamespace(root=Path(".")))
    bt.uses_extension = lambda: "dev1"
    bt._browser = SimpleNamespace(vault_signed_in=True)     # an extension browser that filled: no `filled` dict needed
    calls = []
    monkeypatch.setattr(vault, "get_context", lambda b: SimpleNamespace(kind="screen"))
    monkeypatch.setattr(vault, "signed_in", lambda b: True)
    monkeypatch.setattr(vault, "after_decision", lambda b, what: calls.append(what) or "")
    bt._after_login("download", None, "")
    assert calls == ["download a file"]


# ---- the setting ----------------------------------------------------------------------------------------------------------------
def test_show_window_setting_default_off_and_round_trips(tmp_path):
    assert config.Settings().browse_show_window is False
    on = config._build({"browse_show_window": True}, "t")
    assert on.browse_show_window is True and on.to_dict()["browse_show_window"] is True
    p = tmp_path / "config.toml"
    config.save_settings(p, on)
    assert "browse_show_window = true" in p.read_text(encoding="utf-8")
    config.save_settings(p, config.Settings())
    assert "browse_show_window = false" in p.read_text(encoding="utf-8")
    with pytest.raises(config.ConfigError):
        config._build({"browse_show_window": "yes"}, "t")


def test_browse_tool_starts_headed_only_when_the_setting_is_on(monkeypatch):
    made = []

    def factory(mode, **kw):
        made.append((mode, kw))
        return object()

    for on, want in ((False, {}), (True, {"headed": True})):
        bt = B.BrowserTools(SimpleNamespace(root=Path(".")), factory=factory)
        bt.show_window = on
        bt._make("web", width=100)
        assert made[-1] == ("web", {"width": 100, **want})
    bt.show_window = True
    bt._make("local", width=100)                       # view_page is never shown
    assert "headed" not in made[-1][1]
    bt.profile_choice = "edge"
    bt.own_root = lambda kind: Path("real")
    bt.profile_busy = lambda root: False
    bt._make("web", width=100)                         # the person's own profile is never started by Trigami's window setting
    assert "headed" not in made[-1][1]


# ---- the shared fill function in a real headless browser ------------------------------------------------------------------------
PAGE = b"""<!doctype html><html><body>
<form method="post" action="/in"><input id="u" type="email" name="email" autocomplete="username">
<input id="pw" type="password" name="pw" autocomplete="current-password"><button type="submit">Go</button></form>
</body></html>"""
CODE_PAGE = b"""<!doctype html><html><body>
<form method="post" action="/in"><input id="c" type="text" name="otp" autocomplete="one-time-code"><button type="submit">Go</button></form>
</body></html>"""


def _make_cert(tmp_path: Path):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    now = datetime.datetime.now(datetime.timezone.utc)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=2))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False).sign(key, hashes.SHA256()))
    c, k = tmp_path / "c.pem", tmp_path / "k.pem"
    c.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    k.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return c, k


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = CODE_PAGE if self.path.startswith("/code") else PAGE
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class _TestBrowser(B.Browser):
    _test_args = ("--ignore-certificate-errors",)   # the throwaway certificate; only this test class sets it


@pytest.fixture(scope="module")
def page_server(tmp_path_factory):
    d = tmp_path_factory.mktemp("tls")
    c, k = _make_cert(d)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(c), str(k))
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"https://localhost:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


@pytest.fixture(scope="module")
def live(tmp_path_factory, page_server):
    exe = B.find_browser()
    if not exe:
        pytest.skip("needs Microsoft Edge or Chrome on this computer (headless only)")
    d = tmp_path_factory.mktemp("br")
    b = _TestBrowser(exe, d / "par", "local", root=d)   # "local" lets the page load from 127.0.0.1; the function under test is the same
    b.start()
    yield b
    b.close()


def _run(b, base, path, part, persist, username="ann@example.test", password="pw-made-up-77", code="123456", expected=None):
    b.goto(base + path)
    frame = b._main_frame()
    ctx = b._isolated_world(frame)
    res = b.cdp.call("Runtime.callFunctionOn", {
        "functionDeclaration": B.VAULT_FILL_FN, "executionContextId": ctx, "returnByValue": True, "awaitPromise": False,
        "arguments": [{"value": expected or base}, {"value": part}, {"value": username}, {"value": password}, {"value": code}, {"value": persist}]},
        session=b.sid, timeout=20)
    return (res.get("result") or {}).get("value")


def _page(b, expr):
    return b.evaluate(expr)


def test_js_signature_and_loader_form():
    text = (Path(B.__file__).parent / "browser_ext" / "vault_fill.js").read_text(encoding="utf-8")
    assert "\nvar TRIGAMI_VAULT_FILL = function(expected, part, username, password, code, persist) {" in text
    assert B.VAULT_FILL_FN.startswith("function(expected, part, username, password, code, persist)") and B.VAULT_FILL_FN.endswith("}")


def test_js_marker_and_no_value_in_the_answer(live, page_server):
    val = _run(live, page_server, "/", "login", False)
    assert val == {"ok": True, "filled": ["username", "password"]}
    assert _page(live, "document.querySelector('#pw').getAttribute('data-trigami-vault')") == "filled"
    assert _page(live, "document.querySelector('#u').getAttribute('data-trigami-vault')") == "filled"
    assert _page(live, "document.querySelector('#pw').value") == "pw-made-up-77"
    assert "pw-made-up-77" not in str(val)


def test_js_mask_only_with_persist(live, page_server):
    _run(live, page_server, "/", "login", False)
    assert _page(live, "document.querySelector('#pw').style.cssText.indexOf('text-security')") == -1
    _run(live, page_server, "/", "login", True)
    css = _page(live, "document.querySelector('#pw').style.cssText")
    assert "-webkit-text-security: disc !important" in css and "color: transparent !important" in css and "text-shadow: none !important" in css
    assert _page(live, "document.querySelector('#u').style.cssText.indexOf('text-security')") == -1   # the username is not masked


def test_js_reveal_toggle_clears_the_value_and_marks_revealed(live, page_server):
    _run(live, page_server, "/", "login", True)
    _page(live, "document.querySelector('#pw').type = 'text'; 1")      # a page "show password" toggle, in the page's own world
    live._settle(0.5)
    assert _page(live, "document.querySelector('#pw').value") == ""
    assert _page(live, "document.querySelector('#pw').getAttribute('data-trigami-vault')") == "revealed"
    assert "text-security" in _page(live, "document.querySelector('#pw').style.cssText")      # the mask stays


def test_js_code_box_is_marked_and_masked_with_persist(live, page_server):
    assert _run(live, page_server, "/code", "code", True) == {"ok": True, "filled": ["code"]}
    assert _page(live, "document.querySelector('#c').getAttribute('data-trigami-vault')") == "filled"
    assert "text-security" in _page(live, "document.querySelector('#c').style.cssText")
    _run(live, page_server, "/code", "code", False)
    assert _page(live, "document.querySelector('#c').style.cssText.indexOf('text-security')") == -1


def test_js_refuses_another_origin_and_nothing_is_marked(live, page_server):
    val = _run(live, page_server, "/", "login", True, expected="https://127.0.0.1:1")    # expected origin differs from the page's
    assert val == {"ok": False, "reason": "changed"}
    assert _page(live, "document.querySelectorAll('[data-trigami-vault]').length") == 0


def test_snapshot_of_a_filled_page_carries_no_value(live, page_server):
    _run(live, page_server, "/", "login", True)
    live.last_url = page_server + "/"
    snap = live.snapshot()
    assert "pw-made-up-77" not in repr(snap) and "ann@example.test" not in repr(snap)
