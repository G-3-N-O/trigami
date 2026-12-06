"""Build 85 (item 238): the speed figure counts the whole time the model writes, thinking included (no network, fake clock).

Fixture: real ledger rows from the test agent's run (numbers only): call seconds, prompt tokens and prompt ms, completion tokens and the
server's decode ms. The server's decode ms covers only about 1 s of a 14 to 20 s reply (the thinking is left out), so its
figure is 2,000 to 5,000 tok/s while the engine's own log says 117 to 210."""

import unittest
from unittest import mock

from trigami import speed, tokrate, usage
from trigami.providers import openai_compat as oc

# (secs, pn, pms, cn, dms)
ROWS = [
    (14.62, 130, 24.3, 2103, 394.1),
    (17.14, 542, 26.5, 2110, 438.6),
    (13.72, 4910, 15.9, 2178, 575.5),
    (14.34, 11828, 1743.9, 2187, 663.4),
    (13.72, 11110, 14.3, 2143, 462.8),
    (14.66, 5649, 14.3, 2274, 1462.5),
]
ENGINE_LOW, ENGINE_HIGH = 117.0, 210.0


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def chunk(content=None, think=None, role=False, finish=None, timings=None):
    delta = {}
    if role:
        delta["role"] = "assistant"
    if content:
        delta["content"] = content
    if think:
        delta["reasoning_content"] = think
    obj = {"choices": [{"delta": delta, **({"finish_reason": finish} if finish else {})}]}
    if timings:
        obj["timings"] = timings
    return obj


def run_stream(row, silent_thinking=False):
    """One call through the real stream parser: a role chunk at once, the thinking from the end of the prompt read to 0.5 s before
    the end (or nothing at all when `silent_thinking`), then a short visible part. Returns (turn, call seconds, the late
    first-piece seconds the agent's own callbacks would have seen)."""
    secs, pn, pms, cn, dms = row
    clk = Clock()
    with mock.patch.object(oc.time, "monotonic", clk):
        asm = oc._Assembler(lambda t: None)
        asm.t0 = clk.now
        clk.now = 1000.09
        asm.handle("", chunk(role=True))
        if not silent_thinking:
            t = pms / 1000.0 + 0.1
            while t < secs - 0.5:
                clk.now = 1000.0 + t
                asm.handle("", chunk(think="x"))
                t += 0.25
        clk.now = 1000.0 + secs - 0.5
        asm.handle("", chunk(content="Done."))
        clk.now = 1000.0 + secs - 0.05
        asm.handle("", chunk(content=" ok", finish="stop",
                             timings={"prompt_n": pn, "prompt_ms": pms, "predicted_n": cn, "predicted_ms": dms}))
        clk.now = 1000.0 + secs
        turn = asm.stamp(oc._parse(asm.data()))
    return turn, secs, secs - 0.5


class Fixture(unittest.TestCase):
    def test_shown_speed_lands_in_the_engines_range(self):
        for silent in (False, True):
            for row in ROWS:
                turn, secs, late_first = run_stream(row, silent)
                t = turn.timings
                self.assertAlmostEqual(t["ttft_ms"], 90.0, delta=1)  # the role chunk: first chunk of any kind
                out = tokrate.rates(t, tokrate.decode_window(secs, late_first, t), late_first)
                shown = out["decode_tok_s"]
                self.assertTrue(out["decode_tok_s_approx"])  # the server's figure was contradicted by our clock
                self.assertGreaterEqual(shown, ENGINE_LOW * 0.75, row)
                self.assertLessEqual(shown, ENGINE_HIGH, row)
                self.assertGreater(out["decode_tok_s_server"], 1500)  # the server's own figure stays for diagnosis

    def test_before_the_fix_the_figure_was_absurd(self):
        # The old window began at the first piece the page saw (the short visible tail), so it was about half a second.
        secs, pn, pms, cn, dms = ROWS[0]
        old = tokrate.rates({"completion_tokens": cn, "decode_ms": dms}, decode_wall=1.5)
        self.assertGreater(old["decode_tok_s"], 1000)

    def test_first_token_stamp_is_a_real_token(self):
        turn, _s, _l = run_stream(ROWS[0])
        self.assertGreater(turn.timings["first_token_ms"], turn.timings["ttft_ms"])

    def test_reasoning_key_alias_counts_as_thinking(self):
        clk = Clock()
        with mock.patch.object(oc.time, "monotonic", clk):
            asm = oc._Assembler(lambda t: None, lambda n: None)
            asm.t0 = clk.now
            clk.now = 1001.0
            asm.handle("", {"choices": [{"delta": {"reasoning": "hmm"}}]})
        self.assertEqual(asm.think_chars, 3)
        self.assertIsNotNone(asm.t_first_token)

    def test_too_short_a_window_shows_no_number(self):
        # 40 tokens in 0.6 s, server says 5 ms: contradicted, but the window is too short to measure.
        out = tokrate.rates({"completion_tokens": 40, "decode_ms": 5.0}, decode_wall=0.6)
        self.assertNotIn("decode_tok_s", out)
        self.assertTrue(out["decode_tok_s_approx"])
        # a long window but a handful of tokens
        out = tokrate.rates({"completion_tokens": 20, "decode_ms": 5.0}, decode_wall=3.0)
        self.assertNotIn("decode_tok_s", out)

    def test_absurd_rate_is_never_shown(self):
        out = tokrate.rates({"completion_tokens": 2236, "decode_ms": 997.0}, decode_wall=1.4)  # 1,600 tok/s on our own clock
        self.assertNotIn("decode_tok_s", out)
        out = tokrate.rates({"completion_tokens": 3000, "decode_ms": 1000.0}, decode_wall=60.0)  # server 3,000, wall 50
        self.assertEqual(out["decode_tok_s"], 50.0)

    def test_sane_server_figure_still_passes(self):
        out = tokrate.rates({"completion_tokens": 1657, "decode_ms": 12272.4}, decode_wall=13.0)
        self.assertEqual(out, {"decode_tok_s": 135.0})

    def test_window_starts_after_the_prompt_read(self):
        t = {"ttft_ms": 94.0, "prefill_ms": 1394.7, "last_token_ms": 1700.0, "end_ms": 1750.0}
        self.assertAlmostEqual(tokrate.measured_window(t), 0.305, places=3)
        self.assertIsNone(tokrate.measured_window({"prefill_ms": 100.0}))  # not stamped: the old logic applies
        self.assertEqual(tokrate.decode_window(5.0, 1.0, {"completion_tokens": 3}), 4.0)


class SplitAndLedger(unittest.TestCase):
    def test_recorded_decode_counts_the_thinking(self):
        rt = speed.RunTiming()
        total_decode = 0.0
        for row in ROWS:
            turn, secs, _l = run_stream(row)
            rt.model_call(1, "main", turn, secs)
            total_decode += secs - row[2] / 1000.0
        s = rt.summary()
        self.assertGreater(s["decode_secs"], 0.9 * total_decode)  # before: about 4 s of 85
        self.assertLess(s["decode_secs"], total_decode + 1)
        self.assertLess(s["first_wait_secs"], 2.0)  # thinking is not waiting

    def test_ledger_records_our_seconds_and_old_rows_are_guarded(self):
        cn_sum = dms_sum = 0.0
        for secs, pn, pms, cn, dms in ROWS:
            old = {"secs": secs, "pms": pms, "cn": cn, "dms": dms}  # a row written before this build: no dsecs
            cn_sum += cn
            dms_sum += usage._decode_ms(old)
        rate = cn_sum / (dms_sum / 1000)
        self.assertGreaterEqual(rate, 110)
        self.assertLessEqual(rate, ENGINE_HIGH)
        # a row with our measured seconds uses them; a sane server figure is kept
        self.assertEqual(usage._decode_ms({"secs": 14.0, "pms": 20.0, "cn": 2000, "dms": 600.0, "dsecs": 13.4}), 13400.0)
        self.assertEqual(usage._decode_ms({"secs": 13.2, "pms": 885.1, "cn": 1657, "dms": 12272.4}), 12272.4)


if __name__ == "__main__":
    unittest.main()
