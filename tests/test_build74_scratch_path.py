"""Build 74 (NEXT_BUILD 145): a command that changes folder and then runs a script from the project's own
`<workspace>\\.trigami\\scratch` is no longer refused as "names the config home", when the folder changes only
descend into plain subfolders of the workspace and every `.trigami` token, resolved from EVERY folder the shell can be
in at that point (each `cd` taken or not), stays out of the config home and its ancestors. Everything else keeps the
old refusal. The change only ever turns a deny into an allow."""

from __future__ import annotations

import os
import subprocess
import unittest

from trigami.guard import HardDeny

from .test_build68_braveheart_home import LayoutBase

QUANT = r"cd ShopTracker; python ..\.trigami\scratch\fix1.py; python -m pytest -q"


class WorkspaceLayout(LayoutBase):
    def setUp(self):
        super().setUp()
        (self.ws / "ShopTracker").mkdir()
        (self.ws / "ShopTracker" / "sub").mkdir()

    def denied(self, cmd):
        return self.blocked(cmd)


class AllowDirection(WorkspaceLayout):
    def test_the_quant_command_runs(self):
        self.assertFalse(self.blocked(QUANT))
        self.assertFalse(self.hard.config_home_write(QUANT, cwd=self.ws))

    def test_other_scratch_spellings_run(self):
        for cmd in (r"python .trigami\scratch\a.py",
                    r"cd ShopTracker && python ..\.trigami\scratch\fix1.py",
                    r"cd ShopTracker; python ../.trigami/scratch/fix1.py; python -m pytest -q",
                    r"Set-Location ShopTracker; python ..\.trigami\scratch\fix1.py",
                    r"cd ShopTracker; py -3.12 ..\.trigami\scratch\fix1.py; node --version",
                    r"cd ShopTracker; pwsh -NoProfile -File ..\.trigami\scratch\a.ps1 x",
                    r"cd ShopTracker; python ..\.trigami\scratch\fix1.py 2>&1"):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.blocked(cmd))

    def test_without_the_start_folder_it_is_todays_rule(self):
        self.assertTrue(self.hard.config_home_write(QUANT))
        self.assertTrue(self.hard.config_home_write(QUANT, cwd=None))


class DenyDirection(WorkspaceLayout):
    def test_reaching_the_home_stays_denied(self):
        cases = {
            "cd .. then ..\\.trigami": r"cd ..; python ..\.trigami\x.py",
            "failed cd reaches the home": r"cd missing; python ..\..\.trigami\evil.py",
            "taken cd reaches the home": r"cd ShopTracker; python ..\..\.trigami\x.py",
            "two levels down, one up": r"cd ShopTracker\sub; python ..\..\.trigami\x.py",
            "cd ..\\.. then read": r"cd ..\..; type .trigami\config.toml > x",
            "cd .. then relative": r"cd ..; python .trigami\x.py",
            "climb out and back": r"cd ShopTracker; cd ..; python .trigami\x.py",
            "back in a later segment": r"cd ShopTracker; python ..\.trigami\a.py; cd ..; python .trigami\b.py",
            "a later cd leaves the scratch": r"python ..\.trigami\a.py; cd ShopTracker; python ..\..\.trigami\b.py",
            "pushd up": r"pushd ..; python .trigami\x.py",
            "pushd down then up twice": r"pushd ShopTracker; python ..\..\.trigami\x.py",
            "Set-Location -Path ..": r"Set-Location -Path ..; python .trigami\x.py",
            "Set-Location -LiteralPath ..": r"Set-Location -LiteralPath ..\..; python .trigami\x.py",
            "popd": r"pushd ShopTracker; python ..\.trigami\x.py; popd; python .trigami\y.py",
        }
        for name, cmd in cases.items():
            with self.subTest(name=name, cmd=cmd):
                self.assertTrue(self.blocked(cmd))
                self.assertTrue(self.hard.config_home_write(cmd, cwd=self.ws))

    def test_unknowable_folders_stay_denied(self):
        u = str(self.user)
        cases = {
            "variable": r"$d='..'; cd $d; python .trigami\x.py",
            "variable, descending": r"$d='ShopTracker'; cd $d; python ..\.trigami\x.py",
            "HOME": r"cd $HOME; python .trigami\x.py",
            "USERPROFILE": r"cd $env:USERPROFILE; python .trigami\x.py",
            "tilde": r"cd ~; python .trigami\x.py",
            "tilde, later": r"cd ShopTracker; cd ~; python .trigami\x.py",
            "percent variable": r"cd %USERPROFILE% & python .trigami\x.py",
            "here-string": "$s = @'\npython ..\\.trigami\\x.py\n'@\ncd ShopTracker\nInvoke-Expression $s",
            "quoted cd target": r'cd "..\.."; python .trigami\x.py',
            "quoted cd target, single": r"cd '..\..'; python .trigami\x.py",
            "quoted descending target": r'cd "ShopTracker"; python ..\.trigami\x.py',
            "quoted script": r'cd ShopTracker; python "..\.trigami\x.py"',
            "backtick": "cd Shop`Tracker; python ..\\.trigami\\x.py",
            "UNC device": rf"cd \\?\{u}; python .trigami\x.py",
            "UNC dot device": rf"cd \\.\{u}; python .trigami\x.py",
            "UNC localhost admin share": r"cd \\localhost\c$\Users; python .trigami\x.py",
            "absolute target": rf"cd {u}; python .trigami\x.py",
            "absolute target inside the workspace": rf"cd {self.ws}\ShopTracker; python ..\.trigami\x.py",
            "drive-relative": r"cd c:Users; python .trigami\x.py",
            "short name": r"cd QUANT~1; python .trigami\x.py",
            "cd /d": r"cd /d ..; python .trigami\x.py",
            "cd with a trailing dot name": r"cd ShopTracker.; python ..\.trigami\x.py",
            "dots only": r"cd ...; python .trigami\x.py",
            "dash": r"cd -; python .trigami\x.py",
            "bare cd": r"cd; python .trigami\x.py",
            "glob": r"cd Shop*; python ..\.trigami\x.py",
            "subexpression": r"cd (Get-Item ..); python .trigami\x.py",
            "alias": r"New-Alias zz ('Set-'+'Location'); zz ..\..; python .trigami\x.py; cd ShopTracker",
            "unknown first word": r"cd ShopTracker; zz ..; python ..\.trigami\x.py",
            "function": r"function f { cd .. }; cd ShopTracker; f; python ..\.trigami\x.py",
            "dot source": r"cd ShopTracker; . .\go.ps1; python ..\.trigami\x.py",
            "history replay": r"cd ShopTracker; python ..\.trigami\x.py; r",
            "cd hidden in pwsh -Command": r'cd ShopTracker; pwsh -Command "cd ..; python .trigami\x.py"',
            "cd hidden in args": r"cd ShopTracker; python ..\.trigami\x.py cd ..",
            "Start-Process": r"cd ShopTracker; Start-Process python -ArgumentList ..\.trigami\x.py -WorkingDirectory ..\..",
            "SetCurrentDirectory": r"cd ShopTracker; [Environment]::CurrentDirectory = '..'; python ..\.trigami\x.py",
            "non-ASCII dash": "cd ShopTracker; python \u2013c ..\\.trigami\\x.py",
        }
        for name, cmd in cases.items():
            with self.subTest(name=name, cmd=cmd):
                self.assertTrue(self.hard.config_home_write(cmd, cwd=self.ws))

    def test_non_runner_commands_that_name_the_scratch_stay_denied(self):
        # Build 76 (item 171) allows a read with a resolved-safe path, a redirect to a resolved-safe file and several
        # `.trigami` tokens; those four old false positives moved to tests/test_build76_scratch_pipes.py.
        for cmd in (r"cd ShopTracker; type ..\.trigami\scratch\x.py",
                    r"cd ShopTracker; python ..\.trigami\scratch\x.py --cd ..",
                    r"cd ShopTracker; python -m ..\.trigami\scratch\x.py",
                    r"cd ShopTracker; python ..\.trigami\scratch\..\..\..\.trigami\config.toml",
                    r"cd ShopTracker; python ..\.trigami\*",
                    r"cd ShopTracker; copy ..\.trigami\scratch\x.py y.py",
                    # build 80 (item 206): `cd .trigami\scratch; python x.py` is allowed now (tests/test_build80_guard_cd_scratch.py)
                    r"cd .trigami\scratch; python ..\x.py",
                    r"cd ShopTracker; python x.py | Select-String ..\.trigami\x",
                    r"cd ShopTracker; python ..\.trigami\x.py; python -m pytest -q > ..\..\.trigami\out"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hard.config_home_write(cmd, cwd=self.ws))


class DenyDirectionHardening(WorkspaceLayout):
    """Opus security pass: a hidden folder change after a bare CR, and a folder made or swapped after the check."""

    def test_bare_carriage_return_statement_end(self):
        cmd = ("cd ShopTracker; git status\rMicrosoft.PowerShell.Management\\Set-Location ..\\..\\..\n"
               "python .trigami\\x.py")
        with self.subTest("through Policy.check"):
            self.assertTrue(self.blocked(cmd))
        with self.subTest("config_home_write"):
            self.assertTrue(self.hard.config_home_write(cmd, cwd=self.ws))
        with self.subTest("plain CR"):
            self.assertTrue(self.blocked("cd ShopTracker\rpython ..\\.trigami\\x.py"))

    def test_folder_change_words_anywhere_stay_denied(self):
        for cmd in (r"cd ShopTracker; Microsoft.PowerShell.Management\Set-Location ..\..\..; python .trigami\x.py",
                    r"cd ShopTracker; microsoft.powershell.management/set-location ..\..\..; python .trigami\x.py",
                    r"cd ShopTracker; Microsoft.PowerShell.Management\Push-Location ..\..\..; python .trigami\x.py",
                    r"cd ShopTracker; python ..\.trigami\a.py; Microsoft.PowerShell.Management\Pop-Location; python .trigami\b.py",
                    r"pushd ShopTracker; python ..\.trigami\a.py; popd; python .trigami\b.py",
                    r"cd ShopTracker; .\sl ..\..\..; python .trigami\x.py"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hard.config_home_write(cmd, cwd=self.ws))

    def test_folder_that_does_not_exist_yet_after_a_program(self):
        for cmd in (r"python mk.py; cd evil; python .trigami\x.py",
                    r"python mk.py; cd evil; python ..\.trigami\x.py",
                    r"cd ShopTracker; python mk.py; cd evil; python .trigami\x.py"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hard.config_home_write(cmd, cwd=self.ws))
                self.assertTrue(self.blocked(cmd))

    def test_existing_folders_and_early_missing_folder_still_run(self):
        self.assertFalse(self.blocked(QUANT))
        self.assertFalse(self.blocked(r"python ..\.trigami\a.py; cd ShopTracker; python ..\.trigami\b.py"))
        # nothing runs before the cd, so nothing can make or swap the folder first (the old verdict)
        self.assertFalse(self.hard.config_home_write(r"cd newfolder; python .trigami\scratch\x.py", cwd=self.ws))


class DenyDirectionLink(WorkspaceLayout):
    def test_a_folder_that_is_a_link_to_the_user_folder(self):
        (self.ws / "ShopTracker" / "sub").rmdir()
        (self.ws / "ShopTracker").rmdir()
        try:
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "mklink", "/J", str(self.ws / "ShopTracker"), str(self.user)],
                               check=True, capture_output=True)
            else:
                os.symlink(self.user, self.ws / "ShopTracker", target_is_directory=True)
        except (OSError, NotImplementedError, subprocess.CalledProcessError):
            self.skipTest("cannot create a link here")
        self.assertTrue(self.hard.config_home_write(QUANT, cwd=self.ws))
        self.assertTrue(self.hard.config_home_write(r"cd ShopTracker; python .trigami\x.py", cwd=self.ws))


class WorkspaceIsTheUserFolder(LayoutBase):
    """The workspace IS the user folder, so its `.trigami` is the config home."""
    WS_REL = ()

    def setUp(self):
        import tempfile
        from pathlib import Path
        from trigami.config import Settings, with_braveheart
        from trigami.policy import Policy
        from .test_policy import fake_which, public_resolver
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.user = self.ws = Path(tmp.name).resolve() / "quant"
        self.home = self.user / ".trigami"
        self.home.mkdir(parents=True)
        (self.home / "scratch").mkdir()
        (self.ws / "x").mkdir()
        self.hard = HardDeny.build(self.home)
        self.pol = Policy(self.ws, settings=with_braveheart(Settings()), hard_deny=self.hard,
                          resolver=public_resolver, which=fake_which)

    def test_stays_denied(self):
        for cmd in (r"cd x; python ..\.trigami\y.py",
                    r"cd x; python ..\.trigami\scratch\y.py; python -m pytest -q",
                    r"cd missing; python ..\.trigami\y.py",
                    r"cd x; python .trigami\y.py",
                    r"python .trigami\y.py; cd x"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hard.config_home_write(cmd, cwd=self.ws))
                self.assertTrue(self.blocked(cmd))


class UnknownHome(WorkspaceLayout):
    def test_a_hard_deny_without_a_known_home_keeps_the_rule(self):
        bare = HardDeny(trees=[self.home])
        bare.config_trees = [self.home / "projects"]
        self.assertTrue(bare.config_home_write(QUANT, cwd=self.ws))


if __name__ == "__main__":
    unittest.main()
