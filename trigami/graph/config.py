"""Graph settings and where they are kept.

The settings (client ID, tenant, SharePoint switch, write folder, full-write switch) sit in the OS secret store next to the refresh
token, not in a file: a file in the config home could be edited by a command the model runs, and the write folder and the full-write
switch are safety limits that only the settings page may change. With no OS secret store there is nothing to connect with: the tool
refuses (never a file fallback).

The document is also SIGNED (build 72 review S-M1): a digest of it is stored as a signed Wisdom setting, with the same key, counter and
verification that the home-network and desktop-control switches use (`desktop/settings.py`). A document whose digest does not verify
(edited, unsigned, or an older one put back) reads as "nothing configured", never as a looser setting, and the page says to save again."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from dataclasses import dataclass, replace
from pathlib import Path

from . import GraphError

SECRET_SERVICE = "Trigami Microsoft 365"
CONFIG_NAME, TOKEN_NAME = "graph-config", "graph-token"

GUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
DOMAIN = re.compile(r"(?=.{4,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}")
TENANT_WORDS = ("common", "organizations", "consumers")
ID_CHARS = re.compile(r"[A-Za-z0-9!_\-.,=$+]{1,256}")           # drive and item IDs: no slash, no query characters, no spaces
SITE = re.compile(r"(?:[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+:/(?:sites|teams)/[A-Za-z0-9._\-]{1,128}|[A-Za-z0-9.,\-]{1,256})")

SIGN_KEY = "graph_config_digest"       # the signed Wisdom setting that holds the digest of the stored settings document

S_USER, S_OFFLINE = "User.Read", "offline_access"
S_FILES_R, S_FILES_RW = "Files.Read.All", "Files.ReadWrite.All"
S_SITES_R, S_SITES_RW = "Sites.Read.All", "Sites.ReadWrite.All"
S_MAIL_R, S_MAIL_RW, S_MAIL_SEND = "Mail.Read", "Mail.ReadWrite", "Mail.Send"
S_CAL_R, S_CAL_RW = "Calendars.Read", "Calendars.ReadWrite"
S_CHAT_R, S_CHAT_SEND = "Chat.Read", "ChatMessage.Send"
S_TEAM_R, S_CHANNEL_R = "Team.ReadBasic.All", "Channel.ReadBasic.All"
S_CHMSG_R, S_CHMSG_SEND = "ChannelMessage.Read.All", "ChannelMessage.Send"   # reading channel messages needs ADMIN consent (Microsoft Learn)
LEVELS = ("", "read", "full")        # a Microsoft 365 area (mail, calendar, Teams): off, read only, or read and act


def valid_id(v: object) -> bool:
    """A drive or item ID: the allowed characters, and not made only of dots ('.', '..' name a folder, not an item)."""
    return isinstance(v, str) and bool(ID_CHARS.fullmatch(v)) and v.strip(".") != ""


@dataclass(frozen=True)
class GraphConfig:
    client_id: str = ""
    tenant: str = "organizations"
    sharepoint: bool = False
    write_drive: str = ""        # the write folder: drive ID, item ID and the path shown to the person (the path is never used for a decision)
    write_item: str = ""
    write_path: str = ""
    write_on_sharepoint: bool = False
    full_write: bool = False
    mail: str = ""               # "" off, "read", "full" (drafts and sends). Set only on the settings page, never by the model.
    calendar: str = ""
    teams: str = ""

    @property
    def can_write(self) -> bool:
        return self.full_write or bool(self.write_drive and self.write_item)

    def to_doc(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}

    @staticmethod
    def from_doc(doc: object) -> "GraphConfig":
        if not isinstance(doc, dict):
            return GraphConfig()
        try:
            return validate(doc, GraphConfig())
        except GraphError:
            return GraphConfig()   # a damaged record reads as "nothing configured", never as a looser one


def _flag(doc: dict, key: str, old: bool) -> bool:
    if key not in doc:
        return old
    if not isinstance(doc[key], bool):
        raise GraphError(f"{key.replace('_', ' ')} must be on or off", "bad_settings")
    return doc[key]


def validate(doc: dict, base: GraphConfig) -> GraphConfig:
    """`base` with the fields of `doc` applied, each checked strictly. Raises GraphError with a plain sentence."""
    c = base
    if "client_id" in doc:
        v = doc["client_id"]
        if not isinstance(v, str) or not (v == "" or GUID.fullmatch(v.strip())):
            raise GraphError("The client ID is the Application (client) ID of your app registration: a GUID such as "
                             "00000000-0000-0000-0000-000000000000.", "bad_settings")
        c = replace(c, client_id=v.strip().lower())
    if "tenant" in doc:
        v = doc["tenant"]
        v = v.strip() if isinstance(v, str) else ""
        if not (v.lower() in TENANT_WORDS or GUID.fullmatch(v) or DOMAIN.fullmatch(v)):
            raise GraphError("The tenant is common, organizations, consumers, a tenant ID (a GUID) or a verified domain such as contoso.com.",
                             "bad_settings")
        c = replace(c, tenant=v.lower())
    c = replace(c, sharepoint=_flag(doc, "sharepoint", c.sharepoint), full_write=_flag(doc, "full_write", c.full_write),
                write_on_sharepoint=_flag(doc, "write_on_sharepoint", c.write_on_sharepoint))
    for key in ("write_drive", "write_item"):
        if key in doc:
            v = doc[key]
            if not isinstance(v, str) or not (v == "" or valid_id(v)):
                raise GraphError("A drive or item ID has letters, digits and a few marks only.", "bad_settings")
            c = replace(c, **{key: v})
    for key in ("mail", "calendar", "teams"):
        if key in doc:
            v = doc[key]
            if v not in LEVELS:
                raise GraphError(f"{key.capitalize()} is off, read or full.", "bad_settings")
            c = replace(c, **{key: v})
    if "write_path" in doc:
        v = doc["write_path"]
        if not isinstance(v, str) or len(v) > 400 or any(ord(ch) < 32 for ch in v):
            raise GraphError("The write folder's display path is not valid.", "bad_settings")
        c = replace(c, write_path=v)
    if bool(c.write_drive) != bool(c.write_item):
        raise GraphError("A write folder needs both its drive and its item.", "bad_settings")
    if c.sharepoint and c.tenant == "consumers":
        raise GraphError("SharePoint needs a work or school account; the tenant 'consumers' is for personal accounts.", "bad_settings")
    if c.teams and c.tenant == "consumers":
        raise GraphError("Teams needs a work or school account; the tenant 'consumers' is for personal accounts.", "bad_settings")
    return c


def required_scopes(c: GraphConfig) -> tuple[str, ...]:
    """The delegated permissions the sign-in must be granted for these settings.
    Read only: Files.Read.All. A write folder or full write: Files.ReadWrite.All instead. SharePoint on: Sites.Read.All too, and
    Sites.ReadWrite.All instead when the write folder is on a SharePoint site (or full write is on)."""
    scopes = [S_USER, S_OFFLINE, S_FILES_RW if c.can_write else S_FILES_R]
    if c.sharepoint:
        scopes.append(S_SITES_RW if (c.full_write or (c.write_drive and c.write_on_sharepoint)) else S_SITES_R)
    # Mail, calendar and Teams: each area asks for its own smallest set (the sign-in is asked again when an area is turned on or up).
    if c.mail:
        scopes += [S_MAIL_RW, S_MAIL_SEND] if c.mail == "full" else [S_MAIL_R]
    if c.calendar:
        scopes.append(S_CAL_RW if c.calendar == "full" else S_CAL_R)
    if c.teams:
        scopes += [S_CHAT_R, S_TEAM_R, S_CHANNEL_R, S_CHMSG_R]
        if c.teams == "full":
            scopes += [S_CHAT_SEND, S_CHMSG_SEND]
    return tuple(scopes)


def scope_set(text: object) -> set[str]:
    """Granted scopes from a token response, lower-cased, without the resource prefix."""
    return {s.rsplit("/", 1)[-1].lower() for s in str(text or "").split()}


def covers(granted: set[str], need: str) -> bool:
    """Whether `granted` has `need` (a ReadWrite grant also covers the matching Read one)."""
    n = need.lower()
    if n in granted:
        return True
    if ".read." in n:
        return n.replace(".read.", ".readwrite.") in granted
    if n.endswith(".read"):                      # Mail.Read, Calendars.Read, Chat.Read: the ReadWrite grant covers them
        return n + "write" in granted
    return False


# ---- the signature on the stored document ----------------------------------------------------------------------------
def config_digest(doc: object) -> str:
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str).encode("ascii")).hexdigest()


def sign_config(home, doc: dict) -> None:
    """Store the digest of `doc` as a signed setting (signed with the Wisdom key; the counter makes an older one unusable). Raises on failure."""
    from ..wisdom import Wisdom
    w = Wisdom(home)
    with w._txn() as c:
        w._put_signed(c, SIGN_KEY, config_digest(doc))


def config_verified(home, doc: object) -> bool:
    """True only when `doc` is exactly the document last signed. Never raises: any problem reads as not verified."""
    try:
        from ..wisdom import Wisdom, read_signed
        with Wisdom(home)._conn() as c:
            value, tampered = read_signed(c, SIGN_KEY, True)
        if tampered or value is None or value != config_digest(doc):
            return False
        # (build 72) The signature alone does not tell an older copy put back after a restart: the tripwire's record of the last signature
        # the person saved must agree, and the key must not be held as changed outside Trigami.
        from .. import tripwire
        held = tripwire.held(home, "setting")
        if SIGN_KEY in held or tripwire.HOLD_ALL in held:
            return False
        blessed = tripwire.blessed_value(home, "setting", SIGN_KEY)
        return blessed == value
    except Exception:  # noqa: BLE001
        return False


# ---- the OS secret store ------------------------------------------------------------------------------------------
_store_override: list = []
_memory: dict[str, object] = {}
_real: dict[str, object] = {}
_lock = threading.Lock()


def use_store(store) -> None:
    """Tests install a fake store (or None for "no OS secret store")."""
    _store_override[:] = [store]


class _MemoryStore:
    def __init__(self):
        self.d: dict[str, str] = {}

    def get(self, a):
        return self.d.get(a)

    def set(self, a, v):
        self.d[a] = v

    def delete(self, a):
        self.d.pop(a, None)


def open_store(home):
    """The OS secret store, or None when this computer has none (never a file). A test process (TRIGAMI_TEST_MEMORY_STORE, set by the
    suite and ignored by a packaged build) gets an in-memory stand-in, never the real Credential Manager."""
    if _store_override:
        return _store_override[0]
    try:
        from ..frozen import is_frozen
        frozen = bool(is_frozen())
    except Exception:  # noqa: BLE001
        frozen = True
    if os.environ.get("TRIGAMI_TEST_MEMORY_STORE") and not frozen:
        with _lock:
            return _memory.setdefault(str(Path(home).resolve()), _MemoryStore())
    key = str(Path(home).resolve())
    with _lock:
        if key in _real:
            return _real[key]
    from ..share.secret_store import default_store   # probes the OS store with a throwaway entry: do that once per process, not per call
    store = default_store(Path(home) / "graph", service=SECRET_SERVICE, allow_file=False)
    if store is not None:
        with _lock:
            _real[key] = store
    return store


def open_vault(home):
    """The chunked document store (a Microsoft refresh token can pass Credential Manager's per-entry limit), or None without an OS store."""
    st = open_store(home)
    if st is None:
        return None
    from ..providers.chatgpt_auth import Vault
    return Vault(st)
