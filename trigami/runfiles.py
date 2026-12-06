"""Files a run made, and a safe way to hand them to the page (build 73, item 135).

Two jobs:

1. Find the files a run created or changed. A task often writes its result through a shell or Python command, not a write tool, so the
   write tool records are not enough: the project folder is walked when the run starts and again when it ends (modification time and
   size only, bounded: at most FILE_LIMIT files, FOLDER_LIMIT folders, a sane depth, noise folders skipped, no link followed) and
   anything new or different is reported, together with what the write tools say they wrote.
2. Decide which files may be given to the page. `resolve` is the one way a project-relative path becomes a file again. It is strict:
   an allowlist mindset, so when in doubt the answer is no. It builds on `projectfiles.resolve_inside` (no `..`, no drive, no stream,
   no link or junction on the way, nothing protected or secret, nothing the HardDeny guard protects such as Trigami's own home and key
   folder) and adds the Windows name tricks (trailing dots and spaces, device names, short names) and a regular-file check.

Nothing here talks to a model or to the network."""

from __future__ import annotations

import os
import re
import stat as _stat
import threading
import time
from pathlib import Path

from . import evidence, projectfiles
from .modelbroker import sniff_mime

FILE_LIMIT = evidence.SNAPSHOT_FILE_LIMIT      # 5,000 files looked at per walk
FOLDER_LIMIT = evidence.SNAPSHOT_FOLDER_LIMIT  # 2,000 folders
MAX_ROWS = 50                                  # files named under one answer (the rest are counted)
LIST_ROWS = 200                                # the Files list
LIST_LOOKED_AT = 1500                          # newest files looked at while building the list
MAX_DOWNLOAD = 200 * 1024 * 1024               # bigger files are refused with a clear message (the server holds a download in memory)
SLACK_NS = 2_000_000_000                       # file clocks are coarse: a file changed up to 2 s before the start still counts
SKIP_DIRS = evidence.GATE_SKIP_DIRS | {"venv", "env", ".idea", ".vscode", "site-packages", ".ruff_cache", ".tox", ".gradle"}

# Only these are ever shown in a browser tab (Open). Everything else, HTML and SVG included, is a download.
INLINE_TYPES = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
                ".webp": "image/webp"}

_DEVICE = re.compile(r"(?i)^(?:con|prn|aux|nul|conin\$|conout\$|clock\$|com[1-9¹²³]|lpt[1-9¹²³])$")
_BAD_CHARS = re.compile(r'[\x00-\x1f\x7f<>"|?*:]')
_DENY_PARTS = frozenset({".trigami", ".scratch", ".git", ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", "$recycle.bin", "system volume information"})
_DENY_NAMES = ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", ".env", ".netrc", "_netrc", ".git-credentials", ".npmrc", ".pypirc")
_DENY_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".kdbx", ".ppk", ".jks", ".keystore", ".crt", ".cer", ".tfstate", ".pub", ".gpg", ".asc",
                  ".ovpn", ".rdp", ".sqlite-wal", ".lnk", ".url")
_DENY_WORDS = ("credential", "password", "passwd", "secret", "token", "apikey", "api_key", "api-key", "private_key", "private-key")


_CONFIG_SUFFIXES = (".json", ".toml", ".yml", ".yaml", ".ini", ".cfg", ".conf", ".xml", ".txt", ".db", ".sqlite", ".sqlite3", ".bak", ".old", ".env")


class RunFileError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


# ---- the walk -------------------------------------------------------------------------------------------------------------
def snapshot(root) -> tuple[dict, bool] | None:
    """({relative path: (size, mtime_ns)}, complete) for the project folder, bounded; None when it cannot be walked at all."""
    try:
        return evidence.snapshot(Path(root), SKIP_DIRS)  # its limits are FILE_LIMIT and FOLDER_LIMIT above (same numbers)
    except (OSError, ValueError):
        return None


def _is_file(path: Path) -> os.stat_result | None:
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not _stat.S_ISREG(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
        return None
    return st


def row(root: Path, rel: str, st: os.stat_result) -> dict:
    return {"path": rel, "name": rel.rsplit("/", 1)[-1], "size": int(st.st_size), "mtime": round(st.st_mtime, 3),
            "open": Path(rel).suffix.lower() in INLINE_TYPES}


def changed(root, before: tuple[dict, bool] | None, started_ns: int, written=(), guard=None, limit: int = MAX_ROWS) -> dict:
    """What the run made or changed: {"root", "items": [rows, newest first], "more": n, "complete": bool}.
    A file counts when it is new or its (size, mtime) differs from the start of the run AND it was modified since the run began (so a
    walk that stopped at the file limit cannot report old files as new). Files the write tools wrote are added. Everything `resolve`
    would refuse is left out, so the page never shows a link that fails."""
    root = Path(root)
    end = snapshot(root)
    found: dict[str, os.stat_result] = {}
    complete = bool(end and end[1] and before and before[1])
    floor = started_ns - SLACK_NS
    if end is not None:
        start_map = before[0] if before else {}
        for rel, (size, mtime_ns) in end[0].items():
            old = start_map.get(rel)
            if (old is None or old != (size, mtime_ns)) and mtime_ns >= floor:
                found[rel] = None  # type: ignore[assignment]
    for w in written or ():
        rel = _relative(root, w)
        if rel:
            found.setdefault(rel, None)  # type: ignore[arg-type]
    rows = []
    for rel in found:
        ok, _why = resolve(root, rel, guard)
        if ok is None:
            continue
        st = _is_file(ok)
        if st is not None:
            rows.append(row(root, rel, st))
    rows.sort(key=lambda r: (-r["mtime"], r["path"]))
    return {"root": str(root), "items": rows[:limit], "more": max(0, len(rows) - limit), "complete": complete}


def _relative(root: Path, name) -> str:
    """A path a write tool reported, as a project-relative path with forward slashes ('' when it is not inside the project)."""
    try:
        p = Path(str(name))
        if p.is_absolute():
            p = p.relative_to(root)
        rel = p.as_posix()
    except (ValueError, OSError):
        return ""
    return "" if rel.startswith(("../", "/")) or rel in ("", ".") else rel


def written_by_tools(agent) -> list[str]:
    """The file names the write tools of this agent say they wrote (never raises)."""
    out: set[str] = set()
    try:
        out.update(str(k[0]) for k in getattr(agent, "_written", ()) if k)
        out.update(str(x) for x in (getattr(getattr(agent, "gate", None), "written", None) or ()))
    except Exception:
        pass
    return sorted(out)


# ---- program-data folders: never a source of downloads ------------------------------------------------------------------------
def _private_roots() -> list[str]:
    """Normalized paths of the folders where programs keep logins and keys: %APPDATA%, %LOCALAPPDATA% and the user's .ssh folder. A
    project folder can be pointed anywhere, so "inside the project" is not a limit by itself; anything under these is never given out."""
    out: list[str] = []
    for var in ("APPDATA", "LOCALAPPDATA"):
        v = os.environ.get(var)
        if v:
            out.append(v)
    out.append(str(Path(os.environ.get("USERPROFILE") or Path.home()) / ".ssh"))
    roots = []
    for v in out:
        try:
            roots.append(os.path.normcase(os.path.normpath(str(Path(v).resolve()))))
        except (OSError, RuntimeError, ValueError):
            roots.append(os.path.normcase(os.path.normpath(v)))
    return roots


def _under_private(path) -> bool:
    try:
        p = os.path.normcase(os.path.normpath(str(Path(path).resolve())))
    except (OSError, RuntimeError, ValueError):
        return True  # cannot tell: refuse
    return any(p == r or p.startswith(r.rstrip("\\/") + os.sep) for r in _private_roots())


PRIVATE_ROOT_MESSAGE = "This project folder is inside a folder where programs keep their settings and logins, so its files are not offered here."


# ---- which files may be given out ------------------------------------------------------------------------------------------
def _name_refused(part: str) -> str:
    low = part.lower()
    stem = low.split(".", 1)[0].rstrip(" ")
    if _DEVICE.match(stem):
        return "that name is reserved by Windows"
    if low in _DENY_PARTS:
        return "that folder is private"
    if low.startswith(_DENY_NAMES) or low.endswith(_DENY_SUFFIXES):
        return "that file may hold secrets"
    if low.endswith(_CONFIG_SUFFIXES) and any(w in low for w in _DENY_WORDS):  # a settings file named like a secret; a report is fine
        return "that file may hold secrets"
    return ""


def resolve(workspace, rel: object, guard=None) -> tuple[Path | None, str]:
    """(the real path, "") for a regular file inside the project that may be given out; otherwise (None, why)."""
    if not isinstance(rel, str) or not rel or len(rel) > 300:
        return None, "that is not a path"
    if _BAD_CHARS.search(rel.replace("\\", "/")):
        return None, "that is not a path"
    text = rel.replace("\\", "/")
    parts = text.split("/")
    if text.startswith("/") or any(p in ("", ".", "..") for p in parts):
        return None, "only paths inside the project can be used"
    for p in parts:
        if p != p.strip() or p.endswith((".", " ")):
            return None, "that name is not allowed"
        why = _name_refused(p)
        if why:
            return None, why
    rel_ok = "/".join(parts)
    if _under_private(workspace):
        return None, "the project folder is inside a program-data folder"
    target, why = projectfiles.resolve_inside(workspace, rel_ok, guard)
    if target is None:
        return None, why or "that file cannot be used"
    try:
        root = Path(workspace).resolve()
        # judged by where it really leads: short names (PROJEC~1), case tricks and anything else that changes the final path fail here
        if os.path.normcase(str(target)) != os.path.normcase(str(root.joinpath(*parts))):
            return None, "that path leads somewhere else"
        if _is_file(target) is None:
            return None, "that is not a file"
        if _under_private(target):
            return None, "that file is in a program-data folder"
    except (OSError, RuntimeError, ValueError):
        return None, "that file cannot be used"
    return target, ""


def list_files(workspace, guard=None, limit: int = LIST_ROWS) -> dict:
    """The project's files, newest first, only those `resolve` accepts: {"root", "items", "more", "complete"}."""
    root = Path(workspace)
    if _under_private(root):
        return {"root": str(root), "items": [], "more": 0, "complete": True, "message": PRIVATE_ROOT_MESSAGE}
    snap = snapshot(root)
    if snap is None:
        return {"root": str(root), "items": [], "more": 0, "complete": False}
    ordered = sorted(snap[0].items(), key=lambda kv: (-kv[1][1], kv[0]))
    items, looked = [], 0
    for rel, (size, mtime_ns) in ordered:
        if len(items) >= limit or looked >= LIST_LOOKED_AT:
            break
        looked += 1
        target, _why = resolve(root, rel, guard)
        if target is None:
            continue
        st = _is_file(target)
        if st is not None:
            items.append(row(root, rel, st))
    return {"root": str(root), "items": items, "more": max(0, len(ordered) - looked) if len(items) >= limit else 0, "complete": snap[1]}


# ---- giving a file out -----------------------------------------------------------------------------------------------------
CHUNK = 64 * 1024                              # downloads are read and sent in pieces of this size
STREAM_MIN = 1024 * 1024                       # files up to 1 MB are handed over whole; bigger ones are streamed


def _too_big(cap: int) -> RunFileError:
    return RunFileError(413, f"That file is larger than {cap // (1024 * 1024)} MB, too big to download here. Copy it from the project folder instead.")


def final_path(f) -> str | None:
    """Where an open file really lives, asked of the handle itself (Windows: GetFinalPathNameByHandleW; Linux: /proc/self/fd).
    None when the system cannot say (macOS, or a handle that is not a real file); callers then rely on the checks made before."""
    try:
        fd = f.fileno()
    except (OSError, ValueError, AttributeError):
        return None
    if os.name == "nt":
        try:
            import ctypes
            import msvcrt
            from ctypes import wintypes
            fn = ctypes.windll.kernel32.GetFinalPathNameByHandleW
            fn.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
            fn.restype = wintypes.DWORD
            h = msvcrt.get_osfhandle(fd)
            size = 1024
            for _ in range(2):
                buf = ctypes.create_unicode_buffer(size)
                n = fn(h, buf, size, 0)
                if n == 0:
                    return None
                if n < size:
                    out = buf.value
                    if out.startswith("\\\\?\\UNC\\"):
                        return "\\\\" + out[8:]
                    return out[4:] if out.startswith("\\\\?\\") else out
                size = n + 1
        except (OSError, ValueError, AttributeError, ImportError):
            return None
        return None
    try:
        return os.readlink(f"/proc/self/fd/{fd}")
    except OSError:
        return None


def _same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def _verify_open(f, expected: str, root, guard) -> None:
    """The handle must lead to the very file that was checked: the final path equals the one resolved before the open, lies inside the
    project, passes the name rules, is outside the program-data folders and the guard accepts it. A folder swapped for a junction
    between the check and the open fails here. Raises RunFileError(404) on any mismatch."""
    final = final_path(f)
    if final is None:
        return
    if not _same(final, expected):
        raise RunFileError(404, "not found")
    if root is not None:
        try:
            rel = Path(final).relative_to(os.path.realpath(root))
        except (ValueError, OSError):
            raise RunFileError(404, "not found") from None
        if any(_name_refused(part) for part in rel.parts):
            raise RunFileError(404, "not found")
    if _under_private(final):
        raise RunFileError(404, "not found")
    if guard is not None:
        try:
            if guard.check(Path(final)):
                raise RunFileError(404, "not found")
        except RunFileError:
            raise
        except Exception:
            raise RunFileError(404, "not found") from None


def _open_checks(path, cap: int):
    st0 = _is_file(path)
    if st0 is None:
        raise RunFileError(404, "not found")
    if st0.st_size > cap:
        raise _too_big(cap)
    return st0, os.path.realpath(path)


def _check_same(f, st0, expected, root, guard) -> None:
    st1 = os.fstat(f.fileno())
    if not _stat.S_ISREG(st1.st_mode) or st1.st_nlink > 1 or (st0.st_ino and st1.st_ino and st0.st_ino != st1.st_ino):
        raise RunFileError(404, "not found")
    _verify_open(f, expected, root, guard)


def read(path: Path, cap: int = MAX_DOWNLOAD, root=None, guard=None) -> bytes:
    """The file's bytes. The file is looked at before and after it is opened and must be the same regular file, and (build 76) the
    final path of the open handle is checked again (inside `root`, name rules, guard). At most cap+1 bytes are read, in chunks."""
    st0, expected = _open_checks(path, cap)
    try:
        with open(path, "rb") as f:
            _check_same(f, st0, expected, root, guard)
            out = bytearray()
            while len(out) <= cap:
                piece = f.read(min(CHUNK, cap + 1 - len(out)))
                if not piece:
                    break
                out += piece
    except OSError:
        raise RunFileError(404, "not found") from None
    if len(out) > cap:
        raise _too_big(cap)
    return bytes(out)


class Download:
    """An opened, checked file to send in chunks: `size` bytes, `head` = the first chunk, `rest()` yields the others."""

    def __init__(self, f, size: int, cap: int) -> None:
        self.f, self.size, self.cap = f, size, cap
        self.head = f.read(min(CHUNK, cap + 1))

    def rest(self):
        sent = len(self.head)
        try:
            while sent < self.size:
                piece = self.f.read(min(CHUNK, self.size - sent))
                if not piece:
                    break
                sent += len(piece)
                yield piece
        finally:
            self.close()

    def close(self) -> None:
        try:
            self.f.close()
        except OSError:
            pass


def open_download(path: Path, cap: int = MAX_DOWNLOAD, root=None, guard=None) -> Download:
    """Open and check a file (the same checks as `read`) and return it ready to be sent in chunks. The caller must finish `rest()`
    or call `close()`. The size sent is the size seen on the open handle, never more than the cap."""
    st0, expected = _open_checks(path, cap)
    f = None
    try:
        f = open(path, "rb")
        _check_same(f, st0, expected, root, guard)
        size = os.fstat(f.fileno()).st_size
        if size > cap:
            raise _too_big(cap)
        return Download(f, size, cap)
    except RunFileError:
        if f is not None:
            f.close()
        raise
    except OSError:
        if f is not None:
            f.close()
        raise RunFileError(404, "not found") from None


def inline_type(name: str, data: bytes) -> str:
    """The type to show in a tab, or "" (download only). Only a PDF or a picture whose first bytes agree with its name."""
    ext = Path(name).suffix.lower()
    want = INLINE_TYPES.get(ext, "")
    if not want:
        return ""
    if ext == ".pdf":
        return want if data[:5] == b"%PDF-" else ""
    return want if sniff_mime(data[:16]) == want else ""


def ascii_name(name: str) -> str:
    """A file name for the plain filename= field: letters, digits, dot, dash, underscore, space; everything else becomes _."""
    out = re.sub(r"[^A-Za-z0-9._ -]", "_", name)[:120].strip(" .")
    return out or "file"


# ---- live list while a run works (build 81, 1.18.0) --------------------------------------------------------------------------
LIVE_GAP = 2.0                                 # at most one update this often (seconds)
LIVE_TRACKED = 200                             # files followed; the most recently changed are kept
LIVE_EVENT_ROWS = 100                          # files named in one event (the count says how many there are)
LIVE_LINE_BYTES = 2 * 1024 * 1024              # line counts only up to this size
LIVE_LINE_BUDGET = 40                          # files read for a line count in one update
LIVE_RECENT_SECS = 300                         # "growth in the last 5 minutes"
# Build 86 (item 241 c): a database or another big binary output is data, not code. It is listed, but it stays out of the files figure and
# its growth (a scratch database of 1.6 GB made "+1.1 GB / 5 min" look like an alarm and told nothing about progress).
LIVE_DATA_EXTS = frozenset({".db", ".sqlite", ".sqlite3", ".db3", ".mdb", ".bin", ".dat", ".data", ".pkl", ".pickle", ".npy", ".npz", ".parquet",
                            ".feather", ".h5", ".hdf5", ".pt", ".pth", ".ckpt", ".safetensors", ".gguf", ".onnx", ".zip", ".tar", ".gz", ".7z",
                            ".iso", ".img", ".wal", ".journal", ".mmap", ".idx"})
LIVE_DATA_MIN_BYTES = 50 * 1024 * 1024         # any file this big counts as data, whatever its name
LIVE_BIG_BYTES = 1024 * 1024 * 1024            # one output file past this size gets a plain warning line


def is_data_file(rel: str, size: int) -> bool:
    return int(size) >= LIVE_DATA_MIN_BYTES or os.path.splitext(str(rel))[1].lower() in LIVE_DATA_EXTS


def count_lines(path: Path, size: int) -> int | None:
    """Lines in a text file up to LIVE_LINE_BYTES; None for a bigger file, a binary one (a NUL byte) or one that cannot be read."""
    if size > LIVE_LINE_BYTES:
        return None
    try:
        with open(path, "rb") as f:
            data = f.read(LIVE_LINE_BYTES + 1)
    except OSError:
        return None
    if len(data) > LIVE_LINE_BYTES or b"\0" in data[:8192]:
        return None
    if not data:
        return 0
    return data.count(b"\n") + (0 if data.endswith(b"\n") else 1)


class LiveFiles:
    """The files this run has made or changed so far, kept up to date while it works. Numbers and relative names only, never contents.

    `request(path, walk)` is told about a finished write tool (its path) or a finished shell command (`walk=True`). The work is done on
    a short-lived thread, never on the agent's: at most one update at a time and at most one every `gap` seconds (a request that comes
    sooner is folded into one update that runs when the gap is over). An update re-stats the files already followed and, after a
    shell command, does one bounded walk of the project folder (`snapshot`: the same skipped folders and limits as the end-of-run
    list) to find new or changed files. `publish(payload)` gets the result; `stop()` ends it (nothing is published afterwards)."""

    def __init__(self, root, before, started_ns: int, guard=None, publish=None, gap: float = LIVE_GAP, clock=time.time,
                 inline: bool = False) -> None:
        self.root = Path(root)
        self.start_map = dict(before[0]) if before and before[0] else {}
        self.floor = started_ns - SLACK_NS
        self.guard, self.publish, self.gap, self.clock, self.inline = guard, publish, gap, clock, inline
        self.known: dict[str, dict] = {}
        self.refused: set[str] = set()
        self.capped = False
        self.updates = 0                      # updates that ran (tests and the cost measurement read it)
        self._lines: dict[str, tuple] = {}    # rel -> (size, mtime_ns, lines)
        self._samples: list[tuple[float, int]] = []   # (time, bytes grown since the start) for "the last 5 minutes"
        self._mu = threading.Lock()
        self._pending: set[str] = set()
        self._walk = False
        self._busy = False
        self._timer: threading.Timer | None = None
        self._last = -1e9
        self._stopped = False

    # ---- asked by the runner ----
    def request(self, path: str = "", walk: bool = False) -> None:
        with self._mu:
            if self._stopped:
                return
            if path and len(self._pending) < 500:
                self._pending.add(str(path))
            if walk:
                self._walk = True
            if self._busy or self._timer is not None:
                return  # the running update (or the one already waiting for the gap to pass) picks this up
            wait = self.gap - (time.monotonic() - self._last)
            if wait > 0 and not self.inline:
                self._arm(wait)
                return
            self._busy = True
        self._launch()

    def stop(self) -> None:
        with self._mu:
            self._stopped = True
            t, self._timer = self._timer, None
        if t is not None:
            t.cancel()

    def _arm(self, wait: float) -> None:  # called with the lock held
        t = threading.Timer(max(0.05, wait), self._timed)
        t.daemon = True
        self._timer = t
        t.start()

    def _timed(self) -> None:
        with self._mu:
            self._timer = None
            if self._stopped or self._busy:
                return
            self._busy = True
        self._cycle()

    def _launch(self) -> None:
        if self.inline:
            self._cycle()
        else:
            threading.Thread(target=self._cycle, name="trigami-live-files", daemon=True).start()

    def _cycle(self) -> None:
        with self._mu:
            paths, walk = set(self._pending), self._walk
            self._pending.clear()
            self._walk = False
            self._last = time.monotonic()
        payload = None
        try:
            payload = self.update(paths, walk)
        except Exception:
            payload = None
        with self._mu:
            self._busy = False
            self._last = time.monotonic()  # review fix: the gap counts from the end of an update, so a slow walk is not repeated back to back
            again = (bool(self._pending) or self._walk) and not self._stopped and self._timer is None
            stopped = self._stopped
        if payload is not None and not stopped and self.publish is not None:
            try:
                self.publish(payload)
            except Exception:
                pass
        if again and not self.inline:
            with self._mu:
                if not self._stopped and self._timer is None and not self._busy:
                    self._arm(max(0.05, self.gap - (time.monotonic() - self._last)))

    # ---- one update (public so tests and the cost measurement can call it directly) ----
    def update(self, paths=(), walk: bool = False) -> dict:
        root = self.root
        want: set[str] = set(self.known)
        for w in paths or ():
            rel = _relative(root, w)
            if rel:
                want.add(rel)
        written = set(want)
        if walk:
            snap = snapshot(root)
            if snap is not None:
                for rel, (size, mtime_ns) in snap[0].items():
                    old = self.start_map.get(rel)
                    if (old is None or old != (size, mtime_ns)) and mtime_ns >= self.floor:
                        want.add(rel)
        budget = LIVE_LINE_BUDGET
        for rel in want:
            if rel in self.refused:
                continue
            if rel not in self.known:
                if any(p in SKIP_DIRS for p in rel.split("/")[:-1]) or resolve(root, rel, self.guard)[0] is None:
                    self.refused.add(rel)
                    continue
            path = root / rel
            st = _is_file(path)
            if st is None:
                self.known.pop(rel, None)  # gone or no longer a regular file
                continue
            old = self.start_map.get(rel)
            if rel not in written and rel not in self.known and old is not None and old == (st.st_size, st.st_mtime_ns):
                continue
            cached = self._lines.get(rel)
            if cached and cached[0] == st.st_size and cached[1] == st.st_mtime_ns:
                lines = cached[2]
            elif budget > 0 and st.st_size <= LIVE_LINE_BYTES:
                budget -= 1
                lines = count_lines(path, st.st_size)
                self._lines[rel] = (st.st_size, st.st_mtime_ns, lines)
            else:
                lines = cached[2] if cached else None
            self.known[rel] = {"path": rel, "size": int(st.st_size), "lines": lines, "grew": int(st.st_size) - (old[0] if old else 0),
                               "changed": int(st.st_mtime), "mtime": st.st_mtime}
        if len(self.known) > LIVE_TRACKED:
            keep = sorted(self.known.values(), key=lambda r: (-r["mtime"], r["path"]))[:LIVE_TRACKED]
            self.known = {r["path"]: r for r in keep}
            self.capped = True
        for rel in [k for k in self._lines if k not in self.known]:
            del self._lines[rel]
        rows = sorted(self.known.values(), key=lambda r: (-r["mtime"], r["path"]))
        now = self.clock()
        for r in rows:
            r["data"] = is_data_file(r["path"], r["size"])
        code = [r for r in rows if not r["data"]]
        grew_total = sum(r["grew"] for r in code)
        self._samples.append((now, grew_total))
        cutoff = now - LIVE_RECENT_SECS
        while len(self._samples) > 2 and self._samples[1][0] <= cutoff:
            self._samples.pop(0)
        base = self._samples[0][1] if self._samples[0][0] <= cutoff else 0
        self.updates += 1
        big = [{"path": r["path"], "size": r["size"]} for r in rows if r["size"] >= LIVE_BIG_BYTES][:3]
        return {"count": len(code), "bytes": sum(r["size"] for r in code), "grew_bytes": grew_total,
                "data_count": len(rows) - len(code), "data_bytes": sum(r["size"] for r in rows if r["data"]), "big": big,
                "recent_bytes": max(0, grew_total - base), "last_change": rows[0]["changed"] if rows else 0, "now": int(now),
                "items": [{k: r[k] for k in ("path", "size", "lines", "grew", "changed", "data")} for r in rows[:LIVE_EVENT_ROWS]],
                "capped": bool(self.capped or len(rows) > LIVE_EVENT_ROWS)}


# Tools that name a file they changed, and tools that may change files without saying which (a shell command runs anything).
_LIVE_WRITE_WORDS = ("write", "edit", "patch", "append", "create", "save", "replace", "move", "rename", "delete", "remove")
_LIVE_RUN_TOOLS = frozenset({"shell", "run", "run_command", "run_python", "bash", "powershell", "exec", "execute"})
_LIVE_SKIP_STATUS = frozenset({"invalid", "denied", "declined", "blocked"})


def live_request_for(tool: str, args: object, status: str) -> tuple[str, bool] | None:
    """(path, walk) for a finished tool call that may have changed files, or None. Names are matched loosely on purpose: a tool this
    does not know simply never shows up in the live list, and the list at the end of the run still has everything."""
    name = str(tool or "").lower()
    if str(status or "") in _LIVE_SKIP_STATUS or name.startswith("remote_"):
        return None
    if name in _LIVE_RUN_TOOLS:
        return "", True
    if any(w in name for w in _LIVE_WRITE_WORDS):
        path = ""
        if isinstance(args, dict):
            for key in ("path", "file_path"):
                v = args.get(key)
                if isinstance(v, str) and v:
                    path = v
                    break
        return (path, False) if path else ("", True)
    return None
