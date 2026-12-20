"""The review pass (build 27): verdict parsing, the diff since the task started, and the Agent loop around it."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from trigami.gate import Gate
from trigami.review import (
    MAX_REVIEW_CYCLES, REVIEW_SYSTEM, capture_base, collect_diff, parse_verdict,
)

from .gate_helpers import GateCase, ScriptProvider, call, plan_done, plan_set, say


class VerdictTests(unittest.TestCase):
    def test_pass_and_fail(self):
        self.assertEqual(parse_verdict("PASS").kind, "pass")
        self.assertEqual(parse_verdict("**PASS** looks right").kind, "pass")
        v = parse_verdict("FAIL\nstep 2: the file is empty\nStep 3 - tests were never run\nthanks")
        self.assertEqual(v.kind, "fail")
        self.assertEqual(v.reasons, {2: "the file is empty", 3: "tests were never run"})

    def test_unparseable_is_no_verdict(self):
        for text in ("", "   \n", "Looks fine to me", "Maybe PASS", "The result: FAIL"):
            self.assertEqual(parse_verdict(text).kind, "none", text)


class DiffTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()

    def test_snapshot_fallback_shows_new_and_changed_text_and_deleted_names(self):
        (self.root / "keep.txt").write_text("one")
        (self.root / "gone.txt").write_text("bye")
        base = capture_base(self.root)
        self.assertEqual(base["sha"], "")
        self.assertEqual(collect_diff(self.root, base), "")  # nothing changed yet
        (self.root / "keep.txt").write_text("one and more")
        (self.root / "new.py").write_text("print('hi')\n")
        (self.root / "gone.txt").unlink()
        (self.root / ".trigami").mkdir()
        (self.root / ".trigami" / "PLAN.md").write_text("harness state")
        diff = collect_diff(self.root, base)
        self.assertIn("new.py", diff)
        self.assertIn("print('hi')", diff)
        self.assertIn("one and more", diff)
        self.assertIn("deleted files", diff)
        self.assertIn("gone.txt", diff)
        self.assertNotIn("harness state", diff)

    def test_the_diff_is_clipped(self):
        base = capture_base(self.root)
        (self.root / "big.txt").write_text("x" * 50_000)
        diff = collect_diff(self.root, base, 2000)
        self.assertLessEqual(len(diff), 2200)
        self.assertIn("not shown", diff)

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    @patch.dict(os.environ, GIT_CONFIG_COUNT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    def test_git_diff_against_the_start_commit(self):
        def git(*a):
            subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@localhost", *a], cwd=self.root,
                           check=True, capture_output=True)
        git("init")
        (self.root / "app.py").write_text("print(1)\n")
        git("add", "-A")
        git("commit", "-m", "start")
        base = capture_base(self.root)
        self.assertEqual(len(base["sha"]), 40)
        (self.root / "app.py").write_text("print(2)\n")
        (self.root / "extra.py").write_text("print(3)\n")
        diff = collect_diff(self.root, base)
        self.assertIn("-print(1)", diff)
        self.assertIn("+print(2)", diff)
        self.assertIn("extra.py", diff)

    def test_git_failure_falls_back_to_the_snapshot(self):
        base = capture_base(self.root)
        base["sha"] = "0" * 40  # a commit that does not exist: git diff fails
        (self.root / "a.txt").write_text("hello")
        self.assertIn("hello", collect_diff(self.root, base))


class ReviewAgentTests(GateCase):
    def agent(self, provider, **kw):
        # Build 42: a small change skips the reviewer unless light checks are off. These tests are about the pass itself.
        kw.setdefault("light_checks", False)
        return super().agent(provider, **kw)

    def reviewer_calls(self, provider):
        return [m for m, tools in provider.calls if m and m[0].get("content") == REVIEW_SYSTEM]

    def work(self, *tail):
        """A model that makes x.txt, marks the step done, and finishes, then whatever `tail` says."""
        return [plan_set("Create x.txt"), call("write_file", path="x.txt", content="first"), plan_done(1),
                say("Created x.txt."), *tail]

    def test_off_by_default_even_with_a_gate(self):
        provider = ScriptProvider(*self.work())
        res = self.agent(provider, gate=Gate()).run("create x.txt")
        self.assertEqual(res.status, "done")
        self.assertFalse(self.reviewer_calls(provider))

    def test_pass_ends_the_run_and_the_reviewer_saw_task_plan_and_diff(self):
        provider = ScriptProvider(*self.work(say("PASS")))
        agent = self.agent(provider, gate=Gate(), review=True)
        res = agent.run("create x.txt please")
        self.assertEqual((res.status, res.final), ("done", "Created x.txt."))
        (msgs,) = self.reviewer_calls(provider)
        self.assertEqual([m["role"] for m in msgs], ["system", "user"])
        self.assertIsNone([t for m, t in provider.calls if m[0].get("content") == REVIEW_SYSTEM][0])
        body = msgs[1]["content"]
        self.assertIn("create x.txt please", body)
        self.assertIn("[x] 1. Create x.txt", body)
        self.assertIn("x.txt", body)
        self.assertIn("first", body)
        self.assertEqual(agent.review_cycles, 1)
        self.assertEqual([r["verdict"] for r in self.gate_rows() if r["verdict"].startswith("review")], ["review_pass"])

    def test_fail_reopens_the_step_and_the_run_continues(self):
        provider = ScriptProvider(*self.work(
            say("FAIL\nstep 1: x.txt only says 'first'"),
            call("write_file", path="x.txt", content="the real content"), plan_done(1),
            say("Fixed x.txt."), say("PASS")))
        agent = self.agent(provider, gate=Gate(), review=True)
        res = agent.run("create x.txt")
        self.assertEqual((res.status, res.final), ("done", "Fixed x.txt."))
        self.assertEqual(agent.review_cycles, 2)
        plans = [d["steps"] for k, d in self.events if k == "plan"]
        self.assertTrue(any(not s[0]["done"] for s in plans[2:]), "the step was re-opened")
        self.assertIn("x.txt only says 'first'", self.user_messages(provider, 5))
        self.assertIn("Step 1 is open again", self.user_messages(provider, 5).replace("Steps 1 are", "Step 1 is"))
        self.assertEqual((self.root / "x.txt").read_text(), "the real content")
        # The re-opened step needed new work before it could be marked again.
        self.assertEqual(len([r for r in self.gate_rows() if r["verdict"] == "done_refused"]), 0)

    def test_a_reopened_step_cannot_be_marked_again_without_work(self):
        provider = ScriptProvider(*self.work(
            say("FAIL\nstep 1: not good enough"), plan_done(1),
            call("write_file", path="x.txt", content="better"), plan_done(1), say("Done again."), say("PASS")))
        res = self.agent(provider, gate=Gate(), review=True).run("create x.txt")
        self.assertEqual(res.status, "done")
        self.assertEqual(len([r for r in self.gate_rows() if r["verdict"] == "done_refused"]), 1)

    def test_review_cycles_are_capped(self):
        # Each rewrite has a different length: the snapshot diff compares size and modified time, and under load two
        # writes of equal size can share one clock tick, which made this test fail once in a full run (build 40).
        fail = "FAIL\nstep 1: still wrong"
        provider = ScriptProvider(
            plan_set("Create x.txt"), call("write_file", path="x.txt", content="1"), plan_done(1), say("Done."),
            say(fail),
            call("write_file", path="x.txt", content="22"), plan_done(1), say("Done 2."),
            say(fail),
            call("write_file", path="x.txt", content="333"), plan_done(1), say("Done 3."))
        agent = self.agent(provider, gate=Gate(), review=True)
        res = agent.run("create x.txt")
        self.assertEqual((res.status, res.final), ("done", "Done 3."))
        self.assertEqual(agent.review_cycles, MAX_REVIEW_CYCLES)
        self.assertEqual(len(self.reviewer_calls(provider)), 2)

    def test_cycles_carried_across_runs_are_honored(self):
        provider = ScriptProvider(*self.work())
        agent = self.agent(provider, gate=Gate(), review=True)
        agent.review_cycles = MAX_REVIEW_CYCLES
        res = agent.run("create x.txt")
        self.assertEqual(res.status, "done")
        self.assertFalse(self.reviewer_calls(provider))

    def test_an_unreadable_verdict_is_no_verdict(self):
        provider = ScriptProvider(*self.work(say("I think it is fine, nice work.")))
        res = self.agent(provider, gate=Gate(), review=True).run("create x.txt")
        self.assertEqual((res.status, res.final), ("done", "Created x.txt."))
        self.assertEqual([r["verdict"] for r in self.gate_rows() if r["verdict"].startswith("review")], ["review_none"])

    def test_unknown_step_numbers_reopen_nothing_but_the_reasons_are_sent(self):
        provider = ScriptProvider(*self.work(say("FAIL\nstep 9: made up"), say("Fixed."), say("PASS")))
        res = self.agent(provider, gate=Gate(), review=True).run("create x.txt")
        self.assertEqual((res.status, res.final), ("done", "Fixed."))
        self.assertIn("step 9: made up", self.user_messages(provider, 5))

    def test_no_review_when_nothing_changed_or_there_is_no_plan(self):
        provider = ScriptProvider(call("read_file", path="a.txt"), say("It says hello."))
        res = self.agent(provider, gate=Gate(), review=True).run("read a.txt")
        self.assertEqual(res.status, "done")
        provider = ScriptProvider(plan_set("Read a.txt"), call("read_file", path="a.txt"), plan_done(1), say("Read it."))
        res = self.agent(provider, gate=Gate(), review=True).run("read a.txt")
        self.assertEqual(res.status, "done")
        self.assertFalse(self.reviewer_calls(provider))

    def test_a_final_that_asks_the_user_is_not_reviewed(self):
        provider = ScriptProvider(plan_set("Create x.txt"), call("write_file", path="x.txt", content="1"), plan_done(1),
                                  say("Created it. Should I add a second file?"))
        res = self.agent(provider, gate=Gate(), review=True).run("create x.txt")
        self.assertEqual(res.status, "done")
        self.assertFalse(self.reviewer_calls(provider))


if __name__ == "__main__":
    unittest.main()
