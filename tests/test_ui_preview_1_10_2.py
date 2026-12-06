"""UI preview for 1.10.2 (docs/plans/UI_REVIEW_2026-11-14.md proposals 6, 7, 9, 10 and the one-row Settings tabs): static checks on
the front end. The behavior itself was checked in headless Edge (docs/screenshots/ui-preview-1.10.2). Stdlib only."""

from __future__ import annotations

import unittest
from importlib import resources

STATIC = resources.files("trigami").joinpath("ui").joinpath("static")


def read(name: str) -> str:
    return STATIC.joinpath(name).read_text(encoding="utf-8")


class PreviewUiTests(unittest.TestCase):
    def test_machines_has_one_add_button_and_a_choice_dialog(self):  # 6
        js, setup = read("app.js"), read("machinesetup.js")
        self.assertIn('id: "nm-add", text: "Add a machine"', js)
        self.assertIn('"Easy way (recommended)"', js)
        self.assertIn('"Enter the details myself"', js)
        self.assertNotIn("Set up a machine (easy way)", setup)
        self.assertNotIn('"data-setting": "machines.add"', js)

    def test_fallback_cards_fold_except_the_chosen_one(self):  # 7
        js = read("app.js")
        self.assertIn("function foldCards()", js)
        self.assertIn('"aria-expanded": open ? "true" : "false"', js)
        self.assertIn("S.fbOpen[c.id] != null ? S.fbOpen[c.id] : c.selected", js)

    def test_wisdom_has_three_tabs_and_plain_scope_words(self):  # 9
        js = read("wisdom.js")
        for word in ('"Lessons"', '"Built in"', '"Archived"', '"every project"', '"this project"', '"machine "'):
            self.assertIn(word, js)
        self.assertIn('role: "tablist"', js)
        self.assertIn('"Waiting for your OK"', js)
        self.assertIn('if (view === "waiting")', js)  # build 67: the waiting lessons and skills have their own first tab

    def test_first_run_steps_show_once_with_a_one_line_bar(self):  # 10
        js, html = read("app.js"), read("index.html")
        self.assertIn('id="firstrun-bar"', html)
        self.assertIn('id="firstrun-go"', html)
        self.assertNotIn("S.welcomed = true; openWelcome();", js)

    def test_settings_tabs_are_one_row_with_a_more_menu(self):
        js, css = read("app.js"), read("app.css")
        self.assertIn("function fitTabs()", js)
        self.assertIn('"aria-haspopup": "menu"', js)
        self.assertIn(".tabs.settings-tabs { position: relative; flex-wrap: nowrap; overflow: visible;", css)
        self.assertIn('{ id: "phone", title: "Phone and alerts" }', js)   # build 67: seven tabs with full names
        self.assertIn('if (t.short) b.title = t.title;', js)


if __name__ == "__main__":
    unittest.main()
