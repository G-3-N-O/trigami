"""A milestone test the job's shell cannot parse: the rules for `test` are in both planner prompts, a test with `&&` is
refused on Windows while the plan is read, and one that still gets through does not use up the builder's tries."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami.job import loop as loop_mod
from trigami.job import packet as pk
from trigami.job import planner as pl
from trigami.tools import Toolbox

from .test_job import FakeProvider, StubPlanner, Tmp, done_summary, good, ms, needs_git, planner_with

BAD = 'python -m unittest discover -s tests -v && python -c "print(1)"'
SAID = ("exit code 1\nAt line:1 char:41\n+ " + BAD + "\n+                                         ~~\n"
        "The token '&&' is not a valid statement separator in this version.\n"
        "    + CategoryInfo          : ParserError: (:) [], ParentContainsErrorRecordException\n"
        "    + FullyQualifiedErrorId : InvalidEndOfLine\n ")


def plan_of(*tests):
    return json.dumps({"milestones": [{"title": f"M{i}", "task": "t", "test": t} for i, t in enumerate(tests, 1)]})


def on(platform):
    return mock.patch.object(pl.sys, "platform", platform)


class ScanTests(unittest.TestCase):
    def test_only_what_powershell_reads_as_an_operator_is_refused(self):
        refused = (BAD, "a || b", 'python -c "print(\\"a && b\\")"', "echo 'x' && echo y", 'echo "it\'s" && b', "cmd /c a && b")
        allowed = ('python -c "a && b"', 'cmd /c "a && b"', "echo 'x && y'", "echo 'it''s && fine'", 'echo "say ""a && b"""',
                   "echo `&`& x", "echo \u201ca && b\u201d", "a; b", 'python -c "a || b"')
        with on("win32"):
            for test in refused:
                self.assertIn(pl.UNPARSABLE, pl.problem_with_test(test), test)
            for test in allowed:
                self.assertEqual(pl.problem_with_test(test), "", test)
        with on("linux"):
            self.assertEqual(pl.problem_with_test(BAD), "")


class PromptTests(unittest.TestCase):
    def test_both_prompts_and_the_new_test_prompt_hold_the_same_rules(self):
        for system in (pl.PLAN_SYSTEM, pl.REVISE_SYSTEM, pl.NEW_TEST_SYSTEM):
            self.assertIn(pl.TEST_RULES, system)
        self.assertNotIn("Same rules as before", pl.REVISE_SYSTEM)
        self.assertNotIn(pl.LONG_CHECK, pl.NEW_TEST_SYSTEM, "nothing more is built, so no new test file")
        prov = FakeProvider(['{"unchanged": true}'])
        planner_with(prov)[0].revise("g", [], [pk.new_milestone("B", "do b", "t")])
        system = prov.calls[0][0][0]["content"]
        self.assertIn("without && or ;", system)
        self.assertNotIn("{shell}", system)


class PlanTests(unittest.TestCase):
    def test_a_plan_with_such_a_test_costs_a_try_and_says_why(self):
        prov = FakeProvider([plan_of(BAD, "echo b"), good(2)])
        with on("win32"):
            self.assertEqual(len(planner_with(prov)[0].plan("a goal")), 2)
        again = prov.calls[1][0][1]["content"]
        self.assertIn("milestone 1: the test has && outside quotes", again)
        self.assertIn("put both checks into one test file", again)

    def test_a_re_plan_is_asked_once_more_and_else_keeps_the_list(self):
        remaining = [pk.new_milestone("B", "do b", "t")]
        fine = plan_of("python check.py")
        with on("win32"):
            prov = FakeProvider([plan_of(BAD), fine, "never asked"])
            new = planner_with(prov)[0].revise("g", [], remaining)
            self.assertEqual([m["test"] for m in new], ["python check.py"])
            self.assertIn("outside quotes", prov.calls[1][0][1]["content"])
            prov = FakeProvider([plan_of(BAD), plan_of(BAD), fine])
            self.assertIsNone(planner_with(prov)[0].revise("g", [], remaining))
            self.assertEqual(len(prov.calls), 2)
            prov = FakeProvider(["garbage", fine])
            self.assertIsNone(planner_with(prov)[0].revise("g", [], remaining))
            self.assertEqual(len(prov.calls), 1, "any other unreadable reply costs one call, as before")

    def test_a_new_test_has_to_be_another_one_that_can_be_read(self):
        milestone = pk.new_milestone("B", "do b", BAD)
        with on("win32"):
            for reply in ("nope", "{}", json.dumps({"test": BAD}), json.dumps({"test": "a && b"}), json.dumps({"test": ""})):
                self.assertIsNone(planner_with(FakeProvider([reply]))[0].new_test("g", milestone, SAID), reply)
            prov = FakeProvider([json.dumps({"test": " python check.py "})])
            self.assertEqual(planner_with(prov)[0].new_test("g", milestone, SAID), "python check.py")
        user = prov.calls[0][0][1]["content"]
        self.assertIn(BAD, user)
        self.assertIn("not a valid statement separator", user)


class OutputTests(unittest.TestCase):
    def test_only_a_command_line_the_shell_could_not_parse_counts(self):
        self.assertTrue(loop_mod.shell_could_not_parse(BAD, SAID))
        script = SAID.replace("At line:1 char:41", "At C:\\p\\bad.ps1:1 char:8")
        for tail in (script, SAID.replace("exit code 1\n", "exit code 1\nran\n"), "exit code 1\nAssertionError", ""):
            self.assertFalse(loop_mod.shell_could_not_parse(BAD, tail), tail)
        self.assertFalse(loop_mod.shell_could_not_parse("python other.py", SAID), "the words of another command")

    @unittest.skipUnless(sys.platform == "win32", "Windows PowerShell")
    def test_the_real_shell_says_it_in_these_words(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            (Path(tmp) / "bad.ps1").write_text("echo a && echo b\n", encoding="utf-8")
            shell = Toolbox(Path(tmp), trust_env=False).shell
            long = 'echo "' + "x" * 200 + '" && echo "' + "y" * 40 + '"'
            for command, found in ((BAD, True), (long, True), (".\\bad.ps1", False), ("echo ran; .\\bad.ps1", False)):
                ok, tail = loop_mod.judge_shell("ok", shell({"command": command}))
                self.assertEqual((ok, loop_mod.shell_could_not_parse(command, tail)), (False, found), tail)


class Replanner(StubPlanner):
    def __init__(self, milestones, *tests):
        super().__init__(milestones)
        self.tests, self.asked = list(tests), []

    def new_test(self, goal, milestone, said):
        self.asked.append((milestone["title"], said))
        got = self.tests.pop(0) if self.tests else None
        return got() if callable(got) else got


@needs_git
class LoopTests(Tmp):
    def setUp(self):
        super().setUp()
        (self.ws / "readme.txt").write_text("start", encoding="utf-8")
        self.events, self.runs, self.tests = [], 0, []

    def job(self, planner, results):
        def run_once(task, context, plan, base):
            self.runs += 1
            (self.ws / f"run{self.runs}.txt").write_text("x", encoding="utf-8")
            return done_summary(base=base)

        def run_test(command):
            self.tests.append(command)
            return results.get(command, (True, "exit code 0"))

        self.loop = loop_mod.JobLoop(self.ws, run_once, planner, lambda k, d: self.events.append((k, d)), None,
                                     run_test=run_test)
        return self.loop.start("one", "stub")

    def test_the_work_stays_and_the_new_test_decides_in_the_same_try(self):
        planner = Replanner(ms("Only", test=BAD), "python check.py")
        p = self.job(planner, {BAD: (False, SAID)})
        self.assertEqual((p.state, p.milestones[0]["tries"], p.milestones[0]["test"]), ("done", 0, "python check.py"), p.reason)
        self.assertEqual((self.runs, self.tests), (1, [BAD, "python check.py"]))
        self.assertEqual([title for title, _ in planner.asked], ["Only"])
        self.assertIn("so the planner wrote another one", "\n".join(d["message"] for k, d in self.events if k == "note"))

    def test_without_a_usable_one_the_tries_count_as_before_and_it_is_asked_once(self):
        planner = Replanner(ms("Only", test=BAD))
        p = self.job(planner, {BAD: (False, SAID)})
        self.assertEqual((p.state, p.milestones[0]["tries"], self.runs), ("failed", 3, 3))
        self.assertEqual(len(planner.asked), 1)

    def test_an_ordinary_failure_and_a_broken_script_never_reach_the_planner(self):
        for said in ("exit code 1\nAssertionError", SAID.replace("At line:1", "At C:\\p\\x.ps1:1")):
            planner = Replanner(ms("Only", test=BAD), "python check.py")
            self.job(planner, {BAD: (False, said)})
            self.assertEqual(planner.asked, [])

    def test_a_stop_while_the_planner_writes_it_stops_the_job(self):
        planner = Replanner(ms("Only", test=BAD), lambda: (self.loop.cancel(), "python check.py")[1])
        p = self.job(planner, {BAD: (False, SAID)})
        self.assertEqual((p.state, p.milestones[0]["tries"], p.milestones[0]["test"]), ("stopped", 0, BAD), p.reason)
        self.assertEqual(self.tests, [BAD])


if __name__ == "__main__":
    unittest.main()
