"""Build 69, package B5: the login vault (trigami/vault.py, ui/vault_api.py, ui/static/vault.js and the browser, CDP, keystore, redact, broker,
SSE and metering changes). Each test is named after the rule it checks (the table is in the docstring of trigami/vault.py).

Everything runs against a fake Credential Manager (an in-memory store with the same shape) and a fake DevTools connection, so nothing
touches the real store, a real site or a real password; the passwords are generated per run. The few tests that need the real thing
(Credential Manager under a unique test name, a real headless Edge, the Windows sandbox) are marked and say what they need."""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from trigami import browser as B
from trigami import cdp as C
from trigami import jobtree, redact, vault
from trigami.providers import keystore
from trigami.ui import api as ui_api
from trigami.ui import console_link, localaccess, vault_api
from trigami.ui.store import ApiError
from ._pro import needs_pro  # open core: these tests exercise Trigami Pro code

ROOT = Path(__file__).resolve().parent.parent
PW = "Tz9-" + secrets.token_hex(6)           # a generated test password
PW2 = "Qk4_" + secrets.token_hex(6)
SEED = "JBSWY3DPEHPK3PXP"                   # the RFC test key (Base32 of "Hello!\xde\xad\xbe\xef"), not a real account
ORIGIN = "https://example.com"


# ---- fakes ----------------------------------------------------------------------------------------------------------------------
class FakeStore:
    kind = "windows-credential-manager"

    def __init__(self, order=None):
        self.d: dict[str, str] = {}
        self.reads: list[str] = []
        self.fail_delete = False
        self.order = order if order is not None else []

    def get(self, a):
        self.reads.append(a)
        if a.startswith("secret:"):
            self.order.append("read_secret")
        return self.d.get(a)

    def set(self, a, v):
        self.d[a] = v

    def delete(self, a):
        if not self.fail_delete:
            self.d.pop(a, None)

    def list_accounts(self, prefix):
        return [a for a in self.d if a.startswith(prefix)]


class FakeCdp:
    """Records every command. The page is described by origin/url/loader."""

    def __init__(self, origin=ORIGIN, url=None, loader="L1", fill_result=None):
        self.calls: list[tuple] = []
        self.origin, self.url, self.loader = origin, url or origin + "/login", loader
        self.fill_result = fill_result if fill_result is not None else {"ok": True, "filled": ["username", "password"]}
        self.events: list = []
        self.eval_result = "ok"

    def call(self, method, params=None, session="", timeout=15.0):
        self.calls.append((method, params, session))
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "F", "loaderId": self.loader, "url": self.url, "securityOrigin": self.origin}}}
        if method == "Page.createIsolatedWorld":
            return {"executionContextId": 7}
        if method == "Runtime.callFunctionOn":
            return {"result": {"value": self.fill_result}}
        if method == "Runtime.evaluate":
            return {"result": {"value": self.eval_result}}
        if method == "Page.captureScreenshot":
            return {"data": base64.b64encode(b"png").decode()}
        return {}

    call_quiet = call

    def send(self, *a, **k):
        pass

    def wait_event(self, *a, **k):
        return None

    def close(self):
        pass

    def methods(self):
        return [c[0] for c in self.calls]


@pytest.fixture
def order():
    return []


@pytest.fixture
def store(order):
    st = FakeStore(order)
    keystore.use_vault_store(st)
    yield st
    keystore.use_vault_store(None, probed=False)


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    vault.clear_memory()
    vault._drop_cache()
    vault._desktop_on = False
    redact._registered.clear()
    redact._pinned.clear()
    monkeypatch.setattr(vault, "shell_busy", lambda: False)
    yield
    vault.clear_memory()
    vault._desktop_on = False
    redact._registered.clear()
    redact._pinned.clear()
    vault._browsers.clear()


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    h.mkdir()
    return h


@pytest.fixture
def on(home, store):
    assert vault.set_enabled(home, True) is True
    return home


def add(user="sam", pw=PW, address=ORIGIN, label="", seed=""):
    return vault.add_entry(address, user, pw, label, seed)


def make(tmp_path, home, order, *, kind="screen", brave=False, answer="allow", origin=ORIGIN, loader="L1", audit_ok=True, fill_result=None):
    """A BrowserTools holding a browser on a fake DevTools connection, plus the vault Context for the run."""
    tb = FakeTb(tmp_path)
    bt = B.BrowserTools(tb)
    br = B.Browser("exe", tmp_path / "prof", "web")
    br.cdp, br.sid = FakeCdp(origin=origin, loader=loader, fill_result=fill_result), "S"
    bt._browser = br
    bt.level_fn, bt.full_tools = (lambda: "full"), True
    asked, rows = [], []

    def ask(text, rule=None):
        asked.append(text if rule is None else f"[{rule}] {text}")
        order.append("ask")
        return answer

    def audit(kind_, **f):
        order.append("audit:" + kind_ + ":" + str(f.get("decision", "")))
        rows.append((kind_, f))
        return audit_ok

    ctx = vault.Context(kind, "chat-1", home, lambda: brave, ask, audit)
    bt.vault_ctx = lambda: ctx
    return SimpleNamespace(bt=bt, br=br, cdp=br.cdp, ctx=ctx, asked=asked, rows=rows, tb=tb)


class FakeTb:
    """The few Toolbox attributes BrowserTools uses (a plain class so it can be weakly referenced, like the real Toolbox)."""

    def __init__(self, root):
        self.root, self.sandbox_home, self.jobs, self.specs = root, root, jobtree.JobSet(), {}
        self.shell = lambda args, **kw: "ran"


def fill(h, **args):
    return h.bt.browse({"action": "login", **args})


# ---- V-S: storage ---------------------------------------------------------------------------------------------------------------
def test_V_S1_secrets_only_in_the_os_store_never_in_a_file(on, store, tmp_path):
    e = add(seed=SEED)
    assert PW in store.d[f"secret:{e.id}"] and PW not in store.d[f"meta:{e.id}"] and SEED not in store.d[f"meta:{e.id}"]
    for p in tmp_path.rglob("*"):  # nothing in the config home or anywhere under the test folder holds a secret
        if p.is_file():
            blob = p.read_bytes()
            assert PW.encode() not in blob and PW.encode("utf-16-le") not in blob and SEED.encode() not in blob, p


def test_V_S2_no_file_fallback_and_only_windows_credential_manager(home):
    keystore.use_vault_store(None)
    try:
        assert not vault.available() and not vault.enabled(home)
        with pytest.raises(ValueError, match="Credential Manager"):
            add()
    finally:
        keystore.use_vault_store(None, probed=False)
    other = FakeStore()
    other.kind = "file"
    keystore.use_vault_store(other)
    try:
        assert not vault.available() and not vault.enabled(home)
    finally:
        keystore.use_vault_store(None, probed=False)
    src = (ROOT / "trigami" / "providers" / "keystore.py").read_text(encoding="utf-8")
    vsrc = src[src.index("VAULT_SERVICE"):src.index("def host_allowed")]
    assert "allow_file" not in vsrc and "FileSecrets" not in vsrc and "keyring" not in vsrc


def test_V_S3_listing_never_reads_a_secret_record(on, store):
    add("sam"), add("pat", address="https://other.org")
    store.reads.clear()
    vault._drop_cache()
    rows = vault.list_entries(fresh=True)
    assert len(rows) == 2 and store.reads and all(a.startswith("meta:") for a in store.reads)


def test_V_S4_limits(on, store):
    for bad in ["http://example.com", "https://1.2.3.4", "https://user:pw@example.com", "javascript:alert(1)", "https://localhost",
                "https://printer.local", "https://example.com:8443", "https://intranet", "ftp://example.com", "https://a b.com"]:
        with pytest.raises(ValueError):
            add(address=bad)
    with pytest.raises(ValueError):
        add(pw="12345")
    with pytest.raises(ValueError):
        add(pw="x" * 501)
    with pytest.raises(ValueError):
        add(pw="p" * 400, seed="A" * 129)
    with pytest.raises(ValueError, match="too long"):
        add(pw="é" * 300)  # the record would be over 1,200 characters once escaped
    add()
    with pytest.raises(ValueError, match="already saved"):
        add()
    for i in range(vault.MAX_LOGINS - 1):
        add(user=f"u{i}", address=f"https://site{i}.com")
    with pytest.raises(ValueError, match="At most"):
        add(user="one-too-many", address="https://extra.com")


def test_V_S5_delete_removes_both_records_verifies_and_forgets(on, store):
    e = add(seed=SEED)
    assert redact.is_registered(PW)
    store.fail_delete = True
    assert vault.delete_entry(e.id) is False       # a record that cannot be removed is reported, not hidden
    store.fail_delete = False
    assert vault.delete_entry(e.id) is True
    assert not store.d and not redact.is_registered(PW) and not redact.is_registered(SEED)
    add(), add(user="pat", address="https://b.org")
    assert vault.delete_all() == (2, True) and not store.d


def test_V_X2_an_entry_has_no_secret_field_and_rows_carry_none(on, store):
    e = add(seed=SEED)
    assert not ({"password", "seed", "totp", "secret"} & (set(vars(e)) | set(e.row())))
    blob = json.dumps([x.row() for x in vault.list_entries(fresh=True)])
    assert PW not in blob and SEED not in blob


# ---- V-M / M7: matching and addresses ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("page", ["https://login.example.com", "http://example.com", "https://example.com:8443", "https://example.com.evil.net",
                                  "https://evil.net/example.com", "https://examp1e.com", "https://EXAMPLE.com.", "https://example.org"])
def test_V_M1_only_the_exact_origin_matches(on, store, page):
    add()
    assert vault.find_matches(page, fresh=True) == []


def test_V_M1_the_exact_origin_matches(on, store):
    e = add()
    assert [m.id for m in vault.find_matches(ORIGIN, fresh=True)] == [e.id]


def test_V_M3_the_two_records_must_agree_on_the_origin(on, store):
    e = add()
    s = json.loads(store.d[f"secret:{e.id}"])
    s["origin"] = "https://evil.net"
    store.d[f"secret:{e.id}"] = json.dumps(s)
    with pytest.raises(vault.VaultError):
        vault.read_secret(e)


def test_M7_addresses_are_ascii_as_the_browser_computes_them():
    assert vault.normalize_origin("bücher.de") == ("https://xn--bcher-kva.de", "")
    assert vault.normalize_origin("https://Example.COM/path?x=1") == ("https://example.com", "")
    assert vault.normalize_origin("xn--bcher-kva.de")[0] == "https://xn--bcher-kva.de"
    for bad in ["straße.de", "faß.de", "σίσυφος.gr", "ex‍ample.com", "exa­mple.com", "https://example.com.", "https://münchen.de\\@evil.net",
                "xn--zz.com", "https://ｅxample.com。evil.net", "a..com", "-a.com", "https://exa_mple.com"]:
        assert vault.normalize_origin(bad)[0] == "", bad


# ---- H3: signed records ---------------------------------------------------------------------------------------------------------------
def test_H3_a_changed_always_flag_in_the_meta_record_means_no_login(on, store):
    e = add()
    m = json.loads(store.d[f"meta:{e.id}"])
    m["always"] = True                      # edited outside Trigami, not signed again
    store.d[f"meta:{e.id}"] = json.dumps(m)
    vault._drop_cache()
    row = vault.list_entries(fresh=True)[0]
    assert row.ok is False and not row.always
    assert vault.find_matches(ORIGIN, fresh=True) == []


def test_H3_a_changed_or_swapped_secret_record_means_no_login(on, store):
    a, b = add("sam"), add("pat")
    sa, sb = store.d[f"secret:{a.id}"], store.d[f"secret:{b.id}"]
    store.d[f"secret:{a.id}"] = sb          # another entry's (valid) secret record under this id
    with pytest.raises(vault.VaultError):
        vault.read_secret(a)
    store.d[f"secret:{a.id}"] = sa.replace(PW, PW2)
    with pytest.raises(vault.VaultError):
        vault.read_secret(a)
    store.d[f"secret:{a.id}"] = sa
    assert vault.read_secret(a)["password"] == PW


def test_H3_a_bad_signature_is_never_filled(tmp_path, on, store, order):
    e = add()
    m = json.loads(store.d[f"meta:{e.id}"])
    m["username"] = "mallory"
    store.d[f"meta:{e.id}"] = json.dumps(m)
    h = make(tmp_path, on, order)
    out = fill(h)
    assert out.startswith("error:") and "Callable" not in out and "Runtime.callFunctionOn" not in h.cdp.methods()


# ---- the switch ---------------------------------------------------------------------------------------------------------------------
def test_switch_is_off_by_default_signed_and_clears_memory(home, store):
    assert vault.enabled(home) is False
    assert vault.set_enabled(home, True) is True and vault.enabled(home) is True
    vault._yes[("c", "screen", "i")] = "m"
    vault.set_enabled(home, False)
    assert vault.enabled(home) is False and not vault._yes


def test_switch_reads_off_when_the_stored_value_is_changed_outside_trigami(home, store):
    from trigami import wisdom_db
    vault.set_enabled(home, False)
    assert vault.enabled(home) is False
    c = wisdom_db.connect(home)
    try:
        c.execute("UPDATE meta SET value='1' WHERE key=?", (vault.SWITCH_KEY,))   # a program that can only write the database
        c.commit()
    finally:
        c.close()
    assert vault.enabled(home) is False


# ---- Q1 / Q2: Braveheart and run contexts -------------------------------------------------------------------------------------------------
@needs_pro
def test_Q1_no_fill_while_braveheart_is_on(tmp_path, on, store, order):
    add()
    h = make(tmp_path, on, order, brave=True)
    assert "Braveheart" in fill(h) and "Runtime.callFunctionOn" not in h.cdp.methods() and not h.asked
    assert h.rows and h.rows[-1][1]["decision"] == "braveheart"


@needs_pro
def test_Q1_turning_braveheart_on_clears_the_yeses_and_closes_filled_browsers(tmp_path, on, store, order):
    from trigami.ui.broker import ConfirmBroker, NEVER_AUTO_RULES
    add()
    h = make(tmp_path, on, order)
    assert fill(h).startswith("Filled")
    assert vault._yes and h.bt in vault._browsers
    broker = ConfirmBroker(lambda kind, payload: None, timeout_s=1.0)
    broker.set_braveheart(True)
    assert not vault._yes and h.bt._browser is None            # the browser that received a fill was closed
    assert vault.FILL_RULE in NEVER_AUTO_RULES                 # no setting, Braveheart or remembered answer presses its buttons


def test_Q1_the_card_is_never_answered_by_braveheart(on, store):
    from trigami.ui.broker import ConfirmBroker
    from trigami.bhlines import BHLines, upgrade_defaults
    broker = ConfirmBroker(lambda k, p: None, timeout_s=0.3)
    broker.set_lines(BHLines(upgrade_defaults(False), unanswered="approve", wait_s=0.1))   # build 84: the line is on, and the wait is short
    broker.set_braveheart(True)
    assert broker.ask_choice("r", "browse", "why", "vault.fill", [("allow", "Allow"), ("no", "No")]) == ""   # nobody pressed: no (never by the wait)


@pytest.mark.parametrize("kind", ["worker", "unknown"])
@needs_pro
def test_Q2_worker_and_unknown_never_fill_even_with_always(tmp_path, on, store, order, kind):
    e = add()
    vault.update_entry(e.id, always=True)
    h = make(tmp_path, on, order, kind=kind)
    assert "no person is present" in fill(h) and "Runtime.callFunctionOn" not in h.cdp.methods()


@pytest.mark.parametrize("kind", ["screen", "phone", "job"])
@needs_pro
def test_Q2_typed_phone_job_and_schedule_runs_ask_and_honor_always(tmp_path, on, store, order, kind):
    e = add()
    h = make(tmp_path, on, order, kind=kind)
    if kind == "job":   # build 77 (deliberate): nobody is at a card in a job run, so an "ask" login is refused at once (needs_ok), never a card
        assert "not allowed in runs where nobody is watching" in fill(h) and not h.asked
    else:
        assert fill(h).startswith("Filled") and len(h.asked) == 1
    vault.update_entry(e.id, always=True)
    h2 = make(tmp_path, on, order, kind=kind)
    assert fill(h2).startswith("Filled") and not h2.asked


@needs_pro
def test_Q2_no_context_or_a_failing_context_is_unknown(tmp_path, on, store, order):
    add()
    h = make(tmp_path, on, order)
    h.bt.vault_ctx = None
    assert "no person is present" in fill(h)
    h.bt.vault_ctx = lambda: 1 / 0
    assert "no person is present" in fill(h)
    assert "Runtime.callFunctionOn" not in h.cdp.methods()


# ---- V-A: asking and audit --------------------------------------------------------------------------------------------------------------
@needs_pro
def test_V_A_first_use_asks_then_remembers_per_chat_and_edit_clears(tmp_path, on, store, order):
    e = add()
    h = make(tmp_path, on, order)
    assert fill(h).startswith("Filled") and len(h.asked) == 1
    assert fill(h).startswith("Filled") and len(h.asked) == 1       # remembered for this chat
    h.ctx.chat_id = "chat-2"
    assert fill(h).startswith("Filled") and len(h.asked) == 2       # another chat asks again
    vault.update_entry(e.id, label="Work")
    assert fill(h).startswith("Filled") and len(h.asked) == 3       # an edit ended every yes


@needs_pro
def test_V_A_no_is_final_and_nothing_is_read_or_filled(tmp_path, on, store, order):
    add()
    h = make(tmp_path, on, order, answer="no")
    out = fill(h)
    assert "said no" in out and "read_secret" not in order and "Runtime.callFunctionOn" not in h.cdp.methods()


@needs_pro
def test_V_A3_audit_row_is_written_before_the_secret_is_read_and_holds_no_secret(tmp_path, on, store, order):
    add(seed=SEED)
    h = make(tmp_path, on, order)
    assert fill(h).startswith("Filled")
    assert order.index("audit:vault_fill:start") < order.index("read_secret")
    assert [r[0] for r in h.rows] == ["vault_fill", "vault_fill_result"]
    blob = json.dumps(h.rows)
    assert PW not in blob and SEED not in blob and "example.com" in blob and h.rows[0][1]["asked"] == "card"


@needs_pro
def test_V_A3_an_unwritable_audit_row_stops_the_fill(tmp_path, on, store, order):
    add()
    h = make(tmp_path, on, order, audit_ok=False)
    assert "could not be recorded" in fill(h) and "read_secret" not in order and "Runtime.callFunctionOn" not in h.cdp.methods()


def test_V_A4_the_always_flag_is_not_a_card_button_and_is_stored_in_the_entry(tmp_path, on, store, order):
    e = add()
    assert vault.update_entry(e.id, always=True).always is True
    src = (ROOT / "trigami" / "vault.py").read_text(encoding="utf-8")
    assert '("allow", "Allow for this chat"), ("no", "No")' in src and "always" not in src[src.index("def context_for"):src.index("def get_context")]


# ---- Q3 / V-F: what the model gets, screenshots, controlText ------------------------------------------------------------------------------
@needs_pro
def test_V_F6_the_model_never_gets_a_password_or_length(tmp_path, on, store, order):
    add(seed=SEED)
    h = make(tmp_path, on, order)
    out = fill(h)
    assert PW not in out and str(len(PW)) not in out and "login: example.com (sam)" in out and "Nothing has been sent" in out
    out2 = fill(h, part="code")
    assert SEED not in out2 and not re.search(r"\b\d{6}\b", out2)


@needs_pro
def test_V_F1_values_travel_only_as_arguments_of_one_call(tmp_path, on, store, order):
    add(seed=SEED)
    h = make(tmp_path, on, order)
    fill(h)
    carrying = [(m, p) for m, p, _s in h.cdp.calls if PW in json.dumps(p)]
    assert [m for m, _p in carrying] == ["Runtime.callFunctionOn"]
    params = carrying[0][1]
    assert PW not in params["functionDeclaration"] and PW in json.dumps(params["arguments"])
    assert "executionContextId" in params and "userGesture" not in params
    assert PW not in B.VAULT_FILL_FN


@needs_pro
def test_L9_isolated_world_has_no_universal_access_and_mode_must_be_web(tmp_path, on, store, order):
    add()
    h = make(tmp_path, on, order)
    fill(h)
    world = next(p for m, p, _ in h.cdp.calls if m == "Page.createIsolatedWorld")
    assert "grantUniveralAccess" not in world and "grantUniversalAccess" not in world
    assert "grantUniveralAccess" not in (ROOT / "trigami" / "browser.py").read_text(encoding="utf-8")
    for mode, own, kind in [("local", None, ""), ("web", Path("x"), ""), ("web", None, "edge")]:
        b = B.Browser("exe", tmp_path, mode, user_data_dir=own, profile_kind=kind)
        b.cdp, b.sid = FakeCdp(), "S"
        assert b.vault_ok() is False
        with pytest.raises(B.BrowserError):
            b.vault_fill(ORIGIN, "sign_in", "u", PW, "")
    # build 77 (deliberate): the extension path is allowed (encrypted hand-over, see tests/test_build77_ext.py); a browser that answers no path is refused
    h.br.vault_path = lambda: ""
    h.cdp.calls.clear()
    assert "own browser profile" in fill(h) and "Runtime.callFunctionOn" not in h.cdp.methods()


def test_L9_the_field_is_scrolled_into_view_before_the_cover_check():
    js = B.VAULT_FILL_FN
    assert js.index("scrollIntoView") < js.index("elementFromPoint")


@needs_pro
def test_unsupported_browsers_are_refused(tmp_path, on, store, order):
    add()
    h = make(tmp_path, on, order)
    h.br.profile_kind = "edge"
    assert "own browser profile" in fill(h)
    h.br.profile_kind = ""
    h.br.mode = "local"
    assert "own browser profile" in fill(h)
    assert "Runtime.callFunctionOn" not in h.cdp.methods()


@pytest.mark.parametrize("page", ["https://login.example.com", "http://example.com", "https://example.com:8443", "chrome-error://chromewebdata",
                                  "https://example.org"])
def test_V_M2_a_page_that_is_not_exactly_the_saved_origin_gets_no_fill_and_no_hint(tmp_path, on, store, order, page):
    add()
    h = make(tmp_path, on, order, origin=page)
    h.cdp.url = page + "/"
    out = fill(h)
    assert out.startswith("error:") and "Runtime.callFunctionOn" not in h.cdp.methods() and not h.asked and "example.com" not in out.replace("Filled", "")


@needs_pro
def test_V_M2_the_browser_origin_is_asked_now_and_must_agree_with_the_url(tmp_path, on, store, order):
    add()
    h = make(tmp_path, on, order)
    h.cdp.url = "https://evil.net/login"      # URL and security origin disagree
    assert "secure (https)" in fill(h) and "Runtime.callFunctionOn" not in h.cdp.methods()


@needs_pro
def test_Q3_a_filled_document_is_never_photographed_not_even_after_back(tmp_path, on, store, order):
    add()
    h = make(tmp_path, on, order)
    assert h.br.screenshot()[0] == b"png"               # fine before any fill
    fill(h)
    with pytest.raises(B.BrowserError, match="saved sign-in"):
        h.br.screenshot()
    assert "Page.captureScreenshot" not in h.cdp.methods()[h.cdp.methods().index("Runtime.callFunctionOn"):]
    h.cdp.loader = "L2"                                  # another document of the same origin: not filled, picture allowed
    assert h.br.screenshot()[0] == b"png"
    h.cdp.loader = "L1"                                  # back to the filled document (even a restored one): refused again
    with pytest.raises(B.BrowserError):
        h.br.screenshot()
    # a page restored from the back/forward cache with a NEW loader id still counts when it is of the filled origin
    h.br.cdp.call = lambda m, p=None, session="", timeout=15.0, _o=h.cdp.call: ({"entries": [{"id": 1}, {"id": 2}], "currentIndex": 1} if m == "Page.getNavigationHistory" else _o(m, p, session, timeout))
    h.cdp.loader = "L3"
    h.br._settle = lambda s: None
    h.br.back()
    with pytest.raises(B.BrowserError):
        h.br.screenshot()


@needs_pro
def test_Q3_the_screenshot_argument_reports_the_refusal_to_the_model(tmp_path, on, store, order):
    add()
    h = make(tmp_path, on, order)
    fill(h)
    h.bt.can_see = True
    out = h.bt._show({"url": ORIGIN + "/login", "title": "t", "text": "x"}, True)
    assert "picture could not be taken" in out


def test_Q3_the_snapshot_script_never_reads_a_live_value():
    assert not re.findall(r"[\w.]+\.value\b", B.EXTRACT_JS)
    assert "GA(el, 'value')" in B.EXTRACT_JS


# ---- H1: commands --------------------------------------------------------------------------------------------------------------------------
@needs_pro
def test_H1_no_fill_while_any_command_is_alive(tmp_path, on, store, order, monkeypatch):
    add()
    h = make(tmp_path, on, order)
    monkeypatch.setattr(vault, "shell_busy", lambda: True)
    assert "command started by Trigami" in fill(h) and "read_secret" not in order and "Runtime.callFunctionOn" not in h.cdp.methods()


def test_H1_shell_busy_counts_job_sets_and_app_children_but_not_the_browsers_own_tree(monkeypatch):
    monkeypatch.undo()
    from trigami.ui import procsweep
    me = os.getpid()
    monkeypatch.setattr(procsweep, "list_processes", lambda: {me: (1, "python.exe"), 50: (me, "msedge.exe"), 51: (50, "msedge.exe")})
    br = SimpleNamespace(proc=SimpleNamespace(pid=50))
    monkeypatch.setattr(B, "_LIVE", [br])
    assert vault.shell_busy() is False                   # only the browser's own tree is below the app
    monkeypatch.setattr(procsweep, "list_processes", lambda: {me: (1, "python.exe"), 50: (me, "msedge.exe"), 60: (me, "cmd.exe")})
    assert vault.shell_busy() is True                    # a command started by the app
    monkeypatch.setattr(procsweep, "list_processes", lambda: {me: (1, "python.exe"), 70: (me, "msedge.exe")})
    assert vault.shell_busy() is True                    # an image NAME is not trusted: a model can launch msedge.exe itself
    monkeypatch.setattr(procsweep, "list_processes", lambda: {})
    assert vault.shell_busy() is True                    # a lister that fails counts as busy
    monkeypatch.setattr(procsweep, "list_processes", lambda: {me: (1, "python.exe")})
    class Tb:
        jobs = SimpleNamespace(_jobs=[SimpleNamespace(active=lambda: 1)])
    tb = Tb()
    vault.watch_toolbox(tb)
    assert vault.shell_busy() is True                    # another chat's running command (its job set)


@needs_pro
def test_H1_the_filled_browser_is_closed_before_the_next_shell_runs(tmp_path, on, store, order):
    add()
    h = make(tmp_path, on, order)
    assert fill(h).startswith("Filled") and h.bt._browser is not None
    assert h.tb.shell({"command": "dir"}) == "ran"
    assert h.bt._browser is None                         # closed first


def test_H1_the_toolbox_shell_and_its_spec_are_both_wrapped(tmp_path):
    from trigami.tools import Toolbox
    tb = Toolbox(tmp_path)
    assert hasattr(tb.shell, "__wrapped__") and hasattr(tb.specs["shell"].func, "__wrapped__")


# ---- H2: CDP events --------------------------------------------------------------------------------------------------------------------------
class ScriptedWs:
    def __init__(self, messages):
        self.q = [json.dumps(m) for m in messages]
        self.sent = []

    def send_text(self, t):
        self.sent.append(t)

    def recv_text(self):
        if not self.q:
            raise C.CdpError("done")
        return self.q.pop(0)

    def settimeout(self, t):
        pass

    def close(self):
        pass


def test_H2_stored_events_are_scrubbed_and_handled_ones_are_not_kept():
    redact.register(PW, pinned=True)
    seen = []
    ws = ScriptedWs([
        {"method": "Fetch.requestPaused", "params": {"requestId": "1", "request": {"url": "https://example.com/login", "postData": f"u=sam&p={PW}",
                                                                                   "headers": {"Cookie": "sid=abc123def456", "Authorization": "Bearer xyz"}}}},
        {"method": "Runtime.consoleAPICalled", "params": {"type": "error", "args": [{"value": PW}]}},
        {"method": "Page.frameNavigated", "params": {"frame": {"url": f"https://example.com/?echo={PW}", "note": PW, "postData": "p=" + PW}}},
        {"id": 1, "result": {}},
    ])
    cdp = C.Cdp(ws)
    cdp.handler = lambda ev: seen.append(ev)
    cdp.call("Page.enable")
    assert [e["method"] for e in seen] == ["Fetch.requestPaused", "Runtime.consoleAPICalled", "Page.frameNavigated"]   # the handler saw them raw
    assert PW in json.dumps(seen[0])
    kept = json.dumps(cdp.events)
    assert PW not in kept and "postData" not in kept and "abc123def456" not in kept and "Bearer xyz" not in kept
    assert [e["method"] for e in cdp.events] == ["Page.frameNavigated"]


def test_H2_wait_event_does_not_return_or_keep_a_raw_event():
    redact.register(PW, pinned=True)
    ws = ScriptedWs([{"method": "Page.frameNavigated", "params": {"frame": {"note": PW}}}, {"method": "Page.loadEventFired", "params": {"t": 1}}])
    cdp = C.Cdp(ws)
    assert cdp.wait_event("Page.loadEventFired", timeout=2) == {"t": 1}
    assert PW not in json.dumps(cdp.events)


def test_H2_a_failed_secret_call_says_nothing_the_browser_wrote():
    ws = ScriptedWs([{"id": 1, "error": {"message": f"bad argument {PW}"}}])
    cdp = C.Cdp(ws)
    with pytest.raises(C.CdpError) as ei:
        cdp.call_quiet("Runtime.callFunctionOn", {"arguments": [{"value": PW}]})
    assert str(ei.value) == C.QUIET_FAILURE and PW not in str(ei.value)
    redact.register(PW, pinned=True)
    ws2 = ScriptedWs([{"id": 1, "error": {"message": f"bad argument {PW}"}}])
    with pytest.raises(C.CdpError) as ei2:
        C.Cdp(ws2).call("Runtime.evaluate")
    assert PW not in str(ei2.value)


def test_V_F9_console_problems_are_scrubbed_when_noted():
    redact.register(PW, pinned=True)
    b = B.Browser("exe", Path("."), "web")
    b.cdp = FakeCdp()
    b._note_problem({"method": "Runtime.consoleAPICalled"}, {"type": "error", "args": [{"value": f"login failed for {PW}"}]})
    b._note_problem({"method": "Runtime.exceptionThrown"}, {"exceptionDetails": {"exception": {"description": f"Error {PW}"}}})
    assert PW not in " ".join(b.problems) and len(b.problems) == 2


# ---- M4: redact -----------------------------------------------------------------------------------------------------------------------------
def test_M4_pinned_values_survive_clear_registered_and_html_spelling_is_scrubbed():
    v = "p<a>s&s\"w'ord-" + secrets.token_hex(3)
    assert redact.register(v, pinned=True) and redact.register("plain-temp-value") is True
    redact.clear_registered()
    assert redact.is_registered(v) and not redact.is_registered("plain-temp-value")
    import html
    for spelling in (v, html.escape(v), html.escape(v, quote=False)):
        assert v not in redact.scrub(f"echo {spelling} end") and spelling not in redact.scrub(f"echo {spelling} end")
    redact.unregister(v)
    assert not redact.is_registered(v)


def test_M4_too_short_values_are_not_registered_and_say_so():
    assert redact.register("abc", pinned=True) is False
    assert redact.MIN_REGISTERED == 4 and redact.PLACEHOLDER == "[redacted]"


@needs_pro
def test_M4_a_failed_registration_stops_the_fill(tmp_path, on, store, order, monkeypatch):
    add()
    h = make(tmp_path, on, order)
    monkeypatch.setattr(redact, "register", lambda *a, **k: False)
    out = fill(h)
    assert "could not be completed" in out and "Runtime.callFunctionOn" not in h.cdp.methods()


def test_M4_page_text_and_the_sse_bus_and_provider_messages_never_carry_a_registered_value(tmp_path, on, store, order):
    from trigami.providers.metered import MeteredProvider
    from trigami.ui.sse import Broadcaster
    add()
    h = make(tmp_path, on, order)
    fill(h)
    shown = h.bt._show({"url": ORIGIN, "title": f"hi {PW}", "text": f"your password {PW} was wrong", "links": [{"text": PW, "href": ORIGIN + "/?p=" + PW}],
                        "fields": [], "controls": [], "forms": []}, False)
    assert PW not in shown
    bus = Broadcaster()
    bus.publish("x", {"t": f"typed {PW}"})
    assert PW not in "".join(t for _i, _k, t in bus._ring)
    seen = {}

    class Inner:
        sampling = None

        def chat(self, messages, tools, **kw):
            seen["m"] = json.dumps(messages)
            return SimpleNamespace(prompt_tokens=1, timings={}, text="", tool_calls=[])
    MeteredProvider(Inner(), "m", home=on).chat([{"role": "user", "content": f"my pw is {PW}"}], None)
    assert PW not in seen["m"]


@needs_pro
def test_M4_the_audit_and_every_text_the_vault_writes_hold_no_secret(tmp_path, on, store, order):
    from trigami.audit import AuditLog
    e = add(seed=SEED)
    log = tmp_path / "audit.jsonl"
    al = AuditLog(log)
    h = make(tmp_path, on, order)
    h.ctx.audit = lambda k, **f: al.event(k, **f)
    fill(h)
    fill(h, part="code")
    assert PW not in log.read_text(encoding="utf-8") and SEED not in log.read_text(encoding="utf-8")
    assert "vault_fill" in log.read_text(encoding="utf-8")


# ---- M5: forms ---------------------------------------------------------------------------------------------------------------------------------
def test_M5_the_fill_script_checks_action_formaction_and_method_and_refuses_signup():
    js = B.VAULT_FILL_FN
    assert "'post'" in js and "get_form" in js and "formaction" in js and "GA(f, 'action')" in js and "cross_site" in js
    assert "FORMOF" in js and "FELEMS" in js          # the form is found through the input's own form and the form's elements, never form.<name>
    assert "signup" in js and "new-password" in js and "window.top !== window" in js and "location.origin !== expected" in js
    assert "'https:'" in js and "document.baseURI" in js


@needs_pro
def test_M5_click_and_submit_in_a_filled_document_run_the_form_guard_in_the_isolated_world(tmp_path, on, store, order):
    add()
    h = make(tmp_path, on, order)
    h.br._tg_attr = "data-tg-x"
    fill(h)
    h.cdp.calls.clear()
    h.br.click_tag("c1", "sig")
    evals = [(m, p) for m, p, _ in h.cdp.calls if m == "Runtime.evaluate"]
    assert evals and evals[0][1].get("contextId") == 7 and "VOK" in evals[0][1]["expression"] and json.dumps(ORIGIN) in evals[0][1]["expression"]
    h.cdp.eval_result = "blocked"
    with pytest.raises(B.BrowserError, match="another website"):
        h.br.submit_tag("c1", "sig")
    h.cdp.loader = "L9"                                # a document that did not receive a fill: the normal path, no isolated world
    h.cdp.calls.clear()
    h.cdp.eval_result = "ok"
    h.br.click_tag("c1", "sig")
    assert all(p.get("contextId") is None for m, p, _ in h.cdp.calls if m == "Runtime.evaluate")


# ---- M6: profile ---------------------------------------------------------------------------------------------------------------------------------
def test_M6_preferences_are_written_into_the_throwaway_profile(tmp_path):
    b = B.Browser("exe", tmp_path, "web")
    b.profile = tmp_path / "p-x"
    b._write_prefs()
    prefs = json.loads((tmp_path / "p-x" / "Default" / "Preferences").read_text(encoding="utf-8"))
    assert prefs["profile"]["password_manager_enabled"] is False and prefs["profile"]["password_manager_leak_detection"] is False
    assert prefs["credentials_enable_service"] is False and prefs["autofill"]["profile_enabled"] is False and prefs["autofill"]["credit_card_enabled"] is False


def test_M6_flags_only_for_the_throwaway_profile_and_never_an_insecure_certificate_flag(tmp_path, monkeypatch):
    seen = []

    class FakeProc:
        pid = 1

        def poll(self):
            return None

    monkeypatch.setattr(B, "launch_pipe", lambda args, **kw: (seen.append(args), (FakeProc(), SimpleNamespace(close=lambda: None)))[1])
    monkeypatch.setattr(B.Browser, "_connect", lambda self: None)
    monkeypatch.setattr(B, "_LIVE", [])
    b = B.Browser("exe", tmp_path / "par", "web")
    b.start()
    assert any(a.startswith("--disable-features=") and "PasswordLeakDetection" in a and "BackForwardCache" in a for a in seen[0]) and "--password-store=basic" in seen[0]
    b.proc = None
    b.close()
    own = tmp_path / "own"
    own.mkdir()
    b2 = B.Browser("exe", tmp_path / "par", "web", user_data_dir=own, profile_kind="edge")
    b2.start()
    assert not any(a.startswith("--disable-features=") or a == "--password-store=basic" for a in seen[1])
    b2.proc = None
    src = (ROOT / "trigami" / "browser.py").read_text(encoding="utf-8")
    for flag in ("--ignore-certificate-errors", "--allow-insecure-localhost", "--allow-running-insecure-content", "--disable-web-security"):
        assert flag not in src


def test_M6_leftover_profiles_are_swept_once_per_process_but_live_and_new_ones_are_kept(tmp_path, monkeypatch):
    par = tmp_path / "par"
    old, young, live = par / "p-old", par / "p-new", par / "p-live"
    for d in (old, young, live):
        d.mkdir(parents=True)
    past = time.time() - 3600
    os.utime(old, (past, past)), os.utime(live, (past, past))
    monkeypatch.setattr(B, "_SWEPT", set())
    monkeypatch.setattr(B, "_LIVE", [SimpleNamespace(profile=live)])
    assert B.sweep_profiles(par) == 1
    assert not old.exists() and young.exists() and live.exists()
    assert B.sweep_profiles(par) == 0                     # once per process and folder


@pytest.mark.skipif(not B.find_browser(), reason="needs Microsoft Edge or Chrome on this computer (headless, run on DEVBOX only)")
def test_M6_preferences_survive_a_real_start(tmp_path):
    b = B.Browser(B.find_browser(), tmp_path / "par", "web")
    b.start()
    prof = b.profile
    try:
        time.sleep(2)
        b.cdp.send("Browser.close")
        for _ in range(40):
            if b.proc.poll() is not None:
                break
            time.sleep(0.25)
        time.sleep(1)
        prefs = json.loads((prof / "Default" / "Preferences").read_text(encoding="utf-8"))
        assert prefs["profile"]["password_manager_enabled"] is False and prefs["profile"]["password_manager_leak_detection"] is False
        assert prefs["credentials_enable_service"] is False and prefs["autofill"]["credit_card_enabled"] is False
    finally:
        b.close()
    assert not prof.exists()                              # deleted at close


# ---- M8: desktop control ---------------------------------------------------------------------------------------------------------------------
@needs_pro
def test_M8_no_fill_and_no_admin_while_desktop_control_is_on(tmp_path, on, store, order, monkeypatch):
    add()
    h = make(tmp_path, on, order)
    vault.set_desktop_control_active(True)
    assert "desktop control" in fill(h) and "Runtime.callFunctionOn" not in h.cdp.methods()
    app = SimpleNamespace(home=on, bind_host="127.0.0.1")
    with pytest.raises(ApiError) as ei:
        vault_api.get_entries(app, SimpleNamespace(body=None, path="/api/vault/entries"))
    assert ei.value.status == 409
    assert vault_api.post_switch(app, SimpleNamespace(body={"on": False}, path="x"))[1]["enabled"] is False   # turning it off always works
    vault.set_desktop_control_active(False)
    assert vault.desktop_control_active() is False


def test_M8_a_desktop_module_that_exists_and_cannot_answer_counts_as_on(monkeypatch):
    mod = SimpleNamespace(active=lambda: 1 / 0)
    monkeypatch.setitem(sys.modules, "trigami.desktop", mod)
    assert vault.desktop_control_active() is True
    mod.active = lambda: False
    assert vault.desktop_control_active() is False


# ---- the model-facing action ------------------------------------------------------------------------------------------------------------------------
@needs_pro
def test_the_login_action_is_listed_only_while_the_vault_is_on_and_at_full_level(tmp_path, on, store, order):
    h = make(tmp_path, on, order)
    spec = h.bt._browse_spec()
    assert "login" in spec.parameters["properties"]["action"]["enum"] and "you never see the password" in spec.description
    vault.set_enabled(on, False)
    off = h.bt._browse_spec()
    assert "login" not in off.parameters["properties"]["action"]["enum"] and "login" not in off.description.replace("logins", "")
    h.bt.full_tools = False
    assert "login" not in h.bt._browse_spec().parameters["properties"]["action"]["enum"]
    assert "login" in B.BROWSE_ACTIONS and "login" in B.FULL_ACTIONS and {"login", "part"} <= set(B.BROWSE_ARGS) and B.TARGET_KEYS == ("control", "link", "field")


def test_login_needs_the_full_level_and_the_args_belong_to_login_only(tmp_path, on, store, order):
    add()
    h = make(tmp_path, on, order)
    h.bt.level_fn = lambda: "look"
    assert "Full web browsing" in fill(h) or "Pro feature" in fill(h)
    h.bt.level_fn = lambda: "full"
    assert "belong to the login action" in h.bt.browse({"action": "scroll", "login": 1})


def test_the_page_read_names_a_matching_login_by_handle_only(tmp_path, on, store, order):
    add("sam", label="Home"), add("pat", address="https://other.org")
    h = make(tmp_path, on, order)
    out = h.bt._show({"url": ORIGIN + "/login", "title": "t", "text": "Sign in"}, False)
    assert 'login: example.com (Home)' in out and "other.org" not in out and PW not in out
    assert out.index("[END OF UNTRUSTED WEB PAGE]") < out.index("A saved login is available")
    out2 = h.bt._show({"url": "https://login.example.com/", "title": "t", "text": "Sign in"}, False)
    assert "saved login" not in out2.lower()                  # no hint on a page that is not an exact match
    vault.set_enabled(on, False)
    assert "saved login" not in h.bt._show({"url": ORIGIN + "/", "title": "t", "text": "x"}, False).lower()


@needs_pro
def test_several_matches_need_a_number(tmp_path, on, store, order):
    add("sam"), add("pat")
    h = make(tmp_path, on, order)
    assert "number shown on the page" in fill(h)
    assert fill(h, login=1).startswith("Filled") and "as pat" in h.asked[-1] and "as sam" not in h.asked[-1]   # the list is sorted: pat, sam
    assert "number shown" in fill(h, login=9)
    assert "number shown" in fill(h, login=True)


@pytest.mark.parametrize("reason", ["no_field", "no_form", "ambiguous", "cross_site", "signup", "frame", "get_form", "no_code", "changed"])
@needs_pro
def test_page_refusals_become_fixed_sentences(tmp_path, on, store, order, reason):
    add(seed=SEED)
    h = make(tmp_path, on, order, fill_result={"ok": False, "reason": reason})
    out = fill(h)
    assert out == "error: " + vault.REASONS[reason]
    h.cdp.fill_result = {"ok": False, "reason": "<script>PW leaked</script>"}
    assert fill(h) == "error: " + vault.REASONS["failed"]


def test_totp_is_the_rfc_6238_code():
    assert vault.totp("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", 59, 0) == "287082"      # RFC 6238 test vector (SHA-1), last six digits
    assert vault.parse_seed("otpauth://totp/x?secret=JBSWY3DPEHPK3PXP&issuer=y")[0] == "JBSWY3DPEHPK3PXP"
    assert vault.parse_seed("otpauth://totp/x?secret=JBSWY3DPEHPK3PXP&digits=8")[0] == ""
    assert vault.parse_seed("jbsw y3dp-ehpk 3pxp")[0] == "JBSWY3DPEHPK3PXP" and vault.parse_seed("not base32!")[0] == ""


@needs_pro
def test_the_one_time_code_is_registered_and_never_returned(tmp_path, on, store, order):
    add(seed=SEED)
    h = make(tmp_path, on, order, fill_result={"ok": True, "filled": ["code"]})
    out = fill(h, part="code")
    code = vault.totp(SEED)
    sent = next(p for m, p, _ in h.cdp.calls if m == "Runtime.callFunctionOn")
    assert out.startswith("Filled in the one-time code") and code not in out
    assert {"value": code} in sent["arguments"] and {"value": PW} not in sent["arguments"]
    assert redact.is_registered(code)
    h2 = make(tmp_path, on, order)
    e2 = add(user="nocode", address="https://b.org")
    h2.cdp.origin, h2.cdp.url = "https://b.org", "https://b.org/x"
    assert "no one-time code" in fill(h2, part="code")


# ---- V-X: routes and Settings ------------------------------------------------------------------------------------------------------------------------
def test_V_X1_every_route_is_local_only_with_a_strict_name_and_none_is_remote_ok():
    for entry in vault_api.ROUTES:
        flags = set(entry[3]) if len(entry) == 4 else set()
        assert "remote_ok" not in flags, entry[:2]
    # build 73: no route reveals or exports a secret (row() has no such field); build 77: only what widens use is strict (group 6)
    assert {n for n in localaccess.STRICT_ALWAYS if n.startswith("vault:")} == {"vault:switch_on", "vault:switches_on", "vault:unlock_all",
                                                                                 "vault:level_raise", "vault:delete_all"}
    assert ":" in localaccess.strict("vault", "list")
    src = (ROOT / "trigami" / "ui" / "vault_api.py").read_text(encoding="utf-8")
    assert "remote_ok" in src.split("ROUTES = [")[0] and "remote_ok" not in src.split("ROUTES = [")[1]   # only the docstring says it
    assert "vault_api" in ui_api.PLUGIN_MODULES


def test_V_X1_a_home_request_follows_the_switch_and_the_get_list(on):
    """Build 73: with the switch on, a home device acts like the screen on the vault routes (the two reads are in HOME_READS); with it
    off, or from another network, nothing is allowed."""
    import trigami.home_trust as ht
    app = SimpleNamespace(home=on, bind_host="127.0.0.1")
    try:
        console_link.set_request_remote(True)
        console_link.set_request_home(True)
        for state, want in ((False, False), (True, True)):
            ht.set(on, state)
            for method, what in (("GET", "vault:status"), ("GET", "vault:list"), ("POST", "vault:add"), ("PUT", "vault:replace_password"),
                                 ("DELETE", "vault:delete"), ("POST", "vault:switch_off")):
                console_link.set_request_method(method)
                assert localaccess.acts_as_local(app, what) is want, (state, what)
        for what in ("vault:delete_all", "vault:switch_on", "vault:unlock_all"):  # build 77: widening stays at the screen even with the switch on
            console_link.set_request_method("POST")
            assert localaccess.acts_as_local(app, what) is False, what
        ht.set(on, True)
        console_link.set_request_method("GET")
        assert localaccess.acts_as_local(app, "vault:preview") is False  # a GET that is not a listed read
        console_link.set_request_home(False)  # a proxy or another network
        console_link.set_request_method("POST")
        assert localaccess.acts_as_local(app, "vault:add") is False
    finally:
        console_link.set_request_remote(None)
        console_link.set_request_home(False)
        console_link.set_request_method("")


@pytest.mark.parametrize("home_net", [False])
def test_V_X1_a_remote_request_is_refused_for_every_method_off_the_home_network(on, store, home_net):
    app = SimpleNamespace(home=on, bind_host="127.0.0.1")
    import trigami.home_trust as ht
    ht.set(on, True)
    console_link.set_request_remote(True)
    console_link.set_request_home(home_net)
    try:
        for method, fn, body in [("GET", vault_api.get_status, None), ("GET", vault_api.get_entries, None), ("POST", vault_api.post_add, {"address": ORIGIN}),
                                 ("POST", vault_api.post_switch, {"on": True}), ("DELETE", vault_api.delete_all, None)]:
            console_link.set_request_method(method)
            with pytest.raises(ApiError) as ei:
                fn(app, SimpleNamespace(body=body, path="/api/vault/x", query={}))
            assert ei.value.status == 403, fn.__name__
        for fn in (vault_api.put_entry, vault_api.put_password, vault_api.put_seed, vault_api.delete_entry):
            console_link.set_request_method("PUT")
            with pytest.raises(ApiError) as ei:
                fn(app, SimpleNamespace(body={"password": PW}, path="x", query={}), "0123456789abcdef")
            assert ei.value.status == 403
    finally:
        console_link.set_request_remote(None)
        console_link.set_request_home(False)
        console_link.set_request_method("")


def test_V_X_the_routes_add_list_change_and_delete_without_ever_returning_a_secret(on, store):
    app = SimpleNamespace(home=on, bind_host="127.0.0.1")
    req = lambda body=None: SimpleNamespace(body=body, path="x", query={})  # noqa: E731
    assert vault_api.get_status(app, req())[1]["enabled"] is True
    _, out = vault_api.post_add(app, req({"address": "bücher.de", "username": "sam", "password": PW, "seed": SEED, "label": "Books"}))
    row = out["entry"]
    assert row["address"] == "https://xn--bcher-kva.de" and row["has_totp"] is True and PW not in json.dumps(out) and SEED not in json.dumps(out)
    assert vault_api.post_preview(app, req({"address": "http://x.com"}))[1]["ok"] is False
    _, lst = vault_api.get_entries(app, req())
    assert PW not in json.dumps(lst) and len(lst["entries"]) == 1
    assert vault_api.put_entry(app, req({"always": True}), row["id"])[1]["entry"]["always"] is True
    with pytest.raises(ApiError):
        vault_api.put_entry(app, req({"always": "yes"}), row["id"])
    vault_api.put_password(app, req({"password": PW2}), row["id"])
    assert json.loads(store.d[f"secret:{row['id']}"])["password"] == PW2
    with pytest.raises(ApiError):
        vault_api.put_password(app, req({"password": "x"}), row["id"])
    assert vault_api.delete_entry(app, req(), row["id"])[1]["ok"] is True and not store.d


def test_V_X_the_switch_needs_the_confirm_and_a_credential_manager(home, store):
    app = SimpleNamespace(home=home, bind_host="127.0.0.1")
    with pytest.raises(ApiError) as ei:
        vault_api.post_switch(app, SimpleNamespace(body={"on": True}, path="x", query={}))
    assert ei.value.status == 400
    assert vault_api.post_switch(app, SimpleNamespace(body={"on": True, "understood": True}, path="x", query={}))[1]["enabled"] is True
    with pytest.raises(ApiError):                          # a write while it is off
        vault_api.delete_all(SimpleNamespace(home=home / "other", bind_host="127.0.0.1"), SimpleNamespace(body=None, path="x", query={}))


def test_V_X4_vault_data_is_in_no_other_route_or_snapshot():
    for p in (ROOT / "trigami" / "ui").glob("*.py"):
        if p.name in ("vault_api.py", "api.py"):
            continue
        assert "trigami.vault" not in p.read_text(encoding="utf-8") and "from .. import vault" not in p.read_text(encoding="utf-8") or p.name == "broker.py", p.name


def test_V_X5_settings_section_text_is_plain_and_has_no_show_or_copy_button():
    js = (ROOT / "trigami" / "ui" / "static" / "vault.js").read_text(encoding="utf-8")
    assert "password" in re.search(r'var TITLE = "([^"]+)"', js).group(1).lower()
    assert "innerHTML" not in js and 'type: "password"' in js and "autocomplete: \"new-password\"" in js
    assert not re.search(r'text: "(Show|Copy|Reveal)', js)
    assert 'tab: "safety"' in js and "settingsSections.push" in js
    assert 'src="/vault.js"' in (ROOT / "trigami" / "ui" / "static" / "index.html").read_text(encoding="utf-8")


def test_the_card_goes_to_telegram_with_real_buttons():
    from trigami.ui import phone
    assert "vault.fill" not in phone.PC_ONLY_RULES
    text, reviewable = phone.build_message({"rule": "vault.fill", "tool": "browse", "reason": "Trigami wants to sign in to example.com as sam.", "args_text": "",
                                            "choices": [{"id": "allow", "label": "Allow for this chat"}, {"id": "no", "label": "No"}], "timeout_s": 120}, "p")
    assert reviewable and "example.com" in text


# ---- ship gate: the real Credential Manager and the real sandbox ---------------------------------------------------------------------------------------
@pytest.mark.skipif(sys.platform != "win32", reason="Windows Credential Manager")
def test_real_credential_manager_round_trip_and_listing_under_a_unique_test_name():
    from trigami.share.secret_store import WindowsCredentials
    service = "Trigami vault TEST " + secrets.token_hex(6)
    st = WindowsCredentials(service)
    names = ["meta:aaaa", "meta:bbbb", "secret:aaaa"]
    try:
        for n in names:
            st.set(n, "v-" + n)
        assert st.get("meta:aaaa") == "v-meta:aaaa"
        keystore.use_vault_store(st)
        got = sorted(keystore.vault_accounts("meta:"))
        assert got == ["meta:aaaa", "meta:bbbb"]            # names only, no secret record, nothing from another service
        assert keystore.vault_accounts("secret:") == ["secret:aaaa"]
    finally:
        keystore.use_vault_store(None, probed=False)
        for n in names:
            st.delete(n)
    assert all(st.get(n) is None for n in names)


@pytest.mark.skipif(sys.platform != "win32" or os.environ.get("TRIGAMI_REAL_SANDBOX_TEST") != "1",
                    reason="ship gate: set TRIGAMI_REAL_SANDBOX_TEST=1 on a Windows desktop session (it runs a real command under the sandbox's restricted token)")
@pytest.mark.parametrize("network", [False, True])
def test_SHIP_GATE_a_sandboxed_command_cannot_read_vault_entries(network, monkeypatch, tmp_path):
    """A command under the sandbox's restricted token must not be able to call CredReadW for a vault entry (the target is made up for the
    test and removed afterwards). If it CAN, the vault must stay off: the test fails and says so. The probe is a native Python process
    (the sandboxed Windows PowerShell cannot even start on some computers, so it cannot be the probe)."""
    import shutil
    import subprocess
    import tempfile
    from trigami import sandbox
    from trigami.share.secret_store import WindowsCredentials
    if not sandbox.availability().ok:
        pytest.skip("the Windows sandbox is not available here")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))  # the run's `trigami-sandbox-vault-gate` temp folder lands here, not in the real profile (NEXT_BUILD 212)
    py = getattr(sys, "_base_executable", sys.executable)
    service = "Trigami vault TEST " + secrets.token_hex(6)
    st = WindowsCredentials(service)
    work = Path(os.environ["USERPROFILE"]) / (".trigami-vault-gate-" + secrets.token_hex(4))
    work.mkdir()
    sbhome = Path(tempfile.mkdtemp(prefix="vault-gate-home-"))
    code = ("import ctypes\n"
            "a = ctypes.WinDLL('advapi32', use_last_error=True)\n"
            "p = ctypes.c_void_p()\n"
            "ok = a.CredReadW(%r, 1, 0, ctypes.byref(p))\n"
            "print('GATE_READ_OK' if ok else 'GATE_READ_BLOCKED err=%%d' %% ctypes.get_last_error())\n") % (service + ":meta:gate",)
    (work / "probe.py").write_text(code, encoding="utf-8")
    try:
        st.set("meta:gate", "gate-test-value")
        free = subprocess.run([py, "-I", str(work / "probe.py")], capture_output=True, text=True, timeout=60).stdout
        assert "GATE_READ_OK" in free, "the probe does not work outside the sandbox: " + free[:200]
        r = sandbox.run_windows([py, "-I", str(work / "probe.py")], cwd=str(work), env=dict(os.environ), timeout=60, rw=[work], ro=[],
                                network=network, home=sbhome, key="vault-gate")
        out = r.stdout.decode(errors="replace").strip()
        print("SHIP GATE RESULT (sandboxed, network allowed=%s): %s" % (network, out))
        assert "GATE_READ_OK" not in out, "a sandboxed command CAN read vault entries: the vault must stay off"
        assert "GATE_READ_BLOCKED" in out, "inconclusive (the probe did not run to the end): " + out[:200] + r.stderr.decode(errors="replace")[:200]
    finally:
        st.delete("meta:gate")
        sandbox.revoke(sbhome)
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(sbhome, ignore_errors=True)
    assert st.get("meta:gate") is None


def test_the_memory_store_is_used_under_the_test_flag_and_never_the_real_credential_manager(monkeypatch):
    keystore.use_vault_store(None, probed=False)
    try:
        monkeypatch.setenv("TRIGAMI_TEST_MEMORY_STORE", "1")
        st = keystore.vault_store()
        assert st is not None and type(st).__name__ == "_MemoryVault" and st.kind == keystore.VAULT_KIND
        st.set("meta:x", "1")
        assert keystore.vault_accounts("meta:") == ["meta:x"]
    finally:
        keystore.use_vault_store(None, probed=False)


def test_status_is_readable_under_desktop_control_so_the_page_can_say_why(on, store):
    vault.set_desktop_control_active(True)
    app = SimpleNamespace(home=on, bind_host="127.0.0.1")
    assert vault_api.get_status(app, SimpleNamespace(body=None, path="x", query={}))[1]["desktop_control"] is True


@needs_pro
def test_login_before_any_page_is_open_says_so(tmp_path, on, store, order):
    add()
    h = make(tmp_path, on, order)
    h.bt._browser = None
    assert "Open the sign-in page first" in fill(h)


@pytest.mark.parametrize("kind,asks", [("job", True), ("screen", False), ("phone", False)])
@needs_pro
def test_Q2_low_after_a_sign_in_a_job_asks_before_posts_deletes_and_other_websites(tmp_path, on, store, order, kind, asks, monkeypatch):
    from trigami.ui.broker import NEVER_AUTO_RULES
    monkeypatch.setattr(B, "_is_global", lambda host, cache: True)   # no name lookup in a test
    e = add()
    vault.update_entry(e.id, always=True)
    h = make(tmp_path, on, order, kind=kind)
    assert fill(h).startswith("Filled")
    h.cdp.loader = "L2"                                       # the sign-in went through: a new document of the same origin
    h.bt._form_of = lambda item: {"method": "post"}
    h.bt._page.controls = [{"n": 1, "text": "Delete account", "form": 0, "sig": "s"}]
    h.bt._page.url = ORIGIN + "/home"
    h.br.goto = lambda url: None
    h.br.click_tag = lambda tag, sig="": None
    h.br.snapshot = lambda: {"url": ORIGIN + "/home", "title": "t", "text": "x"}
    n0 = len(h.asked)
    h.bt.browse({"action": "click", "control": 1})
    h.bt.browse({"action": "open", "url": "https://other.example.org/"})
    assert len(h.asked) == n0   # build 77 (deliberate): no vault.after card any more, in any kind
    if asks:   # a job run: refused at once, the person is told once (tests/test_build77_vault_core.py has the full table)
        assert "nobody is watching" in h.bt.browse({"action": "open", "url": "https://other.example.org/"})
        h.bt._page.controls = [{"n": 1, "text": "Delete account", "form": 0, "sig": "s"}]
        assert "nobody is watching" in h.bt.browse({"action": "click", "control": 1})
    assert "vault.after" in NEVER_AUTO_RULES and "vault.fill" in NEVER_AUTO_RULES


# ---- build 69, package S4: stricter rules, wiring, backstop, fetch_url, uninstall ------------------------------------------------------
def test_S4_a_sign_in_box_outside_a_form_is_refused_with_a_plain_reason():
    assert "'no_form'" in B.VAULT_FILL_FN and "if (!f) return 'no_form'" in B.VAULT_FILL_FN
    assert vault.REASONS["no_form"] == "The sign-in box is not inside a form, so it was not filled."


@pytest.mark.parametrize("page", ["https://login.example.com", "https://example.com:8443", "http://example.com"])
@needs_pro
def test_S4_only_the_exact_address_is_filled_and_the_reason_is_plain(tmp_path, on, store, order, page):
    add()
    h = make(tmp_path, on, order, origin=page, loader="L9")
    h.cdp.url = page + "/login"
    out = fill(h)
    assert out.startswith("error: ") and "Runtime.callFunctionOn" not in h.cdp.methods() and "read_secret" not in order
    assert out in ("error: " + vault.REASONS["no_match"], "error: " + vault.REASONS["not_https"])


@needs_pro
def test_S4_a_running_command_refuses_with_a_plain_reason_and_reads_nothing(tmp_path, on, store, order, monkeypatch):
    add()
    h = make(tmp_path, on, order)
    monkeypatch.setattr(vault, "shell_busy", lambda: True)
    assert fill(h) == "error: " + vault.REASONS["shell_running"]
    assert "read_secret" not in order and "Runtime.callFunctionOn" not in h.cdp.methods()


@pytest.mark.parametrize("origin,job,kind", [("ui", False, "screen"), ("tui", False, "screen"), ("telegram", False, "phone"), ("schedule", False, "schedule"), ("ui", True, "job"),
                                             ("job", False, "job"), ("mcp", False, "worker"), ("bench", False, "unknown"), ("", False, "unknown")])
def test_S4_the_run_kind_comes_from_who_started_the_run(origin, job, kind):
    assert vault.kind_for_run(SimpleNamespace(), origin, job) == kind


def test_S4_only_the_telegram_origin_makes_a_phone_run(monkeypatch):
    from trigami.ui import telegram_api
    app = SimpleNamespace()
    monkeypatch.setattr(telegram_api, "run_origin", lambda a: "telegram")
    assert vault.kind_for_run(app, "telegram") == "phone"      # the origin is explicit
    assert vault.kind_for_run(app, "ui") == "screen"           # a screen run is never upgraded to a phone run
    assert vault.kind_for_run(app, "schedule") == "schedule"   # a schedule never becomes a phone run


def test_S4_the_session_hands_the_context_to_the_browser_and_unset_means_unknown(tmp_path, on, store, order):
    from trigami import session as S
    for given in (None, lambda: "x"):
        tb = SimpleNamespace(browser=SimpleNamespace(vault_ctx="unset", full_tools=False, specs=lambda: []), specs={})
        settings = SimpleNamespace(browse_engine="duckduckgo", browse_page_cap=1, browse_level="off")
        S._attach_pages(SimpleNamespace(), tmp_path, settings, tb, None, None, given)
        assert tb.browser.vault_ctx is given
    h = make(tmp_path, on, order, kind="schedule")
    app = SimpleNamespace(home=on, broker=SimpleNamespace(braveheart=False), chats=SimpleNamespace(record={"id": "c9"}))
    ctx = vault.context_for(app, "r1", "c9", vault.kind_for_run(app, "schedule"))
    assert ctx.kind == "schedule" and ctx.chat_id == "c9" and vault.get_context(h.bt).kind == "schedule"


def test_S4_the_runner_builds_a_context_with_the_runs_kind(tmp_path, on, monkeypatch):
    from trigami.ui import runner as R
    import threading
    for origin, kind in (("schedule", "schedule"), ("ui", "screen")):
        run = SimpleNamespace(job_active=False, _job_thread=None, _last_origin=origin, _cancel_requested=threading.Event())
        app = SimpleNamespace(home=on, broker=SimpleNamespace(braveheart=False), chats=SimpleNamespace(record={"id": "chat-7"}))
        ctx = R.Runner._login_context(run, app, "run1")()
        assert isinstance(ctx, vault.Context) and ctx.kind == kind and ctx.chat_id == "chat-7"


def test_S4_a_provider_that_is_not_metered_never_gets_a_filled_value(tmp_path):
    from trigami.agent import Agent
    from trigami.executor import Executor
    from trigami.policy import Policy
    from trigami.providers.base import AssistantTurn
    from trigami.tools import Toolbox
    seen = {}

    class Raw:
        sampling = None

        def chat(self, messages, tools, **kw):
            seen["m"] = json.dumps(messages)
            return AssistantTurn(text="Done: nothing to do.")

        def close(self):
            pass
    assert redact.register(PW, pinned=True)
    try:
        ex = Executor(Policy(tmp_path), Toolbox(tmp_path, trust_env=False), lambda *a: False)
        Agent(Raw(), ex, tool_mode="native").run(f"my login password is {PW}")
        assert "m" in seen and PW not in seen["m"] and "my login password is" in seen["m"]
    finally:
        redact.unregister(PW)


@needs_pro
def test_S4_fetch_url_with_a_body_is_refused_on_a_site_that_got_a_fill_and_for_a_filled_value(tmp_path, on, store, order):
    add()
    h = make(tmp_path, on, order)
    assert "Filled in" in fill(h)
    from trigami.tools import Toolbox
    box = Toolbox(tmp_path, trust_env=False, allow_methods=True)
    box.browser.vault_filled_sites = h.bt.vault_filled_sites
    out = box.fetch_url({"url": "https://example.com/login", "method": "POST", "body": "user=sam&x=1"})
    assert out.startswith("error: fetch refused") and "saved login was used on this site" in out
    out = box.fetch_url({"url": "https://other.example.net/x", "method": "POST", "body": f"p={PW}"})
    assert out.startswith("error: fetch refused") and PW not in out and "saved login value" in out


def test_S4_uninstall_removes_only_the_vault_records_and_can_keep_them(on, store, monkeypatch):
    from trigami import uninstall
    add()
    add(user="ann")
    store.d["other:keep"] = "x"
    assert uninstall.remove_saved_logins in uninstall.CLEANUP_STEPS
    monkeypatch.setattr(sys, "argv", ["trigami", "--keep-saved-logins"])
    assert uninstall.remove_saved_logins(on) == "saved logins: kept" and len(vault.list_entries(fresh=True)) == 2
    monkeypatch.setattr(sys, "argv", ["trigami"])
    assert uninstall.remove_saved_logins(on) == "saved logins: 2 removed"
    assert vault.list_entries(fresh=True) == [] and not [a for a in store.d if a.startswith(("meta:", "secret:"))] and "other:keep" in store.d


def test_S4_uninstall_with_the_memory_store_never_touches_the_real_credential_manager(monkeypatch):
    monkeypatch.setenv("TRIGAMI_TEST_MEMORY_STORE", "1")
    keystore.use_vault_store(None, probed=False)
    try:
        assert type(keystore.vault_store()).__name__ == "_MemoryVault"
    finally:
        keystore.use_vault_store(None, probed=False)
