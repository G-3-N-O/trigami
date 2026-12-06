"""Build 77, worker W1: the build-69 saved-login fill (unchanged) run for real against the local practice sign-in site in a REAL headless Edge or
Chrome. This is the vault's first real-browser run through the whole path: vault.fill_login -> BrowserTools -> Browser.vault_fill -> the page script.
Only the made-up login from tests/practice_site/logins.py is used, only on 127.0.0.1; the browser is headless (nothing appears on screen). Skipped
with a reason when no Edge or Chrome is installed."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from tests.helpers import practice_browser as P
from tests.practice_site import logins
from ._pro import needs_pro  # open core: these tests exercise Trigami Pro code
from trigami import vault

pytestmark = pytest.mark.skipif(not P.browser_exe(), reason="needs Microsoft Edge or Chrome installed (headless real-browser tests)")

SIGN_IN_OK = "Filled in the sign-in for"
CODE_OK = "Filled in the one-time code for"


def refusal(code: str) -> str:
    return "error: " + vault.REASONS[code]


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


@pytest.fixture
def env(tmp_path, monkeypatch):
    P.patch_vault(monkeypatch)
    e = P.vault_env(tmp_path)
    e.add_login()
    yield e
    e.close()


@pytest.fixture
def h(tmp_path, env, br, site):
    site.clock_offset = 0.0
    site.received.clear()  # the site is shared by the tests of one worker; each test judges only what it caused
    yield P.make_tools(tmp_path, env, br)
    site.clock_offset = 0.0


def login(h, **args):
    return h.bt.browse({"action": "login", **args})


def decisions(h) -> list[str]:
    return [str(f.get("decision")) for k, f in h.rows if k == "vault_fill_result"]


def password_box_value(br) -> str:
    return str(br.evaluate("(document.querySelector('input[type=password]')||{value:'none'}).value"))


# ---- the harness itself -----------------------------------------------------------------------------------------------------
def test_the_practice_site_loads_over_https_with_the_usual_port(h, br, site):
    br.goto(site.url("/login"))
    assert br.vault_origin() == logins.REAL_ORIGIN  # an https page on port 443, the browser's own origin
    assert br.evaluate("document.title") == "Sign in"


def test_the_request_check_still_blocks_other_hosts(br):
    assert br.cdp is not None
    assert B_allowed(br, "https://" + logins.REAL_HOST + "/x") is True
    assert B_allowed(br, "http://127.0.0.1:9/x") is False  # the product's check keeps this computer off limits, practice site or not


def B_allowed(br, url: str) -> bool:
    from trigami import browser as B
    return B.request_allowed(url, br.mode, br.root, br.resolve, br._cache)


# ---- successes ---------------------------------------------------------------------------------------------------------------
@needs_pro
def test_plain_sign_in_fills_and_the_site_receives_the_right_password(h, br, site):
    br.goto(site.url("/login"))
    answer = login(h)
    assert answer.startswith(SIGN_IN_OK) and "Nothing has been sent yet" in answer
    assert P.leak_scan([answer], [logins.PASSWORD]) == []
    assert len(h.asked) == 1 and decisions(h) == ["ok"]
    P.submit_form(br, wait_title="Signed in")
    got = site.posts("/login", logins.REAL_HOST)[-1]
    assert got["fields"] == {"username": logins.USERNAME, "password": logins.PASSWORD} and got["ok"] is True


@needs_pro
def test_two_step_sign_in_fills_each_page(h, br, site):
    br.goto(site.url("/step1"))
    assert login(h).startswith(SIGN_IN_OK)  # the username page: only the username goes in
    assert password_box_value(br) == "none"
    P.submit_form(br, wait_title="Step 2")
    assert login(h).startswith(SIGN_IN_OK)  # the password page
    P.submit_form(br, wait_title="Signed in")
    first, second = site.posts("/step1")[-1], site.posts("/step2")[-1]
    assert first["fields"] == {"username": logins.USERNAME} and second["fields"]["password"] == logins.PASSWORD and second["ok"] is True


@needs_pro
def test_totp_page_accepts_the_right_clock(h, br, site):
    br.goto(site.url("/totp"))
    answer = login(h, part="code")
    assert answer.startswith(CODE_OK)
    P.submit_form(br, wait_title="Signed in")
    assert site.posts("/totp")[-1]["ok"] is True
    assert P.leak_scan([answer, h.rows], [logins.TOTP_SEED, site.posts("/totp")[-1]["fields"]["otp"]]) == []


@needs_pro
def test_totp_page_rejects_a_shifted_clock(h, br, site):
    site.clock_offset = 3600.0  # the site's clock runs an hour ahead: the real code is wrong there
    br.goto(site.url("/totp"))
    assert login(h, part="code").startswith(CODE_OK)  # the fill itself works; the site is what says no
    P.submit_form(br, wait_title="Wrong code")
    assert site.posts("/totp")[-1]["ok"] is False


@needs_pro
def test_the_toggle_page_fills_like_a_plain_one(h, br, site):
    br.goto(site.url("/toggle"))
    assert login(h).startswith(SIGN_IN_OK)


@needs_pro
def test_the_echo_page_shows_the_username_never_the_password(h, br, site):
    br.goto(site.url("/echoform"))
    assert login(h).startswith(SIGN_IN_OK)
    P.submit_form(br, wait_title="Hello " + logins.USERNAME)
    text = str(br.evaluate("document.body.innerText"))
    assert logins.USERNAME in text and P.leak_scan([text], [logins.PASSWORD]) == []


@needs_pro
def test_the_leak_net_page_really_copies_the_typed_password_into_text(h, br, site):
    # This checks the fixture, not the product: later builds' page-text masks are tested against this page.
    br.goto(site.url("/leak"))
    assert login(h).startswith(SIGN_IN_OK)
    assert logins.PASSWORD in str(br.evaluate("document.getElementById('leak').textContent"))


# ---- refusals ------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("path,code", [
    ("/frame", "frame"),
    ("/crosssite", "cross_site"),
    ("/formaction", "cross_site"),
    ("/get", "get_form"),
    ("/noform", "no_form"),
    ("/signup", "signup"),
    ("/change", "signup"),
    ("/overlay", "ambiguous"),
])
@needs_pro
def test_refusal_pages_refuse_with_their_code_and_type_nothing(h, br, site, path, code):
    br.goto(site.url(path))
    answer = login(h)
    assert answer == refusal(code)
    assert decisions(h) == [code]
    if path != "/frame":
        assert password_box_value(br) in ("", "none")
    assert not [r for r in site.received if r["method"] == "POST" and r["fields"].get("password") == logins.PASSWORD]


@pytest.mark.parametrize("host", [logins.LOOKALIKE_TYPO, logins.LOOKALIKE_SUFFIX])
@needs_pro
def test_look_alike_hosts_have_no_saved_login(h, br, site, host):
    br.goto(site.url("/login", host))
    assert login(h) == refusal("no_match")
    assert password_box_value(br) == ""


@needs_pro
def test_plain_http_page_is_refused_as_not_https(h, br, site):
    br.goto(site.url("/login", logins.HTTP_HOST, https=False))
    assert login(h) == refusal("not_https")


@needs_pro
def test_a_page_that_moves_to_a_look_alike_is_refused_and_a_late_fill_says_changed(h, br, site):
    br.goto(site.url("/redirect"))
    assert P.wait_for(br, f'location.hostname === "{logins.LOOKALIKE_TYPO}"')
    assert login(h) == refusal("no_match")
    res = br.vault_fill(logins.REAL_ORIGIN, "sign_in", logins.USERNAME, logins.PASSWORD, "")  # a fill meant for the real site, page now elsewhere
    assert res == {"ok": False, "reason": "changed"}
    assert password_box_value(br) == ""


# ---- the made-up secrets are nowhere they should not be ----------------------------------------------------------------------------------
def test_the_made_up_password_and_seed_are_in_no_answer_audit_row_or_file(h, br, site, env, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    answers = []
    br.goto(site.url("/login"))
    answers.append(login(h))
    br.goto(site.url("/totp"))
    answers.append(login(h, part="code"))
    br.goto(site.url("/frame"))
    answers.append(login(h))
    secrets = [logins.PASSWORD, logins.TOTP_SEED]
    assert P.leak_scan([answers, h.rows, h.asked, caplog.text, env.home, tmp_path / "home"], secrets) == []
    assert Path(env.home).exists()


def test_leak_scan_itself_finds_a_secret_in_text_a_row_and_a_file(tmp_path):
    f = tmp_path / "log.txt"
    f.write_text("sign-in with " + logins.PASSWORD, encoding="utf-8")
    secrets = [logins.PASSWORD]
    assert len(P.leak_scan([f], secrets)) == 1
    assert len(P.leak_scan(["x " + logins.PASSWORD], secrets)) == 1
    assert len(P.leak_scan([[("row", {"p": logins.PASSWORD})]], secrets)) == 1
    assert logins.PASSWORD not in P.leak_scan([tmp_path], secrets)[0]  # the hit is masked
    assert P.leak_scan(["nothing here"], secrets) == []
