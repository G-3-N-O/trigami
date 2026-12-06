"""The verification gate (build 27): evidence, done rules, plan-set rule, final gate, audit rows."""

import tempfile
import unittest
from pathlib import Path

from trigami.evidence import find_test_summary, passing_test, shell_exit_code, shell_failed
from trigami.gate import GATE_FAILED_SHELL, Gate, asks_the_user

from .gate_helpers import GateCase, ScriptProvider, call, plan_done, plan_set, say

POWERSHELL_PASS = "exit code 1\nRan 3 tests in 0.002s\n\nOK\n"
UNITTEST_FAIL = "exit code 1\nFAIL: test_x\nRan 3 tests in 0.002s\n\nFAILED (failures=1)\n"


class EvidenceTests(unittest.TestCase):
    def test_exit_code_and_failure(self):
        self.assertEqual(shell_exit_code("exit code 0\nfine"), 0)
        self.assertEqual(shell_exit_code("exit code 2\nboom"), 2)
        self.assertEqual(shell_exit_code("error: command timed out after 30s"), -1)
        self.assertIsNone(shell_exit_code("just text"))
        self.assertFalse(shell_failed("exit code 0\nfine"))
        self.assertTrue(shell_failed("exit code 2\nboom"))
        self.assertTrue(shell_failed("error: command timed out after 30s"))

    def test_powershell_exit_1_with_a_passing_summary_is_not_a_failure(self):
        self.assertFalse(shell_failed(POWERSHELL_PASS))
        self.assertTrue(shell_failed(UNITTEST_FAIL))
        self.assertTrue(shell_failed("exit code 1\n3 failed, 2 passed in 0.5s"))
        self.assertFalse(shell_failed("exit code 1\n5 passed in 0.5s"))

    def test_passing_test_rules(self):
        self.assertTrue(passing_test(POWERSHELL_PASS, "python -m unittest", "Run the tests"))
        self.assertFalse(passing_test(UNITTEST_FAIL, "python -m unittest", "Run the tests"))
        # A clean exit counts only when the step names the program, the script, or a backticked command.
        self.assertTrue(passing_test("exit code 0\nok", "node build.js", "Verify node starts"))
        self.assertTrue(passing_test("exit code 0\nok", "python tests/run.py", "Check that run.py works"))
        self.assertTrue(passing_test("exit code 0\nok", "make all", "Check with `make all`"))
        self.assertFalse(passing_test("exit code 0\nok", "dir", "Run the tests"))
        self.assertFalse(passing_test("exit code 1\nbad", "node build.js", "Verify node starts"))

    def test_summary_finder_still_works(self):
        self.assertEqual(find_test_summary("Ran 28 tests in 1.2s\n\nOK"), "Ran 28 tests: OK")
        self.assertEqual(find_test_summary("5 passed in 0.1s"), "5 passed")

    def test_engine_still_exports_the_moved_names(self):
        from trigami.mcpserver import engine
        from trigami import evidence
        self.assertIs(engine.snapshot, evidence.snapshot)
        self.assertIs(engine.find_test_summary, evidence.find_test_summary)
        self.assertIs(engine.diff_snapshots, evidence.diff_snapshots)

    def test_the_gate_snapshot_skips_the_harness_and_git_folders(self):
        from trigami.evidence import GATE_SKIP_DIRS, snapshot
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for d in (".trigami", ".git", "src"):
                (root / d).mkdir()
                (root / d / "f.txt").write_text("x")
            snap, complete = snapshot(root, GATE_SKIP_DIRS)
            self.assertTrue(complete)
            self.assertEqual(sorted(snap), ["src/f.txt"])


class GateUnitTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.gate = Gate(self.root)

    def open_plan(self, *steps):
        self.gate.plan_changed(list(steps), [False] * len(steps), "set")

    def test_check_off_without_a_tool_call_is_refused(self):
        self.open_plan("Look at the folder")
        why = self.gate.check_done(1, "Look at the folder")
        self.assertTrue(why.startswith("error: step 1 cannot be marked done yet"), why)
        self.gate.on_result("list_dir", {"path": "."}, "ok", "a.txt")
        self.assertIsNone(self.gate.check_done(1, "Look at the folder"))

    def test_plan_decide_remember_and_failed_calls_do_not_count(self):
        self.open_plan("Look at the folder")
        for name in ("plan", "decide", "remember", "forget"):
            self.gate.on_result(name, {}, "ok", "fine")
        self.gate.on_result("read_file", {"path": "x"}, "ok", "error: no such file")
        self.gate.on_result("shell", {"command": "dir"}, "denied", "DENIED: no")
        self.assertEqual(self.gate.calls, 0)
        self.assertIsNotNone(self.gate.check_done(1, "Look at the folder"))

    def test_a_write_step_needs_a_changed_file(self):
        self.open_plan("Write the parser")
        self.gate.on_result("write_file", {"path": "p.py"}, "ok", "wrote p.py")  # the tool claims success, disk unchanged
        self.assertIn("no project file has changed", self.gate.check_done(1, "Write the parser"))
        (self.root / "p.py").write_text("x = 1")
        self.gate.on_result("write_file", {"path": "p.py"}, "ok", "wrote p.py")
        self.assertIsNone(self.gate.check_done(1, "Write the parser"))

    def test_changes_inside_the_harness_folder_do_not_count(self):
        self.open_plan("Write the notes")
        (self.root / ".trigami").mkdir()
        (self.root / ".trigami" / "PLAN.md").write_text("x")
        self.gate.on_result("shell", {"command": "echo"}, "ok", "exit code 0\n")
        self.assertIn("no project file has changed", self.gate.check_done(1, "Write the notes"))

    def test_a_test_step_needs_a_passing_summary(self):
        self.open_plan("Run the tests")
        self.gate.on_result("shell", {"command": "dir"}, "ok", "exit code 0\nfiles")
        self.assertIn("no passing test run", self.gate.check_done(1, "Run the tests"))
        self.gate.on_result("shell", {"command": "python -m unittest"}, "ok", UNITTEST_FAIL)
        self.assertIn("failed", self.gate.check_done(1, "Run the tests"))
        self.gate.on_result("shell", {"command": "python -m unittest"}, "ok", POWERSHELL_PASS)
        self.assertIsNone(self.gate.check_done(1, "Run the tests"))
        self.assertFalse(self.gate.last_shell_failed())

    def test_a_failure_after_a_pass_blocks_the_mark(self):
        self.open_plan("Verify the output")
        self.gate.on_result("shell", {"command": "python -m unittest"}, "ok", POWERSHELL_PASS)
        self.gate.on_result("shell", {"command": "python -m unittest"}, "ok", UNITTEST_FAIL)
        self.assertIn("failed", self.gate.check_done(1, "Verify the output"))

    def test_marking_a_step_opens_the_next_one_from_that_moment(self):
        self.open_plan("Read a", "Read b")
        self.gate.on_result("read_file", {"path": "a.txt"}, "ok", "hello")
        self.assertIsNone(self.gate.check_done(1, "Read a"))
        self.gate.plan_changed(["Read a", "Read b"], [True, False], "done")
        self.assertIsNotNone(self.gate.check_done(2, "Read b"))  # the one call was spent on step 1
        self.gate.on_result("read_file", {"path": "a.txt"}, "ok", "hello")
        self.assertIsNone(self.gate.check_done(2, "Read b"))

    def test_plan_set_cannot_drop_open_steps(self):
        old = ["One", "Two", "Three"]
        msg = self.gate.check_plan_set(old, [True, False, False], ["Three"])
        self.assertTrue(msg.startswith("error: the new plan drops open steps 2 (2. Two)"), msg)
        self.assertIn("drop:", msg)  # the refusal says how to make an acceptable plan
        self.assertIsNone(self.gate.check_plan_set(old, [True, False, False], ["Three"], {2}, "not needed"))
        self.assertIsNone(self.gate.check_plan_set(old, [True, False, False], ["Three", "Two", "Four"]))  # renumbering
        self.assertIsNone(self.gate.check_plan_set(old, [True, True, True], ["Something else"]))  # all done: free

    def test_plan_set_may_reword_split_or_merge_open_steps(self):
        old = ["Fix the client UI so the board renders and fits a phone", "Fix the broken test file and run all tests",
               "Write the README"]
        done = [False, False, False]
        # reworded and split: not shorter
        self.assertIsNone(self.gate.check_plan_set(old, done, [
            "1. Implement client UI and README (board renders, phone layout)", "2. Write tests and run them", "3. Fix failures"]))
        # merged: two steps into one that still names their work
        self.assertIsNone(self.gate.check_plan_set(old, done, [
            "Fix the client UI so the board renders on a phone, write the README", "Fix the broken test file and run all tests"]))
        # punctuation, numbering and case only
        self.assertIsNone(self.gate.check_plan_set(["Run the tests."], [False], ["1) run the TESTS"]))
        # silently losing work is still refused
        self.assertIsNotNone(self.gate.check_plan_set(old, done, ["Deploy to production"]))

    def test_final_problem(self):
        self.assertIsNone(self.gate.final_problem())
        self.open_plan("One", "Two")
        kind, text = self.gate.final_problem()
        self.assertEqual(kind, "open_steps")
        self.assertIn("1. One", text)
        self.gate.plan_changed(["One", "Two"], [True, True], "done")
        self.assertIsNone(self.gate.final_problem())
        self.gate.on_result("shell", {"command": "python run.py"}, "ok", "exit code 1\nTraceback")
        kind, text = self.gate.final_problem()
        self.assertEqual(kind, "failed_shell")
        self.assertIn("python run.py", text)
        self.assertEqual(text, GATE_FAILED_SHELL.format(command="python run.py"))

    def test_asks_the_user_stays_importable_from_the_runner(self):
        from trigami.ui import runner
        self.assertIs(runner._asks_the_user, asks_the_user)
        self.assertTrue(asks_the_user("Done with part one.\n\nWhich file should I use next?"))
        self.assertFalse(asks_the_user("Checked the tools.\n\nI will carry on and report when it ends."))


class GateAgentTests(GateCase):
    def test_off_by_default(self):
        provider = ScriptProvider(plan_set("One"), plan_done(1), say("Done."))
        res = self.agent(provider).run("do one")
        self.assertEqual(res.status, "done")
        self.assertFalse(self.gate_rows())

    def test_a_refused_done_is_an_error_line_and_the_run_goes_on(self):
        provider = ScriptProvider(
            plan_set("Create x.txt"), plan_done(1), plan_done(1), plan_done(1),  # refused three times: not a loop
            call("write_file", path="x.txt", content="hi"), plan_done(1), say("Created x.txt."))
        res = self.agent(provider, gate=Gate()).run("create x.txt")
        self.assertEqual(res.status, "done", res.final)
        self.assertEqual(res.final, "Created x.txt.")
        plan_results = [str(m["content"]) for m in res.messages if m.get("role") == "tool"]
        self.assertEqual(sum(r.startswith("error: step 1 cannot be marked done yet") for r in plan_results), 3)
        self.assertTrue(any(r.startswith("Step 1 marked done") for r in plan_results))
        self.assertFalse([d for k, d in self.events if k == "loop"])
        decisions = [r["verdict"] for r in self.gate_rows()]
        self.assertEqual(decisions.count("done_refused"), 3)
        self.assertEqual(decisions.count("done_ok"), 1)
        self.assertTrue([d for k, d in self.events if k == "gate" and d["decision"] == "done_refused"])

    def test_a_final_with_open_steps_gets_a_corrective_and_continues(self):
        provider = ScriptProvider(
            plan_set("Create x.txt", "Report what is in a.txt"),
            call("write_file", path="x.txt", content="hi"), plan_done(1),
            say("All finished."),  # step 2 is still open
            call("read_file", path="a.txt"), plan_done(2),
            say("a.txt says hello from a."))
        res = self.agent(provider, gate=Gate()).run("create x.txt and report a.txt")
        self.assertEqual((res.status, res.final), ("done", "a.txt says hello from a."))
        self.assertIn("these plan steps are not done", self.user_messages(provider, 4))
        self.assertIn("2. Report what is in a.txt", self.user_messages(provider, 4))
        held = [r for r in self.gate_rows() if r["verdict"] == "final_held"]
        self.assertEqual(len(held), 1)

    def test_a_final_that_asks_the_user_is_not_held(self):
        provider = ScriptProvider(plan_set("Create x.txt", "Report"), say("Which folder should I put x.txt in?"))
        res = self.agent(provider, gate=Gate()).run("create x.txt")
        self.assertEqual(res.status, "done")
        self.assertEqual(len(provider.calls), 2)
        self.assertFalse([r for r in self.gate_rows() if r["verdict"] == "final_held"])

    def test_at_most_two_correctives_a_run(self):
        provider = ScriptProvider(plan_set("Create x.txt"), say("Done."), say("Really done."), say("Finished."))
        res = self.agent(provider, gate=Gate()).run("create x.txt")
        self.assertEqual((res.status, res.final), ("done", "Finished."))
        self.assertEqual(len(provider.calls), 4)  # the plan call plus three answers
        self.assertEqual(len([r for r in self.gate_rows() if r["verdict"] == "final_held"]), 2)

    def test_a_failed_last_shell_command_holds_the_final(self):
        gate = Gate()
        provider = ScriptProvider(call("shell", command="exit 3"), say("All good."),
                                  call("shell", command="echo fixed"), say("It works now."))
        res = self.agent(provider, gate=gate).run("run the script")
        self.assertEqual((res.status, res.final), ("done", "It works now."))
        self.assertIn("the last command you ran failed", self.user_messages(provider, 2))

    def test_plan_set_that_drops_open_steps_is_refused(self):
        provider = ScriptProvider(plan_set("One", "Two", "Three"), plan_set("Four"),
                                  say("Stopping."), say("Stopping."), say("Stopping."))
        res = self.agent(provider, gate=Gate()).run("do things")
        tool_msgs = [str(m["content"]) for m in res.messages if m.get("role") == "tool"]
        self.assertTrue(any(m.startswith("error: the new plan drops open steps 1, 2, 3") for m in tool_msgs), tool_msgs)
        self.assertTrue([r for r in self.gate_rows() if r["verdict"] == "plan_set_refused"])

    def test_audit_rows_are_redacted_and_carry_the_step(self):
        gate = Gate()
        gate.audit = self.agent(ScriptProvider()).executor.audit
        gate.note("done_refused", step=2, reason="password=hunter2 was used")
        row = self.gate_rows()[0]
        self.assertEqual(row["args"]["step"], 2)
        self.assertEqual(row["verdict"], "done_refused")
        self.assertNotIn("hunter2", row["reason"])


if __name__ == "__main__":
    unittest.main()
