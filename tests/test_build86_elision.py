"""Builds 86 and 93: the elision cut is held and moves rarely. Since build 93 the rule is `trim_due`: the request is past TRIM_AT of
the input budget and the trim frees at least TRIM_FREES of it; then the cut goes all the way to the newest allowed position. A forced
move still ignores the floor, and the newest `elide_after` messages are always sent whole."""

import json
import unittest

import trigami.agent as agent_mod
from trigami.agent import TRIM_AT, TRIM_FREES

from .gate_helpers import GateCase, ScriptProvider

KEEP = 8
BUDGET = 30000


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


class RareMovesTests(GateCase):
    def make(self):
        return self.agent(ScriptProvider(), elide_after=KEEP, input_budget=BUDGET)

    def first_n(self, a) -> int:
        """The shortest history whose whole request passes the first-cut trigger."""
        return next(n for n in range(10, 1000, 2) if a._estimate(history(n), None) > BUDGET * TRIM_AT)

    def run_growth(self, a, upto=300):
        moves, cuts, peak = 0, [], 0
        for n in range(40, upto, 2):
            before = a._elide_cut
            payload = a._payload(history(n), "", None)
            if a._elide_cut != before:
                moves += 1
                cuts.append((before, a._elide_cut))
            peak = max(peak, a._estimate(payload, None))
        return moves, cuts, peak

    def test_the_request_stays_in_budget_and_moves_are_rare(self):
        a = self.make()
        moves, cuts, peak = self.run_growth(a)
        self.assertLess(peak, BUDGET)
        self.assertGreaterEqual(moves, 2)
        self.assertLessEqual(moves, 10)  # 130 growth steps, a handful of trims

    def test_every_move_frees_at_least_the_floor_and_lands_on_the_newest_allowed_cut(self):
        a = self.make()
        self.run_growth(a)
        rows = [r["args"] for r in self.audit_rows() if r["tool"] == "elision"]
        self.assertGreaterEqual(len(rows), 2)
        for r in rows:
            self.assertGreaterEqual(r["frees"], TRIM_FREES * BUDGET)
            self.assertEqual(r["new_cut"], want(r["messages"]))
            self.assertEqual(r["new_cut"] % 4, 0)
            self.assertFalse(r["forced"])

    def test_the_old_constants_are_gone(self):
        for name in ("ELIDE_MOVE_AT_BUDGET", "ELIDE_MIN_GAIN", "ELIDE_STEP", "ELIDE_AT_BUDGET"):
            self.assertFalse(hasattr(agent_mod, name), name)

    def test_the_newest_messages_are_always_sent_whole(self):
        a = self.make()
        for n in range(40, 400, 6):
            msgs = history(n)
            payload = a._payload(msgs, "", None)
            self.assertEqual(json.dumps(payload[-KEEP:], sort_keys=True), json.dumps(msgs[-KEEP:], sort_keys=True), f"n={n}")
            self.assertLessEqual(a._elide_cut, len(msgs) - KEEP)

    def test_a_forced_pass_still_moves_the_cut_at_once(self):
        a = self.make()
        n0 = self.first_n(a)
        a._payload(history(n0), "", None)
        held = a._elide_cut
        self.assertGreater(held, 0)
        msgs = history(n0 + 8)
        a._payload(msgs, "", None)
        self.assertEqual(a._elide_cut, held)
        a._payload(msgs, "", None, force_elide=True)
        self.assertEqual(a._elide_cut, want(n0 + 8))
        rows = [r for r in self.audit_rows() if r["tool"] == "elision"]
        self.assertIs(rows[-1]["args"]["forced"], True)

    def test_the_first_cut_is_made_at_the_first_trigger(self):
        a = self.make()
        n0 = self.first_n(a)
        a._payload(history(n0 - 2), "", None)
        self.assertEqual(a._elide_cut, 0)
        a._payload(history(n0), "", None)
        self.assertEqual(a._elide_cut, want(n0))

    def test_the_constants_are_ordered(self):
        self.assertLess(TRIM_AT, 0.9)  # below the budget stop, with room for the floor
        self.assertLess(TRIM_AT + TRIM_FREES, 1.0)


if __name__ == "__main__":
    unittest.main()
