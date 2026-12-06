"""Turn a pick into a registry entry (ARCHITECTURE 1.13 step 4, the part that needs no download).

`build_entry` only builds a dict for `trigami.ui.store.clean_entry` and `write_registry`, which validate
it and keep the `.bak`. Nothing here writes a file; the API writes after the user confirms."""

from __future__ import annotations

from .catalog import find_engine, find_model, find_quant
from .detect import safe_name
from .fit import best_context

LOCAL_TIMEOUT = 300


class PickError(ValueError):
    pass


def _ctx(ctx: object, default: int, limit: int) -> int:
    if ctx is None:
        return min(default, limit)
    if isinstance(ctx, bool) or not isinstance(ctx, int) or not 1024 <= ctx <= 10_000_000:
        raise PickError("context must be a whole number of tokens from 1024")
    return min(ctx, limit)


def build_entry(pick: dict, catalog: dict, *, detected: dict | None = None, scan: dict | None = None) -> tuple[str, dict]:
    """pick is one of
      {source: "catalog", model, quant, engine, ctx?, name?}
      {source: "ollama", model: "qwen3:8b", ctx?, name?}      (from detect)
      {source: "lmstudio", model: "publisher/repo", ctx?, name?}
    Returns (name, entry)."""
    src = pick.get("source")
    if src == "catalog":
        m = find_model(catalog, str(pick.get("model", "")))
        if m is None:
            raise PickError("unknown model")
        q = find_quant(m, str(pick["quant"])) if pick.get("quant") else (m["quants"][0] if len(m["quants"]) == 1 else None)
        if q is None:
            raise PickError("unknown quant")
        eng = find_engine(catalog, str(pick.get("engine") or m["engines"][0]))
        if eng is None:
            raise PickError("unknown engine")
        if eng["id"] not in m["engines"]:
            raise PickError(f"{m['name']} is not set up for {eng['name']}; use {', '.join(m['engines'])}")
        reg = eng["registry"]
        default_ctx = 32768
        if scan and pick.get("ctx") is None and eng["id"] != "basalt":
            # No context asked for: the largest one that keeps the whole model in video memory on this PC.
            default_ctx = best_context(m, q, scan, kv_quant="q8_0" if eng["id"] == "llamacpp" else "f16") or 32768
        entry = {"protocol": reg["protocol"], "base_url": reg["base_url"], "engine": reg.get("engine", "auto"),
                 "tool_mode": m.get("tool_mode") or reg.get("tool_mode", "text"), "timeout": LOCAL_TIMEOUT,
                 "context_window": _ctx(pick.get("ctx"), default_ctx, m["context_max"])}
        if m.get("reasoning", "none") != "none" and reg["protocol"] == "openai":
            entry["reasoning"] = m["reasoning"]  # the registry accepts it only for the openai protocol
        dl = q.get("download", {})
        if eng["id"] == "ollama":
            tag = dl.get("tag") if dl.get("kind") == "ollama_pull" else ""
            if not tag:
                raise PickError("this pack is not published for Ollama")
            entry["model"] = tag
        else:
            entry["model"] = m["id"]
        name = safe_name(pick.get("name") or f"{m['id']}-{q['id']}".lower())
        return name, entry
    if src == "ollama":
        model = str(pick.get("model", "")).strip()
        if not model or len(model) > 200:
            raise PickError("name the Ollama model")
        if detected is not None and model not in {x["name"] for x in detected.get("ollama", {}).get("models", [])}:
            raise PickError("that model was not found in the Ollama folder")
        entry = {"protocol": "ollama", "base_url": "http://127.0.0.1:11434", "engine": "ollama", "model": model,
                 "tool_mode": "auto", "timeout": LOCAL_TIMEOUT, "context_window": _ctx(pick.get("ctx"), 16384, 10_000_000),
                 "num_ctx": _ctx(pick.get("ctx"), 16384, 10_000_000)}
        return safe_name(pick.get("name") or model.replace(":", "-").replace("/", "-")), entry
    if src == "lmstudio":
        model = str(pick.get("model", "")).strip()
        if not model or len(model) > 200:
            raise PickError("name the LM Studio model")
        if detected is not None and model not in {x["name"] for x in detected.get("lmstudio", {}).get("models", [])}:
            raise PickError("that model was not found in the LM Studio folder")
        entry = {"protocol": "openai", "base_url": "http://127.0.0.1:1234/v1", "engine": "lmstudio", "model": model,
                 "tool_mode": "text", "timeout": LOCAL_TIMEOUT, "context_window": _ctx(pick.get("ctx"), 16384, 10_000_000)}
        return safe_name(pick.get("name") or model.replace("/", "-")), entry
    raise PickError("source must be catalog, ollama or lmstudio")
