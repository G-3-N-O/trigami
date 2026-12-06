"""The Recommended models list (build 38a, item 3): a small data file, loaded and checked like catalog.json, and the
tier that matches this PC's video memory. Every entry is provisional. Ollama / LM Studio picks come first; entries and
tiers marked "advanced" (the Basalt packs) are listed last, for strong PCs only."""

from __future__ import annotations

import json
from importlib import resources

GIB = 2 ** 30
ENGINES = ("basalt", "ollama")
TIER_ORDER = ("8gb", "16gb", "24gb")  # the Ollama / LM Studio tiers, smallest first


class RecommendedError(Exception):
    pass


def _text(d: dict, key: str, where: str, maxlen: int = 300) -> str:
    v = d.get(key)
    if not isinstance(v, str) or not v.strip() or len(v) > maxlen or any(ord(c) < 32 for c in v):
        raise RecommendedError(f"{where}: '{key}' must be a short piece of text")
    return v


def validate(data: object) -> dict:
    if not isinstance(data, dict) or data.get("recommended_version") != 1:
        raise RecommendedError("the recommended list has the wrong version")
    tiers = data.get("tiers")
    if not isinstance(tiers, list) or not tiers:
        raise RecommendedError("the recommended list needs tiers")
    tier_ids = set()
    for t in tiers:
        tier_ids.add(_text(t, "id", "tier"))
        _text(t, "label", "tier")
        if not isinstance(t.get("min_vram_gib"), (int, float)):
            raise RecommendedError("a tier needs min_vram_gib")
        if not isinstance(t.get("advanced", False), bool):
            raise RecommendedError("a tier's 'advanced' must be true or false")
    models = data.get("models")
    if not isinstance(models, list) or not models:
        raise RecommendedError("the recommended list needs models")
    seen = set()
    for m in models:
        if not isinstance(m, dict):
            raise RecommendedError("a model entry must be an object")
        where = f"model {m.get('id')}"
        mid = _text(m, "id", where)
        if mid in seen:
            raise RecommendedError(f"{where}: duplicate id")
        seen.add(mid)
        _text(m, "name", where)
        _text(m, "why", where)
        if m.get("tier") not in tier_ids:
            raise RecommendedError(f"{where}: unknown tier")
        if m.get("engine") not in ENGINES:
            raise RecommendedError(f"{where}: engine must be one of {ENGINES}")
        if m.get("provisional") is not True:
            raise RecommendedError(f"{where}: every entry is provisional")
        if not isinstance(m.get("advanced", False), bool):
            raise RecommendedError(f"{where}: 'advanced' must be true or false")
        if m["engine"] == "basalt" and m.get("advanced") is not True:
            raise RecommendedError(f"{where}: Basalt entries are advanced")
        if m["engine"] == "ollama":
            _text(m, "ollama_pull", where)
            _text(m, "lmstudio_search", where)
            if not m["ollama_pull"].startswith("ollama pull "):
                raise RecommendedError(f"{where}: ollama_pull must be an 'ollama pull' command")
        elif m.get("pack") not in ("4bit", "3bit"):
            raise RecommendedError(f"{where}: pack must be 4bit or 3bit")
    return data


def load_recommended() -> dict:
    text = resources.files("trigami.setup").joinpath("recommended.json").read_text(encoding="utf-8")
    return validate(json.loads(text))


def tier_for_vram(vram_bytes: int | None) -> str | None:
    """'8gb' under 12 GB of video memory, '16gb' from 12 to under 20, '24gb' from 20 up; None when no card memory
    is known (a PC without a graphics card)."""
    if not vram_bytes:
        return None
    g = vram_bytes / GIB
    return "24gb" if g >= 20 else "16gb" if g >= 12 else "8gb"


def view(scan: dict, basalt_ok: bool, data: dict | None = None) -> dict:
    """The list for the screen, and which tier matches this PC. The largest single card decides (Ollama does not
    spread a model over unequal cards). Basalt entries match only when the Basalt setup fits this PC."""
    data = data or load_recommended()
    vram = max([g.get("vram_total") or 0 for g in scan.get("gpus", [])], default=0)
    tier = tier_for_vram(vram)
    rows = []
    for m in data["models"]:
        match = bool(basalt_ok) if m["engine"] == "basalt" else (tier is not None and m["tier"] == tier)
        rows.append({**m, "match": match})
    return {"note": data.get("note", ""), "tiers": data["tiers"], "pc_tier": tier, "basalt_fits": bool(basalt_ok), "models": rows}
