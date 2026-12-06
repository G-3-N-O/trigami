"""Build 74 (W3): the TUI line for a finish_check event, the placeholder refusal wording (item 146)."""
from __future__ import annotations

import unittest
from pathlib import Path

import socket

from trigami.tui.core import finish_check_line

from .ui_harness import GuiCase

ROOT = Path(__file__).resolve().parents[1]


class FinishCheckLineTests(unittest.TestCase):
    def test_lines_match_the_browser_feed(self):
        self.assertEqual(finish_check_line({"status": "checked", "total": 10, "with_evidence": 10, "not_verified": 0}),
                         "Finish check: all 10 requirements have evidence.")
        self.assertEqual(finish_check_line({"status": "checked", "total": 10, "with_evidence": 9, "not_verified": 1}),
                         "Finish check: 9 of 10 requirements have evidence; 1 not verified")
        self.assertEqual(finish_check_line({"status": "skipped", "skipped": "no requirements could be listed"}),
                         "Finish check skipped: no requirements could be listed")

    def test_odd_data_never_raises(self):
        for bad in (None, "x", {}, {"total": "many"}, {"status": "skipped"}):
            self.assertIsInstance(finish_check_line(bad), str)

    def test_the_tui_has_a_handler_for_the_event(self):
        from trigami.tui.app import TrigamiTui
        self.assertTrue(callable(getattr(TrigamiTui, "_ag_finish_check", None)))


class PlaceholderRefusalTests(unittest.TestCase):
    def test_the_refusal_says_what_to_do_first(self):
        src = (ROOT / "trigami" / "agent.py").read_text(encoding="utf-8")
        self.assertIn("First read_file the file, ", src)
        self.assertIn("then write its full content.", src)


class FinishCheckSettingsSourceTests(unittest.TestCase):
    """The Settings block is built in the browser; these pin its keys and words in the page source."""

    def test_the_help_block_has_the_new_switches(self):
        app = (ROOT / "trigami" / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        for needle in ('switchRow("Finish check"', 'switchRow("Second look by another model"', "finish_check: fin.control.checked",
                       "second_look_full: fullLook.control.checked", "finish_check_steps",
                       "Most extra steps for the finish check",
                       "Before saying done, Trigami lists what you asked for and checks each item against tests or output from the run; anything without proof is listed as not verified.",
                       "Sends your request, the requirement list and the changed files to the fallback model for one more look. Off in Private mode."):
            self.assertIn(needle, app)
        self.assertIn("cfg.finish_check !== false", app)       # on unless the server says off
        self.assertIn("cfg.second_look_full === true && setUp", app)   # off unless on, and never without a fallback
        self.assertIn("fullLook.control.disabled = true", app)


class StateCarriesComputerNameTests(GuiCase):
    """Item 143: the first state call names the computer, so the "not answering" banner can say which one."""

    def test_state_has_the_computer_name(self):
        st = self.state()
        self.assertEqual(st["computer_name"], socket.gethostname()[:60])

    def test_the_page_stores_it_from_the_first_state(self):
        from pathlib import Path
        app = (Path(__file__).resolve().parents[1] / "trigami" / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn('noteComputerName({ name: st.computer_name })', app)


if __name__ == "__main__":
    unittest.main()
