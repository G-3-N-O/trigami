"""Fit calculator (ARCHITECTURE 1.13 step 2). Pure functions of (catalog entry, hardware scan, context length):
no network, no files. The GUI, the terminal view and the tests all call `evaluate`; nothing is computed in
JavaScript, so the answers cannot drift.

Result classes, best first:
  gpu          fits fully in GPU memory
  offload      GPU + RAM offload (some of the model, or its experts, lives in system RAM)
  cpu          no usable GPU; runs from system RAM
  ssd          streams from an SSD (a mixture model that does not fit in memory; slow)
  none         won't fit
  unsupported  the hardware or platform cannot run this engine at all

Speed bands are estimates from memory bandwidth, labeled as such. A catalog line marked "measured" that
matches this PC (same GPU model, enough cards, similar RAM) replaces the estimate and says it was measured."""

from __future__ import annotations

GIB = 2 ** 30
GB = 10 ** 9

CLASS_LABELS = {
    "gpu": "Fits fully in GPU", "offload": "GPU + RAM offload", "cpu": "Runs on the CPU (in RAM)",
    "ssd": "Streams from SSD (slow)", "none": "Won't fit", "unsupported": "Not supported here",
}
CLASS_RANK = {"gpu": 0, "offload": 1, "cpu": 1, "ssd": 2, "none": 3, "unsupported": 4}

GPU_RESERVE = int(0.6 * GIB)      # per card: desktop, driver, display
GPU_OVERHEAD = int(1.0 * GIB)     # compute buffers, once
GPU_COMPUTE = int(0.75 * GIB)     # what a model that sits wholly in video memory really needs on top of weights and cache
                                  # (measured 2026-11-03: llama.cpp b12069, Devstral 24B Q4_K_M, about 0.7 GB)
OS_RAM_MIN = 6 * GIB              # RAM the operating system and other programs keep
OS_RAM_FRACTION = 0.12
KV_FACTORS = {"f16": 1.0, "q8_0": 0.53, "q4_0": 0.28}
EFFICIENCY = 0.5                  # share of the memory bandwidth a real engine reaches
DEFAULT_RAM_BW = 50 * GB          # a dual-channel desktop; the real figure is not scanned
DEFAULT_GPU_BW = 300 * GB
SSD_BW = 2.5 * GB
HDD_BW = 0.12 * GB

# Memory bandwidth in GB/s, matched on the card name. Rounded published figures; unlisted cards use a default.
GPU_BANDWIDTH = (
    ("5090", 1792), ("5080", 960), ("5070 ti", 896), ("5070", 672), ("5060 ti", 448), ("5060", 448),
    ("4090", 1008), ("4080", 717), ("4070 ti", 504), ("4070", 504), ("4060 ti", 288), ("4060", 272),
    ("3090", 936), ("3080", 760), ("3070", 448), ("3060", 360), ("rx 7900 xtx", 960), ("rx 7900 xt", 800),
    ("rx 7800", 624), ("rx 7600", 288), ("m4 max", 546), ("m3 max", 400), ("m2 max", 400), ("m1 max", 400),
    ("m4 pro", 273), ("m3 pro", 150), ("m2 pro", 200), ("m1 pro", 200), ("m4", 120), ("m3", 100), ("m2", 100), ("m1", 68),
)


def gpu_bandwidth(name: str) -> float:
    n = name.lower()
    for key, gbs in GPU_BANDWIDTH:
        if key in n:
            return gbs * GB
    return DEFAULT_GPU_BW


def _gpus(scan: dict) -> list[dict]:
    return [g for g in scan.get("gpus", []) if g.get("vram_total")]


def _usable_vram(gpus: list[dict]) -> int:
    return sum(max(0, g["vram_total"] - (0 if g.get("unified") else GPU_RESERVE)) for g in gpus)


def _band(tps: float) -> dict:
    lo, hi = tps * 0.6, tps * 1.4
    if hi < 1:
        text = "under 1 token per second"
    else:
        def r(x):
            return int(round(x)) if x >= 10 else round(x, 1)
        text = f"about {max(r(lo), 0.5) if lo < 1 else r(lo)}-{r(hi)} tokens per second"
    return {"low": round(lo, 2), "high": round(hi, 2), "kind": "estimate", "text": text + " (estimate)"}


def _measured(quant: dict, scan: dict) -> dict | None:
    """A measured line from the catalog that fits this PC: same card model, at least that many cards,
    RAM within a quarter of the measured machine's."""
    best = None
    names = [g["name"].lower() for g in _gpus(scan)]
    ram = scan.get("ram", {}).get("total") or 0
    for ms in quant.get("measured", []):
        match = (ms.get("gpu_match") or "").lower()
        count = sum(1 for n in names if match and match in n)
        want_ram = ms.get("ram_gib", 64) * GIB
        if count < ms["gpus"] or count == 0:
            continue
        if want_ram and abs(ram - want_ram) > 0.25 * want_ram:
            continue
        if best is None or ms["gpus"] > best["gpus"]:
            best = ms
    if not best:
        return None
    return {"low": best["tps_low"], "high": best["tps_high"], "kind": "measured",
            "text": f"{best['tps_low']}-{best['tps_high']} tokens per second (measured on a similar PC)",
            "source": best.get("rig", "")}


def wsl_blocker(scan: dict) -> str:
    """Why a WSL2-bound engine cannot run on this Windows PC, in plain words."""
    if scan.get("wsl", {}).get("installed"):
        return "On Windows it runs inside WSL2, which has no Linux distribution yet (run wsl --install to add one)."
    return "On Windows it runs inside WSL2, which was not found."


def _result(cls: str, reason: str, **extra) -> dict:
    return {"fit": cls, "label": CLASS_LABELS[cls], "reason": reason, "speed": None, "warnings": [], **extra}


def _fmt(n: float) -> str:
    return f"{n / GIB:.0f} GB" if n >= 10 * GIB else f"{n / GIB:.1f} GB"


def _est_speed(active: float, vram_share: float, gpu_bw: float, ram_bw: float) -> float:
    """Tokens per second when `vram_share` of each token's reads come from GPU memory and the rest from RAM."""
    t = active * vram_share / gpu_bw + active * (1 - vram_share) / ram_bw
    return EFFICIENCY / t if t > 0 else 0.0


def evaluate(model: dict, quant: dict, scan: dict, ctx: int = 32768, *, kv_quant: str = "f16",
             native_windows: bool = False, _suggest: bool = True) -> dict:
    """Classify one quant of one model on this scan at this context length. `native_windows=True` (the one-click
    Basalt setup) judges Basalt as a native Windows program: no WSL2 requirement, no WSL memory cap or warning."""
    ctx = int(max(1024, min(ctx, model["context_max"])))
    kvf = KV_FACTORS.get(kv_quant, 1.0)
    gpus = _gpus(scan)
    usable = _usable_vram(gpus)
    ram_total = scan.get("ram", {}).get("total") or 0
    disks = scan.get("disks", [])
    ssd_free = max([d["free"] for d in disks if d.get("kind") == "ssd"], default=0)
    has_ssd = any(d.get("kind") == "ssd" for d in disks)
    best_bw = max((gpu_bandwidth(g["name"]) for g in gpus), default=DEFAULT_GPU_BW)
    unified = bool(gpus) and all(g.get("unified") for g in gpus)
    active = quant["file_bytes"] * model["active_fraction"]
    out: dict
    if quant["rule"] == "basalt_experts":
        out = _basalt(model, quant, scan, ctx, kvf, gpus, usable, ram_total, best_bw, active, native_windows)
    else:
        kv = int(quant["kv_bytes_per_token"] * ctx * kvf)
        need = quant["file_bytes"] + kv + GPU_OVERHEAD
        os_keep = max(OS_RAM_MIN, OS_RAM_FRACTION * ram_total)
        ram_budget = max(0, ram_total - os_keep)
        detail = {"need_bytes": need, "weights_bytes": quant["file_bytes"], "kv_bytes": kv,
                  "vram_bytes": usable, "ram_budget_bytes": int(ram_budget)}
        if unified:
            if need <= usable:
                out = _result("gpu", f"Needs about {_fmt(need)}; this Mac can give the GPU about {_fmt(usable)}.", **detail)
                out["speed"] = _band(_est_speed(active, 1.0, best_bw, DEFAULT_RAM_BW))
            else:
                out = _result("none", f"Needs about {_fmt(need)}; this Mac can give the GPU about {_fmt(usable)}.", **detail)
        elif not gpus:
            if need <= ram_budget:
                out = _result("cpu", f"No graphics card found. It needs about {_fmt(need)} of the {_fmt(ram_budget)} of RAM free for it.", **detail)
                out["speed"] = _band(_est_speed(active, 0.0, best_bw, DEFAULT_RAM_BW))
            else:
                out = _stream_or_none(model, quant, need, ram_budget, 0, ssd_free, has_ssd, disks, active, detail)
        elif need - GPU_OVERHEAD + GPU_COMPUTE <= usable:
            out = _result("gpu", f"Needs about {_fmt(need)} of the {_fmt(usable)} of video memory.", **detail)
            out["speed"] = _band(_est_speed(active, 1.0, best_bw, DEFAULT_RAM_BW))
        elif need - usable <= ram_budget:
            share = usable / need
            out = _result("offload", f"Needs about {_fmt(need)}: {_fmt(usable)} in video memory and {_fmt(need - usable)} in RAM.", **detail)
            out["speed"] = _band(_est_speed(active, share, best_bw, DEFAULT_RAM_BW))
        else:
            out = _stream_or_none(model, quant, need, ram_budget, usable, ssd_free, has_ssd, disks, active, detail)
    m = _measured(quant, scan)
    if m and out["fit"] in ("gpu", "offload"):
        out["speed"] = m
    if not native_windows and scan.get("os", {}).get("system") == "windows" and model["engines"][:1] == ["basalt"] and not scan.get("wsl", {}).get("available") and out["fit"] != "unsupported":
        out["warnings"].append("Basalt on Windows runs inside WSL2, which was not found.")
    out["ctx"] = ctx
    out["kv_quant"] = kv_quant if kv_quant in KV_FACTORS else "f16"
    if _suggest and out["fit"] == "offload" and quant["rule"] != "basalt_experts":
        # Part of the model would sit in system RAM, which can be several times slower (a 24B model that spilled at
        # 24K ran at 5.6 tokens per second and at 27.5 when a smaller context kept it all in video memory).
        fit_ctx = best_context(model, quant, scan, kv_quant=kv_quant)
        if fit_ctx and fit_ctx < ctx:
            out["suggest_ctx"] = fit_ctx
            out["warnings"].append(f"With a context of {fit_ctx // 1024}K or less it fits entirely in video memory, "
                                   "which is usually much faster than spilling into RAM.")
    if _suggest and out["fit"] in ("gpu", "offload") and quant["rule"] != "basalt_experts" and not unified:
        # A model that nearly fills the card leaves little room for context (a 24B model at Q4, 14.3 GB, leaves about
        # 12K tokens on a 16 GB card, and 12K is too small for most multi-file coding tasks).
        top = best_context(model, quant, scan, kv_quant=kv_quant)
        if top and top < SMALL_CONTEXT:
            out["small_context"] = top
            out["warnings"].append(f"On this card only about {top // 1024}K tokens of context fit in video memory. "
                                   "That is enough for short tasks but too small for larger coding work; "
                                   "a smaller model leaves more room.")
    return out


SMALL_CONTEXT = 16384  # below this a coding agent runs out of room on anything but a short task


# Context sizes tried, largest first. Below 8K the system prompt and tool list leave too little room to work.
CONTEXT_STEPS = (131072, 98304, 65536, 49152, 32768, 24576, 16384, 12288, 8192)


def best_context(model: dict, quant: dict, scan: dict, *, kv_quant: str = "f16", limit: int = 32768) -> int | None:
    """The largest context (at most `limit`) at which this quant fits entirely in video memory, or None when even the
    smallest useful one does not. Whole-model-in-VRAM is the default because a model that spills into RAM is far
    slower. The same arithmetic as `evaluate`, so the answer cannot disagree with the table."""
    for ctx in CONTEXT_STEPS:
        if ctx > limit or ctx > model["context_max"]:
            continue
        if evaluate(model, quant, scan, ctx, kv_quant=kv_quant, _suggest=False)["fit"] == "gpu":
            return ctx
    return None


def _stream_or_none(model, quant, need, ram_budget, vram, ssd_free, has_ssd, disks, active, detail) -> dict:
    file = quant["file_bytes"]
    if model["moe"] and has_ssd and file <= ssd_free:
        resident = min(1.0, (vram + ram_budget) / need)
        t = active * (1 - resident) / SSD_BW + active * resident / DEFAULT_RAM_BW
        r = _result("ssd", f"Needs about {_fmt(need)} but only {_fmt(vram + ram_budget)} fits in memory, so the rest is read from the SSD as it works.", **detail)
        r["speed"] = _band(EFFICIENCY / t if t else 0.0)
        return r
    why = f"Needs about {_fmt(need)}, and this PC can hold about {_fmt(vram + ram_budget)} (video memory plus spare RAM)."
    if model["moe"] and not has_ssd:
        why += " Streaming from disk needs an SSD, and none was found."
    return _result("none", why, **detail)


def _basalt(model, quant, scan, ctx, kvf, gpus, usable, ram_total, best_bw, active, native_windows=False) -> dict:
    wsl = scan.get("wsl", {})
    windows = scan.get("os", {}).get("system") == "windows" and not native_windows
    kv_extra = int(quant["kv_bytes_per_token"] * max(0, ctx - quant.get("kv_free_tokens", 32768)) * kvf)
    need_vram = quant["min_vram_bytes"] + kv_extra
    headroom = quant["headroom_bytes"]
    experts = quant["experts_bytes"]
    avail = max(0, ram_total - headroom)
    warnings: list[str] = []
    capped = False
    if windows and wsl.get("available") and wsl.get("memory_cap_bytes"):
        if wsl.get("cap_source") == "wslconfig":
            if wsl["memory_cap_bytes"] < avail:
                avail, capped = wsl["memory_cap_bytes"], True
        else:
            warnings.append("WSL2 gives Linux only half of your RAM unless you set memory=NNGB in your .wslconfig file. Set it before you start Basalt.")
    detail = {"need_bytes": experts + headroom, "weights_bytes": quant["file_bytes"], "kv_bytes": kv_extra,
              "vram_bytes": usable, "ram_budget_bytes": int(avail), "experts_bytes": experts}
    blockers = []
    if not any(g.get("vendor") == "nvidia" and (g.get("compute_cap") or 0) >= 12.0 for g in gpus):
        blockers.append("Needs an NVIDIA RTX 50-series (Blackwell) card, and none was found.")
    if windows and not wsl.get("available"):
        blockers.append(wsl_blocker(scan))
    if blockers:
        r = _result("unsupported", " ".join(blockers), **detail)
        r["warnings"] = warnings
        return r
    if usable < need_vram:
        r = _result("none", f"Needs about {_fmt(need_vram)} of video memory at this context length; this PC has {_fmt(usable)}.", **detail)
    elif experts > avail:
        cap_note = " (your .wslconfig limits WSL2 memory)" if capped else ""
        r = _result("none", f"The pack's experts are about {_fmt(experts)} and Basalt wants {_fmt(headroom)} of RAM headroom on top, "
                            f"more than the {_fmt(ram_total)} this PC has{cap_note}.", **detail)
    else:
        r = _result("offload", f"Experts take about {_fmt(experts)} of RAM (plus {_fmt(headroom)} headroom); the rest runs on the GPU{'s' if len(gpus) > 1 else ''}.", **detail)
        vram_share = min(0.9, max(0.1, usable / (usable + experts)))
        r["speed"] = _band(_est_speed(active, vram_share, best_bw, DEFAULT_RAM_BW))
    r["warnings"] = warnings
    return r


def evaluate_all(catalog: dict, scan: dict, ctx: int = 32768, *, kv_quant: str = "f16") -> list[dict]:
    """Every model and quant, with its result, sorted by the fit class and then by catalog order."""
    rows = []
    for mi, m in enumerate(catalog["models"]):
        for qi, q in enumerate(m["quants"]):
            res = evaluate(m, q, scan, ctx, kv_quant=kv_quant)
            rows.append({"model": m["id"], "quant": q["id"], **res, "_order": (CLASS_RANK[res["fit"]], mi, qi)})
    rows.sort(key=lambda r: r["_order"])
    for r in rows:
        r.pop("_order")
    return rows
