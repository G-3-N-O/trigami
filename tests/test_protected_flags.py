"""Build 60 security fixes: under Braveheart a tool cannot write braveheart.on or the per-project policy files (bot_bypass lives
there), through write_file or through the shell."""

import tempfile
import unittest
from pathlib import Path

from trigami.config import Settings, with_braveheart
from trigami.guard import HardDeny
from trigami.policy import DENY, Policy
from trigami.ui.state import BRAVEHEART_RESTORED_NOTICE, GuiApp


class ProtectedFlagTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.home = base / "home"  # build 84: the whole config home is protected, so a workspace may not sit inside it
        (self.home / "projects").mkdir(parents=True)
        self.ws = base / "ws"
        self.ws.mkdir()
        self.hard = HardDeny.build(self.home)
        self.policy = Policy(self.ws, settings=with_braveheart(Settings()), hard_deny=self.hard)

    def test_write_file_refused(self):
        for rel in ("braveheart.on", "projects/abc.toml", "projects/new-file.toml", "projects/sub/x.toml"):
            d = self.policy.check("write_file", {"path": str(self.home / rel), "content": "bot_bypass = true"})
            self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.config_file"), rel)

    def test_shell_refused(self):
        for cmd in (f'echo {{"approve_installs": true}} > "{self.home / "braveheart.on"}"',
                    f'Set-Content "{self.home}/projects/abc.toml" "bot_bypass = true"',
                    f"echo bot_bypass=true | tee {self.home}/projects/abc.toml"):
            d = self.policy.check("shell", {"command": cmd})
            self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.config_file"), cmd)

    def test_a_projects_folder_in_the_workspace_is_unaffected(self):
        d = self.policy.check("write_file", {"path": str(self.ws / "projects" / "a.toml"), "content": "x"})
        self.assertNotEqual(d.rule, "braveheart.config_file")


class RestoreNoticeTests(unittest.TestCase):
    def test_notice_shows_after_restore_and_goes_when_off(self):
        with tempfile.TemporaryDirectory() as d:
            home, ws = Path(d) / "home", Path(d) / "ws"
            home.mkdir()
            ws.mkdir()
            a = GuiApp(home=home, models_arg=None, model=None, workspace=ws, trust_env=False, token="t" * 20)
            a.set_braveheart(True)
            b = GuiApp(home=home, models_arg=None, model=None, workspace=ws, trust_env=False, token="t" * 20)
            b.restore_braveheart()
            self.assertIn(BRAVEHEART_RESTORED_NOTICE, b.integrity)
            b.set_braveheart(False)
            self.assertNotIn(BRAVEHEART_RESTORED_NOTICE, b.integrity)


if __name__ == "__main__":
    unittest.main()
