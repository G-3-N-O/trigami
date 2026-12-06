"""Startup integrity check for the harness's own program files.

On start the package files are hashed and compared with a manifest kept in the
protected config home (`integrity.json`). The manifest is keyed to the build identity
(version plus build number from `brand.py`): it is created on the first run and written
again, silently, when the identity differs (the program's own installer put a new build
there; an audit line "program updated to build N" records it). Only a difference within
the SAME build (a file changed, added or removed) returns a warning for the CLI, GUI and
TUI to show. The harness still runs.

This is tamper evidence, not prevention: something that can write the package
folder and the config home can also rewrite the manifest. It catches the common
case, a shell command or a stray install that changed the code while the config
home stayed out of reach (the config home is hard-denied to every tool).

`__pycache__` folders are not hashed: Python rewrites them on its own, so they
would warn after every edit or interpreter change. A planted compiled file there
is not covered; a `.pyc` beside the sources (outside `__pycache__`) is.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from . import __version__, brand
from .fsutil import read_json, write_atomic

MANIFEST_NAME = "integrity.json"
SCHEMA = 1
SHOW_NAMES = 5


def package_dir() -> Path:
    return Path(__file__).resolve().parent


def hash_package(pkg: Path) -> dict[str, str]:
    """Relative POSIX path -> sha256 of every file under `pkg`, skipping __pycache__."""
    out: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(pkg):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for name in filenames:
            full = Path(dirpath) / name
            try:
                digest = hashlib.sha256(full.read_bytes()).hexdigest()
            except OSError:
                digest = "unreadable"
            out[full.relative_to(pkg).as_posix()] = digest
    return out


def manifest_path(home: Path | str) -> Path:
    return Path(home) / MANIFEST_NAME


def _load(path: Path) -> dict | None:
    data = read_json(path)
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("files"), dict):
        return None
    return data


def _save(path: Path, version: str, files: dict[str, str], build: str = "") -> bool:
    try:
        write_atomic(path, json.dumps({"schema": SCHEMA, "version": version, "build": build, "files": files}, indent=0, sort_keys=True),
                     mode=None, newline=None)
        return True
    except OSError:
        return False


def _names(items: list[str]) -> str:
    shown = ", ".join(items[:SHOW_NAMES])
    return shown + (f", and {len(items) - SHOW_NAMES} more" if len(items) > SHOW_NAMES else "")


def _audit_update(home: Path | str, old: str, version: str, build: str) -> None:
    try:
        from .audit import AuditLog
        from .config import audit_log_path
        AuditLog(audit_log_path(Path(home))).record(
            "program_update", {"from": old, "version": version, "build": build}, verdict="allow",
            auto_allowed=True, reason=f"program updated to build {build} (version {version})")
    except Exception:  # the record is a courtesy; it never blocks the start
        pass


def check(home: Path | str, pkg: Path | None = None, version: str | None = None,
          build: str | None = None) -> list[str]:
    """Warning lines when the program files differ from the recorded manifest, else [].

    The manifest is keyed to the build identity (version and build number). When it is missing,
    unreadable, from another schema or from a different build, it is written again and nothing is
    reported (a new build is the program's own installer at work); a different build that replaced
    an earlier one is noted in the audit log. Never raises and never stops the harness from running."""
    try:
        pkg = pkg or package_dir()
        version = version or __version__
        build = str(build if build is not None else brand.BUILD)
        path = manifest_path(home)
        current = hash_package(pkg)
        recorded = _load(path)
        if recorded is None or recorded.get("version") != version or str(recorded.get("build", "")) != build:
            _save(path, version, current, build)
            if recorded is not None:
                _audit_update(home, f"{recorded.get('version')} build {recorded.get('build') or '?'}", version, build)
            return []
        old = recorded["files"]
        changed = sorted(n for n in current if n in old and old[n] != current[n])
        added = sorted(n for n in current if n not in old)
        removed = sorted(n for n in old if n not in current)
        if not (changed or added or removed):
            return []
        parts = []
        if changed:
            parts.append(f"changed: {_names(changed)}")
        if added:
            parts.append(f"added: {_names(added)}")
        if removed:
            parts.append(f"removed: {_names(removed)}")
        return [
            "The program files changed since they were last recorded (" + "; ".join(parts) + "). "
            f"They changed within build {build} of this program, which an update would not do. "
            "If you did not make these changes, stop and check this machine. "
            f"To accept your own edits, delete {path} and start again."
        ]
    except Exception:  # a failed check must never stop the harness
        return []
