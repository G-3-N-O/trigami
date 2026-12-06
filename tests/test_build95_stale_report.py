"""Build 95: a report must not be behind the last check run. At the final, when no stale check holds it, a report file the run wrote (REPORT.md,
or a .md file the task names) that was written before the latest check run is held once: the model updates its numbers. Never together with
the build 94 stale-check hold, never twice. The orders replay what LinkShort 1 did (report, then more tests, then more check runs); the
outputs are synthesized. Real Agent loop, Gate and EvidenceJudge; the model and the shell result are stand-ins."""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from trigami.gate import owner_note
from trigami.growth import EvidenceJudge, _test_command
from trigami.track import ToolCallCtx

from .gate_helpers import say
from .test_build94_stale_check import StaleCase, sh, wf

NPM = "npm.cmd test 2>&1 | Select-String -Pattern 'tests |pass |fail ' | Select-Object -First 5"
NODE = "node --test dist/test/cli.test.js 2>&1 | Select-Object -Last 40"
PASS_91 = "exit code 0\n91 of 91 passed"
HELD = "was written before your last run of"
NOTE = "`REPORT.md` was last written before the last test run (`"  # build 97: the end note when the report is older than the last test run
TASK = "Write the link shortener and test it."


class ReportCase(StaleCase):
    def report_held(self):
        return [t for t in self.sent() if HELD in t]

    def rows(self):
        text = self.audit_path.read_text(encoding="utf-8") if self.audit_path.exists() else ""
        return [r for r in ("stale_report", "stale_check_failed", "stale_check") if r in text]


class OrderTests(ReportCase):
    def test_linkshort_order_report_then_more_tests_then_the_check_again_one_report_hold(self):
        res = self.run_it([wf("test/cli.test.ts"), sh(NPM), wf("REPORT.md", "# 89 tests\n"), wf("test/cli.test.ts", "x = 2\n"), sh(NPM),
                           say("Done: 89 tests."), say("Done: 91 tests.")], [PASS_91, PASS_91], task=TASK)
        self.assertEqual(res.status, "done", res.final[:300])
        held = self.report_held()
        self.assertEqual(len(held), 1)
        self.assertEqual(held[0], owner_note(f"`REPORT.md` was written before your last run of `{NPM}`. Update its numbers to match what that run showed, then answer."))
        self.assertEqual(self.held(), [], "the check itself was rerun after the edit: not stale")
        self.assertEqual(self.shell_calls, 2, "the harness never runs it")
        self.assertTrue(res.final.startswith("Done: 91 tests."), "the next final is accepted")  # build 97: plus the end note (the report is older than the last run)
        self.assertIn(NOTE + NPM, res.final)
        self.assertEqual(self.rows(), ["stale_report"])

    def test_stale_check_and_report_never_both_fire(self):
        # the report is behind the check AND the check is stale: one hold (the stale check), its message covers the report
        res = self.run_it([wf("REPORT.md", "# 89 tests\n"), wf("test/cli.test.ts"), sh(NODE), wf("test/cli.test.ts", "x = 2\n"), say("Done."), say("Done again.")],
                          [PASS_91], task=TASK)
        self.assertEqual(res.status, "done", res.final[:300])
        self.assertEqual(len(self.held()), 1)
        self.assertEqual(self.report_held(), [])
        self.assertEqual(self.rows(), ["stale_check"])
        self.assertIn("any report match what it shows", self.held()[0])

    def test_stale_check_hold_then_rerun_then_no_report_hold_on_the_next_final(self):
        res = self.run_it([wf("test/cli.test.ts"), wf("REPORT.md", "# 89 tests\n"), sh(NODE), wf("test/cli.test.ts", "x = 2\n"), say("Done."),
                           sh(NODE), say("Done: 91.")], [PASS_91, PASS_91], task=TASK)
        self.assertEqual(res.status, "done", res.final[:300])
        self.assertEqual(len(self.held()), 1)
        self.assertEqual(self.report_held(), [])
        self.assertEqual(self.rows(), ["stale_check"])
        self.assertTrue(res.final.startswith("Done: 91."), res.final)  # build 97: plus the end note (REPORT.md is older than the rerun)
        self.assertIn(NOTE + NODE, res.final)

    def test_report_written_after_the_last_check_no_hold(self):
        res = self.run_it([wf("test/cli.test.ts"), sh(NPM), wf("test/cli.test.ts", "x = 2\n"), sh(NPM), wf("REPORT.md", "# 91 tests\n"), say("Done.")],
                          [PASS_91], task=TASK)
        self.assertEqual(res.status, "done")
        self.assertEqual(self.report_held() + self.held(), [])

    def test_no_check_at_all_no_hold(self):
        res = self.run_it([wf("REPORT.md", "# report\n"), say("Done.")], [PASS_91], task=TASK)
        self.assertEqual(res.status, "done")
        self.assertEqual(self.report_held() + self.held(), [])

    def test_at_most_one_hold_per_final_and_segment(self):
        res = self.run_it([wf("test/cli.test.ts"), wf("REPORT.md", "# 89\n"), sh(NPM), say("one"), sh(NPM), say("two"), say("three")], [PASS_91], task=TASK)
        self.assertEqual(res.status, "done")
        self.assertEqual(len(self.report_held()), 1)
        self.assertTrue(res.final.startswith("two"), res.final)  # build 97: plus the end note (the report was not updated)
        self.assertIn(NOTE + NPM, res.final)
        self.assertEqual(self.rows(), ["stale_report"])

    def test_the_model_updating_the_report_after_the_hold_ends_done_without_a_second_hold(self):
        res = self.run_it([wf("test/cli.test.ts"), wf("REPORT.md", "# 89\n"), sh(NPM), say("one"), wf("REPORT.md", "# 91\n"), say("two")], [PASS_91], task=TASK)
        self.assertEqual(res.status, "done")
        self.assertEqual(len(self.report_held()), 1)
        self.assertEqual(res.final, "two")


class ReportWrittenByTheCheckTests(ReportCase):
    def test_a_report_the_test_run_itself_writes_is_not_behind_that_run(self):
        # build 97: the command writes REPORT.md while it runs; the report counts as written by that run, so no hold and no end note
        agent = self.make(lambda messages, n: [wf("test/cli.test.ts"), wf("REPORT.md", "# 89\n"), sh(NPM), say("Done."), say("Done again.")][min(n, 5) - 1], [PASS_91])
        results = self.shell_result

        def run(k):
            (self.root / "REPORT.md").write_text(f"# results of run {k}\n", encoding="utf-8")
            return results(k)
        self.shell_result = run
        res = self.run_agent(agent, TASK)
        self.assertEqual(res.status, "done", res.final[:300])
        self.assertEqual(self.report_held(), [])
        self.assertNotIn("REPORT.md", res.final)


class LinkShortReplayTests(ReportCase):
    """The LinkShort 1 order (audit rows 135 to 154), commands as typed, outputs synthesized: why there was no stale-check hold."""
    BUILD_TEST = 'npm.cmd run build 2>&1 | Select-Object -Last 2; npm.cmd test 2>&1 | Select-String -Pattern "tests |pass |fail " | Select-Object -First 5'
    NODE_FILTER = 'node --test dist/test/cli.test.js 2>&1 | Select-String -Pattern "^# (tests|pass|fail)|^not ok" | Select-Object -First 25'
    TAP = "exit code 0\n# tests 91\n# pass 91\n# fail 0"

    def turns(self):
        return [wf("test/cli.test.ts"), wf("REPORT.md", "# 89 tests\n"), sh(self.BUILD_TEST),
                wf("test/cli.test.ts", "x = 2\n"), wf("test/cli.test.ts", "x = 3\n"),
                sh(self.NODE_FILTER), sh(NODE), wf("test/cli.test.ts", "x = 4\n"),
                sh(self.BUILD_TEST), sh("npm.cmd test 2>&1 | Select-String -Pattern 'tests |pass |fail ' | Select-Object -First 20"),
                say("Done: 91 tests."), say("Done: 91 tests.")]

    def test_the_real_order_is_held_once_by_the_stale_check_not_the_report_rule(self):
        res = self.run_it(self.turns(), [self.TAP], task=TASK)
        self.assertEqual(res.status, "done", res.final[:300])
        self.assertEqual(len(self.held()), 1)
        self.assertIn(f"`{NODE}`", self.held()[0], "the node run is the check run most often after its last change... or the later tie")
        self.assertEqual(self.report_held(), [])


class WhichFilesTests(ReportCase):
    def test_a_md_file_named_in_the_task_is_a_report(self):
        res = self.run_it([wf("test/cli.test.ts"), wf("docs/summary.md", "# 89\n"), sh(NPM), say("one"), say("two")], [PASS_91],
                          task="Write it, test it and put the numbers in SUMMARY.md.")
        self.assertEqual(res.status, "done")
        held = self.report_held()
        self.assertEqual(len(held), 1)
        self.assertTrue(held[0].startswith("`docs/summary.md` was written"), held[0])

    def test_a_md_file_the_task_does_not_name_is_not_a_report(self):
        res = self.run_it([wf("test/cli.test.ts"), wf("NOTES.md", "# 89\n"), sh(NPM), say("one"), say("two")], [PASS_91], task=TASK)
        self.assertEqual(res.status, "done")
        self.assertEqual(res.final, "one")
        self.assertEqual(self.report_held(), [])

    def test_report_md_in_any_case_is_a_report_and_a_non_md_file_is_not(self):
        res = self.run_it([wf("test/cli.test.ts"), wf("Report.MD", "# 89\n"), sh(NPM), say("one"), say("two")], [PASS_91], task=TASK)
        self.assertEqual(len(self.report_held()), 1)
        self.assertEqual(res.status, "done")


class CappedRunTests(ReportCase):
    TURNS = [wf("test/cli.test.ts"), wf("REPORT.md", "# 89\n"), sh(NPM), say("Done."), say("Done again."), say("Done a third time.")]

    def capped(self, max_steps):
        agent = self.make(lambda messages, n: self.TURNS[min(n - 1, len(self.TURNS) - 1)], [PASS_91], max_steps=max_steps)
        agent.unmetered, agent.grow_mode = False, "off"
        self.assertFalse(agent._no_ceiling())
        return self.run_agent(agent, TASK)

    def held_with_room_made(self, limit):
        # the final is step 4; build 97: the limit rises to step + 3 once, so the hold fires
        res = self.capped(limit)
        self.assertEqual(res.status, "done", res.final[:300])
        self.assertEqual(len(self.report_held()), 1)
        self.assertTrue(res.final.startswith("Done again."), res.final)

    def test_final_at_the_limit_minus_one_is_held_with_room_made(self):
        self.held_with_room_made(5)

    def test_final_at_the_limit_minus_two_is_held_with_room_made(self):
        self.held_with_room_made(6)

    def test_a_capped_run_with_room_is_held_once(self):
        res = self.capped(7)
        self.assertEqual(res.status, "done", res.final[:300])
        self.assertEqual(len(self.report_held()), 1)
        self.assertTrue(res.final.startswith("Done again."), res.final)
        self.assertIn(NOTE + NPM, res.final)


class JudgeUnitTests(unittest.TestCase):
    def judge(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        self.step = 0
        return EvidenceJudge(self.root)

    def write(self, j, rel, text="x"):
        self.step += 1
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_text(text)
        j.after_tool_call(ToolCallCtx(self.step, "write_file", {"path": rel}, "ok", "ok"))

    def shell(self, j, cmd, out="exit code 0\n5 of 5 passed"):
        self.step += 1
        j.after_tool_call(ToolCallCtx(self.step, "shell", {"command": cmd}, "ok", out))

    def test_the_check_named_is_the_one_run_most_often_after_the_write_ties_to_the_most_recent(self):
        j = self.judge()
        self.shell(j, "pytest a")
        self.write(j, "REPORT.md")
        self.shell(j, "pytest b")
        self.shell(j, "pytest c")
        self.shell(j, "pytest c")
        self.shell(j, "pytest b")
        rel, rec = j.stale_report()
        self.assertEqual((rel, rec["raw"]), ("REPORT.md", "pytest b"))  # b and c ran twice, b last; a ran before the write
        self.shell(j, "pytest c")
        self.assertEqual(j.stale_report()[1]["raw"], "pytest c")

    def test_newest_written_report_wins_and_a_rewrite_after_the_check_clears_it(self):
        j = self.judge()
        self.write(j, "REPORT.md", "1")
        self.write(j, "docs/SUMMARY.md", "1")
        self.shell(j, "pytest x")
        self.assertEqual(j.stale_report({"summary.md"})[0], "docs/SUMMARY.md")
        self.assertEqual(j.stale_report()[0], "REPORT.md", "SUMMARY.md is not named")
        self.write(j, "docs/SUMMARY.md", "2")
        self.assertEqual(j.stale_report({"summary.md"})[0], "REPORT.md")
        self.write(j, "REPORT.md", "2")
        self.assertIsNone(j.stale_report({"summary.md"}))

    def test_a_command_the_harness_reran_is_never_named(self):
        j = self.judge()
        self.write(j, "REPORT.md")
        self.shell(j, "pytest a")
        self.shell(j, "pytest b")
        self.shell(j, "pytest b")
        norm = [c for c, r in j._seen.items() if r["raw"] == "pytest b"]
        self.assertEqual(len(norm), 1)
        self.assertEqual(j.stale_report()[1]["raw"], "pytest b")
        self.assertEqual(j.stale_report((), set(norm))[1]["raw"], "pytest a")
        self.assertIsNone(j.stale_report((), set(j._seen)))

    def test_no_check_no_report_no_answer(self):
        j = self.judge()
        self.assertIsNone(j.stale_report())
        self.write(j, "REPORT.md")
        self.assertIsNone(j.stale_report())
        self.shell(j, "echo hello", "exit code 0\nhello")
        self.assertIsNone(j.stale_report(), "echo is not a check")


class ClassifierTests(unittest.TestCase):
    YES = ["npm.cmd test", "npm.cmd run test", "pnpm.cmd test", "yarn.ps1 test", "npm.cmd run build; npm.cmd test", "npm.cmd test 2>&1 | Select-String -Pattern 'pass '",
           "npm test", "npm run test", "yarn test", "pnpm test", "pytest -q", "python -m unittest", "go test ./...", "cargo test", "dotnet test",
           ".\\gradlew.bat testDebugUnitTest", "gradlew test", "./gradlew :app:testReleaseUnitTest --info", "gradle test", "gradle.bat --no-daemon testDebugUnitTest",
           "cd app; .\\gradlew.bat :app:test", "mvn test", "mvn -q test", "mvnw.cmd test", "./mvnw test",
           "gradlew test -x lint", "gradlew.bat testDebugUnitTest --tests X", "mvn -pl core test", "gradlew -p app test", "gradlew build -x lint test"]
    NO = ["npm.cmd run build", "npm.cmd install", "npm.cmd run testing", "npm.cmd start", ".\\gradlew.bat assembleDebug", "gradlew.bat build", "gradle clean",
          "mvn package", "mvn clean install", "echo test", "dir",
          "gradlew assembleDebug -x testDebugUnitTest", "gradle build -x test", "gradlew build --exclude-task test", ".\\gradlew.bat -p app build -x :app:testDebugUnitTest",
          "gradlew -b other.gradle assemble", "mvn -pl test package", "mvn -f test/pom.xml package", "mvn --file test package"]

    def test_commands_that_run_tests(self):
        for cmd in self.YES:
            with self.subTest(cmd=cmd):
                self.assertTrue(_test_command(cmd))

    def test_commands_that_do_not(self):
        for cmd in self.NO:
            with self.subTest(cmd=cmd):
                self.assertFalse(_test_command(cmd))

    def test_the_gate_end_rerun_classifier_is_unchanged(self):
        from trigami.gate import _TEST_RUNNER
        self.assertFalse(_TEST_RUNNER.search("npm.cmd test"))
        self.assertFalse(_TEST_RUNNER.search(".\\gradlew.bat testDebugUnitTest"))
        self.assertTrue(_TEST_RUNNER.search("npm test"))


if __name__ == "__main__":
    unittest.main()
