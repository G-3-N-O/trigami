"""GUI routes for the Rig Score v2 (ARCHITECTURE 1.16), public suite only. Nothing runs until a POST with
`confirmed: true`; the first call answers what it will do and how long it is expected to take (for three runs and
for a quick run). No upload, no telemetry: the only traffic is to the chosen model's own endpoint."""

from __future__ import annotations

from .. import brand
from ..cli import clean
from ..rigscore import calibration, longctx, scoring, store, suite, tasks
from ..rigscore.interface import SCORE_VERSION, SCORE_VERSION_V1, SUITE_ID, version_family
from ..tuning import is_local_host
from .store import ApiError

FORMULA = {
    "rig_score": "Correct agentic coding work per wall-clock time. Each task earns weight x pass x time factor (1.2 at or under half the "
                 "reference time, 1.0 at the reference time, falling to 0 at the task's time limit). 1,000 means the same as the reference rig; "
                 "there is no upper limit.",
    "brain": "0 to 100: the share of the work you got right, with harder tasks counting more (weights 1, 2, 4, 8) and generous time limits so "
             "speed barely matters. A long-context length your window cannot hold counts as a miss.",
    "speed": "100 means the same as the reference rig, with no upper limit: the geometric mean of decode speed, prefill speed, time to the "
             "first word at an 8k prompt and cold start, each against the reference. Measured on your own model in this version.",
    "reliability": "0 to 100: valid tool calls, clean finishes and the same result on every repeat run. Shown for information; it is not part of the Rig Score.",
}


def _job(app):
    return getattr(app, "_score", None)


def _known_speed(app, model: str) -> float | None:
    for row in store.history(app.home, 50):
        if row.get("model") and row["model"] == model:
            r = store.load_result(app.home, row["id"]) or {}
            tps = (r.get("metrics", {}).get("speed") or {}).get("decode_tps")
            if tps:
                return tps
    return None


def _calibration_info() -> dict:
    cal = calibration.load()
    return {"version": cal["calibration_version"], "label": cal["label"], "estimated": cal["estimated"],
            "reference_rig": cal["reference_rig"], "speed": cal["speed"],
            "reference_brain": round(calibration.reference_brain(cal), 1)}


def _memory_gb(app) -> float | None:
    from ..setup import scan as _scan
    return scoring.memory_budget_gb(_scan.load_cached(app.home))


def decorate(app, result: dict) -> dict:
    """A saved v2 result plus the 'you vs your class' view, built from the bundled reference entries now."""
    if version_family(result) != "v2":
        return result
    rig = result.get("rig", {})
    mine = {"rig_score": result.get("rig_score"), "brain": result.get("brain"), "speed": result.get("speed")}
    out = dict(result)
    out["class_view"] = scoring.class_view(scoring.load_classes(), mine, rig.get("memory_gb"), bool(rig.get("hosted")))
    return out


def get_info(app, req):
    """What the score is and what the public suite contains. Read-only; starts nothing."""
    classes = scoring.load_classes()
    return 200, {"name": brand.SCORE_NAME, "score_version": SCORE_VERSION, "suite": SUITE_ID, "formula": FORMULA,
                 "tasks": suite.public_tasks(), "tier_names": {str(k): v for k, v in tasks.TIER_NAMES.items()},
                 "tier_weights": {str(k): v for k, v in tasks.TIER_WEIGHTS.items()},
                 "long_context_tokens": [n for _r, n in longctx.RUNGS], "default_runs": suite.DEFAULT_RUNS,
                 "calibration": _calibration_info(), "classes": classes, "memory_gb": _memory_gb(app),
                 "note": "Trigami's own benchmark, public suite. A hidden, signed, rotating suite is the later competitive version; nothing is fetched or uploaded."}


def _estimates(app, entry) -> dict:
    tps = _known_speed(app, entry.model)
    out = {}
    for key, runs in (("full", suite.DEFAULT_RUNS), ("quick", 1)):
        low, high = suite.estimate_seconds(tps, runs, entry.context_window)
        out[key] = {"runs": runs, "estimated_seconds": [low, high], "estimate": suite.format_estimate(low, high)}
    return out


def post_run(app, req, body):
    reg, err, _p = app.registry()
    name = body.get("model") if isinstance(body.get("model"), str) and body.get("model") else app.model
    entry = reg.get(name) if name else None
    if entry is None:
        raise ApiError(400, err or "choose a model first")
    if entry.pair or entry.hosted or entry.protocol == "anthropic" or not is_local_host(entry.base_url):
        raise ApiError(400, "The public suite scores local models only for now. Scoring an online service needs cost "
                            "limits that arrive in a later version.")
    if tasks.python_exe() is None:
        raise ApiError(400, "The score checks the tasks with Python, and no Python was found on this computer.")
    quick = body.get("quick") is True
    ests = _estimates(app, entry)
    pick = ests["quick" if quick else "full"]
    if body.get("confirmed") is not True:
        mode = "one quick run (a single pass, shown as a quick run)" if quick else f"{pick['runs']} runs, median reported"
        return 200, {"needs_confirm": True, "model": name, "quick": quick, "runs": pick["runs"], "estimated_seconds": pick["estimated_seconds"],
                     "estimate": pick["estimate"], "estimates": ests,
                     "warning": (f"This wakes {clean(name)} and keeps it busy for {pick['estimate']} ({mode}). It runs coding tasks in a throwaway "
                                 "folder that is deleted afterward, runs the tasks' tests with Python inside that folder, and never touches your projects. "
                                 "Nothing is uploaded.")}
    job = _job(app)
    if job is not None and job.state in ("starting", "running"):
        raise ApiError(409, "a score run is already going")
    if app.run_id is not None:
        raise ApiError(409, "a task is running; wait until it finishes")
    from ..rigscore.live import ScoreJob
    job = ScoreJob(app, name, runs=pick["runs"])
    try:
        job.start()
    except RuntimeError as exc:
        raise ApiError(409, clean(exc)) from None
    app._score = job
    return 200, {"ok": True, "id": job.id, "estimate": pick["estimate"], "runs": pick["runs"]}


def get_status(app, req):
    job = _job(app)
    if not job:
        return 200, {"state": "idle", "step": "", "result": None}
    view = job.view()
    if view.get("result"):
        view["result"] = decorate(app, view["result"])
    return 200, view


def post_cancel(app, req):
    job = _job(app)
    if job is None or job.state not in ("starting", "running"):
        raise ApiError(409, "no score run is going")
    job.stop()
    return 200, {"ok": True}


def get_history(app, req):
    """v2 runs in `runs`; old v1 runs stay readable in `v1_runs`. The two are never mixed."""
    return 200, {"runs": store.history(app.home, family="v2"), "v1_runs": store.history(app.home, family="v1"),
                 "other_runs": store.history(app.home, family="other"), "score_version": SCORE_VERSION, "v1_version": SCORE_VERSION_V1}


def get_one(app, req, rid):
    r = store.load_result(app.home, rid)
    if r is None:
        raise ApiError(404, "unknown run")
    return 200, decorate(app, r)


def delete_one(app, req, rid):
    if not store.delete_result(app.home, rid):
        raise ApiError(404, "unknown run")
    return 200, {"ok": True}


def get_compare(app, req):
    if not req.query.get("a") or not req.query.get("b"):
        raise ApiError(400, "choose two runs to compare (a and b)")
    a, b = store.load_result(app.home, req.query.get("a", "")), store.load_result(app.home, req.query.get("b", ""))
    if a is None or b is None:
        raise ApiError(404, "unknown run")
    why = store.comparable(a, b)
    if why:
        raise ApiError(400, why)
    return 200, {"a": a, "b": b, "differences": store.differences(a, b)}
