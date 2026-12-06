"""The bundled catalog of engines and models (ARCHITECTURE 1.13 step 5, 1.15). Hand-written, plain-word
pros, cons and best-for lines. Sizes are bytes. No download address is invented: `source.url` is empty
unless the project's own docs name the page.

A user catalog (`catalog.custom.json` in the config home, same shape, entries only) adds entries; one that
fails the checks is skipped and reported, never half-loaded. A signed online update is phase 2."""

from __future__ import annotations

import json
from functools import lru_cache
from importlib import resources
from pathlib import Path

RULES = ("generic", "basalt_experts")
TIERS = ("cpu", "laptop", "8gb", "12gb", "16gb", "24gb", "offload", "multi-gpu")
LEVELS = ("beginner", "advanced", "expert")
PLATFORMS = ("windows", "linux", "mac")
DOWNLOAD_KINDS = ("hf_files", "ollama_pull", "lmstudio_search", "manual")
CUSTOM_NAME = "catalog.custom.json"


class CatalogError(Exception):
    pass


def _text(d: dict, key: str, where: str, *, maxlen: int = 400, required: bool = True) -> str:
    v = d.get(key, "")
    if not isinstance(v, str) or (required and not v.strip()) or len(v) > maxlen:
        raise CatalogError(f"{where}: '{key}' must be a short piece of text")
    if any(ord(c) < 32 for c in v):
        raise CatalogError(f"{where}: '{key}' has control characters")
    return v


def _bytes(d: dict, key: str, where: str, *, required: bool = True) -> int | None:
    if key not in d and not required:
        return None
    v = d.get(key)
    if isinstance(v, bool) or not isinstance(v, int) or not 0 < v < 10 ** 14:
        raise CatalogError(f"{where}: '{key}' must be a size in bytes")
    return v


def _url(d: dict, where: str) -> None:
    src = d.get("source")
    if not isinstance(src, dict):
        raise CatalogError(f"{where}: needs a 'source' with a name")
    _text(src, "name", where + ".source")
    url = src.get("url", "")
    if url and not (isinstance(url, str) and url.startswith("https://")):
        raise CatalogError(f"{where}: source url must be https")


def validate_engine(e: object) -> dict:
    where = f"engine {e.get('id') if isinstance(e, dict) else '?'}"
    if not isinstance(e, dict):
        raise CatalogError("an engine must be an object")
    _text(e, "id", where, maxlen=40)
    _text(e, "name", where, maxlen=60)
    for k in ("pros", "cons", "best_for"):
        _text(e, k, where)
    if e.get("level") not in LEVELS:
        raise CatalogError(f"{where}: level must be one of {LEVELS}")
    plats = e.get("platforms")
    if not isinstance(plats, list) or not plats or any(p not in PLATFORMS for p in plats):
        raise CatalogError(f"{where}: platforms must be a list from {PLATFORMS}")
    reg = e.get("registry")
    if not isinstance(reg, dict) or not str(reg.get("base_url", "")).startswith(("http://127.0.0.1", "http://localhost")):
        raise CatalogError(f"{where}: registry.base_url must be a local address")
    _url(e, where)
    return e


def validate_model(m: object) -> dict:
    where = f"model {m.get('id') if isinstance(m, dict) else '?'}"
    if not isinstance(m, dict):
        raise CatalogError("a model must be an object")
    _text(m, "id", where, maxlen=60)
    _text(m, "name", where, maxlen=80)
    for k in ("pros", "cons", "best_for", "license"):
        _text(m, k, where)
    _url(m, where)
    if not isinstance(m.get("moe"), bool):
        raise CatalogError(f"{where}: moe must be true or false")
    af = m.get("active_fraction")
    if isinstance(af, bool) or not isinstance(af, (int, float)) or not 0 < af <= 1:
        raise CatalogError(f"{where}: active_fraction must be above 0 and at most 1")
    cm = m.get("context_max")
    if isinstance(cm, bool) or not isinstance(cm, int) or not 1024 <= cm <= 10_000_000:
        raise CatalogError(f"{where}: context_max must be a token count")
    tiers = m.get("tiers")
    if not isinstance(tiers, list) or any(t not in TIERS for t in tiers):
        raise CatalogError(f"{where}: tiers must come from {TIERS}")
    if not isinstance(m.get("engines"), list) or not m["engines"]:
        raise CatalogError(f"{where}: engines must list at least one engine id")
    if m.get("tool_mode", "text") not in ("native", "text", "auto"):
        raise CatalogError(f"{where}: tool_mode must be native, text or auto")
    quants = m.get("quants")
    if not isinstance(quants, list) or not quants:
        raise CatalogError(f"{where}: needs at least one quant")
    seen = set()
    for q in quants:
        if not isinstance(q, dict):
            raise CatalogError(f"{where}: a quant must be an object")
        qw = f"{where} quant {q.get('id')}"
        qid = _text(q, "id", qw, maxlen=40)
        if qid in seen:
            raise CatalogError(f"{qw}: duplicate id")
        seen.add(qid)
        _text(q, "label", qw, maxlen=60)
        if q.get("rule") not in RULES:
            raise CatalogError(f"{qw}: rule must be one of {RULES}")
        _bytes(q, "file_bytes", qw)
        _bytes(q, "kv_bytes_per_token", qw)
        if q["rule"] == "basalt_experts":
            for k in ("experts_bytes", "min_vram_bytes", "headroom_bytes"):
                _bytes(q, k, qw)
        dl = q.get("download")
        if not isinstance(dl, dict) or dl.get("kind") not in DOWNLOAD_KINDS:
            raise CatalogError(f"{qw}: download.kind must be one of {DOWNLOAD_KINDS}")
        for ms in q.get("measured", []):
            if not isinstance(ms, dict) or not all(isinstance(ms.get(k), (int, float)) for k in ("tps_low", "tps_high", "gpus")):
                raise CatalogError(f"{qw}: a measured line needs gpus, tps_low and tps_high")
    return m


def validate_catalog(data: object, *, custom: bool = False) -> dict:
    if not isinstance(data, dict):
        raise CatalogError("the catalog must be an object")
    engines = [validate_engine(e) for e in data.get("engines", [])]
    models = [validate_model(m) for m in data.get("models", [])]
    ids = [e["id"] for e in engines]
    if len(set(ids)) != len(ids):
        raise CatalogError("duplicate engine id")
    mids = [m["id"] for m in models]
    if len(set(mids)) != len(mids):
        raise CatalogError("duplicate model id")
    if not custom:
        for m in models:
            for eid in m["engines"]:
                if eid not in ids:
                    raise CatalogError(f"model {m['id']}: unknown engine '{eid}'")
    return {**data, "engines": engines, "models": models}


@lru_cache(maxsize=1)
def _bundled() -> dict:
    text = resources.files("trigami.setup").joinpath("catalog.json").read_text(encoding="utf-8")
    return validate_catalog(json.loads(text))


def load_catalog(home: Path | None = None) -> dict:
    """The bundled catalog plus any valid entries of the user's custom catalog. Returns a copy with
    `custom_errors` (list of plain messages) and `custom` flags on added entries."""
    base = json.loads(json.dumps(_bundled()))
    base["custom_errors"] = []
    if home is None:
        return base
    path = Path(home) / CUSTOM_NAME
    if not path.is_file():
        return base
    try:
        extra = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(extra, dict):
            raise CatalogError("the custom catalog must be an object")
    except (OSError, ValueError, CatalogError) as exc:
        base["custom_errors"].append(f"{CUSTOM_NAME}: {exc}")
        return base
    engine_ids = {e["id"] for e in base["engines"]}
    model_ids = {m["id"] for m in base["models"]}
    for kind, validate, ids in (("engines", validate_engine, engine_ids), ("models", validate_model, model_ids)):
        for item in extra.get(kind, []) if isinstance(extra.get(kind, []), list) else []:
            try:
                item = validate(item)
                if item["id"] in ids:
                    raise CatalogError(f"'{item['id']}' is already in the bundled catalog")
            except CatalogError as exc:
                base["custom_errors"].append(f"{CUSTOM_NAME}: {exc}")
                continue
            item["custom"] = True
            ids.add(item["id"])
            base[kind].append(item)
    return base


def find_model(cat: dict, model_id: str) -> dict | None:
    return next((m for m in cat["models"] if m["id"] == model_id), None)


def find_quant(model: dict, quant_id: str) -> dict | None:
    return next((q for q in model["quants"] if q["id"] == quant_id), None)


def find_engine(cat: dict, engine_id: str) -> dict | None:
    return next((e for e in cat["engines"] if e["id"] == engine_id), None)
