"""Public text stays current (launch build, deep-dive items B4, S6, S7, S12).

The README and the user guide must not name a Trigami version in prose (they go stale with every release; Settings >
About shows the real one), must not claim "one required dependency", and the recommended-models guide must name every
everyday pick in recommended.json, so the app and the guide agree."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# A three-part version such as 1.17.0, but not an address such as 127.0.0.1 or 192.168.1.20 (no fourth part).
VERSION = re.compile(r"(?<![\d.])\d+\.\d+\.\d+(?!\.?\d)")
# Three-part numbers that are not Trigami versions (Python, tools). Add here only with a reason.
ALLOWED = {"3.12.10"}  # a Python release in a measurement note

# Guide pages owned by other launch tracks (T3: safety-and-braveheart.md, T10: updates.md). Each still has a version in
# its prose; a request to remove it is filed. Drop the name from this set once that page is clean.
NOT_YET: set[str] = set()


def public_pages() -> list[Path]:
    pages = [ROOT / "README.md"]
    pages += sorted(p for p in (ROOT / "docs" / "guide").glob("*.md") if p.name not in NOT_YET)
    return pages


class PublicTextTests(unittest.TestCase):
    def test_no_trigami_version_numbers_in_readme_or_guide(self):
        found = []
        for page in public_pages():
            for n, line in enumerate(page.read_text(encoding="utf-8").splitlines(), 1):
                for v in VERSION.findall(line):
                    if v not in ALLOWED:
                        found.append(f"{page.relative_to(ROOT)}:{n}: {v}")
        self.assertEqual(found, [], "point at Settings > About instead of naming a version")

    def test_the_version_pattern_skips_addresses(self):
        self.assertEqual(VERSION.findall("http://127.0.0.1:11434 and 192.168.1.20"), [])
        self.assertEqual(VERSION.findall("version 1.17.0, or 1.3.0."), ["1.17.0", "1.3.0"])

    def test_no_one_required_dependency_claim(self):
        for page in [p for p in public_pages() + [ROOT / "CONTRIBUTING.md", ROOT / "ARCHITECTURE.md"] if p.exists()]:  # ARCHITECTURE.md is not in the public export
            self.assertNotIn("one required dependency", page.read_text(encoding="utf-8").lower(), page.name)

    def test_readme_says_telegram_approvals_are_free_and_mentions_the_update_check(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        free = text[text.index("**Free**"):text.index("**Pro**")]
        self.assertIn("Telegram", free)
        self.assertIn("Once a day Trigami asks trigami.dev if a newer version is out; nothing about you is sent; "
                      "switch it off in Settings > About.", text)
        self.assertNotIn("Business", text)

    def test_no_code_name_leftovers(self):
        for rel in ("README.md", "ARCHITECTURE.md", "docs/REFERENCE.md", "models.example.toml",
                    "trigami/setup/catalog.json", "trigami/setup/rig.py"):
            if not (ROOT / rel).exists():  # ARCHITECTURE.md is not in the public export
                continue
            text = (ROOT / rel).read_text(encoding="utf-8").lower()
            for word in ("steadyhand", "strata", "uncensored"):
                self.assertNotIn(word, text, rel)

    def test_security_policy_has_no_bracket_placeholder(self):
        text = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
        self.assertNotIn("[SECURITY CONTACT ADDRESS", text)


class RecommendedAgreementTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((ROOT / "trigami" / "setup" / "recommended.json").read_text(encoding="utf-8"))
        self.guide = (ROOT / "docs" / "guide" / "recommended-models.md").read_text(encoding="utf-8")

    def test_every_everyday_pick_is_in_the_guide(self):
        for m in self.data["models"]:
            if not m.get("advanced"):
                self.assertIn(m["name"], self.guide, m["id"])

    def test_ollama_picks_lead_and_basalt_is_advanced_and_last(self):
        models, tiers = self.data["models"], self.data["tiers"]
        self.assertEqual(models[0]["engine"], "ollama")
        basalt = [i for i, m in enumerate(models) if m["engine"] == "basalt"]
        self.assertTrue(basalt and all(models[i].get("advanced") for i in basalt))
        self.assertEqual(basalt, list(range(len(models) - len(basalt), len(models))))
        self.assertTrue(tiers[-1].get("advanced"))
        self.assertTrue(all(not t.get("advanced") for t in tiers[:-1]))


if __name__ == "__main__":
    unittest.main()
