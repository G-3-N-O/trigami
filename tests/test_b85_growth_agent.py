"""Build 85 (NEXT_BUILD 237): through the REAL agent loop, a chat run on a model that costs nothing per call has no step ceiling.

The model is the project's stub model server (and the scripted provider for the paid daily cap). These need the
`_maybe_extend` change in trigami/agent.py (a chat run with `unmetered` set has no ceiling); until it is applied the
first test fails because the run stops at growth.CHAT_CEILING."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import growth
from trigami.agent import Agent
from trigami.executor import Executor
from trigami.fallback import CappedProvider, DayCounter
from trigami.policy import Policy
from trigami.tools import Toolbox

from .stub_server import OPENAI_PATH, oa_text
from .test_build79_chat_growth import GrowthBase, Scripted, done, plan_call, read, shell, work_pairs, write


class UnmeteredChatTests(GrowthBase):
    def check_script(self, segments: int, per: int = 48):
        """`segments` rounds of: a new file, a check that passes (new evidence: files changed since it last ran), then
        per-2 more new files. Each round is shorter than one raise (50 steps), so every window holds fresh evidence."""
        (self.root / "test_it.py").write_text("print('ok')\n")
        cmd = f"& '{sys.executable}' test_it.py"
        out = [plan_call()]
        for i in range(segments):
            out.append(write(f"seg{i}.txt", f"segment {i} " * (i + 1), "c"))
            out.append(shell(cmd, f"chk{i}"))
            out += [write(f"fill{i}_{j}.txt", f"filler {i} {j} " * (j + 1), "f") for j in range(per - 2)]
        out.append(oa_text("All done."))
        return out

    def test_a_run_that_keeps_passing_new_checks_goes_past_1000_steps(self):
        self.stub.queue(OPENAI_PATH, *self.check_script(24))
        agent = self.agent(100, grow_mode="on", unmetered=True)
        res = agent.run("do it")
        self.assertEqual(res.status, "done", res.final)
        self.assertGreater(len(self.stub.requests), growth.CHAT_CEILING)
        self.assertGreater(agent.max_steps, growth.CHAT_CEILING)
        last = [d for k, d in self.events if k == "limit_raised"][-1]
        self.assertGreater(last["to"], growth.CHAT_CEILING)  # "Step 1,240 of 1,300" still makes sense: a raise adds raise_step() at a time
        self.assertEqual(last["to"] - last["from"], growth.raise_step(100))
        self.assertTrue(all(d["reason"] for k, d in self.events if k == "limit_raised"), "every raise says why")

    def test_the_same_run_on_a_paid_model_still_stops_at_the_chat_ceiling(self):
        with mock.patch.object(growth, "CHAT_CEILING", 160):
            self.stub.queue(OPENAI_PATH, *self.check_script(6))
            agent = self.agent(100, grow_mode="on", unmetered=False)
            self.assertEqual(agent.run("do it").status, "budget")
            self.assertEqual((agent.max_steps, len(self.stub.requests)), (160, 160))

    def test_off_never_raises_on_an_unmetered_model_either(self):
        self.stub.queue(OPENAI_PATH, plan_call(), *work_pairs(18), oa_text("All done."))
        agent = self.agent(6, grow_mode="off", unmetered=True)
        self.assertEqual(agent.run("do it").status, "budget")
        self.assertEqual((agent._ext_count, len(self.stub.requests)), (0, 6))

    def test_a_run_that_repeats_itself_still_stops_with_no_ceiling(self):
        (self.root / "test_it.py").write_text("import sys\nprint('boom')\nsys.exit(1)\n")
        cmd = f"& '{sys.executable}' test_it.py"
        self.stub.queue(OPENAI_PATH, plan_call(), write("out.txt", "real work"), shell(cmd, "s1"), done(1), shell(cmd, "s2"),
                        done(2), shell(cmd, "s3"), read(), read(), read())
        agent = self.agent(9, grow_mode="on", unmetered=True)
        res = agent.run("do it")
        self.assertEqual(res.status, "budget")
        self.assertEqual(agent._ext_count, 0)
        self.assertEqual(len(self.messages("failed the same way")), 1)

    def test_a_run_with_no_evidence_stops_with_no_ceiling(self):
        self.stub.queue(OPENAI_PATH, plan_call(), read(), read(), read(), read(), read(), read())
        agent = self.agent(4, grow_mode="on", unmetered=True)
        self.assertEqual(agent.run("do it").status, "budget")
        self.assertEqual((agent._ext_count, len(self.stub.requests)), (0, 4))

    def test_a_worker_run_keeps_the_owners_cap_on_an_unmetered_model(self):
        self.stub.queue(OPENAI_PATH, plan_call(), *work_pairs(18), oa_text("All done."))
        agent = self.agent(6, grow_mode="on", unmetered=True, extend_budget=False)
        self.assertEqual(agent.run("do it").status, "budget")
        self.assertEqual((agent._ext_count, len(self.stub.requests)), (0, 6))


class PaidCapsStillHoldTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name) / "home"
        self.ws = Path(self._tmp.name) / "ws"
        self.home.mkdir()
        self.ws.mkdir()

    def test_a_raise_never_lifts_the_daily_cap_of_a_chosen_by_hand_paid_program(self):
        inner = Scripted(18)
        capped = CappedProvider(inner, "claude-cli", 8, DayCounter(self.home))
        ex = Executor(Policy(self.ws), Toolbox(self.ws, trust_env=False), lambda *a: False)
        agent = Agent(capped, ex, tool_mode="native", max_steps=6)
        agent.unmetered = True  # even if a front end got the model wrong, the cap on the calls holds
        res = agent.run("do it")
        self.assertNotEqual(res.status, "done")
        self.assertEqual(inner.calls, 8)


if __name__ == "__main__":
    unittest.main()
