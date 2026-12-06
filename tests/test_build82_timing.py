"""Build 82 (item 209): the call's own clock (time to first chunk, last token, end) and the split of model_other."""

import unittest
from unittest import mock

from trigami import history, speed
from trigami.providers import anthropic as anth
from trigami.providers import openai_compat as oc
from trigami.providers.base import AssistantTurn


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def chunk(text=None, usage=None, timings=None, finish=None):
    obj = {"choices": [{"delta": ({"content": text} if text else {}), **({"finish_reason": finish} if finish else {})}]}
    if usage:
        obj["usage"] = usage
    if timings:
        obj["timings"] = timings
    return obj


class AssemblerClock(unittest.TestCase):
    def test_openai_stamps_first_last_end(self):
        clk = Clock()
        with mock.patch.object(oc.time, "monotonic", clk):
            asm = oc._Assembler(lambda t: None)
            clk.now = 102.0
            asm.handle("", chunk())  # a role-only chunk: first chunk, not a token
            clk.now = 103.0
            asm.handle("", chunk("hi"))
            clk.now = 105.0
            asm.handle("", chunk("there"))
            clk.now = 105.5
            asm.handle("", chunk(finish="stop", timings={"prompt_n": 10, "prompt_ms": 500, "predicted_n": 2, "predicted_ms": 900}))
            clk.now = 107.0
            turn = asm.stamp(oc._parse(asm.data()))
        t = turn.timings
        self.assertEqual(t["ttft_ms"], 2000.0)
        self.assertEqual(t["last_token_ms"], 5000.0)
        self.assertEqual(t["end_ms"], 7000.0)
        self.assertEqual(t["prefill_ms"], 500.0)

    def test_nothing_received_leaves_turn_alone(self):
        asm = oc._Assembler(lambda t: None)
        turn = AssistantTurn(text="x")
        self.assertIs(asm.stamp(turn), turn)
        self.assertIsNone(turn.timings)

    def test_anthropic_stamps(self):
        clk = Clock()
        with mock.patch.object(anth.time, "monotonic", clk):
            asm = anth._Assembler(lambda t: None)
            clk.now = 101.0
            asm.handle("message_start", {"type": "message_start", "message": {"usage": {"input_tokens": 5}}})
            asm.handle("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text"}})
            clk.now = 104.0
            asm.handle("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "ok"}})
            clk.now = 105.0
            asm.handle("message_stop", {"type": "message_stop"})
            turn = asm.stamp(anth._parse(asm.data()))
        self.assertEqual(turn.timings["ttft_ms"], 1000.0)
        self.assertEqual(turn.timings["last_token_ms"], 4000.0)
        self.assertEqual(turn.timings["end_ms"], 5000.0)


class SpeedSplit(unittest.TestCase):
    def test_split_totals_and_rows(self):
        rt = speed.RunTiming()
        turn = AssistantTurn(text="hello", prompt_tokens=100, timings={
            "prompt_tokens": 100, "prefill_ms": 1000, "completion_tokens": 10, "decode_ms": 2000,
            "ttft_ms": 1500, "last_token_ms": 4500, "end_ms": 5000})
        row = rt.model_call(1, "main", turn, 6.0)
        self.assertEqual((row.ttft_ms, row.tail_ms), (1500.0, 500.0))
        s = rt.summary()
        self.assertEqual(s["first_wait_secs"], 0.5)
        self.assertEqual(s["tail_secs"], 0.5)
        self.assertEqual(s["model_other_secs"], 2.0)  # build 85: decode is the measured window (3.0 s), not the server's 2.0 s
        self.assertEqual(s["model_other_explained_secs"], 1.0)
        self.assertEqual(s["timed_calls"], 1)
        self.assertEqual(s["steps"][0]["tail_ms"], 500.0)

    def test_unmeasured_call_adds_nothing(self):
        rt = speed.RunTiming()
        rt.model_call(1, "main", AssistantTurn(text="x", timings={"prefill_ms": 100, "decode_ms": 100, "completion_tokens": 3}), 1.0)
        s = rt.summary()
        self.assertEqual((s["first_wait_secs"], s["tail_secs"], s["timed_calls"]), (0.0, 0.0, 0))


class HistoryKeys(unittest.TestCase):
    def test_new_keys_kept_and_old_load(self):
        new = history.clean_timing({"model_secs": 5, "first_wait_secs": 1.5, "tail_secs": 0.5, "model_other_explained_secs": 2,
                                    "timed_calls": 3, "steps": [{"step": 1, "ttft_ms": 1200, "tail_ms": 300, "purpose": "main"}]})
        self.assertEqual(new["tail_secs"], 0.5)
        self.assertEqual(new["steps"][0]["ttft_ms"], 1200)
        old = history.clean_timing({"model_secs": 5, "steps": [{"step": 1, "secs": 2}]})
        self.assertNotIn("tail_secs", old)
        self.assertNotIn("ttft_ms", old["steps"][0])


if __name__ == "__main__":
    unittest.main()
