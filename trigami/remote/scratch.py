"""Scratch files Trigami left on a network machine (build 61, item 7e).

What is tracked, and why only that: a file is recorded ONLY when Trigami itself created it through `remote_write_file` and the
file did not exist before that write (the manager asks the machine first and records nothing when it cannot tell). A file the
user already had, even one the model then overwrote, is never recorded, so it can never be offered for removal. `remote_edit_file`
never adds the file it changes; it only updates the entry of one that still held exactly what Trigami had written. The one file it adds is
its own `.trigami-edit-<random>.tmp`, when that may have been left behind; that one is known by its name and removed whatever it holds.

Background-job output files live in Trigami's own folder (`trigami-jobs` under the machine's temp folder) and are recorded by job id.

Build 62: a file a command made is also recorded when the tool call named it in `creates`, the machine said it did not exist
before the command, and it is a plain file Trigami could hash afterwards (so removal can prove it is unchanged). Every
recorded file carries a SHA-256 of its content; removal refuses a file whose content differs, and an entry with no saved hash.

What is NOT tracked: any other file or folder a command made (a backup folder, an output file nobody named), and anything a
command moved or renamed. Trigami cannot prove those are its own, so the summary says to look for them and never removes them.

Removal (see `RemoteManager.scratch_remove`) is only ever started by the user's own click on this computer, never by a model
tool. It removes one recorded file at a time through sftp (`rm`, which refuses a folder), re-checking the machine's folders and
read-write setting at that moment, or the job files of one job id through a fixed script."""

from __future__ import annotations

import json
import secrets
import threading
import time
from pathlib import Path

from ..fsutil import write_atomic
from .store import remote_dir

MAX_ITEMS_PER_HOST = 200
KIND_FILE = "file"
KIND_JOB = "job"


def _human(n: int) -> str:
    if n < 1024:
        return f"{n} bytes"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / 1048576:.1f} MB"


class ScratchLog:
    """host name -> {item id -> {id, kind, path, size, when}}. Kept in remote/scratch.json so it survives a restart."""

    def __init__(self, home: Path):
        self.path = remote_dir(home) / "scratch.json"
        self._lock = threading.Lock()
        self._items: dict[str, dict[str, dict]] = {}
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        for name, items in data.items():
            if not isinstance(name, str) or not isinstance(items, list):
                continue
            for it in items:
                if (isinstance(it, dict) and it.get("kind") in (KIND_FILE, KIND_JOB) and isinstance(it.get("id"), str)
                        and isinstance(it.get("path"), str) and isinstance(it.get("when"), int) and isinstance(it.get("size"), int)):
                    self._items.setdefault(name, {})[it["id"]] = {**{k: it[k] for k in ("id", "kind", "path", "size", "when")}, "fp": str(it.get("fp", "")), "addr": str(it.get("addr", "")), "sha": str(it.get("sha", ""))}

    def _save(self) -> None:
        try:
            write_atomic(self.path, json.dumps({n: list(v.values()) for n, v in self._items.items() if v}), mode=None, newline=None)
        except OSError:
            pass  # the list is a convenience; losing it only means nothing is offered for removal

    def add(self, host: str, kind: str, path: str, size: int = 0, fp: str = "", addr: str = "", sha: str = "") -> None:
        """Record a file (or a job's files) Trigami created. The same path again refreshes the entry instead of adding one.
        `sha` is the SHA-256 of the file's content as Trigami left it (build 62): removal refuses a file whose content is different."""
        with self._lock:
            mine = self._items.setdefault(host, {})
            for it in mine.values():
                if it["kind"] == kind and it["path"] == path:
                    if it["fp"] != fp or it["addr"] != addr:  # build 61 (review M2): another machine now has this name: the old entry is void
                        mine.pop(it["id"], None)
                        continue_add = True
                        break
                    it["size"], it["when"], it["sha"] = int(size), int(time.time()), sha
                    continue_add = False
                    break
            else:
                continue_add = True
            if continue_add:
                if len(mine) >= MAX_ITEMS_PER_HOST:
                    oldest = min(mine.values(), key=lambda i: i["when"])
                    mine.pop(oldest["id"], None)
                iid = secrets.token_hex(4)
                mine[iid] = {"id": iid, "kind": kind, "path": path, "size": int(size), "when": int(time.time()), "fp": fp, "addr": addr, "sha": sha}
            self._save()

    def get(self, host: str, iid: str) -> dict | None:
        with self._lock:
            it = self._items.get(host, {}).get(iid)
            return dict(it) if it else None

    def has(self, host: str, kind: str, path: str, fp: str = "", addr: str = "") -> bool:
        """True only for an entry made on the same machine (fingerprint and address), so a name that now points at
        another machine never turns that machine's own file into scratch (build 61, review M2)."""
        with self._lock:
            return any(i["kind"] == kind and i["path"] == path and i["fp"] == fp and i["addr"] == addr
                       for i in self._items.get(host, {}).values())

    def drop(self, host: str, iid: str) -> None:
        with self._lock:
            self._items.get(host, {}).pop(iid, None)
            self._save()

    def list(self, host: str | None = None, since: int = 0) -> dict[str, list[dict]]:
        with self._lock:
            return {n: sorted((dict(i) for i in v.values() if i["when"] >= since), key=lambda i: i["when"])
                    for n, v in self._items.items() if (host is None or n == host) and any(i["when"] >= since for i in v.values())}

    def forget_host(self, host: str) -> None:
        with self._lock:
            self._items.pop(host, None)
            self._save()


def describe(item: dict) -> str:
    if item["kind"] == KIND_JOB:
        return f"output of background job {item['path']}"
    return f"{item['path']} ({_human(item['size'])})"


def summary(items: dict[str, list[dict]]) -> str:
    """Words for the end-of-run card: what Trigami left on each machine, and how to remove it ("" when nothing)."""
    lines = []
    for name, its in sorted(items.items()):
        if its:
            lines.append(f"On {name}: " + "; ".join(describe(i) for i in its[:8]) + (f"; and {len(its) - 8} more" if len(its) > 8 else ""))
    if not lines:
        return ""
    return ("Files Trigami wrote on other machines and left there. " + " ".join(lines)
            + " You can remove them on the Machines screen (it asks you first). Other files or folders that a command made "
              "(ones it was not told to list) are not shown here; check for those yourself.")
