"""Build 43: keep the prompt prefix stable, cap thinking on tool-calling steps, cut off thinking runaways, and record
the cache-hit rate per step."""

import json
import unittest

from trigami import reasoning, speed
from trigami.providers import AssistantTurn

from .gate_helpers import GateCase, ScriptProvider, call, say


class CapPlanTests(unittest.TestCase):
    def test_a_cap_lowers_the_budget_and_keeps_the_answer_room(self):
        p = reasoning.plan("budget_tokens", "medium", 4096, None, cap=2048)
        self.assertEqual(p.fields, {"reasoning_budget_tokens": 2048})
        self.assertGreaterEqual(p.max_tokens, 2048 + reasoning.ANSWER_ROOM)
        high = reasoning.plan("budget_tokens", "high", 4096, None, cap=2048)
        self.assertEqual(high.budget, 2048)

    def test_a_cap_never_raises_a_lower_budget(self):
        self.assertEqual(reasoning.plan("budget_tokens", "low", 4096, None, cap=2048).budget, 1024)
        self.assertEqual(reasoning.plan("budget_tokens", "medium", 4096, None).budget, 4096)  # no cap: unchanged

    def test_effort_mode_goes_to_low_under_a_cap(self):
        self.assertEqual(reasoning.plan("effort", "high", 4096, None, cap=2048).fields, {"reasoning_effort": "low"})
        self.assertEqual(reasoning.plan("effort", "high", 4096, None).fields, {"reasoning_effort": "high"})

    def test_runaway_limit_is_past_the_budget_and_off_without_one(self):
        self.assertGreater(reasoning.runaway_chars(2048), 2048 * reasoning.CHARS_PER_THINK_TOKEN)
        self.assertEqual(reasoning.runaway_chars(None), 0)


class CacheRecordTests(unittest.TestCase):
    def turn(self, pt, pn, cached=None, ct=50):
        t = {"prompt_tokens": pn, "completion_tokens": ct, "prefill_ms": 100.0, "decode_ms": 500.0}
        if cached is not None:
            t["cached_tokens"] = cached
        return AssistantTurn(text="x", prompt_tokens=pt, timings=t)

    def test_each_step_carries_its_cache_hit_and_the_run_a_rate(self):
        rt = speed.RunTiming()
        rt.model_call(1, "main", self.turn(10000, 10000, cached=0), 5.0)
        rt.model_call(2, "main", self.turn(10100, 150, cached=9950), 1.0)
        rt.model_call(3, "review", self.turn(2000, 2000, cached=0), 3.0)
        s = rt.summary()
        self.assertEqual([r["cache_hit"] for r in s["steps"]], [0.0, 0.985, 0.0])
        self.assertEqual(s["cached_tokens"], 9950)
        self.assertAlmostEqual(s["cache_hit_rate"], 9950 / 22100, places=3)
        self.assertAlmostEqual(s["main_cache_hit_rate"], 9950 / 20100, places=3)
        self.assertIn("% cache hit", speed.describe_timing(s))

    def test_cache_is_derived_when_the_server_reports_only_the_evaluated_count(self):
        rt = speed.RunTiming()
        rt.model_call(1, "main", self.turn(1000, 100), 1.0)
        self.assertEqual(rt.rows[0].cached_tokens, 900)
        self.assertEqual(rt.rows[0].cache_hit, 0.9)

    def test_history_keeps_the_new_numbers(self):
        from trigami import history
        rt = speed.RunTiming()
        rt.model_call(1, "main", self.turn(1000, 100, cached=900), 1.0)
        clean = history.clean_timing(rt.summary())
        self.assertEqual(clean["cache_hit_rate"], 0.9)
        self.assertEqual(clean["steps"][0]["cache_hit"], 0.9)


class CappingProvider(ScriptProvider):
    """Records the cap set before each call; can pretend to think past the limit."""

    def __init__(self, *turns, think_chars=0, budget=4096):
        super().__init__(*turns)
        self.caps: list = []
        self.cap = None
        self.think_chars = think_chars
        self.budget = budget
        self.cancels: list[bool] = []
        self._chat_stream = True  # marks it as a streamer, so the agent wires on_thinking

    def set_thinking_cap(self, cap):
        self.cap = cap

    def reasoning_plan(self):
        return reasoning.plan("budget_tokens", "medium", 4096, None, self.cap)

    supports_stream = True

    def chat(self, messages, tools, **kw):
        self.caps.append(self.cap)
        cancel = kw.get("cancel")
        on_thinking = kw.get("on_thinking")
        if self.think_chars and on_thinking is not None and len(self.caps) == 2:
            on_thinking(self.think_chars)
            self.cancels.append(bool(cancel and cancel.is_set()))
            if cancel is not None and cancel.is_set():
                return AssistantTurn(text="")
        return super().chat(messages, tools, **kw)


class AgentThinkingTests(GateCase):
    def test_the_first_step_plans_with_the_full_budget_later_steps_are_capped(self):
        prov = CappingProvider(call("read_file", path="a.txt"), call("read_file", path="a.txt"), say("done"))
        self.agent(prov).run("read a.txt")
        self.assertEqual(prov.caps, [None, reasoning.TOOL_STEP_CAP, reasoning.TOOL_STEP_CAP])

    def test_the_cap_can_be_turned_off(self):
        prov = CappingProvider(call("read_file", path="a.txt"), say("done"))
        self.agent(prov, tool_step_thinking_cap=None).run("read a.txt")
        self.assertEqual(prov.caps, [None, None])

    def test_thinking_far_past_the_limit_cuts_the_call_and_nudges_once(self):
        limit = reasoning.runaway_chars(reasoning.TOOL_STEP_CAP)
        prov = CappingProvider(call("read_file", path="a.txt"), call("read_file", path="a.txt"), say("done"),
                               think_chars=limit + 1000)
        result = self.agent(prov, guard_stream=True).run("read a.txt")
        self.assertEqual(prov.cancels, [True])
        self.assertTrue(any(k == "runaway" and "thinking" in d["reason"] for k, d in self.events))
        nudge = json.dumps(prov.calls[-1][0])
        self.assertIn("Think briefly", nudge)
        self.assertEqual(result.status, "done")

    def test_thinking_inside_the_limit_is_left_alone(self):
        prov = CappingProvider(call("read_file", path="a.txt"), call("read_file", path="a.txt"), say("done"),
                               think_chars=1000)
        self.agent(prov, guard_stream=True).run("read a.txt")
        self.assertEqual(prov.cancels, [False])
        self.assertFalse(any(k == "runaway" for k, _ in self.events))


class StablePrefixTests(GateCase):
    def test_every_request_starts_with_the_whole_previous_history(self):
        """Native mode over a run with nudges: the changing text (anchor, nudges) is only ever at the end, so the
        server's prompt cache can reuse every earlier token. Nothing before the tail is rewritten between steps."""
        prov = ScriptProvider(call("read_file", path="a.txt"), call("read_file", path="a.txt"), call("read_file", path="a.txt"),
                              call("read_file", path="a.txt"), say("done"))
        self.agent(prov).run("read a.txt a few times")
        sent = [json.dumps(m, sort_keys=True) for m in [c[0] for c in prov.calls]]
        self.assertGreaterEqual(len(prov.calls), 4)
        for earlier, later in zip(prov.calls, prov.calls[1:]):
            e = [json.dumps(m, sort_keys=True) for m in earlier[0]]
            l = [json.dumps(m, sort_keys=True) for m in later[0]]
            # The earlier request may end with the trailing anchor; everything before that must be unchanged.
            body = e[:-1] if earlier[0][-1].get("role") == "user" and len(e) > 2 and "Step" in earlier[0][-1].get("content", "") else e
            common = 0
            while common < min(len(e), len(l)) and e[common] == l[common]:
                common += 1
            self.assertGreaterEqual(common, len(body) - 1, "the prefix was rewritten between two steps")
            self.assertEqual(json.dumps(earlier[1], sort_keys=True), json.dumps(later[1], sort_keys=True))
        self.assertTrue(sent)
        reproc = [d["reprocessed_tokens_est"] for k, d in self.events if k == "cache"]
        self.assertTrue(reproc and all(r == 0 for r in reproc))


if __name__ == "__main__":
    unittest.main()
