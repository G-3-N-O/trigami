"""Truncated streams and delta edge cases (second code review). Stub servers only."""

import unittest

from trigami.providers import ProviderError
from trigami.providers.openai_compat import _Assembler

from .stub_server import ANTHROPIC_PATH, OPENAI_PATH, Sse, oa_chunk, oa_text
from .test_agent import Base
from .test_streaming import MSG, ProviderStreamTests, an_frames


class TruncatedStreamTests(Base):
    provider = ProviderStreamTests.provider

    def test_openai_stream_cut_off_after_text_is_an_error(self):
        self.stub.queue(OPENAI_PATH, Sse([("", oa_chunk("par")), ("", oa_chunk("tial"))]), oa_text("again"))
        with self.assertRaises(ProviderError):
            self.provider().chat(MSG, None, on_delta=lambda t: None)
        self.assertEqual(len(self.stub.requests), 1)

    def test_openai_stream_cut_off_before_text_falls_back(self):
        self.stub.queue(OPENAI_PATH, Sse([("", oa_chunk(None))]), oa_text("recovered"))
        self.assertEqual(self.provider().chat(MSG, None, on_delta=lambda t: None).text, "recovered")

    def test_openai_finish_reason_without_done_is_complete(self):
        self.stub.queue(OPENAI_PATH, Sse([("", oa_chunk("ok")), ("", oa_chunk(finish="stop"))]))
        self.assertEqual(self.provider().chat(MSG, None, on_delta=lambda t: None).text, "ok")

    def test_anthropic_stream_without_message_stop_is_an_error_after_text(self):
        frames = [f for f in an_frames(("text", ["hel", "lo"])) if f[0] != "message_stop"]
        self.stub.queue(ANTHROPIC_PATH, Sse(frames), {"content": [{"type": "text", "text": "again"}]})
        with self.assertRaises(ProviderError):
            self.provider("anthropic").chat(MSG, None, on_delta=lambda t: None)
        self.assertEqual(len(self.stub.requests), 1)

    def test_anthropic_stream_without_message_stop_before_text_falls_back(self):
        frames = [f for f in an_frames(("text", [])) if f[0] != "message_stop"]
        self.stub.queue(ANTHROPIC_PATH, Sse(frames), {"content": [{"type": "text", "text": "plain"}]})
        self.assertEqual(self.provider("anthropic").chat(MSG, None, on_delta=lambda t: None).text, "plain")

    def test_rate_limit_and_server_errors_are_not_resent_without_streaming(self):
        for status in (429, 500, 503):
            with self.subTest(status=status):
                self.stub.requests.clear()
                self.stub.script.clear()
                self.stub.queue(OPENAI_PATH, (status, {"error": "busy"}), oa_text("never"))
                with self.assertRaises(ProviderError):
                    self.provider().chat(MSG, None, on_delta=lambda t: None)
                self.assertEqual(len(self.stub.requests), 1)

    def test_empty_data_frames_are_skipped(self):
        self.stub.queue(OPENAI_PATH, Sse([("", ""), ("", oa_chunk("hi")), ("", oa_chunk(finish="stop")), ("", "[DONE]")]))
        self.assertEqual(self.provider().chat(MSG, None, on_delta=lambda t: None).text, "hi")


class ThinkingSizeTests(unittest.TestCase):
    def test_reasoning_pieces_are_counted_but_never_delivered(self):
        told = []
        delivered = []
        asm = _Assembler(delivered.append, told.append)
        asm._think_told = -10.0  # the first report is not throttled
        asm.handle("", {"choices": [{"delta": {"reasoning_content": "let me see... "}}]})
        asm.handle("", {"choices": [{"delta": {"reasoning_content": "yes"}}]})  # within the same second: no second report
        asm.handle("", {"choices": [{"delta": {"content": "hi"}}]})
        self.assertEqual(told, [len("let me see... ")])
        self.assertEqual(asm.think_chars, len("let me see... ") + 3)
        self.assertEqual(delivered, ["hi"])
        self.assertEqual(asm.data()["choices"][0]["message"]["content"], "hi")  # thinking text never reaches the reply

    def test_without_a_listener_reasoning_is_ignored(self):
        asm = _Assembler(lambda t: None)
        asm.handle("", {"choices": [{"delta": {"reasoning_content": "hmm"}}]})
        self.assertEqual(asm.think_chars, 0)


class DeltaIndexTests(unittest.TestCase):
    def test_pieces_without_an_index_continue_the_last_call(self):
        asm = _Assembler(lambda t: None)
        for tc in ({"id": "c1", "function": {"name": "shell", "arguments": ""}},
                   {"function": {"arguments": '{"command":'}},
                   {"function": {"arguments": ' "dir"}'}},
                   {"id": "c2", "function": {"name": "read_file", "arguments": "{}"}}):
            asm.handle("", {"choices": [{"delta": {"tool_calls": [tc]}}]})
        calls = asm.data()["choices"][0]["message"]["tool_calls"]
        self.assertEqual([(c["id"], c["function"]["name"], c["function"]["arguments"]) for c in calls],
                         [("c1", "shell", '{"command": "dir"}'), ("c2", "read_file", "{}")])


if __name__ == "__main__":
    unittest.main()
