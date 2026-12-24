"""Offline contracts, real Agent runs and local HTTP streams. No inference host."""
import dataclasses
import json
import unittest

from trigami.coding import focus
from trigami.gate import Gate
from trigami.providers import anthropic, ollama, openai_compat
from trigami.review import run_review
from .gate_helpers import GateCase, ScriptProvider, call, say, standard_check
from .stub_server import ANTHROPIC_PATH, OPENAI_PATH, Sse, oa_calls, oa_chunk, oa_text
from .test_agent import Base
from .test_streaming import an_frames
from .ui_harness import GuiCase

TASK = ("Implement ONLY the global function total specified below. Return only raw JavaScript source. "
        "Do not use external tools.\n\n"
        "Keep the original argument order. No input mutation.\n\n"
        "normalize(xs) returns canonical rows using compareKeys.\n\n"
        "compareKeys(a,b) returns a numeric comparison by codepoint.\n\n"
        "ranking(xs) returns all ranked partitions. " + "Unrelated description. " * 40 +
        "\n\nTicket 2\n========\ntotal(xs,opts) returns a sum of normalize(xs).\n"
        "Include empty rows in the count.\n\nAcceptance tests require null on overflow.")
VALID = "function total(xs,opts){return xs.length;}"


def cut(turn, reason="length"):
    return dataclasses.replace(turn, finish_reason=reason)


def write(body, **kw):
    return call("write_file", path="x.py", content=body, **kw)


class ScopeTests(unittest.TestCase):
    def test_dependencies_and_constraints(self):
        s = focus(TASK)
        self.assertEqual(s.target, "total")
        self.assertTrue(s.raw)
        self.assertNotIn("Unrelated description", s.prompt)
        for fragment in ("ranking(xs)", "Keep the original", "canonical rows", "comparison by codepoint",
                         "total(xs,opts)", "Include empty rows", "require null", "Do not use external tools"):
            self.assertIn(fragment, s.prompt)

    def test_indirect_dependency_by_named_rule(self):
        t = TASK.replace("normalize(xs).", "inputs in canonical numerical ordering.").replace(
            "returns canonical rows", "defines canonical numerical ordering")
        self.assertIn("numeric comparison", focus(t).prompt)
        self.assertNotIn("Unrelated description", focus(t).prompt)

    def test_ambiguous_prompts_and_general_chat_keep_context(self):
        for t in [TASK.replace("ONLY", "all including"), TASK + "\n\nImplement only function ranking",
                  TASK + "\n\ntotal(x) returns an alternate value.", TASK + "\n\n~~~python\ncode\n~~~",
                  "What does the code do?", TASK.replace("total(xs,opts)", "other(xs,opts)")]:
            self.assertEqual(focus(t).prompt, t)

    def test_shared_constraint_is_kept(self):
        t = TASK.replace("all ranked", "shared constraints for all functions and ranked")
        self.assertIn("shared constraints", focus(t).prompt)


class RecoveryTests(GateCase):
    def play(self, *turns, task="Implement x.py", cap=8, text=False, context=""):
        self.model = ScriptProvider(*turns)
        self.a = self.agent(self.model, gate=Gate(self.root), review=True, max_steps=cap)
        self.a.extend_budget = False
        if text:
            self.a._base_mode = "text"
        return self.a.run(task, context=context)

    def test_raw_clean_and_context_preserved(self):
        res = self.play(say(VALID), task=TASK, context="The original input is immutable.")
        self.assertEqual((res.status, res.final), ("done", VALID))
        self.assertEqual(len(self.model.calls), 1)
        self.assertIsNone(self.model.calls[0][1])
        self.assertIn("immutable", self.user_messages(self.model, 0))
        self.assertNotIn("Unrelated description", self.user_messages(self.model, 0))
        self.assertEqual(self.a._run_task, TASK)

    def test_raw_no_tool_execution(self):
        res = self.play(write("do not save"), task=TASK)
        self.assertEqual(res.status, "parse_failed")
        self.assertFalse((self.root / "x.py").exists())

    def test_raw_retry_does_not_concatenate_or_repeat_partial_source(self):
        res = self.play(cut(say("function total(xs,opts){/* PARTIAL")), say(VALID), task=TASK)
        self.assertEqual((res.status, res.final), ("done", VALID))
        self.assertEqual(len(self.model.calls), 2)
        self.assertNotIn("PARTIAL", str(self.model.calls[1]))
        self.assertIn("Acceptance tests", self.user_messages(self.model, 1))

    def test_raw_retry_missing_function_is_not_done(self):
        res = self.play(cut(say("function total")), say("That is all done."), task=TASK)
        self.assertEqual(res.status, "parse_failed")

    def test_python_replacement_must_parse(self):
        res = self.play(cut(say("def total(")), say("def total(x):\n    return ("),
                        task=TASK.replace("JavaScript", "Python"))
        self.assertEqual(res.status, "parse_failed")

    def test_repeated_limit_and_budget(self):
        for cap in (1, 2, 8):
            with self.subTest(cap=cap):
                res = self.play(cut(write("bad")), cut(write("bad2")), cap=cap)
                self.assertEqual(len(self.model.calls), min(cap, 2))
                self.assertEqual(res.status, "parse_failed")
                self.assertIn("Output limit", res.final)
                self.assertFalse((self.root / "x.py").exists())

    def test_balanced_text_call_at_limit_never_runs(self):
        text = json.dumps({"tool": "write_file", "args": {"path": "x.py", "content": "bad"}})
        res = self.play(cut(say(text)), say("All tests passed."), text=True)
        self.assertFalse((self.root / "x.py").exists())
        self.assertEqual(res.status, "parse_failed")

    def test_replacement_checked_after_edit(self):
        res = self.play(cut(write("x = ")), write("x = 3"), say("Done."), cap=3)
        self.assertEqual((self.root / "x.py").read_text(), "x = 3")
        self.assertIn("edit_review", res.facts)
        self.assertNotEqual(res.facts.get("tests"), "passed")

    def test_append_replay_blocked(self):
        res = self.play(write("x=1\n"), write("x+=1\n", append=True), cut(write("more", append=True)),
                        write("x+=1\n", append=True, purpose="renamed"))
        self.assertEqual(res.status, "parse_failed", res.final)
        self.assertEqual((self.root / "x.py").read_text().count("x+=1"), 1)
        self.assertIn("Earlier edits", res.final)

    def test_cut_final_after_edit_is_not_success(self):
        res = self.play(write("x=1"), cut(say("All tests passed.")), cut(say("Completed.")))
        self.assertEqual(res.status, "parse_failed")
        self.assertNotIn("All tests passed", res.final)
        self.assertIn("incomplete", res.final)
        self.assertFalse(self.a.gate.tests_green())

    def test_truncated_repair_never_opens_a_second_attempt(self):
        res = self.play(write("def foo(:"), say("Done."),
                        cut(call("edit_file", path="x.py", old_text="def foo(:", new_text="def foo(): pass")))
        self.assertEqual(len(self.model.calls), 3)
        self.assertEqual((self.root / "x.py").read_text(), "def foo(:")
        self.assertEqual(res.status, "parse_failed")
        self.assertIn("repair", res.final)
        self.assertEqual(res.facts["edit_review"]["attempts"], 1)
        self.assertEqual(res.facts["edit_review"]["repairs"], 0)

    def test_recovered_write_runs_checks_then_uses_one_repair(self):
        model = ScriptProvider(cut(write("def result(")), write("x=1"),
                               call("shell", command="node test.js"), say("Done."),
                               call("edit_file", path="x.py", old_text="x=1", new_text="x=2"))
        a = self.agent(model, gate=Gate(self.root), review=True, max_steps=5)
        a.extend_budget = False
        specs = a.executor.toolbox.specs
        seen = []

        def check(args):
            seen.append((self.root / "x.py").read_text())
            return "exit code 0\n" + ("2/2 passed" if seen[-1] == "x=2" else "1/2 passed")
        specs["shell"] = dataclasses.replace(specs["shell"], func=check)
        res = a.run("Implement x.py")
        self.assertEqual(seen, ["x=1", "x=2"])
        self.assertEqual(res.facts["edit_review"]["attempts"], 1)
        self.assertEqual(res.facts["tests"], "passed")
        self.assertEqual(len(model.calls), 5)

    def test_cut_finish_check_discards_a_partial_verdict(self):
        model = ScriptProvider(write("x=1"), call("shell", command="node test.js"), say("Done."),
                               cut(say("R1 | implement | E1")))
        a = self.agent(model, gate=Gate(self.root), review=True, max_steps=8)
        a.help_home = self.root
        standard_check(self.root)
        specs = a.executor.toolbox.specs
        specs["shell"] = dataclasses.replace(specs["shell"], func=lambda args: "exit code 0\nok")  # no test count: not a green run, so the finish check runs
        res = a.run("Implement x.py")
        self.assertIn("finish check reached its output limit", res.final)
        self.assertNotIn("have evidence", res.final)

    def test_raw_truncated_replacement_with_missing_body(self):
        res = self.play(cut(say("function total")), say("function total(xs) { return 2;"), task=TASK)
        self.assertEqual(res.status, "parse_failed")
        self.assertIn("Output limit", res.final)

    def test_truncated_review_does_not_pass(self):
        verdict, _ = run_review(ScriptProvider(cut(say("PASS"))), "implement x", ["x"], [True], "diff")
        self.assertEqual(verdict.kind, "none")

    def test_no_duplicate_completed_shell(self):
        tb_calls = []
        model = ScriptProvider(call("shell", command="npm test"), cut(call("shell", command="npm test")),
                               call("shell", command="npm test"))
        a = self.agent(model, review=True, gate=Gate(self.root))
        specs = a.executor.toolbox.specs
        specs["shell"] = dataclasses.replace(specs["shell"], func=lambda args: tb_calls.append(args) or "exit code 0\n1/1 passed")
        res = a.run("Implement the function")
        self.assertEqual(res.status, "parse_failed")
        self.assertEqual(len(tb_calls), 1)


class NativeFormatTests(GateCase):
    ERROR = "server returned HTTP 500: The model produced output that does not match the expected peg-native format"

    def play(self, *turns, cap=7, task="Fix x.py", review=True, shell=None, **attrs):
        from trigami.providers import ProviderError

        class Native(ScriptProvider):
            def chat(self, messages, tools, **kwargs):
                item = super().chat(messages, tools, **kwargs)
                if isinstance(item, str):
                    raise ProviderError(item)
                return item

        self.model = Native(*turns)
        agent = self.agent(self.model, gate=Gate(self.root), review=review, max_steps=cap)
        agent.extend_budget = False
        if shell:
            specs = agent.executor.toolbox.specs
            specs["shell"] = dataclasses.replace(specs["shell"], func=shell)
        for k, v in attrs.items():
            setattr(agent, k, v)
        return agent.run(task)

    def test_exact_native_format_error_gets_one_replacement(self):
        result = self.play(self.ERROR, call("read_file", path="a.txt"), say("Which file?"))
        self.assertEqual(result.status, "done")
        self.assertIn("one native tool call", self.user_messages(self.model, 1))
        self.assertEqual(len(self.model.calls), 3)

    def test_the_second_retry_leaves_the_native_format_and_there_is_no_third(self):
        result = self.play(self.ERROR, self.ERROR, say('{"tool": "read_file", "args": {"path": "a.txt"}}'), say('{"final": "Which file?"}'))
        self.assertEqual((result.status, result.final, len(self.model.calls)), ("done", "Which file?", 4))
        first, second, third = self.model.calls[:3]
        self.assertTrue(first[1] and second[1])
        self.assertIsNone(third[1])  # no native tools: the server has no tool format to match
        self.assertNotEqual(str(first[0]), str(second[0]))
        self.assertNotEqual(str(second[0]), str(third[0]))
        self.assertIn("nothing in them ran", str(third[0]))
        self.assertEqual([d["reason"] for k, d in self.events if k == "tool_mode"], ["format"])
        self.assertEqual(self.play(self.ERROR, self.ERROR, self.ERROR).status, "provider_error")
        self.assertEqual(len(self.model.calls), 3)

    def test_a_good_reply_makes_room_for_the_next_lost_one(self):
        read = [call("read_file", path="a.txt"), call("read_file", path="a.txt", start_line=1)]
        result = self.play(self.ERROR, read[0], self.ERROR, read[1], self.ERROR, say("Which file?"))
        self.assertEqual((result.status, len(self.model.calls)), ("done", 6))

    def test_the_tests_may_run_again_after_a_lost_reply(self):
        """What ended a Glimmer run with correct files: tests, edit, a lost reply, and then the same test command."""
        ran = []
        test = call("shell", command="python test_cases.py")
        result = self.play(test, write("x = 1\n"), self.ERROR, test, self.ERROR, test, say("Done."), cap=9,
                           shell=lambda a: ran.append(a["command"]) or "exit code 0\n1/1 passed")
        self.assertEqual((result.status, len(ran)), ("done", 3))

    def test_a_finished_command_may_run_again_after_a_lost_reply(self):
        ran, status = [], call("shell", command="git status")
        result = self.play(status, self.ERROR, status, say("Which file?"), is_job=True, shell=lambda a: ran.append(a["command"]) or "exit code 0\nclean")
        self.assertEqual((result.status, len(ran)), ("done", 2))
        self.assertIn("Do not repeat a completed action.", "\n".join(str(m.get("content")) for m in result.messages))  # a commit or an append

    def test_the_replacement_may_hold_several_calls(self):
        both = write("x = 1\n")
        both.tool_calls += call("shell", command="python test_cases.py").tool_calls
        result = self.play(self.ERROR, both, say("Done."), shell=lambda a: "exit code 0\n1/1 passed")
        self.assertEqual(result.status, "done")
        self.assertEqual((self.root / "x.py").read_text(), "x = 1\n")

    def test_a_job_gets_the_retry_too(self):
        self.assertEqual(self.play(self.ERROR, say("Which file?"), is_job=True).status, "done")

    def test_no_budget(self):
        self.assertEqual(self.play(self.ERROR, cap=1).status, "provider_error")

    def test_excludes_other_errors_and_tasks(self):
        self.assertEqual(self.play("server returned HTTP 500: backend unavailable").status, "provider_error")
        self.assertEqual(self.play(self.ERROR, task="Explain the weather").status, "provider_error")
        self.assertEqual(self.play(self.ERROR, review=False).status, "provider_error")

    def test_format_and_length_share_one_replacement(self):
        self.assertEqual(self.play(self.ERROR, cut(write("unfinished"))).status, "parse_failed")
        self.assertFalse((self.root / "x.py").exists())
        self.assertEqual(self.play(cut(write("unfinished")), self.ERROR).status, "provider_error")

    def test_rejected_reply_cannot_duplicate_an_append(self):
        add = write("x = 1\n", append=True)
        result = self.play(add, self.ERROR, add)
        self.assertEqual(result.status, "parse_failed")
        self.assertIn("malformed", result.final)
        self.assertEqual((self.root / "x.py").read_text(), "x = 1\n")

    def test_an_edit_may_be_made_again_once_the_file_has_changed(self):
        """What ended a Glimmer run: the edit it sent after a lost reply was one it had made before, undone since by other changes."""
        change = call("edit_file", path="x.py", old_text="x = 1", new_text="x = 2")
        result = self.play(write("x = 1\n"), change, write("x = 1\n"), self.ERROR, change, *[say("Which file?")] * 4, cap=12)
        self.assertEqual(result.status, "done", result.final)
        self.assertEqual((self.root / "x.py").read_text(), "x = 2\n")

    def test_a_change_made_by_a_command_counts_too(self):
        change = call("edit_file", path="x.py", old_text="x = 1", new_text="x = 2")
        result = self.play(write("x = 1\n"), change, call("shell", command="python fix.py"), self.ERROR, change, *[say("Which file?")] * 4, cap=12,
                           shell=lambda a: (self.root / "x.py").write_text("x = 1\n") and "exit code 0")
        self.assertEqual(result.status, "done", result.final)
        self.assertEqual((self.root / "x.py").read_text(), "x = 2\n")

    def test_an_append_is_refused_twice_in_a_row_even_after_a_change_to_another_file(self):
        add = write("x = 1\n", append=True)
        result = self.play(add, call("write_file", path="y.py", content="y = 1\n"), self.ERROR, add)
        self.assertEqual(result.status, "parse_failed")
        self.assertEqual((self.root / "x.py").read_text(), "x = 1\n")

    def test_server_rejection_during_single_repair_stops(self):
        result = self.play(write("def foo(:"), say("Done."), self.ERROR)
        self.assertEqual(result.status, "provider_error")
        self.assertEqual(len(self.model.calls), 3)


class Streams(Base):
    def test_native_format_error_on_http_stream(self):
        message = NativeFormatTests.ERROR.split("500: ")[1]
        response = (500, {"error": {"message": message, "type": "server_error"}})
        self.stub.queue(OPENAI_PATH, response, oa_text("Which file?"))
        agent = self.make_agent(stream=True, gate=Gate(self.root), review=True, max_steps=2)
        result = agent.run("Fix x.py")
        self.assertEqual(result.status, "done")
        self.assertEqual(len(self.stub.requests), 2)
        messages = self.stub.requests[-1]["body"]["messages"]
        self.assertIn("one native tool call", messages[-1]["content"])
        self.assertNotIn("peg-native", str(messages))

    def test_native_format_error_inside_the_stream(self):
        """llama.cpp reads the whole reply at its end, so with streaming the error comes after the pieces."""
        message = NativeFormatTests.ERROR.split("500: ")[1]
        lost = ("", {"error": {"code": 500, "message": message, "type": "server_error"}})
        for pieces in ([("", oa_chunk("Let me "))], []):
            with self.subTest(pieces=len(pieces)):
                self.stub.requests.clear()
                self.stub.queue(OPENAI_PATH, Sse([*pieces, lost]), Sse([*pieces, lost]), oa_text('{"final": "Which file?"}'))
                agent = self.make_agent(stream=True, gate=Gate(self.root), review=True, max_steps=4)
                result = agent.run("Fix x.py")
                self.assertEqual((result.status, result.final), ("done", "Which file?"))
                bodies = [r["body"] for r in self.stub.requests]
                self.assertEqual([bool(b.get("tools")) for b in bodies], [True, True, False])
                self.assertEqual(len({json.dumps(b["messages"]) for b in bodies}), 3)  # no request is sent twice unchanged
                self.assertEqual([b.get("tool_choice") for b in bodies], [None, "required", None])

    LOST = (500, {"error": {"message": NativeFormatTests.ERROR.split("500: ")[1], "type": "server_error"}})

    def test_the_first_retry_asks_for_a_tool_call_only(self):
        """Glimmer writes its own tool call header, which llama.cpp cannot read. Asked for a tool call only, the server holds the reply to
        the format it can read. One call only: the next lost reply starts again from an ordinary request."""
        read = lambda **kw: oa_calls(("c1", "read_file", {"path": "a.txt", **kw}))
        for stream in (False, True):
            with self.subTest(stream=stream):
                self.stub.requests.clear()
                self.stub.queue(OPENAI_PATH, self.LOST, read(), self.LOST, read(start_line=1), oa_text("Which file?"))
                result = self.make_agent(stream=stream, gate=Gate(self.root), review=True, max_steps=7).run("Fix x.py")
                self.assertEqual((result.status, result.final), ("done", "Which file?"))
                bodies = [r["body"] for r in self.stub.requests]
                self.assertEqual([b.get("tool_choice") for b in bodies], [None, "required", None, "required", None])
                note = bodies[1]["messages"][-1]["content"]
                self.assertIn("Only a tool call can come through now", note)
                self.assertNotIn("or a short final answer", note)

    def test_a_run_whose_last_answer_was_lost_can_still_finish(self):
        """The work was done and the reply lost was the final answer. The retry can only bring a tool call; the answer comes in the call after it."""
        def turn(name, **args):
            return oa_calls(("c1", name, args))
        self.confirm_answer = True
        for stream in (False, True):
            for forced in (turn("read_file", path="x.py"), turn("shell", command="python test_cases.py")):  # what it was told, or its tests again
                with self.subTest(stream=stream, forced=forced["choices"][0]["message"]["tool_calls"][0]["function"]["name"]):
                    (self.root / "x.py").unlink(missing_ok=True)
                    self.stub.requests.clear()
                    self.stub.queue(OPENAI_PATH, turn("write_file", path="x.py", content="x = 1\n"), turn("shell", command="python test_cases.py"),
                                    self.LOST, forced, oa_text("Done: x.py sets x."), oa_text("ALL MET"))  # the last one answers the usual question before a finish
                    agent = self.make_agent(stream=stream, gate=Gate(self.root), review=True, max_steps=8)
                    specs = agent.executor.toolbox.specs
                    specs["shell"] = dataclasses.replace(specs["shell"], func=lambda a: "exit code 0\n1/1 passed")
                    result = agent.run("Fix x.py")
                    self.assertEqual((result.status, result.final), ("done", "Done: x.py sets x."))
                    self.assertEqual([r["body"].get("tool_choice") for r in self.stub.requests], [None, None, None, "required", None, None])
                    self.assertEqual((self.root / "x.py").read_text(), "x = 1\n")

    def test_the_last_step_is_not_spent_on_a_forced_tool_call(self):
        for steps, choice in ((2, None), (3, "required")):
            with self.subTest(steps=steps):
                self.stub.requests.clear()
                self.stub.queue(OPENAI_PATH, self.LOST, oa_text("Which file?"))
                result = self.make_agent(gate=Gate(self.root), review=True, max_steps=steps).run("Fix x.py")
                self.assertEqual((result.status, result.final), ("done", "Which file?"))
                bodies = [r["body"] for r in self.stub.requests]
                self.assertEqual([b.get("tool_choice") for b in bodies], [None, choice])
                self.assertTrue(bodies[1]["tools"])
                self.assertEqual("or a short final answer" in bodies[1]["messages"][-1]["content"], choice is None)

    def test_a_server_that_refuses_the_option_gets_the_retry_without_it(self):
        for status, said in ((400, "unknown field"), (422, "extra fields"), (500, "tool_choice is not supported"), (404, "no endpoint takes 'tool_choice'")):
            for stream in (False, True):
                with self.subTest(status=status, stream=stream):
                    self.stub.requests.clear()
                    refused = (status, {"error": {"message": said}})
                    self.stub.queue(OPENAI_PATH, self.LOST, refused, self.LOST, oa_text('{"final": "Which file?"}'))
                    result = self.make_agent(stream=stream, gate=Gate(self.root), review=True, max_steps=3).run("Fix x.py")
                    self.assertEqual((result.status, result.final), ("done", "Which file?"))
                    bodies = [r["body"] for r in self.stub.requests]
                    self.assertEqual([b.get("tool_choice") for b in bodies], [None, "required", None, None])
                    self.assertEqual(bodies[1]["messages"], bodies[2]["messages"])  # the same retry, not the second one
                    self.assertEqual([bool(b.get("tools")) for b in bodies], [True, True, True, False])

    def test_openai_stream_discards_entire_batch(self):
        frames = [("", oa_chunk(calls=[(0, "one", "write_file", '{"path":"x.py","content":"discard"}')])),
                  ("", oa_chunk(calls=[(1, "two", "write_file", '{"path":"y.py",')])),
                  ("", oa_chunk(finish="length")), ("", oa_chunk(finish="stop")), ("", "[DONE]")]
        self.stub.queue(OPENAI_PATH, Sse(frames), oa_text("Done."))
        a = self.make_agent(stream=True, gate=Gate(self.root), review=True, max_steps=3)
        res = a.run("Implement x.py")
        self.assertEqual(res.status, "parse_failed")
        self.assertFalse((self.root / "x.py").exists())
        self.assertFalse((self.root / "y.py").exists())
        self.assertEqual(len(self.stub.requests), 2)

    def test_anthropic_stream_limit(self):
        frames = an_frames(("tool", "a", "write_file", ['{"path":"x.py","content":"discard"}']))
        frames[-2][1]["delta"]["stop_reason"] = "max_tokens"
        self.stub.queue(ANTHROPIC_PATH, Sse(frames))
        res = self.make_agent(protocol="anthropic", stream=True, max_steps=1).run("Implement x.py")
        self.assertEqual(res.status, "parse_failed")
        self.assertFalse((self.root / "x.py").exists())

    def test_streamed_code_retry_replaces_cut_text(self):
        frames = [("", oa_chunk("function total(xs){")), ("", oa_chunk(finish="length")), ("", "[DONE]")]
        self.stub.queue(OPENAI_PATH, Sse(frames), oa_text(VALID))
        res = self.make_agent(stream=True, guard_stream=True, max_steps=2).run(TASK)
        self.assertEqual((res.status, res.final), ("done", VALID))
        self.assertEqual(len(self.stub.requests), 2)

    def test_nonstream_normalization(self):
        for reason in ("length", "max_tokens", "max_output_tokens"):
            turn = openai_compat._parse({"choices": [{"message": {"content": "x"}, "finish_reason": reason}]})
            self.assertEqual(turn.finish_reason, "length")
        self.assertEqual(anthropic._parse({"content": [], "stop_reason": "max_tokens"}).finish_reason, "length")
        self.assertEqual(ollama._parse({"message": {}, "done_reason": "length"}).finish_reason, "length")


class FrontEnds(GuiCase):
    def test_dashboard_stream_replaces_truncated_answer(self):
        frames = [("", oa_chunk("function total(xs){ /*CUT")), ("", oa_chunk(finish="length")), ("", "[DONE]")]
        self.stub.queue(OPENAI_PATH, Sse(frames), oa_text(VALID))
        self.run_task(TASK, stream=True)
        result = self.finish_run()
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["final"], VALID)
        self.assertEqual(len(self.chat_requests()), 2)
        self.assertNotIn("/*CUT", str(self.chat_requests()[1]["body"]["messages"]))

    def test_cli_returns_failure_on_persistent_cut(self):
        import io
        import contextlib
        from trigami import cli
        reply = oa_text("function total(xs){ /*CUT")
        reply["choices"][0]["finish_reason"] = "length"
        self.stub.queue(OPENAI_PATH, reply, reply)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = cli.main(["--models", str(self.models), "--workspace", str(self.ws), "--model", "stub",
                           "--quiet", "--max-steps", "4", TASK], confirm=lambda *a: False,
                          ask_ok=lambda *a: False, trust_env=False)
        self.assertEqual(rc, 1, out.getvalue())
        self.assertIn("Output limit", out.getvalue())
        self.assertNotIn("/*CUT", out.getvalue())
        self.assertEqual(len(self.chat_requests()), 2)
