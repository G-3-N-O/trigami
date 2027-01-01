"""Quoted text that is only compared or printed is not read as a path (Windows PowerShell).

`-eq "mean: 2.67`nmedian: 3.00"` was refused: the colon read as a hidden data stream (file.txt:stream) and PowerShell's
line break as a path built with quotes. The scan now breaks its own copy of such a text at those characters. Everything
here that stays a question was one before."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from trigami.guard import IS_WINDOWS, RW, HardDeny, PathGuard, RootSet, _plain_marks
from trigami.policy import CONFIRM, Policy

PRACTICE = ('if (((& python stats.py 4 1 3) -join "`n") -eq "mean: 2.67`nmedian: 3.00") { exit 0 } else { exit 1 }')


@unittest.skipUnless(IS_WINDOWS, "PowerShell's quoting and NTFS data streams")
class QuotedTextTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.home = base / "cfg"
        self.root = base / "project"
        self.outside = base / "outside"
        for folder in (self.home, self.outside, self.root / "data" / "inner", self.root / "sub",
                       self.root / ".git" / "hooks", self.root / ".trigami"):
            folder.mkdir(parents=True)
        for name in ("notes.txt", "stats.py", "atroot"):
            (self.root / name).write_text("x", encoding="utf-8")
        self.guard = PathGuard(RootSet([(self.root, RW)]), self.root, HardDeny.build(self.home))

    def passes(self, *commands: str):
        for cmd in commands:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.guard.scan_shell(cmd), "")

    def asks(self, *commands: str):
        for cmd in commands:
            with self.subTest(cmd=cmd):
                self.assertNotEqual(self.guard.scan_shell(cmd), "")

    # ---- what now passes --------------------------------------------------------------------------------------------

    def test_the_practice_jobs_check_is_no_longer_a_locked_question(self):
        self.passes(PRACTICE)
        decision = Policy(self.root).check("shell", {"command": PRACTICE})
        self.assertNotEqual(decision.rule, "locked.shell_path")
        self.assertFalse(decision.locked)

    def test_labels_and_line_breaks_in_compared_text(self):
        self.passes(
            "if (((& python stats.py 4 1 3)[0]) -eq 'mean: 2.67') { exit 0 } else { exit 1 }",
            'if ((python stats.py 1) -eq "2.67`n3.00`r`n4`t5") { exit 0 } else { exit 1 }',
            'if ((python stats.py 1) -ceq "median(x): 1`n") { exit 0 }',
            'if ($out -notmatch "total+rest: 3") { exit 1 }',
            'if ($result -ne "status: ok") { exit 1 }',
            '$count -like "count_2: *"',
            'if ($out.Contains("mean: 2.67")) { exit 0 }',
            "$out.StartsWith('median: ')",
            'if ((python stats.py) -eq "mean:\n2.67") { exit 0 }',
            'if ((python stats.py) -eq "mean:`r`n2.67") { exit 0 }',
        )

    def test_labels_and_line_breaks_in_printed_text_and_commit_messages(self):
        self.passes(
            'Write-Output "mean: 2"',
            "Write-Host 'Result: ok' -ForegroundColor Green",
            'echo "done: 3"',
            'Write-Host "`nDone. tests: ok"',
            'python stats.py; Write-Warning "exit: 1"',
            'python stats.py\nWrite-Host "done: 1" -NoNewline -ForegroundColor Red',
            'if (1) { exit 0 }; Write-Output "mean: 2"; exit 0',
            'git commit -m "fix: some text"',
            'git add -A; git commit -am "feat(stats): median"',
            'git commit --message "docs: notes"',
        )

    # ---- a text that could name a file stays judged as before -----------------------------------------------------

    def test_a_stream_on_an_existing_or_a_new_file_stays_a_question(self):
        self.asks(
            'Set-Content "notes.txt: x" y', "Set-Content notes.txt:x y", 'Set-Content "notes.txt:x" y',
            'Set-Content "atroot: x" y', 'Set-Content "fresh: x" y', 'Set-Content "fresh.txt: x" y',
            'Set-Content "fresh:x" y', "Set-Content fresh:x y", "Get-Content a.txt:b",
            'Add-Content -Path "fresh: x" -Value 1', 'New-Item -Path "fresh: x"',
            'echo hi > "fresh: x"', 'Write-Output hi >> "fresh: x"',
            '[IO.File]::WriteAllText("fresh: x", "y")',
            '$p = "fresh: x"; Set-Content $p 1',
            'Set-Content (Write-Output "fresh: x") 1',
            'Write-Output "fresh: x" | ForEach-Object { Set-Content $_ 1 }',
            'python stats.py -eq "fresh: x"',
            'Get-ChildItem "HKCU: x\\..\\Software"',
            'Rename-Item $old -ne "fresh: x"', 'ren (Get-Item a) -ne "fresh: x"',
            '& { Write-Output "fresh: x" } | ForEach-Object { Set-Content $_ 1 }',
        )

    def test_printed_text_that_the_command_could_catch_stays_a_question(self):
        self.asks(
            '& { echo "fresh: x"; } | ForEach-Object { Set-Content $_ 1 }',
            '$p = if (1) { echo "fresh: x" }; Set-Content $p 1',
            'Set-Content $(1; echo "fresh: x") 1',
            'Set-Content @(1; echo "fresh: x")[1] 1',
            '$p =\necho "fresh: x"; Set-Content $p 1',
            '$p =\r\n\r\nWrite-Output "fresh: x"; Set-Content $p 1',
            'Write-Output "fresh: x" -OutVariable p; Set-Content $p 1',
            'Write-Output "fresh: x" -ov p; Set-Content $p 1',
            'Write-Host "fresh: x" 6>&1',
            'try { throw "fresh: x" } catch { Set-Content "$_" 1 }',
            'throw "fresh: x"',
            'Write-Error "fresh: x"; Set-Content $Error[0] 1',
            'if (1) { Write-Output "mean: 2" }',  # inside a block: it may be piped on or kept
            'echo "mean: 2" > out.txt',
        )

    def test_a_label_that_names_something_on_disk_stays_a_question(self):
        self.asks(
            'Write-Output "data: 1"', 'Write-Output "atroot: 1"', 'Write-Output "DATA: 1"',
            'Write-Output "see atroot: 1"',  # the word after the last space names a file
            'cd data; Write-Output "inner: 1"',
            'cd data; Write-Output "atroot: 1"',  # the project folder is looked at too
        )
        (self.root / "two words").write_text("x", encoding="utf-8")
        self.asks('Write-Output "two words: 1"')

    def test_labels_that_are_not_plain(self):
        self.asks(
            'Write-Output "notes.txt: 1"', 'Write-Output "C: 1"', 'Write-Output "a\\b: 1"', 'Write-Output "a/b: 1"',
            'Write-Output "mean:2"', 'Write-Output "$x: 1"', "Write-Output 'notes:`n'", "Write-Output 'mean:`r2'",
            "Get-Content 'a`nb'", 'Get-Content "se`cret"', 'Write-Output "a``nb"',
            "python stats.py; echo exit:$LASTEXITCODE",
            'Get-Content ("..\\outside\\sec" + "ret.txt")',
        )

    def test_a_path_next_to_a_label_is_judged_by_itself(self):
        self.asks(
            'Write-Output "mean: 2"; Get-Content ..\\outside\\secret.txt',
            'Write-Output "mean: 2"; Get-Content a.txt:b',
            'Write-Output "see: ..\\outside\\secret.txt"',
            'Write-Output "see:`n..\\outside\\secret.txt"',
            'Get-Content "x`n..\\outside\\secret.txt"',
            f'Write-Output "see: {self.outside}\\secret.txt"',
            f'Write-Output "see: {self.home}\\config.toml"',
            'Write-Output "see: ~\\secret.txt"',
        )

    def test_a_label_changes_nothing_about_the_path_after_it(self):
        paths = (".git\\config", ".git\\hooks\\pre-commit", ".trigami\\settings.toml", "models.toml", "..\\outside\\x",
                 f"{self.home}\\config.toml", str(Path(__file__).resolve().parents[1] / "trigami" / "guard.py"),
                 "C:\\Program Files\\x\\y.txt", "\\Windows\\win.ini")
        for path in paths:
            with self.subTest(path=path):
                plain = self.guard.scan_shell(f'Write-Output "see {path}"')
                labelled = self.guard.scan_shell(f'Write-Output "see: {path}"')
                self.assertEqual(bool(plain), bool(labelled), (plain, labelled))
                self.asks(f'Set-Content "see: {path}" x')

    def test_unc_and_device_paths_in_the_same_text(self):
        for path in ("\\\\192.0.2.1\\share\\x", "\\\\.\\PhysicalDrive0", "\\\\?\\C:\\x", "//192.0.2.1/share/x"):
            self.asks(f'Write-Output "see: {path}"', f'Write-Output "a: 1`n{path}"', f'$o -eq "a: 1 {path}"',
                      f'Write-Output "a: 1"; Get-Content {path}')

    def test_a_junction_after_a_label_is_followed(self):
        import _winapi
        link = self.root / "link"
        _winapi.CreateJunction(str(self.outside), str(link))
        self.addCleanup(link.rmdir)
        self.asks('Write-Output "mean: link\\file"', '$o -eq "mean: link\\file"')

    def test_nested_and_unclosed_quotes(self):
        self.asks(
            'Write-Output "a: b', "Write-Output 'mean: 2", 'Write-Output "mean: 2" "', "Write-Output \"a: 'b: c'\"",
            'Write-Output "x: $(Get-Content "a: b")"', 'Write-Output "x: $(1)"', "Write-Output 'x: $(1)'",
            'Write-Output "${a}: b"', "Write-Output \u201cmean: 2\u201d", 'Write-Output "mean: 2" # it\'s',
            'Write-Output `"mean: 2', 'cmd --% "mean: 2"',
        )
        self.passes("Write-Output 'mean: \"2\"'", 'Write-Output "say ""x"" mean: 2"')

    def test_here_strings_are_left_as_they_were(self):
        self.asks('Write-Output @"\nthe mean: 2\n"@', "Write-Output @'\nthe mean: 2\n'@")

    def test_text_that_is_code_is_left_as_it_was(self):
        self.asks(
            'cmd /c "echo mean: 2"', "powershell -Command 'Write-Output \"fresh: x\"'",
            'powershell -Command Set-Content $p -eq "fresh: x"', 'pwsh -c "$a -eq \'fresh: x\'"',
            'bash -c "echo fresh: x"', '$x -eq "fresh: x"; iex $x', 'Write-Output "fresh: x" ; Invoke-Expression $y',
            'Invoke-Command { $a -eq "fresh: x" }', 'Start-Process tool -ArgumentList "a: b"',
            '[scriptblock]::Create("fresh: x")', 'python -c "pass"; Write-Output "mean: 2"',
            'node -e "x" $a -eq "fresh: x"', 'New-PSDrive -Name q -PSProvider FileSystem -Root .; echo "q: x"',
        )

    def test_a_folder_change_earlier_in_the_command(self):
        self.passes('cd data; Write-Output "mean: 2"', 'Set-Location data; $o -eq "mean: 2`n"')
        self.asks(
            'cd data | Out-Null; Write-Output "mean: 2"',  # the folder is no longer known
            'cd ..; Write-Output "mean: 2"',
            'Write-Output "a;`ncd sub"; Get-Content ..\\x.txt',  # the break must not turn text into a folder change
            'cd data; Write-Output "mean: 2"; Get-Content ..\\..\\outside\\x.txt',
        )

    def test_a_label_does_not_open_a_folder_change_written_inside_a_text(self):
        self.asks(
            'Write-Output "done: 1;cd sub"; Get-Content ..\\outside\\x.txt',
            'git commit -m "fix: 1;cd sub"; Get-Content ..\\x.txt',
            'Write-Output "done: 1;`rCD sub"; Write-Output "a;Set-Location sub"; Get-Content ..\\x.txt',
            'Write-Output "x: y;"cd sub; Get-Content ..\\x.txt',  # the word right after the text
            'Write-Output "done: 1;\npushd sub"; Get-Content ..\\x.txt',
            'Write-Output "done: 1;popd"',
        )
        for word in ("cd", "chdir", "sl", "Set-Location", "pushd", "Push-Location", "popd", "Pop-Location"):
            self.asks(f"Write-Output 'mean: 2; {word} sub'")

    def test_a_stray_bracket_hides_no_open_one(self):
        self.asks(
            '$p = $(echo a]; echo "fresh: x";); Set-Content (Join-Path . $p[1]) 1',
            'echo a]; Get-ChildItem $(1; echo "HKCU: x\\..\\Software";)[1]',
            '$p = $(echo a}; echo "fresh: x";); Set-Content $p 1',
            '$p = @{q = echo a); echo "fresh: x"}; Set-Content $p.q 1',
            'echo a); $(1; echo "fresh: x")',
            'echo a[; echo "fresh: x"',
        )
        self.passes('$r[0]; Write-Output "mean: 2"', '[int]$n = 1; Write-Output "mean: 2"')

    def test_a_command_that_can_keep_or_rename_a_text_is_left_as_it_was(self):
        for part in ("function f { }", "filter f { }", "class A { }", "Set-Alias q Get-Item", "New-Alias q Get-Item",
                     "sal q gi", "nal q gi", "si alias:q gi", "Add-Member -InputObject $o -Name n -Value 1", "$args",
                     "$script:Args", "$Matches", "$PSDefaultParameterValues",
                     "Set-Variable PSDefaultParameterValues @{}"):
            self.asks(f'{part}; Write-Output "mean: 2"')
        self.passes('Get-ChildItem -Filter *.py; Write-Output "mean: 2"')
        for part in ("Get-Variable matches", "(gv matches).Value", "gi variable:matches", "Get-Variable -Name Matches -ValueOnly"):
            self.asks(f'{part}; Write-Output "mean: 2"')
        self.passes('Select-String -AllMatches -Path notes.txt x; Write-Output "mean: 2"')

    def test_interpreter_code_is_still_seen_behind_flags(self):
        for part in ("python -c x", "py -3.12 -I -c x", "node --eval x", "& 'C:\\t\\python.exe' -u -c x", "run.py -c x"):
            self.asks(f'{part}; Write-Output "mean: 2"')
        self.passes('python stats.py --count 1; Write-Output "mean: 2"')

    # ---- cost -------------------------------------------------------------------------------------------------------

    def test_a_very_long_command_is_judged_as_written(self):
        self.passes('Write-Output "mean: 2"' + " " * 32_000)
        self.asks('Write-Output "mean: 2"' + " " * 33_000)

    def test_a_run_of_interpreter_flags_costs_no_square(self):
        command = "py" + " -a.py" * 5300 + ' "x"'
        start = time.perf_counter()
        _plain_marks(command)
        self.assertLess(time.perf_counter() - start, 0.6)  # the one pattern took 1.6 s here

    def test_the_whole_scan_grows_with_the_text(self):
        def seconds(labels: int) -> float:
            command = 'Write-Output "' + "ab: 1 " * labels + '"'
            start = time.perf_counter()
            self.assertEqual(self.guard.scan_shell(command), "")
            return time.perf_counter() - start

        small, large = seconds(500), seconds(4000)
        self.assertLess(large, small * 24 + 2.0)  # eight times the labels; a quadratic scan would be 64 times

    def test_finding_the_places_stays_linear(self):
        def seconds(command: str) -> float:
            start = time.perf_counter()
            _plain_marks(command)
            return time.perf_counter() - start

        shapes = ('Write-Output "' + "ab: " * 8000 + '"',
                  'Write-Output "' + "a " * 8000 + ": x" + ":" * 16000 + '"',
                  'echo "ab: b"; ' * 2300,
                  "echo" + " " * 32000 + '"ab: b"',
                  '$a -eq "x" ' + "python -a " * 3200,
                  '"' * 32000)
        for number, command in enumerate(shapes):
            with self.subTest(shape=number):
                self.assertLessEqual(len(command), 32_767)  # longer ones are not looked at
                self.assertLess(seconds(command), 5.0)


if __name__ == "__main__":
    unittest.main()
