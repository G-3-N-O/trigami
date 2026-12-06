"""Build 60, item 5: an update (a restart) leaves Braveheart and "Approve installs too" as they were."""

import tempfile
import unittest
from pathlib import Path

from trigami.bhlines import BHLines, upgrade_defaults
from trigami.ui.state import GuiApp


def make(d):
    home, ws = Path(d) / "home", Path(d) / "ws"
    home.mkdir(exist_ok=True)
    ws.mkdir(exist_ok=True)
    return GuiApp(home=home, models_arg=None, model=None, workspace=ws, trust_env=False, token="t" * 20)


class KeepSettingsTests(unittest.TestCase):
    def test_both_switches_come_back_after_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            a = make(d)
            a.set_braveheart(True)
            a.set_approve_installs(True)
            b = make(d)
            self.assertFalse(b.braveheart)
            self.assertTrue(b.restore_braveheart())
            self.assertTrue(b.braveheart and b.approve_installs)

    def test_braveheart_alone_stays_alone(self):
        with tempfile.TemporaryDirectory() as d:
            a = make(d)
            a.set_lines(BHLines(upgrade_defaults(False)))  # build 84: fresh installs do not ask about installs; an upgraded one does
            a.set_braveheart(True)
            b = make(d)
            b.restore_braveheart()
            self.assertTrue(b.braveheart)
            self.assertFalse(b.approve_installs)

    def test_off_stays_off(self):
        with tempfile.TemporaryDirectory() as d:
            a = make(d)
            a.set_braveheart(True)
            a.set_braveheart(False)
            b = make(d)
            self.assertFalse(b.restore_braveheart())
            self.assertFalse(b.braveheart)

    def test_an_old_marker_without_details_turns_only_braveheart_on(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "home").mkdir()
            (Path(d) / "home" / "braveheart.on").write_text("on", encoding="utf-8")  # an old install: the upgrade defaults ask about installs
            a = make(d)
            self.assertTrue(a.restore_braveheart())
            self.assertFalse(a.approve_installs)


if __name__ == "__main__":
    unittest.main()
