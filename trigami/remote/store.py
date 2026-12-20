"""Network machines the user added by hand (ARCHITECTURE 1.21).

`<config home>/remote/hosts.json` holds each host: name, address, port, account, how to sign in
(a key file path, the SSH agent, or a password kept in the OS secret store), the per-host policy
and the pinned SSH host key (public data). No secret VALUE is ever in the file: a password lives
in the secret store under `remote:password:<name>`. The file is inside the config home, so the
hard-deny set keeps every tool away from it. Everything is off until the user adds a host, pins
its host key and turns it on."""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass, replace
from pathlib import Path

from ..fsutil import read_json, write_atomic
from . import rules

NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
ADDRESS_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.:\-]{0,252}")
ACCOUNT_RE = re.compile(r"[A-Za-z0-9._\\][A-Za-z0-9._\\\-]{0,63}")
AUTH_MODES = ("key", "agent", "password")
ACCESS_MODES = ("ro", "rw")
CONFIRM_MODES = ("ask", "allow")
OS_KINDS = ("", "posix", "windows")
MAX_HOSTS = 20
MAX_ROOTS = 20
HOST_KEYS = {"address", "port", "account", "auth", "key_path", "os", "access", "roots", "confirm", "reboot_allowed", "whole_machine", "require_admin"}
_STORED = HOST_KEYS | {"enabled", "pin"}


class RemoteConfigError(Exception):
    """A bad host setting, worded for the person using the app."""


def remote_dir(home: Path) -> Path:
    return Path(home) / "remote"


def hosts_path(home: Path) -> Path:
    return remote_dir(home) / "hosts.json"


def password_account(name: str) -> str:
    return f"remote:password:{name}"


@dataclass(frozen=True)
class Pin:
    key_type: str  # ssh-ed25519, ecdsa-sha2-nistp256, ssh-rsa ...
    key_b64: str  # the public host key
    fingerprint: str  # SHA256:...


@dataclass(frozen=True)
class Host:
    name: str
    address: str
    account: str
    port: int = 22
    auth: str = "key"
    key_path: str = ""
    os: str = ""  # "" until the first successful test says
    access: str = "ro"
    roots: tuple[str, ...] = ()  # canonical remote folders the file tools may use
    confirm: str = "ask"
    reboot_allowed: bool = False
    enabled: bool = False
    pin: Pin | None = None
    whole_machine: bool = False
    require_admin: bool = False

    @property
    def file_roots(self) -> tuple[str, ...]:
        """Keep the saved folders for switching back. Expand only a tested OS."""
        if not self.whole_machine:
            return self.roots
        if self.os == "windows":
            return tuple(f"/{letter}:/" for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ")
        return ("/",) if self.os == "posix" else ()

    @property
    def windows(self) -> bool | None:
        return None if not self.os else self.os == "windows"

    def label(self) -> str:
        return f"{self.name} as {self.account}"

    def public(self) -> dict:
        """Everything the screens may show. No secret exists in a Host."""
        return {"name": self.name, "address": self.address, "port": self.port, "account": self.account,
                "auth": self.auth, "key_path": self.key_path, "os": self.os, "access": self.access,
                "roots": list(self.roots), "confirm": self.confirm, "reboot_allowed": self.reboot_allowed,
                "whole_machine": self.whole_machine, "require_admin": self.require_admin,
                "enabled": self.enabled,
                "pin": ({"key_type": self.pin.key_type, "fingerprint": self.pin.fingerprint} if self.pin else None)}


def _write(path: Path, text: str) -> None:
    """Replace one of the remote files. Build 66 (D2): the change is Trigami's own, so the tripwire records it."""
    from .. import tripwire
    with tripwire.writing(path.parent.parent, ("remote", "machine")):
        write_atomic(path, text)


def _clean_str(value, what: str, limit: int = 300) -> str:
    if not isinstance(value, str) or len(value) > limit or rules._CTRL.search(value):
        raise RemoteConfigError(f"{what} is not usable")
    return value.strip()


def _roots(value, windows: bool | None) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or len(value) > MAX_ROOTS:
        raise RemoteConfigError(f"folders must be a list of at most {MAX_ROOTS} full paths")
    out: list[str] = []
    for item in value:
        canon, why = rules.normalize_path(item, windows)
        if not canon:
            raise RemoteConfigError(f"folder '{str(item)[:60]}': {why}")
        if canon == "/" or re.fullmatch(r"/[A-Z]:/", canon):
            raise RemoteConfigError("a whole-machine folder is not allowed; pick a specific folder")
        if canon not in out:
            out.append(canon)
    return tuple(out)


def validate(name: str, fields: dict, old: Host | None) -> Host:
    """Build a Host from the fields of a PUT, starting from `old`. Raises RemoteConfigError."""
    if not NAME_RE.fullmatch(name or ""):
        raise RemoteConfigError("the name must be lowercase letters, digits and dashes (up to 40)")
    unknown = set(fields) - HOST_KEYS
    if unknown:
        raise RemoteConfigError(f"unknown setting '{sorted(unknown)[0][:40]}'")
    base = old or Host(name=name, address="", account="")
    data = {k: fields.get(k, getattr(base, k)) for k in HOST_KEYS}
    address = _clean_str(data["address"], "the address", 253)
    if not ADDRESS_RE.fullmatch(address):
        raise RemoteConfigError("the address must be a host name or IP address")
    account = _clean_str(data["account"], "the account", 64)
    if not ACCOUNT_RE.fullmatch(account):
        raise RemoteConfigError("the account name is not usable")
    port = data["port"]
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise RemoteConfigError("the port must be a number from 1 to 65535")
    auth = data["auth"]
    if auth not in AUTH_MODES:
        raise RemoteConfigError("sign-in must be a key file, the SSH agent or a password")
    key_path = _clean_str(data["key_path"] or "", "the key file", 500) if auth == "key" else ""
    if auth == "key":
        if not key_path:
            raise RemoteConfigError("give the full path of the key file")
        if not os.path.isabs(key_path) or key_path.startswith(("\\\\", "//")):
            raise RemoteConfigError("the key file must be a full path on this computer")
    kind = data["os"]
    if kind not in OS_KINDS:
        raise RemoteConfigError("the system must be posix or windows")
    access = data["access"]
    if access not in ACCESS_MODES:
        raise RemoteConfigError("access must be ro (read only) or rw (read and write)")
    confirm = data["confirm"]
    if confirm not in CONFIRM_MODES:
        raise RemoteConfigError("confirm must be ask or allow")
    reboot = data["reboot_allowed"]
    if not isinstance(reboot, bool):
        raise RemoteConfigError("reboot_allowed must be true or false")
    whole, admin = data["whole_machine"], data["require_admin"]
    if type(whole) is not bool or type(admin) is not bool:
        raise RemoteConfigError("whole_machine and require_admin must be true or false")
    if admin and access != "rw":
        raise RemoteConfigError("Administrator requires read and write access")
    roots = _roots(data["roots"], None if not kind else kind == "windows")
    return replace(base, name=name, address=address, port=port, account=account, auth=auth, key_path=key_path,
                   os=kind, access=access, roots=roots, confirm=confirm, reboot_allowed=reboot,
                   whole_machine=whole, require_admin=admin)


class HostStore:
    def __init__(self, home: Path):
        self.home = Path(home)
        self.path = hosts_path(home)
        self._lock = threading.RLock()

    # ---- reading -----------------------------------------------------------------------
    def _load(self) -> dict[str, Host]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            raise RemoteConfigError("the machines file could not be read") from None
        hosts = raw.get("hosts") if isinstance(raw, dict) else None
        if not isinstance(hosts, dict):
            return {}
        out: dict[str, Host] = {}
        for name, item in hosts.items():
            if not isinstance(item, dict) or not NAME_RE.fullmatch(str(name)):
                continue
            try:
                h = validate(name, {k: v for k, v in item.items() if k in HOST_KEYS}, None)
            except RemoteConfigError:
                continue  # a damaged entry is left out, not trusted
            pin = item.get("pin")
            if isinstance(pin, dict) and all(isinstance(pin.get(k), str) and pin.get(k) for k in ("key_type", "key_b64", "fingerprint")):
                h = replace(h, pin=Pin(pin["key_type"], pin["key_b64"], pin["fingerprint"]))
            enabled = item.get("enabled") is True and h.pin is not None
            out[name] = replace(h, enabled=enabled)
        return out

    def hosts(self) -> dict[str, Host]:
        with self._lock:
            return self._load()

    def get(self, name: str) -> Host | None:
        return self.hosts().get(name)

    def enabled(self) -> dict[str, Host]:
        out = {n: h for n, h in self.hosts().items() if h.enabled and h.pin is not None}
        if out:
            from .. import tripwire  # build 66 (D2): a machine switched on outside Trigami is not used until the user says so
            home = self.path.parent.parent
            gone = tripwire.held(home, "machine")
            out = {} if tripwire.HOLD_ALL in gone else {n: h for n, h in out.items() if n not in gone}
        return out

    # ---- writing -----------------------------------------------------------------------
    def _save(self, hosts: dict[str, Host]) -> None:
        data = {"version": 1, "hosts": {}}
        for n, h in sorted(hosts.items()):
            item = {k: getattr(h, k) for k in sorted(HOST_KEYS)}
            # Do not change the signed contents of unrelated legacy entries.
            for option in ("whole_machine", "require_admin"):
                if not item[option]:
                    del item[option]
            item["roots"] = list(h.roots)
            item["enabled"] = h.enabled
            if h.pin:
                item["pin"] = {"key_type": h.pin.key_type, "key_b64": h.pin.key_b64, "fingerprint": h.pin.fingerprint}
            data["hosts"][n] = item
        _write(self.path, json.dumps(data, indent=2, sort_keys=True) + "\n")

    def put(self, name: str, fields: dict) -> Host:
        with self._lock:
            hosts = self._load()
            old = hosts.get(name)
            if old is None and len(hosts) >= MAX_HOSTS:
                raise RemoteConfigError(f"at most {MAX_HOSTS} machines")
            h = validate(name, fields, old)
            if old is not None:
                moved = (h.address, h.port) != (old.address, old.port)
                signin = (h.account, h.auth, h.key_path) != (old.account, old.auth, old.key_path)
                wider = ((h.whole_machine and not old.whole_machine)
                         or h.require_admin != old.require_admin
                         or (old.whole_machine and not h.whole_machine and old.access == "ro")
                         or (h.whole_machine and h.access == "rw" and old.access == "ro"))
                if moved:
                    h = replace(h, pin=None, enabled=False)  # a different machine must be trusted again
                elif signin or wider or h.os != old.os:
                    h = replace(h, enabled=False)  # require an explicit turn-on after wider access or a login change
                else:
                    h = replace(h, enabled=old.enabled, pin=old.pin)
            hosts[name] = h
            self._save(hosts)
            return h

    def set_enabled(self, name: str, enabled: bool, *, checked: Host | None = None) -> Host:
        with self._lock:
            hosts = self._load()
            h = hosts.get(name)
            if h is None:
                raise RemoteConfigError("no such machine")
            if enabled and h.pin is None:
                raise RemoteConfigError("test the machine and accept its fingerprint first")
            if (checked is not None or (enabled and h.require_admin)) and checked != h:
                raise RemoteConfigError("machine settings changed or administrator access was not checked. Test again.")
            if enabled and h.whole_machine and not h.os:
                raise RemoteConfigError("test this machine first to identify its operating system")
            hosts[name] = replace(h, enabled=bool(enabled))
            self._save(hosts)
            return hosts[name]

    def set_pin(self, name: str, pin: Pin | None, os_kind: str | None = None, *, checked: Host | None = None) -> Host:
        with self._lock:
            hosts = self._load()
            h = hosts.get(name)
            if h is None:
                raise RemoteConfigError("no such machine")
            if checked is not None and h != checked:
                raise RemoteConfigError("Machine settings changed during sign-in. Test again.")
            h = replace(h, pin=pin, enabled=h.enabled and pin is not None)
            if os_kind in ("posix", "windows") and not h.os:
                h = replace(h, os=os_kind)
            hosts[name] = h
            self._save(hosts)
            return h

    def set_os(self, name: str, os_kind: str, *, checked: Host | None = None) -> None:
        with self._lock:
            hosts = self._load()
            h = hosts.get(name)
            if checked is not None and h != checked:
                raise RemoteConfigError("Machine settings changed during sign-in. Test again.")
            if h is not None and os_kind in ("posix", "windows") and h.os != os_kind:
                # roots were validated for the old guess; re-validate them for the real system
                try:
                    roots = _roots([r.lstrip("/") if os_kind == "windows" and r[:1] == "/" and r[2:3] == ":" else r
                                    for r in h.roots], os_kind == "windows")
                except RemoteConfigError:
                    roots = h.roots
                hosts[name] = replace(h, os=os_kind, roots=roots)
                self._save(hosts)

    def remove(self, name: str) -> None:
        with self._lock:
            hosts = self._load()
            if hosts.pop(name, None) is not None:
                self._save(hosts)


def credential_files(home: Path) -> list[str]:
    """Key file paths of the configured hosts (enabled or not), for the hard-deny set. Reads the
    file directly and tolerates any damage, because HardDeny.build must never fail."""
    try:
        raw = json.loads(hosts_path(home).read_text(encoding="utf-8"))
        hosts = raw.get("hosts", {})
        return [h["key_path"] for h in hosts.values()
                if isinstance(h, dict) and isinstance(h.get("key_path"), str) and h["key_path"]]
    except (OSError, ValueError, AttributeError, TypeError):
        return []


def has_hosts(home: Path) -> bool:
    try:
        raw = json.loads(hosts_path(home).read_text(encoding="utf-8"))
        return bool(raw.get("hosts"))
    except (OSError, ValueError, AttributeError):
        return False


# ---- machine settings (build 61, item 3) -----------------------------------------------------------------
def settings_path(home: Path) -> Path:
    return remote_dir(home) / "settings.json"


def read_settings(home: Path) -> dict:
    """{"allow_remote_enable": bool}. Anything unreadable or odd means the safe value: off."""
    try:
        raw = json.loads(settings_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    on = isinstance(raw, dict) and raw.get("allow_remote_enable") is True
    if on:
        from .. import tripwire  # build 66 (D2): a switch turned on outside Trigami reads as off
        on = tripwire.remote_flag(home, "allow_remote_enable", on)
    return {"allow_remote_enable": on}


def _raw_settings(home: Path) -> dict:
    return read_json(settings_path(home), {}, expect=dict)


_settings_lock = __import__("threading").Lock()  # review L3: the two writers re-read and write under one lock


def write_settings(home: Path, allow_remote_enable: bool) -> dict:
    with _settings_lock:
        return _write_settings(home, allow_remote_enable)


def _write_settings(home: Path, allow_remote_enable: bool) -> dict:
    keep = {"allow_remote_wisdom": True} if read_wisdom_setting(home) else {}
    _write(settings_path(home), json.dumps({"version": 1, "allow_remote_enable": bool(allow_remote_enable), **keep}, indent=2) + "\n")
    return read_settings(home)


def read_wisdom_setting(home: Path) -> bool:
    """Build 62: "Allow approving lessons from other devices". Off unless the file says exactly true; anything unreadable means off."""
    on = _raw_settings(home).get("allow_remote_wisdom") is True
    if on:
        from .. import tripwire  # build 66 (D2): a switch turned on outside Trigami reads as off
        on = tripwire.remote_flag(home, "allow_remote_wisdom", on)
    return on


def write_wisdom_setting(home: Path, on: bool) -> bool:
    with _settings_lock:
        return _write_wisdom_setting(home, on)


def _write_wisdom_setting(home: Path, on: bool) -> bool:
    keep = {"allow_remote_enable": True} if read_settings(home)["allow_remote_enable"] else {}
    _write(settings_path(home), json.dumps({"version": 1, **keep, **({"allow_remote_wisdom": True} if on else {})}, indent=2) + "\n")
    return read_wisdom_setting(home)
