"""Pictures the user gives Trigami (build 46): pasted, dropped, attached, clipped or taken with the camera.

They are saved inside the project, in `.trigami/attachments/`, under a name the server makes (time plus a hash),
never one the page or a model chooses. The type is judged by the first bytes (png, jpeg, gif, webp; SVG and anything
else is refused) and the size is capped. `resolve` is the one way a path becomes a file again: it accepts only a
picture directly inside `.trigami/attachments` or `.trigami/pages`, with no `..`, no drive, no link on the way.
The `look` tool, the run start and `GET /api/project-file` all go through it.
"""

from __future__ import annotations

import hashlib
import os
import re
import time
from pathlib import Path

from .modelbroker import MAX_IMAGE_BYTES, sniff_mime

FOLDER = ".trigami/attachments"
PAGES = ".trigami/pages"
FOLDERS = (FOLDER, PAGES)
EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}
TYPES = {v: k for k, v in EXT.items()} | {".jpeg": "image/jpeg"}
SOURCES = ("paste", "drop", "attach", "clip", "camera", "phone", "")
MAX_PER_RUN = 6
TOTAL_CAP = 200 * 1024 * 1024  # build 51: all the pictures in .trigami/attachments together; the oldest go first
RECENT_SECONDS = 6 * 3600  # ... except pictures newer than this (a running or resumed task may still use them)
_NAME = re.compile(r"[A-Za-z0-9_.-]{1,80}")


class AttachmentError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def save(workspace: Path, data: bytes, source: str = "") -> dict:
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise AttachmentError(400, "the picture is empty")
    if len(data) > MAX_IMAGE_BYTES:
        raise AttachmentError(413, "that picture is larger than 12 MB. Shrink it and try again.")
    mime = sniff_mime(bytes(data[:16]))
    if not mime:
        raise AttachmentError(400, "Trigami can use png, jpeg, gif and webp pictures only.")
    folder = Path(workspace).joinpath(*FOLDER.split("/"))
    try:
        folder.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(data).hexdigest()[:8]
        name = f"{time.strftime('%Y%m%d-%H%M%S')}-{digest}{EXT[mime]}"
        target = folder / name
        if not target.exists():
            tmp = folder / f".{name}.tmp-{os.getpid()}"
            tmp.write_bytes(bytes(data))
            os.replace(tmp, target)
    except OSError:
        raise AttachmentError(500, "the picture could not be saved in the project folder") from None
    prune(folder, keep=name)
    rel = f"{FOLDER}/{name}"
    return {"path": rel, "url": f"/api/project-file?path={rel}", "bytes": len(data), "mime": mime}


def prune(folder: Path, keep: str = "", cap: int | None = None, recent_s: float | None = None, now: float | None = None) -> int:
    """Build 51: `.trigami/attachments` may not grow without end. When the pictures in it add up to more than TOTAL_CAP bytes,
    the oldest are deleted first until they fit. The picture just saved (`keep`) and any picture from the last RECENT_SECONDS
    stay, so a task that is running or about to resume never loses its own pictures. Only files this module makes (its own
    name pattern) are touched. Returns how many files were removed."""
    cap = TOTAL_CAP if cap is None else cap
    recent_s = RECENT_SECONDS if recent_s is None else recent_s
    now = time.time() if now is None else now
    rows = []
    try:
        for p in Path(folder).iterdir():
            if p.is_file() and not p.is_symlink() and _NAME.fullmatch(p.name) and p.suffix.lower() in TYPES:
                st = p.stat()
                rows.append((st.st_mtime, st.st_size, p))
    except OSError:
        return 0
    total = sum(r[1] for r in rows)
    removed = 0
    for mtime, size, p in sorted(rows, key=lambda r: r[0]):
        if total <= cap:
            break
        if p.name == keep or now - mtime < recent_s:
            continue
        try:
            p.unlink()
        except OSError:
            continue
        total -= size
        removed += 1
    return removed


def resolve(workspace: Path, rel: object) -> Path | None:
    """The file for a project-relative picture path, or None. Judged by where it really leads."""
    if not isinstance(rel, str) or not rel or len(rel) > 300 or "\x00" in rel:
        return None
    r = rel.replace("\\", "/")
    parts = r.split("/")
    if r.startswith("/") or ":" in r or any(p in ("", ".", "..") for p in parts):
        return None
    if "/".join(parts[:-1]) not in FOLDERS or Path(parts[-1]).suffix.lower() not in TYPES or not _NAME.fullmatch(parts[-1]):
        return None
    try:
        target = Path(workspace).resolve().joinpath(*parts)
        if os.path.normcase(str(target.resolve())) != os.path.normcase(str(target)) or not target.is_file():
            return None
        if target.stat().st_size > MAX_IMAGE_BYTES:
            return None
        return target
    except OSError:
        return None


def read(workspace: Path, rel: object) -> bytes | None:
    p = resolve(workspace, rel)
    if p is None:
        return None
    try:
        data = p.read_bytes()
    except OSError:
        return None
    return data if sniff_mime(data[:16]) else None


_PATH_WORD = re.compile(r'''(?:"([^"\r\n]+\.(?:png|jpe?g|gif|webp))"|'([^'\r\n]+\.(?:png|jpe?g|gif|webp))'|((?:[A-Za-z]:)?[^\s"'<>|*?]+\.(?:png|jpe?g|gif|webp)))(?=[\s,.;:!?)]*(?:\s|$))''', re.I)


def from_text(workspace: Path, text: str) -> list[str]:
    """The terminal view (build 46): a file path to a picture typed in the message is saved into the project as an
    attachment. Only a path that exists, is a real picture (first bytes) and is within the size cap is taken; the
    user typed it, so reading it is their own act. Returns the project-relative paths (at most MAX_PER_RUN)."""
    out: list[str] = []
    for m in _PATH_WORD.finditer(text or ""):
        raw = next(g for g in m.groups() if g)
        try:
            if raw.lstrip().startswith(("\\\\", "//")):
                continue  # a network (UNC) path would make this computer connect to that host: never from message text
            p = Path(os.path.expandvars(os.path.expanduser(raw)))
            if not p.is_file() or p.stat().st_size > MAX_IMAGE_BYTES:
                continue
            data = p.read_bytes()
            if not sniff_mime(data[:16]):
                continue
            rel = save(workspace, data, "attach")["path"]
        except (OSError, AttachmentError):
            continue
        if rel not in out:
            out.append(rel)
        if len(out) >= MAX_PER_RUN:
            break
    return out


def clean_paths(workspace: Path, raw: object) -> list[str]:
    """The attachment paths of a run request, each checked; raises AttachmentError for a bad one."""
    if raw in (None, []):
        return []
    if not isinstance(raw, list) or len(raw) > MAX_PER_RUN:
        raise AttachmentError(400, f"attachments must be a list of up to {MAX_PER_RUN} picture paths")
    out = []
    for p in raw:
        if resolve(workspace, p) is None:
            raise AttachmentError(400, "one of the pictures is missing. Attach it again.")
        out.append(p.replace("\\", "/"))
    return out
