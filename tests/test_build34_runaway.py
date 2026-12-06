"""Build 34, runaway replies: the repetition detector, the length cap, and the agent treating a cut-off reply as a
malformed one (nothing runs, a nudge goes back, the next call is not canceled)."""

from __future__ import annotations

import json
import unittest

from trigami.replyguard import ReplyGuard, periodic_tail, repeated_line

from .stub_server import OPENAI_PATH, oa_stream_text, oa_text
from .test_agent import Base


def feed_all(text, size=50, **kw):
    g = ReplyGuard(**kw)
    for i in range(0, len(text), size):
        if g.feed(text[i:i + size]):
            return g
    return g


class DetectorTests(unittest.TestCase):
    def test_a_looping_block_is_caught_early(self):
        loop = "I will now write the file. " * 200
        g = feed_all("Sure. " + loop)
        self.assertTrue(g.tripped)
        self.assertLess(g.total, 1500)

    def test_the_same_line_repeating_is_caught(self):
        g = feed_all("plan:\n" + "- check the output again\n" * 30)
        self.assertTrue(g.tripped)

    def test_a_long_json_line_with_escaped_newlines_repeating_is_caught(self):
        body = json.dumps({"tool": "write_file", "args": {"path": "a.py", "content": "def f():\n    return 1\n" * 100}})
        self.assertEqual(len(body.split(chr(92) + "n")), 201)
        self.assertTrue(feed_all(body).tripped)

    def test_a_run_of_one_character_is_caught(self):
        self.assertTrue(feed_all("x" + "}" * 700).tripped)

    def test_the_cap_ends_a_reply_that_is_too_long(self):
        text = "".join(f"line {i} has its own number {i * 7919 % 1000}\n" for i in range(2000))
        g = feed_all(text, cap_tokens=500)
        self.assertTrue(g.tripped and "too long" in g.reason)
        self.assertFalse(feed_all(text[:1500], cap_tokens=500).tripped)
        self.assertFalse(feed_all(text[:14000]).tripped, "a whole file in one reply fits the default cap")

    def test_ordinary_code_and_data_are_not_flagged(self):
        tests_file = "".join(f"    def test_case_{i}(self):\n        self.assertEqual(add({i}, {i + 1}), {2 * i + 1})\n\n"
                             for i in range(60))
        records = json.dumps([{"id": i, "name": f"host-{i}", "up": i % 2 == 0, "ms": i * 3} for i in range(80)])
        table = "| name | value |\n|---|---|\n" + "".join(f"| item {i} | {i * i} |\n" for i in range(80))
        braces = "def f():\n    pass\n\n\n\n" + "}\n" * 7 + "    " * 20 + "end\n" + "-" * 80 + "\n" + "=" * 80
        for name, text in (("tests", tests_file), ("records", records), ("table", table), ("braces", braces)):
            with self.subTest(name):
                self.assertFalse(feed_all(text).tripped, feed_all(text).reason)

    def test_helpers(self):
        self.assertEqual(periodic_tail("abc" * 400), 3)
        self.assertEqual(periodic_tail("short"), 0)
        self.assertEqual(repeated_line("a\n" + "same long line here\n" * 12), "same long line here")
        self.assertEqual(repeated_line("same long line here\n" * 11), "")
        self.assertEqual(repeated_line(("-" * 16 + chr(10)) * 20), "", "a separator rule is not a loop")


class AgentRunawayTests(Base):
    def loop_reply(self):
        return oa_stream_text(*(["I will check the file again and again. "] * 80))

    def test_a_looping_reply_is_cut_off_nudged_and_the_next_reply_runs(self):
        self.stub.queue(OPENAI_PATH, self.loop_reply(), oa_text("All finished."))
        events = []
        agent = self.make_agent(tool_mode="text", on_event=lambda k, d: events.append((k, d)), guard_stream=True)
        res = agent.run("x")
        self.assertEqual((res.status, res.final), ("done", "All finished."))
        self.assertIn("runaway", [k for k, _ in events])
        second = self.stub.requests[1]["body"]["messages"][-1]["content"]
        self.assertIn("cut off", second)
        self.assertFalse(any(m.get("role") == "assistant" and "again and again" in str(m.get("content"))
                             for m in res.messages), "the looping text is not kept in the history")

    def test_repeated_runaways_end_as_parse_failed(self):
        self.stub.queue(OPENAI_PATH, *[self.loop_reply() for _ in range(5)])
        res = self.make_agent(tool_mode="text", max_parse_retries=2, guard_stream=True).run("x")
        self.assertEqual(res.status, "parse_failed")
        self.assertIn("repeating", res.final)

    def test_a_streaming_chat_without_the_guard_flag_is_not_cut(self):
        self.stub.queue(OPENAI_PATH, self.loop_reply())
        res = self.make_agent(tool_mode="text", stream=True).run("x")
        self.assertEqual(res.status, "done")
        self.assertIn("again and again", res.final)

    def test_without_the_guard_flag_nothing_changes(self):
        self.stub.queue(OPENAI_PATH, oa_text("plain"))
        res = self.make_agent(tool_mode="text").run("x")
        self.assertEqual(res.final, "plain")
        self.assertNotIn("stream", self.stub.requests[-1]["body"])

    def test_a_user_cancel_after_a_runaway_still_cancels(self):
        self.stub.queue(OPENAI_PATH, self.loop_reply(), oa_text("never reached"))
        holder = {}

        def on_event(kind, data):
            if kind == "retry":
                holder["agent"].cancel()
        agent = self.make_agent(tool_mode="text", on_event=on_event, guard_stream=True)
        holder["agent"] = agent
        res = agent.run("x")
        self.assertEqual(res.status, "canceled")


if __name__ == "__main__":
    unittest.main()
