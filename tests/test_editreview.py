"""Real agent, policy, guard and file tools. No inference endpoints or production workspaces."""
import dataclasses
import json
from unittest.mock import patch

from trigami import outcomes, review
from trigami.executor import ToolResult
from trigami.gate import Gate
from .gate_helpers import GateCase, ScriptProvider, call, say
from .ui_harness import GuiCase
from .stub_server import OPENAI_PATH, oa_calls, oa_text

BAD = "function count(id) { const counts = {}; return counts[id] || 0; }\n"
GOOD = "function count(id) { const counts = Object.create(null); return counts[id] || 0; }\n"
PASS = "exit code 0\nexamples.json 4/4 passed. Failures zero based []\nmore.json 4/4 passed."
FAIL = "exit code 0\nexamples.json 3/4 passed. Failures zero based [2]\nmore.json 4/4 passed."
DONE = say("All tests passed.")
CMD = call("shell", command="node test.js")


def write(text, name="index.js"):
    return call("write_file", path=name, content=text)


def edit(old, new, name="index.js"):
    return call("edit_file", path=name, old_text=old, new_text=new)


class FinalChecks(GateCase):
    def make(self, *turns, results=(), virtual=False, cap=None, enabled=True, text=False):
        if text:
            turns = [say(json.dumps({"tool": t.tool_calls[0].name, "args": t.tool_calls[0].arguments}))
                     if t.tool_calls else t for t in turns]
        self.model = ScriptProvider(*turns)
        agent = self.agent(self.model, gate=Gate(self.root), review=enabled, max_steps=cap or len(turns),
                           stall_steps=30)
        agent.extend_budget = False
        if text:
            agent._base_mode = "text"
        self.shells = []
        iterator = iter(results)

        def run(args):
            self.shells.append(args["command"])
            return next(iterator, "exit code 2\nunexpected call")

        if virtual:
            execute = agent.executor.run

            def adapter(tool, args):
                if tool == "shell":
                    return ToolResult("ok", run(args))
                return execute(tool, args)
            agent.executor.run = adapter
        else:
            specs = agent.executor.toolbox.specs
            specs["shell"] = dataclasses.replace(specs["shell"], func=run)
        self.a = agent
        return agent

    def play(self, *turns, **kwargs):
        return self.make(*turns, **kwargs).run("Implement the counter in the project and run its tests.")

    def test_clean_one_check_no_extra_call(self):
        res = self.play(write(GOOD), CMD, DONE, results=[PASS], cap=8)
        self.assertEqual((res.status, res.facts.get("tests")), ("done", "passed"), res.final)
        self.assertEqual(len(self.model.calls), 3)
        self.assertEqual(len(self.a.gate.shells), 1)
        self.assertEqual(res.facts["edit_review"]["attempts"], 0)

    def test_virtual_partial_even_if_last_line_green(self):
        res = self.play(write(GOOD), CMD, DONE, results=[FAIL], virtual=True)
        self.assertEqual(res.status, "tests_failed", res.final)
        self.assertIn("1 failed", res.final)
        self.assertNotIn("All tests passed", res.final)
        self.assertEqual(self.shells, ["node test.js"])

    def test_repair_after_late_regression_and_counts_only(self):
        outcomes.change(self.root, dict(op="settings", enabled=True, days=7))
        token = outcomes.start(self.root, "a00000000001")
        res = self.play(write("const value=2; // private_marker"), CMD, edit("value=2", "value=3"), DONE,
                        edit("value=3", "value=2"), results=[PASS, FAIL, PASS])
        outcomes.finish(token, res.status, res.final, self.a)
        row = outcomes.review(self.root)["runs"][0]
        self.assertEqual(self.shells, ["node test.js"] * 3)
        self.assertEqual(res.facts.get("tests"), "passed", res.final)
        m = res.facts["edit_review"]
        self.assertEqual((m["regressions"], m["checks"], m["attempts"], m["repairs"], m["recovered"]), (1, 2, 1, 1, 1))
        self.assertEqual(row["edit_review"], m)
        self.assertTrue(row["green"])
        self.assertNotIn("private_marker", json.dumps(row))
        self.assertNotIn("index.js", json.dumps(row))
        self.assertTrue(all(type(x) is int for x in m.values()))

    def test_plain_object_edge_even_after_passing_tests(self):
        res = self.play(write(BAD), CMD, DONE, edit("= {}", "= Object.create(null)"), results=[PASS, PASS], text=True)
        self.assertIn("constructor", self.user_messages(self.model, -1))
        self.assertEqual((self.root / "index.js").read_text(), GOOD)
        self.assertEqual(res.facts["edit_review"]["recovered"], 1, res.final)

    def test_bad_repair_is_terminal(self):
        res = self.play(write("const x=1"), CMD, DONE, edit("x=1", "x=3"), results=[FAIL, FAIL], cap=15)
        self.assertEqual(res.status, "tests_failed", res.final)
        self.assertEqual(len(self.model.calls), 4)
        self.assertEqual(len(self.shells), 2)
        self.assertEqual(res.facts["edit_review"]["recovered"], 0)

    def test_cannot_change_tests_or_run_an_extra_command(self):
        path = self.root / "test.js"
        path.write_text("const untouched=true;")
        res = self.play(write("const x=1"), CMD, DONE, edit("true", "false", "test.js"), results=[FAIL])
        self.assertEqual(path.read_text(), "const untouched=true;")
        self.assertEqual(res.status, "tests_failed")
        self.assertEqual(len(self.shells), 1)

    def test_zero_is_unverified(self):
        res = self.play(write(GOOD), CMD, DONE, results=["exit code 0\nRan 0 tests in 0.02s\nOK"])
        self.assertIn("No tests ran", res.final)
        self.assertNotEqual(res.facts.get("tests"), "passed")
        self.assertNotIn("All tests passed", res.final)

    def test_budget_ending_checks_final_edit_without_calling_model(self):
        res = self.play(write(GOOD), CMD, edit("|| 0", "|| 1"), results=[PASS, FAIL])
        self.assertEqual(res.status, "budget", res.final)
        self.assertEqual(len(self.model.calls), 3)
        self.assertEqual(len(self.shells), 2)
        self.assertIn("1 failed", res.final)
        self.assertEqual(res.facts["tests"], "failed")

    def test_syntax_at_last_step(self):
        res = self.play(write("def f(:\n", "app.py"), DONE)
        self.assertEqual(res.status, "tests_failed")
        self.assertIn("syntax error on line 1", res.final)

    def test_no_replay_of_composite(self):
        cmd = call("shell", command="node test.js; echo ok")
        res = self.play(write(GOOD), cmd, edit("|| 0", "|| 1"), DONE, results=[PASS])
        self.assertEqual(len(self.shells), 1)
        self.assertIn("Not verified", res.final)

    def test_no_overwrite_of_concurrent_change(self):
        a = self.make(write("const x=1"), CMD, DONE, edit("x=1", "x=3"), results=[FAIL])
        chat = self.model.chat

        def change(*args, **kw):
            if len(self.model.calls) == 3:
                (self.root / "index.js").write_text("const x=1; // user edit")
            return chat(*args, **kw)
        self.model.chat = change
        res = a.run("Implement the counter.")
        self.assertIn("user edit", (self.root / "index.js").read_text())
        self.assertEqual(res.facts["edit_review"]["repairs"], 0)

    def test_disabled_and_non_code_fast_paths(self):
        res = self.play(write(BAD), CMD, DONE, results=[PASS], enabled=False)
        self.assertNotIn("edit_review", res.facts)
        res = self.play(write("note", "notes.txt"), say("Saved."))
        self.assertNotIn("edit_review", res.facts)
        self.assertFalse(self.shells)

    def test_no_false_alarm_for_guarded_or_quoted_lookup(self):
        for text in [GOOD, "// " + BAD, json.dumps(BAD), BAD.replace("return", "if (!Object.hasOwn(counts,id)) return 0; return")]:
            self.assertEqual(review.diagnostic("a.js", text), ("", ""))

    def test_diagnostic_exception_fails_closed(self):
        with patch("trigami.review.diagnostic", side_effect=ValueError):
            res = self.play(write(GOOD), CMD, DONE, results=[PASS])
        self.assertIn("Not verified", res.final)
        self.assertNotEqual(res.facts.get("tests"), "passed")

    def test_denied_rerun_never_retried(self):
        a = self.make(write(GOOD), CMD, edit("|| 0", "|| 1"), DONE, results=[PASS])
        execute = a.executor.run
        tries = []

        def deny(tool, args):
            if tool == "shell":
                tries.append(tool)
                if len(tries) > 1:
                    return ToolResult("declined", "not approved")
            return execute(tool, args)
        a.executor.run = deny
        res = a.run("Implement the counter and test it.")
        self.assertIn("blocked", res.final)
        self.assertEqual(len(tries), 2)
        self.assertFalse(a.gate.tests_green())

    def test_supports_named_project_test_without_prior_invocation(self):
        (self.root / "test.js").write_text("// existing check")
        a = self.make(write(GOOD), DONE, results=[PASS], cap=6)
        res = a.run("Implement the counter and run node test.js.")
        self.assertEqual(self.shells, ["node test.js"])
        self.assertEqual(res.facts.get("tests"), "passed", res.final)
        self.assertEqual(len(self.model.calls), 2)

    def test_do_not_run_respected(self):
        (self.root / "test.js").write_text("// existing check")
        a = self.make(write(GOOD), DONE)
        res = a.run("Implement the counter. Do not run node test.js.")
        self.assertFalse(self.shells)
        self.assertIn("Not verified", res.final)

    def test_environment_error_no_repair(self):
        res = self.play(write(GOOD), CMD, DONE, results=["exit code 1\nError: Cannot find module 'C:/missing/test.js'"], cap=8)
        self.assertEqual(len(self.model.calls), 3)
        self.assertEqual(res.facts["edit_review"]["attempts"], 0)
        self.assertIn("unavailable", res.final)

    def test_original_fail_not_overruled_by_different_passing_suite(self):
        res = self.play(write(GOOD), CMD, call("shell", command="npm test"), DONE, results=[FAIL, PASS])
        self.assertEqual(res.status, "tests_failed", res.final)
        self.assertFalse(self.a.gate.tests_green())

    def test_smaller_pass_not_a_recovery(self):
        res = self.play(write("const x=1"), CMD, DONE, edit("x=1", "x=3"), results=[FAIL, "exit code 0\n3/3 passed"])
        self.assertEqual(res.facts["edit_review"]["recovered"], 0)
        self.assertIn("Not verified", res.final)

    def test_repair_attempt_cannot_issue_second_tool(self):
        first = edit("x=1", "x=3")
        first.tool_calls.extend(call("shell", command="npm test").tool_calls)
        res = self.play(write("const x=1"), CMD, DONE, first, results=[FAIL, PASS])
        self.assertEqual(self.shells, ["node test.js"] * 2)
        self.assertEqual(res.facts["edit_review"]["repairs"], 1)

    def test_prior_attempt_and_time_limit(self):
        for option in ("carry", "time"):
            with self.subTest(option=option):
                a = self.make(write(BAD, option + ".js"), CMD, DONE, results=[PASS], cap=6)
                if option == "carry":
                    a.base = {"repair_used": True, "snap": None, "sha": ""}
                else:
                    a.time_limit = (0.0, 0.1)
                res = a.run("Implement the counter.")
                self.assertEqual(res.facts["edit_review"]["attempts"], 0)
                self.assertIn("Unverified edge case", res.final)

    def test_finish_menu_rejects_stale_and_zero(self):
        from trigami.finishcheck import build_menu
        self.play(write(GOOD), CMD, edit("|| 0", "|| 1"), DONE, results=[PASS, "exit code 0\n0/0 passed"])
        menu = build_menu(self.a.gate, self.root, ["index.js"])
        self.assertFalse(menu.items["E1"].ok)
        self.assertFalse(menu.items["E2"].ok)

    def test_review_and_finish_check_share_evidence(self):
        from .test_build74_finish_check import FcModel
        from tempfile import TemporaryDirectory
        from pathlib import Path
        a = self.make(results=[FAIL, PASS], cap=10)
        model = FcModel([write("const x=1"), CMD, DONE, edit("x=1", "x=3")], ["R1 | counter | E2"])
        a.provider = model
        with TemporaryDirectory() as home:
            a.help_home = Path(home)
            res = a.run("Implement the counter.")
        self.assertEqual(len(model.fc_calls), 1, res.final)
        self.assertEqual(len(model.calls), 4)
        self.assertEqual(res.facts["tests"], "passed")

    def test_real_plan_does_not_skip_final_regression(self):
        from .gate_helpers import plan_set, plan_done
        res = self.play(plan_set("Write index.js"), write(GOOD), plan_done(1), CMD, edit("|| 0", "|| 1"), DONE,
                        edit("|| 1", "|| 0"), results=[PASS, FAIL, PASS])
        self.assertEqual(self.a.gate.steps, ["Write index.js"])
        self.assertEqual(res.facts["edit_review"]["recovered"], 1, res.final)

    def test_separate_safe_map_does_not_mask_a_risky_lookup(self):
        text = "const ok=Object.create(null), bins=input&&input.bins||{};\nreturn bins[row.key]||0;"
        self.assertEqual(review.diagnostic("file.js", text)[0], "risk")
        self.assertEqual(review.diagnostic("file.js", text.replace("bins[row.key]", "ok[row.key]"))[0], "")


class DesktopReview(GuiCase):
    def test_dashboard_runs_one_repair_without_a_plan(self):
        from trigami import run_tuning
        run_tuning.save(self.home, run_tuning.RunTuning(finish_check=False))
        self.c.put("/api/outcomes", dict(op="settings", enabled=True, days=7))
        self.stub.queue(OPENAI_PATH, oa_calls(("a", "write_file", {"path": "counter.py", "content": "x = ("})),
                        oa_text("Done."), oa_calls(("b", "edit_file", {"path": "counter.py", "old_text": "x = (", "new_text": "x = 1"})))
        self.run_task("Implement counter.py")
        self.finish_run()
        self.assertEqual((self.ws / "counter.py").read_text(encoding="utf-8-sig"), "x = 1")
        row = self.c.get("/api/outcomes")[2]["runs"][0]
        self.assertEqual(row["edit_review"]["repairs"], 1)
        self.assertFalse(row["green"])  # valid Python alone doesn't prove correctness
        self.assertEqual(len(self.chat_requests()), 3)
