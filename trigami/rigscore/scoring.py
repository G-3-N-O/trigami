"""The Rig Score v2 formulas. Pure functions of measured numbers and the calibration (`calibration.json`):
the same measurements always give the same score, and nothing here touches a model, the disk or the clock.

Three headline numbers, plus Reliability:

- Rig Score (headline): correct agentic coding work per wall-clock time.
    per task:  points = weight x pass x time_factor
    time_factor(t) = 1.2 at or under half the par time, falling linearly to 1.0 at the par time, then falling
                     linearly to 0 at the task's score timeout (0 beyond it)
    Rig Score = 1000 x (sum of points) / (the reference rig's sum, which is the sum of the weights of the tasks
    it is assumed to pass, finishing each in its par time). Open-ended above 1000; with every task passed and
    everything under half par it is about 2.4x the reference sum.
- Brain (0 to 100): 100 x (sum of weight x pass) / (sum of all weights), with tier weights T1 1, T2 2, T3 4, T4 8
    and generous hard timeouts, so hardware barely matters. A long-context rung the rig cannot hold scores zero
    (it counts against).
- Speed (reference = 100, open-ended): 100 x the geometric mean of ratios against the reference rig: decode
    tokens/s, prefill tokens/s, time to first token at an ~8k prompt (reference / yours), and cold start
    (reference / yours). Parts that could not be measured are left out and listed.
- Reliability (0 to 100): tool-call format correctness, clean completion and consistency across repeat runs.
    It is shown, never added into the headline.
"""

from __future__ import annotations

import math
import statistics

PEAK_FACTOR = 1.2
UNSTABLE_ABOVE = 0.10   # spread (max - min) / median above this marks a result unstable
RELIABILITY_WEIGHTS = {"format": 0.4, "clean": 0.3, "consistency": 0.3}


def time_factor(seconds: float | None, par: float, timeout: float) -> float:
    """1.2 at or under par/2, linear to 1.0 at par, linear to 0 at the timeout, 0 beyond it."""
    if seconds is None or seconds != seconds or seconds < 0:
        return 0.0
    if par <= 0:
        return 1.0 if seconds <= 0 else 0.0
    half = par / 2
    if seconds <= half:
        return PEAK_FACTOR
    if seconds <= par:
        return PEAK_FACTOR - (PEAK_FACTOR - 1.0) * (seconds - half) / (par - half)
    if timeout <= par or seconds >= timeout:
        return 0.0
    return (timeout - seconds) / (timeout - par)


def task_points(cal_task: dict, result: dict | None) -> float:
    """weight x pass x time_factor for one task result ({passed, seconds}); a missing result earns nothing."""
    if not result or not result.get("passed"):
        return 0.0
    return cal_task["weight"] * time_factor(result.get("seconds"), cal_task["par_s"], cal_task["score_timeout_s"])


def _by_id(results: list[dict]) -> dict:
    return {r["id"]: r for r in results}


def rig_score(results: list[dict], cal: dict) -> float:
    """One run's Rig Score, on the reference scale (1000 = the reference rig). Unknown task ids are ignored."""
    ref = sum(t["weight"] for t in cal["tasks"].values() if t["ref_pass"])
    if ref <= 0:
        return 0.0
    got = _by_id(results)
    return 1000.0 * sum(task_points(t, got.get(tid)) for tid, t in cal["tasks"].items()) / ref


def brain_score(results: list[dict], cal: dict) -> float:
    """One run's Brain, 0 to 100. A task counts when it passed within its hard timeout; a rung that did not fit counts zero."""
    got = _by_id(results)
    total = sum(t["weight"] for t in cal["tasks"].values())
    if total <= 0:
        return 0.0
    won = 0.0
    for tid, t in cal["tasks"].items():
        r = got.get(tid)
        if r and r.get("passed") and not r.get("did_not_fit") and (r.get("seconds") is None or r["seconds"] <= t["hard_timeout_s"]):
            won += t["weight"]
    return 100.0 * won / total


def tier_breakdown(results: list[dict], cal: dict) -> list[dict]:
    """Passed / total per tier, for display."""
    got = _by_id(results)
    out: dict = {}
    for tid, t in cal["tasks"].items():
        row = out.setdefault(str(t["tier"]), {"tier": str(t["tier"]), "weight": t["weight"], "passed": 0, "total": 0})
        row["total"] += 1
        row["passed"] += 1 if (got.get(tid) or {}).get("passed") else 0
    return list(out.values())


def speed_score(measured: dict, cal: dict) -> dict:
    """{value, parts: {name: ratio}, omitted: {name: reason}}. Geometric mean of the available ratios x 100."""
    ref = cal["speed"]
    parts: dict = {}
    omitted: dict = {}

    def ratio(name, mine, theirs, inverse, why):
        if not isinstance(mine, (int, float)) or isinstance(mine, bool) or mine != mine or mine <= 0:
            omitted[name] = why
            return
        parts[name] = (theirs / mine) if inverse else (mine / theirs)
    ratio("decode", measured.get("decode_tps"), ref["decode_tps"], False, "decode speed could not be measured")
    ratio("prefill", measured.get("prefill_tps"), ref["prefill_tps"], False, "prefill speed could not be measured")
    ratio("ttft", measured.get("ttft_s"), ref["ttft_8k_s"], True, "time to first token could not be measured")
    ratio("cold_start", measured.get("cold_start_s"), ref["cold_start_s"], True,
          measured.get("cold_start_note") or "cold start was not measured: the engine was already running, and Trigami does not stop or start your engine")
    value = None
    if parts:
        value = 100.0 * math.exp(sum(math.log(v) for v in parts.values()) / len(parts))
    return {"value": value, "parts": parts, "omitted": omitted}


def reliability_score(runs: list[list[dict]]) -> dict:
    """runs = per run, the list of agent-task results ({id, passed, status, tool_calls, tool_invalid}).
    Returns {value 0-100 or None, format, clean, consistency (each 0-1 or None), note}."""
    flat = [r for run in runs for r in run]
    if not flat:
        return {"value": None, "format": None, "clean": None, "consistency": None, "note": "no agent tasks ran"}
    calls = sum(r.get("tool_calls", 0) for r in flat)
    bad = sum(r.get("tool_invalid", 0) for r in flat)
    fmt = 0.0 if calls == 0 else max(0.0, 1 - bad / calls)   # a model that never called a tool earns no format credit
    clean = sum(1 for r in flat if r.get("status") == "done") / len(flat)
    cons = None
    note = ""
    if len(runs) >= 2:
        ids = sorted({r["id"] for run in runs for r in run})
        agree = []
        for tid in ids:
            outcomes = [bool(r.get("passed")) for run in runs for r in run if r["id"] == tid]
            if outcomes:
                p = sum(outcomes) / len(outcomes)
                agree.append(abs(2 * p - 1))
        cons = sum(agree) / len(agree) if agree else None
    else:
        note = "consistency not measured (quick run, one pass)"
    parts = {"format": fmt, "clean": clean, "consistency": cons}
    live = {k: v for k, v in parts.items() if v is not None}
    wsum = sum(RELIABILITY_WEIGHTS[k] for k in live)
    value = 100.0 * sum(RELIABILITY_WEIGHTS[k] * v for k, v in live.items()) / wsum
    return {"value": value, **parts, "note": note}


def spread(values: list[float]) -> dict:
    """{median, low, high, spread (0-1 or None), n}. spread = (high - low) / median."""
    vals = [v for v in values if v is not None]
    if not vals:
        return {"median": None, "low": None, "high": None, "spread": None, "n": 0}
    med = statistics.median(vals)
    lo, hi = min(vals), max(vals)
    if len(vals) < 2:
        sp = None
    elif med == 0:
        sp = 0.0 if hi == lo else 1.0
    else:
        sp = (hi - lo) / abs(med)
    return {"median": med, "low": lo, "high": hi, "spread": sp, "n": len(vals)}


def aggregate(runs: list[dict], cal: dict) -> dict:
    """Combine repeat runs. Each run = {tasks: [results], speed: {measured}}. Headline numbers are medians;
    `unstable` is set when the Rig Score spread is above 10 percent."""
    per_run = []
    for r in runs:
        results = r.get("tasks") or []
        per_run.append({"rig": rig_score(results, cal), "brain": brain_score(results, cal), "speed": speed_score(r.get("speed") or {}, cal)})
    rig = spread([p["rig"] for p in per_run])
    brain = spread([p["brain"] for p in per_run])
    spd = spread([p["speed"]["value"] for p in per_run])
    agent_runs = [[t for t in (r.get("tasks") or []) if (cal["tasks"].get(t["id"]) or {}).get("kind") == "agent"] for r in runs]
    rel = reliability_score(agent_runs)
    # the Speed parts shown are the medians of each part across runs; omitted reasons come from the first run
    names = sorted({k for p in per_run for k in p["speed"]["parts"]})
    parts = {k: statistics.median([p["speed"]["parts"][k] for p in per_run if k in p["speed"]["parts"]]) for k in names}
    omitted = {}
    for p in per_run:
        for k, why in p["speed"]["omitted"].items():
            if k not in parts:
                omitted.setdefault(k, why)
    last_tasks = (runs[-1].get("tasks") if runs else []) or []
    return {"rig_score": rig, "brain": brain, "speed": {**spd, "parts": parts, "omitted": omitted},
            "reliability": rel, "unstable": bool(rig["spread"] is not None and rig["spread"] > UNSTABLE_ABOVE),
            "runs": len(runs), "quick": len(runs) == 1, "per_run": [{"rig": p["rig"], "brain": p["brain"], "speed": p["speed"]["value"]} for p in per_run],
            "tiers": tier_breakdown(last_tasks, cal)}


# ----------------------------------------------------------------------------- classes
def memory_budget_gb(scan: dict | None) -> float | None:
    """Total video memory plus RAM, in GiB, from the hardware scan. A Mac (unified memory) lists no GPU memory,
    so its RAM is the budget. None when nothing is known."""
    if not scan:
        return None
    gib = 1024 ** 3
    vram = sum((g.get("vram_total") or 0) for g in scan.get("gpus", []))
    ram = (scan.get("ram") or {}).get("total") or 0
    total = (vram + ram) / gib
    return round(total) if total > 0 else None


def assign_class(classes: dict, memory_gb: float | None, hosted: bool = False) -> dict | None:
    """The memory-budget tier for a rig; hosted models are always the Cloud class."""
    tiers = classes["tiers"]
    if hosted:
        return next(t for t in tiers if t.get("hosted"))
    if memory_gb is None:
        return None
    for t in tiers:
        if t.get("hosted"):
            continue
        if t["max_gb"] is None or memory_gb <= t["max_gb"]:
            return t
    return None


def class_view(classes: dict, summary: dict | None, memory_gb: float | None, hosted: bool = False) -> dict:
    """'You vs your class': the tier, its seeded reference entries (each labeled measured or estimate) and the
    differences from the user's own headline numbers. An empty tier says so instead of inventing an entry."""
    tier = assign_class(classes, memory_gb, hosted)
    if tier is None:
        return {"class": None, "memory_gb": memory_gb, "entries": [], "note": "Your memory budget is unknown, so no class was chosen. Scan this PC first."}
    entries = []
    for e in classes["entries"]:
        if e["class"] != tier["id"]:
            continue
        row = dict(e)
        if summary:
            row["vs"] = {"rig_score": _delta(summary.get("rig_score"), e["rig_score"]), "brain": _delta(summary.get("brain"), e["brain"]),
                         "speed": _delta(summary.get("speed"), e["speed"])}
        entries.append(row)
    note = "" if entries else "No reference entry for this class yet."
    return {"class": tier["id"], "label": tier["label"], "memory_gb": memory_gb, "entries": entries, "note": note, "hosted": bool(tier.get("hosted"))}


def _delta(mine, theirs):
    if mine is None or theirs is None:
        return None
    return round(mine - theirs, 1)


def load_classes() -> dict:
    import json
    from importlib import resources
    return json.loads(resources.files("trigami.rigscore").joinpath("classes.json").read_text(encoding="utf-8"))
