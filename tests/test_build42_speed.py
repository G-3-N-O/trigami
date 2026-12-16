"""Build 42: finish tasks faster without weakening the checks (timing, several calls per reply, smaller requests,
checks sized to the task, an earlier finish)."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

from trigami import history, speed, textmode
from trigami.agent import Agent
from trigami.audit import AuditLog
from trigami.executor import Executor
from trigami.gate import Gate
from trigami.policy import Policy
from trigami.providers import AssistantTurn, ProviderError
from trigami.providers.base import ToolCall
from trigami.tools import Toolbox

from .gate_helpers import GateCase, ScriptProvider, call, plan_done, plan_set, say

OK = "exit code 0\nRan 2 tests in 0.010s\n\nOK"


def block(tool: str, args: dict, also=None) -> str:
    obj = {"tool": tool, "args": args}
    if also is not None:
        obj["also"] = also
    return "```json\n" + json.dumps(obj) + "\n```"


class TextProvider(ScriptProvider):
    """A scripted provider for text mode: turns are plain strings. `schema_ok` lets constrained output switch on."""

    schema_ok = False

    def __init__(self, *texts, refuse_batch_schema=False):
        super().__init__(*[AssistantTurn(text=t) if isinstance(t, str) else t for t in texts])
        self.refuse_batch_schema = refuse_batch_schema
        self.schemas: list = []

    def chat(self, messages, tools, **kwargs):
        schema = kwargs.get("schema")
        self.schemas.append(schema)
        if self.refuse_batch_schema and schema is not None and "also" in json.dumps(schema):
            raise ProviderError("HTTP 400: the json schema could not be converted to a grammar")
        return super().chat(messages, tools, **kwargs)


class TimingTests(unittest.TestCase):
    def test_summary_splits_the_time(self):
        t = speed.RunTiming()
        turn = AssistantTurn(text="x", prompt_tokens=1000,
                             timings={"prompt_tokens": 400, "prefill_ms": 2000, "completion_tokens": 50, "decode_ms": 1000})
        t.model_call(1, "main", turn, 4.0)
        t.add_tool(1.5)
        t.add_check(0.25)
        t.model_call(2, "review", AssistantTurn(text="PASS", prompt_tokens=300), 2.0, 900)
        t.round_for("gate_hold")
        s = t.summary()
        self.assertEqual(s["model_calls"], 2)
        self.assertEqual(s["side_calls"], 1)
        self.assertEqual(s["prefill_secs"], 2.0)
        self.assertEqual(s["decode_secs"], 1.0)
        self.assertEqual(s["prompt_tokens"], 1300)
        self.assertEqual(s["evaluated_tokens"], 700)  # 400 evaluated + the review's 300 (no cache report)
        self.assertEqual(s["cached_tokens"], 600)
        self.assertEqual(s["tool_secs"], 1.5)
        self.assertEqual(s["check_secs"], 0.2 if False else round(0.25, 1))
        self.assertEqual(s["rounds"], {"gate_hold": 1})
        self.assertEqual(s["steps"][0]["tool_secs"], 1.5)
        self.assertIn("calls (1 side)", speed.describe_timing(s))

    def test_a_turn_without_usage_is_estimated_not_fatal(self):
        t = speed.RunTiming()
        row = t.model_call(1, "main", AssistantTurn(text="hello there"), 1.0, 700)
        self.assertTrue(row.estimated)
        self.assertGreater(row.prompt_tokens, 0)

    def test_history_keeps_clean_numbers_only(self):
        t = speed.RunTiming()
        t.model_call(1, "main", AssistantTurn(text="x", prompt_tokens=10), 1.0)
        rec = history.new_record("m", "w")
        history.add_turn(rec, "task", "done", "done", 1, [], dict(t.summary(), junk="<script>", wall_secs="9"))
        timing = rec["turns"][0]["timing"]
        self.assertNotIn("junk", timing)
        self.assertNotIn("wall_secs", timing)  # a string is not a number
        self.assertEqual(timing["model_calls"], 1)
        self.assertIsNone(history.clean_timing("nope"))
        again = history.clean_record(json.loads(json.dumps(rec)))
        self.assertEqual(again["turns"][0]["timing"]["model_calls"], 1)


class ElideTests(unittest.TestCase):
    BIG = "def f():\n    return 1\n" * 80

    def history(self, native=False):
        msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "task"}]
        for i in range(12):
            if native:
                msgs.append({"role": "assistant", "content": None, "tool_calls": [{"id": f"c{i}", "type": "function", "function": {
                    "name": "write_file", "arguments": json.dumps({"path": f"f{i}.py", "content": self.BIG})}}]})
                msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": "wrote"})
            else:
                msgs.append({"role": "assistant", "content": block("write_file", {"path": f"f{i}.py", "content": self.BIG})})
                msgs.append({"role": "user", "content": "Result of write_file"})
        return msgs

    def test_old_writes_are_shortened_recent_ones_whole_history_untouched(self):
        for native in (False, True):
            msgs = self.history(native)
            before = json.dumps(msgs)
            out = speed.elide_old_writes(msgs, 8)
            self.assertEqual(json.dumps(msgs), before)  # the history itself never changes
            self.assertLess(len(json.dumps(out)), len(before) * 6 // 10)
            self.assertIn("not repeated here", json.dumps(out[2]))
            self.assertEqual(out[-2], msgs[-2])  # the newest messages are whole
            self.assertEqual(out[0], msgs[0])
            self.assertEqual(out[1], msgs[1])

    def test_shortened_text_call_is_still_a_valid_call(self):
        out = speed.elide_old_writes(self.history(), 8)
        body = out[2]["content"].strip().strip("`").removeprefix("json").strip()
        obj = json.loads(body)
        self.assertEqual(obj["tool"], "write_file")
        self.assertEqual(obj["args"]["path"], "f0.py")

    def test_stable_and_idempotent(self):
        msgs = self.history()
        once = speed.elide_old_writes(msgs, 8)
        self.assertEqual(once, speed.elide_old_writes(msgs, 8))
        self.assertEqual(once, speed.elide_old_writes(once, 8))

    def test_small_files_prose_and_other_tools_are_left_alone(self):
        msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "t"},
                {"role": "assistant", "content": block("write_file", {"path": "a.py", "content": "x = 1\n"})},
                {"role": "assistant", "content": "I will write it: " + block("write_file", {"path": "b.py", "content": self.BIG})},
                {"role": "assistant", "content": block("shell", {"command": "echo " + "x" * 2000})}]
        msgs += [{"role": "user", "content": str(i)} for i in range(10)]
        self.assertEqual(speed.elide_old_writes(msgs, 8), msgs)

    def test_off_when_zero(self):
        msgs = self.history()
        self.assertEqual(speed.elide_old_writes(msgs, 0), msgs)


class SchemaAndParseTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tb = Toolbox(self._tmp.name, trust_env=False)

    def test_the_also_list_is_in_the_schema_only_when_asked(self):
        self.assertNotIn("also", json.dumps(textmode.call_schema(self.tb)))
        schema = textmode.call_schema(self.tb, batch=True)
        self.assertIn("also", json.dumps(schema))
        self.assertEqual(schema["type"], "object")  # still an object at the root

    def test_parse_reads_the_follow_ups(self):
        text = block("write_file", {"path": "a.py", "content": "x"}, [{"tool": "shell", "args": {"command": "dir"}}])
        p = textmode.parse(text, self.tb)
        self.assertTrue(p.is_call)
        self.assertEqual(p.more, (("shell", {"command": "dir"}),))
        self.assertEqual(p.more_error, "")

    def test_parse_cuts_the_list_at_a_bad_entry_and_at_three(self):
        bad = block("shell", {"command": "dir"}, [{"tool": "nope", "args": {}}, {"tool": "shell", "args": {"command": "x"}}])
        p = textmode.parse(bad, self.tb)
        self.assertTrue(p.is_call)
        self.assertEqual(p.more, ())
        self.assertIn("unknown tool", p.more_error)
        many = block("shell", {"command": "a"}, [{"tool": "shell", "args": {"command": str(i)}} for i in range(6)])
        p = textmode.parse(many, self.tb)
        self.assertEqual(len(p.more), textmode.MAX_ALSO)
        worse = textmode.parse(block("shell", {"command": "a"}, "not a list"), self.tb)
        self.assertTrue(worse.is_call)
        self.assertIn("must be a list", worse.more_error)

    def test_two_fenced_blocks_are_still_an_error(self):
        two = block("shell", {"command": "a"}) + "\n" + block("shell", {"command": "b"})
        self.assertIn("more than one", textmode.parse(two, self.tb).error)


class BatchRunTests(GateCase):
    def text_agent(self, provider, **kw):
        executor = Executor(Policy(self.root), Toolbox(self.root, trust_env=False), lambda *a: True,
                            audit=AuditLog(self.audit_path))
        return Agent(provider, executor, tool_mode="text", on_event=lambda k, d: self.events.append((k, d)), **kw)

    def test_two_calls_in_one_reply_run_in_order_with_one_model_call(self):
        also = [{"tool": "read_file", "args": {"path": "new.txt"}}]
        prov = TextProvider(block("write_file", {"path": "new.txt", "content": "hi"}, also), "all done")
        result = self.text_agent(prov).run("make a file")
        self.assertEqual(result.status, "done")
        self.assertEqual((self.root / "new.txt").read_text(), "hi")
        self.assertEqual(len(prov.calls), 2)  # one reply with two calls, then the answer
        results = self.user_messages(prov, 1)
        self.assertEqual(results.count("Result of "), 2)
        self.assertIn("Result of read_file", results)
        names = [d["name"] for k, d in self.events if k == "tool"]
        self.assertEqual(names, ["write_file", "read_file"])

    def test_the_list_stops_at_the_first_failure(self):
        also = [{"tool": "read_file", "args": {"path": "missing.txt"}}, {"tool": "write_file", "args": {"path": "late.txt", "content": "x"}}]
        prov = TextProvider(block("read_file", {"path": "a.txt"}, also), "done")
        self.text_agent(prov).run("t")
        self.assertFalse((self.root / "late.txt").exists())
        self.assertIn("not run", self.user_messages(prov, 1))

    def test_a_refused_first_call_runs_nothing_after_it(self):
        prov = TextProvider(block("read_file", {"path": "C:/Windows/System32/config/SAM"}, [
            {"tool": "write_file", "args": {"path": "sneak.txt", "content": "x"}}]), "done")
        self.text_agent(prov).run("t")
        self.assertFalse((self.root / "sneak.txt").exists())
        self.assertIn("were not run", self.user_messages(prov, 1))

    def test_every_follow_up_goes_through_the_policy(self):
        # a follow-up that the policy denies is denied exactly as if it had been a reply of its own
        prov = TextProvider(block("read_file", {"path": "a.txt"}, [
            {"tool": "read_file", "args": {"path": "C:/Windows/System32/config/SAM"}}]), "done")
        self.text_agent(prov).run("t")
        tools = [d for k, d in self.events if k == "tool"]
        self.assertEqual(tools[0]["status"], "ok")
        self.assertNotEqual(tools[1]["status"], "ok")

    def test_batching_off_ignores_the_list(self):
        prov = TextProvider(block("read_file", {"path": "a.txt"}, [{"tool": "write_file", "args": {"path": "x.txt", "content": "x"}}]), "done")
        self.text_agent(prov, batch=False).run("t")
        self.assertFalse((self.root / "x.txt").exists())

    def test_system_prompt_mentions_the_list_only_when_batching(self):
        on = TextProvider("done")
        self.text_agent(on).run("t")
        self.assertIn('"also"', on.calls[0][0][0]["content"])
        off = TextProvider("done")
        self.text_agent(off, batch=False).run("t")
        self.assertNotIn('"also"', off.calls[0][0][0]["content"])

    def test_constrained_output_carries_the_list_and_falls_back_to_the_plain_schema(self):
        prov = TextProvider(block("read_file", {"path": "a.txt"}), "done", refuse_batch_schema=True)
        prov.schema_ok = True
        agent = self.text_agent(prov, constrain_always=True)
        result = agent.run("t")
        self.assertEqual(result.status, "done")
        sent = [s for s in prov.schemas if s is not None]
        self.assertIn("also", json.dumps(sent[0]))
        self.assertTrue(all("also" not in json.dumps(s) for s in sent[1:]))
        self.assertTrue(sent[1:], "constrained output stayed on after the batch schema was refused")
        self.assertFalse(agent._schema_refused)

    def test_always_json_instructions_and_retry_agree(self):
        prov = TextProvider('{"tool":"no_such_tool","args":{}}', '{"final":"done"}')
        prov.schema_ok = True
        agent = self.text_agent(prov, constrain_always=True)
        self.assertEqual(agent.run("t").status, "done")
        system = prov.calls[0][0][0]["content"]
        self.assertIn(textmode.CONSTRAINED_HELP, system)
        self.assertIn(textmode.runcard.CARD_HELP, system)
        self.assertIn(speed.BATCH_READ_HELP, system)
        self.assertIn(speed.JSON_PLAN_HELP, system)
        self.assertNotIn(speed.PLAN_HELP, system)
        self.assertNotIn(textmode.FORMAT_HELP, system)
        retry = self.user_messages(prov, 1)
        self.assertIn(textmode.CONSTRAINED_HELP, retry)
        self.assertNotIn(textmode.FORMAT_HELP, retry)

    def test_plain_schema_fallback_does_not_advertise_or_run_follow_ups(self):
        also = [{"tool": "write_file", "args": {"path": "extra.txt", "content": "no"}}]
        prov = TextProvider(block("read_file", {"path": "a.txt"}, also), "done", refuse_batch_schema=True)
        prov.schema_ok = True
        self.text_agent(prov, constrain_always=True).run("t")
        system = prov.calls[0][0][0]["content"]
        self.assertIn(textmode.CONSTRAINED_HELP, system)
        self.assertNotIn('"also"', system)
        self.assertFalse((self.root / "extra.txt").exists())
        self.assertIn("only the first call was run", self.user_messages(prov, 1))

    def test_schema_refusal_restores_fenced_format_and_keeps_the_task(self):
        class Reject(TextProvider):
            def chat(self, messages, tools, **kwargs):
                if kwargs.get("schema") is not None:
                    raise ProviderError("HTTP 400: the json schema could not be converted to a grammar")
                return super().chat(messages, tools, **kwargs)

        prov = Reject("done")
        prov.schema_ok = True
        agent = self.text_agent(prov, constrain_always=True)
        agent.project_instructions = "Keep project conventions."
        self.assertEqual(agent.run("the original request").status, "done")
        messages = prov.calls[0][0]
        system = messages[0]["content"]
        self.assertIn(textmode.FORMAT_HELP, system)
        self.assertNotIn(textmode.CONSTRAINED_HELP, system)
        self.assertIn(agent.project_instructions, system)
        self.assertIn("the original request", messages[1]["content"])

    def test_native_reply_stops_at_the_first_failure_and_pairs_every_id(self):
        prov = ScriptProvider(AssistantTurn(tool_calls=[ToolCall("n1", "read_file", {"path": "missing.txt"}),
                                                        ToolCall("n2", "write_file", {"path": "late.txt", "content": "1"})]), say("ok"))
        self.agent(prov).run("t")
        self.assertFalse((self.root / "late.txt").exists())
        tools = [m for m in prov.calls[1][0] if m.get("role") == "tool"]
        self.assertEqual([m["tool_call_id"] for m in tools], ["n1", "n2"])
        self.assertIn("did not succeed", tools[1]["content"])

    def test_follow_ups_stop_when_the_run_is_canceled(self):
        also = [{"tool": "write_file", "args": {"path": "late.txt", "content": "x"}}]
        prov = TextProvider(block("read_file", {"path": "a.txt"}, also), "done")
        agent = self.text_agent(prov)
        orig = agent._run_text_call

        def cancel_after_first(*a, **k):
            res = orig(*a, **k)
            agent.cancel()
            return res
        agent._run_text_call = cancel_after_first
        agent.run("t")
        self.assertFalse((self.root / "late.txt").exists())

    def test_a_note_standing_for_old_file_text_is_never_written(self):
        note = speed._elided("line" + chr(10) * 300)
        self.assertTrue(speed.is_placeholder(note))
        prov = TextProvider(block("write_file", {"path": "n.txt", "content": note}), "done")
        self.text_agent(prov).run("t")
        self.assertFalse((self.root / "n.txt").exists())
        self.assertIn("not the file's content", self.user_messages(prov, 1))

    def test_follow_ups_with_batching_off_get_a_plain_note(self):
        prov = TextProvider(block("read_file", {"path": "a.txt"}, [{"tool": "read_file", "args": {"path": "a.txt"}}]), "done")
        self.text_agent(prov, batch=False).run("t")
        self.assertIn("only the first call was run", self.user_messages(prov, 1))

    def test_native_replies_with_several_calls_still_run_all_of_them(self):
        prov = ScriptProvider(AssistantTurn(tool_calls=[ToolCall("n1", "write_file", {"path": "n.txt", "content": "1"}),
                                                        ToolCall("n2", "read_file", {"path": "n.txt"})]), say("ok"))
        self.agent(prov).run("t")
        self.assertEqual((self.root / "n.txt").read_text(), "1")
        self.assertIn("one reply", prov.calls[0][0][0]["content"])


class CheckSizingTests(GateCase):
    def agent2(self, provider, **kw):
        gate = Gate(self.root, audit=None)
        return self.agent(provider, gate=gate, review=True, **kw)

    def script(self, files):
        turns = [plan_set("write the files")]
        for name in files:
            turns.append(call("write_file", path=name, content="print('x')\n"))
        turns += [plan_done(1), say("done"), say("PASS")]
        return ScriptProvider(*turns)

    def test_a_small_change_skips_the_reviewer(self):
        prov = self.script(["one.txt"])
        result = self.agent2(prov).run("make one.txt")
        self.assertEqual(result.status, "done")
        self.assertEqual(len(prov.turns), 1, "the reviewer's scripted PASS was never asked for")
        self.assertTrue(any(r.get("reason") == "small change" for r in self.gate_rows() if "review_skipped" in json.dumps(r)))

    def test_a_bigger_change_still_gets_the_reviewer(self):
        prov = self.script(["p.txt", "q.txt", "r.txt"])
        self.agent2(prov).run("make three modules")
        self.assertEqual(len(prov.turns), 0)

    def test_light_checks_off_always_reviews(self):
        prov = self.script(["one.txt"])
        self.agent2(prov, light_checks=False).run("make one.txt")
        self.assertEqual(len(prov.turns), 0)

    def test_a_job_keeps_the_reviewer(self):
        prov = self.script(["one.txt"])
        agent = self.agent2(prov)
        agent.is_job = True
        agent.run("make one.txt")
        self.assertEqual(len(prov.turns), 0)

    def test_light_review_rules(self):
        self.assertTrue(speed.light_review(["a.py", "test_a.py", "tests/test_b.py"], 3000, "make a calculator"))
        self.assertFalse(speed.light_review(["p.txt", "q.txt", "r.txt"], 3000, "x"))
        self.assertFalse(speed.light_review(["a.py"], 99_999, "x"))
        self.assertFalse(speed.light_review(["a.py"], 100, "refactor everything"))
        self.assertFalse(speed.light_review(["a.py"], 100, "x", is_job=True))

    def test_the_gate_still_holds_a_failed_command_on_a_small_task(self):
        prov = ScriptProvider(plan_set("run it"), call("shell", command="python -c \"raise SystemExit(3)\""), say("done"), say("done again"), say("third"), say("fourth"))
        self.agent2(prov).run("run it")
        self.assertIn("final_held", json.dumps(self.gate_rows()))


class FinishTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.gate = Gate(Path(self._tmp.name))

    def test_tests_green_needs_a_pass_after_the_last_write(self):
        g = self.gate
        self.assertFalse(g.tests_green())
        g.on_result("write_file", {"path": "app.py", "content": "x"}, "ok", "wrote")
        self.assertFalse(g.tests_green())
        g.on_result("shell", {"command": "python -m unittest"}, "ok", OK)
        self.assertTrue(g.tests_green())
        g.on_result("write_file", {"path": "app.py", "content": "y"}, "ok", "wrote")
        self.assertFalse(g.tests_green())
        g.on_result("shell", {"command": "python -m unittest"}, "ok", "exit code 1\nRan 2 tests in 0.1s\n\nFAILED (failures=1)")
        self.assertFalse(g.tests_green())

    def test_the_finish_note_is_given_once_when_the_plan_and_the_tests_are_done(self):
        case = GateCase()
        case.setUp()
        self.addCleanup(case.tearDown)
        gate = Gate(case.root)
        (case.root / "check_ok.py").write_text("print('Ran 1 test in 0.001s')\nprint()\nprint('OK')\n")
        prov = ScriptProvider(plan_set("write app.py", "run the tests"), call("write_file", path="app.py", content="x = 1\n"),
                              call("shell", command=f'& "{sys.executable}" check_ok.py'),
                              plan_done(1), plan_done(2), say("all done"))
        agent = case.agent(prov, gate=gate)
        agent.run("make app.py")
        seen = [case.user_messages(prov, i) for i in range(len(prov.calls))]
        notes = [i for i, text in enumerate(seen) if speed.FINISH_NUDGE in text]
        self.assertEqual(len(notes), 1, "the finish note is sent exactly once")

    def test_no_finish_note_with_light_checks_off(self):
        case = GateCase()
        case.setUp()
        self.addCleanup(case.tearDown)
        prov = ScriptProvider(plan_set("write"), call("write_file", path="app.txt", content="x = 1\n"), plan_done(1), say("done"))
        case.agent(prov, gate=Gate(case.root), light_checks=False).run("t")
        self.assertTrue(all(speed.FINISH_NUDGE not in case.user_messages(prov, i) for i in range(len(prov.calls))))


class RunTimingRecordTests(GateCase):
    def test_the_result_and_an_event_carry_the_timing(self):
        prov = ScriptProvider(call("read_file", path="a.txt"), say("done"))
        result = self.agent(prov).run("read a.txt")
        self.assertEqual(result.timing["model_calls"], 2)
        self.assertEqual(result.timing["main_calls"], 2)
        self.assertGreaterEqual(result.timing["tool_secs"], 0)
        evs = [d for k, d in self.events if k == "run_timing"]
        self.assertEqual(len(evs), 1)
        self.assertIn("calls", evs[0]["line"])
        self.assertNotIn("steps", evs[0])

    def test_reviewer_reasoning_is_lowered_and_put_back(self):
        from trigami import review

        class P(ScriptProvider):
            reasoning_level = "high"

            def set_reasoning(self, level):
                self.reasoning_level = level

            def chat(self, messages, tools, **kw):
                self.seen = self.reasoning_level
                return super().chat(messages, tools, **kw)

        p = P(say("PASS"))
        verdict, _turn = review.run_review(p, "t", ["a"], [True], "diff")
        self.assertEqual(verdict.kind, "pass")
        self.assertEqual(p.seen, "low")
        self.assertEqual(p.reasoning_level, "high")


if __name__ == "__main__":
    unittest.main()
