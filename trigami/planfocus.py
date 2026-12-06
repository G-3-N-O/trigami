"""Which plan step the work is really on (build 88).

The model ticks its plan late and in bursts, and it often works on several steps at once, so "the first unticked step" is not always the
step being worked on. This module answers from what the project folder shows, with no model call: the newest changed source files (an
mtime scan, because the model also changes files through scratch scripts that the edit tools never see) are matched against the words of
each unticked step. It decides nothing about the plan: the checkboxes stay the model's own, and the gate still decides every tick.

Also here: `recent_sources`, the same scan used by the help queries ("which file was just changed").
"""

from __future__ import annotations

import itertools
import os
import re
from pathlib import Path

SOURCE_EXT = frozenset(".py .pyw .js .mjs .cjs .ts .tsx .jsx .go .rs .java .kt .c .h .cc .cpp .hpp .cs .rb .php .swift .sh .ps1 .sql .lua".split())
SKIP_DIRS = frozenset(("node_modules __pycache__ site-packages venv env virtualenv dist build target out coverage").split())
MAX_ENTRIES = 3000  # a folder bigger than this is only partly scanned (the scan must stay cheap)
MAX_DEPTH = 6
GENERIC = frozenset(("run test tests testing write check verify report fix create update finish add make build read use set get save list show print "
                     "open close file files code script scripts project step then all any the and with for from into that this also sure "
                     "each every more less some new old one two three first last next final done work works working until iterate "
                     "implement implementation function functions class classes module modules python pass passes data").split())
ALIASES = {"cli": ("main", "cli", "shell"), "shell": ("main", "cli", "shell"), "main": ("main", "cli", "shell")}
_TREE = re.compile(r"\bb[- +]*trees?\b", re.I)
_TOKEN = re.compile(r"[a-z0-9]+")
_TESTISH = re.compile(r"(^|[\\/])(tests?|__tests__|spec)([\\/]|$)|(^|[\\/._-])(test|tests|spec)[._-]|[._-](test|tests|spec)\.[a-z]+$", re.I)


def is_test_file(path: str) -> bool:
    return bool(_TESTISH.search(str(path)))


def recent_sources(root, since: float, limit: int = 6) -> list[str]:
    return recent_sources_cut(root, since, limit)[0]


def recent_sources_cut(root, since: float, limit: int = 6) -> tuple[list[str], bool]:
    """(`recent_sources`, True when the scan was cut short by MAX_ENTRIES). Source files under `root` changed at or after `since` (epoch seconds), newest first, as paths relative to `root` with "/" (at most
    `limit`). Skips hidden folders (.git, .scratch, .trigami ...), caches and virtual environments."""
    if root is None:
        return [], False
    try:
        base = str(Path(root))
    except Exception:
        return [], False
    found: list[tuple[float, str]] = []
    seen = 0
    stack = [(base, 0)]
    while stack and seen < MAX_ENTRIES:
        folder, depth = stack.pop()
        try:
            with os.scandir(folder) as it:
                entries = list(itertools.islice(it, max(1, MAX_ENTRIES - seen)))  # never read a whole huge folder before the cap
        except OSError:
            continue
        if any(e.name == "pyvenv.cfg" for e in entries):
            continue  # a virtual environment
        for e in entries:
            seen += 1
            try:
                if e.is_dir(follow_symlinks=False):
                    n = e.name.lower()
                    if depth < MAX_DEPTH and not n.startswith(".") and n not in SKIP_DIRS and not n.endswith(".egg-info"):
                        stack.append((e.path, depth + 1))
                elif e.is_file(follow_symlinks=False) and os.path.splitext(e.name)[1].lower() in SOURCE_EXT:
                    m = e.stat().st_mtime
                    if m >= since:
                        found.append((m, os.path.relpath(e.path, base).replace("\\", "/")))
            except OSError:
                continue
    found.sort(key=lambda x: (-x[0], x[1]))
    return [p for _, p in found[:limit]], bool(stack) or seen >= MAX_ENTRIES


def step_words(text: str) -> set[str]:
    """The distinctive words of a plan step: lower case, "B-tree" as "btree", generic words (test, write, implement ...) left out."""
    text = _TREE.sub("btree", str(text or "").lower())
    return {w for w in _TOKEN.findall(text) if len(w) >= 3 and not w.isdigit() and w not in GENERIC}


def file_words(path: str) -> set[str]:
    """The distinctive words of a file name: "tests/test_btree.py" gives {"btree"}, "__main__.py" gives {"main"}, "speedtest.py"
    gives {"speedtest"}."""
    base = re.split(r"[\\/]", str(path or ""))[-1]
    stem = base.rsplit(".", 1)[0].lower() if "." in base else base.lower()
    out = {w for w in _TOKEN.findall(stem) if w not in GENERIC and len(w) >= 2}
    joined = "".join(w for w in _TOKEN.findall(stem) if w not in GENERIC)
    if len(joined) >= 3:
        out.add(joined)
    return out


def match_score(step: str, path: str) -> int:
    """How many distinctive words a plan step shares with a file name (a prefix of 4 or more letters counts: "speed" with "speedtest")."""
    sw, fw = step_words(step), file_words(path)
    n = 0
    for w in sw:
        hit = False
        for f in fw:
            if w == f or (min(len(w), len(f)) >= 4 and (w.startswith(f) or f.startswith(w))):
                hit = True
                break
        if not hit:
            hit = any(a in fw for a in ALIASES.get(w, ()))
        n += 1 if hit else 0
    return n


def working_index(steps: list[str], done: list[bool], files: list[str], prev: int = -1) -> int:
    """0-based index of the unticked step the newest changed files point at (the newest three files count 3, 2 and 1), else `prev` when it
    is still unticked, else the first unticked step; -1 when every step is ticked. Ties go to the earlier step."""
    open_ = [i for i, d in enumerate(done) if not d and i < len(steps)]
    if not open_:
        return -1
    best, best_i = 0, -1
    for i in open_:
        s = sum((3 - r) * match_score(steps[i], f) for r, f in enumerate(files[:3]))
        if s > best:
            best, best_i = s, i
    if best_i >= 0:
        return best_i
    return prev if prev in open_ else open_[0]
