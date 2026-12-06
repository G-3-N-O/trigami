"""MCP server settings and launch approval (ARCHITECTURE 1.25).

`<config home>/mcp/mcp.json` holds the servers, which launch command line the user approved
(a hash) and which tools are marked "always allow" (with the hash of the definition that was
approved). The file is inside the config home, so the hard-deny set keeps every tool away
from it. Secret VALUES are never in the file: only environment variable NAMES; the values
come from the OS secret store (account `mcp:<server>:<NAME>`) or the process environment."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from ..guard import IS_WINDOWS
from ..fsutil import read_json, write_atomic
from ..netcheck import MCP_LOOPBACK_NAMES, is_loopback
from ..tools import SAFE_ENV_NAMES, SAFE_ENV_PREFIXES, default_path

NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
MAX_SERVERS = 20
MAX_ARGS = 40
MAX_FIELD = 1000
MAX_HASHED_FILE = 200_000_000
MAX_DISABLED = 500  # tools switched off per server
# Names that would override the safety of the child's environment or load code into it.
BLOCKED_ENV = frozenset({
    "PATH", "PATHEXT", "COMSPEC", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "NODEFAULTCURRENTDIRECTORYINEXEPATH",
    "NODE_OPTIONS", "NODE_PATH", "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONUSERBASE", "LD_PRELOAD",
    "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES", "DYLD_LIBRARY_PATH", "PERL5LIB", "RUBYLIB", "CLASSPATH",
})
SERVER_KEYS = {"command", "args", "cwd", "env_names", "enabled", "approved", "url", "header_names"}
LAUNCH_KEYS = ("command", "args", "cwd", "env_names", "url", "header_names")  # a change to any of these drops the approval
HEADER_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,63}")
MAX_HEADERS = 10
# Headers the client sets itself, or that would change how the request is framed or routed.
BLOCKED_HEADERS = frozenset({
    "host", "content-length", "content-type", "accept", "mcp-session-id", "mcp-protocol-version", "transfer-encoding",
    "connection", "upgrade", "te", "trailer", "expect", "cookie", "set-cookie", "keep-alive", "proxy-authorization",
    "proxy-authenticate", "proxy-connection", "forwarded", "x-forwarded-for", "x-forwarded-host", "origin", "referer",
})
# A query parameter with one of these words in its name carries a secret; secrets belong in a header value.
_SECRET_QUERY = re.compile(r"(?i)(key|token|secret|passw|auth|credential|signature|jwt|bearer)")
LOOPBACK_NAMES = MCP_LOOPBACK_NAMES


class McpConfigError(Exception):
    """A bad server setting, worded for the person using the app."""


def is_unc(path: str) -> bool:
    """A network share path (\\\\host\\share or //host/share). Looking at one makes Windows sign in to that host, so no
    file check may touch it before the user has approved anything."""
    p = str(path).strip().strip('"').strip("'")
    return p.startswith(("\\\\", "//")) or p.replace("/", "\\").lower().startswith("\\\\?\\unc\\")


def env_account(server: str, name: str) -> str:
    return f"mcp:{server}:{name}"


def header_account(server: str, name: str) -> str:
    """Secret-store account of a header value. ':' cannot be in an environment variable name, so it never collides."""
    return f"mcp:{server}:hdr:{name.lower()}"


def is_loopback_literal(host: str) -> bool:
    return is_loopback(host, allow_localhost_names=True)


def validate_url(url: object) -> str:
    """The normalized address of a remote tool server. HTTPS is required; plain HTTP only for this computer
    (localhost, 127.x, ::1). No user:password in it, no fragment, and no query value that looks like a secret."""
    if not isinstance(url, str) or not url.strip() or len(url) > MAX_FIELD or any(ord(c) < 33 or ord(c) == 127 for c in url.strip()):
        raise McpConfigError("the address must be a web address such as https://example.com/mcp")
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        raise McpConfigError("that web address is not valid") from None
    host = (parts.hostname or "").lower()
    if parts.scheme.lower() not in ("http", "https") or not host:
        raise McpConfigError("the address must start with https://")
    if parts.username is not None or parts.password is not None:
        raise McpConfigError("put credentials in a header, not in the address")
    if parts.fragment:
        raise McpConfigError("the address cannot have a # part")
    if parts.scheme.lower() == "http" and not is_loopback_literal(host):
        raise McpConfigError("a remote server must use https:// (plain http:// is only allowed for this computer, "
                             "such as http://localhost:8000/mcp)")
    from urllib.parse import unquote
    from .redact import make_redactor
    scrub = make_redactor()
    for pair in re.split(r"[&;]", parts.query):
        key, _eq, value = pair.partition("=")
        key, value = unquote(key), unquote(value)
        if key and _SECRET_QUERY.search(key) or (value and scrub(value) != value):
            raise McpConfigError(f"the address carries '{key[:30]}', which looks like a secret; add it as a header value "
                                 "instead, where it is kept in the secret store")
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc += f":{port}"
    return urlunsplit((parts.scheme.lower(), netloc, parts.path or "/", parts.query, ""))


def mcp_dir(home: Path) -> Path:
    return Path(home) / "mcp"


_write = write_atomic  # one definition, in fsutil


def _norm(p: str | Path) -> Path:
    return Path(os.path.normcase(str(Path(p).resolve())))


def _inside(path: Path, roots) -> bool:
    p = _norm(path)
    return any(p == _norm(r) or p.is_relative_to(_norm(r)) for r in roots if str(r) != "*")


@dataclass(frozen=True)
class Server:
    name: str
    command: str
    args: tuple[str, ...] = ()
    cwd: str = ""  # empty: a private folder under the MCP folder
    env_names: tuple[str, ...] = ()
    enabled: bool = False
    approved: str = ""  # launch hash the user approved
    url: str = ""  # a remote server (Streamable HTTP): the address; command, args, cwd and env_names are then empty
    header_names: tuple[str, ...] = ()  # names of request headers whose values are secrets

    @property
    def transport(self) -> str:
        return "http" if self.url else "stdio"


@dataclass(frozen=True)
class LaunchPlan:
    argv: tuple[str, ...]  # argv[0] is the resolved full path; empty for a remote server
    cwd: str
    env_names: tuple[str, ...]
    digest: str  # what the user approves; changes when anything below changes
    display: str  # one line for the approval card
    url: str = ""
    header_names: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        if self.url:
            return {"transport": "http", "url": self.url, "header_names": list(self.header_names), "program": "",
                    "args": [], "cwd": "", "env_names": [], "digest": self.digest}
        return {"transport": "stdio", "program": self.argv[0], "args": list(self.argv[1:]), "cwd": self.cwd,
                "env_names": list(self.env_names), "digest": self.digest, "url": "", "header_names": []}


def _clean_path_value(value: str, roots) -> str:
    keep = []
    for entry in value.split(os.pathsep):
        if entry and os.path.isabs(entry):
            try:
                if not _inside(Path(entry), roots):
                    keep.append(entry)
            except (OSError, ValueError, RuntimeError):
                continue
    return os.pathsep.join(keep)


def _user_tool_dirs() -> list[str]:
    """Folders of tools installed for this user only (Node.js from the Settings install): no restart is needed to find them."""
    try:
        from .. import userinstall
        return userinstall.path_folders()
    except Exception:
        return []


def search_path(roots) -> str:
    cleaned = _clean_path_value(os.environ.get("PATH", ""), roots) or default_path()
    extra = [d for d in _user_tool_dirs() if d not in cleaned.split(os.pathsep) and not _inside(Path(d), roots)]
    return os.pathsep.join([cleaned, *extra]) if extra else cleaned


def _file_digest(path: Path) -> str:
    """SHA-256 of a file's content (the program, or a script named in the arguments)."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _work_dir(name: str) -> Path:
    """Default working folder: outside the config home (which holds mcp.json and the policy files)
    and outside every project."""
    return Path(tempfile.gettempdir()) / "trigami-mcp" / name


_CMD_UNSAFE = re.compile(r'[&|<>^%!"\r\n]')


def make_plan(server: Server, home: Path, roots) -> LaunchPlan:
    """Resolve the program to a full path and compute the approval hash. Raises McpConfigError
    when the program cannot be found or lies inside an allowed root (a planted program)."""
    if server.url:  # remote: the approval covers the exact address and the header NAMES, never values
        url = validate_url(server.url)
        digest = hashlib.sha256(json.dumps(
            {"transport": "http", "url": url, "headers": sorted(h.lower() for h in server.header_names)},
            sort_keys=True).encode("utf-8")).hexdigest()
        return LaunchPlan((), "", (), digest, url, url, tuple(sorted(server.header_names, key=str.lower)))
    cmd = server.command.strip()
    if not cmd:
        raise McpConfigError("the command is empty")
    if is_unc(cmd) or is_unc(server.cwd) or any(is_unc(a) for a in server.args if not a.startswith("-")):
        raise McpConfigError("a network share path (\\\\computer\\folder) cannot be used for a program, an argument or a folder; "
                             "copy what you need to this computer first")
    if os.path.isabs(cmd):
        found = cmd if os.path.isfile(cmd) else None
    elif "/" in cmd or "\\" in cmd:
        raise McpConfigError("use a full path or a bare program name found on PATH")
    else:
        found = shutil.which(cmd, path=search_path(roots))
    if not found or not os.path.isabs(found):
        raise McpConfigError(f"could not find the program '{cmd[:80]}'")
    real = Path(found).resolve()
    if _inside(real, roots):
        raise McpConfigError("the program is inside a folder the AI may write to, so it is not trusted")
    if IS_WINDOWS and real.suffix.lower() in (".cmd", ".bat"):
        # npx and similar are command scripts: cmd.exe reads the arguments again, so these characters would be acted on.
        for a in server.args:
            if _CMD_UNSAFE.search(a) or _CMD_UNSAFE.search(unicodedata.normalize("NFKC", a)):
                raise McpConfigError("an argument has a character (& | < > ^ % ! or a quote) that Windows would read as a "
                                     f"command when it starts {real.name}; rename the folder or file, or use a different value")
    if server.cwd:
        cwd = Path(server.cwd)
        if not cwd.is_absolute() or not cwd.is_dir():
            raise McpConfigError("the working folder must be an existing full path")
        if _inside(cwd, roots):
            raise McpConfigError("the working folder cannot be one of the project's folders")
        cwd_s = str(cwd.resolve())
    else:
        d = _work_dir(server.name)
        d.mkdir(parents=True, exist_ok=True)
        if _inside(d, roots):
            raise McpConfigError("the default working folder is inside a project folder; set a working folder")
        cwd_s = str(d.resolve())
    # Arguments that name an existing file or folder: a script inside a folder the AI can write
    # to could be replaced or shadowed (a planted json.py), so those are refused; the content of
    # any such file is part of the approval.
    hashes: dict[str, str] = {}
    for a in server.args:
        if a.startswith("-") or not os.path.isabs(a):
            continue
        try:
            if not os.path.exists(a):
                continue
            if _inside(Path(a), roots):
                raise McpConfigError("an argument points inside a folder the AI may write to, so it is not trusted")
            if os.path.isfile(a) and os.path.getsize(a) <= MAX_HASHED_FILE:
                hashes[os.path.normcase(a)] = _file_digest(Path(a))
        except OSError:
            continue
    try:
        program_hash = _file_digest(real)
    except OSError:
        raise McpConfigError("the program cannot be read") from None
    digest = hashlib.sha256(json.dumps({
        "program": os.path.normcase(str(real)), "content": program_hash,
        "args": list(server.args), "files": hashes, "cwd": os.path.normcase(cwd_s), "env": sorted(server.env_names),
    }, sort_keys=True).encode("utf-8")).hexdigest()
    display = " ".join([str(real), *server.args])
    return LaunchPlan((str(real), *server.args), cwd_s, tuple(sorted(server.env_names)), digest, display)


def build_env(plan: LaunchPlan, server_name: str, secrets, roots) -> dict[str, str]:
    """The child's environment: the shell's allowlist plus the configured names. Never the whole
    parent environment (it holds model API keys)."""
    env: dict[str, str] = {}
    for k, v in os.environ.items():
        up = k.upper()
        if up in SAFE_ENV_NAMES or up.startswith(SAFE_ENV_PREFIXES) or up == "TRIGAMI_NESTED_DEPTH":  # the hand-off loop guard
            env[k] = v
    for k in list(env):
        if k.upper() == "PATH":
            env[k] = _clean_path_value(env[k], roots) or default_path()
            extra = [d for d in _user_tool_dirs() if d not in env[k].split(os.pathsep) and not _inside(Path(d), roots)]
            if extra:
                env[k] = os.pathsep.join([env[k], *extra])
    if IS_WINDOWS:
        env["NoDefaultCurrentDirectoryInExePath"] = "1"
    for name in plan.env_names:
        value = None
        if secrets is not None:
            try:
                value = secrets.get(env_account(server_name, name))
            except Exception:
                value = None
        if value is None:
            value = os.environ.get(name)
        if value is not None:
            env[name] = value
    return env


def _validate(name: str, raw: dict) -> Server:
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise McpConfigError("a server name uses lowercase letters, digits and dashes (up to 40)")
    if not isinstance(raw, dict) or set(raw) - SERVER_KEYS:
        raise McpConfigError("unknown setting for this server")
    url = raw.get("url", "")
    header_names = raw.get("header_names", [])
    if not isinstance(url, str) or not isinstance(header_names, list):
        raise McpConfigError("bad address or header settings")
    if url.strip():
        # a remote server: only an address, header names, enabled and approved
        if raw.get("command") or raw.get("args") or raw.get("cwd") or raw.get("env_names"):
            raise McpConfigError("a remote server has an address, not a program")
        norm = validate_url(url)
        if len(header_names) > MAX_HEADERS or any(not isinstance(h, str) or not HEADER_NAME_RE.fullmatch(h) for h in header_names):
            raise McpConfigError("header names are words such as Authorization (up to 10), not values")
        if any(h.lower() in BLOCKED_HEADERS for h in header_names):
            raise McpConfigError("that header is set by Trigami itself and cannot be changed")
        if len({h.lower() for h in header_names}) != len(header_names):
            raise McpConfigError("a header name is listed twice")
        enabled, approved = raw.get("enabled", False), raw.get("approved", "")
        if not isinstance(enabled, bool) or not isinstance(approved, str) or len(approved) > 80:
            raise McpConfigError("bad enabled or approved setting")
        return Server(name, "", (), "", (), enabled, approved, norm, tuple(sorted(header_names, key=str.lower)))
    if header_names:
        raise McpConfigError("headers belong to remote servers")
    command = raw.get("command")
    if not isinstance(command, str) or not command.strip() or len(command) > MAX_FIELD or "\x00" in command:
        raise McpConfigError("the command must be a program name or full path")
    args = raw.get("args", [])
    if (not isinstance(args, list) or len(args) > MAX_ARGS
            or any(not isinstance(a, str) or len(a) > MAX_FIELD or "\x00" in a for a in args)):
        raise McpConfigError("arguments must be a list of up to 40 short strings")
    cwd = raw.get("cwd", "")
    if not isinstance(cwd, str) or len(cwd) > MAX_FIELD or "\x00" in cwd:
        raise McpConfigError("the working folder must be a path")
    env_names = raw.get("env_names", [])
    if (not isinstance(env_names, list) or len(env_names) > 20
            or any(not isinstance(e, str) or not ENV_NAME_RE.fullmatch(e) for e in env_names)):
        raise McpConfigError("environment names must be variable names such as API_TOKEN (not values)")
    if any(e.upper() in BLOCKED_ENV for e in env_names):
        raise McpConfigError("that variable changes how programs are found or loaded, so it cannot be passed")
    enabled = raw.get("enabled", False)
    approved = raw.get("approved", "")
    if not isinstance(enabled, bool) or not isinstance(approved, str) or len(approved) > 80:
        raise McpConfigError("bad enabled or approved setting")
    return Server(name, command.strip(), tuple(args), cwd.strip(), tuple(sorted(set(env_names))), enabled, approved)


def _blank(v):
    """None and a missing value compare equal to an empty one (a server saved before remote servers had no url)."""
    return v if v not in (None, "", [], ()) else ""


class McpStore:
    """Reads and writes mcp.json. Every public method re-reads the file, so two processes agree."""

    def __init__(self, home: Path):
        self.home = Path(home)
        self.path = mcp_dir(home) / "mcp.json"
        self._lock = threading.Lock()

    def _load(self) -> dict:
        data = read_json(self.path, expect=dict)
        if data is None:
            return {"servers": {}, "allow": {}, "disabled_tools": {}}
        servers = data.get("servers") if isinstance(data.get("servers"), dict) else {}
        allow = data.get("allow") if isinstance(data.get("allow"), dict) else {}
        off = data.get("disabled_tools") if isinstance(data.get("disabled_tools"), dict) else {}
        off = {k: sorted({n for n in v if isinstance(n, str) and 0 < len(n) <= 200})[:MAX_DISABLED]
               for k, v in off.items() if isinstance(k, str) and isinstance(v, list)}
        return {"servers": servers, "allow": {k: v for k, v in allow.items() if isinstance(k, str) and isinstance(v, str)},
                "disabled_tools": {k: v for k, v in off.items() if v}}

    def _save(self, data: dict) -> None:
        if not data.get("disabled_tools"):
            data = {k: v for k, v in data.items() if k != "disabled_tools"}
        _write(self.path, json.dumps(data, indent=2, sort_keys=True) + "\n")

    def servers(self) -> dict[str, Server]:
        out: dict[str, Server] = {}
        for name, raw in self._load()["servers"].items():
            try:
                out[name] = _validate(name, raw)
            except McpConfigError:
                continue  # a hand-edited bad entry is ignored, never started
        return out

    def get(self, name: str) -> Server | None:
        return self.servers().get(name)

    @staticmethod
    def _raw(s: Server) -> dict:
        out = {"command": s.command, "args": list(s.args), "cwd": s.cwd, "env_names": list(s.env_names),
               "enabled": s.enabled, "approved": s.approved}
        if s.url:
            out.update({"url": s.url, "header_names": list(s.header_names)})
        return out

    def put(self, name: str, fields: dict, create_only: bool = False) -> Server:
        """Add or change a server. A change to anything that is part of the launch hash clears the
        approval and switches the server off. `create_only` refuses an existing name (the add screens use it)."""
        with self._lock:
            data = self._load()
            old = data["servers"].get(name)
            if create_only and old is not None:
                raise McpConfigError(f"A tool server named '{name}' already exists. Pick another name, or remove the old one first.")
            merged = {**(old if isinstance(old, dict) else {}), **{k: v for k, v in fields.items() if k in SERVER_KEYS}}
            if old is None and len(data["servers"]) >= MAX_SERVERS:
                raise McpConfigError("too many servers")
            server = _validate(name, merged)
            if isinstance(old, dict) and any(_blank(old.get(k)) != _blank(merged.get(k)) for k in LAUNCH_KEYS):
                server = Server(server.name, server.command, server.args, server.cwd, server.env_names, False, "",
                                server.url, server.header_names)
                # always-allow marks belong to the program they were given for
                data["allow"] = {k: v for k, v in data["allow"].items() if not k.startswith(f"{name}__")}
            data["servers"][name] = self._raw(server)
            self._save(data)
            return server

    def set_enabled(self, name: str, enabled: bool) -> Server:
        with self._lock:
            data = self._load()
            if name not in data["servers"]:
                raise McpConfigError("no such server")
            data["servers"][name]["enabled"] = bool(enabled)
            self._save(data)
        return self.servers()[name]

    def approve(self, name: str, digest: str) -> None:
        with self._lock:
            data = self._load()
            if name not in data["servers"]:
                raise McpConfigError("no such server")
            data["servers"][name]["approved"] = digest
            self._save(data)

    def remove(self, name: str) -> None:
        with self._lock:
            data = self._load()
            data["servers"].pop(name, None)
            data["disabled_tools"].pop(name, None)
            prefix = f"{name}__"
            data["allow"] = {k: v for k, v in data["allow"].items() if not k.startswith(prefix)}
            self._save(data)

    # ---- always allow, per tool -------------------------------------------------------
    def allow_map(self) -> dict[str, str]:
        return dict(self._load()["allow"])

    def set_allow(self, tool: str, definition_hash: str | None) -> None:
        with self._lock:
            data = self._load()
            if definition_hash:
                data["allow"][tool] = definition_hash
            else:
                data["allow"].pop(tool, None)
            self._save(data)

    # ---- tools switched off, per server (not part of the launch approval) ----------------
    def disabled_tools(self, server: str) -> list[str]:
        """The server's own names of the tools the user turned off. They are never sent to the model."""
        return list(self._load()["disabled_tools"].get(server, []))

    def set_disabled_tools(self, server: str, names) -> list[str]:
        if not isinstance(names, (list, tuple, set)) or any(not isinstance(n, str) or not 0 < len(n) <= 200 for n in names):
            raise McpConfigError("tool names must be a list of short strings")
        clean_names = sorted(set(names))
        if len(clean_names) > MAX_DISABLED:
            raise McpConfigError(f"at most {MAX_DISABLED} tools can be turned off for one server")
        with self._lock:
            data = self._load()
            if server not in data["servers"]:
                raise McpConfigError("no such server")
            if clean_names:
                data["disabled_tools"][server] = clean_names
            else:
                data["disabled_tools"].pop(server, None)
            self._save(data)
        return clean_names
