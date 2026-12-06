"""Message order for OpenAI-style servers whose chat template is strict.

Several model templates (Mistral and Devstral families, some Gemma and Llama ones) refuse a request unless the
user and assistant messages alternate: tool results do not count, and an assistant message that only carries
tool calls does not count either. Trigami's history can break that in two ways: two user messages in a row (a
nudge after a final answer) and a user message straight after tool results. `merge_adjacent` fixes the first
for every server, because it never changes what the model reads. `fold_user_into_tool` fixes the second by
moving the text into the last tool result; it is used only for a server that is known to need it (the server's
own error said so, or its template does)."""

from __future__ import annotations


def _text(m: dict) -> str | None:
    c = m.get("content")
    return c if isinstance(c, str) else None


def merge_adjacent(messages: list[dict]) -> list[dict]:
    """Two user messages in a row become one; so do two plain assistant messages. A copy; the history is untouched."""
    out: list[dict] = []
    for m in messages:
        prev = out[-1] if out else None
        role = m.get("role")
        if (prev is not None and role in ("user", "assistant") and prev.get("role") == role
                and _text(m) is not None and _text(prev) is not None
                and not m.get("tool_calls") and not prev.get("tool_calls")):
            a, b = _text(prev) or "", _text(m) or ""
            out[-1] = {**prev, "content": (a.rstrip() + "\n\n" + b.lstrip()) if a and b else a + b}
        else:
            out.append(m)
    return out


def fold_user_into_tool(messages: list[dict]) -> list[dict]:
    """A user message that follows tool results (with no plain assistant reply between) goes into the last
    tool result instead, so the template sees no second user turn. Messages with pictures stay as they are."""
    out: list[dict] = []
    for m in messages:
        prev = out[-1] if out else None
        if (m.get("role") == "user" and _text(m) is not None and prev is not None
                and prev.get("role") == "tool" and _text(prev) is not None):
            out[-1] = {**prev, "content": prev["content"].rstrip() + "\n\n" + (_text(m) or "")}
        else:
            out.append(m)
    return out
