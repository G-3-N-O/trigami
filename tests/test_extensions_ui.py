"""Extensions through the GUI API and the terminal view: list, enable with a confirm, theme, audit, help.
Stub model only; nothing here reaches a real model or the local model ports."""

import json
import unittest

from .test_extensions import write_ext
from .test_tui import HAVE_TEXTUAL, TuiCase
from .ui_harness import GuiCase


class ExtensionsApiTests(GuiCase):
    def rows(self):
        return {r["name"]: r for r in self.c.get("/api/extensions")[2]["extensions"]}

    def audit(self):
        p = self.home / "audit.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def test_installed_examples_start_off_and_list_their_permissions(self):
        rows = self.rows()
        self.assertFalse(rows["aurora"]["enabled"])
        self.assertEqual([p["name"] for p in rows["aurora"]["permissions"]], ["theme"])
        self.assertEqual(rows["word-count"]["tools"][0]["name"], "count")
        self.assertTrue(rows["word-count"]["has_code"])

    def test_enable_needs_confirm_and_the_digest_shown(self):
        digest = self.rows()["word-count"]["digest"]
        s, _h, err = self.c.post("/api/extensions/word-count/enable", {"enabled": True, "digest": digest})
        self.assertEqual(s, 400)
        s, _h, err = self.c.post("/api/extensions/word-count/enable", {"enabled": True, "confirmed": True, "digest": "0" * 64})
        self.assertEqual(s, 409)
        self.assertFalse(self.rows()["word-count"]["enabled"])
        s, _h, body = self.c.post("/api/extensions/word-count/enable", {"enabled": True, "confirmed": True, "digest": digest})
        self.assertEqual(s, 200)
        self.assertTrue({r["name"]: r for r in body["extensions"]}["word-count"]["enabled"])
        self.assertTrue(any(a.get("tool") == "extension_enable" for a in self.audit()))
        self.c.post("/api/extensions/word-count/enable", {"enabled": False})
        self.assertFalse(self.rows()["word-count"]["enabled"])

    def test_unknown_or_broken_extension_cannot_be_enabled(self):
        write_ext(self.home, "old", api=9)
        row = self.rows()["old"]
        self.assertIn("API 9", row["error"])
        s, _h, _b = self.c.post("/api/extensions/old/enable", {"enabled": True, "confirmed": True, "digest": ""})
        self.assertEqual(s, 404)

    def test_theme_must_be_on_first_then_is_served(self):
        s, _h, _b = self.c.put("/api/extensions/theme", {"name": "aurora"})
        self.assertEqual(s, 400)
        digest = self.rows()["aurora"]["digest"]
        self.c.post("/api/extensions/aurora/enable", {"enabled": True, "confirmed": True, "digest": digest})
        s, _h, body = self.c.put("/api/extensions/theme", {"name": "aurora"})
        self.assertEqual(s, 200)
        self.assertEqual(body["theme"]["name"], "aurora")
        self.assertTrue(body["theme"]["dark"]["accent"].startswith("#"))
        self.c.post("/api/extensions/aurora/enable", {"enabled": False})
        self.assertIsNone(self.c.get("/api/extensions")[2]["theme"])

    def test_help_page_is_bundled_and_the_tab_is_wired(self):
        s, _h, body = self.c.get("/api/help")
        self.assertEqual(s, 200)
        self.assertIn("extensions", json.dumps(body))
        js = (__import__("pathlib").Path(__file__).parent.parent / "trigami" / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("secExtensions(body)", js)
        self.assertNotIn("Themes and add-ons", js)


@unittest.skipUnless(HAVE_TEXTUAL, "textual is not installed")
class ExtensionsTuiTests(TuiCase):
    async def test_extensions_command_lists_and_confirms_with_the_fingerprint(self):
        app = self.make_app()
        async with app.run_test(size=(120, 50)) as pilot:
            app._cmd_extensions("")
            text = "\n".join(app.chat_texts())
            self.assertIn("word-count", text)
            self.assertIn("aurora", text)
            row = {r["name"]: r for r in self.backend.api("GET", "/api/extensions")["extensions"]}["word-count"]
            app._cmd_extensions("on word-count")
            rows = {r["name"]: r for r in self.backend.api("GET", "/api/extensions")["extensions"]}
            self.assertFalse(rows["word-count"]["enabled"])
            self.assertIn("tools", "\n".join(app.chat_texts()))
            app._cmd_extensions(f"on word-count {row['fingerprint']}")
            rows = {r["name"]: r for r in self.backend.api("GET", "/api/extensions")["extensions"]}
            self.assertTrue(rows["word-count"]["enabled"])
            app._cmd_extensions("off word-count")
            rows = {r["name"]: r for r in self.backend.api("GET", "/api/extensions")["extensions"]}
            self.assertFalse(rows["word-count"]["enabled"])


if __name__ == "__main__":
    unittest.main()
