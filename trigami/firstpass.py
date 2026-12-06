"""Build 99: a copy of the project as it stood when the run's own check first passed, saved to `.trigami/first_pass.zip`.

It exists so a later look can tell what the work after the first pass bought (the audit keeps sizes, never file text). It only
READS the project; the one file it writes lives in Trigami's own `.trigami` folder. It never raises."""
from __future__ import annotations

import os
import threading
import time
import zipfile
from pathlib import Path
from typing import Callable

SKIP_DIRS = frozenset({".git", ".trigami", ".scratch", "node_modules", "build", "dist", "bin", "obj", ".gradle", "target"})
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_TOTAL_BYTES = 50 * 1024 * 1024
ZIP_NAME = "first_pass.zip"


def write_zip(root: Path | str, dest: Path | str, *, max_file: int = MAX_FILE_BYTES, max_total: int = MAX_TOTAL_BYTES) -> tuple[int, int, int]:
    """Zip the project files under `root` to `dest` (through a .tmp file, then a rename). Returns (files, bytes, skipped_errors).
    Skipped: the folders in SKIP_DIRS at any depth, links and junctions, files over `max_file`; adding stops when the next file
    would take the uncompressed total over `max_total`. Walks in sorted order so the result is the same every time."""
    root, dest = Path(root), Path(dest)
    tmp = dest.with_name(dest.name + ".tmp")
    dest.parent.mkdir(parents=True, exist_ok=True)
    count = size = errors = 0
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            stop = False
            for cur, dirs, files in os.walk(root):
                dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not _is_link(os.path.join(cur, d)))
                for name in sorted(files):
                    p = os.path.join(cur, name)
                    try:
                        if _is_link(p):
                            continue
                        n = os.path.getsize(p)
                        if n > max_file:
                            continue
                        if size + n > max_total:
                            stop = True
                            break
                        zf.write(p, os.path.relpath(p, root).replace("\\", "/"))
                        count += 1
                        size += n
                    except OSError:
                        errors += 1  # a locked or vanished file: leave it out, keep going
                if stop:
                    break
        os.replace(tmp, dest)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return count, size, errors


def _is_link(path: str) -> bool:
    try:
        if os.path.islink(path):
            return True
        isj = getattr(os.path, "isjunction", None)
        return bool(isj and isj(path))
    except OSError:
        return False


def snapshot(root: Path | str, cmd: str, step: int, audit: Callable[..., object] | None, *, wait: float = 2.0) -> threading.Thread | None:
    """Start the snapshot in a daemon thread (the run never waits for it) and write one `first_pass_snapshot` audit row when it
    ends, with an `error` field when it failed. Never raises. The caller waits at most `wait` seconds (so a normal project is copied as it stood
    before the next step; a large one carries on in the background)."""
    def work() -> None:
        t0 = time.monotonic()
        fields: dict = {"command": str(cmd)[:300], "step": int(step), "files": 0, "bytes": 0}
        try:
            n, b, errs = write_zip(root, Path(root) / ".trigami" / ZIP_NAME)
            fields.update(files=n, bytes=b, skipped_errors=errs, decision="saved")
        except Exception as e:  # never fail the run
            fields.update(decision="error", error=f"{type(e).__name__}: {e}"[:200])
        fields["seconds"] = round(time.monotonic() - t0, 2)
        try:
            if audit is not None:
                audit("first_pass_snapshot", **fields)
        except Exception:
            pass

    try:
        th = threading.Thread(target=work, name="first-pass-snapshot", daemon=True)
        th.start()
        th.join(timeout=max(0.0, wait))
        return th
    except Exception:
        return None
