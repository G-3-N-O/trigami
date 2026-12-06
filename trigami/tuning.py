"""Local-model tuning (M2.5a): context probe, window math, calibration cache.

Runs ONLY just before a run's first model call (never at registry load,
--version or --list-models) and never for hosted APIs. Everything here is
advisory: it picks a window, a token reserve, a tool mode and whether to
constrain output. It cannot change any policy verdict, and it never executes a
tool.

Probe URLs are built from the ORIGIN of the registry base_url (scheme + host +
port) plus fixed paths. Nothing a server returns is ever used as a URL. Every
probe failure falls back to the registry values and never fails the run.

Docs the probes follow (checked 2026-10-26):
  Ollama     https://github.com/ollama/ollama/blob/main/docs/api.md
             POST /api/show -> details.quantization_level, model_info["<arch>.context_length"],
             parameters ("name value" lines); GET /api/tags -> models[].digest
  llama.cpp  https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md
             GET /props -> default_generation_settings.n_ctx, model_path, total_slots
  LM Studio  https://lmstudio.ai/docs/developer/rest/endpoints
             GET /api/v0/models/{id} -> max_context_length, quantization, state
  vLLM       https://docs.vllm.ai/en/latest/features/structured_outputs.html
             (structured output via response_format json_schema); GET /v1/models
Not verified against live servers: see the M2.5a report.
"""

from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from . import brand
from .fsutil import read_json, write_atomic
from .registry import DEFAULT_OLLAMA_NUM_CTX

PROBE_TIMEOUT = 5.0
MAX_PROBE_BYTES = 2_000_000
_GGUF_QUANT = re.compile(r"(?<![A-Za-z0-9])((?:IQ|Q)\d[A-Za-z0-9_]*?)(?=\.gguf|[-.]|$)", re.IGNORECASE)
MIN_WINDOW, MAX_WINDOW = 256, 100_000_000
WARN_AT = 0.9  # warn when the estimated prompt passes this fraction of the input budget
SCHEMA_ENGINES = ("ollama", "llamacpp", "vllm", "lmstudio")

# Hosted APIs: never probed, never calibrated (they bill per call and have fixed windows).
HOSTED_SUFFIXES = (
    "openai.com", "anthropic.com", "openrouter.ai", "groq.com", "together.xyz", "together.ai",
    "mistral.ai", "deepseek.com", "googleapis.com", "x.ai", "fireworks.ai", "cohere.com",
    "cohere.ai", "perplexity.ai", "cerebras.ai", "azure.com", "huggingface.cloud",
)


def origin_of(base_url: str) -> str:
    parts = urlsplit(base_url)
    return f"{parts.scheme}://{parts.netloc}"


def is_hosted(entry) -> bool:
    """A hosted API: the anthropic protocol, a known hosted host, or hosted = true."""
    if entry.hosted or entry.protocol in ("anthropic", "claude-cli", "codex-cli", "chatgpt"):
        return True
    host = (urlsplit(entry.base_url).hostname or "").lower()
    return any(host == s or host.endswith("." + s) for s in HOSTED_SUFFIXES)


def is_local_host(base_url: str) -> bool:
    """Loopback, private (RFC 1918, link-local, unique-local), .local/.lan/.internal names,
    or a bare single-label host name (a LAN machine). Anything else is a public host."""
    host = (urlsplit(base_url).hostname or "").lower().rstrip(".")
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host == "localhost" or "." not in host or host.endswith(
            (".localhost", ".local", ".lan", ".internal", ".home.arpa"))
    return ip.is_loopback or ip.is_private or ip.is_link_local


def may_probe(entry) -> bool:
    """Probe a server only when it is not a hosted API and either runs on this machine or
    network, or the registry entry says `probe = true` in so many words. A public host
    that merely is not on the denylist is never probed by default."""
    if is_hosted(entry) or not entry.probe or entry.engine == "none":
        return False
    return is_local_host(entry.base_url) or entry.probe_explicit


def fmt_tokens(n: int | None) -> str:
    if not n:
        return "unknown"
    return f"{round(n / 1024)}k" if n >= 1024 else str(n)


def _window(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and MIN_WINDOW <= value <= MAX_WINDOW:
        return value
    return None


def _text(value: object, limit: int = 200) -> str:
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", "", value)[:limit] if isinstance(value, str) else ""


# ---- probes -------------------------------------------------------------------

@dataclass
class ProbeResult:
    engine: str = "unknown"  # ollama | llamacpp | lmstudio | vllm | unknown
    model_max: int | None = None  # the most the model supports (Ollama, LM Studio)
    window: int | None = None  # the window the server is actually serving, when it says
    identity: str = ""  # quant identity: digest+quant (Ollama), model path (llama.cpp), served id
    notes: list[str] = field(default_factory=list)
    quant: str = ""  # weight quantization the server reported, e.g. Q4_K_M ("" when not reported)
    kv_cache: str = ""  # KV cache type the server reported, e.g. q8_0 ("" when not reported)
    strict_roles: bool = False  # the model's chat template refuses messages that do not alternate user/assistant
    vision: bool | None = None  # build 46: the server says the model reads images (True), does not (False), or is silent (None)


def _request(client: httpx.Client, method: str, url: str, headers: dict, body: dict | None = None) -> dict | None:
    """One probe request. The body is read as a stream and abandoned once it passes
    MAX_PROBE_BYTES, so a hostile or broken server cannot make us buffer a huge reply."""
    try:
        kwargs = {"headers": headers}
        if body is not None:
            kwargs["json"] = body
        with client.stream(method, url, **kwargs) as r:
            if r.status_code != 200:
                return None
            chunks, size = [], 0
            for chunk in r.iter_bytes():
                size += len(chunk)
                if size > MAX_PROBE_BYTES:
                    return None
                chunks.append(chunk)
        data = json.loads(b"".join(chunks))
    except (httpx.HTTPError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _get(client: httpx.Client, url: str, headers: dict) -> dict | None:
    return _request(client, "GET", url, headers)


def _post(client: httpx.Client, url: str, body: dict, headers: dict) -> dict | None:
    return _request(client, "POST", url, headers, body)


def probe_ollama(client, origin: str, entry, headers: dict) -> ProbeResult | None:
    show = _post(client, f"{origin}/api/show", {"model": entry.model}, headers)
    if show is None:
        return None
    res = ProbeResult(engine="ollama")
    info = show.get("model_info") if isinstance(show.get("model_info"), dict) else {}
    arch = info.get("general.architecture")
    res.model_max = _window(info.get(f"{arch}.context_length")) if isinstance(arch, str) else None
    if res.model_max is None:
        for k, v in info.items():
            if isinstance(k, str) and k.endswith(".context_length") and _window(v):
                res.model_max = _window(v)
                break
    params = show.get("parameters")
    if isinstance(params, str):
        m = re.search(r"^\s*num_ctx\s+(\d+)\s*$", params, re.MULTILINE)
        if m and _window(int(m.group(1))):
            res.notes.append(f"the model's Modelfile sets num_ctx {m.group(1)} (the harness sends its own)")
    details = show.get("details") if isinstance(show.get("details"), dict) else {}
    quant = _text(details.get("quantization_level"), 40)
    digest = ""
    tags = _get(client, f"{origin}/api/tags", headers)
    if tags and isinstance(tags.get("models"), list):
        wanted = {entry.model, entry.model + ":latest"}
        for m in tags["models"]:
            if isinstance(m, dict) and (str(m.get("name")) in wanted or str(m.get("model")) in wanted):
                digest = _text(m.get("digest"), 80)
                break
    res.identity = f"{digest}|{quant}" if (digest or quant) else ""
    res.quant = quant
    caps = show.get("capabilities")  # /api/show: ["completion", "vision", "tools", ...]
    if isinstance(caps, list):
        res.vision = "vision" in caps
    return res


def _served_vision(client, origin: str, headers: dict, alias: object) -> bool | None:
    """Does the server say the model reads images, other than through llama.cpp's /props `modalities`? True or False only when it SAYS so:
    * `/v1/models`: the served model's `architecture.input_modalities` (a list; "image" in it means yes), the model whose id is the
      server's `model_alias`, or the only model listed. Basalt reports this.
    * `/health` of a Basalt server (`"service": "basalt"`): a boolean `images`.
    Silence gives None, which is never cached and never guessed."""
    models = _get(client, f"{origin}/v1/models", headers)
    rows = models.get("data") if isinstance(models, dict) else None
    if isinstance(rows, list):
        dicts = [r for r in rows if isinstance(r, dict)]
        pick = [r for r in dicts if alias and r.get("id") == alias] or (dicts if len(dicts) == 1 else [])
        arch = pick[0].get("architecture") if pick else None
        mods = arch.get("input_modalities") if isinstance(arch, dict) else None
        if isinstance(mods, list):
            return "image" in [m for m in mods if isinstance(m, str)]
    health = _get(client, f"{origin}/health", headers)
    if isinstance(health, dict) and health.get("service") == "basalt" and isinstance(health.get("images"), bool):
        return health["images"]
    return None


def probe_llamacpp(client, origin: str, headers: dict) -> ProbeResult | None:
    props = _get(client, f"{origin}/props", headers)
    gen = props.get("default_generation_settings") if props else None
    if not isinstance(gen, dict):
        return None
    res = ProbeResult(engine="llamacpp", window=_window(gen.get("n_ctx")),
                      identity=_text(props.get("model_path"), 300))
    m = _GGUF_QUANT.search(res.identity)
    res.quant = m.group(1).upper() if m else ""
    # The KV cache type is read only if the server states it (not every build does).
    params = gen.get("params") if isinstance(gen.get("params"), dict) else {}
    for src in (props, gen, params):
        k = src.get("cache_type_k")
        if isinstance(k, str) and k:
            res.kv_cache = _text(k, 20)
            break
    mods = props.get("modalities")  # newer llama-server builds: {"vision": true, "audio": false}
    if isinstance(mods, dict) and isinstance(mods.get("vision"), bool):
        res.vision = mods["vision"]
    if res.vision is None:   # build 52: Basalt's /props has no modalities; it says so in /v1/models and /health (see _served_vision)
        res.vision = _served_vision(client, origin, headers, props.get("model_alias"))
    template = props.get("chat_template")
    if isinstance(template, str) and re.search(r"(?i)must alternate|alternate user", template):
        res.strict_roles = True  # Mistral and Devstral style: Trigami orders its messages to suit (providers/roles.py)
        res.notes.append("the model's chat template needs strictly alternating user and assistant messages")
    slots = props.get("total_slots")
    if isinstance(slots, int) and slots > 1:
        res.notes.append(f"the server runs {slots} slots; n_ctx may be per slot")
    return res


def probe_lmstudio_v1(client, origin: str, entry, headers: dict) -> ProbeResult | None:
    """GET /api/v1/models (https://lmstudio.ai/docs/developer/rest/list): models[] with
    max_context_length, quantization.name and loaded_instances[].config.context_length.
    Matching a model by "key" or "id" is not documented and unverified."""
    data = _get(client, f"{origin}/api/v1/models", headers)
    items = data.get("models") if data else None
    if not isinstance(items, list):
        return None
    for m in items:
        if not isinstance(m, dict) or entry.model not in (m.get("key"), m.get("id")):
            continue
        loaded = None
        for inst in m.get("loaded_instances") or []:
            cfg = inst.get("config") if isinstance(inst, dict) else None
            loaded = _window(cfg.get("context_length")) if isinstance(cfg, dict) else None
            if loaded:
                break
        quant = m.get("quantization")
        qname = _text(quant.get("name"), 40) if isinstance(quant, dict) else ""
        res = ProbeResult(engine="lmstudio", model_max=_window(m.get("max_context_length")), window=loaded,
                          identity=f"{_text(entry.model, 200)}|{qname}", quant=qname)
        if loaded is None:
            res.notes.append("LM Studio reports no loaded instance; set context_window in the registry")
        caps = m.get("capabilities")
        if isinstance(caps, dict) and isinstance(caps.get("vision"), bool):
            res.vision = caps["vision"]
        elif m.get("type") in ("vlm", "llm"):
            res.vision = m.get("type") == "vlm"
        return res
    return None


def probe_lmstudio(client, origin: str, entry, headers: dict) -> ProbeResult | None:
    res = probe_lmstudio_v1(client, origin, entry, headers)
    if res is not None:
        return res
    # Older v0 endpoint (loaded_context_length is not on its documentation page: unverified).
    data = _get(client, f"{origin}/api/v0/models/{quote(entry.model, safe='')}", headers)
    if not data or "max_context_length" not in data and "quantization" not in data:
        return None
    res = ProbeResult(engine="lmstudio", model_max=_window(data.get("max_context_length")),
                      window=_window(data.get("loaded_context_length")),
                      identity=f"{_text(data.get('id'), 200)}|{_text(data.get('quantization'), 40)}",
                      quant=_text(data.get("quantization"), 40))
    if res.window is None:
        res.notes.append("LM Studio did not report the loaded window; set context_window in the registry")
    if data.get("type") in ("vlm", "llm"):  # the v0 listing names the kind of model
        res.vision = data.get("type") == "vlm"
    return res


def probe_vllm(client, entry, headers: dict) -> ProbeResult | None:
    data = _get(client, f"{entry.base_url}/models", headers)
    items = data.get("data") if data else None
    if not isinstance(items, list):
        return None
    for m in items:
        if isinstance(m, dict) and m.get("id") == entry.model and "max_model_len" in m:
            return ProbeResult(engine="vllm", window=_window(m.get("max_model_len")),
                               identity=f"{_text(m.get('id'), 200)}|{_text(m.get('root'), 300)}")
    return None


def probe_server(entry, *, trust_env: bool = True, client: httpx.Client | None = None) -> ProbeResult | None:
    """Ask the configured server about itself. None when nothing answered."""
    own = client is None
    client = client or httpx.Client(timeout=min(PROBE_TIMEOUT, entry.timeout), trust_env=trust_env)
    headers = {}
    key = entry.api_key()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    origin = origin_of(entry.base_url)
    try:
        return _probe_by_engine(client, origin, entry, headers)
    except Exception:  # a strange reply must never crash the run; fall back to the registry
        return None
    finally:
        if own:
            client.close()


def _probe_by_engine(client, origin: str, entry, headers: dict) -> ProbeResult | None:
    engine = entry.engine
    if engine == "none":
        return None
    if entry.protocol == "ollama" or engine == "ollama":
        return probe_ollama(client, origin, entry, headers)
    order = {
        "llamacpp": [lambda: probe_llamacpp(client, origin, headers)],
        "lmstudio": [lambda: probe_lmstudio(client, origin, entry, headers)],
        "vllm": [lambda: probe_vllm(client, entry, headers)],
    }.get(engine) or [
        lambda: probe_llamacpp(client, origin, headers),
        lambda: probe_lmstudio(client, origin, entry, headers),
        lambda: probe_vllm(client, entry, headers),
    ]
    for attempt in order:
        res = attempt()
        if res is not None:
            return res
    return None


# ---- the tuning ---------------------------------------------------------------

def engine_of(entry, probe: ProbeResult | None, hosted: bool) -> str:
    """The engine, decided once: what the probe saw, else what the registry declares,
    else ollama for the ollama protocol, else unknown. Also part of the cache key."""
    if hosted:
        return "hosted"
    if probe:
        return probe.engine
    if entry.engine not in ("auto", "none"):
        return entry.engine
    return "ollama" if entry.protocol == "ollama" else "unknown"


@dataclass(frozen=True)
class Tuning:
    engine: str = "unknown"
    hosted: bool = False
    identity: str = ""
    probed_window: int | None = None
    model_max: int | None = None
    registry_window: int | None = None
    num_ctx: int | None = None  # Ollama: sent on every request
    window: int | None = None  # effective: min(probed, registry)
    max_tokens: int = 4096  # effective output reserve
    max_tokens_clamped: bool = False
    input_budget: int | None = None
    tool_mode: str = "text"  # resolved, never "auto"
    tool_mode_source: str = "default"  # explicit | calibrated | default
    schema_ok: bool = False
    constrain: str = "auto"
    constrain_always: bool = False
    calibration: dict | None = None
    recall: dict | None = None
    notes: tuple = ()
    quant: str = ""  # reported by the server, else ""
    kv_cache: str = ""  # reported by the server, else ""
    reasoning: str = ""  # the Reasoning level in words for this run, "" when the model has no option
    strict_roles: bool = False  # the engine's chat template needs strict message alternation
    identity_known: bool = True  # False: a probe was tried and could not identify the model


def clamp_max_tokens(window: int | None, max_tokens: int) -> tuple[int, bool]:
    """Keep the output reserve to at most a quarter of a small window, so a 4096
    default on a 4k model cannot eat all the input room."""
    if not window:
        return max_tokens, False
    cap = max(64, window // 4)
    return (cap, True) if max_tokens > cap else (max_tokens, False)


def resolve_tool_mode(entry_mode: str, calibration: dict | None) -> tuple[str, str]:
    """(mode, source). An explicit native|text always wins; auto uses a calibration
    result and otherwise falls back to text."""
    if entry_mode in ("native", "text"):
        return entry_mode, "explicit"
    if calibration and calibration.get("mode") in ("native", "text"):
        return calibration["mode"], "calibrated"
    return "text", "default"


def build_tuning(entry, probe: ProbeResult | None, *, hosted: bool = False,
                 calibration: dict | None = None) -> Tuning:
    notes = list(probe.notes) if probe else []
    engine = engine_of(entry, probe, hosted)
    reg = entry.context_window
    num_ctx = None
    if entry.protocol == "ollama":
        want = entry.num_ctx or entry.context_window or DEFAULT_OLLAMA_NUM_CTX
        cap = probe.model_max if probe else None
        num_ctx = min(want, cap) if cap else want
        if cap and want > cap:
            notes.append(f"num_ctx {want} is above what the model supports; using {cap}")
        probed = num_ctx
    else:
        probed = probe.window if probe else None
    cands = [w for w in (probed, reg) if w]
    window = min(cands) if cands else None
    if window and probed and reg and reg > probed:
        notes.append(f"registry context_window {reg} is above what the server serves ({probed}); using {probed}")
    max_tokens, clamped = clamp_max_tokens(window, entry.max_tokens)
    if clamped:
        notes.append(f"max_tokens lowered from {entry.max_tokens} to {max_tokens} to leave room for input")
    mode, source = resolve_tool_mode(entry.tool_mode, calibration)
    # `constrain = "always"` on a model declares that its engine holds replies to a JSON schema (Basalt, or any server
    # behind a share): then the schema is sent whatever the probe saw. "auto" uses it only on engines known to take it.
    schema_ok = (not hosted) and (entry.constrain == "always" or (entry.constrain != "off" and engine in SCHEMA_ENGINES))
    always = schema_ok and mode == "text" and (
        entry.constrain == "always" or (entry.constrain == "auto" and bool(calibration and calibration.get("constraint_helps"))))
    return Tuning(
        engine=engine, hosted=hosted, identity=(probe.identity if probe else "") or f"id:{entry.model}",
        probed_window=probed, model_max=probe.model_max if probe else None, registry_window=reg,
        num_ctx=num_ctx, window=window, max_tokens=max_tokens, max_tokens_clamped=clamped,
        input_budget=(window - max_tokens) if window else None,
        tool_mode=mode, tool_mode_source=source, schema_ok=schema_ok, constrain=entry.constrain,
        constrain_always=always, calibration=calibration, notes=tuple(notes),
        quant=probe.quant if probe else "", kv_cache=probe.kv_cache if probe else "",
        strict_roles=bool(probe and probe.strict_roles),
    )


def tune(entry, *, home: Path, trust_env: bool = True, client: httpx.Client | None = None) -> Tuning:
    """Probe (when allowed), then compute the tuning. Call just before the first model call."""
    hosted = is_hosted(entry)
    probe = None
    probing = not hosted and may_probe(entry)
    if probing:
        probe = probe_server(entry, trust_env=trust_env, client=client)
    engine = engine_of(entry, probe, hosted)
    identity = (probe.identity if probe else "") or f"id:{entry.model}"
    # When a probe was tried but gave no identity, we cannot tell whether the stored record
    # still matches this model: use nothing, discard nothing, and do not save over it.
    known = not probing or bool(probe and probe.identity)
    cal = None
    if entry.tool_mode == "auto" and not hosted and known:
        cal = load_calibration(home, engine, entry.model, identity, origin=origin_of(entry.base_url))
    return replace(build_tuning(entry, probe, hosted=hosted, calibration=cal), identity_known=known)


def with_calibration(tuning: Tuning, entry, calibration: dict) -> Tuning:
    mode, source = resolve_tool_mode(entry.tool_mode, calibration)
    always = tuning.schema_ok and mode == "text" and (
        entry.constrain == "always" or (entry.constrain == "auto" and bool(calibration.get("constraint_helps"))))
    return replace(tuning, calibration=calibration, tool_mode=mode, tool_mode_source=source, constrain_always=always)


def with_recall(tuning: Tuning, recall: dict, entry) -> Tuning:
    """Shrink the usable window when the needle probe shows recall failing."""
    frac = recall.get("ok_fraction", 1.0)
    window = tuning.window
    if window and frac < 0.9:
        window = int(window * (0.55 if frac >= 0.5 else 0.3))
    max_tokens, clamped = clamp_max_tokens(window, entry.max_tokens)
    return replace(tuning, recall=recall, window=window, max_tokens=max_tokens,
                   max_tokens_clamped=tuning.max_tokens_clamped or clamped,
                   input_budget=(window - max_tokens) if window else None)


def tuning_line(t: Tuning) -> str:
    parts = [f"{fmt_tokens(t.window)} context" if t.window else "unknown context size",
             f"{t.tool_mode} tool mode"]
    if t.constrain_always:
        parts.append("constrained tool output")
    if t.reasoning:
        parts.append(t.reasoning)
    return "Tuned for your model: " + ", ".join(parts)


def tuning_details(t: Tuning) -> list[str]:
    """The Tuning and health lines, in plain words. Only what applies to this model is listed; a
    value the server did not give is said in words, never printed as None."""
    engine = {"hosted": "a hosted service", "unknown": "not detected (a plain OpenAI-style server)",
              "ollama": "Ollama", "llamacpp": "llama.cpp", "lmstudio": "LM Studio", "vllm": "vLLM"}
    lines = [f"engine: {engine.get(t.engine, t.engine)}"]
    if t.identity:
        lines.append(f"model: {t.identity}")
    elif not t.identity_known:
        lines.append("model: the server did not say which model it serves")
    if t.window:
        where = []
        if t.probed_window:
            where.append(f"server reports {t.probed_window:,}")
        if t.registry_window:
            where.append(f"registry says {t.registry_window:,}")
        if t.model_max:
            where.append(f"model maximum {t.model_max:,}")
        lines.append(f"context window: {t.window:,} tokens" + (f" ({'; '.join(where)})" if where else ""))
    else:
        lines.append("context window: unknown (set context_window on the model)")
    if t.num_ctx:
        lines.append(f"num_ctx sent on every request: {t.num_ctx:,}")
    lines.append(f"reply room (max_tokens): {t.max_tokens:,}" + (" (lowered to fit the window)" if t.max_tokens_clamped else ""))
    if t.input_budget:
        lines.append(f"input budget: {t.input_budget:,} tokens for history and files")
    source = {"explicit": "set on the model", "calibrated": "chosen by calibration", "default": "the default"}
    lines.append(f"tool mode: {t.tool_mode} ({source.get(t.tool_mode_source, t.tool_mode_source)})")
    if t.quant or t.kv_cache:
        lines.append(f"server quant: {t.quant or 'not reported'}; KV cache type: {t.kv_cache or 'not reported'}")
    if t.schema_ok:
        lines.append("schema-constrained output: available, " + ("always on" if t.constrain_always
                                                                  else "used on retry after a malformed call"))
    if t.reasoning:
        lines.append(f"reasoning: {t.reasoning}")
    if t.calibration:
        c = t.calibration
        lines.append(f"calibration: native {c.get('native_rate')}, text {c.get('text_rate')}, "
                     f"constrained {c.get('constrained_rate')}, chose {c.get('mode')}")
    if t.recall:
        lines.append(f"recall probe: {t.recall}")
    lines += [f"note: {n}" for n in t.notes]
    return lines


# ---- calibration cache ----------------------------------------------------------
# One file in the data directory (protected by the guard). Records are keyed on
# engine + served model id + quant identity; a record whose identity no longer
# matches is discarded the next time that model is looked up.

def _cache_path(home: Path) -> Path:
    return Path(home) / brand.CALIBRATION_FILE


def _read_cache(home: Path) -> list[dict]:
    data = read_json(_cache_path(home))
    recs = data.get("records") if isinstance(data, dict) else None
    return [r for r in recs if isinstance(r, dict)] if isinstance(recs, list) else []


def _write_cache(home: Path, records: list[dict]) -> None:
    path = _cache_path(home)
    try:
        write_atomic(path, json.dumps({"version": 1, "records": records}, indent=1), mode=None, newline=None)
    except OSError:
        pass  # a cache that cannot be written just means calibrating again next time


def _valid_result(r: object) -> dict | None:
    if not isinstance(r, dict) or r.get("mode") not in ("native", "text"):
        return None
    out = {"mode": r["mode"], "constraint_helps": bool(r.get("constraint_helps"))}
    for k in ("native_rate", "text_rate", "constrained_rate"):
        v = r.get(k)
        out[k] = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1 else None
    n = r.get("n")
    out["n"] = n if isinstance(n, int) and not isinstance(n, bool) else 0
    return out


def load_calibration(home: Path, engine: str, model: str, identity: str, *, origin: str = "") -> dict | None:
    """The stored result for this engine + model + server origin, or None. A record whose
    identity no longer matches is discarded. A record for the same model on another
    server (different origin) is neither used nor discarded."""
    records = _read_cache(home)
    hit, keep = None, []
    for r in records:
        same_model = r.get("engine") == engine and r.get("model") == model and r.get("origin", "") == origin
        if same_model and r.get("identity") != identity:
            continue  # the quant changed: discard
        if same_model:
            hit = _valid_result(r.get("result"))
        keep.append(r)
    if len(keep) != len(records):
        _write_cache(home, keep)
    return hit


def save_calibration(home: Path, engine: str, model: str, identity: str, result: dict, *,
                     origin: str = "") -> None:
    keep = [r for r in _read_cache(home)
            if not (r.get("engine") == engine and r.get("model") == model and r.get("origin", "") == origin)]
    keep.append({"engine": engine, "model": model, "origin": origin, "identity": identity, "result": result})
    _write_cache(home, keep)
