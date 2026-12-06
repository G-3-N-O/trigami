"""The optional full log (build 54): what the model asked and searched, kept in full so the person can read it afterward.

Off by default (Settings > Advanced > "Keep full logs"). The normal audit log keeps only sizes for these things. With the setting on,
this file (`full-log.jsonl` in the config home, next to the audit log, owner-only, outside every project) also keeps:

  * the full text of each question Trigami sends to the fallback model, and the full answer;
  * for a step hand-off, the last message it sent (the instruction), the model's reply and the tool calls in it, not the whole chat;
  * every web_search query with the result titles and addresses, and every fetch_url address.

It can contain code and file contents, because a question or a step may quote them. Text goes through the same secret filters as the
audit log (keys, tokens, passwords, address user info are replaced with [redacted]); nothing is sent anywhere. The window shows it in
Settings > Advanced > Full log and can empty it. The file is capped; the oldest part is dropped when it grows past MAX_BYTES.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

from .redact import scrub as redact  # build 69: the shared scrubber (the audit filters plus live secrets)

FILE_NAME = "full-log.jsonl"
MAX_FIELD = 20000  # characters kept per text field
MAX_BYTES = 6_000_000
KINDS = ("fallback_question", "fallback_step", "web_search", "fetch_url")


def log_path(home) -> Path:
    return Path(home) / FILE_NAME


def enabled_in(home) -> bool:
    """The saved setting, read each time so a change applies at once."""
    try:
        from .ui.store import GuiConfig
        return GuiConfig(home).advanced().get("full_logs") is True
    except Exception:
        return False


def _clean(value, limit: int = MAX_FIELD):
    if isinstance(value, str):
        total = len(value)
        # cut before scrubbing (a long text made the scrubber slow); the extra room keeps a secret that straddles the limit whole
        text = redact(value[:limit + 4096])
        if total > limit + 4096:
            return text[:limit] + f"...[{total - limit} more characters]"
        return text if len(text) <= limit else text[:limit] + f"...[{len(text) - limit} more characters]"
    if isinstance(value, (list, tuple)):
        return [_clean(v, 500) for v in list(value)[:40]]
    if isinstance(value, dict):
        return {str(k)[:40]: _clean(v, 2000) for k, v in list(value.items())[:20]}
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:200]


class FullLog:
    def __init__(self, home, context: dict | None = None, enabled=None):
        self.home = Path(home)
        self.context = dict(context or {})
        self._enabled = enabled or (lambda: enabled_in(self.home))
        self._lock = threading.Lock()

    def on(self) -> bool:
        try:
            return bool(self._enabled())
        except Exception:
            return False

    def record(self, kind: str, **fields) -> bool:
        """Append one row when the setting is on. Never raises; a log problem never stops a run."""
        if not self.on():
            return False
        entry = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "kind": str(kind)[:40],
                 **{k: _clean(v) for k, v in fields.items()}, **{k: _clean(v, 300) for k, v in self.context.items()}}
        try:
            line = json.dumps(entry, ensure_ascii=True)
            path = log_path(self.home)
            with self._lock:
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.exists() and path.stat().st_size > MAX_BYTES:
                    data = path.read_bytes()[MAX_BYTES // 2:]
                    data = data[data.find(b"\n") + 1:]  # keep whole lines
                    path.write_bytes(data)
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)  # owner only where the system honors modes
                with os.fdopen(fd, "a", encoding="utf-8", newline="") as fh:
                    fh.write(line + "\n")
            return True
        except (OSError, TypeError, ValueError):
            return False


def read(home, limit: int = 200) -> list[dict]:
    """The newest `limit` rows, newest first."""
    path = log_path(home)
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    rows: list[dict] = []
    for ln in lines[-max(1, min(int(limit), 1000)):]:
        try:
            row = json.loads(ln)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    rows.reverse()
    return rows


def clear(home) -> None:
    try:
        log_path(home).unlink()
    except FileNotFoundError:
        pass
