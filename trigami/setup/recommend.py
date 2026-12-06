"""Engine recommendation and starter picks (ARCHITECTURE 1.13 steps 3 and 6). Rules written down in
plain code: each engine gets reasons and, when it cannot run here, blockers. Verdict words are chosen by
these rules from the scan, never from a score."""

from __future__ import annotations

from .fit import GIB, evaluate_all, wsl_blocker


def facts(scan: dict) -> dict:
    gpus = [g for g in scan.get("gpus", [])]
    nv = [g for g in gpus if g.get("vendor") == "nvidia"]
    system = scan.get("os", {}).get("system", "")
    return {
        "system": system, "ram_gib": (scan.get("ram", {}).get("total") or 0) / GIB,
        "nvidia": len(nv), "max_cc": max([g.get("compute_cap") or 0 for g in nv], default=0),
        "apple": any(g.get("unified") for g in gpus), "gpus": len(gpus),
        "other_gpu": any(g.get("vendor") == "other" for g in gpus),
        "wsl": bool(scan.get("wsl", {}).get("available")), "scan": scan,
        "vram_gib": sum((g.get("vram_total") or 0) for g in gpus) / GIB,
    }


def _one(e: dict, f: dict) -> dict:
    eid = e["id"]
    reasons: list[str] = []
    blockers: list[str] = []
    score = 0
    if f["system"] and f["system"] not in e["platforms"]:
        blockers.append(f"Not available for {f['system'].replace('mac', 'macOS').title()}.")
    if eid == "ollama":
        score = 80
        reasons.append("The easiest start: one installer, then one command fetches a model.")
        if not f["gpus"]:
            reasons.append("Works without a graphics card, using the CPU.")
    elif eid == "lmstudio":
        score = 75
        reasons.append("A normal app window for finding and trying models, no command line.")
    elif eid == "llamacpp":
        score = 70
        reasons.append("Runs on nearly any hardware and can split a model across several GPUs and RAM.")
        if f["other_gpu"] and not f["nvidia"]:
            score += 15
            reasons.append("Supports AMD and Intel cards, which several of the easier tools handle poorly.")
        if f["nvidia"] > 1:
            reasons.append(f"You have {f['nvidia']} NVIDIA cards, and it can use them together.")
    elif eid == "strata":
        score = 40
        reasons.append("The setup in Trigami's own example file, for a model server you already run yourself.")
    elif eid == "basalt":
        need = e.get("needs", {})
        if not f["nvidia"] or f["max_cc"] < need.get("min_compute_cap", 12.0):
            blockers.append("Needs an NVIDIA RTX 50-series (Blackwell) card, and none was found.")
        if f["system"] == "windows" and not f["wsl"]:
            blockers.append(wsl_blocker(f["scan"]))
        if not blockers:
            score = 95 if f["ram_gib"] >= 48 else 60
            reasons.append(f"You have {f['nvidia']} Blackwell NVIDIA card{'s' if f['nvidia'] > 1 else ''}, which is what it is built for.")
            if f["ram_gib"] >= 48:
                reasons.append(f"{f['ram_gib']:.0f} GB of RAM is enough to hold a very large model's experts.")
            else:
                reasons.append("With less than 48 GB of RAM only the smallest packs fit.")
            if f["system"] == "windows":
                reasons.append("It runs inside the Linux layer that comes with Windows (WSL2); you will want to let that layer use most of your memory.")
    elif eid == "mlx":
        if not f["apple"]:
            blockers.append("Needs a Mac with an Apple silicon chip.")
        else:
            score = 90
            reasons.append("Made for Apple silicon, so it makes the best use of the Mac's shared memory.")
    elif eid == "vllm":
        if f["system"] != "linux":
            blockers.append("Needs Linux." + (" On Windows, use WSL2." if f["system"] == "windows" else ""))
        if f["nvidia"] < 2:
            blockers.append("Meant for two or more NVIDIA cards.")
        if not blockers:
            score = 65
            reasons.append(f"You have {f['nvidia']} NVIDIA cards on Linux, which is where it is fastest.")
    else:  # a custom engine from the user's own catalog
        score = 30
        reasons.append("From your own catalog.")
    return {"id": eid, "name": e["name"], "level": e["level"], "pros": e["pros"], "cons": e["cons"], "best_for": e["best_for"],
            "supported": not blockers, "reasons": reasons, "blockers": blockers, "score": score if not blockers else 0}


def recommend_engines(scan: dict, catalog: dict) -> dict:
    f = facts(scan)
    rows = sorted((_one(e, f) for e in catalog["engines"]), key=lambda r: (-r["score"], r["name"]))
    ok = [r for r in rows if r["supported"]]
    best = ok[0]["id"] if ok else ""
    easiest = next((r["id"] for r in ok if r["id"] in ("ollama", "lmstudio")), "")
    for r in rows:
        r["tags"] = [t for t, cond in (("Best fit for this PC", r["id"] == best), ("Easiest start", r["id"] == easiest and r["id"] != best)) if cond]
    return {"recommended": best, "easiest": easiest, "engines": rows}


def hardware_tier(scan: dict) -> str:
    f = facts(scan)
    if f["apple"]:
        return "mac"
    if not f["gpus"] or not f["vram_gib"]:
        return "cpu"
    if f["nvidia"] > 1 or f["vram_gib"] >= 22:
        return "24gb-plus"
    return "8-16gb"


TIER_TITLES = {"mac": "Mac (unified memory)", "cpu": "No graphics card", "8-16gb": "8 to 16 GB graphics card",
               "24gb-plus": "24 GB or more, or several GPUs"}


def starter_picks(catalog: dict, scan: dict, ctx: int = 32768) -> dict:
    """Three picks from what actually fits: a quick start, a balanced one and the strongest this PC can run."""
    rows = [r for r in evaluate_all(catalog, scan, ctx) if r["fit"] in ("gpu", "cpu", "offload")]
    models = {m["id"]: m for m in catalog["models"]}

    def size(r):
        return next(q["file_bytes"] for q in models[r["model"]]["quants"] if q["id"] == r["quant"])

    def pack(r, why):
        m = models[r["model"]]
        q = next(q for q in m["quants"] if q["id"] == r["quant"])
        return {"model": m["id"], "quant": q["id"], "name": m["name"], "label": q["label"], "why": why, "fit": r["fit"],
                "label_fit": r["label"], "speed": r.get("speed"), "engine": m["engines"][0], "size_bytes": q["file_bytes"]}

    picks = []
    easy = sorted((r for r in rows if r["fit"] in ("gpu", "cpu") and size(r) <= 6 * 10 ** 9), key=lambda r: -size(r))
    if not easy:
        easy = sorted((r for r in rows if r["fit"] in ("gpu", "cpu")), key=size)
    if easy:
        picks.append(("Quick start", easy[0], "Small and fast; a good first try."))
    full = sorted((r for r in rows if r["fit"] == "gpu" and models[r["model"]]["engines"][0] != "basalt"), key=lambda r: -size(r))
    if full:
        picks.append(("Balanced", full[0], "The largest ordinary model that fits entirely in video memory."))
    top = sorted(rows, key=lambda r: -size(r))
    if top:
        picks.append(("Strongest this PC can run", top[0], "The biggest model that fits at this context length."))
    seen = set()
    out = []
    for title, r, why in picks:
        key = (r["model"], r["quant"])
        if key in seen:
            continue
        seen.add(key)
        out.append({"title": title, **pack(r, why)})
    tier = hardware_tier(scan)
    return {"tier": tier, "tier_title": TIER_TITLES[tier], "picks": out}
