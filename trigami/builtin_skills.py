"""Build 72 (1.14.0), feature C: skills that ship inside the program ("built-in skills").

A built-in skill is a folder under `trigami/skillpacks/<name>/` (SKILL.md and optional references/, templates/, scripts/, assets/,
examples/), in the same format as a user's skill. It is not kept in the skills database and it is not approved by anyone: its trust is the
program itself. So that a changed install folder is not trusted either, REGISTRY records a SHA-256 of each shipped folder IN CODE (compiled
into the program), and a built-in whose files do not match is not listed, not found by a search and not opened. The hash is over the files
with line endings normalized (a checkout with CRLF must not break it).

  * Read only: `SkillStore` refuses to edit, approve, retire, delete, pin, archive or restore one.
  * Counted apart: rows carry `source = trust = "builtin"` and `builtin = True`; the UI and `SkillStore.counts` keep them out of the
    user's totals and caps.
  * Name rule: a built-in's name is RESERVED. A user cannot create, draft, import or install a pack with that name. A user skill that
    already had the name before the built-in shipped keeps it (the user's own wins) and is marked `shadows_builtin`; the built-in is then
    not offered under that name, and the Skills screen says so. Nothing is shadowed silently.
  * Scripts in a built-in are never run by Trigami (as for every skill). Template scripts ship as `*.py.txt` (not `.py`) so the packaged
    build, which carries non-code data files by pattern, includes them.
  * Use is automatic only where it helps: hints and `skill_view` offer the office skill when Word, Excel, PowerPoint or LibreOffice is
    installed (`officeinfo.active()`); the Skills screen always lists it.

Write scan (`skills.check_skill`): SKILL.md passes the strict rule meant for text a model wrote. The template scripts pass only with the
relaxed, import-time address rule: a COM call such as `Documents.Open(...)` next to the word "open" reads as a host name to the web-address
check (a false finding), and code in scripts/ is expected (has_code is true; the approval rule for code does not apply because nobody approves a
built-in). The relaxation opens no hole because the content is pinned by the hash recorded in code. A test runs both scans.

To change a built-in: edit the files, run `python -m trigami.builtin_skills` to print the new hash, put it in REGISTRY. A test fails until
the two agree.
"""

from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

from . import skills as S

ROOT = Path(__file__).resolve().parent / "skillpacks"
REGISTRY: dict[str, str] = {
    "office-documents": "607f980e45a900e8c9e0310a51a398da18409d619113605ed697077600319444",
}
_MAX_FILE = 256 * 1024  # a shipped file is small; a larger one is not what was shipped


def names() -> list[str]:
    return sorted(REGISTRY)


def is_reserved(name: object) -> bool:
    return isinstance(name, str) and name.strip().lower() in REGISTRY


def folder(name: str) -> Path:
    return ROOT / name


def pack_hash(path: Path | str) -> str:
    """SHA-256 over every file (relpath NUL length NUL bytes NUL), sorted by relative POSIX path, with CRLF read as LF. A link, junction or
    special file anywhere inside changes the hash (it never matches)."""
    h = hashlib.sha256()
    entries = [e for e in S._walk(Path(path)) if e[3] != "dir"]
    entries.sort(key=lambda e: (e[0].casefold(), e[0]))
    for rel, p, st, kind in entries:
        if kind != "file":
            h.update(rel.encode("utf-8", "replace") + b"\0!" + kind.encode() + b"\0")
            continue
        try:
            if st.st_size > _MAX_FILE:
                data = b"!too large"
            else:
                data = Path(p).read_bytes().replace(b"\r\n", b"\n")
        except OSError:
            data = b"!unreadable"
        h.update(rel.encode("utf-8", "replace") + b"\0" + str(len(data)).encode() + b"\0" + data + b"\0")
    return h.hexdigest()


_CACHE_SECONDS = 300.0  # a hash is trusted for this long at most, even when no file looks changed
_hash_cache: dict[str, tuple[tuple, float, str]] = {}  # folder -> (signature, when hashed, hash)


def _signature(path: Path) -> tuple:
    """What each file looks like from outside (relative path, kind, size, modified time): reading the bytes is what costs."""
    return tuple(sorted((rel, kind, st.st_size, getattr(st, "st_mtime_ns", 0)) for rel, _p, st, kind in S._walk(path) if kind != "dir"))


def cached_pack_hash(path: Path | str) -> str:
    """`pack_hash`, remembered per process for the same files (same names, sizes and modified times) for a few minutes, so a search or a
    list does not read every shipped file again. Any change to a name, size or time (or the clock running out) hashes again."""
    key = os.path.normcase(str(path))
    sig = _signature(Path(path))
    hit = _hash_cache.get(key)
    now = time.monotonic()
    if hit is not None and hit[0] == sig and now - hit[1] < _CACHE_SECONDS:
        return hit[2]
    digest = pack_hash(path)
    _hash_cache[key] = (sig, now, digest)
    return digest


def clear_cache() -> None:
    _hash_cache.clear()


def verify(name: str, path: Path | str | None = None) -> bool:
    """True only for a name in REGISTRY whose folder is the packaged one (`path`, when given, must be exactly it) and whose files hash to
    the recorded value. Never looks at a database row."""
    if name not in REGISTRY:
        return False
    want = folder(name)
    try:
        if path is not None and Path(path).resolve() != want.resolve():
            return False
        if not want.is_dir() or S.is_link_stat(os.lstat(want)) or S.is_link_stat(os.lstat(ROOT)):
            return False
    except OSError:
        return False
    return cached_pack_hash(want) == REGISTRY[name]


def verify_row(row: dict, path: Path | str) -> bool:
    """For `skills.is_verified`: the row is a built-in row made here (`builtin` is True) and the folder verifies."""
    return row.get("builtin") is True and verify(str(row.get("name") or ""), path)


def tampered() -> list[str]:
    """Registered built-ins whose folder is missing or does not match (the Skills screen says so; they are not offered)."""
    return [n for n in names() if not verify(n)]


def row(name: str) -> dict | None:
    """The store row of a built-in (same keys as a skills table row, plus `builtin: True`), or None when it does not verify."""
    if not verify(name):
        return None
    p = folder(name)
    try:
        info = S.front_info((p / "SKILL.md").read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError):
        return None
    if info["name"] != name:
        return None
    code, _reasons = S.has_code(p)
    return {"name": name, "description": info["description"], "tags": info["tags"], "version": info["version"],
            "platforms": info["platforms"], "status": "verified", "source": "builtin", "trust": "builtin", "scope": "global",
            "has_code": 1 if code else 0, "content_hash": REGISTRY[name], "approval": "", "approved_how": "builtin", "tainted_origin": 0,
            "pinned": 0, "shown": 0, "viewed": 0, "helped": 0, "unhelped": 0, "score": 0.0, "model": "", "engine": "",
            "created": 0.0, "updated": 0.0, "last_used": 0.0, "builtin": True}


def rows() -> list[dict]:
    return [r for r in (row(n) for n in names()) if r]


def usable() -> bool:
    """Built-ins are offered to a run (hints, skill_view, search) only where they help: Office or LibreOffice is installed."""
    try:
        from . import officeinfo
        return officeinfo.active()
    except Exception:
        return False


def _main() -> None:  # pragma: no cover - prints the value for REGISTRY
    for n in names():
        print(n, pack_hash(folder(n)))


if __name__ == "__main__":  # pragma: no cover
    _main()
