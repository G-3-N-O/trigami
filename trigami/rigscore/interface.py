"""The open Rig Score interface (v2). A scorer is handed a rig description (plain dict) and a `Harness` (the
only way it can run anything) and returns the headline numbers.

`scoring.py` holds the formulas and `calibration.json` the reference numbers; `run_suite` only asks the harness
for measurements and passes them on, and the clock is injected, so a test can fix it. The same measurements
always give the same score."""

from __future__ import annotations

import copy
import time
from typing import Callable, Protocol

from ..brand import SCORE_VERSION_LABEL, SCORE_VERSION_V1_LABEL
from . import calibration, longctx, scoring, suite as _suite

SCORE_VERSION = SCORE_VERSION_LABEL
SUITE_ID = "public-v2"
SUITE_ID_PARTIAL = "public-v2-partial"     # a subset of the tasks (tests only); never compared with the full suite
SCORE_VERSION_V1 = SCORE_VERSION_V1_LABEL
SUITE_ID_V1 = "sample-v1"


class Harness(Protocol):
    """What a scorer may ask of a rig. Every method returns plain numbers."""

    def probe_speed(self, run_index: int) -> dict: ...                  # {decode_tps, prefill_tps, ttft_s, cold_start_s?, ...} (any may be None)
    def run_agent_task(self, task: dict, hard_timeout_s: float) -> dict: ...   # {passed, status, steps, tool_calls, tool_invalid, retries, loops, seconds}
    def run_longctx(self, rung_id: str, target_tokens: int, hard_timeout_s: float, run_index: int = 1) -> dict: ...   # {passed, seconds, did_not_fit?}
    def resources(self) -> dict: ...                                    # {vram_used_bytes, vram_total_bytes} or {}


def version_family(result: dict) -> str:
    """'v2' for current results, 'v1' for old ones, 'other' for anything unknown."""
    v = str(result.get("score_version", ""))
    if v == SCORE_VERSION_V1:
        return "v1"
    if v.startswith("Score v2"):
        return "v2"
    return "other"


def restrict(cal: dict, ids: set) -> dict:
    """The calibration limited to the tasks that were run (tests with a few tasks). The reference sum shrinks with it."""
    out = copy.copy(cal)
    out["tasks"] = {k: v for k, v in cal["tasks"].items() if k in ids}
    return out


def compute(runs: list[dict], cal: dict | None = None) -> dict:
    """runs = [{tasks: [...], speed: {...}}] -> the aggregate (see scoring.aggregate). Pure and deterministic."""
    return scoring.aggregate(runs, cal or calibration.load())


def headline(agg: dict) -> dict:
    """The rounded numbers a screen shows."""
    def r(v, n=0):
        return None if v is None else (round(v) if n == 0 else round(v, n))
    rel = agg["reliability"]["value"]
    return {"rig_score": r(agg["rig_score"]["median"]), "brain": r(agg["brain"]["median"], 1), "speed": r(agg["speed"]["median"]),
            "reliability": r(rel)}


def run_suite(rig: dict, harness: Harness, tasks: list[dict], rungs: list[tuple[str, int]], *, runs: int = _suite.DEFAULT_RUNS,
              clock: Callable[[], float] = time.time, progress: Callable[[str], None] | None = None,
              cancelled: Callable[[], bool] = lambda: False) -> dict:
    """Run the suite `runs` times through the harness and return the full result record (not yet saved)."""
    note = progress or (lambda s: None)
    cal = calibration.load()
    ids = {t["id"] for t in tasks} | {r[0] for r in rungs}
    partial = ids != set(cal["tasks"])
    cal_used = restrict(cal, ids) if partial else cal
    started = clock()
    run_records: list[dict] = []
    for ri in range(1, max(1, runs) + 1):
        if cancelled():
            break
        label = f"Run {ri} of {runs}: " if runs > 1 else ""
        rec: dict = {"tasks": [], "speed": {}}
        note(label + "Measuring speed")
        rec["speed"] = harness.probe_speed(ri)
        for i, t in enumerate(tasks, 1):
            if cancelled():
                break
            note(f"{label}Task {i} of {len(tasks)}: {t['title']}")
            r = dict(harness.run_agent_task(t, cal["tasks"][t["id"]]["hard_timeout_s"]))
            r.update(id=t["id"], title=t["title"], tier=t["tier"])
            rec["tasks"].append(r)
        for rid, n in rungs:
            if cancelled():
                break
            note(f"{label}Long context, about {n // 1000}k tokens")
            r = dict(harness.run_longctx(rid, n, cal["tasks"][rid]["hard_timeout_s"], ri))
            r.update(id=rid, title=f"Long context, about {n // 1000}k tokens", tier="LC")
            rec["tasks"].append(r)
        if not cancelled():
            run_records.append(rec)
    agg = scoring.aggregate(run_records, cal_used) if run_records else None
    out = {"score_version": SCORE_VERSION, "suite": SUITE_ID_PARTIAL if partial else SUITE_ID,
           "calibration": {"version": cal["calibration_version"], "label": cal["label"], "estimated": cal["estimated"]},
           "rig": rig, "runs": run_records, "canceled": cancelled(), "started": started, "finished": clock(),
           "metrics": {"speed": _median_speed(run_records)}, "resources": harness.resources()}
    if agg is not None:
        h = headline(agg)
        out.update(summary=agg, **h, total=h["rig_score"], unstable=agg["unstable"], quick=agg["quick"], partial=partial)
    else:
        out.update(summary=None, rig_score=None, brain=None, speed=None, reliability=None, total=0, unstable=False, quick=True, partial=partial)
    return out


def _median_speed(runs: list[dict]) -> dict:
    """decode_tps / prefill_tps / ttft_s taken across the runs (median), kept where older code looks for them."""
    import statistics
    out: dict = {}
    for key in ("decode_tps", "prefill_tps", "ttft_s"):
        vals = [r["speed"].get(key) for r in runs if isinstance(r.get("speed", {}).get(key), (int, float))]
        out[key] = round(statistics.median(vals), 3) if vals else None
    return out
