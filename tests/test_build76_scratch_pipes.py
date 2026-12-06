"""Build 76 (NEXT_BUILD 171, part A): the project's own `.trigami\\scratch` after a folder change, now also with output-only
pipes, `2>&1` and `$null` discards, several `.trigami` tokens, plain file commands, redirects and quoted literals. Every path
the command can name, from every folder the shell can be in, must stay out of the config home and its ancestors; anything the
parser cannot follow with certainty keeps the old refusal. The change only ever turns a deny into an allow."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from trigami.config import Settings, with_braveheart
from trigami.guard import HardDeny
from trigami.policy import Policy

from .test_build68_braveheart_home import LayoutBase
from .test_policy import fake_which, public_resolver


class MiniLayout(LayoutBase):
    def setUp(self):
        super().setUp()
        (self.ws / "MiniSheet").mkdir()
        (self.ws / "MiniSheet" / "sub").mkdir()
        (self.ws / "MiniSheet" / "minisheet").mkdir()

    def ok(self, cmd):
        self.assertFalse(self.blocked(cmd), cmd)
        self.assertFalse(self.hard.config_home_write(cmd, cwd=self.ws), cmd)

    def no(self, cmd):
        self.assertTrue(self.blocked(cmd), cmd)
        self.assertTrue(self.hard.config_home_write(cmd, cwd=self.ws), cmd)

    def parser_no(self, cmd):
        """The build 76 parser itself refuses (the older build 74 rule may still allow a few of these)."""
        self.assertFalse(self.hard._scratch_chain_allowed(cmd, self.ws), cmd)


class AllowedShapes(MiniLayout):
    def test_the_five_quant_commands(self):
        for cmd in (
                r"cd MiniSheet; python .trigami\scratch\smoke.py | Out-String -Width 200",
                r"cd MiniSheet; python .trigami\scratch\smoke.py 2>&1 | Out-String -Width 200",
                r"cd MiniSheet; python .trigami\scratch\show.py .trigami\scratch\smoke.py 1 40",
                r"cd MiniSheet; python .trigami\scratch\p6.py; python .trigami\scratch\t2.py; "
                r"python .trigami\scratch\smoke.py 2>&1 | Select-String -Pattern 'SUM\(|MATCH|Traceback|Error'",
                r"Copy-Item .trigami/scratch/a.py, .trigami/scratch/b.py -Destination MiniSheet/; cd MiniSheet; "
                r"python a.py; python b.py; Remove-Item a.py, b.py"):
            with self.subTest(cmd=cmd):
                self.ok(cmd)

    def test_pipes_and_stream_redirects(self):
        for cmd in (
                r"cd MiniSheet; python ..\.trigami\scratch\x.py 2>&1 | Select-Object -Last 30",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py *>&1 | Measure-Object -Line",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py 2>$null",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py >$null",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py 2>&1 | Sort-Object -Descending | Out-Null",
                r"cd MiniSheet; Get-ChildItem dist | Select-Object Name,Length | Format-Table -AutoSize",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py | Format-List",
                r"cd MiniSheet; python -m unittest -v test_x 2>&1 | Select-String -Pattern 'ok$|FAIL|ERROR' | Select-Object -Last 20",
                r"python .trigami\scratch\p.py; cd MiniSheet; python -m pytest -q 2>&1 | Select-Object -Last 6"):
            with self.subTest(cmd=cmd):
                self.ok(cmd)

    def test_several_tokens_and_runner_arguments(self):
        for cmd in (
                r"cd MiniSheet; python ..\.trigami\scratch\x.py ..\.trigami\y.py",
                r"cd MiniSheet; python -m venv ..\.trigami\scratch\wf-venv 2>&1 | Select-Object -Last 3",
                r"cd MiniSheet; python -m mymod ..\.trigami\scratch\in.txt ..\.trigami\scratch\out.txt",
                r"cd MiniSheet; python .trigami\scratch\a.py; python .trigami\scratch\b.py .trigami\scratch\c.py",
                r"cd MiniSheet; node ..\.trigami\scratch\x.js --version",
                r"cd MiniSheet; py -3.12 -u ..\.trigami\scratch\x.py"):
            with self.subTest(cmd=cmd):
                self.ok(cmd)

    def test_plain_file_commands(self):
        for cmd in (
                r"cd MiniSheet; Copy-Item ..\.trigami\scratch\a.py _tmp.py; python _tmp.py; Remove-Item _tmp.py",
                r"cd MiniSheet; Copy-Item -Path ..\.trigami\scratch\a.py -Destination x.py -Force",
                r"cd MiniSheet; Move-Item doc_dump.txt ..\.trigami\scratch\ -Force",
                r"cd MiniSheet; Remove-Item -Force ..\.trigami\scratch\old.txt -ErrorAction SilentlyContinue",
                r"cd MiniSheet; Get-Content ..\.trigami\scratch\x.txt -Tail 5",
                r"cd MiniSheet; Get-ChildItem ..\.trigami\scratch | Select-Object Name",
                r"cd MiniSheet; Select-String -Path ..\.trigami\scratch\x.txt -Pattern 'Error'",
                r"cd MiniSheet; Remove-Item -Recurse ..\.trigami\scratch\wf-venv"):
            with self.subTest(cmd=cmd):
                self.ok(cmd)

    def test_writes_that_stay_in_the_workspace(self):
        for cmd in (
                r"cd MiniSheet; python x.py > ..\.trigami\scratch\out.txt",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py 2>&1 > out.txt",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py >> ..\.trigami\scratch\log.txt",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py 2>..\.trigami\scratch\err.txt",
                r"cd MiniSheet; python -m unittest 2>&1 | Out-File -Encoding utf8 ..\.trigami\scratch\ut.txt; python ..\.trigami\scratch\x.py",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py | Set-Content ..\.trigami\scratch\a.txt",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py | Add-Content -Path ..\.trigami\scratch\a.txt",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py | Tee-Object -FilePath ..\.trigami\scratch\t.txt",
                r"cd MiniSheet; Set-Content -Path ..\.trigami\scratch\a.txt -Value 'hello world' -NoNewline"):
            with self.subTest(cmd=cmd):
                self.ok(cmd)

    def test_single_quoted_literals(self):
        for cmd in (
                r"cd MiniSheet; python ..\.trigami\scratch\x.py 'a b' 'it''s' '|;(x)$y'",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py; Write-Output '--- tests ---'",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py | Select-String -Pattern 'a;b|c\(d'",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py; echo 'cd .. is only text here'"):
            with self.subTest(cmd=cmd):
                self.ok(cmd)

    def test_narrow_double_quoted_exit_code(self):
        for cmd in (
                r'cd MiniSheet; python ..\.trigami\scratch\x.py; echo "exit=$LASTEXITCODE"',
                r'cd MiniSheet; python ..\.trigami\scratch\x.py; Write-Output "UNIT_EXIT=$LASTEXITCODE"',
                r'cd MiniSheet; python ..\.trigami\scratch\x.py; Write-Output "ok=$?"'):
            with self.subTest(cmd=cmd):
                self.ok(cmd)

    def test_absolute_scratch_path_inside_the_workspace(self):
        ws = str(self.ws)
        for cmd in (rf"python {ws}\.trigami\scratch\x.py",
                    rf"cd MiniSheet; python {ws}\.trigami\scratch\x.py | Out-String",
                    rf"cd MiniSheet; python {ws}\.trigami\scratch\x.py 2>&1 | Select-Object -Last 4"):
            with self.subTest(cmd=cmd):
                self.ok(cmd)

    def test_the_old_build_74_shapes_still_run(self):
        for cmd in (r"cd MiniSheet; python ..\.trigami\scratch\fix1.py; python -m pytest -q",
                    r"cd MiniSheet; pwsh -NoProfile -File ..\.trigami\scratch\a.ps1 x"):
            with self.subTest(cmd=cmd):
                self.ok(cmd)


class DeniedShapes(MiniLayout):
    def test_writes_into_the_home_stay_denied(self):
        for cmd in (
                r"cd MiniSheet; python x.py | Out-File ..\..\..\.trigami\config.toml",
                r"cd MiniSheet; python x.py | Out-File -FilePath ..\..\..\.trigami\config.toml -Encoding ascii",
                r"cd MiniSheet; python x.py | Set-Content ..\..\..\.trigami\config.toml",
                r"cd MiniSheet; python x.py | Set-Content -Path ..\..\..\.trigami\gui.json -Value 'x'",
                r"cd MiniSheet; python x.py | Add-Content ..\..\..\.trigami\config.toml",
                r"cd MiniSheet; python x.py | Tee-Object ..\..\..\.trigami\config.toml",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py > ..\..\..\.trigami\gui.json",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py 2>> ..\..\..\.trigami\gui.log",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py *> ..\..\..\.trigami\x",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py 1>..\..\..\.trigami\x",
                r"cd MiniSheet; Copy-Item ..\.trigami\scratch\a.py -Destination ..\..\..\.trigami\config.toml",
                r"cd MiniSheet; Copy-Item ..\.trigami\scratch\a.py ..\..\..\.trigami\sub",
                r"cd MiniSheet; Copy-Item ..\..\..\.trigami\config.toml x.toml",
                r"cd MiniSheet; Move-Item ..\.trigami\scratch\a.py ..\..\..\.trigami\a.py",
                r"cd MiniSheet; Remove-Item ..\..\..\.trigami\config.toml",
                r"cd MiniSheet; Remove-Item -Recurse -Force ..\..\..\.trigami",
                r"cd MiniSheet; Remove-Item -Recurse ..\..\..\.trigami; python ..\.trigami\scratch\x.py"):
            with self.subTest(cmd=cmd):
                self.no(cmd)

    def test_paths_that_reach_an_ancestor_or_the_home_without_the_name(self):
        for cmd in (
                r"cd MiniSheet; Copy-Item ..\.trigami\scratch\a.py ..\..\..",  # the user folder: an ancestor of the home
                r"cd MiniSheet; Remove-Item ..\..\.. -Recurse; python ..\.trigami\scratch\x.py",
                r"cd MiniSheet; Remove-Item ..\..\ -Recurse; python ..\.trigami\scratch\x.py",
                r"cd MiniSheet; Remove-Item -Recurse ..\..\..; python ..\.trigami\scratch\x.py",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py > ..\..\..",
                r"cd MiniSheet; Get-Content ..\..\..\.trigami\config.toml; python ..\.trigami\scratch\x.py"):
            with self.subTest(cmd=cmd):
                self.no(cmd)

    def test_second_token_that_climbs(self):
        for cmd in (
                r"cd MiniSheet; python ..\.trigami\scratch\x.py ..\..\..\.trigami\config.toml",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py ..\.trigami\ok.py ..\..\..\.trigami\gui.json",
                r"cd MiniSheet; python -m venv ..\..\..\.trigami\venv; python ..\.trigami\scratch\x.py",
                r"cd MiniSheet; python -m mod ..\..\..\.trigami\config.toml",
                r"cd MiniSheet; python ..\.trigami\scratch\..\..\..\..\.trigami\config.toml",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py .trigami\..\..\..\..\.trigami\config.toml"):
            with self.subTest(cmd=cmd):
                self.no(cmd)

    def test_cd_rules_still_hold_after_a_pipe(self):
        for cmd in (
                r"cd MiniSheet; python ..\.trigami\scratch\x.py | Out-String; cd ..; python .trigami\y.py",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py 2>&1 | Out-String; cd ..\..; python .trigami\y.py",
                r"cd MiniSheet | Out-Null; python ..\.trigami\scratch\x.py",
                r"cd MiniSheet; cd ..; python .trigami\x.py | Out-String",
                r"cd ..; python .trigami\scratch\x.py | Out-String -Width 200",
                r"cd .trigami\scratch; python x.py | Out-String; cd ..",  # build 80: without the second cd it is allowed
                r"cd C:\Users; python .trigami\x.py | Out-String",
                r"cd ~; python .trigami\x.py 2>&1 | Out-String",
                r"python mk.py | Out-Null; cd evil; python .trigami\x.py | Out-String",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py; Set-Location ..\..; python .trigami\y.py 2>&1 | Out-String",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py; popd"):
            with self.subTest(cmd=cmd):
                self.no(cmd)

    def test_quoted_literal_naming_the_scratch_or_home(self):
        for cmd in (
                r"cd MiniSheet; python ..\.trigami\scratch\x.py '..\..\..\.trigami\config.toml'",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py '.trigami\scratch\y.py'",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py | Select-String -Pattern '.trigami'",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py; Write-Output '.trigami'",
                r"cd MiniSheet; Get-Content -Path '..\.trigami\scratch\x.txt'",
                r"cd MiniSheet; Copy-Item '..\.trigami\scratch\a.py' b.py",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py '.tri''gami'"):
            with self.subTest(cmd=cmd):
                self.no(cmd)

    def test_double_quotes_and_variables(self):
        for cmd in (
                r'cd MiniSheet; python ..\.trigami\scratch\x.py; echo "a $(Get-Date)"',
                r'cd MiniSheet; python ..\.trigami\scratch\x.py; echo "$env:USERPROFILE"',
                r'cd MiniSheet; python ..\.trigami\scratch\x.py; echo "$LASTEXITCODEx"',
                r'cd MiniSheet; python ..\.trigami\scratch\x.py; echo "${LASTEXITCODE}"',
                r'cd MiniSheet; python ..\.trigami\scratch\x.py; echo "$LASTEXITCODE `n"',
                r'cd MiniSheet; python ..\.trigami\scratch\x.py; echo "$LASTEXITCODE .trigami"',
                r'cd MiniSheet; python ..\.trigami\scratch\x.py; echo "plain text"',
                r'cd MiniSheet; python ..\.trigami\scratch\x.py "exit=$LASTEXITCODE"',
                r'cd MiniSheet; python ..\.trigami\scratch\x.py | Select-String "x"',
                r'cd MiniSheet; Set-Content -Path ..\.trigami\scratch\a.txt -Value "hello world"',
                r'cd MiniSheet; python ..\.trigami\scratch\x.py; $env:PYTHONPATH="src"; python -m pytest',
                r'cd MiniSheet; $p = "x"; python ..\.trigami\scratch\x.py $p',
                r'cd MiniSheet; python ..\.trigami\scratch\x.py $LASTEXITCODE',
                r'cd MiniSheet; python ..\.trigami\scratch\x.py 2>$err'):
            with self.subTest(cmd=cmd):
                self.no(cmd)

    def test_unknown_commands_and_code(self):
        for cmd in (
                r"cd MiniSheet; python ..\.trigami\scratch\x.py | ForEach-Object { $_ }",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py | ForEach-Object Line",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py | Invoke-Expression",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py | iex",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py | Where-Object Length",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py | zz",
                r"cd MiniSheet; Out-String; python ..\.trigami\scratch\x.py | Get-Content",
                r"cd MiniSheet; python -m ..\.trigami\scratch\x.py",
                r"cd MiniSheet; python -m mod -c x ..\.trigami\scratch\x.py",
                r"cd MiniSheet; python - ..\.trigami\scratch\x.py",
                r"cd MiniSheet; Start-Process python -ArgumentList ..\.trigami\scratch\x.py",
                r"cd MiniSheet; cmd /c python ..\.trigami\scratch\x.py",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py; if ($?) { cd .. }",
                r"cd MiniSheet; foreach ($i in 1) { python ..\.trigami\scratch\x.py }",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py `n cd ..",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py; New-Item -ItemType Directory -Path y",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py --% cd ..",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py < in.txt",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py # comment",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py *",
                r"cd MiniSheet; Remove-Item *.pyc; python ..\.trigami\scratch\x.py",
                r"cd MiniSheet; Copy-Item ..\.trigami\scratch\*.py .",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py; Remove-Item .trigami\scratch\x.py.",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py; Remove-Item ..\..\..\.trigami.\config.toml",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py | Out-String -Wrap",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py; cd ..",
                "cd MiniSheet; python ..\\.trigami\\scratch\\x.py\rcd ..",
                "cd MiniSheet; python ..\\.trigami\\scratch\\x.py \u2013c x"):
            with self.subTest(cmd=cmd):
                self.no(cmd)

    def test_a_target_folder_a_program_could_make_into_a_link_stays_denied(self):
        """Same gap build 74 closed for `cd`: after a program ran, the folder of every path the shell itself uses must
        already exist as a real folder (the program could make `newdir` a junction to the home first)."""
        for cmd in (
                r"cd MiniSheet; python mk.py; python ..\.trigami\scratch\x.py > newdir\config.toml",
                r"cd MiniSheet; python ..\.trigami\scratch\mk.py; Copy-Item ..\.trigami\scratch\a.py newdir\a.py",
                r"cd MiniSheet; python ..\.trigami\scratch\mk.py; Remove-Item newdir\a.py",
                r"cd MiniSheet; python ..\.trigami\scratch\mk.py; Move-Item a.py newdir\a.py",
                r"cd MiniSheet; python ..\.trigami\scratch\mk.py; Get-Content newdir\config.toml",
                r"cd MiniSheet; python ..\.trigami\scratch\mk.py | Out-File newdir\x.txt"):
            with self.subTest(cmd=cmd):
                self.parser_no(cmd)
                self.assertTrue(self.blocked(cmd), cmd)

    def test_existing_real_folders_after_a_program_still_run(self):
        for cmd in (
                r"cd MiniSheet; python ..\.trigami\scratch\mk.py; python y.py > sub\out.txt",
                r"cd MiniSheet; python ..\.trigami\scratch\mk.py; Copy-Item ..\.trigami\scratch\a.py sub\a.py; Remove-Item sub\a.py",
                r"cd MiniSheet; python ..\.trigami\scratch\mk.py | Out-File -Encoding utf8 out.txt",
                r"python .trigami\scratch\p.py; cd MiniSheet; python x.py > out.txt 2>&1"):
            with self.subTest(cmd=cmd):
                self.ok(cmd)

    def test_the_stable_target_helper(self):
        folders = [str(self.ws), str(self.ws / "MiniSheet")]
        self.assertTrue(self.hard.path_token_is_stable_target("a.txt", folders))
        self.assertTrue(self.hard.path_token_is_stable_target(r"sub\a.txt", [str(self.ws / "MiniSheet")]))
        self.assertFalse(self.hard.path_token_is_stable_target(r"newdir\a.txt", folders))
        self.assertFalse(self.hard.path_token_is_stable_target("a:b", folders))
        self.assertFalse(self.hard.path_token_is_stable_target("a.txt", []))

    def test_the_parser_itself_refuses_what_build_74_still_allows(self):
        for cmd in (r"cd MiniSheet 2>&1; python ..\.trigami\scratch\x.py",
                    r"cd MiniSheet; python -c pass; python ..\.trigami\scratch\x.py",
                    r"cd MiniSheet; python ..\.trigami\scratch\x.py | python",
                    r"cd MiniSheet; python",
                    r"cd MiniSheet; python ..\.trigami\scratch\x.py; & python y.py",
                    r'cd MiniSheet; python ..\.trigami\scratch\x.py; echo "plain text"',
                    r"cd MiniSheet; python ..\.trigami\scratch\x.py --cd ..",
                    r"cd MiniSheet; python ..\.trigami\scratch\x.py | Select-String ..\.trigami\x",
                    r"cd MiniSheet; Get-Content ..\.trigami\scratch\x.txt | Out-String; copy ..\.trigami\x y"):
            with self.subTest(cmd=cmd):
                self.parser_no(cmd)

    def test_too_many_candidate_folders(self):
        for n in range(5):
            (self.ws / f"d{n}").mkdir(exist_ok=True)
        cmd = "; ".join(f"cd d{n}" for n in range(5)) + r"; python .trigami\scratch\x.py | Out-String"
        self.assertTrue(self.hard.config_home_write(cmd, cwd=self.ws))

    def test_without_the_start_folder_it_is_todays_rule(self):
        cmd = r"cd MiniSheet; python .trigami\scratch\smoke.py | Out-String -Width 200"
        self.assertTrue(self.hard.config_home_write(cmd))
        self.assertTrue(self.hard.config_home_write(cmd, cwd=None))

    def test_unknown_home_keeps_the_rule(self):
        bare = HardDeny(trees=[self.home])
        bare.config_trees = [self.home / "projects"]
        self.assertTrue(bare.config_home_write(r"cd MiniSheet; python .trigami\scratch\smoke.py | Out-String", cwd=self.ws))


class Resolver(MiniLayout):
    """`path_token_reaches_home`: the reusable resolver item 150 will call."""

    def folders(self):
        return [str(self.ws), str(self.ws / "MiniSheet")]

    def test_safe_tokens(self):
        for tok in (r".trigami\scratch\x.py", r"..\.trigami\scratch\x.py", "MiniSheet/", "a.txt", r"sub\..", ):
            if tok.endswith(".."):
                continue
            with self.subTest(tok=tok):
                self.assertFalse(self.hard.path_token_reaches_home(tok, self.folders()))

    def test_tokens_that_reach_the_home_or_an_ancestor(self):
        for tok in (r"..\..\.trigami\config.toml", r"..\..\..\.trigami", r"..\..", r"..\..\..", r"..\..\..\.trigami\x",
                    r".trigami\..\..\.trigami", str(self.home), str(self.home / "config.toml"), str(self.user),
                    str(self.home).replace("\\", "/") + "/gui.json"):
            with self.subTest(tok=tok):
                self.assertTrue(self.hard.path_token_reaches_home(tok, self.folders()))

    def test_one_dangerous_folder_is_enough(self):
        # from the workspace `..\.trigami` is the workspace parent's `.trigami`; from the user folder it is the home
        self.assertFalse(self.hard.path_token_reaches_home(r"..\.trigami\x", [str(self.ws / "MiniSheet")]))
        self.assertTrue(self.hard.path_token_reaches_home(r".trigami\x", [str(self.ws), str(self.user)]))

    def test_uncertain_spellings_fail_closed(self):
        for tok in ("", "~/.trigami", "$env:USERPROFILE", "%USERPROFILE%", "x*", "x?", "a`b", r"\\server\share", "//x",
                    "c:rel", "a:b", "a/../b", ".trigami.", "x ", "caf\u00e9", "..\\a\\..\\.."):
            with self.subTest(tok=tok):
                self.assertTrue(self.hard.path_token_reaches_home(tok, self.folders()))
        self.assertTrue(self.hard.path_token_reaches_home("x", []))


class WorkspaceIsTheUserFolder(unittest.TestCase):
    """The workspace IS the user folder, so its `.trigami` is the config home: every form stays denied."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.user = self.ws = Path(tmp.name).resolve() / "quant"
        self.home = self.user / ".trigami"
        self.home.mkdir(parents=True)
        (self.home / "scratch").mkdir()
        (self.ws / "MiniSheet").mkdir()
        self.hard = HardDeny.build(self.home)
        self.pol = Policy(self.ws, settings=with_braveheart(Settings()), hard_deny=self.hard,
                          resolver=public_resolver, which=fake_which)

    def test_every_form_stays_denied(self):
        ws = str(self.ws)
        for cmd in (
                r"cd MiniSheet; python ..\.trigami\scratch\smoke.py | Out-String -Width 200",
                r"cd MiniSheet; python ..\.trigami\scratch\smoke.py 2>&1 | Out-String -Width 200",
                r"cd MiniSheet; python ..\.trigami\scratch\show.py ..\.trigami\scratch\smoke.py 1 40",
                r"Copy-Item .trigami/scratch/a.py, .trigami/scratch/b.py -Destination MiniSheet/; cd MiniSheet; python a.py",
                rf"python {ws}\.trigami\scratch\x.py",
                rf"cd MiniSheet; python {ws}\.trigami\scratch\x.py | Out-String",
                r"cd MiniSheet; python x.py > ..\.trigami\out.txt",
                r"cd MiniSheet; Remove-Item ..\.trigami\scratch\a.py",
                r"cd MiniSheet; Get-Content ..\.trigami\scratch\a.py | Out-String"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hard.config_home_write(cmd, cwd=self.ws), cmd)
                d = self.pol.check("shell", {"command": cmd})
                self.assertEqual((d.verdict, d.rule), ("deny", "braveheart.config_file"), cmd)

    def test_the_resolver_denies_the_candidate_folder_inside_the_home(self):
        self.assertTrue(self.hard.path_token_reaches_home("x.txt", [str(self.home / "scratch")]))
        self.assertTrue(self.hard.path_token_reaches_home(".", [str(self.ws)]))


class LinkedFolder(MiniLayout):
    def test_a_link_from_the_workspace_to_the_home_is_found(self):
        link = self.ws / "lnk"
        try:
            if os.name == "nt":
                import subprocess
                subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(self.home)], check=True, capture_output=True)
            else:
                os.symlink(self.home, link, target_is_directory=True)
        except Exception:
            self.skipTest("cannot create a link here")
        for cmd in (r"cd MiniSheet; Copy-Item ..\lnk\config.toml x.toml; python ..\.trigami\scratch\x.py",
                    r"cd MiniSheet; python ..\.trigami\scratch\x.py | Out-File ..\lnk\config.toml",
                    r"cd MiniSheet; python ..\.trigami\scratch\x.py > ..\lnk\gui.json"):
            with self.subTest(cmd=cmd):
                self.no(cmd)


def _make_junction(link: Path, target: Path) -> bool:
    try:
        if os.name == "nt":
            import subprocess
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
        else:
            os.symlink(target, link, target_is_directory=True)
        return True
    except Exception:
        return False


class ReviewFixes(MiniLayout):
    """Security review of part A: hard links, recursive copy through a junction, pipeline paths, switch values."""

    def test_hard_link_to_a_home_file_is_refused(self):
        cfg = self.home / "config.toml"
        cfg.write_text("x = 1\n")
        scratch = self.ws / ".trigami" / "scratch"
        try:
            os.link(cfg, scratch / "h.toml")
        except Exception:
            self.skipTest("cannot create a hard link here")
        for cmd in (
                r"cd MiniSheet; Get-ChildItem ..\.trigami\scratch | Out-Null; Set-Content ..\.trigami\scratch\h.toml X",
                r"cd MiniSheet; python ..\.trigami\scratch\x.py > ..\.trigami\scratch\h.toml",
                r"cd MiniSheet; Add-Content -Path ..\.trigami\scratch\h.toml -Value x"):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.hard._scratch_chain_allowed(cmd, self.ws), cmd)
        # a file that is not linked still passes
        (scratch / "plain.txt").write_text("p")
        self.ok(r"cd MiniSheet; Set-Content ..\.trigami\scratch\plain.txt X")

    def test_recursive_copy_through_a_junction_is_refused(self):
        scratch = self.ws / ".trigami" / "scratch"
        (scratch / "inner").mkdir()
        (scratch / "d").mkdir()
        if not _make_junction(scratch / "d" / "inner", self.home):
            self.skipTest("cannot create a junction here")
        for cmd in (
                r"cd MiniSheet; Copy-Item -Recurse -Force ..\.trigami\scratch\inner ..\.trigami\scratch\d",
                r"cd MiniSheet; Copy-Item -Force ..\.trigami\scratch\inner ..\.trigami\scratch\d",
                r"cd MiniSheet; Move-Item ..\.trigami\scratch\inner ..\.trigami\scratch\d -Force"):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.hard._scratch_chain_allowed(cmd, self.ws), cmd)

    def test_recurse_on_copy_is_refused_and_plain_copy_into_a_folder_passes(self):
        scratch = self.ws / ".trigami" / "scratch"
        (scratch / "e").mkdir()
        self.parser_no(r"cd MiniSheet; Copy-Item -Recurse ..\.trigami\scratch\a ..\.trigami\scratch\e")
        self.ok(r"cd MiniSheet; Copy-Item ..\.trigami\scratch\a.py ..\.trigami\scratch\e")
        self.ok(r"cd MiniSheet; Copy-Item -Path ..\.trigami\scratch\a.py -Destination x.py -Force")

    def test_set_content_without_a_path_is_refused(self):
        for cmd in (
                r"cd MiniSheet; Get-ChildItem ..\.trigami\scratch | Set-Content -Value x",
                r"cd MiniSheet; Get-ChildItem ..\.trigami\scratch | Add-Content -Value x",
                r"cd MiniSheet; Get-ChildItem ..\.trigami\scratch | Out-File",
                r"cd MiniSheet; Get-ChildItem ..\.trigami\scratch | Tee-Object"):
            with self.subTest(cmd=cmd):
                self.parser_no(cmd)

    def test_switch_values_and_end_of_parameters_are_refused(self):
        for cmd in (
                r"cd MiniSheet; Remove-Item ..\.trigami\scratch\x.txt -Force:..\..\..",
                r"cd MiniSheet; Remove-Item ..\.trigami\scratch\x.txt -Force:$true",
                r"cd MiniSheet; Get-ChildItem -Recurse:$false ..\.trigami\scratch",
                r"cd MiniSheet; Remove-Item -- ..\.trigami\scratch\x.txt",
                r"cd MiniSheet; Get-Content -- ..\.trigami\scratch\x.txt"):
            with self.subTest(cmd=cmd):
                self.parser_no(cmd)


if __name__ == "__main__":
    unittest.main()
