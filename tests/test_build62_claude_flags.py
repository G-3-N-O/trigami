"""Build 62: the claude-code fallback keeps the user's own Claude setup (global CLAUDE.md and so on) out of each hand-off."""
import os
import unittest

from trigami.providers import cli as cli_mod
from trigami.providers import make_provider

from .test_fallback import CliCase, entry


class SafeModeTests(CliCase):
    def setUp(self):
        super().setUp()
        cli_mod.ClaudeCliProvider._safe_mode = True
        self.addCleanup(setattr, cli_mod.ClaudeCliProvider, "_safe_mode", True)

    def test_the_hand_off_runs_in_safe_mode_and_keeps_the_other_guards(self):
        make_provider(entry()).chat(self.MSGS, None)
        a = self.calls()[0]["argv"]
        self.assertIn("--safe-mode", a)
        self.assertEqual(a[a.index("--setting-sources") + 1], "project")
        self.assertIn("--strict-mcp-config", a)
        self.assertIn("--disable-slash-commands", a)
        self.assertEqual(a[a.index("--tools") + 1], "")

    def test_an_older_claude_without_the_flag_still_answers_and_is_remembered(self):
        os.environ["FAKE_CLI_MODE"] = "oldclaude"
        turn = make_provider(entry()).chat(self.MSGS, None)
        self.assertEqual(turn.text, "hello from the fake")
        calls = self.calls()
        self.assertEqual(len(calls), 2)
        self.assertIn("--safe-mode", calls[0]["argv"])
        self.assertNotIn("--safe-mode", calls[1]["argv"])
        make_provider(entry()).chat(self.MSGS, None)
        self.assertEqual(len(self.calls()), 3)  # the next call goes straight to the working command line
        self.assertNotIn("--safe-mode", self.calls()[2]["argv"])


if __name__ == "__main__":
    unittest.main()
