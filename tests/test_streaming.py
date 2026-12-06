"""Streaming token output (M3.5): OpenAI-compatible SSE and Anthropic events, tool-call deltas
assembled, fallback to a normal request, cancel mid-stream. Stub servers only."""

import threading
import time
import unittest

from trigami.providers import ProviderError, make_provider
from trigami.providers.stream import StreamCancel
from trigami.registry import ModelEntry

from .stub_server import (
    ANTHROPIC_PATH, OPENAI_PATH, Sse, oa_calls, oa_chunk, oa_stream_text, oa_text,
)
from .test_agent import Base
from .ui_harness import GuiCase, SseReader, wait_for

MSG = [{"role": "user", "content": "hi"}]


def an_frames(*blocks, usage_in=11, usage_out=5):
    """Anthropic stream events. blocks: ("text", [pieces]) or ("tool", id, name, [json pieces])."""
    frames = [("message_start", {"type": "message_start", "message": {"usage": {"input_tokens": usage_in}}}),
              ("ping", {"type": "ping"})]
    for i, b in enumerate(blocks):
        if b[0] == "text":
            frames.append(("content_block_start", {"type": "content_block_start", "index": i,
                                                   "content_block": {"type": "text", "text": ""}}))
            for piece in b[1]:
                frames.append(("content_block_delta", {"type": "content_block_delta", "index": i,
                                                       "delta": {"type": "text_delta", "text": piece}}))
        else:
            _k, tid, name, pieces = b
            frames.append(("content_block_start", {"type": "content_block_start", "index": i,
                                                   "content_block": {"type": "tool_use", "id": tid, "name": name,
                                                                     "input": {}}}))
            for piece in pieces:
                frames.append(("content_block_delta", {"type": "content_block_delta", "index": i,
                                                       "delta": {"type": "input_json_delta", "partial_json": piece}}))
        frames.append(("content_block_stop", {"type": "content_block_stop", "index": i}))
    frames.append(("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
                                     "usage": {"output_tokens": usage_out}}))
    frames.append(("message_stop", {"type": "message_stop"}))
    return frames


class ProviderStreamTests(Base):
    def provider(self, protocol="openai"):
        base = f"{self.stub.url}/v1" if protocol == "openai" else self.stub.url
        p = make_provider(ModelEntry("stub", base, protocol=protocol, model="stub-model", timeout=20),
                          trust_env=False)
        self.addCleanup(p.close)
        return p

    def test_openai_text_streams_in_pieces_and_keeps_usage(self):
        self.stub.queue(OPENAI_PATH, oa_stream_text("Hel", "lo ", "there", usage=42))
        got = []
        turn = self.provider().chat(MSG, None, on_delta=got.append)
        self.assertEqual(got, ["Hel", "lo ", "there"])
        self.assertEqual((turn.text, turn.tool_calls, turn.prompt_tokens), ("Hello there", [], 42))
        body = self.stub.requests[-1]["body"]
        self.assertTrue(body["stream"])
        self.assertEqual(body["stream_options"], {"include_usage": True})

    def test_openai_tool_call_deltas_are_assembled_by_index(self):
        frames = [("", oa_chunk(calls=[(0, "call_a", "read_file", "")])),
                  ("", oa_chunk(calls=[(1, "call_b", "shell", "")])),
                  ("", oa_chunk(calls=[(0, None, None, '{"path": "a')])),
                  ("", oa_chunk(calls=[(1, None, None, '{"command":')])),
                  ("", oa_chunk(calls=[(0, None, None, '.txt"}')])),
                  ("", oa_chunk(calls=[(1, None, None, ' "dir"}')])),
                  ("", oa_chunk(finish="tool_calls")),
                  ("", {"choices": [], "usage": {"prompt_tokens": 9}, "timings": {"cache_n": 4}}),
                  ("", "[DONE]")]
        self.stub.queue(OPENAI_PATH, Sse(frames))
        turn = self.provider().chat(MSG, None, on_delta=lambda t: None)
        self.assertEqual([(c.id, c.name, c.arguments, c.parse_error) for c in turn.tool_calls],
                         [("call_a", "read_file", {"path": "a.txt"}, ""), ("call_b", "shell", {"command": "dir"}, "")])
        # build 82: the call's own clock (ttft_ms, last_token_ms, end_ms) rides along; only the server's figures are compared here
        own = {"ttft_ms", "first_token_ms", "last_token_ms", "end_ms"}  # build 85: first_token_ms is our own stamp too
        self.assertEqual((turn.prompt_tokens, {k: v for k, v in turn.timings.items() if k not in own}), (9, {"cached_tokens": 4.0}))

    def test_openai_bad_tool_arguments_keep_the_same_parse_error(self):
        frames = [("", oa_chunk(calls=[(0, "c1", "shell", '{"command": ')])), ("", oa_chunk(finish="tool_calls")),
                  ("", "[DONE]")]
        self.stub.queue(OPENAI_PATH, Sse(frames))
        turn = self.provider().chat(MSG, None, on_delta=lambda t: None)
        self.assertIn("not valid JSON", turn.tool_calls[0].parse_error)

    def test_anthropic_text_and_tool_use_stream(self):
        self.stub.queue(ANTHROPIC_PATH, Sse(an_frames(
            ("text", ["Let me ", "look."]), ("tool", "tu_1", "read_file", ['{"pa', 'th": "a.txt"}']))))
        got = []
        turn = self.provider("anthropic").chat(MSG, None, on_delta=got.append)
        self.assertEqual(got, ["Let me ", "look."])
        self.assertEqual(turn.text, "Let me look.")
        self.assertEqual([(c.id, c.name, c.arguments) for c in turn.tool_calls],
                         [("tu_1", "read_file", {"path": "a.txt"})])
        self.assertEqual(turn.prompt_tokens, 11)
        self.assertTrue(self.stub.requests[-1]["body"]["stream"])

    def test_anthropic_error_event_before_text_falls_back(self):
        self.stub.queue(ANTHROPIC_PATH, Sse([("error", {"type": "error", "error": {"type": "overloaded"}})]),
                        {"content": [{"type": "text", "text": "plain"}]})
        got = []
        turn = self.provider("anthropic").chat(MSG, None, on_delta=got.append)
        self.assertEqual(turn.text, "plain")
        self.assertEqual(len(self.stub.requests), 2)
        self.assertNotIn("stream", self.stub.requests[-1]["body"])

    def test_json_reply_to_a_stream_request_is_read_in_place(self):
        self.stub.queue(OPENAI_PATH, oa_text("whole reply"))
        got = []
        turn = self.provider().chat(MSG, None, on_delta=got.append)
        self.assertEqual((turn.text, got, len(self.stub.requests)), ("whole reply", ["whole reply"], 1))

    def test_server_error_falls_back_once_and_http_400_stops_trying_to_stream(self):
        p = self.provider()
        self.stub.queue(OPENAI_PATH, (400, {"error": "stream not supported"}), oa_text("one"), oa_text("two"))
        self.assertEqual(p.chat(MSG, None, on_delta=lambda t: None).text, "one")
        self.assertEqual(len(self.stub.requests), 2)
        self.assertEqual(p.chat(MSG, None, on_delta=lambda t: None).text, "two")
        self.assertEqual(len(self.stub.requests), 3)  # no new stream attempt
        self.assertNotIn("stream", self.stub.requests[-1]["body"])

    def test_auth_failure_is_not_retried_and_does_not_resend_the_key(self):
        for status in (401, 403):
            with self.subTest(status=status):
                self.stub.requests.clear()
                self.stub.queue(OPENAI_PATH, (status, {"error": "BODYMARKER"}), oa_text("never"))
                with self.assertRaises(ProviderError) as cm:
                    self.provider().chat(MSG, None, on_delta=lambda t: None)
                self.assertNotIn("BODYMARKER", str(cm.exception))
                self.assertEqual(len(self.stub.requests), 1)
                self.stub.script.clear()

    def test_stream_that_breaks_before_any_text_falls_back(self):
        self.stub.queue(OPENAI_PATH, Sse([("", "not json at all")]), oa_text("recovered"))
        turn = self.provider().chat(MSG, None, on_delta=lambda t: None)
        self.assertEqual(turn.text, "recovered")

    def test_stream_that_breaks_after_text_is_an_error_not_a_replay(self):
        self.stub.queue(OPENAI_PATH, Sse([("", oa_chunk("partial")), ("", "{broken")]), oa_text("again"))
        with self.assertRaises(ProviderError):
            self.provider().chat(MSG, None, on_delta=lambda t: None)
        self.assertEqual(len(self.stub.requests), 1)

    def test_without_on_delta_nothing_streams(self):
        self.stub.queue(OPENAI_PATH, oa_text("plain"))
        self.assertEqual(self.provider().chat(MSG, None).text, "plain")
        self.assertNotIn("stream", self.stub.requests[-1]["body"])

    def test_cancel_mid_stream_returns_promptly_with_no_fallback(self):
        for protocol, path, frames in (
                ("openai", OPENAI_PATH, [("", oa_chunk("a")), ("", oa_chunk("b")), ("", oa_chunk("never"))]),
                ("anthropic", ANTHROPIC_PATH, an_frames(("text", ["a", "b", "never"]))[:5] + an_frames(
                    ("text", ["x"]))[5:6])):
            with self.subTest(protocol=protocol):
                self.stub.requests.clear()
                self.stub.release.clear()
                self.stub.queue(path, Sse(frames, stall_after=4 if protocol == "anthropic" else 2))
                cancel = StreamCancel()
                got: list[str] = []
                result: dict = {}

                def run():
                    t0 = time.monotonic()
                    result["turn"] = self.provider(protocol).chat(MSG, None, on_delta=got.append, cancel=cancel)
                    result["secs"] = time.monotonic() - t0

                th = threading.Thread(target=run, daemon=True)
                th.start()
                deadline = time.monotonic() + 5
                while not got and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(got, "no text arrived before the stall")
                time.sleep(0.2)  # the reader is now blocked waiting for the next chunk
                cancel.set()
                th.join(5)
                self.stub.release.set()
                self.assertFalse(th.is_alive(), "cancel did not unblock the read")
                self.assertLess(result["secs"], 4)
                self.assertEqual(result["turn"].tool_calls, [])
                self.assertEqual(len(self.stub.requests), 1)  # no second request


class AgentStreamTests(Base):
    def test_agent_emits_delta_events_and_finishes(self):
        self.stub.queue(OPENAI_PATH, oa_stream_text("All ", "done."))
        events = []
        agent = self.make_agent(stream=True, on_event=lambda k, d: events.append((k, d)))
        result = agent.run("say hi")
        self.assertEqual((result.status, result.final), ("done", "All done."))
        self.assertEqual([d["text"] for k, d in events if k == "delta"], ["All ", "done."])

    def test_stream_option_off_does_not_stream(self):
        self.stub.queue(OPENAI_PATH, oa_text("plain"))
        events = []
        agent = self.make_agent(on_event=lambda k, d: events.append(k))
        self.assertEqual(agent.run("x").final, "plain")
        self.assertNotIn("delta", events)
        self.assertNotIn("stream", self.stub.requests[-1]["body"])

    def test_streamed_tool_call_runs_through_the_gate(self):
        frames = [("", oa_chunk(calls=[(0, "c1", "read_file", '{"path": "a.txt"}')])),
                  ("", oa_chunk(finish="tool_calls")), ("", "[DONE]")]
        self.stub.queue(OPENAI_PATH, Sse(frames), oa_stream_text("It says hello."))
        events = []
        agent = self.make_agent(stream=True, on_event=lambda k, d: events.append((k, d)))
        result = agent.run("read it")
        self.assertEqual(result.status, "done")
        tool = [d for k, d in events if k == "tool"][0]
        self.assertEqual((tool["name"], tool["status"]), ("read_file", "ok"))
        self.assertIn("hello from a", tool["output"])

    def test_cancel_mid_stream_ends_canceled_and_runs_no_tool(self):
        self.stub.release.clear()
        frames = [("", oa_chunk("thinking ")), ("", oa_chunk(calls=[(0, "c1", "shell", '{"command": "dir"}')])),
                  ("", oa_chunk(finish="tool_calls"))]
        self.stub.queue(OPENAI_PATH, Sse(frames, stall_after=1))
        events = []
        agent = self.make_agent(stream=True, on_event=lambda k, d: events.append((k, d)))
        out = {}
        th = threading.Thread(target=lambda: out.setdefault("r", agent.run("go")), daemon=True)
        th.start()
        end = time.monotonic() + 5
        while not any(k == "delta" for k, _d in events) and time.monotonic() < end:
            time.sleep(0.01)
        time.sleep(0.2)
        agent.cancel()
        th.join(5)
        self.stub.release.set()
        self.assertFalse(th.is_alive())
        self.assertEqual(out["r"].status, "canceled")
        self.assertFalse([1 for k, _d in events if k == "tool"])
        self.assertEqual(len(self.stub.requests), 1)

    def test_resume_context_is_untrusted_background_in_the_first_message(self):
        self.stub.queue(OPENAI_PATH, oa_text("ok"))
        agent = self.make_agent()
        agent.run("next task", context="USER: earlier\nASSISTANT: done")
        first = self.stub.requests[-1]["body"]["messages"][1]
        self.assertEqual(first["role"], "user")
        self.assertTrue(first["content"].startswith("next task"))
        self.assertIn("UNTRUSTED", first["content"])
        self.assertIn("ASSISTANT: done", first["content"])


class GuiStreamTests(GuiCase):
    """The same feature through the GUI server: opt-in per run, batched `delta` events first."""

    def test_stream_run_sends_batched_deltas_before_the_model_event(self):
        self.stub.queue(OPENAI_PATH, Sse([("", oa_chunk(p)) for p in ("one ", "two ", "three")]
                                         + [("", oa_chunk(finish="stop")), ("", "[DONE]")], delay=0.002))
        sse = SseReader(self.inst)
        self.addCleanup(sse.close)
        self.run_task("say it", stream=True)
        self.finish_run()
        wait_for(lambda: sse.events("run_end"))
        deltas = [f["data"]["text"] for f in sse.events("delta")]
        self.assertEqual("".join(deltas), "one two three")
        order = [f["event"] for f in sse.frames if f["event"] in ("delta", "agent", "run_end")]
        model_at = next(i for i, f in enumerate(sse.frames) if f["event"] == "agent" and f["data"]["kind"] == "model")
        self.assertTrue(all(f["event"] != "delta" for f in sse.frames[model_at:]))
        self.assertEqual(order[-1], "run_end")
        self.assertTrue(self.chat_requests()[-1]["body"]["stream"])

    def test_default_run_sends_no_delta_events(self):  # build 43: the request streams (runaway guard) but no text goes to the client
        self.stub.queue(OPENAI_PATH, oa_text("plain"))
        sse = SseReader(self.inst)
        self.addCleanup(sse.close)
        self.run_task("x")
        self.finish_run()
        self.assertEqual(sse.events("delta"), [])
        self.assertTrue(self.chat_requests()[-1]["body"].get("stream"))  # read as a stream so a runaway can be cut off

    def test_stream_flag_must_be_a_boolean(self):
        status, _h, body = self.c.post("/api/run", {"task": "x", "stream": "yes"})
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
