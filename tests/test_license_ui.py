"""Settings > License through the GUI API, and the Pro gates (browse Full, phone). A fake activation server
signed with a throwaway key stands in for Supabase; nothing here touches a network."""

import json
import os
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from trigami import licensing
from trigami.config import Settings
from trigami.licensing import buildflags
from trigami.licensing import keys as K
from trigami.licensing import manager as M
from trigami.licensing import propkg
from trigami.licensing.token import KEY_PREFIX, TOKEN_PREFIX, b64u_encode, sign
from trigami.policy import Policy

from ._pro import needs_pro
from .test_tui import HAVE_TEXTUAL, TuiCase
from .ui_harness import GuiCase

T = 1793000000.0


class LicenseApiTests(GuiCase):
    def setUp(self):
        self.priv = Ed25519PrivateKey.generate()
        pub = b64u_encode(self.priv.public_key().public_bytes_raw())
        qa = mock.patch.object(buildflags, "ALLOW_TEST_KEYS", True)  # test keys are honored in QA builds only
        qa.start()
        self.addCleanup(qa.stop)
        pro = mock.patch.object(propkg, "present", return_value=True)  # the signed build (the Pro package is there)
        pro.start()
        self.addCleanup(pro.stop)
        p = mock.patch.dict(os.environ, {K.LICENSE_TEST_ENV: pub})
        p.start()
        self.addCleanup(p.stop)
        self.calls = []

        def fake(url, body):
            self.calls.append(body["op"])
            tok = sign({"v": 1, "typ": "activation", "kind": "license", "lid": "L", "mid": body["mid"], "plan": "pro",
                        "seats": 1, "term": "perpetual", "uu": "2099-01-01", "vu": "", "iat": int(__import__("time").time())},
                       TOKEN_PREFIX, self.priv)
            out = {"ok": True, "token": tok, "machines": {"used": 1, "limit": 3, "list": [{"id": body["mid"][:12], "name": "T"}]}}
            if body["op"] == "activate":
                out["key"] = sign({"v": 1, "typ": "license", "lid": "L"}, KEY_PREFIX, self.priv)
            return 200, out

        d = mock.patch.object(M, "_default_post", fake)
        d.start()
        self.addCleanup(d.stop)
        api = mock.patch.object(K, "plans", return_value={**K.plans.__wrapped__(), "api_base": "https://example.test/fn"})
        api.start()
        self.addCleanup(api.stop)
        licensing.uninstall()
        super().setUp()

    def test_status_is_free_and_shows_version_and_links(self):
        s, _h, b = self.c.get("/api/license")
        self.assertEqual(s, 200)
        self.assertEqual((b["plan"], b["pro_on"], b["can_trial"]), ("free", False, True))
        self.assertTrue(b["version"] and b["build"] == "106")
        self.assertTrue(b["links"]["buy_pro"].startswith("https://"))
        self.assertNotIn("token", json.dumps(b).lower().replace("trial", ""))

    def test_activate_trial_and_deactivate_with_audit(self):
        s, _h, b = self.c.post("/api/license/activate", {"code": "bad key!"})
        self.assertEqual(s, 400)
        key = sign({"v": 1, "typ": "license", "lid": "L"}, KEY_PREFIX, self.priv)
        s, _h, b = self.c.post("/api/license/activate", {"code": key})
        self.assertEqual((s, b["pro_on"], b["plan"]), (200, True, "pro"))
        self.assertTrue(b["test_mode"])
        self.assertNotIn(key, json.dumps(b))
        audit = (self.home / "audit.jsonl").read_text()
        self.assertIn("license_activate", audit)
        self.assertNotIn(key, audit)
        s, _h, b = self.c.post("/api/license/deactivate", {})
        self.assertEqual(b["plan"], "free")

    def test_trial_over_the_api(self):
        s, _h, b = self.c.post("/api/license/trial", {})
        self.assertEqual(s, 200, b)
        self.assertEqual(self.calls, ["trial"])

    def test_the_settings_tab_and_terminal_command_exist(self):
        root = Path(__file__).parent.parent / "trigami"
        js = (root / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn('license: "about"', js)   # build 67: License is under About
        self.assertIn("secLicense(body)", js)
        from trigami.tui.core import COMMANDS
        self.assertIn("license", [c.name for c in COMMANDS])


class GateTests(unittest.TestCase):
    def setUp(self):
        pub = b64u_encode(Ed25519PrivateKey.generate().public_key().public_bytes_raw())
        qa = mock.patch.object(buildflags, "ALLOW_TEST_KEYS", True)
        qa.start()
        self.addCleanup(qa.stop)
        pro = mock.patch.object(propkg, "present", return_value=True)
        pro.start()
        self.addCleanup(pro.stop)
        p = mock.patch.dict(os.environ, {K.LICENSE_TEST_ENV: pub})  # licensing is switched on (a key exists), nobody has a license
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        licensing.uninstall()

    def test_the_real_entry_point_installs_the_gate_and_main_does_not(self):
        from trigami import cli
        with mock.patch("builtins.print"):
            licensing.uninstall()
            self.assertEqual(cli.main(["--version"]), 0)
            self.assertIsNone(licensing.current())          # unit tests that call main are never gated
            self.assertEqual(cli.entry(["--version"]), 0)
            self.assertIsNotNone(licensing.current())        # the console script, python -m trigami and the exe are

    def test_a_build_that_cannot_check_licenses_runs_as_free(self):
        """2.0 (B7): no embedded public key used to unlock every Pro feature; now it is Free."""
        os.environ.pop(K.LICENSE_TEST_ENV, None)
        licensing.install(Path(os.environ["TRIGAMI_HOME"]), post=mock.Mock(), mid="0" * 32)
        pol = Policy(Path.cwd(), settings=replace(Settings(), browse_level="full"))
        self.assertEqual(pol.browse_level(), "look")
        from trigami.ui import console_link
        self.assertIn("Pro feature", console_link.blocked_reason(mock.Mock(settings_for=lambda: None)))

    def test_a_source_build_without_the_pro_package_runs_as_free(self):
        with mock.patch.object(propkg, "present", return_value=False):
            pol = Policy(Path.cwd(), settings=replace(Settings(), browse_level="full"))
            licensing.install(Path(os.environ["TRIGAMI_HOME"]), post=mock.Mock(), mid="0" * 32)
            self.assertEqual(pol.browse_level(), "look")

    def test_browse_full_falls_back_to_look_without_pro_and_never_loosens(self):
        s = replace(Settings(), browse_level="full")
        pol = Policy(Path.cwd(), settings=s)
        self.assertEqual(pol.browse_level(), "full")  # not installed: the unit-test default
        licensing.install(Path(os.environ["TRIGAMI_HOME"]), post=mock.Mock(), mid="0" * 32)
        self.assertEqual(pol.browse_level(), "look")
        pol2 = Policy(Path.cwd(), settings=replace(Settings(), browse_level="look"))
        self.assertEqual(pol2.browse_level(), "look")
        pol3 = Policy(Path.cwd(), settings=replace(Settings(), browse_level="off"))
        self.assertEqual(pol3.browse_level(), "off")

    def test_the_browse_tool_explains_the_gate(self):
        from trigami import browser
        b = browser.Browser.__new__(browser.Browser)
        src = Path(browser.__file__).read_text(encoding="utf-8")
        self.assertIn("Full web browsing is a Pro feature", src)

    def test_admin_helper_setup_and_requests_wait_for_pro_but_removal_does_not(self):
        from trigami import adminhelper
        licensing.install(Path(os.environ["TRIGAMI_HOME"]), post=mock.Mock(), mid="0" * 32)
        ok, why = adminhelper.install(mock.Mock())
        self.assertFalse(ok)
        self.assertIn("Pro feature", why)
        r = adminhelper.request(next(iter(adminhelper.ALLOWED_IDS)), mock.Mock())
        self.assertFalse(r.ok)
        self.assertIn("Pro feature", r.why)

    def test_telegram_approval_pings_stay_free_while_the_phone_console_is_pro(self):
        from trigami.ui import console_link
        from trigami.ui.phone import PhoneBridge
        licensing.install(Path(os.environ["TRIGAMI_HOME"]), post=mock.Mock(), mid="0" * 32)
        self.assertIn("Pro feature", console_link.blocked_reason(mock.Mock()))
        bridge = PhoneBridge.__new__(PhoneBridge)
        bridge.app = mock.Mock(run_id=None, run_remote_problem="", settings_for=lambda: None)
        self.assertNotIn("Pro feature", bridge.blocked_reason())

    def test_telegram_approval_pings_stay_free_while_the_phone_console_is_pro(self):
        from trigami.ui import console_link
        from trigami.ui.phone import PhoneBridge
        licensing.install(Path(os.environ['TRIGAMI_HOME']), post=mock.Mock(), mid='0' * 32)
        self.assertIn('Pro feature', console_link.blocked_reason(mock.Mock()))
        bridge = PhoneBridge.__new__(PhoneBridge)
        bridge.app = mock.Mock(run_id=None, run_remote_problem='', settings_for=lambda: None)
        self.assertNotIn('Pro feature', bridge.blocked_reason())

    def test_phone_is_blocked_with_a_friendly_reason(self):
        from trigami.ui import console_link
        licensing.install(Path(os.environ["TRIGAMI_HOME"]), post=mock.Mock(), mid="0" * 32)
        why = console_link.blocked_reason(mock.Mock())
        self.assertIn("Pro feature", why)
        self.assertIn("$49 once", why)


@unittest.skipUnless(HAVE_TEXTUAL, "textual is not installed")
class LicenseTuiTests(TuiCase):
    async def test_license_command_and_tab_show_the_plan_and_version(self):
        app = self.make_app()
        async with app.run_test(size=(120, 50)) as pilot:
            app._cmd_license("")
            text = chr(10).join(app.chat_texts())
            self.assertIn("Plan: Free", text)
            self.assertIn("build 106", text)
            app._cmd_license("bogus")
            self.assertIn("Use /license", chr(10).join(app.chat_texts()))
            app.open_settings("license")
            await pilot.pause()
            shown = str(app.screen.query_one("#lic-lines").render())
            self.assertIn("Free", shown)
            self.assertIn("Buy Pro", shown)


if __name__ == "__main__":
    unittest.main()
