"""Build 36, second part: the DevTools connection (framing, child targets) and the picture's path through providers."""

from __future__ import annotations

import inspect
import socket
import struct
import unittest
from unittest import mock

from trigami import browser as B
from trigami.cdp import WebSocket
from trigami.fallback import DayCounter, FallbackConfig, FallbackProvider
from trigami.providers import AssistantTurn, ProviderError
from trigami.providers.anthropic import convert_messages

from .test_build36_pages import Base, BrowserInternalsTests, FakeCdp


def frame(text: bytes, opcode: int = 0x1, fin: bool = True) -> bytes:
    n = len(text)
    head = bytes([(0x80 if fin else 0) | opcode])
    if n < 126:
        head += bytes([n])
    elif n < 65536:
        head += bytes([126]) + struct.pack(">H", n)
    else:
        head += bytes([127]) + struct.pack(">Q", n)
    return head + text


class FramingTests(unittest.TestCase):
    def pair(self):
        a, b = socket.socketpair()
        ws = WebSocket.__new__(WebSocket)
        ws.sock, ws._buf = a, b""
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        return ws, b

    def test_a_timeout_in_the_middle_of_a_frame_loses_nothing(self):
        ws, peer = self.pair()
        data = frame(b'{"id": 1, "x": "' + b"y" * 3000 + b'"}')
        peer.sendall(data[:5])
        ws.settimeout(0.05)
        with self.assertRaises(socket.timeout):
            ws.recv_text()
        peer.sendall(data[5:1000])
        with self.assertRaises(socket.timeout):
            ws.recv_text()
        peer.sendall(data[1000:])
        ws.settimeout(2)
        self.assertEqual(ws.recv_text(), data[4:].decode())

    def test_pings_fragments_and_two_messages_in_one_read(self):
        ws, peer = self.pair()
        peer.sendall(frame(b"", 0x9) + frame(b"hel", 0x1, fin=False) + frame(b"lo", 0x0) + frame(b"second"))
        ws.settimeout(2)
        self.assertEqual(ws.recv_text(), "hello")
        self.assertEqual(ws.recv_text(), "second")


class ChildTargetTests(Base):
    make = BrowserInternalsTests.make

    def test_frames_and_workers_get_the_same_check(self):
        b = self.make()
        b.cdp = FakeCdp()
        b.sid = "S"
        b._on_event({"method": "Target.attachedToTarget", "params": {"sessionId": "CHILD"}})
        calls = [(c[0], c[2]) for c in b.cdp.calls]
        self.assertEqual(calls, [("Fetch.enable", "CHILD"), ("Target.setAutoAttach", "CHILD"),
                                 ("Runtime.runIfWaitingForDebugger", "CHILD")])
        b.cdp.calls.clear()
        b._on_event({"method": "Fetch.requestPaused", "sessionId": "CHILD",
                     "params": {"requestId": "r1", "request": {"url": "http://127.0.0.1:8080/secret"}}})
        self.assertEqual([(c[0], c[2]) for c in b.cdp.calls], [("Fetch.failRequest", "CHILD")])

    def test_a_name_that_does_not_resolve_is_not_trusted(self):
        with mock.patch.object(socket, "getaddrinfo", side_effect=OSError("no")):
            self.assertFalse(B.request_allowed("https://nowhere.invalid/x", "web", cache={}))
            self.assertTrue(B.browse_url("https://nowhere.invalid/")[1])

    def test_popups_are_blocked_by_flag(self):
        self.assertIn("--block-new-web-contents", inspect.getsource(B.Browser._build_args))


class PictureProviderTests(Base):
    def test_anthropic_gets_the_image_in_the_user_message_after_the_tool_result(self):
        msgs = [{"role": "user", "content": "go"},
                {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function",
                                                                       "function": {"name": "view_page", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "c1", "content": "Page: x"},
                {"role": "user", "content": [{"type": "text", "text": "Here is the picture."},
                                             {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}]}]
        _sys, out = convert_messages(msgs)
        self.assertEqual([m["role"] for m in out], ["user", "assistant", "user"])
        self.assertEqual([b["type"] for b in out[2]["content"]], ["tool_result", "text", "image"])
        self.assertEqual(out[2]["content"][2]["source"]["data"], "QUJD")

    def test_a_hand_off_never_carries_the_picture(self):
        class Main:
            supports_stream = False

            def __init__(self):
                self.seen = []

            def chat(self, messages, tools, **kw):
                self.seen.append("image_url" in str(messages))
                raise ProviderError("down")

            def close(self):
                pass

        class Fb:
            sampling: dict = {}

            def __init__(self):
                self.got = []

            def chat(self, messages, tools, **kw):
                self.got.append(messages)
                return AssistantTurn(text="from fallback")

            def close(self):
                pass
        main, fb = Main(), Fb()
        w = FallbackProvider(main, "local", lambda: fb, "claude", FallbackConfig(model="claude", on_down=True),
                             DayCounter(self.home), lambda *a: True)
        msgs = [{"role": "user", "content": [{"type": "text", "text": "hi"},
                                             {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}]}]
        turn = w.chat(msgs, None)
        self.assertEqual(turn.text, "from fallback")
        self.assertTrue(main.seen[0])
        self.assertFalse(any(main.seen[1:]))  # retried once without the picture, then handed off
        self.assertNotIn("image_url", str(fb.got))
        self.assertIn("picture left out", str(fb.got))

    def test_a_due_hand_off_with_a_picture_goes_out_without_it(self):
        class Main:
            supports_stream = False

            def __init__(self):
                self.seen = []

            def chat(self, messages, tools, **kw):
                self.seen.append("image_url" in str(messages))
                return AssistantTurn(text="from main")

            def close(self):
                pass

        class Fb:
            sampling: dict = {}

            def __init__(self):
                self.got = []

            def chat(self, messages, tools, **kw):
                self.got.append(messages)
                return AssistantTurn(text="from fallback")

            def close(self):
                pass
        main, fb = Main(), Fb()
        w = FallbackProvider(main, "local", lambda: fb, "claude", FallbackConfig(model="claude", on_stuck=True),
                             DayCounter(self.home), lambda *a: True)
        w.note_stuck_hint()
        msgs = [{"role": "user", "content": [{"type": "text", "text": "hi"},
                                             {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}]}]
        w.chat(msgs, None)
        self.assertFalse(any(main.seen))  # the stuck path ran first, on the messages with the picture left out
        self.assertNotIn("image_url", str(fb.got))

    def test_a_text_only_retry_keeps_the_main_model(self):
        class Main:
            supports_stream = False
            sampling: dict = {}

            def chat(self, messages, tools, **kw):
                if "image_url" in str(messages):
                    raise ProviderError("images not supported")
                return AssistantTurn(text="main answered")

            def close(self):
                pass
        fb_used = []
        w = FallbackProvider(Main(), "local", lambda: fb_used.append(1), "claude", FallbackConfig(model="claude", on_down=True),
                             DayCounter(self.home), lambda *a: True)
        msgs = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}]}]
        turn = w.chat(msgs, None)
        self.assertEqual((turn.text, turn.model, fb_used), ("main answered", "local", []))


if __name__ == "__main__":
    unittest.main()
