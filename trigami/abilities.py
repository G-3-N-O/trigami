"""What a model can do (build 46): does it read images, and how big is its window.

Order of evidence, strongest first:
  1. `vision = true/false` in models.toml (the user's word; always wins),
  2. the models the user ticked in Eyes ("This model can see images", eyes.json `see_models`),
  3. the protocol (Anthropic API models see; `claude -p` and `codex exec` are text-only here),
  4. the engine probe: llama.cpp /props `modalities.vision`, Ollama /api/show `capabilities`, LM Studio's model
     type. The answer is cached on disk by model identity, so a probe is not repeated.

A probe is a request, and a request can wake a model that is asleep behind an on-demand proxy (Gemma on the owner's
rig loads for about 12 s and holds 20 GB of RAM for five minutes). So `known()` never touches the network;
only `detect()` does, and it is called only from the explicit "Check" button, or for an entry that allows probing
(`probe = true`, not `wake_start`, not paired, not hosted).
"""

from __future__ import annotations

import json
import threading

from .fsutil import read_json, write_atomic
from dataclasses import dataclass
from pathlib import Path

from .tuning import may_probe, probe_server

FILE = "abilities.json"
_LOCK = threading.Lock()


@dataclass(frozen=True)
class Abilities:
    vision: str = "unknown"  # "yes" | "no" | "unknown"
    source: str = ""  # "models.toml" | "eyes" | "protocol" | "probe" | "" (nothing known)
    context: int | None = None
    note: str = ""

    def sees(self) -> bool:
        return self.vision == "yes"

    def to_dict(self) -> dict:
        return {"vision": self.vision, "source": self.source, "context": self.context, "note": self.note}


def _identity(entry) -> str:
    return f"{entry.name}|{entry.base_url}|{entry.model}|{entry.protocol}"


def _path(home: Path) -> Path:
    return Path(home) / FILE


def _read(home: Path) -> dict:
    return read_json(_path(home), {}, expect=dict)


def _write(home: Path, data: dict) -> None:
    p = _path(home)
    with _LOCK:
        try:
            write_atomic(p, json.dumps(data, indent=2), mode=None, newline=None)
        except OSError:
            pass  # a cache that cannot be written is only a missed shortcut


def static(entry, see_models=()) -> Abilities | None:
    """What is known without asking any server, or None."""
    if entry.vision is not None:
        return Abilities("yes" if entry.vision else "no", "models.toml", entry.context_window)
    if entry.name in (see_models or ()):
        return Abilities("yes", "eyes", entry.context_window)
    if entry.protocol in ("claude-cli", "codex-cli"):
        return Abilities("no", "protocol", entry.context_window, "a text-only connection here")
    if entry.protocol == "anthropic":
        return Abilities("yes", "protocol", entry.context_window)
    return None


def known(entry, home: Path, see_models=()) -> Abilities:
    """The abilities from settings and the cache. Never touches the network."""
    s = static(entry, see_models)
    if s is not None:
        return s
    cached = _read(home).get(_identity(entry))
    if isinstance(cached, dict) and cached.get("vision") in ("yes", "no"):
        ctx = cached.get("context")
        return Abilities(cached["vision"], "probe", ctx if isinstance(ctx, int) else entry.context_window,
                         str(cached.get("note") or "")[:200])
    return Abilities("unknown", "", entry.context_window)


def probe_allowed(entry) -> bool:
    """May `detect` talk to this entry on its own? Never a model that wakes on demand or sits on a paired computer."""
    return may_probe(entry) and not entry.wake_start and not entry.pair


def detect(entry, home: Path, see_models=(), *, trust_env: bool = True, force: bool = False,
           client=None) -> Abilities:
    """known() first; then, if the entry allows it (or `force`, from the Check button), ask the engine and cache
    the answer. A server that stays silent about images gives 'unknown', which is never cached."""
    s = static(entry, see_models)
    if s is not None:
        return s
    have = known(entry, home, see_models)
    if have.source == "probe":
        return have
    allowed = probe_allowed(entry) or (force and not entry.pair and entry.engine != "none"
                                       and not entry.hosted and entry.protocol != "chatgpt")
    if not allowed:
        return have
    res = probe_server(entry, trust_env=trust_env, client=client)
    if res is None:
        return Abilities("unknown", "", entry.context_window, "the server did not answer")
    ctx = res.window or res.model_max or entry.context_window
    if res.vision is None:
        return Abilities("unknown", "", ctx, "the server did not say whether the model reads images")
    out = Abilities("yes" if res.vision else "no", "probe", ctx)
    data = _read(home)
    data[_identity(entry)] = out.to_dict()
    _write(home, data)
    return out


def forget(entry, home: Path) -> None:
    data = _read(home)
    if data.pop(_identity(entry), None) is not None:
        _write(home, data)
