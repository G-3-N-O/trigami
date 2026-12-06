"""The few settings Eyes keeps in <config home>/eyes.json: the user's extra private entries, the model chosen for
Eyes and the models the user said can see images. Nothing here can turn Eyes on or grant anything (those live in
memory only, ARCHITECTURE 1.28), and a hand-edited file can only add to the deny list."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from pathlib import Path

from ..fsutil import write_atomic
from .privacy import clean_extra

_LOCK = threading.Lock()


@dataclass
class EyesConfig:
    extra_deny: list[str] = field(default_factory=list)
    model: str = ""  # registry name; "" means the current chat model
    see_models: list[str] = field(default_factory=list)  # models the user said can see images

    def to_dict(self) -> dict:
        return {"extra_deny": list(self.extra_deny), "model": self.model, "see_models": list(self.see_models)}


def path_for(home: Path) -> Path:
    return Path(home) / "eyes.json"


def load(home: Path) -> EyesConfig:
    try:
        raw = json.loads(path_for(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return EyesConfig()
    if not isinstance(raw, dict):
        return EyesConfig()
    cfg = EyesConfig()
    try:
        cfg.extra_deny = clean_extra(raw.get("extra_deny", []))
    except ValueError:
        cfg.extra_deny = []
    model = raw.get("model", "")
    cfg.model = model if isinstance(model, str) and len(model) <= 64 else ""
    see = raw.get("see_models", [])
    cfg.see_models = [m for m in see if isinstance(m, str) and 0 < len(m) <= 64][:100] if isinstance(see, list) else []
    return cfg


def save(home: Path, cfg: EyesConfig) -> None:
    clean_extra(cfg.extra_deny)
    p = path_for(home)
    with _LOCK:
        write_atomic(p, json.dumps(cfg.to_dict(), indent=2), mode=None, newline=None)
