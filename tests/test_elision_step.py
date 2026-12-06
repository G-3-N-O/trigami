"""The elision cut is held: since build 93 it moves only when the trim rule says so (past 80% of the budget and at least 15%
freed; or when the request is over budget and the move is forced), so the middle of the history is rewritten rarely. Also: the
cut moves and slow cache reads are written to audit.jsonl."""

import json
import unittest

from trigami import agent as agent_mod
from trigami.agent import TRIM_AT, TRIM_FREES
from trigami.providers import AssistantTurn

from .gate_helpers import GateCase, ScriptProvider, say

KEEP = 8  # elide_after used by these tests


def history(n: int) -> list[dict]:
    """system, task, then assistant write_file calls with big bodies alternating with short tool results."""
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "task"}]
    i = 0
    while len(msgs) < n:
        body = f"file {i}\n" + ("x" * 900)
        msgs.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": f"c{i}", "type": "function", "function": {"name": "write_file", "arguments": json.dumps({"path": f"f{i}.txt", "content": body})}}]})
        if len(msgs) < n:
            msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": "ok"})
        i += 1
    return msgs


class ElisionStepTests(GateCase):
    def make(self, **kw):
        a = self.agent(ScriptProvider(), elide_after=KEEP, input_budget=12000, **kw)
        return a

    def want(self, n: int) -> int:
        return ((n - KEEP) // 4) * 4

    def test_the_first_cut_is_made_as_before(self):
        a = self.make()
        msgs = history(60)
        a._payload(msgs, "", None)
        self.assertEqual(a._elide_cut, self.want(60))

    def test_the_cut_does_not_move_for_a_little_growth(self):
        a = self.make()
        a._payload(history(60), "", None)
        held = a._elide_cut
        for n in range(61, 72):
            a._payload(history(n), "", None)
            self.assertEqual(a._elide_cut, held, f"moved at {n} messages")

    def test_the_cut_jumps_to_the_wanted_position_when_the_trim_is_due(self):
        a = self.make()
        a._payload(history(60), "", None)
        held = a._elide_cut
        n = next(n for n in range(61, 400) if (a._payload(history(n), "", None), a._elide_cut)[1] != held)
        self.assertEqual(a._elide_cut, self.want(n))
        self.assertGreater(a._elide_cut, held)

    def test_a_forced_pass_moves_the_cut_at_once(self):
        a = self.make()
        a._payload(history(60), "", None)
        held = a._elide_cut
        msgs = history(68)
        a._payload(msgs, "", None)
        self.assertEqual(a._elide_cut, held)  # held: only 8 messages ahead
        a._payload(msgs, "", None, force_elide=True)
        self.assertEqual(a._elide_cut, self.want(68))

    def test_the_prefix_up_to_the_held_cut_is_identical_while_it_is_held(self):
        a = self.make()
        full = history(100)
        first = a._payload(full[:60], "", None)
        held = a._elide_cut
        for n in range(61, 68):
            nxt = a._payload(full[:n], "", None)
            self.assertEqual(a._elide_cut, held)
            self.assertEqual([json.dumps(m, sort_keys=True) for m in nxt[:held]],
                             [json.dumps(m, sort_keys=True) for m in first[:held]])
            self.assertEqual(json.dumps(nxt[:60], sort_keys=True), json.dumps(first[:60], sort_keys=True))

    def test_under_the_trigger_nothing_is_elided_and_nothing_logged(self):
        a = self.agent(ScriptProvider(), elide_after=KEEP, input_budget=10_000_000)
        a._payload(history(60), "", None)
        self.assertEqual(a._elide_cut, 0)
        self.assertEqual([r for r in self.audit_rows() if r["tool"] == "elision"], [])


class AuditEventTests(GateCase):
    def test_each_cut_move_is_written_to_the_audit_log(self):
        a = self.agent(ScriptProvider(), elide_after=KEEP, input_budget=12000)
        a._payload(history(60), "", None)
        held = a._elide_cut
        n = next(n for n in range(61, 400) if (a._payload(history(n), "", None), a._elide_cut)[1] != held)
        a._payload(history(n + 4), "", None, force_elide=True)
        rows = [r for r in self.audit_rows() if r["tool"] == "elision"]
        self.assertEqual(len(rows), 3)
        self.assertEqual((rows[0]["args"]["old_cut"], rows[0]["args"]["new_cut"]), (0, held))
        self.assertEqual(rows[1]["args"]["old_cut"], held)
        self.assertEqual(rows[1]["args"]["messages"], n)
        self.assertGreaterEqual(rows[1]["args"]["frees"], TRIM_FREES * 12000)
        self.assertGreater(rows[0]["args"]["frees"], 0)
        self.assertIs(rows[0]["args"]["forced"], False)
        self.assertIs(rows[2]["args"]["forced"], True)
        self.assertGreater(rows[0]["args"]["est_tokens"], 0)

    def turn(self, pt, pn, cached):
        return AssistantTurn(text="x", prompt_tokens=pt, timings={"prompt_tokens": pn, "completion_tokens": 5,
                                                                  "prefill_ms": 10.0, "decode_ms": 10.0, "cached_tokens": cached})

    def run_turn(self, turn):
        from trigami import speed
        a = self.agent(ScriptProvider())
        row = a.timing.model_call(3, "main", turn, 1.0, 100)
        a._audit_cache_reread(row, turn, 3)
        return [r for r in self.audit_rows() if r["tool"] == "cache"]

    def test_a_big_reread_is_logged(self):
        rows = self.run_turn(self.turn(20_000, 9_000, 11_000))  # build 60: the row threshold is 6,000 tokens
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["args"]["reread_tokens"], 9000)
        self.assertEqual(rows[0]["args"]["step"], 3)

    def test_a_low_reuse_share_is_logged(self):
        self.assertEqual(len(self.run_turn(self.turn(1_000, 800, 200))), 1)

    def test_a_good_hit_is_not_logged(self):
        self.assertEqual(self.run_turn(self.turn(20_000, 500, 19_500)), [])

    def test_a_call_without_server_numbers_is_not_logged(self):
        self.assertEqual(self.run_turn(AssistantTurn(text="x", prompt_tokens=0)), [])

    def test_a_failing_log_never_breaks_the_call(self):
        a = self.agent(ScriptProvider())
        a.gate = None
        a.executor.audit = None
        t = self.turn(20_000, 3_000, 17_000)
        a._audit_cache_reread(a.timing.model_call(1, "main", t, 1.0, 1), t, 1)
        a._audit_cache_reread(None, t, 1)
        a._audit_cache_reread(object(), object(), 1)


if __name__ == "__main__":
    unittest.main()
