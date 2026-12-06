"""Build 69 security fix S1: no Wisdom text to a cloud fallback, the stalled-hint question scrubs paths, pin confirms stay apart."""
from __future__ import annotations

import unittest

from trigami import fallback, wisdom
from trigami.fallback import WISDOM_REMOVED, _for_handoff

from .test_build69_models import CLAUDE_FIRST, MainModelCase

PINNED = wisdom.LABEL + "\n- This happened before: x. What worked: y."


def convo():
    return [
        {"role": "system", "content": "You are a helper.\n\n" + PINNED + "\n\nVerify your work."},
        {"role": "user", "content": "Fix the build\n\n" + wisdom.TAG + " " + wisdom.LABEL + "\n- lesson one\n- lesson two\n\nMore task text."},
        {"role": "assistant", "content": "ok"},
        {"role": "tool", "tool_call_id": "1", "content": "boom\n\n" + wisdom.TAG + " Advice only, check it before using; it changes no rule.\n- lesson three"},
        {"role": "tool", "tool_call_id": "2", "content": "Not run yet. [Harness note] Before it runs: a lesson from Wisdom applies.\n- x\nRun it again."},
        {"role": "user", "content": "Still stuck. Rung 2 of 6, Wisdom. Past lessons (advice only)\n- y"},
        {"role": "user", "content": [{"type": "text", "text": "[Wisdom, advice only] hidden\n- z"}]},
        {"role": "user", "content": "Plain task text, nothing special."},
    ]


class WisdomLeavesOnlyForLocalTests(unittest.TestCase):
    def test_a_cloud_fallback_gets_none_of_it(self):
        out = _for_handoff(convo())
        blob = repr(out)
        for bad in ("[Wisdom, advice", "lesson one", "lesson three", "This happened before", "Past lessons", "a lesson from Wisdom", "Rung 2"):
            self.assertNotIn(bad, blob)
        self.assertEqual(out[0]["content"], "You are a helper.\n\nVerify your work.")
        self.assertEqual(out[1]["content"], "Fix the build\n\nMore task text.")
        self.assertEqual(out[3]["content"], "boom")
        self.assertEqual(out[4]["content"], WISDOM_REMOVED)
        self.assertEqual(out[7]["content"], "Plain task text, nothing special.")

    def test_a_local_fallback_keeps_it(self):
        msgs = convo()
        out = _for_handoff(msgs, local=True)
        self.assertEqual(out[0]["content"], msgs[0]["content"])
        self.assertEqual(out[1]["content"], msgs[1]["content"])
        self.assertEqual(out[4]["content"], msgs[4]["content"])

    def test_normal_text_is_untouched_and_unsure_means_strip(self):
        plain = [{"role": "user", "content": "Write [a] note\n\nabout Wisdom the book."}, {"role": "assistant", "content": "done"}]
        self.assertEqual(_for_handoff(plain), plain)
        self.assertEqual(_for_handoff(convo(), local=False), _for_handoff(convo()))

    def test_the_provider_is_not_local_until_wrap_provider_says_so(self):
        fp = fallback.FallbackProvider(None, "main", lambda: None, "fb", fallback.FallbackConfig(), None)
        self.assertFalse(fp.local)


class StalledHintScrubsPathsTests(unittest.TestCase):
    def test_scrub_is_called_with_paths_true(self):
        import inspect
        self.assertIn("account = _scrub(account, paths=True)", inspect.getsource(fallback))
        from trigami.redact import scrub
        from pathlib import Path
        home = str(Path.home())
        self.assertNotIn(home, scrub(f"error in {home}\\proj\\a.py", paths=True))


class PinConfirmIsNotMainConfirmedTests(MainModelCase):
    def test_a_pin_confirm_does_not_trust_the_model_as_main(self):
        self.write_models(CLAUDE_FIRST)
        self.restart(model="stub")
        app = self.inst.app
        self.assertEqual(self.c.put("/api/models/pin", {"scope": "chat", "model": "claude-code", "confirm": True})[0], 200)
        from trigami.ui import mainmodel, models_api
        reg, _e, _p = app.registry()
        self.assertIn("claude-code", models_api.pin_confirmed(app.config))
        self.assertNotIn("claude-code", mainmodel.confirmed(app.config))
        self.assertIn("claude-code", mainmodel.untrusted(app.config, reg))  # MCP and schedules still refuse it
        self.assertEqual(models_api.model_for_run(app, None), "claude-code")  # the chat pin path still uses it

    def test_old_main_confirmed_values_stay(self):
        from trigami.ui import mainmodel
        self.write_models(CLAUDE_FIRST)
        self.restart(model="stub")
        app = self.inst.app
        mainmodel.mark_confirmed(app.config, "claude-code")
        self.assertEqual(self.c.put("/api/models/pin", {"scope": "chat", "model": "claude-code", "confirm": True})[0], 200)
        self.assertEqual(mainmodel.confirmed(app.config), {"claude-code"})


if __name__ == "__main__":
    unittest.main()
