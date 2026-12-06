"""A short, checked list of popular tool servers with one-click Add (build 41).

`catalog.json` is data, not code: each entry names the program, its pinned version and where that was checked.
Versions are pinned because the approval card cannot hash code that npx or uvx download at start-up; moving to a
new version is an edit to this file. `validate_catalog` is run by the tests and by `load_catalog`, so a bad edit
is caught before it ships. Secret values reach `build_server` only as answers and leave it only in
`secrets_env` / `secrets_header`, never in the fields that go to mcp.json."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .paste import _is_placeholder, _path_risk, args_look_secret
from .store import (BLOCKED_ENV, BLOCKED_HEADERS, ENV_NAME_RE, HEADER_NAME_RE, MAX_ARGS, MAX_FIELD, NAME_RE)

SCHEMA_VERSION = 1
MAX_DESCRIPTION = 140
STDIO_COMMANDS = ("npx", "uvx")
KINDS = ("folder", "file", "secret-env", "secret-header")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_NPX_PIN = re.compile(r"^(@[A-Za-z0-9._-]+/)?([A-Za-z0-9._-]+)@(\d[A-Za-z0-9._+-]*)$")
_UVX_PIN = re.compile(r"^([A-Za-z0-9._-]+)(?:@|==)(\d[A-Za-z0-9._+-]*)$")
_ENTRY_STR = ("id", "title", "description", "category", "transport", "command", "url", "safety", "package", "version",
              "source", "checked")


class MissingSecret(ValueError):
    """A required secret was not given. The app can still add the server and explain what is missing."""


@dataclass
class BuiltServer:
    name: str
    fields: dict
    secrets_env: dict = field(default_factory=dict)
    secrets_header: dict = field(default_factory=dict)

    def __repr__(self) -> str:  # never shows secret values
        return f"BuiltServer(name={self.name!r}, secrets={len(self.secrets_env) + len(self.secrets_header)})"


# ---- loading and checking -----------------------------------------------------------------------

def load_catalog() -> dict:
    try:
        from importlib import resources
        text = resources.files("trigami.mcp").joinpath("catalog.json").read_text(encoding="utf-8")
    except Exception:
        try:
            text = Path(__file__).with_name("catalog.json").read_text(encoding="utf-8")
        except OSError as e:
            raise ValueError("the server catalog file is missing") from e
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ValueError("the server catalog file is not valid JSON") from e
    problems = validate_catalog(data)
    if problems:
        raise ValueError("the server catalog is not valid: " + "; ".join(problems[:5]))
    return data


def _plain_text(*values) -> bool:
    return all(isinstance(v, str) and "<" not in v and ">" not in v for v in values)


def _check_pin(e: dict, where: str, out: list[str]) -> None:
    args = e["args"]
    first = next((a for a in args if isinstance(a, str) and not a.startswith("-")), "")
    pkg, ver = "", ""
    if e["command"] == "npx":
        m = _NPX_PIN.match(first)
        if m:
            pkg, ver = (m.group(1) or "") + m.group(2), m.group(3)
    else:
        m = _UVX_PIN.match(first)
        if m:
            pkg, ver = m.group(1), m.group(2)
    if not ver:
        out.append(f"{where}: the package in the arguments must be pinned to an exact version (not latest, not unpinned)")
    elif pkg != e["package"] or ver != e["version"]:
        out.append(f"{where}: the pinned package and version must match the package and version fields")
    if e["command"] == "npx" and not any(a in ("-y", "--yes") for a in args):
        out.append(f"{where}: npx needs -y so it does not stop to ask a question")


def _check_input(i, e: dict, where: str, out: list[str]) -> str:
    if not isinstance(i, dict):
        out.append(f"{where}: an input is not an object")
        return ""
    for k in ("key", "kind", "label", "hint", "name", "prefix"):
        if not isinstance(i.get(k), str):
            out.append(f"{where}: input field {k} must be text")
    if not isinstance(i.get("required"), bool):
        out.append(f"{where}: input field required must be true or false")
    if "default" in i:
        d = i["default"]
        if not isinstance(d, str) or args_look_secret([d]) or (i.get("kind", "").startswith("secret") and d):
            out.append(f"{where}: an input default must be plain text and never a secret")
    if not _plain_text(i.get("label", ""), i.get("hint", "")):
        out.append(f"{where}: input text cannot hold HTML")
    kind, name = i.get("kind"), i.get("name", "")
    if kind not in KINDS:
        out.append(f"{where}: input kind must be one of {', '.join(KINDS)}")
    elif kind == "secret-env":
        if e.get("transport") != "stdio":
            out.append(f"{where}: an environment secret only fits a stdio server")
        if not isinstance(name, str) or not ENV_NAME_RE.fullmatch(name) or name.upper() in BLOCKED_ENV:
            out.append(f"{where}: the environment variable name is not valid or is blocked")
    elif kind == "secret-header":
        if e.get("transport") != "http":
            out.append(f"{where}: a header secret only fits a remote server")
        if not isinstance(name, str) or not HEADER_NAME_RE.fullmatch(name) or name.lower() in BLOCKED_HEADERS:
            out.append(f"{where}: the header name is not valid or is blocked")
    return i.get("key", "") if isinstance(i.get("key"), str) else ""


def validate_catalog(data) -> list[str]:
    out: list[str] = []
    if not isinstance(data, dict):
        return ["the catalog must be an object"]
    if data.get("version") != SCHEMA_VERSION or isinstance(data.get("version"), bool):
        out.append(f"the catalog version must be {SCHEMA_VERSION}")
    if not isinstance(data.get("updated"), str) or not _DATE_RE.fullmatch(data["updated"]):
        out.append("the catalog needs an updated date such as 2026-11-03")
    servers = data.get("servers")
    if not isinstance(servers, list) or not servers:
        out.append("the catalog needs a list of servers")
        return out
    seen: set[str] = set()
    for n, e in enumerate(servers):
        where = f"entry {n + 1}"
        if not isinstance(e, dict):
            out.append(f"{where} is not an object")
            continue
        where = f"entry {e['id']}" if isinstance(e.get("id"), str) else where
        bad = False
        for k in _ENTRY_STR:
            if not isinstance(e.get(k), str):
                out.append(f"{where}: {k} must be text")
                bad = True
        for k, typ in (("args", list), ("inputs", list), ("needs", list), ("keywords", list)):
            if not isinstance(e.get(k), typ):
                out.append(f"{where}: {k} must be a list")
                bad = True
        if "note" in e and not isinstance(e["note"], str):
            out.append(f"{where}: note must be text")
        if bad:
            continue
        if not NAME_RE.fullmatch(e["id"]):
            out.append(f"{where}: the id must be a valid server name")
        if e["id"] in seen:
            out.append(f"{where}: the id is used twice")
        seen.add(e["id"])
        if not e["description"].strip() or len(e["description"]) >= MAX_DESCRIPTION:
            out.append(f"{where}: the description must be one short sentence (under {MAX_DESCRIPTION} characters)")
        if not _plain_text(e["title"], e["description"], e["safety"], e["category"], e.get("note", ""), *e["keywords"]):
            out.append(f"{where}: text cannot hold HTML")
        if not e["safety"].strip():
            out.append(f"{where}: the safety note is empty")
        if not _DATE_RE.fullmatch(e["checked"]):
            out.append(f"{where}: checked must be a date such as 2026-11-03")
        if not e["source"].startswith("https://"):
            out.append(f"{where}: source must be an https address")
        if not e["package"] or not e["version"]:
            out.append(f"{where}: package and version are required")
        if not all(isinstance(a, str) for a in [*e["args"], *e["needs"], *e["keywords"]]):
            out.append(f"{where}: args, needs and keywords hold text only")
            continue
        if len(e["args"]) > MAX_ARGS or any(len(a) > MAX_FIELD for a in e["args"]):
            out.append(f"{where}: too many or too long arguments")
        if args_look_secret(e["args"]):
            out.append(f"{where}: an argument looks like a secret")
        keys: list[str] = []
        for i in e["inputs"]:
            keys.append(_check_input(i, e, where, out))
        if len(set(keys)) != len(keys) or "" in keys:
            out.append(f"{where}: input keys must be unique and not empty")
        kinds = {i.get("key"): i.get("kind") for i in e["inputs"] if isinstance(i, dict)}
        for ph in {m for a in e["args"] for m in _PLACEHOLDER_RE.findall(a)}:
            if kinds.get(ph) not in ("folder", "file"):
                out.append(f"{where}: the placeholder {{{ph}}} has no folder or file input")
        if e["transport"] == "stdio":
            if e["command"] not in STDIO_COMMANDS:
                out.append(f"{where}: the command must be one of {', '.join(STDIO_COMMANDS)}")
            elif e["args"]:
                _check_pin(e, where, out)
            else:
                out.append(f"{where}: the arguments must name a pinned package")
            if e["url"]:
                out.append(f"{where}: a program entry has no address")
            if not e["needs"] or any(x not in ("node", "uv") for x in e["needs"]):
                out.append(f"{where}: needs must list node and/or uv")
            elif (e["command"] == "npx") != ("node" in e["needs"]) and e["command"] in STDIO_COMMANDS:
                out.append(f"{where}: needs does not match the command")
            if any(isinstance(i, dict) and i.get("kind") == "secret-header" for i in e["inputs"]):
                out.append(f"{where}: a program entry cannot take a header secret")
        elif e["transport"] == "http":
            if not e["url"].startswith("https://") or any(c.isspace() for c in e["url"]):
                out.append(f"{where}: a remote entry needs an https address")
            if e["command"] or e["args"]:
                out.append(f"{where}: a remote entry has no command or arguments")
            if e["needs"] != ["none"]:
                out.append(f"{where}: a remote entry needs [\"none\"]")
            if any(isinstance(i, dict) and i.get("kind") != "secret-header" for i in e["inputs"]):
                out.append(f"{where}: a remote entry only takes header secrets")
        else:
            out.append(f"{where}: transport must be stdio or http")
    return out


# ---- searching and showing --------------------------------------------------------------------

def search(entries, query: str) -> list:
    words = [w for w in str(query or "").lower().split() if w]
    if not words:
        return list(entries)
    out = []
    for e in entries:
        hay = " ".join([str(e.get("title", "")), str(e.get("description", "")), str(e.get("category", "")),
                        " ".join(str(k) for k in e.get("keywords", []))]).lower()
        if all(w in hay for w in words):
            out.append(e)
    return out


def public_entry(entry: dict) -> dict:
    """What the Add screen shows. No input defaults, no values."""
    return {
        "id": entry["id"], "title": entry["title"], "description": entry["description"], "category": entry["category"],
        "transport": entry["transport"], "command": entry["command"], "args": list(entry["args"]), "url": entry["url"],
        "needs": list(entry["needs"]), "safety": entry["safety"], "note": entry.get("note", ""),
        "package": entry["package"], "version": entry["version"], "source": entry["source"], "checked": entry["checked"],
        "keywords": list(entry["keywords"]),
        "inputs": [{k: i[k] for k in ("key", "kind", "label", "hint", "name", "prefix", "required")} for i in entry["inputs"]],
    }


# ---- turning answers into a server -----------------------------------------------------------

def _clean(value, what: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{what} must be text")
    if "\n" in value or "\r" in value or "\x00" in value:
        raise ValueError(f"{what} cannot contain a line break or an invalid character")
    return value.strip()


def _check_path(raw: str, kind: str, title: str) -> str:
    from .store import is_unc
    if is_unc(raw):
        raise ValueError(f"the path for the {title} server cannot be on a network share; copy it to this computer first")
    if not os.path.isabs(raw) and not re.match(r"^[A-Za-z]:[\\/]", raw):
        raise ValueError(f"the path for the {title} server must be a full path")
    p = os.path.normpath(raw)
    try:
        real = os.path.realpath(p)  # a link to a drive or the profile folder is no better than the folder itself
    except (OSError, ValueError):
        real = p
    if is_unc(real):
        raise ValueError(f"the path for the {title} server cannot be on a network share; copy it to this computer first")
    if Path(p).parent == Path(p) or _path_risk(p, strict=True) or _path_risk(real, strict=True) or Path(real).parent == Path(real):
        raise ValueError("choose a specific folder, never a whole drive, your whole user folder or a system folder")
    if kind == "folder" and not os.path.isdir(p):
        raise ValueError(f"that folder does not exist (choose an existing folder for the {title} server)")
    if kind == "file" and not os.path.isfile(p):
        raise ValueError(f"that file does not exist (choose an existing file for the {title} server)")
    return p


def build_server(entry: dict, answers: dict, allow_missing_secrets: bool = False) -> BuiltServer:
    answers = answers if isinstance(answers, dict) else {}
    title = entry["title"]
    paths: dict[str, str] = {}
    secrets_env: dict[str, str] = {}
    secrets_header: dict[str, str] = {}
    missing: list[str] = []
    for i in entry["inputs"]:
        key, kind = i["key"], i["kind"]
        raw = answers.get(key)
        given = raw is not None and (not isinstance(raw, str) or raw.strip() != "")
        if not given:
            if i["required"]:
                if kind.startswith("secret"):
                    missing.append(i["label"])
                    continue
                raise ValueError(f"pick a {'folder' if kind == 'folder' else 'file'} for the {title} server")
            continue
        value = _clean(raw, i["label"])
        if kind in ("folder", "file"):
            paths[key] = _check_path(value, kind, title)
        elif _is_placeholder(value):
            raise ValueError(f"the {i['label']} looks like a placeholder, not a real value")
        elif kind == "secret-env":
            secrets_env[i["name"]] = value
        else:
            secrets_header[i["name"]] = i["prefix"] + value
    if missing and not allow_missing_secrets:
        raise MissingSecret(f"the {title} server needs your {missing[0]}"
                            + (f" (and {len(missing) - 1} more)" if len(missing) > 1 else ""))
    args = [_PLACEHOLDER_RE.sub(lambda m: paths.get(m.group(1), m.group(0)), a) for a in entry["args"]]
    env_names = sorted(i["name"] for i in entry["inputs"] if i["kind"] == "secret-env" and (i["required"] or i["name"] in secrets_env))
    # an optional secret nobody gave is left out, so Test reaches the server and shows its real answer
    header_names = sorted(i["name"] for i in entry["inputs"] if i["kind"] == "secret-header" and (i["required"] or i["name"] in secrets_header))
    fields = {"command": entry["command"], "args": args, "cwd": "", "env_names": env_names,
              "url": entry["url"], "header_names": header_names}
    return BuiltServer(entry["id"], fields, secrets_env, secrets_header)
