"""What fills the context window (build 61): the numbers behind the breakdown under the context meter.

`context_parts` splits the prompt the agent is about to send into Instructions, Tools, Project notes, Conversation
and Tool results (sizes in characters, measured here), scales them to the prompt size the meter already shows
(`used`, the provider's count or the agent's estimate), and adds the compaction buffer and the free space so that

    instructions + tools + notes + conversation + tool_results == used
    used + free + buffer == window          (when used <= window)

Only numbers go in the result: it travels in the `context_pct` event to the LAN page and the phone."""

from __future__ import annotations

import json

PART_KEYS = ("instructions", "tools", "notes", "conversation", "tool_results")
_TOOLS_HEADER = "Available tools:\n"


def _len(value: object) -> int:
    if isinstance(value, str):
        return len(value)
    try:
        return len(json.dumps(value, default=str))
    except (TypeError, ValueError):
        return len(str(value))


def raw_sizes(messages: list[dict], tools: list[dict] | None, notes_chars: int = 0, text_tools_end: str = "") -> dict:
    """Characters per part. `notes_chars`: the project instructions and memory inside the system prompt.
    `text_tools_end`: in text mode the tool list sits inside the system prompt, between "Available tools:" and this
    marker (the call-format help); it is counted as Tools, not Instructions."""
    sizes = dict.fromkeys(PART_KEYS, 0)
    for i, m in enumerate(messages):
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        size = _len(m.get("content")) + (_len(m.get("tool_calls")) if m.get("tool_calls") else 0)
        if role == "system" and i == 0:
            tools_part = 0
            content = m.get("content")
            if not tools and isinstance(content, str) and text_tools_end:
                a = content.find(_TOOLS_HEADER)
                b = content.find(text_tools_end, a + 1) if a >= 0 else -1
                if a >= 0 and b > a:
                    tools_part = b - a - len(_TOOLS_HEADER)
            notes = max(0, min(notes_chars, size - tools_part))
            sizes["notes"] += notes
            sizes["tools"] += tools_part
            sizes["instructions"] += size - notes - tools_part
        elif role == "tool" or (role == "user" and isinstance(m.get("content"), str) and "<tool_result>" in m["content"]):
            sizes["tool_results"] += size
        else:
            sizes["conversation"] += size
    if tools:
        sizes["tools"] += _len(tools)
    return sizes


def _apportion(sizes: dict, total: int) -> dict:
    """Integers that sum to `total`, in proportion to `sizes` (largest remainder)."""
    keys = list(sizes)
    weight = sum(max(0, sizes[k]) for k in keys)
    if total <= 0 or weight <= 0:
        return dict.fromkeys(keys, 0)
    exact = {k: max(0, sizes[k]) * total / weight for k in keys}
    out = {k: int(exact[k]) for k in keys}
    left = total - sum(out.values())
    for k in sorted(keys, key=lambda k: exact[k] - out[k], reverse=True)[:left]:
        out[k] += 1
    return out


def context_parts(used: int, window: int, compact_at: int, sizes: dict) -> dict:
    """The breakdown for the event. `used` and `window` are tokens, `sizes` the characters from `raw_sizes`."""
    used = max(0, int(used))
    window = max(0, int(window))
    parts = _apportion({k: sizes.get(k, 0) for k in PART_KEYS}, used)
    threshold = int(window * max(0, min(100, compact_at)) / 100) if compact_at else window
    parts["free"] = max(0, threshold - used)
    parts["buffer"] = max(0, window - max(threshold, used))
    return parts
