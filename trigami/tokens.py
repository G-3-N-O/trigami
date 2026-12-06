"""The one place that turns characters into a token estimate.

Three named ratios, one per meaning, and a few small functions. Every estimate in the program is an ESTIMATE: it is used
when a provider reported no token counts, or to size a budget before a call.

  CONSERVATIVE  3 characters per token: checks that must not under-count (the send check, memory and skill caps, the
                metered spend estimate). JSON, code and non-English text run denser than prose.
  REPLY_GUARD   3.5: the runaway-reply cap.
  ROUGH         4: display numbers, compaction and the usage ledger when nothing better is known.
"""

from __future__ import annotations

import math

CONSERVATIVE = 3
REPLY_GUARD = 3.5
ROUGH = 4


def floor(chars: int, ratio: float = ROUGH) -> int:
    """Whole tokens, rounded down: chars // ratio."""
    return chars // ratio


def ceil(chars: int, ratio: float = ROUGH) -> int:
    """Whole tokens, rounded up."""
    return int(math.ceil(chars / ratio))


def estimate(chars: int, ratio: float = ROUGH) -> float:
    """Tokens as a fraction, not rounded: chars / ratio."""
    return chars / ratio


def chars_for(tokens: float, ratio: float = ROUGH) -> float:
    """The characters that make up a number of tokens: tokens * ratio (not rounded)."""
    return tokens * ratio
