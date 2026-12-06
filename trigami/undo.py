"""Undo for an ordinary chat run (build 69, package B3, Hermes gap item 3).

Before a tool writes a file (and before a shell command, once per run), the files that may change are copied into a hidden
store that lives in the config home, never in the project:

    <config home>/undo/<project key>/blobs/<aa>/<sha256>      file contents, shared by every run of the project
    <config home>/undo/<project key>/runs/<run id>.json        what one run changed: per file the content before and after
    <config home>/undo/<project key>/index.json                (size, mtime) -> sha256, so a later run does not re-read what did not change

A plain content-addressed copy store, standard library only: no git, so no hooks, no fsmonitor, no settings a project could plant.

What it covers: files this computer's Trigami wrote (write_file) or a shell command changed inside the project folder. Not covered:
files on other machines (remote work), files outside the project, files over FILE_CAP, folders skipped below, and the files
Trigami protects (.git, .env, editor and tool settings, see protect.py): undo never reads or writes those.

Restore is the risky half, so it is strict: the run's recorded root must be the project folder the page is showing; every path is
relative, goes through the project's own PathGuard (write mode) and is refused when it is protected, inside .git or .trigami, or
reached through a link or junction; each blob is checked against its hash before it is written; files are replaced atomically.

Nothing here ever changes what a tool is allowed to do or what it returns: every entry point swallows its own errors.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

from . import protect as _protect
from .config import config_home, project_key

FILE_CAP = 8 * 1024 * 1024            # a file bigger than this is not copied ("not saved"); undo never touches it
RUN_CAP = 256 * 1024 * 1024           # new bytes one run may add to the store
PROJECT_CAP = 1024 * 1024 * 1024      # the whole store of one project; the oldest runs go first
KEEP_RUNS = 60
KEEP_DAYS = 30
TOTAL_CAP = 4 * 1024 * 1024 * 1024    # every project's store together; the least recently used project shrinks first
QUICK_BYTES = 64 * 1024               # a copy is reused only when size, mtime and the hash of the first 64 KB all match
GRACE_SECONDS = 3600                  # a copy younger than this is never pruned as unused (a live run may not have named it yet)
WINDOW_SLACK = 2.0                    # seconds of clock and file system rounding around a shell command
_POSIX = os.name != "nt"
SCAN_LIMIT = 20000                    # files the shell baseline walks (like protect.py)
SCAN_DEPTH = 12
DIFF_CHARS = 60000
SKIP_DIRS = frozenset({".git", ".trigami", ".scratch", "node_modules", ".venv", "venv", "__pycache__", "site-packages", ".mypy_cache",
                       ".pytest_cache", ".ruff_cache", ".tox", ".gradle"})
ABSENT, UNSAVED = "absent", "unsaved"
RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_TMP = re.compile(r"\.trigami-tmp-")
_HASH = re.compile(r"[0-9a-f]{64}")
# Secrets are never copied into the hidden store (and never restored from it): names and folders that usually hold keys.
SECRET_DIRS = frozenset({".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker"})
_SECRET_NAME = re.compile(
    r"^(\.env($|[._-].*)|.*\.(pem|key|p12|pfx|tfstate)|id_[a-z0-9]+(_sk)?|.*credentials.*|\.git-credentials|[._]netrc|\.pgpass|\.htpasswd)$",
    re.I)

_lock = threading.RLock()
_runs: dict[str, "_Run"] = {}          # run id -> live state
_by_thread: dict[int, list] = {}       # thread id -> stack of run ids (tools run on the run's own thread; a nested run stacks)


# ---------------------------------------------------------------- paths and the store
def store_dir(root: Path) -> Path:
    return config_home() / "undo" / project_key(root)


def _norm(p) -> str:
    return os.path.normcase(str(Path(p).resolve()))


def _is_link(path: str) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return bool(getattr(st, "st_file_attributes", 0) & 0x400) or os.path.islink(path)


def _skip_name(name: str, at_root: bool) -> bool:
    low = name.lower()
    return (low in SKIP_DIRS or low in SECRET_DIRS or bool(_TMP.search(name)) or bool(_SECRET_NAME.match(name))
            or _protect.is_protected_name(name, at_root))


def _rel_ok(rel: str) -> bool:
    """A manifest path we may ever act on: relative, forward slashes, no '..', no drive, nothing skipped or protected."""
    if not isinstance(rel, str) or not rel or len(rel) > 1024 or "\x00" in rel or "\\" in rel or ":" in rel:
        return False
    if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel) or rel.startswith("//"):
        return False
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    return not any(_skip_name(p, i == 0) for i, p in enumerate(parts))


def _mkdirs(path: Path) -> None:
    """Create `path` and its missing parents; on Mac and Linux every folder made is private (0o700)."""
    if not _POSIX:
        path.mkdir(parents=True, exist_ok=True)
        return
    missing = []
    d = Path(path)
    while not d.exists() and d != d.parent:
        missing.append(d)
        d = d.parent
    for m in reversed(missing):
        try:
            os.mkdir(m, 0o700)
        except FileExistsError:
            pass


def _atomic_write(path: Path, data: bytes, sync: bool = True, mode: int | None = None) -> None:
    tmp = path.with_name(f".{path.name}.trigami-tmp-{os.getpid()}-{threading.get_ident()}")
    try:
        if mode is not None and _POSIX:  # the hidden store: owner only
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), mode)
            fh_cm = os.fdopen(fd, "wb")
        else:
            fh_cm = open(tmp, "wb")
        with fh_cm as fh:
            fh.write(data)
            if sync:
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.02)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _quick_hash(path: Path) -> str | None:
    """Hash of the first 64 KB: cheap proof (with size and mtime) that a file still is what the store holds."""
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read(QUICK_BYTES)).hexdigest()
    except OSError:
        return None


def _file_hash(path: Path) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


class _Store:
    """Blobs, index and manifests of one project."""

    def __init__(self, root: Path | None, folder: Path | None = None):
        self.root = Path(root).resolve() if root is not None else None
        self.dir = Path(folder) if folder is not None else store_dir(self.root)
        self.blobs = self.dir / "blobs"
        self.runs = self.dir / "runs"

    def blob_path(self, digest: str) -> Path:
        return self.blobs / digest[:2] / digest

    def has(self, digest: str) -> bool:
        return bool(_HASH.fullmatch(digest or "")) and self.blob_path(digest).is_file()

    def put(self, digest: str, data: bytes) -> None:
        p = self.blob_path(digest)
        if p.is_file():
            return
        _mkdirs(p.parent)
        _atomic_write(p, data, sync=False, mode=0o600)  # a blob is checked against its name when read, so a torn one is simply not used

    def get(self, digest: str) -> bytes | None:
        """The blob, only when its content still matches its name."""
        if not _HASH.fullmatch(digest or ""):
            return None
        try:
            data = self.blob_path(digest).read_bytes()
        except OSError:
            return None
        return data if _sha(data) == digest else None

    def load_index(self) -> dict:
        try:
            d = json.loads((self.dir / "index.json").read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_index(self, idx: dict) -> None:
        _mkdirs(self.dir)
        _atomic_write(self.dir / "index.json", json.dumps(idx).encode("utf-8"), mode=0o600)

    def manifest_path(self, run_id: str) -> Path:
        return self.runs / f"{run_id}.json"

    def load(self, run_id: str) -> dict | None:
        if not RUN_ID.fullmatch(str(run_id or "")):
            return None
        try:
            d = json.loads(self.manifest_path(run_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return d if isinstance(d, dict) and isinstance(d.get("files"), dict) else None

    def save(self, run_id: str, man: dict) -> None:
        _mkdirs(self.runs)
        _atomic_write(self.manifest_path(run_id), json.dumps(man).encode("utf-8"), mode=0o600)

    def manifests(self) -> list[tuple[str, float]]:
        out = []
        try:
            for p in self.runs.glob("*.json"):
                try:
                    out.append((p.stem, p.stat().st_mtime))
                except OSError:
                    pass
        except OSError:
            pass
        return sorted(out, key=lambda t: t[1])

    def size(self) -> int:
        total = 0
        try:
            for p in self.blobs.glob("*/*"):
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
        except OSError:
            pass
        return total

    def prune(self, cap: int | None = None) -> None:
        """Always: runs past KEEP_RUNS or KEEP_DAYS go; a copy no run and no index entry names goes; an index-only copy older than
        KEEP_DAYS goes; index entries for names that are secrets or skipped go. Then, while over `cap`, blobs no run uses, then runs."""
        cap = PROJECT_CAP if cap is None else cap
        with _lock:
            now = time.time()
            mans = self.manifests()
            for rid, mt in list(mans):
                if len(mans) > KEEP_RUNS or now - mt > KEEP_DAYS * 86400:
                    self._drop_run(rid)
                    mans.remove((rid, mt))
            refs: dict[str, set] = {}
            for rid, _mt in mans:
                m = self.load(rid) or {}
                for rel, ent in (m.get("files") or {}).items():
                    if not isinstance(ent, dict) or not _rel_ok(rel):
                        continue
                    for k in ("before", "left"):
                        if _HASH.fullmatch(str(ent.get(k) or "")):
                            refs.setdefault(ent[k], set()).add(rid)
            live: set[str] = set()
            for r in list(_runs.values()):  # a run still going has copies its manifest or index may not name yet
                if r.store is not None and r.store.dir == self.dir:
                    for ent in r.files.values():
                        live.update(str(ent.get(k)) for k in ("before", "left") if ent.get(k))
                    for b in (r.base or {}).values():
                        if b[2]:
                            live.add(str(b[2]))
            idx = self.load_index()
            clean = {rel: v for rel, v in idx.items() if _rel_ok(rel) and isinstance(v, list) and len(v) >= 3}
            if len(clean) != len(idx):
                try:
                    self.save_index(clean)
                except OSError:
                    pass
            indexed = {str(v[2]) for v in clean.values()}
            blobs = {}
            try:
                for p in self.blobs.glob("*/*"):
                    try:
                        st = p.stat()
                        blobs[p.name] = (st.st_size, st.st_mtime, p)
                    except OSError:
                        pass
            except OSError:
                return
            for name, (size, mt, p) in list(blobs.items()):
                if name in refs or name in live or now - mt < GRACE_SECONDS:
                    continue
                if name not in indexed or now - mt > KEEP_DAYS * 86400:
                    try:
                        p.unlink()
                        del blobs[name]
                    except OSError:
                        pass
            total = sum(v[0] for v in blobs.values())
            if total <= cap:
                return
            for name, (size, _t, p) in sorted(blobs.items(), key=lambda kv: kv[1][1]):  # unreferenced (baseline) blobs, oldest first
                if total <= cap:
                    return
                if name not in refs and name not in live:
                    try:
                        p.unlink()
                        total -= size
                    except OSError:
                        pass
            for rid, _mt in mans:  # still too big: whole runs, oldest first; a blob goes only when no remaining run names it
                if total <= cap:
                    break
                for ent in ((self.load(rid) or {}).get("files") or {}).values():
                    for k in ("before", "left"):
                        d = ent.get(k) if isinstance(ent, dict) else None
                        if d in refs:
                            refs[d].discard(rid)
                            if not refs[d] and d in blobs and blobs[d][2].exists():
                                try:
                                    total -= blobs[d][0]
                                    blobs[d][2].unlink()
                                except OSError:
                                    pass
                self._drop_run(rid)

    def _drop_run(self, rid: str) -> None:
        try:
            self.manifest_path(rid).unlink()
        except OSError:
            pass


def prune_all() -> None:
    """At app start: prune every project's store, then keep all of them together under TOTAL_CAP (least recently used first). Never raises."""
    try:
        base = config_home() / "undo"
        stores = [_Store(None, d) for d in sorted(base.iterdir()) if d.is_dir()] if base.is_dir() else []
        for st in stores:
            st.prune()
        sizes = {id(st): st.size() for st in stores}
        over = sum(sizes.values()) - TOTAL_CAP
        if over <= 0:
            return

        def last_used(st: "_Store") -> float:
            m = st.manifests()
            return m[-1][1] if m else 0.0
        for st in sorted(stores, key=last_used):
            if over <= 0:
                break
            before = sizes[id(st)]
            st.prune(cap=max(0, before - over))
            over -= before - st.size()
    except Exception:
        pass


# ---------------------------------------------------------------- scanning
def scan(root: Path) -> tuple[dict, bool]:
    """One bounded stat-only walk of the project: {relative path: (size, mtime_ns)} and whether it was complete."""
    root = Path(root).resolve()
    out: dict[str, tuple[int, int]] = {}
    complete = True
    stack = [(str(root), "", 0)]
    while stack:
        d, rel, depth = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = list(it)
        except OSError:
            complete = False
            continue
        for e in entries:
            if _skip_name(e.name, depth == 0):
                continue
            r = f"{rel}/{e.name}" if rel else e.name
            try:
                if _is_link(e.path):
                    continue
                if e.is_dir(follow_symlinks=False):
                    if depth + 1 < SCAN_DEPTH:
                        stack.append((e.path, r, depth + 1))
                    else:
                        complete = False
                elif e.is_file(follow_symlinks=False):
                    st = e.stat(follow_symlinks=False)
                    out[r] = (st.st_size, st.st_mtime_ns)
                    if len(out) >= SCAN_LIMIT:
                        return out, False
            except OSError:
                continue
    return out, complete


# ---------------------------------------------------------------- one live run
class _Run:
    def __init__(self, run_id: str):
        self.id = run_id
        self.root: Path | None = None
        self.store: _Store | None = None
        self.files: dict[str, dict] = {}    # rel -> {"before": hash|absent|unsaved, "left": hash|None}
        self.dirs: list[str] = []           # folders this run created (relative), for removal on undo
        self.base_complete = True                    # False when the baseline walk stopped early
        self.base: dict[str, tuple] | None = None   # rel -> (size, mtime_ns, hash|None) taken before the first shell
        self.windows: list[list] = []               # [start, end|None] wall-clock time of each shell command of this run
        self.fixed: set[str] = set()                # files whose "left" hash was taken when the change happened
        self.bytes = 0
        self.depth = 0
        self.started = time.time()
        self.partial = False


def _state_for_thread() -> "_Run | None":
    with _lock:
        stack = _by_thread.get(threading.get_ident())
        return _runs.get(stack[-1]) if stack else None


def _bind(run: "_Run", root: Path) -> bool:
    """The run's project is the one its first tool call names; a Toolbox on any other folder is ignored."""
    if run.root is None:
        run.root = Path(root).resolve()
        run.store = _Store(run.root)
    return _norm(run.root) == _norm(root)


def _rel_of(run: "_Run", path) -> str | None:
    try:
        rel = Path(os.path.abspath(path)).resolve().relative_to(run.root).as_posix()
    except (OSError, ValueError):
        return None
    return rel if _rel_ok(rel) else None


def _save_blob(run: "_Run", data: bytes) -> str:
    """Store `data` for this run; UNSAVED when it is over the file or run cap."""
    if len(data) > FILE_CAP:
        return UNSAVED
    d = _sha(data)
    if run.store.has(d):
        return d
    if run.bytes + len(data) > RUN_CAP:
        run.partial = True
        return UNSAVED
    run.store.put(d, data)
    run.bytes += len(data)
    return d


def _remember(run: "_Run", rel: str, before: str) -> None:
    if rel not in run.files:  # the earliest pre-image wins
        run.files[rel] = {"before": before, "left": None}


def _persist(run: "_Run", finished: bool = False) -> None:
    if not run.files or run.store is None:
        return
    man = {"run": run.id, "root": _norm(run.root), "started": run.started, "files": run.files, "dirs": run.dirs,
           "partial": run.partial, "finished": finished, "kind": "run"}
    with _lock:
        old = run.store.load(run.id) or {}
        for k in ("undone_by",):
            if old.get(k):
                man[k] = old[k]
        run.store.save(run.id, man)


# ---------------------------------------------------------------- hooks (observe only; never raise)
def on_run_start(run: str = "", task: str = "", **_kw) -> None:
    try:
        if not RUN_ID.fullmatch(str(run or "")):
            return
        with _lock:
            if run in _runs:
                _runs[run].depth += 1  # the same run started again (a helper run on the same id): one record, ended by the last end
            else:
                _runs[run] = _Run(run)
            _by_thread.setdefault(threading.get_ident(), []).append(run)
    except Exception:
        pass


def on_run_end(run: str = "", status: str = "", steps: int = 0, **_kw) -> None:
    try:
        with _lock:
            for t, stack in list(_by_thread.items()):
                if run in stack:
                    stack.remove(run)  # this thread's innermost run of that id
                    if not stack:
                        _by_thread.pop(t, None)
                    break
            st = _runs.get(run)
            if st is not None and st.depth > 0:
                st.depth -= 1
                return
            _runs.pop(run, None)
        if st is None or st.root is None:
            return
        if st.base is not None:
            _diff_shell(st)  # a program the last command left running may have changed more
        for rel, ent in st.files.items():
            if rel not in st.fixed:  # a change made by this run keeps the hash taken then, so a later edit by the person is not folded in
                ent["left"] = _file_hash(st.root / rel)
        _persist(st, finished=True)
        st.store.prune()
    except Exception:
        pass


def before_write(root, target) -> None:
    """Called by write_file after the path was checked and before any byte is written."""
    try:
        run = _state_for_thread()
        if run is None or not _bind(run, root):
            return
        rel = _rel_of(run, target)
        if rel is None:
            return
        p = run.root / rel
        if _is_link(str(p)):
            return
        d = p.parent
        missing = []
        while d != run.root and not d.exists() and run.root in d.parents:
            missing.append(d.relative_to(run.root).as_posix())
            d = d.parent
        for m in reversed(missing):
            if m not in run.dirs:
                run.dirs.append(m)
        if rel in run.files:
            return
        if p.is_file():
            try:
                if p.stat().st_size > FILE_CAP:
                    _remember(run, rel, UNSAVED)
                    return
                _remember(run, rel, _save_blob(run, p.read_bytes()))
            except OSError:
                _remember(run, rel, UNSAVED)
        elif not p.exists():
            _remember(run, rel, ABSENT)
        _persist(run)
    except Exception:
        pass


def after_write(root, target) -> None:
    try:
        run = _state_for_thread()
        if run is None or run.root is None or _norm(run.root) != _norm(root):
            return
        rel = _rel_of(run, target)
        if rel in run.files:
            run.files[rel]["left"] = _file_hash(run.root / rel)
            run.fixed.add(rel)
            _persist(run)
    except Exception:
        pass


def before_shell(root) -> None:
    """Once per run (and whenever the project has no baseline yet): walk the project and make sure every file is in the store.
    Every call also opens a time window for the command about to run."""
    try:
        run = _state_for_thread()
        if run is None or not _bind(run, root):
            return
        if run.base is None:
            _baseline(run)
        else:
            _diff_shell(run)  # nothing is running now, so whatever changed since the last command is someone else's change
        run.windows.append([time.time(), None])
    except Exception:
        pass


def _baseline(run: "_Run") -> None:
    files, complete = scan(run.root)
    run.base_complete = complete
    if not complete:
        run.partial = True
    idx = run.store.load_index()
    base: dict[str, tuple] = {}
    for rel, (size, mt) in files.items():
        ent = idx.get(rel)
        quick = None
        if isinstance(ent, list) and len(ent) == 4 and ent[0] == size and ent[1] == mt and (ent[2] == UNSAVED or run.store.has(ent[2])):
            quick = _quick_hash(run.root / rel)
            if quick is not None and quick == ent[3]:
                base[rel] = (size, mt, ent[2], quick)
                continue
        h = UNSAVED
        if size <= FILE_CAP:
            try:
                data = (run.root / rel).read_bytes()
                h = _save_blob(run, data)
                quick = hashlib.sha256(data[:QUICK_BYTES]).hexdigest()
            except OSError:
                h = UNSAVED
        base[rel] = (size, mt, h, quick)
    run.base = base
    run.store.save_index({rel: [b[0], b[1], b[2], b[3]] for rel, b in base.items() if b[3] is not None or b[2] == UNSAVED})


def after_shell(root) -> None:
    try:
        run = _state_for_thread()
        if run is None or run.root is None or run.base is None or _norm(run.root) != _norm(root):
            return
        for w in reversed(run.windows):
            if w[1] is None:
                w[1] = time.time()
                break
        _diff_shell(run)
    except Exception:
        pass


def _in_window(run: "_Run", mt_ns: int) -> bool:
    """True when the file's modified time falls inside one of this run's shell commands (a little slack around each)."""
    t = mt_ns / 1e9
    now = time.time()
    for start, end in run.windows:
        if start - WINDOW_SLACK <= t <= (end if end is not None else now) + WINDOW_SLACK:
            return True
    return False


def _diff_shell(run: "_Run") -> None:
    """Record what the run's own commands changed. A file whose modified time is outside every command window was changed by
    someone else (the person, an editor, a sync tool) while the run was going: it is not this run's change and undo leaves it alone."""
    now, complete = scan(run.root)
    base = run.base or {}
    manual: set[str] = set()
    for rel, (size, mt) in now.items():
        b = base.get(rel)
        if b is not None and (b[0], b[1]) == (size, mt):
            continue
        if not _in_window(run, mt):
            manual.add(rel)
            continue
        if b is None:
            _remember(run, rel, ABSENT if run.base_complete else UNSAVED)  # an unfinished baseline cannot say the file is new
        else:
            _remember(run, rel, b[2] if b[2] else UNSAVED)
        run.files[rel]["left"] = _file_hash(run.root / rel)
        run.fixed.add(rel)
    if complete:
        for rel, b in base.items():
            if rel not in now:
                _remember(run, rel, b[2] if b[2] else UNSAVED)
                run.files[rel]["left"] = None
                run.fixed.add(rel)
    new_base = {}
    for rel, (size, mt) in now.items():
        b = base.get(rel)
        if rel in manual:
            # someone else's change: a later command of this run starts from the file as it is now
            h = UNSAVED
            if size <= FILE_CAP:
                try:
                    h = _save_blob(run, (run.root / rel).read_bytes())
                except OSError:
                    h = UNSAVED
            new_base[rel] = (size, mt, h, None)
        else:
            # an unchanged file keeps its saved copy; a changed one is already recorded, so its later copy is never needed
            new_base[rel] = b if b is not None and (b[0], b[1]) == (size, mt) else (size, mt, None, None)
    run.base = new_base
    _persist(run)


def register() -> None:
    from . import hooks
    hooks.register("run_start", on_run_start)
    hooks.register("run_end", on_run_end)


register()


# ---------------------------------------------------------------- reading what a run changed
def _current_hash(root: Path, rel: str) -> str | None:
    return _file_hash(root / rel)


def _kind(ent: dict, cur: str | None) -> str:
    b = ent.get("before")
    if b == ABSENT:
        return "created" if cur is not None else "created, then removed"
    if cur is None:
        return "deleted"
    return "changed"


def list_changes(root: Path, run_id: str) -> dict | None:
    """What a run changed and whether each change can be undone: {files: [{path, kind, undoable, later}], ...}."""
    store = _Store(root)
    man = store.load(run_id)
    if man is None or man.get("root") != _norm(root):
        return None
    out = []
    for rel, ent in sorted(man["files"].items()):
        if not isinstance(ent, dict) or not _rel_ok(rel):
            continue
        cur = _current_hash(Path(root).resolve(), rel) if _chain_ok(Path(root).resolve(), (Path(root).resolve() / rel).parent) else None
        left = ent.get("left")
        before = ent.get("before")
        if cur == before or (before == ABSENT and cur is None):
            continue  # already back to how it was
        out.append({"path": rel, "kind": _kind(ent, cur),
                    "undoable": before != UNSAVED and (before == ABSENT or store.has(before)),
                    "later": cur != left})
    kind = man.get("kind", "run")
    return {"run": run_id, "files": out, "partial": bool(man.get("partial")), "kind": kind, "undo_of": man.get("undo_of", ""),
            "undone_by": man.get("undone_by", ""), "depth": int(man.get("depth", 0) or 0)}


def show_diff(root: Path, run_id: str, path: str | None = None) -> dict | None:
    """A plain unified diff per file: the run's pre-image against the file now."""
    root = Path(root).resolve()
    store = _Store(root)
    man = store.load(run_id)
    if man is None or man.get("root") != _norm(root):
        return None
    items, used = [], 0
    for rel, ent in sorted(man["files"].items()):
        if (path and rel != path) or not _rel_ok(rel) or not isinstance(ent, dict):
            continue
        before = ent.get("before")
        old = b"" if before == ABSENT else (store.get(before) if before not in (UNSAVED, None) else None)
        p = root / rel
        new = b""
        if p.is_file() and not _is_link(str(p)) and _chain_ok(root, p.parent):
            try:
                new = p.read_bytes() if p.stat().st_size <= FILE_CAP else None
            except OSError:
                new = None
        if old is None or new is None:
            items.append({"path": rel, "diff": "(this file was too large to save, so it cannot be compared or undone)"})
            continue
        if old == new:
            continue
        if b"\x00" in old[:8000] or b"\x00" in new[:8000]:
            items.append({"path": rel, "diff": "(binary file changed)"})
            continue
        a = old.decode("utf-8", "replace").splitlines(keepends=True)
        b = new.decode("utf-8", "replace").splitlines(keepends=True)
        text = "".join(difflib.unified_diff(a, b, "before the run", "now", n=2))
        if used + len(text) > DIFF_CHARS:
            text = text[: max(0, DIFF_CHARS - used)] + "\n(cut: too long to show)"
        used += len(text)
        items.append({"path": rel, "diff": text})
    return {"run": run_id, "files": items}


# ---------------------------------------------------------------- restore
class UndoError(Exception):
    """A refusal, in plain words."""


def _guard(root: Path):
    from .guard import RW, HardDeny, PathGuard, RootSet
    return PathGuard(RootSet([(root, RW)]), root, HardDeny.build(config_home()))


def _safe_target(root: Path, rel: str, guard) -> Path:
    """The file a restore may touch, or UndoError. No link anywhere on the way, nothing protected, inside the project only."""
    if not _rel_ok(rel):
        raise UndoError(f"{rel}: not a file undo may touch")
    p = root / rel
    cur = root
    for part in rel.split("/"):
        cur = cur / part
        if _is_link(str(cur)):
            raise UndoError(f"{rel}: a link is in the way")
    try:
        inside = Path(os.path.abspath(p)).resolve().relative_to(root)
    except (OSError, ValueError):
        raise UndoError(f"{rel}: outside the project") from None
    if inside.as_posix() != rel or _protect.is_protected_path(p, root):
        raise UndoError(f"{rel}: protected")
    target, why, _r, _h = guard.resolve(str(p), write=True)
    if target is None:
        raise UndoError(f"{rel}: {why}")
    if p.is_dir():
        raise UndoError(f"{rel}: is a folder")
    return p


def undo_run(root, run_id: str, paths: list[str] | None = None, also_later: bool = False) -> dict:
    """Undo a whole run (or the listed files). Returns {restored, removed, kept, skipped, undo_run}. Raises UndoError for a refusal."""
    root = Path(root).resolve()
    if not RUN_ID.fullmatch(str(run_id or "")):
        raise UndoError("that run id is not valid")
    store = _Store(root)
    with _lock:
        man = store.load(run_id)
        if man is None:
            raise UndoError("there is nothing saved to undo for that run")
        if man.get("root") != _norm(root):
            raise UndoError("that run belongs to another folder")
        depth = int(man.get("depth", 0) or 0)
        if depth >= 2:
            raise UndoError("an undo can be undone once; this one already was")
        if man.get("undone_by") and paths is None:
            raise UndoError("that run was already undone; undo that undo to bring it back")
        wanted = None
        if paths is not None:
            wanted = {str(p).replace("\\", "/") for p in paths}
            unknown = [p for p in wanted if p not in man["files"]]
            if unknown:
                raise UndoError(f"{unknown[0]}: the run did not change that file")
        guard = _guard(root)
        res = {"restored": [], "removed": [], "kept": [], "skipped": []}
        ents = {}
        for rel, ent in man["files"].items():
            if wanted is not None and rel not in wanted:
                continue
            if not isinstance(ent, dict):
                continue
            try:
                target = _safe_target(root, rel, guard)
            except UndoError as exc:
                res["skipped"].append(f"{exc}")
                continue
            before, left = ent.get("before"), ent.get("left")
            cur = _file_hash(target)
            if cur == before or (before == ABSENT and cur is None):
                continue
            if before == UNSAVED:
                res["skipped"].append(f"{rel}: too large to have been saved")
                continue
            if cur != left and not also_later:
                res["kept"].append(rel)
                continue
            data = None
            if before != ABSENT:
                data = store.get(before)
                if data is None:
                    res["skipped"].append(f"{rel}: the saved copy is gone")
                    continue
            ents[rel] = (target, before, cur, data)
        # the undo is itself undoable: record what is there now before anything changes
        redo = {"run": "", "root": _norm(root), "started": time.time(), "files": {}, "dirs": [], "kind": "undo", "undo_of": run_id,
                "depth": depth + 1, "finished": True}
        fake = _Run("tmp")
        fake.root, fake.store = root, store
        for rel, (target, before, cur, data) in ents.items():
            if cur is None:
                redo["files"][rel] = {"before": ABSENT, "left": None}
            else:
                try:
                    redo["files"][rel] = {"before": _save_blob(fake, target.read_bytes()), "left": None}
                except OSError:
                    redo["files"][rel] = {"before": UNSAVED, "left": None}
        for rel, (target, before, cur, data) in ents.items():
            try:
                if before == ABSENT:
                    if cur is not None:
                        target.unlink()
                        res["removed"].append(rel)
                else:
                    _make_folders(root, target.parent)
                    if not _chain_ok(root, target.parent) or _is_link(str(target)):  # once more, right before the file goes in
                        raise UndoError(f"{rel}: a link is in the way")
                    _atomic_write(target, data)
                    res["restored"].append(rel)
                redo["files"][rel]["left"] = _file_hash(target)
            except (OSError, UndoError) as exc:
                redo["files"].pop(rel, None)
                res["skipped"].append(f"{rel}: {exc}")
        if paths is None:
            for d in sorted(man.get("dirs") or [], key=len, reverse=True):  # folders the run made, only when empty
                try:
                    if _rel_ok(d) and not _is_link(str(root / d)):
                        (root / d).rmdir()
                except OSError:
                    pass
        res["undo_run"] = ""
        if redo["files"]:
            rid = f"u{int(time.time() * 1000):x}{os.getpid() & 0xfff:x}"[:64]
            redo["run"] = rid
            store.save(rid, redo)
            man["undone_by"] = rid if paths is None else man.get("undone_by", "")
            store.save(run_id, man)
            res["undo_run"] = rid
        store.prune()
        return res


def _make_folders(root: Path, folder: Path) -> None:
    """Make the missing folders of a restore one at a time: the chain is checked first and again after each one, so a link
    swapped in while the restore runs is noticed before anything is written through it."""
    if not _chain_ok(root, folder):
        raise UndoError("a link is in the way")
    try:
        rel = Path(os.path.abspath(folder)).relative_to(root)
    except ValueError:
        raise UndoError("outside the project") from None
    cur = root
    for part in rel.parts:
        cur = cur / part
        if _is_link(str(cur)):
            raise UndoError("a link is in the way")
        if not cur.exists():
            try:
                cur.mkdir()
            except FileExistsError:
                pass
        if _is_link(str(cur)) or not _chain_ok(root, cur):
            raise UndoError("a link is in the way")


def _chain_ok(root: Path, folder: Path) -> bool:
    try:
        rel = Path(os.path.abspath(folder)).resolve().relative_to(root)
    except (OSError, ValueError):
        return False
    cur = root
    for part in rel.parts:
        cur = cur / part
        if _is_link(str(cur)):
            return False
    return True
