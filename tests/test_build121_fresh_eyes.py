"""Build 121 (2.2.0), B6: "Check finished work" on the Models screen. This part is the saved setting and the choice; the check itself is
in the agent."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import run_tuning
from trigami.ui import store
from trigami.ui.store import GuiConfig

from .ui_harness import Client, GuiCase

ROOT = Path(__file__).resolve().parent.parent
DEFAULT = True  # what a person who never chose gets; the one line to change here when store.FRESH_DEFAULT changes


class SettingTests(GuiCase):
    def get(self):
        return self.c.get("/api/advanced")[2]["fresh_eyes"]

    def test_the_default_and_a_choice_kept_across_a_restart(self):
        self.assertEqual((store.FRESH_DEFAULT, self.get()), (DEFAULT, DEFAULT))
        for on in (True, False):
            status, _h, body = self.c.put("/api/advanced", {"fresh_eyes": on})
            self.assertEqual((status, body["fresh_eyes"]), (200, on))
            self.inst.stop()
            self.inst = self.start()
            self.c = Client(self.inst)
            self.assertIs(self.get(), on)
            self.assertIs(GuiConfig(self.home).advanced()["fresh_eyes"], on)  # what a run reads

    def test_only_true_or_false(self):
        for bad in ("true", 1, None, [], {}):
            self.assertEqual(self.c.put("/api/advanced", {"fresh_eyes": bad, "max_steps": 77})[0], 400, bad)
        adv = self.c.get("/api/advanced")[2]
        self.assertEqual((adv["fresh_eyes"], adv["max_steps"]), (DEFAULT, 150))

    def test_a_saved_number_of_extra_steps_still_counts(self):
        """No screen shows it any more; the choice on the Models screen leaves it alone."""
        self.assertEqual(self.c.put("/api/help/settings", {"finish_check_steps": 30})[0], 200)
        for on in (False, True):
            self.assertEqual(self.c.put("/api/help/settings", {"finish_check": on})[0], 200)
        saved = run_tuning.load(self.home)
        self.assertEqual((saved.finish_check, saved.finish_check_steps), (True, 30))


class FileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = GuiConfig(Path(tmp.name))

    def test_an_older_version_keeps_its_other_settings(self):
        """2.1.4 drops the whole advanced section when it holds a key it does not know, so this one is beside it."""
        self.cfg.update("advanced", {"max_steps": 90, "fresh_eyes": True, "grow_jobs": "off", "reasoning_levels": {"a": "low"}})
        saved = json.loads(self.cfg.path.read_text(encoding="utf-8"))
        self.assertEqual(saved, {"advanced": {"max_steps": 90}, "fresh_eyes": True, "grow_jobs": "off", "reasoning_levels": {"a": "low"}})

    def test_a_value_in_the_file_that_is_no_choice_reads_as_the_default(self):
        for bad in ("yes", 1, 0, None, {"on": True}):
            self.cfg.set_value("fresh_eyes", bad)
            self.assertIs(self.cfg.advanced()["fresh_eyes"], DEFAULT)

    def test_a_choice_made_in_2_2_0_is_kept(self):
        """There it was off unless chosen, and only a choice wrote the key."""
        for saved, shown in (({}, True), ({"advanced": {"max_steps": 90}}, True), ({"fresh_eyes": False}, False), ({"fresh_eyes": True}, True)):
            self.cfg.path.write_text(json.dumps(saved), encoding="utf-8")
            self.cfg.update("advanced", {"max_steps": 100})  # another setting is saved: still no choice
            self.assertIs(self.cfg.advanced()["fresh_eyes"], shown, saved)
            self.assertEqual("fresh_eyes" in json.loads(self.cfg.path.read_text(encoding="utf-8")), "fresh_eyes" in saved)

    def test_the_default_is_one_constant(self):
        for default in (True, False):
            with mock.patch.object(store, "FRESH_DEFAULT", default):
                self.assertIs(self.cfg.advanced()["fresh_eyes"], default)
                self.cfg.update("advanced", {"fresh_eyes": not default})
                self.assertIs(self.cfg.advanced()["fresh_eyes"], not default)
            self.cfg.path.unlink()


class PageTests(unittest.TestCase):
    def test_the_page_code(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not on PATH")
        r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "build121_fresh_eyes.test.js")], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-1500:])


if __name__ == "__main__":
    unittest.main()
