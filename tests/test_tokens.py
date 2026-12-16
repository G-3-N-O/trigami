"""WP3: one token estimate. Each OLD expression is frozen here (copied from the code before trigami/tokens.py existed) and
must give the same number as the new code for every input in the table."""
import math
import unittest

from trigami import agent, memory, replyguard, skills_retrieve, tokens, usage, wisdom
from trigami.job import planner
from trigami.providers import metered
from trigami import track

LENGTHS = [0, 1, 2, 3, 4, 5, 7, 11, 12, 13, 1000, 1001, 123457]
TEXTS = ["", "a", "abc", "abcd", "caf\u00e9 \u4e2d\u6587\u6d4b\u8bd5 \U0001f600" * 5, "x" * 1001]


class RequestReuse(unittest.TestCase):
    def test_edits_order_and_nested_mutations_still_diverge(self):
        import json
        a = object.__new__(agent.Agent)
        a._prev_request = None
        a.cache_stats = {}
        events = []
        a._emit = lambda name, data: events.append(data)
        messages = [{"role": "user", "content": "first"}, {"role": "assistant", "content": TEXTS[3]},
                    {"role": "user", "content": [{"text": "one"}]}]
        for step, expected in enumerate([None, None, 2, 1, 0, 1]):
            if step == 1:
                messages = [dict(m) for m in messages]
            if step == 2:
                messages[2]["content"][0]["text"] = "two"
            if step == 3:
                messages[1] = dict(reversed(list(messages[1].items())))
            if step == 4:
                messages[0]["content"] = "other"
            if step == 5:
                del messages[1:]
            raw = a._raw_estimate(messages, None)
            self.assertEqual(raw, a._raw_estimate(messages, None, a._prev_request))
            a._cache_check(messages, None, len(messages), step)
            self.assertEqual(a._prev_request.messages, [json.dumps(m, default=str) for m in messages])
            self.assertEqual(raw, a._raw_estimate(messages, None, a._prev_request))
            if step:
                self.assertEqual(events[-1]["diverged_at"], expected)
        self.assertEqual(len(a._prev_request.encoded), 1)

    def test_flat_prefix_skips_encoding_but_nested_values_are_rechecked(self):
        from unittest.mock import patch
        import json
        flat = {"role": "user", "content": "hello"}
        nested = {"role": "assistant", "content": ["hello"]}
        previous = {}
        for m in (flat, nested):
            track.message_json(m, current=previous)
        expected = track.estimate_tokens([flat, nested])
        with patch.object(track.json, "dumps", wraps=json.dumps) as dumps:
            self.assertEqual(track.estimate_tokens([flat, nested], previous=previous), expected)
            dumps.assert_called_once_with(nested, default=str)


class TokensDifferential(unittest.TestCase):
    def test_constants_keep_their_values_and_names(self):
        self.assertEqual((agent.CHARS_PER_TOKEN, planner.CHARS_PER_TOKEN, memory.CHARS_PER_TOKEN, metered.CHARS_PER_TOKEN), (3, 3, 3, 3))
        self.assertEqual(replyguard.CHARS_PER_TOKEN, 3.5)
        self.assertEqual((skills_retrieve.CHARS_PER_TOKEN, wisdom.CHARS_PER_TOKEN), (4, 4))

    def test_ceil_sites(self):  # memory, skills_retrieve, wisdom tokens_of; usage.est_tokens
        for n in LENGTHS:
            t = "x" * n
            self.assertEqual(memory.tokens_of(t), -(-len(t) // 3))
            self.assertEqual(skills_retrieve.tokens_of(t), -(-len(t) // 4))
            self.assertEqual(wisdom.tokens_of(t), -(-len(t) // 4))
            self.assertEqual(usage.est_tokens(n), int(math.ceil(max(0, n) / 4)))
        self.assertEqual(usage.est_tokens(-5), int(math.ceil(max(0, -5) / 4)))
        for t in TEXTS:
            self.assertEqual(memory.tokens_of(t), -(-len(t) // 3))

    def test_floor_sites(self):  # track.estimate_tokens, share client, planner, metered
        for n in LENGTHS:
            self.assertEqual(tokens.floor(n), n // 4)
            self.assertEqual(tokens.floor(n, 3) + 1, n // 3 + 1)
            self.assertEqual(max(1, tokens.floor(n)), max(1, n // 4))
        for t in TEXTS:
            msgs = [{"role": "user", "content": t}]
            import json
            self.assertEqual(track.estimate_tokens(msgs), len(json.dumps(msgs[0], default=str)) // 4)

    def test_agent_raw_estimate_is_the_identical_number(self):
        # old: chars = estimate_tokens(payload) * 4; (+ tools json); return chars / 3.0
        import json
        def old(payload, tools):
            chars = track.estimate_tokens(payload) * 4
            if tools:
                chars += len(json.dumps(tools, default=str))
            return chars / 3.0
        for t in TEXTS + ["y" * n for n in LENGTHS]:
            payload = [{"role": "user", "content": t}]
            for tools in (None, [], [{"name": "t", "description": t}]):
                self.assertEqual(agent.Agent._raw_estimate(payload, tools), old(payload, tools))

    def test_reply_guard(self):
        for cap in (0, 1, 7, 4500, 4501):
            self.assertEqual(replyguard.ReplyGuard(cap).cap_chars, int(cap * 3.5))
        g = replyguard.ReplyGuard(10)
        reason = g.feed("z" * 100)
        # old: f"... past {int(self.cap_chars / 3.5)} tokens ..." with cap_chars = int(10 * 3.5) = 35
        self.assertIn(f"past {int(int(10 * 3.5) / 3.5)} tokens", reason)

    def test_chars_for_and_estimate(self):
        for n in LENGTHS:
            self.assertEqual(tokens.estimate(n, 3.0), n / 3.0)
            self.assertEqual(tokens.chars_for(n, 4), n * 4)
            self.assertEqual(int(tokens.chars_for(n, 3.5)), int(n * 3.5))
            self.assertEqual(int(tokens.chars_for(n / 4, 3)), int(n / 4 * 3))
            self.assertEqual(max(0, n) * 4 // 2, max(0, n) * tokens.ROUGH // 2)


if __name__ == "__main__":
    unittest.main()
