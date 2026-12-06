"""Build 62: the Send button works while the model is waking (page test; skipped where headless Edge is not available).

It did not reproduce in build 62's investigation (see docs/BUILD62_QA): this keeps it from coming back."""
import shutil
import unittest
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
    from . import send_during_wake_check as chk
except Exception:  # pragma: no cover
    chk = None


@unittest.skipIf(chk is None, "playwright not installed")
class SendDuringWake(unittest.TestCase):
    def run_mode(self, mode):
        import tempfile
        base = Path(tempfile.mkdtemp(prefix="b62wake")) / "w"
        try:
            try:
                return chk.check(mode, base, wake_s=8.0)
            except Exception as exc:
                if "Executable doesn't exist" in str(exc) or "msedge" in str(exc).lower():
                    self.skipTest("headless Edge is not available")
                raise
        finally:
            shutil.rmtree(base.parent, ignore_errors=True)

    def test_clicking_send_while_waking_sends_the_message(self):
        r = self.run_mode("--click")
        self.assertTrue(r.get("sent_during_wake"), r)
        self.assertTrue(r.get("replied"), r)

    def test_ctrl_enter_while_waking_sends_the_message(self):
        r = self.run_mode("--ctrl")
        self.assertTrue(r.get("sent_during_wake"), r)
