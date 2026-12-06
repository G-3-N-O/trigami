"""Build 79 (NEXT_BUILD 198): a chat run's step limit grows while the work earns it.

These drive the real Agent through the stub model server (and a scripted provider for the paid-fallback caps). A raise needs
hard evidence (growth.EvidenceJudge): plan ticks alone earn nothing, there is no fixed count of raises, and a job run only
grows when its front end gave it a ceiling.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import growth
from trigami.agent import Agent
from trigami.executor import Executor
from trigami.fallback import (CappedProvider, DayCounter, FallbackConfig, FallbackProvider, RUN_MAX_HINTS,
                              RUN_MAX_STEPS)
from trigami.policy import Policy
from trigami.providers.base import AssistantTurn, ToolCall
from trigami.tools import Toolbox

from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .test_agent import Base

MANY = "\n".join(f"step {i}" for i in range(1, 41))  # a plan that stays open for the whole test


def plan_call(steps: str = MANY):
    return oa_calls(("p", "plan", {"action": "set", "steps": steps}))


def done(n: int):
    return oa_calls((f"d{n}", "plan", {"action": "done", "step": n}))


def write(name: str, content: str, tag: str = "w"):
    return oa_calls((f"{tag}-{name}-{len(content)}", "write_file", {"path": name, "content": content}))


def read():
    return oa_calls(("r", "read_file", {"path": "a.txt"}))


def shell(cmd: str, tag: str = "s"):
    return oa_calls((tag, "shell", {"command": cmd}))


def work_pairs(n: int, prefix: str = "out") -> list[dict]:
    """n rounds of: write a file with content it never had, then tick the next plan step (a plan holds at most 20 steps)."""
    out = []
    for i in range(1, n + 1):
        out += [write(f"{prefix}{i}.txt", "new work " * i), done(i)]
    return out


class GrowthBase(Base):
    def setUp(self):
        super().setUp()
        self.events: list[tuple[str, dict]] = []
        self.confirm_answer = True  # shell commands

    def agent(self, steps: int = 6, **attrs):
        agent = self.make_agent(max_steps=steps, on_event=lambda k, d: self.events.append((k, d)))
        for k, v in attrs.items():
            setattr(agent, k, v)
        return agent

    def messages(self, part: str) -> list[str]:
        return [d.get("message", "") for k, d in self.events if k == "warning" and part in d.get("message", "")]


class EarnedRaiseTests(GrowthBase):
    def test_plan_ticks_with_only_reads_earn_nothing_and_the_refusal_is_said_once(self):
        self.stub.queue(OPENAI_PATH, plan_call(), done(1), read(), read(), done(2), read(), read())
        agent = self.agent(4)
        res = agent.run("do it")
        self.assertEqual(res.status, "budget")
        self.assertEqual(len(self.stub.requests), 4)
        self.assertEqual(agent._ext_count, 0)
        self.assertEqual(len(self.messages("stays at 4 model calls")), 1)

    def test_plan_ticks_plus_new_files_raise_more_than_three_times(self):
        self.stub.queue(OPENAI_PATH, plan_call(), *work_pairs(18), oa_text("All done."))
        agent = self.agent(6)
        res = agent.run("do it")
        self.assertEqual(res.status, "done", res.final)
        self.assertGreater(agent._ext_count, 3)  # no fixed count any more (build 75 stopped at 3)
        raised = self.messages("went from")
        self.assertEqual(len(raised), agent._ext_count)
        self.assertRegex(raised[0], r"the step limit went from 6 to 16 model calls because .*file change")
        self.assertIn(("limit_raised", {"from": 6, "to": 16, "reason": mock.ANY, "job": False}),
                      [(k, d) for k, d in self.events if k == "limit_raised"][:1])
        self.assertEqual(len(self.stub.requests), 1 + 36 + 1)

    def test_a_file_written_back_to_an_earlier_version_is_repeating_and_earns_nothing(self):
        self.stub.queue(OPENAI_PATH, plan_call(), write("b.txt", "one"), done(1), write("b.txt", "two"), done(2),
                        write("b.txt", "one"), read(), read(), read())
        agent = self.agent(8)
        res = agent.run("do it")
        self.assertEqual(res.status, "budget")
        self.assertEqual(agent._ext_count, 0)
        self.assertEqual(len(self.messages("repeating itself")), 1)

    def test_the_same_failing_command_three_times_earns_nothing(self):
        (self.root / "test_it.py").write_text("import sys\nprint('boom')\nsys.exit(1)\n")
        cmd = f"& '{sys.executable}' test_it.py"
        self.stub.queue(OPENAI_PATH, plan_call(), write("out.txt", "real work"), shell(cmd, "s1"), done(1), shell(cmd, "s2"),
                        done(2), shell(cmd, "s3"), read(), read(), read())
        agent = self.agent(9)
        res = agent.run("do it")
        self.assertEqual(res.status, "budget")
        self.assertEqual(agent._ext_count, 0)
        self.assertEqual(len(self.messages("failed the same way")), 1)

    def test_a_failing_check_that_later_passes_earns_a_raise(self):
        (self.root / "test_it.py").write_text("import os, sys\nprint('flag' if os.path.exists('flag.txt') else 'boom')\n"
                                              "sys.exit(0 if os.path.exists('flag.txt') else 1)\n")
        cmd = f"& '{sys.executable}' test_it.py"
        self.stub.queue(OPENAI_PATH, plan_call(), shell(cmd, "s1"), write("flag.txt", "ok"), shell(cmd, "s2"), read(), read(),
                        read(), read(), read(), read(), oa_text("fixed"))
        agent = self.agent(6)
        agent.run("do it")
        self.assertGreaterEqual(agent._ext_count, 1)
        self.assertTrue(any("now passes" in m or "passes after" in m for m in self.messages("went from")), self.messages(""))


class SwitchTests(GrowthBase):
    def script(self, prefix: str = "out"):
        self.stub.queue(OPENAI_PATH, plan_call(), *work_pairs(18, prefix), oa_text("All done."))

    def test_off_never_raises_even_with_evidence(self):
        self.script()
        agent = self.agent(6, grow_mode="off")
        res = agent.run("do it")
        self.assertEqual(res.status, "budget")
        self.assertEqual((agent._ext_count, agent.max_steps, len(self.stub.requests)), (0, 6, 6))

    def test_a_metered_model_stops_at_the_chat_ceiling_and_an_unmetered_one_goes_past_it(self):
        with mock.patch.object(growth, "CHAT_CEILING", 12):
            self.script()
            agent = self.agent(6, grow_mode="on")
            self.assertEqual(agent.run("do it").status, "budget")
            self.assertEqual((agent.max_steps, len(self.stub.requests)), (12, 12))
            self.stub.requests.clear()
            self.stub.script.clear()
            self.script("more")
            agent = self.agent(6, grow_mode="on", unmetered=True)
            res = agent.run("do it")
            self.assertEqual(res.status, "done", res.final)
            self.assertGreater(agent.max_steps, 12)

    def test_a_worker_run_keeps_the_owners_cap(self):
        self.script()
        agent = self.agent(6, extend_budget=False)
        self.assertEqual(agent.run("do it").status, "budget")
        self.assertEqual((agent._ext_count, len(self.stub.requests)), (0, 6))

    def test_a_job_run_without_a_ceiling_never_grows(self):
        self.script()
        agent = self.agent(6, is_job=True)
        self.assertEqual(agent.run("do it").status, "budget")
        self.assertEqual((agent._ext_count, len(self.stub.requests)), (0, 6))

    def test_a_job_run_with_a_ceiling_grows_but_never_past_it(self):
        self.script()
        agent = self.agent(6, is_job=True, raise_ceiling=20)
        self.assertEqual(agent.run("do it").status, "budget")
        self.assertEqual((agent.max_steps, len(self.stub.requests)), (20, 20))
        self.assertTrue(any(d.get("job") is True for k, d in self.events if k == "limit_raised"))

    def test_a_raise_is_gone_on_the_next_run(self):
        self.stub.queue(OPENAI_PATH, plan_call(), *work_pairs(10), oa_text("All done."))
        agent = self.agent(6)
        self.assertEqual(agent.run("do it").status, "done")
        self.assertGreater(agent.max_steps, 6)
        self.stub.queue(OPENAI_PATH, oa_text("ok"))
        agent.run("again")
        self.assertEqual((agent.max_steps, agent._ext_count), (6, 0))


class Scripted:
    """A model that makes real progress forever: a new file and a plan tick per pair of calls."""
    supports_stream = False

    def __init__(self, calls: int):
        self.calls, self.n = 0, calls
        self.script = [AssistantTurn(tool_calls=[ToolCall("p", "plan", {"action": "set", "steps": MANY})])]
        for i in range(1, calls):
            self.script.append(AssistantTurn(tool_calls=[ToolCall(f"w{i}", "write_file",
                                                                  {"path": f"o{i}.txt", "content": "new work " * i})]))
            self.script.append(AssistantTurn(tool_calls=[ToolCall(f"d{i}", "plan", {"action": "done", "step": i})]))
        self.script.append(AssistantTurn(text="done"))

    def chat(self, messages, tools, **kw):
        self.calls += 1
        return self.script.pop(0) if self.script else AssistantTurn(text="done")

    def close(self):
        pass


class PaidFallbackStillCappedTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name) / "home"
        self.ws = Path(self._tmp.name) / "ws"
        self.home.mkdir()
        self.ws.mkdir()

    def agent(self, provider, steps=6):
        ex = Executor(Policy(self.ws), Toolbox(self.ws, trust_env=False), lambda *a: False)
        return Agent(provider, ex, tool_mode="native", max_steps=steps)

    def test_earned_raises_do_not_reset_the_fallback_models_per_run_limits(self):
        primary, fb = Scripted(18), Scripted(0)
        cfg = FallbackConfig(model="claude", on_stuck=True, mode="auto")
        w = FallbackProvider(primary, "local", lambda: fb, "claude", cfg, DayCounter(self.home), lambda *a: True)
        w.nudge_format = True
        resets = []
        real = w.new_run
        w.new_run = lambda: (resets.append(1), real())[1]
        agent = self.agent(w)
        agent.run("do it")
        self.assertGreater(agent._ext_count, 2)
        self.assertEqual(len(resets), 1)  # the raise never starts a new run for the paid model
        # the paid model still gets at most RUN_MAX_STEPS steps and RUN_MAX_HINTS hints in this run
        msgs = [{"role": "user", "content": "chat"}]
        got = [w._fallback(msgs, None, {}, "x", None, "stuck") for _ in range(3)]
        self.assertEqual(sum(g is not None for g in got), RUN_MAX_STEPS)
        self.assertEqual(w.last_outcome, "run_limit")
        self.assertEqual(fb.calls, RUN_MAX_STEPS)
        self.assertEqual(RUN_MAX_HINTS, 2)

    def test_the_daily_cap_on_a_chosen_by_hand_program_still_refuses(self):
        inner = Scripted(18)
        capped = CappedProvider(inner, "claude-cli", 8, DayCounter(self.home))
        agent = self.agent(capped)
        res = agent.run("do it")
        self.assertNotEqual(res.status, "done")
        self.assertEqual(inner.calls, 8)  # the raise to 16 calls could not buy one more paid call


if __name__ == "__main__":
    unittest.main()
