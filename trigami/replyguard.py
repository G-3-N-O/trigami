"""Runaway-reply guard (build 34).

A local model can fall into a loop and repeat the same text until it hits its token limit (seen on Basalt 4-bit:
4,101 tokens at 0 percent draft acceptance, then `parse_failed`). The guard watches the reply text as it streams and
says when to stop reading:

  * the reply repeats itself: the tail of the text is periodic (a block of 1 to 400 characters repeating for at least
    500 characters and at least three times), or one line of 10 or more characters comes back 12 times in a row;
  * the reply is longer than a tool-call turn should be (`REPLY_CAP_TOKENS`, estimated from characters).

Only the visible reply text is counted (not thinking). The agent treats a stopped reply like a malformed one: it
runs nothing from it, counts a malformed reply, and sends a short nudge.
"""

from __future__ import annotations

from . import tokens as tkn

REPLY_CAP_TOKENS = 4500  # about 16,000 characters: one tool call, even a whole file, fits; more is a runaway
RETRY_CAP_FACTOR = 1.5  # build 87: the one extra try after a reply that was only too long gets this much more room
LENGTH_REASON = "ran past"  # the start of the "too long" reason; the repetition and thinking reasons never contain it
CHARS_PER_TOKEN = tkn.REPLY_GUARD
HEAD_KEEP = 600  # characters of the start of the reply that are kept (the tool name and the file path are there)
MAX_PERIOD = 400
MIN_RUN = 500  # characters that must repeat with the period before it counts
MIN_COPIES = 3
SAME_LINE_REPEATS = 12
SAME_LINE_MIN_CHARS = 10
SAME_LINE_MIN_WORD_CHARS = 4  # a line of only punctuation (a separator rule) does not count
CHECK_EVERY = 120  # characters between checks
KEEP = 2400  # characters of the tail that are kept


def periodic_tail(text: str) -> int:
    """The period of the repeating tail of `text` (a block of 1 to MAX_PERIOD characters that repeats for at least
    MIN_RUN characters and MIN_COPIES copies), or 0."""
    n = len(text)
    if n < MIN_RUN:
        return 0
    last = text[-1]
    for p in range(1, min(MAX_PERIOD, n // MIN_COPIES) + 1):
        if text[n - 1 - p] != last:
            continue
        run = 0
        i = n - 1
        while i - p >= 0 and text[i] == text[i - p]:
            run += 1
            i -= 1
            if run >= MIN_RUN and run >= (MIN_COPIES - 1) * p:
                return p
    return 0


def repeated_line(text: str) -> str:
    """The line that ends `text` when it came back SAME_LINE_REPEATS times in a row, else ''."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) < SAME_LINE_REPEATS:
        return ""
    tail = lines[-SAME_LINE_REPEATS:]
    if (len(tail[0]) >= SAME_LINE_MIN_CHARS and sum(c.isalnum() for c in tail[0]) >= SAME_LINE_MIN_WORD_CHARS
            and all(x == tail[0] for x in tail)):
        return tail[0]
    return ""


class ReplyGuard:
    """Feed it the streamed text pieces; it returns '' while the reply looks fine, else a plain reason (once)."""

    def __init__(self, cap_tokens: int = REPLY_CAP_TOKENS) -> None:
        self.cap_chars = int(tkn.chars_for(cap_tokens, CHARS_PER_TOKEN))
        self.total = 0
        self.tail = ""
        self.head = ""  # build 87: the first HEAD_KEEP characters, so a cut reply can still say which file it was writing
        self.reason = ""  # set once the guard has fired
        self._since = 0

    @property
    def tripped(self) -> bool:
        return bool(self.reason)

    @property
    def length_only(self) -> bool:
        """Build 87: the guard fired only because the reply was long (no repetition, no thinking spiral)."""
        return bool(self.reason) and LENGTH_REASON in self.reason

    def feed(self, piece: str) -> str:
        if self.reason or not piece:
            return self.reason
        if len(self.head) < HEAD_KEEP:
            self.head += piece[:HEAD_KEEP - len(self.head)]
        self.total += len(piece)
        self.tail = (self.tail + piece)[-KEEP:]
        self._since += len(piece)
        if self.total > self.cap_chars:
            self.reason = (f"the reply {LENGTH_REASON} {int(tkn.estimate(self.cap_chars, CHARS_PER_TOKEN))} tokens, which is too long for one "
                           "step")
        elif self._since >= CHECK_EVERY:
            self._since = 0
            period = periodic_tail(self.tail)
            if period:
                self.reason = "the reply was repeating itself"
            elif repeated_line(self.tail):
                self.reason = "the reply repeated the same line over and over"
        return self.reason
