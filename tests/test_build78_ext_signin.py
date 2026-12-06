"""Build 78: three fixes from the build 77 lab test.

1. (item 187) In the person's OWN browser (the Trigami extension), the click that sends the sign-in form the vault just filled needs no
   "send a sign-in or password form" card (policy rule browse.ext_sensitive), but only in the narrow case: same document, same https origin, a
   post form to that site, no money or delete words, and the login's level allows a fill here without a card. Everything else still asks.
2. (item 188) Eyes' hold list covers only the browser's real children (creation times), never a stranger that reuses the parent pid.
3. (item 189) `login` in the own browser reads the page again first, so a stale address never answers "secure (https) pages only".

The tests go through the real Policy (browse_probe wired the way session.py does), the real BrowserTools, ExtensionBrowser and vault, with a
fake hub standing in for the paired extension. Made-up logins on the made-up trigami-practice.net hosts only; the in-memory vault store; never the real Credential
Manager or the real Wisdom key folder."""
from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest

from tests.helpers import practice_browser as P
from ._pro import needs_pro  # open core: these tests exercise Trigami Pro code
from trigami import browser as B
from trigami import extbridge, redact, vault
from trigami.config import Settings
from trigami.policy import ALLOW, CONFIRM, Policy
from trigami.tools import Toolbox

ORIGIN = "https://login.trigami-practice.net"
DEV = "abcdef0123456789"
USER, PW = "zk-labuser1-4417", "Made-Up-Practice-Pw-7731"
SIGNIN = ORIGIN + "/signin"
ACCOUNT = ORIGIN + "/account"
THREE1, THREE2, TOTP = ORIGIN + "/three1", ORIGIN + "/three2", ORIGIN + "/totp"
SIGN_IN_OK = "Filled in the sign-in for"
CODE_OK = "Filled in the one-time code for"


def refusal(code: str) -> str:
    return "error: " + vault.REASONS[code]


# ---- pages as the extension's snapshot reports them ---------------------------------------------------------------------------------
def fld(n, label, typ="text", pw=False, form=0):
    return {"n": n, "type": typ, "label": label, "form": form, "payment": False, "password": pw, "sig": f"sf{n}"}


def ctl(n, text, form=0, xhost=False):
    return {"n": n, "text": text, "form": form, "sig": f"sc{n}", "xhost": xhost}


def frm(submit="Sign in", pw=True, texts=1, method="post", payment=False, xhost=False, i=0):
    return {"i": i, "submit": submit, "payment": payment, "password": pw, "method": method, "texts": texts, "others": 0, "xhost": xhost}


def page(fields, controls, forms, fills=(), nxt="", title="Sign in"):
    return {"title": title, "text": "A made-up practice page.", "links": [], "fields": fields, "controls": controls, "forms": forms,
            "password": any(f.get("password") for f in fields), "_fills": list(fills), "_next": nxt}


def signin_page(button="Sign in", **kw):
    return page([fld(1, "user name"), fld(2, "password", "password", True)], [ctl(1, button)], [frm(button, **kw)],
                fills=["username", "password"], nxt=ACCOUNT)


ACCOUNT_PAGE = page([], [ctl(1, "Delete account")], [frm("Delete account", pw=False, texts=0)], title="Account")


class FakeHub:
    """The paired extension as the ExtensionBrowser sees it: answers goto, snapshot, vault_fill and act, and keeps one tab with a document id
    that changes at every navigation. `send_docs=False` is the build 77 extension that names no documents."""

    def __init__(self, pages, start, send_docs=True):
        self.pages, self.cur, self.send_docs = pages, start, send_docs
        self.epoch = 0
        self.n = 0
        self.doc = ""
        self.new_doc()
        self.log: list[tuple[str, dict]] = []
        self.acts: list[dict] = []
        self.fill_reason = ""
        self.snapshot_error = False
        self.version = "1.16.0 (build 77)"

    def new_doc(self):
        self.n += 1
        self.doc = f"DOC-{self.n}"

    def move(self, url, new_doc=True):
        """The tab goes elsewhere without Trigami asking (a redirect, a script, the person)."""
        self.cur = url
        if new_doc:
            self.new_doc()

    def find(self, dev):
        return {"name": "Edge on TEST", "connected": True, "paused": False, "ext_version": self.version}

    def _record(self, *a, **k):
        pass

    def call(self, dev, op, args, epoch, timeout=150.0):
        self.log.append((op, {k: v for k, v in args.items() if k != "secret"}))
        if op == "goto":
            self.move(args["url"])
            return {}
        if op == "snapshot":
            if self.snapshot_error:
                raise B.BrowserError("The browser did not answer in time.")
            data = {"page": json.dumps({"url": self.cur, **self.pages[self.cur]})}
            if self.send_docs:
                data["doc"] = self.doc
            return data
        if op == "vault_fill":
            if self.fill_reason:
                return {"ok": False, "reason": self.fill_reason}
            kinds = ["code"] if args["part"] == "code" else list(self.pages[self.cur].get("_fills", []))
            data = {"ok": True, "filled": kinds}
            if self.send_docs:
                data["doc"] = self.doc
            return data
        if op == "act":
            if args.get("doc") and args["doc"] != self.doc:
                raise B.PageChanged("the page changed since it was read, so nothing was done")
            self.acts.append(dict(args))
            if args["kind"] in ("click", "submit") and self.pages[self.cur].get("_next"):
                self.move(self.pages[self.cur]["_next"])
            return {}
        return {}


# ---- the rig ------------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def env(tmp_path):
    e = P.vault_env(tmp_path)
    yield e
    e.close()


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(vault, "shell_busy", lambda: False)
    monkeypatch.setattr(B, "_is_global", lambda host, cache, *a, **k: True)   # the .test host does not resolve; the address check knows it
    vault._notified.clear()
    vault._browsers.clear()
    vault._desktop_on = False
    vault.clear_memory()
    redact._registered.clear()
    redact._pinned.clear()
    # build 82 (item 205): the one-time codes of every earlier test in this worker stay in vault._recent_codes (the same seed gives the same
    # codes inside one 30 second window). After a fifth code fill the old copies were unregistered over the fresh code, so the test failed
    # only when enough code tests met in one window (full-suite load). Each test starts with an empty list.
    vault._recent_codes.clear()
    yield
    vault._notified.clear()
    vault.clear_memory()
    vault._recent_codes.clear()
    redact._registered.clear()
    redact._pinned.clear()


class Rig:
    """Policy + Toolbox + vault Context + ExtensionBrowser over a FakeHub. `run(args)` asks the policy first (as the executor does) and does the
    call only when it says allow; `cards` lists every card the run would have shown (policy confirms and vault fill cards)."""

    def __init__(self, tmp_path, env, pages, start, *, kind="screen", use="ask", act=False, answer="allow", send_docs=True, unattended_switch=None,
                 braveheart=False):
        self.env, self.kind = env, kind
        self.hub = FakeHub(pages, start, send_docs)
        vault.set_switch(env.home, "vault_ext", True)
        if kind in ("schedule", "worker") or unattended_switch:
            vault.set_switch(env.home, "vault_unattended", True)
        vault._drop_cache()
        self.entry = vault.add_entry(ORIGIN, USER, PW, "", "JBSWY3DPEHPK3PXP", use=use, act_unattended=act)
        root = tmp_path / "proj"
        root.mkdir(exist_ok=True)
        sb = tmp_path / "sbhome"
        sb.mkdir(exist_ok=True)
        self.pol = Policy(root, settings=Settings(browse_level="full"))
        self.tb = Toolbox(root, sandbox_home=sb)
        bt = self.tb.browser
        bt.full_tools = True
        bt.level_fn = self.pol.browse_level
        self.pol.browse_probe = bt.probe          # the way session.py wires it
        self.pol.ext_read_hosts = bt.ext_read_hosts
        bt.profile_choice = "ext:" + DEV
        self.eb = extbridge.ExtensionBrowser(self.hub, DEV)
        bt._browser = self.eb
        self.bt = bt
        self.asked: list[str] = []
        self.brave = [braveheart]
        self.rows: list[tuple] = []
        self.answer = answer

        def ask(text, rule=None):
            self.asked.append(text)
            return self.answer

        def audit(kind_, **f):
            self.rows.append((kind_, dict(f)))
            return True

        self.ctx = vault.Context(kind, "chat-1", env.home, lambda: self.brave[0], ask, audit)
        bt.vault_ctx = lambda: self.ctx
        self.decisions: list = []

    @property
    def cards(self):
        return [d for d in self.decisions if d.verdict != ALLOW]

    def run(self, **args):
        d = self.pol.check("browse", args)
        self.decisions.append(d)
        out = self.bt.browse(args) if d.verdict == ALLOW else ""
        return d, out

    def open(self, url):
        d, out = self.run(action="open", url=url)
        assert d.verdict == ALLOW and "UNTRUSTED WEB PAGE" in out, (d, out)
        return out

    def login(self, **kw):
        d, out = self.run(action="login", **kw)
        assert d.verdict == ALLOW, d
        return out

    def check(self, **args):
        d = self.pol.check("browse", args)
        self.decisions.append(d)
        return d

    def reread(self):
        """The model reads the page again (a fresh snapshot through the tool)."""
        self.bt._show(self.eb.snapshot(), False)

    def at_card(self, d):
        assert (d.verdict, d.locked, d.rule) == (CONFIRM, True, "browse.ext_sensitive"), d


def rig(tmp_path, env, pages=None, start=SIGNIN, **kw):
    return Rig(tmp_path, env, pages if pages is not None else {SIGNIN: signin_page(), ACCOUNT: ACCOUNT_PAGE}, start, **kw)


# ======================================================= item 187: the sign-in click goes ahead ===========================================
@needs_pro
def test_attended_screen_run_with_an_ask_login_shows_exactly_one_card_and_the_sign_in_click_is_sent(tmp_path, env):
    r = rig(tmp_path, env, kind="screen", use="ask")
    r.open(SIGNIN)
    assert r.login().startswith(SIGN_IN_OK)
    assert len(r.asked) == 1                      # the fill card, and no other
    assert r.eb.fill_doc == r.hub.doc and r.eb.snap_doc == r.hub.doc
    d, out = r.run(action="click", control=1)
    assert d.verdict == ALLOW and not r.cards
    assert "error" not in out.lower().split("\n")[0]
    assert [(a["kind"], a["tag"]) for a in r.hub.acts] == [("click", "c1")]
    assert r.hub.acts[0]["doc"] == "DOC-2"        # the extension is told which document was read
    assert len(r.asked) == 1


@needs_pro
def test_submit_by_field_is_also_exempt(tmp_path, env):
    r = rig(tmp_path, env, use="present")
    r.open(SIGNIN)
    r.login()
    d, _ = r.run(action="submit", field=2)
    assert d.verdict == ALLOW
    assert r.hub.acts and r.hub.acts[0]["kind"] == "submit" and r.hub.acts[0]["doc"] == "DOC-2"


@pytest.mark.parametrize("kind", ["schedule", "worker"])
@needs_pro
def test_unattended_run_with_an_unattended_login_raises_no_card_at_all_and_the_form_is_sent(tmp_path, env, kind):
    r = rig(tmp_path, env, kind=kind, use="unattended")
    r.open(SIGNIN)
    assert r.login().startswith(SIGN_IN_OK)
    d, out = r.run(action="click", control=1)
    assert d.verdict == ALLOW and r.cards == [] and r.asked == []
    assert r.hub.acts[-1]["kind"] == "click" and r.hub.acts[-1]["doc"] == "DOC-2"
    assert "account" in r.bt._page.url                 # the tool went on to the page after sign-in


@needs_pro
def test_job_run_with_a_present_login_goes_ahead(tmp_path, env):
    r = rig(tmp_path, env, kind="job", use="present")
    r.open(SIGNIN)
    assert r.login().startswith(SIGN_IN_OK)
    d, _ = r.run(action="click", control=1)
    assert d.verdict == ALLOW and r.asked == [] and len(r.hub.acts) == 1


@needs_pro
def test_unattended_run_with_an_ask_login_is_refused_at_once_with_no_card_and_nothing_queued(tmp_path, env):
    r = rig(tmp_path, env, kind="schedule", use="ask")
    r.open(SIGNIN)
    assert r.login() == refusal("needs_ok")
    assert r.asked == [] and r.cards == []             # no broker wait, no card
    assert not [x for x in r.hub.log if x[0] == "vault_fill"]
    d = r.check(action="click", control=1)
    r.at_card(d)                                      # nothing was filled: the build 51 card stays


@needs_pro
def test_two_step_flow_with_a_code_page_goes_through_without_a_card_in_an_unattended_run(tmp_path, env):
    pages = {
        THREE1: page([fld(1, "user name")], [ctl(1, "Next")], [frm("Next", pw=False, texts=1)], fills=["username"], nxt=THREE2),
        THREE2: page([fld(1, "password", "password", True)], [ctl(1, "Continue")], [frm("Continue", pw=True, texts=0)], fills=["password"], nxt=TOTP),
        TOTP: page([fld(1, "code", "text", True)], [ctl(1, "Verify")], [frm("Verify", pw=True, texts=0)], fills=["code"], nxt=ACCOUNT),
        ACCOUNT: ACCOUNT_PAGE,
    }
    r = rig(tmp_path, env, pages, THREE1, kind="schedule", use="unattended")
    r.open(THREE1)
    assert r.login().startswith(SIGN_IN_OK)
    assert r.eb.fill_kinds == ("username",)
    d, _ = r.run(action="click", control=1)
    assert d.verdict == ALLOW and r.bt._page.url == THREE2
    assert r.login().startswith(SIGN_IN_OK)
    d, _ = r.run(action="click", control=1)
    assert d.verdict == ALLOW and r.bt._page.url == TOTP
    assert r.login(part="code").startswith(CODE_OK)
    d, _ = r.run(action="click", control=1)
    assert d.verdict == ALLOW and r.bt._page.url == ACCOUNT
    assert r.cards == [] and r.asked == []
    assert [a["tag"] for a in r.hub.acts] == ["c1", "c1", "c1"] and [a["doc"] for a in r.hub.acts] == ["DOC-2", "DOC-3", "DOC-4"]


@needs_pro
def test_after_sign_in_the_delete_click_still_never_goes_without_a_person(tmp_path, env):
    r = rig(tmp_path, env, kind="schedule", use="unattended", act=False)
    r.open(SIGNIN)
    r.login()
    d, _ = r.run(action="click", control=1)
    assert d.verdict == ALLOW and r.bt._page.url == ACCOUNT
    d = r.check(action="click", control=1)             # "Delete account" in a post form: the policy still asks (the existing, stricter rule)
    r.at_card(d)
    sent = len(r.hub.acts)
    out = r.bt.browse({"action": "click", "control": 1})   # and even if something let it through, the tool itself refuses without the tick
    assert out.startswith("error:") and "not allowed to" in out
    assert len(r.hub.acts) == sent


@needs_pro
def test_after_sign_in_with_the_tick_the_tool_still_asks_the_policy_first(tmp_path, env):
    r = rig(tmp_path, env, kind="schedule", use="unattended", act=True)
    r.open(SIGNIN)
    r.login()
    r.run(action="click", control=1)
    r.at_card(r.check(action="click", control=1))


# ======================================================= the exemption does not reach beyond the narrow case ===============================
def after_login(r):
    r.open(SIGNIN)
    assert r.login().startswith(SIGN_IN_OK)


@needs_pro
def test_a_form_the_vault_did_not_fill_still_asks(tmp_path, env):
    r = rig(tmp_path, env)
    r.open(SIGNIN)
    r.at_card(r.check(action="click", control=1))


@needs_pro
def test_username_only_fill_on_a_form_with_two_text_boxes_still_asks(tmp_path, env):
    pages = {SIGNIN: page([fld(1, "user name"), fld(2, "message")], [ctl(1, "Next")], [frm("Next", pw=False, texts=2)], fills=["username"])}
    r = rig(tmp_path, env, pages)
    after_login(r)
    assert r.eb.fill_kinds == ("username",)
    r.at_card(r.check(action="click", control=1))


@needs_pro
def test_username_only_fill_on_a_one_text_box_form_goes_ahead(tmp_path, env):
    pages = {SIGNIN: page([fld(1, "user name")], [ctl(1, "Next")], [frm("Next", pw=False, texts=1)], fills=["username"])}
    r = rig(tmp_path, env, pages)
    after_login(r)
    assert r.check(action="click", control=1).verdict == ALLOW


@needs_pro
def test_a_fill_in_an_embedded_frame_gives_no_exemption(tmp_path, env):
    r = rig(tmp_path, env)
    r.hub.fill_reason = "frame"
    r.open(SIGNIN)
    assert r.login() == refusal("frame")
    assert r.eb.fill_doc == "" and r.eb.vault_signin_origin() == ""
    r.at_card(r.check(action="click", control=1))


@pytest.mark.parametrize("url", [
    "https://login.trigami-practice.net.evil-practice.net/signin",      # suffix look-alike
    "https://xn--login-trigami-practice-9ab.net/signin",         # punycode look-alike
    "https://login.trigami-practlce.net/signin",             # letter swap
    "https://login.trigami-practice.net:8443/signin",           # another port
    "http://login.trigami-practice.net/signin",                 # not https
    "https://other.trigami-practice.net/signin",                # a different site
])
@needs_pro
def test_a_page_on_another_origin_than_the_fill_still_asks(tmp_path, env, url):
    r = rig(tmp_path, env)
    r.hub.pages[url] = signin_page()
    after_login(r)
    r.hub.move(url, new_doc=False)                    # the tab went elsewhere inside the same document (client-side navigation)
    r.reread()
    assert r.eb.snap_doc == r.eb.fill_doc
    r.at_card(r.check(action="click", control=1))


@needs_pro
def test_a_snapshot_of_a_later_document_still_asks(tmp_path, env):
    r = rig(tmp_path, env)
    after_login(r)
    r.hub.move(SIGNIN)                                # the page was reloaded: the same address, a new document
    r.reread()
    assert r.eb.snap_doc != r.eb.fill_doc and r.eb.vault_signin_origin() == ""
    r.at_card(r.check(action="click", control=1))


@needs_pro
def test_a_different_document_than_the_one_read_is_refused_by_the_extension_and_nothing_is_sent(tmp_path, env):
    r = rig(tmp_path, env)
    after_login(r)
    assert r.check(action="click", control=1).verdict == ALLOW     # what Trigami knows says go ahead ...
    r.hub.move(SIGNIN)                                # ... but the tab changed documents behind its back
    out = r.bt.browse({"action": "click", "control": 1})
    assert out.startswith("error:") and "changed" in out
    assert r.hub.acts == []


@pytest.mark.parametrize("form", [
    {"xhost": True}, {"method": "get"}, {"payment": True},
], ids=["xhost-form", "get-form", "payment-form"])
@needs_pro
def test_a_form_that_is_not_a_post_to_the_same_site_without_payment_still_asks(tmp_path, env, form):
    r = rig(tmp_path, env, {SIGNIN: signin_page(**form), ACCOUNT: ACCOUNT_PAGE})
    after_login(r)
    d = r.check(action="click", control=1)
    assert d.verdict == CONFIRM and d.locked


@needs_pro
def test_a_button_with_its_own_formaction_to_another_site_still_asks(tmp_path, env):
    pages = {SIGNIN: page([fld(1, "user name"), fld(2, "password", "password", True)], [ctl(1, "Sign in", xhost=True)], [frm()], fills=["username", "password"])}
    r = rig(tmp_path, env, pages)
    after_login(r)
    r.at_card(r.check(action="click", control=1))


@pytest.mark.parametrize("text", ["Delete account", "Transfer", "Close account", "Pay now", "Create account", "Change password"])
@needs_pro
def test_a_button_about_money_deleting_closing_or_changing_still_asks(tmp_path, env, text):
    r = rig(tmp_path, env, {SIGNIN: signin_page(button=text)})
    after_login(r)
    d = r.check(action="click", control=1)
    assert d.verdict == CONFIRM and d.locked


@pytest.mark.parametrize("text", ["Sign in", "Log in", "Next", "Continue", "Verify", "Submit"])
@needs_pro
def test_ordinary_sign_in_button_words_are_exempt(tmp_path, env, text):
    r = rig(tmp_path, env, {SIGNIN: signin_page(button=text)})
    after_login(r)
    assert r.check(action="click", control=1).verdict == ALLOW


@needs_pro
def test_an_extension_that_sends_no_document_ids_keeps_the_card(tmp_path, env):
    r = rig(tmp_path, env, send_docs=False)
    after_login(r)
    assert r.eb.fill_doc == "" and r.eb.snap_doc == "" and r.eb.vault_signin_origin() == ""
    r.at_card(r.check(action="click", control=1))


@needs_pro
def test_no_doc_is_sent_with_an_act_when_the_extension_named_none(tmp_path, env):
    r = rig(tmp_path, env, send_docs=False)
    after_login(r)
    r.bt.browse({"action": "click", "control": 1})
    assert r.hub.acts and "doc" not in r.hub.acts[0]


@needs_pro
def test_switch_turned_off_between_fill_and_click_asks_again(tmp_path, env):
    r = rig(tmp_path, env, use="present")
    after_login(r)
    vault.set_switch(env.home, "vault_ext", False)
    r.at_card(r.check(action="click", control=1))


@needs_pro
def test_the_vault_turned_off_between_fill_and_click_asks_again(tmp_path, env):
    r = rig(tmp_path, env, use="present")
    after_login(r)
    vault.set_enabled(env.home, False)
    r.at_card(r.check(action="click", control=1))


@needs_pro
def test_braveheart_on_without_its_switch_asks_again(tmp_path, env):
    r = rig(tmp_path, env, use="present")
    after_login(r)
    r.brave[0] = True
    r.at_card(r.check(action="click", control=1))
    vault.set_switch(env.home, "vault_braveheart", True)
    assert r.check(action="click", control=1).verdict == ALLOW      # with the switch the vault allows it, as it allows the fill itself


@needs_pro
def test_a_login_whose_level_dropped_to_ask_in_an_unattended_run_asks_again(tmp_path, env):
    r = rig(tmp_path, env, kind="schedule", use="unattended")
    after_login(r)
    vault.update_entry(r.entry.id, use="ask")
    r.at_card(r.check(action="click", control=1))


@needs_pro
def test_a_deleted_login_asks_again(tmp_path, env):
    r = rig(tmp_path, env, use="present")
    after_login(r)
    vault.delete_entry(r.entry.id)
    r.at_card(r.check(action="click", control=1))


@needs_pro
def test_screen_run_forgetting_its_yes_asks_again(tmp_path, env):
    r = rig(tmp_path, env, kind="screen", use="ask")
    after_login(r)
    assert r.check(action="click", control=1).verdict == ALLOW
    vault.clear_memory()
    r.at_card(r.check(action="click", control=1))


@needs_pro
def test_after_a_navigating_action_the_document_is_no_longer_filled_and_the_card_is_back(tmp_path, env):
    r = rig(tmp_path, env, use="present")
    after_login(r)
    r.open(SIGNIN)                                    # a navigating action: the filled document is gone
    assert r.eb.doc_filled is False and r.eb.fill_doc == "" and r.eb.fill_kinds == ()
    r.at_card(r.check(action="click", control=1))


@needs_pro
def test_a_desktop_control_run_asks_again(tmp_path, env, monkeypatch):
    r = rig(tmp_path, env, use="present")
    after_login(r)
    monkeypatch.setattr(vault, "desktop_control_active", lambda: True)
    r.at_card(r.check(action="click", control=1))


@needs_pro
def test_a_running_command_with_a_login_that_is_not_unattended_asks_again(tmp_path, env, monkeypatch):
    r = rig(tmp_path, env, use="present")
    after_login(r)
    monkeypatch.setattr(vault, "shell_busy", lambda: True)
    r.at_card(r.check(action="click", control=1))


@needs_pro
def test_the_vault_never_raises_or_asks_from_the_probe(tmp_path, env):
    r = rig(tmp_path, env, use="ask")
    after_login(r)
    n_asked, n_rows = len(r.asked), len(r.rows)
    vault._yes.clear()
    assert vault.ext_signin_allowed(r.bt) is False
    r.bt.vault_ctx = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    assert vault.ext_signin_allowed(r.bt) is False
    assert (len(r.asked), len(r.rows)) == (n_asked, n_rows)


@needs_pro
def test_a_probe_that_breaks_gives_no_exemption(tmp_path, env, monkeypatch):
    r = rig(tmp_path, env, use="present")
    after_login(r)
    monkeypatch.setattr(vault, "ext_signin_allowed", lambda bt: (_ for _ in ()).throw(RuntimeError("boom")))
    assert r.bt.probe({"action": "click", "control": 1})["vault_signin"] is False
    r.at_card(r.check(action="click", control=1))


@needs_pro
def test_the_exemption_is_only_for_click_and_submit_never_fill_or_a_link(tmp_path, env):
    r = rig(tmp_path, env, use="present")
    after_login(r)
    assert r.bt.probe({"action": "click", "control": 1})["vault_signin"] is True
    assert r.bt.probe({"action": "fill", "field": 2, "text": "x"})["vault_signin"] is False
    d = r.check(action="fill", field=2, text="x")                   # a password is still never typed in the own browser
    assert d.verdict != ALLOW


@needs_pro
def test_money_still_asks_before_the_exemption(tmp_path, env):
    pages = {SIGNIN: page([fld(1, "user name"), fld(2, "password", "password", True)], [ctl(1, "Sign in")],
                          [frm("Sign in", payment=True)], fills=["username", "password"])}
    r = rig(tmp_path, env, pages, use="present")
    after_login(r)
    d = r.check(action="click", control=1)
    assert d.verdict == CONFIRM and d.locked


@needs_pro
def test_the_exfil_check_still_runs_after_the_exemption(tmp_path, env):
    r = rig(tmp_path, env, use="present")
    after_login(r)
    r.bt.ext_read_hosts.add("other.trigami-practice.net")                   # the run also read another site: a form send asks
    d = r.check(action="click", control=1)
    assert d.verdict == CONFIRM and d.locked


# ======================================================= item 188: the Eyes hold =========================================================
@pytest.mark.skipif(sys.platform != "win32", reason="creation times are read on Windows only")
def test_the_eyes_hold_leaves_out_a_stranger_that_reuses_the_parent_pid(monkeypatch):
    from trigami.ui import procsweep
    procs = {100: (1, "msedge.exe"), 101: (100, "msedge.exe"), 102: (101, "msedge.exe"),
             200: (100, "other.exe"),            # recorded parent is our pid, but it was created BEFORE the browser: a stranger
             201: (200, "child_of_stranger.exe")}
    times = {100: 1000, 101: 1001, 102: 1002, 200: 500, 201: 501}
    monkeypatch.setattr(procsweep, "list_processes", lambda: procs)
    monkeypatch.setattr(procsweep, "creation_times", lambda pids: dict(times))
    b = B.Browser.__new__(B.Browser)
    b.proc = SimpleNamespace(pid=100)
    assert b._process_tree() == [100, 101, 102]


@pytest.mark.skipif(sys.platform != "win32", reason="creation times are read on Windows only")
def test_the_eyes_hold_with_unreadable_times_holds_only_the_browser_itself(monkeypatch):
    from trigami.ui import procsweep
    monkeypatch.setattr(procsweep, "list_processes", lambda: {100: (1, "msedge.exe"), 101: (100, "msedge.exe")})

    def boom(pids):
        raise OSError("no")
    monkeypatch.setattr(procsweep, "creation_times", boom)
    b = B.Browser.__new__(B.Browser)
    b.proc = SimpleNamespace(pid=100)
    assert b._process_tree() == [100]


# ======================================================= item 189: a stale address ======================================================
@needs_pro
def test_login_reads_the_page_first_so_a_stale_empty_address_is_not_a_not_https_refusal(tmp_path, env):
    r = rig(tmp_path, env, use="present")
    assert r.eb.reported_url == ""                      # no snapshot ever arrived (the open timed out on the site-permission prompt)
    assert r.login().startswith(SIGN_IN_OK)
    assert r.eb.reported_url == SIGNIN and r.bt._page.url == SIGNIN
    assert r.eb.snap_doc == r.hub.doc


@needs_pro
def test_login_reads_the_page_first_when_the_known_address_is_another_https_site(tmp_path, env):
    r = rig(tmp_path, env, use="present")
    r.eb.reported_url = "https://elsewhere.trigami-practice.net/"
    assert r.login().startswith(SIGN_IN_OK)
    assert r.eb.reported_url == SIGNIN


@needs_pro
def test_a_page_that_matches_no_saved_login_answers_no_match_not_not_https(tmp_path, env):
    nomatch = "https://nomatch.trigami-practice.net/signin"
    r = rig(tmp_path, env, {nomatch: signin_page()}, nomatch, use="present")
    assert r.login() == refusal("no_match")


@needs_pro
def test_a_plain_http_page_is_still_not_https(tmp_path, env):
    plain = "http://login.trigami-practice.net/signin"
    r = rig(tmp_path, env, {plain: signin_page()}, plain, use="present")
    assert r.login() == refusal("not_https")


@needs_pro
def test_when_the_fresh_read_fails_the_origin_check_still_fails_closed(tmp_path, env):
    r = rig(tmp_path, env, use="present")
    r.hub.snapshot_error = True
    assert r.login() == refusal("not_https")
    assert not [x for x in r.hub.log if x[0] == "vault_fill"]
