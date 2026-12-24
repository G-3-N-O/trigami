"""Build 121 (2.2.0, A3): fresh eyes. The same model reads the finished work with a clean context and may give one small test; Trigami runs it.

Scripted models only. The reader's test runs in a real Python of its own, so what counts as a failed assertion is judged on real output.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import fresheyes, run_tuning
from trigami.fresheyes import CHANGED, FOLDER, KEPT, LANGUAGES, NOT_PUT_BACK, PUT_BACK, STILL_FAILS, SYSTEM, asserted, enabled_in, parse
from trigami.tools import Toolbox

from . import test_greenrun as green
from .gate_helpers import call, say
from .test_greenrun import APP, GAP, PASS, TASK, GreenCase, test, write

HARD = TASK + "\n- Add a function grand_total(rows) too."  # the tests never mention it: one sign of a harder job
WRONG = APP.replace("round(", "(").replace(", 2)", ")")  # never rounds
FILE = "fresh_eyes_check.py"
PYTHON = LANGUAGES["python"].program
UNTESTED = (write(), call("shell", command="python total.py"), say("Done."))  # it ran the program and no test


def finding(code, language="python", requirement="It must round the result to 2 decimals."):
    return f"REQUIREMENT: {requirement}\n\n```{language}\n{code}\n```"


ROUNDS = finding("from total import total\n\nassert total([1, 2.555]) in (3.55, 3.56), total([1, 2.555])")


def run_file(root):
    """What the shell tool says after really running the reader's test."""
    env = {**os.environ, "PYTHONPATH": str(root), "PYTHONDONTWRITEBYTECODE": "1"}
    out = subprocess.run([sys.executable, FILE], cwd=root / FOLDER, env=env, capture_output=True, text=True, timeout=60)
    return f"exit code {out.returncode}\n{out.stdout}{out.stderr}"


class Reader(green.Model):
    """The run's model, which is also the fresh reader: that one is told apart by its instructions."""

    def __init__(self, script, checks, steps, readings):
        super().__init__(script, checks, steps)
        self.readings, self.read = list(readings), []

    def chat(self, messages, tools, **kw):
        if str(messages[0].get("content")).startswith("You look at finished work for the first time"):
            self.kinds.append("fresh")
            self.read.append(([dict(m) for m in messages], tools))
            reply = self.readings.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return say(reply) if isinstance(reply, str) else reply
        return super().chat(messages, tools, **kw)


class FreshCase(GreenCase):
    def fresh(self, script, *readings, on=True, task=HARD, results=None, **kw):
        make = lambda s, c, st: Reader(s, c, st, readings)  # noqa: E731
        with mock.patch.object(green, "Model", make), mock.patch.object(fresheyes, "enabled_in", lambda home: on and home is not None):
            res = self.play(script, task=task, results=results, **kw)
        rows = [r for r in self.audit_rows() if r["tool"] == "fresh_eyes"]
        self.assertEqual(len(rows), 1 if on else 0, "one audit line per run, none when it is off")
        self.fresh_row = {**rows[0]["args"], "reason": rows[0]["reason"]} if rows else {}
        self.assertFalse((self.root / FOLDER).exists())
        return res


class FindingTests(FreshCase):
    def test_a_failing_test_goes_back_once_and_runs_once_more(self):
        res = self.fresh([write(content=WRONG), test(), say("Done."), write(), test(), say("Fixed the rounding.")],
                         ROUNDS, results=[PASS, run_file, PASS, run_file])
        self.assertEqual((res.status, res.final), ("done", "Fixed the rounding."))
        self.assertEqual(self.checks_made(), ["fresh"])
        self.assertEqual([c for c in self.shells if "fresh_eyes" in c], [f"cd .scratch/fresh_eyes; {PYTHON} {FILE}"] * 2)
        sent = self.model.main[3][0][-1]["content"]
        for part in ("It must round the result to 2 decimals.", "assert total([1, 2.555])", "AssertionError: 3.55"):
            self.assertIn(part, sent)
        row = self.fresh_row
        self.assertEqual((row["state"], row["outcome"], row["test_failed"], row["second_run"], row["changed_after"]),
                         ("run", "sent back", True, "passes", 1))
        self.assertIsInstance(row["seconds"], (int, float))

    def test_the_model_may_say_the_test_asks_for_too_much_and_nothing_loops(self):
        res = self.fresh([write(content=WRONG), test(), say("Done."), say("The request does not ask for that test.")],
                         ROUNDS, results=[PASS, run_file, run_file])
        self.assertEqual(res.status, "done")
        self.assertEqual(res.final, "The request does not ask for that test.\n\n" + STILL_FAILS + "It must round the result to 2 decimals.")
        self.assertEqual(self.checks_made(), ["fresh"])
        self.assertEqual((self.fresh_row["second_run"], self.fresh_row["changed_after"]), ("fails", 0))

    def test_the_reader_sees_only_the_request_and_the_changed_files(self):
        self.fresh([write(), test(), say("I am quite sure this is done.")], "NOTHING FOUND")
        [(messages, tools)] = self.model.read
        self.assertEqual(([m["role"] for m in messages], tools), (["system", "user"], None))
        self.assertIn(HARD, messages[1]["content"])
        self.assertIn(APP, messages[1]["content"])
        self.assertNotIn("quite sure", messages[1]["content"])
        self.assertNotIn("3 passed", messages[1]["content"])

    def test_the_test_is_not_the_runs_own_check(self):
        """It fails twice here, and still neither the gate nor the end of the run takes it for a test of the project."""
        res = self.fresh([write(content=WRONG), test(), say("Done."), say("Not asked for.")], ROUNDS, results=[PASS, run_file, run_file])
        self.assertEqual(res.status, "done")
        self.assertEqual([r["command"] for r in self.a.gate.shells], [green.RUN])
        self.assertIsNotNone(self.a.executor.on_result)

    def test_it_uses_the_python_of_the_runs_own_tests(self):
        for used, called in ((r".venv\Scripts\python.exe", r"../../.venv\Scripts\python.exe"), ("./env/bin/python", "../.././env/bin/python"),
                             (r"C:\Python312\python.exe", r"C:\Python312\python.exe"), ("/usr/bin/python3", "/usr/bin/python3"), ("py -3.12", "py -3.12")):
            with self.subTest(used):
                self.fresh([write(), call("shell", command=f"{used} -m pytest -q"), say("Done.")], ROUNDS, results=[PASS, run_file])
                self.assertEqual(self.shells[-1], f"cd {FOLDER}; {called} {FILE}")

    def test_an_error_of_the_projects_own_code_counts_when_the_test_turns_it_into_an_assertion(self):
        code = "from total import total\n\ntry:\n    total(['1', 2])\nexcept TypeError as e:\n    raise AssertionError('total() broke on text') from e"
        self.fresh([write(content=WRONG), test(), say("Done."), say("Not asked for.")], finding(code), results=[PASS, run_file, run_file])
        self.assertEqual((self.fresh_row["outcome"], self.fresh_row["second_run"]), ("sent back", "fails"))

    def test_the_scratch_folder_is_left_as_it_was(self):
        self.fresh([write(), test(), say("Done.")], ROUNDS, results=[PASS, run_file])
        self.assertFalse((self.root / ".scratch").exists())
        (self.root / ".scratch").mkdir()
        (self.root / ".scratch/notes.txt").write_text("mine")
        self.fresh([write(), test(), say("Done.")], ROUNDS, results=[PASS, run_file])
        self.assertEqual([p.name for p in (self.root / ".scratch").iterdir()], ["notes.txt"])


class NoFindingTests(FreshCase):
    def assert_accepted(self, outcome, *readings, **kw):
        res = self.fresh([write(content=WRONG), test(), say("Done.")], *readings, **kw)
        self.assertEqual((res.status, res.final, self.checks_made()), ("done", "Done.", ["fresh"]))
        self.assertEqual((self.fresh_row["outcome"], self.fresh_row["test_failed"]), (outcome, False))

    def test_only_a_failed_assertion_counts(self):
        for name, code in {"import": "from totals import total\nassert total([1]) == 2", "syntax": "assert total([1) == 2",
                           "setup": "from total import total\nassert total(1, 2) == 2", "exit": "import sys\nsys.exit(3)"}.items():
            with self.subTest(name):
                self.assert_accepted("the test broke for another reason than its assertion", finding(code), results=[PASS, run_file])

    def test_a_setup_error_turned_into_an_assertion_does_not_count(self):
        """The four that were sent back on correct code: a missing package, a wrong module name, a wrong call, a missing data file."""
        caught = "try:\n    {}\nexcept Exception as e:\n    assert False, f'broke: {{e}}'"
        for name, line in {"package": "import no_such_package", "module": "from totals import total", "call": "from total import total; total(1, 2)",
                           "file": "open('rows.csv')"}.items():
            with self.subTest(name):
                self.assert_accepted("the test broke for another reason than its assertion", finding(caught.format(line)), results=[PASS, run_file])
        self.assertIn("Never turn another error into a failed assertion", SYSTEM)

    def test_a_test_that_passes(self):
        self.assert_accepted("the test passed", finding("from total import total\nassert total([]) == 0"), results=[PASS, run_file])

    def test_nothing_found_and_words_that_are_neither(self):
        self.assert_accepted("nothing found", "NOTHING FOUND")
        self.assert_accepted("no clear answer", "The rounding looks off to me.")
        self.assert_accepted("no clear answer", finding("package main", "go"))

    def test_a_test_that_policy_or_the_person_refuses(self):
        self.assert_accepted("the test did not run", ROUNDS, refuse=(lambda n, args: n == "shell" and "fresh_eyes" in args["command"], "declined"))


class NoAnswerTests(FreshCase):
    """The checks the reader stands in for run as if it had not been asked."""

    def assert_the_others_ran(self, reason, reading):
        for script, results, check in (([write(), test(), say("Done.")], [PASS], "short"),
                                       ([*UNTESTED, say("Done.")], ["exit code 0\nok"], "old")):  # no passing test: the finish check itself
            self.fresh(list(script), on=False, results=results)
            usual = self.checks_made()
            self.assertIn(check, usual)
            res = self.fresh(list(script), reading, results=results)
            self.assertEqual((res.status, self.checks_made()), ("done", ["fresh", *usual]))
            self.assertEqual((self.fresh_row["state"], self.fresh_row["reason"]), ("skipped", reason))

    def test_no_answer(self):
        self.assert_the_others_ran("the reader gave no answer", "")

    def test_a_call_that_fails(self):
        self.assert_the_others_ran("the reader gave no answer", RuntimeError("the engine went away"))

    def test_a_reader_that_breaks_never_stops_the_run(self):
        with mock.patch.object(fresheyes, "parse", side_effect=RuntimeError("no")):
            self.assert_the_others_ran("the check failed", ROUNDS)

    def test_the_reader_is_not_asked_again_after_the_other_check_sent_work_back(self):
        res = self.fresh([write(content=WRONG), test(), say("Done."), write(), test(), say("Now it rounds.")], "", checks=[GAP], results=[PASS, PASS])
        self.assertEqual((res.final, self.checks_made().count("fresh")), ("Now it rounds.", 1))

    def test_what_was_set_for_the_reader_is_set_back(self):
        self.fresh([write(), test(), say("Done.")], "NOTHING FOUND")
        for before in (False, True):
            self.a.goldfish_done, self.a.base["finish_checked"], self.a._fresh.took, self.a._fresh._goldfish = True, True, True, before
            self.a._fresh._hand_over("the reader gave no answer")
            self.assertEqual((self.a.goldfish_done, "finish_checked" in self.a.base, self.a._fresh.took), (before, False, False))


SAVES = """import json, os

HERE = os.path.dirname(os.path.abspath(__file__))


def total(xs):
    return sum(xs)


def save(rows, folder=""):
    with open(os.path.join(folder, "rows.json"), "w") as f:
        json.dump(rows, f)


def save_here(rows):
    save(rows, HERE)
    os.remove(os.path.join(HERE, "data", "old.txt"))
    os.makedirs(os.path.join(HERE, "out", "today"))
    save(rows, os.path.join(HERE, "out", "today"))
"""


class ProjectFilesTests(FreshCase):
    """The person's files are after the test what they were before it."""

    def setUp(self):
        super().setUp()
        (self.root / "data").mkdir()
        (self.root / "empty").mkdir()
        self.kept = {"rows.json": b'["the person\'s rows"]\r\n', "data/old.txt": b"old", "data/same.txt": b"same"}
        for rel, data in self.kept.items():
            (self.root / rel).write_bytes(data)
            os.utime(self.root / rel, ns=(10**18, 10**18))

    def assert_kept(self, others=None):
        """`others`: the versions found after the test, each to be read from the one kept folder. Without any there is no such folder."""
        for rel, data in self.kept.items():
            self.assertEqual(((self.root / rel).read_bytes(), (self.root / rel).stat().st_mtime_ns), (data, 10**18), rel)
        self.assertEqual({p.name for p in self.root.iterdir()} - {".trigami"},
                         {"a.txt", "data", "empty", "rows.json", "tests", "total.py", *([".scratch"] if others else [])})
        return self.found(others) if others else ""

    def found(self, others):
        [place] = (self.root / KEPT).iterdir()
        self.assertEqual({p.relative_to(place).as_posix(): p.read_bytes() for p in place.rglob("*") if p.is_file()}, others)
        self.assertEqual((self.root / ".scratch/.gitignore").read_text(), "*\n")  # a copy of a private file never gets into git
        return f"{KEPT}/{place.name}/"

    def said(self, place, files):
        return f"{PUT_BACK} (the other versions are kept in {place}): {files}."

    def test_a_relative_path_of_the_project_lands_in_the_tests_own_folder(self):
        code = "from total import save, total\nsave([1])\nassert open('rows.json').read() == '[1]'\nassert total([1, 2.555]) == 3.56"
        self.fresh([write(content=SAVES), test(), say("Done."), say("Not asked for.")], finding(code), results=[PASS, run_file, run_file])
        self.assertEqual((self.fresh_row["outcome"], self.fresh_row["second_run"]), ("sent back", "fails"))
        self.assert_kept()

    def test_a_path_from_the_projects_own_folder_is_put_back_and_the_test_is_not_used(self):
        code = "from total import save_here\nsave_here([1])\nassert False, 'a real failure'"
        res = self.fresh([write(content=SAVES), test(), say("Done.")], finding(code), results=[PASS, run_file])
        self.assertEqual((res.status, self.checks_made()), ("done", ["fresh"]))
        self.assertEqual((self.fresh_row["outcome"], self.fresh_row["test_failed"]), (CHANGED, False))
        place = self.assert_kept({"rows.json": b"[1]", "out/today/rows.json": b"[1]"})
        self.assertEqual(res.final, "Done.\n\n" + self.said(place, "data/old.txt (was deleted), out/today/rows.json (new, removed), rows.json"))

    def person_saves(self, root):
        """What the person's editor does while the reader's test runs: a file is saved, another one is new."""
        (root / "rows.json").write_bytes(b"an hour of work")
        (root / "data/notes.txt").write_bytes(b"new notes")
        return run_file(root)

    def test_what_the_person_saved_meanwhile_can_be_read_from_the_kept_folder(self):
        res = self.fresh([write(content=WRONG), test(), say("Done.")], ROUNDS, results=[PASS, self.person_saves])
        self.assertEqual(self.fresh_row["outcome"], CHANGED)
        place = self.assert_kept({"rows.json": b"an hour of work", "data/notes.txt": b"new notes"})
        self.assertEqual(res.final, "Done.\n\n" + self.said(place, "data/notes.txt (new, removed), rows.json"))
        self.fresh([write(), test(), say("Done.")], ROUNDS, results=[PASS, run_file])  # a later run
        self.found({"rows.json": b"an hour of work", "data/notes.txt": b"new notes"})

    def test_without_a_copy_the_file_stays_as_it_is_and_the_test_is_dropped(self):
        real = shutil.copy2

        def writes_on(source, target, **kw):
            real(source, target, **kw)
            Path(source).write_bytes(Path(source).read_bytes() + b", and more")  # the editor is not done
        for copy, more in ((mock.Mock(side_effect=OSError("disk full")), b""), (writes_on, b", and more")):
            with self.subTest(more=more), mock.patch.object(fresheyes.shutil, "copy2", copy):
                res = self.fresh([write(content=WRONG), test(), say("Done.")], ROUNDS, results=[PASS, self.person_saves])
                self.assertEqual((self.root / "rows.json").read_bytes(), b"an hour of work" + more)
                self.assertEqual((self.root / "data/notes.txt").read_bytes(), b"new notes" + more)
                self.assertEqual((res.final, self.fresh_row["outcome"]), ("Done.\n\n" + NOT_PUT_BACK + "data/notes.txt, rows.json.", CHANGED))
                self.assertFalse((self.root / ".scratch").exists())
                (self.root / "data/notes.txt").unlink()
                (self.root / "rows.json").write_bytes(self.kept["rows.json"])

    def test_a_file_that_cannot_be_written_keeps_the_version_that_was_found(self):
        with mock.patch.object(fresheyes.os, "replace", side_effect=PermissionError("open in an editor")):
            kept = fresheyes.Kept(self.root)
            (self.root / "rows.json").write_bytes(b"an hour of work")
            self.assertTrue(kept.put_back())
        self.assertEqual((self.root / "rows.json").read_bytes(), b"an hour of work")
        self.assertEqual((kept.back, kept.left), ([], ["rows.json"]))
        self.assertEqual(sorted(p.name for p in self.root.iterdir() if "tmp" in p.name), [])

    def test_the_second_run_is_watched_too(self):
        def saves(root):
            (root / "rows.json").write_text("[]")
            return run_file(root)
        with mock.patch.object(fresheyes.time, "strftime", return_value="20261224-020000"):  # both runs in one second: two folders
            res = self.fresh([write(content=WRONG), test(), say("Done."), say("Not asked for.")], ROUNDS, results=[PASS, run_file, saves])
            place = self.assert_kept({"rows.json": b"[]"})
            self.assertEqual((res.final, self.fresh_row["second_run"]), ("Not asked for.\n\n" + self.said(place, "rows.json"), CHANGED))
            self.fresh([write(content=WRONG), test(), say("Done.")], ROUNDS, results=[PASS, saves])
        self.assertEqual(sorted(p.name for p in (self.root / KEPT).iterdir()), ["20261224-020000", "20261224-020000-2"])

    def test_a_run_that_is_stopped_says_it_too(self):
        def stopped(root):
            self.a.cancel()
            return PASS
        task = TASK + "\n- grand_total(rows) must call total()."  # it never does, so a check without a model sends the work back
        code = WRONG + "\n\ndef grand_total(rows):\n    return sum(sum(r) for r in rows)\n"
        res = self.fresh([write(content=code), test(), say("Done."), test()], ROUNDS, task=task, results=[PASS, self.person_saves, stopped])
        place = self.assert_kept({"rows.json": b"an hour of work", "data/notes.txt": b"new notes"})
        self.assertIn(self.said(place, "data/notes.txt (new, removed), rows.json"), res.final)
        self.assertNotEqual(res.status, "done")

    def test_the_same_content_written_again_is_no_change(self):
        def rewrites(root):
            (root / "data/same.txt").write_bytes(b"same")
            return run_file(root)
        self.fresh([write(content=WRONG), test(), say("Done."), say("Not asked for.")], ROUNDS, results=[PASS, rewrites, run_file])
        self.assertEqual(self.fresh_row["outcome"], "sent back")
        self.assert_kept()

    def test_a_file_too_big_to_save_is_named(self):
        with mock.patch.object(fresheyes, "KEEP_FILE", 5):
            res = self.fresh([write(content=SAVES), test(), say("Done.")], finding("from total import save_here\nsave_here([1])"), results=[PASS, run_file])
        place = self.found({"out/today/rows.json": b"[1]"})
        self.assertEqual(res.final, "Done.\n\n" + self.said(place, "data/old.txt (was deleted), out/today/rows.json (new, removed)")
                         + "\n\n" + NOT_PUT_BACK + "rows.json.")
        self.assertEqual(((self.root / "data/old.txt").read_bytes(), (self.root / "rows.json").read_bytes()), (b"old", b"[1]"))
        self.assertFalse((self.root / "out").exists())

    def test_a_project_too_big_to_watch_keeps_the_usual_checks(self):
        with mock.patch.object(fresheyes, "snapshot", lambda root, skip: ({}, False)):
            self.fresh([write(), test(), say("Done.")])
        self.assertEqual((self.checks_made(), self.fresh_row["reason"]), (["short"], "the project is too big to watch while a test runs"))

    def test_the_folder_of_a_run_that_was_cut_off_is_removed(self):
        (self.root / FOLDER).mkdir(parents=True)
        (self.root / FOLDER / "total.py").write_text("def total(xs):\n    return 3.56\n")  # would hide the project's own file
        self.fresh([write(content=WRONG), test(), say("Done."), say("Not asked for.")], ROUNDS, results=[PASS, run_file, run_file])
        self.assertEqual(self.fresh_row["outcome"], "sent back")
        self.assert_kept_but_scratch()

    def assert_kept_but_scratch(self):
        self.assertEqual(list((self.root / ".scratch").iterdir()), [])
        (self.root / ".scratch").rmdir()
        self.assert_kept()


class RealPlaceTests(FreshCase):
    """The import path the prompt gives is right where the test really runs: the shell tool itself, the real command, real programs."""

    def in_the_shell(self, root):
        start = f'& "{sys.executable}"' if os.name == "nt" else f'"{sys.executable}"'
        return Toolbox(root, trust_env=False).shell({"command": self.shells[-1].replace(f"; {PYTHON} ", f"; {start} ")})

    def assert_found(self, files, code, language):
        task = HARD.replace("total.py", files[0][0])
        script = [*(write(name, text) for name, text in files), test(), say("Done."), say("Not asked for.")]
        self.fresh(script, finding(code, language), task=task, results=[PASS, self.in_the_shell, self.in_the_shell])
        self.assertEqual((self.fresh_row["outcome"], self.fresh_row["second_run"]), ("sent back", "fails"), self.model.main[-1][0][-1]["content"])
        self.assertIn("got 2.555", self.model.main[-1][0][-1]["content"])

    def test_python(self):
        self.assertIn("`import name` loads name.py", LANGUAGES["python"].how)
        self.assertIn("a project file is ../../name from there", SYSTEM)
        code = "from total import total\n\nassert 'def total' in open('../../total.py').read()\nassert total([2.555]) == 2.56, f'got {total([2.555])}'"
        self.assert_found([("total.py", WRONG)], code, "python")

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_javascript(self):
        """The three ways a model loads a project's file: import, require, and reading it (what the measured runs did)."""
        self.assertIn("`import` loads '../../name.js'", LANGUAGES["javascript"].how)
        self.assertIn("createRequire(import.meta.url)('../../name.js')", LANGUAGES["javascript"].how)
        code = ("import assert from 'node:assert';\nimport { createRequire } from 'node:module';\nimport { readFileSync } from 'node:fs';\n"
                "import { total } from '../../total.mjs';\nconst sum = createRequire(import.meta.url)('../../sum.js');\n"
                "assert.ok(readFileSync('../../sum.js', 'utf8').includes('module.exports'));\nassert.equal(sum([1, 2]), 3);\n"
                "assert.equal(total([2.555]), 2.56, `got ${total([2.555])}`);")
        self.assert_found([("total.mjs", "export function total(xs) { return xs.reduce((a, b) => a + b, 0); }\n"),
                           ("sum.js", "module.exports = (xs) => xs.reduce((a, b) => a + b, 0);\n")], code, "javascript")


class WhenTests(FreshCase):
    def test_a_small_job_is_skipped(self):
        res = self.fresh([write(), test(), say("Done.")], task=TASK)
        self.assertEqual((res.status, self.checks_made()), ("done", []))
        self.assertEqual((self.fresh_row["state"], self.fresh_row["reason"]), ("skipped", "a small job"))

    def test_a_run_that_wrote_no_code(self):
        self.fresh([write("notes.md", "Remember the milk.\n"), say("Done.")], task="Write notes.md with what I must remember: the milk.")
        self.assertEqual((self.fresh_row["reason"], self.checks_made()), ("this run wrote no code", []))

    def test_with_too_few_steps_left(self):
        self.fresh([write(), test(), say("Done.")], max_steps=4)
        self.assertEqual(self.fresh_row["reason"], "no steps left for the check")

    def test_it_runs_with_the_finish_check_switched_off(self):
        run_tuning.save(self.home, run_tuning.RunTuning(finish_check=False))
        self.fresh([write(), test(), say("Done.")], "NOTHING FOUND")
        self.assertEqual(self.checks_made(), ["fresh"])

    def test_other_languages_keep_the_checks_they_have(self):
        self.fresh([write("total.go", "package main\n"), test(), say("Done.")], task=HARD.replace("total.py", "total.go"))
        self.assertIn("Python or JavaScript", self.fresh_row["reason"])
        self.assertNotIn("fresh", self.checks_made())
        self.assertTrue(self.checks_made())

    def test_the_full_second_look_stays_what_the_person_asked_for(self):
        run_tuning.save(self.home, run_tuning.RunTuning(second_look_full=True))
        self.fresh([write(), test(), say("Done.")] + [say("Done.")] * 3)
        self.assertEqual(self.fresh_row["reason"], "the full second look is switched on")

    def test_it_stands_in_for_the_checks_of_a_run_without_passing_tests(self):
        self.fresh(list(UNTESTED), "NOTHING FOUND", results=["exit code 0\nok"])
        self.assertFalse(self.a._green.covers())
        self.assertEqual(self.checks_made(), ["fresh"])
        self.assertEqual((self.a._fc.calls, self.a._fc.skipped), (1, "a fresh read was made instead"))

    def test_the_checks_without_a_model_still_run(self):
        """callrules: the task says one function calls another, and the code never does."""
        task = TASK + "\n- grand_total(rows) must call total()."
        code = APP + "\n\ndef grand_total(rows):\n    return sum(sum(r) for r in rows)\n"
        self.fresh([write(content=code), test(), say("Done."), say("Done now.")], "NOTHING FOUND", task=task)
        self.assertEqual(self.checks_made(), ["fresh"])
        self.assertIn("never mentions total", self.model.main[-1][0][-1]["content"])

    def test_once_per_task_also_after_an_automatic_resume(self):
        self.fresh([write(), test(), say("Done.")], "NOTHING FOUND")
        self.assertTrue(self.a.base["finish_checked"])


class OffTests(FreshCase):
    def test_off_is_exactly_what_it_was(self):
        """The same three runs with the setting off and with the module taken out: the same requests, checks, answers and audit rows."""
        class Out:
            took = False

            def __init__(self, agent):
                pass

            def __getattr__(self, name):
                return lambda *a, **k: ""

        def runs():
            seen = []
            for task, script, out in ((HARD, [write(), test(), say("Done.")], PASS), (TASK, [write(), test(), say("Done.")], PASS),
                                      (HARD, [*UNTESTED, say("Done.")], "exit code 0\nok")):
                res = self.fresh(list(script), on=False, task=task, results=[out])
                self.assertEqual(res.status, "done")
                rows = [{k: v for k, v in r.items() if k != "ts"} for r in self.audit_rows()]
                for r in rows:
                    r["args"].pop("seconds", None)
                run = (res.status, res.final, self.model.kinds, self.model.main, self.model.asked, self.shells, rows, self.a._fc.skipped)
                seen.append(re.sub(r"'c\d+'", "'c'", repr(run)))  # the scripted calls are numbered across the whole test
            return seen

        off = runs()
        with mock.patch("trigami.agent.FreshEyes", Out):
            self.assertEqual(off, runs())

    def test_a_run_where_nobody_chose_is_read_and_one_on_standard_is_not(self):
        for choice, checks in ((None, ["fresh"]), (False, ["short"])):
            (self.home / "gui.json").write_text(json.dumps({} if choice is None else {"fresh_eyes": choice}))
            with mock.patch.object(green, "Model", lambda s, c, st: Reader(s, c, st, ["NOTHING FOUND"])):
                self.play([write(), test(), say("Done.")], task=HARD)
            self.assertEqual(self.checks_made(), checks)

    def test_on_for_a_person_who_never_chose(self):
        (self.home / "gui.json").unlink()
        self.assertTrue(enabled_in(self.home))
        self.assertFalse(enabled_in(None))
        run_tuning.save(self.home, run_tuning.RunTuning(finish_check=False))  # "Check finished work: Off" of an older version
        self.assertFalse(enabled_in(self.home))
        run_tuning.save(self.home, run_tuning.RunTuning())
        for choice in (False, True):
            (self.home / "gui.json").write_text(json.dumps({"fresh_eyes": choice}))
            self.assertIs(enabled_in(self.home), choice)
        for value, on in ((True, True), (False, False), ("yes", False)):
            with mock.patch("trigami.ui.store.GuiConfig.advanced", lambda _self, value=value: {"fresh_eyes": value}):
                self.assertEqual(enabled_in(self.home), on)

    def test_check_finished_work_off_means_fresh_eyes_off_too(self):
        for fresh, finish, on in ((True, True, True), (True, False, False), (False, True, False), (False, False, False)):
            run_tuning.save(self.home, run_tuning.RunTuning(finish_check=finish))
            with mock.patch("trigami.ui.store.GuiConfig.advanced", lambda _self, fresh=fresh: {"fresh_eyes": fresh}):
                self.assertEqual(enabled_in(self.home), on, (fresh, finish))


class PartsTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse("**REQUIREMENT:** It says  hi\n\n```py\nassert 1\n```\nbye", ["python"]), ("It says hi", "python", "assert 1"))
        self.assertEqual(parse(finding("x", "js"), ["python", "javascript"])[1], "javascript")
        for reply in ("NOTHING FOUND", "", None, "REQUIREMENT: x", finding("x", "js").replace("REQUIREMENT", "NOTE"), finding("x = 1\n" * 2000)):
            self.assertIsNone(parse(reply, ["python", "javascript"]))
        self.assertIsNone(parse(finding("x", "js"), ["python"]))

    def test_asserted_goes_by_the_last_error(self):
        trace = 'Traceback (most recent call last):\n  File "x.py", line 1, in <module>\n'
        for expected, output in ((True, "exit code 1\nValueError: printed by the program\n" + trace + "AssertionError: 3 != 4"),
                                 (False, "exit code 1\n" + trace + "AssertionError\n\nDuring handling of the above exception:\n" + trace + "KeyError: 1"),
                                 (False, "exit code 0\nAssertionError"), (False, "error: the command timed out"), (False, "")):
            self.assertEqual(asserted(output, Path("C:/p")), expected, output)

    def test_a_chained_error_counts_by_the_file_that_raised_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()

            def failed(first, *frames, then="During handling of the above exception, another exception occurred:", end="\r\n"):
                start = "Traceback (most recent call last):\n"
                lines = "".join(f'  File "{f}", line 3, in f\n    call()\n' for f in frames)
                return f'exit code 1\n{start}{lines}{first}: x\n\n{then}\n\n{start}  File "{mine}", line 9, in <module>\nAssertionError: x\n'.replace("\n", end)

            mine, code = root / FOLDER / FILE, root / "app" / "total.py"
            cause = "The above exception was the direct cause of the following exception:"
            for expected, output in (
                    (True, failed("TypeError", mine, code)), (True, failed("app.total.OutOfStock", mine, code, then=cause, end="\n")),
                    (False, failed("TypeError", mine)), (False, failed("TypeError", mine, then=cause)),
                    (False, failed("json.decoder.JSONDecodeError", mine, code, Path(os.__file__))),
                    (False, failed("TypeError", mine, root / ".venv/Lib/site-packages/lib.py")), (False, failed("TypeError", mine, root / "env/Lib/lib.py")),
                    (False, failed("ModuleNotFoundError", mine, code)), (False, failed("FileNotFoundError", mine, code)),
                    (False, failed("TypeError", "total.py")),
                    (True, failed("TypeError", mine, then="the program printed that and went on"))):  # not part of this failure
                self.assertEqual(asserted(output, root), expected, output)

    def test_a_link_in_place_of_the_tests_folder_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, other = Path(tmp) / "project", Path(tmp) / "other"
            (root / ".scratch").mkdir(parents=True)
            other.mkdir()
            (other / "mine.txt").write_text("mine")
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(other), str(root / FOLDER))
            else:
                os.symlink(other, root / FOLDER)
            self.assertFalse(fresheyes.FreshEyes._clear(root))
            self.assertEqual((other / "mine.txt").read_text(), "mine")
            (os.rmdir if os.name == "nt" else os.unlink)(root / FOLDER)

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_asserted_on_real_node_output(self):
        """An error that the assertion caught counts only when the project's own code raised it, however Node words the failure."""
        app = ("const fs = require('fs');\nclass OutOfStock extends Error {}\nmodule.exports = {\n  total(n) { throw new TypeError('ValueError: too big'); },\n"
               "  async later(n) { throw new OutOfStock('none left'); },\n  parse(text) { return JSON.parse(text); },\n"
               "  read(name) { return fs.readFileSync(name, 'utf8'); },\n  gone() { return require('./gone.js'); },\n  one() { return 1; },\n};\n")
        start = ("import assert from 'node:assert';\nimport { createRequire } from 'node:module';\nconst require = createRequire(import.meta.url);\n"
                 "const app = require('../../app.js');\n")
        cases = (
            (True, "assert.strictEqual(app.one(), 2);"),
            (True, "assert.throws(() => app.total(9), RangeError);"),  # another type of error
            (True, "assert.throws(() => app.total(9), /over the limit/);"),  # another message
            (True, "assert.throws(() => app.total(9), (e) => e.message === 'over');"),  # Node prints the caught error last: the lost catch
            (True, "assert.throws(() => app.total(9), { message: 'over' });"),
            (True, "assert.throws(() => app.one(), RangeError);"),  # it throws nothing
            (True, "assert.throws(() => app.parse('{'), /not a settings file/);"),  # an error of JavaScript itself, called by the project
            (True, "await assert.rejects(app.later(9), RangeError);"), (True, "await assert.rejects(app.later(9), (e) => e.message === 'over');"),
            (True, "await assert.rejects(Promise.resolve(1));"),
            (True, "assert.doesNotThrow(() => app.total(9));"), (True, "await assert.doesNotReject(app.later(9));"),
            (False, "null.x;"), (False, "import './missing.mjs';"), (False, "const x = ;"), (False, "app.total(9);"),
            (False, "try { assert.equal(1, 2); } catch (e) { console.error(e); }\nnull.x;"),
            # the test itself is wrong, or something is missing, inside the assertion
            (False, "assert.throws(() => totl(9), RangeError);"), (False, "assert.throws(() => app.totl(9), /over the limit/);"),
            (False, "assert.throws(() => null.x, (e) => e.message === 'over');"), (False, "await assert.rejects(async () => totl(9), /over/);"),
            (False, "assert.doesNotThrow(() => totl(9));"), (False, "await assert.doesNotReject(async () => totl(9));"),
            (False, "assert.throws(() => app.read('rows.csv'), /no rows/);"), (False, "assert.throws(() => app.gone(), /no rows/);"),
            (False, "assert.throws(() => require('../../bad.js'), /over/);"), (False, "await assert.rejects(import('../../nope.mjs'), /over/);"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "my project (1)"  # an address in Node's output writes the space as %20
            (root / FOLDER).mkdir(parents=True)
            (root / "app.js").write_text(app)
            (root / "bad.js").write_text("const x = ;\n")
            for expected, code in cases:
                with self.subTest(code):
                    (root / FOLDER / "check.mjs").write_text(start + code + "\n")
                    out = subprocess.run(["node", "check.mjs"], cwd=root / FOLDER, capture_output=True, text=True, encoding="utf-8", timeout=60)
                    self.assertEqual(asserted(f"exit code {out.returncode}\n{out.stdout}{out.stderr}", root), expected, out.stderr)

    def test_the_catch_that_was_lost_in_the_measurement(self):
        """What Node v24 printed for project j01, version b, on 24 December 2026 (the folder and the frames inside Node are shortened)."""
        root = Path("E:/ws" if os.name == "nt" else "/ws")
        at = "file:///" + root.as_posix().lstrip("/")
        output = f"""exit code 1
node:internal/modules/run_main:107
    triggerUncaughtException(
    ^

AssertionError [ERR_ASSERTION]: The validation function is expected to return "true". Received false

Caught error:

Error: Unknown code: NOPE
    at {at}/.scratch/fresh_eyes/fresh_eyes_check.mjs:4:8
    at ModuleJob.run (node:internal/modules/esm/module_job:439:25) {{
  generatedMessage: true,
  code: 'ERR_ASSERTION',
  actual: Error: Unknown code: NOPE
      at findPromo ({at}/promo.js:8:11)
      at {at}/.scratch/fresh_eyes/fresh_eyes_check.mjs:5:9
      at getActual (node:assert:611:5),
  expected: [Function (anonymous)],
  operator: 'throws',
  diff: 'simple'
}}

Node.js v24.19.0

[Harness note] Next: the command failed: read its output above, change one thing and run it again; do not repeat it unchanged.
"""
        self.assertTrue(asserted(output, root))
        self.assertFalse(asserted(output.replace("/promo.js:8", "/node_modules/promo/promo.js:8"), root))
        cut = output.replace("  actual: ", "  ... ").replace("Caught error:\n\nError: Unknown code: NOPE", "Got unwanted exception.")
        self.assertFalse(asserted(cut, root))  # without the error itself there is nothing to go by
