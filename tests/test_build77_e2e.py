"""Build 77, worker W5: saved logins end to end on the practice sign-in site, every path, through the real `vault.fill_login`.

* headless: the real headless Edge or Chrome of Trigami's own browser (screen run with an "ask" login and a card, a "present" login, a one-time code).
* visible: no window is opened. A headless browser whose `vault_path()` says "visible" exercises the visible path's vault rules (the switch, the
  persistent mask, the Eyes hold confirmed and not confirmed).
* ext: a Python fake extension polls through the real ExtHub and ext_api (with the per-poll `wrap`), opens the sealed payload with
  `extbridge.vault_open`, runs the shared TRIGAMI_VAULT_FILL text in an isolated world of the practice page and answers {ok, filled}.
* unattended runs, the after-sign-in rules and Braveheart.

Only the made-up logins of tests/practice_site, only on 127.0.0.1, only a headless browser. Skipped with a reason when no Edge or Chrome exists."""
from __future__ import annotations

import json
import threading
import secrets
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from tests.helpers import practice_browser as P
from tests.practice_site import logins
from ._pro import needs_pro  # open core: these tests exercise Trigami Pro code
from trigami import browser as B
from trigami import extbridge, redact, vault
from trigami.eyes import privacy
from trigami.notify.notifier import Notifier
from trigami.ui import ext_api

pytestmark = pytest.mark.skipif(not P.browser_exe(), reason="needs Microsoft Edge or Chrome installed (headless real-browser tests)")

SIGN_IN_OK = "Filled in the sign-in for"
CODE_OK = "Filled in the one-time code for"
HOST, USER, PW, SEED = logins.REAL_HOST, logins.USERNAME, logins.PASSWORD, logins.TOTP_SEED
EXT_NAME = "Edge on DEVBOX"
MASK = "-webkit-text-security"


def refusal(code: str) -> str:
    return "error: " + vault.REASONS[code]


def notice(kind: str) -> str:
    return f"A {kind} run wanted to sign in to {HOST} as {USER}. Allow it in Settings > Saved logins if you want that."


# ---- fixtures ---------------------------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def site(tmp_path_factory):
    s = P.start_site(tmp_path_factory.mktemp("site"))
    yield s
    P.cleanup(s)


@pytest.fixture(scope="module")
def br(site, tmp_path_factory):
    b = P.make_browser(site, tmp_path_factory.mktemp("browser"))
    yield b
    P.cleanup(b)


def _reset_globals() -> None:
    vault._notified.clear()
    vault._browsers.clear()   # a switch turned off closes every browser that got a fill: never let that reach the module's shared browser
    vault._desktop_on = False
    vault.clear_memory()
    redact._registered.clear()
    redact._pinned.clear()


@pytest.fixture(autouse=True)
def fresh(monkeypatch, site):
    P.patch_vault(monkeypatch)
    real_global = B._is_global   # the practice hosts do not resolve in this process (the browser maps them): the address check for `open` knows them
    monkeypatch.setattr(B, "_is_global", lambda host, cache, *a, **k: True if str(host).lower() in logins.ALL_HOSTS else real_global(host, cache, *a, **k))
    site.received.clear()
    site.clock_offset = 0.0
    _reset_globals()
    yield
    site.clock_offset = 0.0
    _reset_globals()


@pytest.fixture
def env(tmp_path):
    e = P.vault_env(tmp_path)
    yield e
    e.close()


# ---- a run: the real vault.context_for, a fake broker (the card), a real Notifier hook (the notice), the real audit file -----------------
class FakeBroker:
    """The one method the vault calls to show a card. `answer` is the pressed button ("allow", "no") or "" for no answer."""
    braveheart = False
    _closed = False

    def __init__(self, answer: str = "allow"):
        self.answer, self.cards = answer, []

    def _ask_pending(self, run_id, is_canceled, tool, arg, text, rule, flag, extra, choices=None):
        self.cards.append({"text": text, "rule": rule, "buttons": [c["id"] for c in (choices or [])], "run": run_id})
        if not self.answer:
            return SimpleNamespace(approved=False, choice="", by="")
        return SimpleNamespace(approved=True, choice=self.answer, by="screen")


class FakeApp:
    def __init__(self, home, answer="allow", braveheart=False):
        self.home = home
        self.broker = FakeBroker(answer)
        self.broker.braveheart = braveheart
        self.sent: list[tuple] = []
        n = Notifier.__new__(Notifier)   # the real vault_needs_ok text handling; only the delivery is captured
        n._announce = lambda kind, title, chat, run, link=None: self.sent.append((kind, title, chat))
        self.notifier = n


def make_run(tmp_path, env, br, kind="screen", *, answer="allow", braveheart=False, run_id="run-1", chat="chat-1", origin=""):
    app = FakeApp(env.home, answer, braveheart)
    h = P.make_tools(tmp_path, env, br, kind=kind)
    ctx = vault.context_for(app, run_id, chat, kind, origin=origin)
    h.bt.vault_ctx = lambda: ctx
    h.ctx, h.app, h.env = ctx, app, env
    return h


def login(h, **args) -> str:
    return h.bt.browse({"action": "login", **args})


def audit_rows(env) -> list[dict]:
    p = Path(env.home) / "audit.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.exists() else []


def verdicts(env, tool: str) -> list[str]:
    return [r["verdict"] for r in audit_rows(env) if r["tool"] == tool]


def password_box(br) -> str:
    return str(br.evaluate("(document.querySelector('input[type=password]')||{value:'none'}).value"))


def mask_of_password(br) -> str:
    """The fill's own inline mask (a password box looks masked by default, so only the inline style tells the persist mask from none)."""
    return str(br.evaluate("document.querySelector('input[type=password]').style.getPropertyValue('-webkit-text-security')"))


def fresh_login(env, *, use="ask", tick=False):
    e = env.add_login()
    vault.update_entry(e.id, use=use, act_unattended=tick)
    return e


def posts_with_password(site, path="/login"):
    return [r for r in site.posts(path, HOST) if r["fields"].get("password") == PW and r["ok"] is True]


def sign_in_and_submit(h, br, site, path="/login", wait_title="Signed in"):
    br.goto(site.url(path))
    assert login(h).startswith(SIGN_IN_OK)
    P.submit_form(br, wait_title=wait_title)


# ===================================================== headless path ====================================================================
@needs_pro
def test_headless_ask_login_card_yes_fills_and_the_site_receives_the_right_password(tmp_path, env, br, site):
    fresh_login(env, use="ask")
    h = make_run(tmp_path, env, br, "screen")
    br.goto(site.url("/login"))
    out = login(h)
    assert out.startswith(SIGN_IN_OK) and "Nothing has been sent yet" in out
    assert len(h.app.broker.cards) == 1
    card = h.app.broker.cards[0]
    assert card["rule"] == vault.FILL_RULE and card["buttons"] == ["allow", "no"]
    assert card["text"].startswith(f"Trigami wants to sign in to {HOST} as {USER}.") and PW not in card["text"] and "visible" not in card["text"]
    assert mask_of_password(br) == ""   # the headless path keeps no persistent mask
    P.submit_form(br, wait_title="Signed in")
    got = site.posts("/login", HOST)[-1]
    assert got["fields"] == {"username": USER, "password": PW} and got["ok"] is True
    # a yes holds for this chat: the second sign-in asks nothing
    br.goto(site.url("/login"))
    assert login(h).startswith(SIGN_IN_OK) and len(h.app.broker.cards) == 1
    start = [r for r in audit_rows(env) if r["tool"] == "vault_fill"]
    assert [r["verdict"] for r in start] == ["start", "start"]
    assert start[0]["args"]["asked"] == "card" and start[1]["args"]["asked"] == "remembered"
    assert start[0]["args"]["path"] == "headless" and start[0]["args"]["level"] == "ask"


@needs_pro
def test_headless_ask_login_card_no_types_nothing(tmp_path, env, br, site):
    fresh_login(env, use="ask")
    h = make_run(tmp_path, env, br, "screen", answer="no")
    br.goto(site.url("/login"))
    assert login(h) == refusal("declined")
    assert password_box(br) == "" and len(h.app.broker.cards) == 1
    assert verdicts(env, "vault_fill_result") == ["declined"]


@needs_pro
def test_headless_present_login_fills_without_a_card(tmp_path, env, br, site):
    fresh_login(env, use="present")
    h = make_run(tmp_path, env, br, "screen")
    sign_in_and_submit(h, br, site)
    assert h.app.broker.cards == [] and posts_with_password(site)
    rows = [r for r in audit_rows(env) if r["tool"] == "vault_fill"]
    assert rows[0]["args"]["asked"] == "level" and rows[0]["args"]["level"] == "present"


@needs_pro
def test_headless_one_time_code_with_the_totp_seed(tmp_path, env, br, site):
    fresh_login(env, use="present")
    h = make_run(tmp_path, env, br, "screen")
    br.goto(site.url("/totp"))
    out = login(h, part="code")
    assert out.startswith(CODE_OK) and SEED not in out
    P.submit_form(br, wait_title="Signed in")
    got = site.posts("/totp")[-1]
    assert got["ok"] is True and len(got["fields"]["otp"]) == 6
    assert got["fields"]["otp"] not in out and SEED not in json.dumps(audit_rows(env))


@needs_pro
def test_headless_unattended_level_in_a_screen_run_fills_without_a_card(tmp_path, env, br, site):
    fresh_login(env, use="unattended")
    h = make_run(tmp_path, env, br, "screen")
    sign_in_and_submit(h, br, site)
    assert h.app.broker.cards == [] and posts_with_password(site)


# ===================================================== visible path (flag logic, headless run) ==========================================
@pytest.fixture
def visible(monkeypatch, br):
    """The headless browser says its path is "visible"; the Eyes hold is mocked (confirmed unless a test turns it off)."""
    state = SimpleNamespace(confirmed=True, held=[], released=[])
    monkeypatch.setattr(br, "vault_path", lambda: "visible")
    monkeypatch.setattr(br, "_held_pids", [])

    def hold(pids):
        state.held.append(list(pids))
        return state.confirmed
    monkeypatch.setattr(privacy, "hold_pids", hold)
    monkeypatch.setattr(privacy, "release_pids", lambda pids: state.released.append(list(pids)))
    return state


@needs_pro
def test_visible_path_with_its_switch_off_is_path_off(tmp_path, env, br, site, visible):
    fresh_login(env, use="present")
    h = make_run(tmp_path, env, br, "screen")
    br.goto(site.url("/login"))
    assert login(h) == refusal("path_off") and "not switched on for this kind of browser" in vault.REASONS["path_off"]
    assert password_box(br) == "" and h.app.broker.cards == [] and visible.held == []
    assert verdicts(env, "vault_fill_result") == ["path_off"]


@needs_pro
def test_visible_path_with_its_switch_on_fills_and_keeps_the_mask(tmp_path, env, br, site, visible):
    fresh_login(env, use="present")
    assert vault.set_switch(env.home, "vault_visible", True) is True
    h = make_run(tmp_path, env, br, "screen")
    br.goto(site.url("/login"))
    assert login(h).startswith(SIGN_IN_OK)
    assert visible.held and visible.held[0], "the Eyes hold was asked for before the fill"
    assert mask_of_password(br).strip() == "disc"                                    # persist mask: on the visible path it stays
    assert br.evaluate("document.querySelector('input[type=password]').getAttribute('data-trigami-vault')") == "filled"
    P.submit_form(br, wait_title="Signed in")
    assert posts_with_password(site)
    start = next(r for r in audit_rows(env) if r["tool"] == "vault_fill")
    assert start["args"]["path"] == "visible"   # (allowed_by is a list: the audit summary keeps scalars only)


@needs_pro
def test_visible_path_asks_with_a_card_that_names_the_window(tmp_path, env, br, site, visible):
    fresh_login(env, use="ask")
    vault.set_switch(env.home, "vault_visible", True)
    h = make_run(tmp_path, env, br, "screen")
    br.goto(site.url("/login"))
    assert login(h).startswith(SIGN_IN_OK)
    assert "in a visible Trigami browser window" in h.app.broker.cards[0]["text"]


@needs_pro
def test_visible_path_without_a_confirmed_eyes_hold_refuses_with_eyes(tmp_path, env, br, site, visible):
    fresh_login(env, use="present")
    vault.set_switch(env.home, "vault_visible", True)
    visible.confirmed = False
    h = make_run(tmp_path, env, br, "screen")
    br.goto(site.url("/login"))
    assert login(h) == refusal("eyes")
    assert visible.held and password_box(br) == ""
    assert verdicts(env, "vault_fill_result") == ["eyes"]
    assert not [r for r in site.received if r["method"] == "POST"]


# ===================================================== extension path ===================================================================
def run_shared_fill(br, expected, part, username, password, code, persist=True):
    """What the extension's executeScript does: the shared TRIGAMI_VAULT_FILL text, in an isolated world of the page's main frame."""
    frame = br._main_frame()
    world = br._isolated_world(frame)
    res = br.cdp.call_quiet("Runtime.callFunctionOn", {
        "functionDeclaration": B.VAULT_FILL_FN, "executionContextId": world, "returnByValue": True, "awaitPromise": False,
        "arguments": [{"value": v} for v in (expected, part, username, password, code, persist)]}, session=br.sid, timeout=20)
    return (res.get("result") or {}).get("value")


class _App:
    def __init__(self, home, hub):
        self.home = str(home)
        self.lock = threading.RLock()
        self.bus = mock.Mock()
        self._ext_hub = hub


class FakeExt:
    """A paired extension, in Python: polls through ext_api.device_call (the poll that carries `wrap`), opens the sealed vault_fill payload with
    the pairing key and that poll's challenge and nonce, runs the shared fill text in the headless page, answers {ok, filled}. It also answers
    goto and snapshot from the headless page, so the ExtensionBrowser's `vault_origin` comes from a real snapshot."""

    def __init__(self, home, br, version="1.16.0 (build 77)", persist=True):
        self.br, self.version, self.persist = br, version, persist
        self.hub = extbridge.ExtHub(home, secrets_store=extbridge.MemorySecrets())
        self.dev, hexkey = self.hub.store.add(EXT_NAME, "Edge", version)
        self.key = bytes.fromhex(hexkey)
        self.hub.store.set_enabled(True)
        self.hub_audit: list[tuple] = []
        self.hub.audit = lambda kind, args, verdict, reason: self.hub_audit.append((kind, args, verdict, reason))
        self.app = _App(home, self.hub)
        self.opened: list[dict] = []     # what the payload held, as booleans (never the values)
        self.wire: list[tuple[str, bytes]] = []   # (op, raw poll answer): everything the app sent to the extension
        self.results: list[tuple[str, bytes]] = []  # (op, raw result body) the extension sent back (a snapshot carries page text)
        self.snapshots: list[str] = []   # the page text the extension read (the page may echo the typed password: that is the redact net's job)
        self.errors: list[str] = []
        self._last = ("", "")
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self.hub.note_seen(self.dev, {"sites": [], "version": version})

    def start(self) -> "FakeExt":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(5)

    def _call(self, sub: str, body: dict):
        raw = json.dumps(body).encode()
        path = "/api/ext/" + sub
        ch = self.hub.challenges.issue(self.dev)
        cn = secrets.token_hex(16)
        mac = extbridge.request_mac(self.key, self.dev, ch, cn, "POST", path, raw)
        headers = {"Content-Type": "application/json", "X-Trigami-Device": self.dev, "X-Trigami-Challenge": ch, "X-Trigami-Nonce": cn, "X-Trigami-Mac": mac}
        status, data, _h = ext_api.device_call(self.app, "POST", path, headers, raw, secure=True, local=True)
        self._last = (ch, cn)
        return status, data

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                status, data = self._call("poll", {"state": {"sites": [], "version": self.version}})
                cmd = json.loads(data).get("command") if status == 200 else None
                if cmd:
                    self.wire.append((str(cmd.get("op")), data))
                    self._handle(cmd)
            except Exception as exc:   # never print a value; the type name is enough
                self.errors.append(type(exc).__name__)
                time.sleep(0.05)

    def _handle(self, cmd: dict) -> None:
        op, args = str(cmd.get("op")), cmd.get("args") or {}
        challenge, cnonce = self._last
        try:
            if op == "goto":
                self.br.goto(args["url"])
                data = {}
            elif op == "snapshot":
                snap = self.br.snapshot()
                self.snapshots.append(str(snap.get("text", "")))
                data = {"page": json.dumps(snap)}
            elif op == "vault_fill":
                plain = extbridge.vault_open(self.key, self.dev, challenge, cnonce, args["origin"], args["part"], args["enc"])
                self.opened.append({"origin": args["origin"], "part": args["part"], "user_ok": plain["username"] == USER,
                                    "pw_ok": plain["password"] == (PW if args["part"] == "sign_in" else ""), "code_len": len(plain["code"])})
                val = run_shared_fill(self.br, args["origin"], args["part"], plain["username"], plain["password"], plain["code"], self.persist) or {}
                plain = None
                data = {"ok": True, "filled": [str(x) for x in (val.get("filled") or [])][:3]} if val.get("ok") is True \
                    else {"ok": False, "reason": str(val.get("reason") or "failed")}
            elif op == "release":
                data = {}
            else:
                raise ValueError("unknown op")
            result = {"ok": True, "data": data}
        except Exception:
            result = {"ok": False, "error": "the fake extension could not do that"}
        body = {"id": cmd["id"], "result": result}
        self.results.append((op, json.dumps(body).encode()))
        self._call("result", body)


@pytest.fixture
def ext(tmp_path, env, br, monkeypatch):
    monkeypatch.setattr(ext_api, "blocked_reason", lambda: "")
    monkeypatch.setattr(extbridge, "POLL_WAIT_S", 0.2)
    made = []
    orig = extbridge.VaultSecret.__init__

    def spy(me, *a, **k):
        orig(me, *a, **k)
        made.append(me)
    monkeypatch.setattr(extbridge.VaultSecret, "__init__", spy)
    fx = FakeExt(env.home, br).start()
    fx.made = made
    yield fx
    fx.stop()


def make_ext_run(tmp_path, env, br, fx, kind="screen", **kw):
    h = make_run(tmp_path, env, br, kind, **kw)
    h.bt.profile_choice = "ext:" + fx.dev
    h.bt.ext_hub = fx.hub
    b = extbridge.ExtensionBrowser(fx.hub, fx.dev)
    h.bt._browser = b
    h.eb = b
    return h


def open_page(h, site, path="/login") -> str:
    out = h.bt.browse({"action": "open", "url": site.url(path)})
    assert not out.startswith("error"), "the page must open through the fake extension"
    return out


@needs_pro
def test_ext_path_with_its_switch_off_is_path_off_and_nothing_is_queued(tmp_path, env, br, site, ext):
    fresh_login(env, use="present")
    h = make_ext_run(tmp_path, env, br, ext)
    open_page(h, site)
    assert login(h) == refusal("path_off")
    assert ext.made == [] and list(ext.hub._queue.get(ext.dev, [])) == [] and ext.opened == []
    assert password_box(br) == "" and verdicts(env, "vault_fill_result") == ["path_off"]


@needs_pro
def test_ext_path_fills_through_the_sealed_payload_and_the_site_receives_the_password(tmp_path, env, br, site, ext):
    fresh_login(env, use="ask")
    assert vault.set_switch(env.home, "vault_ext", True) is True
    h = make_ext_run(tmp_path, env, br, ext)
    open_page(h, site)
    out = login(h)
    assert out.startswith(SIGN_IN_OK), out
    assert len(h.app.broker.cards) == 1 and f"in your own browser ({EXT_NAME})" in h.app.broker.cards[0]["text"]
    assert ext.opened == [{"origin": logins.REAL_ORIGIN, "part": "sign_in", "user_ok": True, "pw_ok": True, "code_len": 0}]
    assert [op for op, _raw in ext.wire].count("vault_fill") == 1 and not any(PW.encode() in raw for _op, raw in ext.wire)
    assert mask_of_password(br).strip() == "disc"            # the extension always passes persist true
    assert h.eb.vault_signed_in is False and h.eb.doc_filled is True and not any(s.alive for s in ext.made)   # signed in only after the next action
    P.submit_form(br, wait_title="Signed in")
    assert posts_with_password(site)
    start = next(r for r in audit_rows(env) if r["tool"] == "vault_fill")
    assert start["args"]["path"] == "ext" and start["args"]["asked"] == "card"


@needs_pro
def test_ext_path_one_time_code(tmp_path, env, br, site, ext):
    fresh_login(env, use="present")
    vault.set_switch(env.home, "vault_ext", True)
    h = make_ext_run(tmp_path, env, br, ext)
    open_page(h, site, "/totp")
    assert login(h, part="code").startswith(CODE_OK)
    assert ext.opened[0]["pw_ok"] is True and ext.opened[0]["code_len"] == 6   # the code travelled sealed; no password for the code part
    P.submit_form(br, wait_title="Signed in")
    assert site.posts("/totp")[-1]["ok"] is True


@pytest.mark.parametrize("version", ["1.15.2 (build 76)", "1.15.2", "garbage"])
@needs_pro
def test_an_extension_older_than_1_16_0_is_ext_unpaired_and_nothing_is_queued(tmp_path, env, br, site, ext, version):
    fresh_login(env, use="present")
    vault.set_switch(env.home, "vault_ext", True)
    h = make_ext_run(tmp_path, env, br, ext)
    open_page(h, site)
    ext.version = version                    # what it reports on the next polls
    ext.hub.note_seen(ext.dev, {"sites": [], "version": version})
    ext.stop()                               # no poll can take anything: the refusal must come before anything is queued
    ext.hub.note_seen(ext.dev, {"sites": [], "version": version})
    assert login(h) == refusal("ext_unpaired") and vault.REASONS["ext_unpaired"].endswith("or it needs an update.")
    assert ext.made == [] and list(ext.hub._queue.get(ext.dev, [])) == [] and ext.opened == []
    assert password_box(br) == "" and h.eb.vault_signed_in is False


# ===================================================== unattended runs ==================================================================
@pytest.mark.parametrize("kind,use", [("job", "ask"), ("schedule", "ask"), ("schedule", "present"), ("worker", "ask"), ("worker", "present")])
@needs_pro
def test_unattended_kinds_refuse_logins_that_need_a_person_with_no_card_and_one_notice(tmp_path, env, br, site, kind, use):
    fresh_login(env, use=use)
    assert vault.set_switch(env.home, "vault_unattended", True) is True
    h = make_run(tmp_path, env, br, kind, run_id="run-a")
    br.goto(site.url("/login"))
    for _ in range(3):
        assert login(h) == refusal("needs_ok")
    assert h.app.broker.cards == []                                     # zero calls to the broker's card method
    assert h.app.sent == [("run_needs_you", notice(kind), "chat-1")]    # exactly one notice per run per login, the exact words
    assert password_box(br) == "" and not [r for r in site.received if r["method"] == "POST"]
    assert set(verdicts(env, "vault_fill_result")) == {"needs_ok"}
    # a second run is a second notice
    h2 = make_run(tmp_path, env, br, kind, run_id="run-b")
    assert login(h2) == refusal("needs_ok") and len(h2.app.sent) == 1 and h2.app.broker.cards == []


@pytest.mark.parametrize("kind", ["schedule", "worker"])
@needs_pro
def test_schedule_and_worker_runs_are_refused_while_vault_unattended_is_off(tmp_path, env, br, site, kind):
    fresh_login(env, use="unattended", tick=True)
    h = make_run(tmp_path, env, br, kind)
    br.goto(site.url("/login"))
    assert login(h) == refusal("unattended") and h.app.broker.cards == [] and password_box(br) == ""


@pytest.mark.parametrize("kind", ["schedule", "worker", "job"])
@needs_pro
def test_an_unattended_login_fills_in_unattended_runs_when_the_switch_is_on(tmp_path, env, br, site, kind):
    fresh_login(env, use="unattended")
    vault.set_switch(env.home, "vault_unattended", True)
    h = make_run(tmp_path, env, br, kind)
    sign_in_and_submit(h, br, site)
    assert h.app.broker.cards == [] and h.app.sent == [] and posts_with_password(site)
    row = next(r for r in audit_rows(env) if r["tool"] == "vault_fill")
    assert row["args"]["asked"] == "level" and row["args"]["run_kind"] == kind


@needs_pro
def test_a_job_fills_a_present_login_like_build_69_and_needs_no_switch(tmp_path, env, br, site):
    fresh_login(env, use="present")
    h = make_run(tmp_path, env, br, "job")
    sign_in_and_submit(h, br, site)
    assert h.app.broker.cards == [] and h.app.sent == [] and posts_with_password(site)


def signed_in_unattended(tmp_path, env, br, site, kind="job", *, use="unattended", tick=False, switch=True):
    fresh_login(env, use=use, tick=tick)
    if switch:
        vault.set_switch(env.home, "vault_unattended", True)
    h = make_run(tmp_path, env, br, kind)
    sign_in_and_submit(h, br, site)
    assert not h.bt.browse({"action": "open", "url": site.url("/signedin")}).startswith("error")   # the page after sign-in, read back
    return h


def control_number(h, word: str) -> int:
    return next(int(c["n"]) for c in h.bt._page.controls if word.lower() in str(c.get("text") or c.get("label") or "").lower())


@needs_pro
def test_after_sign_in_without_the_tick_the_delete_and_the_download_are_refused_with_no_card(tmp_path, env, br, site):
    h = signed_in_unattended(tmp_path, env, br, site, "job", use="unattended", tick=False)
    assert vault.signed_in(br) is True
    delete = h.bt.browse({"action": "click", "control": control_number(h, "Delete")})
    assert delete == "error: This run is signed in and nobody is watching; this login is not allowed to press \"Delete account\" without you."
    dl = h.bt.browse({"action": "download", "url": site.url("/files/report.txt")})
    assert dl == "error: This run is signed in and nobody is watching; this login is not allowed to download a file without you."
    assert site.posts("/delete") == [] and h.app.broker.cards == []
    assert verdicts(env, "vault_after") == []
    assert h.app.sent == [("run_needs_you", notice("job"), "chat-1")]    # one notice, however many steps were refused


@needs_pro
def test_after_sign_in_with_the_tick_and_the_switch_the_steps_go_ahead_and_are_audited(tmp_path, env, br, site):
    h = signed_in_unattended(tmp_path, env, br, site, "job", use="unattended", tick=True)
    h.bt.browse({"action": "click", "control": control_number(h, "Delete")})
    assert len(site.posts("/delete")) == 1                                # the delete reached the site
    dl = h.bt.browse({"action": "download", "url": site.url("/files/report.txt")})
    assert "nobody is watching" not in dl and dl.startswith("Saved downloads/report.txt")
    rows = [r for r in audit_rows(env) if r["tool"] == "vault_after"]
    assert len(rows) == 2 and {r["verdict"] for r in rows} == {"auto"}
    assert h.app.broker.cards == [] and h.app.sent == []


@needs_pro
def test_after_sign_in_in_a_schedule_run_is_the_same(tmp_path, env, br, site):
    h = signed_in_unattended(tmp_path, env, br, site, "schedule", use="unattended", tick=True)
    h.bt.browse({"action": "click", "control": control_number(h, "Delete")})
    assert len(site.posts("/delete")) == 1 and verdicts(env, "vault_after") == ["auto"]


@needs_pro
def test_the_tick_does_nothing_without_the_unattended_switch(tmp_path, env, br, site):
    h = signed_in_unattended(tmp_path, env, br, site, "job", use="unattended", tick=True, switch=False)   # a job still fills (build 69)
    out = h.bt.browse({"action": "click", "control": control_number(h, "Delete")})
    assert "nobody is watching" in out and site.posts("/delete") == [] and verdicts(env, "vault_after") == []
    assert h.app.broker.cards == []


@needs_pro
def test_a_screen_run_after_sign_in_is_not_held_back(tmp_path, env, br, site):
    fresh_login(env, use="present")
    h = make_run(tmp_path, env, br, "screen")
    sign_in_and_submit(h, br, site)
    h.bt.browse({"action": "open", "url": site.url("/signedin")})
    h.bt.browse({"action": "click", "control": control_number(h, "Delete")})
    assert len(site.posts("/delete")) == 1 and h.app.broker.cards == [] and verdicts(env, "vault_after") == []


# ===================================================== every new switch off: build 69's refusals ========================================
@needs_pro
def test_with_every_new_switch_off_the_refusals_are_build_69s(tmp_path, env, br, site, monkeypatch):
    fresh_login(env, use="unattended", tick=True)
    assert vault.switches(env.home) == {k: False for k in vault.SWITCH_KEYS}
    br.goto(site.url("/login"))
    for kind in ("schedule", "worker"):
        h = make_run(tmp_path, env, br, kind)
        assert login(h) == refusal("unattended")
    h = make_run(tmp_path, env, br, "screen", braveheart=True)
    assert login(h) == refusal("braveheart")
    monkeypatch.setattr(br, "vault_path", lambda: "visible")
    h = make_run(tmp_path, env, br, "screen")
    assert login(h) == refusal("path_off")
    assert password_box(br) == "" and not [r for r in site.received if r["method"] == "POST"]
    assert vault.REASONS["unattended"] == "Saved logins are not used when no person is present."
    assert vault.REASONS["braveheart"] == "Saved logins are not used while Braveheart is on."


# ===================================================== Braveheart =======================================================================
@needs_pro
def test_braveheart_with_its_switch_off_refuses(tmp_path, env, br, site):
    fresh_login(env, use="present")
    h = make_run(tmp_path, env, br, "screen", braveheart=True)
    br.goto(site.url("/login"))
    assert login(h) == refusal("braveheart") and h.app.broker.cards == [] and password_box(br) == ""
    assert verdicts(env, "vault_fill_result") == ["braveheart"]


@needs_pro
def test_braveheart_with_its_switch_on_still_shows_a_card_for_an_ask_login_and_never_answers_it(tmp_path, env, br, site):
    fresh_login(env, use="ask")
    assert vault.set_switch(env.home, "vault_braveheart", True) is True
    h = make_run(tmp_path, env, br, "screen", braveheart=True, answer="")   # nobody presses a button
    br.goto(site.url("/login"))
    assert login(h) == refusal("declined")                                  # no answer is no
    assert len(h.app.broker.cards) == 1 and h.app.broker.cards[0]["rule"] == vault.FILL_RULE
    assert vault.FILL_RULE in __import__("trigami.ui.broker", fromlist=["NEVER_AUTO_RULES"]).NEVER_AUTO_RULES
    assert password_box(br) == "" and not [r for r in site.received if r["method"] == "POST"]
    # the person says yes at the card: it fills, and the card was a real one
    h2 = make_run(tmp_path, env, br, "screen", braveheart=True, answer="allow", chat="chat-2")
    assert login(h2).startswith(SIGN_IN_OK) and len(h2.app.broker.cards) == 1


@needs_pro
def test_braveheart_with_its_switch_on_fills_a_present_login_and_keeps_the_browser(tmp_path, env, br, site):
    fresh_login(env, use="present")
    vault.set_switch(env.home, "vault_braveheart", True)
    h = make_run(tmp_path, env, br, "screen", braveheart=True)
    sign_in_and_submit(h, br, site)
    assert posts_with_password(site) and h.app.broker.cards == []
    start = next(r for r in audit_rows(env) if r["tool"] == "vault_fill")
    assert start["args"].get("braveheart") is True


# ===================================================== a product gap found while writing these tests (fixed in audit.summarize_args) ======
@needs_pro
def test_the_audit_file_records_which_switch_allowed_the_fill(tmp_path, env, br, site):
    fresh_login(env, use="unattended")
    vault.set_switch(env.home, "vault_unattended", True)
    h = make_run(tmp_path, env, br, "schedule")
    br.goto(site.url("/login"))
    assert login(h).startswith(SIGN_IN_OK)
    start = next(r for r in audit_rows(env) if r["tool"] == "vault_fill")
    assert "vault_unattended" in json.dumps(start["args"].get("allowed_by"))
