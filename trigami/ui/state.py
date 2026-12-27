"""Shared state of one GUI server process: the selected model and folder, braveheart for this
process, the per-run tool filter, the event bus, the confirm broker and the runner."""

from __future__ import annotations

import json

import platform
import secrets
import threading
from pathlib import Path

from .. import __version__, bhlines, brand, integrity, reasoning
from ..cli import clean, default_workspace, workspace_problem
from .store import sandbox_status
from ..config import BRAVEHEART_PHRASE, ConfigError, Settings, banner_lines, config_home, load_settings, with_braveheart
from ..registry import display_names
from ..session import PROTECTED_TOOLS
from ..tools import Toolbox
from ..tuning import is_hosted, is_local_host, tuning_details, tuning_line
from .broker import ConfirmBroker
from . import mainmodel, windows_admin
from .chats import ChatBook
from .projects import ProjectStore, carry_policy, check_folder, norm_path
from .runner import Runner
from .sse import Broadcaster
from .tscert import trusted_status
from .store import ApiError, GuiConfig, load_registry_safe, protected_problem, resolve_registry_path

BRAVEHEART_RESTORED_NOTICE = "Braveheart is on from your last session. Turn it off under Settings > Safety if you do not want that."
BRAVEHEART_RESTART_NOTICE = ("Braveheart turned off when Trigami restarted; it never survives a restart. "
                             "Turn it on again under Settings > Safety if you still want it.")

WAITING_TUNING_LINE = "Tunes itself on the first run"


# Build 69 (A0): a module adds one key to the state snapshot with `add_snapshot_extra("key", fn)`; `fn(app)` returns something JSON can hold.
# The snapshot also reaches the phone console, so an extra must hold nothing that device may not see. A key that a built-in key already
# uses is ignored, and a failing extra shows as None (it never breaks the snapshot). Extras run outside the app lock.
# Build 69 (A12): `local_only=True` leaves the key out of the snapshot whenever the request is not from this computer
# (localaccess.physically_remote). Keys the snapshot sets only sometimes are reserved, so an extra can never fill them. Each extra gets
# SNAPSHOT_EXTRA_SECONDS; a slow one shows as None and is not started again while its last call is still running.
SNAPSHOT_EXTRAS: dict = {}
SNAPSHOT_LOCAL_ONLY: set = set()
SNAPSHOT_RESERVED = frozenset({"registry_error", "mcp_budget"})
SNAPSHOT_EXTRA_SECONDS = 0.5
_extra_running: dict = {}


def add_snapshot_extra(key: str, fn, local_only: bool = False) -> None:
    if not isinstance(key, str) or not key or not callable(fn):
        raise ValueError("a snapshot extra needs a key and a function")
    if key in SNAPSHOT_RESERVED:
        raise ValueError(f"the snapshot key {key!r} is reserved")
    SNAPSHOT_EXTRAS[key] = fn
    if local_only:
        SNAPSHOT_LOCAL_ONLY.add(key)
    else:
        SNAPSHOT_LOCAL_ONLY.discard(key)


def _run_extra(key: str, fn, app):
    """fn(app) with a time limit. A slow or failing extra gives None."""
    import threading
    prev = _extra_running.get(key)
    if prev is not None and prev.is_alive():
        return None
    box: list = []

    def work():
        try:
            box.append(fn(app))
        except Exception:
            box.append(None)
    t = threading.Thread(target=work, name=f"snapshot-extra-{key}", daemon=True)
    _extra_running[key] = t
    t.start()
    t.join(SNAPSHOT_EXTRA_SECONDS)
    return box[0] if box else None


def _home_has_files(home) -> bool:
    """Build 84: an install already existed when the config home holds config.toml, braveheart.on, gui.json, audit.jsonl or any other file."""
    try:
        home = Path(home)
        for name in ("config.toml", "braveheart.on", "gui.json", "audit.jsonl"):
            if (home / name).exists():
                return True
        return any(p.is_file() for p in home.iterdir())
    except OSError:
        return False


class GuiApp:
    def __init__(self, *, home: Path | None = None, models_arg: str | None = None, model: str | None = None,
                 workspace: str | Path | None = None, trust_env: bool = True, token: str = "",
                 focus=None, bus=None, windows_admin_control: bool = False) -> None:
        self.home = Path(home) if home else config_home()
        # Build 84: an install that already existed when the program started gets the upgrade defaults for the Braveheart lines. Read
        # before anything below can write a file into the config home.
        existing_install = _home_has_files(self.home)
        self.models_arg = models_arg
        self.trust_env = trust_env
        self.token = token
        self.bind_host = "127.0.0.1"  # where the GUI server listens; the launcher sets the real one
        self.focus_nonce = secrets.token_urlsafe(24)  # the one thing the lock file can do: ask for focus
        self.focus = focus or (lambda: None)  # asks the window to come to the front
        self.pick_folder = lambda: False  # the window's own folder dialog, set by the launcher when there is one
        self.lock = threading.RLock()
        self._lines_lock = threading.RLock()  # build 84: one request at a time changes the Braveheart lines
        self.config = GuiConfig(self.home)
        self.integrity = integrity.check(self.home)  # warning lines; the GUI and TUI show them
        self.windows_admin_control = windows_admin_control
        if not windows_admin_control:  # embedded clients keep their original warning
            from .. import uacwatch
            if uacwatch.running_elevated():
                self.integrity = [*self.integrity, uacwatch.ELEVATED_WARNING]
        self.bus = bus if bus is not None else Broadcaster()  # a front end without HTTP passes its own sink
        self.broker = ConfirmBroker(self.bus.publish, timeout_s=self.config.advanced()["confirm_timeout_s"], audit_fn=self._audit_confirm_auto)
        self.lines = bhlines.load(self.home, existing_install=existing_install, approve_installs=self._old_approve_installs())
        self.broker.set_lines(self.lines)
        self.runner = Runner(self)
        from . import desktop_api  # build 69 (D4): read the signed desktop-control switch from this app's own home
        desktop_api.start(self)
        self.braveheart = False  # this process only; never saved anywhere
        self.run_remote_problem = ""  # why phone approvals are paused for the run in progress ('' = fine)
        self.tools_off: set[str] = set()
        self.run_id: str | None = None
        self.pending_resume = False  # build 58: a run ended and an automatic follow-up is scheduled; the task is not done
        self.last_run: dict | None = None
        self.run_notes: tuple[str, str] = ("", "")  # build 125: (run id, what it learned) of the last run that ended early
        self.plan = {"steps": [], "done": 0, "total": 0}
        self.plan_chat = ""  # build 67: the chat id the plan above belongs to ("" = none known)
        self.tuning = None
        self.tuning_text = WAITING_TUNING_LINE
        self._registry_override: Path | None = None
        saved = self.config.load()
        self.admin_standalone = saved.get("windows_admin") is True
        self.admin_remembered = ""  # build 126: set at start and when removed, never read from the registry per request
        self.projects = ProjectStore(self.home)
        self.private_skip = ""  # chat id with "don't ask again" ticked on a private-mode card; "" when none
        self.chats = ChatBook(self)
        try:
            from ..notify import Notifier  # build 44: in-app notices, web push, ntfy, email
            self.notifier = Notifier(self)
        except Exception:  # a missing optional piece never stops the app
            self.notifier = None
        self.workspace = self._starting_workspace(workspace, saved)
        reg, _err, _path = self.registry()
        # Build 69 (item 84): never the first entry of the list. A saved or requested main model that is gone gives way to the first
        # entry that is not a fallback (not a sign-in program or account, not an API preset the fallback setup added), or to none.
        self.main_notice = ""
        if not model:  # a model asked for on the command line is an explicit choice: never repaired
            try:
                from ..fallback import load_config as _fallback_config
                fixed, note = mainmodel.repair_saved(self.config, reg, saved.get("model"), _fallback_config(self.home).model)
            except Exception:
                fixed, note = None, ""
            if fixed is not None:
                saved = self.config.load()
                self.main_notice = note
                if note:
                    self.integrity = [*self.integrity, note]
        self._seen_saved_model = saved.get("model")
        self.model, self.main_problem = mainmodel.choose_start(self.config, reg, saved.get("model"), model)
        if self.model and self.main_problem:  # a saved backup nobody confirmed here gave way to an ordinary model: say so, once
            self.main_notice = self.main_problem
            self.integrity = [*self.integrity, self.main_problem]
            self.main_problem = ""
        self.tool_names = self._tool_names()
        from . import models_api  # build 46: the model broker, the camera switch (off) and the Clip key
        models_api.broker(self)
        models_api.camera_session(self)
        try:
            models_api.clip_service(self).start()  # does nothing unless the user turned Clip on
        except Exception:
            pass
        self.chats.recover_interrupted()  # a run the last process never finished leaves a note in its chat

    # ---- projects ---------------------------------------------------------------------------------
    def _starting_workspace(self, arg, saved: dict) -> Path:
        """The folder to open: the one asked for, else the last active project, else the old saved folder.
        The folder is remembered as a project (older settings files are imported once)."""
        damaged = self.projects.damaged()  # build 125: the window opens and says so; the file is left for whoever repairs it, and no run starts
        if damaged:
            self.integrity = [*self.integrity, self.projects.damaged_text()]
        if not self.projects.exists():
            for path in reversed(self.config.projects()):
                if isinstance(path, str) and self._usable(Path(path)):
                    self.projects.ensure(path)
        if arg:
            ws = Path(arg)
            around = self.projects.nearest(ws)
            if around and around["machine"]:
                ws = Path(around["path"])  # build 125: a folder inside a project on a machine is that project, not a new one on this computer
            if self._usable(ws) and not damaged:
                self.projects.ensure(str(ws), active=True)
            return ws  # a folder the launcher will refuse is returned as is and never saved
        # The last active project, else the next saved project that is still fine.
        saved_projects = sorted(self.projects.all(), key=lambda p: p["id"] != self.projects.active_id())
        for proj in saved_projects:
            if self._usable(Path(proj["path"])):
                self.projects.set_active(proj["id"])
                return Path(proj["path"])
        old = saved.get("workspace")
        ws = Path(old) if isinstance(old, str) and old else default_workspace()
        if not self._usable(ws):
            ws = default_workspace()
        if self._usable(ws) and not damaged:
            self.projects.ensure(str(ws), active=True)
        return ws

    def _usable(self, ws: Path) -> bool:
        """Safe to remember as a project: not a drive root, the home folder or a protected harness folder.
        (The folder itself may not exist yet; the first run creates it.)"""
        try:
            return not workspace_problem(ws) and not protected_problem(ws.resolve(), self.home, self.registry_path())
        except (OSError, RuntimeError, ValueError):
            return False

    def instructions_for(self, folder: Path) -> str:
        """The user's project instructions for the folder a run really uses (not just the active project)."""
        proj = self.projects.find_path(folder)
        return proj["instructions"] if proj else ""

    def activate(self, pid: str) -> dict:
        """Make a project the one new runs use. 409 while a run is active."""
        proj = self.projects.get(pid)
        if proj is None:
            raise ApiError(404, "unknown project")
        p, problem = check_folder(proj["path"], self.home, self.registry_path())
        if problem:
            raise ApiError(400, problem)
        with self.runner.lock:  # a run cannot start between the check and the change
            if self.run_id is not None:
                raise ApiError(409, "a run is active; wait for it to end before changing the project")
            self._switch_to(p, pid)
        return proj

    def activate_folder(self, p: Path) -> dict:
        """The older route: use this (already checked) folder, adding it as a project when new."""
        with self.runner.lock:
            if self.run_id is not None:
                raise ApiError(409, "a run is active; wait for it to end before changing the folder")
            proj = self.projects.ensure(str(p))
            self._switch_to(p, proj["id"])
            return proj

    def _switch_to(self, p: Path, pid: str) -> None:
        changed = norm_path(self.workspace) != norm_path(p)
        self.workspace = p
        self.config.set_value("workspace", str(p))
        self.config.remember_project(str(p))
        self.projects.set_active(pid)
        if changed:
            self.chats.reset()
        self.bus.publish("settings_changed", {"section": "project"})
        self.publish_banner()

    def change_folder(self, pid: str, new: Path) -> dict:
        """Point a project at another folder. Its safety level and saved chats follow it."""
        proj = self.projects.get(pid)
        if proj is None:
            raise ApiError(404, "unknown project")
        old = proj["path"]
        if norm_path(old) == norm_path(new):
            return proj
        other = self.projects.find_path(new)
        if other and other["id"] != pid:
            raise ApiError(400, f"The project \"{other['name']}\" already uses that folder.")
        with self.runner.lock:
            if self.run_id is not None and self.projects.active_id() == pid:
                raise ApiError(409, "a run is active; wait for it to end before changing the folder")
            carry_policy(old, str(new), self.home)
            proj = self.projects.update(pid, path=str(new))
            self.chats.repoint(old, str(new))
            if self.projects.active_id() == pid:
                self._switch_to(new, pid)
        return proj

    # ---- registry and tools --------------------------------------------------------
    def registry_path(self) -> Path | None:
        p = self._registry_override or resolve_registry_path(self.models_arg)
        if p:
            from .. import tripwire  # build 66 (D2): where this app's models file is, for the own_hardware check
            tripwire.use_registry(self.home, p)
        return p

    def set_registry_path(self, path: Path) -> None:
        self._registry_override = path

    def registry(self) -> tuple[dict, str, Path | None]:
        path = self.registry_path()
        reg, err = load_registry_safe(path)
        return reg, err, path

    def _tool_names(self) -> list[str]:
        try:
            names = set(Toolbox(self.workspace).specs)
        except Exception:
            names = {"fetch_url", "read_file", "shell", "web_search", "write_file"}
        # build 66: "skill_propose" is no longer a tool the model gets, but its switch stays: it turns the skill draft pass off
        return sorted(names | PROTECTED_TOOLS | {"remember", "forget", "ask_for_help", "skill_propose"})

    def check_tool_names(self, names) -> None:
        for n in names:
            if n in PROTECTED_TOOLS:
                raise ApiError(400, f"'{n}' cannot be turned off")
            if n not in self.tool_names:
                raise ApiError(400, f"unknown tool '{clean(n)[:40]}'")

    def tools(self) -> list[dict]:
        return [{"name": n, "enabled": n in PROTECTED_TOOLS or n not in self.tools_off, "locked": n in PROTECTED_TOOLS}
                for n in self.tool_names]

    # ---- settings for the banner ----------------------------------------------------------
    def settings_for(self, workspace: Path | None = None, *, own: bool = False) -> Settings | None:
        """The settings a run here would use. `own=True`: the project's own saved settings, without the Braveheart
        override (the project list shows what the project is set to, not what the switch temporarily does)."""
        try:
            s = load_settings(workspace or self.workspace, self.home)
        except ConfigError:
            return None
        return self._with_braveheart(s) if self.braveheart and not own else s

    def _with_braveheart(self, s: Settings) -> Settings:
        """Braveheart's overlay with the protections the lines keep (build 84)."""
        return with_braveheart(s, protect=self.lines.protect_on())

    def banner(self) -> list[str]:
        s = self.settings_for()
        return [clean(x) for x in banner_lines(s)] if s else []

    def publish_banner(self) -> None:
        self.bus.publish("banner", {"lines": self.banner(), "integrity": [clean(x) for x in self.integrity]})

    def set_braveheart(self, on: bool) -> None:
        with self.lock:
            was_on, self.braveheart = self.braveheart, on
            if on:  # the "turned off when Trigami restarted" notice is stale once it is on again
                self.integrity = [x for x in self.integrity if not x.startswith(BRAVEHEART_RESTART_NOTICE)]
            else:
                self.integrity = [x for x in self.integrity if x != BRAVEHEART_RESTORED_NOTICE]
        try:
            self.broker.set_braveheart(on)  # a run already going stops asking at once
        except AttributeError:
            pass
        self._write_braveheart_flag()
        if was_on and not on:
            windows_admin.drop_remembered(self)  # build 126
        self.publish_banner()

    def _write_braveheart_flag(self) -> None:
        with self.lock:  # one writer at a time: set_braveheart(False) and set_approve_installs(True) cannot cross
            self._write_braveheart_flag_locked()

    def _write_braveheart_flag_locked(self) -> None:
        """Build 60: Braveheart stays as it was across a restart or an update, so it is written down here. braveheart.on still holds
        {"approve_installs": bool} (build 84: the line "Ask before installing software" is off) so a rollback to 1.19.0 reads it."""
        try:
            flag = Path(self.home) / "braveheart.on"
            if self.braveheart:
                flag.write_text(json.dumps({"approve_installs": bool(not self.lines.on("ask_installs"))}), encoding="utf-8")
            elif flag.exists():
                flag.unlink()
        except OSError:
            pass

    def restore_braveheart(self) -> bool:
        """Launch: switch back on what was on before the restart (see _write_braveheart_flag). True when Braveheart came back."""
        flag = Path(self.home) / "braveheart.on"
        try:
            if not flag.exists():
                return False
            raw = flag.read_text(encoding="utf-8").strip()
            data = json.loads(raw) if raw.startswith("{") else {}
        except (OSError, ValueError):
            return False
        self.set_braveheart(True)  # the lines were loaded at startup (an old "approve_installs" in the file seeded them)
        with self.lock:
            if BRAVEHEART_RESTORED_NOTICE not in self.integrity:
                self.integrity.append(BRAVEHEART_RESTORED_NOTICE)
        self.publish_banner()
        return True

    @property
    def approve_installs(self) -> bool:
        """1.9.2 "Approve installs too": Braveheart is on and the line "Ask before installing software" is off."""
        return bool(self.braveheart and not self.lines.on("ask_installs"))

    def _old_approve_installs(self) -> bool:
        """What 1.19.0 saved in braveheart.on: whether "Approve installs too" was on (seeds the upgrade defaults)."""
        try:
            raw = (Path(self.home) / "braveheart.on").read_text(encoding="utf-8").strip()
            data = json.loads(raw) if raw.startswith("{") else {}
            return isinstance(data, dict) and data.get("approve_installs") is True
        except (OSError, ValueError):
            return False

    def set_approve_installs(self, on: bool) -> bool:
        """"Approve installs too" (1.9.2) is now the line "Ask before installing software" turned off. Only while Braveheart is on."""
        on = bool(on and self.braveheart)
        self.update_lines(lambda new: new.lines.__setitem__("ask_installs", not on))
        return self.approve_installs

    def set_lines(self, new: bhlines.BHLines) -> None:
        """Build 84: take new restriction lines. They are saved, pushed to the broker at once (a waiting card is answered or re-timed),
        kept in braveheart.on for a rollback, and the banner says when a protection is off. A run that already started keeps the
        protections it began with; the next run uses these."""
        with self._lines_lock:  # the assignment, the file and the broker move together: two requests cannot leave them disagreeing
            saved = new.copy()
            try:
                ok = bhlines.save(self.home, saved)
            except Exception:
                ok = False
            if not ok:  # nothing changed: the old lines stay in memory and in the broker
                raise ApiError(500, "could not save the restriction lines")
            self.lines = saved.copy()
            try:
                self.broker.set_lines(saved)
            except AttributeError:
                pass
        self._write_braveheart_flag()
        self.bus.publish("settings_changed", {"section": "braveheart"})
        self.publish_banner()

    def update_lines(self, change) -> None:
        """Read-modify-write of the lines under one lock: `change(copy)` edits a copy of the current lines (it may raise to refuse), then
        the copy is saved and pushed to the broker, before any other request can read the old lines."""
        with self._lines_lock:
            new = self.lines.copy()
            change(new)
            self.set_lines(new)

    def lines_view(self) -> dict:
        """The lines for the screen: the items in order with their group, label, help and state, the groups, the no-answer setting."""
        with self.lock:
            ln = self.lines.copy()
        return {"lines": {k: ln.on(k) for k in bhlines.KEYS}, "unanswered": ln.unanswered, "wait_s": int(ln.wait_s),
                "wait_min": bhlines.WAIT_MIN, "wait_max": bhlines.WAIT_MAX,
                "items": [{"key": l.key, "group": l.group, "kind": l.kind, "label": l.label, "help": l.help, "on": ln.on(l.key)}
                          for l in bhlines.LINES],
                "groups": [{"id": g, "title": t} for g, t in bhlines.GROUPS],
                "protections_off": ln.protections_off(), "protections_off_labels": ln.protections_off_labels(),
                "timeout_s": float(self.broker.timeout_s)}

    def _audit_confirm_auto(self, data: dict) -> None:
        """Every approval by Braveheart writes an activity-record row (by "braveheart" at once, "braveheart-wait" after the wait)."""
        from ..audit import AuditLog
        from ..config import audit_log_path
        row = {"rule": str(data.get("rule") or ""), "tool": str(data.get("tool") or ""), "by": str(data.get("by") or "")}
        AuditLog(audit_log_path(self.home), {"run": str(data.get("run") or "")}).record(
            "confirm_auto", row, verdict="allow" if data.get("approved") else "deny", auto_allowed=True, confirmed=None,
            reason=f"Braveheart answered a question card ({row['by']})")

    # ---- runs ------------------------------------------------------------------------------
    def begin_run(self, run_id: str) -> None:
        with self.lock:
            self.run_id = run_id
            self.pending_resume = False
            self.plan = {"steps": [], "done": 0, "total": 0}
            try:  # build 67: the plan belongs to the chat the run started in, so another chat never shows it
                rec = self.chats.record
                self.plan_chat = str(rec["id"]) if rec else ""
            except Exception:
                self.plan_chat = ""

    def end_run(self, summary: dict, pending_resume: bool = False, run_id: str | None = None) -> bool:
        """End the active run. With `run_id`, only when that run is still the active one (a force-ended run that wakes up
        late must not end, or finish the chat turn of, the run that replaced it). True when the run was ended."""
        # Save the turn while run_id is still set: once it is cleared a new run may begin, and its
        # task must not receive this run's result.
        with self.lock:
            if run_id is not None and self.run_id != run_id:
                return False
            saved = self.chats.finish(summary)
            self.run_id = None
            self.pending_resume = bool(pending_resume)
            self.run_remote_problem = ""
            self.last_run = self._whole_run(summary, pending_resume)
        if saved:
            self.bus.publish("settings_changed", {"section": "chats"})
        return True

    def _whole_run(self, summary: dict, pending_resume: bool) -> dict:
        """Build 94: last_run covers every segment of a run an automatic resume continued (`segments`); a user's new turn starts fresh."""
        prev = getattr(self, "_seg_carry", None)
        out = summary
        try:
            if prev and isinstance(summary.get("timing"), dict) and isinstance(prev.get("timing"), dict):
                from ..speed import merge_timing
                out = dict(summary, steps=int(prev.get("steps") or 0) + int(summary.get("steps") or 0),
                           timing=merge_timing(prev["timing"], summary["timing"]), segments=int(prev.get("segments") or 1) + 1)
        except Exception:
            out = summary
        self._seg_carry = out if pending_resume else None
        return out

    def clear_pending_resume(self) -> None:
        with self.lock:
            self.pending_resume = False

    def set_tuning(self, tuning) -> None:
        with self.lock:
            self.tuning = tuning
            self.tuning_text = clean(tuning_line(tuning))

    def note_agent_event(self, kind: str, data: dict) -> None:
        if kind == "plan":
            steps = [{"text": str(s.get("text", "")), "done": bool(s.get("done"))}
                     for s in data.get("steps", []) if isinstance(s, dict)]
            with self.lock:
                self.plan = {"steps": steps, "done": sum(1 for s in steps if s["done"]), "total": len(steps)}

    def tuning_details(self) -> list[str]:
        t = self.tuning
        return [clean(x) for x in tuning_details(t)] if t else []

    # ---- views ---------------------------------------------------------------------------------
    def pair_names(self) -> dict:
        """host id -> the paired computer's name, from this computer's pairings (the share ClientStore; ShareStore is the host side and
        has no pairings). Empty when nothing is paired."""
        try:
            from ..share.store import ClientStore
            return {k: clean(str(v.get("name") or "")) for k, v in ClientStore(self.home, None).hosts().items() if isinstance(v, dict)}
        except Exception:
            return {}

    def model_summary(self, e, fallback: set | None = None, computers: dict | None = None) -> dict:
        out = {"name": e.name, "protocol": e.protocol, "tool_mode": e.tool_mode, "base_url": e.base_url,
               "local": is_local_host(e.base_url) and not is_hosted(e) and not e.pair,
               "remote": bool(e.pair)}
        if e.pair:
            out["computer"] = (computers or {}).get(e.pair, "")  # build 121: the tooltip of the picker says where a paired model runs
        if fallback is not None:  # build 69 (item 84)
            fb = e.name in fallback
            out["fallback_only"] = fb
            out["needs_confirm"] = mainmodel.confirm_info(e, fallback, mainmodel.last_test(self, e.name)) is not None
        return out

    def reasoning_view(self, entry, adv: dict | None = None) -> dict:
        """The Reasoning level for the pickers: whether this model has the option, the saved choice (None means automatic), the level a run
        would use now, whether that is the model's own level, and `general`, the level of models without their own (build 121)."""
        adv = self.config.advanced() if adv is None else adv
        choice = self.config.reasoning_for(entry.name, adv) if entry is not None else adv["reasoning_level"]
        ok = entry is not None and reasoning.supported(entry)
        level = reasoning.resolve(entry, choice) if ok else "default"
        return {"supported": ok, "mode": entry.reasoning if ok else "none", "choice": choice, "level": level,
                "label": reasoning.LABELS[level], "own": entry is not None and entry.name in adv["reasoning_levels"],
                "general": adv["reasoning_level"] or reasoning.DEFAULT_LEVEL,
                "text": clean(reasoning.describe(entry.reasoning, level, entry.max_tokens)) if ok else "",
                "options": [{"value": v, "label": reasoning.LABELS[v]} for v in reasoning.LEVELS]}

    def snapshot(self) -> dict:
        reg, err, _path = self.registry()
        settings = self.settings_for()
        mainmodel.sync_saved(self)  # the main model is one saved setting shared by every copy that uses this config home
        fb = mainmodel.fallback_names(self.config, reg)
        nxt = mainmodel.next_run(self, reg)
        shown = {self.model, nxt["name"]}  # the picker never offers a fallback-only model, except the one already in use
        adv = self.config.advanced()
        pcs = self.pair_names() if any(e.pair for e in reg.values()) else {}
        levels = {}  # build 121: the level of every model that has the option (reasoning_view without the parts that are the same for all)
        for n, e in reg.items():
            if reasoning.supported(e):
                view = self.reasoning_view(e, adv)
                levels[n] = {k: view[k] for k in ("level", "label", "own", "text")}
        with self.lock:
            snap = {
                "version": __version__, "build": brand.BUILD, "product": brand.PRODUCT_NAME,
                "running": self.run_id is not None or self.pending_resume, "pending_resume": self.pending_resume, "run": self.run_id,
                "model": self.model, "models": [self.model_summary(e, fb, pcs) for n, e in reg.items() if n not in fb or n in shown],
                "fallback_models": [self.model_summary(e, fb, pcs) for n, e in reg.items() if n in fb and n not in shown],
                "model_labels": display_names(reg),  # build 121: what the screens call the models that have a display name
                "next_model": nxt, "main_problem": "" if self.model else clean(getattr(self, "main_problem", "")),
                "main_notice": clean(getattr(self, "main_notice", "")),
                "reasoning": self.reasoning_view(reg.get(self.model), adv), "model_reasoning": levels,
                "workspace": str(self.workspace),
                "profile": settings.profile if settings else "safe",
                "braveheart": self.braveheart or bool(settings and settings.braveheart),
                "approve_installs": bool(self.approve_installs and self.braveheart),
                "bh_lines": self.lines_view(),
                "windows_admin": windows_admin.status(
                    self, braveheart=self.braveheart or bool(settings and settings.braveheart)).view(),
                "braveheart_source": "session" if self.braveheart else ("config" if settings and settings.braveheart else ""),
                "private": bool(settings and settings.private_mode),
                "sandbox": {"setting": settings.sandbox if settings else "on", **sandbox_status(settings.sandbox_network if settings else "block", fresh=False)},
                "banner": [clean(x) for x in banner_lines(settings)] if settings else [],
                "integrity": [clean(x) for x in self.integrity],
                "tuning_line": self.tuning_text,
                "ui": self.config.ui(),
                "plan": dict(self.plan),
                "plan_chat": getattr(self, "plan_chat", ""),
                "pending_confirms": self.broker.pending_payloads(),
                "queue": self.runner.queue_view() if getattr(self, "runner", None) is not None else [],
                "question": self.runner.checkin_view() if getattr(self, "runner", None) is not None else None,
                "tools": self.tools(),
                "last_run": self.last_run,
                "chat": self.chats.current_id,
                "camera": self.camera.view() if getattr(self, "camera", None) else {"on": False, "source": ""},
            }
            proj = self.projects.active()
            snap["project"] = {"id": proj["id"], "name": proj["name"]} if proj else None
            if proj and proj.get("machine"):  # build 125: the chat page says where this project works
                snap["project"].update(machine=proj["machine"], machine_folder=proj.get("machine_folder") or "")
            # build 81: the step counter and the live files line, for a page opened in the middle of a run (None when no run works)
            try:
                snap["progress"] = self.runner.progress_view(self.run_id) if getattr(self, "runner", None) is not None else None
            except Exception:
                snap["progress"] = None
        if err:
            snap["registry_error"] = err
        try:  # build 41: what the tool servers add to every message (a warning when it is a lot)
            from .mcp_api import budget_for
            snap["mcp_budget"] = budget_for(self)
        except Exception:
            snap["mcp_budget"] = None
        remote = None
        for key, fn in list(SNAPSHOT_EXTRAS.items()):
            if key in snap or key in SNAPSHOT_RESERVED:
                continue
            if key in SNAPSHOT_LOCAL_ONLY:
                if remote is None:
                    try:
                        from . import localaccess
                        remote = localaccess.physically_remote(self)
                    except Exception:
                        remote = True  # any doubt reads as remote
                if remote:
                    continue
            snap[key] = _run_extra(key, fn, self)
        return snap

    def about(self) -> dict:
        out = {"lines": brand.about_lines(__version__, brand.BUILD), "version": __version__, "build": brand.BUILD,
               "product": brand.PRODUCT_NAME, "python": platform.python_version(), "platform": platform.platform()}
        out["trusted"] = trusted_status(self)
        info = getattr(self, "tls_info", None)
        if info is not None:  # build 38: the network listener serves HTTPS; people compare this fingerprint once
            names = [n for n in info.names if n != "localhost"]
            port = getattr(self, "port", 0)
            out["https"] = {"fingerprint": info.fingerprint, "thumbprint": info.thumb_sha1, "names": names, "addresses": list(info.addresses),
                            "urls": [f"https://{n}:{port}/" for n in names + list(info.addresses)]}
        return out

    # ---- shutdown ----------------------------------------------------------------------------------
    def shutdown(self) -> None:
        """Window closed or server stopping: pending confirms resolve as deny, the run is canceled."""
        from . import eyes_api, models_api
        eyes_api.shutdown(self)  # Eyes goes off when the app closes
        models_api.shutdown(self)  # the camera, the Clip key and the broker's timers
        host = getattr(self, "_share_host", None)
        if host is not None:
            host.stop()  # also stops an engine this program woke for the paired computers
        self.runner.cancel()
        self.broker.shutdown()
        self.runner.join(5.0)
        mcp = getattr(self, "_mcp", None)
        if mcp is not None:
            mcp.shutdown()  # every MCP server process and its children
        notifier = getattr(self, "notifier", None)
        if notifier is not None:
            notifier.shutdown()  # the notice sender thread
        phone = getattr(self, "_phone", None)
        if phone is not None:
            phone.shutdown()  # the Telegram poller and sender
        remote = getattr(self, "_remote", None)
        if remote is not None:
            remote.shutdown()  # every ssh process a remote tool started


def check_phrase(phrase: object) -> bool:
    import hmac
    return isinstance(phrase, str) and hmac.compare_digest(
        phrase.encode("utf-8", "replace"), BRAVEHEART_PHRASE.encode("utf-8"))
