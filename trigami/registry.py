"""Model registry: name -> endpoint settings, loaded from models.toml or models.json."""

from __future__ import annotations

import json
import os
import re
import tomllib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .frozen import is_frozen
from .reasoning import MODES as REASONING_MODES

PROTOCOLS = ("openai", "anthropic", "ollama", "claude-cli", "codex-cli", "chatgpt")
CHATGPT_BASE_URL = "https://api.openai.com/v1"  # the only address a chatgpt entry may have (it carries a sign-in token)
CLI_PROTOCOLS = ("claude-cli", "codex-cli")  # a local program, not a server: see providers/cli.py
TOOL_MODES = ("native", "text", "auto")
CONSTRAIN_MODES = ("auto", "off", "always")
DEVICES = ("auto", "cpu", "gpu")
ENGINES = ("auto", "ollama", "llamacpp", "lmstudio", "vllm", "none")
DEFAULT_OLLAMA_NUM_CTX = 8192  # modest default when the registry gives no window
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PAIR_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")


class RegistryError(Exception):
    pass


LABEL_MAX = 60  # characters of a display name
# Characters that Python calls printable although nothing shows: fillers, joiners, variation selectors, the empty braille cell. (The
# zero-width, text-direction and control characters are not printable.) Two names must not look the same because of one of these.
_UNSEEN = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0e\uffa0\U0001d159\U000e0100-\U000e01ef]")


def clean_label(value: object) -> str:
    """`value` as a display name, or "" when it is not one: text of up to LABEL_MAX characters, none of them invisible, a control or
    a text-direction character."""
    text = value.strip() if isinstance(value, str) else ""
    return text if len(text) <= LABEL_MAX and text.isprintable() and not _UNSEEN.search(text) else ""


@dataclass(frozen=True)
class ModelEntry:
    name: str
    base_url: str
    protocol: str = "openai"
    tool_mode: str = "text"
    model: str = ""
    api_key_env: str = ""
    timeout: float = 120.0
    max_tokens: int = 4096
    context_window: int | None = None  # tokens; without it compaction is off
    compact_at: int | None = None  # percent of context_window; None means the default (80)
    # Advanced knobs (M2.5a). Every one has a default; see models.example.toml.
    num_ctx: int | None = None  # ollama: the num_ctx sent on every request (default: context_window or 8192)
    probe: bool = True  # False: never probe the server for its window or model identity
    probe_explicit: bool = False  # probe = true was written in the registry (allows probing a non-local host)
    hosted: bool = False  # True: treat as a hosted API (no probes, no calibration)
    engine: str = "auto"  # which probe to use: auto | ollama | llamacpp | lmstudio | vllm | none
    constrain: str = "auto"  # schema-constrained tool output: auto (on retry / when calibration helps) | off | always
    reasoning: str = "none"  # how the Reasoning level is sent: none | budget_tokens | effort | both
    terms_ok: bool = False  # claude-cli / codex-cli only: the user accepted the notice about their own sign-in
    pair: str = ""  # id of a paired computer (trigami pair): the model runs there; token and pin live outside this file
    # Wake on demand (build 38a): the engine starts on the first request and stops after it sits idle. Written only
    # by the Basalt setup (the GUI model editor cannot set it): an argv list run without a shell, for a loopback server.
    wake_start: tuple = ()
    wake_idle_minutes: int = 10  # 0 means never stop it
    wake_timeout: int = 900  # seconds to wait for the engine to answer after it starts (a 130 GB pack loads slowly)
    # Build 46 (model abilities and the model broker). vision: True/False is the user's word and always wins over the
    # probe; None means "detect" (never by waking a sleeping model). device is where the model runs: "cpu" (RAM only),
    # "gpu" or "auto" (unknown). pinned: the broker never swaps this model out for another one (Basalt on a big rig).
    # memory_gb: what it needs while loaded, for the side-by-side or swap choice (0 = unknown).
    vision: bool | None = None
    device: str = "auto"
    pinned: bool = False
    memory_gb: float = 0.0
    own_hardware: bool = False  # build 64: the model runs on a computer you own on your network (not this one): saved reference pictures may go to it
    own_hardware_for: str = ""  # build 65: the pair id (or host) the flag was set for; a paired entry counts only while it still matches
    own_hardware_fp: str = ""  # build 65: the paired host's pinned certificate fingerprint when the flag was set (a re-pair with another certificate voids it)
    load_seconds: int = 0  # about how long a cold start takes, for "will load about N s" in the model picker (0 = always on)
    label: str = ""  # build 121: what the screens call this model ("" = its name). The name stays the key everywhere

    def api_key(self) -> str:
        """The environment variable if set, else the key pasted into Settings (OS secret store). Never logged or
        printed."""
        if not self.api_key_env:
            return ""
        v = os.environ.get(self.api_key_env, "")
        if v:
            return v
        from .providers import keystore
        if not keystore.host_allowed(self.api_key_env, self.base_url):
            return ""  # a stored key goes only to its own provider's host, whatever the entry says
        return keystore.get(self.api_key_env)


def _optional_int(name: str, raw: dict, key: str, lo: int, hi: int) -> int | None:
    if key not in raw:
        return None
    v = raw[key]
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise RegistryError(f"model '{name}': {key} must be a whole number from {lo} to {hi}")
    return v


def _parse_wake(name: str, raw: dict, base_url: str, protocol: str) -> tuple:
    """wake_start: a program and its arguments (no shell), allowed only for a server on this computer."""
    val = raw.get("wake_start")
    if val in (None, [], ()):
        return ()
    if (not isinstance(val, list) or not 1 <= len(val) <= 24
            or not all(isinstance(a, str) and a and len(a) <= 1000 and "\x00" not in a for a in val)):
        raise RegistryError(f"model '{name}': wake_start must be a list of text pieces: a program and its arguments")
    host = (urlsplit(base_url).hostname or "").lower()
    if protocol != "openai" or host not in ("127.0.0.1", "localhost", "::1") or raw.get("pair"):
        raise RegistryError(f"model '{name}': wake_start works only for an openai-protocol server on this computer (127.0.0.1)")
    return tuple(val)


def _parse_entry(name: str, raw: dict, strict: bool = True) -> ModelEntry:
    if not isinstance(raw, dict):
        raise RegistryError(f"model '{name}': entry must be a table")
    unknown = set(raw) - {
        "base_url", "protocol", "tool_mode", "model", "api_key_env", "timeout", "max_tokens",
        "context_window", "compact_at", "num_ctx", "probe", "hosted", "engine", "constrain", "pair",
        "reasoning", "terms_ok", "wake_start", "wake_idle_minutes", "wake_timeout",
        "vision", "device", "pinned", "memory_gb", "load_seconds", "own_hardware", "own_hardware_for", "own_hardware_fp", "label",
    }
    if unknown:
        raise RegistryError(f"model '{name}': unknown keys {sorted(unknown)}")
    label = clean_label(raw.get("label"))
    if not label and raw.get("label", "") != "" and strict:  # when a file is only read, a bad label is ignored and the entry's name shows
        raise RegistryError(f"model '{name}': label must be text of up to {LABEL_MAX} characters on one line, none of them invisible")
    protocol = raw.get("protocol", "openai")
    if protocol not in PROTOCOLS:
        raise RegistryError(f"model '{name}': protocol must be one of {PROTOCOLS}")
    base_url = raw.get("base_url")
    if protocol in CLI_PROTOCOLS:  # no server: the program on this computer is the endpoint
        if base_url not in (None, "", "cli://" + protocol[:-4]):
            raise RegistryError(f"model '{name}': a {protocol} model has no base_url")
        base_url = "cli://" + protocol[:-4]
        for key in ("pair", "api_key_env"):  # the other advanced knobs are simply ignored
            if raw.get(key):
                raise RegistryError(f"model '{name}': {key} does not apply to a {protocol} model")
    elif protocol == "chatgpt":  # signs in with the user's ChatGPT account; the address is fixed, never from this file
        if base_url not in (None, "") and str(base_url).rstrip("/") != CHATGPT_BASE_URL:
            raise RegistryError(f"model '{name}': a chatgpt model always uses {CHATGPT_BASE_URL}")
        base_url = CHATGPT_BASE_URL
        for key in ("pair", "api_key_env"):
            if raw.get(key):
                raise RegistryError(f"model '{name}': {key} does not apply to a chatgpt model")
    elif not isinstance(base_url, str) or not base_url.startswith(("http://", "https://")):
        raise RegistryError(f"model '{name}': base_url must start with http:// or https://")
    terms_ok = raw.get("terms_ok", False)
    if not isinstance(terms_ok, bool):
        raise RegistryError(f"model '{name}': terms_ok must be true or false")
    tool_mode = raw.get("tool_mode", "text")
    if tool_mode not in TOOL_MODES:
        raise RegistryError(f"model '{name}': tool_mode must be one of {TOOL_MODES}")
    env = raw.get("api_key_env", "")
    if env and (not isinstance(env, str) or not _ENV_NAME.fullmatch(env)):
        raise RegistryError(
            f"model '{name}': api_key_env must be the NAME of an environment variable, "
            "not a key. Never put a key in the registry."
        )
    try:
        timeout = float(raw.get("timeout", 600.0 if raw.get("pair") else 120.0))  # a paired host may need to wake its engine
        max_tokens = int(raw.get("max_tokens", 4096))
    except (TypeError, ValueError, OverflowError):
        raise RegistryError(f"model '{name}': timeout must be a number and max_tokens an integer") from None
    if isinstance(raw.get("timeout"), bool) or isinstance(raw.get("max_tokens"), bool):
        raise RegistryError(f"model '{name}': timeout and max_tokens must be numbers")
    if not (0 < timeout < 86400) or not (0 < max_tokens < 10_000_000):
        raise RegistryError(f"model '{name}': timeout and max_tokens must be positive and sane")
    context_window = _optional_int(name, raw, "context_window", 256, 100_000_000)
    compact_at = _optional_int(name, raw, "compact_at", 10, 95)
    num_ctx = _optional_int(name, raw, "num_ctx", 256, 100_000_000)
    flags = {}
    if "own_hardware" in raw and not isinstance(raw["own_hardware"], bool):
        raise RegistryError(f"model '{name}': own_hardware must be true or false")
    if "own_hardware_for" in raw and not isinstance(raw["own_hardware_for"], str):
        raise RegistryError(f"model '{name}': own_hardware_for must be text")
    if "own_hardware_fp" in raw and not isinstance(raw["own_hardware_fp"], str):
        raise RegistryError(f"model '{name}': own_hardware_fp must be text")
    for key in ("probe", "hosted"):
        if key in raw and not isinstance(raw[key], bool):
            raise RegistryError(f"model '{name}': {key} must be true or false")
        flags[key] = raw.get(key, key == "probe")
    constrain = raw.get("constrain", "auto")
    if constrain not in CONSTRAIN_MODES:
        raise RegistryError(f"model '{name}': constrain must be one of {CONSTRAIN_MODES}")
    engine = raw.get("engine", "auto")
    if engine not in ENGINES:
        raise RegistryError(f"model '{name}': engine must be one of {ENGINES}")
    reasoning = raw.get("reasoning", "none")
    if reasoning not in REASONING_MODES:
        raise RegistryError(f"model '{name}': reasoning must be one of {REASONING_MODES}")
    if protocol in CLI_PROTOCOLS or protocol == "chatgpt":
        reasoning = "none"
    if reasoning != "none" and protocol != "openai":
        raise RegistryError(f"model '{name}': reasoning needs the openai protocol on a server you reach directly")
    pair = raw.get("pair", "")
    if pair:
        if not isinstance(pair, str) or not _PAIR_ID.fullmatch(pair):
            raise RegistryError(f"model '{name}': pair must be the id of a paired computer")
        if not base_url.startswith("https://") or protocol != "openai":
            raise RegistryError(f"model '{name}': a paired model needs an https:// base_url and the openai protocol")
        # Never probe a shared model (the host answers only chat), never treat it as hosted.
        flags["probe"], engine = False, "none"
    if protocol == "chatgpt":
        reasoning = "none"
        flags["probe"], flags["hosted"], engine = False, True, "none"
    if protocol in CLI_PROTOCOLS:  # never probed, always treated as a hosted service
        flags["probe"], flags["hosted"], engine = False, True, "none"
    wake_start = _parse_wake(name, raw, base_url, protocol)
    for key in ("vision", "pinned"):
        if key in raw and not isinstance(raw[key], bool):
            raise RegistryError(f"model '{name}': {key} must be true or false")
    device = raw.get("device", "auto")
    if device not in DEVICES:
        raise RegistryError(f"model '{name}': device must be one of {DEVICES}")
    memory_gb = raw.get("memory_gb", 0.0)
    if isinstance(memory_gb, bool) or not isinstance(memory_gb, (int, float)) or not 0 <= memory_gb <= 4096:
        raise RegistryError(f"model '{name}': memory_gb must be a number from 0 to 4096")
    return ModelEntry(
        name=name,
        base_url=base_url.rstrip("/"),
        protocol=protocol,
        tool_mode=tool_mode,
        model=raw.get("model") or name,
        api_key_env=env,
        timeout=timeout,
        max_tokens=max_tokens,
        context_window=context_window,
        compact_at=compact_at,
        num_ctx=num_ctx,
        probe=flags["probe"],
        probe_explicit=raw.get("probe") is True,
        hosted=flags["hosted"],
        engine=engine,
        constrain=constrain,
        reasoning=reasoning,
        terms_ok=terms_ok,
        pair=pair,
        wake_start=wake_start,
        wake_idle_minutes=_optional_int(name, raw, "wake_idle_minutes", 0, 1440) if "wake_idle_minutes" in raw else 10,
        wake_timeout=_optional_int(name, raw, "wake_timeout", 10, 7200) if "wake_timeout" in raw else 900,
        vision=raw.get("vision") if "vision" in raw else None,
        device=device,
        pinned=bool(raw.get("pinned", False)),
        memory_gb=float(memory_gb),
        load_seconds=_optional_int(name, raw, "load_seconds", 0, 3600) or 0,
        own_hardware=bool(raw.get("own_hardware", False)) and not flags["hosted"],
        own_hardware_for=str(raw.get("own_hardware_for") or "")[:80],
        own_hardware_fp=str(raw.get("own_hardware_fp") or "")[:128],
        label=label,
    )


def display_names(registry: dict[str, ModelEntry]) -> dict[str, str]:
    """{name: what a screen calls it} for the models that have a label. When another model would look the same, the name follows it."""
    shown = Counter((e.label or n).casefold() for n, e in registry.items())
    return {n: e.label if shown[e.label.casefold()] == 1 else f"{e.label} ({n})" for n, e in registry.items() if e.label}


def load_registry(path: str | os.PathLike, strict: bool = False) -> dict[str, ModelEntry]:
    """Every entry of a registry file. A bad display name never costs the person their models: unless `strict` (what the editor uses
    before it saves), it is ignored and the entry's own name shows."""
    p = Path(path)
    if ".example." in p.name:
        raise RegistryError(
            f"{p.name} is an example file and is never used as live config. "
            "Copy it to models.toml and edit that."
        )
    if not p.is_file():
        raise RegistryError(f"registry file not found: {p}")
    try:
        if p.suffix.lower() == ".json":
            data = json.loads(p.read_text(encoding="utf-8"))
        else:
            data = tomllib.loads(p.read_text(encoding="utf-8"))
    except (ValueError, tomllib.TOMLDecodeError) as exc:
        raise RegistryError(f"cannot parse {p}: {exc}") from exc
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, dict) or not models:
        raise RegistryError(f"{p}: needs a non-empty [models.NAME] section")
    return {name: _parse_entry(name, raw, strict) for name, raw in models.items()}


def default_registry_path(cwd: Path | None = None) -> Path:
    """Where a NEW registry is written when none exists: ./models.toml from source, the per-user data
    dir in the packaged exe (never next to the exe or in whatever folder a shortcut started in)."""
    if is_frozen():
        from .config import config_home
        return config_home() / "models.toml"
    return (cwd or Path.cwd()) / "models.toml"


def find_registry_path(explicit: str | None, cwd: Path | None = None) -> Path:
    """Explicit path, then TRIGAMI_MODELS, then ./models.toml or ./models.json.

    Never falls back to models.example.toml.
    """
    if explicit:
        return Path(explicit)
    env = os.environ.get("TRIGAMI_MODELS")
    if env:
        return Path(env)
    base = cwd or Path.cwd()
    for candidate in ("models.toml", "models.json"):
        if (base / candidate).is_file():
            return base / candidate
    if is_frozen():  # an installed app has no project folder: its registry lives in the per-user data dir
        from .config import config_home
        for candidate in ("models.toml", "models.json"):
            if (config_home() / candidate).is_file():
                return config_home() / candidate
    raise RegistryError(
        "no models.toml found. Copy models.example.toml to models.toml and edit it, "
        "or pass --models PATH."
    )
