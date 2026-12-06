"""Build 92: the end of run 11 (1.21.6, MiniSQL, local model) replayed through the real Agent loop.

Run 11 stopped `stall` at step 623 of 650 ("the step limit was reached and every recovery step was tried, twice"). A limit raise with no new
evidence started the forced help (`Tracker.force_help`, `help_to_the_end`); the model then ticked plan step 2, which reset the ladder but not
the flag, so the next model call climbed again from rung 1 (search, fallback question, search, question) and both rounds ran out.

The script: a 6-step plan, step 1 done, a coached local run (the fallback model only advises), reads that show nothing new until the
limit is near (the raise that forces the help), the help steps, then plan step 2 ticked (done_ok), then about 25 ordinary working calls.
Asserted: no help rung and no fallback question after the tick, no `stall` there, no text that says "the step limit was reached" while
the step is below the limit. A control patches the Tracker so progress does not clear the flag and shows the same script then climbs the
help again right after the tick (the early stall of run 11), so the test bites.
Every message the local model gets from the tick onward is written to TRIGAMI_B92_REPLAY_OUT (skipped when that folder cannot be made).
"""

from __future__ import annotations

import dataclasses
import os
import unittest
from unittest import mock

from trigami import track

from .gate_helpers import call, plan_set, say
from .test_build87_end import End

REPLAY_OUT = os.environ.get("TRIGAMI_B92_REPLAY_OUT", r"C:\tmp\trigami-scratch\b92\replay_run11_b92.txt")
PLAN = ["write the SQL parser", "write the planner", "write the executor", "write the index code", "run it with 100000 rows", "write the notes"]
LIMIT_WORDS = "the step limit was reached"
WORK_CALLS = 25  # ordinary working calls after the tick


def _flag_never_cleared():
    """The old behavior: progress cleared the ladder but `help_to_the_end` stayed set (a False assigned later is ignored)."""
    def get(self):
        return self.__dict__.get("_hte", False)

    def put(self, value):
        if value or "_hte" not in self.__dict__:
            self.__dict__["_hte"] = bool(value)
    return mock.patch.object(track.Tracker, "help_to_the_end", property(get, put), create=True)


class Replay(End):
    def local(self, rule):
        agent = self.make(rule, max_steps=12, unmetered=True, grow_mode="on")
        agent.provider.cfg = dataclasses.replace(agent.provider.cfg, daily_cap=10**6)  # the fallback model is available as coach
        return agent

    def script(self):
        st = {"help_at": None, "tick": None}

        def rule(messages, n):
            if st["help_at"] is None and any("Stuck:" in str(m.get("content")) for m in messages):
                st["help_at"] = n  # the forced help reached the model
            if n == 1:
                return plan_set(*PLAN)
            if n == 2:
                return call("write_file", path="sql.py", content="X = 1\n")
            if n == 3:
                return call("plan", action="done", step=1)
            if st["help_at"] is None:
                return call("read_file", path=f"missing_{n}.py")  # no new evidence while the limit comes near
            k = n - st["help_at"]
            if k == 0:
                return call("write_file", path="planner.py", content="P = 1\n")
            if k == 1:
                st["tick"] = n
                return call("plan", action="done", step=2)
            j = n - st["tick"]  # 1.. ordinary working calls after the tick
            if j == WORK_CALLS + 1:
                st["cut"] = len(self.audit_rows())  # what counts is the window of the ordinary working calls
            if j > WORK_CALLS:  # the window is over: the model answers (held by the gate while plan steps are open, so the run ends soon)
                return say("I stop here.")
            if j % 4 == 0:
                return call("write_file", path=f"work_{j}.py", content=f"V = {j}\n")  # the work goes on: a new file now and then
            if j % 4 == 2:
                return call("shell", command="python -m pytest tests -q")  # a check that passes
            p =f"work_{j}.py"
            (self.root / p).write_text(f"V = {j}\n")
            return call("read_file", path=p)
        return rule, st

    def go(self, *, patched=False):
        rule, st = self.script()
        agent = self.local(rule)
        self.shell_result = lambda k: "exit code 0\n12 passed in 0.4s"
        task = "Build a SQL engine and run it with 100000 rows."
        if patched:
            with _flag_never_cleared():
                res = self.run_agent(agent, task)
        else:
            res = self.run_agent(agent, task)
        return agent, res, st

    def tick_row(self):
        rows = self.audit_rows()
        idx = [i for i, r in enumerate(rows) if r["tool"] == "gate" and r.get("args", {}).get("decision") == "done_ok" and r["args"].get("step") == 2]
        self.assertTrue(idx, "plan step 2 was accepted (done_ok)")
        return rows, idx[0]

    def received(self, st):
        """Every message the model gets from the tick onward: the trailing user and tool messages of each call, each text once, in order."""
        out, seen_text = [], set()
        for i, msgs in enumerate(self.model.calls):
            if i + 1 <= st["tick"]:
                continue
            tail = []
            for m in reversed(msgs):
                if m.get("role") == "assistant":
                    break
                tail.append(m)
            for m in reversed(tail):
                text = str(m.get("content"))
                if text not in seen_text:
                    seen_text.add(text)
                    out.append(f"[call {i + 1}] {m.get('role')}:\n{text}")
        return out

    def test_after_the_tick_no_help_rung_and_no_fallback_question_and_no_stall(self):
        agent, res, st = self.go()
        self.assertIsNotNone(st["help_at"], "the forced help reached the model")
        self.assertIsNotNone(st["tick"], "plan step 2 was ticked")
        self.assertTrue(any("help steps run" in str(d.get("reason", "")) for d in self.raised()), "a limit raise started the forced help")
        self.assertEqual(agent._tracker.plan.done[:2], [True, True])
        rows, tick = self.tick_row()
        before = [d for k, d in self.events if k == "help_step" and d.get("status") == "fired" and d.get("step", 0) <= st["tick"]]
        self.assertTrue(before, "the forced help took its first step before the tick")
        after = [r["tool"] for r in rows[tick + 1:st.get("cut", len(rows))] if r["tool"] in ("harness_search", "model_fallback", "set_aside")]
        self.assertEqual(after, [], "no help rung and no fallback question after the tick")
        late = [(n, m) for m, n in self.marks if st["tick"] + 1 < n <= st["tick"] + WORK_CALLS]
        self.assertEqual(late, [], "no stuck or help note after the tick")
        for i, msgs in enumerate(self.model.calls):
            if st["tick"] + 1 < i + 1 <= st["tick"] + WORK_CALLS:
                self.assertFalse(any("Stuck:" in str(m.get("content")) for m in msgs[-2:]), f"a stuck note reached call {i + 1}")
        self.assertGreaterEqual(self.model.n, st["tick"] + WORK_CALLS, "the run kept working for the ordinary calls")
        self.assertIn("cut", st)
        self.assertFalse(any(k == "help_step" and st["tick"] < d.get("step", 0) <= st["tick"] + WORK_CALLS for k, d in self.events), "no help_step event")
        # the run does not end `stall` at the tick, nor at all in this script's window
        self.assertNotIn("every recovery step was tried", res.final)
        self.assertLessEqual(agent._help_raises, 30)
        # no stop or note says the limit was reached while the step is below it (the one allowed warning is the extension's own, at the limit)
        self.assertLess(agent.max_steps, 10**6)
        for k, d in self.events:
            text = " ".join(str(d.get(x, "")) for x in ("reason", "line", "message"))
            if k in ("loop", "help_step", "limit_raised") or (k == "warning" and "help still untried" not in text):
                self.assertNotIn(LIMIT_WORDS, text, (k, d))
        self.assertNotIn(LIMIT_WORDS, res.final)
        self.write_log(st, res, agent)

    def test_control_the_old_flag_behavior_climbs_again_after_the_tick(self):
        agent, res, st = self.go(patched=True)
        self.assertIsNotNone(st["tick"])
        rows, tick = self.tick_row()
        climbed = [r["tool"] for r in rows[tick + 1:st.get("cut", len(rows))] if r["tool"] in ("harness_search", "model_fallback")]
        self.assertTrue(climbed, "with the flag left set the help climbs from rung 1 right after the tick")

    def write_log(self, st, res, agent):
        head = (f"Build 92: what the local model receives from the tick of plan step 2 onward (replay of run 11's end).\n"
                f"status {res.status}; model calls {self.model.n}; tick at call {st['tick']}; limit now {agent.max_steps}.\n")
        body = "\n\n=====\n\n".join(self.received(st))
        try:
            os.makedirs(os.path.dirname(REPLAY_OUT), exist_ok=True)
            with open(REPLAY_OUT, "w", encoding="utf-8") as f:
                f.write(head + "\n" + body + "\n")
        except OSError:
            pass


if __name__ == "__main__":
    unittest.main()
