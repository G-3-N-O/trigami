"""Projects: a named folder plus the user's own notes about it.

Stored in `projects.json` in the config home (never in the project folder, so the model's tools
cannot read or change it). A project holds a name, the folder, a short description and the
project instructions (the user's own standing instructions, capped). The safety level and the extra
allowed folders stay in the per-folder policy file the CLI and the GUI already share, so a project
cannot hold a looser policy than the policy files say.

Removing a project forgets it here. It never touches the folder or the policy file.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
import tomllib
from pathlib import Path

from ..cli import clean, workspace_problem
from ..config import ConfigError, Settings, project_policy_path, save_settings
from .store import ApiError, atomic_write_text, protected_problem, read_json_file

PROJECTS_FILE = "projects.json"
DAMAGED = ("The project list projects.json is damaged, so Trigami does not know which computer each project works on. Repair the file or remove it, "
           "then start Trigami again")
MAX_NAME = 80
MAX_DESCRIPTION = 500
MAX_INSTRUCTIONS = 4000
MAX_PROJECTS = 100
MAX_MACHINE_FOLDER = 1024  # remote/rules.MAX_PATH
_ID = re.compile(r"[0-9a-f]{12}")
# Which browser profile the browse tool uses for the project (build 36): Trigami's own fresh one, or the user's own.
BROWSER_PROFILES = ("own", "edge", "chrome")
BROWSER_PROFILE_WORDS = {"own": "Trigami's own profile", "edge": "your Edge profile", "chrome": "your Chrome profile"}


def valid_browser_profile(choice: object) -> bool:
    """own, edge, chrome, or (build 51) "ext:<device id>": a browser paired through the Trigami extension."""
    from ..extbridge import choice_id
    return choice in BROWSER_PROFILES or bool(choice_id(choice))


def browser_profile_is_set(proj: dict) -> bool:
    """True when the person chose this project's browser profile. Anything but "own" was chosen. A saved "own" counts as chosen only
    with `browser_profile_set` (written when the person picks it in the project page); a project saved by a version that had no
    such flag and says "own" is treated as never set (build 52 decision, named in docs/builds/BUILD52_QA_2026-11-06.md)."""
    return (proj or {}).get("browser_profile_set") is True or (proj or {}).get("browser_profile", "own") != "own"


def effective_browser_profile(proj: dict, hub) -> tuple[str, bool]:
    """(profile to use, True when it is the automatic default). The default (build 52) is the person's paired browser: only for a
    project whose profile was never chosen, only while browsers are switched on, the plan allows it, and the browser the wizard paired is connected
    right now (otherwise Trigami's own profile, as before). Computed when read, never written into the project. Worker and MCP
    browsing do not use this; they need an explicit "ext:" choice."""
    choice = (proj or {}).get("browser_profile", "own")
    if browser_profile_is_set(proj) or hub is None:
        return choice, False
    try:
        from .. import licensing
        if not (hub.enabled() and licensing.allows("browse_full")):
            return choice, False
        dev = hub.store.default_device()   # only the browser the setup wizard's yes paired; the plain switch and upgraded installs have none
        live = [str(b.get("id")) for b in hub.connected() if b.get("connected") and b.get("id") == dev] if dev else []
    except Exception:
        return choice, False
    return ("ext:" + live[0], True) if live else (choice, False)


def browser_profile_words(choice: object, names: dict | None = None) -> str:
    from ..extbridge import choice_id
    dev = choice_id(choice)
    if dev:
        return "my browser (extension): " + str((names or {}).get(dev) or "a paired browser")
    return BROWSER_PROFILE_WORDS.get(choice, "Trigami's own profile")


def norm_path(raw: object) -> str:
    """A comparable form of a folder path (resolved, case-folded on Windows)."""
    try:
        return os.path.normcase(str(Path(str(raw)).resolve()))
    except (OSError, RuntimeError, ValueError):
        return os.path.normcase(os.path.abspath(str(raw)))


# ---- folder checks ------------------------------------------------------------------------
def check_folder(raw: object, home: Path, registry_path: Path | None = None) -> tuple[Path | None, str]:
    """(resolved folder, '') or (None, a plain-language reason it cannot be used).

    The one check behind every folder choice: a project folder, a changed folder, the old
    workspace route and the extra allowed folders."""
    if not isinstance(raw, str) or not raw.strip():
        return None, "Choose a folder first."
    p = Path(raw.strip())
    if not p.is_absolute():
        return None, "Use the full path of the folder, starting from a drive letter or a slash."
    try:
        p = p.resolve()
    except (OSError, RuntimeError):
        return None, "Trigami cannot read that path."
    if not p.is_dir():
        return None, "That folder does not exist."
    problem = workspace_problem(p)
    if problem:
        return None, f"That is {problem}. Pick a dedicated folder for the project instead."
    reason = protected_problem(p, home, registry_path)
    if reason:
        return None, reason
    return p, ""


# ---- the store -------------------------------------------------------------------------------
def _clean_project(raw: object) -> dict | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not _ID.fullmatch(raw["id"]):
        return None
    path = raw.get("path")
    if not isinstance(path, str) or not path.strip():
        return None

    def text(key: str, limit: int) -> str:
        v = raw.get(key)
        return clean(v)[:limit] if isinstance(v, str) else ""

    def num(key: str) -> float:
        v = raw.get(key)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else 0.0

    name = text("name", MAX_NAME).strip() or Path(path).name or "Project"
    profile = raw.get("browser_profile")
    saved = raw.get("team") if isinstance(raw.get("team"), dict) else {}  # build 127: the picks of "Build with a team"
    team = {k: clean(saved[k])[:64] for k in ("plan", "build", "check", "extra") if isinstance(saved.get(k), str) and saved[k]}
    return {"id": raw["id"], "name": name, "path": path[:1000], "description": text("description", MAX_DESCRIPTION),
            "instructions": text("instructions", MAX_INSTRUCTIONS), "created": num("created"),
            "updated": num("updated"), "browser_profile": profile if valid_browser_profile(profile) else "own",
            "browser_profile_set": raw.get("browser_profile_set") is True,
            "model": text("model", 64),  # build 46: the project's pinned model ("" = none)
            # build 125: the network machine this project is on ("" = this computer) and its folder there, as it was typed
            "machine": text("machine", 64), "machine_folder": text("machine_folder", MAX_MACHINE_FOLDER) if text("machine", 64) else "",
            # build 69: "Start this as its own project?" was shown for this project (once, ever). An older version drops the key on its
            # next save, which only means the offer can show once more after a rollback.
            "new_app_offered": raw.get("new_app_offered") is True,
            **({"team": team} if team else {})}


def clean_text_field(value: object, limit: int, label: str, *, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ApiError(400, f"{label} must be text")
    out = clean(value).strip()
    if required and not out:
        raise ApiError(400, f"{label} cannot be empty")
    if len(out) > limit:
        raise ApiError(400, f"{label} can be at most {limit} characters (this one is {len(out)})")
    return out


class ProjectStore:
    def __init__(self, home: Path | str) -> None:
        self.path = Path(home) / PROJECTS_FILE
        self._lock = threading.RLock()

    # -- file ------------------------------------------------------------------------------
    def _load(self) -> dict:
        data = read_json_file(self.path)  # only a missing file is empty; a busy one raises 503
        if not isinstance(data, dict):
            return {"active": "", "projects": []}
        projects, seen = [], set()
        for raw in data.get("projects") if isinstance(data.get("projects"), list) else []:
            p = _clean_project(raw)
            if p and p["id"] not in seen:
                seen.add(p["id"])
                projects.append(p)
        active = data.get("active") if isinstance(data.get("active"), str) else ""
        return {"active": active if active in seen else "", "projects": projects[:MAX_PROJECTS]}

    def damaged(self) -> bool:
        """Build 125: the list is there and cannot be used, on a computer where network machines were set up: which project works on a machine is
        then not known, so no run may start and nothing may write over the file. Without machines an unusable list is replaced, as before."""
        from ..remote.store import hosts_path
        if not hosts_path(self.path.parent).exists() or not self.exists():
            return False
        data = read_json_file(self.path)
        saved = data.get("projects") if isinstance(data, dict) else None
        return not isinstance(saved, list) or (bool(saved) and not any(_clean_project(p) for p in saved))

    def damaged_text(self) -> str:
        return f"{DAMAGED}: {self.path}"

    def _save(self, data: dict) -> None:
        if self.damaged():
            raise ApiError(409, self.damaged_text())
        atomic_write_text(self.path, json.dumps({"version": 1, **data}, indent=2) + "\n")

    # -- reads -----------------------------------------------------------------------------------
    def exists(self) -> bool:
        return self.path.is_file()

    def all(self) -> list[dict]:
        with self._lock:
            return self._load()["projects"]

    def get(self, pid: str) -> dict | None:
        return next((p for p in self.all() if p["id"] == pid), None)

    def find_path(self, raw: object) -> dict | None:
        want = norm_path(raw)
        return next((p for p in self.all() if norm_path(p["path"]) == want), None)

    def nearest(self, raw: object) -> dict | None:
        """The project of this folder, else of the nearest folder above it that is one."""
        saved = {norm_path(p["path"]): p for p in reversed(self.all())}
        here = Path(norm_path(raw))
        return next((saved[str(f)] for f in (here, *here.parents) if str(f) in saved), None)

    def active_id(self) -> str:
        with self._lock:
            return self._load()["active"]

    def active(self) -> dict | None:
        with self._lock:
            data = self._load()
            return next((p for p in data["projects"] if p["id"] == data["active"]), None)

    # -- writes ------------------------------------------------------------------------------------
    def add(self, name: str, path: str, description: str = "", instructions: str = "", *, active: bool = False) -> dict:
        with self._lock:
            data = self._load()
            if len(data["projects"]) >= MAX_PROJECTS:
                raise ApiError(400, f"You can keep up to {MAX_PROJECTS} projects. Remove one you no longer use first.")
            now = time.time()
            proj = _clean_project({"id": secrets.token_hex(6), "name": name, "path": path, "description": description,
                                   "instructions": instructions, "created": now, "updated": now})
            data["projects"].append(proj)
            if active or not data["active"]:
                data["active"] = proj["id"]
            self._save(data)
            return proj

    def ensure(self, path: str, *, active: bool = False) -> dict:
        """The project for this folder, added (named after the folder) when it is new."""
        with self._lock:
            found = self.find_path(path)
            if found:
                if active:
                    self.set_active(found["id"])
                return found
            return self.add(Path(path).name or "Project", path, active=active)

    def update(self, pid: str, **fields) -> dict:
        with self._lock:
            data = self._load()
            for i, p in enumerate(data["projects"]):
                if p["id"] == pid:
                    merged = _clean_project({**p, **fields, "updated": time.time()})
                    data["projects"][i] = merged
                    self._save(data)
                    return merged
        raise ApiError(404, "unknown project")

    def claim_new_app_offer(self, pid: str) -> bool:
        """Mark the "Start this as its own project?" offer as shown for this project. True only the first time, ever. Does not
        change the project's `updated` time (the list is ordered by it)."""
        with self._lock:
            data = self._load()
            for i, p in enumerate(data["projects"]):
                if p["id"] == pid:
                    if p.get("new_app_offered"):
                        return False
                    data["projects"][i] = {**p, "new_app_offered": True}
                    self._save(data)
                    return True
        raise ApiError(404, "unknown project")

    def set_active(self, pid: str) -> None:
        with self._lock:
            data = self._load()
            if not any(p["id"] == pid for p in data["projects"]):
                raise ApiError(404, "unknown project")
            data["active"] = pid
            self._save(data)

    def remove(self, pid: str) -> dict:
        """Forget the project. Returns the one that is active afterwards. The folder is never touched."""
        with self._lock:
            data = self._load()
            if not any(p["id"] == pid for p in data["projects"]):
                raise ApiError(404, "unknown project")
            data["projects"] = [p for p in data["projects"] if p["id"] != pid]
            if data["active"] == pid:
                data["active"] = data["projects"][0]["id"] if data["projects"] else ""
            self._save(data)
            return next((p for p in data["projects"] if p["id"] == data["active"]), {})


# ---- the per-folder policy follows a folder change ---------------------------------------------
def carry_policy(old: str, new: str, home: Path) -> None:
    """Copy the old folder's policy file to the new folder's (only when the new one has none), turning
    roots that name the old folder into the new one. The safety level then follows the project."""
    src, dst = project_policy_path(old, home), project_policy_path(new, home)
    if src == dst or not src.is_file() or dst.exists():
        return
    try:
        data = tomllib.loads(src.read_text(encoding="utf-8"))
        old_n = norm_path(old)
        for r in data.get("roots", []) if isinstance(data.get("roots"), list) else []:
            if isinstance(r, dict) and isinstance(r.get("path"), str) and r["path"] != "*" and norm_path(r["path"]) == old_n:
                r["path"] = str(Path(new).resolve())
        save_settings(dst, Settings.from_dict(data, "policy"))
    except (OSError, ValueError, ConfigError):
        return  # the new folder starts with the default safe policy
