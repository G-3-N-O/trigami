"""Formatted assistant replies for the terminal view: Textual's Markdown widget, locked down.

Model text is untrusted. What this module guarantees:

* Raw HTML in the text is shown as text (the parser runs with html off) and images are never
  fetched or drawn: `![alt](url)` becomes a plain link.
* Only http and https links survive. Any other link (`javascript:`, `file:`, `data:`, a relative
  path, an address with a password in it) is dropped and its target is shown after the text as
  plain words. Textual builds a click action for every link it draws, so no link with any other
  target ever reaches it, and clicking an allowed link only calls `App.open_url` after the same
  check is made again. Links never run app actions.
* The info string of a code fence is cut down to a short language word before it reaches the
  syntax highlighter.
* Text never goes through Textual's markup parser (the Markdown widget builds styled content from
  parser tokens, not from markup), so `[@click=app.quit]x[/]` is just those characters.
* A reply longer than MAX_CHARS is cut with a plain sentence saying so, and the whole text is
  re-rendered at most once every STREAM_INTERVAL seconds while it streams.

Importing this module needs the optional `tui` extra (textual); the app imports it lazily.
"""

from __future__ import annotations

import asyncio
import re
from urllib.parse import urlsplit

from markdown_it import MarkdownIt
from markdown_it.token import Token
from textual.css.query import NoMatches
from textual.message import Message
from textual.widget import MountError
from textual.widgets import Markdown

MAX_CHARS = 120_000
MAX_URL = 2048
STREAM_INTERVAL = 0.1

_BAD_URL_CHARS = re.compile(r"[\s\x00-\x1f\x7f-\x9f]")
_LANG = re.compile(r"^[A-Za-z0-9_+#.\-]{1,24}$")


def allowed_url(raw: str) -> str | None:
    """The link target if it is a plain http or https address, else None."""
    s = str(raw or "")
    if not s or len(s) > MAX_URL or _BAD_URL_CHARS.search(s):
        return None
    if not re.match(r"^https?://[^/?#\\]", s, re.I):
        return None
    try:
        parts = urlsplit(s)
        host = parts.hostname
        parts.port  # noqa: B018  (raises ValueError on a bad port)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not host or parts.username or parts.password:
        return None
    return s


def _clip(s: str, n: int = 120) -> str:
    return s if len(s) <= n else s[:n] + "..."


def _safe_tokens(state) -> None:
    """Core rule, runs after the parser: keep only safe links and plain fence languages."""
    for tok in state.tokens:
        if tok.type == "fence":
            word = (tok.info or "").strip().split(None, 1)[0] if (tok.info or "").strip() else ""
            tok.info = word.lower() if _LANG.match(word) else ""
        if tok.type != "inline" or not tok.children:
            continue
        out: list[Token] = []
        stack: list[tuple[bool, str]] = []
        for child in tok.children:
            if child.type == "link_open":
                href = str(child.attrs.get("href", "") or "")
                ok = allowed_url(href)
                stack.append((ok is not None, href))
                if ok is not None:
                    child.attrs = {"href": ok}
                    out.append(child)
            elif child.type == "link_close":
                ok, href = stack.pop() if stack else (False, "")
                if ok:
                    out.append(child)
                elif href:
                    note = Token("text", "", 0)
                    note.content = f" ({_clip(href)})"
                    out.append(note)
            else:
                out.append(child)
        tok.children = out


def safe_parser() -> MarkdownIt:
    """The parser the reply widget uses (also what the tests feed hostile text to)."""
    md = MarkdownIt("gfm-like", {"html": False, "breaks": True, "linkify": True})
    md.disable("image")  # `![alt](url)` then reads as "!" plus an ordinary link, which is checked below
    md.core.ruler.push("trigami_safe_tokens", _safe_tokens)
    return md


def clip_reply(text: str) -> str:
    """Cut an oversized reply, saying so."""
    if len(text) <= MAX_CHARS:
        return text
    return text[:MAX_CHARS] + f"\n\n(The rest of this long reply is not shown here: {len(text) - MAX_CHARS:,} more characters.)"


class ReplyMarkdown(Markdown):
    """One assistant reply. `set_text` is cheap and can be called for every streamed piece; the
    widget redraws the whole text at most every STREAM_INTERVAL seconds."""

    class Rendered(Message):
        """The widget finished a redraw (the chat uses it to keep the end in view)."""

    def __init__(self, text: str = "", *, classes: str | None = None) -> None:
        super().__init__(None, classes=classes, parser_factory=safe_parser, open_links=False)
        self._rp_target = clip_reply(text)
        self._rp_shown = ""
        self._rp_task: asyncio.Task | None = None
        self._rp_first = True

    def on_mount(self) -> None:
        self._kick()

    def on_unmount(self) -> None:
        if self._rp_task is not None and not self._rp_task.done():
            self._rp_task.cancel()

    def set_text(self, text: str, *, now: bool = False) -> None:
        self._rp_target = clip_reply(text)
        if now:
            self._rp_first = True
        self._kick()

    def _kick(self) -> None:
        if self._rp_task is None or self._rp_task.done():
            if self.is_attached:
                self._rp_task = asyncio.create_task(self._pump())

    async def _pump(self) -> None:
        try:
            while True:
                if not self._rp_first:
                    await asyncio.sleep(STREAM_INTERVAL)
                self._rp_first = False
                target = self._rp_target
                if target.rstrip() == self._rp_shown.rstrip():
                    self._rp_shown = target
                    return
                # Always the whole text: Textual's incremental append() loses an open code fence
                # (checked on textual 8.2), and a redraw is rate-limited anyway.
                await self.update(target)
                self._rp_shown = target
                self.post_message(self.Rendered())
                if self._rp_target == self._rp_shown:
                    return
        except (NoMatches, MountError, asyncio.CancelledError):
            return

    def on_markdown_link_clicked(self, event: Markdown.LinkClicked) -> None:
        """Open http and https links in the system browser; anything else does nothing."""
        event.stop()
        event.prevent_default()
        href = allowed_url(event.href)
        if href is not None:
            self.app.open_url(href)
