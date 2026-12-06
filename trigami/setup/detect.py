"""Find engines and models that are already on this computer (ARCHITECTURE 1.13 step 7), read-only.

`detect_installs` looks at folders and known install paths only: it never runs `ollama list` or `lms ls`,
never opens a port and never starts a server. The home folder, environment and `which` are injected so
the tests never read the real profile.

`probe_running` (2.0, S1) is the one exception, and only after the person agrees on screen ("Look for a
model already running on this PC?"): one short GET each to Ollama on 127.0.0.1:11434 and LM Studio on
127.0.0.1:1234 on this computer only, no proxy, no retry, never a start or a download."""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Callable

MAX_ITEMS = 300
MAX_DEPTH = 5
OLLAMA_REGISTRY_HOST = "registry.ollama.ai"


def _ollama_models_dir(home: Path, env: dict) -> Path:
    custom = env.get("OLLAMA_MODELS")
    return Path(custom) if custom else home / ".ollama" / "models"


def parse_ollama_manifest(text: str) -> dict | None:
    """size_bytes of the weights layer, and whether it carries an image projector, from a manifest."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    layers = data.get("layers") if isinstance(data, dict) else None
    if not isinstance(layers, list):
        return None
    size = 0
    vision = False
    for lay in layers:
        if not isinstance(lay, dict):
            continue
        mt = str(lay.get("mediaType", ""))
        if mt.endswith("image.model") and isinstance(lay.get("size"), int):
            size += lay["size"]
        if mt.endswith("image.projector"):
            vision = True
    return {"size_bytes": size, "vision": vision} if size else None


def list_ollama_models(models_dir: Path) -> list[dict]:
    root = models_dir / "manifests"
    out: list[dict] = []
    if not root.is_dir():
        return out
    try:
        hosts = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError:
        return out
    for host in hosts:
        for path in sorted(host.rglob("*")):
            if len(out) >= MAX_ITEMS:
                return out
            if not path.is_file():
                continue
            rel = path.relative_to(host).parts
            if len(rel) < 3 or len(rel) > 5:  # namespace/model/tag
                continue
            try:
                info = parse_ollama_manifest(path.read_text(encoding="utf-8", errors="replace")[:200_000])
            except OSError:
                continue
            if info is None:
                continue
            ns, tag, model = rel[0], rel[-1], "/".join(rel[1:-1])
            base = model if (host.name == OLLAMA_REGISTRY_HOST and ns == "library") else f"{ns}/{model}"
            if host.name != OLLAMA_REGISTRY_HOST:
                base = f"{host.name}/{base}"
            out.append({"name": f"{base}:{tag}", "size_bytes": info["size_bytes"], "vision": info["vision"]})
    return out


def list_gguf_models(roots: list[Path]) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for root in roots:
        if not root.is_dir():
            continue
        base_depth = len(root.parts)
        for dirpath, dirnames, filenames in os.walk(root):
            if len(Path(dirpath).parts) - base_depth >= MAX_DEPTH:
                dirnames[:] = []
            for fn in sorted(filenames):
                if not fn.lower().endswith(".gguf") or "mmproj" in fn.lower():
                    continue
                if len(out) >= MAX_ITEMS:
                    return out
                p = Path(dirpath) / fn
                rel = p.relative_to(root).parts
                key = str(p.resolve()) if p.exists() else str(p)
                if key in seen:
                    continue
                seen.add(key)
                try:
                    size = p.stat().st_size
                except OSError:
                    continue
                out.append({"name": "/".join(rel[:-1]) or p.stem, "file": fn, "path": str(p), "size_bytes": size})
    return out


def detect_installs(*, home: Path | None = None, env: dict | None = None, system: str | None = None,
                    which: Callable[[str], str | None] = shutil.which) -> dict:
    """{ollama: {found, path, models, models_dir}, lmstudio: {...}, llamacpp: {found, path}}.
    `found` means the program or its model folder is present; models are what is on disk."""
    home = Path(home) if home else Path.home()
    env = dict(os.environ if env is None else env)
    import platform as _p
    system = system or {"Windows": "windows", "Linux": "linux", "Darwin": "mac"}.get(_p.system(), "other")
    local = Path(env["LOCALAPPDATA"]) if env.get("LOCALAPPDATA") else home / "AppData" / "Local"

    oll_path = which("ollama") or ""
    cands = {"windows": [local / "Programs" / "Ollama" / "ollama.exe"], "mac": [Path("/Applications/Ollama.app")],
             "linux": [Path("/usr/local/bin/ollama"), Path("/usr/bin/ollama")]}.get(system, [])
    if not oll_path:
        oll_path = next((str(c) for c in cands if c.exists()), "")
    mdir = _ollama_models_dir(home, env)
    oll_models = list_ollama_models(mdir)
    ollama = {"found": bool(oll_path or oll_models), "path": oll_path, "models_dir": str(mdir),
              "models": oll_models, "server_note": "Found Ollama. Its models are listed from its folder; the server was not contacted."}

    lm_candidates = {"windows": [local / "Programs" / "LM Studio" / "LM Studio.exe"], "mac": [Path("/Applications/LM Studio.app")],
                     "linux": []}.get(system, [])
    lm_roots = [home / ".lmstudio" / "models", home / ".cache" / "lm-studio" / "models"]
    lm_models = list_gguf_models(lm_roots)
    lm_path = next((str(c) for c in lm_candidates if c.exists()), "")
    lm_found = bool(lm_path or lm_models or (home / ".lmstudio").is_dir())
    lmstudio = {"found": lm_found, "path": lm_path, "models_dir": str(next((r for r in lm_roots if r.is_dir()), lm_roots[0])),
                "models": lm_models}

    llama = which("llama-server") or which("llama-server.exe") or ""
    return {"ollama": ollama, "lmstudio": lmstudio, "llamacpp": {"found": bool(llama), "path": llama, "models": []}}


def safe_name(raw: str) -> str:
    """A registry-safe model name (letters, digits, dot, dash, underscore; up to 64)."""
    s = re.sub(r"[^A-Za-z0-9_.-]+", "-", raw).strip("-._") or "model"
    return s[:64]


# ---- 2.0 (S1): a model server that is already running on this PC ------------------------------------------------------------
OLLAMA_ADDRESS = "http://127.0.0.1:11434"
LMSTUDIO_ADDRESS = "http://127.0.0.1:1234"
PROBE_TIMEOUT_S = 1.0
MIN_CONTEXT = 16384
MAX_SHOW = 8          # Ollama models whose context size is asked for (one short POST each)
MAX_LISTED = 50


def _http_default(method: str, url: str, body: dict | None = None) -> tuple[int, object]:
    import httpx
    with httpx.Client(timeout=PROBE_TIMEOUT_S, trust_env=False) as c:  # never through a proxy: this is 127.0.0.1
        r = c.request(method, url, json=body)
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, None


def _is_embedding(name: str) -> bool:
    return "embed" in name.lower()


def _int_or_none(v: object) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None


def _ollama_ctx_max(show: object) -> int | None:
    """The trained context length from /api/show (`<arch>.context_length` in model_info)."""
    info = show.get("model_info") if isinstance(show, dict) else None
    if not isinstance(info, dict):
        return None
    for k, v in info.items():
        if isinstance(k, str) and k.endswith(".context_length"):
            return _int_or_none(v)
    return None


def _ctx_view(served: int | None, *, engine: str) -> dict:
    """suggested_ctx for the registry entry and a warning when the context is under 16k (or cannot be told)."""
    if served is None:
        return {"ctx": None, "suggested_ctx": MIN_CONTEXT,
                "warning": ("Could not tell how much context this model is served with. Trigami needs at least 16k (16,384 tokens)"
                            + ("; in LM Studio, check the model's Context Length when you load it." if engine == "lmstudio" else "."))}
    if served < MIN_CONTEXT:
        how = ("In LM Studio, load it again with a Context Length of 16384 or more." if engine == "lmstudio"
               else "Pick a model that holds more if you can.")
        return {"ctx": served, "suggested_ctx": max(1024, served),
                "warning": f"This model is served with {served:,} tokens of context; Trigami needs at least 16k (16,384). {how}"}
    return {"ctx": served, "suggested_ctx": served if engine == "lmstudio" else MIN_CONTEXT, "warning": ""}


def probe_running(http: Callable[..., tuple[int, object]] | None = None) -> dict:
    """{ollama: {running, address, models: [{name, ctx, suggested_ctx, warning}], error}, lmstudio: {...}}.
    Call only after the person agreed. Never raises; a server that is not there is `running: False`."""
    http = http or _http_default
    out: dict = {}

    # Ollama: /api/tags lists the models; /api/show tells each one's context length. Trigami sets num_ctx itself (16k by default),
    # so the limit is the model's own maximum.
    oll: dict = {"running": False, "address": OLLAMA_ADDRESS, "models": [], "error": ""}
    try:
        st, data = http("GET", OLLAMA_ADDRESS + "/api/tags")
        if st == 200 and isinstance(data, dict) and isinstance(data.get("models"), list):
            oll["running"] = True
            names = [str(m.get("name") or m.get("model") or "") for m in data["models"] if isinstance(m, dict)]
            names = [n for n in names if n and len(n) <= 200 and not _is_embedding(n)][:MAX_LISTED]
            for i, n in enumerate(names):
                cmax = None
                if i < MAX_SHOW:
                    try:
                        st2, show = http("POST", OLLAMA_ADDRESS + "/api/show", {"model": n})
                        cmax = _ollama_ctx_max(show) if st2 == 200 else None
                    except Exception:  # noqa: BLE001
                        cmax = None
                view = _ctx_view(cmax, engine="ollama")
                if cmax is not None and cmax >= MIN_CONTEXT:
                    view["ctx"] = MIN_CONTEXT  # what Trigami will ask for
                oll["models"].append({"name": n, "ctx_max": cmax, **view})
        elif st:
            oll["error"] = f"Something answered at {OLLAMA_ADDRESS}, but not like Ollama (HTTP {st})."
    except Exception:  # noqa: BLE001
        pass
    out["ollama"] = oll

    # LM Studio: /v1/models lists what can be served; its own /api/v0/models (when present) tells the loaded context length.
    lm: dict = {"running": False, "address": LMSTUDIO_ADDRESS, "models": [], "error": ""}
    try:
        st, data = http("GET", LMSTUDIO_ADDRESS + "/v1/models")
        if st == 200 and isinstance(data, dict) and isinstance(data.get("data"), list):
            lm["running"] = True
            ids = [str(m.get("id") or "") for m in data["data"] if isinstance(m, dict)]
            ids = [i for i in ids if i and len(i) <= 200 and not _is_embedding(i)][:MAX_LISTED]
            loaded: dict[str, dict] = {}
            try:
                st2, d2 = http("GET", LMSTUDIO_ADDRESS + "/api/v0/models")
                if st2 == 200 and isinstance(d2, dict) and isinstance(d2.get("data"), list):
                    loaded = {str(m.get("id")): m for m in d2["data"] if isinstance(m, dict) and m.get("id")}
            except Exception:  # noqa: BLE001
                loaded = {}
            for i in ids:
                info = loaded.get(i, {})
                served = _int_or_none(info.get("loaded_context_length")) if info.get("state") == "loaded" else None
                lm["models"].append({"name": i, "ctx_max": _int_or_none(info.get("max_context_length")),
                                     "loaded": info.get("state") == "loaded", **_ctx_view(served, engine="lmstudio")})
        elif st:
            lm["error"] = f"Something answered at {LMSTUDIO_ADDRESS}, but not like LM Studio (HTTP {st})."
    except Exception:  # noqa: BLE001
        pass
    out["lmstudio"] = lm
    return out


def served_as_detected(probe: dict) -> dict:
    """The probe in the shape `register.build_entry(detected=...)` checks names against."""
    return {k: {"models": [{"name": m["name"]} for m in (probe.get(k) or {}).get("models", []) if isinstance(m, dict)]}
            for k in ("ollama", "lmstudio")}
