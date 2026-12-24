"""Policy settings: profiles, toggles, allowed roots, and where they live.

Everything here is loaded ONCE at startup into a frozen `Settings` object. There
is no reload path, and the config directory is in the hard-deny set, so neither
the running agent nor model output can change a profile or a toggle.

Files (all in the harness config directory, never inside a root):

  <home>/config.toml              global defaults
  <home>/projects/<key>.toml      per-project policy, key = hash of the resolved project path
  <home>/audit.jsonl              audit log of every policy decision

<home> is $TRIGAMI_HOME, else ~/.trigami.

Braveheart turns off the rules and the OS sandbox, except the restriction lines the person kept. It is a runtime overlay (`with_braveheart`),
never written by a save: `braveheart = true` in the global config.toml, the --braveheart flag, the
GUI toggle and the TUI /braveheart command all set it, and turning it off restores the settings
that were underneath. A per-project policy file cannot carry it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path, PureWindowsPath

from . import bhlines as _bhlines, brand

PROFILES = ("safe", "trusted-machine")
SHELL_MODES = ("allowlist", "ask", "allow-all")
WEB_MODES = ("ask", "public", "allow-all")
METHOD_MODES = ("deny", "ask", "allow")
LOCAL_MODES = ("ask", "allow")
SANDBOX_MODES = ("on", "off")
SANDBOX_NETWORK_MODES = ("block", "allow")
MCP_MODES = ("ask", "allow")
BROWSE_MODES = ("ask", "allow")  # the pre-build-37 "browse" key, still read and migrated
BROWSE_LEVELS = ("off", "look", "full")
BROWSE_LEGACY = {"ask": "off", "allow": "look"}
DEFAULT_BROWSE_PAGE_CAP = 30
MAX_BROWSE_PAGE_CAP = 500
BROWSE_ENGINE_MODES = ("bing", "google", "duckduckgo")
AUTO_TOOLS = ("shell", "read_file", "write_file", "fetch_url")
ROOT_MODES = ("ro", "rw")
MAX_CHECKIN_MINUTES = 1440
DEFAULT_API_MONTHLY = 5.00  # dollars of hosted Claude API calls per month (global config only; 0 = none)
MAX_API_MONTHLY = 1000.0

BRAVEHEART_PHRASE = "I understand braveheart turns off every prompt"

_TOP_KEYS = {
    "profile", "roots", "shell", "web", "web_methods", "local_network", "mcp_default", "mcp",
    "escalation", "auto_allow", "remote", "remote_allow_auto", "shell_env", "ask_on_folder_change", "sandbox",
    "sandbox_network", "private_mode", "private_words", "job_checkins", "job_checkin_minutes", "bot_bypass", "browse", "browse_level", "browse_page_cap", "browse_engine", "browse_show_window",
}


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class RootSpec:
    path: str  # absolute path, or "*" for the whole machine
    mode: str  # ro | rw


# Build 84: the three Braveheart protect lines. trigami/bhlines.py (it imports nothing from the program) owns the keys and the screen
# labels; PROTECT_NAMES is the shorter wording for the PROTECTIONS OFF banner.
PROTECT_KEYS: frozenset[str] = frozenset(_bhlines.PROTECT_KEYS)  # one source: bhlines
PROTECT_NAMES = {
    "protect_settings": "Trigami's own settings, spending limits and activity record",
    "protect_program": "Trigami's program files",
    "protect_destructive": "commands that wipe a drive and very large writes",
}


@dataclass(frozen=True)
class Settings:
    profile: str = "safe"
    roots: tuple[RootSpec, ...] = ()  # empty means: the workspace, read-write
    shell: str = "allowlist"
    web: str = "public"
    web_methods: str = "deny"  # POST and other methods; GET is always the base
    local_network: str = "ask"
    browse_level: str = "off"  # off | look | full: the browse tool (a real browser); off asks once per session, then looks only; braveheart: full
    browse_page_cap: int = DEFAULT_BROWSE_PAGE_CAP  # page loads the browse tool may make in one run (1 to 500)
    browse_engine: str = "bing"  # bing | google | duckduckgo: where the browse tool searches
    browse_show_window: bool = False  # build 77: show Trigami's own browser window instead of running it invisibly (needed for a visible saved-login fill)
    mcp_default: str = "ask"
    mcp: tuple[tuple[str, str], ...] = ()  # (server name, ask|allow); used from M4
    escalation: bool = False  # schema only until M5
    auto_allow: frozenset[str] = frozenset()
    remote: bool = False
    remote_allow_auto: bool = False  # separate explicit opt-in for remote + auto-allow
    shell_env: tuple[str, ...] = ()  # extra environment variable names the shell may see
    ask_on_folder_change: bool = False  # lock may-write shell commands that change folders (whole-machine root)
    sandbox: str = "on"  # on | off: the OS confines the shell (ARCHITECTURE 1.26); off runs it as the user
    sandbox_network: str = "block"  # block | allow: whether sandboxed shell commands get a network (1.23); braveheart: allow
    private_mode: bool = False  # fallback hand-offs send only a short scrubbed question (privacy.py, fallback.py)
    private_words: tuple[str, ...] = ()  # customer names, codenames: always scrubbed from that question
    job_checkins: bool = False  # a job pauses after each passed milestone until the owner answers (build 27 piece 4)
    bot_bypass: bool = False  # build 60: "Allow getting past bot checks": off = a site's bot check ends that attempt (never solves CAPTCHAs either way)
    job_checkin_minutes: int = 0  # 0 = wait for the owner; N = continue on its own after N minutes (0 to 1440)
    braveheart: bool = field(default=False, compare=True)  # runtime only, never serialized
    # Build 84: which of the three Braveheart protect lines are ON (keys of PROTECT_KEYS). Runtime only, like `braveheart`: never
    # written by a save, never read from a config file; the GUI sets it from its restriction lines when Braveheart is turned on.
    bh_protect: frozenset[str] = field(default=PROTECT_KEYS, compare=True)
    # Network machines that are on (name, ask|allow), read from the machines file at load time (1.21).
    # Runtime only: never serialized, and nothing in a policy file can set it.
    remote_hosts: tuple[tuple[str, str], ...] = ()

    def mcp_mode(self, server: str) -> str:
        return dict(self.mcp).get(server, self.mcp_default)

    def to_dict(self) -> dict:
        """File form. Never includes braveheart."""
        d: dict = {
            "profile": self.profile,
            "shell": self.shell,
            "web": self.web,
            "web_methods": self.web_methods,
            "local_network": self.local_network,
            "browse_level": self.browse_level,
            "browse_page_cap": self.browse_page_cap,
            "browse_engine": self.browse_engine,
            "browse_show_window": self.browse_show_window,
            "mcp_default": self.mcp_default,
            "escalation": self.escalation,
            "remote": self.remote,
            "remote_allow_auto": self.remote_allow_auto,
            "ask_on_folder_change": self.ask_on_folder_change,
            "sandbox": self.sandbox,
            "sandbox_network": self.sandbox_network,
            "private_mode": self.private_mode,
            "private_words": list(self.private_words),
            "job_checkins": self.job_checkins,
            "job_checkin_minutes": self.job_checkin_minutes,
            "bot_bypass": self.bot_bypass,
            "shell_env": list(self.shell_env),
            "roots": [{"path": r.path, "mode": r.mode} for r in self.roots],
            "mcp": dict(self.mcp),
            "auto_allow": {t: (t in self.auto_allow) for t in AUTO_TOOLS},
        }
        return d

    @classmethod
    def from_dict(cls, data: dict, label: str = "settings") -> "Settings":
        _check_keys(data, label)
        return _build(data, label)


def _check_keys(data: object, label: str, *, allow_braveheart: bool = False) -> None:
    if not isinstance(data, dict):
        raise ConfigError(f"{label}: must be a table")
    if "api_monthly_dollars" in data and not allow_braveheart:  # only the global file passes allow_braveheart
        raise ConfigError(
            f"{label}: api_monthly_dollars cannot be set here. Put it in config.toml (the global file) "
            "or change it in Settings > Models."
        )
    if "braveheart" in data and not allow_braveheart:
        raise ConfigError(
            f"{label}: braveheart cannot be set here. Put 'braveheart = true' in config.toml "
            "(the global file), or use the --braveheart flag, the Safety switch or /braveheart."
        )
    if allow_braveheart:
        data = {k: v for k, v in data.items() if k not in ("braveheart", "api_monthly_dollars")}
    unknown = set(data) - _TOP_KEYS
    if unknown:
        raise ConfigError(f"{label}: unknown keys {sorted(unknown)}")


def _choice(data: dict, key: str, allowed: tuple, default: str, label: str) -> str:
    v = data.get(key, default)
    if v not in allowed:
        raise ConfigError(f"{label}: {key} must be one of {list(allowed)}")
    return v


def _browse_level(data: dict, label: str) -> str:
    """browse_level, or the older `browse` key migrated: ask -> off, allow -> look. browse_level wins when both are there."""
    if "browse_level" in data:
        return _choice(data, "browse_level", BROWSE_LEVELS, "off", label)
    return BROWSE_LEGACY[_choice(data, "browse", BROWSE_MODES, "ask", label)]


def _flag(data: dict, key: str, label: str) -> bool:
    v = data.get(key, False)
    if not isinstance(v, bool):
        raise ConfigError(f"{label}: {key} must be true or false")
    return v


def _build(data: dict, label: str) -> Settings:
    profile = _choice(data, "profile", PROFILES, "safe", label)
    roots_raw = data.get("roots", [])
    if not isinstance(roots_raw, list):
        raise ConfigError(f"{label}: roots must be a list of {{path, mode}} tables")
    roots: list[RootSpec] = []
    for item in roots_raw:
        if not isinstance(item, dict) or set(item) - {"path", "mode"}:
            raise ConfigError(f"{label}: each root needs exactly path and mode")
        path, mode = item.get("path"), item.get("mode")
        if not isinstance(path, str) or not path.strip():
            raise ConfigError(f"{label}: root path must be a non-empty string")
        if mode not in ROOT_MODES:
            raise ConfigError(f"{label}: root mode must be 'ro' or 'rw'")
        if path == "*":
            if profile != "trusted-machine":
                raise ConfigError(
                    f"{label}: the '*' (whole machine) root needs profile = \"trusted-machine\""
                )
        elif not (Path(path).is_absolute() or PureWindowsPath(path).is_absolute()):
            raise ConfigError(f"{label}: root path '{path}' must be absolute")
        roots.append(RootSpec(path, mode))
    mcp_raw = data.get("mcp", {})
    if not isinstance(mcp_raw, dict) or any(
        not isinstance(k, str) or v not in MCP_MODES for k, v in mcp_raw.items()
    ):
        raise ConfigError(f"{label}: mcp must map server names to 'ask' or 'allow'")
    auto_raw = data.get("auto_allow", {})
    if not isinstance(auto_raw, dict) or set(auto_raw) - set(AUTO_TOOLS) or any(
        not isinstance(v, bool) for v in auto_raw.values()
    ):
        raise ConfigError(f"{label}: auto_allow keys must be among {list(AUTO_TOOLS)} with true/false values")
    env_raw = data.get("shell_env", [])
    if not isinstance(env_raw, list) or any(
        not isinstance(n, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_()]*", n) for n in env_raw
    ):
        raise ConfigError(f"{label}: shell_env must be a list of environment variable names")
    words_raw = data.get("private_words", [])
    if not isinstance(words_raw, list) or len(words_raw) > 200 or any(
        not isinstance(w, str) or len(w) > 80 for w in words_raw
    ):
        raise ConfigError(f"{label}: private_words must be a list of up to 200 words or names")
    minutes = data.get("job_checkin_minutes", 0)
    if isinstance(minutes, bool) or not isinstance(minutes, int) or not 0 <= minutes <= MAX_CHECKIN_MINUTES:
        raise ConfigError(f"{label}: job_checkin_minutes must be a whole number from 0 to {MAX_CHECKIN_MINUTES}")
    cap = data.get("browse_page_cap", DEFAULT_BROWSE_PAGE_CAP)
    if isinstance(cap, bool) or not isinstance(cap, int) or not 1 <= cap <= MAX_BROWSE_PAGE_CAP:
        raise ConfigError(f"{label}: browse_page_cap must be a whole number from 1 to {MAX_BROWSE_PAGE_CAP}")
    return Settings(
        profile=profile,
        roots=tuple(roots),
        shell=_choice(data, "shell", SHELL_MODES, "allowlist", label),
        web=_choice(data, "web", WEB_MODES, "public", label),
        web_methods=_choice(data, "web_methods", METHOD_MODES, "deny", label),
        local_network=_choice(data, "local_network", LOCAL_MODES, "ask", label),
        browse_level=_browse_level(data, label),
        browse_page_cap=cap,
        browse_engine=_choice(data, "browse_engine", BROWSE_ENGINE_MODES, "bing", label),
        browse_show_window=_flag(data, "browse_show_window", label),
        mcp_default=_choice(data, "mcp_default", MCP_MODES, "ask", label),
        mcp=tuple(sorted(mcp_raw.items())),
        escalation=_flag(data, "escalation", label),
        auto_allow=frozenset(t for t, v in auto_raw.items() if v),
        remote=_flag(data, "remote", label),
        remote_allow_auto=_flag(data, "remote_allow_auto", label),
        ask_on_folder_change=_flag(data, "ask_on_folder_change", label),
        sandbox=_choice(data, "sandbox", SANDBOX_MODES, "on", label),
        sandbox_network=_choice(data, "sandbox_network", SANDBOX_NETWORK_MODES, "block", label),
        shell_env=tuple(dict.fromkeys(env_raw)),
        private_mode=_flag(data, "private_mode", label),
        private_words=tuple(dict.fromkeys(" ".join(w.split()) for w in words_raw if w.strip())),
        job_checkins=_flag(data, "job_checkins", label),
        job_checkin_minutes=minutes,
        bot_bypass=_flag(data, "bot_bypass", label),
    )


# ---- locations ---------------------------------------------------------
def config_home() -> Path:
    """Harness config directory: $TRIGAMI_HOME, else ~/.trigami."""
    env = os.environ.get(brand.HOME_ENV_VAR)
    return Path(env) if env else Path.home() / brand.DATA_DIR_NAME


def project_key(workspace: str | os.PathLike) -> str:
    resolved = os.path.normcase(str(Path(workspace).resolve()))
    return hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:20]


def global_config_path(home: Path | None = None) -> Path:
    return (home or config_home()) / "config.toml"


def project_policy_path(workspace: str | os.PathLike, home: Path | None = None) -> Path:
    return (home or config_home()) / "projects" / f"{project_key(workspace)}.toml"


def audit_log_path(home: Path | None = None) -> Path:
    return (home or config_home()) / "audit.jsonl"


# ---- loading and saving ------------------------------------------------
def _read_toml(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read {path.name}: {exc}") from exc


def merge_dicts(base: dict, override: dict) -> dict:
    """Project over global: scalar keys and `roots` are replaced, tables are overlaid."""
    out = dict(base)
    for k, v in override.items():
        if k in ("mcp", "auto_allow") and isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = {**out[k], **v}
        else:
            out[k] = v
    return out


def load_settings(workspace: str | os.PathLike, home: Path | None = None, *, apply_braveheart: bool = True) -> Settings:
    """Read global defaults then the project's own file. Called once, at startup. `braveheart = true` in the
    global file overlays the Braveheart settings unless `apply_braveheart` is False (the Safety screen reads
    the settings underneath so a save never writes the overlay)."""
    home = home or config_home()
    g = _read_toml(global_config_path(home))
    p = _read_toml(project_policy_path(workspace, home))
    _check_keys(g, "config.toml", allow_braveheart=True)
    _check_keys(p, "project policy")
    brave = g.pop("braveheart", False)
    if not isinstance(brave, bool):
        raise ConfigError("config.toml: braveheart must be true or false")
    if "api_monthly_dollars" in g:
        check_api_monthly(g.pop("api_monthly_dollars"), "config.toml")  # read by api_monthly_dollars(), not part of Settings
    out = replace(_build(merge_dicts(g, p), "policy"), remote_hosts=remote_host_modes(home))
    return with_braveheart(out) if brave and apply_braveheart else out


def check_api_monthly(v: object, label: str = "api_monthly_dollars") -> float:
    """The monthly Claude API cap in dollars, or ConfigError."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or not 0 <= v <= MAX_API_MONTHLY:
        raise ConfigError(f"{label}: api_monthly_dollars must be a number of dollars from 0 to {MAX_API_MONTHLY:g}")
    return round(float(v), 2)


def api_monthly_dollars(home: Path | None = None) -> float:
    """The monthly cap on hosted Claude API calls, from the GLOBAL config.toml only (a project file cannot set it).
    Read fresh each time so a change applies at once. A missing key, or a file that cannot be read, gives the
    default (5.00)."""
    try:
        raw = _read_toml(global_config_path(home)).get("api_monthly_dollars", DEFAULT_API_MONTHLY)
        return check_api_monthly(raw)
    except ConfigError:
        return DEFAULT_API_MONTHLY


def save_api_monthly_dollars(v: object, home: Path | None = None) -> float:
    """Write `api_monthly_dollars` into the global config.toml, keeping every other line as it is. Used by the
    GUI (Settings > Models); never by the agent."""
    value = check_api_monthly(v)
    path = global_config_path(home)
    line = f"api_monthly_dollars = {value:.2f}"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if re.match(r"\s*api_monthly_dollars\s*=", ln):
            lines[i] = line
            break
        if ln.startswith("["):  # a table starts: top-level keys must come before it
            lines.insert(i, line)
            break
    else:
        lines.append(line)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    tmp.write_text(nl.join(lines) + nl, encoding="utf-8", newline="")
    os.replace(tmp, path)
    return value


def remote_host_modes(home: Path) -> tuple[tuple[str, str], ...]:
    """(name, ask|allow) for each network machine that is on. Nothing when the file is absent or damaged."""
    try:
        from .remote.store import HostStore
        return tuple(sorted((n, h.confirm) for n, h in HostStore(home).enabled().items()))
    except Exception:
        return ()


def toml_text(v) -> str:
    """Text in quotes, in plain ASCII. Not `json.dumps(ensure_ascii=True)`: it writes a character above U+FFFF (an emoji) as two halves,
    and TOML refuses the whole file for it. Such a character is written as `\\UXXXXXXXX`."""
    def esc(m) -> str:
        n = ord(m[0])
        return f"\\u{n:04x}" if n < 0x10000 else f"\\U{n:08x}"
    return re.sub(r"[^ -~]", esc, json.dumps(str(v), ensure_ascii=False))


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    return toml_text(v)


def dump_toml(settings: Settings) -> str:
    """Write the file form of a Settings (braveheart is never written)."""
    d = settings.to_dict()
    lines = []
    for k in ("profile", "shell", "web", "web_methods", "local_network", "browse_level", "browse_page_cap", "browse_engine", "browse_show_window", "mcp_default",
              "escalation", "remote", "remote_allow_auto", "ask_on_folder_change", "sandbox", "sandbox_network",
              "private_mode", "job_checkins", "job_checkin_minutes", "bot_bypass"):
        lines.append(f"{k} = {_toml_value(d[k])}")
    if d["shell_env"]:
        lines.append("shell_env = [" + ", ".join(_toml_value(n) for n in d["shell_env"]) + "]")
    if d["private_words"]:
        lines.append("private_words = [" + ", ".join(_toml_value(n) for n in d["private_words"]) + "]")
    for r in d["roots"]:
        lines += ["", "[[roots]]", f"path = {_toml_value(r['path'])}", f"mode = {_toml_value(r['mode'])}"]
    lines += ["", "[auto_allow]"] + [f"{k} = {_toml_value(v)}" for k, v in d["auto_allow"].items()]
    if d["mcp"]:
        lines += ["", "[mcp]"] + [f"{_toml_value(k)} = {_toml_value(v)}" for k, v in d["mcp"].items()]
    return "\n".join(lines) + "\n"


def save_settings(path: Path, settings: Settings) -> None:
    """Write a policy file. Used by the GUI panel (M3) and --init-policy; never by the agent."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_toml(replace(settings, braveheart=False)), encoding="utf-8")


# ---- braveheart and auto-allow ----------------------------------------
def with_braveheart(settings: Settings, protect: "frozenset[str] | set[str] | None" = None) -> Settings:
    """Every toggle to allow and the OS sandbox off. The policy and the path guard also skip their own
    rules when `braveheart` is set, except the protect lines named in `protect` (None means all three; build 84).
    Network machines keep their own per-machine settings."""
    roots = tuple(r for r in settings.roots if r.path != "*") + (RootSpec("*", "rw"),)
    return replace(
        settings,
        profile="trusted-machine",
        roots=roots,
        shell="allow-all",
        web="allow-all",
        web_methods="allow",
        local_network="allow",
        browse_level="full",
        mcp_default="allow",
        mcp=tuple((k, "allow") for k, _ in settings.mcp),
        escalation=True,
        auto_allow=frozenset(AUTO_TOOLS),
        sandbox="off",
        sandbox_network="allow",
        braveheart=True,
        bh_protect=PROTECT_KEYS if protect is None else frozenset(protect) & PROTECT_KEYS,
    )


def auto_allow_flags(s: Settings) -> list[str]:
    """Human-readable list of everything that turns a prompt into an automatic yes."""
    out = []
    if s.braveheart:
        out.append("braveheart")
    if s.profile == "trusted-machine":
        out.append("profile trusted-machine")
    if s.sandbox == "off" and not s.braveheart:
        out.append("OS sandbox off")
    if s.shell == "allow-all":
        out.append("shell allow-all")
    if s.sandbox == "on" and s.sandbox_network == "allow" and not s.braveheart:
        out.append("sandbox network allowed")
    if s.web == "allow-all":
        out.append("web allow-all")
    if s.web_methods == "allow":
        out.append("web POST and other methods allowed")
    if s.browse_level != "off" and not s.braveheart:
        out.append("browser browsing: " + ("look only" if s.browse_level == "look" else "full"))
    if s.local_network == "allow":
        out.append("local-network fetch allowed")
    if s.mcp_default == "allow" or any(v == "allow" for _, v in s.mcp):
        out.append("MCP allow")
    out += [f"auto-allow {t}" for t in AUTO_TOOLS if t in s.auto_allow]
    if any(r.path == "*" for r in s.roots):
        out.append("whole-machine file root")
    allow = [n for n, mode in s.remote_hosts if mode == "allow"]
    if allow:
        out.append("network machines run without asking: " + ", ".join(allow))
    if s.braveheart and s.remote_hosts:
        out.append("network machines: " + ", ".join(n for n, _m in s.remote_hosts))
    return out


def banner_lines(s: Settings) -> list[str]:
    flags = auto_allow_flags(s)
    if not flags:
        return []
    if s.braveheart:
        head = "!!! BRAVEHEART IS ON: Trigami allows everything except the restrictions you kept !!!"
    else:
        head = "!!! AUTO-ALLOW IS ON: some actions will run without asking you !!!"
    if s.braveheart:
        out = [head]
        off = [PROTECT_NAMES[k] for k in ("protect_settings", "protect_program", "protect_destructive") if k not in s.bh_protect]
        if off:
            out.append("PROTECTIONS OFF: " + ", ".join(off))
        out += ["Commands run exactly as you; only the restrictions you kept still hold. Network machines keep their own settings.",
                "Every action is still written to the audit log. Turn it off to get your settings back."]
        return out
    return [head, "Active: " + ", ".join(flags),
            "Protected harness files stay blocked. Every automatic action is written to the audit log."]


def remote_problems(s: Settings) -> list[str]:
    """Why remote access must not start with these settings (empty list = fine)."""
    if s.remote and auto_allow_flags(s) and not s.remote_allow_auto:
        return [
            "remote is on while auto-allow is active ("
            + ", ".join(auto_allow_flags(s))
            + "). Turn those off, or set remote_allow_auto = true as a separate, explicit opt-in."
        ]
    return []


def ensure_remote_safe(s: Settings) -> None:
    problems = remote_problems(s)
    if problems:
        raise ConfigError(problems[0])


def check_config_outside_roots(home: Path, root_paths) -> None:
    """The config directory must never be inside an allowed root (or contain one)."""
    h = Path(home).resolve()
    for rp in root_paths:
        if str(rp) == "*":
            continue  # covered by the hard-deny set
        r = Path(rp).resolve()
        nh, nr = Path(os.path.normcase(str(h))), Path(os.path.normcase(str(r)))
        if nh == nr or nh.is_relative_to(nr) or nr.is_relative_to(nh):
            raise ConfigError(
                f"the harness config directory ({h}) overlaps the allowed root ({r}). "
                "Move one of them so policy files are never reachable from a root."
            )
