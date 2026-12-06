"""The calibration of the Rig Score v2: the reference rig and every number that depends on it, kept in ONE data
file (`calibration.json`) so a real, measured reference replaces the estimated one without a code change.

What ships is a PROVISIONAL, ESTIMATED reference. Nobody has measured the reference rig here, so its numbers
are estimates and every screen, result and document says "provisional reference, estimated" with the
calibration version. `build()` shows exactly how the estimated file was derived (run
`python -m trigami.rigscore.calibration` to print it); `tests` check that the shipped file matches it, so the
numbers are reproducible. When a measured calibration arrives, set `"estimated": false`, fill the same fields
from measurements and change `calibration_version`; the scoring code only reads the file.

Reference rig: one RTX 4090 24 GB, 64 GB RAM, llama.cpp, Qwen3.6-27B Q4_K_M, thinking off, 32k context.
Estimated speeds: decode 25 tokens/s, prefill 1,500 tokens/s, first token at an 8k prompt about 6 s.

Per-task par time (the time the reference rig is expected to take) =
    expected output tokens / decode speed + prompt tokens / prefill speed + tool steps x step overhead.
The reference is assumed to pass the tasks listed in `REFERENCE_PASSES` (written down below, so the reference
sum is reproducible) and to finish each of them in exactly its par time (time factor 1.0)."""

from __future__ import annotations

import json
from importlib import resources

from . import longctx, tasks

CALIBRATION_VERSION = "ref-est-1"
LABEL = "provisional reference, estimated"

REFERENCE_RIG = {
    "gpu": "1x NVIDIA RTX 4090 24 GB", "ram_gb": 64, "engine": "llama.cpp", "model": "Qwen3.6-27B", "quant": "Q4_K_M",
    "reasoning": "thinking off", "context": 32768,
}
SPEED = {"decode_tps": 25.0, "prefill_tps": 1500.0, "ttft_8k_s": 6.0, "cold_start_s": 12.0}
ASSUMPTIONS = {
    "tool_step_overhead_s": 2.0, "chars_per_token": 3.5, "system_prompt_tokens": 700, "tokens_per_tool_call": 45,
    "final_answer_tokens": 40, "score_timeout_factor": 6, "score_timeout_min_s": 60, "hard_timeout_factor": 20,
    "hard_timeout_min_s": 300,
}
# Long-context rungs count like these tiers (8k as T2, 32k as T3, 64k and 128k as T4).
LC_WEIGHTS = {"lc-8k": 2, "lc-32k": 4, "lc-64k": 8, "lc-128k": 8}

# The tasks the reference rig is ASSUMED to pass: all of T1, six of seven in T2, three of four in T3, two of
# three in T4 and the 8k long-context rung (the 32k rung needs more than the reference's 32k window, so it
# and the longer ones score zero there). Brain of this pattern is 59.0.
REFERENCE_PASSES = [t["id"] for t in tasks.TASKS if t["tier"] == 1] + [
    "t2-ranges-bugs", "t2-slugify", "t2-stats", "t2-wordcount", "t2-cli-flag", "t2-deep-merge",
    "t3-shop-discounts", "t3-rename-across-files", "t3-extract-module",
    "t4-todo-priority", "t4-expression-evaluator",
    "lc-8k",
]


def _estimates(task: dict) -> tuple[int, int, int]:
    a = ASSUMPTIONS
    reads = len([n for n, text in task["files"].items() if text])  # the model reads every non-empty starting file once
    writes = len([n for n in task["reference"]])
    steps = reads + writes + 1
    in_tokens = a["system_prompt_tokens"] + int((len(task["prompt"]) + sum(len(t) for t in task["files"].values())) / a["chars_per_token"])
    out_tokens = int(sum(len(t) for t in task["reference"].values()) / a["chars_per_token"]) + a["tokens_per_tool_call"] * steps + a["final_answer_tokens"]
    return in_tokens, out_tokens, steps


def _par(in_tokens: int, out_tokens: int, steps: int) -> float:
    return round(out_tokens / SPEED["decode_tps"] + in_tokens / SPEED["prefill_tps"] + steps * ASSUMPTIONS["tool_step_overhead_s"], 1)


def _timeouts(par: float) -> tuple[int, int]:
    a = ASSUMPTIONS
    return (max(a["score_timeout_min_s"], round(par * a["score_timeout_factor"])),
            max(a["hard_timeout_min_s"], round(par * a["hard_timeout_factor"])))


def build() -> dict:
    """The estimated calibration, derived from the task definitions. This is what `calibration.json` holds."""
    out_tasks: dict = {}
    for t in tasks.TASKS:
        i, o, s = _estimates(t)
        par = _par(i, o, s)
        st, ht = _timeouts(par)
        out_tasks[t["id"]] = {"kind": "agent", "tier": t["tier"], "weight": tasks.TIER_WEIGHTS[t["tier"]], "est_in_tokens": i,
                              "est_out_tokens": o, "est_steps": s, "par_s": par, "score_timeout_s": st, "hard_timeout_s": ht,
                              "ref_pass": t["id"] in REFERENCE_PASSES}
    for rid, n in longctx.RUNGS:
        i, o, s = n + longctx.QUESTION_TOKENS, 12, 1
        par = _par(i, o, s)
        st, ht = _timeouts(par)
        out_tasks[rid] = {"kind": "longctx", "tier": "LC", "weight": LC_WEIGHTS[rid], "target_tokens": n, "est_in_tokens": i,
                          "est_out_tokens": o, "est_steps": s, "par_s": par, "score_timeout_s": st, "hard_timeout_s": ht,
                          "ref_pass": rid in REFERENCE_PASSES}
    return {"calibration_version": CALIBRATION_VERSION, "label": LABEL, "estimated": True, "reference_rig": REFERENCE_RIG,
            "speed": SPEED, "assumptions": ASSUMPTIONS, "tier_weights": {str(k): v for k, v in tasks.TIER_WEIGHTS.items()},
            "lc_weights": LC_WEIGHTS, "tasks": out_tasks}


def load() -> dict:
    return json.loads(resources.files("trigami.rigscore").joinpath("calibration.json").read_text(encoding="utf-8"))


def reference_sum(cal: dict) -> float:
    """What the reference rig earns on the Rig Score scale: weight x pass x 1.0 (it finishes at par)."""
    return float(sum(t["weight"] for t in cal["tasks"].values() if t["ref_pass"]))


def reference_brain(cal: dict) -> float:
    total = sum(t["weight"] for t in cal["tasks"].values())
    return 100.0 * reference_sum(cal) / total if total else 0.0


if __name__ == "__main__":
    print(json.dumps(build(), indent=1))
