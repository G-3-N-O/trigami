"""Build 36: web browsing levels (off / look / full), the always-ask rules for passwords and payments, downloads, the
browser profile choice per project, the page cap, the picture route and the migrated settings. A stub browser stands in
for Edge, so the suite never starts a real one and never touches a real browser profile (every profile path here is
inside a temporary folder)."""

from __future__ import annotations

import builtins
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import browser as B
from trigami import config as C
from trigami.cdp import CdpError
from trigami.config import ConfigError, Settings, dump_toml, with_braveheart
from trigami.executor import Executor
from trigami.policy import ALLOW, CONFIRM, DENY, Policy
from trigami.tools import Toolbox

from .ui_harness import Client, GuiCase
from ._pro import needs_pro  # open core: these tests exercise Trigami Pro code

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
SHOP = "https://shop.example.com/"
LOGIN = "https://login.example.com/"
PAY = "https://pay.example.com/"
PLAIN = "https://plain.example.com/"

PAGES = {
    PLAIN: {"title": "Plain", "text": "A form [field 1: email] [button 1: Send]", "links": [{"href": PLAIN + "a", "text": "More"}],
            "fields": [{"n": 1, "type": "text", "label": "email", "form": 0, "payment": False, "password": False}],
            "controls": [{"n": 1, "text": "Send", "form": 0}], "forms": [{"i": 0, "submit": "Send", "payment": False, "password": False}]},
    LOGIN: {"title": "Sign in", "text": "x", "links": [], "password": True,
            "fields": [{"n": 1, "type": "text", "label": "user", "form": 0, "payment": False, "password": False},
                       {"n": 2, "type": "password", "label": "pass", "form": 0, "payment": False, "password": True}],
            "controls": [{"n": 1, "text": "Sign in", "form": 0}], "forms": [{"i": 0, "submit": "Sign in", "payment": False, "password": True}]},
    SHOP: {"title": "Shop", "text": "x", "links": [{"href": SHOP + "cart", "text": "Buy now"}, {"href": SHOP + "about", "text": "About"}],
           "fields": [{"n": 1, "type": "text", "label": "coupon", "form": 0, "payment": False, "password": False}],
           "controls": [{"n": 1, "text": "Place order", "form": 0}, {"n": 2, "text": "Apply", "form": -1}, {"n": 3, "text": "Menu", "form": -1}],
           "forms": [{"i": 0, "submit": "Place order", "payment": False, "password": False}]},
    PAY: {"title": "Pay", "text": "x", "links": [], "payment": True,
          "fields": [{"n": 1, "type": "text", "label": "card number", "form": 0, "payment": True, "password": False},
                     {"n": 2, "type": "text", "label": "note", "form": 1, "payment": False, "password": False}],
          "controls": [{"n": 1, "text": "Continue", "form": 0}, {"n": 2, "text": "Help", "form": 1}],
          "forms": [{"i": 0, "submit": "Continue", "payment": True, "password": False},
                    {"i": 1, "submit": "Help", "payment": False, "password": False}]},
}


class StubFull:
    """Stands in for Browser(mode="web") with the Full-level actions."""

    def __init__(self, **kw):
        self.kw = kw
        self.history: list[str] = []
        self.did: list[tuple] = []
        self.closed = False
        self.changed = False
        self.download_bytes = b"hello file"
        self.download_name = "report.txt"

    def goto(self, url):
        if url not in PAGES:
            raise B.BrowserError("the page could not be loaded")
        self.history.append(url)

    def back(self):
        self.history.pop()

    def search(self, engine, query):
        self.history.append(PLAIN)

    def snapshot(self):
        url = self.history[-1]
        return {"url": url, **PAGES[url]}

    def render(self, url, width, full_page, check=False):
        return {"png": PNG, "title": "Local", "width": width, "height": 800, "blocked": 0}

    def click_tag(self, tag, sig=""):
        if self.changed:
            raise B.PageChanged("the page changed since it was read, so nothing was done")
        self.did.append(("click", tag))

    def fill_tag(self, tag, text, sig=""):
        if self.changed:
            raise B.PageChanged("the page changed since it was read, so nothing was done")
        self.did.append(("fill", tag, text))

    def submit_tag(self, tag, sig=""):
        self.did.append(("submit", tag))

    def download(self, url, staging, cap):
        self.did.append(("download", url))
        Path(staging).mkdir(parents=True, exist_ok=True)
        p = Path(staging) / "guid-1"
        p.write_bytes(self.download_bytes)
        return p, self.download_name

    def screenshot(self, full_page=False):
        return PNG, 1280, 800

    def evaluate(self, expression):
        return None

    def close(self):
        self.closed = True


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve() / "proj"
        self.root.mkdir()
        self.home = Path(self._tmp.name).resolve() / "home"
        self.home.mkdir()
        self.made: list[tuple] = []

        def resolve(host, *a, **k):  # *.example.com is a public name; nothing else resolves (no real DNS in the suite)
            if str(host).endswith("example.com"):
                return [(2, 1, 6, "", ("93.184.216.34", 0))]
            raise OSError("no such host")
        self._dns = mock.patch.object(B.socket, "getaddrinfo", resolve)
        self._dns.start()
        self.addCleanup(self._dns.stop)

    def toolbox(self, level="full", policy=None):
        tb = Toolbox(self.root, sandbox_home=self.home)

        def factory(mode, **kw):
            b = StubFull(**kw)
            self.made.append((mode, kw, b))
            return b
        tb.browser.factory = factory
        tb.browser.full_tools = level == "full"
        tb.specs["browse"] = tb.browser._browse_spec()
        tb.browser.level_fn = (policy.browse_level if policy else (lambda: level))
        if policy is not None:
            policy.browse_probe = tb.browser.probe
        return tb

    def policy(self, **settings):
        return Policy(self.root, settings=Settings(**settings))

    def stack(self, level="full", **settings):
        pol = self.policy(browse_level=level, **settings)
        tb = self.toolbox(level, pol)
        return pol, tb

    def open(self, tb, url):
        out = tb.browser.browse({"action": "open", "url": url})
        self.assertIn("UNTRUSTED WEB PAGE", out)
        return out


# ---------------------------------------------------------------------------------------------------------------------
class ConfigTests(unittest.TestCase):
    def test_the_older_key_is_migrated(self):
        self.assertEqual(Settings.from_dict({"browse": "ask"}).browse_level, "off")
        self.assertEqual(Settings.from_dict({"browse": "allow"}).browse_level, "look")
        self.assertEqual(Settings.from_dict({"browse": "allow", "browse_level": "off"}).browse_level, "off")  # the new key wins
        with self.assertRaises(ConfigError):
            Settings.from_dict({"browse": "yes"})

    def test_defaults_and_levels(self):
        s = Settings()
        self.assertEqual((s.browse_level, s.browse_page_cap), ("off", 30))
        for lv in ("off", "look", "full"):
            self.assertEqual(Settings.from_dict({"browse_level": lv}).browse_level, lv)
        for bad in ("on", "Full", "", None, 1):
            with self.assertRaises(ConfigError, msg=repr(bad)):
                Settings.from_dict({"browse_level": bad})

    def test_page_cap_is_1_to_500(self):
        for ok in (1, 30, 500):
            self.assertEqual(Settings.from_dict({"browse_page_cap": ok}).browse_page_cap, ok)
        for bad in (0, -1, 501, 30.5, "30", True, None):
            with self.assertRaises(ConfigError, msg=repr(bad)):
                Settings.from_dict({"browse_page_cap": bad})

    def test_it_round_trips_through_the_file(self):
        import tomllib
        s = Settings(browse_level="full", browse_page_cap=77)
        text = dump_toml(s)
        self.assertIn('browse_level = "full"', text)
        self.assertNotIn("\nbrowse = ", text)
        back = Settings.from_dict(tomllib.loads(text))
        self.assertEqual((back.browse_level, back.browse_page_cap), ("full", 77))
        self.assertEqual(s.to_dict()["browse_level"], "full")
        self.assertNotIn("browse", {k for k in s.to_dict() if k == "browse"})

    def test_braveheart_sets_full_and_the_banner_names_the_level(self):
        self.assertEqual(with_braveheart(Settings()).browse_level, "full")
        self.assertIn("browser browsing: look only", C.auto_allow_flags(Settings(browse_level="look")))
        self.assertIn("browser browsing: full", C.auto_allow_flags(Settings(browse_level="full")))
        self.assertFalse([f for f in C.auto_allow_flags(Settings()) if "browsing" in f])


# ---------------------------------------------------------------------------------------------------------------------
class LevelGateTests(Base):
    LOOK = [{"action": "open", "url": PLAIN}, {"action": "link", "link": 1}, {"action": "scroll"}, {"action": "back"},
            {"action": "search", "query": "x"}]
    FULL = [{"action": "click", "control": 1}, {"action": "fill", "field": 1, "text": "a"}, {"action": "submit", "field": 1},
            {"action": "download", "url": PLAIN + "f.zip"}]

    def test_look_actions_at_each_level(self):
        for level, verdict in (("off", CONFIRM), ("look", ALLOW), ("full", ALLOW)):
            p = self.policy(browse_level=level)
            for args in self.LOOK:
                self.assertEqual(p.check("browse", args).verdict, verdict, (level, args))

    @needs_pro
    def test_full_actions_at_each_level(self):
        for level, verdict in (("off", DENY), ("look", DENY), ("full", ALLOW)):
            p = self.policy(browse_level=level)
            for args in self.FULL:
                d = p.check("browse", args)
                self.assertEqual(d.verdict, verdict, (level, args))
                if verdict == DENY:
                    self.assertEqual(d.rule, "browse.needs_full")

    def test_off_asks_once_per_session_then_looks_only(self):
        p = self.policy()
        asked = []
        tb = self.toolbox("off", p)
        ex = Executor(p, tb, lambda t, a, r: asked.append(t) or True)
        ex.run("browse", {"action": "open", "url": PLAIN})
        ex.run("browse", {"action": "open", "url": PLAIN})
        self.assertEqual(asked, ["browse"])
        self.assertEqual(p.browse_level(), "look")
        self.assertEqual(p.check("browse", {"action": "click", "control": 1}).verdict, DENY)  # looks only after the yes

    def test_a_no_keeps_it_off(self):
        p = self.policy()
        tb = self.toolbox("off", p)
        res = Executor(p, tb, lambda t, a, r: False).run("browse", {"action": "open", "url": PLAIN})
        self.assertEqual(res.status, "declined")
        self.assertEqual(p.browse_level(), "off")

    def test_an_approved_password_card_does_not_open_the_session(self):
        pol, tb = self.stack("full")
        self.assertFalse(pol.browse_asked)
        ex = Executor(pol, tb, lambda t, a, r: True)
        ex.run("browse", {"action": "open", "url": LOGIN})
        ex.run("browse", {"action": "fill", "field": 2, "text": "pw"})
        self.assertFalse(pol.browse_asked)  # only the "browse.ask" card opens the session

    @needs_pro
    def test_the_tool_checks_the_level_too(self):
        tb = self.toolbox("look")
        self.open(tb, PLAIN)
        for args in self.FULL:
            self.assertIn("needs the Full web browsing level", tb.browser.browse(args), args)
        tb2 = self.toolbox("off")
        self.assertIn("Full web browsing level", tb2.browser.browse({"action": "click", "control": 1}))

    @needs_pro
    def test_the_tool_list_shows_full_actions_only_at_full(self):
        look = self.toolbox("look").specs["browse"].parameters["properties"]
        self.assertEqual(look["action"]["enum"], ["open", "link", "scroll", "back", "search"])
        self.assertNotIn("field", look)
        full = self.toolbox("full").browser.specs()[1].parameters["properties"]
        self.assertEqual(full["action"]["enum"][-4:], ["click", "fill", "submit", "download"])
        self.assertIn("field", full)

    def test_bad_full_arguments(self):
        p = self.policy(browse_level="full")
        for args in ({"action": "fill", "field": 1, "text": "x" * 2001}, {"action": "download", "url": "http://192.168.1.1/a"},
                     {"action": "download", "url": "file:///C:/x"}, {"action": "click", "control": 1, "extra": 1}):
            self.assertEqual(p.check("browse", args).verdict, DENY, args)


# ---------------------------------------------------------------------------------------------------------------------
class AlwaysAskTests(Base):
    PASSWORD = {"action": "fill", "field": 2, "text": "pw"}

    def settings_variants(self):
        yield "full", dict(browse_level="full")
        yield "braveheart", {}
        yield "trusted-machine", dict(browse_level="full", profile="trusted-machine")
        yield "auto-allow", dict(browse_level="full", auto_allow=frozenset(C.AUTO_TOOLS))

    def stack_for(self, name, kw):
        s = with_braveheart(Settings()) if name == "braveheart" else Settings(**kw)
        pol = Policy(self.root, settings=s)
        tb = self.toolbox("full", pol)
        return pol, tb

    @needs_pro
    def test_a_password_field_asks_and_nothing_skips_it(self):
        for name, kw in self.settings_variants():
            pol, tb = self.stack_for(name, kw)
            self.open(tb, LOGIN)
            d = pol.check("browse", self.PASSWORD)
            self.assertEqual((d.verdict, d.locked, d.rule), (CONFIRM, True, "browse.sensitive"), name)
            self.assertIn("password field on login.example.com", d.reason)
            # the other field on that page is an ordinary one
            self.assertEqual(pol.check("browse", {"action": "fill", "field": 1, "text": "me"}).verdict, ALLOW, name)

    @needs_pro
    def test_the_card_really_stops_the_call_until_a_person_says_yes(self):
        pol, tb = self.stack_for("braveheart", {})
        self.open(tb, LOGIN)
        asked = []
        ex = Executor(pol, tb, lambda t, a, r: asked.append(r) or False)
        res = ex.run("browse", self.PASSWORD)
        self.assertEqual(res.status, "declined")
        self.assertEqual(len(asked), 1)
        self.assertEqual(self.made[0][2].did, [])  # nothing was typed
        ex2 = Executor(pol, tb, lambda t, a, r: True)
        self.assertEqual(ex2.run("browse", self.PASSWORD).status, "ok")
        self.assertEqual(self.made[0][2].did, [("fill", "f2", "pw")])

    @needs_pro
    def test_payment_asks_in_every_shape(self):
        pol, tb = self.stack("full")
        self.open(tb, PAY)
        cases = [{"action": "fill", "field": 1, "text": "4111"},                 # a payment field
                 {"action": "click", "control": 1},                              # a form with payment fields
                 {"action": "click", "control": 2},                              # any button on a page with payment fields
                 {"action": "submit", "field": 2}]                               # submit on a page with payment fields
        for args in cases:
            d = pol.check("browse", args)
            self.assertEqual((d.verdict, d.locked, d.rule), (CONFIRM, True, "browse.sensitive"), args)
            self.assertIn("pay.example.com", d.reason)

    @needs_pro
    def test_money_words_ask_in_the_button_or_the_forms_submit_button(self):
        pol, tb = self.stack("full")
        self.open(tb, SHOP)
        self.assertEqual(pol.check("browse", {"action": "click", "control": 1}).rule, "browse.sensitive")   # Place order
        self.assertEqual(pol.check("browse", {"action": "submit", "field": 1}).rule, "browse.sensitive")    # form's submit says Place order
        self.assertEqual(pol.check("browse", {"action": "click", "link": 1}).rule, "browse.sensitive")      # link "Buy now"
        self.assertEqual(pol.check("browse", {"action": "click", "control": 2}).verdict, ALLOW)             # Apply
        self.assertEqual(pol.check("browse", {"action": "click", "link": 2}).verdict, ALLOW)                # About
        for text in ("Pay now", "BUY", "Purchase", "place order", "Checkout", "Check out", "Subscribe", "Donate $5",
                     "Confirm payment", "Confirm Payment"):
            self.assertTrue(B.MONEY_RE.search(text), text)
        for text in ("Search", "Next", "Apply", "Sign in", "Submit", "Cancel"):
            self.assertFalse(B.MONEY_RE.search(text), text)

    @needs_pro
    def test_an_ordinary_form_does_not_ask(self):
        pol, tb = self.stack("full")
        self.open(tb, PLAIN)
        for args in ({"action": "fill", "field": 1, "text": "a@b.c"}, {"action": "click", "control": 1},
                     {"action": "submit", "field": 1}, {"action": "download", "link": 1}):
            d = pol.check("browse", args)
            self.assertEqual((d.verdict, d.rule), (ALLOW, "browse.allowed"), args)

    @needs_pro
    def test_a_worker_is_refused_not_asked(self):
        for worker in ("allow",):
            pol, tb = self.stack("full")
            pol.browse_worker = worker
            self.open(tb, LOGIN)
            d = pol.check("browse", self.PASSWORD)
            self.assertEqual((d.verdict, d.rule), (DENY, "browse.worker_sensitive"))
            self.open(tb, PAY)
            self.assertEqual(pol.check("browse", {"action": "click", "control": 1}).verdict, DENY)

    def test_the_gui_broker_never_answers_these_cards_by_itself(self):
        from trigami.ui import broker
        self.assertIn("browse.sensitive", broker.NEVER_AUTO_RULES)
        self.assertIsNone(broker.setting_for("browse.sensitive"))
        self.assertEqual(broker.setting_for("browse.needs_full"), "safety.browse")


# ---------------------------------------------------------------------------------------------------------------------
class ToolActionTests(Base):
    @needs_pro
    def test_click_fill_submit_reach_the_page_by_number(self):
        _pol, tb = self.stack("full")
        self.open(tb, PLAIN)
        stub = self.made[0][2]
        self.assertIn("Filled in field 1", tb.browser.browse({"action": "fill", "field": 1, "text": "a@b.c"}))
        self.assertIn("UNTRUSTED WEB PAGE", tb.browser.browse({"action": "click", "control": 1}))
        self.assertIn("UNTRUSTED WEB PAGE", tb.browser.browse({"action": "submit", "field": 1}))
        self.assertIn("UNTRUSTED WEB PAGE", tb.browser.browse({"action": "click", "link": 1}))
        self.assertEqual(stub.did, [("fill", "f1", "a@b.c"), ("click", "c1"), ("submit", "f1"), ("click", "l1")])

    def test_numbers_that_are_not_on_the_page_are_refused(self):
        _pol, tb = self.stack("full")
        self.open(tb, PLAIN)
        for args in ({"action": "click", "control": 9}, {"action": "fill", "field": 9, "text": "x"}, {"action": "submit", "field": 9},
                     {"action": "click", "link": 9}, {"action": "click"}, {"action": "download"}, {"action": "fill", "field": 1, "text": 5}):
            self.assertTrue(tb.browser.browse(args).startswith("error:"), args)

    def test_no_page_yet(self):
        _pol, tb = self.stack("full")
        for args in ({"action": "click", "control": 1}, {"action": "fill", "field": 1, "text": "x"}, {"action": "submit", "field": 1}):
            self.assertTrue(tb.browser.browse(args).startswith("error:"), args)

    def test_a_password_is_never_echoed_in_the_result(self):
        _pol, tb = self.stack("full")
        self.open(tb, LOGIN)
        out = tb.browser.browse({"action": "fill", "field": 2, "text": "s3cret-value"})
        self.assertNotIn("s3cret-value", out)

    @needs_pro
    def test_the_page_note_depends_on_the_level(self):
        _pol, tb = self.stack("full")
        self.assertIn("always asks the person", self.open(tb, LOGIN))
        _pol2, tb2 = self.stack("look")
        self.assertIn("only reads pages", self.open(tb2, LOGIN))

    def test_the_page_cap_is_the_setting(self):
        _pol, tb = self.stack("look")
        tb.browser.page_cap = 2
        tb.browser.browse({"action": "open", "url": PLAIN})
        tb.browser.browse({"action": "open", "url": PLAIN})
        self.assertIn("page limit reached for this run (2)", tb.browser.browse({"action": "open", "url": PLAIN}))
        self.assertEqual(B.BROWSE_PAGE_LIMIT, 30)
        self.assertEqual(self.toolbox("look").browser.page_cap, 30)

    @needs_pro
    def test_a_page_that_changed_after_it_was_read_is_not_acted_on(self):
        _pol, tb = self.stack("full")
        self.open(tb, PLAIN)
        stub = self.made[0][2]
        stub.changed = True
        for args in ({"action": "click", "control": 1}, {"action": "fill", "field": 1, "text": "x"}):
            out = tb.browser.browse(args)
            self.assertIn("the page changed since it was read, so nothing was done", out, args)
            self.assertIn("UNTRUSTED WEB PAGE", out)  # the page is read again so the numbers are new
        self.assertEqual(stub.did, [])

    @needs_pro
    def test_a_click_counts_as_a_page(self):
        _pol, tb = self.stack("full")
        tb.browser.page_cap = 2
        self.open(tb, PLAIN)
        tb.browser.browse({"action": "click", "control": 1})
        self.assertIn("page limit", tb.browser.browse({"action": "click", "control": 1}))


# ---------------------------------------------------------------------------------------------------------------------
class DownloadTests(Base):
    def test_the_name_is_cleaned(self):
        n = B.safe_download_name
        self.assertEqual(n("report.pdf"), "report.pdf")
        self.assertEqual(n("..\\..\\Windows\\evil.dll"), "evil.dll")
        self.assertEqual(n("/etc/passwd"), "passwd")
        self.assertEqual(n("a/b/c.txt"), "c.txt")
        self.assertEqual(n("bad<name>:x?.txt"), "bad_name__x_.txt")
        self.assertEqual(n(""), "download")
        self.assertEqual(n(".."), "download")
        self.assertEqual(n("   "), "download")
        self.assertLessEqual(len(n("x" * 400 + ".txt")), 150)
        for risky in ("evil.pth", "evil._pth", "link.lnk", "page.url", "EVIL.PTH"):
            self.assertTrue(n(risky).endswith(".download"), risky)
        from trigami import protect
        for protected in (".git", ".env", "sitecustomize.py", ".vscode", "usercustomize.py"):
            self.assertTrue(protect.is_protected_name(protected, True), protected)
            got = n(protected)
            self.assertNotEqual(got, protected)
            self.assertFalse(protect.is_protected_name(got, True), (protected, got))
        self.assertEqual(n(".env"), "env")  # leading dots are stripped, so a hidden or protected dot name is not made
        self.assertEqual(n("sitecustomize.py"), "_sitecustomize.py")
        self.assertEqual(n("x.pth"), "_x.pth.download")

    @needs_pro
    def test_a_download_is_saved_only_in_the_downloads_folder_and_never_run(self):
        _pol, tb = self.stack("full")
        self.open(tb, PLAIN)
        out = tb.browser.browse({"action": "download", "url": PLAIN + "r.txt"})
        self.assertIn("Saved downloads/report.txt", out)
        self.assertIn("did not open or run", out)
        self.assertEqual((self.root / "downloads" / "report.txt").read_bytes(), b"hello file")
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["downloads"])
        self.assertFalse(any(self.made[0][2].download_name in str(q) for q in (self.home / "browser" / "downloads").glob("*/*")))

    @needs_pro
    def test_a_name_that_climbs_out_is_cut_to_its_last_part(self):
        _pol, tb = self.stack("full")
        self.open(tb, PLAIN)
        self.made[0][2].download_name = "..\\..\\outside.txt"
        out = tb.browser.browse({"action": "download", "url": PLAIN + "r"})
        self.assertIn("downloads/outside.txt", out)
        self.assertFalse((self.root.parent / "outside.txt").exists())

    @needs_pro
    def test_same_name_twice_keeps_both(self):
        _pol, tb = self.stack("full")
        self.open(tb, PLAIN)
        tb.browser.browse({"action": "download", "url": PLAIN + "r"})
        out = tb.browser.browse({"action": "download", "url": PLAIN + "r"})
        self.assertIn("downloads/report (2).txt", out)

    @needs_pro
    def test_a_protected_name_is_not_saved_as_is(self):
        _pol, tb = self.stack("full")
        self.open(tb, PLAIN)
        self.made[0][2].download_name = "evil.pth"
        out = tb.browser.browse({"action": "download", "url": PLAIN + "r"})
        self.assertIn("downloads/_evil.pth.download", out)  # protected name: "_" in front; a .pth: ".download" at the end

    @needs_pro
    def test_a_download_link_by_number(self):
        _pol, tb = self.stack("full")
        self.open(tb, PLAIN)
        self.assertIn("Saved downloads/", tb.browser.browse({"action": "download", "link": 1}))
        self.assertEqual(self.made[0][2].did[-1], ("download", PLAIN + "a"))

    def test_private_addresses_cannot_be_downloaded(self):
        _pol, tb = self.stack("full")
        self.assertTrue(tb.browser.browse({"action": "download", "url": "http://192.168.1.1/x"}).startswith("error:"))
        self.assertEqual(self.made, [])

    @needs_pro
    def test_a_file_over_the_cap_is_not_kept(self):
        _pol, tb = self.stack("full")
        self.open(tb, PLAIN)
        with mock.patch.object(B, "DOWNLOAD_CAP", 5):
            out = tb.browser.browse({"action": "download", "url": PLAIN + "r"})
        self.assertIn("larger than", out)
        self.assertFalse((self.root / "downloads").exists() and any((self.root / "downloads").iterdir()))

    def test_the_cap_is_200_megabytes(self):
        self.assertEqual(B.DOWNLOAD_CAP, 200 * 1024 * 1024)

    @needs_pro
    def test_a_downloads_folder_that_is_a_file_is_refused(self):
        (self.root / "downloads").write_text("not a folder")
        _pol, tb = self.stack("full")
        self.open(tb, PLAIN)
        self.assertIn("not usable", tb.browser.browse({"action": "download", "url": PLAIN + "r"}))


class DownloadCapInTheBrowserTests(Base):
    """Browser.download watches the progress events and cancels a file that grows past the cap."""

    def make(self):
        b = B.Browser("msedge", self.home / "browser", "web", root=self.root)

        class Cdp:
            def __init__(s):
                s.calls = []
                s.script = []

            def call(s, method, params=None, session="", timeout=15.0):
                s.calls.append((method, params))
                return {}

            def wait_event(s, name, session="", timeout=15.0):
                if s.script:
                    for ev in s.script.pop(0):
                        b._on_event(ev)
                return None
        b.cdp = Cdp()
        b.sid = "S"
        return b

    @needs_pro
    def test_over_the_cap_is_canceled(self):
        b = self.make()
        b.cdp.script = [[{"method": "Browser.downloadWillBegin", "params": {"guid": "g1", "suggestedFilename": "big.iso"}},
                         {"method": "Browser.downloadProgress", "params": {"guid": "g1", "state": "inProgress", "totalBytes": 300, "receivedBytes": 10}}]]
        with self.assertRaises(B.BrowserError) as cm:
            b.download("https://x.example.com/big.iso", self.home / "stage", cap=100, timeout=5)
        self.assertIn("larger than", str(cm.exception))
        methods = [c[0] for c in b.cdp.calls]
        self.assertIn("Browser.cancelDownload", methods)
        self.assertEqual(b.cdp.calls[-1][1], {"behavior": "deny"})  # downloads are denied again afterward

    @needs_pro
    def test_a_finished_download_returns_the_staged_file_and_the_suggested_name(self):
        b = self.make()
        b.cdp.script = [[{"method": "Browser.downloadWillBegin", "params": {"guid": "g2", "suggestedFilename": "a.txt"}},
                         {"method": "Browser.downloadProgress", "params": {"guid": "g2", "state": "completed", "totalBytes": 5, "receivedBytes": 5}}]]
        path, name = b.download("https://x.example.com/a.txt", self.home / "stage", cap=100, timeout=5)
        self.assertEqual((path, name), (self.home / "stage" / "g2", "a.txt"))
        first = b.cdp.calls[0]
        self.assertEqual(first[1]["behavior"], "allowAndName")
        self.assertEqual(Path(first[1]["downloadPath"]), self.home / "stage")

    @needs_pro
    def test_a_page_is_not_a_download(self):
        b = self.make()
        with mock.patch.object(B.time, "monotonic", side_effect=iter([0, 0] + [100] * 50)):
            with self.assertRaises(B.BrowserError) as cm:
                b.download("https://x.example.com/page", self.home / "stage", cap=100, timeout=5)
        self.assertIn("did not start a download", str(cm.exception))


# ---------------------------------------------------------------------------------------------------------------------
class ProfileTests(Base):
    def setUp(self):
        super().setUp()
        self.user_data = Path(self._tmp.name).resolve() / "FakeEdge" / "User Data"
        (self.user_data / "Default").mkdir(parents=True)
        (self.user_data / "Default" / "Login Data").write_bytes(b"secret")

    def tools(self, choice="edge", busy=False, forced=False):
        _pol, tb = self.stack("full")
        t = tb.browser
        t.profile_choice, t.forced_own = choice, forced
        t.own_root = lambda kind: self.user_data if kind == "edge" else None
        t.profile_busy = lambda root: busy
        return t

    def test_trigamis_own_profile_is_the_default(self):
        _pol, tb = self.stack("full")
        self.assertEqual((tb.browser.profile_choice, tb.browser.forced_own), ("own", False))
        self.open(tb, PLAIN)
        self.assertNotIn("user_data_dir", self.made[0][1])

    def test_your_own_profile_is_passed_to_the_browser(self):
        t = self.tools("edge")
        t.browse({"action": "open", "url": PLAIN})
        kw = self.made[0][1]
        self.assertEqual((kw["user_data_dir"], kw["profile_kind"]), (self.user_data, "edge"))

    def test_view_page_never_uses_your_profile(self):
        t = self.tools("edge")
        (self.root / "a.html").write_text("<p>x</p>")
        self.made.clear()
        t.view_page({"url": "a.html"})
        # the stub has no render(); what matters is how the browser was asked for
        self.assertEqual(self.made[0][0], "local")
        self.assertNotIn("user_data_dir", self.made[0][1])

    def test_a_running_browser_gets_a_plain_message_and_nothing_starts(self):
        t = self.tools("edge", busy=True)
        out = t.browse({"action": "open", "url": PLAIN})
        self.assertTrue(out.startswith("error:"))
        self.assertIn("Close every Edge window", out)
        self.assertIn("Trigami's own browser profile", out)
        self.assertEqual(self.made, [])

    def test_a_missing_profile_folder_says_so(self):
        t = self.tools("chrome")
        out = t.browse({"action": "open", "url": PLAIN})
        self.assertIn("No Chrome profile was found", out)
        self.assertEqual(self.made, [])

    def test_a_worker_always_uses_trigamis_own_profile(self):
        t = self.tools("edge", forced=True)
        t.browse({"action": "open", "url": PLAIN})
        self.assertNotIn("user_data_dir", self.made[0][1])
        # the worker engine sets the flag
        from trigami.mcpserver import settings as ws
        from trigami.mcpserver.engine import WorkerEngine
        pol, tb = self.stack("look")
        tb.browser.profile_choice = "edge"
        sess = type("S", (), {})()
        sess.policy, sess.toolbox = pol, tb
        WorkerEngine._browse_rule(sess, ws.WorkerSettings(allow_browse=True))
        self.assertTrue(tb.browser.forced_own)
        self.assertEqual(tb.browser.profile_choice, "own")

    @needs_pro
    def test_the_session_reads_the_project_choice(self):
        from trigami.session import _attach_pages
        from trigami.ui.projects import ProjectStore
        store = ProjectStore(self.home)
        proj = store.ensure(str(self.root))
        store.update(proj["id"], browser_profile="chrome")
        pol = self.policy(browse_level="full", browse_page_cap=12)
        tb = Toolbox(self.root, sandbox_home=self.home)
        _attach_pages(object(), self.home, pol.settings, tb, pol, self.root)
        self.assertEqual(tb.browser.profile_choice, "chrome")
        self.assertEqual(tb.browser.page_cap, 12)
        self.assertEqual(tb.browser.level(), "full")
        self.assertTrue(tb.browser.full_tools)
        self.assertEqual(tb.specs["browse"].parameters["properties"]["action"]["enum"][-1], "download")
        self.assertIsNotNone(pol.browse_probe)
        # another folder has no choice: Trigami's own
        other = Path(self._tmp.name) / "other"
        other.mkdir()
        tb2 = Toolbox(other, sandbox_home=self.home)
        _attach_pages(object(), self.home, pol.settings, tb2, pol, other)
        self.assertEqual(tb2.browser.profile_choice, "own")

    def test_browser_start_refuses_a_running_profile_before_launching(self):
        b = B.Browser("msedge", self.home / "browser", "web", root=self.root, user_data_dir=self.user_data, profile_kind="edge")
        with mock.patch.object(B, "profile_in_use", return_value=True), mock.patch.object(B, "launch_pipe") as popen:
            with self.assertRaises(B.BrowserError) as cm:
                b.start()
        self.assertIn("Close every Edge window", str(cm.exception))
        popen.assert_not_called()

    def test_a_browser_that_refuses_remote_control_of_your_profile_gets_a_plain_message(self):
        b = B.Browser("msedge", self.home / "browser", "web", root=self.root, user_data_dir=self.user_data, profile_kind="edge")
        b.profile = self.user_data
        b.proc = type("P", (), {"poll": lambda s: None})()

        class Silent:
            def call(self, *a, **k):
                raise B.CdpError("no answer")
        b.cdp = Silent()
        ticks = iter([0.0, 0.0] + [100.0] * 20)
        with mock.patch.object(B.time, "monotonic", lambda: next(ticks)), mock.patch.object(B.time, "sleep", lambda s: None):
            with self.assertRaises(B.BrowserError) as cm:
                b._connect()
        self.assertIn("would not let Trigami control your own profile", str(cm.exception))
        self.assertIn("Trigami's own browser profile", str(cm.exception))

    def test_closing_never_deletes_the_users_profile(self):
        b = B.Browser("msedge", self.home / "browser", "web", root=self.root, user_data_dir=self.user_data, profile_kind="edge")
        b.profile = self.user_data
        b.close()
        self.assertTrue((self.user_data / "Default" / "Login Data").is_file())

    def test_the_launch_uses_the_users_folder_and_the_default_profile(self):
        b = B.Browser("msedge", self.home / "browser", "web", root=self.root, user_data_dir=self.user_data, profile_kind="edge")
        seen = {}

        def fake_popen(args, **kw):
            seen["args"] = args
            raise OSError("stop here")
        with mock.patch.object(B, "profile_in_use", return_value=False), mock.patch.object(B, "launch_pipe", fake_popen):
            with self.assertRaises(B.BrowserError):
                b.start()
        self.assertIn(f"--user-data-dir={self.user_data}", seen["args"])
        self.assertIn("--profile-directory=Default", seen["args"])
        self.assertTrue((self.user_data / "Default" / "Login Data").is_file())

    def test_the_password_store_is_never_opened(self):
        real_open = builtins.open
        touched: list[str] = []

        def spy(file, *a, **k):
            touched.append(str(file))
            return real_open(file, *a, **k)
        with mock.patch.object(builtins, "open", spy):
            B.profile_in_use(self.user_data)
            b = B.Browser("msedge", self.home / "browser", "web", root=self.root, user_data_dir=self.user_data, profile_kind="edge")
            with mock.patch.object(B, "profile_in_use", return_value=True):
                with self.assertRaises(B.BrowserError):
                    b.start()
        self.assertFalse([t for t in touched if "Login Data" in t or "Cookies" in t or "Web Data" in t], touched)

    def test_nothing_in_the_module_reads_the_password_store(self):
        src = Path(B.__file__).read_text(encoding="utf-8")
        lines = src.splitlines()
        for needle in ("Cookies", "Web Data", "copytree", "shutil.copy", "Local State"):
            self.assertEqual([ln for ln in lines if needle in ln], [], needle)
        # the password store is named only in the module's opening comment, where it says it is never read
        mentions = [i for i, ln in enumerate(lines) if "Login Data" in ln]
        self.assertTrue(all(i < 20 for i in mentions), mentions)

    def test_profile_in_use_reads_only_the_lock_marker(self):
        d = Path(self._tmp.name) / "locktest"
        d.mkdir()
        self.assertFalse(B.profile_in_use(d))
        if sys.platform != "win32":
            os.symlink("host-1234", d / "SingletonLock")
            self.assertTrue(B.profile_in_use(d))
        else:
            (d / "lockfile").write_bytes(b"")
            self.assertFalse(B.profile_in_use(d))  # present but not held open by a running browser
            real_open = builtins.open

            def held(file, *a, **k):
                if str(file).endswith("lockfile"):
                    raise PermissionError("in use")
                return real_open(file, *a, **k)
            with mock.patch.object(builtins, "open", held):
                self.assertTrue(B.profile_in_use(d))

    def test_the_folders_are_named_for_each_system(self):
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self._tmp.name)}):
            if sys.platform == "win32":
                (Path(self._tmp.name) / "Microsoft" / "Edge" / "User Data").mkdir(parents=True)
                self.assertEqual(B.own_profile_root("edge"), Path(self._tmp.name) / "Microsoft" / "Edge" / "User Data")
                self.assertIsNone(B.own_profile_root("chrome"))
        self.assertIsNone(B.own_profile_root("firefox"))


# ---------------------------------------------------------------------------------------------------------------------
class ProjectProfileApiTests(GuiCase):
    def one(self):
        return self.c.get("/api/projects")[2]["projects"][0]

    def test_default_and_row(self):
        p = self.one()
        self.assertEqual((p["browser_profile"], p["browser_profile_words"]), ("own", "Trigami's own profile"))

    def test_choosing_your_own_needs_the_confirm_and_is_saved_per_project(self):
        pid = self.one()["id"]
        status, _h, body = self.c.put(f"/api/projects/{pid}", {"browser_profile": "edge"})
        self.assertEqual(status, 400, body)
        self.assertIn("confirmed", body["error"])
        self.assertEqual(self.one()["browser_profile"], "own")
        status, _h, body = self.c.put(f"/api/projects/{pid}", {"browser_profile": "edge", "confirmed": True})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["project"]["browser_profile_words"], "your Edge profile")
        self.assertEqual(self.one()["browser_profile"], "edge")
        self.assertEqual(self.c.get(f"/api/projects/{pid}")[2]["browser_profile"], "edge")
        # it is saved in the project store, not in the folder
        self.assertEqual(self.inst.app.projects.get(pid)["browser_profile"], "edge")
        self.assertFalse(list(self.ws.rglob("*edge*")))
        # going back to Trigami's own needs no confirm
        self.assertEqual(self.c.put(f"/api/projects/{pid}", {"browser_profile": "own"})[0], 200)
        self.assertEqual(self.one()["browser_profile"], "own")

    def test_another_project_is_not_changed(self):
        folder = self.dir / "other"
        folder.mkdir()
        other = self.c.post("/api/projects", {"name": "Other", "path": str(folder)})[2]["project"]
        first = next(p for p in self.c.get("/api/projects")[2]["projects"] if p["id"] != other["id"])
        self.assertEqual(self.c.put(f"/api/projects/{first['id']}", {"browser_profile": "chrome", "confirmed": True})[0], 200)
        rows = {p["id"]: p for p in self.c.get("/api/projects")[2]["projects"]}
        self.assertEqual((rows[first["id"]]["browser_profile"], rows[other["id"]]["browser_profile"]), ("chrome", "own"))

    def test_a_bad_choice_is_refused(self):
        pid = self.one()["id"]
        for bad in ("firefox", "", None, 3):
            self.assertEqual(self.c.put(f"/api/projects/{pid}", {"browser_profile": bad, "confirmed": True})[0], 400, bad)

    def test_an_unknown_value_in_the_file_reads_as_trigamis_own(self):
        from trigami.ui.projects import _clean_project
        self.assertEqual(_clean_project({"id": "0" * 12, "path": "/x", "browser_profile": "safari"})["browser_profile"], "own")


# ---------------------------------------------------------------------------------------------------------------------
class ProjectFileRouteTests(GuiCase):
    def setUp(self):
        super().setUp()
        self.pages = self.ws / ".trigami" / "pages"
        self.pages.mkdir(parents=True)
        (self.pages / "page-1.png").write_bytes(PNG)

    def get(self, path, client=None):
        from urllib.parse import quote
        return (client or self.c).get("/api/project-file?path=" + quote(path, safe=""))

    def test_a_picture_is_served(self):
        status, h, body = self.get(".trigami/pages/page-1.png")
        self.assertEqual((status, h.get("Content-Type"), body), (200, "image/png", PNG))

    def test_each_image_type_has_its_type(self):
        for name, ctype in (("a.jpg", "image/jpeg"), ("a.jpeg", "image/jpeg"), ("a.gif", "image/gif"), ("a.webp", "image/webp"), ("A.PNG", "image/png")):
            (self.pages / name).write_bytes(b"x")
            status, h, _b = self.get(f".trigami/pages/{name}")
            self.assertEqual((status, h.get("Content-Type")), (200, ctype), name)

    def test_backslashes_work_for_a_windows_path(self):
        self.assertEqual(self.get(".trigami\\pages\\page-1.png")[0], 200)

    def test_only_images_inside_the_pages_folder(self):
        (self.pages / "notes.txt").write_text("hi")
        (self.pages / "page.svg").write_text("<svg/>")
        (self.pages / "page.html").write_text("<p>")
        (self.ws / "secret.png").write_bytes(PNG)
        (self.ws / ".trigami" / "inner.png").write_bytes(PNG)
        (self.pages / "sub").mkdir()
        (self.pages / "sub" / "deep.png").write_bytes(PNG)
        for bad in (".trigami/pages/notes.txt", ".trigami/pages/page.svg", ".trigami/pages/page.html", "secret.png",
                    ".trigami/inner.png", ".trigami/pages/sub/deep.png", ".trigami/pages/missing.png", ".trigami/pages",
                    ".trigami/pages/", ".trigami/pages/.png"):
            self.assertEqual(self.get(bad)[0], 404, bad)

    def test_climbing_and_absolute_paths_are_refused(self):
        outside = self.ws.parent / "outside.png"
        outside.write_bytes(PNG)
        for bad in ("../outside.png", ".trigami/pages/../../../outside.png", ".trigami/pages/../page-1.png", str(outside),
                    "/outside.png", "C:/outside.png", ".trigami/pages/..\\..\\..\\outside.png", ".trigami/./pages/page-1.png",
                    ".trigami/pages/page-1.png\x00.txt", "x" * 400):
            self.assertEqual(self.get(bad)[0], 404, bad)

    def test_a_link_cannot_lead_out(self):
        outside = self.ws.parent / "linked.png"
        outside.write_bytes(PNG)
        link = self.pages / "evil.png"
        try:
            os.symlink(outside, link)
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links are not allowed here")
        self.assertEqual(self.get(".trigami/pages/evil.png")[0], 404)

    def test_a_linked_pages_folder_is_refused(self):
        real = self.ws.parent / "elsewhere"
        real.mkdir()
        (real / "p.png").write_bytes(PNG)
        import shutil
        shutil.rmtree(self.pages)
        try:
            os.symlink(real, self.pages, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links are not allowed here")
        self.assertEqual(self.get(".trigami/pages/p.png")[0], 404)

    @staticmethod
    def link_dir(target: Path, link: Path) -> bool:
        """A symbolic link, else (on Windows, where that needs a privilege) a junction, which needs none."""
        try:
            os.symlink(target, link, target_is_directory=True)
            return True
        except (OSError, NotImplementedError):
            pass
        if sys.platform == "win32":
            try:
                import _winapi
                _winapi.CreateJunction(str(target), str(link))
                return True
            except OSError:
                return False
        return False

    def test_a_linked_pages_folder_or_parent_is_refused_even_by_junction(self):
        import shutil
        real = self.ws.parent / "elsewhere"
        (real / "pages").mkdir(parents=True)
        (real / "p.png").write_bytes(PNG)
        (real / "pages" / "p.png").write_bytes(PNG)
        shutil.rmtree(self.pages)
        if not self.link_dir(real, self.pages):  # .trigami/pages -> elsewhere
            self.skipTest("no links or junctions can be made here")
        self.assertEqual(self.get(".trigami/pages/p.png")[0], 404)
        os.rmdir(self.pages)  # removes the link only
        self.assertTrue((real / "p.png").is_file())
        shutil.rmtree(self.ws / ".trigami")
        if not self.link_dir(real, self.ws / ".trigami"):  # .trigami -> elsewhere (its pages folder holds p.png)
            self.skipTest("no links or junctions can be made here")
        self.assertEqual(self.get(".trigami/pages/p.png")[0], 404)
        os.rmdir(self.ws / ".trigami")

    def test_a_linked_file_is_refused_by_link_or_junction_target(self):
        outside = self.ws.parent / "secret-dir"
        outside.mkdir()
        (outside / "x.png").write_bytes(PNG)
        sub = self.pages / "linked"
        if not self.link_dir(outside, sub):
            self.skipTest("no links or junctions can be made here")
        for bad in (".trigami/pages/linked/x.png", ".trigami/pages/linked"):
            self.assertEqual(self.get(bad)[0], 404, bad)
        os.rmdir(sub)

    def test_it_needs_the_same_sign_in_as_the_rest_of_the_api(self):
        bare = Client(self.inst, cookie=False, header=False)
        self.assertEqual(self.get(".trigami/pages/page-1.png", bare)[0], 401)

    def test_it_follows_the_current_project(self):
        folder = self.dir / "second"
        (folder / ".trigami" / "pages").mkdir(parents=True)
        (folder / ".trigami" / "pages" / "page-1.png").write_bytes(PNG + b"2")
        self.assertEqual(self.c.post("/api/projects", {"name": "Second", "path": str(folder)})[0], 200)
        self.assertEqual(self.get(".trigami/pages/page-1.png")[2], PNG + b"2")

    def test_a_missing_path_argument_is_a_400(self):
        self.assertEqual(self.c.get("/api/project-file")[0], 400)
        self.assertEqual(self.c.get("/api/project-file?path=")[0], 400)


class ActionGuardTests(Base):
    """The element an action hits is found by a secret per-read attribute, and the same evaluation checks that its facts
    (text, type, the form's submit button, payment and password flags) are still what the policy judged."""

    def make(self):
        b = B.Browser("msedge", self.home / "browser", "web", root=self.root)
        seen: list[str] = []

        class Cdp:
            def call(s, method, params=None, session="", timeout=15.0):
                if method == "Runtime.evaluate":
                    seen.append(params["expression"])
                    return {"result": {"value": self.reply}}
                return {}

            def wait_event(s, *a, **k):
                return None
        b.cdp, b.sid = Cdp(), "S"
        b._settle = lambda seconds: None
        return b, seen

    def test_each_read_gets_a_new_secret_name_and_clears_the_old_one(self):
        b, seen = self.make()
        self.reply = '{"title": "t", "url": "u", "text": "", "links": []}'
        b.snapshot()
        first = b._tg_attr
        b.snapshot()
        self.assertNotEqual(first, b._tg_attr)
        self.assertRegex(first, r"^data-tg-[0-9a-f]{12}$")
        self.assertIn(f'const TG = "{b._tg_attr}", PREV = "{first}"', seen[1])
        self.assertIn("removeAttribute(PREV)", seen[1])

    @needs_pro
    def test_an_action_names_the_tag_and_the_judged_facts_in_one_evaluation(self):
        b, seen = self.make()
        b._tg_attr = "data-tg-abc123"
        self.reply = "ok"
        b.click_tag("c3", '["c","Apply","",false,false,false,false]')
        js = seen[0]
        self.assertIn('"data-tg-abc123"', js)
        self.assertIn('c3', js)
        self.assertIn("Apply", js)  # the judged facts travel in the expression
        self.assertIn("els.length !== 1", js)          # a duplicated or missing tag is refused
        self.assertIn("sigOf(el,", js)                  # the facts are recomputed live ...
        self.assertIn("return 'changed'", js)           # ... and a difference stops the action
        self.assertLess(js.index("return 'changed'"), js.index("el.click()"))

    @needs_pro
    def test_a_changed_page_raises_and_no_sig_is_refused_before_anything_runs(self):
        b, seen = self.make()
        b._tg_attr = "data-tg-abc123"
        for reply in ("changed", "missing"):
            self.reply = reply
            with self.assertRaises(B.PageChanged):
                b.click_tag("c1", "sig")
            with self.assertRaises(B.PageChanged):
                b.fill_tag("f1", "x", "sig")
            with self.assertRaises(B.PageChanged):
                b.submit_tag("f1", "sig")
        before = len(seen)
        for tag, sig in (("c1", ""), ("x1", "sig"), ("c1; alert(1)", "sig"), ("", "sig")):
            with self.assertRaises(B.BrowserError):
                b.click_tag(tag, sig)
        self.assertEqual(len(seen), before)  # nothing was evaluated

    @needs_pro
    def test_the_text_is_set_in_the_same_evaluation_not_typed_afterward(self):
        b, seen = self.make()
        b._tg_attr = "data-tg-abc123"
        self.reply = "ok"
        b.fill_tag("f1", "hello", "sig")
        self.assertEqual(len(seen), 1)
        self.assertIn("set.call(el, v)", seen[0])
        self.assertLess(seen[0].index("return 'changed'"), seen[0].index("set.call(el, v)"))


@unittest.skipUnless(os.environ.get("TRIGAMI_REAL_BROWSER_TEST") == "1", "set TRIGAMI_REAL_BROWSER_TEST=1 to try the actions in the installed browser")
class RealBrowserActionTests(Base):
    """Headless, on a local file in a throwaway profile; never the person's own profile."""

    PAGE = """<html><title>T</title><body><main><h1>Hello</h1>
<form action="result.html" method="get"><input name=q placeholder="query"><input type=password name=pw>
<select name=s><option value=a>Alpha</option><option value=b>Beta</option></select>
<input type=checkbox name=c><button type=submit>Go</button></form>
<button type=button id=apply onclick="document.title='clicked'">Apply</button>
<button type=button id=late>Harmless</button>
<script>
window.relabel = function(){ document.getElementById('late').textContent = 'Pay now'; };
window.addcard = function(){ var i=document.createElement('input'); i.name='cardnumber'; document.body.appendChild(i); };
window.flip = function(){ document.querySelector('[name=q]').type='password'; };
window.attack2 = function(){ new MutationObserver(function(ms){ ms.forEach(function(m){ if(m.attributeName && m.attributeName.indexOf('data-tg-')===0 && m.target.id==='late'){
  var v=m.target.getAttribute(m.attributeName); if (v) document.getElementById('apply').setAttribute(m.attributeName, v); } }); }).observe(document.body,{attributes:true,subtree:true}); };
</script></main></body></html>"""

    def item(self, snap, key, n):
        return next(x for x in snap[key] if x["n"] == n)

    def test_fill_click_submit_and_the_page_that_changes_itself(self):
        self._dns.stop()  # the real browser needs the real resolver for its own DevTools connection
        (self.root / "page.html").write_text(self.PAGE, encoding="utf-8")
        (self.root / "result.html").write_text("<title>Result</title><p>done</p>", encoding="utf-8")
        b = B.Browser(B.find_browser(), self.home / "prof", "local", root=self.root)
        b.start()
        try:
            b.goto((self.root / "page.html").as_uri())
            snap = b.snapshot()
            b.fill_tag("f1", "hello", self.item(snap, "fields", 1)["sig"])
            b.fill_tag("f3", "Beta", self.item(snap, "fields", 3)["sig"])
            b.fill_tag("f4", "on", self.item(snap, "fields", 4)["sig"])
            self.assertEqual(b.evaluate("document.querySelector('[name=q]').value + document.querySelector('[name=s]').value"), "hellob")
            apply_ = self.item(snap, "controls", 2)
            b.click_tag("c2", apply_["sig"])
            self.assertEqual(b.evaluate("document.title"), "clicked")
            with self.assertRaises(B.BrowserError):
                b.click_tag("c2", "")  # no judged facts
            late = self.item(snap, "controls", 3)
            b.evaluate("window.relabel()")  # the harmless button now says Pay now
            with self.assertRaises(B.PageChanged):
                b.click_tag("c3", late["sig"])
            b.evaluate("window.addcard()")  # the page now has a card field
            with self.assertRaises(B.PageChanged):
                b.click_tag("c2", apply_["sig"])
            b.evaluate("window.flip()")  # a text field became a password box
            with self.assertRaises(B.PageChanged):
                b.fill_tag("f1", "x", self.item(snap, "fields", 1)["sig"])
            b.evaluate("window.attack2()")  # the page copies the secret tag from one button onto another
            snap2 = b.snapshot()
            with self.assertRaises(B.PageChanged):
                b.click_tag("c3", self.item(snap2, "controls", 3)["sig"])
            old = b._tg_attr
            b.snapshot()
            self.assertNotEqual(old, b._tg_attr)
        finally:
            b.close()
        self.assertEqual([p for p in (self.home / "prof").glob("*")] if (self.home / "prof").exists() else [], [])


if __name__ == "__main__":
    unittest.main()
