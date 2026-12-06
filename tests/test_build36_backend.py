"""Build 36, the agent side: length-cut replies, write_file append, real progress, the look-up-then-escalate order,
the gate's wider evidence, the context meter and the tool-call envelope marking. Scripted providers only."""

import tempfile
import unittest
from pathlib import Path

from trigami import textmode
from trigami.agent import Agent, LENGTH_CUT_WRITE
from trigami.executor import Executor
from trigami.gate import Gate, validating_run
from trigami.policy import ALLOW, CONFIRM, Policy
from trigami.providers import AssistantTurn
from trigami.providers.base import ToolCall
from trigami.tools import Toolbox, validate_args
from trigami.track import ModelCallCtx, TrackConfig, Tracker, estimate_tokens

from .gate_helpers import GateCase, ScriptProvider, call, plan_done, plan_set, say


def cut(turn: AssistantTurn) -> AssistantTurn:
    turn.finish_reason = "length"
    return turn


class AppendTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.tb = Toolbox(self.root, trust_env=False)
        self.asked: list[str] = []
        self.ex = Executor(Policy(self.root), self.tb, lambda n, a, r: self.asked.append(r) or True)

    def test_the_append_flag_is_a_boolean_in_the_spec(self):
        spec = self.tb.specs["write_file"]
        self.assertEqual(spec.parameters["properties"]["append"]["type"], "boolean")
        self.assertEqual(validate_args(spec, {"path": "a", "content": "b", "append": True}), "")
        self.assertIn("boolean", validate_args(spec, {"path": "a", "content": "b", "append": "yes"}))

    def test_append_to_a_missing_file_creates_it_without_asking(self):
        res = self.ex.run("write_file", {"path": "big.py", "content": "part1\n", "append": True})
        self.assertEqual(res.status, "ok")
        self.assertEqual((self.root / "big.py").read_text(), "part1\n")
        self.assertEqual(self.asked, [])
        self.assertTrue(self.tb.created_by_this_run({"path": "big.py"}))

    def test_append_to_a_file_this_task_made_needs_no_click_and_keeps_it_the_tasks_own(self):
        self.ex.run("write_file", {"path": "big.py", "content": "part1\n"})
        res = self.ex.run("write_file", {"path": "big.py", "content": "part2\n", "append": True})
        self.assertEqual(res.status, "ok", res.text)
        self.assertIn("appended", res.text)
        res = self.ex.run("write_file", {"path": "big.py", "content": "part3\n", "append": True})
        self.assertEqual(res.status, "ok", res.text)
        self.assertEqual((self.root / "big.py").read_text(), "part1\npart2\npart3\n")
        self.assertEqual(self.asked, [])
        self.assertTrue(self.tb.created_by_this_run({"path": "big.py"}))  # the stored hash followed the append

    def test_append_to_another_existing_file_asks_like_an_overwrite_and_needs_a_read(self):
        (self.root / "old.txt").write_text("keep\n")
        res = self.ex.run("write_file", {"path": "old.txt", "content": "more\n", "append": True})
        self.assertIn("read old.txt first", res.text)  # same read-first rule as an overwrite
        self.assertEqual(self.asked, [])
        self.ex.run("read_file", {"path": "old.txt"})
        res = self.ex.run("write_file", {"path": "old.txt", "content": "more\n", "append": True})
        self.assertEqual(res.status, "ok", res.text)
        self.assertEqual(len(self.asked), 1)
        self.assertIn("add to the end of", self.asked[0])
        self.assertEqual((self.root / "old.txt").read_text(), "keep\nmore\n")
        self.assertFalse(self.tb.created_by_this_run({"path": "old.txt"}))  # still not the task's own file

    def test_policy_verdicts(self):
        pol = Policy(self.root)
        self.assertEqual(pol.check("write_file", {"path": "n.txt", "content": "x", "append": True}).verdict, ALLOW)
        (self.root / "e.txt").write_text("x")
        d = pol.check("write_file", {"path": "e.txt", "content": "x", "append": True})
        self.assertEqual((d.verdict, d.rule), (CONFIRM, "file.overwrite"))


class LengthCutTests(GateCase):
    def test_a_cut_write_file_call_is_not_run_and_the_model_is_told(self):
        provider = ScriptProvider(
            cut(call("write_file", path="big.py", content="x = 1\n" * 10)),
            say("ok, smaller parts"),
        )
        res = self.agent(provider).run("handle big.py")  # not a build/fix instruction: build 43 would push a no-work reply back
        self.assertFalse((self.root / "big.py").exists())
        self.assertEqual(res.status, "done")
        told = self.user_messages(provider, 1)
        self.assertIn(LENGTH_CUT_WRITE.format(path="big.py"), told)
        self.assertIn("write_file append=true", told)
        self.assertTrue([1 for k, d in self.events if k == "retry" and d.get("length")])

    def test_a_cut_reply_with_no_call_is_an_ordinary_final_answer(self):
        provider = ScriptProvider(cut(say("a long explanation that ran out of")))
        res = self.agent(provider).run("explain")
        self.assertEqual(res.status, "done")

    def test_cuts_count_against_the_malformed_limit(self):
        provider = ScriptProvider(*[cut(call("write_file", path="b.py", content="x")) for _ in range(5)])
        res = self.agent(provider).run("make b.py")
        self.assertEqual(res.status, "parse_failed")
        self.assertFalse((self.root / "b.py").exists())

    def test_text_mode_cut_names_the_path_from_the_cut_text(self):
        text = '```json\n{"tool": "write_file", "args": {"path": "src/app.py", "content": "import os\\nimport'
        provider = ScriptProvider(cut(AssistantTurn(text=text)), say("fine"))
        executor = Executor(Policy(self.root), Toolbox(self.root, trust_env=False), lambda *a: True)
        agent = Agent(provider, executor, tool_mode="text", on_event=lambda k, d: self.events.append((k, d)))
        res = agent.run("handle app.py")
        self.assertEqual(res.status, "done")
        self.assertIn("src/app.py", self.user_messages(provider, 1))
        self.assertFalse((self.root / "src" / "app.py").exists())


class RealProgressTests(GateCase):
    def make(self):
        a = self.agent(ScriptProvider())
        a.provider.note_stuck_hint = lambda: self.hints.append(1)
        a.executor.toolbox.specs.pop("web_search", None)
        return a

    def setUp(self):
        super().setUp()
        self.hints: list[int] = []

    def test_files_written_count_as_progress_so_no_false_stall(self):
        a = self.make()
        for i in range(8):
            a._note_progress("write_file", "ok", f"wrote 10 bytes to f{i}.py", {"path": f"f{i}.py", "content": f"x={i}"})
        self.assertEqual(self.hints, [])
        self.assertFalse([1 for k, d in self.events if k == "warning"])

    def test_the_same_bytes_written_again_do_not_count(self):
        a = self.make()
        for _ in range(7):
            a._note_progress("write_file", "ok", "wrote 3 bytes", {"path": "f.py", "content": "x=1"})
        self.assertEqual(len(self.hints), 1)

    def test_a_check_newly_passing_counts_once(self):
        a = self.make()
        out = "exit code 0\nRan 3 tests in 0.1s\n\nOK"
        a._note_progress("shell", "ok", out, {"command": "python -m unittest"})
        self.assertEqual(a._since_progress, 0)
        a._note_progress("shell", "ok", out, {"command": "python -m unittest"})  # the same command again: not new
        self.assertEqual(a._since_progress, 1)

    def test_six_steps_of_nothing_still_stall(self):
        a = self.make()
        for i in range(6):
            a._note_progress("shell", "ok", "exit code 0\nfine", {"command": f"echo {i}"})
        self.assertEqual(len(self.hints), 1)

    def test_a_tick_nudge_after_two_unticked_pieces_of_work_once_per_plan_state(self):
        a = self.make()
        a._plan_open = True
        a._note_progress("write_file", "ok", "wrote", {"path": "a.py", "content": "1"})
        self.assertEqual(a._nudges, [])
        a._note_progress("write_file", "ok", "wrote", {"path": "b.py", "content": "2"})
        self.assertEqual(len(a._nudges), 1)
        self.assertIn("mark it done", a._nudges[0])
        a._note_progress("write_file", "ok", "wrote", {"path": "c.py", "content": "3"})
        self.assertEqual(len(a._nudges), 1)

    def test_no_tick_nudge_without_an_open_plan(self):
        a = self.make()
        for i in range(3):
            a._note_progress("write_file", "ok", "wrote", {"path": f"{i}.py", "content": str(i)})
        self.assertEqual(a._nudges, [])


class EscalationOrderTests(GateCase):
    def test_look_it_up_first_then_the_fallback_with_a_warning(self):
        provider = ScriptProvider()
        agent = self.agent(provider)
        hints = []
        agent.provider.note_stuck_hint = lambda: hints.append(1)
        for _ in range(3):
            agent._note_progress("shell", "error", "error: ModuleNotFoundError: No module named 'fitz'", {"command": "python a.py"})
        self.assertEqual(hints, [])  # nudged to search instead
        self.assertEqual(len(agent._nudges), 1)
        self.assertIn("web_search", agent._nudges[0])
        self.assertIn("fetch_url", agent._nudges[0])
        self.assertIn("modulenotfounderror", agent._nudges[0].lower())
        self.assertFalse([1 for k, d in self.events if k == "warning"])
        for _ in range(3):  # build 48: the model ignored the nudge: it is repeated once before the fallback is asked
            agent._note_progress("shell", "error", "error: ModuleNotFoundError: No module named 'fitz'", {"command": "python a.py"})
        self.assertEqual((hints, len(agent._nudges)), ([], 2))
        for _ in range(3):
            agent._note_progress("shell", "error", "error: ModuleNotFoundError: No module named 'fitz'", {"command": "python a.py"})
        self.assertEqual(len(hints), 1)
        warnings = [d["message"] for k, d in self.events if k == "warning"]
        self.assertEqual(len(warnings), 1)
        self.assertIn("even after it was looked up", warnings[0])
        self.assertIn("fallback model", warnings[0])


class GateEvidenceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.gate = Gate(self.root)

    def plan(self, *steps):
        self.gate.plan_changed(list(steps), [False] * len(steps), "set")

    def test_steps_ticked_out_of_order_keep_their_earlier_openings(self):
        steps = ["Read a.txt", "Read b.txt", "Read c.txt"]
        (self.root / "a.txt").write_text("a")
        self.plan(*steps)
        self.gate.on_result("read_file", {"path": "a.txt"}, "ok", "a")
        self.assertIsNone(self.gate.check_done(3, steps[2], also_done={1, 2}))  # build 88: the last step is ticked with the earlier ones
        self.gate.plan_changed(steps, [False, False, True], "done")
        self.assertIsNone(self.gate.check_done(1, steps[0]))  # the work was done before step 3 was ticked
        self.assertIsNone(self.gate.check_done(2, steps[1]))

    def test_a_file_named_by_the_step_and_written_earlier_is_accepted(self):
        self.plan("Make the folder", "Write `reader.py`")
        (self.root / "reader.py").write_text("x = 1")
        self.gate.on_result("write_file", {"path": "reader.py", "content": "x = 1"}, "ok", "wrote 5 bytes")
        self.gate.plan_changed(["Make the folder", "Write `reader.py`"], [True, False], "done")  # reopens step 2 now
        self.assertIsNone(self.gate.check_done(2, "Write `reader.py`"))

    def test_a_step_naming_no_file_still_needs_fresh_work(self):
        self.plan("Write the parser", "Write the report")
        (self.root / "p.py").write_text("x")
        self.gate.on_result("write_file", {"path": "p.py", "content": "x"}, "ok", "wrote")
        self.gate.plan_changed(["Write the parser", "Write the report"], [True, False], "done")
        self.assertIn("no tool call", self.gate.check_done(2, "Write the report"))

    def test_a_built_file_from_a_command_counts_for_a_step_that_names_it(self):
        self.plan("Do the work", "Build dist/app.exe")
        self.gate.on_result("shell", {"command": "build"}, "ok", "exit code 0\nbuilt")
        (self.root / "dist").mkdir()
        (self.root / "dist" / "app.exe").write_text("MZ")
        self.gate.plan_changed(["Do the work", "Build dist/app.exe"], [True, False], "done")
        self.assertIsNone(self.gate.check_done(2, "Build dist/app.exe"))

    def test_an_earlier_passing_check_is_accepted_for_a_checking_step(self):
        self.plan("Do it", "Run the tests")
        self.gate.on_result("shell", {"command": "python -m unittest"}, "ok", "exit code 0\nRan 2 tests in 0.1s\n\nOK")
        self.gate.plan_changed(["Do it", "Run the tests"], [True, False], "done")
        self.assertIsNone(self.gate.check_done(2, "Run the tests"))

    def test_an_earlier_pass_followed_by_a_failure_is_not_accepted(self):
        self.plan("Do it", "Run the tests")
        self.gate.on_result("shell", {"command": "python -m unittest"}, "ok", "exit code 0\nRan 2 tests in 0.1s\n\nOK")
        self.gate.on_result("shell", {"command": "python -m unittest"}, "ok", "exit code 1\nRan 2 tests in 0.1s\n\nFAILED (failures=1)")
        self.gate.plan_changed(["Do it", "Run the tests"], [True, False], "done")
        self.assertIsNotNone(self.gate.check_done(2, "Run the tests"))

    def test_validating_runs(self):
        def rec(command, text, code=0):
            return {"command": command, "code": code, "text": text}
        self.assertTrue(validating_run(rec("python smoke_test.py", "exit code 0\nsmoke ok")))
        self.assertTrue(validating_run(rec("python tools/validate_build.py", "exit code 0\nall 12 fields valid")))
        # build 38a: "the process is running" is not proof for a launched program (it can be on an error dialog)
        self.assertFalse(validating_run(rec(".\\dist\\app.exe", "exit code 0\nprocess is running after 5s")))
        self.assertTrue(validating_run(rec(".\\dist\\app.exe --smoke-test", "exit code 0\nsmoke ok")))
        self.assertTrue(validating_run(rec("python run.py", "exit code 0\nvalidation passed")))
        self.assertFalse(validating_run(rec("python smoke_test.py", "exit code 1\nsmoke failed", 1)))
        self.assertFalse(validating_run(rec("python smoke_test.py", "exit code 0\nTraceback (most recent call last)")))
        self.assertFalse(validating_run(rec("dir", "exit code 0\nfiles")))
        self.assertFalse(validating_run(rec("echo hi", "exit code 0\nhi")))
        self.assertFalse(validating_run(rec("git checkout main", "exit code 0\nSwitched to branch")))

    def test_a_final_check_step_accepts_a_smoke_script_and_a_validator(self):
        self.plan("Run the smoke test and check the build")
        self.gate.on_result("shell", {"command": "python smoke_test.py"}, "ok", "exit code 0\nsmoke test passed")
        self.assertIsNone(self.gate.check_done(1, "Run the smoke test and check the build"))

    def test_a_plain_command_still_does_not_prove_a_checking_step(self):
        self.plan("Run the smoke test")
        self.gate.on_result("shell", {"command": "dir"}, "ok", "exit code 0\nfiles")
        self.assertIn("no passing test run", self.gate.check_done(1, "Run the smoke test"))


class PlanTickTests(GateCase):
    def test_several_steps_in_one_call(self):
        provider = ScriptProvider(
            plan_set("Write `a.md`", "Write `b.md`", "Say hi"),
            call("write_file", path="a.md", content="1"),
            call("write_file", path="b.md", content="2"),
            call("plan", action="done", steps="1-2"),
            call("read_file", path="a.txt"),
            plan_done(3),
            say("done"),
        )
        gate = Gate(self.root)
        res = self.agent(provider, gate=gate).run("do it")
        self.assertEqual(res.status, "done")
        plans = [d for k, d in self.events if k == "plan"]
        self.assertEqual([s["done"] for s in plans[-1]["steps"]], [True, True, True])

    def test_a_bad_steps_value_is_an_error_line(self):
        provider = ScriptProvider(plan_set("One", "Two"), call("plan", action="done", steps="x"), say("ok"), say("ok"), say("ok"))
        gate = Gate(self.root)
        agent = self.agent(provider, gate=gate)
        agent.run("t")
        self.assertIn("step numbers like 1,2,3", str(provider.calls[2][0]))


class ContextTests(GateCase):
    def test_the_old_ten_percent_warning_is_gone(self):
        big = "x" * 4000
        (self.root / "big.txt").write_text(big)
        provider = ScriptProvider(call("read_file", path="big.txt"), say("done"))
        self.agent(provider, input_budget=3000, context_window=3000).run("read it")
        self.assertFalse([1 for k, d in self.events if k == "warning" and "within 10%" in d.get("message", "")])

    def test_the_meter_divides_by_the_input_budget_compaction_uses(self):
        cfg = TrackConfig(context_window=8000, input_budget=6000, compact_at=70)
        events = []
        tr = Tracker("goal", 10, cfg, lambda k, d: events.append((k, d)))
        msgs = [{"role": "user", "content": "x" * 4000}]
        res = tr.before_model_call(ModelCallCtx(1, 10, msgs, None))
        data = [d for k, d in events if k == "context_pct"][0]
        self.assertEqual((data["window"], data["budget"], data["context_window"]), (6000, 6000, 8000))
        self.assertEqual(data["used"], estimate_tokens(msgs))
        self.assertEqual(data["pct"], round(data["used"] * 100 / 6000, 1))
        self.assertFalse(res.compact)
        tr2 = Tracker("goal", 10, cfg, lambda k, d: None)
        self.assertTrue(tr2.before_model_call(ModelCallCtx(1, 10, msgs, 4300)).compact)  # 4300 >= 70% of 6000, not of 8000
        self.assertFalse(Tracker("goal", 10, TrackConfig(context_window=8000, compact_at=70), lambda k, d: None)
                         .before_model_call(ModelCallCtx(1, 10, msgs, 4300)).compact)

    def test_context_pct_every_step(self):
        provider = ScriptProvider(call("read_file", path="a.txt"), call("read_file", path="a.txt"), say("done"))
        self.agent(provider, context_window=8000, input_budget=6000).run("read a")
        pcts = [d for k, d in self.events if k == "context_pct"]
        self.assertEqual(len(pcts), 3)
        self.assertTrue(all(d["window"] == 6000 for d in pcts))


class EnvelopeTests(GateCase):
    def toolbox(self):
        return Toolbox(self.root, trust_env=False)

    def test_a_constrained_call_is_an_envelope_with_no_prose(self):
        text = '{"tool": "read_file", "args": {"path": "a.txt"}}'
        self.assertEqual(textmode.envelope_info(text, self.toolbox(), constrained=True), ("", "call"))

    def test_a_fenced_call_keeps_the_prose_around_it(self):
        text = 'I will read the file.\n```json\n{"tool": "read_file", "args": {"path": "a.txt"}}\n```'
        self.assertEqual(textmode.envelope_info(text, self.toolbox()), ("I will read the file.", "call"))

    def test_a_final_object_is_its_answer(self):
        self.assertEqual(textmode.envelope_info('{"final": "All done."}', self.toolbox(), constrained=True),
                         ("All done.", "final"))

    def test_plain_prose_is_left_alone(self):
        self.assertEqual(textmode.envelope_info("Just talking.", self.toolbox()), ("Just talking.", ""))

    def test_the_model_event_marks_the_envelope(self):
        text = '{"tool": "read_file", "args": {"path": "a.txt"}}'
        provider = ScriptProvider(AssistantTurn(text=text), AssistantTurn(text='{"final": "ok"}'))
        provider.schema_ok = True
        executor = Executor(Policy(self.root), Toolbox(self.root, trust_env=False), lambda *a: True)
        agent = Agent(provider, executor, tool_mode="text", constrain_always=True,
                      on_event=lambda k, d: self.events.append((k, d)))
        res = agent.run("read a")
        self.assertEqual((res.status, res.final), ("done", "ok"))
        models = [d for k, d in self.events if k == "model"]
        self.assertEqual((models[0]["text"], models[0]["envelope"], models[0]["raw_chars"]), ("", "call", len(text)))
        self.assertEqual((models[1]["text"], models[1]["envelope"]), ("ok", "final"))
        constrain = [d for k, d in self.events if k == "constrain"]
        self.assertTrue(constrain and all(d.get("hidden") for d in constrain))

    def test_native_replies_carry_no_envelope_key(self):
        provider = ScriptProvider(say("hello"))
        self.agent(provider).run("hi")
        self.assertNotIn("envelope", [d for k, d in self.events if k == "model"][0])


if __name__ == "__main__":
    unittest.main()


class ReviewFixTests(GateCase):
    def test_a_length_cut_text_reply_is_a_cut_call_only_with_an_unfinished_object(self):
        executor = Executor(Policy(self.root), Toolbox(self.root, trust_env=False), lambda *a: True)
        agent = Agent(ScriptProvider(), executor, tool_mode="text")
        self.assertTrue(agent._cut_call(AssistantTurn(text='{"tool": "write_file", "args": {"path": "a", "content": "x')))
        self.assertFalse(agent._cut_call(AssistantTurn(text='The "tool" key names the function. It is done.')))
        self.assertFalse(agent._cut_call(AssistantTurn(text='Use {"tool": "x"} like this, then stop.')))

    def test_the_gate_reads_not_ok_and_no_errors_correctly(self):
        from trigami.gate import validating_run

        def rec(command, tail):
            return {"code": 0, "command": command, "text": "exit code 0\n" + tail}
        self.assertFalse(validating_run(rec("app.exe", "not ok")))
        self.assertTrue(validating_run(rec("app.exe", "ok")))
        self.assertTrue(validating_run(rec("python check.py", "no errors found")))
        self.assertTrue(validating_run(rec("python check.py", "0 errors found")))
        self.assertFalse(validating_run(rec("python check.py", "3 errors found")))

    def test_closing_a_session_survives_a_browser_that_will_not_close(self):
        from types import SimpleNamespace
        from trigami.session import Session
        closed = []

        def boom():
            raise RuntimeError("browser gone")
        ns = SimpleNamespace(toolbox=SimpleNamespace(close_browser=boom), provider=SimpleNamespace(close=lambda: closed.append("p")),
                             mcp=SimpleNamespace(shutdown=lambda: closed.append("m")), mcp_owned=True, remote=None, remote_owned=False)
        Session.close(ns)
        self.assertEqual(closed, ["p", "m"])
