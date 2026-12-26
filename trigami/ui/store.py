"""Files the GUI reads and writes: gui.json (UI preferences), the model registry, policy
files, the audit tail and the folder explorer. Every write is validated first and replaced
atomically (temp file in the same folder, then os.replace)."""

from __future__ import annotations

import json
import os
import re
import string
import sys
import threading
from pathlib import Path

from ..cli import clean, workspace_problem
from ..fsutil import write_atomic
from ..config import (
    ConfigError, Settings, check_config_outside_roots, load_settings, project_key, project_policy_path,
    save_settings, toml_text,
)
from ..growth import DEFAULT_MODE as GROW_DEFAULT, MODES as GROW_MODES, SETTING_KEY as GROW_KEY, clean_mode as clean_grow_mode
from ..guard import HardDeny, RootSet, _norm
from ..reasoning import LEVELS as REASONING_LEVELS, MODES as REASONING_MODES
from ..registry import RegistryError, find_registry_path, load_registry

MAX_BODY = 1_000_000
GUI_FILE = "gui.json"

UI_DEFAULTS = {"theme": "dark", "text_size": 1.0, "advanced": False, "tour_done": False, "local_previews": False}
UPDATE_CHECK_KEY = "update_check"  # build 83: "Check for updates", a TOP-LEVEL key of gui.json (not inside "advanced": see the build 79 note in GuiConfig.update)
LEVELS_KEY = "reasoning_levels"  # build 121: {model name: level}, shown inside "advanced" but kept as a top-level key like GROW_KEY
MAX_LEVELS = 500
FRESH_KEY = "fresh_eyes"  # build 121: the second look at finished work with a clean context, a top-level key too
FRESH_DEFAULT = True  # for a person who never chose (nothing, or not true or false, in gui.json); off in 2.2.0
TOP_KEYS = (GROW_KEY, LEVELS_KEY, FRESH_KEY)  # shown inside "advanced", saved beside it
OLD_DEFAULT_MAX_STEPS = 40  # build 75: the default before 1.15.1
ADVANCED_DEFAULTS = {"max_steps": 150, "compact_at": None, "confirm_timeout_s": 600.0, "probe_recall": False,
                     "install_scope": "user",  # build 38a: "user" (Just me, default) or "machine" (Everyone on this PC; Windows asks for approval)
                     "full_logs": False,  # build 54: keep the full text of fallback questions, searches and fetches (off by default)
                     "reasoning_level": None,  # None: Medium for models that support it
                     # The job planner (build 27, 31): job_planner says who plans (local = the job's own model, signin =
                     # the claude-code sign-in entry, api = planner_model with planner_model_id; default local). The
                     # other two matter only for api. A file with planner_model but no job_planner means local.
                     "job_planner": "local", "planner_model": "claude-api", "planner_model_id": "claude-haiku-5-5"}


class ApiError(Exception):
    """An error the client should see: a status code and a short message."""

    def __init__(self, status: int, message: str, goto: str | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        # Build 67 (UI review 7): an optional Settings tab id the page turns into a button ("phone" -> "Open Phone and alerts").
        self.goto = goto

    def body(self) -> dict:
        """The JSON the server sends: {"error": message} and, only when there is one, {"goto": tab}."""
        out: dict = {"error": self.message}
        if self.goto:
            out["goto"] = self.goto
        return out


def ensure_private_dir(path: Path) -> None:
    """Create the folder (and parents) with mode 0o700 where it is new. Best effort on Windows,
    where the mode is mostly ignored and the user profile's own ACLs apply."""
    try:
        Path(path).mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        pass


def write_private_text(path: Path, text: str) -> None:
    """Create or truncate `path` with mode 0o600 (owner only; best effort on Windows)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def atomic_write_text(path: Path, text: str) -> None:
    """Replace the file whole (private folder, owner-only file). The one definition is fsutil.write_atomic."""
    write_atomic(path, text, private_dir=True)


def read_json_file(path: Path, *, retries: int = 4, delay: float = 0.05):
    """The parsed JSON in a file, or None when there is nothing usable to keep.

    Only a missing file means "empty". A file that cannot be read for another reason (an antivirus
    scan or another process holding it open) is retried briefly and then raises ApiError(503), so a
    caller never mistakes a busy file for an empty one and writes over it. A file that does not parse
    is copied to `<name>.bak` first (the next write replaces it) and reads as None."""
    import shutil
    import time
    last: OSError | None = None
    raw = None
    for attempt in range(retries):
        try:
            raw = Path(path).read_text(encoding="utf-8-sig")  # an older Notepad puts a mark in front of the text; without one this reads the same
            break
        except FileNotFoundError:
            return None
        except UnicodeDecodeError:
            raw = ""
            bad = True
            break
        except OSError as exc:
            last = exc
            time.sleep(delay * (attempt + 1))
    else:
        raise ApiError(503, f"{Path(path).name} is busy or cannot be read right now. Try again in a moment.") from last
    try:
        if raw == "":
            raise ValueError("empty")
        return json.loads(raw)
    except ValueError:
        try:
            shutil.copy2(path, Path(path).with_name(Path(path).name + ".bak"))
        except OSError:
            pass
        return None


# ---- gui.json --------------------------------------------------------------------
def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def check_ui(patch: dict) -> dict:
    if not isinstance(patch, dict):
        raise ApiError(400, "body must be an object")
    out: dict = {}
    for k, v in patch.items():
        if k == "theme":
            if v not in ("dark", "light", "system"):
                raise ApiError(400, "theme must be dark, light or system")
        elif k == "text_size":
            if not _is_num(v) or not 0.9 <= v <= 1.3:
                raise ApiError(400, "text_size must be a number from 0.9 to 1.3")
            v = float(v)
        elif k in ("advanced", "tour_done", "local_previews"):
            if not isinstance(v, bool):
                raise ApiError(400, f"{k} must be true or false")
        else:
            raise ApiError(400, f"unknown key '{clean(k)[:40]}'")
        out[k] = v
    return out


def check_advanced(patch: dict) -> dict:
    if not isinstance(patch, dict):
        raise ApiError(400, "body must be an object")
    out: dict = {}
    for k, v in patch.items():
        if k == "max_steps":
            if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 500:
                raise ApiError(400, "max_steps must be a whole number from 1 to 500")
        elif k == "compact_at":
            if v is not None and (isinstance(v, bool) or not isinstance(v, int) or not 10 <= v <= 95):
                raise ApiError(400, "compact_at must be a percent from 10 to 95, or null")
        elif k == "confirm_timeout_s":
            if not _is_num(v) or not 1 <= v <= 3600:
                raise ApiError(400, "confirm_timeout_s must be a number from 1 to 3600")
            v = float(v)
        elif k == "reasoning_level":
            if v is not None and (not isinstance(v, str) or v not in REASONING_LEVELS):
                raise ApiError(400, "reasoning_level must be low, medium, high, default, or null")
        elif k == LEVELS_KEY:
            if not isinstance(v, dict) or len(v) > MAX_LEVELS or not all(
                    0 < len(name) <= 100 and (level is None or isinstance(level, str) and level in REASONING_LEVELS) for name, level in v.items()):
                raise ApiError(400, "reasoning_levels must give each model name low, medium, high, default, or null")
        elif k == "install_scope":
            if not isinstance(v, str) or v not in ("user", "machine"):
                raise ApiError(400, "install_scope must be user (Just me) or machine (Everyone on this PC)")
        elif k == "probe_recall":
            if not isinstance(v, bool):
                raise ApiError(400, "probe_recall must be true or false")
        elif k in ("full_logs", FRESH_KEY):
            if not isinstance(v, bool):
                raise ApiError(400, f"{k} must be true or false")
        elif k == "job_planner":
            if not isinstance(v, str) or v not in ("local", "signin", "api"):
                raise ApiError(400, "job_planner must be local, signin or api")
        elif k == GROW_KEY:
            if v in ("ceiling", "none"):  # build 85: a stale cached page may still send the old values; they mean "on"
                v = "on"
            if not isinstance(v, str) or v not in GROW_MODES:
                raise ApiError(400, "grow_jobs must be on or off")
        elif k in ("planner_model", "planner_model_id"):
            if not isinstance(v, str) or not 1 <= len(v.strip()) <= 120 or not re.fullmatch(r"[A-Za-z0-9._:/@+\- ]+", v.strip()):
                raise ApiError(400, f"{k} must be a model name of 1 to 120 plain characters")
            v = v.strip()
        else:
            raise ApiError(400, f"unknown key '{clean(k)[:40]}'")
        out[k] = v
    return out


def _levels(data: dict) -> dict[str, str]:
    """The saved level per model, without anything that is not one (the file may be edited by hand)."""
    saved = data.get(LEVELS_KEY)
    return {n: v for n, v in saved.items() if isinstance(v, str) and v in REASONING_LEVELS} if isinstance(saved, dict) else {}


class GuiConfig:
    """gui.json in the config home. Not config.toml: that schema is strict and belongs to policy.

    A damaged file reads as empty (defaults) instead of stopping the GUI."""

    def __init__(self, home: Path):
        self.path = Path(home) / GUI_FILE
        self._lock = threading.RLock()

    def load(self, *, strict: bool = False) -> dict:
        """Reads fall back to defaults when the file is busy; writes load with strict=True so a busy
        file raises 503 instead of being overwritten with an empty one."""
        with self._lock:
            try:
                data = read_json_file(self.path)
            except ApiError:
                if strict:
                    raise
                return {}
            return data if isinstance(data, dict) else {}

    def _save(self, data: dict) -> None:
        atomic_write_text(self.path, json.dumps(data, indent=2, sort_keys=True) + "\n")

    def update(self, key: str, patch: dict) -> dict:
        with self._lock:
            data = self.load(strict=True)
            if key == "advanced" and any(k in patch for k in TOP_KEYS):
                # Build 79: "Let big jobs grow" is a top-level key of gui.json, not a key inside "advanced": 1.16.1 and older
                # drop the whole advanced section (max_steps and the rest) when it holds a key they do not know, but they
                # pass over an unknown top-level key and keep it when they save. The page still saves it with the Advanced form.
                patch = dict(patch)
                for k in (GROW_KEY, FRESH_KEY):
                    if k in patch:
                        data[k] = patch.pop(k)
                if LEVELS_KEY in patch:  # build 121: only the models named are changed; null removes one, so `reasoning_level` counts again
                    levels = {**_levels(data), **patch.pop(LEVELS_KEY)}
                    data[LEVELS_KEY] = {n: v for n, v in levels.items() if v is not None}
                if not patch:
                    self._save(data)
                    return self.advanced()
            section = data.get(key) if isinstance(data.get(key), dict) else {}
            data[key] = {**section, **patch}
            self._save(data)
            return data[key]

    def set_value(self, key: str, value) -> None:
        with self._lock:
            data = self.load(strict=True)
            data[key] = value
            self._save(data)

    def auth_token(self) -> str:
        v = self.load().get("auth_token")
        return v if isinstance(v, str) else ""

    def ui(self) -> dict:
        saved = self.load().get("ui")
        out = dict(UI_DEFAULTS)
        if isinstance(saved, dict):
            try:
                out.update(check_ui(saved))
            except ApiError:
                pass
        return out

    def advanced(self) -> dict:
        saved = self.load().get("advanced")
        out = dict(ADVANCED_DEFAULTS)
        if isinstance(saved, dict):
            try:
                out.update(check_advanced(saved))
                # Build 75: the default went from 40 to 150. The Advanced page saves every field it shows, so a stored 40
                # almost always means "never changed" and reads as the new default. A person who deliberately chose
                # exactly 40 gets 150 too (accepted); any other number is kept. The file is not rewritten and gets no
                # marker key, so 1.15.0 and 1.14.1 still read it (they drop the whole section on an unknown key).
                if saved.get("max_steps") == OLD_DEFAULT_MAX_STEPS and not isinstance(saved.get("max_steps"), bool):
                    out["max_steps"] = ADVANCED_DEFAULTS["max_steps"]
            except ApiError:
                pass
        out[GROW_KEY] = self.grow_mode()
        data = self.load()
        out[LEVELS_KEY] = _levels(data)
        fresh = data.get(FRESH_KEY)
        out[FRESH_KEY] = fresh if isinstance(fresh, bool) else FRESH_DEFAULT
        return out

    def reasoning_for(self, name: str, adv: dict | None = None) -> str | None:
        """Build 121: which reasoning level a run on this model uses, asked in this one place: the model's own, else the one level saved for
        every model before this build (None: nothing chosen, which `reasoning.resolve` reads as Medium). `adv`: the settings, when already read."""
        adv = self.advanced() if adv is None else adv
        return adv[LEVELS_KEY].get(name, adv["reasoning_level"])

    def drop_reasoning(self, name: str) -> None:
        """The model's entry is gone, so its own level goes too."""
        with self._lock:
            if name in _levels(self.load()):
                self.update("advanced", {LEVELS_KEY: {name: None}})

    def grow_mode(self) -> str:
        """"Let big jobs grow": "on" (default) or "off". The build 79 values "ceiling" and "none" read as on; anything else, or no key (an older file), reads as the default."""
        return clean_grow_mode(self.load().get(GROW_KEY))

    def update_check(self) -> bool:
        """Build 83: the once-a-day update check. A top-level key like GROW_KEY, so an older version that does not know it keeps it
        when it saves. True when absent or not a JSON boolean (the default is on)."""
        v = self.load().get(UPDATE_CHECK_KEY)
        return v if isinstance(v, bool) else True

    def set_update_check(self, on: bool) -> None:
        self.set_value(UPDATE_CHECK_KEY, bool(on))

    def projects(self) -> list[str]:
        v = self.load().get("projects")
        return [p for p in v if isinstance(p, str)] if isinstance(v, list) else []

    def remember_project(self, path: str) -> None:
        with self._lock:
            v = self.load(strict=True).get("projects")
            known = [p for p in (v if isinstance(v, list) else []) if isinstance(p, str) and p != path]
            self.set_value("projects", ([path] + known)[:50])


# ---- model registry ------------------------------------------------------------
ENTRY_KEYS = (
    "base_url", "protocol", "tool_mode", "model", "api_key_env", "timeout", "max_tokens", "context_window",
    "compact_at", "num_ctx", "probe", "hosted", "engine", "constrain", "pair", "reasoning", "terms_ok",
    "vision", "device", "pinned", "memory_gb", "load_seconds", "own_hardware", "label",
)


def resolve_registry_path(models_arg: str | None) -> Path | None:
    try:
        return find_registry_path(models_arg)
    except RegistryError:
        return None


def load_registry_safe(path: Path | None) -> tuple[dict, str]:
    """(registry, error). A missing or broken registry is an empty one plus a message."""
    if path is None:
        return {}, "no models.toml found. Add a model in Settings > Models."
    try:
        return load_registry(path), ""
    except RegistryError as exc:
        return {}, clean(exc)


_toml_text = toml_text  # one writer for both files (see config.toml_text)


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, (list, tuple)):  # an array of text (wake_start)
        return "[" + ", ".join(_toml_text(x) for x in v) + "]"
    return _toml_text(v)


def dump_registry(data: dict, as_json: bool) -> str:
    if as_json:
        return json.dumps(data, indent=2) + "\n"
    lines = ["# Written by the Trigami GUI. The version before each save is kept as a .bak next to it.", ""]
    for name, entry in data["models"].items():
        lines.append(f"[models.{_toml_text(name)}]")
        lines += [f"{k} = {_toml_value(v)}" for k, v in entry.items()]
        lines.append("")
    return "\n".join(lines)


def read_raw_registry(path: Path | None) -> dict:
    if path is None or not path.is_file():
        return {"models": {}}
    try:
        if path.suffix.lower() == ".json":
            data = json.loads(path.read_text(encoding="utf-8"))
        else:
            import tomllib
            data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ApiError(400, f"cannot read the registry: {clean(exc)}") from None
    models = data.get("models") if isinstance(data, dict) else None
    return {"models": dict(models) if isinstance(models, dict) else {}}


def write_registry(path: Path, data: dict, *, allow_invalid: bool = False) -> str:
    """Validate by loading a temp copy with load_registry, keep the pre-save text as a .bak
    (overwritten on every save), then replace. With allow_invalid (repairing a registry that
    already fails to load) a still-invalid result is written anyway; the return value is then
    the load error text, else ''. A file that cannot be read back at all, which would lose every
    model, is never written."""
    as_json = path.suffix.lower() == ".json"
    text = dump_registry(data, as_json)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.stem}.tmp-{os.getpid()}-{threading.get_ident()}{path.suffix}")
    try:
        tmp.write_text(text, encoding="utf-8")
        if set(read_raw_registry(tmp)["models"]) != set(data["models"]):
            raise ApiError(400, "the model list could not be written; nothing was changed")
        problem = ""
        try:
            load_registry(tmp, strict=True)  # a bad display name is refused here, with a message, though a file that has one still loads
        except RegistryError as exc:
            problem = clean(exc).replace(tmp.name, path.name)
            if not allow_invalid:
                raise ApiError(400, problem) from None
        bak = path.with_name(path.name + ".bak")
        if path.is_file():
            bak.write_bytes(path.read_bytes())
        os.replace(tmp, path)
        return problem
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")


def clean_entry(raw: object) -> dict:
    if not isinstance(raw, dict):
        raise ApiError(400, "body must be a model entry object")
    unknown = set(raw) - set(ENTRY_KEYS) - {"name"}
    if unknown:
        raise ApiError(400, f"unknown keys {sorted(clean(k)[:40] for k in unknown)}")
    out = {k: raw[k] for k in ENTRY_KEYS if k in raw and raw[k] is not None and raw[k] != ""}
    mode = out.get("reasoning")
    if mode is not None and mode not in REASONING_MODES:
        raise ApiError(400, "reasoning must be one of: " + ", ".join(REASONING_MODES))
    pair = out.get("pair")
    if pair is not None and not (isinstance(pair, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", pair)):
        raise ApiError(400, "pair must be the id of a paired computer")
    if "own_hardware" in out and not isinstance(out["own_hardware"], bool):
        raise ApiError(400, "own_hardware must be true or false")
    env = out.get("api_key_env")
    if env is not None and (not isinstance(env, str) or not ENV_NAME.fullmatch(env)):
        raise ApiError(400, "api_key_env must be an environment variable name: letters, digits and "
                            "underscore, not starting with a digit, up to 64 characters")
    return out


def valid_model_name(name: str) -> bool:
    return bool(name) and len(name) <= 64 and all(c.isalnum() or c in "_.-" for c in name)


# ---- policy ------------------------------------------------------------------------
def protected_problem(p: Path, home: Path, registry_path: Path | None = None) -> str:
    """A plain-language reason this folder can never be a project folder or an allowed root
    (the harness's own settings, code or Python environment), or ''. The same hard-deny set the
    tools use decides, so the two can never disagree."""
    try:
        reason = HardDeny.build(home, registry_path=registry_path).check(p, write=True)
    except Exception:
        reason = "path is protected harness data"  # fail closed
    if reason:
        if "own code" in reason or "Python environment" in reason:
            return "That folder is part of Trigami's own code or Python environment, so it can never be used."
        return "That folder holds Trigami's own settings or secrets, so it can never be used."
    try:
        check_config_outside_roots(home, [p])
    except ConfigError:
        return "That folder contains or overlaps Trigami's settings folder, so it can never be used."
    return ""


def effective_roots(settings: Settings, workspace: Path) -> list[dict]:
    if settings.roots:
        return [{"path": r.path, "mode": r.mode} for r in settings.roots]
    return [{"path": str(workspace.resolve()), "mode": "rw"}]


def sandbox_status(network_mode: str = "block", fresh: bool = True) -> dict:
    """Whether the OS sandbox can run on this computer, for the Safety screen and the TUI. `network_mode` is the
    sandbox_network setting; the network entry says whether the block is really on right now."""
    from .. import sandbox
    av = sandbox.availability()
    return {"available": av.ok, "platform": av.platform, "reason": clean(av.reason),
            "network": {k: (clean(v) if isinstance(v, str) else v) for k, v in sandbox.network_status(network_mode, fresh).items()}}


def policy_view(workspace: Path, home: Path) -> dict:
    try:
        settings = load_settings(workspace, home, apply_braveheart=False)
    except ConfigError as exc:
        raise ApiError(400, clean(exc)) from None
    return {"settings": settings.to_dict(), "roots": effective_roots(settings, workspace),
            "path": str(project_policy_path(workspace, home)), "key": project_key(workspace),
            "sandbox_status": sandbox_status(settings.sandbox_network)}


def save_policy(workspace: Path, home: Path, data: object) -> dict:
    """Validate through Settings.from_dict and write the project's policy file. Braveheart is
    rejected by from_dict itself. Takes effect on the next run."""
    problem = workspace_problem(workspace)
    if problem:
        raise ApiError(400, f"refusing to use {problem} as the workspace")
    try:
        settings = Settings.from_dict(data if isinstance(data, dict) else {"": 0}, "policy")
        roots = [r.path for r in settings.roots] or [str(workspace.resolve())]
        check_config_outside_roots(home, roots)
        for r in settings.roots:  # the same protected-folder rule as a project folder
            if r.path != "*" and Path(r.path).exists():
                problem = protected_problem(Path(r.path).resolve(), home)
                if problem:
                    raise ApiError(400, f"{r.path}: {problem}")
    except ConfigError as exc:
        raise ApiError(400, clean(exc)) from None
    path = project_policy_path(workspace, home)
    tmp = path.with_name(f".{path.stem}.tmp-{os.getpid()}-{threading.get_ident()}.toml")
    try:
        save_settings(tmp, settings)
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    return {"ok": True, "path": str(path), "applies": "on the next run"}


# ---- audit tail ---------------------------------------------------------------------
AUDIT_KEYS = ("ts", "tool", "args", "verdict", "auto_allowed", "confirmed", "reason")


def audit_tail(path: Path, limit: int) -> list[dict]:
    limit = max(1, min(int(limit), 500))
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            fh.seek(max(0, size - 400_000))
            raw = fh.read()
    except OSError:
        return []
    out: list[dict] = []
    for line in raw.decode("utf-8", "replace").splitlines()[::-1]:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            out.append({k: entry[k] for k in AUDIT_KEYS if k in entry})
        if len(out) >= limit:
            break
    return out


# ---- folder explorer ------------------------------------------------------------------
MAX_FS_ENTRIES = 1000
_UNC = re.compile(r"[\\/]{2}")  # UNC and device paths start with two backslashes or slashes


def _inside(child: Path, parent: Path) -> bool:
    c, p = _norm(child), _norm(parent)
    return c == p or c.is_relative_to(p)


_FOLDER_NAME_BAD = set('<>:"/|?*') | {chr(92)} | {chr(c) for c in range(32)}


def make_folder(parent_raw: str, name: str, home: Path, settings: Settings, workspace: Path) -> str:
    """Create one new folder `name` inside `parent_raw` (the picker's current folder) and return its path. The name
    is a single component: no separators, no dots-only names, printable, at most 80 characters. The parent is
    checked like list_folder (absolute, real, not the harness home)."""
    name = (name or "").strip()
    if not name or len(name) > 80 or name in (".", "..") or any(ch in _FOLDER_NAME_BAD for ch in name)             or name.endswith((".", " ")):
        raise ApiError(400, "folder names use letters, digits, spaces, dots, dashes and underscores (up to 80)")
    if not parent_raw:
        raise ApiError(400, "pick a drive or folder first")
    if _UNC.match(parent_raw) and not any(_UNC.match(str(r["path"])) for r in effective_roots(settings, workspace)):
        raise ApiError(400, "network (UNC) and device paths are not listed")
    parent = Path(parent_raw)
    if not parent.is_absolute():
        raise ApiError(400, "path must be absolute")
    try:
        parent = parent.resolve()
    except (OSError, RuntimeError):
        raise ApiError(400, "cannot resolve that path") from None
    if _inside(parent, Path(home).resolve()):
        raise ApiError(403, "that folder belongs to the harness")
    if not parent.is_dir():
        raise ApiError(400, "not a folder")
    target = parent / name
    if target.exists():
        if target.is_dir():
            return clean(str(target))
        raise ApiError(400, "a file with that name is already there")
    try:
        target.mkdir()
    except OSError as exc:
        raise ApiError(403, f"cannot create that folder: {clean(exc)}") from None
    return clean(str(target))


def list_folder(raw: str, home: Path, settings: Settings, workspace: Path) -> dict:
    """Directories only. Never reads file contents and never shows the config home."""
    rootset = RootSet([(r["path"], r["mode"]) for r in effective_roots(settings, workspace)])

    def badge(p: Path):
        mode, _root = rootset.find(p)
        return mode

    home_resolved = Path(home).resolve()
    if not raw:
        if sys.platform == "win32":
            drives = [f"{c}:\\" for c in string.ascii_uppercase if os.path.isdir(f"{c}:\\")]
            return {"path": "", "parent": None,
                    "entries": [{"name": d, "path": d, "is_dir": True, "badge": badge(Path(d))} for d in drives]}
        raw = "/"
    if _UNC.match(raw) and not any(_UNC.match(str(r["path"])) for r in effective_roots(settings, workspace)):
        raise ApiError(400, "network (UNC) and device paths are not listed")
    p = Path(raw)
    if not p.is_absolute():
        raise ApiError(400, "path must be absolute")
    try:
        p = p.resolve()
    except (OSError, RuntimeError):
        raise ApiError(400, "cannot resolve that path") from None
    if _inside(p, home_resolved):
        raise ApiError(403, "that folder belongs to the harness and is not listed")
    if not p.is_dir():
        raise ApiError(400, "not a folder")
    entries = []
    try:
        for child in sorted(os.scandir(p), key=lambda e: e.name.lower()):
            try:
                if not child.is_dir():
                    continue
            except OSError:
                continue
            cp = Path(child.path)
            if _norm(cp) == _norm(home_resolved):
                continue
            entries.append({"name": clean(child.name), "path": clean(child.path), "is_dir": True, "badge": badge(cp)})
            if len(entries) >= MAX_FS_ENTRIES:
                break
    except OSError:
        raise ApiError(403, "cannot list that folder") from None
    parent = p.parent
    if parent == p:
        parent_text = "" if sys.platform == "win32" else None
    else:
        parent_text = str(parent)
    return {"path": str(p), "parent": parent_text, "entries": entries}
