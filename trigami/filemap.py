"""Build 89: a file map that survives trims.

When the context gets long the harness shortens older tool results, and the model then looks at files it already read. This module
keeps a short note (about 1,500 characters) of the project's source files: size, and the top-level functions and classes with line
numbers. The harness sends it only where a note goes out anyway (right after an elision or a compaction, and in a periodic progress
note when the names changed), always at the END of the request through the progress-note log, so the cached prompt prefix is untouched.

Cheap on purpose: the folder is walked only when a call may have changed files (`FileMap.dirty`), each file is parsed once per
(path, modified time, size), files over 400 KB are listed by size only, and nothing runs on a step that sends no map.
`build_map(root)` is the one function a replay script needs."""

from __future__ import annotations

import ast
import os
import re
from pathlib import Path
from typing import Callable

from . import planfocus

MAP_CHARS = 1500  # the whole note
LINE_CHARS = 230
METHOD_CHARS = 110  # the method names listed under one class  # one file's line, methods included
MAX_PARSE_BYTES = 400_000  # bigger files are listed by size only
MAX_FILES = 400  # more than this many source files in a folder: the rest are not looked at
HEADER = "Project files (name: size; top-level names with line):"
_DEF = re.compile(r"^(?:export\s+(?:default\s+)?)?(?:async\s+)?(def|function\*?|class|fn|func|struct|interface|enum|type)\s+([A-Za-z_$][\w$]*)")
_DECL = re.compile(r"^(?:export\s+)?(?:public\s+|private\s+|static\s+|final\s+|abstract\s+)*(class|interface|enum|struct)\s+([A-Za-z_$][\w$]*)")


def _kb(n: int) -> str:
    return f"{n / 1024:.0f} KB" if n >= 1024 else f"{n} B"


def _py_names(src: str) -> list[tuple[str, str, int, list[str]]]:
    """(kind, name, line, methods) for the top level of a Python file. A file caught mid-edit that does not parse falls back to the pattern scan."""
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return _regex_names(src)
    out = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            meths = [f"{n.name} {n.lineno}" for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            out.append(("class", node.name, node.lineno, meths))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(("def", node.name, node.lineno, []))
    return out


def _regex_names(src: str) -> list[tuple[str, str, int, list[str]]]:
    out = []
    for i, line in enumerate(src.splitlines(), 1):
        if not line or line[0] in " \t#/*":
            continue
        m = _DEF.match(line) or _DECL.match(line)
        if m:
            kind = "class" if m.group(1) in ("class", "struct", "interface", "enum") else "def"
            out.append((kind, m.group(2), i, []))
    return out


def _methods(meths: list[str], room: int = METHOD_CHARS) -> str:
    """Method names of one class that fit in `room` characters: public ones first, in file order, then "... +N"."""
    ranked = sorted(range(len(meths)), key=lambda i: (meths[i].startswith("_"), i))
    keep, total = [], 0
    for i in ranked:
        if total + len(meths[i]) + 2 > room:
            break
        keep.append(i)
        total += len(meths[i]) + 2
    if not keep:
        return ""
    out = ", ".join(meths[i] for i in sorted(keep))
    return out + (f", ... +{len(meths) - len(keep)}" if len(keep) < len(meths) else "")


class FileMap:
    """The map of one folder. `allow(relpath)` may veto a file (the agent passes its path guard); secret-looking names are always left out."""

    def __init__(self, root, allow: Callable[[str], bool] | None = None):
        self.root = Path(root) if root is not None else None
        self.allow = allow
        self.dirty = True  # set by the tracker after a call that can change files
        self.parses = 0  # how many files were parsed (the tests watch this)
        self.scans = 0
        self._cache: dict[tuple[str, int, int], list] = {}
        self._files: list[tuple[str, int, float]] = []  # (relative path, size, mtime) of the last scan

    # -- scan
    def _scan(self) -> list[tuple[str, int, float]]:
        from .policy import is_sensitive_path  # lazy: policy is heavy and only needed when a map is built

        base = str(self.root)
        found: list[tuple[str, int, float]] = []
        seen = 0
        stack = [(base, 0)]
        while stack and seen < planfocus.MAX_ENTRIES and len(found) < MAX_FILES:
            folder, depth = stack.pop()
            try:
                with os.scandir(folder) as it:
                    entries = list(it)
            except OSError:
                continue
            if any(e.name == "pyvenv.cfg" for e in entries):
                continue
            for e in entries:
                seen += 1
                try:
                    if e.is_dir(follow_symlinks=False):
                        n = e.name.lower()
                        if depth < planfocus.MAX_DEPTH and not n.startswith(".") and n not in planfocus.SKIP_DIRS and not n.endswith(".egg-info"):
                            stack.append((e.path, depth + 1))
                    elif e.is_file(follow_symlinks=False) and os.path.splitext(e.name)[1].lower() in planfocus.SOURCE_EXT:
                        rel = os.path.relpath(e.path, base).replace("\\", "/")
                        if e.name.lower().startswith(".env") or is_sensitive_path(Path(rel)):
                            continue
                        if self.allow is not None and not self.allow(rel):
                            continue
                        st = e.stat()
                        found.append((rel, st.st_size, st.st_mtime))
                except OSError:
                    continue
                except Exception:  # a guard that raises must not stop the map
                    continue
        return found

    def _names(self, rel: str, size: int, mtime: float) -> list:
        key = (rel, int(mtime * 1000), size)
        hit = self._cache.get(key)
        if hit is not None:
            return hit
        names: list = []
        if size <= MAX_PARSE_BYTES:
            try:
                with open(self.root / rel, "rb") as fh:
                    src = fh.read(MAX_PARSE_BYTES + 1).decode("utf-8", "replace")
                self.parses += 1
                names = _py_names(src) if rel.endswith((".py", ".pyw")) else _regex_names(src)
            except OSError:
                names = []
        if len(self._cache) > 2000:
            self._cache.clear()
        self._cache[key] = names
        return names

    # -- the note
    def entries(self, touched: list[str] = ()) -> list[tuple[str, int, list]]:
        """[(path, size, names)] in the order they are listed: files the run changed (newest first), then the rest, largest first."""
        if self.root is None:
            return []
        if self.dirty or not self._files:
            self.dirty = False
            self.scans += 1
            try:
                self._files = self._scan()
            except Exception:
                self._files = []
        order = {p: i for i, p in enumerate(touched)}
        files = sorted(self._files, key=lambda f: (order.get(f[0], len(order)), -f[1], f[0]))
        return [(rel, size, self._names(rel, size, mtime)) for rel, size, mtime in files]

    def text(self, touched: list[str] = (), limit: int = MAP_CHARS) -> str:
        rows = self.entries(touched)
        if not rows:
            return ""
        lines = [HEADER]
        used = len(HEADER)
        for i, (rel, size, names) in enumerate(rows):
            line = self._line(rel, size, names)
            more = f"... and {len(rows) - i} more files"
            if used + len(line) + 1 > limit - (len(more) + 1 if i < len(rows) - 1 else 0):
                lines.append(f"... and {len(rows) - i} more files")
                break
            lines.append(line)
            used += len(line) + 1
        return "\n".join(lines)

    @staticmethod
    def _line(rel: str, size: int, names: list) -> str:
        head = f"{rel} {_kb(size)}"
        parts = []
        for kind, name, line, meths in names:
            part = f"{kind} {name} {line}"
            if meths:
                inner = _methods(meths)
                if inner:
                    part += f" ({inner})"
            parts.append(part)
        if not parts:
            return head
        body = ", ".join(parts)
        if len(head) + len(body) + 2 > LINE_CHARS:  # keep classes first, then public functions, then private ones; file order in the text
            rank = sorted(range(len(parts)), key=lambda k: (names[k][0] != "class", names[k][1].startswith("_"), k))
            keep, total = [], len(head) + 2 + 10
            for k in rank:
                if total + len(parts[k]) + 2 > LINE_CHARS:
                    continue
                keep.append(k)
                total += len(parts[k]) + 2
            body = ", ".join(parts[k] for k in sorted(keep))
            if len(keep) < len(parts):
                body += f", ... +{len(parts) - len(keep)}"
        return f"{head}: {body}"

    def signature(self, touched: list[str] = ()) -> tuple:
        """What the model would learn from the map: which files, and which names in them. Sizes and line numbers are left out, so an edit that
        only moves a line does not make the map "new" (every sent note stays in the history for the rest of the run)."""
        return tuple(sorted((rel, tuple((k, n) for k, n, _l, _m in names)) for rel, _s, names in self.entries(touched)))


def build_map(root, allow: Callable[[str], bool] | None = None, touched: list[str] = (), limit: int = MAP_CHARS) -> str:
    """The map for a folder, once (for a replay or a script)."""
    return FileMap(root, allow).text(list(touched), limit)
