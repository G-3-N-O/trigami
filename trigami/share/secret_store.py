"""Where a paired computer keeps its device token: the OS secret store when there is one, else a
private file in the config home. Never models.toml, never a log. The interface is tiny so tests
can swap in a fake."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

SERVICE = "Trigami share"
PROBE_ACCOUNT = "__probe__"


class FileSecrets:
    """Owner-only JSON file (mode 0600 where the OS honors it) in the config home's share folder."""

    kind = "file"

    def __init__(self, path: Path):
        self.path = Path(path)

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + f".tmp-{os.getpid()}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data))
        os.replace(tmp, self.path)

    def get(self, account: str) -> str | None:
        v = self._load().get(account)
        return v if isinstance(v, str) else None

    def set(self, account: str, value: str) -> None:
        data = self._load()
        data[account] = value
        self._save(data)

    def delete(self, account: str) -> None:
        data = self._load()
        if data.pop(account, None) is not None:
            self._save(data)


class WindowsCredentials:
    """Windows Credential Manager through ctypes (no extra package)."""

    kind = "windows-credential-manager"

    def __init__(self, service: str = SERVICE):
        import ctypes
        from ctypes import wintypes
        self.ct, self.wt = ctypes, wintypes
        self.service = service

        class CREDENTIAL(ctypes.Structure):
            _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                        ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME),
                        ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                        ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD),
                        ("Attributes", ctypes.c_void_p), ("TargetAlias", wintypes.LPWSTR),
                        ("UserName", wintypes.LPWSTR)]
        self.CRED = CREDENTIAL
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        adv.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(CREDENTIAL))]
        adv.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIAL), wintypes.DWORD]
        adv.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        adv.CredFree.argtypes = [ctypes.c_void_p]
        self.adv = adv

    def _target(self, account: str) -> str:
        return f"{self.service}:{account}"

    def get(self, account: str) -> str | None:
        ct = self.ct
        ptr = ct.POINTER(self.CRED)()
        if not self.adv.CredReadW(self._target(account), 1, 0, ct.byref(ptr)):
            return None
        try:
            c = ptr.contents
            raw = ct.string_at(c.CredentialBlob, c.CredentialBlobSize)
            return raw.decode("utf-16-le")
        finally:
            self.adv.CredFree(ptr)

    def set(self, account: str, value: str) -> None:
        ct = self.ct
        blob = value.encode("utf-16-le")
        buf = (ct.c_ubyte * len(blob)).from_buffer_copy(blob)
        cred = self.CRED()
        cred.Type = 1  # CRED_TYPE_GENERIC
        cred.TargetName = self._target(account)
        cred.CredentialBlobSize = len(blob)
        cred.CredentialBlob = ct.cast(buf, ct.POINTER(ct.c_ubyte))
        cred.Persist = 2  # CRED_PERSIST_LOCAL_MACHINE
        cred.UserName = "trigami"
        if not self.adv.CredWriteW(ct.byref(cred), 0):
            raise OSError(f"could not save to Windows Credential Manager (error {ct.get_last_error()})")

    def delete(self, account: str) -> None:
        self.adv.CredDeleteW(self._target(account), 1, 0)


class KeyringSecrets:
    kind = "keyring"

    def __init__(self, keyring, service: str = SERVICE):
        self.kr = keyring
        self.service = service

    def get(self, account: str) -> str | None:
        return self.kr.get_password(self.service, account)

    def set(self, account: str, value: str) -> None:
        self.kr.set_password(self.service, account, value)

    def delete(self, account: str) -> None:
        try:
            self.kr.delete_password(self.service, account)
        except Exception:
            pass


class LayeredSecrets:
    """The OS store first, the private file second. A token saved through the file in a session where
    the OS store was unusable (an SSH logon with no DPAPI profile) is found from any other session and
    moved into the OS store the first time it is read where the OS store works."""

    def __init__(self, primary, fallback):
        self.primary, self.fallback = primary, fallback
        self.kind = primary.kind

    def get(self, account: str) -> str | None:
        try:
            v = self.primary.get(account)
        except Exception:
            v = None
        if v:
            return v
        v = self.fallback.get(account)
        if not v:
            return None
        try:
            self.primary.set(account, v)
            if self.primary.get(account) == v:
                self.fallback.delete(account)
        except Exception:
            pass  # OS store not usable in this session: keep the file copy
        return v

    def set(self, account: str, value: str) -> None:
        self.primary.set(account, value)
        try:
            self.fallback.delete(account)
        except Exception:
            pass

    def delete(self, account: str) -> None:
        try:
            self.primary.delete(account)
        finally:
            self.fallback.delete(account)


def keyring_is_os_store(backend) -> bool:
    """False for plain-text or low-priority keyring backends (keyrings.alt, priority below 1): those are not an
    OS store."""
    if type(backend).__module__.startswith("keyrings.alt"):
        return False
    try:
        return float(getattr(backend, "priority", 1)) >= 1
    except (TypeError, ValueError):
        return False


def default_store(share_dir: Path, *, service: str = SERVICE, allow_file: bool = True):
    """The best store this machine has, probed with a throwaway write so a broken backend (a
    service session with no profile, a headless Linux box) falls back to the private file.
    With `allow_file=False` (sign-in tokens) there is no file fallback: None means no OS store."""
    fallback = FileSecrets(Path(share_dir) / "client-secrets.json") if allow_file else None
    candidates = []
    if sys.platform == "win32":
        candidates.append(lambda: WindowsCredentials(service) if service != SERVICE else WindowsCredentials())
    else:
        def kr():
            import keyring
            from keyring.backends import fail
            backend = keyring.get_keyring()
            if isinstance(backend, fail.Keyring):
                raise RuntimeError("no keyring backend")
            if not allow_file and not keyring_is_os_store(backend):
                raise RuntimeError("keyring backend is not an OS store")
            return KeyringSecrets(keyring, service)
        candidates.append(kr)
    for make in candidates:
        try:
            store = make()
            store.set(PROBE_ACCOUNT, "x")  # host ids are [a-z0-9-], so this can never be one
            ok = store.get(PROBE_ACCOUNT) == "x"
            store.delete(PROBE_ACCOUNT)
            if ok:
                return LayeredSecrets(store, fallback) if fallback is not None else store
        except Exception:
            continue
    return fallback
