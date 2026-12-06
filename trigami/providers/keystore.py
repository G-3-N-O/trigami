"""API keys the user pasted into Settings -> Models. They live only in the OS secret store (account
`api-key:<ENV NAME>`), never in a file, the registry, a log or an environment variable. When this computer has no
OS store the key cannot be saved here: the user sets the environment variable instead. Nothing here prints a key.
A stored key is sent only to its preset's own host (ALLOWED_HOSTS). A model's shell command that touches the
credential store always asks first (policy `locked.secret_store`)."""

from __future__ import annotations

import threading

SERVICE = "Trigami keys"
# The only variable names that may hold a pasted key, each with the one host that key may be sent to.
# A value starting with "." is a suffix (a provider with one host per account); anything else is an exact host.
ALLOWED_HOSTS = {"ANTHROPIC_API_KEY": "api.anthropic.com", "OPENAI_API_KEY": "api.openai.com",
                 "OPENROUTER_API_KEY": "openrouter.ai", "GEMINI_API_KEY": "generativelanguage.googleapis.com",
                 "MISTRAL_API_KEY": "api.mistral.ai", "DEEPSEEK_API_KEY": "api.deepseek.com",
                 "GROQ_API_KEY": "api.groq.com", "XAI_API_KEY": "api.x.ai",
                 "DASHSCOPE_API_KEY": ("dashscope-intl.aliyuncs.com", ".ap-southeast-1.maas.aliyuncs.com")}
_lock = threading.Lock()
_store = None
_probed = False


def _account(env: str) -> str:
    return f"api-key:{env}"


def store():
    """The OS secret store for pasted keys, or None when there is none (never a file). Probed once."""
    global _store, _probed
    with _lock:
        if not _probed:
            try:
                from ..config import config_home
                from ..share.secret_store import default_store
                _store = default_store(config_home() / "keys", service=SERVICE, allow_file=False)
            except Exception:
                _store = None
            _probed = True
        return _store


def use_store(fake, *, probed: bool = True) -> None:
    """Tests install a fake store (or None for "this computer has no OS store")."""
    global _store, _probed
    with _lock:
        _store, _probed = fake, probed


# ---- the login vault's store (build 69, package B5) -------------------------------------------------------------------------
# Saved logins live in Windows Credential Manager ONLY, under their own service name so API-key code and vault code can never read
# each other's records. No file fallback, no keyring: on any other store the vault cannot be turned on (rule V-S2).
VAULT_SERVICE = "Trigami vault"
VAULT_KIND = "windows-credential-manager"
_vstore = None
_vprobed = False


class _MemoryVault:
    """The test-suite stand-in for the vault store (TRIGAMI_TEST_MEMORY_STORE): process memory only."""
    kind = VAULT_KIND

    def __init__(self):
        self.d: dict[str, str] = {}

    def get(self, account):
        return self.d.get(account)

    def set(self, account, value):
        self.d[account] = value

    def delete(self, account):
        self.d.pop(account, None)

    def list_accounts(self, prefix):
        return [a for a in self.d if a.startswith(prefix)]


def _packaged() -> bool:
    """True in a packaged build. frozen.is_frozen() also sees Nuitka (which never sets sys.frozen); unknown counts as packaged."""
    try:
        from ..frozen import is_frozen
        return bool(is_frozen())
    except Exception:
        return True


def vault_store():
    """The Windows Credential Manager store for saved logins, or None (never a file). Probed once with a throwaway record."""
    global _vstore, _vprobed
    with _lock:
        if not _vprobed:
            try:
                import os
                import sys
                if os.environ.get("TRIGAMI_TEST_MEMORY_STORE") and not _packaged():
                    # set by the test suite (conftest.py); a packaged build ignores it. A test or a test-started app never touches the
                    # real Credential Manager: it gets an in-memory store with the same shape (and no records of anyone's).
                    _vstore, _vprobed = _MemoryVault(), True
                    return _vstore
                if sys.platform != "win32":
                    raise RuntimeError("not Windows")
                from ..share.secret_store import WindowsCredentials
                st = WindowsCredentials(VAULT_SERVICE)
                st.set("__probe__", "x")
                ok = st.get("__probe__") == "x"
                st.delete("__probe__")
                _vstore = st if ok else None
            except Exception:
                _vstore = None
            _vprobed = True
        return _vstore


def use_vault_store(fake, *, probed: bool = True) -> None:
    """Tests install a fake store (an object with get/set/delete, `kind`, and `list_accounts(prefix)`), or None."""
    global _vstore, _vprobed
    with _lock:
        _vstore, _vprobed = fake, probed


def vault_available() -> bool:
    st = vault_store()
    return st is not None and getattr(st, "kind", "") == VAULT_KIND


def vault_accounts(prefix: str) -> list[str]:
    """Names (account part only) of the vault records whose account starts with `prefix`. Names only: no record body is ever read here
    (rule V-S3). [] when there is no store or the listing fails."""
    st = vault_store()
    if st is None:
        return []
    try:
        fn = getattr(st, "list_accounts", None)
        if callable(fn):
            return [str(a) for a in fn(prefix)]
        return _enumerate_windows(st, prefix)
    except Exception:
        return []


def _enumerate_windows(st, prefix: str) -> list[str]:
    ct, wt, adv = st.ct, st.wt, st.adv
    adv.CredEnumerateW.argtypes = [wt.LPCWSTR, wt.DWORD, ct.POINTER(wt.DWORD), ct.POINTER(ct.POINTER(ct.POINTER(st.CRED)))]
    adv.CredEnumerateW.restype = wt.BOOL
    count = wt.DWORD(0)
    arr = ct.POINTER(ct.POINTER(st.CRED))()
    head = f"{st.service}:"
    if not adv.CredEnumerateW(head + prefix + "*", 0, ct.byref(count), ct.byref(arr)):
        return []
    out = []
    try:
        for i in range(count.value):
            name = arr[i].contents.TargetName  # the target name only: the blob is never touched
            if isinstance(name, str) and name.startswith(head):
                out.append(name[len(head):])
    finally:
        adv.CredFree(arr)
    return out


def host_allowed(env: str, base_url: str) -> bool:
    """True when `base_url` points at the preset's own host, the only place a stored key is ever sent."""
    from urllib.parse import urlsplit
    try:
        host = (urlsplit(base_url).hostname or "").lower()
    except ValueError:
        return False
    allowed = ALLOWED_HOSTS.get(env, ())
    if isinstance(allowed, str):
        allowed = (allowed,)
    return bool(host) and any(host == a or (a.startswith(".") and host.endswith(a) and len(host) > len(a))
                              for a in allowed)


def get(env: str) -> str:
    st = store()
    if st is None or not env:
        return ""
    try:
        return st.get(_account(env)) or ""
    except Exception:
        return ""


def has(env: str) -> bool:
    return bool(get(env))


def put(env: str, value: str) -> None:
    st = store()
    if st is None:
        raise RuntimeError("no OS secret store")
    st.set(_account(env), value)


def remove(env: str) -> None:
    st = store()
    if st is not None:
        st.delete(_account(env))
