"""Build 92 (worker FB): the agent loop. An engine-wait retry resends the same request without re-running the step's hooks; a stream cut
mid-reply waits like the other engine-down cases; a reworded plan does not defeat the open-steps hold bound; the stall text names the open
plan step; compaction keeps message 1's notes; a bad step leaves an audit row. Real Agent loop; the model is a stand-in."""

from __future__ import annotations

import copy
import threading
import unittest
from unittest import mock

from trigami.agent import _ENGINE_DOWN
from trigami.providers import ProviderError
from trigami.track import SUMMARY_LABEL

from .gate_helpers import GateCase, ScriptProvider, call, plan_set, say
from .test_build88_end import GRADE_TASK, PASS_19, EndCase
from .test_build89_engine_wait import Clock, Stub, WaitBase, refused


class RecordingStub(Stub):
    def chat(self, messages, tools, **kw):
        self.sent = getattr(self, "sent", [])
        self.sent.append(copy.deepcopy(messages))
        return super().chat(messages, tools, **kw)


class EngineWaitRetryTests(WaitBase):
    def test_retries_do_not_count_as_replies_that_did_no_work(self):
        clock = Clock()
        stub = RecordingStub("http://127.0.0.1:8080/v1", [refused()] * 14, then="Finished.")
        agent, events = self.make(stub, clock)
        res = agent.run("do the work")
        self.assertEqual(res.status, "done", res.final)
        self.assertEqual(stub.calls, 16)
        self.assertLessEqual(agent._tracker._calls_since_tool, 2)
        self.assertFalse([1 for k, d in events if k == "help_step"], "no help step fires during an outage")

    def test_the_same_request_goes_out_again(self):
        clock = Clock()
        stub = RecordingStub("http://127.0.0.1:8080/v1", [refused()] * 4, then="Finished.")
        agent, events = self.make(stub, clock)
        agent.run("do the work")
        tries = stub.sent[1:6]  # call 2 was refused four times, the fifth try answered
        self.assertEqual(len(tries), 5)
        for sent in tries[1:]:
            self.assertEqual(sent, tries[0])

    def test_a_stream_cut_mid_reply_waits_like_the_other_engine_down_cases(self):
        self.assertTrue(_ENGINE_DOWN.search("the stream from quant was interrupted"))
        clock = Clock()
        stub = Stub("http://127.0.0.1:8080/v1", [ProviderError("the stream from quant was interrupted")] * 2)
        agent, events = self.make(stub, clock)
        res = agent.run("do the work")
        self.assertEqual(res.status, "done", res.final)
        self.assertEqual(clock.sleeps, [10.0, 20.0])

    def test_a_hosted_model_does_not_wait_for_a_cut_stream(self):
        clock = Clock()
        stub = Stub("https://api.openai.com/v1", [ProviderError("the stream from quant was interrupted")] * 2)
        agent, events = self.make(stub, clock)
        res = agent.run("do the work")
        self.assertEqual(res.status, "provider_error")
        self.assertEqual(clock.sleeps, [])


def reword_rule(state):
    def rule(messages, n):
        last_user = next((str(m.get("content")) for m in reversed(messages) if m.get("role") == "user"), "")
        if n == 1:
            return plan_set("write a.py", "write b.py")
        if n == 2:
            return call("write_file", path="tx.py", content="x = 1\n")
        if ("not done" in last_user or "Which of them" in last_user or "open" in last_user) and n % 2 == 1:
            state["k"] += 1
            return plan_set("write a.py (v%d)" % state["k"], "write b.py")
        return say("Done.")
    return rule


class RewordedPlanTests(EndCase):
    def holds(self):
        return [r for r in self.audit_rows() if r["tool"] == "gate" and r["verdict"] == "final_held"]

    def test_rewording_the_plan_does_not_end_the_run_done_and_the_holds_are_bounded(self):
        state = {"k": 0}
        agent = self.make(reword_rule(state), [PASS_19], max_steps=120)
        res = self.run_agent(agent, "Write a.py and b.py.")
        self.assertNotEqual(res.status, "done", res.final)
        self.assertEqual(res.status, "stall")
        self.assertLessEqual(len(self.holds()), 12)
        self.assertLessEqual(self.model.n, 40)
        self.assertTrue(res.final.startswith("Not finished: plan step 1 of 2 is open: write a.py"), res.final[:200])

    def test_baseline_without_rewording_is_still_a_stall(self):
        def rule(messages, n):
            if n == 1:
                return plan_set("write a.py", "write b.py")
            if n == 2:
                return call("write_file", path="tx.py", content="x = 1\n")
            return say("Done.")
        agent = self.make(rule, [PASS_19], max_steps=120)
        res = self.run_agent(agent, "Write a.py and b.py.")
        self.assertEqual(res.status, "stall")
        self.assertLessEqual(len(self.holds()), 12)


class StallTextTests(EndCase):
    SIZE = "The task asks for a run with 100,000 rows; the largest run seen used 80 rows. Run it at the full size."

    def agent_with_plan(self, steps, done):
        agent = self.make(lambda m, n: say("x"), [PASS_19])
        agent._run_task = GRADE_TASK
        agent.gate.steps, agent.gate.done = list(steps), list(done)
        return agent

    def test_not_finished_keeps_only_the_facts(self):
        agent = self.make(lambda m, n: say("x"), [PASS_19])
        self.assertEqual(agent._not_finished(self.SIZE),
                         "Not finished: The task asks for a run with 100,000 rows; the largest run seen used 80 rows.")
        pct = "Target not met: grade.py shows 97.6%; the task asks at least 98%. Keep fixing the mismatches and run it again."
        self.assertEqual(agent._not_finished(pct), "Not finished: grade.py shows 97.6%; the task asks at least 98%.")

    def test_stall_names_the_open_plan_step_not_the_target_sentence(self):
        # run 11: plan step 3 of 6 open (four work steps open), the size target unmet: the open step is the first line
        agent = self.agent_with_plan(["a", "b", "c write the executor.", "d", "e run the speed test", "f"], [True, True] + [False] * 4)
        with mock.patch.object(agent, "_target", return_value=("size_short", self.SIZE, 80.0)):
            out = agent._miss_first("stall", "stopped")
        self.assertTrue(out.startswith("Not finished: plan step 3 of 6 is open: c write the executor.\n\nstopped"), out)
        self.assertNotIn("Run it at the full size", out)

    def test_with_only_the_last_work_step_open_the_target_line_leads(self):
        agent = self.agent_with_plan(["a", "b", "c run the speed test."], [True, True, False])
        with mock.patch.object(agent, "_target", return_value=("size_short", self.SIZE, 80.0)):
            out = agent._miss_first("stall", "stopped")
        self.assertTrue(out.startswith("Not finished: The task asks for a run with 100,000 rows; the largest run seen used 80 rows.\n\nstopped"), out)
        self.assertNotIn("Run it at the full size", out)

    def test_with_no_open_step_the_target_line_stays(self):
        agent = self.agent_with_plan(["a", "b"], [True, True])
        with mock.patch.object(agent, "_target", return_value=("size_short", self.SIZE, 80.0)):
            out = agent._miss_first("stall", "stopped")
        self.assertTrue(out.startswith("Not finished: The task asks for a run with 100,000 rows"), out)


class CompactionKeepsNotesTests(GateCase):
    def test_the_at_file_text_survives_a_compaction(self):
        provider = ScriptProvider(*[call("read_file", path="a.txt") for _ in range(4)], say("SUMMARY"), say("done"))
        agent = self.agent(provider, context_window=80000, input_budget=60000, keep_turns=1)
        agent.ref_block = "SPEC-FROM-AT-FILE: rows must be sorted"
        ev = threading.Event()
        agent.compact_request = ev
        outer = agent._emit
        count = []

        def on(kind, data):
            outer(kind, data)
            if kind == "context_pct":
                count.append(1)
                if len(count) == 3:
                    ev.set()
        agent._emit = on
        agent.run("read a many times")
        self.assertEqual(len([1 for k, _ in self.events if k == "compaction"]), 1)
        first = str(agent._ctx_messages[1]["content"])
        self.assertIn("SPEC-FROM-AT-FILE", first)
        self.assertEqual(first.count(SUMMARY_LABEL), 1)
        self.assertEqual(first.count("SPEC-FROM-AT-FILE"), 1)


class BadStepAuditTests(GateCase):
    def test_an_unknown_tool_leaves_a_bad_step_row(self):
        provider = ScriptProvider(call("no_such_tool", x=1), say("done"))
        self.agent(provider).run("do it")
        rows = [r for r in self.audit_rows() if r["tool"] == "bad_step"]
        self.assertEqual(len(rows), 1, self.audit_rows())
        self.assertEqual(rows[0]["reason"], "unknown_tool")

    def test_a_runaway_or_cut_reply_is_named_in_the_row(self):
        provider = ScriptProvider(say("done"))
        agent = self.agent(provider)
        agent.run("do it")
        agent._attempt("malformed", why="runaway")
        agent._attempt("malformed", why="length_cut")
        agent._attempt("malformed")
        reasons = [r["reason"] for r in self.audit_rows() if r["tool"] == "bad_step"]
        self.assertEqual(reasons[-3:], ["runaway", "length_cut", "malformed"])

    def test_a_good_step_leaves_none(self):
        provider = ScriptProvider(call("read_file", path="a.txt"), say("done"))
        self.agent(provider).run("read it")
        self.assertFalse([r for r in self.audit_rows() if r["tool"] == "bad_step"])


if __name__ == "__main__":
    unittest.main()
