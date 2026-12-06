"""Quant health (M2.5b): notice when a model's tool use looks degraded.

Heavily quantized models (and a 4-bit KV cache) tend to invent tool names, break
JSON and repeat themselves. This module watches three per-session rates:

  unknown tool name   the model called a tool that does not exist
  malformed call      unparseable, or arguments that fail validation
  repeat              the same call, with the same arguments, twice in a row

and warns ONCE per session when a rate passes its threshold, but only after a
minimum number of attempts, so one early slip never triggers it. It also warns
once when the server itself reports a very low-bit weight quant or a q4 (or
lower) KV cache, and only when the server reported it.

Observers only. Nothing here can allow, deny or confirm a call, change a tool
list, or change a setting: policy gates are identical for every model. Events go
to the lifecycle bus for the GUI and TUI: `health` (counts and rates) and
`quant_health` (the one warning), plus the plain `warning` event the CLI prints.
"""

from __future__ import annotations

import re
from typing import Callable

MIN_SAMPLE = 10  # tool-call attempts before any rate can warn
THRESHOLDS = {"unknown_tool": 0.25, "malformed": 0.30, "repeat": 0.40}
LOW_BIT_WEIGHTS = 3  # Q3, IQ2 and below count as very low-bit
LOW_BIT_KV = 4  # q4_0, q4_1, iq4_nl and below

_LABEL = {"unknown_tool": "unknown tool names", "malformed": "malformed calls", "repeat": "repeated calls"}
_QBITS = re.compile(r"(?<![A-Za-z0-9])i?q(\d)", re.IGNORECASE)
_KVBITS = re.compile(r"^\s*i?q(\d)", re.IGNORECASE)


def weight_bits(quant: str) -> int | None:
    """Bits of a GGUF-style quant name (Q4_K_M -> 4, IQ2_XS -> 2). None for F16/BF16 or unknown."""
    m = _QBITS.search(quant or "")
    return int(m.group(1)) if m else None


def kv_bits(cache_type: str) -> int | None:
    m = _KVBITS.match(cache_type or "")
    return int(m.group(1)) if m else None


def static_warnings(quant: str = "", kv_cache: str = "") -> list[str]:
    """Warnings for what the server reported about itself. Empty when it reported nothing."""
    out = []
    wb = weight_bits(quant)
    if wb is not None and wb <= LOW_BIT_WEIGHTS:
        out.append(f"the server reports a very low-bit quantization ({quant}); tool calls from such models "
                   "are often unreliable. A larger quant (Q4 or above) is usually better.")
    kb = kv_bits(kv_cache)
    if kb is not None and kb <= LOW_BIT_KV:
        out.append(f"the server reports a {kv_cache} KV cache; a 4-bit cache can hurt long-context accuracy "
                   "and tool use. q8_0 or f16 is safer.")
    return out


class QuantHealth:
    def __init__(self, emit: Callable[[str, dict], None] | None = None, *,
                 min_sample: int = MIN_SAMPLE, thresholds: dict | None = None):
        self._emit = emit or (lambda kind, data: None)
        self.min_sample = max(1, min_sample)
        self.thresholds = {**THRESHOLDS, **(thresholds or {})}
        self.attempts = 0
        self.counts = {"unknown_tool": 0, "malformed": 0, "repeat": 0}
        self.warned = False
        self.static_reported = False

    def set_emit(self, emit: Callable[[str, dict], None]) -> None:
        self._emit = emit

    def rates(self) -> dict:
        n = self.attempts or 1
        return {k: round(v / n, 3) for k, v in self.counts.items()}

    def record(self, kind: str, repeat: bool = False) -> None:
        """One tool-call attempt. kind: ok | unknown_tool | malformed."""
        self.attempts += 1
        if kind in ("unknown_tool", "malformed"):
            self.counts[kind] += 1
        if repeat:
            self.counts["repeat"] += 1

    def snapshot(self) -> dict:
        return {"attempts": self.attempts, "counts": dict(self.counts), "rates": self.rates(),
                "min_sample": self.min_sample, "warned": self.warned}

    def check(self) -> bool:
        """Emit the snapshot, and the warning if due. True when the warning fired just now."""
        self._emit("health", self.snapshot())
        if self.warned or self.attempts < self.min_sample:
            return False
        rates = self.rates()
        over = [k for k in self.counts if rates[k] >= self.thresholds[k]]
        if not over:
            return False
        self.warned = True
        detail = ", ".join(f"{_LABEL[k]} {rates[k] * 100:.0f}%" for k in over)
        msg = (f"this model's tool use looks degraded ({detail} over {self.attempts} calls). "
               "A heavily quantized model is a common cause; a larger quant may help. "
               "The safety rules are unchanged.")
        self._emit("quant_health", {"kind": "rates", "over": over, "rates": rates, "attempts": self.attempts,
                                    "message": msg})
        self._emit("warning", {"message": msg})
        return True

    def report_static(self, quant: str = "", kv_cache: str = "") -> list[str]:
        """Warn once per session about what the server reported."""
        if self.static_reported:
            return []
        self.static_reported = True
        msgs = static_warnings(quant, kv_cache)
        for m in msgs:
            self._emit("quant_health", {"kind": "server", "quant": quant, "kv_cache": kv_cache, "message": m})
            self._emit("warning", {"message": m})
        return msgs
