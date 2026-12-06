"""Build 77, W9: the fix round after code and security review.

1. After-sign-in checks in unattended runs: the sign-in itself (username step, password step, one-time-code step) and a same-site link go
   ahead; the delete POST, a download and another website are refused; with the tick and vault_unattended they are allowed and audited.
   Run twice: the CDP browser against the practice site (real headless Edge or Chrome) and the REAL ExtensionBrowser against a fake hub.
2. unlock_all reports only the switches that now read on.
3. (JS) the activity line for decision "auto" is in tests/js/vault_settings.test.js.
4. A worker's vault context carries no chat id.
5. The home level-change notice uses the public Notifier method.
Only made-up logins; the practice site is on 127.0.0.1; browsers are headless."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests import test_build69_vault as T
from tests.helpers import practice_browser as P
from tests.practice_site import logins
from tests.test_build77_vault_core import clean, home, on, order, setup, store  # noqa: F401  (fixtures)
from ._pro import needs_pro  # open core: these tests exercise Trigami Pro code
from trigami import browser as B
from trigami import extbridge, vault
from trigami.ui import vault_api, worker_browse as WB

ORIGIN = T.ORIGIN
PW = "Correct-Horse-Practice-7731"
STOPPED = "nobody is watching"
real = pytest.mark.skipif(not P.browser_exe(), reason="needs Microsoft Edge or Chrome installed (headless real-browser tests)")


def ctl(h, text: str) -> int:
    return next(c["n"] for c in h.bt._page.controls if str(c.get("text", "")).lower() == text.lower())


def auto_rows(h):
    return [f for k, f in h.rows if k == "vault_after"]


# ---- Fix 1, CDP browser on the practice site ------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def site(tmp_path_factory):
    s = P.start_site(tmp_path_factory.mktemp("site"))
    yield s
    P.cleanup(s)


@pytest.fixture
def br(site, tmp_path):
    b = P.make_browser(site, tmp_path)      # one browser per test: `filled` and the sticky signed-in flag start empty
    yield b
    P.cleanup(b)


@pytest.fixture
def run(tmp_path, monkeypatch, site, br):
    P.patch_vault(monkeypatch)
    real_global = B._is_global
    monkeypatch.setattr(B, "_is_global", lambda host, cache, *a, **k: True if str(host).lower() in logins.ALL_HOSTS else real_global(host, cache, *a, **k))
    env = P.vault_env(tmp_path)
    e = env.add_login()
    vault.update_entry(e.id, use="unattended", act_unattended=False)     # unattended login, WITHOUT the tick
    assert vault.set_switch(env.home, "vault_unattended", True) is True
    site.received.clear()
    h = P.make_tools(tmp_path, env, br, kind="schedule")
    h.notes = []
    h.ctx.notify, h.ctx.run_id = h.notes.append, "run-9"
    h.entry, h.site = e, site
    yield h
    P.cleanup(env)


def login(h, **a):
    return h.bt.browse({"action": "login", **a})


def open_page(h, path):
    out = h.bt.browse({"action": "open", "url": h.site.url(path)})
    assert not out.startswith("error"), out
    return out


def refused_like_unattended(out: str) -> bool:
    return out.startswith("error: This run is signed in") and STOPPED in out


@real
@needs_pro
def test_cdp_two_step_sign_in_then_the_after_checks(run):
    h, site = run, run.site
    open_page(h, "/step1")
    assert login(h).startswith("Filled in the sign-in")
    out = h.bt.browse({"action": "click", "control": ctl(h, "Next")})
    assert not out.startswith("error"), out
    assert "Step 2" in out
    assert vault.signed_in(h.br) is True            # any later check on the unfilled password page makes the browser count as signed in (sticky)
    assert login(h).startswith("Filled in the sign-in")
    out = h.bt.browse({"action": "click", "control": ctl(h, "Sign in")})   # the password step's own submit must go ahead
    assert not out.startswith("error") and "Signed in" in out, out
    assert site.posts("/step2")[-1]["ok"] is True
    # the signed-in page: a same-site step goes ahead, then back on it the rest is refused
    out = h.bt.browse({"action": "open", "url": site.url("/get")})
    assert "another website" not in out and not refused_like_unattended(out)
    open_page(h, "/signedin")
    assert refused_like_unattended(h.bt.browse({"action": "click", "control": ctl(h, "Delete account")}))
    assert site.posts("/delete") == []
    assert refused_like_unattended(h.bt.browse({"action": "download", "url": site.url("/files/report.txt")}))
    assert refused_like_unattended(h.bt.browse({"action": "open", "url": site.url("/login", host=logins.COLLECT_HOST)}))
    assert not auto_rows(h) and len(h.notes) == 1 and not h.asked
    # with the tick, the same steps are allowed and audited
    vault.update_entry(h.entry.id, use="unattended", act_unattended=True)
    out = h.bt.browse({"action": "click", "control": ctl(h, "Delete account")})
    assert not out.startswith("error: This run"), out
    assert site.posts("/delete")
    assert vault.after_decision(h.bt, "download a file") == ""
    assert [r["decision"] for r in auto_rows(h)] == ["auto", "auto"] and auto_rows(h)[0]["run_kind"] == "schedule"
    assert not h.asked


@real
@needs_pro
def test_cdp_one_time_code_step_after_the_browser_counts_as_signed_in(run):
    h, site = run, run.site
    open_page(h, "/totp")
    h.br.vault_signed_in = True                      # the username and password steps already went through
    assert login(h, part="code").startswith("Filled in the one-time code")
    out = h.bt.browse({"action": "click", "control": ctl(h, "Verify")})
    assert not out.startswith("error"), out
    assert site.posts("/totp")[-1]["ok"] is True and not auto_rows(h) and not h.notes


@real
@needs_pro
def test_cdp_a_button_that_spends_money_on_the_filled_page_is_still_refused(run):
    h = run
    open_page(h, "/login")
    assert login(h).startswith("Filled in the sign-in")
    h.br.vault_signed_in = True
    h.bt._page.controls = [{"n": 1, "text": "Pay now", "form": 0, "sig": "s"}]
    assert refused_like_unattended(h.bt.browse({"action": "click", "control": 1}))


# ---- Fix 1, the real ExtensionBrowser against a fake hub ------------------------------------------------------------------------
def page(path, controls=(), forms=(), links=(), title="t"):
    return {"url": ORIGIN + path, "title": title, "text": "x", "links": list(links), "fields": [], "controls": list(controls), "forms": list(forms)}


def form(i, *, password, method="post", xhost=False):
    return {"i": i, "submit": "", "payment": False, "password": password, "method": method, "texts": 1, "others": 0, "xhost": xhost}


STEP1 = page("/login", [{"n": 1, "text": "Next", "form": 0, "sig": "a1"}], [form(0, password=False)])
STEP2 = page("/login2", [{"n": 1, "text": "Sign in", "form": 0, "sig": "a2"}], [form(0, password=True)])
CODE = page("/code", [{"n": 1, "text": "Verify", "form": 0, "sig": "a3"}], [form(0, password=True)])
HOME = page("/home", [{"n": 1, "text": "Delete account", "form": 0, "sig": "a4"}], [form(0, password=False)],
            [{"text": "Settings", "href": ORIGIN + "/settings", "sig": "l1"}])


class FakeHub:
    """Stands in for the ExtHub: answers the extension ops from a script of pages (an act moves to the next page)."""
    epoch = 1

    def __init__(self, pages):
        self.pages, self.cur, self.ops = list(pages), STEP1, []

    def find(self, dev):
        return {"name": "Chrome on LAPTOP", "ext_version": "1.16.0 (build 77)"}

    def _record(self, *a, **k):
        pass

    def call(self, dev, op, args, epoch, timeout=0):
        self.ops.append(op)
        if op == "snapshot":
            return {"page": json.dumps(self.cur)}
        if op == "goto":
            path = "/" + str(args["url"]).split("/", 3)[-1]
            self.cur = {"/login": STEP1, "/home": HOME}.get(path) or page(path)
        elif op == "act" and self.pages:
            self.cur = self.pages.pop(0)
        elif op == "vault_fill":
            return {"ok": True, "filled": ["username", "password"] if args.get("part") == "sign_in" else ["code"]}
        return {}


def ext_run(tmp_path, on, order, monkeypatch, *, tick=False):
    monkeypatch.setattr(B, "_is_global", lambda host, cache, *a, **k: True)   # no name lookups in a test
    h = setup(tmp_path, on, order, kind="schedule", use="unattended", tick=tick, switches=("vault_unattended", "vault_ext"))
    hub = FakeHub([STEP2, CODE, HOME])
    eb = extbridge.ExtensionBrowser(hub, "abcdef012345")
    h.bt._browser, h.eb, h.hub = eb, eb, hub
    h.bt.profile_choice = "ext:abcdef012345"
    assert not h.bt.browse({"action": "open", "url": ORIGIN + "/login"}).startswith("error")
    return h


@needs_pro
def test_ext_a_fill_records_the_origin_and_signs_in_only_after_the_next_action(tmp_path, on, store, order, monkeypatch):
    h = ext_run(tmp_path, on, order, monkeypatch)
    assert h.eb.filled == {} and h.eb.vault_signed_in is False
    assert h.bt.browse({"action": "login"}).startswith("Filled in the sign-in")
    assert list(h.eb.filled.values()) == [ORIGIN] and h.eb.doc_filled is True and h.eb.vault_signed_in is False
    assert not h.bt.browse({"action": "click", "control": 1}).startswith("error")      # the username step submit
    assert h.eb.doc_filled is False and h.eb.vault_signed_in is True


@needs_pro
def test_ext_sign_in_steps_and_same_site_link_go_ahead_and_the_rest_is_refused(tmp_path, on, store, order, monkeypatch):
    h = ext_run(tmp_path, on, order, monkeypatch)
    browse = h.bt.browse
    assert browse({"action": "login"}).startswith("Filled")
    assert not browse({"action": "click", "control": 1}).startswith("error")      # username step ("Next")
    assert browse({"action": "login"}).startswith("Filled")                         # password page
    out = browse({"action": "click", "control": 1})   # "Sign in": the sign-in itself, never "send a form" or "press Sign in"
    assert not out.startswith("error"), out
    assert browse({"action": "login", "part": "code"}).startswith("Filled in the one-time code")
    out = browse({"action": "click", "control": 1})   # "Verify"
    assert not out.startswith("error"), out
    assert h.hub.cur == HOME and h.eb.doc_filled is False and h.eb.vault_signed_in is True
    # signed in: a same-site link goes ahead (it used to read as "go to another website"), then the rest is refused
    out = browse({"action": "link", "link": 1})
    assert "another website" not in out and not out.startswith("error"), out
    browse({"action": "open", "url": ORIGIN + "/home"})
    assert refused_like_unattended(browse({"action": "click", "control": 1}))                       # the delete POST
    assert refused_like_unattended(browse({"action": "download", "url": ORIGIN + "/file.zip"}))
    assert refused_like_unattended(browse({"action": "open", "url": "https://other.example.org/"}))
    assert not auto_rows(h) and len(h.notes) == 1 and not h.asked
    assert h.hub.ops.count("vault_fill") == 3


@needs_pro
def test_ext_with_the_tick_and_the_switch_the_same_steps_are_allowed_and_audited(tmp_path, on, store, order, monkeypatch):
    h = ext_run(tmp_path, on, order, monkeypatch, tick=True)
    browse = h.bt.browse
    for _ in range(2):
        assert browse({"action": "login"}).startswith("Filled")
        assert not browse({"action": "click", "control": 1}).startswith("error")
    assert browse({"action": "login", "part": "code"}).startswith("Filled")
    assert not browse({"action": "click", "control": 1}).startswith("error")
    out = browse({"action": "click", "control": 1})            # Delete account
    assert not out.startswith("error: This run"), out
    out = browse({"action": "open", "url": "https://other.example.org/"})
    assert not out.startswith("error: This run"), out
    assert [r["decision"] for r in auto_rows(h)] == ["auto", "auto"] and not h.notes and not h.asked


@needs_pro
def test_ext_a_money_button_or_an_other_site_form_on_the_filled_page_is_still_refused(tmp_path, on, store, order, monkeypatch):
    h = ext_run(tmp_path, on, order, monkeypatch)
    browse = h.bt.browse
    assert browse({"action": "login"}).startswith("Filled")
    assert not browse({"action": "click", "control": 1}).startswith("error")
    assert browse({"action": "login"}).startswith("Filled")
    h.bt._page.controls = [{"n": 1, "text": "Pay now", "form": 0, "sig": "s"}]
    assert refused_like_unattended(browse({"action": "click", "control": 1}))
    h.bt._page.controls = [{"n": 1, "text": "Go", "form": 0, "sig": "s"}]
    h.bt._page.forms = [form(0, password=True, xhost=True)]
    assert refused_like_unattended(browse({"action": "click", "control": 1}))


@needs_pro
def test_ext_a_password_form_that_confirms_deleting_or_moving_is_not_treated_as_the_sign_in(tmp_path, on, store, order, monkeypatch):
    # supervisor's security review: a re-typed password can confirm "delete my account" or a transfer; those still need the tick
    h = ext_run(tmp_path, on, order, monkeypatch)
    browse = h.bt.browse
    assert browse({"action": "login"}).startswith("Filled")
    assert not browse({"action": "click", "control": 1}).startswith("error")
    for label in ("Delete account", "Deactivate", "Close account", "Transfer funds", "Withdraw"):
        assert browse({"action": "login"}).startswith("Filled")
        h.bt._page.controls = [{"n": 1, "text": label, "form": 0, "sig": "s"}]
        h.bt._page.forms = [form(0, password=True)]
        assert refused_like_unattended(browse({"action": "click", "control": 1})), label


# ---- Fix 2: unlock_all tells the truth -------------------------------------------------------------------------------------------
def test_unlock_all_returns_only_the_switches_that_now_read_on(tmp_path, on, store, monkeypatch):
    real_set = vault.set_switch

    def stuck(home, key, flag):
        real_set(home, key, flag)
        return False if key == "vault_visible" else vault.switch(home, key)
    monkeypatch.setattr(vault, "set_switch", stuck)
    got = vault.unlock_all(on)
    assert "vault_visible" not in got and set(got) == set(vault.SWITCH_KEYS) - {"vault_visible"}


def _routes_app(tmp_path, on):
    from tests.test_build77_settings_routes import Notices
    return SimpleNamespace(home=on, bind_host="127.0.0.1", lock=threading.Lock(), notifier=Notices(), server=None)


def _rows(app):
    from trigami.config import audit_log_path
    p = Path(audit_log_path(app.home))
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def test_the_unlock_all_route_audits_allow_only_for_the_set_keys_and_409s_when_none(tmp_path, on, store, monkeypatch):
    from tests.test_build77_settings_routes import call
    from trigami.ui.store import ApiError
    app = _routes_app(tmp_path, on)
    monkeypatch.setattr(vault, "unlock_all", lambda home: ["vault_ext", "vault_unattended"])
    status, out = call(app, "screen", vault_api.post_unlock_all)
    assert status == 200 and out["set"] == ["vault_ext", "vault_unattended"]
    rows = [r for r in _rows(app) if r["tool"] in ("vault_admin_unlock_all", "local_only_vault_unlock_all")]
    verdicts = {r["args"]["key"]: r["verdict"] for r in rows}
    assert verdicts == {"vault_ext": "allow", "vault_visible": "deny", "vault_unattended": "allow", "vault_braveheart": "deny"}
    assert all("hold" in json.dumps(r) for r in rows if r["verdict"] == "deny")
    monkeypatch.setattr(vault, "unlock_all", lambda home: [])
    with pytest.raises(ApiError) as ei:
        call(app, "screen", vault_api.post_unlock_all)
    assert ei.value.status == 409


# ---- Fix 4: a worker's vault context has no chat id ------------------------------------------------------------------------------
def test_a_worker_context_never_carries_the_open_chat(tmp_path, store):
    home = tmp_path / "home"
    home.mkdir()
    assert vault.set_enabled(home, True) is True
    assert vault.set_switch(home, "vault_unattended", True) is True
    vault.add_entry(ORIGIN, "sam", PW, "", "", use="present")      # present + worker = needs_ok + a notice
    seen = []

    class Spy:
        braveheart = False

        def _ask_pending(self, *a, **k):
            return None

        def vault_needs_ok(self, text, chat_id=""):
            seen.append(chat_id)
    spy = Spy()
    app = SimpleNamespace(home=home, broker=spy, notifier=spy, chats=SimpleNamespace(record={"id": "0123456789ab"}), lock=threading.Lock())
    ws = tmp_path / "ws"
    ws.mkdir()
    from trigami.session import effective_settings
    sess = WB.Service(app)._make("job9", {"path": str(ws), "name": "p"}, "dev1", effective_settings(ws, home))
    bt = sess.toolbox.browser
    c = vault.get_context(bt)
    assert c.kind == "worker" and c.chat_id == "" and c.run_id == "worker-job9"
    c.notify("a notice")
    assert seen == [""]


# ---- Fix 5: the home level-change notice uses the public method --------------------------------------------------------------------
def test_the_level_notice_calls_the_public_notifier_method(monkeypatch):
    got = []
    spy = SimpleNamespace(vault_needs_ok=lambda text, chat: got.append((text, chat)))
    from trigami.ui import notify_api
    monkeypatch.setattr(notify_api, "notifier", lambda app: spy)
    entry = SimpleNamespace(handle=lambda: "login: example.com (sam)")
    vault_api._notify_level(object(), entry, "ask")
    assert len(got) == 1 and "example.com" in got[0][0] and got[0][1] == ""
    import inspect
    assert "_announce" not in inspect.getsource(vault_api)
