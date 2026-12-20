"""Build 66 (1.12.1), worker W2: the skill draft card, the Skills tab setting, and the small UI fixes (items 0, 4, 5, 6, 7, 16).
Source-level checks like the build 65 UI tests, plus one node run for the wake hook. The page itself is checked by the headless script
(C:\\tmp\\trigami-scratch\\b66\\w2\\check66.py), which is not part of the suite."""
from __future__ import annotations

import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "trigami" / "ui" / "static"
HELP = ROOT / "trigami" / "ui" / "help"


def read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


SK, APP, CSS, WAKE = read("skillsui.js"), read("app.js"), read("app.css"), read("wake.js")


def offer_block() -> str:
    """The card code in skillsui.js (from its banner to the Skills tab)."""
    return SK[SK.index("the \"Save this as a skill?\" card"):SK.index("---- the tab ---")]


class Card(unittest.TestCase):
    def test_the_card_text_and_buttons(self):
        b = offer_block()
        for text in ("Save this as a skill?", "Draft it", "Not now", "Drafting a skill...", "Drafted a skill: ", " (waiting for your OK)",
                     "No skill drafted: ", "Could not draft a skill: ", "Finish the current task first."):
            self.assertIn(text, b, text)
        self.assertIn('"/api/skills/draft", { offer: o.offer }', b)
        self.assertIn('"/api/skills/offer/dismiss", { offer: o.offer }', b)

    def test_every_state_is_handled_and_a_quiet_one_shows_nothing(self):
        b = offer_block()
        for st in ("offered", "drafting", "drafted", "no_skill", "refused", "error"):
            self.assertIn(f'"{st}"', b, st)
        self.assertIn("node.hidden = true", b)   # queued, dismissed, expired and unknown states

    def test_server_text_is_never_html(self):
        b = offer_block()
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
            self.assertNotIn(banned, b)
        # the name and the reason come from the server and only ever go through the text helpers
        self.assertIn("cleanText(o.name", b)
        self.assertIn("cleanText(o.reason", b)
        for banned in ("innerHTML", "insertAdjacentHTML"):
            self.assertNotIn(banned, SK)

    def test_the_link_opens_wisdom_on_that_skill(self):
        self.assertIn("ctx.open(name)", offer_block())
        self.assertIn("window.TrigamiSkills.open(name); showScreen(\"wisdom\")", APP)

    def test_the_page_wires_the_event_the_run_end_and_the_chat_load(self):
        self.assertRegex(APP, r'EVENT_TYPES = \[[^\]]*"skill_draft"')
        self.assertIn('case "skill_draft": placeSkillOffer(p, true)', APP)
        i = APP.index('case "run_end"')
        run_end = APP[i:APP.index('case "queue":', i)]
        self.assertIn("p.skill_offer", run_end)
        self.assertIn("placeSkillOffer({ offer: p.skill_offer.offer", run_end)
        self.assertIn('"/api/skills/offers?chat=" + encodeURIComponent(chat)', APP)
        self.assertIn("rec.skill_drafts", APP)        # a reload shows the record first
        self.assertIn("addSkillSlot(t.run_id)", APP)  # a slot under every saved turn
        self.assertIn(".skill-slot:empty { display: none; }", CSS)

    def test_the_card_does_not_run_for_another_chat(self):
        self.assertIn("another chat: remember it only", APP)

    def test_the_card_is_usable_on_a_phone(self):
        self.assertRegex(CSS, r"@media \(max-width: 600px\) \{ \.skill-offer \.btn\.small \{ min-height: 44px; \}")

    def test_the_card_text_is_american_english(self):
        for banned in ("colour", "behaviour", "organis", "cancelled", "licence", "catalogue", "centre"):
            self.assertNotIn(banned, offer_block().lower())


class Setting(unittest.TestCase):
    def test_the_control_and_its_three_choices(self):
        self.assertIn("Draft skills after multi-step tasks", SK)
        for pair in ('["on", "On"]', '["ask", "Ask me each time"]', '["off", "Off"]'):
            self.assertIn(pair, SK)
        self.assertIn('"/api/skills/settings"', SK)
        self.assertIn("{ draft_mode: want }", SK)
        # UI review 4 (build 67): the setting lives in Settings > Wisdom and memory, no longer on the Skills tab
        self.assertNotIn("box.appendChild(draftSetting(ctx, remote));", SK)

    def test_another_device_gets_it_disabled_with_the_note(self):
        self.assertIn("Change this at the computer Trigami runs on.", SK)
        self.assertIn("sel.disabled = true", SK)
        self.assertIn("e.status === 403", SK)
        self.assertIn("if (remote) lock(", SK)

    def test_the_default_shown_before_the_server_answers_is_on(self):
        self.assertIn('var last = "on";', SK)

    def test_exported_to_the_page(self):
        self.assertIn("offerCard: offerCard, setOffer: setOffer", SK)


class SmallFixes(unittest.TestCase):
    def test_item_4_the_picker_refreshes_when_the_wake_finishes(self):
        self.assertIn("onReady: function () { refreshModelState(); }", APP)
        self.assertIn('typeof opts.onReady === "function"', WAKE)

    def test_item_4_the_node_suite_passes(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not on PATH")
        r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "wake.test.js")], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-1500:])

    def test_item_5_models_tabs_have_the_dropdown_on_a_phone(self):
        self.assertIn('id: "models-tab-select", cls: "tabs-select"', APP)
        self.assertIn("renderModelsScreen({ view: pick.value })", APP)
        self.assertIn(".models-nav > .tabs { display: none; }", CSS)
        self.assertIn("#mtab-", APP)   # the strip is still there for a wide screen

    def test_item_6_the_price_table_wraps_and_scrolls_inside_its_own_box(self):
        self.assertRegex(CSS, r"\.usage-scroll \{ overflow-x: auto; max-width: 100%;")
        self.assertRegex(CSS, r"@media \(max-width: 600px\) \{[^}]*\n\s*\.usage-table th, \.usage-table td \{ white-space: normal;")

    def test_item_7_no_reference_to_a_logo_that_does_not_exist(self):
        server = (ROOT / "trigami" / "ui" / "server.py").read_text(encoding="utf-8")
        self.assertNotIn("chatgpt-logo-white", server)
        self.assertNotIn("chatgpt-logo-white", APP)
        self.assertNotIn("siwc-logo", APP + CSS)

    def test_item_16_a_touch_tap_does_not_leave_a_bar_item_looking_selected(self):
        self.assertIn("@media (hover: hover) { .nav-item:hover", CSS)
        self.assertNotRegex(CSS, r"(?m)^\.nav-item:hover")

    def test_item_0_the_top_search_keeps_its_room_for_the_ctrl_k_label(self):
        m = re.search(r"\.topsearch \.topsearch-input \{([^}]*)\}", CSS)
        self.assertIsNotNone(m)
        self.assertIn("text-overflow: ellipsis", m.group(1))
        self.assertIn("padding: 0 78px 0 12px", m.group(1))   # beats `input[type="text"]` (the rule that used to win)
        self.assertIn(".topsearch-kbd { position: absolute; right: 8px;", CSS)


WARNING = ("With Braveheart on, Trigami answers its own question cards, so a malicious web page or file could get it to read or change "
           "anything on this computer that a restriction line does not hold back. With the defaults, three protections stay on: "
           "Trigami's own settings, its program files, and commands that wipe a drive.")  # build 84: Braveheart is allow all with restriction lines


class BraveheartWarning(unittest.TestCase):
    """D1: plain text only, under the switch, in the confirm dialog and in the help page. Nothing about what Braveheart allows changes."""

    def test_one_shared_sentence_under_the_switch_and_in_the_dialog(self):
        self.assertIn(f'var BRAVEHEART_WARNING = "{WARNING}"', APP)
        self.assertIn('h("p", { cls: "hint braveheart-warning", text: BRAVEHEART_WARNING })', APP)
        i = APP.index('title: "Turn Braveheart on?"')
        self.assertIn("BRAVEHEART_WARNING", APP[i:i + 500])
        quick = APP[APP.index("function quickSettings(root)"):APP.index("function openSettings(section, anchor)")]
        self.assertIn("BRAVEHEART_WARNING", quick)
        self.assertEqual(APP.count("BRAVEHEART_WARNING"), 4)

    def test_the_warning_sits_in_the_braveheart_panel_before_the_button(self):
        i = APP.index('bh.appendChild(h("p", { cls: "hint braveheart-warning"')
        self.assertLess(i, APP.index('text: "Turn Braveheart on"'))
        self.assertGreater(i, APP.index('data-setting": "safety.braveheart"'))

    def test_the_switch_logic_is_unchanged(self):
        self.assertIn('api("POST", "/api/braveheart", { confirm: true })', APP)
        self.assertIn('api("DELETE", "/api/braveheart")', APP)

    def test_the_help_page_says_it(self):
        md = (HELP / "safety.md").read_text(encoding="utf-8")
        self.assertIn("a malicious web page or file could get the assistant to read or change anything on this computer", md)   # build 84: the help page words it for the restriction lines
        self.assertIn("## How to turn on Braveheart", md)

    def test_only_one_switch_in_the_web_page(self):
        self.assertEqual(APP.count('text: "Turn Braveheart on"'), 1)


class ToolLabel(unittest.TestCase):
    def test_skill_propose_has_a_readable_row(self):
        self.assertIn('skill_propose: ["Draft skills after tasks"', APP)
        self.assertIn("turns the after-task skill draft off too", APP)


class TripwireBanner(unittest.TestCase):
    def test_the_banner_scrolls_inside_itself_so_a_phone_keeps_its_chat(self):
        js = read("tripwire.js")
        self.assertIn("max-height:30vh;overflow-y:auto", js)
        self.assertIn("flex:none", js)


class FastResult(unittest.TestCase):
    def test_a_late_click_answer_never_overwrites_a_result_the_event_already_brought(self):
        b = offer_block()
        self.assertIn('cur.data.state === "offered"', b)


class Files(unittest.TestCase):
    def test_every_file_the_server_lists_exists(self):
        from trigami.ui.server import STATIC_FILES
        missing = [f for f in STATIC_FILES if not (STATIC / f).is_file()]
        self.assertEqual(missing, [])

    def test_every_script_and_stylesheet_the_page_loads_is_served(self):
        from trigami.ui.server import STATIC_FILES
        index = read("index.html")
        for ref in re.findall(r'(?:src|href)="/([\w.-]+\.(?:js|css|png|ico|svg|webmanifest))"', index):
            self.assertIn(ref, STATIC_FILES, ref)
            self.assertTrue((STATIC / ref).is_file(), ref)

    def test_no_script_asks_for_a_root_file_that_is_not_served(self):
        from trigami.ui.server import STATIC_FILES
        for name in ("app.js", "skillsui.js", "wisdom.js", "usage.js", "rig.js"):
            for ref in re.findall(r'src: "/([\w.-]+\.(?:png|svg|ico|js|css))"', read(name)):
                self.assertIn(ref, STATIC_FILES, f"{name} asks for /{ref}")


class Help(unittest.TestCase):
    def test_the_help_page_explains_the_pass_and_the_setting(self):
        md = (HELP / "skills.md").read_text(encoding="utf-8")
        for word in ("The draft pass after a task", "Draft skills after multi-step tasks", "Ask me each time", "Draft it", "Not now",
                     "waiting for your OK", "At most 5 drafts a day", "Private mode", "computer Trigami runs on"):
            self.assertIn(word, md, word)
        for banned in ("colour", "behaviour", "organis", "cancelled", "licence", "catalogue", "centre"):
            self.assertNotIn(banned, md.lower())


if __name__ == "__main__":
    unittest.main()
