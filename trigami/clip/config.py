"""The Clip settings in <config home>/clip.json: off by default, and the shortcut."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path

from ..fsutil import write_atomic
from .hotkeys import DEFAULT_HOTKEY, parse_hotkey

_LOCK = threading.Lock()


@dataclass
class ClipConfig:
    enabled: bool = False
    hotkey: str = DEFAULT_HOTKEY

    def to_dict(self) -> dict:
        return {"enabled": self.enabled, "hotkey": self.hotkey}


def path_for(home: Path) -> Path:
    return Path(home) / "clip.json"


def load(home: Path) -> ClipConfig:
    try:
        raw = json.loads(path_for(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ClipConfig()
    if not isinstance(raw, dict):
        return ClipConfig()
    cfg = ClipConfig(enabled=raw.get("enabled") is True)
    try:
        cfg.hotkey = parse_hotkey(raw.get("hotkey", DEFAULT_HOTKEY))[2]
    except ValueError:
        cfg.hotkey = DEFAULT_HOTKEY
    return cfg


def save(home: Path, cfg: ClipConfig) -> None:
    cfg.hotkey = parse_hotkey(cfg.hotkey)[2]  # raises ValueError with a plain sentence
    p = path_for(home)
    with _LOCK:
        write_atomic(p, json.dumps(cfg.to_dict(), indent=2), mode=None, newline=None)
