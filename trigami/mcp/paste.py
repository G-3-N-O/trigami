"""Read the JSON snippets that MCP tool servers publish (build 41).

Servers publish their setup as a block of JSON for Claude Desktop, Cursor or VS Code. `parse_snippet` turns
such text into candidates the user reviews before anything is added. Nothing here runs a program, opens the
network or writes a file. Secret values found in the text (environment values, header values) are kept only in
the candidate's `env_values` / `header_values`; they never appear in a warning, an error, `public_view` or a
repr. Bad input never raises: it comes back as `errors` or as a candidate's `problems`."""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .store import (BLOCKED_ENV, BLOCKED_HEADERS, ENV_NAME_RE, HEADER_NAME_RE, MAX_ARGS, MAX_FIELD, MAX_HEADERS,
                    MAX_SERVERS, NAME_RE, McpConfigError, validate_url)

MAX_TEXT = 200_000
MAX_ENV = 20

W_SECRET_ARG = ("An argument looks like it holds a secret. Arguments are stored in plain text in the settings file and "
                "shown on the approval card. Use a setting that is passed as an environment variable instead, if the "
                "server has one.")
W_SHELL = "This runs a general shell command, not a tool server program. Only continue if you trust where you got it."
W_SSE = ("This server uses the older SSE connection; Trigami supports the newer Streamable HTTP connection. Try the "
         "server's address without /sse (often /mcp).")
W_MISSING_DIR = "This folder does not exist on this PC. Edit it before adding."
W_BROAD = "Share a specific folder, never a whole drive or your whole profile."
W_VARIABLE = ("An argument or folder contains a variable such as ${...} that Trigami does not expand. Edit it to the real "
              "value before adding.")


@dataclass(repr=False)
class Candidate:
    key: str
    name: str
    transport: str
    command: str = ""
    args: list[str] = field(default_factory=list)
    cwd: str = ""
    env_names: list[str] = field(default_factory=list)
    url: str = ""
    header_names: list[str] = field(default_factory=list)
    env_values: dict[str, str] = field(default_factory=dict)
    header_values: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    # parts of warnings/problems that the user's edits cannot change; the rest is recomputed on every edit
    fixed_warnings: list[str] = field(default_factory=list)
    fixed_problems: list[str] = field(default_factory=list)

    def __repr__(self) -> str:  # never shows values
        return (f"Candidate(key={self.key!r}, name={self.name!r}, transport={self.transport!r}, "
                f"env={len(self.env_names)}, headers={len(self.header_names)}, "
                f"warnings={len(self.warnings)}, problems={len(self.problems)})")


@dataclass
class ParseResult:
    candidates: list[Candidate] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


# ---- text cleanup --------------------------------------------------------------------------

def _strip_jsonc(text: str) -> str:
    """Remove // and /* */ comments and trailing commas without touching text inside strings.
    Comments become spaces and newlines are kept, so error positions still match the original."""
    out: list[str] = []
    i, n = 0, len(text)
    in_str = False
    last_sig = -1  # index in `out` of the last character that is not whitespace
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            out.append(c)
            last_sig = len(out) - 1
            i += 1
        elif c == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] not in "\r\n":
                i += 1
        elif c == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            stop = n if end < 0 else end + 2
            out.append("".join("\n" if ch == "\n" else " " for ch in text[i:stop]))
            i = stop
        elif c in "}]":
            if last_sig >= 0 and out[last_sig] == ",":
                out[last_sig] = " "
            out.append(c)
            last_sig = len(out) - 1
            i += 1
        else:
            out.append(c)
            if not c.isspace():
                last_sig = len(out) - 1
            i += 1
    return "".join(out)


_SMART = str.maketrans({"“": '"', "”": '"', "„": '"', "‟": '"', "″": '"', "＂": '"'})


def _unfence(text: str) -> str:
    start = text.find("```")
    if start < 0:
        return text
    nl = text.find("\n", start)
    if nl < 0:
        return text
    end = text.find("```", nl)
    body = text[nl + 1:] if end < 0 else text[nl + 1:end]
    return body if body.strip() else text


class _Unreadable(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _load_json(text: str):
    """Try the text as it is, with straight quotes, and as a fragment (a `"name": {...}` without the outer braces)."""
    first_err: json.JSONDecodeError | None = None
    for fix_quotes in (False, True):
        t = text.translate(_SMART) if fix_quotes else text
        try:
            return json.loads(_strip_jsonc(t))
        except json.JSONDecodeError as e:
            if first_err is None or fix_quotes:
                first_err = e
        except RecursionError:
            raise _Unreadable("That text is nested too deeply to be a server snippet.") from None
        except ValueError:
            raise _Unreadable("That text has a number or value that is too large to read.") from None
    wrapped = "{" + text.translate(_SMART) + "}"
    wrapped_err: json.JSONDecodeError | None = None
    try:
        return json.loads(_strip_jsonc(wrapped))
    except json.JSONDecodeError as e:
        wrapped_err = e
    except (RecursionError, ValueError):
        pass
    err = first_err if text.lstrip()[:1] in ("{", "[") or wrapped_err is None else wrapped_err
    line, col = err.lineno, err.colno
    if err is wrapped_err and line == 1:
        col = max(1, col - 1)
    raise _Unreadable(f"That text is not valid JSON (the problem is near line {line}, column {col}).")


# ---- placeholders and secrets --------------------------------------------------------------

_VAR_RE = re.compile(r"\$\{[^}]{0,80}\}")
_INPUT_RE = re.compile(r"\$\{input:[^}]{1,80}\}")
_PLACEHOLDER_WORDS = frozenset({
    "xxx", "xxxx", "changeme", "change-me", "change_me", "token", "...", "…", "your-api-key", "your_api_key",
    "api_key", "api-key", "apikey", "secret", "password", "none", "null", "todo", "tbd", "redacted", "your token",
    "your key", "your secret", "your password",
})
_PH_RE = re.compile(r"^(your|my)[-_ ]|[-_]here$|^(replace|insert|put|enter|paste)[-_ ]|^x{3,}$|^\*{3,}$|^\.{2,}$|^-+$|"
                    r"^[a-z0-9]{0,10}[-_]?x{4,}$")
_WINVAR_RE = re.compile(r"^%[A-Za-z_][A-Za-z0-9_]*%$")
_SHELLVAR_RE = re.compile(r"^\$[A-Za-z_][A-Za-z0-9_]*$")


def _is_placeholder(value: str) -> bool:
    s = value.strip()
    if not s or _VAR_RE.search(s):
        return True
    if (s.startswith("<") and s.endswith(">")) or _WINVAR_RE.match(s) or _SHELLVAR_RE.match(s):
        return True
    low = s.lower()
    if low in _PLACEHOLDER_WORDS or _PH_RE.search(low):
        return True
    parts = low.split(None, 1)
    if len(parts) == 2 and parts[0] in ("bearer", "token", "basic"):
        return _is_placeholder(parts[1])
    return False


_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,}|sk-[A-Za-z0-9_-]{16,}"
    r"|xox[abprs]-[A-Za-z0-9-]{8,}|AKIA[0-9A-Z]{12,})")
_SECRET_NAME = re.compile(r"(?i)(token|secret|passw|pwd|api[-_]?key|apikey|auth|credential|bearer|private[-_]?key|access[-_]?key)")
_NOT_SECRET_SUFFIX = ("file", "path", "url", "dir", "env", "name", "header", "type", "mode", "folder")


def _secret_named(name: str) -> bool:
    name = name.strip().lstrip("-").lower()
    if not name or len(name) > 100 or name.endswith(_NOT_SECRET_SUFFIX):
        return False
    return bool(_SECRET_NAME.search(name))


def _url_password(arg: str) -> bool:
    i = arg.find("://")
    while i >= 0:
        j = i + 3
        end = j
        while end < len(arg) and arg[end] not in "/?# \t\r\n":
            end += 1
        auth = arg[j:end]
        at = auth.rfind("@")
        if at > 0 and ":" in auth[:at] and auth.split(":", 1)[1][:1] not in ("@", ""):
            return True
        i = arg.find("://", end)
    return False


def args_look_secret(args: list[str]) -> bool:
    """True when some argument seems to carry a secret. Linear scans only (no backtracking patterns)."""
    for idx, a in enumerate(args):
        if not isinstance(a, str):
            continue
        head = a[:2000]
        if _TOKEN_RE.search(head) or _url_password(head):
            return True
        if a.startswith("-"):
            name, eq, value = a.partition("=")
            if _secret_named(name):
                if eq:
                    if value and not _is_placeholder(value):
                        return True
                elif idx + 1 < len(args) and isinstance(args[idx + 1], str):
                    nxt = args[idx + 1]
                    if nxt and not nxt.startswith("-") and not _is_placeholder(nxt):
                        return True
        elif "=" in a and len(a) < MAX_FIELD:
            for pair in re.split(r"[;&\s]+", head):
                k, eq, v = pair.partition("=")
                if eq and v and _secret_named(k) and not _is_placeholder(v):
                    return True
    return False


# ---- names ----------------------------------------------------------------------------------

def _sanitize(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:40].strip("-")


def _package_name(command: str, args: list[str]) -> str:
    for a in args:
        if not a or a.startswith("-") or a.startswith("/") and len(a) <= 3:
            continue
        pkg = a
        if "/" in pkg or "\\" in pkg:
            if pkg.startswith("@"):
                pkg = pkg.split("/", 1)[1] if "/" in pkg else pkg
            else:
                pkg = re.split(r"[\\/]", pkg.rstrip("\\/"))[-1]
                pkg = pkg.rsplit(".", 1)[0] if "." in pkg else pkg
        pkg = pkg.split("==", 1)[0]
        pkg = pkg.split("@", 1)[0] if "@" in pkg[1:] else pkg
        pkg = pkg.lstrip("@")
        low = pkg.lower()
        for _ in range(3):
            for pre in ("mcp-server-", "server-", "mcp-"):
                if low.startswith(pre) and len(low) > len(pre):
                    low = low[len(pre):]
            for suf in ("-mcp-server", "-server", "-mcp"):
                if low.endswith(suf) and len(low) > len(suf):
                    low = low[:-len(suf)]
        name = _sanitize(low)
        if name:
            return name
    return _sanitize(os.path.basename(command.replace("\\", "/")).rsplit(".", 1)[0]) if command else ""


def _host_name(url: str) -> str:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""
    labels = [x for x in host.split(".") if x]
    if len(labels) > 1:
        labels = labels[:-1]
    kept = [x for x in labels if x not in ("www", "api", "mcp")] or labels
    return _sanitize("-".join(kept))


def _unique(base: str, taken: set[str]) -> str:
    base = base or "server"
    if not base[0].isalnum():
        base = "s" + base
    name = base[:40]
    n = 2
    while name in taken:
        suffix = f"-{n}"
        name = base[:40 - len(suffix)].rstrip("-") + suffix
        n += 1
    return name


# ---- paths ----------------------------------------------------------------------------------

_ABS_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|/|\\\\)")
_WIN_SYSTEM_RE = re.compile(r"^[a-z]:/(windows|program files|program files \(x86\)|programdata)(/|$)")
_WIN_SYSTEM_EXACT_RE = re.compile(r"^[a-z]:/(windows|program files|program files \(x86\)|programdata)$")
_UNIX_SYSTEM = frozenset({"/etc", "/usr", "/bin", "/sbin", "/var", "/boot", "/dev", "/proc", "/sys", "/system",
                          "/library", "/lib", "/root"})


def _path_of(arg: str) -> str | None:
    s = arg
    if s.startswith("-"):
        if "=" not in s:
            return None
        s = s.split("=", 1)[1]
    s = s.strip().strip('"').strip("'")
    if not s or len(s) > MAX_FIELD or "${" in s or "://" in s or "\x00" in s or s.startswith("\\\\") or s.startswith("//"):
        return None
    if s == "~":
        return s
    if not _ABS_RE.match(s) or re.fullmatch(r"/[A-Za-z?]", s):
        return None
    return s


def _path_risk(path: str, strict: bool) -> str | None:
    """'root', 'home' or 'system' when the path is a whole drive, the user's profile (or a folder holding it) or a
    system folder. `strict` also counts anything below a system folder."""
    if path == "~":
        return "home"
    n = re.sub(r"[\\/]+", "/", path).rstrip("/").lower()
    if n == "" or re.fullmatch(r"[a-z]:", n):
        return "root"
    try:
        home = re.sub(r"[\\/]+", "/", os.path.expanduser("~")).rstrip("/").lower()
    except Exception:
        home = ""
    if home and home != "~" and (home == n or home.startswith(n + "/")):
        return "home"
    if _WIN_SYSTEM_EXACT_RE.match(n) or n in _UNIX_SYSTEM:
        return "system"
    if strict and (_WIN_SYSTEM_RE.match(n) or any(n.startswith(u + "/") for u in _UNIX_SYSTEM)):
        return "system"
    return None


def _exists(path: str) -> bool:
    try:
        return os.path.exists(os.path.expanduser(path) if path == "~" else path)
    except (OSError, ValueError):
        return True  # unknowable: do not warn


def _is_filesystem(args: list[str]) -> bool:
    return any(isinstance(a, str) and "filesystem" in a.lower() and _path_of(a) is None for a in args)


_SHELL_PROGRAMS = frozenset({"cmd", "powershell", "pwsh", "bash", "sh", "zsh", "wscript", "cscript", "mshta", "curl", "wget"})
_IEX_RE = re.compile(r"(?i)(^|[^A-Za-z0-9_])(iex|invoke-expression)([^A-Za-z0-9_]|$)")


def _program(command: str) -> str:
    base = re.split(r"[\\/]", command.strip())[-1].lower()
    for ext in (".exe", ".cmd", ".bat", ".com"):
        if base.endswith(ext):
            return base[:-len(ext)]
    return base


def _shell_like(command: str, args: list[str]) -> bool:
    if _program(command) in _SHELL_PROGRAMS:
        return True
    for a in args:
        if not isinstance(a, str):
            continue
        if "|" in a or "&&" in a or ";" in a or _IEX_RE.search(a) or "curl " in a.lower() or "wget " in a.lower():
            return True
    return False


# ---- analysis of the parts the user can edit ----------------------------------------------

def _analyze(c: Candidate) -> tuple[list[str], list[str]]:
    """(warnings, problems) that depend on args, cwd and url: recomputed after every edit."""
    warns: list[str] = []
    probs: list[str] = []
    if c.transport == "http":
        if c.url:
            try:
                c.url = validate_url(c.url)
            except McpConfigError as e:
                probs.append(str(e))
                c.url = _safe_url(c.url)
            if _sse_path(c.url):
                warns.append(W_SSE)
        else:
            probs.append("The address is empty.")
        return warns, probs
    if len(c.args) > MAX_ARGS:
        probs.append(f"There are more than {MAX_ARGS} arguments.")
    if any(len(a) > MAX_FIELD for a in c.args) or len(c.cwd) > MAX_FIELD:
        probs.append(f"An argument or folder is longer than {MAX_FIELD} characters.")
    if any("\x00" in a for a in c.args) or "\x00" in c.cwd:
        probs.append("An argument or folder contains an invalid character.")
    if args_look_secret(c.args):
        probs.append(W_SECRET_ARG)
    if _shell_like(c.command, c.args):
        warns.append(W_SHELL)
    if any(_VAR_RE.search(a) for a in [*c.args, c.cwd]):
        warns.append(W_VARIABLE)
    fs = _is_filesystem(c.args)
    for a in [*c.args, c.cwd]:
        p = _path_of(a) if a else None
        if p is None:
            continue
        risk = _path_risk(p, strict=fs)
        if risk:
            (probs if fs else warns).append(W_BROAD)
        elif not _exists(p):
            warns.append(W_MISSING_DIR)
    return warns, probs


def _sse_path(url: str) -> bool:
    try:
        return urlsplit(url).path.rstrip("/").lower().endswith("/sse")
    except ValueError:
        return False


def _safe_url(url: str) -> str:
    """The address without credentials, query or fragment, for showing when it was refused."""
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname or ""
        if not parts.scheme or not host:
            return ""
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://{'[' + host + ']' if ':' in host else host}{port}{parts.path}"[:MAX_FIELD]
    except ValueError:
        return ""


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out = []
    for x in items:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _finish(c: Candidate) -> Candidate:
    w, p = _analyze(c)
    c.warnings = _dedupe([*c.fixed_warnings, *w])
    c.problems = _dedupe([*c.fixed_problems, *p])
    return c


# ---- one server -----------------------------------------------------------------------------

_URL_KEYS = ("url", "serverUrl", "httpUrl")
_REMOTE_TYPES = ("http", "sse", "streamable-http", "streamablehttp", "streamable_http")


def _is_server_object(obj) -> bool:
    return isinstance(obj, dict) and any(k in obj for k in ("command", *_URL_KEYS))


def _scalar(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    return v if isinstance(v, str) else None


def _collect_pairs(raw, what: str, c: Candidate, names_ok, blocked_msg, max_n: int) -> tuple[list[str], dict[str, str]]:
    """Names (valid ones) and real values from an env or headers object. Problems and warnings go on `c`."""
    names: list[str] = []
    values: dict[str, str] = {}
    if raw is None:
        return names, values
    if not isinstance(raw, dict):
        c.fixed_problems.append(f"The {what} settings should be a list of NAME: value pairs.")
        return names, values
    if len(raw) > max_n:
        c.fixed_problems.append(f"There are more than {max_n} {what} settings.")
    seen: set[str] = set()
    for name, value in raw.items():
        if not isinstance(name, str) or not names_ok(name):
            c.fixed_problems.append(f"One {what} name is not valid (it should be a plain word such as API_TOKEN).")
            continue
        blocked = blocked_msg(name)
        if blocked:
            c.fixed_problems.append(blocked)
            continue
        if name.lower() in seen:
            c.fixed_problems.append(f"The {what} name {name} is listed twice.")
            continue
        seen.add(name.lower())
        names.append(name)
        if value is None:
            continue
        text = _scalar(value)
        if text is None:
            c.fixed_problems.append(f"The value of {name} must be text.")
            names.pop()
            continue
        if "\x00" in text:
            c.fixed_problems.append(f"The value of {name} contains an invalid character.")
            names.pop()
            continue
        if _INPUT_RE.search(text):
            c.fixed_warnings.append(f"{name} is a value you enter yourself (the snippet asks for it). Add it after "
                                    "importing; it is kept in the secret store.")
        elif _VAR_RE.search(text):
            c.fixed_warnings.append(f"The value of {name} is a variable such as ${{...}} that Trigami does not fill in. "
                                    "Add the real value after importing.")
        elif _is_placeholder(text):
            c.fixed_warnings.append(f"{name} has no real value yet (the snippet shows a placeholder). Add it after importing.")
        else:
            values[name] = text
    return names, values


def _env_blocked(name: str) -> str:
    if name.upper() in BLOCKED_ENV:
        return (f"The variable {name} changes how programs are found or loaded, so Trigami cannot pass it to a "
                "tool server.")
    return ""


def _header_blocked(name: str) -> str:
    if name.lower() in BLOCKED_HEADERS:
        return f"The header {name} is set by Trigami itself and cannot be changed."
    return ""


def _build(key: str, obj, name: str) -> Candidate:
    c = Candidate(key=key, name=name, transport="stdio")
    if not isinstance(obj, dict):
        c.fixed_problems.append("This entry is not a server definition (it should be an object with a command or an address).")
        return _finish(c)
    typ = obj.get("type")
    typ_l = typ.lower() if isinstance(typ, str) else ""
    url_raw = next((obj[k] for k in _URL_KEYS if k in obj and obj[k] not in (None, "")), None)
    has_cmd = obj.get("command") not in (None, "")
    remote = typ_l in _REMOTE_TYPES or (url_raw is not None and not has_cmd)
    if obj.get("disabled") is True:
        c.fixed_warnings.append("This server is marked as disabled in the snippet.")
    if "envFile" in obj:
        c.fixed_warnings.append("The snippet names an env file; Trigami does not read it. Add the values after importing.")
    if remote:
        c.transport = "http"
        if typ_l == "sse":
            c.fixed_warnings.append(W_SSE)
        if not isinstance(url_raw, str):
            c.fixed_problems.append("The address is missing or is not text.")
        else:
            c.url = url_raw.strip()
        if has_cmd:
            c.fixed_warnings.append("The snippet also has a command; it is ignored for a remote server.")
        if obj.get("env"):
            c.fixed_warnings.append("Environment settings are ignored for a remote server.")
        hdrs = obj.get("headers", obj.get("requestInit", {}).get("headers") if isinstance(obj.get("requestInit"), dict) else None)
        names, values = _collect_pairs(hdrs, "header", c, lambda n: bool(HEADER_NAME_RE.fullmatch(n)), _header_blocked, MAX_HEADERS)
        c.header_names, c.header_values = names, values
        return _finish(c)
    # a program on this computer
    if obj.get("headers"):
        c.fixed_warnings.append("Headers are ignored for a program on this computer.")
    cmd = obj.get("command")
    if not isinstance(cmd, str) or not cmd.strip() or "\x00" in cmd or len(cmd) > MAX_FIELD:
        c.fixed_problems.append("The command is missing or is not a program name or path.")
        cmd = ""
    c.command = cmd.strip()
    raw_args = obj.get("args", [])
    args: list[str] = []
    if raw_args is None:
        raw_args = []
    if not isinstance(raw_args, list):
        c.fixed_problems.append("The arguments should be a list of text items.")
    else:
        if any(not isinstance(a, str) for a in raw_args):
            c.fixed_problems.append("Every argument must be text; some were numbers, true/false or objects.")
        args = [a for a in raw_args if isinstance(a, str)]
    cwd = obj.get("cwd", "")
    if cwd is None:
        cwd = ""
    if not isinstance(cwd, str):
        c.fixed_problems.append("The working folder should be text.")
        cwd = ""
    c.cwd = cwd.strip()
    if c.command and not args and re.search(r"\s", c.command) and not re.search(r"[\\/]", c.command):
        c.fixed_warnings.append("The command contains spaces. Put only the program name in the command and the rest in "
                                "the arguments.")
    # cmd /c npx ... -> npx ...
    if _program(c.command) == "cmd" and len(args) >= 2 and args[0].lower() == "/c" and _program(args[1]) == "npx":
        c.fixed_warnings.append("Changed 'cmd /c npx' to 'npx': Trigami starts programs directly, so the extra shell is not needed.")
        c.command, args = args[1], args[2:]
    if _program(c.command) == "npx" and not any(a in ("-y", "--yes") for a in args):
        args = ["-y", *args]
        c.fixed_warnings.append("Added -y so npx does not stop to ask a question that nobody can answer.")
    c.args = args
    names, values = _collect_pairs(obj.get("env"), "environment", c, lambda n: bool(ENV_NAME_RE.fullmatch(n)), _env_blocked, MAX_ENV)
    c.env_names, c.env_values = names, values
    return _finish(c)


# ---- the whole snippet ----------------------------------------------------------------------

def _servers_from(data) -> tuple[list[tuple[str, object]], str]:
    """(key, object) pairs, and an error text when none can be found. A key of '' means a bare server object."""
    if isinstance(data, list):
        return [], "A server snippet is a JSON object (it starts with {), not a list."
    if not isinstance(data, dict):
        return [], "A server snippet is a JSON object (it starts with {)."
    for holder in (data, data.get("mcp") if isinstance(data.get("mcp"), dict) else {}):
        for k in ("mcpServers", "servers", "context_servers", "mcp_servers"):
            if k in holder:
                s = holder[k]
                if not isinstance(s, dict):
                    return [], "The list of servers in that text is not in a form Trigami understands."
                return list(s.items()), "" if s else "No servers were found in that text."
    if _is_server_object(data):
        return [("", data)], ""
    if data and all(isinstance(v, dict) for v in data.values()) and any(_is_server_object(v) for v in data.values()):
        return list(data.items()), ""
    if not data:
        return [], "No servers were found in that text."
    return [], "That looks like a settings file for something else; no tool servers were found in it."


def parse_snippet(text: str) -> ParseResult:
    try:
        return _parse(text)
    except Exception:  # never let a pasted text raise
        return ParseResult([], ["Something went wrong reading that text. Check that it is a server snippet in JSON."])


def _parse(text: str) -> ParseResult:
    if not isinstance(text, str):
        return ParseResult([], ["Paste the server's JSON text."])
    if len(text) > MAX_TEXT:
        return ParseResult([], [f"That text is too long to be a server snippet (the limit is {MAX_TEXT:,} characters)."])
    text = text.lstrip("﻿").strip()
    if not text:
        return ParseResult([], ["Nothing was pasted."])
    text = _unfence(text).lstrip("﻿").strip()
    try:
        data = _load_json(text)
    except _Unreadable as e:
        return ParseResult([], [e.message])
    pairs, error = _servers_from(data)
    if error:
        return ParseResult([], [error])
    result = ParseResult()
    if len(pairs) > MAX_SERVERS:
        result.errors.append(f"Only the first {MAX_SERVERS} servers are shown.")
        pairs = pairs[:MAX_SERVERS]
    taken: set[str] = set()
    for key, obj in pairs:
        key_s = key if isinstance(key, str) else ""
        base = _sanitize(key_s)
        if not base and isinstance(obj, dict):
            if isinstance(obj.get("command"), str):
                base = _package_name(obj["command"], [a for a in obj.get("args", []) if isinstance(a, str)]
                                     if isinstance(obj.get("args"), list) else [])
            else:
                u = next((obj[k] for k in _URL_KEYS if isinstance(obj.get(k), str)), "")
                base = _host_name(u)
        name = _unique(base, taken)
        taken.add(name)
        cand = _build(key_s or name, obj, name)
        result.candidates.append(cand)
    return result


# ---- what the screen sees, and the user's edits -----------------------------------------------

def public_view(c: Candidate) -> dict:
    """Everything the review screen shows. No values anywhere: only whether a value was found."""
    return {
        "key": c.key, "name": c.name, "transport": c.transport, "command": c.command, "args": list(c.args),
        "cwd": c.cwd, "url": c.url, "header_names": list(c.header_names),
        "env": {n: {"has_value": n in c.env_values} for n in c.env_names},
        "headers": {n: {"has_value": n in c.header_values} for n in c.header_names},
        "warnings": list(c.warnings), "problems": list(c.problems),
    }


def apply_edits(c: Candidate, edits: dict) -> Candidate:
    """A copy of the candidate with the user's review edits (name, args, cwd, url). Environment and header names and
    values cannot be changed here. Bad edits become problems; nothing raises."""
    n = Candidate(
        key=c.key, name=c.name, transport=c.transport, command=c.command, args=list(c.args), cwd=c.cwd,
        env_names=list(c.env_names), url=c.url, header_names=list(c.header_names), env_values=dict(c.env_values),
        header_values=dict(c.header_values), fixed_warnings=list(c.fixed_warnings), fixed_problems=list(c.fixed_problems))
    edits = edits if isinstance(edits, dict) else {}
    extra: list[str] = []
    if "name" in edits:
        v = edits["name"]
        if isinstance(v, str) and NAME_RE.fullmatch(v.strip()):
            n.name = v.strip()
        else:
            extra.append("The name should use lowercase letters, digits and dashes (up to 40).")
    if "args" in edits and n.transport == "stdio":
        v = edits["args"]
        if isinstance(v, list) and all(isinstance(a, str) for a in v):
            n.args = list(v)
        else:
            extra.append("The arguments should be a list of text items.")
    if "cwd" in edits and n.transport == "stdio":
        v = edits["cwd"]
        if isinstance(v, str):
            n.cwd = v.strip()
        else:
            extra.append("The working folder should be text.")
    if "url" in edits:
        v = edits["url"]
        if n.transport != "http":
            extra.append("An address can only be set on a remote server.")
        elif isinstance(v, str):
            n.url = v.strip()
        else:
            extra.append("The address should be text.")
    _finish(n)
    n.problems = _dedupe([*n.problems, *extra])
    return n


# ---- Claude Desktop's own settings file ---------------------------------------------------------

_CONFIG_NAME = "claude_desktop_config.json"


def claude_desktop_paths(environ=None, platform=None) -> list[Path]:
    """Where Claude Desktop keeps its settings on this kind of computer (whether or not the file exists)."""
    env = os.environ if environ is None else environ
    plat = (sys.platform if platform is None else platform) or ""
    home = Path(env.get("USERPROFILE") or env.get("HOME") or Path.home())
    out: list[Path] = []
    if plat.startswith("win"):
        appdata = env.get("APPDATA")
        out.append(Path(appdata) / "Claude" / _CONFIG_NAME if appdata else home / "AppData" / "Roaming" / "Claude" / _CONFIG_NAME)
        local = env.get("LOCALAPPDATA")
        pk = Path(local) / "Packages" if local else home / "AppData" / "Local" / "Packages"
        try:
            for p in sorted(pk.glob("Claude_*")):
                out.append(p / "LocalCache" / "Roaming" / "Claude" / _CONFIG_NAME)
        except OSError:
            pass
    elif plat == "darwin":
        out.append(home / "Library" / "Application Support" / "Claude" / _CONFIG_NAME)
    else:
        out.append(home / ".config" / "Claude" / _CONFIG_NAME)
    return out


def read_claude_desktop(paths=None) -> tuple[Path | None, ParseResult]:
    """Read the first Claude Desktop settings file that exists. Only the servers part matters; the rest is ignored."""
    for p in (claude_desktop_paths() if paths is None else paths):
        p = Path(p)
        try:
            if not p.is_file():
                continue
            if p.stat().st_size > MAX_TEXT:
                return p, ParseResult([], ["Claude Desktop's settings file is too large to read."])
            text = p.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            return p, ParseResult([], ["Claude Desktop's settings file could not be read."])
        return p, parse_snippet(text)
    return None, ParseResult([], ["Claude Desktop's settings file was not found on this PC."])
