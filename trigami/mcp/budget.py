"""How much of the model's memory the tool definitions use (ARCHITECTURE 1.25). Every enabled tool's name,
description and parameter schema is sent with every message, so a gateway that lists hundreds of tools can
fill a small local model's window before the person types a word. Rough sizes only: characters / 4."""

from __future__ import annotations

import json

ASSUMED_WINDOW = 8192
WARN_FRACTION = 0.10
WARN_TOOLS = 40
PER_TOOL_OVERHEAD = 12  # tokens for the wrapper around each definition


def tool_tokens(tool) -> int:
    try:
        schema = json.dumps(tool.parameters, separators=(",", ":"))
    except (TypeError, ValueError):
        schema = ""
    return (len(tool.full) + len(tool.description) + len(schema) + 3) // 4 + PER_TOOL_OVERHEAD


def window_of(entry) -> tuple[int, bool]:
    """(tokens, known) for a registry entry; 8,192 is assumed when nothing says."""
    from ..registry import DEFAULT_OLLAMA_NUM_CTX
    if entry is not None:
        if entry.protocol == "ollama":
            return int(entry.num_ctx or entry.context_window or DEFAULT_OLLAMA_NUM_CTX), True
        if entry.context_window:
            return int(entry.context_window), True
    return ASSUMED_WINDOW, False


def compute(tools, window) -> dict:
    """{tools, tokens, context_tokens, percent, warn, text, short}. `window` is (tokens, known), a token count, or None."""
    if isinstance(window, tuple):
        ctx, known = window
    elif window:
        ctx, known = int(window), True
    else:
        ctx, known = ASSUMED_WINDOW, False
    tools = list(tools)
    n = len(tools)
    tokens = sum(tool_tokens(t) for t in tools)
    percent = round(100.0 * tokens / ctx, 1) if ctx else 0.0
    by_tokens = tokens > WARN_FRACTION * ctx
    by_count = n > WARN_TOOLS
    pct = f"{round(percent)}%" if percent >= 10 else f"{percent:g}%"
    assume = "" if known else ", assuming 8,192 tokens"
    text = short = ""
    if by_tokens:
        text = f"Your tool servers add about {tokens:,} tokens per message ({pct} of this model's memory{assume}); turn off tools you don't need."
    elif by_count:
        text = (f"Your tool servers add {n} tools, about {tokens:,} tokens per message "
                f"({pct} of this model's memory{assume}); turn off tools you don't need.")
    if text:
        short = f"Tool servers use about {pct} of this model's memory; turn off tools you don't need."
    return {"tools": n, "tokens": tokens, "context_tokens": ctx, "percent": percent, "warn": bool(text),
            "text": text, "short": short}
