"""Wisdom 2 (build 64, part C): retrieval for the prompt.

What is here: reading software versions out of text, the version rule for a lesson, the synonym map used at query time, and
`search_before_answer` (the per-question lookup whose result is appended to the first user message, never to the system
prompt). Nothing in this file writes to the database; it only reads through `Wisdom.search`.

No import of `trigami.wisdom` at module level: wisdom.py imports this file to extend its synonym map, so the other direction
is done lazily inside functions.
"""
from __future__ import annotations

import re

MAX_ANSWER_LESSONS = 3  # at most this many lessons are added for one question
MAX_ANSWER_TOKENS = 500  # ... and at most this many tokens
MAX_VERSION_TEXT = 20_000  # characters of one text looked at for versions

# ---- versions -----------------------------------------------------------------------------------------------------------
# name[ -]v?1.2.3 : a word, a space or hyphen, an optional v, then a dotted number. "python3.13" (no separator) is accepted when
# the number has a dot, so "win32" and "x86" are not read as versions.
_VERSION_SEP = re.compile(r"(?i)(?<![\w.])([a-z][a-z0-9+#]*(?:\.js)?)(?:[ \t-]+v?|(?<=[a-z])v?(?=\d+\.\d))(\d+(?:\.\d+){0,3})(?![\w.]*\w)")
_NOT_SOFTWARE = frozenset("""a an and at by chapter code column count error errors exit file files for from id in is item items line lines
log no number of on or page pages port ports row rows section size step steps the to top version versions ver v version vs was
with year years day days hour hours minute minutes second seconds week weeks month months total about around over under than
only just max min up down left right around approximately roughly""".split())
_ALIASES = {"nodejs": "node", "node.js": "node", "py": "python", "python3": "python", "pwsh": "powershell", "win": "windows",
            "win11": "windows", "macos": "macos", "osx": "macos"}


def _name(raw: str) -> str:
    n = raw.lower().strip(".")
    return _ALIASES.get(n, n)


def versions_in(text: object) -> dict[str, str]:
    """The software versions a text names: {"python": "3.13.1", "windows": "11", "node": "22"}. The first mention of a name
    wins. A name with no number (robocopy) gives nothing. Names are lowercase."""
    out: dict[str, str] = {}
    s = str(text or "")[:MAX_VERSION_TEXT]
    for m in _VERSION_SEP.finditer(s):
        name = _name(m.group(1))
        if len(name) < 2 or name in _NOT_SOFTWARE or name.isdigit():
            continue
        out.setdefault(name, m.group(2))
    return out


def merge_versions(into: dict[str, str], more: dict[str, str]) -> None:
    """Add what is new; a version already known for a name is kept (the task text and Memory come before tool output)."""
    for k, v in more.items():
        into.setdefault(k, v)


def _parts(version: str) -> list[str]:
    return [p for p in re.split(r"[.\-_]", str(version).strip().lower().lstrip("v")) if p]


def version_ok(entry: dict, versions: dict[str, str] | None) -> tuple[bool, str]:
    """The version rule. An entry with software and version is dropped (False) when the run's version of that software is known
    and differs, compared at the entry's own precision: entry "3.13" fits "3.13.1" and not "3.12". When the run's version is
    unknown the entry stays and the line says "(for <software> <version>)". An entry without both is always fine."""
    sw = str(entry.get("software") or "").strip().lower()
    ver = str(entry.get("version") or "").strip()
    if not sw or not ver:
        return True, ""
    want = _parts(ver)
    known = (versions or {}).get(_name(sw)) or (versions or {}).get(sw)
    if not known or not want:
        return True, f"(for {sw} {ver})"
    have = _parts(known)
    n = min(len(want), len(have))
    if have[:n] != want[:n]:
        return False, ""
    if len(have) < len(want):  # the run only says "3" and the entry says "3.13": cannot tell, keep it with the note
        return True, f"(for {sw} {ver})"
    return True, ""


# ---- concepts: the same meaning in different words (W1, item 90) -------------------------------------------------------------
_CONCEPT_RES: tuple | None = None
_TYPED_WORD = re.compile(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*")
_QUOTED = re.compile(r"""['"`]([A-Za-z0-9_][A-Za-z0-9_.\-]{2,40})['"`]""")
_SIDES = {"error": 1, "command": 2, "lesson": 3}


def concepts_of(text: object, side: str = "lesson") -> frozenset:
    """The concepts a text is about (wisdom_tuning.CONCEPTS): "being used by another process" and "stays locked" are both "locked".
    `side` says what kind of text it is: "error" (the real error text), "command" (the command line) or "lesson" (a lesson's own words);
    each has its own phrases. Plain regular expressions over at most T.CONCEPT_MAX_TEXT characters, no model. Returns a frozenset of names."""
    global _CONCEPT_RES
    from . import wisdom_tuning as T
    if _CONCEPT_RES is None:
        _CONCEPT_RES = tuple((c[0], tuple(re.compile(p) if p else None for p in c[1:])) for c in T.CONCEPTS)
    s = str(text or "")[:T.CONCEPT_MAX_TEXT].lower()
    if not s.strip():
        return frozenset()
    i = _SIDES[side] - 1
    return frozenset(name for name, rxs in _CONCEPT_RES if rxs[i] is not None and rxs[i].search(s))


def quoted_names(text: object) -> list[str]:
    """Names an error puts in quotes ("No module named 'reportlab'"): the most telling words of a failure."""
    return _QUOTED.findall(str(text or "")[:1500])


# ---- synonyms (query time) ----------------------------------------------------------------------------------------------
EXTRA_GROUPS = (
    ("copy", "robocopy", "xcopy", "cp", "duplicate"), ("install", "setup", "installer", "installation"),
    ("delete", "remove", "erase", "rm", "uninstall"), ("folder", "directory", "dir"),
    ("fail", "error", "broken", "failure", "failed", "crash", "exception", "bug"),
    ("slow", "hang", "hung", "stuck", "freeze", "frozen", "stall", "timeout"), ("permission", "denied", "access", "forbidden", "unauthorized"),
    ("locked", "lock", "busy", "inuse"), ("rename", "move", "relocate"), ("kill", "stop", "terminate", "end"),
    ("launch", "start", "open", "run"), ("save", "write", "store"), ("show", "display", "print", "list"),
    ("network", "share", "unc", "smb"), ("update", "upgrade", "patch"), ("path", "location", "directory"),
    ("encoding", "utf8", "unicode", "charset"), ("password", "credential", "login", "signin"),
    ("cmd", "powershell", "terminal", "shell", "console"), ("service", "daemon"), ("env", "environment", "variable"),
)


def extend_synonyms(target: dict[str, tuple[str, ...]]) -> None:
    """Merge EXTRA_GROUPS into wisdom.SYNONYMS in place (every term of a group counts for every other term of it). Idempotent."""
    for group in EXTRA_GROUPS:
        for t in group:
            have = list(target.get(t, ()))
            for o in group:
                if o != t and o not in have:
                    have.append(o)
            target[t] = tuple(have)


# ---- the per-question lookup ---------------------------------------------------------------------------------------------
def search_before_answer(wisdom, question: str, project: str, machines, versions: dict[str, str] | None, error_text: str = "",
                         exclude_ids=(), *, limit: int = MAX_ANSWER_LESSONS, max_tokens: int = MAX_ANSWER_TOKENS, family: str = "") -> list[dict]:
    """Verified lessons in scope with a strong match for `question` (and `error_text`, whose signature alone can be a strong
    match), best first: at most `limit` (3) and `max_tokens` (500), none in `exclude_ids` (already shown in this run), and the
    version rule applied. Each row is a copy with "vnote" ("" or "(for <software> <version>)"). Unrelated questions return []."""
    from .wisdom import Wisdom, tokens_of
    from . import wisdom_tuning as T
    if not str(error_text or "").strip() and len(_TYPED_WORD.findall(str(question or "")[:1500])) < T.ANSWER_TRIVIAL_TOKENS:
        return []  # a task too small to need a lesson ("Reply with exactly: onoff-ok") gets nothing; a short real question is still looked up
    skip = set(exclude_ids or ())
    q = str(question or "")[:1500]
    hits = wisdom.search(q, project, machines or (), limit=max(8, limit * 3), error=str(error_text or "")[:600], family=family)
    out: list[dict] = []
    used = 0
    for _strength, x in hits:
        if x["id"] in skip:
            continue
        ok, note = version_ok(x, versions)
        if not ok:
            continue
        cost = tokens_of(Wisdom.line(x) + (" " + note if note else "")) + 1
        if len(out) >= limit or used + cost > max_tokens:
            continue
        out.append(dict(x, vnote=note))
        used += cost
    return out
