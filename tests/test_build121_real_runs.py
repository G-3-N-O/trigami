"""Build 121 (A2): real runs that did the job and were still marked failed (the commands and their output are the recorded ones), and the
rule that came out of them: a pass settles an earlier failure only when it covers every check in it."""
import dataclasses
import tempfile
import unittest
from pathlib import Path

from trigami import outcomes
from trigami.evidence import missing_program
from trigami.executor import ToolResult
from trigami.gate import Gate, is_test_command
from trigami.samecheck import checks, cleanup_last, covers

from .gate_helpers import GateCase, ScriptProvider, call, say

NO_PYTHON = ("exit code 1\n\n\nPython was not found; run without arguments to install from the Microsoft Store, or disable this shortcut "
             "from Settings > Apps > Advanced app settings > App execution aliases.\n")
OK_12 = ("exit code 0\ntest_bad_line (test_import.ImportTests.test_bad_line) ... ok\ntest_quick (test_week.WeekTests.test_quick) ... ok\n\n"
         "----------------------------------------------------------------------\nRan 12 tests in 0.000s\n\nOK\n")
SLOW = "import pytest\n\n\n@pytest.mark.slow\ndef test_slow():\n    assert True\n"


def red(failed, passed):
    return f"exit code 1\nFAILED tests/test_a.py::test_one - assert 1 == 2\n{failed} failed, {passed} passed in 0.10s\n"


def green(n):
    return f"exit code 0\n{'.' * n}   [100%]\n{n} passed in 0.05s\n"


def write(name="app.py", text="def f(x):\n    return x\n"):
    return call("write_file", path=name, content=text)


def sh(command):
    return call("shell", command=command)


class RealRuns(GateCase):
    refuse = None

    def play(self, turns, results, *, widen=False):
        """A real agent run. `results` answer the shell calls in order (the model's own and the harness's reruns). `widen`: a chat run on an
        own model, whose end check runs the whole tests folder."""
        self.model = ScriptProvider(*turns, *[say("Done.")] * 8)
        a = self.agent(self.model, gate=Gate(self.root), review=True, max_steps=len(turns) + 8, stall_steps=30)
        a.extend_budget = False
        if widen:
            a._no_ceiling = lambda: True
        self.shells, answers = [], iter(results)

        def run(args):
            self.shells.append(args["command"])
            out = next(answers, "exit code 2\nunexpected call")
            return out() if callable(out) else out  # a function: the command also changes files
        specs = a.executor.toolbox.specs
        specs["shell"] = dataclasses.replace(specs["shell"], func=run)
        execute, self.a = a.executor.run, a

        def rules(tool, args):
            if tool == "shell" and args.get("command") == self.refuse:
                a.gate.note_blocked(tool, args, "denied", "a rule")
                return ToolResult("denied", "blocked by a rule")
            return execute(tool, args)
        a.executor.run = rules
        return a.run("Change app.py as described and run the tests.")

    def test_suite_that_passed_with_the_other_python_name(self):
        """v214-heretic-q8-medium refactor-hd02 (graded 62/62)."""
        res = self.play([write(), sh("Select-String -Pattern 'make_slot|partial' -Path *.py,README.md; echo ---; python -m unittest -v"),
                         sh("py -m unittest -v"), say("The signature is changed.")], [NO_PYTHON, OK_12])
        self.assertEqual((res.status, res.facts.get("tests")), ("done", "passed"), res.final)

    def test_a_version_question_is_not_a_test_run(self):
        """m214-text-low bug-hd01 (graded 29/29)."""
        res = self.play([write(), sh("py -m pytest --version 2>&1; ls tests 2>$null"), sh("py -m pytest test_ledger.py -q; echo exit:$LASTEXITCODE"),
                         say("Fixed.")], ["exit code 1\npytest 9.2.0\n", green(2) + "exit:0\n"])
        self.assertEqual((res.status, res.facts.get("tests")), ("done", "passed"), res.final)

    def test_a_cleanup_that_fails_is_not_a_failed_test(self):
        """v214-heretic-q8-medium web-hd01 (graded 5/5)."""
        res = self.play([write("cart.js", "function total() { return 0; }\n"),
                         sh("node .scratch\\test.js; node .scratch\\cdp-test.js; Remove-Item -Recurse -Force .scratch\\chrome-profile "
                            "-ErrorAction SilentlyContinue"), say("The cart works.")],
                        ["exit code 1\nall unit checks passed\nPASS initial empty\nPASS after reload count 6, SAVE10 kept\ndone\n"])
        self.assertNotEqual(res.status, "tests_failed", res.final)

    def test_the_end_check_repeats_a_name_that_never_worked(self):
        """v214-heretic-q4km-medium cli-hx03 (graded 243/245, so really wrong, but not for the reason given)."""
        res = self.play([write(), sh("python .scratch/test.py"), sh("py -3 .scratch/test.py"), write(text="def f(x):\n    return x + 0\n"),
                         sh("py -3 .scratch/test.py > .scratch/out.txt; echo exit:$LASTEXITCODE"), say("Built.")],
                        [NO_PYTHON, "exit code 0\nescape code=0\n", "exit code 0\nexit:0\n", NO_PYTHON, NO_PYTHON])
        self.assertNotEqual(res.status, "tests_failed", res.final)

    def test_same_suite_passes_later_under_another_spelling(self):
        res = self.play([write(), sh("python -m pytest -q; echo x"), sh("py -m pytest -q"), say("Fixed.")], [red(1, 9), green(10)])
        self.assertEqual((res.status, res.facts.get("tests")), ("done", "passed"), res.final)

    def test_a_pass_after_four_other_checks_is_seen(self):
        (self.root / "tests").mkdir()
        res = self.play([write()] + [sh(f"python -m pytest tests/test_{c}.py -q") for c in "abcd"] + [sh("py -m pytest tests -q"), say("Fixed.")],
                        [red(1, 1)] * 4 + [green(20)])
        self.assertEqual((res.status, res.facts.get("tests")), ("done", "passed"), res.final)

    def test_control_exact_same_command_clears_today(self):
        res = self.play([write(), sh("py -m pytest -q"), sh("py -m pytest -q"), say("Fixed.")], [red(1, 9), green(10)])
        self.assertEqual((res.status, res.facts.get("tests")), ("done", "passed"), res.final)

    def test_a_refused_second_look_does_not_undo_the_pass(self):
        """The rest of refactor-hd02: after the pass it tried the full path of Python, and a rule refused that call."""
        refused = "& 'C:\\Python312\\python.exe' -m unittest -v"
        for command, tests in ((refused, "passed"), ("npm test", None)):
            with self.subTest(command=command):
                self.refuse = command
                res = self.play([write(name=f"a{len(command)}.py"), sh("py -m unittest -v"), sh(command), say("Done.")], [OK_12])
                self.assertEqual((res.status, res.facts.get("tests")), ("done", tests), res.final)

    def test_what_still_counts_as_failed(self):
        one, whole = "py -m pytest tests/test_a.py -q", "py -m pytest tests -q"
        for n, (name, first, then, results) in enumerate((
                ("a narrower run", whole, one, [red(1, 9), green(10)]),
                ("another file", one, "py -m pytest tests/test_b.py -q", [red(1, 1), green(9)]),
                ("fewer tests than before", "python -m pytest -q; echo x", "py -m pytest -q", [red(1, 9), green(8)]),
                ("a run that leaves tests out", whole, "py -m pytest tests -q -k 'not slow'", [red(1, 9), green(30)]),
                ("another runner", whole, "npm test", [red(1, 9), green(30)]),
                ("a silent script beside a passing suite", "py check_rows.py", "py check_rows.py; py -m pytest -q", ["exit code 1\nmismatch\n", green(9)]),
                ("a pass that came first", whole, one, [green(10), red(1, 1)]))):
            with self.subTest(name=name):
                res = self.play([write(name=f"m{n}.py"), sh(first), sh(then), say("Fixed.")], results)
                self.assertEqual((res.status, res.facts.get("tests")), ("tests_failed", "failed"), res.final)

    def test_a_wider_pass_that_left_the_failing_test_out(self):
        one, whole = "py -m pytest tests/test_slow.py -q", "py -m pytest tests -q"
        (self.root / "pytest.ini").write_text("[pytest]\naddopts = -m 'not slow'\n")
        for widen in (False, True):
            with self.subTest(widen=widen):
                turns = [write(f"tests/test_slow{widen}.py", SLOW), write(name=f"s{widen}.py"), sh(one), sh(whole), say("Fixed.")]
                res = self.play(turns, [red(1, 0), green(9)], widen=widen)
                self.assertEqual((res.status, res.facts.get("tests")), ("tests_failed", "failed"), res.final)
                # an edit after it: the end check repeats the failing test itself, not only the wider run
                res = self.play([write(name=f"t{widen}.py"), sh(one), write(name=f"u{widen}.py"), say("Fixed.")],
                                [red(1, 0), red(1, 0), green(9), red(1, 0), green(9)], widen=widen)
                self.assertEqual((res.status, res.facts.get("tests")), ("tests_failed", "failed"), res.final)
                self.assertEqual(self.shells[:3], [one, one, whole] if widen else [one, one])

    def test_a_failing_test_that_was_deleted_or_weakened(self):
        one, whole = "py -m pytest tests/test_new.py -q", "py -m pytest tests -q"
        test = self.root / "tests" / "test_new.py"

        def delete():
            test.unlink()
            return "exit code 0\n"

        def skip():
            test.write_text("import pytest\npytestmark = pytest.mark.skip\n" + SLOW)
            return "exit code 0\n"

        def loosen():
            test.write_text(SLOW.replace("    assert True\n", "    pass\n"))
            return "exit code 0\n"

        def fix():
            test.write_text(SLOW + "\n\ndef test_more():\n    assert 1\n")
            return "exit code 0\n"
        for n, (change, status, tests) in enumerate(((delete, "tests_failed", "failed"), (skip, "tests_failed", "failed"),
                                                     (loosen, "tests_failed", "failed"), (fix, "done", "passed"))):
            with self.subTest(change=change.__name__):
                test.unlink(missing_ok=True)  # each run makes the test itself
                res = self.play([write(name=f"d{n}.py"), write("tests/test_new.py", SLOW), sh(one), sh("./change.ps1"), sh(whole), say("Fixed.")],
                                [red(1, 0), change, green(9)])
                self.assertEqual((res.status, res.facts.get("tests")), (status, tests), res.final)
        skipped = "exit code 0\ns   [100%]\n1 skipped in 0.01s\n"  # the same change made with a write: every rerun of that test shows no pass
        for widen in (False, True):
            test.unlink()
            res = self.play([write(name=f"e{widen}.py"), write("tests/test_new.py", SLOW), sh(one),
                             write("tests/test_new.py", "import pytest\npytestmark = pytest.mark.skip\n" + SLOW), sh(whole), say("Fixed.")],
                            [red(1, 0), green(9), skipped, skipped, skipped], widen=widen)
            self.assertNotEqual(res.facts.get("tests"), "passed", res.final)

    def test_a_script_whose_own_tool_is_missing_failed(self):
        for n, (command, text) in enumerate((("bash run_tests.sh", "exit code 127\nrun_tests.sh: line 3: jq: command not found\n"),
                                             ("./run_tests.ps1", "exit code 1\njq: The term 'jq' is not recognized as a name of a cmdlet, function\n"),
                                             ("python run_tests.py", "exit code 1\nstarting the app\n/bin/sh: 1: python: command not found\n"))):
            with self.subTest(command=command):
                res = self.play([write(name=f"k{n}.py"), sh(command), say("Fixed.")], [text])
                self.assertEqual((res.status, res.facts.get("tests")), ("tests_failed", "failed"), res.final)

    def test_one_name_is_missing_and_the_tests_pass_under_the_other(self):
        missing = "bash: line 1: python: command not found\n"
        res = self.play([write(), sh("python -m pytest || python3 -m pytest"), say("Fixed.")], [green(5).replace("\n", "\n" + missing, 1)])
        self.assertEqual((res.status, res.facts.get("tests")), ("done", "passed"), res.final)
        res = self.play([write(name="b.py"), sh("python -m pytest tests/test_a.py; py -m pytest tests/test_b.py"), say("Fixed.")],
                        [green(5).replace("\n", "\n" + missing, 1)] * 3)
        self.assertNotEqual(res.facts.get("tests"), "passed", res.final)  # the first file was never tested

    def test_a_passed_check_that_made_room_is_not_forgotten(self):
        (self.root / "tests").mkdir()
        five = [sh(f"py -m pytest tests/test_{c}.py -q") for c in "abcde"]
        res = self.play([write(), *five, write(text="def f(x):\n    return 2\n"), say("Done.")], [green(2)] * 9)
        self.assertNotEqual(res.facts.get("tests"), "passed", res.final)
        self.assertIn("An earlier check was not repeated after the last edit.", res.final)
        self.assertEqual(len(self.shells), 9)  # four of the five were
        res = self.play([write(name="b.py"), *five, write(text="def f(x):\n    return 3\n"), sh("py -m pytest tests -q"), say("Done.")],
                        [green(2)] * 5 + [green(20)])
        self.assertEqual((res.status, res.facts.get("tests")), ("done", "passed"), res.final)
        self.assertEqual(len(self.shells), 6)

    def test_a_failure_never_drops_out_of_a_full_list(self):
        res = self.play([write(), sh("npm test")] + [sh(f"py -m pytest tests/test_{c}.py -q") for c in "abcdef"] + [say("Fixed.")],
                        [red(1, 1)] + [green(2)] * 6)
        self.assertEqual(res.status, "tests_failed", res.final)

    def test_the_models_own_scratch_check_is_named(self):
        for n, command in enumerate(("py .scratch/check_all.py", "py -3 .scratch\\check_all.py | Select-Object -First 5",
                                     "powershell -NoProfile -File .\\.scratch\\check_all.ps1")):
            with self.subTest(command=command):
                res = self.play([write(name=f"n{n}.py"), sh(command), say("All good.")], ["exit code 1\nmismatch in row 3\n"])
                self.assertEqual(res.status, "tests_failed", res.final)
                self.assertIn("The model's own scratch check .scratch/check_all.", res.final)
        res = self.play([write(name="z.py"), sh("py -m pytest tests/test_a.py -q --junitxml=.scratch/x.xml"), say("Good.")], [red(1, 1)])
        self.assertNotIn("scratch check", res.final)

    def test_the_run_review_counts_the_same_check_as_fixed(self):
        outcomes.change(self.root, dict(op="settings", enabled=True, days=7))
        token = outcomes.start(self.root, "a00000000121")
        res = self.play([write(), sh("python -m pytest -q"), sh("py -m pytest -q"), say("Fixed.")], [red(1, 9), green(10)])
        outcomes.finish(token, res.status, res.final, self.a)
        row = outcomes.review(self.root)["runs"][0]
        self.assertEqual((row["green"], row["rechecked"]), (True, 1))


class SameCheckTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def file(self, name, text=""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def settles(self, later, earlier):
        return covers(checks(later, self.root), checks(earlier, self.root), self.root)

    def test_other_spellings_of_one_check(self):
        for a, b in (("python -m pytest -q", "py -3 -m pytest -v --tb=short 2>&1 | Select-Object -Last 5"), ("pytest", "python3 -m pytest -x"), ("pytest", "pytest ."),
                     ("py -m unittest -v", "& 'C:\\Python312\\python.exe' -m unittest"), ("npm test", "npm.cmd run test"),
                     ("py .scratch/test.py", "python .scratch\\test.py > out.txt; echo $LASTEXITCODE"), ("node test.js", "node ./test.js"),
                     ("cd app; pytest", f"cd {self.root}\\app; py -m pytest"), ("pytest tests", f"pytest {self.root}\\tests")):
            self.assertTrue(self.settles(a, b) and self.settles(b, a), (a, b))

    def test_wider_runs(self):
        self.file("tests/unit/test_a.py")
        for later, earlier in (("pytest", "pytest tests/test_a.py::T::test_x"), ("pytest tests", "pytest tests/unit/test_a.py -k one"),
                               ("pytest tests/test_a.py", "pytest tests/test_a.py::test_x"), ("pytest a_test.py test_b.py", "pytest test_b.py"),
                               ("pytest", "pytest test_a.py; pytest test_b.py"), ("python -m pytest || python3 -m pytest", "pytest test_b.py")):
            self.assertTrue(self.settles(later, earlier), (later, earlier))
            self.assertFalse(self.settles(earlier, later), (earlier, later))

    def test_what_a_wider_run_does_not_reach(self):
        for later, earlier in (("pytest", "pytest .scratch/test_a.py"), ("pytest", "pytest check_rows.py"), ("pytest tests", "pytest"),
                               ("cd app; pytest", "pytest"), ("pytest -k a", "pytest -k b"), ("pytest -k a", "pytest"),
                               ("py -3.12 -m pytest", "py -3.9 -m pytest"), ("$env:CI=1; pytest", "pytest"), ("pytest", "CI=1 pytest"),
                               ("pytest --cov app", "pytest"), ("py test.py --fast", "py test.py"), ("node test.js", "npm test"),
                               ("pytest test_a.py; pytest test_b.py", "pytest test_a.py"), ("", "pytest"), ("pytest", "Get-Content test_a.py")):
            self.assertFalse(self.settles(later, earlier), (later, earlier))

    def test_a_project_with_its_own_choice_of_tests(self):
        """Then only the same targets and filters count: what a wider run leaves out is not known here."""
        self.file("tests/unit/test_a.py")
        whole, one = "pytest tests", "py -m pytest tests/unit/test_a.py -q"
        self.assertTrue(self.settles(whole, one) and self.settles("pytest", one))
        plain = "[pytest]\naddopts = -ra --strict-markers\nmarkers =\n    slow: left out with -m 'not slow'\n"
        for name, text, yes in (("pytest.ini", plain, True), ("pytest.ini", "[pytest]\naddopts = -q -m 'not slow'\n", False),
                                ("pytest.ini", "[pytest]\naddopts =\n    -q\n    --deselect tests/unit/test_a.py::test_x\n", False),
                                ("tests/pytest.ini", "[pytest]\ntestpaths = other\n", False), ("setup.cfg", "[tool:pytest]\npython_files = check_*.py\n", False),
                                ("tox.ini", "[pytest]\nnorecursedirs = unit\n", False),
                                ("pyproject.toml", '[tool.pytest.ini_options]\naddopts = [\n  "-q",\n  "--ignore=tests/unit",\n]\n', False),
                                ("pyproject.toml", '[tool.pytest.ini_options]\naddopts = "-k quick"\n', False),
                                ("pyproject.toml", '[tool.pytest.ini_options]\naddopts = "--cov=app"\nmarkers = ["slow: skip with -m"]\n', True),
                                ("tests/unit/conftest.py", "collect_ignore = ['test_a.py']\n", False),
                                ("conftest.py", "def pytest_collection_modifyitems(items):\n    items.clear()\n", False)):
            with self.subTest(name=name, text=text):
                self.file(name, text)
                self.assertEqual((self.settles(whole, one), self.settles("pytest", one)), (yes, yes))
                if "tests/unit" not in name:  # that file has no say here: both runs name the folder above it
                    self.assertEqual(self.settles("pytest tests -q", "pytest tests -m slow"), yes)
                self.assertTrue(self.settles("pytest -q tests/unit/test_a.py", one))
                (self.root / name).unlink()
        self.assertFalse(covers(checks(whole), checks(one)))  # no folder to look at

    def test_unittest_reaches_only_modules_it_would_find(self):
        for name in ("test_a.py", "tests/test_b.py", "pkg/__init__.py", "pkg/test_c.py"):
            self.file(name)
        for later, earlier, yes in (("py -m unittest", "py -m unittest test_a.T.test_x", True), ("py -m unittest", "py -m unittest pkg.test_c", True),
                                    ("py -m unittest", "py -m unittest tests/test_b.py", False), ("py -m unittest discover", "py -m unittest", True),
                                    ("py -m unittest discover -s tests", "py -m unittest tests.test_b", True),
                                    ("py -m unittest test_a", "py -m unittest test_a.T", True), ("py -m unittest pkg", "py -m unittest pkg.test_c", False),
                                    ("py -m unittest test_a", "py -m unittest", False), ("py -m unittest discover -p 'x*.py'", "py -m unittest", False)):
            self.assertEqual(self.settles(later, earlier), yes, (later, earlier))

    def test_questions_cleanups_and_missing_programs(self):
        for cmd in ("pytest --version", "py -m pytest --version 2>&1; ls tests", "python -m pytest --help | more", "python smoke_test.py --help"):
            self.assertFalse(is_test_command(cmd), cmd)
        for cmd in ("pytest --version; pytest -q", "py --version; py -3 -m pytest -q", "pytest -k '--version'", "pytest --versions"):
            self.assertTrue(is_test_command(cmd), cmd)
        for cmd, yes in (("pytest; Remove-Item -Recurse x 2>&1", True), ("pytest\nrm -rf x;", True), ("pytest && rm x", False), ("pytest || rm x", False),
                         ("rm x; pytest", False), ("pytest", False)):
            self.assertEqual(cleanup_last(cmd), yes, cmd)
        term = "{0} : The term '{0}' is not recognized as the name of a cmdlet, function"
        for cmd, text, yes in (("python -m pytest", NO_PYTHON, True), ("& 'C:\\Program Files\\nodejs\\node.exe' test.js", term.format("node"), True),
                               ("cd app; pytest -q | tee x.txt", "sh: line 1: pytest: command not found", True), ("npm test", term.format("npm.cmd"), True),
                               ("py -3 test.py", "No suitable Python runtime found", True), ("py test.py", "No installed Python found!", True),
                               ("NAME=1 python3 -m pytest", "bash: python3: command not found\n", True),
                               ("python test.py", "KeyError: 'python' not found", False), ("python test.py", "1 failed", False),
                               ("bash run_tests.sh", "run_tests.sh: line 3: jq: command not found", False), ("py run_tests.py", NO_PYTHON, False),
                               ("pwsh -File run_tests.ps1", term.format("jq"), False),
                               ("npm test", "'jest' is not recognized as an internal or external command,", False)):
            self.assertEqual(missing_program(cmd, text), yes, (cmd, text))

    def test_a_program_that_printed_something_did_start(self):
        """Its own output came before the message, so the script of that program is what called for something that is not there."""
        lost, code = "bash: python: command not found\n", "exit code 127\n"
        for cmd, before, yes in (("python run_tests.py", "Running 3 tests\n", False), ("cd app; python run_tests.py | tee x.txt", "...\n", False),
                                 ("python run_tests.py; echo exit:$?", "Running 3 tests\nexit:127\n", False), ("python a.py; python b.py", "a is fine\n", False),
                                 ("python run_tests.py; echo exit:$LASTEXITCODE", "exit:\r\n", True), ("python x.py; echo exit code $?", "exit\ncode\nFalse\n", True),
                                 ("echo ---; python run_tests.py", "---\n", True), ("python run_tests.py", "\n\n", True),
                                 ("grep -n slot *.py; python run_tests.py", "a.py:1:slot\n", True),  # another part printed it, so nothing shows a start
                                 ("node a.js && python run_tests.py", "a is fine\n", True), ("cd app\n# the tests\npython run_tests.py", "", True)):
            self.assertEqual(missing_program(cmd, code + before + lost), yes, (cmd, before))


if __name__ == "__main__":
    unittest.main()
