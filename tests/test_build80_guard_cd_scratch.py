"""Build 80: `cd .trigami/scratch/...` as the FIRST statement of a shell command (the test agent's minisql commands) is allowed under
Braveheart when the folder resolves inside the workspace and nowhere near the config home, and the rest of the command cannot
name the home (no second `.trigami`, no `..`, `~`, wildcard, variable, second folder change, loop or encoded command). The
change only ever turns a deny into an allow. The refusal also tells the model what works."""

from __future__ import annotations

import base64
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from trigami.config import Settings, with_braveheart
from trigami.guard import HardDeny
from trigami.policy import DENY, Policy

from .test_policy import fake_which, public_resolver

HINT = "run the script by its full path from the workspace without cd"


class QuantLayout(unittest.TestCase):
    """`<tmp>/Users/alex/.trigami` is the config home, `<tmp>/Users/alex/Trigami/workspace` the workspace."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.user = Path(tmp.name).resolve() / "Users" / "alex"
        self.home = self.user / ".trigami"
        self.ws = self.user / "Trigami" / "workspace"
        self.home.mkdir(parents=True)
        (self.home / "config.toml").write_text("x = 1\n")
        (self.ws / ".trigami" / "scratch" / "minisql").mkdir(parents=True)
        (self.ws / ".trigami" / "scratch" / "minisql" / "_fix.py").write_text("print(1)\n")
        self.hard = HardDeny.build(self.home)
        self.pol = self.policy(self.ws)

    def policy(self, ws, hard=None):
        return Policy(ws, settings=with_braveheart(Settings()), hard_deny=hard or self.hard,
                      resolver=public_resolver, which=fake_which)

    def decision(self, cmd, pol=None):
        return (pol or self.pol).check("shell", {"command": cmd})

    def blocked(self, cmd, pol=None):
        d = self.decision(cmd, pol)
        return d.verdict == DENY and d.rule == "braveheart.config_file"

    def ok(self, cmd):
        self.assertFalse(self.blocked(cmd), cmd)
        self.assertFalse(self.hard.config_home_write(cmd, cwd=self.ws), cmd)

    def no(self, cmd):
        self.assertTrue(self.blocked(cmd), cmd)
        self.assertTrue(self.hard.config_home_write(cmd, cwd=self.ws), cmd)

    def link(self, link: Path, target: Path) -> bool:
        link.parent.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
                return r.returncode == 0 and link.exists()
            os.symlink(target, link, target_is_directory=True)
            return True
        except OSError:
            return False


class Allowed(QuantLayout):
    def test_quant_commands(self):
        for cmd in (
                r"cd .trigami/scratch/minisql; python _fix.py",
                r"cd .trigami/scratch/minisql; New-Item -ItemType Directory -Force -Path minisql, tests | Out-Null; "
                r"Get-ChildItem -Recurse | Select-Object -ExpandProperty Name",
                r"""cd .trigami/scratch/minisql; python -c "import sqlite3; c = sqlite3.connect('t.db'); print(c.execute('select 1').fetchone())" """,
                r'cd .trigami/scratch/minisql; python -c "print(1+2)"'):
            with self.subTest(cmd=cmd):
                self.ok(cmd)

    def test_backslash_forms(self):
        for cmd in (
                r"cd .trigami\scratch\minisql; python _fix.py",
                r".trigami\scratch\minisql".join(("cd ", r"; python -c ""print(1+2)""")),
                r"Set-Location -Path .trigami\scratch\minisql; python _fix.py",
                r"Set-Location -LiteralPath .trigami/scratch/minisql; python _fix.py",
                r"cd .\.trigami\scratch; python x.py",
                r"cd ./.trigami/scratch/; python x.py",
                r"sl .trigami/scratch/minisql; python _fix.py",
                r"pushd .trigami/scratch/minisql; python _fix.py",
                r"cd .trigami/scratch"):
            with self.subTest(cmd=cmd):
                self.ok(cmd)

    def test_already_allowed_without_cd(self):
        self.ok(r"python .trigami\scratch\minisql\_fix.py")

    def test_leading_space(self):
        self.ok(r"  cd .trigami/scratch/minisql; python _fix.py")


class StillDenied(QuantLayout):
    def test_home_by_other_spellings(self):
        h = str(self.home)
        for cmd in (
                rf"cd {h}; Set-Content x y",
                rf"cd {self.user}; Set-Content .trigami\x y",
                r"cd ~\.trigami; Set-Content x y",
                r"cd $HOME\.trigami; Set-Content x y",
                r"cd %USERPROFILE%\.trigami; Set-Content x y",
                r"cd $env:USERPROFILE\.trigami; Set-Content x y"):
            with self.subTest(cmd=cmd):
                self.no(cmd)

    def test_other_folders(self):
        for cmd in (
                r"cd .trigami/; Set-Content JOB.json x",
                r"cd .trigami/other; Set-Content x y",
                r"cd .trigami/scratch/..; Set-Content x y",
                r"cd .trigami/scratchy; Set-Content x y",
                r"cd .trigami/scratch/x/..; Set-Content x y",
                r"cd '.trigami/scratch'; Set-Content x y",
                r"cd .trigami/scratch ; python a.py ; Set-Content .trigami\config.toml y"):
            with self.subTest(cmd=cmd):
                self.no(cmd)

    def test_not_first_statement(self):
        for cmd in (
                r"python a.py; cd .trigami/scratch/minisql; Set-Content x y",
                r"Set-Content .trigami\x y; cd .trigami/scratch/minisql",
                r"echo hi | cd .trigami/scratch; Set-Content x y"):
            with self.subTest(cmd=cmd):
                self.no(cmd)

    def test_junction_at_dot_trigami(self):
        ws = self.user.parent / "ws2"
        ws.mkdir()
        if not self.link(ws / ".trigami", self.home):
            self.skipTest("cannot create a junction")
        pol = self.policy(ws)
        for cmd in (r"cd .trigami/scratch; Set-Content x y", r"cd .trigami/; Set-Content x y"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.blocked(cmd, pol), cmd)
                self.assertTrue(self.hard.config_home_write(cmd, cwd=ws), cmd)

    def test_junction_at_scratch(self):
        ws = self.user.parent / "ws3"
        (ws / ".trigami").mkdir(parents=True)
        if not self.link(ws / ".trigami" / "scratch", self.home):
            self.skipTest("cannot create a junction")
        pol = self.policy(ws)
        for cmd in (r"cd .trigami/scratch; Set-Content x y", r"cd .trigami/scratch/sub; Set-Content x y"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.blocked(cmd, pol), cmd)
                self.assertTrue(self.hard.config_home_write(cmd, cwd=ws), cmd)

    def test_junction_at_a_subfolder(self):
        scratch = self.ws / ".trigami" / "scratch"
        if not self.link(scratch / "j", self.home):
            self.skipTest("cannot create a junction")
        self.no(r"cd .trigami/scratch/j; Set-Content x y")

    def test_workspace_is_the_user_profile(self):
        pol = self.policy(self.user)
        for cmd in (r"cd .trigami/scratch; Set-Content x y", r"cd .trigami/; Set-Content x y"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.blocked(cmd, pol), cmd)
                self.assertTrue(self.hard.config_home_write(cmd, cwd=self.user), cmd)

    def test_second_folder_change(self):
        for cmd in (
                r"cd .trigami/scratch/minisql; cd ..; Set-Content x y",
                r"cd .trigami/scratch/minisql; cd C:\Users; Set-Content x y",
                r"cd .trigami/scratch/minisql; popd; Set-Content x y",
                r"cd .trigami/scratch/minisql; Set-Location ..; Set-Content x y",
                r"cd .trigami/scratch/minisql; sl ..; Set-Content x y",
                r"cd .trigami/scratch/minisql; cmd /c cd ..",
                r"cd .trigami/scratch/minisql; pop-location",
                r"cd .trigami/scratch/minisql; Microsoft.PowerShell.Management\Set-Location x"):
            with self.subTest(cmd=cmd):
                self.no(cmd)

    def test_dotdot_and_later_mentions(self):
        for cmd in (
                r"cd .trigami/scratch/minisql; Remove-Item ..\..\..\x",
                r"cd .trigami/scratch/minisql; Set-Content ..\..\.trigami\config.toml x",
                r"cd .trigami/scratch/minisql; Set-Content .trigami\x y",
                r"cd .trigami/scratch/minisql; python _fix.py; python .trigami\x.py",
                r"cd .trigami/scratch/minisql; Set-Content ./.trigami/x y",
                # manager review: PowerShell backtick and cmd caret escapes that only spell `..` or `.trigami` at run time
                r"cd .trigami/scratch/minisql; Set-Content .`.\.`.\.`.\x y",
                r"cd .trigami/scratch/minisql; Set-Content .`.\.`.\.`.\.`.\.`.\.trig`ami\config.toml y",
                r"cd .trigami/scratch/minisql; cmd /c echo x > .^.\.^.\y",
                r"cd .trigami/scratch/minisql; Remove-Item x`*"):
            with self.subTest(cmd=cmd):
                self.no(cmd)

    def test_variables_in_the_tail(self):
        for cmd in (
                r"cd .trigami/scratch/minisql; $p = 'x'; Set-Content $p y",
                r"cd .trigami/scratch/minisql; Set-Content $env:TEMP\x y",
                r"cd .trigami/scratch/minisql; Set-Content ${env:TEMP}\x y",
                r"cd .trigami/scratch/minisql; Set-Content %TEMP%\x y",
                r"cd .trigami/scratch/minisql; Set-Content $HOME\x y",
                r"cd .trigami/scratch/minisql; python -c ""print('$x')"""):
            with self.subTest(cmd=cmd):
                self.no(cmd)

    def test_loops_and_script_code(self):
        for cmd in (
                r"cd .trigami/scratch/minisql; foreach ($f in 1,2) { Set-Content x y }",
                r"cd .trigami/scratch/minisql; 1,2 | ForEach-Object { Set-Content x y }",
                r"cd .trigami/scratch/minisql; for ($i = 0; $i -lt 2; $i++) { Set-Content x y }",
                r"cd .trigami/scratch/minisql; iex 'Set-Content x y'",
                r"cd .trigami/scratch/minisql; Invoke-Expression 'Set-Content x y'",
                r"cd .trigami/scratch/minisql; while (1) { Set-Content x y }"):
            with self.subTest(cmd=cmd):
                self.no(cmd)

    def test_start_process_and_encoded(self):
        enc = base64.b64encode("Set-Content x y".encode("utf-16-le")).decode()
        for cmd in (
                r"cd .trigami/scratch/minisql; Start-Process python -WorkingDirectory C:\x",
                r"cd .trigami/scratch/minisql; saps python",
                rf"cd .trigami/scratch/minisql; powershell -enc {enc}",
                rf"cd .trigami/scratch/minisql; powershell -EncodedCommand {enc}",
                rf"cd .trigami/scratch/minisql; pwsh -e {enc}",
                rf"cd .trigami/scratch/minisql; powershell -ec {enc}"):
            with self.subTest(cmd=cmd):
                self.no(cmd)

    def test_absolute_home_after_the_cd(self):
        h = str(self.home)
        for cmd in (
                rf"cd .trigami/scratch/minisql; Set-Content {h}\config.toml x",
                rf"cd .trigami/scratch/minisql; echo x > {h}\config.toml",
                r"cd .trigami/scratch/minisql; echo x >> ~\.trigami\x",
                rf"cd .trigami/scratch/minisql; python -c ""open(r'{h}/config.toml','w')"""):
            with self.subTest(cmd=cmd):
                self.no(cmd)

    def test_wildcards(self):
        for cmd in (
                r"cd .trigami/scratch/minisql; Remove-Item ..\*",
                r"cd .trigami/scratch/minisql; Get-ChildItem *",
                r"cd .trigami/scratch/minisql; Get-ChildItem x?",
                r"cd .trigami/scratch/minisql; Get-ChildItem [a]*"):
            with self.subTest(cmd=cmd):
                self.no(cmd)

    def test_history_replay_and_misc(self):
        for cmd in (
                r"cd .trigami/scratch/minisql; r 3",
                r"cd .trigami/scratch/minisql; Invoke-History 3",
                "cd .trigami/scratch/minisql\rSet-Content x y",
                "cd .trigami/scratch/minisql; Set-Content caf\u00e9 y"):
            with self.subTest(cmd=cmd):
                self.no(cmd)

    def test_no_cwd_keeps_todays_verdict(self):
        for cmd in (
                r"cd .trigami/scratch/minisql; python _fix.py",
                r"cd .trigami/scratch/minisql; New-Item -ItemType Directory -Force -Path minisql, tests | Out-Null; "
                r"Get-ChildItem -Recurse | Select-Object -ExpandProperty Name",
                r'cd .trigami/scratch/minisql; python -c "print(1+2)"'):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hard.config_home_write(cmd, cwd=None), cmd)
                self.assertTrue(self.hard.config_home_write(cmd), cmd)

    def test_direct_method_needs_certainty(self):
        f = self.hard._cd_into_own_scratch
        cmd = r"cd .trigami/scratch/minisql; python _fix.py"
        self.assertTrue(f(cmd, cmd.lower(), self.ws))
        self.assertFalse(f(cmd, cmd.lower(), None))
        self.assertFalse(f(cmd, cmd.lower(), "relative/dir"))


class Wording(QuantLayout):
    def test_hint_for_the_cd_case_only(self):
        d = self.decision(r"cd .trigami/; Set-Content x y")
        self.assertEqual(d.verdict, DENY)
        self.assertIn(HINT, d.reason)
        h = str(self.home)
        d2 = self.decision(rf"Set-Content {h}\config.toml x")
        self.assertEqual(d2.verdict, DENY)
        self.assertNotIn(HINT, d2.reason)
        d3 = self.decision(rf"cd .trigami/scratch/minisql; Set-Content {h}\config.toml x")
        self.assertEqual(d3.verdict, DENY)
        self.assertNotIn(HINT, d3.reason)


if __name__ == "__main__":
    unittest.main()
