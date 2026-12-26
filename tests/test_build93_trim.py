"""Build 93: one trim rule. A trim (elision) makes the engine read the whole prompt again, so it happens rarely and deeply: only when
the request is past 80% of the input budget and the trim frees at least 15% of it (`trim_due`). When a request is over the budget:
a trim that frees enough and makes it fit, else compaction, else a plain forced trim, else the stop. The real Agent loop with a
scripted model; no network, no engine, nothing outside temp folders."""

from __future__ import annotations

import json
import unittest
from unittest import mock

import trigami.agent as agent_mod
from trigami.agent import Agent, ELIDE_AT_TOKENS, TRIM_AT, TRIM_FREES, trim_due
from trigami.filemap import FileMap
from trigami.track import Tracker

from .gate_helpers import GateCase, ScriptProvider, call, say
from .test_b85_stuck import Model, Stuck

KEEP = 8
BUDGET = 12000
MARK = "Project files (name:"


def history(n: int, body: int = 900) -> list[dict]:
    """system, task, then assistant write_file calls with big bodies alternating with short tool results."""
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "task"}]
    i = 0
    while len(msgs) < n:
        text = f"file {i}\n" + ("x" * body)
        msgs.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": f"c{i}", "type": "function", "function": {"name": "write_file", "arguments": json.dumps({"path": f"f{i}.txt", "content": text})}}]})
        if len(msgs) < n:
            msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": "ok"})
        i += 1
    return msgs


def want(n: int) -> int:
    return ((n - KEEP) // 4) * 4


class TrimDueTests(unittest.TestCase):
    def test_constants(self):
        self.assertEqual((TRIM_AT, TRIM_FREES), (0.80, 0.15))
        for gone in ("ELIDE_STEP", "ELIDE_AT_BUDGET"):
            self.assertFalse(hasattr(agent_mod, gone), gone)

    def test_edges(self):
        b = 1000
        self.assertTrue(trim_due(801, 651, b))  # past 80%, frees exactly 15%
        self.assertFalse(trim_due(800, 500, b))  # exactly 80% is not past it
        self.assertFalse(trim_due(799, 100, b))  # just under 80%
        self.assertFalse(trim_due(801, 652, b))  # frees 149, under 15%
        self.assertTrue(trim_due(1200, 300, b))  # over the budget and a big trim
        self.assertFalse(trim_due(900, 900, b))  # frees nothing

    def test_scales_with_the_budget(self):
        self.assertFalse(trim_due(8100, 7000, 10000))
        self.assertTrue(trim_due(8100, 6500, 10000))


class PayloadTests(GateCase):
    def make(self, budget=BUDGET, **kw):
        return self.agent(ScriptProvider(), elide_after=KEEP, input_budget=budget, **kw)

    def first_n(self, a) -> int:
        return next(n for n in range(10, 1000, 2) if a._estimate(history(n), None) > BUDGET * TRIM_AT)

    def test_no_trim_below_the_trigger(self):
        a = self.make()
        n = self.first_n(a) - 2
        a._payload(history(n), "", None)
        self.assertEqual(a._elide_cut, 0)
        self.assertEqual([r for r in self.audit_rows() if r["tool"] == "elision"], [])

    def test_a_trim_cuts_to_len_minus_eight_rounded_and_keeps_the_newest_whole(self):
        a = self.make()
        n = self.first_n(a)
        msgs = history(n)
        payload = a._payload(msgs, "", None)
        self.assertEqual(a._elide_cut, want(n))
        self.assertGreaterEqual(len(msgs) - a._elide_cut, KEEP)
        self.assertEqual(a._elide_cut % 4, 0)
        self.assertEqual(json.dumps(payload[-KEEP:], sort_keys=True), json.dumps(msgs[-KEEP:], sort_keys=True))

    def test_the_audit_row_names_what_was_freed(self):
        a = self.make()
        n = self.first_n(a)
        a._payload(history(n), "", None)
        row = [r for r in self.audit_rows() if r["tool"] == "elision"][-1]["args"]
        self.assertEqual((row["old_cut"], row["new_cut"], row["messages"], row["forced"]), (0, want(n), n, False))
        self.assertGreaterEqual(row["frees"], TRIM_FREES * BUDGET)
        self.assertGreater(row["est_tokens"], TRIM_AT * BUDGET)
        self.assertIsInstance(row["frees"], int)

    def test_after_a_trim_small_growth_does_not_trim_again(self):
        a = self.make()
        n = self.first_n(a)
        a._payload(history(n), "", None)
        held = a._elide_cut
        for k in range(n + 1, n + 21):  # twenty more messages: ten more writes
            a._payload(history(k), "", None)
            self.assertEqual(a._elide_cut, held, f"trimmed again at {k}")
        self.assertEqual(len([r for r in self.audit_rows() if r["tool"] == "elision"]), 1)

    def test_trims_over_a_long_growth_are_few_and_each_frees_the_floor(self):
        a = self.make()
        moves = 0
        for n in range(40, 220, 2):
            before = a._elide_cut
            a._payload(history(n), "", None)
            moves += a._elide_cut != before
        self.assertLessEqual(moves, 12)  # 90 growth steps
        self.assertGreaterEqual(moves, 2)
        for r in [r["args"] for r in self.audit_rows() if r["tool"] == "elision"]:
            self.assertGreaterEqual(r["frees"], TRIM_FREES * BUDGET)

    def test_a_trim_that_would_free_too_little_waits(self):
        a = self.make()
        short = history(80, body=300)  # bodies under speed.ELIDE_MIN_CHARS: nothing can be shortened, so nothing is freed
        self.assertGreater(a._estimate(short, None), TRIM_AT * BUDGET - 4000)
        for n in range(40, 120, 2):
            a._payload(history(n, body=300), "", None)
        self.assertEqual(a._elide_cut, 0)
        self.assertEqual([r for r in self.audit_rows() if r["tool"] == "elision"], [])

    def test_no_budget_uses_the_nominal_budget_and_does_not_trim_every_step(self):
        a = self.agent(ScriptProvider(), elide_after=KEEP)  # no input budget
        self.assertFalse(a.input_budget)
        nominal = ELIDE_AT_TOKENS / TRIM_AT
        small = next(n for n in range(10, 1000, 2) if a._estimate(history(n), None) > ELIDE_AT_TOKENS)
        a._payload(history(small - 4), "", None)
        self.assertEqual(a._elide_cut, 0)  # under the trigger
        moves = 0
        for n in range(small - 4, small + 150, 2):
            before = a._elide_cut
            payload = a._payload(history(n), "", None)
            moves += a._elide_cut != before
            self.assertLess(a._estimate(payload, None), nominal * 1.1)
        self.assertGreaterEqual(moves, 1)
        self.assertLess(moves, 10)  # 75 steps, a handful of trims

    def test_a_forced_trim_ignores_the_floor(self):
        a = self.make()
        n = self.first_n(a)
        a._payload(history(n), "", None)
        a._payload(history(n + 4), "", None, force_elide=True)
        self.assertEqual(a._elide_cut, want(n + 4))
        row = [r for r in self.audit_rows() if r["tool"] == "elision"][-1]["args"]
        self.assertIs(row["forced"], True)
        self.assertLess(row["frees"], TRIM_FREES * BUDGET)

    def test_a_trim_leaves_the_history_unchanged(self):
        a = self.make()
        n = self.first_n(a)
        msgs = history(n)
        before = json.dumps(msgs, sort_keys=True)
        a._payload(msgs, "", None)
        self.assertEqual(json.dumps(msgs, sort_keys=True), before)


class MapTests(GateCase):
    def tracker(self):
        (self.root / "engine.py").write_text("def run():\n    pass\n")
        tr = Tracker("goal", 100, ladder=None)
        tr.fm = FileMap(self.root)
        tr.anchor(2)
        tr.filemap_note(force=True)  # the map has gone out once
        return tr

    def first_n(self, a):
        return next(n for n in range(10, 1000, 2) if a._estimate(history(n), None) > BUDGET * TRIM_AT)

    def test_a_regular_trim_carries_the_map_and_a_forced_trim_does_not(self):
        a = self.agent(ScriptProvider(), elide_after=KEEP, input_budget=BUDGET)
        a._tracker = self.tracker()
        n = self.first_n(a)
        out = a._payload(history(n), "", None)
        self.assertGreater(a._elide_cut, 0)
        self.assertTrue(any(MARK in str(m.get("content")) for m in out), "the trim carried no map")
        b = self.agent(ScriptProvider(), elide_after=KEEP, input_budget=BUDGET)
        b._tracker = self.tracker()
        out = b._payload(history(n), "", None, force_elide=True)
        self.assertGreater(b._elide_cut, 0)
        self.assertFalse(any(MARK in str(m.get("content")) for m in out), "a forced trim carried a map")

    def test_a_trim_that_rescues_an_over_budget_request_carries_no_map(self):
        a = self.agent(ScriptProvider(), elide_after=KEEP, input_budget=BUDGET)
        a._tracker = self.tracker()
        n = next(n for n in range(10, 2000, 2) if a._estimate(history(n), None) > BUDGET
                 and a._cut_request(history(n), None, want(n)) <= BUDGET)
        out = a._payload(history(n), "", None)
        self.assertGreater(a._elide_cut, 0)
        self.assertFalse(any(MARK in str(m.get("content")) for m in out), "the over-budget rescue trim carried a map")
        self.assertLessEqual(a._estimate(out, None), BUDGET)


class RescueOrderTests(Stuck):
    """The main loop when a request goes over the budget. A scripted model writes a 900-character file each step (the old ones can be
    shortened); at call `jump` it reads a big file, which pushes the next request over the budget in one step, and the run ends with
    that request. Numbers (estimate, budget 10,000): 22 messages 8,073; the big read adds about 3,000."""

    def setUp(self):
        super().setUp()
        (self.root / "big.txt").write_text("word " * 2600)
        self.compactions: list[int] = []  # the elision cut just after each compaction

    def run_loop(self, jump, keep=KEEP, compact=None, budget=10000):
        def rule(messages, n):
            if n > jump:
                return say("done")
            if n == jump:
                return call("read_file", path="big.txt")
            return call("write_file", path=f"m{n % 5}.txt", content="y" * 900)
        self.model = Model(rule)
        agent = self.build(self.model, max_steps=jump + 20, elide_after=keep, ladder=False, input_budget=budget)
        agent.tool_groups = False  # 2.0.0: the sizes here are calibrated on the full tool list (a shorter list makes the trim fit)
        real = Agent._compact

        def wrapped(self_, messages, goal, hooks, manual=False):
            did = compact(self_, messages, goal, hooks, manual) if compact else real(self_, messages, goal, hooks, manual)
            if did:
                self.compactions.append(self_._elide_cut)
            return did
        with mock.patch.object(Agent, "_compact", wrapped):
            res = self.run_agent(agent)
        self.agent = agent
        return res

    def elisions(self):
        return [r["args"] for r in self.audit_rows() if r["tool"] == "elision"]

    def kinds(self):
        return [k for k, _d in self.events if k in ("elision", "compaction")]

    def test_a_big_enough_trim_saves_the_request_with_no_compaction(self):
        res = self.run_loop(jump=11)
        self.assertEqual(res.status, "done")
        self.assertEqual(self.kinds(), ["elision"])
        row = self.elisions()[0]
        self.assertIs(row["forced"], False)
        self.assertGreaterEqual(row["frees"], TRIM_FREES * 10000)
        self.assertGreater(row["est_tokens"], 10000)  # it was over the budget when the trim fixed it

    def test_too_little_to_free_means_compaction_and_no_elision_row(self):
        res = self.run_loop(jump=10)  # the trim would free about 1,300 tokens, under the 1,500 floor
        self.assertEqual(res.status, "done")
        self.assertEqual(self.kinds(), ["compaction"])
        self.assertEqual(self.elisions(), [])
        self.assertEqual(self.compactions, [0])  # the cut is 0 after a compaction

    def test_a_trim_that_would_not_fit_the_request_waits_for_the_compaction(self):
        res = self.run_loop(jump=9, budget=8600)  # the trim is due (frees about 1,480, floor 1,290) but 10,240 - 1,480 is still over 8,600
        self.assertEqual(res.status, "done")
        self.assertEqual(self.kinds(), ["compaction"])
        self.assertEqual(self.elisions(), [])

    def test_compaction_that_cuts_nothing_falls_back_to_the_plain_forced_trim(self):
        res = self.run_loop(jump=10, keep=12, compact=lambda *a: False)  # frees about 890: under the floor, but enough to fit
        self.assertEqual(res.status, "done", res.final)
        rows = self.elisions()
        self.assertEqual([r["forced"] for r in rows], [True])
        self.assertLess(rows[0]["frees"], TRIM_FREES * 10000)
        self.assertEqual(self.kinds(), ["elision"])  # no compaction came after the forced trim

    def test_the_stop_is_still_there_when_nothing_helps(self):
        with mock.patch.object(Agent, "_shorten_results", lambda *a: False):  # build 124: the big read alone would now be shortened to fit
            res = self.run_loop(jump=10, keep=60, compact=lambda *a: False)
        self.assertEqual(res.status, "context_overflow")
        self.assertEqual(self.elisions(), [])


if __name__ == "__main__":
    unittest.main()
