"""Build 68: Braveheart's config-home rule (`HardDeny._names_home_strictly`) no longer treats the project's own
`<workspace>/.trigami/scratch` as the config home when it is named BEFORE the first folder change and resolves,
from the folder the shell runs in, outside the home. The change only ever turns a deny into an allow: every case
in the deny-direction classes was denied before and must stay denied."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from trigami.config import Settings, with_braveheart
from trigami.guard import HardDeny
from trigami.policy import DENY, Policy

from .test_policy import fake_which, public_resolver

E1_ZEBRA = (r"python .trigami\scratch\patch_zebra.py; cd InvoiceMaker; "
            r'python -m unittest -v test_invoice_maker 2>&1 | Select-String -Pattern "ok|FAIL|Error"')
E1_PAGINATE = E1_ZEBRA.replace("patch_zebra", "patch_paginate")


class LayoutBase(unittest.TestCase):
    """`<tmp>/quant/.trigami` is the config home, `<tmp>/quant/Trigami/workspace` the workspace (the test agent's real layout)."""
    WS_REL = ("Trigami", "workspace")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.user = Path(tmp.name).resolve() / "quant"
        self.home = self.user / ".trigami"
        self.ws = self.user.joinpath(*self.WS_REL)
        self.home.mkdir(parents=True)
        self.ws.mkdir(parents=True)
        (self.ws / "InvoiceMaker").mkdir()
        (self.ws / ".trigami" / "scratch").mkdir(parents=True)
        self.hard = HardDeny.build(self.home)
        self.pol = Policy(self.ws, settings=with_braveheart(Settings()), hard_deny=self.hard,
                          resolver=public_resolver, which=fake_which)

    def blocked(self, cmd):
        d = self.pol.check("shell", {"command": cmd})
        return d.verdict == DENY and d.rule == "braveheart.config_file"


class DenyDirection(LayoutBase):
    def test_stays_denied(self):
        u, h = str(self.user), str(self.home)
        cases = {
            "cd .. then write": r"cd ..; type .trigami\config.toml > x",
            "cd absolute user folder": rf"cd {u}; python .trigami\x.py",
            "cd ~": r"cd ~; python .trigami\x.py",
            "two cd ..": r"cd ..; cd ..; python .trigami\x.py",
            "relative into home, cd after": r"python ..\..\.trigami\x.py; cd ..",
            "relative into home, cd first": r"cd .; python ..\..\.trigami\x.py",
            "before and after the cd": r"python .trigami\a.py; cd ..; python .trigami\b.py",
            "pushd": r"pushd ..; python .trigami\x.py",
            "Set-Location": r"Set-Location ..; python .trigami\x.py",
            "sl": r"sl ..; python .trigami\x.py",
            "chdir": r"chdir ..; python .trigami\x.py",
            "TRIGAMI_HOME": r"python x.py $env:TRIGAMI_HOME\config.toml > y",
            "USERPROFILE variable": r"python x.py > $env:USERPROFILE\.trigami\config.toml",
            "tilde": "python x.py > ~/.trigami/config.toml",
            "absolute": rf"python x.py > {h}\config.toml",
            "absolute, before a cd": rf"python x.py > {h}\config.toml; cd InvoiceMaker",
        }
        for name, cmd in cases.items():
            with self.subTest(name=name, cmd=cmd):
                self.assertTrue(self.blocked(cmd), "must stay denied")


class DenyDirectionParentIsUserFolder(LayoutBase):
    """The workspace sits directly in the user folder, so `..\\.trigami` IS the home."""
    WS_REL = ("ws",)

    def test_stays_denied(self):
        cases = {
            "one level up is the home": r"python ..\.trigami\x.py; cd ..",
            "forward slashes": "python ../.trigami/x.py; cd ..",
            "dot-slash prefix": r"python .\..\.trigami\x.py; cd ..",
            "cd first": r"cd ..; python .trigami\x.py",
        }
        for name, cmd in cases.items():
            with self.subTest(name=name, cmd=cmd):
                self.assertTrue(self.blocked(cmd), "must stay denied")


class AllowDirection(LayoutBase):
    def test_the_two_e1_commands_run(self):
        for cmd in (E1_ZEBRA, E1_PAGINATE):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.blocked(cmd))

    def test_the_own_scratch_folder_in_other_spellings(self):
        for cmd in (r"python .\.trigami\scratch\x.py; cd InvoiceMaker; python -m unittest",
                    "python .trigami/scratch/x.py && cd InvoiceMaker && python -m unittest",
                    r"python .trigami\scratch\x.py; Set-Location InvoiceMaker; python -m unittest"):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.blocked(cmd))

    def test_uncertain_or_unordered_stays_denied(self):
        for cmd in (r"python .trigami\$name.py; cd ..",                 # variable in the token
                    r"python sub\..\.trigami\x.py; cd ..",              # a named folder in front of the token
                    r"python .trigami\*\x.py; cd ..",                   # wildcard
                    r"python .trigami\..\..\.trigami\x.py; cd ..",      # climbs back into the home
                    r"function f { python .trigami\x.py }; cd ..; f",   # a script block can run after the cd
                    r"python .trigami\x.py; cd ..; python .trigami\y.py"):  # a later use after the cd
            with self.subTest(cmd=cmd):
                self.assertTrue(self.blocked(cmd))

    def test_review_bypasses_stay_denied(self):
        """Opus review: paths carried past the folder change, folder changes the location regex misses, child processes."""
        for cmd in (r"$s='.trigami\x.py'; cd ~; python $s",
                    r"$s='.trigami\wisdom.db'; cd ..; cd ..; 'x' | Set-Content $s",
                    r"$s='python .trigami\x.py'; Set-Location ~; & ([scriptblock]::Create($s))",
                    r'cmd /v:on /c "set S=.trigami\x.py& cd ..\..& python !S!"',
                    r"cd/d ..\.. & python .trigami\x.py & cd x",
                    r"cd.. ; cd.. ; python .trigami\x.py ; cd x",
                    r"Start-Process python -ArgumentList .trigami\x.py -WorkingDirectory ..\.. ; cd x",
                    r"saps python .trigami\x.py -WorkingDirectory ..\..; cd x",
                    r"start python .trigami\x.py; cd x",
                    r"[Environment]::CurrentDirectory = '..'; python .trigami\x.py; cd x"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.blocked(cmd))

    def test_allowlist_review_bypasses_stay_denied(self):
        for cmd in (r"sv s .trigami\x.py; cd ~; python (gv s -va)",
                    r"New-Variable s .trigami\x.py; cd ~; python (Get-Variable s -ValueOnly)",
                    r"Set-Variable -Name s -Value .trigami\x.py; cd ~; python (gv s -ValueOnly)",
                    r"Get-Item .trigami\x.py | Set-Variable s; cd ~; python (gv s -va).Name",
                    r"Get-ChildItem .trigami | Tee-Object -Variable t; cd ~; Remove-Item -Recurse (gv t -va)",
                    r"New-Alias zz ('Set-'+'Location'); zz ..\..; python .trigami\x.py; cd x",
                    "wsl --cd ../.. python3 .trigami/x.py ; cd x",
                    r"git -C ..\.. add .trigami\x ; cd x",
                    r"python .trigami\x.py; cd ~; r",
                    r"python .trigami\x.py; cd ~; Invoke-History",
                    r"python .trigami\x.py; cd ~; ihy",
                    r"python .trigami\x.py -c print(1); cd x",
                    r"python .trigami\x.py --cd ..; cd x",
                    r"python -m .trigami\x.py; cd x",
                    r"pwsh -Command .trigami\x.py; cd x"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.blocked(cmd))

    def test_plain_runner_calls_run(self):
        for cmd in (r"py -3.12 .trigami\scratch\a.py; cd x",
                    r"node .trigami\scratch\a.js arg1; cd x",
                    r"python.exe .trigami\scratch\a.py; python3 .trigami\scratch\b.py x y && cd x",
                    r"pwsh -NoProfile -NonInteractive -ExecutionPolicy Bypass -File .trigami\scratch\a.ps1 arg; cd x"):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.blocked(cmd))

    def test_e1_commands_carry_no_variable_characters(self):
        for cmd in (E1_ZEBRA, E1_PAGINATE):
            self.assertFalse(any(ch in cmd for ch in "$%!="))

    def test_without_a_known_folder_it_is_todays_rule(self):
        self.assertTrue(self.hard.config_home_write(E1_ZEBRA))  # no folder given: unchanged
        self.assertTrue(self.hard.config_home_write(E1_ZEBRA, cwd=None))
        self.assertFalse(self.hard.config_home_write(E1_ZEBRA, cwd=self.ws))
        bare = HardDeny(trees=[self.home])  # a HardDeny that does not know the home keeps today's rule
        bare.config_trees = [self.home / "projects"]
        self.assertTrue(bare.config_home_write(E1_ZEBRA, cwd=self.ws))

    def test_a_link_into_the_home_counts(self):
        (self.ws / ".trigami" / "scratch").rmdir()
        (self.ws / ".trigami").rmdir()
        try:
            if os.name == "nt":  # a junction needs no privilege
                subprocess.run(["cmd", "/c", "mklink", "/J", str(self.ws / ".trigami"), str(self.home)],
                               check=True, capture_output=True)
            else:
                os.symlink(self.home, self.ws / ".trigami", target_is_directory=True)
        except (OSError, NotImplementedError, subprocess.CalledProcessError):
            self.skipTest("cannot create a link here")
        self.assertTrue(self.blocked(E1_ZEBRA))


if __name__ == "__main__":
    unittest.main()
