"""Which extensions are on for which project (ARCHITECTURE 1.9).

One small file, `<config home>/extensions.json`, inside the hard-deny set, so no tool can edit it. An
extension is never on until a person enabled it for that project; the file keeps the digest of the
manifest and code the person saw. A changed digest means "not enabled" again, so replacing a file under
an enabled extension cannot run new code. Only the settings screen and the terminal view write it.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from ..fsutil import write_atomic

FILE = "extensions.json"


class ExtensionStore:
    def __init__(self, home: Path):
        self.path = Path(home) / FILE
        self._lock = threading.Lock()

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"projects": {}, "theme": {}, "ack": {}}
        if not isinstance(data, dict) or not isinstance(data.get("projects"), dict):
            return {"projects": {}, "theme": {}, "ack": {}}
        if not isinstance(data.get("theme"), dict):
            data["theme"] = {}
        if not isinstance(data.get("ack"), dict):
            data["ack"] = {}
        return data

    def _write(self, data: dict) -> None:
        write_atomic(self.path, json.dumps(data, indent=2, sort_keys=True), mode=None, newline=None)

    def enabled(self, project_key: str) -> dict[str, str]:
        """name -> digest the person approved, for one project."""
        entry = self._read()["projects"].get(project_key)
        if not isinstance(entry, dict):
            return {}
        return {n: v["digest"] for n, v in entry.items()
                if isinstance(v, dict) and isinstance(v.get("digest"), str)}

    def is_enabled(self, project_key: str, name: str, digest: str) -> bool:
        return bool(digest) and self.enabled(project_key).get(name) == digest

    def enable(self, project_key: str, name: str, digest: str) -> None:
        with self._lock:
            data = self._read()
            data["projects"].setdefault(project_key, {})[name] = {"digest": digest, "at": int(time.time())}
            self._write(data)

    def disable(self, project_key: str, name: str) -> None:
        with self._lock:
            data = self._read()
            data["projects"].get(project_key, {}).pop(name, None)
            if data["theme"].get(project_key) == name:
                data["theme"].pop(project_key, None)
            self._write(data)

    def forget(self, name: str) -> None:
        """Remove an extension from every project (it was uninstalled)."""
        with self._lock:
            data = self._read()
            for entry in data["projects"].values():
                if isinstance(entry, dict):
                    entry.pop(name, None)
            for k in [k for k, v in data["theme"].items() if v == name]:
                data["theme"].pop(k, None)
            data["ack"].pop(name, None)
            self._write(data)

    # ---- second warnings -----------------------------------------------------------------------------------
    # Code extensions are refused where the OS cannot confine them ("unconfined": no OS sandbox on this PC) or where
    # it cannot keep their network closed ("network_open"), unless the person confirmed a clear second warning for
    # this exact extension version. The confirm lives on the Extensions page; the answer is kept here, tied to the
    # digest, so changed code asks again.
    ACK_KINDS = ("unconfined", "network_open")

    def acknowledged(self, name: str, kind: str, digest: str) -> bool:
        entry = self._read()["ack"].get(name)
        return bool(digest) and isinstance(entry, dict) and entry.get(kind) == digest

    def acknowledge(self, name: str, kind: str, digest: str) -> None:
        if kind not in self.ACK_KINDS:
            raise ValueError("unknown acknowledgement")
        with self._lock:
            data = self._read()
            data["ack"].setdefault(name, {})[kind] = digest
            self._write(data)

    def theme(self, project_key: str) -> str:
        v = self._read()["theme"].get(project_key)
        return v if isinstance(v, str) else ""

    def set_theme(self, project_key: str, name: str) -> None:
        with self._lock:
            data = self._read()
            if name:
                data["theme"][project_key] = name
            else:
                data["theme"].pop(project_key, None)
            self._write(data)
