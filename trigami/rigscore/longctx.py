"""The long-context rungs of the Rig Score v2: real-looking Python code of about 8k, 32k, 64k and 128k tokens
with a question whose answer needs reading far into it.

The code is generated from a fixed seed, so every machine gets the same text and nothing large is stored in
the repository. The question is not a plain needle: `final_quote(n)` calls `adjusted_rate`, which uses a
constant that is defined early and then changed later in the file, and a step size and rebate that sit in
other places. The right answer needs those four places read in order. The expected answer is computed by
running the generated code (it only defines functions and constants), so it cannot drift from the text.

Sizes are approximate: tokens are estimated at 3.5 characters each, which is typical for code; a different
tokenizer may count 10 to 20 percent more or fewer."""

from __future__ import annotations

import random

CHARS_PER_TOKEN = 3.5
RUNGS = [("lc-8k", 8_000), ("lc-32k", 32_000), ("lc-64k", 64_000), ("lc-128k", 128_000)]
QUESTION_TOKENS = 120   # the question text and the instructions around the code
SEED = 20261027
_VERBS = ["load", "parse", "merge", "scale", "clamp", "fold", "route", "score", "pack", "trim", "probe", "mix"]
_NOUNS = ["order", "ticket", "route", "batch", "frame", "token", "ledger", "queue", "window", "bucket", "record", "slot"]


def estimate_tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN)


def _filler(rng: random.Random, used: set, index: int) -> str:
    while True:
        name = f"{rng.choice(_VERBS)}_{rng.choice(_NOUNS)}_{rng.randrange(1000, 9999)}"
        if name not in used:
            used.add(name)
            break
    a, b, c = rng.randrange(2, 90), rng.randrange(3, 60), rng.randrange(5, 400)
    shape = rng.randrange(4)
    if shape == 0:
        return (f"def {name}(value, limit={c}):\n    \"\"\"Part {index}: keep the value under the limit after scaling.\"\"\"\n"
                f"    scaled = value * {a} + {b}\n    if scaled > limit:\n        return limit\n    return scaled\n")
    if shape == 1:
        return (f"def {name}(items):\n    \"\"\"Part {index}: total of the items, skipping every {b}th.\"\"\"\n    total = 0\n"
                f"    for pos, item in enumerate(items):\n        if pos % {b} == 0:\n            continue\n        total += item * {a}\n    return total\n")
    if shape == 2:
        return (f"class {name.title().replace('_', '')}:\n    \"\"\"Part {index}: a small holder with a running count.\"\"\"\n\n"
                f"    def __init__(self, start={a}):\n        self.count = start\n\n    def bump(self, step={b}):\n"
                f"        self.count += step\n        return self.count\n")
    return (f"def {name}(text, width={c % 40 + 10}):\n    \"\"\"Part {index}: cut the text to the width and mark the cut.\"\"\"\n"
            f"    if len(text) <= width:\n        return text\n    return text[: width - 3] + \"...\"\n")


def build_source(target_tokens: int) -> tuple[str, int]:
    """(python source, answer) of about `target_tokens` tokens of generated code."""
    rng = random.Random(SEED + target_tokens)
    budget = int(target_tokens * CHARS_PER_TOKEN) - 1400
    # the five places that matter, as fractions of the way through the file
    anchors = {
        0.10: "REBATE = 17  # flat rebate taken off every quote\nLEGACY_BASE_RATE = 29  # old table, no longer used by the quote functions\n",
        0.22: "BASE_RATE = 37  # price per unit before the tier step\n",
        0.45: "TIER_STEP = 6  # added to the rate for each tier\n",
        0.62: "BASE_RATE = 41  # revised rate; replaces the earlier value from here on\n",
        0.80: ("def adjusted_rate(tier):\n    \"\"\"Rate for a tier: the base rate plus one step per tier.\"\"\"\n    return BASE_RATE + tier * TIER_STEP\n"),
        0.93: ("def final_quote(units):\n    \"\"\"Quote for a number of units. Tier is units modulo 4; a flat rebate is taken off the total.\"\"\"\n"
               "    return adjusted_rate(units % 4) * units - REBATE\n"),
    }
    marks = sorted(anchors)
    parts: list[str] = ['"""Pricing and batch helpers for the order pipeline (generated sample code)."""\n']
    used: set = set()
    size, i, next_mark = len(parts[0]), 0, 0
    while size < budget:
        if next_mark < len(marks) and size >= marks[next_mark] * budget:
            chunk = anchors[marks[next_mark]]
            next_mark += 1
        else:
            chunk = _filler(rng, used, i)
            i += 1
        parts.append(chunk)
        size += len(chunk) + 1
    while next_mark < len(marks):      # a tiny target: make sure every anchor is in
        parts.append(anchors[marks[next_mark]])
        next_mark += 1
    source = "\n\n".join(parts) + "\n"
    ns: dict = {}
    exec(compile(source, "<rig-score-sample>", "exec"), ns)   # defines functions and constants only
    units = rng.randrange(7, 40)
    answer = ns["final_quote"](units)
    source += f"\n# the question below asks about final_quote({units})\n"
    return source, answer


def build_prompt(target_tokens: int, run_index: int = 0) -> tuple[str, int]:
    """(prompt, expected integer answer). `run_index` only changes a marker line at the very start, so a server's prompt
    cache cannot answer a repeat run from memory; the code and the answer are the same."""
    source, answer = build_source(target_tokens)
    units = int(source.rsplit("final_quote(", 1)[1].split(")")[0])
    prompt = (f"Run marker {run_index:06d}. Below is a Python module. Read all of it carefully; names can be defined or changed far from where they are used.\n\n"
              f"```python\n{source}```\n\n"
              f"Question: what does final_quote({units}) return when this module is run from top to bottom? "
              "Answer with only the integer.")
    return prompt, answer


def rung_tokens(rung_id: str) -> int:
    return dict(RUNGS)[rung_id]


def needs_tokens(target_tokens: int) -> int:
    """Rough size of the request for a rung: the code plus the question, with 15 percent margin for a tokenizer
    that counts more than the estimate, plus room for the reply."""
    return int((target_tokens + QUESTION_TOKENS) * 1.15) + 256


def fits(target_tokens: int, window: int | None) -> bool:
    """True when the rig's input room can hold the rung. An unknown window is tried (the server will say)."""
    return window is None or needs_tokens(target_tokens) <= window


def check_answer(text: str, expected: int) -> bool:
    """The reply passes when its last whole number is the expected one (so a short explanation is tolerated)."""
    import re
    nums = re.findall(r"-?\d[\d,]*", text or "")
    if not nums:
        return False
    try:
        return int(nums[-1].replace(",", "")) == expected
    except ValueError:
        return False
