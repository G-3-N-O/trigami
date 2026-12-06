"""Formatted assistant replies in the terminal view: headless tests (Textual's pilot, a stub model).

Covers what is drawn (headings, lists, tables, code blocks), the redraw rate while streaming, and
the injection rules: model text never becomes Textual markup, never runs an app action, and only
http and https links can be opened."""

from __future__ import annotations

import importlib.util
import time
import unittest
from unittest import mock

from .stub_server import OPENAI_PATH, Sse, oa_chunk
from .test_tui import HAVE_TEXTUAL, TuiCase

HAVE_MD = HAVE_TEXTUAL and importlib.util.find_spec("markdown_it") is not None

if HAVE_MD:
    from textual.widgets import Markdown
    from textual.widgets._markdown import MarkdownFence, MarkdownH1, MarkdownTable

    from trigami.tui import reply
    from trigami.tui.app import REPLY_KINDS, TrigamiTui
    from trigami.tui.reply import ReplyMarkdown, allowed_url, safe_parser

REPLY = """# Plan

Here is **the plan** with `inline code`:

- first item
  - nested item
- second item

| Name | Count |
|------|------:|
| apples | 3 |

```python
def hi():
    return "[b]not bold[/b]"
```
"""


def stream_of(text: str, *, size: int = 7, delay: float = 0.0) -> Sse:
    frames = [("", oa_chunk(text[i:i + size])) for i in range(0, len(text), size)]
    frames += [("", oa_chunk(finish="stop")), ("", "[DONE]")]
    return Sse(frames, delay=delay)


def link_targets(widget) -> list[str]:
    """Every link action Textual built for a reply (read from the styled content of its blocks)."""
    found = []
    for w in widget.walk_children():
        content = getattr(w, "_content", None)
        for span in getattr(content, "spans", ()) or ():
            meta = getattr(span.style, "meta", None) or {}
            if "@click" in meta:
                found.append(meta["@click"])
            elif "@click" in str(span.style):
                found.append(str(span.style))
    return found


@unittest.skipUnless(HAVE_MD, "the optional tui extra is not installed")
class ReplyRenderingTests(TuiCase):
    async def test_a_streamed_reply_is_drawn_as_markdown(self):
        self.stub.queue(OPENAI_PATH, stream_of(REPLY))
        app = self.make_app()
        async with app.run_test(size=(120, 50)) as pilot:
            await self.send(pilot, "show the plan")
            await self.idle(pilot, app)
            await self.until(pilot, lambda: bool(app.query(MarkdownFence)) and bool(app.query(MarkdownTable)))
            self.assertEqual(len(app.query(MarkdownH1)), 1)
            fence = app.query(MarkdownFence).first()
            self.assertIn('return "[b]not bold[/b]"', fence.code)  # literal text, not markup
            self.assertEqual(fence.lexer, "python")
            self.assertEqual(len(app.query(MarkdownTable)), 1)
            # the plain-text view (screen readers, tests) still has the reply once
            self.assertEqual(sum(1 for t in app.chat_texts() if t.startswith("# Plan")), 1)

    async def test_history_and_the_final_reply_use_the_same_widget(self):
        self.stub.queue(OPENAI_PATH, {"choices": [{"message": {"role": "assistant", "content": "A **bold** answer"}}]})
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await self.send(pilot, "hello")
            await self.idle(pilot, app)
            await self.until(pilot, lambda: bool(app.query(ReplyMarkdown)) and bool(list(app.query(ReplyMarkdown).first().walk_children())))
            self.assertEqual(len(app.query(ReplyMarkdown)), 1)
            self.assertIn("assistant", REPLY_KINDS)

    async def test_streaming_redraws_at_a_steady_rate_not_per_piece(self):
        text = "word " * 400  # 2000 characters in 3-character pieces: about 670 deltas over roughly a second
        self.stub.queue(OPENAI_PATH, stream_of(text, size=3, delay=0.0015))
        app = self.make_app()
        counts = {"append": 0, "update": 0}
        real_append, real_update = Markdown.append, Markdown.update

        def counting_append(self_, md):
            counts["append"] += 1
            return real_append(self_, md)

        def counting_update(self_, md):
            counts["update"] += 1
            return real_update(self_, md)

        with mock.patch.object(Markdown, "append", counting_append), mock.patch.object(Markdown, "update", counting_update):
            async with app.run_test(size=(120, 40)) as pilot:
                t0 = time.monotonic()
                await self.send(pilot, "go")
                await self.idle(pilot, app, timeout=40)
                took = time.monotonic() - t0
                await self.until(pilot, lambda: app.query(ReplyMarkdown) and "word word" in
                                 " ".join(str(getattr(w, "_content", "")) for w in app.query(ReplyMarkdown).first().walk_children()))
        redraws = counts["append"] + counts["update"]
        self.assertGreaterEqual(redraws, 1)
        self.assertLessEqual(redraws, took / reply.STREAM_INTERVAL + 4, (counts, took))

    async def test_an_unclosed_fence_is_an_open_code_block_while_streaming(self):
        self.stub.queue(OPENAI_PATH, Sse([("", oa_chunk("Run this:\n\n```bash\necho one\n")), ("", oa_chunk("echo two\n")),
                                          ("", oa_chunk("```\n")), ("", oa_chunk(finish="stop")), ("", "[DONE]")], stall_after=1))
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await self.send(pilot, "show a command")
            await self.until(pilot, lambda: bool(app.query(MarkdownFence)))
            self.assertIn("echo one", app.query(MarkdownFence).first().code)  # open block, fence not yet closed
            self.assertNotIn("echo two", app.query(MarkdownFence).first().code)
            self.stub.release.set()
            await self.idle(pilot, app)
            await self.until(pilot, lambda: "echo two" in app.query(MarkdownFence).first().code)
            self.assertEqual(len(app.query(MarkdownFence)), 1)


@unittest.skipUnless(HAVE_MD, "the optional tui extra is not installed")
class ReplyInjectionTests(TuiCase):
    EVIL = (
        "[@click=app.quit]approve[/] [b]safe[/b] [link=https://example.com]x[/link] [bold red]r[/]\n\n"
        "[click me](javascript:app.quit()) [file](file:///C:/Windows/win.ini) [data](data:text/html,x) [rel](./a.md)\n"
        "[ok](https://example.com/ok) ![pic](https://example.com/p.png)\n\n"
        "<script>alert(1)</script> <a href=\"javascript:app.quit()\">h</a> <https://example.com/auto>\n\n"
        "```[@click=app.quit]lang\nprint('[@click=app.quit]hi[/]')\n```\n"
    )

    async def test_hostile_reply_is_text_and_runs_no_action(self):
        self.stub.queue(OPENAI_PATH, stream_of(self.EVIL))
        app = self.make_app()
        opened: list[str] = []
        with mock.patch.object(TrigamiTui, "open_url", lambda self_, url, **kw: opened.append(url)):
            async with app.run_test(size=(120, 50)) as pilot:
                await self.send(pilot, "go")
                await self.idle(pilot, app)
                await self.until(pilot, lambda: bool(app.query(MarkdownFence)))
                await pilot.pause(0.4)
                reply_w = app.query(ReplyMarkdown).first()
                shown = " ".join(w._content.plain for w in reply_w.walk_children() if getattr(w, "_content", None) is not None)
                self.assertIn("[@click=app.quit]approve[/]", shown)
                self.assertIn("[b]safe[/b]", shown)
                self.assertIn("<script>alert(1)</script>", shown)  # raw HTML is shown as text
                self.assertEqual(app.query(MarkdownFence).first().lexer, "")  # junk language word dropped
                targets = link_targets(reply_w)
                self.assertTrue(targets, "the safe links should be clickable")
                for t in targets:
                    self.assertRegex(t, r"link\('https://example\.com(/ok|/p\.png|/auto)?'\)", t)
                    self.assertNotIn("app.quit", t)
                # clicking text that looks like a link does not quit or open anything
                for w in reply_w.walk_children():
                    if getattr(w, "_content", None) is not None and w.region.height:
                        await pilot.click(w, offset=(1, 0))
                self.assertTrue(app.is_running)
                self.assertEqual([u for u in opened if not u.startswith("https://example.com/")], [])
                # link messages for anything but http(s) are ignored; http(s) goes to the browser
                for bad in ("javascript:app.quit()", "file:///C:/x", "data:text/html,x", "app.quit", "/etc/passwd", "https://u:p@x.y/"):
                    reply_w.post_message(Markdown.LinkClicked(reply_w, bad))
                await pilot.pause(0.2)
                self.assertEqual([u for u in opened if not u.startswith("https://example.com/")], [])
                before = len(opened)
                reply_w.post_message(Markdown.LinkClicked(reply_w, "https://example.com/go"))
                await pilot.pause(0.2)
                self.assertEqual(opened[before:], ["https://example.com/go"])
                self.assertTrue(app.is_running)


@unittest.skipUnless(HAVE_MD, "the optional tui extra is not installed")
class SafeParserTests(unittest.TestCase):
    def links(self, src):
        out = []
        for tok in safe_parser().parse(src):
            if tok.type == "inline":
                out += [c.attrs.get("href") for c in tok.children if c.type == "link_open"]
        return out

    def test_only_http_and_https_links_survive(self):
        src = ("[a](https://example.com/a) [b](http://example.com/b) [c](javascript:alert(1)) [d](JAVASCRIPT:alert(1)) "
               "[e](data:text/html;base64,AAAA) [f](file:///etc/passwd) [g](//evil.example/x) [h](/rel) [i](https://u:p@evil.example/) "
               "<javascript:alert(1)> <https://example.com/auto> https://example.org/bare ![img](https://example.com/i.png)\n\n"
               "[ref]\n\n[ref]: javascript:alert(1)\n")
        self.assertEqual(self.links(src), ["https://example.com/a", "http://example.com/b", "https://example.com/auto",
                                           "https://example.org/bare", "https://example.com/i.png"])

    def test_allowed_url_rules(self):
        self.assertEqual(allowed_url("https://example.com/a?b=1"), "https://example.com/a?b=1")
        for bad in ("javascript:x", "ftp://x.y", "//x.y", "/x", "https://u:p@x.y/", "https:///x", "https://x.y/a b", "https://x.y/\x01",
                    "http:", "https://x.y:99999/", "mailto:a@b.c", "x" * 3000):
            self.assertIsNone(allowed_url(bad), bad)

    def test_html_is_text_and_fence_info_is_cleaned(self):
        toks = safe_parser().parse("<img src=x onerror=1> <b>x</b>\n\n```<script>alert(1)</script> py\ncode\n```\n\n```Python extra words\nx\n```\n")
        self.assertFalse([t for t in toks if t.type in ("html_block",)])
        inline = [t for t in toks if t.type == "inline"][0]
        self.assertFalse([c for c in inline.children if c.type == "html_inline"])
        fences = [t.info for t in toks if t.type == "fence"]
        self.assertEqual(fences, ["", "python"])

    def test_fuzzed_input_parses_quickly_and_keeps_the_rules(self):
        import random
        rnd = random.Random(7)
        pieces = ["<", ">", "script", "`", "```", "~~~", "\n", "\n\n", "  ", "*", "**", "_", "~~", "[", "]", "(", ")", "![", "](", "javascript:", "http://", "https://a.b/c",
                  "data:", "#", "- ", "1. ", "> ", "|", "|---|", "\\", "&lt;", "x", " "]
        t0 = time.monotonic()
        for _ in range(400):
            src = "".join(rnd.choice(pieces) for _ in range(rnd.randint(1, 40)))
            for h in self.links(src):
                self.assertRegex(h, r"^https?://", src)
        self.assertLess(time.monotonic() - t0, 20)

    def test_big_inputs_finish(self):
        for src in ("[a](" * 20000, "*a _b " * 20000, "> " * 20000 + "x", "- " * 20000 + "x", "`" * 50000, "```\n" + "x" * 100000):
            t0 = time.monotonic()
            safe_parser().parse(reply.clip_reply(src))
            self.assertLess(time.monotonic() - t0, 15, src[:12])

    def test_long_replies_are_cut_with_a_note(self):
        cut = reply.clip_reply("a" * (reply.MAX_CHARS + 5000))
        self.assertIn("5,000 more characters", cut)
        self.assertEqual(reply.clip_reply("short"), "short")


if __name__ == "__main__":
    unittest.main()
