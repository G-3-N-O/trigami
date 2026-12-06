"""Build 62 UI proposals 1 to 5, 8, 11 to 15 (docs/plans/UI_REVIEW_2026-11-14.md): static checks on the shipped front end.

The behavior itself was checked in headless Edge (docs/screenshots/ui-1.10.1); these keep the markup and styles from
drifting. Stdlib only. The percent rule (proposal 14) has its own node test in tests/js/ctxbreakdown.test.js."""

from __future__ import annotations

import re
import unittest
from importlib import resources

STATIC = resources.files("trigami").joinpath("ui").joinpath("static")


def read(name: str) -> str:
    return STATIC.joinpath(name).read_text(encoding="utf-8")


class Build62UiTests(unittest.TestCase):
    def test_top_bar_switch_is_named_for_what_it_does(self):  # 11
        html = read("index.html")
        m = re.search(r'<button id="adv-toggle"[^>]*role="switch"[^>]*>([^<]*)</button>', html)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "Show live work")

    def test_phone_search_is_a_named_button_that_controls_the_field(self):  # 4
        html = read("index.html")
        m = re.search(r'<button id="topsearch-btn"[^>]*>', html)
        self.assertIsNotNone(m)
        self.assertIn('aria-label="Search"', m.group(0))
        self.assertIn('aria-controls="topsearch"', m.group(0))
        self.assertIn('aria-expanded="false"', m.group(0))
        css = read("app.css")
        self.assertRegex(css, r"\.topsearch-btn \{ display: none; \}")          # wide screens keep the field
        self.assertRegex(css, r'body\[data-search="open"\] \.topsearch \{ display: block; \}')

    def test_bot_check_setting_is_a_switch_with_one_label(self):  # 1
        js = read("app.js")
        i = js.index('data-setting": "safety.bot_bypass"')
        block = js[i:i + 3200]
        self.assertNotIn('h("h2", null, "Allow getting past bot checks")', block)    # the duplicate title is gone
        self.assertIn('h("span", { cls: "switch" }, bbx, h("span", { cls: "track" }))', block)
        self.assertNotIn('cls: "check"', block)

    def test_theme_is_one_segmented_control_of_real_radios(self):  # 2
        js = read("app.js")
        self.assertIn('cls: "seg-radio"', js)
        self.assertIn('cls: "seg-radio-opt"', js)
        self.assertIn('role: "radiogroup", "aria-label": "Theme"', js)
        css = read("app.css")
        self.assertIn(".seg-radio-opt:has(input:focus-visible)", css)               # keyboard focus stays visible

    def test_settings_tabs_become_a_dropdown_on_a_phone(self):  # 3
        js, css = read("app.js"), read("app.css")
        self.assertIn('id: "settings-tab-select"', js)
        self.assertIn('"aria-label": "Settings section"', js)
        self.assertRegex(css, r"\.tabs-select \{ display: none; \}")
        phone = css[css.index("@media (max-width: 720px)"):]
        self.assertIn(".tabs-select { display: block;", phone)
        self.assertIn("#screen-settings > .tabs { display: none; }", phone)

    def test_context_bar_has_its_own_line_on_a_phone(self):  # 5
        css = read("app.css")
        self.assertIn(".chat-head .meters-host { flex: 1 1 100%; }", css)

    def test_rig_score_reference_note_is_muted_with_an_estimate_chip(self):  # 8
        js = read("rig.js")
        i = js.index("The reference rig is a ")
        line = js[js.rfind("top.appendChild", 0, i):i]
        self.assertIn('cls: "hint ref-note"', line)
        self.assertIn('text: "Estimate"', line)
        self.assertNotIn("fit-warn", line)

    def test_chat_titles_use_two_lines_and_a_tooltip(self):  # 12
        js, css = read("app.js"), read("app.css")
        self.assertIn('cls: "recent-open", title: c.title', js)
        title_rule = next(l for l in css.splitlines() if l.startswith(".recent-title {"))
        self.assertIn("-webkit-line-clamp: 2", title_rule)
        self.assertNotIn("white-space: nowrap", title_rule)

    def test_activity_fold_is_named_for_what_it_holds(self):  # 13
        js = read("app.js")
        i = js.index("function renderActivity")
        self.assertIn('moreFold("Show more actions")', js[i:i + 1200])
        self.assertNotIn('moreFold("More options")', js[i:i + 1200])

    def test_help_has_a_topics_dropdown_for_a_phone(self):  # 15
        js, css = read("app.js"), read("app.css")
        self.assertIn('id: "help-topics-select"', js)
        self.assertIn('"aria-label": "Topics"', js)
        self.assertIn(".help-topics { display: none; }", css)
        phone = css[css.index("@media (max-width: 720px)"):]
        self.assertIn(".help-nav > div { display: none; }", phone)


if __name__ == "__main__":
    unittest.main()
