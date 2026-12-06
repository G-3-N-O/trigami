"""One text clipper. No imports, so any module can use it without a layering problem."""
from __future__ import annotations


def clip(text: str, limit: int, *, marker: str = "...", collapse_ws: bool = False, strip: bool = False,
         inside: bool = False) -> str:
    """`text` unchanged when it fits in `limit` characters, else cut and followed by `marker`.
    collapse_ws: runs of whitespace (newlines too) become one space first. strip: leading and trailing whitespace is dropped first.
    inside: the marker counts toward `limit` (the cut keeps limit - len(marker) characters and drops the space before the marker)."""
    if collapse_ws:
        text = " ".join(text.split())
    if strip:
        text = text.strip()
    if len(text) <= limit:
        return text
    if inside:
        return text[: limit - len(marker)].rstrip() + marker
    return text[:limit] + marker
