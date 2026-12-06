"""The worker's own switches, in `worker.json` in the config home (inside the hard-deny set, so
no agent tool can read or change it). These decide WHETHER and for WHOM the worker server runs.
They never relax a safety setting: safety comes only from the policy files, exactly as for a task
started in the app.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

WORKER_FILE = "worker.json"
APPROVAL_MODES = ("deny", "stop")
DEFAULT_CALLERS = ("claude-code", "claude-desktop", "codex")
_CALLER = re.compile(r"[a-z0-9][a-z0-9._-]{0,39}")
MAX_CALLERS = 20


class WorkerSettingsError(ValueError):
    pass


@dataclass(frozen=True)
class WorkerSettings:
    enabled: bool = False  # off until the user turns it on
    callers: tuple[str, ...] = DEFAULT_CALLERS  # labels from `--caller`; "*" serves any label
    approval: str = "deny"  # deny: refuse the step and report it; stop: also end the task at the first one
    allow_cloud_models: bool = False  # false: only models on this computer or network (or paired)
    refuse_when_app_open: bool = False  # true: answer "busy" while the Trigami window is open
    max_steps_cap: int = 150  # the most steps a caller can ask for
    max_minutes: int = 30  # wall-clock limit for one task
    allow_braveheart: bool = False  # false: refuse tasks while Braveheart is on in the owner's config.toml
    allow_browse: bool = False  # false: the browse tool (a real browser reading the web) is off for worker tasks
    browse_extension: bool = False  # build 51: a worker task may browse through a connected Trigami browser extension (needs allow_browse)
    browse_extension_sites: tuple[str, ...] = ()  # build 51: the sites such a task may use (a host, or *.domain). Empty = none: it fails closed
    default_project: str = ""  # a project id or name; empty means the app's active project
    default_model: str = ""  # empty means the model the app last used
    models_path: str = ""  # the registry file; empty means TRIGAMI_MODELS, then the config home or the install folder
    projects: tuple[str, ...] = ()  # project ids the worker may use; empty means every project

    def to_dict(self) -> dict:
        return {
            "enabled": self.enabled, "callers": list(self.callers), "approval": self.approval,
            "allow_cloud_models": self.allow_cloud_models, "refuse_when_app_open": self.refuse_when_app_open,
            "max_steps_cap": self.max_steps_cap, "max_minutes": self.max_minutes,
            "allow_braveheart": self.allow_braveheart, "allow_browse": self.allow_browse, "browse_extension": self.browse_extension,
            "browse_extension_sites": list(self.browse_extension_sites),
            "default_project": self.default_project,
            "default_model": self.default_model, "models_path": self.models_path, "projects": list(self.projects),
        }

    def serves(self, caller: str) -> bool:
        return "*" in self.callers or caller in self.callers


def _flag(data: dict, key: str, default: bool) -> bool:
    v = data.get(key, default)
    if not isinstance(v, bool):
        raise WorkerSettingsError(f"{key} must be true or false")
    return v


_SITE = re.compile(r"(\*\.)?[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")


def _sites(data: dict) -> tuple[str, ...]:
    raw = data.get("browse_extension_sites", [])
    if not isinstance(raw, list) or len(raw) > 50 or any(not isinstance(x, str) or len(x) > 253 or not _SITE.fullmatch(x.strip().lower()) for x in raw):
        raise WorkerSettingsError("browse_extension_sites must be a short list of sites like news.example.com or *.example.com")
    return tuple(dict.fromkeys(x.strip().lower() for x in raw))


def _text(data: dict, key: str, limit: int = 500) -> str:
    v = data.get(key, "")
    if not isinstance(v, str) or len(v) > limit:
        raise WorkerSettingsError(f"{key} must be text of at most {limit} characters")
    return v.strip()


def parse(data: object) -> WorkerSettings:
    """Strict: unknown keys and wrong types are errors (a damaged file is reported, never guessed)."""
    if not isinstance(data, dict):
        raise WorkerSettingsError("worker settings must be an object")
    extra = set(data) - set(WorkerSettings().to_dict())
    if extra:
        raise WorkerSettingsError(f"unknown keys {sorted(extra)}")
    callers_raw = data.get("callers", list(DEFAULT_CALLERS))
    if not isinstance(callers_raw, list) or len(callers_raw) > MAX_CALLERS or any(
            not isinstance(c, str) or not (c == "*" or _CALLER.fullmatch(c)) for c in callers_raw):
        raise WorkerSettingsError("callers must be a short list of names (lowercase letters, digits, dashes), or \"*\"")
    projects_raw = data.get("projects", [])
    if not isinstance(projects_raw, list) or len(projects_raw) > 100 or any(not isinstance(p, str) for p in projects_raw):
        raise WorkerSettingsError("projects must be a list of project ids")
    approval = data.get("approval", "deny")
    if approval not in APPROVAL_MODES:
        raise WorkerSettingsError(f"approval must be one of {list(APPROVAL_MODES)}")
    cap = data.get("max_steps_cap", 150)
    if isinstance(cap, bool) or not isinstance(cap, int) or not 1 <= cap <= 500:
        raise WorkerSettingsError("max_steps_cap must be a whole number from 1 to 500")
    minutes = data.get("max_minutes", 30)
    if isinstance(minutes, bool) or not isinstance(minutes, int) or not 1 <= minutes <= 240:
        raise WorkerSettingsError("max_minutes must be a whole number from 1 to 240")
    return WorkerSettings(
        enabled=_flag(data, "enabled", False), callers=tuple(dict.fromkeys(callers_raw)), approval=approval,
        allow_cloud_models=_flag(data, "allow_cloud_models", False),
        refuse_when_app_open=_flag(data, "refuse_when_app_open", False), max_steps_cap=cap, max_minutes=minutes,
        allow_braveheart=_flag(data, "allow_braveheart", False), allow_browse=_flag(data, "allow_browse", False),
        browse_extension=_flag(data, "browse_extension", False), browse_extension_sites=_sites(data),
        default_project=_text(data, "default_project"), default_model=_text(data, "default_model"),
        models_path=_text(data, "models_path", 1000), projects=tuple(dict.fromkeys(projects_raw)),
    )


def settings_path(home: Path) -> Path:
    return Path(home) / WORKER_FILE


def load(home: Path) -> WorkerSettings:
    """The saved settings. A missing file is the safe default (off). A damaged file raises, and the
    server then refuses to serve rather than guess."""
    path = settings_path(home)
    if not path.is_file():
        return WorkerSettings()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise WorkerSettingsError(f"cannot read {WORKER_FILE}") from exc
    return parse(data)


def save(home: Path, settings: WorkerSettings) -> None:
    path = settings_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".worker-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(settings.to_dict(), indent=2) + "\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def update(home: Path, patch: dict) -> WorkerSettings:
    new = parse({**load(home).to_dict(), **patch})
    save(home, new)
    return new
