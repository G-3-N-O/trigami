"""Push subscriptions, one per device, in the private config folder (`notify-devices.json`, owner only).
A subscription holds the push address and the device's public key and auth secret; the list API never returns
those, only an id, a label and the push service's host."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from .webpush import NotifyError, validate_endpoint, validate_keys

FILE = "notify-devices.json"
MAX_DEVICES = 20
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f​-‏ -‮⁦-⁩]")


def clean_label(text: object) -> str:
    s = _CTRL.sub(" ", str(text or "")).strip()
    return re.sub(r"\s+", " ", s)[:40] or "Device"


def device_id(endpoint: str) -> str:
    return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()[:16]


class DeviceStore:
    def __init__(self, home: Path):
        self.path = Path(home) / FILE
        self._lock = threading.RLock()

    def _load(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        items = data.get("devices") if isinstance(data, dict) else None
        return [d for d in items if isinstance(d, dict) and isinstance(d.get("endpoint"), str)] if isinstance(items, list) else []

    def _save(self, devices: list[dict]) -> None:
        from ..ui.store import atomic_write_text
        atomic_write_text(self.path, json.dumps({"devices": devices}, indent=2) + "\n")

    def all(self) -> list[dict]:
        with self._lock:
            return self._load()

    def add(self, endpoint: object, p256dh: object, auth: object, label: object) -> dict:
        ep = validate_endpoint(endpoint)
        validate_keys(p256dh, auth)
        with self._lock:
            devices = self._load()
            did = device_id(ep)
            rec = {"id": did, "endpoint": ep, "p256dh": p256dh, "auth": auth, "label": clean_label(label),
                   "created": int(time.time())}
            for i, d in enumerate(devices):
                if device_id(d["endpoint"]) == did:
                    rec["created"] = d.get("created", rec["created"])
                    devices[i] = rec
                    break
            else:
                if len(devices) >= MAX_DEVICES:
                    raise NotifyError(f"Up to {MAX_DEVICES} devices can be subscribed. Remove one first.")
                devices.append(rec)
            self._save(devices)
            return self.public(rec)

    def remove(self, did: str) -> bool:
        with self._lock:
            devices = self._load()
            keep = [d for d in devices if device_id(d["endpoint"]) != did]
            if len(keep) == len(devices):
                return False
            self._save(keep)
            return True

    @staticmethod
    def public(rec: dict) -> dict:
        host = urlsplit(rec.get("endpoint", "")).hostname or ""
        return {"id": device_id(rec["endpoint"]), "label": rec.get("label", "Device"),
                "created": rec.get("created", 0), "service": host}

    def listing(self) -> list[dict]:
        return [self.public(d) for d in self.all()]
