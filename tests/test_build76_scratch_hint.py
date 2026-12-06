"""Build 76 part B (NEXT_BUILD 172): the model is told the scratch folder as an absolute path (it works after `cd`), the
path is never advertised when it would sit inside the config home, a not-found error on a relative `.trigami/scratch`
path gets a one-line hint, and the absolute form is allowed by the real guard and policy under Braveheart."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from trigami.tidy import SCRATCH_HELP, Tidy, scratch_dir_for, scratch_help, scratch_hint
from trigami.tools import Toolbox

from .test_build68_braveheart_home import LayoutBase


class Help(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.ws = self.base / "quant" / "Trigami" / "workspace"
        self.ws.mkdir(parents=True)
        self.home = self.base / "quant" / ".trigami"
        self.home.mkdir()

    def test_absolute_path_and_sentence(self):
        text = scratch_help(self.ws, self.home)
        want = str(self.ws / ".scratch")
        self.assertIn(want, text)
        self.assertIn("not the project folder; run them by full path.", text)
        self.assertEqual(scratch_dir_for(self.ws, self.home), want)

    def test_workspace_is_the_user_profile_now_advertises_the_new_folder(self):
        # Build 80: <workspace>/.trigami IS the config home here, but the scratch folder is <workspace>/.scratch, which is not.
        user = self.base / "quant"
        self.assertEqual(scratch_dir_for(user, self.home), str(user / ".scratch"))

    def test_a_config_home_that_would_contain_the_scratch_folder_keeps_the_relative_wording(self):
        user = self.base / "quant"
        odd_home = user / ".scratch" / "cfg"  # the scratch folder would be an ancestor of the config home
        odd_home.mkdir(parents=True)
        self.assertEqual(scratch_dir_for(user, odd_home), "")
        self.assertEqual(scratch_help(user, odd_home), SCRATCH_HELP)
        self.assertEqual(scratch_hint(r"python .trigami\scratch\x.py", "can't open file", user, odd_home), "")


class Hint(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.ws = base / "quant" / "Trigami" / "workspace"
        (self.ws / "MiniSheet").mkdir(parents=True)
        self.home = base / "quant" / ".trigami"
        self.home.mkdir()
        self.real = str(self.ws / ".scratch")

    def hint(self, cmd, out):
        return scratch_hint(cmd, out, self.ws, self.home)

    def test_after_cd(self):
        h = self.hint(r"cd MiniSheet; python .trigami\scratch\x.py",
                      r"python: can't open file 'C:\x\MiniSheet\.trigami\scratch\x.py': [Errno 2] No such file or directory")
        self.assertIn("after cd MiniSheet", h)
        self.assertIn(str(self.ws / "MiniSheet" / ".trigami" / "scratch"), h)
        self.assertIn(self.real, h)

    def test_after_cd_new_folder(self):  # build 80
        h = self.hint(r"cd MiniSheet; python .scratch\x.py", "No such file or directory")
        self.assertIn("after cd MiniSheet the relative path .scratch pointed to " + str(self.ws / "MiniSheet" / ".scratch"), h)
        self.assertIn(self.real, h)
        self.assertEqual(self.hint("python .scratchy/x.py", "No such file or directory"), "")

    def test_without_cd(self):
        h = self.hint("python .trigami/scratch/x.py", "No such file or directory")
        self.assertIn("resolved from " + str(self.ws), h)
        self.assertIn(self.real, h)

    def test_powershell_messages(self):
        for out in ("Cannot find path 'C:\\a' because it does not exist.", "Get-Content : Cannot find path"):
            self.assertTrue(self.hint(r"Get-Content .trigami\scratch\a.txt", out), out)

    def test_no_hint_without_a_not_found_error(self):
        self.assertEqual(self.hint(r"cd MiniSheet; python .trigami\scratch\x.py", "Traceback: ValueError: bad"), "")
        self.assertEqual(self.hint(r"python .trigami\scratch\x.py", "exit code 0\nok"), "")

    def test_no_hint_for_the_absolute_form_or_other_commands(self):
        self.assertEqual(self.hint(rf"python {self.real}\x.py", "No such file or directory"), "")
        self.assertEqual(self.hint("python other.py", "No such file or directory"), "")

    def test_toolbox_shell_adds_the_hint(self):
        tb = Toolbox(self.ws)
        out = tb.shell({"command": "cd MiniSheet; Get-Content .trigami/scratch/x.txt"})
        self.assertIn("Hint: after cd MiniSheet", out)
        ok = tb.shell({"command": "cd MiniSheet; python -c \"print(1)\""})
        self.assertNotIn("Hint:", ok)

    def test_toolbox_read_file(self):
        out = Toolbox(self.ws).read_file({"path": ".trigami/scratch/x.py"})
        self.assertTrue(out.startswith("error: not a file"))
        self.assertIn("Hint:", out)


class AbsoluteFormIsAllowed(LayoutBase):
    def test_guard_and_policy_allow_the_absolute_form(self):
        scratch = self.ws / ".trigami" / "scratch"
        for cmd in (rf"cd InvoiceMaker; python {scratch}\x.py",
                    rf"cd InvoiceMaker; python {scratch}\x.py | Out-String"):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.blocked(cmd))
                self.assertFalse(self.hard.config_home_write(cmd, cwd=self.ws))
                self.assertNotEqual(self.pol.check("shell", {"command": cmd}).verdict, "deny")


class PromptUsesAbsolutePath(unittest.TestCase):
    def test_old_prompt_test_still_finds_scratch_text(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve() / "ws"
        root.mkdir()
        self.assertIn(str(root / ".scratch"), scratch_help(Tidy(root).root, Path(tmp.name) / "home"))


if __name__ == "__main__":
    unittest.main()
