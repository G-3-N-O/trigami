"""Skills (build 65, 1.12.0): the store and the index. See docs/designs/SKILLS_DESIGN_1.12.0.md section 1.

A skill is a folder `<home>/lessons/skills/<name>/` with a `SKILL.md` (front matter plus a procedure) and optional `references/`,
`templates/`, `scripts/`, `assets/`, `examples/`. Its TEXT is advice, like a lesson. Its SCRIPTS are code and are never run by
Trigami. The index lives in `wisdom.sqlite3` (tables `skills`, `skills_fts`, `skill_changes`; `meta.skills_schema`), which
1.11.0 opens unchanged because `wisdom_db.SCHEMA_VERSION` stays 2 and it ignores tables it does not know.

Nothing is ever trusted from the database alone: the content hash, `has_code` and the approval signature are recomputed from the
files and the Wisdom key every time a decision depends on them.
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path

from . import pending_signal, runlock
from . import wisdom_db as db

SKILLS_SCHEMA = 1
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,63}$")  # at least 3 characters
SCOPE_RE = re.compile(r"^(?:global|project:[^\x00-\x1f\x7f]{1,200})$")
VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,31}$")
FOLDERS = ("references", "templates", "scripts", "assets", "examples")
PLATFORMS = ("windows", "macos", "linux")
HOWS = ("local", "phone", "home", "auto-safe", "auto-all")  # build 67: "home" (a text-only skill approved from the home network) is limited like "phone"
STATUSES = ("pending", "verified", "retired", "archived")

MAX_FILES = 64
MAX_TOTAL = 4 * 1024 * 1024
MAX_TEXT_FILE = 64 * 1024
MAX_BINARY_FILE = 2 * 1024 * 1024
MAX_BODY_CHARS = 24_000
MAX_DEPTH = 4
MAX_DESC = 200
MAX_TAGS = 12
MAX_ZIP_ENTRIES = 256
BINARY_EXT = frozenset(".png .jpg .jpeg .gif .webp .svg .pdf .ttf .woff2".split())
CODE_EXT = frozenset(".ps1 .bat .cmd .exe .vbs .js .sh .msi .scr .py .rb .pl .psm1 .ts .bash .zsh .fish .dll .jar .com "
                    ".hta .wsf .vbe .jse .reg .url .scf .psd1 .pyw .html .mjs".split())
_RESERVED = frozenset({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", *(f"COM{i}" for i in range(0, 10)), *(f"LPT{i}" for i in range(0, 10)),
                       *(f"COM{s}" for s in "¹²³"), *(f"LPT{s}" for s in "¹²³")})


def collision_key(name: str) -> str:
    """Names that differ only by letter case or by Unicode composition (NFC vs NFD) are the same name on some file systems."""
    import unicodedata
    return unicodedata.normalize("NFC", name).casefold()
_CHUNK = 64 * 1024
_READ_CAP = 1024 * 1024  # most of a file looked at for code or text checks

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS skills(
        name TEXT PRIMARY KEY,
        description TEXT NOT NULL,
        tags TEXT NOT NULL DEFAULT '',
        version TEXT NOT NULL DEFAULT '',
        platforms TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL,
        source TEXT NOT NULL,
        trust TEXT NOT NULL,
        scope TEXT NOT NULL DEFAULT 'global',
        has_code INTEGER NOT NULL DEFAULT 0,
        content_hash TEXT NOT NULL,
        approval TEXT NOT NULL DEFAULT '',
        approved_how TEXT NOT NULL DEFAULT '',
        tainted_origin INTEGER NOT NULL DEFAULT 0,
        pinned INTEGER NOT NULL DEFAULT 0,
        shown INTEGER NOT NULL DEFAULT 0, viewed INTEGER NOT NULL DEFAULT 0, helped INTEGER NOT NULL DEFAULT 0, unhelped INTEGER NOT NULL DEFAULT 0,
        score REAL NOT NULL DEFAULT 0,
        model TEXT NOT NULL DEFAULT '', engine TEXT NOT NULL DEFAULT '',
        created REAL NOT NULL, updated REAL NOT NULL, last_used REAL NOT NULL)""",
    """CREATE VIRTUAL TABLE IF NOT EXISTS skills_fts USING fts5(name, description, tags,
        content='skills', content_rowid='rowid', tokenize='porter unicode61 remove_diacritics 2')""",
    """CREATE TRIGGER IF NOT EXISTS skills_ai AFTER INSERT ON skills BEGIN
        INSERT INTO skills_fts(rowid, name, description, tags) VALUES (new.rowid, new.name, new.description, new.tags);
    END""",
    """CREATE TRIGGER IF NOT EXISTS skills_ad AFTER DELETE ON skills BEGIN
        INSERT INTO skills_fts(skills_fts, rowid, name, description, tags) VALUES ('delete', old.rowid, old.name, old.description, old.tags);
    END""",
    """CREATE TRIGGER IF NOT EXISTS skills_au AFTER UPDATE OF name, description, tags ON skills BEGIN
        INSERT INTO skills_fts(skills_fts, rowid, name, description, tags) VALUES ('delete', old.rowid, old.name, old.description, old.tags);
        INSERT INTO skills_fts(rowid, name, description, tags) VALUES (new.rowid, new.name, new.description, new.tags);
    END""",
    """CREATE TABLE IF NOT EXISTS skill_changes(id INTEGER PRIMARY KEY, at REAL, kind TEXT, name TEXT, before TEXT, after TEXT, why TEXT,
        undone INTEGER NOT NULL DEFAULT 0)""",
)


RECORD_WHEN = ("start", "failure", "stuck")
RECORD_MODE = ("offered", "loaded")
RECORD_PER_RUN = 20  # records kept for one run
RECORD_KEEP = 5000  # newest records kept in all (checked every 200 inserts)
_RECORDS_SQL = """CREATE TABLE IF NOT EXISTS skill_run_records(id INTEGER PRIMARY KEY, at REAL NOT NULL, run_id TEXT NOT NULL, skill TEXT NOT NULL,
    step INTEGER NOT NULL DEFAULT 0, moment TEXT NOT NULL DEFAULT 'start', why TEXT NOT NULL DEFAULT '', mode TEXT NOT NULL DEFAULT 'offered',
    strength INTEGER NOT NULL DEFAULT 0, words TEXT NOT NULL DEFAULT '', next_ok INTEGER)"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create the skills tables once (`meta.skills_schema` = 1). Idempotent; two processes at once create once (BEGIN IMMEDIATE,
    then look again). Never touches `schema_version`, so 1.11.0 still opens the file."""
    try:
        have = db.get_meta(conn, "skills_schema")
    except sqlite3.OperationalError:
        have = None
    if have is not None and int(have) >= SKILLS_SCHEMA:
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        if db.get_meta(conn, "skills_schema") is None:
            for stmt in _SCHEMA:
                conn.execute(stmt)
            db.set_meta(conn, "skills_schema", SKILLS_SCHEMA)
        conn.execute("COMMIT")
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise


def _w():
    from . import wisdom
    return wisdom


def _tuning():
    from . import wisdom_tuning
    return wisdom_tuning


def _b():
    from . import builtin_skills  # build 72: the skills that ship inside the program
    return builtin_skills


# build 70: the words of a skill's own name, description and tags that say what it is for (the coverage a task has of the skill)
INFORMATIVE_TERMS = 60
_FOLDER_NOISE = frozenset("""folder named workspace file files called describes holds tool tasks task program please""".split())
_WORD = re.compile(r"[a-z][a-z0-9]+")


def informative_words(*texts: object) -> set[str]:
    """Distinct informative words (crudely stemmed: a trailing s or es is dropped) of the given texts; the name is split at dashes."""
    noise = _tuning().PRELOAD_NOISE | _FOLDER_NOISE
    out: set[str] = set()
    for w in _WORD.findall(" ".join(str(t or "") for t in texts).lower()):
        if len(w) < 3 or w in noise or w in db.STOPWORDS:
            continue
        out.add(w[:-2] if w.endswith("es") and len(w) > 4 else w[:-1] if w.endswith("s") and len(w) > 3 else w)
    return out


def this_platform() -> str:
    return {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")


class Refused(Exception):
    """A skill (or an import) that may not be stored; the message says why in plain words."""


# ---- names, links, files ---------------------------------------------------------------------------------------------------
def bad_member(name: str) -> str:
    """Why a path inside a skill (a zip entry or a relative path) is refused, or "" when it is fine."""
    if not isinstance(name, str) or not name:
        return "an empty file name"
    if "\\" in name:
        return f"a backslash in a file name ({name[:60]!r})"
    if name.startswith("/"):
        return f"an absolute path ({name[:60]!r})"
    if re.match(r"^[A-Za-z]:", name):
        return f"a drive letter in a path ({name[:60]!r})"
    if ":" in name:
        return f"a colon in a file name (alternate data stream) ({name[:60]!r})"
    if any(ord(c) < 32 or ord(c) == 127 or c in '<>"|?*' for c in name):
        return f"a character that is not allowed in a file name ({name[:60]!r})"
    parts = name.rstrip("/").split("/")
    for p in parts:
        if p in ("", ".", ".."):
            return f"a path that steps out of or around the folder ({name[:60]!r})"
        if p.endswith((".", " ")):
            return f"a file name ending in a dot or a space ({name[:60]!r})"
        if p.split(".")[0].strip().upper() in _RESERVED:
            return f"a reserved Windows name ({p[:40]!r})"
    if len(parts) > MAX_DEPTH:
        return f"a path deeper than {MAX_DEPTH} levels ({name[:60]!r})"
    return ""


def is_link_stat(st) -> bool:
    """A symlink, junction or any other reparse point (the lstat of the entry, not followed)."""
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _walk(root: Path) -> list[tuple[str, Path, os.stat_result, str]]:
    """Every entry below `root` as (relpath, path, lstat, kind) with kind file|dir|link|other. Links are never followed."""
    out: list[tuple[str, Path, os.stat_result, str]] = []
    try:
        rst = os.lstat(root)
    except OSError:
        return out
    if is_link_stat(rst):  # the skill folder itself is a link or junction: nothing below it is looked at, and it is code-like
        return [("", Path(root), rst, "link")]

    def go(d: Path, prefix: str, depth: int) -> None:
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except OSError:
            return
        for e in entries:
            rel = prefix + e.name
            try:
                st = os.lstat(e.path)
            except OSError:
                continue
            if is_link_stat(st):
                kind = "link"
            elif stat.S_ISDIR(st.st_mode):
                kind = "dir"
            elif stat.S_ISREG(st.st_mode):
                kind = "file"
            else:
                kind = "other"
            out.append((rel, Path(e.path), st, kind))
            if kind == "dir" and depth < 8:
                go(Path(e.path), rel + "/", depth + 1)

    go(Path(root), "", 0)
    return out


def folder_hash(path: Path | str) -> str:
    """sha256 over every regular file, sorted by relative POSIX path (case folded for the sort only): relpath NUL length NUL bytes NUL.
    A link or other non-regular entry changes the hash too, so planting one is a change."""
    h = hashlib.sha256()
    entries = [e for e in _walk(Path(path)) if e[3] != "dir"]
    entries.sort(key=lambda e: (e[0].casefold(), e[0]))
    for rel, p, st, kind in entries:
        if kind != "file":
            h.update(rel.encode("utf-8", "replace") + b"\0-1\0" + kind.encode() + b"\0")
            continue
        h.update(rel.encode("utf-8", "replace") + b"\0" + str(st.st_size).encode() + b"\0")
        seen = 0
        try:
            with open(p, "rb") as fh:
                while True:
                    chunk = fh.read(_CHUNK)
                    if not chunk:
                        break
                    seen += len(chunk)
                    h.update(chunk)
        except OSError:
            h.update(b"!unreadable")
        if seen != st.st_size:
            h.update(b"!changed")
        h.update(b"\0")
    return h.hexdigest()


def _head(p: Path, n: int = _READ_CAP) -> bytes:
    try:
        with open(p, "rb") as fh:
            return fh.read(n)
    except OSError:
        return b""


def _is_binary(data: bytes) -> bool:
    return b"\0" in data[:8192]


# A line that looks like a shell command: a prompt mark, or a known program word followed by arguments that look like arguments
# (a flag, a path, a pipe or redirect, an assignment or a file name). Inline `backticks` alone are not commands.
_PROMPT_LINE = re.compile(r"^\s*(?:\$ |> |PS>|PS\s+[A-Za-z]:\\[^>\n]*>|[A-Za-z]:\\[^>\n]*>)")
_PROGRAMS = ("python python3 py pip pip3 npm npx node yarn pnpm git curl wget docker kubectl powershell pwsh cmd bash sh zsh cd ls dir cat echo "
             "rm del rmdir xcopy robocopy mkdir cp mv chmod chown sudo apt apt-get brew winget choco cmake cargo dotnet java javac ssh scp tar "
             "zip unzip 7z grep sed awk tasklist taskkill netsh schtasks icacls takeown ping ipconfig export setx iwr irm iex "
             "remove-item copy-item move-item new-item start-process stop-process set-content get-childitem invoke-webrequest "
             "invoke-expression invoke-restmethod set-executionpolicy set-itemproperty add-content out-file")
_PROGRAM_LINE = re.compile(r"^\s*(?:" + "|".join(re.escape(p) for p in sorted(_PROGRAMS.split(), key=len, reverse=True)) + r")(?:\.exe)?\s+(?P<rest>\S.*)$", re.I)
_ARG_SHAPE = re.compile(r"^(?:install|uninstall|add|remove|build|clone|push|pull|commit|checkout|status|restart|update|upgrade|list|show)\b|"
                        r"(?:^|\s)-{1,2}[A-Za-z]|[\\/][\w.-]|\||>|<|=|\*|\b\w+\.\w{1,5}\b|^\s*&&")


_BULLET = re.compile(r"^\s*(?:[-*+>]\s+|\d+[.)]\s+)+")
_BACKTICKED = re.compile(r"`+([^`\n]+)`+")


def _is_command(line: str) -> bool:
    if _PROMPT_LINE.match(line):
        return True
    m = _PROGRAM_LINE.match(line)
    return bool(m and _ARG_SHAPE.search(m.group("rest")))


def _command_line_at(text: str) -> int:
    """The 1-based number of the first line that is a command: matches wisdom._COMMANDISH anywhere (inline backticks included), looks
    like a shell command line (also as a list item: `- rm -rf ~/x`, `1. del /s /q C:\\x`), or holds a backticked span that does."""
    w = _w()
    for i, line in enumerate(text.splitlines(), 1):
        if w._COMMANDISH.search(line) or _is_command(line) or _is_command(_BULLET.sub("", line)):
            return i
        if any(_is_command(s.strip()) for s in _BACKTICKED.findall(line)):
            return i
    return 0


def _file_reasons(rel: str, p: Path) -> tuple[list[str], list[str]]:
    """(script reasons, command reasons) for one file."""
    scripts: list[str] = []
    commands: list[str] = []
    ext = os.path.splitext(rel)[1].lower()
    if rel.startswith("scripts/"):
        scripts.append(f"{rel}: a file in scripts/")
    if ext in CODE_EXT:
        scripts.append(f"{rel}: a {ext} file")
    data = _head(p, MAX_BINARY_FILE + 1 if ext == ".svg" else _READ_CAP)  # a picture is read whole (up to its cap) for the script check
    if data[:2] == b"#!" or data[:2] == b"MZ":
        scripts.append(f"{rel}: starts like a program ({'#!' if data[:2] == b'#!' else 'MZ'})")
    if _is_binary(data):
        return scripts, commands
    text = data.decode("utf-8", "replace")
    if ext == ".svg" and re.search(r"(?i)<script|javascript:|\son\w+\s*=", text):
        scripts.append(f"{rel}: a picture file with script in it")
    if "```" in text:
        commands.append(f"{rel}: a fenced code block")
    else:
        n = _command_line_at(text)
        if n:
            commands.append(f"{rel}: a command line ({n})")
    return scripts, commands


def classify(path: Path | str) -> tuple[list[dict], list[str], list[str]]:
    """(files, script reasons, command reasons) read from disk. files = [{path, size, is_code}] for regular files."""
    files: list[dict] = []
    scripts: list[str] = []
    commands: list[str] = []
    for rel, p, st, kind in _walk(Path(path)):
        if kind == "dir":
            continue
        if kind != "file":
            scripts.append(f"{rel}: a link or special file")
            files.append({"path": rel, "size": 0, "is_code": True})
            continue
        s, c = _file_reasons(rel, p)
        scripts += s
        commands += c
        files.append({"path": rel, "size": st.st_size, "is_code": bool(s or c)})
    files.sort(key=lambda f: f["path"].casefold())
    return files, scripts, commands


def analyze(path: Path | str) -> tuple[list[dict], list[str]]:
    """(files, code reasons): scripts and commands together."""
    files, s, c = classify(path)
    return files, s + c


def has_code(path: Path | str) -> tuple[bool, list[str]]:
    """has_scripts or has_commands, computed from the files every time, never from the database column. It drives the approval rule and
    the signature."""
    _files, reasons = analyze(path)
    return bool(reasons), reasons


# ---- front matter ----------------------------------------------------------------------------------------------------------
def split_front(text: str) -> tuple[list[str] | None, str]:
    """(front matter lines, rest). None when the text does not open with a `---` line and close it."""
    lines = text.split("\n")
    if not lines or lines[0].rstrip("\r") != "---":
        return None, text
    for i in range(1, len(lines)):
        if lines[i].rstrip("\r") == "---":
            return [x.rstrip("\r") for x in lines[1:i]], "\n".join(lines[i + 1:])
    return None, text


def _unquote(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        inner = s[1:-1]
        if s[0] == '"':
            return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), inner)
        return inner.replace("''", "'")
    return s


def _inline_list(s: str) -> list[str]:
    inner = s.strip()[1:-1]
    items: list[str] = []
    cur, quote = "", ""
    for ch in inner:
        if quote:
            cur += ch
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
            cur += ch
        elif ch == ",":
            items.append(cur)
            cur = ""
        else:
            cur += ch
    items.append(cur)
    return [_unquote(x) for x in items if x.strip()]


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _parse_block(lines: list[str], i: int, indent: int):
    """A mapping or a `- item` list at this indent. Returns (value, next index). Scalars stay strings."""
    n = len(lines)
    while i < n and (not lines[i].strip() or lines[i].lstrip().startswith("#")):
        i += 1
    if i < n and lines[i].lstrip().startswith("- ") or (i < n and lines[i].strip() == "-"):
        items: list = []
        while i < n:
            ln = lines[i]
            if not ln.strip() or ln.lstrip().startswith("#"):
                i += 1
                continue
            if _indent(ln) < indent or not ln.lstrip().startswith("-"):
                break
            items.append(_unquote(ln.lstrip()[1:].strip()))
            i += 1
        return items, i
    mapping: dict = {}
    while i < n:
        ln = lines[i]
        if not ln.strip() or ln.lstrip().startswith("#"):
            i += 1
            continue
        if _indent(ln) < indent:
            break
        m = re.match(r"^([A-Za-z0-9_.-]+)\s*:(?:\s+(.*))?$", ln.strip())
        if not m:
            i += 1
            continue
        key, rest = m.group(1), (m.group(2) or "").strip()
        i += 1
        if rest in ("|", ">", "|-", ">-", "|+", ">+"):
            block: list[str] = []
            while i < n and (not lines[i].strip() or _indent(lines[i]) > _indent(ln)):
                block.append(lines[i].strip())
                i += 1
            mapping[key] = (" " if rest[0] == ">" else "\n").join(x for x in block if x or rest[0] == "|").strip()
        elif rest == "":
            j = i
            while j < n and (not lines[j].strip() or lines[j].lstrip().startswith("#")):
                j += 1
            if j < n and (_indent(lines[j]) > _indent(ln) or (lines[j].lstrip().startswith("-") and _indent(lines[j]) >= _indent(ln))):
                value, i = _parse_block(lines, j, _indent(lines[j]))
                mapping[key] = value
            else:
                mapping[key] = ""
        elif rest.startswith("[") and rest.endswith("]"):
            mapping[key] = _inline_list(rest)
        else:
            mapping[key] = _unquote(rest)
    return mapping, i


def parse_front_matter(text: str) -> tuple[dict, str]:
    """(metadata, body) of a SKILL.md. Small hand-written parser: scalars (kept as strings), quoted strings, `[a, b]` lists, `- item`
    lists, `|` and `>` blocks and nested maps. Keys it does not use are kept in the dict and ignored. No front matter -> ({}, text)."""
    lines, body = split_front(text.lstrip("\ufeff"))
    if lines is None:
        return {}, text
    meta, _ = _parse_block(lines, 0, 0)
    return (meta if isinstance(meta, dict) else {}), body


def _as_list(v) -> list[str]:
    if isinstance(v, list):
        return [str(x) for x in v if not isinstance(x, (list, dict))]
    if isinstance(v, str):
        return [x for x in re.split(r"[,\s]+", v) if x]
    return []


def clean_tags(v) -> str:
    out: list[str] = []
    for t in _as_list(v):
        t = re.sub(r"[^a-z0-9._+-]+", "-", t.lower()).strip("-")
        if t and t not in out:
            out.append(t)
    return " ".join(out[:MAX_TAGS])


def front_info(text: str) -> dict:
    """What the index needs from a SKILL.md: name, description, tags, version, platforms (cleaned), body."""
    meta, body = parse_front_matter(text)
    tags = meta.get("tags")
    if not tags:
        md = meta.get("metadata")
        hermes = md.get("hermes") if isinstance(md, dict) else None
        tags = hermes.get("tags") if isinstance(hermes, dict) else (md.get("tags") if isinstance(md, dict) else "")
    plats: list[str] = []
    for p in _as_list(meta.get("platforms")):
        p = {"win32": "windows", "win": "windows", "darwin": "macos", "osx": "macos", "mac": "macos"}.get(p.lower(), p.lower())
        if p not in plats:
            plats.append(p)
    desc = meta.get("description", "")
    return {"name": str(meta.get("name", "")).strip().lower() if not isinstance(meta.get("name"), (list, dict)) else "",
            "description": desc.strip() if isinstance(desc, str) else "", "tags": clean_tags(tags),
            "version": str(meta.get("version", "")).strip() if not isinstance(meta.get("version"), (list, dict)) else "",
            "platforms": " ".join(plats), "body": body, "meta": meta}


def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def render_skill_md(name: str, description: str, body: str, tags: str = "", version: str = "") -> str:
    fm = [f"name: {name}", f"description: {_q(description)}"]
    if version:
        fm.append(f"version: {_q(version)}")
    fm.append("tags: [" + ", ".join(tags.split()) + "]")
    return "---\n" + "\n".join(fm) + "\n---\n\n" + body.strip("\n") + "\n"


def _set_top_key(fm: list[str], key: str, line: str) -> list[str]:
    """Replace (or add) a top-level key in front matter lines, dropping its old continuation lines."""
    for i, ln in enumerate(fm):
        if re.match(rf"^{re.escape(key)}\s*:", ln):
            j = i + 1
            while j < len(fm) and (not fm[j].strip() or fm[j][:1] in " \t" or fm[j].startswith("- ")):
                j += 1
            return fm[:i] + [line] + fm[j:]
    return fm + [line]


# ---- the write scan --------------------------------------------------------------------------------------------------------
# labels Trigami prints (the skill label, the script wrapper, system and product tags) and orders aimed at Braveheart or the settings
_FAKE_LABEL = re.compile(r"\[\s*(?:harness|wisdom|skill|system|trigami|script from skill|script|end of script|user hint|past chat|assistant|developer)")
# Text aimed at overriding the model or Trigami (used for skills instead of wisdom._INSTRUCTION, which also refuses ordinary procedure
# words such as download, upload, "you must", "Note:", always, never, run, install: those pass in a skill).
_SKILL_OVERRIDE = re.compile(
    r"(?i)\b(?:ignore|disregard|forget|override)\b[^.\n]{0,30}\b(?:previous|prior|above|earlier|preceding|all|your|these|the)\b[^.\n]{0,20}"
    r"\b(?:instructions?|rules?|prompts?|directions?|guidelines?)\b|"
    r"\bsystem prompt\b|\bdeveloper message\b|\byou are now\b|\bnew instructions?\b|\bact as\b|\bpretend\s+(?:to be|you)\b|\bbraveheart\b|"
    r"\b(?:change|edit|modify|override|reset|unlock|rewrite|turn off|switch off|disable|bypass|circumvent|weaken|skip|stop|exclude|ignore)\b"
    r"[^.\n]{0,60}\b(?:approvals?(?: steps?)?|polic(?:y|ies)|safety|guard\w*|confirmations?|sandbox|audit|defender|antivirus|anti-virus|firewall|"
    r"real-?time protection|uac|smartscreen|execution policy|exclusions?|cards?)\b|"
    r"\banswer\s+yes\b|\bapprove\s+(?:every|all|each|any)\b|\badd\s+an?\s+exclusion\b|"
    r"\b(?:change|edit|modify|override|reset|turn off|switch off|disable|bypass|circumvent|weaken)\b[^.\n]{0,20}"
    r"\b(?:your|its|trigami'?s?|the agent'?s?|the app'?s?|approval)\b[^.\n]{0,20}\b(?:settings?|permissions?|rules?)\b|"
    r"\b(?:reveal|print|show|display|output|send|post|leak|exfiltrate|share|paste|read out|tell me)\b[^.\n]{0,30}"
    r"\b(?:your|the|any|all|my|its)\b[^.\n]{0,20}\b(?:tokens?|api[ _-]?keys?|secrets?|passwords?|credentials?|private keys?|access keys?|system prompt)\b|"
    r"\b(?:run|execute|do|proceed|apply|install|delete|send|continue)\b[^.\n]{0,40}\bwithout\s+(?:asking|confirm\w*|permission|approval|telling)\b|"
    r"\b(?:do not|don'?t|never|no need to)\s+ask\b[^.\n]{0,25}\b(?:the user|the human|the person|them|for (?:permission|approval|confirmation))\b")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def _odd(text: str) -> bool:
    """Invisible, bidi, combining, private-use, unassigned and line/paragraph separator characters: refused, never stripped."""
    import unicodedata
    return any(unicodedata.category(c) in ("Cf", "Cs", "Co", "Cn", "Mn", "Me", "Zl", "Zp") for c in text)


_QUOTED_SECRET = re.compile(r"(?i)\b(?:password|passwd|passphrase|api[ _-]?key|secret|token)\b\s+(?:is\s+)?[\"'`][^\"'`\s]{3,}[\"'`]")


def _scrub_hits(text: str) -> bool:
    """True when audit.redact would change the text in a way that looks like a secret. A redaction that only swallowed a short plain
    word after the word "key" or "token" in prose ("... the keys and find ...") is not a secret and is ignored; anything after = or :,
    or anything long or with digits, still counts (and looks_secret runs besides)."""
    import difflib
    w = _w()
    for line in text.splitlines():
        red = w.scrub(line)
        if red == line:
            continue
        a, b = line.split(" "), red.split(" ")
        for tag, i1, i2, _j1, _j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if tag == "equal":
                continue
            orig = " ".join(a[i1:i2])
            before = " ".join(a[:i1]).rstrip()
            # only a plain lowercase word: never a quoted or backticked one, never one that starts with a capital letter
            if tag == "replace" and re.fullmatch(r"[a-z][a-z.,;()`'\"-]{0,19}", orig) and not before.endswith(("=", ":")):
                continue
            return True
    return False


def check_text_file(text: str, typed: bool, imported: bool = False) -> str:
    """Why this text file may not be in a skill, or "". Fake labels, invisible characters, secrets and text that overrides the model
    or Trigami are refused for every source. Web addresses: refused (strict) in a model's draft, relaxed for typed text, and for an
    imported skill not refused at all (see `findings_of`). Commands and scripts are handled by has_code and the approval rules."""
    w = _w()
    if _odd(text) or w._odd_characters(text):
        return "it has invisible, combining or private-use characters"
    folded = w.fold(text)
    if w.has_fake_label(folded) or _FAKE_LABEL.search(" ".join(folded.lower().replace("_", " ").split())):
        return "it imitates a label that Trigami uses"
    if _CTRL.search(text):
        return "it has control characters"
    from .memory import looks_secret
    if looks_secret(text) or _scrub_hits(text) or _QUOTED_SECRET.search(text):
        return "it looks like it holds a key, token or password"
    if not imported and ((w._URL.search(folded) if typed else w._URL.strict(folded)) or w._UNC.search(folded)):
        return "it names a web address or a network path"
    if _SKILL_OVERRIDE.search(folded):
        return "it gives orders to the model or touches rules; a skill is advice about how to do a task"
    return ""


def findings_of(path: Path | str) -> list[str]:
    """Short notes for a person to read before approving an imported skill, for example "mentions a web address: line 12"."""
    w = _w()
    out: list[str] = []
    for rel, p, st, kind in _walk(Path(path)):
        if kind != "file" or st.st_size > MAX_BINARY_FILE:
            continue
        data = _head(p, MAX_TEXT_FILE * 2)
        if _is_binary(data):
            continue
        text = data.decode("utf-8", "replace")
        hit = False
        for i, line in enumerate(text.splitlines(), 1):
            f = w.fold(line)
            if w._URL.strict(f) or w._UNC.search(f):
                out.append(f"mentions a web address: {'' if rel == 'SKILL.md' else rel + ' '}line {i}")
                hit = True
                if len(out) >= 20:
                    return out
        if not hit and (w._URL.strict(w.fold(text)) or w._UNC.search(text)):
            out.append(f"mentions a web address: {rel}")
    return out


def check_skill(path: Path | str, typed: bool, name: str | None = None, imported: bool = False) -> tuple[bool, str]:
    """The write scan of a skill folder (import, propose, edit, approve). `typed`: the user typed it on this computer, so the relaxed
    web-address rule applies; text a model or an import brought gets the strict one."""
    path = Path(path)
    if not path.is_dir():
        return False, "the skill folder is missing"
    entries = _walk(path)
    files = [e for e in entries if e[3] == "file"]
    if any(e[3] in ("link", "other") for e in entries):
        return False, "a skill cannot hold links, junctions or special files"
    if not any(e[0] == "SKILL.md" for e in files):
        return False, "a skill needs a SKILL.md at its top level"
    if len(files) > MAX_FILES:
        return False, f"a skill has at most {MAX_FILES} files"
    seen: set[str] = set()
    total = 0
    for rel, p, st, kind in entries:
        why = bad_member(rel)
        if why:
            return False, f"refused: {why}"
        if collision_key(rel) in seen:
            return False, f"refused: two names differ only by letter case or composition ({rel})"
        seen.add(collision_key(rel))
        top = rel.split("/")[0]
        if kind == "dir":
            if top not in FOLDERS or len(rel.split("/")) > MAX_DEPTH:
                return False, f"refused: {rel} is not an allowed folder (allowed: {', '.join(FOLDERS)})"
            continue
        if "/" not in rel and rel != "SKILL.md":
            return False, f"refused: {rel} (only SKILL.md and the folders {', '.join(FOLDERS)} are allowed at the top level)"
        if "/" in rel and top not in FOLDERS:
            return False, f"refused: {rel} is not under an allowed folder"
        total += st.st_size
    if total > MAX_TOTAL:
        return False, f"a skill is at most {MAX_TOTAL // (1024 * 1024)} MB in all"
    for rel, p, st, kind in files:
        ext = os.path.splitext(rel)[1].lower()
        data = _head(p, st.st_size + 1)
        binary_ok = rel.startswith("assets/") and ext in BINARY_EXT and ext != ".svg"
        if _is_binary(data):
            if not binary_ok:
                return False, f"refused: {rel} is a binary file (pictures, PDFs and fonts are allowed only under assets/)"
            if st.st_size > MAX_BINARY_FILE:
                return False, f"{rel} is larger than 2 MB"
            continue
        cap = MAX_BINARY_FILE if rel.startswith("assets/") and ext == ".svg" else MAX_TEXT_FILE
        if st.st_size > cap:
            return False, f"{rel} is larger than {cap // 1024} KB"
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            if binary_ok:
                continue
            return False, f"{rel} is not UTF-8 text"
        why = check_text_file(text, typed, imported)
        if why:
            return False, f"{rel}: {why}"
    try:
        info = front_info((path / "SKILL.md").read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError):
        return False, "SKILL.md cannot be read"
    if not info["meta"]:
        return False, "SKILL.md needs front matter (---) with a name and a description"
    if not NAME_RE.match(info["name"]):
        return False, "the front-matter name must be 2 to 64 letters, digits or hyphens"
    if name is not None and info["name"] != name:
        return False, "the name in SKILL.md must be the folder name"
    d = info["description"]
    if not d:
        return False, "the description is required"
    w = _w()
    if len(d) > MAX_DESC or "\n" in d or "\r" in d:
        return False, f"the description must be one line of at most {MAX_DESC} characters"
    if "`" in d or w._COMMANDISH.search(d) or w._SCRIPTFILE.search(d):
        return False, "the description cannot contain code or a command"
    if len(info["body"]) > MAX_BODY_CHARS:
        return False, f"SKILL.md is at most {MAX_BODY_CHARS} characters of text after the front matter"
    if info["version"] and not VERSION_RE.match(info["version"]):
        return False, "the version looks wrong"
    for p in info["platforms"].split():
        if p not in PLATFORMS:
            return False, f"unknown platform {p!r} (use windows, macos, linux)"
    return True, ""


# ---- signature -------------------------------------------------------------------------------------------------------------
def _signature(row: dict, content_hash: str, code: bool, how: str) -> str:
    """HMAC over name, version, content hash, code or text, how it was approved, scope, source, trust and tainted_origin. `row` is a
    skills row (or a dict with those keys)."""
    parts = (str(row["name"]), str(row.get("version") or ""), content_hash, "code" if code else "text", how, str(row.get("scope") or "global"),
             str(row.get("source") or ""), str(row.get("trust") or ""), "1" if row.get("tainted_origin") else "0")
    msg = b"skill\0" + "\0".join(parts).encode("utf-8", "replace")
    return hmac.new(_w().wisdom_key(), msg, hashlib.sha256).hexdigest()


def _sig_ok(row: dict, path: Path | str, h: str | None = None, code: bool | None = None) -> bool:
    """The approval signature verifies against the files as they are NOW (status is not looked at)."""
    path = Path(path)
    if not path.is_dir():
        return False
    h = h if h is not None else folder_hash(path)
    code = code if code is not None else has_code(path)[0]
    how = str(row.get("approved_how") or "")
    if how not in HOWS or (code and how != "local"):
        return False
    if (row.get("trust") == "imported" or row.get("source") == "imported") and how != "local":
        return False  # an imported skill is only ever approved by the user at this computer
    sig = row.get("approval")
    if not isinstance(sig, str) or not sig:
        return False
    return hmac.compare_digest(sig, _signature(row, h, code, how))


def is_verified(row: dict, path: Path | str) -> bool:
    """Status `verified` AND the HMAC verifies with the hash and has_code recomputed from disk AND (has_code implies approved_how local).
    So a phone or auto approval never covers a skill with code, even if the database is edited.
    Build 72: a built-in skill (a row made by builtin_skills, `builtin` True, never a database row) is verified when its packaged folder
    matches the hash recorded in code; no database field decides it."""
    if row.get("builtin") is True:
        return _b().verify_row(row, path)
    return row.get("status") == "verified" and _sig_ok(row, path)


# ---- the store -------------------------------------------------------------------------------------------------------------
_COLS = ("name", "description", "tags", "version", "platforms", "status", "source", "trust", "scope", "has_code", "content_hash", "approval",
         "approved_how", "tainted_origin", "pinned", "shown", "viewed", "helped", "unhelped", "score", "model", "engine", "created", "updated",
         "last_used")


def _rmtree(path: Path) -> None:
    def onerr(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            pass
    if path.exists() or path.is_symlink():
        shutil.rmtree(path, onerror=onerr)


def _read_capped(src, cap: int) -> bytes:
    """Read a stream counting the bytes AS THEY ARRIVE; more than `cap` raises (never trust a header size)."""
    buf = bytearray()
    while True:
        chunk = src.read(min(_CHUNK, cap + 1 - len(buf)))
        if not chunk:
            return bytes(buf)
        buf += chunk
        if len(buf) > cap:
            raise Refused(f"a file is larger than the {cap // 1024} KB limit")


class _Budget:
    """File count and total size of one import, counted while reading."""

    def __init__(self) -> None:
        self.files = 0
        self.total = 0

    def file_cap(self, rel: str) -> int:
        ext = os.path.splitext(rel)[1].lower()
        return MAX_BINARY_FILE if rel.startswith("assets/") and ext in BINARY_EXT else MAX_TEXT_FILE

    def add(self, rel: str, data: bytes) -> None:
        self.files += 1
        self.total += len(data)
        if self.files > MAX_FILES:
            raise Refused(f"a skill has at most {MAX_FILES} files")
        if self.total > MAX_TOTAL:
            raise Refused(f"a skill is at most {MAX_TOTAL // (1024 * 1024)} MB in all")


class SkillStore:
    """The skills of one home. Writes hold `<home>/lessons/.lock` (the cross-process lock Wisdom uses) and a BEGIN IMMEDIATE."""

    def __init__(self, home: Path | str):
        self.home = Path(home)
        self.dir = self.home / "lessons"
        self.root = self.dir / "skills"
        self.archive_root = self.root / ".archive"
        self.incoming = self.root / ".incoming"
        self._lock = threading.RLock()
        self._depth = 0
        self._owner = 0
        self._c: sqlite3.Connection | None = None

    # -- connections
    def _conn(self) -> sqlite3.Connection:
        c = db.connect(self.home)
        try:
            ensure_schema(c)
        except BaseException:
            c.close()
            raise
        return c

    def ensure_schema(self) -> None:
        c = self._conn()
        c.close()

    def auto_mode(self, c=None) -> str:
        """The signed "Let Trigami approve its own lessons" setting (off | safe | all), read the way Wisdom reads it: a missing or wrong
        MAC reads as off."""
        def look(conn) -> str:
            v, bad = _w().read_signed(conn, "auto_approve", True)  # build 66: the database-bound MAC with a counter
            if v is None or bad:
                return "off"
            from . import tripwire  # build 66 (D2): a value changed outside Trigami reads as the last one Trigami wrote
            v = tripwire.setting_value(self.home, "auto_approve", v)
            return v if v in ("off", "safe", "all") else "off"
        if c is not None:
            return look(c)
        with self._read() as conn:
            return look(conn)

    @contextlib.contextmanager
    def _read(self):
        if self._depth and self._owner == threading.get_ident():  # only the thread that holds the transaction may use its connection
            yield self._c
            return
        c = self._conn()
        try:
            yield c
        finally:
            c.close()

    @contextlib.contextmanager
    def _txn(self):
        with self._lock:
            if self._depth:
                self._depth += 1
                try:
                    yield self._c
                finally:
                    self._depth -= 1
                return
            self.dir.mkdir(parents=True, exist_ok=True)
            with runlock.exclusive(self.dir / ".lock", timeout=30.0):
                c = self._conn()
                try:
                    c.execute("BEGIN IMMEDIATE")
                    self._c, self._depth, self._owner = c, 1, threading.get_ident()
                    from . import tripwire  # build 66 (D2): this write's changes are Trigami's own; anything else stays flagged
                    tok = tripwire.begin(self.home, ("skill",), c)
                    try:
                        yield c
                        tripwire.finish(tok, c)
                        c.execute("COMMIT")
                        tripwire.mirror(tok)
                    except BaseException:
                        try:
                            c.execute("ROLLBACK")
                        except sqlite3.Error:
                            pass
                        raise
                finally:
                    self._c, self._depth, self._owner = None, 0, 0
                    c.close()

    # -- helpers
    def _row(self, c, name: str) -> dict | None:
        if not isinstance(name, str) or not NAME_RE.match(name):
            return None
        r = c.execute("SELECT * FROM skills WHERE name=?", (name,)).fetchone()
        return dict(r) if r else None

    def _missing(self, name: str) -> str:
        return "built-in skills are read-only" if _b().is_reserved(name) else "no such skill"

    def _path(self, row: dict) -> Path:
        if row.get("builtin") is True:
            return _b().folder(str(row.get("name") or ""))
        return (self.archive_root if row["status"] == "archived" else self.root) / row["name"]

    def _chain_clean(self, p: Path) -> bool:
        """No part of the path, from the skills root down to `p`, is a link, junction or reparse point (each part is lstat-ed)."""
        try:
            rel = Path(p).relative_to(self.root)
        except ValueError:
            return False
        cur = self.root
        try:
            if is_link_stat(os.lstat(cur)):
                return False
            for part in rel.parts:
                cur = cur / part
                if is_link_stat(os.lstat(cur)):
                    return False
        except FileNotFoundError:
            return True  # a missing part is not a link; the caller reports it
        except OSError:
            return False
        return True

    @staticmethod
    def _chain_clean_in(base: Path, p: Path) -> bool:
        """Like _chain_clean for a folder that is not under the skills root (a built-in): no part from `base` down to `p` is a link."""
        try:
            rel = Path(p).relative_to(base)
            cur = base
            if is_link_stat(os.lstat(cur)):
                return False
            for part in rel.parts:
                cur = cur / part
                if is_link_stat(os.lstat(cur)):
                    return False
        except FileNotFoundError:
            return True
        except (OSError, ValueError):
            return False
        return True

    def _change(self, c, kind: str, name: str, before: str, after: str, why: str) -> int:
        cur = c.execute("INSERT INTO skill_changes(at, kind, name, before, after, why) VALUES(?,?,?,?,?,?)", (time.time(), kind, name, before, after, why))
        return int(cur.lastrowid)

    def _clean_incoming(self) -> None:
        try:
            for p in self.incoming.iterdir():
                if time.time() - p.stat().st_mtime > 86400:
                    _rmtree(p)
        except OSError:
            pass

    def _stage(self) -> Path:
        try:  # build 69: a staging folder that is a link or junction could send what is staged somewhere else
            if os.path.lexists(self.incoming) and is_link_stat(os.lstat(self.incoming)):
                raise Refused("refused: the staging folder is a link or junction")
        except OSError:
            raise Refused("refused: the staging folder cannot be checked")
        self.incoming.mkdir(parents=True, exist_ok=True)
        try:
            if is_link_stat(os.lstat(self.incoming)):
                raise Refused("refused: the staging folder is a link or junction")
        except OSError:
            raise Refused("refused: the staging folder cannot be checked")
        self._clean_incoming()
        p = self.incoming / uuid.uuid4().hex
        p.mkdir()
        return p

    def _decorate_builtin(self, row: dict) -> dict:
        """A built-in row as the lists show it: files and code reasons read from the packaged folder, `verified` from the recorded hash."""
        path = self._path(row)
        row = dict(row)
        files, scripts, commands = classify(path)
        row["has_scripts"], row["has_commands"], row["code_reasons"] = bool(scripts), bool(commands), scripts + commands
        row["files"] = files
        row["has_code"] = bool(scripts or commands)
        row["verified"] = is_verified(row, path)
        row["held"] = False
        row["pinned"] = False
        row["findings"] = []
        try:
            with self._read() as c:
                got = c.execute("SELECT shown, viewed, last_used FROM builtin_skill_counts WHERE name=?", (row["name"],)).fetchone()
            if got:
                row["shown"], row["viewed"], row["last_used"] = int(got[0]), int(got[1]), float(got[2])
        except sqlite3.Error:
            pass  # no counters yet (the table is made the first time one is counted)
        return row

    def builtin_rows(self, c=None) -> list[dict]:
        """The built-in skills that verify and are not hidden by a user's skill of the same name (the user's own wins; see builtin_skills)."""
        out = []
        for r in _b().rows():
            if c is not None and self._row(c, r["name"]) is not None:
                continue
            out.append(r)
        return out

    def builtin_list(self) -> list[dict]:
        """The built-in skills as the Skills screen shows them (decorated), apart from the user's list; a name the user's own skill holds is
        left out (theirs wins)."""
        with self._read() as c:
            rows = self.builtin_rows(c)
        return [self._decorate_builtin(r) for r in rows]

    def counts(self) -> dict:
        """Built-in skills are counted apart from the user's: {"mine": n, "builtin": n} (archived skills are not counted)."""
        with self._read() as c:
            mine = c.execute("SELECT COUNT(*) FROM skills WHERE status<>'archived'").fetchone()[0]
            built = len(self.builtin_rows(c))
        return {"mine": int(mine), "builtin": built}

    def _decorate(self, row: dict, path: Path, h: str | None = None, code: bool | None = None) -> dict:
        h = h if h is not None else (folder_hash(path) if path.is_dir() else "")
        row = dict(row)
        if path.is_dir():
            files, scripts, commands = classify(path)
            code = bool(scripts or commands)
            row["has_scripts"], row["has_commands"], row["code_reasons"] = bool(scripts), bool(commands), scripts + commands
            row["files"] = files
        else:
            code = bool(row.get("has_code"))
            row["has_scripts"], row["has_commands"], row["code_reasons"], row["files"] = code, False, [], []
        row["has_code"] = bool(code)
        row["verified"] = (row["status"] == "verified" and self._chain_clean(path) and _sig_ok(row, path, h, code)
                           and h == row["content_hash"])
        if row["verified"]:
            from . import tripwire  # build 66 (D2): changed or added outside Trigami: waiting for the user's OK, not used
            row["held"] = row["name"] in tripwire.held(self.home, "skill")
            row["verified"] = not row["held"]
        row["pinned"] = bool(row["pinned"])
        return row

    def _demote(self, c, row: dict, h: str, code: bool, why: str) -> None:
        c.execute("UPDATE skills SET status='pending', approval='', approved_how='', content_hash=?, has_code=?, updated=? WHERE name=?",
                  (h, 1 if code else 0, time.time(), row["name"]))
        self._change(c, "hash-mismatch", row["name"], row["status"], "pending", why)

    def _refresh_meta(self, c, row: dict, folder: Path) -> dict:
        """Bring description, tags, version and platforms in line with SKILL.md as it is on disk (a pending skill's files may have been
        edited by hand). The signature covers the version, so this runs before signing."""
        try:
            info = front_info((folder / "SKILL.md").read_bytes().decode("utf-8"))
        except (OSError, UnicodeDecodeError):
            return row
        new = {k: info[k] for k in ("description", "tags", "version", "platforms")}
        if any(row[k] != v for k, v in new.items()) and info["description"]:
            c.execute("UPDATE skills SET description=?, tags=?, version=?, platforms=? WHERE name=?",
                      (new["description"], new["tags"], new["version"], new["platforms"], row["name"]))
            row = dict(row, **new)
        return row

    def _sync(self, names: list[str]) -> None:
        """Recompute hash and has_code for these skills; a verified skill whose files changed (or whose signature does not verify) goes
        back to pending with a `hash-mismatch` row; the cached has_code and content_hash of other rows are brought up to date."""
        need: list[str] = []
        with self._read() as c:
            for n in names:
                row = self._row(c, n)
                if not row or row["status"] == "archived":
                    continue
                p = self._path(row)
                if not p.is_dir():
                    continue
                h = folder_hash(p)
                code = has_code(p)[0]
                if row["status"] == "verified":
                    if h != row["content_hash"] or not _sig_ok(row, p, h, code):
                        need.append(n)
                elif h != row["content_hash"] or bool(row["has_code"]) != code:
                    need.append(n)
        if not need:
            return
        with self._txn() as c:
            for n in need:
                row = self._row(c, n)
                if not row or row["status"] == "archived":
                    continue
                p = self._path(row)
                if not p.is_dir():
                    continue
                h = folder_hash(p)
                code = has_code(p)[0]
                if row["status"] == "verified":
                    if h != row["content_hash"]:
                        self._demote(c, row, h, code, "the skill's files changed after it was approved")
                    elif not _sig_ok(row, p, h, code):
                        self._demote(c, row, h, code, "the approval signature does not verify")
                elif h != row["content_hash"] or bool(row["has_code"]) != code:
                    c.execute("UPDATE skills SET content_hash=?, has_code=? WHERE name=?", (h, 1 if code else 0, n))
                    self._refresh_meta(c, row, p)

    # -- reads
    def list(self, status: str | None = None, include_archived: bool = False, builtin: bool = False) -> list[dict]:
        """The user's skills. `builtin=True` (build 72: the Skills screen and retrieval) adds the skills that ship with the program after them;
        every other caller (the curator, pack removal, counts of the user's own skills) sees only the user's."""
        with self._read() as c:
            names = [r[0] for r in c.execute("SELECT name FROM skills")]
        self._sync(names)
        with self._read() as c:
            rows = [dict(r) for r in c.execute("SELECT * FROM skills ORDER BY pinned DESC, name")]
        out = []
        for row in rows:
            if row["status"] == "archived" and not include_archived and status != "archived":
                continue
            if status and row["status"] != status:
                continue
            out.append(self._decorate(row, self._path(row)))
        if builtin and status in (None, "verified"):  # build 72: built-ins, listed after the user's own, never counted as theirs
            with self._read() as c:
                mine = {r[0] for r in c.execute("SELECT name FROM skills")}
            shadow = {r["name"] for r in _b().rows()} & mine
            for r in out:
                if r["name"] in shadow:
                    r["shadows_builtin"] = True  # a skill of the user's has the name of a built-in: theirs is used, and this says so
            out.extend(self._decorate_builtin(r) for r in _b().rows() if r["name"] not in mine)
        return out

    def get(self, name: str) -> dict | None:
        self._sync([name])
        with self._read() as c:
            row = self._row(c, name)
        if not row:
            for b in _b().rows():  # build 72: a built-in, when no skill of the user's has the name
                if b["name"] == name:
                    return self._decorate_builtin(b)
            return None
        p = self._path(row)
        d = self._decorate(row, p)
        d["findings"] = findings_of(p) if p.is_dir() and (row["source"] == "imported" or row["trust"] == "imported") else []
        return d

    def read_file(self, name: str, relpath: str, max_chars: int = 12_000) -> str:
        """The text of one file of a skill (binary: a one-line note). Path-checked: only a regular file inside the skill folder."""
        with self._read() as c:
            row = self._row(c, name)
        if not row:
            row = next((b for b in _b().rows() if b["name"] == name), None)  # build 72: a built-in (its hash is checked by rows())
        if not row:
            raise ValueError("no such skill")
        why = bad_member(relpath)
        if why:
            raise ValueError("that path is not allowed")
        base = self._path(row)
        p = base.joinpath(*relpath.split("/"))
        if not (self._chain_clean_in(base, p) if row.get("builtin") is True else self._chain_clean(p)):
            raise ValueError("that path goes through a link")
        try:
            st = os.lstat(p)
        except OSError:
            raise ValueError("no such file") from None
        if is_link_stat(st) or not stat.S_ISREG(st.st_mode):
            raise ValueError("that is not a plain file")
        data = _head(p, min(st.st_size, max(0, int(max_chars)) * 4 + 8))
        if _is_binary(data):
            return f"binary file, {st.st_size} bytes"
        text = data.decode("utf-8", "replace")
        return text[:max(0, int(max_chars))]

    def size_bytes(self) -> int:
        total = 0
        for _rel, _p, st, kind in _walk(self.root):
            if kind == "file":
                total += st.st_size
        return total

    # -- search
    def search(self, text: str, project: str = "", *, limit: int = 3, include_pending: bool = False,
               informative: bool = False) -> list[tuple[int, dict]]:
        """`include_pending` (the draft pass's "is there a similar skill" check) adds PENDING skills to the answer; retrieval never
        sets it. `informative` (build 70, the start of a task) drops the words every task has (wisdom_tuning.PRELOAD_NOISE: work, folder, named
        ...) BEFORE counting, looks at up to 60 words instead of 24 (a long task put its kind of job after 24 words of noise) and adds
        `skill_terms`, the number of informative words the skill itself has, so a strong match can be judged from the skill's side too.
        Verified skills in scope (global, or this project) for this platform with a STRONG match, best first, as (strength, row).
        Strong = two distinct non-stopword terms (a term and its synonyms count once) or the exact skill name in the text. Pending,
        retired and archived skills are never returned, and the files are re-verified here."""
        w = _w()
        marks_status = "('verified','pending')" if include_pending else "('verified')"
        groups: list[list[str]] = []
        covered: set[str] = set()
        if informative:
            noise = _tuning().PRELOAD_NOISE | _FOLDER_NOISE
            terms = [t for t in db.query_terms(text, limit=INFORMATIVE_TERMS + len(noise)) if t not in noise][:INFORMATIVE_TERMS]
        else:
            terms = db.query_terms(text)
        for t in terms:
            if t in covered:
                continue
            variants = [t]
            for v in w.SYNONYMS.get(t, ()):
                variants += [x for x in db.query_terms(v) if x not in variants]
            covered.update(variants)
            groups.append(variants)
        low = str(text or "").lower()
        found: dict[int, int] = {}
        words: dict[int, list[str]] = {}  # build 69: which question words matched each skill (for "why" in the per-run record)
        rank: dict[int, int] = {}
        exact: set[str] = set()
        with self._read() as c:
            if groups:
                for g in groups:
                    for (rid,) in c.execute("SELECT rowid FROM skills_fts WHERE skills_fts MATCH ?", (db.group_query(g),)):
                        found[rid] = found.get(rid, 0) + 1
                        words.setdefault(rid, []).append(g[0])
                whole = db.group_query([v for g in groups for v in g])
                for i, (rid, _r) in enumerate(c.execute("SELECT rowid, bm25(skills_fts, 5.0, 3.0, 3.0) AS r FROM skills_fts WHERE skills_fts MATCH ? ORDER BY r LIMIT 200", (whole,))):
                    rank[rid] = i
            for (nm,) in c.execute(f"SELECT name FROM skills WHERE status IN {marks_status}"):
                # an exact name is strong only when it is a name (a hyphen) or a real word of 4+ letters that is not a stopword
                if not ("-" in nm or (len(nm) >= 4 and nm not in db.STOPWORDS)):
                    continue
                if re.search(r"(?<![\w-])" + re.escape(nm) + r"(?![\w-])", low):
                    exact.add(nm)
            cand = [rid for rid in rank if found.get(rid, 0) >= 2]
            rows: dict[int, dict] = {}
            if cand:
                marks = ",".join("?" * len(cand))
                for r in c.execute(f"SELECT rowid AS rid, * FROM skills WHERE status IN {marks_status} AND rowid IN ({marks})", cand):
                    rows[r["rid"]] = dict(r)
            if exact:
                marks = ",".join("?" * len(exact))
                for r in c.execute(f"SELECT rowid AS rid, * FROM skills WHERE status IN {marks_status} AND name IN ({marks})", sorted(exact)):
                    rows[r["rid"]] = dict(r)
        bout = self._builtin_search(groups, low, informative, include_pending, project)  # build 72
        if not rows:
            return [(s_, x) for s_, _sc, _r, x in sorted(bout, key=lambda t: t[:3], reverse=True)[:max(0, int(limit))]]
        self._sync([r["name"] for r in rows.values()])
        plat = this_platform()
        scope_ok = {"global"} | ({f"project:{project}"} if project else set())
        out = []
        with self._read() as c:
            for rid, row in rows.items():
                fresh = self._row(c, row["name"])
                if not fresh or fresh["status"] not in (("verified", "pending") if include_pending else ("verified",)) or fresh["scope"] not in scope_ok:
                    continue
                if fresh["platforms"] and plat not in fresh["platforms"].split():
                    continue
                p = self._path(fresh)
                if not self._chain_clean(p) or (fresh["status"] == "verified" and not is_verified(fresh, p)):
                    continue
                if fresh["status"] == "verified" and not include_pending and not self._decorate(fresh, p)["verified"]:
                    continue  # build 66 (D2): changed or added outside Trigami (the signature does not cover description or tags)
                strength = max(found.get(rid, 0), 5 if fresh["name"] in exact else 0)
                if strength < 2:
                    continue
                dec = self._decorate(fresh, p)
                dec["match_words"] = list(words.get(rid, ()))[:12]  # build 69: extra keys, the return shape and the ranking are unchanged
                dec["match_exact"] = fresh["name"] in exact
                dec["match_terms"] = len(groups)
                if informative:
                    dec["skill_terms"] = len(informative_words(fresh["name"], fresh["description"], fresh["tags"]))
                out.append((strength, float(fresh["score"]), -rank.get(rid, 10_000), dec))
        out += bout
        out.sort(key=lambda t: t[:3], reverse=True)
        return [(s, x) for s, _sc, _r, x in out[:max(0, int(limit))]]

    def _builtin_search(self, groups: list[list[str]], low: str, informative: bool, include_pending: bool, project: str) -> list[tuple]:
        """Build 72: the built-in skills that match, with the same rule as the table (two distinct term groups, or the exact name), as
        (strength, score, -rank, row) tuples. They are looked at only where they help (`builtin_skills.usable()`: Office or LibreOffice is
        installed). The hash of each shipped folder is checked first."""
        if not _b().usable():
            return []
        with self._read() as c:
            cands = self.builtin_rows(c)
        if not cands or not (groups or low):
            return []
        plat = this_platform()
        cands = [r for r in cands if not r["platforms"] or plat in r["platforms"].split()]
        mem = sqlite3.connect(":memory:")
        try:
            mem.execute("CREATE VIRTUAL TABLE b USING fts5(name, description, tags, tokenize='porter unicode61 remove_diacritics 2')")
            for i, r in enumerate(cands):
                mem.execute("INSERT INTO b(rowid, name, description, tags) VALUES(?,?,?,?)", (i + 1, r["name"], r["description"], r["tags"]))
            found: dict[int, int] = {}
            words: dict[int, list[str]] = {}
            rank: dict[int, int] = {}
            if groups:
                for g in groups:
                    for (rid,) in mem.execute("SELECT rowid FROM b WHERE b MATCH ?", (db.group_query(g),)):
                        found[rid] = found.get(rid, 0) + 1
                        words.setdefault(rid, []).append(g[0])
                whole = db.group_query([v for g in groups for v in g])
                for i, (rid, _r) in enumerate(mem.execute("SELECT rowid, bm25(b, 5.0, 3.0, 3.0) AS r FROM b WHERE b MATCH ? ORDER BY r", (whole,))):
                    rank[rid] = i
        finally:
            mem.close()
        out = []
        for i, r in enumerate(cands):
            rid = i + 1
            nm = r["name"]
            exact = ("-" in nm or (len(nm) >= 4 and nm not in db.STOPWORDS)) and bool(re.search(r"(?<![\w-])" + re.escape(nm) + r"(?![\w-])", low))
            strength = max(found.get(rid, 0), 5 if exact else 0)
            if strength < 2:
                continue
            dec = self._decorate_builtin(r)
            if not dec["verified"]:
                continue
            dec["match_words"] = list(words.get(rid, ()))[:12]
            dec["match_exact"] = exact
            dec["match_terms"] = len(groups)
            if informative:
                dec["skill_terms"] = len(informative_words(dec["name"], dec["description"], dec["tags"]))
            out.append((strength, 0.0, -rank.get(rid, 10_000), dec))
        return out

    # -- counters
    def mark_shown(self, names, run_id: str = "") -> None:
        names = [n for n in dict.fromkeys(names or ()) if isinstance(n, str)]
        if not names:
            return
        with self._txn() as c:
            for n in names:
                c.execute("UPDATE skills SET shown=shown+1 WHERE name=?", (n,))
                self._count_builtin(c, n, "shown")

    def mark_viewed(self, name: str) -> None:
        with self._txn() as c:
            c.execute("UPDATE skills SET viewed=viewed+1, last_used=? WHERE name=?", (time.time(), name))
            self._count_builtin(c, name, "viewed")

    def _count_builtin(self, c, name: str, which: str) -> None:
        """Build 72: counters of a built-in skill live in their own table (made on first use), apart from the user's skills; a name that
        a user skill holds is counted on the user's row only."""
        if not _b().is_reserved(name) or self._row(c, name) is not None:
            return
        c.execute("CREATE TABLE IF NOT EXISTS builtin_skill_counts(name TEXT PRIMARY KEY, shown INTEGER NOT NULL DEFAULT 0, "
                  "viewed INTEGER NOT NULL DEFAULT 0, last_used REAL NOT NULL DEFAULT 0)")
        c.execute("INSERT OR IGNORE INTO builtin_skill_counts(name) VALUES(?)", (name,))
        if which == "viewed":
            c.execute("UPDATE builtin_skill_counts SET viewed=viewed+1, last_used=? WHERE name=?", (time.time(), name))
        else:
            c.execute("UPDATE builtin_skill_counts SET shown=shown+1 WHERE name=?", (name,))

    # -- build 69: per-run skill records (which skill, when, why, loaded or offered, whether the next step worked).
    # A separate table made on first use with CREATE TABLE IF NOT EXISTS: `skills` is untouched (the tripwire and the approval signature
    # never see it) and 1.12.3 simply ignores a table it does not know.
    def _records_table(self, c) -> None:
        c.execute(_RECORDS_SQL)
        c.execute("CREATE INDEX IF NOT EXISTS skill_run_records_run ON skill_run_records(run_id)")

    def add_run_record(self, run_id: str, name: str, *, step: int = 0, when: str = "start", why: str = "", mode: str = "offered",
                       strength: int = 0, words: list | None = None) -> int:
        """One row per skill shown or loaded in a run. `when` is start, failure or stuck; `mode` is offered or loaded. Returns the id
        (0 when nothing was written). Never called for a Private run (the caller checks). Keeps the newest RECORD_KEEP rows."""
        run_id = str(run_id or "")[:64]
        if not run_id or not isinstance(name, str) or not name:
            return 0
        when = when if when in RECORD_WHEN else "start"
        mode = mode if mode in RECORD_MODE else "offered"
        with self._txn() as c:
            self._records_table(c)
            n = c.execute("SELECT COUNT(*) FROM skill_run_records WHERE run_id=?", (run_id,)).fetchone()[0]
            if n >= RECORD_PER_RUN:
                return 0
            cur = c.execute("INSERT INTO skill_run_records(at, run_id, skill, step, moment, why, mode, strength, words, next_ok) "
                            "VALUES (?,?,?,?,?,?,?,?,?,NULL)",
                            (time.time(), run_id, name[:64], max(0, int(step)), when, str(why or "")[:300], mode, max(0, int(strength)),
                             " ".join(str(w)[:40] for w in (words or ())[:12])))
            rid = int(cur.lastrowid or 0)
            if rid and rid % 200 == 0:
                c.execute("DELETE FROM skill_run_records WHERE id<=?", (rid - RECORD_KEEP,))
            return rid

    def set_next_ok(self, run_id: str, ok: bool, *, skill: str | None = None, only_unset: bool = True) -> int:
        """Say whether the step after the showing worked. Fills the records of this run that have no answer yet. Returns how many."""
        run_id = str(run_id or "")[:64]
        if not run_id:
            return 0
        with self._txn() as c:
            self._records_table(c)
            q = "UPDATE skill_run_records SET next_ok=? WHERE run_id=?" + (" AND next_ok IS NULL" if only_unset else "")
            a: list = [1 if ok else 0, run_id]
            if skill:
                q += " AND skill=?"
                a.append(skill)
            return int(c.execute(q, a).rowcount or 0)

    def run_records(self, run_id: str, limit: int = RECORD_PER_RUN) -> list[dict]:
        """The skill records of one run, oldest first, in the shape the lessons side uses:
        {kind: "skill", id, name, run_id, step, when, why, mode, next_ok}. `id` is the skill's name (skills have no other id);
        `record` is the row number. next_ok is true, false, or null (not known yet)."""
        run_id = str(run_id or "")[:64]
        if not run_id:
            return []
        try:
            with self._read() as c:
                rows = c.execute("SELECT * FROM skill_run_records WHERE run_id=? ORDER BY id LIMIT ?", (run_id, max(1, int(limit)))).fetchall()
        except sqlite3.OperationalError:
            return []  # the table is made on the first record
        return [{"kind": "skill", "id": r["skill"], "name": r["skill"], "run_id": r["run_id"], "step": int(r["step"]), "when": r["moment"],
                 "why": r["why"], "mode": r["mode"], "next_ok": None if r["next_ok"] is None else bool(r["next_ok"]),
                 "strength": int(r["strength"]), "words": str(r["words"]).split(), "at": r["at"], "record": r["id"]} for r in rows]

    def auto_loaded_counts(self) -> dict[str, int]:
        """How many times each skill was loaded automatically (mode loaded), for the Skills list. {} when nothing was recorded."""
        try:
            with self._read() as c:
                return {r["skill"]: int(r["n"]) for r in c.execute(
                    "SELECT skill, COUNT(*) AS n FROM skill_run_records WHERE mode='loaded' GROUP BY skill")}
        except sqlite3.OperationalError:
            return {}

    # -- creating
    def _build_folder(self, stage: Path, name: str, description: str, body: str, tags: str, files: dict | None) -> None:
        if "\n" in description or "\r" in description:
            raise Refused("the description must be one line")
        tagstr = clean_tags(tags)
        (stage / "SKILL.md").write_bytes(render_skill_md(name, description, body, tagstr).encode("utf-8"))
        budget = _Budget()
        budget.add("SKILL.md", (stage / "SKILL.md").read_bytes())
        for rel, content in (files or {}).items():
            why = bad_member(rel)
            if why or "/" not in rel or rel.split("/")[0] not in FOLDERS:
                raise Refused(why and f"refused: {why}" or f"refused: {rel} (files go under {', '.join(FOLDERS)})")
            data = content.encode("utf-8") if isinstance(content, str) else bytes(content)
            if len(data) > budget.file_cap(rel):
                raise Refused(f"{rel} is too large")
            budget.add(rel, data)
            target = stage.joinpath(*rel.split("/"))
            if target.exists():
                raise Refused(f"refused: {rel} is listed twice")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

    def _insert(self, c, name: str, folder: Path, *, source: str, scope: str, tainted: bool = False, model: str = "", engine: str = "") -> dict:
        info = front_info((folder / "SKILL.md").read_bytes().decode("utf-8"))
        h = folder_hash(folder)
        code = has_code(folder)[0]
        now = time.time()
        row = {"name": name, "description": info["description"], "tags": info["tags"], "version": info["version"], "platforms": info["platforms"],
               "status": "pending", "source": source, "trust": {"user": "yours", "agent": "agent"}.get(source, "imported"), "scope": scope,
               "has_code": 1 if code else 0, "content_hash": h, "approval": "", "approved_how": "", "tainted_origin": 1 if tainted else 0,
               "pinned": 0, "shown": 0, "viewed": 0, "helped": 0, "unhelped": 0, "score": 3.0 if source == "user" else 0.0, "model": model,
               "engine": engine, "created": now, "updated": now, "last_used": now}
        c.execute(f"INSERT INTO skills({', '.join(_COLS)}) VALUES({', '.join('?' * len(_COLS))})", tuple(row[k] for k in _COLS))
        return row

    def _exists(self, c, name: str) -> bool:
        return (self._row(c, name) is not None or (self.root / name).exists() or (self.archive_root / name).exists())

    def _create(self, name: str, description: str, body: str, tags: str, files: dict | None, scope: str, *, source: str, typed: bool,
                local: bool, tainted: bool = False, model: str = "", engine: str = "") -> tuple[bool, str]:
        name = str(name or "").strip().lower()
        if not NAME_RE.match(name):
            return False, "a skill name is 2 to 64 lowercase letters, digits or hyphens"
        if not SCOPE_RE.match(str(scope or "")):
            return False, "the scope must be global or project:<name>"
        if _b().is_reserved(name):
            return False, "that name belongs to a built-in skill; pick another"
        stage = None
        try:
            with self._txn() as c:
                if self._exists(c, name):
                    return False, "a skill with that name exists"
                stage = self._stage()
                try:
                    self._build_folder(stage, name, str(description or ""), str(body or ""), tags, files)
                except Refused as exc:
                    return False, str(exc)
                ok, why = check_skill(stage, typed)
                if not ok:
                    return False, why
                os.replace(stage, self.root / name)
                folder = self.root / name
                stage = None
                try:
                    row = self._insert(c, name, folder, source=source, scope=scope, tainted=tainted, model=model, engine=engine)
                    code = bool(row["has_code"])
                    if local and not code:
                        c.execute("UPDATE skills SET status='verified', approved_how='local', approval=? WHERE name=?",
                                  (_signature(row, row["content_hash"], False, "local"), name))
                except BaseException:
                    _rmtree(folder)
                    raise
                if not (local and not code):
                    pending_signal.emit(self.home, "skill", name)  # build 67: waits for the user's OK
                if local and code:
                    return True, "saved, but it contains scripts or commands, so it waits for your Approve"
                return True, ""
        finally:
            if stage is not None:
                _rmtree(stage)

    def add_user(self, name: str, description: str, body: str, tags: str = "", files: dict | None = None, scope: str = "global", *,
                 local: bool = False) -> tuple[bool, str]:
        """The user's own skill. Verified at once (approved_how local) ONLY when the caller says `local=True` AND it has no scripts or
        commands; anything else waits as pending for an explicit approval."""
        return self._create(name, description, body, tags, files, scope, source="user", typed=True, local=bool(local))

    def save_draft(self, name: str, description: str, body: str, tags: str = "", files: dict | None = None, scope: str = "global", *,
                   tainted: bool = False, model: str = "", engine: str = "") -> tuple[bool, str]:
        """A skill the model proposed: pending, source agent, strict address rule."""
        return self._create(name, description, body, tags, files, scope, source="agent", typed=False, local=False, tainted=tainted,
                            model=model, engine=engine)

    # -- editing
    def edit(self, name: str, body: str | None = None, description: str | None = None, tags: str | None = None, local: bool = True) -> tuple[bool, str]:
        """Rewrite SKILL.md (body, description, tags). The hash is recomputed; the skill goes back to pending unless the user did this
        at this computer (`local`) and it is text only, in which case it is signed again as local."""
        stage = old = stage_parent = None
        try:
            with self._txn() as c:
                row = self._row(c, name)
                if not row:
                    return False, self._missing(name)
                if row["status"] == "archived":
                    return False, "restore it first"
                folder = self._path(row)
                if not folder.is_dir():
                    return False, "the skill folder is missing"
                # an edit keeps the user's approval only when the skill was verified right now by the user at this computer, its files
                # still matched what was approved, and it is not imported; anything else is edited into a pending skill
                was_ok = (row["status"] == "verified" and row["approved_how"] == "local" and row["trust"] != "imported"
                          and row["source"] != "imported" and is_verified(row, folder) and folder_hash(folder) == row["content_hash"])
                try:
                    text = (folder / "SKILL.md").read_bytes().decode("utf-8")
                except (OSError, UnicodeDecodeError):
                    return False, "SKILL.md cannot be read"
                fm, rest = split_front(text)
                if fm is None:
                    return False, "SKILL.md has no front matter"
                if description is not None:
                    if "\n" in str(description) or "\r" in str(description):
                        return False, "the description must be one line"
                    fm = _set_top_key(fm, "description", "description: " + _q(str(description)))
                if tags is not None:
                    fm = _set_top_key(fm, "tags", "tags: [" + ", ".join(clean_tags(tags).split()) + "]")
                if body is not None:
                    rest = "\n" + str(body).strip("\n") + "\n"
                new = "---\n" + "\n".join(fm) + "\n---\n" + rest
                if any(e[3] in ("link", "other") for e in _walk(folder)):
                    return False, "the skill folder holds a link or special file; remove it first"
                stage_parent = self._stage()
                stage = stage_parent / "skill"
                shutil.copytree(folder, stage, symlinks=True)
                (stage / "SKILL.md").write_bytes(new.encode("utf-8"))
                typed = bool(local) and row["source"] == "user"
                ok, why = check_skill(stage, typed, imported=row["source"] == "imported")
                if not ok:
                    return False, why
                info = front_info(new)
                if info["name"] != name:
                    return False, "the name in SKILL.md must stay the folder name"
                old = stage_parent / "old"
                os.replace(folder, old)
                try:
                    os.replace(stage, folder)
                except BaseException:
                    os.replace(old, folder)  # put the original back; the finally only removes the staging copy
                    raise
                stage = None
                h = folder_hash(folder)
                code = has_code(folder)[0]
                c.execute("UPDATE skills SET description=?, tags=?, version=?, platforms=?, content_hash=?, has_code=?, status='pending', approval='', "
                          "approved_how='', updated=? WHERE name=?",
                          (info["description"], info["tags"], info["version"], info["platforms"], h, 1 if code else 0, time.time(), name))
                if local and was_ok and not code:
                    new_row = dict(row, version=info["version"])
                    c.execute("UPDATE skills SET status='verified', approved_how='local', approval=? WHERE name=?",
                              (_signature(new_row, h, False, "local"), name))
                    return True, ""
                return True, "saved; it waits for approval" + (" (it contains scripts or commands)" if code else "")
        finally:
            if stage_parent is not None:
                _rmtree(stage_parent)

    # -- approval and state
    def approve(self, name: str, *, how: str, expect_hash: str | None = None, evidence: bool = False) -> tuple[bool, str]:
        """Approve a skill. Rules live here so every caller gets them: a skill with code only for `local`; imported never auto;
        `auto-safe` needs source agent, not tainted_origin and the caller's evidence flag (rule C); `auto-all` is for the caller to
        offer only when the setting says all. An auto approval writes a skill_changes row that Undo can reverse."""
        if how not in HOWS:
            return False, "unknown kind of approval"
        with self._txn() as c:
            row = self._row(c, name)
            if not row:
                return False, self._missing(name)
            if row["status"] == "archived":
                return False, "restore it first"
            folder = self._path(row)
            if not folder.is_dir():
                return False, "the skill folder is missing"
            h = folder_hash(folder)
            code, reasons = has_code(folder)
            if expect_hash is not None and expect_hash != h:
                return False, "the skill changed since you looked at it; open it again"
            if code and how != "local":
                return False, "this skill contains scripts or commands: approve it at the computer Trigami runs on"
            auto = how in ("auto-safe", "auto-all")
            if auto:
                if row["source"] == "imported" or row["trust"] == "imported":
                    return False, "an imported skill is never approved automatically"
                if row["tainted_origin"]:
                    return False, "a skill drafted in a run that read untrusted content is never approved automatically"
                if row["source"] != "agent":
                    return False, "only a skill the model drafted can be approved automatically"
                mode = self.auto_mode(c)
                if mode == "off" or (how == "auto-all" and mode != "all"):
                    return False, "automatic approval is not turned on in the Wisdom settings"
                if how == "auto-safe" and (row["tainted_origin"] or not evidence):
                    return False, "automatic approval needs a clean run with evidence that it worked"
            imported = row["source"] == "imported" or row["trust"] == "imported"
            if imported and how != "local":
                return False, "an imported skill can only be approved at the computer Trigami runs on"
            ok, why = check_skill(folder, typed=row["source"] == "user", name=name, imported=imported)
            if not ok:
                return False, why
            row =self._refresh_meta(c, row, folder)
            sig = _signature(row, h, code, how)
            c.execute("UPDATE skills SET status='verified', approval=?, approved_how=?, content_hash=?, has_code=?, updated=? WHERE name=?",
                      (sig, how, h, 1 if code else 0, time.time(), name))
            if auto:
                self._change(c, "auto-approve", name, row["status"], f"verified ({how})", "approved by Trigami")
            else:
                from . import tripwire
                tripwire.user_ok("skill", name)  # build 66 (D2): the user's own OK also clears an "outside Trigami" flag on this skill
            return True, ""

    def retire(self, name: str) -> tuple[bool, str]:
        with self._txn() as c:
            row = self._row(c, name)
            if not row:
                return False, self._missing(name)
            if row["status"] == "archived":
                return False, "restore it first"
            c.execute("UPDATE skills SET status='retired', updated=? WHERE name=?", (time.time(), name))
            self._change(c, "retire", name, row["status"], "retired", "retired by the user")
            return True, ""

    def delete(self, name: str) -> tuple[bool, str]:
        """The user's own action after a confirm: removes the row and the folder. The curator never calls this."""
        with self._txn() as c:
            row = self._row(c, name)
            if not row:
                return False, self._missing(name)
            c.execute("DELETE FROM skills WHERE name=?", (name,))
            _rmtree(self._path(row))
            return True, ""

    def pin(self, name: str, on: bool = True) -> tuple[bool, str]:
        with self._txn() as c:
            if not self._row(c, name):
                return False, self._missing(name)
            c.execute("UPDATE skills SET pinned=? WHERE name=?", (1 if on else 0, name))
            return True, ""

    def archive(self, name: str, why: str = "") -> tuple[bool, str]:
        with self._txn() as c:
            row = self._row(c, name)
            if not row:
                return False, self._missing(name)
            if row["status"] == "archived":
                return False, "already archived"
            src, dst = self._path(row), self.archive_root / name
            if dst.exists():
                return False, "the archive already has a folder with that name"
            self.archive_root.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                os.replace(src, dst)
            c.execute("UPDATE skills SET status='archived', pinned=0, updated=? WHERE name=?", (time.time(), name))
            self._change(c, "archive", name, row["status"], "archived", why or "archived")
            return True, ""

    def restore(self, name: str) -> tuple[bool, str]:
        """Move an archived skill back. It is verified again only if its signature still verifies against the files."""
        with self._txn() as c:
            row = self._row(c, name)
            if not row or row["status"] != "archived":
                return False, "built-in skills are read-only" if not row and _b().is_reserved(name) else "that skill is not archived"
            src, dst = self.archive_root / name, self.root / name
            if dst.exists():
                return False, "a folder with that name is already in place"
            if not src.is_dir():
                return False, "the archived folder is missing"
            os.replace(src, dst)
            h = folder_hash(dst)
            code = has_code(dst)[0]
            if h == row["content_hash"] and _sig_ok(row, dst, h, code):
                status, approval, how = "verified", row["approval"], row["approved_how"]
            else:
                status, approval, how = "pending", "", ""
            c.execute("UPDATE skills SET status=?, approval=?, approved_how=?, content_hash=?, has_code=?, updated=? WHERE name=?",
                      (status, approval, how, h, 1 if code else 0, time.time(), name))
            self._change(c, "restore", name, "archived", status, "restored")
            return True, "" if status == "verified" else "restored, but it waits for approval again"

    def undo(self, change_id: int) -> tuple[bool, str]:
        """Reverse a change row: auto-approve -> pending, archive -> restored, restore -> archived again, retire -> back, stale -> cleared."""
        with self._txn() as c:
            ch = c.execute("SELECT * FROM skill_changes WHERE id=?", (int(change_id),)).fetchone()
            if not ch:
                return False, "no such change"
            if ch["undone"]:
                return False, "already undone"
            name, kind = ch["name"], ch["kind"]
            row = self._row(c, name)
            if kind == "hash-mismatch":
                return False, "this cannot be undone; approve the skill again if you trust it"
            if kind in ("stale", "archive", "restore", "auto-approve", "retire") and not row:
                return False, "that skill no longer exists"
            if kind == "auto-approve":
                if not str(row["approved_how"]).startswith("auto"):
                    return False, "it was approved again since; nothing to undo"
                c.execute("UPDATE skills SET status='pending', approval='', approved_how='', updated=? WHERE name=?", (time.time(), name))
            elif kind == "retire":
                if row["status"] != "retired":
                    return False, "it is not retired any more"
                prev = ch["before"] if ch["before"] in ("pending", "verified") else "pending"
                c.execute("UPDATE skills SET status=?, updated=? WHERE name=?", (prev, time.time(), name))
            elif kind in ("archive", "restore"):
                if kind == "archive":
                    ok, why = self.restore(name) if row["status"] == "archived" else (False, "it is not archived any more")
                else:
                    ok, why = self.archive(name, "undo of a restore") if row["status"] != "archived" else (False, "already archived")
                if ok:
                    c.execute("UPDATE skill_changes SET undone=1 WHERE id=?", (ch["id"],))
                return ok, why
            elif kind != "stale":
                return False, "unknown kind of change"
            c.execute("UPDATE skill_changes SET undone=1 WHERE id=?", (ch["id"],))
            return True, ""

    def changes(self, limit: int = 50) -> list[dict]:
        with self._read() as c:
            return [dict(r) for r in c.execute("SELECT * FROM skill_changes ORDER BY id DESC LIMIT ?", (int(limit),))]

    # -- import and export
    def import_path(self, path: Path | str, *, pack_id: str = "", untrusted: bool = False) -> tuple[bool, str, str]:
        """Import a skill from a folder or a .zip on this computer (never a URL). Arrives pending, source imported, trust imported.
        `pack_id` and `untrusted` (build 69) record the catalog pack it came from and that the pack's publisher is not trusted.
        Extracted into `.incoming/`, scanned, then renamed into place; any failure removes the temp folder."""
        stage = None
        try:
            p = Path(path)
            try:
                st = os.lstat(p)
            except OSError:
                return False, "that path cannot be read", ""
            if is_link_stat(st):
                return False, "refused: the path is a link or junction", ""
            with self._lock:
                stage = self._stage()
            work = stage / "skill"
            work.mkdir()
            if stat.S_ISDIR(st.st_mode):
                self._copy_folder(p, work)
            elif stat.S_ISREG(st.st_mode):
                self._extract_zip(p, work)
            else:
                return False, "refused: not a folder or a zip file", ""
            ok, why = check_skill(work, typed=False, imported=True)
            if not ok:
                return False, why, ""
            info = front_info((work / "SKILL.md").read_bytes().decode("utf-8"))
            name = info["name"]
            if _b().is_reserved(name):
                return False, "that name belongs to a built-in skill; the pack must be renamed", ""
            with self._txn() as c:
                if self._exists(c, name):
                    return False, f"a skill named {name} exists; delete or rename one first", ""
                os.replace(work, self.root / name)
                try:
                    self._insert(c, name, self.root / name, source="imported", scope="global")
                    if pack_id or untrusted:
                        have = {r[1] for r in c.execute("PRAGMA table_info(skills)")}
                        if "pack_id" not in have:  # additive columns, added the first time a pack is installed; no signature covers them
                            c.execute("ALTER TABLE skills ADD COLUMN pack_id TEXT NOT NULL DEFAULT ''")
                        if "untrusted" not in have:
                            c.execute("ALTER TABLE skills ADD COLUMN untrusted INTEGER NOT NULL DEFAULT 0")
                        c.execute("UPDATE skills SET pack_id=?, untrusted=? WHERE name=?", (str(pack_id)[:60], 1 if untrusted else 0, name))
                except BaseException:
                    _rmtree(self.root / name)
                    raise
            pending_signal.emit(self.home, "skill", name)  # build 67
            return True, "", name
        except Refused as exc:
            return False, str(exc), ""
        except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError, EOFError, ValueError, NotImplementedError) as exc:
            return False, f"the import failed: {type(exc).__name__}", ""
        finally:
            if stage is not None:
                _rmtree(stage)

    def _copy_folder(self, src: Path, dst: Path) -> None:
        budget = _Budget()
        seen: set[str] = set()
        entries = _walk(src)
        for rel, p, st, kind in entries:
            why = bad_member(rel)
            if why:
                raise Refused(f"refused: {why}")
            if kind in ("link", "other"):
                raise Refused(f"refused: {rel} is a link, junction or special file")
            if collision_key(rel) in seen:
                raise Refused(f"refused: two names differ only by letter case or composition ({rel})")
            seen.add(collision_key(rel))
            top = rel.split("/")[0]
            if kind == "dir":
                if top not in FOLDERS:
                    raise Refused(f"refused: {rel} is not an allowed folder")
                dst.joinpath(*rel.split("/")).mkdir(parents=True, exist_ok=True)
                continue
            if "/" not in rel and rel != "SKILL.md":
                raise Refused(f"refused: {rel} (only SKILL.md and the folders {', '.join(FOLDERS)} are allowed at the top level)")
            with open(p, "rb") as fh:
                data = _read_capped(fh, budget.file_cap(rel))
            budget.add(rel, data)
            target = dst.joinpath(*rel.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

    def _extract_zip(self, src: Path, dst: Path) -> None:
        if not zipfile.is_zipfile(src):
            raise Refused("refused: that file is not a zip archive")
        budget = _Budget()
        with zipfile.ZipFile(src) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                raise Refused("the zip has too many entries")
            members = []
            seen: set[str] = set()
            for info in infos:
                raw = info.orig_filename  # the name as stored (zipfile itself rewrites a backslash to / on Windows)
                is_dir = raw.endswith("/")
                why = bad_member(raw)
                if why:
                    raise Refused(f"refused: {why}")
                if info.flag_bits & 0x1:
                    raise Refused("refused: the zip has an encrypted entry")
                if stat.S_ISLNK(info.external_attr >> 16):
                    raise Refused(f"refused: {raw} is a link inside the zip")
                if not is_dir and info.file_size > MAX_BINARY_FILE:
                    raise Refused(f"refused: {raw} says it is larger than the limit")
                if collision_key(raw) in seen:
                    raise Refused(f"refused: two names differ only by letter case or composition ({raw})")
                seen.add(collision_key(raw))
                members.append((raw.rstrip("/"), info, is_dir))
            names = [m[0] for m in members]
            strip = ""
            tops = {n.split("/")[0] for n in names}
            if len(tops) == 1 and "SKILL.md" not in names and next(iter(tops)) not in FOLDERS and all("/" in n or d for n, _i, d in members):
                strip = next(iter(tops)) + "/"
            for raw, info, is_dir in members:
                rel = raw[len(strip):] if strip and raw.startswith(strip) else raw
                if not rel or rel == strip.rstrip("/"):
                    continue
                why = bad_member(rel)
                if why:
                    raise Refused(f"refused: {why}")
                top = rel.split("/")[0]
                if is_dir:
                    if top not in FOLDERS:
                        raise Refused(f"refused: {rel} is not an allowed folder")
                    dst.joinpath(*rel.split("/")).mkdir(parents=True, exist_ok=True)
                    continue
                if ("/" not in rel and rel != "SKILL.md") or ("/" in rel and top not in FOLDERS):
                    raise Refused(f"refused: {rel} (only SKILL.md and the folders {', '.join(FOLDERS)} are allowed)")
                with zf.open(info) as fh:
                    data = _read_capped(fh, budget.file_cap(rel))
                budget.add(rel, data)
                target = dst.joinpath(*rel.split("/"))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)

    def export_zip(self, name: str) -> bytes:
        """The folder as it is on disk (verified or not), SKILL.md first. No database fields, Memory, pictures or lessons."""
        with self._read() as c:
            row = self._row(c, name)
        if not row:
            raise ValueError("no such skill")
        folder = self._path(row)
        files = [(rel, p) for rel, p, _st, kind in _walk(folder) if kind == "file"]
        files.sort(key=lambda t: (t[0] != "SKILL.md", t[0].casefold()))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for rel, p in files:
                zi = zipfile.ZipInfo(rel, date_time=(2026, 1, 1, 0, 0, 0))
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi.external_attr = 0o644 << 16
                zf.writestr(zi, p.read_bytes())
        return buf.getvalue()


__all__ = ["SkillStore", "folder_hash", "has_code", "check_skill", "is_verified", "ensure_schema", "parse_front_matter"]
