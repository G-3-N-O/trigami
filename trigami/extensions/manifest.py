"""Extension manifests (ARCHITECTURE 1.9). A manifest is a TOML file, `trigami-extension.toml`, that is read
WITHOUT running any of the extension's code, so listing extensions can never execute one."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field

API_VERSION = 2          # what this Trigami writes and documents
SUPPORTED_API = (1, 2)   # 1: the first kit (tools, hooks, themes); 2 adds panels, providers, official signing, process isolation
MANIFEST_NAME = "trigami-extension.toml"
MAX_MANIFEST_BYTES = 32_768

NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
TOOL_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
HEX_RE = re.compile(r"#[0-9a-fA-F]{6}")

# Lifecycle points an extension can listen to (1.9). `before_tool_call` can only tighten.
HOOKS = ("on_start", "before_model_call", "after_model_call", "before_tool_call", "after_tool_call",
         "on_plan_update", "on_compaction")

# What an extension can ask for. The first four are enforced by the API it is given; `files` and
# `network` describe what the author says its own code does, and nothing in a Python process can
# enforce them: the confirm card says so. Value: (plain sentence, enforced by the API).
PERMISSIONS = {
    "tools": ("Add tools the model can call", True),
    "hooks": ("Watch each step of a run, and add a deny or a question before a tool call", True),
    "theme": ("Change the colors of the window and the terminal", True),
    "call_tools": ("Use the built-in tools (files, shell, web). Each call is checked by your safety rules", True),
    "files": ("Its own code reads or writes files (declared by the author, not enforced)", False),
    "network": ("Its own code uses the network (declared by the author, not enforced)", False),
    "panels": ("Show a read-only information panel in Settings, Extensions", True),
    "providers": ("Offer a model endpoint you can add to your models (it can only be added by you, with one click)", True),
}

PROVIDER_PROTOCOLS = ("openai", "ollama", "anthropic")

# Colors a theme may set: the same names the window and the terminal share (tui/theme.py).
THEME_KEYS = ("bg", "surface", "raised", "sunken", "line", "line_soft", "text", "muted", "faint",
              "accent", "accent_ink", "accent_soft", "teal", "coral")


class ManifestError(Exception):
    pass


@dataclass(frozen=True)
class ToolDecl:
    name: str
    description: str


@dataclass(frozen=True)
class PanelDecl:
    id: str
    title: str


@dataclass(frozen=True)
class ProviderDecl:
    name: str
    protocol: str
    base_url: str
    description: str = ""
    model: str = ""


@dataclass(frozen=True)
class Manifest:
    name: str
    version: str
    author: str
    description: str
    api_version: int
    permissions: tuple[str, ...]
    hooks: tuple[str, ...]
    tools: tuple[ToolDecl, ...]
    theme_label: str = ""
    theme_dark: dict = field(default_factory=dict)
    theme_light: dict = field(default_factory=dict)
    entry: str = ""  # folder extensions: the Python file to load ("main.py" when it has code and names none)
    panels: tuple[PanelDecl, ...] = ()
    providers: tuple[ProviderDecl, ...] = ()
    official: bool = False  # claims to be an official Trigami extension: it loads only with a valid signature

    @property
    def has_code(self) -> bool:
        return bool(self.tools or self.hooks or self.panels or "call_tools" in self.permissions)

    @property
    def has_theme(self) -> bool:
        return bool(self.theme_dark or self.theme_light)

    def as_dict(self) -> dict:
        return {
            "name": self.name, "version": self.version, "author": self.author, "description": self.description,
            "api_version": self.api_version, "permissions": list(self.permissions), "hooks": list(self.hooks),
            "tools": [{"name": t.name, "description": t.description} for t in self.tools],
            "theme": self.has_theme, "theme_label": self.theme_label, "has_code": self.has_code,
            "panels": [{"id": p.id, "title": p.title} for p in self.panels],
            "providers": [{"name": p.name, "protocol": p.protocol, "base_url": p.base_url, "description": p.description,
                           "model": p.model}
                          for p in self.providers],
            "official_claim": self.official,
        }


def _text(raw: dict, key: str, limit: int, *, required: bool = True) -> str:
    v = raw.get(key, "")
    if not isinstance(v, str) or (required and not v.strip()):
        raise ManifestError(f"'{key}' must be a short piece of text")
    if len(v) > limit or any(ord(c) < 32 for c in v):
        raise ManifestError(f"'{key}' is too long or has control characters")
    return v.strip()


def _theme_side(raw: object, label: str) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ManifestError(f"theme.{label} must be a table of colors")
    out = {}
    for k, v in raw.items():
        if k not in THEME_KEYS:
            raise ManifestError(f"theme.{label}: '{k}' is not a color Trigami has (known: {', '.join(THEME_KEYS)})")
        if not isinstance(v, str) or not HEX_RE.fullmatch(v):
            raise ManifestError(f"theme.{label}.{k} must be a color like #12a8f0")
        out[k] = v.lower()
    return out


def parse_manifest(text: str, *, source: str = "manifest") -> Manifest:
    """Validate a manifest. Raises ManifestError with a plain sentence. An `api_version` other than
    ours is refused here, before any code is imported."""
    if len(text.encode("utf-8", "replace")) > MAX_MANIFEST_BYTES:
        raise ManifestError(f"{source} is too large")
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ManifestError(f"{source} is not valid TOML: {exc}") from None
    unknown = set(raw) - {"name", "version", "author", "description", "api_version", "permissions", "hooks",
                          "tools", "theme", "entry", "panels", "providers", "official"}
    if unknown:
        raise ManifestError(f"unknown manifest keys: {sorted(unknown)}")
    name = _text(raw, "name", 40)
    if not NAME_RE.fullmatch(name):
        raise ManifestError("'name' must be lowercase letters, digits and hyphens, at most 40 characters")
    api = raw.get("api_version")
    if isinstance(api, bool) or not isinstance(api, int):
        raise ManifestError("'api_version' must be a whole number")
    if api not in SUPPORTED_API:
        raise ManifestError(
            f"'{name}' was written for extension API {api}; this Trigami speaks API {' and '.join(map(str, SUPPORTED_API))}. "
            "Update the extension or Trigami; it was not loaded.")
    perms = raw.get("permissions", [])
    if not isinstance(perms, list) or any(not isinstance(p, str) for p in perms):
        raise ManifestError("'permissions' must be a list of names")
    bad = [p for p in perms if p not in PERMISSIONS]
    if bad:
        raise ManifestError(f"unknown permissions {bad}; known: {sorted(PERMISSIONS)}")
    hooks = raw.get("hooks", [])
    if not isinstance(hooks, list) or any(not isinstance(h, str) for h in hooks):
        raise ManifestError("'hooks' must be a list of hook names")
    bad = [h for h in hooks if h not in HOOKS]
    if bad:
        raise ManifestError(f"unknown hooks {bad}; known: {list(HOOKS)}")
    tools_raw = raw.get("tools", [])
    if not isinstance(tools_raw, list) or len(tools_raw) > 20:
        raise ManifestError("'tools' must be a list of at most 20 [[tools]] tables")
    tools: list[ToolDecl] = []
    for t in tools_raw:
        if not isinstance(t, dict) or set(t) - {"name", "description"}:
            raise ManifestError("each [[tools]] table has only 'name' and 'description'")
        tname = _text(t, "name", 40)
        if not TOOL_NAME_RE.fullmatch(tname) or "__" in tname:
            raise ManifestError(f"tool name '{tname}' must be lowercase letters, digits, - and _ (no double underscore)")
        if any(d.name == tname for d in tools):
            raise ManifestError(f"tool '{tname}' is listed twice")
        tools.append(ToolDecl(tname, _text(t, "description", 500)))
    theme = raw.get("theme")
    dark: dict = {}
    light: dict = {}
    label = ""
    if theme is not None:
        if not isinstance(theme, dict) or set(theme) - {"label", "dark", "light"}:
            raise ManifestError("[theme] has only 'label', [theme.dark] and [theme.light]")
        label = _text(theme, "label", 40)
        dark, light = _theme_side(theme.get("dark"), "dark"), _theme_side(theme.get("light"), "light")
        if not dark and not light:
            raise ManifestError("[theme] needs at least one color in [theme.dark] or [theme.light]")
    panels_raw, providers_raw = raw.get("panels", []), raw.get("providers", [])
    if api < 2 and (panels_raw or providers_raw or raw.get("official")):
        raise ManifestError("panels, providers and official need api_version = 2")
    if not isinstance(panels_raw, list) or len(panels_raw) > 10:
        raise ManifestError("'panels' must be a list of at most 10 [[panels]] tables")
    panels: list[PanelDecl] = []
    for t in panels_raw:
        if not isinstance(t, dict) or set(t) - {"id", "title"}:
            raise ManifestError("each [[panels]] table has only 'id' and 'title'")
        pid = _text(t, "id", 40)
        if not TOOL_NAME_RE.fullmatch(pid) or any(p.id == pid for p in panels):
            raise ManifestError(f"panel id '{pid}' must be lowercase letters, digits, - and _, and unique")
        panels.append(PanelDecl(pid, _text(t, "title", 60)))
    if not isinstance(providers_raw, list) or len(providers_raw) > 10:
        raise ManifestError("'providers' must be a list of at most 10 [[providers]] tables")
    providers: list[ProviderDecl] = []
    for t in providers_raw:
        if not isinstance(t, dict) or set(t) - {"name", "protocol", "base_url", "description", "model"}:
            raise ManifestError("each [[providers]] table has 'name', 'protocol', 'base_url', 'description' and 'model'")
        pn = _text(t, "name", 40)
        if not NAME_RE.fullmatch(pn) or any(p.name == pn for p in providers):
            raise ManifestError(f"provider name '{pn}' must be lowercase letters, digits and hyphens, and unique")
        proto = _text(t, "protocol", 20)
        if proto not in PROVIDER_PROTOCOLS:
            raise ManifestError(f"provider protocol must be one of {list(PROVIDER_PROTOCOLS)}")
        url = _text(t, "base_url", 200)
        if not re.fullmatch(r"https?://[A-Za-z0-9._:\[\]-]+(/[A-Za-z0-9._~%/-]*)?", url):
            raise ManifestError("provider base_url must be a plain http or https address")
        providers.append(ProviderDecl(pn, proto, url, _text(t, "description", 200, required=False),
                                      _text(t, "model", 100, required=False)))
    official = raw.get("official", False)
    if not isinstance(official, bool):
        raise ManifestError("'official' must be true or false")
    entry = _text(raw, "entry", 120, required=False)
    if entry and (entry.startswith(("/", "\\")) or ".." in entry or ":" in entry or not entry.endswith(".py")):
        raise ManifestError("'entry' must be a .py file inside the extension's own folder")
    # What it requests must cover what it declares, so the confirm card is the whole truth.
    for need, present in (("tools", bool(tools)), ("hooks", bool(hooks)), ("theme", theme is not None),
                          ("panels", bool(panels)), ("providers", bool(providers))):
        if present and need not in perms:
            raise ManifestError(f"it declares {need} but does not request the '{need}' permission")
    return Manifest(
        name=name, version=_text(raw, "version", 40), author=_text(raw, "author", 80),
        description=_text(raw, "description", 300, required=False), api_version=api,
        permissions=tuple(dict.fromkeys(perms)), hooks=tuple(dict.fromkeys(hooks)), tools=tuple(tools),
        theme_label=label, theme_dark=dark, theme_light=light, entry=entry, panels=tuple(panels),
        providers=tuple(providers), official=official)
