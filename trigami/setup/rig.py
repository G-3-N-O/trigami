"""The "My rig" picture's text (ARCHITECTURE 1.15) and the "what would be downloaded" plan (1.13 step 4,
phase 1: nothing is downloaded; the user does it and then registers the model)."""

from __future__ import annotations

from urllib.parse import urlsplit

from ..tuning import is_local_host
from .catalog import find_engine, find_model, find_quant
from .fit import best_context

ENGINE_NAMES = {"ollama": "Ollama", "lmstudio": "LM Studio", "llamacpp": "llama.cpp", "vllm": "vLLM", "none": "", "auto": ""}
PORT_GUESS = {11434: "Ollama", 1234: "LM Studio", 8090: "Basalt", 8080: "llama.cpp", 8000: "vLLM"}


def _ctx_text(n: int | None) -> str:
    if not n:
        return ""
    return f"{round(n / 1024)}k context" if n >= 1024 else f"{n} context"


def guess_engine(entry) -> dict:
    """What the registry entry says about the engine, in plain words. `known` is false for a guess."""
    if getattr(entry, "pair", ""):
        return {"id": "remote", "name": "Another computer", "known": True}
    if entry.protocol == "anthropic" or entry.hosted:
        return {"id": "cloud", "name": "Online service", "known": True}
    name = "Ollama" if entry.protocol == "ollama" else ENGINE_NAMES.get(entry.engine, "")
    if name:
        return {"id": "ollama" if entry.protocol == "ollama" else entry.engine, "name": name, "known": True}
    host = urlsplit(entry.base_url).hostname or ""
    if host not in ("127.0.0.1", "localhost", "::1"):
        return {"id": "network", "name": "A server on your network" if is_local_host(entry.base_url) else "An online service",
                "known": False}
    port = urlsplit(entry.base_url).port
    if port in PORT_GUESS:
        return {"id": "guess", "name": PORT_GUESS[port], "known": False}
    return {"id": "unknown", "name": "A local server", "known": False}


def rig_view(*, entry, version: str, build: str, product: str, profile: str, braveheart: bool, labels: dict) -> dict:
    """The three parts of the picture. `entry` is the chosen ModelEntry or None (no model set up yet)."""
    harness_label = f"{product} {version}, {'Braveheart' if braveheart else profile} profile"
    out = {"labels": labels, "configured": entry is not None,
           "harness": {"name": product, "version": version, "build": build, "profile": profile, "label": harness_label}}
    if entry is None:
        out["model"] = {"name": "", "label": "No model chosen yet"}
        out["engine"] = {"id": "", "name": "", "label": "No engine yet", "known": False}
        return out
    eng = guess_engine(entry)
    ctx = _ctx_text(entry.context_window)
    out["model"] = {"name": entry.name, "model": entry.model, "context_window": entry.context_window,
                    "label": ", ".join(x for x in (entry.model if entry.model != entry.name else entry.name, ctx) if x)}
    out["engine"] = {**eng, "label": eng["name"] + ("" if eng["known"] else " (a guess from the address)")}
    return out


# ---- download guide ----------------------------------------------------------------------------
ENGINE_INSTALL = {
    "ollama": "Install Ollama from Ollama's own website. It starts in the background after it installs.",
    "lmstudio": "Install LM Studio from its vendor's website, open it once, then use its Developer tab to start the local server.",
    "llamacpp": "Get llama-server from the llama.cpp project's releases (pick the build for your hardware).",
    "basalt": "Follow the Basalt instructions on its model page. It listens on port 8090 in Trigami's example settings.",
    "mlx": "Install MLX's server package with pip, following Apple's MLX project page.",
    "vllm": "Install vLLM on Linux following the vLLM project's guide.",
}


def download_plan(catalog: dict, scan: dict, pick: dict) -> dict:
    """Exactly what the user would download, from where, how big, under what license, and the steps to do
    it themselves. Nothing here fetches anything."""
    m = find_model(catalog, str(pick.get("model", "")))
    if m is None:
        raise KeyError("unknown model")
    q = find_quant(m, str(pick["quant"])) if pick.get("quant") else (m["quants"][0] if len(m["quants"]) == 1 else None)
    if q is None:
        raise KeyError("unknown quant")
    eng = find_engine(catalog, str(pick.get("engine") or m["engines"][0])) or find_engine(catalog, m["engines"][0])
    dl = q.get("download", {})
    size = q["file_bytes"]
    drives = [{"drive": d["drive"], "free": d["free"], "kind": d["kind"], "enough": d["free"] >= size * 1.05}
              for d in scan.get("disks", [])]
    drives.sort(key=lambda d: (not d["enough"], d["kind"] != "ssd", -d["free"]))
    best = next((d for d in drives if d["enough"]), None)
    folder = (best["drive"] + "\\Models\\" + m["id"]) if best and best["drive"].endswith(":") else f"~/models/{m['id']}"
    steps: list[str] = []
    commands: list[str] = []
    src = m["source"]
    if eng:
        steps.append(f"Engine ({eng['name']}): {ENGINE_INSTALL.get(eng['id'], 'Install it following its own page.')}")
    if dl.get("kind") == "ollama_pull" and eng and eng["id"] == "ollama":
        commands.append(f"ollama pull {dl['tag']}")
        steps.append(f"Open a terminal and run the command below. Ollama downloads about {size / 1e9:.0f} GB and keeps the model in its own folder.")
    elif dl.get("kind") == "hf_files":
        link = f" Open {src['url']} and" if src.get("url") else ""
        steps.append(f"{link} download the files for the {q['label']} pack into {folder}. Check the license on the page first.".strip())
        steps.append("Keep every file of the pack together in that one folder.")
        steps.append("Start the engine with that folder, as its instructions say. Then come back and choose Register this model.")
    elif eng and eng["id"] == "lmstudio":
        steps.append(f"In LM Studio, search for \"{m['name']}\" and download the {q['label']} file (about {size / 1e9:.0f} GB).")
    elif eng and eng["id"] == "llamacpp":
        steps.append(f"Download the {q['label']} .gguf file for {m['name']} from the publisher's page into {folder}.")
        ctx = pick.get("ctx") or best_context(m, q, scan, kv_quant="q8_0") or 32768
        # --jinja uses the model's own chat template (tool calls need it); -ngl 99 puts every layer on the GPU;
        # a q8_0 cache with flash attention halves the memory the context needs. The context is the largest that
        # keeps the whole model in video memory, because spilling into RAM was 5 times slower in testing.
        commands.append(f'llama-server -m "{folder}/<file>.gguf" -c {ctx} -ngl 99 --jinja -fa on '
                        f'--cache-type-k q8_0 --cache-type-v q8_0 --port 8080')
        if not pick.get("ctx"):
            steps.append(f"The command uses a context of {ctx // 1024}K tokens, the most that fits in this PC's video memory with "
                         "the model. A bigger one makes it slower once the model no longer fits.")
    else:
        steps.append(f"Download {m['name']} ({q['label']}) from the publisher's page.")
    steps.append("Nothing is downloaded or started by Trigami. When it is on your computer and the engine is running, choose Register this model.")
    return {
        "model": m["name"], "quant": q["label"], "engine": eng["name"] if eng else "", "engine_id": eng["id"] if eng else "",
        "source": {"name": src["name"], "url": src.get("url", "")}, "size_bytes": size, "size_estimate": bool(q.get("size_estimate")),
        "license": m["license"], "drives": drives, "suggested_folder": folder, "steps": steps, "commands": commands,
        "enough_space": best is not None or not drives,
        "warnings": [] if best is not None or not drives else [f"No drive has {size / 1e9:.0f} GB free; free up space first."],
    }
