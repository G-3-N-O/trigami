"""The shell scan follows a `cd` earlier in the same command, and keeps a quoted path with spaces whole."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from trigami.guard import IS_WINDOWS, RW, HardDeny, PathGuard, RootSet


class ShellCdTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.home = base / "cfg"
        self.home.mkdir()
        self.root = base / "Network Scanner"  # a space in the project folder, as in the calculator test
        for sub in ("sub", "sub/deeper", ".python"):
            (self.root / sub).mkdir(parents=True)
        (self.root / ".python" / "python.exe").write_text("x")
        (self.root / "x.txt").write_text("x")
        (base / "outside").mkdir()
        self.outside = base / "outside"
        self.guard = PathGuard(RootSet([(self.root, RW)]), self.root, HardDeny.build(self.home))

    def scan(self, cmd: str) -> str:
        return self.guard.scan_shell(cmd)

    def test_relative_path_is_judged_from_the_folder_the_command_moved_into(self):
        for cmd in ("cd sub; ../x.txt", "cd sub && ../.python/python.exe -m unittest", "Set-Location sub; ../x.txt",
                    "cd sub\n../x.txt", "cd sub/deeper; ../../x.txt", "chdir sub; ../x.txt", "cd 'sub'; ../x.txt",
                    "Set-Location -Path sub; ../x.txt", "cd sub; cd ..; x.txt"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.scan(cmd), "")

    @unittest.skipUnless(IS_WINDOWS, "backslash paths")
    def test_windows_spelling_of_the_calculator_case(self):
        self.assertEqual(self.scan(r"Set-Location sub; ..\.python\python.exe -m unittest"), "")
        self.assertEqual(self.scan(r"cd sub; ..\.python\python.exe -m unittest"), "")
        self.assertTrue(self.scan(r"cd sub; ..\..\x.txt"))
        # the exact commands the calculator test had refused (audit task f41d703ccb49)
        self.assertEqual(self.scan(r"Set-Location sub; & '..\.python\python.exe' -m unittest -v test_calc 2>&1 | Select-Object -Last 40"), "")
        exe = self.root / ".python" / "python.exe"
        self.assertEqual(self.scan(f"Set-Location sub; & '{exe}' -m unittest -v test_calc 2>&1"), "")
        self.assertEqual(self.scan(f"Start-Process -FilePath '{exe}' -ArgumentList '--version' -NoNewWindow -Wait"), "")

    def test_a_climb_past_the_project_is_still_refused(self):
        self.assertIn("allowed roots", self.scan("cd sub; ../../outside/y.txt"))
        self.assertIn("allowed roots", self.scan("cd sub; ../../x.txt"))
        self.assertIn("allowed roots", self.scan("cd sub/deeper; ../../../x.txt"))
        self.assertIn("allowed roots", self.scan("../x.txt"))  # no cd: as before

    def test_cd_outside_or_into_the_unknown_is_refused(self):
        outside = str(self.outside).replace("\\", "/")
        for cmd in (f"cd {outside}; x.txt", "cd ..; x.txt", "cd C:/Windows; x.txt", "cd /; x.txt", "cd ~; x.txt",
                    "cd $HOME; x.txt", "cd $env:USERPROFILE; x.txt", "cd s*; x.txt", "cd su?; x.txt", "cd nope; ../x.txt",
                    "cd -; x.txt", "cd sub other; x.txt", "cd 'sub'dir; x.txt"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.scan(cmd))

    def test_a_move_that_may_not_happen_leaves_relative_paths_unjudged(self):
        for cmd in ("false && cd sub; ../x.txt", "cd sub | echo hi; ../x.txt", "cd sub & ../x.txt",
                    "cd sub || echo no; ../x.txt", "(cd sub); ../../outside/y.txt", "cd sub; popd; x.txt",
                    "pushd sub; popd; ../outside/y.txt"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.scan(cmd))
        self.assertEqual(self.scan("cd sub && ../x.txt"), "")  # the next command runs only if the cd worked

    def test_cd_into_a_link_that_leaves_the_project_is_refused(self):
        link = self.root / "link"
        try:
            link.symlink_to(self.outside, target_is_directory=True)
        except OSError:
            self.skipTest("cannot create a symbolic link here")
        self.assertIn("allowed roots", self.scan("cd link; x.txt"))

    def test_quoted_path_with_spaces_is_one_path(self):
        exe = str(self.root / ".python" / "python.exe")
        for cmd in (f"& '{exe}' -m unittest", f'& "{exe}" -m unittest', f"'{exe}' --version",
                    f"cat '{self.root / 'x.txt'}'", "cat 'Network Scanner/x.txt'" if False else "cat 'sub/deeper'"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.scan(cmd), "")
        outside = str(self.outside / "my file.txt")
        self.assertIn("allowed roots", self.scan(f"cat '{outside}'"))
        # a command line inside a string is not a path: it falls back to the word-by-word check
        self.assertTrue(self.scan(f'powershell -Command "ls {self.outside}"'))
        self.assertTrue(self.scan("powershell -Command \"ls ../../outside/y\""))
        self.assertTrue(self.scan("cat 'a b/../../../outside/c'"))
        self.assertTrue(self.scan("cat 'x $env:HOME y'"))
        self.assertTrue(self.scan("cat 'sub ../../outside'"))

    def test_splicing_is_still_refused(self):
        self.assertIn("quotes", self.scan("cat su'b'/x"))


if __name__ == "__main__":
    unittest.main()
