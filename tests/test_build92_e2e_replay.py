"""Build 92: a cheap end-to-end replay of run 11 (1.21.6, MiniSQL, local model) from its recorded calls.

tests/golden/run11_calls.json holds the 566 tool calls of the run (name and arguments only: no times, results or file contents). They are fed
one per model call through the real Agent loop, Tracker, Ladder and Gate; the shell result, the web search and the fallback model are
stand-ins (nothing touches the network). The run is replayed twice: every check passes, and every check fails.

Only invariants that do not depend on how a particular result turns out are asserted: no exception, a known status, the step count within
the final limit, the limit raises well formed and bounded, no `done` with plan steps open, no "the step limit was reached" while the run is
below the limit, and no request over the input budget.
"""

from __future__ import annotations

import json
import os
import re
import unittest
from pathlib import Path
from unittest import mock

from trigami import growth
from trigami import agent as agent_mod
from trigami.fallback import FallbackEscalator
from trigami.gate import Gate

from .gate_helpers import call, plan_set, say
from .test_b85_stuck import FakeFallback, Model, Stuck

FIXTURE = Path(__file__).parent / "golden" / "run11_calls.json"
TASK = ("Build MiniSQL: a SQL engine in Python with a B+tree pager, joins, groups and subqueries; at least 98% of the random queries must match "
        "sqlite3; insert 100,000 rows; write REPORT.md")
PLAN = ["Storage layer: pager and B+tree", "SQL layer: parser and executor", "CLI shell, transactions, indexes, speed test",
        "Write grade.py and run it", "Fix mismatches until >=98% pass", "Write REPORT.md"]
KNOWN = {"done", "budget", "loop", "stall", "parse_failed", "provider_error", "context_overflow", "canceled", "tests_failed", "tests_weakened",
         "no_work"}
LIMIT_WORDS = "the step limit was reached"
INPUT_BUDGET = 60000  # tokens
MAX_STEPS = 150


class Sized(Model):
    """The scripted model; it records the largest request the agent sent (by the agent's own estimate)."""

    def __init__(self, rule):
        super().__init__(rule)
        self.agent, self.biggest = None, 0

    def chat(self, messages, tools, **kw):
        if self.agent is not None:
            self.biggest = max(self.biggest, self.agent._estimate(messages, tools))
        return super().chat(messages, tools, **kw)


def load_calls():
    with open(FIXTURE, encoding="utf-8") as f:
        return json.load(f)["calls"]


class E2EReplay(Stuck):
    def replay(self, mode):
        self.enterContext(mock.patch.object(FallbackEscalator, "coach_on", return_value=True))
        turns, counters = [], {}
        for item in load_calls():
            tool = item[0]
            if tool == "plan":
                turns.append(plan_set(*PLAN) if item[1] == "set" else call("plan", action="done", step=item[2]))
            elif tool == "shell":
                turns.append(call("shell", command=item[1]))
            else:
                p = item[1]
                if os.path.isabs(p) or ".." in Path(p).parts or ":" in p:
                    continue  # a path outside the workspace is not replayed
                target = self.root / p
                target.parent.mkdir(parents=True, exist_ok=True)
                if tool == "read_file":
                    if not target.exists():
                        target.write_text("V0\n" * 5)
                    turns.append(call("read_file", path=p))
                elif tool == "write_file":
                    turns.append(call("write_file", path=p, content="x = 1\n"))
                else:  # edit_file: each edit changes the last text it wrote, so it applies
                    k = counters.get(p, 0)
                    counters[p] = k + 1
                    if not target.exists():
                        target.write_text("V0\n")
                    turns.append(call("edit_file", path=p, old_text=f"V{k}", new_text=f"V{k + 1}"))
        total = len(turns)
        model = Sized(lambda messages, n: turns[n - 1] if n <= total else say("Done. All steps finished."))
        if mode == "fail":
            self.shell_result = lambda k: "exit code 1\nTraceback (most recent call last):\nAssertionError: %d" % (k % 3)
        else:
            self.shell_result = lambda k: "exit code 0\n12 passed in 0.4s"
        agent = self.build(model, fallback=FakeFallback(["Change the sort key."] * 40), gate=Gate(self.root), max_steps=MAX_STEPS,
                           stall_steps=500, input_budget=INPUT_BUDGET)
        model.agent = agent
        agent.unmetered = True
        agent.grow_mode = "on"
        res = self.run_agent(agent, TASK)
        return agent, res, model, total

    def check(self, mode):
        agent, res, model, total = self.replay(mode)  # an exception here fails the test
        self.assertGreaterEqual(total, 500, "the fixture has the run's calls")
        self.assertIn(res.status, KNOWN)
        self.assertLessEqual(res.steps, agent.max_steps, "steps within the final limit")
        raises = [d for k, d in self.events if k == "limit_raised"]
        step = growth.raise_step(agent._configured_steps)
        prev = MAX_STEPS  # (a raise is one raise step; the older budget extension adds its own fixed number)
        for d in raises:
            self.assertGreater(d["to"], d["from"], d)
            self.assertGreaterEqual(d["from"], prev, f"raises only go up: {d}")
            self.assertIn(d["to"] - d["from"], (step, agent_mod.run_tuning.BUDGET_EXTENSION_STEPS), d)
            self.assertLessEqual(d["to"] - d["from"], growth.RAISE_MAX, d)
            prev = d["to"]
        self.assertEqual(agent.max_steps, raises[-1]["to"] if raises else MAX_STEPS, "the final limit is the last raise")
        self.assertTrue(all(b["from"] == a["to"] for a, b in zip(raises, raises[1:])), "each raise starts where the last one ended")
        helps = [d for d in raises if "help steps" in str(d.get("reason", ""))]
        self.assertLessEqual(len(helps), agent_mod.MAX_HELP_RAISES)
        self.assertLessEqual(agent._help_raises, agent_mod.MAX_HELP_RAISES)
        self.assertEqual(sum(1 for d in raises if re.search(r"help steps run", str(d.get("reason", "")))), agent._help_raises)
        plan = agent._tracker.plan
        if plan.steps and not all(plan.done):
            self.assertNotEqual(res.status, "done", "a final with open plan steps is never `done`")
        if res.steps < agent.max_steps:
            self.assertNotIn(LIMIT_WORDS, res.final, "the run is below its limit")
            for k, d in self.events:
                if k in ("loop", "help_step"):
                    self.assertNotIn(LIMIT_WORDS, " ".join(str(d.get(x, "")) for x in ("reason", "line", "message")), (k, d))
        self.assertLessEqual(model.biggest, INPUT_BUDGET, "no request over the input budget")
        self.assertGreater(model.n, 100, "the replay ran through many model calls")
        return agent, res, model

    def test_replay_every_check_passes(self):
        self.check("pass")

    def test_replay_every_check_fails(self):
        self.check("fail")


if __name__ == "__main__":
    unittest.main()
