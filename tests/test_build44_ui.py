"""Build 44 (part C): static checks for the run card, notifications settings, service worker and help.
Stdlib only; runs node --check where node is available."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from importlib import resources

UI = resources.files("trigami.ui")
STATIC = UI.joinpath("static")
HELP = UI.joinpath("help")


def text(node) -> str:
    return node.read_text(encoding="utf-8")


class JsParses(unittest.TestCase):
    def test_node_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        for name in ("app.js", "notifyui.js", "sw.js", "notify.js"):
            path = str(STATIC.joinpath(name))
            r = subprocess.run([node, "--check", path], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, name + ": " + r.stderr)


class ServiceWorker(unittest.TestCase):
    def setUp(self):
        self.sw = text(STATIC.joinpath("sw.js"))

    def test_push_handler(self):
        self.assertIn('addEventListener("push"', self.sw)
        self.assertIn("showNotification", self.sw)
        self.assertIn("e.data.json()", self.sw)
        self.assertIn("/logo-mark-192.png", self.sw)
        self.assertIn("try {", self.sw)  # a bad payload still shows a generic title

    def test_same_origin_guard(self):
        self.assertIn("self.location.origin", self.sw)
        self.assertIn("url.origin !== self.location.origin", self.sw)
        self.assertIn('addEventListener("notificationclick"', self.sw)

    def test_still_caches_nothing(self):
        for word in ("caches.", "cache.put", "cache.add", "event.respondWith", "e.respondWith"):
            self.assertNotIn(word, self.sw)

    def test_manifest_and_apple_tags(self):
        m = json.loads(text(STATIC.joinpath("manifest.webmanifest")))
        self.assertEqual(m["start_url"], "/")
        self.assertEqual(m["display"], "standalone")
        sizes = {i["sizes"] for i in m["icons"]}
        self.assertTrue({"192x192", "512x512"} <= sizes)
        html = text(STATIC.joinpath("index.html"))
        self.assertIn("apple-mobile-web-app-capable", html)
        self.assertIn("apple-touch-icon", html)
        self.assertIn('src="/notifyui.js"', html)
        self.assertLess(html.index("/notifyui.js"), html.index('src="/app.js"'))


class UiStrings(unittest.TestCase):
    def setUp(self):
        self.app = text(STATIC.joinpath("app.js"))
        self.nui = text(STATIC.joinpath("notifyui.js"))
        self.css = text(STATIC.joinpath("app.css"))

    def test_card_labels_and_sections(self):
        for s in ("Finished, needs you", "Your next steps", "Verified", "Not verified", "Stopped", "Failed"):
            self.assertIn(s, self.nui)
        self.assertIn("runcard", self.css)
        self.assertIn("addRunCard(p.card", self.app)   # build 67: the failed-run options ride along as a second argument
        self.assertIn("addRunCard(t.card", self.app)

    def test_status_and_seen(self):
        self.assertIn("Done, needs you", self.app)
        self.assertIn("c.needs_you", self.app)
        self.assertIn("c.unread", self.app)
        self.assertIn("p.needs_you_count", self.app)
        self.assertIn('"/seen"', self.app)
        self.assertIn("unread-dot", self.css)

    def test_notice_and_deep_link(self):
        self.assertIn('"notice"', self.app)
        self.assertIn("function onNotice", self.app)
        self.assertIn("#chat=", self.app)
        self.assertIn("openFromHash", self.app)
        self.assertRegex(self.app, r"hashchange[\s\S]{0,300}openFromHash\(\)")

    def test_settings_notifications(self):
        self.assertIn('notifications: "phone"', self.app)   # build 67: the old id is an alias of Phone and alerts
        for s in ("Notify me on this phone/browser", "Remove device", "/api/notify/vapid", "/api/notify/devices",
                  "/api/notify/settings", "/api/notify/test/", "ntfy.sh", "Telegram", "Test", "Save email settings"):
            self.assertIn(s, self.nui)

    def test_email_password_is_write_only(self):
        # the password box is created empty and its saved state only shows as a placeholder
        self.assertIn('type: "password", id: "nt-pw", value: ""', self.nui)
        self.assertNotRegex(self.nui, r"em\.password\b")
        self.assertIn("password_set", self.nui)

    def test_no_html_sinks_in_new_code(self):
        for name, src in (("notifyui.js", self.nui),):
            for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
                self.assertNotIn(sink, src, name + " uses " + sink)
        # the card is built from DOM calls and textContent only
        i = self.nui.index("function card(")
        j = self.nui.index("web push (the same steps")
        self.assertNotIn("innerHTML", self.nui[i:j])
        self.assertNotIn("innerHTML", self.app[self.app.index("function addRunCard"):self.app.index("function openChat")])


class Help(unittest.TestCase):
    def test_index_lists_notifications(self):
        index = json.loads(text(HELP.joinpath("index.json")))
        self.assertIn("notifications", [p["slug"] for p in index])
        self.assertTrue(HELP.joinpath("notifications.md").is_file())

    def test_notifications_page_content(self):
        md = text(HELP.joinpath("notifications.md"))
        for s in ("free", "ntfy.sh is a public service", "Add to Home Screen", "Safari", "Chrome", "certificate",
                  "Notify me on this phone/browser", "Settings > Phone and alerts", "Your next steps"):
            self.assertIn(s, md)

    def test_american_english(self):
        for name in ("notifications.md", "phone.md", "settings.md"):
            md = text(HELP.joinpath(name)).lower()
            self.assertIsNone(re.search(r"\b(colour|behaviour|organis|cancell|favourite|licence)", md), name)


if __name__ == "__main__":
    unittest.main()
