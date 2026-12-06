"""Files the share feature keeps in the config home's `share/` folder.

Host side: share.json (settings), devices.json (paired devices: id, name, SHA-256 of the token,
never the token), cert.pem and key.pem. Client side: hosts.json (host id, name, address, pinned
certificate; the device token lives in the secret store, see secret_store.py)."""

from __future__ import annotations

import hmac
import ipaddress
import json
import re
import secrets
import threading
import time
from pathlib import Path

from ..fsutil import read_json, write_atomic
from .pairing import token_hash

DEFAULT_PORT = 8765
MIN_IDLE_MINUTES, MAX_IDLE_MINUTES = 1, 120  # 0 means never shut down
DEFAULT_IDLE_MINUTES = 10
MAX_ARGV = 40
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")


class ShareError(Exception):
    """A problem with share settings or pairing, worded for the person using the app."""


_write = write_atomic  # one definition, in fsutil


def _read(path: Path) -> dict:
    return read_json(path, {}, expect=dict)


def check_bind(addr: str) -> str:
    """A specific IP address to listen on (a LAN or Tailscale address; loopback only for tests and
    local use). Wildcards, names and empty values are refused."""
    try:
        ip = ipaddress.ip_address(str(addr).strip().strip("[]"))
    except ValueError:
        raise ShareError("Listen only on a specific address such as 192.168.1.20 or a Tailscale 100.x address.") from None
    if ip.is_unspecified:
        raise ShareError("0.0.0.0 and :: listen on every network, which this feature never does. "
                         "Pick one specific address.")
    if ip.is_multicast:
        raise ShareError("That is not a computer address.")
    return str(ip)


_DNS_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


def check_host(raw: object) -> str:
    """The address of another computer: an IP address or a valid DNS name, nothing else (no URL,
    path, port, credentials, spaces or control characters)."""
    text = str(raw or "").strip().strip("[]")
    if text:
        try:
            return str(ipaddress.ip_address(text))
        except ValueError:
            pass
        name = text[:-1] if text.endswith(".") else text
        if len(name) <= 253 and all(_DNS_LABEL.fullmatch(label) for label in name.split(".")):
            return text
    raise ShareError("Type the other computer's address as numbers (for example 100.64.1.2) or its network name.")


def check_argv(name: str, value) -> list[str]:
    if value in (None, ""):
        return []
    if (not isinstance(value, list) or len(value) > MAX_ARGV
            or not all(isinstance(x, str) and x and "\x00" not in x and len(x) <= 1000 for x in value)):
        raise ShareError(f"{name} must be a program followed by its arguments, one per item.")
    return list(value)


def check_config(patch: dict) -> dict:
    if not isinstance(patch, dict):
        raise ShareError("settings must be an object")
    out: dict = {}
    for k, v in patch.items():
        if k == "model":
            if not isinstance(v, str) or not v or len(v) > 64:
                raise ShareError("choose a model to share")
        elif k == "bind":
            if not isinstance(v, list) or not v or len(v) > 8:
                raise ShareError("choose at least one address to listen on")
            v = sorted({check_bind(a) for a in v})
        elif k == "port":
            if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 65535:
                raise ShareError("the port must be a number from 1 to 65535")
        elif k in ("wake_start", "wake_stop"):
            v = check_argv(k, v)
        elif k == "idle_minutes":
            if isinstance(v, bool) or not isinstance(v, int) or not (v == 0 or MIN_IDLE_MINUTES <= v <= MAX_IDLE_MINUTES):
                raise ShareError(f"idle time must be {MIN_IDLE_MINUTES} to {MAX_IDLE_MINUTES} minutes, or never")
        elif k == "label":
            if not isinstance(v, str) or not v.strip() or len(v) > 40:
                raise ShareError("the computer name must be 1 to 40 characters")
            v = " ".join(v.split())
        else:
            raise ShareError(f"unknown setting '{str(k)[:40]}'")
        out[k] = v
    return out


class ShareStore:
    """Host-side files."""

    def __init__(self, home: Path):
        self.dir = Path(home) / "share"
        self._lock = threading.RLock()

    # ---- settings ------------------------------------------------------------------------------------------
    def config(self) -> dict:
        raw = _read(self.dir / "share.json")
        cfg: dict = {}
        for k, v in raw.items():  # a bad saved value is dropped, the rest kept
            try:
                cfg.update(check_config({k: v}))
            except ShareError:
                continue
        cfg.setdefault("port", DEFAULT_PORT)
        cfg.setdefault("bind", [])
        cfg.setdefault("wake_start", [])
        cfg.setdefault("wake_stop", [])
        cfg.setdefault("idle_minutes", DEFAULT_IDLE_MINUTES)
        return cfg

    def save_config(self, patch: dict) -> dict:
        with self._lock:
            cfg = {**self.config(), **check_config(patch)}
            _write(self.dir / "share.json", json.dumps(cfg, indent=2, sort_keys=True) + "\n")
            return cfg

    # ---- certificate ---------------------------------------------------------------------------------------
    @property
    def cert_path(self) -> Path:
        return self.dir / "cert.pem"

    @property
    def key_path(self) -> Path:
        return self.dir / "key.pem"

    def ensure_cert(self, label: str, addresses: list[str]) -> str:
        """The certificate PEM, created on first use. It never changes after that, so clients
        keep trusting it; deleting the share folder makes a new identity (clients must pair again)."""
        from . import certs
        with self._lock:
            if self.cert_path.is_file() and self.key_path.is_file():
                return self.cert_path.read_text(encoding="ascii")
            cert_pem, key_pem = certs.generate(label, addresses)
            _write(self.key_path, key_pem)
            _write(self.cert_path, cert_pem)
            return cert_pem

    # ---- devices -----------------------------------------------------------------------------------------------
    def _devices(self) -> dict:
        d = _read(self.dir / "devices.json").get("devices")
        return d if isinstance(d, dict) else {}

    def devices(self) -> list[dict]:
        return [{"id": i, "name": str(d.get("name", "")), "paired": d.get("paired", 0)}
                for i, d in self._devices().items() if isinstance(d, dict)]

    def issue_device(self, name: str) -> tuple[str, str]:
        """A new device id and a 256-bit token; only the token's hash is stored."""
        with self._lock:
            devs = self._devices()
            device_id = secrets.token_hex(6)
            token = secrets.token_urlsafe(32)
            devs[device_id] = {"name": name, "hash": token_hash(token), "paired": int(time.time())}
            _write(self.dir / "devices.json", json.dumps({"devices": devs}, indent=2) + "\n")
            return device_id, token

    def check_token(self, token: str) -> str | None:
        """The device id this token belongs to, or None. Compares against every stored hash."""
        if not token or len(token) > 200:
            return None
        h = token_hash(token)
        found = None
        for i, d in self._devices().items():
            if isinstance(d, dict) and hmac.compare_digest(str(d.get("hash", "")), h):
                found = i
        return found

    def unpair(self, device_id: str) -> bool:
        with self._lock:
            devs = self._devices()
            if device_id not in devs:
                return False
            del devs[device_id]
            _write(self.dir / "devices.json", json.dumps({"devices": devs}, indent=2) + "\n")
            return True


class ClientStore:
    """Client-side pairing records. The token is kept by the secret store under the host id."""

    def __init__(self, home: Path, secrets_store):
        self.dir = Path(home) / "share"
        self.secrets = secrets_store
        self._lock = threading.RLock()

    def hosts(self) -> dict:
        d = _read(self.dir / "hosts.json").get("hosts")
        return d if isinstance(d, dict) else {}

    def host(self, host_id: str) -> dict | None:
        h = self.hosts().get(host_id)
        return h if isinstance(h, dict) else None

    def token(self, host_id: str) -> str:
        try:
            return self.secrets.get(host_id) or ""
        except Exception:
            return ""

    def new_id(self, label: str) -> str:
        base = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:30] or "host"
        hosts = self.hosts()
        cand, n = base, 2
        while cand in hosts:
            cand, n = f"{base}-{n}", n + 1
        return cand

    def save(self, host_id: str, record: dict, token: str) -> None:
        if not _ID.fullmatch(host_id):
            raise ShareError("bad host id")
        with self._lock:
            self.secrets.set(host_id, token)
            hosts = self.hosts()
            hosts[host_id] = record
            _write(self.dir / "hosts.json", json.dumps({"hosts": hosts}, indent=2) + "\n")

    def forget(self, host_id: str) -> None:
        with self._lock:
            hosts = self.hosts()
            hosts.pop(host_id, None)
            _write(self.dir / "hosts.json", json.dumps({"hosts": hosts}, indent=2) + "\n")
            try:
                self.secrets.delete(host_id)
            except Exception:
                pass


def valid_host_id(s: object) -> bool:
    return isinstance(s, str) and bool(_ID.fullmatch(s))
