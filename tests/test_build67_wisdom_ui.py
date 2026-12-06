"""Build 67 (1.12.2), U3: the Wisdom page (UI review proposals 4 to 7).

Static checks on the page code and help, route tests for the `goto` hint and the new refusal wording (a fake phone stands in; the
server is made to look remote with a LAN bind address, as the build 62 and 65 tests do)."""
import re
import unittest
from pathlib import Path

from trigami.remote.store import write_wisdom_setting
from trigami.ui import localonly
from trigami.ui.store import ApiError
from trigami.wisdom import Wisdom, content_hash

from .test_build65_skills_ui import Base as SkillsBase
from .test_remote_setup import FakePhone
from ._pro import needs_pro

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "trigami" / "ui"
WIS = (UI / "static" / "wisdom.js").read_text(encoding="utf-8")
SK = (UI / "static" / "skillsui.js").read_text(encoding="utf-8")
APP = (UI / "static" / "app.js").read_text(encoding="utf-8")
CSS = (UI / "static" / "app.css").read_text(encoding="utf-8")
HELP = UI / "help"


def block(text, start, end):
    i = text.index(start)
    return text[i:text.index(end, i)]


class ApiErrorTests(unittest.TestCase):
    def test_goto_is_optional_and_the_old_body_is_unchanged(self):
        self.assertEqual(ApiError(403, "no").body(), {"error": "no"})
        self.assertIsNone(ApiError(403, "no").goto)
        self.assertEqual(ApiError(409, "pair", "phone").body(), {"error": "pair", "goto": "phone"})
        self.assertEqual(ApiError(409, "pair", "phone").status, 409)


class Messages(unittest.TestCase):
    def test_the_new_phone_wording(self):
        self.assertEqual(localonly.PHONE_HINT, "Connect your phone's Telegram first (Settings > Phone and alerts).")
        self.assertEqual(localonly.PHONE_GOTO, "phone")
        self.assertNotIn("Settings > Phone >", localonly.PHONE_HINT)

    def test_every_server_message_names_the_real_tab_and_sends_goto(self):
        for name in ("wisdom_api", "skills_api", "remote_api", "tripwire_api"):
            src = (UI / f"{name}.py").read_text(encoding="utf-8")
            self.assertNotIn("Connect your phone first", src, name)
            self.assertNotIn('PHONE_HINT + ":', src, name)
            self.assertIn("PHONE_GOTO", src, name)
            for m in re.finditer(r"raise ApiError\(409, PHONE_HINT[^\n]*\)", src):
                self.assertTrue(m.group(0).rstrip(")").endswith("PHONE_GOTO"), (name, m.group(0)))

    def test_no_text_names_a_settings_tab_that_does_not_exist(self):
        for name in ("localonly", "wisdom_api", "skills_api", "remote_api", "tripwire_api"):
            src = (UI / f"{name}.py").read_text(encoding="utf-8")
            self.assertNotIn("Settings > Phone >", src, name)
            self.assertNotIn("Settings > Connections)", src.replace("Settings > Connections > Use", ""), name)


class RouteTests(SkillsBase):
    def remote_on(self):
        self.remote()

    @needs_pro
    def test_a_lesson_approval_without_a_phone_says_what_to_do_and_sends_goto(self):
        w = Wisdom(self.home)
        reason, x = w.add(scope="global", trigger={"keywords": ["zork9"]}, wrong="it broke", works="do the thing", source="retry")
        self.assertEqual(reason, "")
        self.local()
        self.assertEqual(self.c.post("/api/wisdom/remote-approve", {"enabled": True})[0], 200)
        self.inst.app._phone = FakePhone(active=False)
        self.remote()
        status, _h, err = self.c.post("/api/wisdom/approve", {"lessons": [{"id": x["id"], "hash": content_hash(x)}]})
        self.assertEqual(status, 409)
        self.assertEqual(err["goto"], "phone")
        self.assertEqual(err["error"], "Connect your phone's Telegram first (Settings > Phone and alerts). Approving a lesson from another device needs a tap on your phone.")

    @needs_pro
    def test_a_lesson_delete_without_a_phone_sends_goto(self):
        w = Wisdom(self.home)
        reason, x = w.add(scope="global", trigger={"keywords": ["zork8"]}, wrong="it broke", works="do the other thing", source="retry")
        self.assertEqual(reason, "")
        self.local()
        self.assertEqual(self.c.post("/api/wisdom/remote-approve", {"enabled": True})[0], 200)
        self.inst.app._phone = FakePhone(active=False)
        self.remote()
        status, _h, err = self.c.post("/api/wisdom/delete", {"id": x["id"]})
        self.assertEqual(status, 409)
        self.assertEqual(err["goto"], "phone")
        self.assertIn("Deleting a lesson from another device needs a tap on your phone.", err["error"])

    @needs_pro
    def test_a_skill_approval_without_a_phone_sends_goto(self):
        n = self.text_skill("waits-text", local=False)
        h = self.get(f"/api/skills/{n}")[1]["hash"]
        write_wisdom_setting(self.home, True)
        self.inst.app._phone = FakePhone(active=False)
        self.remote()
        status, _h, err = self.c.post("/api/skills/approve", {"name": n, "hash": h})
        self.assertEqual(status, 409)
        self.assertEqual(err["goto"], "phone")
        self.assertEqual(err["error"], "Connect your phone's Telegram first (Settings > Phone and alerts). Approving a skill from another device needs a tap on your phone.")

    def test_an_ordinary_refusal_has_no_goto(self):
        n = self.text_skill("plain-one", local=False)
        h = self.get(f"/api/skills/{n}")[1]["hash"]
        self.remote()
        status, _h, err = self.c.post("/api/skills/approve", {"name": n, "hash": h})   # the setting is off: a plain 403
        self.assertEqual(status, 403)
        self.assertNotIn("goto", err)


class PageCode(unittest.TestCase):
    def test_status_line_and_the_settings_button(self):
        self.assertIn('"Wisdom is on" : "Wisdom is off"', WIS)
        self.assertIn('"Trigami approves safe lessons itself"', WIS)
        self.assertIn(' waiting for your OK"', WIS)
        self.assertIn('text: "Wisdom settings"', WIS)
        self.assertIn('ctx.openSettings("memory")', WIS)
        self.assertIn("openSettings: openSettings }", APP)

    def test_the_settings_left_the_page_but_the_shared_builders_stay(self):
        r = block(WIS, "  function render(root, ctx) {", "  /* ---- the chat side")
        for gone in ("lessonSettings(", "capSel", 'ctx.switchRow("Use Wisdom"', "settings = h("):
            self.assertNotIn(gone, r, gone)
        self.assertIn("function lessonSettings(ctx, idp, hooks)", WIS)
        self.assertIn("lessonSettings: lessonSettings", WIS)
        self.assertIn("draftSetting: draftSetting", SK)
        self.assertIn("settingsSection: settingsSection", WIS)

    def test_the_export_row_is_one_closed_fold(self):
        self.assertIn('h("details", { cls: "fold wisdom-tools" }, h("summary", { text: "Export, import and tips" }))', WIS)
        t = block(WIS, 'var tools = h("details"', "root.appendChild(headRow)")
        for part in ("exp, packBtn, impBtn", "counts", "firstTry", "sizeLine"):
            self.assertIn(part, t)
        self.assertNotIn("open:", t)

    def test_lesson_cards(self):
        r = block(WIS, "    function row(x) {", "    function load()")
        for text in ('"Problem"', '"Fix"', '"used " + x.shown', "if (x.shown)"):
            self.assertIn(text, r, text)
        for gone in ("Applies to: ", '"shown "', "words: ", "waiting for your OK (not used)"):
            self.assertNotIn(gone, r, gone)
        self.assertIn("you wrote it", WIS)
        self.assertIn("Trigami learned it from a retry", WIS)
        self.assertIn('home: "approved from your home network"', WIS)
        self.assertIn('x.verified_by === "home"', r)

    def test_a_skill_approved_from_home_says_so(self):
        self.assertIn('x.approved_how === "home" ? "Approved from your home network"', SK)

    def test_the_waiting_tab_comes_first_and_holds_lessons_then_skills(self):
        i = WIS.index('var VIEWS = [["waiting", "Waiting for your OK"], ["learned", "Lessons"], ["skills", "Skills"], ["builtin", "Built in"], ["archived", "Archived"], ["changes", "Changes"]]')
        self.assertGreater(i, 0)
        self.assertIn('view = waitingLessons + waitingSkills ? "waiting" : "learned"', WIS)   # opens on Lessons when nothing waits
        p = block(WIS, 'if (view === "waiting") {', "var rows = view")
        self.assertLess(p.index("Approve all "), p.index("waitingBlock"))
        self.assertIn('"Approve all " + plainN + " lesson"', p)
        self.assertIn("window.TrigamiSkills.waitingBlock(", p)
        self.assertIn('/api/skills?archived=1', WIS)

    def test_skills_in_the_waiting_tab(self):
        w = block(SK, "  function waitingRow(", "  /* ---- the tab")
        self.assertIn('"Open to review"', w)
        self.assertIn("plain = list.filter(bulkable)", w)
        self.assertIn('"Approve all (" + plain.length + ")"', w)
        b = block(SK, "  function bulkable(x)", "  function waitingRow(")
        for t in ("!x.has_code", "x.code_reasons", 'x.source !== "imported"', "x.tainted_origin", "bulk: true"):
            self.assertIn(t, b, t)
        self.assertNotIn("draftSetting(ctx, remote)", SK)   # the setting is in Settings now
        self.assertIn("waitingBlock: waitingBlock", SK)

    def test_one_helper_draws_the_message_with_its_button(self):
        h = block(WIS, "  function problem(ctx, box, e)", "  /* build 67 (item D): Settings > Wisdom")
        self.assertIn("e.data.goto", h)
        self.assertIn("ctx.openSettings(g)", h)
        self.assertIn('phone: "Open Phone and alerts"', WIS)
        self.assertIn("function fail(e) { problem(ctx, err, e); }", WIS)
        self.assertIn("problem: problem", WIS)
        # the message sits just above the list, not in the settings box at the top
        order = block(WIS, "root.appendChild(headRow);", "root.appendChild(tools);")
        self.assertLess(order.index("root.appendChild(tabs)"), order.index("root.appendChild(err)"))
        self.assertLess(order.index("root.appendChild(err)"), order.index("root.appendChild(list)"))

    def test_the_hash_opens_the_wisdom_page_on_the_waiting_tab(self):
        f = block(APP, "  function openFromHash() {", "  /* ================= sending")
        self.assertIn("#wisdom(?:\\/(waiting))?$", f)
        self.assertIn('window.TrigamiWisdom.wantTab("waiting")', f)
        self.assertNotIn("wm[1]", f)   # #wisdom and #wisdom/waiting both open the Waiting tab
        self.assertIn("scrollIntoView", block(WIS, "  function problem(ctx, box, e)", "  /* build 67 (item D): Settings > Wisdom"))
        self.assertIn("(r.counts.pending || 0) + waitingSkills", WIS)
        self.assertIn('showScreen("wisdom")', f)
        self.assertIn("#chat=", f)   # the old link still works
        self.assertIn("wantTab: function (t)", WIS)

    def test_css_for_the_new_parts(self):
        for sel in (".wisdom-text .wl-lab", ".wisdom-status", ".wisdom-sechead", ".wisdom-problem"):
            self.assertIn(sel, CSS)
        self.assertIn(".wisdom-approve-all, .skills-approve-all", CSS)

    def test_new_code_never_builds_html(self):
        for src in (WIS, SK):
            self.assertNotIn("innerHTML", src)


class Help(unittest.TestCase):
    def test_the_pages_describe_the_new_screen(self):
        w = (HELP / "wisdom.md").read_text(encoding="utf-8")
        s = (HELP / "skills.md").read_text(encoding="utf-8")
        for t in ("Waiting for your OK", "Wisdom settings", "Export, import and tips", "Problem", "Approved from your home network", "Open Phone and alerts",
                  "Settings > Wisdom and memory", "Approve all N lessons"):
            self.assertIn(t, w, t)
        for t in ("Waiting for your OK", "Open to review", "Open Phone and alerts", "Settings > Wisdom and memory", "Approved from your home network"):
            self.assertIn(t, s, t)
        for old in ("Settings > Memory > Lessons and skills", "under Learned", "paired phone"):
            self.assertNotIn(old, w + s, old)


if __name__ == "__main__":
    unittest.main()
