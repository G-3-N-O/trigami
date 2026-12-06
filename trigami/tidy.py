"""Tidy up scratch files before a run or a job reports done (build 38a).

A small model leaves one-off scripts and dumps behind (patch_ui.py, debug_calc.py, check_ui.py, build_out.txt, a
PyInstaller build/ folder). Before a chat run, a worker task or a job milestone reports done, the HARNESS (not the model,
not the shell tool) moves the ones this run made to `.scratch/<id>/`, keeping their relative paths, and the final
summary names them. Nothing is deleted.

Safety rules, all of them leaning to KEEP a file:
  * only files that did not exist when the run started (a before-walk of the project, plus the files the toolbox
    reports it created); a before-walk that was cut short disables the folder diff and only the toolbox list counts;
  * only names that look like scratch (SCRATCH_NAME patterns below);
  * never tests (test_*.py, tests/), deliverables (dist/), `.trigami/`, `.scratch/`, `.git/`;
  * never a file the task, goal, plan or milestones name, nor one another kept project file imports or names;
  * every move is checked: the source and the destination are inside the project, and neither has a link or junction
    anywhere on its path.
"""

from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path

# Build 80: the model's scratch folder has no ".trigami" in its name, so a shell guard that judges by command text can never
# mistake it for the protected config home (~/.trigami). The old location keeps working by path; nothing is migrated.
SCRATCH_PARTS = (".scratch",)
SCRATCH_DIR = "/".join(SCRATCH_PARTS)

# Said to the model from the start of a run (agent system prompt).
SCRATCH_HELP = ("Put throwaway scripts and dumps in .scratch/, not the project folder; "
                "run them by full path. Build projects elsewhere, never under .scratch or .trigami.")

WALK_SKIP = frozenset({".git", ".trigami", ".scratch", "node_modules", ".venv", "venv", ".tox", "site-packages", ".mypy_cache",
                       ".pytest_cache", ".idea", ".vscode"})
NEVER_DIRS = frozenset({"dist", ".git", ".trigami", ".scratch", "node_modules", ".venv", "venv"})
WALK_FILE_LIMIT = 20000
WALK_DEPTH_LIMIT = 12
SCAN_FILE_LIMIT = 400
SCAN_BYTES = 200_000
MAX_NAMES_SHOWN = 8

_SCRIPT_EXT = r"(?:py|ps1|js|sh|bat|cmd)"
# Names that read as scratch. Anything else is kept.
SCRATCH_NAME = re.compile(
    r"^(?:"
    rf"(?:patch|fix|debug|dbg|probe|scratch|tmp|temp)_.+\.(?:{_SCRIPT_EXT}|txt|json|log)"  # patch_ui.py, fix_names.py, tmp_x.txt
    rf"|(?:patch|fix|debug|dbg|probe)\d+[\w-]*\.(?:{_SCRIPT_EXT}|txt|json|log)"  # build 69 (item 69): patch101.py, fix2.py
    rf"|.+_(?:tmp|temp)\.(?:{_SCRIPT_EXT}|txt|json|log)"  # build 69 (item 69): patch101_tmp.py, fix_old_test_tmp.py
    rf"|check_.+\.{_SCRIPT_EXT}"  # check_ui.py (a one-off check script; the keep rules protect a real module)
    r"|.+_probe\.(?:txt|py|log)"  # status_probe.txt
    r"|.+_(?:out|err|output|stdout|stderr)\.(?:txt|log)"  # build_out.txt, inno_err.txt
    r"|(?:out|err|output|stdout|stderr|log|debug|tmp|temp)\.(?:txt|log)"  # out.txt
    r"|.+_debug\.(?:py|txt|log)"
    r")$", re.I)
# A bare .log/.tmp/.temp file is scratch only at the project root or in a folder this run created: an app under test may
# write logs in its own folders.
_GENERIC_SCRATCH = re.compile(r"^.+\.(?:tmp|temp|log)$", re.I)
_TEST_NAME = re.compile(r"^(?:test_.*|.*_test\.py|conftest\.py)$", re.I)
# What a PyInstaller build/ folder holds.
_BUILD_MARK = re.compile(r"^(?:warn-.+\.txt|xref-.+\.html|.+\.toc|base_library\.zip|localpycs)$", re.I)
_TEXT_EXT = (".py", ".ps1", ".js", ".ts", ".sh", ".bat", ".cmd", ".md", ".txt", ".json", ".toml", ".cfg", ".ini", ".yml",
             ".yaml", ".spec", ".iss", ".html", ".css")


def _rel(path: str) -> str:
    return path.replace("\\", "/")


def walk(root: Path) -> tuple[dict[str, str], set[str], bool]:
    """(files: lowercase relative path -> relative path as spelled, folders: lowercase relative paths, complete).
    Never follows a link or junction; skips WALK_SKIP folders."""
    from .sandbox import is_reparse_point
    root = Path(root)
    files: dict[str, str] = {}
    dirs: set[str] = set()
    complete = True
    stack = [(root, 0)]
    while stack:
        cur, depth = stack.pop()
        try:
            entries = list(os.scandir(cur))
        except OSError:
            complete = False
            continue
        for e in entries:
            try:
                if e.is_symlink() or is_reparse_point(e.path):
                    continue
                rel = _rel(os.path.relpath(e.path, root))
                if e.is_dir(follow_symlinks=False):
                    if e.name.lower() in WALK_SKIP:
                        continue
                    if depth + 1 > WALK_DEPTH_LIMIT:
                        complete = False
                        continue
                    dirs.add(rel.lower())
                    stack.append((Path(e.path), depth + 1))
                elif e.is_file(follow_symlinks=False):
                    if len(files) >= WALK_FILE_LIMIT:
                        return files, dirs, False
                    files[rel.lower()] = rel
            except OSError:
                complete = False
    return files, dirs, complete


def looks_like_scratch(rel: str, dirs_before: set[str] | None = None) -> bool:
    """True when a relative path reads as scratch by its name and place alone (the keep rules come after this).
    `dirs_before` (lowercase relative folders that existed when the run started) lets a bare .log/.tmp file count inside a
    folder the run created; without it only files at the project root count."""
    parts = [p for p in _rel(rel).lower().split("/") if p]
    if not parts or any(p in NEVER_DIRS for p in parts[:-1]):
        return False
    name = parts[-1]
    if "__pycache__" in parts[:-1] or name.endswith((".pyc", ".pyo")):
        return True
    if _TEST_NAME.match(name):
        return False
    if any(p in ("tests", "test") for p in parts[:-1]):
        return False
    if SCRATCH_NAME.match(name):
        return True
    if _GENERIC_SCRATCH.match(name):
        return len(parts) == 1 or (dirs_before is not None and "/".join(parts[:-1]) not in dirs_before)
    return False


def _named_in(text_low: str, rel: str) -> bool:
    """The text names this file: its relative path, or its file name as a whole word."""
    rel_low = _rel(rel).lower()
    name = rel_low.rsplit("/", 1)[-1]
    if rel_low in text_low.replace("\\", "/"):
        return True
    return bool(re.search(r"(?<![\w.-])" + re.escape(name) + r"(?![\w-])", text_low))


def _kept_text(root: Path, files: dict[str, str], moving: set[str]) -> tuple[str, bool]:
    """(the text of the project files that stay, bounded, for 'does a kept file import or name this one'; truncated).
    `truncated` is True when the scan was cut short (file limit, a file too big or unreadable): the answer is then not
    trustworthy and the caller keeps everything it cannot prove is a cache."""
    out: list[str] = []
    truncated = False
    n = 0
    for low, rel in sorted(files.items()):
        if low in moving or not low.endswith(_TEXT_EXT) or "__pycache__" in low:
            continue
        n += 1
        if n > SCAN_FILE_LIMIT:
            truncated = True
            break
        try:
            p = root / rel
            if p.stat().st_size > SCAN_BYTES:
                truncated = True
                continue
            out.append(p.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            truncated = True
            continue
    return "\n".join(out).lower(), truncated


def _imported(stem: str, kept_low: str) -> bool:
    return bool(re.search(r"(?m)^\s*(?:from|import)\s+(?:[\w.]*\.)?" + re.escape(stem) + r"\b", kept_low))


def _build_group(files: dict[str, str], new: set[str], dirs_before: set[str]) -> set[str]:
    """The files of a PyInstaller build/ folder (and the .spec beside it) made by this run, when the deliverable is
    dist/: build/ must be new, hold PyInstaller's marks and be accompanied by a dist/ folder."""
    if "build" in dirs_before or not any(low.startswith("build/") for low in files):
        return set()
    inside = {low for low in files if low.startswith("build/")}
    if not inside <= new:
        return set()
    if not any(_BUILD_MARK.match(low.rsplit("/", 1)[-1]) for low in inside):
        return set()
    if not any(low.startswith("dist/") for low in files):
        return set()
    group = set(inside)
    for low in new:
        if "/" not in low and low.endswith(".spec"):
            group.add(low)
    return group


class Tidy:
    """One run's (or one job's) scratch tidy. `start()` records the project as it is; `finish()` moves what the run
    made. Every method is failure-safe: it returns an empty result rather than raise."""

    def __init__(self, root, run_id: str = "") -> None:
        self.root = Path(root)
        self.run_id = run_id or time.strftime("run-%Y%m%d-%H%M%S")
        self.before: dict[str, str] | None = None
        self.dirs_before: set[str] = set()
        self.complete = False

    def start(self) -> None:
        self._gitignore_if_present()
        try:
            self.before, self.dirs_before, self.complete = walk(self.root)
        except Exception:
            self.before, self.dirs_before, self.complete = None, set(), False

    def finish(self, keep_text: str = "", created=None) -> dict:
        """Move the scratch files this run made. `keep_text` is everything the user or the plan named (goal, task,
        plan steps, milestones); `created` the toolbox's created files (normcased absolute paths). Returns
        {"moved": [rel, ...], "dest": ".scratch/<id>", "line": "Tidied up: ..."} ("" line when nothing moved)."""
        empty = {"moved": [], "dest": "", "line": ""}
        self._gitignore_if_present()
        if self.before is None:
            return empty
        try:
            return self._finish(keep_text, created) or empty
        except Exception:
            return empty

    def _gitignore_if_present(self) -> None:
        """Build 80: a `.scratch` folder the model made gets its `.gitignore` too. Never creates the folder; skips a link."""
        try:
            from .sandbox import is_reparse_point
            folder = self.root.joinpath(*SCRATCH_PARTS)
            if folder.is_dir() and not folder.is_symlink() and not is_reparse_point(folder):
                ensure_scratch_gitignore(self.root)
        except Exception:
            pass

    def _finish(self, keep_text: str, created) -> dict | None:
        files, dirs_now, _complete = walk(self.root)
        new: set[str] = set()
        if self.complete:
            new = {low for low in files if low not in self.before}
        else:
            made = {os.path.normcase(str(k)) for k in (created or {})}
            new = {low for low, rel in files.items() if os.path.normcase(str((self.root / rel).resolve())) in made}
        # A file that existed before the run is never touched, whatever the toolbox says.
        new = {low for low in new if low not in (self.before or {})}
        candidates = {low for low in new if looks_like_scratch(low, self.dirs_before)}
        group = _build_group(files, new, self.dirs_before) if self.complete else set()
        candidates |= group
        if not candidates:
            return None
        keep_low = _rel(keep_text).lower()
        named = {low for low in candidates if low not in group and not low.endswith((".pyc", ".pyo"))
                 and "__pycache__" not in low and _named_in(keep_low, files[low])}
        candidates -= named
        # Another kept file imports or names it: it is part of the project.
        kept, truncated = _kept_text(self.root, files, candidates | named)
        used = set()
        for low in candidates:
            if "__pycache__" in low or low.endswith((".pyc", ".pyo")):
                continue
            if truncated:  # the scan could not see every kept file: keep whatever it cannot prove is a cache
                used.add(low)
                continue
            if low in group:
                continue
            name = low.rsplit("/", 1)[-1]
            stem = name.rsplit(".", 1)[0]
            if (name in kept and name.endswith(_TEXT_EXT)) or (name.endswith(".py") and _imported(stem, kept)) \
                    or re.search(r"(?<![\w.-])" + re.escape(name) + r"(?![\w-])", kept):
                used.add(low)
        candidates -= used
        if not candidates:
            return None
        moved = self._move([files[low] for low in sorted(candidates)])
        if not moved:
            return None
        if self.complete:  # an incomplete before-walk cannot say which folders were already there
            self._remove_empty(moved, dirs_now)
        dest = f"{SCRATCH_DIR}/{self.run_id}"
        return {"moved": moved, "dest": dest, "line": summary_line(moved, dest)}

    # ---- moving ---------------------------------------------------------------------------------------
    def _chain_clean(self, path: Path) -> bool:
        """`path` (inside the project) and every parent up to the root are real folders/files: no link, no junction."""
        from .sandbox import is_reparse_point
        def norm(p: Path) -> str:
            try:
                return os.path.normcase(str(p.resolve()))
            except (OSError, RuntimeError):
                return os.path.normcase(str(p))

        root = norm(self.root)
        cur = path
        while True:
            if norm(cur) == root:  # both sides resolved: a short 8.3 spelling or a junction workspace still matches
                return True
            if is_reparse_point(cur) or cur.is_symlink():
                return False
            if cur.parent == cur:
                return False
            cur = cur.parent

    def _inside(self, path: Path) -> bool:
        try:
            Path(os.path.normcase(str(path.resolve()))).relative_to(Path(os.path.normcase(str(self.root.resolve()))))
            return True
        except (OSError, ValueError, RuntimeError):
            return False

    def _move(self, rels: list[str]) -> list[str]:
        root = self.root
        base = root.joinpath(*SCRATCH_PARTS, self.run_id)
        moved: list[str] = []
        for rel in rels:
            src = root / rel
            dst = base / rel
            try:
                if not (src.is_file() and self._inside(src) and self._chain_clean(src)):
                    continue
                if not self._inside(dst.parent) or not self._chain_clean_existing(dst.parent):
                    continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                ensure_scratch_gitignore(root)
                if not self._chain_clean(dst.parent):
                    continue
                target, n = dst, 0
                while target.exists():
                    n += 1
                    target = dst.with_name(f"{dst.name}.{n}")
                shutil.move(str(src), str(target))
                moved.append(rel)
            except (OSError, shutil.Error):
                continue  # could not move it: it stays
        return moved

    def _chain_clean_existing(self, path: Path) -> bool:
        """Like _chain_clean for a folder that may not exist yet: check the nearest existing ancestor."""
        cur = path
        while not cur.exists() and cur != self.root and cur.parent != cur:
            cur = cur.parent
        return self._chain_clean(cur)

    def _remove_empty(self, moved: list[str], dirs_now: set[str]) -> None:
        """Remove folders the move emptied, but only ones that did not exist when the run started."""
        seen = sorted({_rel(os.path.dirname(r)) for r in moved if os.path.dirname(r)}, key=lambda d: -d.count("/"))
        for d in seen:
            parts = d.split("/")
            while parts:
                rel = "/".join(parts)
                if rel.lower() in self.dirs_before:
                    break
                try:
                    (self.root / rel).rmdir()  # only succeeds when empty
                except OSError:
                    break
                parts.pop()


def summary_line(moved: list[str], dest: str) -> str:
    """'Tidied up: moved 4 scratch files to .scratch/<id>/: patch_ui.py, debug_calc.py, build/ (9 files), ...'"""
    cache = [m for m in moved if "__pycache__" in m.lower() or m.lower().endswith((".pyc", ".pyo"))]
    build = [m for m in moved if m.lower().startswith("build/") and m not in cache]
    plain = [m for m in moved if m not in cache and m not in build]
    names = list(plain)
    shown = names[:MAX_NAMES_SHOWN]
    parts = list(shown)
    if len(names) > len(shown):
        parts.append(f"+{len(names) - len(shown)} more")
    if build:
        parts.append(f"build/ ({len(build)} file{'s' if len(build) != 1 else ''})")
    if cache:
        parts.append(f"__pycache__ ({len(cache)} file{'s' if len(cache) != 1 else ''})")
    n = len(moved)
    return f"Tidied up: moved {n} scratch file{'s' if n != 1 else ''} to {dest}/: " + ", ".join(parts)


# ---- item 172: the scratch folder as an absolute path, and the hint after a not-found error ------------------------------
_NOT_FOUND = re.compile(r"can't open file|no such file or directory|cannot find path|does not exist|cannot find the (?:path|file)"
                        r"|file not found|filenotfounderror|is not recognized", re.I)
_REL_SCRATCH = re.compile(r"(?<![A-Za-z0-9_:.\\/~$%-])(?:\.[\\/])?(?P<name>\.trigami[\\/]+scratch|\.scratch(?![\w.-]))", re.I)
_LEADING_CD = re.compile(r"^\s*(?:cd|chdir|set-location|sl|pushd)\s+(?:/d\s+)?(?:-path\s+|-literalpath\s+)?[\"']?([^\s;&|\"']+)", re.I)


def scratch_dir_for(root, home=None) -> str:
    """The absolute scratch folder of this workspace, or "" when it must not be advertised (it would sit inside the config
    home, e.g. when the workspace is the user profile and `<workspace>/.trigami` is the config home)."""
    try:
        scratch = Path(root).resolve().joinpath(*SCRATCH_PARTS)
        if home is None:
            from .config import config_home
            home = config_home()
        h = os.path.normcase(os.path.realpath(str(home))).rstrip("\\/")
        s = os.path.normcase(os.path.realpath(str(scratch))).rstrip("\\/")
        if s == h or s.startswith(h + os.sep) or h.startswith(s + os.sep):
            return ""
        return str(scratch)
    except Exception:
        return ""


def scratch_help(root, home=None) -> str:
    """SCRATCH_HELP with the absolute folder (short, for a small model); the relative wording when the path must stay hidden."""
    path = scratch_dir_for(root, home) if root else ""
    if not path:
        return SCRATCH_HELP
    return ("Put throwaway scripts and dumps in " + path + ", not the project folder; "
            "run them by full path. Build projects elsewhere, never under .scratch or .trigami.")


def ensure_scratch_gitignore(root) -> None:
    """Write `.scratch/.gitignore` (`*`) when the folder is new and has none; never overwrite. Failure-safe."""
    try:
        folder = Path(root).joinpath(*SCRATCH_PARTS)
        folder.mkdir(parents=True, exist_ok=True)
        gi = folder / ".gitignore"
        if not gi.exists():
            gi.write_text("*\n", encoding="utf-8")
    except OSError:
        pass


def scratch_hint(command: str, output: str, root, home=None) -> str:
    """One line for a tool result: a relative `.scratch` (or the old `.trigami/scratch`) path was not found, where it was
    resolved from and where the scratch folder really is. "" unless the output already shows a not-found error."""
    try:
        m0 = _REL_SCRATCH.search(command or "")
        if not m0 or not _NOT_FOUND.search(output or ""):
            return ""
        real = scratch_dir_for(root, home)
        if not real:
            return ""
        name = m0.group("name").replace("\\", "/")
        if name.lower() != ".scratch":
            name = ".trigami/scratch"
        base = Path(root).resolve()
        m = _LEADING_CD.match(command)
        if m:
            sub = m.group(1)
            where = base.joinpath(sub, *name.split("/"))
            return (f"Hint: after cd {sub} the relative path {name} pointed to {where}. "
                    f"The scratch folder is {real}; use that full path.")
        return (f"Hint: the relative path {name} was resolved from {base}. The scratch folder is {real}; "
                "use that full path.")
    except Exception:
        return ""
