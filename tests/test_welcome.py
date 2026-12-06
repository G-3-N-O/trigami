"""The first-run checklist and the Settings search (docs/NEW_USER_WALK.md).

The checklist logic is one pure function (`welcome.js`), tested under node with the three states. The search test
checks that every setting the Settings screens mark with `data-setting` can be found with Ctrl+K, so a new
setting cannot be added without a palette entry."""

from __future__ import annotations

import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "trigami" / "ui" / "static"
APP = (STATIC / "app.js").read_text(encoding="utf-8")

# Status lines that live inside a setting and are not settings of their own.
NOT_SETTINGS = {"safety.sandbox_network_status"}
SCREENS = ("general", "safety", "models", "memory", "phone", "connections", "extensions", "advanced", "projects")


class ChecklistTests(unittest.TestCase):
    def test_node_suite_passes(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not on PATH")
        r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "welcome.test.js")], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-4000:])
        self.assertRegex(r.stdout, r"fail 0")

    def test_page_loads_the_script_and_the_window_uses_it(self):
        index = (STATIC / "index.html").read_text(encoding="utf-8")
        self.assertIn('<script src="/welcome.js" defer></script>', index)
        self.assertLess(index.index("/welcome.js"), index.index("/app.js"))
        self.assertIn("TrigamiWelcome.steps(S.st, S.health)", APP)
        self.assertIn("function setupChecklist", APP)
        self.assertNotIn("innerHTML", (STATIC / "welcome.js").read_text(encoding="utf-8"))


class SettingsSearchTests(unittest.TestCase):
    def test_every_setting_can_be_found_with_the_palette(self):
        a, b = APP.index("function paletteItems()"), APP.index("function paletteMatch(")
        palette = APP[a:b]
        keys = set(re.findall(r'"((?:%s)\.[a-z_]+(?:\.[a-z_]+)*)"' % "|".join(SCREENS), palette))
        keys |= {s for s in SCREENS}
        rest = APP[:a] + APP[b:]
        literals = set(re.findall(r'"((?:%s)\.[a-z_]+(?:\.[a-z_]+)*)"' % "|".join(SCREENS), rest)) - NOT_SETTINGS
        missing = sorted(x for x in literals if not any(x == k or x.startswith(k + ".") for k in keys))
        self.assertEqual(missing, [], f"settings with no Ctrl+K entry: {missing}")

    def test_the_newer_settings_have_palette_entries(self):
        for label in ("Tools the sandbox may read", "Share with my other computers", "Use a model on another computer",
                      "Idle shutdown", "Test long-conversation recall", "Eyes: watch my screen and coach me"):
            self.assertIn('"%s"' % label, APP)

    def test_the_checklist_has_a_palette_entry(self):
        self.assertIn('"Setup checklist"', APP)


if __name__ == "__main__":
    unittest.main()
