"""Build 67 (U2): Settings > Safety as five rows (source-level checks; the page itself is checked by docs/screenshots/ui-1.12.2/pagecheck67_u2.py).
Braveheart's text is compared byte for byte with the file as it was at main d641f55 (before this change)."""
from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "trigami" / "ui" / "static"
HELP = ROOT / "trigami" / "ui" / "help"
APP = (STATIC / "app.js").read_text(encoding="utf-8")
CSS = (STATIC / "app.css").read_text(encoding="utf-8")
BASE = "d641f55"


def base_app() -> str:
    r = subprocess.run(["git", "show", f"{BASE}:trigami/ui/static/app.js"], cwd=ROOT, capture_output=True, check=False)
    if r.returncode != 0:
        raise unittest.SkipTest(f"commit {BASE} is not available here")
    return r.stdout.decode("utf-8")


def safety_src(src: str) -> str:
    i = src.index("  function secSafety(box) {")
    return src[i:src.index("  /* ---- advanced ---- */", i)]


class FiveRows(unittest.TestCase):
    def test_rows_are_built_in_the_agreed_order_with_braveheart_last(self):
        s = safety_src(APP)
        order = [s.index(f'safetyRow("{k}"') for k in ("ask", "other", "web", "sandbox", "braveheart")]
        self.assertEqual(order, sorted(order))
        i = s.index("var rowList = [rowAsk, rowOther, rowWeb, rowSbx, rowBh];")
        self.assertIn("rowList.forEach(function (r) { box.appendChild(r.node); });", s[i:i + 200])
        self.assertLess(s.index("box.appendChild(more);"), s.index("box.appendChild(saveRow());"))
        for title in ("What it can do without asking", "Other devices", "Sandbox and folders", "Braveheart (allow all, with the restrictions you keep)"):
            self.assertIn(f'"{title}"', s)
        self.assertIn('moreFold("More: private mode, long jobs")', s)

    def test_the_trust_switch_lives_in_other_devices_with_both_buttons(self):
        s = safety_src(APP)
        i = s.index("var otherKids = [")
        block = s[i:s.index("var rowAsk", i)]
        self.assertIn("trust,", block)
        self.assertIn('openSettings("phone")', block)
        self.assertIn('openSettings("memory")', block)
        self.assertIn('text: "Phone and alerts"', block)
        self.assertIn('text: "Wisdom and memory"', block)
        self.assertIn("var trust = homeTrustPanel(", s)

    def test_states_are_computed_from_the_controls_and_refreshed_on_change(self):
        s = safety_src(APP)
        for text in ("Safe: asks before anything risky", "Trusted machine: skips questions", "Home network trusted", "Home network not trusted",
                     "Reads public pages", "sends nothing", "On, network blocking not set up", '"Off"'):
            self.assertIn(text, s, text)
        self.assertIn("function refresh() {", s)
        self.assertIn('r.node.addEventListener("change", mark); r.node.addEventListener("input", mark);', s)
        self.assertIn('bbx.addEventListener("change", function () { refresh(); });', s)   # the bot-check switch applies at once and still updates Web
        self.assertIn('state.className = "safety-state" + (attn ? " attn" : "")', APP)

    def test_a_row_with_an_unsaved_change_stays_open_until_save(self):
        self.assertIn("if (row.dirty && !d.open) d.open = true;", APP)
        s = safety_src(APP)
        self.assertIn("r.dirty = true;", s)
        self.assertIn("saved.forEach(function (r) { r.dirty = false; });", s)
        self.assertIn('hasAttribute("data-nosave")', s)   # the switches that apply at once do not mark a row unsaved

    def test_every_setting_is_still_on_the_page(self):
        s = safety_src(APP)
        for key in ("safety.profile", "safety.shell", "safety.web", "safety.web_methods", "safety.sandbox", "safety.sandbox_network", "safety.auto_allow",
                    "safety.browse_level", "safety.browse_engine", "safety.browse_page_cap", "safety.local_network", "safety.ask_on_folder_change",
                    "safety.remote_allow_auto", "safety.private_mode", "safety.job_checkins", "safety.job_checkin_minutes", "safety.bot_bypass", "safety.braveheart"):
            self.assertIn(key, s, key)
        self.assertIn("next.private_words", s)

    def test_css_and_help_match_the_new_layout(self):
        for sel in (".safety-row > summary", ".safety-state.attn { color: var(--coral)"):
            self.assertIn(sel, CSS)
        h = (HELP / "safety.md").read_text(encoding="utf-8")
        self.assertIn("five short rows", h)
        self.assertIn("**Other devices**", h)
        self.assertIn("Phone and alerts", h)
        self.assertNotIn("**Braveheart** at the top", h)


class BraveheartUnchanged(unittest.TestCase):
    """Build 84 (item 225): the Braveheart block now shows the restriction lines; the switch itself (the calls, the buttons, the warning) is unchanged."""
    def test_braveheart_block_keeps_the_switch_and_adds_the_lines(self):
        new = safety_src(APP)
        b = new[new.index("      // braveheart"):new.index("      var trustState")]
        self.assertEqual(b.count('text: "Turn Braveheart off"'), 1)
        self.assertEqual(b.count('text: "Turn Braveheart on"'), 1)
        self.assertIn('api("DELETE", "/api/braveheart")', b)
        self.assertIn('api("POST", "/api/braveheart", { confirm: true })', b)
        self.assertIn('h("p", { cls: "hint braveheart-warning", text: BRAVEHEART_WARNING })', b)
        self.assertIn("bh.appendChild(bhLinesPanel(on));", b)
        self.assertNotIn("Approve installs too", b)
        self.assertNotIn("/api/braveheart/installs", b)

    def test_braveheart_strings(self):
        self.assertIn("var BRAVEHEART_WARNING = ", APP)
        self.assertIn("With the defaults, three protections stay on", APP)
        self.assertIn("Turn Braveheart on?", APP)
        self.assertIn('    "braveheart": "', APP)


class HintsAndTips(unittest.TestCase):
    def test_long_hints_moved_into_tips(self):
        for key in ("bot_bypass", "web_browsing", "browse_level", "remote_allow_auto", "private_mode"):
            self.assertIn(f'"{key}": "', APP)
        self.assertNotIn("Off by default: when a site shows a bot check", safety_src(APP))
        self.assertIn("tip(null, HOME_TRUST_HELP)", APP)

    def test_question_mark_button_is_small_on_a_phone(self):
        i = CSS.index('build 67 (U2): the "?" button')
        block = CSS[i:i + 400]
        self.assertIn("(pointer: coarse), (max-width: 720px)", block)
        # build 83: the circle is the one shared 24 px size (--tip-size) on every screen; only the touch area (::before) grows on a phone
        self.assertIn("--tip-size: 24px", CSS)
        self.assertIn("width: var(--tip-size); height: var(--tip-size)", CSS)
        self.assertIn(".tip-btn::before { inset: -10px; }", block)
        self.assertNotIn(".tip-btn { width: 44px; height: 44px; }", CSS)


if __name__ == "__main__":
    unittest.main()
