"""Build 67 (1.12.2), worker W2: the home-network switch, Approve all, Settings > Memory "Lessons and skills", the sign-in switch and Ctrl K.
Source-level checks in the style of the build 66 UI tests; the page itself is checked by docs/screenshots/ui-1.12.2/pagecheck67_ui.py (not part of the suite)."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "trigami" / "ui" / "static"
HELP = ROOT / "trigami" / "ui" / "help"


def read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


APP, WIS, SK, CSS = read("app.js"), read("wisdom.js"), read("skillsui.js"), read("app.css")

HELP_SENTENCE = ("When this is on, any browser on your home network that has your private Trigami link can do what you can do at this computer, as your Windows user, including adding tools that run programs. A few things still need this computer's own screen: turning this switch on, the admin helper, showing saved secrets or sending them to a new address, and anything that opens access from outside your home network (remote access, the phone bot, Telegram). Leave it off if other people use your network or your link may have been shared. It can only be turned on at this computer.")


def block(src: str, start: str, end: str) -> str:
    i = src.index(start)
    return src[i:src.index(end, i)]


class HomeTrust(unittest.TestCase):
    def test_the_block_sits_under_braveheart_with_the_exact_wording(self):
        self.assertIn(HELP_SENTENCE, APP)
        self.assertIn('"Trust devices on my home network"', APP)
        self.assertLess(APP.index("var rowOther = safetyRow("), APP.index("var rowBh = safetyRow("))   # build 67 U2: the block sits in "Other devices", Braveheart is the last row
        self.assertLess(APP.index("var trust = homeTrustPanel("), APP.index("var otherKids = ["))

    def test_turning_it_on_confirms_with_the_same_sentence(self):
        b = block(APP, "function homeTrustPanel(", "function saveUI(")
        self.assertIn("message: HOME_TRUST_HELP", b)
        self.assertIn("askConfirm(", b)
        self.assertIn('"/api/safety/home_trust", { enabled: want }', b)

    def test_another_device_notes(self):
        b = block(APP, "function homeTrustPanel(", "function saveUI(")
        for text in ("Turn this on at ", "This device counts as your home network", "This device is not on your home network, so some actions stay locked."):
            self.assertIn(text, b, text)
        self.assertIn("sw.control.disabled = !local && !on", b)   # off + another device: disabled; on: can still be switched off

    def test_a_missing_route_leaves_the_block_hidden(self):
        b = block(APP, "function homeTrustPanel(", "function saveUI(")
        self.assertIn("hidden: true", b)
        self.assertIn('typeof r.enabled === "boolean"', b)


class Autostart(unittest.TestCase):
    def test_the_coming_soon_card_is_gone_and_the_switch_is_wired(self):
        self.assertNotIn("Coming soon", APP)
        self.assertNotIn("soonCard", APP)
        b = block(APP, "function autostartPanel()", "/* \"Trust devices on my home network\"")
        for text in ("Launch when I sign in", "Starts Trigami when you sign in to this computer. Off by default.", "Already set to start at sign-in",
                     "Not available on this system yet", "Change this at "):
            self.assertIn(text, b, text)
        self.assertIn('"/api/autostart"', b)
        self.assertIn("r.supported === true", b)   # a missing field reads as not available
        self.assertIn("e.status === 403", b)

    def test_the_card_is_in_general_startup(self):
        self.assertIn("start.appendChild(autostartPanel());", APP)


class ApproveAll(unittest.TestCase):
    def test_lessons(self):
        b = block(WIS, "function approveAll()", "function canPack(")
        self.assertIn('"Approve all " + plainN + " lesson"', WIS)
        self.assertIn("The assistant will be shown them as advice.", b)
        self.assertIn("bulk: true", b)
        self.assertIn("id: x.id, hash: x.hash", b)
        self.assertIn("maxBatch", b)
        for text in ("Approved ", " skipped (open "):
            self.assertIn(text, b, text)
        self.assertIn("ctx.askConfirm", b)
        self.assertIn("(!remoteNow || r.allow_remote_approve)", WIS)

    def test_skills(self):
        b = block(SK, "function bulkable(x)", "function waitingRow(")
        for text in ("!x.has_code", "x.code_reasons", 'x.source !== "imported"', "x.tainted_origin", "bulk: true", "Skills with scripts are not included; open those one at a time."):
            self.assertIn(text, b, text)
        self.assertIn('x.status === "pending"', b)
        self.assertIn("canBulk = r.can_bulk_skills === true", SK)   # hidden unless the server says this device may
        self.assertIn('"Approve all (" + plain.length + ")"', SK)
        self.assertIn('"Approve " + n + " skill"', SK)

    def test_the_toolkit_carries_the_confirm_dialog(self):
        self.assertIn("switchRow: switchRow, toast: toast, askConfirm: askConfirm, openSettings: openSettings }", APP)


class MemorySettings(unittest.TestCase):
    def test_section_and_shared_code(self):
        self.assertIn('h("h2", { text: "Wisdom" })', WIS)
        self.assertIn('"Open Wisdom"', WIS)
        self.assertIn("window.TrigamiWisdom.settingsSection(", APP)
        # one shared builder for both screens: the Wisdom page no longer builds its own select or switch
        self.assertEqual(WIS.count('/api/wisdom/remote-approve'), 1)
        self.assertEqual(WIS.count('{ auto_approve: want }'), 1)
        self.assertNotIn('lessonSettings(ctx, "wisdom-"', WIS)   # UI review 4: the Wisdom page no longer draws the settings
        self.assertIn('lessonSettings(ctx, "mem-wisdom-"', WIS)
        self.assertIn('draftSetting(ctx, !!(r && r.remote), "mem-")', WIS)
        self.assertIn("draftSetting: draftSetting", SK)
        self.assertIn('selId = (idp || "") + "skill-draft-mode"', SK)

    def test_the_old_ids_are_kept(self):
        self.assertIn('idp + "auto"', WIS)
        self.assertIn('"Allow approving lessons from other devices"', WIS)
        self.assertIn('"Draft skills after multi-step tasks"', SK)

    def test_help_text_per_control(self):
        self.assertIn("Off: every lesson waits for you.", WIS)
        self.assertIn("Off by default. When on, a lesson can be approved from another device", WIS)
        self.assertIn("After a task with several steps, Trigami can write the steps down", SK)


class Search(unittest.TestCase):
    def test_the_new_entries_and_words(self):
        pal = block(APP, "function paletteItems()", "function paletteMatch(")
        for label in ("Trust devices on my home network", "Launch when I sign in", "Lessons and skills", "Let Trigami approve its own lessons",
                      "Allow approving lessons from other devices", "Draft skills after multi-step tasks", "Approve waiting lessons and skills", "Go to Skills", "Go to Wisdom (lessons)"):
            self.assertIn(label, pal, label)
        words = pal.lower()
        for word in ("approve", "approval", "lessons", "wisdom", "skills", "trust", "home network", "launch", "sign in", "startup"):
            self.assertIn(word if " " not in word else word.split()[0], words, word)
        self.assertIn("safety.home_trust", pal)
        self.assertIn("general.autostart", pal)
        self.assertIn("memory.lessons", pal)
        self.assertIn('wantTab("skills")', pal)

    def test_the_wisdom_screen_takes_a_tab_request(self):
        self.assertIn("wantTab: function (t)", WIS)
        self.assertIn("wantTab = \"\"; }", WIS)
        self.assertIn('wantTab: function (t)', WIS)

    def test_every_word_finds_something_with_the_real_matcher(self):
        """Mirror of paletteMatch: every token must appear in an item's label + keys."""
        pal = block(APP, "function paletteItems()", "function paletteMatch(")
        entries = re.findall(r'\["([^"]+)", "(?:safety|general|memory)", "[^"]*", "([^"]*)"\]', pal)
        entries += re.findall(r'add\("Screens", "([^"]+)", "[^"]*", "([^"]*)"', pal)
        self.assertGreaterEqual(len(entries), 9)
        hay = [(a + " " + b).lower() for a, b in entries]
        for q in ("approve", "approval", "lessons", "wisdom", "skills", "trust", "home network", "launch", "sign in", "startup"):
            self.assertTrue(any(all(t in k for t in q.split()) for k in hay), q)


class NoHtmlFromData(unittest.TestCase):
    def test_new_code_never_builds_html(self):
        regions = [block(APP, "function noteComputerName(", "function saveUI("), block(WIS, "function lessonSettings(", "function render(root, ctx)"),
                   block(WIS, "function approveAll()", "function canPack("), block(SK, "function bulkable(x)", "function row(x)")]
        for r in regions:
            for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
                self.assertNotIn(banned, r, banned)

    def test_server_text_only_through_text_helpers(self):
        b = block(APP, "function autostartPanel()", "function saveUI(")
        self.assertIn('"Found: " + String(r.existing).slice(0, 160)', b)   # the start entry's description is a text node, cut short
        self.assertIn("found.textContent", b)


class Help(unittest.TestCase):
    def test_pages_mention_approve_all_and_the_new_home(self):
        w = (HELP / "wisdom.md").read_text(encoding="utf-8")
        s = (HELP / "skills.md").read_text(encoding="utf-8")
        self.assertIn("Approve all", w)
        self.assertIn("Settings > Wisdom and memory", w)
        self.assertIn("Approve all", s)
        self.assertIn("Skills with scripts", s)
        self.assertIn("Settings > Wisdom and memory", s)


class Phone(unittest.TestCase):
    def test_the_buttons_wrap_and_are_tall_enough_on_a_phone(self):
        self.assertIn(".wisdom-approve-all, .skills-approve-all", CSS)
        self.assertIn("flex-wrap: wrap", CSS[CSS.index(".wisdom-approve-all, .skills-approve-all"):])


if __name__ == "__main__":
    unittest.main()
