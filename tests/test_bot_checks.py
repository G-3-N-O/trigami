"""Build 60, item 6: a site's bot check ends the attempt by default; the switch "Allow getting past bot checks" is off by default;
a CAPTCHA is never solved."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from trigami import botcheck
from trigami.config import Settings, dump_toml
from trigami.policy import DENY, Policy

SCRIPT = "from curl_cffi import requests\nr = requests.get(url, impersonate='chrome')\n"


class SettingTests(unittest.TestCase):
    def test_off_by_default_and_round_trips(self):
        self.assertFalse(Settings().bot_bypass)
        on = replace(Settings(), bot_bypass=True)
        self.assertTrue(Settings.from_dict(on.to_dict()).bot_bypass)
        self.assertIn("bot_bypass = true", dump_toml(on))
        with self.assertRaises(Exception):
            Settings.from_dict({"bot_bypass": "yes"})


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()

    def policy(self, **kw):
        return Policy(self.root, settings=replace(Settings(), **kw))

    def test_impersonation_is_refused_by_default(self):
        p = self.policy()
        for args in ({"command": "pip install curl_cffi"}, {"command": "python -c \"requests.get(u, impersonate='chrome')\""},
                     {"command": "pip install cloudscraper"}):
            d = p.check("shell", args)
            self.assertEqual((d.verdict, d.rule), (DENY, "bot.bypass"), args)
        d = p.check("write_file", {"path": "scrape.py", "content": SCRIPT})
        self.assertEqual((d.verdict, d.rule), (DENY, "bot.bypass"))

    def test_braveheart_does_not_open_it(self):
        d = self.policy(braveheart=True).check("write_file", {"path": "scrape.py", "content": SCRIPT})
        self.assertEqual((d.verdict, d.rule), (DENY, "bot.bypass"))

    def test_the_switch_allows_impersonation_but_never_captcha_solvers(self):
        p = self.policy(bot_bypass=True)
        self.assertNotEqual(p.check("write_file", {"path": "scrape.py", "content": SCRIPT}).rule, "bot.bypass")
        for settings in ({}, {"bot_bypass": True}, {"braveheart": True, "bot_bypass": True}):
            d = self.policy(**settings).check("shell", {"command": "pip install capsolver 2captcha-python"})
            self.assertEqual((d.verdict, d.rule), (DENY, "bot.captcha"), settings)

    def test_ordinary_source_and_look_alikes_are_not_refused(self):
        p = self.policy()
        nl = chr(10)
        own_code = nl.join(['_BOT = re.compile(r"curl[_-]cffi|cloudscraper")', 'HELP = "do not use curl_cffi"', 'def f(): return "2captcha"', ""])
        cases = (("trigami/policy.py", own_code), ("tests/t.py", "SCRIPT = 'from curl_cffi import requests'" + nl),
                 ("requirements.lock", "curl_cffi==0.7" + nl), ("auth.py", "token = client.impersonate = user" + nl),
                 ("t.py", "def test_captcha_bypass_switch(): pass" + nl))
        for path, content in cases:
            d = p.check("write_file", {"path": path, "content": content})
            self.assertNotIn(d.rule, ("bot.bypass", "bot.captcha"), path)
        for cmd in ("curl --tls-client-cert c.pem https://x", "grep ErrNoDriver log.txt", "run mtls_client.py"):
            self.assertNotIn(p.check("shell", {"command": cmd}).rule, ("bot.bypass", "bot.captcha"), cmd)

    def test_imports_and_manifests_are_still_caught(self):
        p = self.policy()
        nl = chr(10)
        cases = (("a.py", "import os" + nl + "from curl_cffi import requests" + nl), ("requirements.txt", "curl-cffi==0.7" + nl),
                 ("package.json", '{"dependencies": {"puppeteer-extra-plugin-stealth": "1"}}'),
                 ("b.py", "  import cloudscraper" + nl))
        for path, content in cases:
            d = p.check("write_file", {"path": path, "content": content})
            self.assertEqual((d.verdict, d.rule), (DENY, "bot.bypass"), path)
        d = p.check("write_file", {"path": "c.py", "content": "import twocaptcha" + nl})
        self.assertEqual((d.verdict, d.rule), (DENY, "bot.captcha"))
        self.assertEqual(p.check("shell", {"command": "pip install curl.cffi"}).rule, "bot.bypass")
        self.assertEqual(p.check("shell", {"command": "pip install patchright"}).rule, "bot.bypass")

    def test_ordinary_commands_are_untouched(self):
        d = self.policy().check("shell", {"command": "python --version"})
        self.assertNotIn(d.rule, ("bot.bypass", "bot.captcha"))


class DetectionTests(unittest.TestCase):
    def test_cloudflare_page_is_a_bot_check(self):
        page = "<html><title>Just a moment...</title><script src='/cdn-cgi/challenge-platform/h/b'></script>"
        self.assertTrue(botcheck.is_bot_check(403, page))
        self.assertFalse(botcheck.is_bot_check(200, "<div class='g-recaptcha'></div>"))  # a normal page with a widget
        self.assertFalse(botcheck.is_bot_check(200, "<script src='/cdn-cgi/challenge-platform/h/b'></script>"))
        self.assertTrue(botcheck.is_bot_check(200, "<html><title>Just a moment...</title>"))
        self.assertTrue(botcheck.is_bot_check(403, "Access blocked by Cloudflare"))
        self.assertFalse(botcheck.is_bot_check(200, "<html>Price: $19.99</html>"))
        self.assertFalse(botcheck.is_bot_check(404, "not found"))

    def test_the_note_follows_the_switch(self):
        page = "Just a moment..."
        self.assertIn("Stop this attempt", botcheck.note_for(403, page, False))
        self.assertIn("allowed trying other routes", botcheck.note_for(403, page, True))
        self.assertEqual(botcheck.note_for(200, "fine", False), "")


if __name__ == "__main__":
    unittest.main()
