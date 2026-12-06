"""Build 76 (item 153): /api/run takes an optional `spec_check`; only false turns the finish check off for that one run, and the
scoreboard runner sends false (as Rig Score does)."""
from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace

from trigami.ui import runner as runner_mod
from trigami.ui.store import ApiError

ROOT = Path(__file__).resolve().parent.parent


def _runner_stub():
    r = object.__new__(runner_mod.Runner)
    r._resuming = False
    r.app = SimpleNamespace()
    return r


class SpecCheckRequestTests(unittest.TestCase):
    @unittest.skipUnless((Path(__file__).resolve().parent.parent / "bench").exists(), "bench/ is not in the public export")
    def test_scoreboard_runner_sends_false(self):
        src = (ROOT / "bench" / "scoreboard" / "runner.py").read_text(encoding="utf-8")
        self.assertIn('body["spec_check"] = False', src)

    def test_api_passes_it_through(self):
        src = (ROOT / "trigami" / "ui" / "api.py").read_text(encoding="utf-8")
        self.assertIn('spec_check=b.get("spec_check")', src)

    def test_non_boolean_is_rejected(self):
        for bad in ("false", 0, 1, "no", [], {}):
            with self.subTest(bad=bad):
                with self.assertRaises(ApiError) as cm:
                    _runner_stub().start("task", origin="ui", spec_check=bad)
                self.assertEqual(cm.exception.status, 400)

    def test_missing_keeps_check_on(self):
        src = (ROOT / "trigami" / "ui" / "runner.py").read_text(encoding="utf-8")
        # Only an explicit false is remembered; the run thread gets spec_check=True otherwise.
        self.assertIn("self._last_spec_off = spec_check is False", src)
        self.assertIn('"spec_check": not self._last_spec_off', src)
        self.assertIn("spec_check: bool = True", src)
        self.assertFalse(runner_mod.Runner._run.__kwdefaults__["spec_check"] is False)

    def test_false_turns_it_off_on_the_agent(self):
        src = (ROOT / "trigami" / "ui" / "runner.py").read_text(encoding="utf-8")
        self.assertIn("if not spec_check:\n                agent.spec_check = False", src)
        self.assertNotIn("agent.spec_check = True", src)


if __name__ == "__main__":
    unittest.main()
