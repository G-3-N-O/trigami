"""The PUBLIC Rig Score v2 suite: what runs, the speed-probe prompts and the time estimate shown before a run.

The tasks themselves are in `tasks.py` (21 coding tasks, four tiers) and `longctx.py` (four long-context
rungs); every number that depends on the reference rig is in `calibration.json` (`calibration.py`). A hidden,
signed, rotating suite fetched at run time is the later competitive version and is not part of this package."""

from __future__ import annotations

from . import calibration, longctx, tasks

SPEED_DECODE_PROMPT = "Write the whole numbers from 1 to 80, separated by single spaces. Output only the numbers."
TTFT_PROMPT_TOKENS = 8000            # the prompt for time to first token and prefill speed
DEFAULT_RUNS = 3
MAX_STEPS = {1: 10, 2: 16, 3: 28, 4: 40}   # agent steps allowed per tier
UNKNOWN_SPEED_LOW, UNKNOWN_SPEED_HIGH = 0.5, 4.0   # time multipliers when the speed of this model is not known yet

TASKS = tasks.TASKS
TASK_PREAMBLE = ("You are working in a workspace folder. You can only use read_file and write_file (there is no shell, so you cannot "
                 "run anything: read the code and the tests carefully). Paths are relative to the workspace. When you are done, "
                 "reply with one short sentence.\n\nTask: ")


def public_tasks() -> list[dict]:
    """Every task without code: the agentic tasks and the long-context rungs."""
    out = tasks.public_tasks()
    for rid, n in longctx.RUNGS:
        out.append({"id": rid, "tier": "LC", "title": f"Long context, about {n // 1000}k tokens",
                    "prompt": f"Read about {n // 1000}k tokens of Python code and answer one question that needs several far-apart places.", "files": []})
    return out


def ttft_prompt(salt: int = 0) -> str:
    """About 8k tokens of fixed filler. `salt` changes the very first words so a server's prompt cache cannot
    answer a repeat run from memory."""
    words = ("lantern river copper window harvest quiet marble signal orchard ladder timber meadow "
             "compass velvet anchor thistle ember pebble harbor canyon").split()
    n = int(TTFT_PROMPT_TOKENS * longctx.CHARS_PER_TOKEN / 7)   # words average about seven characters with the space
    body = " ".join(words[(i * 7 + salt) % len(words)] for i in range(n))
    return f"Run marker {salt:06d}. Here is some filler text that you do not need to remember:\n{body}\n\nReply with the single word OK."


def estimate_seconds(tps: float | None, runs: int = DEFAULT_RUNS, window: int | None = None) -> tuple[int, int]:
    """(low, high) seconds for the whole score, scaled from the reference par times by this model's decode speed.
    A long-context rung is counted only if the window can hold it."""
    cal = calibration.load()
    total = 0.0
    for tid, t in cal["tasks"].items():
        if t["kind"] == "longctx" and not longctx.fits(t["target_tokens"], window):
            continue
        total += t["par_s"]
    total += 25.0   # the speed probe
    if tps and tps > 0:
        scale = cal["speed"]["decode_tps"] / tps
        low, high = 0.8 * scale, 1.6 * scale
    else:
        low, high = UNKNOWN_SPEED_LOW, UNKNOWN_SPEED_HIGH
    return int(total * runs * low), int(total * runs * high)


def format_estimate(low: int, high: int) -> str:
    def part(s):
        if s >= 5400:
            h = s / 3600
            return f"{h:.1f} hours"
        return f"{max(1, round(s / 60))} minutes"
    a, b = part(low), part(high)
    if a == b:
        return f"about {a}"
    return f"about {a.split()[0]} to {b}" if a.split()[1] == b.split()[1] else f"about {a} to {b}"
