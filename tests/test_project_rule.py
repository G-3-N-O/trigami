"""The Safe-project rule (build 35, from build 34's worker middle ground): the project's own tests and Python files run
without approval in every session while the OS sandbox is on; everything else keeps its prompt."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from trigami.executor import Executor
from trigami.tools import Toolbox
from trigami.projectrule import is_project_command

from .test_build33_policy import PolicyBase

B = chr(92)


class RecognizerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "proj"
        (self.root / "tests").mkdir(parents=True)
        (self.root / "calc.py").write_text("print(1)", encoding="utf-8")
        (self.root / "tests" / "test_calc.py").write_text("", encoding="utf-8")
        (self.root / ".python").mkdir()
        (self.root / ".python" / "python.exe").write_text("", encoding="utf-8")

    def ok(self, cmd):
        return is_project_command(cmd, self.root)

    def test_the_projects_own_tests_and_files_are_recognized(self):
        for cmd in ("python calc.py", "python calc.py 2+3", "python -u calc.py", "py calc.py", "python3 tests/test_calc.py",
                    f"python tests{B}test_calc.py", "python -m unittest", "python -m unittest discover -s tests -v",
                    "python -m unittest tests.test_calc", "python -m pytest", "python -m pytest -q tests",
                    "python -m pytest tests/test_calc.py::test_add", "pytest -q", "pytest tests/test_calc.py",
                    "python.exe -m unittest -v", f".python{B}python.exe -m unittest", ".python/python.exe calc.py"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.ok(cmd))

    def test_inline_code_other_modules_and_missing_files_are_refused(self):
        for cmd in ('python -c "print(1)"', "python -c print(1)", "python -m pip install requests", "python -m http.server",
                    "python -m venv x", "python -munittest", "python missing.py", "python calc.txt", "python",
                    "python -m", "node calc.py", "pytest -p evilplugin", "python -m pytest -c other.ini",
                    "pytest --rootdir=..", "pytest --basetemp=../x", "python -W error calc.py", "ruby calc.py", ""):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.ok(cmd))

    def test_the_shapes_seen_in_the_calculator_run(self):
        (self.root / "calc_app").mkdir()
        (self.root / "calc_app" / "calc.py").write_text("", encoding="utf-8")
        (self.root / "calc_app" / "test_calc.py").write_text("", encoding="utf-8")
        for cmd in ("cd calc_app; python -m unittest", "cd calc_app; python -m unittest discover -v", "Set-Location calc_app; python calc.py 2+3",
                    "cd calc_app; python -m unittest test_calc", "python calc_app/calc.py '2 + 3 * 4' \"(4 - 1) / 2\" -5 7/2 -3.5",
                    "python --version", "py --version", "cd tests; python -m pytest -q", "cd calc_app && python -m unittest",
                    "cd calc_app; cd ..; python -m unittest", "cd calc_app", "python -m unittest 2>&1",
                    "cd calc_app; python -m unittest -v 2>&1 | Select-Object -Last 40", "python calc.py && python -m unittest",
                    "& .python/python.exe -m unittest", f"& '.python{B}python.exe' calc.py", "python -m calc_app.calc 2+3"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.ok(cmd))
        for cmd in ("cd ..; python calc.py", "cd calc_app; cd ../..; python -m unittest",
                    "cd calc_app; python -c 1", "cd calc_app &&", "& calc_app/calc.py", "cd calc_app; python ../../calc.py", "cd calc_app; python -m unittest ../../x",
                    "cd nowhere; python -m unittest", "cd C:/Windows; python -m unittest", "cd calc_app; dir; python -m unittest",
                    "python calc_app/calc.py (1+2)*3", "python calc_app/calc.py $x", "python calc_app/calc.py '$x'",
                    "python calc_app/calc.py '..%sother.py'" % B, "python calc_app/calc.py 'a' 'b", "python calc_app/calc.py 'a'b",
                    "python 'calc_app/calc.py'", "python calc_app/calc.py `whoami`", "python --version --help"):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.ok(cmd))

    def test_review_round_two(self):
        (self.root / "calc_app").mkdir(exist_ok=True)
        (self.root / "calc_app" / "calc.py").write_text("", encoding="utf-8")
        for cmd in ("python calc.py\x0bdir", "python calc.py\x0cdir", "python calc.py\xa0dir", "python calc.py\u2028dir",
                    "python calc.py\x7f", "python calc.py caf\xe9", "python calc.py\x09dir", "python calc.py a,../../x",
                    "python calc.py @PSHOME", "python calc.py ' ../../x'", "python -m runpy http.server", "python -m os",
                    "cd tests; dir",
                    "python calc.py 'x/../../y'", "python calc.py 'data/../../secret'", "python calc.py '../up'",
                    "python calc.py 'C:/x'", "python calc.py '/etc'", "python -m unittest tests.os.abort"):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.ok(cmd))
        (self.root / "tests" / "__init__.py").write_text("", encoding="utf-8")
        for cmd in ("python calc.py '7 / 2'", "python calc.py 'a/b'", "python -m unittest tests.test_calc",
                    "python -m unittest tests.test_calc.TestCalc.test_add", "python -m unittest tests"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.ok(cmd))

    def test_pytest_and_unittest_take_only_listed_flags_and_project_names(self):
        for cmd in ("python -m pytest -pfoo", "python -m pytest -p foo", "python -m pytest -ocache_dir=x", "python -m pytest -o addopts=-pfoo",
                    "python -m pytest -cother.ini", "python -m pytest --root=x", "python -m pytest --cov-report=xml:D:/x/out.xml",
                    "python -m pytest tests/test_calc.py:stream", "python -m pytest --basetemp=tests", "python -m pytest -W error",
                    "python -m pytest --pyargs os", "python -m pytest --junitxml=out.xml", "python -m unittest os.getcwd",
                    "python -m unittest antigravity", "python -m unittest discover -s tests -p", "python -m unittest -x",
                    "python -m unittest discover -t ..", "python -m pytest -k",
                    "python -m pytest D:tests", "python -m pytest D:../x", "python -m unittest tests.test_calc extra.module"):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.ok(cmd))
        for cmd in ("python -m pytest -q -x --tb=short", "python -m pytest -k add", "python -m pytest -vv --maxfail=3 tests",
                    "python -m unittest -v -b tests.test_calc", "python -m unittest discover -s tests -p test_*.py",
                    "python -m unittest calc", "python -m unittest tests/test_calc.py"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.ok(cmd))

    def test_paths_outside_the_project_are_refused(self):
        outside = self.root.parent / "other.py"
        outside.write_text("", encoding="utf-8")
        for cmd in (f"python ..{B}other.py", "python ../other.py", f"python {outside}", f"python C:{B}Windows{B}x.py",
                    "python -m unittest discover -s ..", "python -m pytest ../other.py", "python calc.py ../other.py",
                    f"python calc.py C:{B}Users{B}x{B}secret.txt", "python ~/x.py", "python /etc/passwd", "python calc.py %USERPROFILE%",
                    f"python {B}{B}host{B}share{B}x.py", f"{outside.parent}{B}python.exe calc.py", f"python.exe ..{B}python.exe"):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.ok(cmd))

    def test_shell_syntax_is_refused(self):
        for cmd in ("python calc.py | more", "python calc.py > out.txt", "python calc.py < in.txt", "python calc.py && dir",
                    "python calc.py & dir", "python calc.py; dir", "python calc.py `dir`", "python calc.py $(dir)",
                    "python calc.py $env:X", 'python "calc.py"', "python 'calc.py'", "python calc.py\ndir",
                    "cd .. ; python calc.py", "X=1 python calc.py", "python -m unittest && rm x", "python " + "a" * 700):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.ok(cmd))

    def test_a_symlink_or_junction_out_of_the_project_is_refused(self):
        outside = self.root.parent / "out"
        outside.mkdir()
        (outside / "evil.py").write_text("", encoding="utf-8")
        link = self.root / "lnk"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("cannot create a symlink here")
        self.assertFalse(self.ok("python lnk/evil.py"))


class PipeAndDeleteTests(unittest.TestCase):
    """Build 36: plain text piped into the project's own program, and deleting a file the task made."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "proj"
        (self.root / "calc_app").mkdir(parents=True)
        (self.root / "calc.py").write_text("", encoding="utf-8")
        (self.root / "calc_app" / "calc.py").write_text("", encoding="utf-8")
        (self.root / ".python").mkdir()
        (self.root / ".python" / "python.exe").write_text("", encoding="utf-8")
        for name in ("scratch.txt", "mine.py", "theirs.txt", "calc_app/out.txt", "sitecustomize.py"):
            (self.root / name).write_text("x", encoding="utf-8")
        (self.root / ".vscode").mkdir()
        (self.root / ".vscode" / "tasks.json").write_text("{}", encoding="utf-8")
        self.mine = {self.root / n for n in ("scratch.txt", "mine.py", "calc_app/out.txt", "sitecustomize.py", ".vscode/tasks.json")}

    def ok(self, cmd, own=True):
        own_file = (lambda p: Path(p).resolve() in self.mine) if own else None
        return is_project_command(cmd, self.root, own_file=own_file)

    def test_literal_text_piped_into_the_projects_program(self):
        for cmd in ('echo "3 * (1+2)" | python calc.py', "echo 2+2 | python calc.py",
                    'echo "1 + 2" 3*4 | python calc.py', 'Write-Output "7 / 2" | python calc.py',
                    f'cd calc_app; "3 * (1+2)" | ..{B}.python{B}python.exe calc.py',
                    f'"1+1" | & ".python{B}python.exe" calc.py', '"1+1" | python calc.py 2>&1',
                    '"1+1" | python calc.py | Select-Object -First 5', '"1" | python -m calc_app.calc',
                    "echo 2+2|python calc.py") + (("'2+2' | python calc.py",) if os.name == "nt" else ()):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.ok(cmd))

    def test_pipes_from_anything_but_plain_text_are_refused(self):
        for cmd in ("Get-Content exprs.txt | python calc.py", "type exprs.txt | python calc.py", "cat exprs.txt | python calc.py",
                    "(Get-Content x) | python calc.py", "$x | python calc.py", "echo @x | python calc.py", "echo $x | python calc.py",
                    'echo "$x" | python calc.py', 'echo "$(whoami)" | python calc.py', "echo `whoami` | python calc.py",
                    "calc | python calc.py", "notepad | python calc.py", "echo -InputObject x | python calc.py",
                    '"1" | "2" | python calc.py', '"1" || python calc.py', '"1" | python calc.py | python calc.py',
                    '"1" | python -c "print(1)"', '"1" | python ../other.py', '"1" | powershell -c dir', '"1" | iex',
                    '"1" | python calc.py > out.txt', '"1" 2>&1 | python calc.py', '| python calc.py', '"1" |',
                    'echo 1 | python missing.py', "'a' 'b' | python calc.py", '"1" | Out-File x.txt',
                    "python calc.py | python calc.py", "dir | python calc.py", '"1" | & calc.py'):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.ok(cmd))

    def test_a_file_the_task_made_may_be_deleted(self):
        for cmd in ("Remove-Item scratch.txt", "del scratch.txt", "rm scratch.txt", "erase mine.py", "ri scratch.txt",
                    "Remove-Item -Path scratch.txt", "Remove-Item -LiteralPath 'scratch.txt' -Force", "rm -f scratch.txt",
                    f"Remove-Item calc_app{B}out.txt", "cd calc_app; del out.txt", "python calc.py; Remove-Item scratch.txt",
                    "Remove-Item scratch.txt 2>&1"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.ok(cmd))

    def test_other_deletes_are_refused(self):
        outside = self.root.parent / "outside.txt"
        outside.write_text("x", encoding="utf-8")
        self.mine.add(outside.resolve())
        for cmd in ("Remove-Item theirs.txt", "del theirs.txt", "Remove-Item *.txt", "Remove-Item scratch.*", "Remove-Item scr?tch.txt",
                    "Remove-Item calc_app", "Remove-Item -Recurse calc_app", "rm -r calc_app", "rm -rf scratch.txt",
                    "Remove-Item scratch.txt mine.py", "Remove-Item ../outside.txt", f"Remove-Item {outside}", "del ..\\outside.txt",
                    "Remove-Item missing.txt", "Remove-Item sitecustomize.py", f"Remove-Item .vscode{B}tasks.json",
                    "Remove-Item -Path", "Remove-Item scratch.txt -Confirm:$false", "Remove-Item $env:TEMP", "Remove-Item",
                    "Remove-Item '..\\outside.txt'", "Remove-Item scratch.txt -Filter x", "Clear-Content scratch.txt",
                    "& Remove-Item scratch.txt", "Remove-Item '.'"):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.ok(cmd))
        self.assertFalse(self.ok("Remove-Item scratch.txt", own=False), "without the task's own-file record a delete asks")

    def test_a_link_is_never_deleted_by_the_rule(self):
        link = self.root / "lnk.txt"
        try:
            link.symlink_to(self.root / "scratch.txt")
        except (OSError, NotImplementedError):
            self.skipTest("cannot create a symlink here")
        self.mine.add(link)
        self.assertFalse(self.ok("Remove-Item lnk.txt"))


class BuildToolTests(unittest.TestCase):
    """Build 36: the project's own .NET and npm builds and tests."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "proj"
        (self.root / "App").mkdir(parents=True)
        (self.root / "App" / "App.csproj").write_text("<Project/>", encoding="utf-8")
        (self.root / "App.sln").write_text("", encoding="utf-8")
        (self.root / "notes.txt").write_text("", encoding="utf-8")

    def ok(self, cmd):
        return is_project_command(cmd, self.root)

    def test_allowed(self):
        for cmd in ("dotnet build", "dotnet test", "dotnet build App", f"dotnet build App{B}App.csproj", "dotnet build App.sln -c Release",
                    "dotnet test --no-restore --nologo -v q", "dotnet test --no-build", "dotnet.exe build --configuration Debug",
                    "cd App; dotnet build", "npm test", "npm run build", "npm run test", "npm.cmd test", "npm test 2>&1",
                    "dotnet build && dotnet test"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.ok(cmd))

    def test_refused(self):
        for cmd in ("dotnet restore", "dotnet run", "dotnet add package X", "dotnet tool install x", "dotnet new console",
                    "dotnet build ..", "dotnet build ../other.csproj", "dotnet build notes.txt", "dotnet build -c Weird",
                    "dotnet build /p:Foo=bar", "dotnet build -p:X=1", "dotnet build --source http://x", "dotnet build --no-build",
                    "dotnet build App App.sln", "dotnet build -o C:/out", "npm install", "npm i", "npm run evil", "npm test -- x",
                    "npx jest", "npm ci", "npm run build --prefix ..", "& npm test", "dotnet msbuild", "dotnet build 'App'"):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.ok(cmd))


class ProjectRuleExecutorTests(PolicyBase):
    blocked = True

    def test_without_a_working_network_block_the_card_comes_back(self):
        (self.ws / "calc.py").write_text("print('hi')", encoding="utf-8")
        self.blocked = False
        asked = []
        res = self.make(asked).run("shell", {"command": "python calc.py"})
        self.assertEqual((res.status, len(asked)), ("declined", 1))

    def make(self, asked, settings=None):
        pol = self.policy(settings)
        pol.network_blocked = lambda: self.blocked
        return Executor(pol, Toolbox(self.ws, guard=pol.guard), confirm=lambda n, a, r: asked.append(r) or False)

    def test_project_commands_run_without_a_card_in_any_session(self):
        (self.ws / "calc.py").write_text("print('hi')", encoding="utf-8")
        asked = []
        ex = self.make(asked)
        d = ex.policy.check("shell", {"command": "python calc.py"})
        self.assertEqual((d.verdict, d.rule, d.auto_allowed), ("allow", "shell.project_rule", True))
        self.assertEqual(ex.run("shell", {"command": "python calc.py"}).status, "ok")
        self.assertEqual(asked, [])

    def test_with_the_sandbox_off_the_card_comes_back(self):
        from dataclasses import replace
        from trigami.config import Settings
        (self.ws / "calc.py").write_text("print('hi')", encoding="utf-8")
        asked = []
        res = self.make(asked, replace(Settings(), sandbox="off")).run("shell", {"command": "python calc.py"})
        self.assertEqual((res.status, len(asked)), ("declined", 1))

    def test_everything_else_still_asks(self):
        asked = []
        ex = self.make(asked)
        for cmd in ('python -c "print(1)"', "python -m pip list", f"python ..{B}x.py", "powershell -c dir",
                    "python -m http.server", "curl https://example.com", "python calc.py > out.txt"):
            res = ex.run("shell", {"command": cmd})
            self.assertIn(res.status, ("declined", "denied"), cmd)

    def test_chains_of_allowed_parts(self):
        (self.ws / "sub").mkdir()
        (self.ws / "sub" / "t.py").write_text("print(1)", encoding="utf-8")
        ex = self.make([])
        for cmd in ("cd sub; python t.py", "cd sub && python t.py 2>&1", "dir; python sub/t.py", "cd sub"):
            with self.subTest(cmd=cmd):
                self.assertEqual(ex.policy.check("shell", {"command": cmd}).verdict, "allow")
        for cmd in ("cd sub; dir", "cd sub; python t.py; curl x", "python sub/t.py | Out-File x.txt", "cd sub; python t.py & dir"):
            with self.subTest(cmd=cmd):
                self.assertNotEqual(ex.policy.check("shell", {"command": cmd}).verdict, "allow")

    def test_locked_and_denied_rules_win(self):
        (self.ws / "calc.py").write_text("print('hi')", encoding="utf-8")
        ex = self.make([])
        self.assertEqual(ex.run("shell", {"command": "rm -rf " + "/"}).status, "denied")
        # a path argument outside the roots keeps the locked path-guard prompt (the rule is never reached)
        d = ex.policy.check("shell", {"command": "python calc.py ../outside.txt"})
        self.assertTrue(d.locked)

    def test_a_task_may_rewrite_a_file_it_created_but_not_one_that_was_already_there(self):
        (self.ws / "old.py").write_text("print(0)", encoding="utf-8")
        asked = []
        ex = self.make(asked)
        self.assertEqual(ex.run("write_file", {"path": "new.py", "content": "print(1)"}).status, "ok")
        self.assertEqual(ex.run("write_file", {"path": "new.py", "content": "print(2)"}).status, "ok")
        self.assertEqual(asked, [], "its own new file needs no approval to fix")
        ex.run("read_file", {"path": "old.py"})
        res = ex.run("write_file", {"path": "old.py", "content": "print(9)"})
        self.assertEqual((res.status, len(asked)), ("declined", 1), "a file that was already there still asks")
        # a file the task created, replaced by something else, then read, is foreign
        ex.run("write_file", {"path": "mine.py", "content": "print(1)"})
        (self.ws / "mine.py").write_text("print('foreign')", encoding="utf-8")
        ex.run("read_file", {"path": "mine.py"})
        before = len(asked)
        res = ex.run("write_file", {"path": "mine.py", "content": "print(2)"})
        self.assertEqual((res.status, len(asked)), ("declined", before + 1))

    def test_a_later_run_of_the_same_job_may_fix_files_an_earlier_run_made(self):
        asked = []
        first = self.make(asked)
        first.run("write_file", {"path": "notes.py", "content": "print(1)"})
        carried = first.toolbox.created_files()
        later = self.make(asked)
        later.run("read_file", {"path": "notes.py"})
        res = later.run("write_file", {"path": "notes.py", "content": "print(2)"})
        self.assertEqual((res.status, len(asked)), ("declined", 1), "without the carry it is someone else's file")
        later = self.make(asked)
        later.toolbox.adopt_created(carried)
        res = later.run("write_file", {"path": "notes.py", "content": "print(3)"})
        self.assertEqual((res.status, len(asked)), ("ok", 1))
        self.assertEqual((self.ws / "notes.py").read_text(encoding="utf-8"), "print(3)")
        (self.ws / "notes.py").write_text("changed by hand", encoding="utf-8")
        again = self.make(asked)
        again.toolbox.adopt_created(later.toolbox.created_files())
        again.run("read_file", {"path": "notes.py"})
        res = again.run("write_file", {"path": "notes.py", "content": "print(4)"})
        self.assertEqual((res.status, len(asked)), ("declined", 2), "a file changed since the job's last write asks again")

    def test_the_calculator_refusals_of_build_35_now_pass_the_policy(self):
        (self.ws / "calc_app").mkdir()
        (self.ws / "calc_app" / "calc.py").write_text("print('hi')", encoding="utf-8")
        (self.ws / ".python").mkdir()
        (self.ws / ".python" / "python.exe").write_text("", encoding="utf-8")
        ex = self.make([])
        for cmd in (f'cd calc_app; "3 * (1+2)" | ..{B}.python{B}python.exe calc.py', "echo 2+2 | python calc_app/calc.py"):
            with self.subTest(cmd=cmd):
                d = ex.policy.check("shell", {"command": cmd})
                self.assertEqual((d.verdict, d.rule), ("allow", "shell.project_rule"))
        self.assertNotEqual(ex.policy.check("shell", {"command": "Get-Content x.txt | python calc_app/calc.py"}).verdict, "allow")
        # a scratch file the task wrote may be deleted; one that was already there still asks
        (self.ws / "theirs.txt").write_text("x", encoding="utf-8")
        self.assertEqual(ex.run("write_file", {"path": "scratch.txt", "content": "1+1"}).status, "ok")
        for cmd in ("Remove-Item scratch.txt", "del scratch.txt"):
            d = ex.policy.check("shell", {"command": cmd})
            self.assertEqual((d.verdict, d.rule), ("allow", "shell.project_rule"), cmd)
        for cmd in ("Remove-Item theirs.txt", "del theirs.txt", "Remove-Item -Recurse scratch.txt"):
            self.assertNotEqual(ex.policy.check("shell", {"command": cmd}).verdict, "allow", cmd)

    def test_quoted_sums_for_the_projects_program_pass_the_path_guard(self):
        (self.ws / "calc.py").write_text("print('hi')", encoding="utf-8")
        (self.ws / ".python").mkdir()
        (self.ws / ".python" / "python.exe").write_text("", encoding="utf-8")
        ex = self.make([])
        for cmd in (f'.python{B}python.exe calc.py "1+2*3" "(4-1)/2" "-7" "1/0" "1+"', 'python calc.py "10 / 4"'):
            with self.subTest(cmd=cmd):
                d = ex.policy.check("shell", {"command": cmd})
                self.assertEqual((d.verdict, d.rule), ("allow", "shell.project_rule"))
        for cmd in ('python calc.py " /0"', 'python calc.py "/1"', 'python calc.py "../.."', 'python calc.py "1/../../x"'):
            with self.subTest(cmd=cmd):
                self.assertNotEqual(ex.policy.check("shell", {"command": cmd}).verdict, "allow")

    def test_a_file_made_by_a_no_click_run_counts_as_the_tasks_own(self):
        ex = self.make([])
        tb = ex.toolbox
        (self.ws / "made.txt").write_text("x", encoding="utf-8")
        self.assertFalse(tb.is_task_file(self.ws / "made.txt"))
        tb._run_made.add(tb._seen_key((self.ws / "made.txt").resolve()))
        self.assertTrue(tb.is_task_file(self.ws / "made.txt"))
        self.assertEqual(ex.policy.check("shell", {"command": "del made.txt"}).verdict, "allow")

    def test_the_executor_marks_only_no_click_shell_runs_as_guarded(self):
        from trigami.executor import GUARDED_RULES
        self.assertEqual(GUARDED_RULES, frozenset({"shell.project_rule", "job.acceptance", "team.check"}))
        (self.ws / "calc.py").write_text("print('hi')", encoding="utf-8")
        seen = []
        ex = self.make([])
        orig = ex.toolbox.shell
        from dataclasses import replace as _r
        ex.toolbox.specs["shell"] = _r(ex.toolbox.specs["shell"], func=lambda a: seen.append(ex.toolbox.shell_guarded) or orig(a))
        ex.run("shell", {"command": "python calc.py"})
        self.assertEqual(seen, [True])
        approver = self.make([])
        approver.confirm = lambda n, a, r: True
        approver.toolbox.specs["shell"] = _r(approver.toolbox.specs["shell"], func=lambda a: seen.append(approver.toolbox.shell_guarded) or "ok")
        approver.run("shell", {"command": "python -c 1"})
        self.assertEqual(seen, [True, False], "a command the person approved is not guarded")

    def test_ask_mode_still_asks(self):
        from dataclasses import replace
        from trigami.config import Settings
        (self.ws / "calc.py").write_text("print('hi')", encoding="utf-8")
        asked = []
        self.make(asked, replace(Settings(), shell="ask")).run("shell", {"command": "python calc.py"})
        self.assertEqual(len(asked), 1)


if __name__ == "__main__":
    unittest.main()
