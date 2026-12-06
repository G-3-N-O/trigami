"""Build 87: a reply that is only too long (a whole file in one write_file call) gets one more try than the usual retries, with a higher
cap and a nudge that names write_file and append=true; a repeating reply is judged as before."""

from __future__ import annotations

import json
import unittest

from trigami import replyguard
from trigami.agent import LENGTH_RUNAWAY_WRITE, REPLY_CAP_TOKENS, RETRY_CAP_FACTOR
from trigami.replyguard import ReplyGuard

from .stub_server import OPENAI_PATH, oa_stream_text, oa_text
from .test_agent import Base


def long_write(chars: int, path: str = "minisql/parser.py") -> str:
    """The text of a write_file call whose content is `chars` long and not periodic (so only the length cap can trip)."""
    lines, size, i = [], 0, 0
    while size < chars:
        ln = f"def func_{i}(x):\n    return x * {i * 7919 % 1009} + {i}\n"
        lines.append(ln)
        size += len(ln)
        i += 1
    body = json.dumps({"tool": "write_file", "args": {"path": path, "content": "".join(lines)}})
    return "```json\n" + body + "\n```"


def pieces(text: str, n: int = 400) -> list[str]:
    return [text[i:i + n] for i in range(0, len(text), n)]


class GuardTests(unittest.TestCase):
    def test_a_long_reply_is_length_only_and_keeps_its_head(self):
        g = ReplyGuard()
        for p in pieces(long_write(17000)):
            if g.feed(p):
                break
        self.assertTrue(g.tripped and g.length_only)
        self.assertIn('"write_file"', g.head)
        self.assertIn("minisql/parser.py", g.head)

    def test_a_loop_is_not_length_only(self):
        g = ReplyGuard()
        for p in pieces("I will check the file again and again. " * 80):
            if g.feed(p):
                break
        self.assertTrue(g.tripped)
        self.assertFalse(g.length_only)

    def test_the_default_cap_is_unchanged(self):
        self.assertEqual(replyguard.REPLY_CAP_TOKENS, 4500)
        self.assertEqual(REPLY_CAP_TOKENS, 4500)


class AgentLongReplyTests(Base):
    def long_reply(self, chars=17000):
        return oa_stream_text(*pieces(long_write(chars)))

    def test_three_long_writes_get_an_extra_try_with_the_append_nudge_and_a_higher_cap(self):
        # The first reply (17,000 characters) trips the 4,500-token cap; the retries get 1.5 times the room, so two replies of 30,000 trip it
        # too (three in a row); the extra try is 19,000 characters: over the old cap, under the raised one, so it runs.
        self.stub.queue(OPENAI_PATH, self.long_reply(), self.long_reply(30000), self.long_reply(30000), self.long_reply(19000),
                        oa_text("All finished."))
        events = []
        agent = self.make_agent(tool_mode="text", max_parse_retries=2, guard_stream=True, on_event=lambda k, d: events.append((k, d)))
        res = agent.run("write the parser")
        self.assertNotEqual(res.status, "parse_failed", res.final)
        self.assertEqual(sum(1 for k, _ in events if k == "runaway"), 3)
        self.assertTrue((self.root / "minisql" / "parser.py").exists(), "the fourth reply, over the old cap, ran")
        nudge = self.stub.requests[1]["body"]["messages"][-1]["content"]
        self.assertIn("append=true", nudge)
        self.assertIn("write_file", nudge)
        self.assertIn("minisql/parser.py", nudge)
        self.assertIn("append=true", self.stub.requests[3]["body"]["messages"][-1]["content"], "the extra try got the nudge too")
        self.assertIn("about 300 lines each", nudge)
        self.assertIn(LENGTH_RUNAWAY_WRITE.format(where=", minisql/parser.py"), nudge)

    def test_a_fourth_long_reply_still_ends_the_run(self):
        self.stub.queue(OPENAI_PATH, *[oa_stream_text(*pieces(long_write(30000))) for _ in range(6)])
        res = self.make_agent(tool_mode="text", max_parse_retries=2, guard_stream=True).run("write the parser")
        self.assertEqual(res.status, "parse_failed")
        self.assertIn("ran past", res.final)
        self.assertEqual(len(self.stub.requests), 4, "three tries plus exactly one extra")

    def test_repetition_trips_as_before_with_the_old_nudge_and_no_extra_try(self):
        loop = oa_stream_text(*(["I will check the file again and again. "] * 80))
        self.stub.queue(OPENAI_PATH, *[loop for _ in range(5)])
        res = self.make_agent(tool_mode="text", max_parse_retries=2, guard_stream=True).run("x")
        self.assertEqual(res.status, "parse_failed")
        self.assertEqual(len(self.stub.requests), 3)
        self.assertIn("Do not repeat yourself", self.stub.requests[1]["body"]["messages"][-1]["content"])


if __name__ == "__main__":
    unittest.main()
