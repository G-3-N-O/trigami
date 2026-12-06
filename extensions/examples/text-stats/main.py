"""Example extension (tool): text statistics. No files, no network. Copy this folder to start your own."""

import re
from collections import Counter


def register(api):
    def stats(args):
        text = args["text"]
        words = re.findall(r"[A-Za-z0-9']+", text.lower())
        top = ", ".join(f"{w} ({n})" for w, n in Counter(words).most_common(5))
        return f"lines: {len(text.splitlines())}, words: {len(text.split())}, characters: {len(text)}; most common: {top or 'none'}"

    api.tool("stats", {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}, stats)
