"""Runs worker tasks for the MCP server.

A task goes through the same setup as one started in the app (`trigami.session`): the saved policy
files for the project, the OS sandbox, the path guard, the hard-deny set and the audit log. The
caller supplies the task text, a project NAME and optionally a model and a step count. It supplies
nothing else: there is no argument that reaches a safety setting.

A step that needs approval is refused (nobody is at a prompt), recorded, and reported back so the
caller can tell the user. Steps the user's own settings already allow run as usual.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import time
import uuid
from pathlib import Path

from .. import evidence, growth, nested, redact, workplace
from ..audit import summarize_args
from ..cli import clean
from ..config import ConfigError, load_settings
from ..evidence import (  # noqa: F401  (the snapshot names stay importable from here)
    SKIP_DIRS, SNAPSHOT_DEPTH_LIMIT, SNAPSHOT_FILE_LIMIT, SNAPSHOT_FOLDER_LIMIT, _is_reparse_point, diff_snapshots,
    find_test_summary, snapshot,
)
from ..registry import RegistryError, load_registry
from ..runlock import RunLock
from ..session import effective_settings, make_agent, memory_block, open_session, tune_session
from ..track import DEFAULT_COMPACT_AT
from ..tuning import is_local_host
from . import settings as wsettings

MAX_TASK_CHARS = 100_000
MAX_FINAL_CHARS = 12_000
MAX_KEPT_JOBS = 20
MAX_APPROVALS = 20
MAX_ACTIVITY = 25
HARD_STOP_S = 20.0  # after a cancel (or the owner's time limit), how long a model call may keep running
RETRY_AFTER_S = 30
DIGEST_ANSWER_CHARS = 600
DIGEST_FILES = 20
DIGEST_APPROVAL_LINES = 5
MAX_GOAL_CHARS = 20_000

class WorkerError(Exception):
    """A problem worded for the caller. `code` is machine-readable ('busy', 'off', 'bad_input', ...)."""

    def __init__(self, code: str, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.code, self.message, self.retry_after = code, message, retry_after

    def as_dict(self) -> dict:
        out = {"error": self.code, "message": self.message}
        if self.retry_after is not None:
            out["retry_after_seconds"] = self.retry_after
        return out


# ---- one task -----------------------------------------------------------------------------------------
class Job:
    def __init__(self, task_id: str, task: str, project: dict, model: str, max_steps: int, caller: str) -> None:
        self.id = task_id
        self.task, self.project, self.model, self.max_steps, self.caller = task, project, model, max_steps, caller
        self.started = time.time()
        self.finished: float | None = None
        self.state = "running"  # running | done | canceled | failed
        self.result: dict | None = None
        self.done = threading.Event()
        self.agent = None
        self.cancel_requested = threading.Event()
        self.approvals: list[dict] = []
        self.tool_counts: dict[str, int] = {}
        self.activity: list[str] = []
        self.written: list[str] = []
        self.tidied = ""  # the run's 'Tidied up: ...' line
        self.steps_seen = 0
        self.limit = None
        self.tests = ""  # the last test summary line a shell command that ran printed
        self.session = None  # the open session while the run thread works; its provider is closed by a hard stop
        self.machine = ""  # build 125: the machine the project is on
        self.remote_browse = None  # build 51: the bridge to the app's browser extension, closed when the task ends
        self.waiting = ""  # set while the model call has had no answer for a while (the engine is waking up)

    def cancel(self) -> None:
        self.cancel_requested.set()
        agent = self.agent
        if agent is not None:
            agent.cancel()
        # A cancel is only looked at between model calls. A call that never answers (an engine that stopped
        # responding, a connection that trickles bytes) would hold the run lock until the process ends, so after a
        # grace period the provider's connection is closed under it and the blocked call fails at once.
        if self.session is not None and not self.done.is_set():
            hard = threading.Timer(HARD_STOP_S, self._hard_stop)
            hard.daemon = True
            hard.start()

    def _hard_stop(self) -> None:
        if self.done.is_set():
            return
        try:
            self.session.provider.close()
            self.session.toolbox.close_browser()
        except Exception:
            pass

    def status_dict(self, detail: bool = False) -> dict:
        out = {"task_id": self.id, "state": self.state, "project": self.project["name"], "model": self.model,
               "elapsed_seconds": int((self.finished or time.time()) - self.started), "steps_so_far": self.steps_seen}
        if self.state == "running":
            out["last_activity"] = list(self.activity[-3:])
            if self.waiting:
                out["waiting_note"] = self.waiting
            if self.approvals:
                out["approvals_needed_so_far"] = len(self.approvals)
        elif self.result is not None:
            if detail:
                out["result"] = self.result
            else:
                return self.digest()
        return out

    def digest(self) -> dict:
        """The short reply: what a caller needs to decide, not the whole record. `detail: true` has the rest."""
        r = self.result or {}
        text = r.get("final_answer", "")
        more = len(text) - DIGEST_ANSWER_CHARS
        out = {"task_id": self.id, "state": self.state, "outcome": r.get("outcome"), "agent_status": r.get("agent_status"),
               "steps": r.get("steps"), "elapsed_seconds": int((self.finished or time.time()) - self.started)}
        names = {}
        for kind, files in (r.get("files_changed") or {}).items():
            if files:
                names[kind] = files[:DIGEST_FILES] + ([f"... and {len(files) - DIGEST_FILES} more"] if len(files) > DIGEST_FILES else [])
        out["files_changed"] = names
        if r.get("tidied"):
            out["tidied"] = r["tidied"]
        if r.get("tests"):
            out["tests"] = r["tests"]
        lines: dict[str, int] = {}
        for a in self.approvals:
            line = f"{a.get('tool', '')}: {a.get('why', '')}"[:140]
            lines[line] = lines.get(line, 0) + 1
        refused = {"count": len(self.approvals)}
        if lines:
            refused["lines"] = [f"{k} (x{v})" if v > 1 else k for k, v in list(lines.items())[:DIGEST_APPROVAL_LINES]]
            if len(lines) > DIGEST_APPROVAL_LINES:
                refused["lines"].append(f"... and {len(lines) - DIGEST_APPROVAL_LINES} more kinds")
        out["approvals_refused"] = refused
        out["final_answer"] = text[:DIGEST_ANSWER_CHARS] + (f" [... {more} more characters]" if more > 0 else "")
        out["note"] = ("Local-model output: check the changed files. "
                       + ("Refused steps need the user's approval; tell them. " if self.approvals else "")
                       + "Pass detail: true to task_status for the full record.")
        return out


class JobRun:
    """A long job started over MCP (build 27): one `JobLoop` on its own thread. The loop's packet is the record."""

    def __init__(self, job_id: str, goal: str, project: dict, model: str, caller: str) -> None:
        self.id, self.goal, self.project, self.model, self.caller = job_id, goal, project, model, caller
        self.started = time.time()
        self.finished: float | None = None
        self.loop = None
        self.runner = None
        self.packet = None
        self.snapshot: dict | None = None
        self.error = ""
        self.done = threading.Event()
        self.cancel_requested = threading.Event()
        self.approvals: list[dict] = []
        self.notes: list[str] = []
        self.activity: list[str] = []
        self.waiting = ""  # a command is waiting for a Windows admin prompt (build 38a)
        self.run_timer: RunTimer | None = None  # build 82: the time limit of the run that is going now

    def cancel(self) -> None:
        self.cancel_requested.set()
        loop = self.loop
        if loop is not None:
            loop.cancel()


class RunTimer:
    """Build 82 (NEXT_BUILD 199): the owner's per-run time limit for one job run. A run that never earned a raise gets exactly
    `owner_minutes`. A run whose step limit grew above `base_steps` gets `owner_minutes * new/base` from its start, never past
    what the job has left (`job_left_minutes`, taken at the start of the run) and never below the owner's own minutes. A raise
    in the middle of the run restarts the timer with the time that remains. `unit` is seconds per minute (tests make it tiny)."""

    def __init__(self, owner_minutes: float, base_steps: int, cancel, job_left_minutes: float | None = None, *,
                 unit: float = 60.0, timer=threading.Timer, clock=time.monotonic) -> None:
        self.owner_s = float(owner_minutes) * unit
        self.base = max(1, int(base_steps))
        self.left_s = None if job_left_minutes is None else max(0.0, float(job_left_minutes)) * unit
        self._cancel, self._timer_cls, self._clock = cancel, timer, clock
        self._lock = threading.Lock()
        self._timer = None
        self._t0 = 0.0
        self._ended = False

    def total_s(self, steps: int) -> float:
        """Seconds the whole run may take when its step limit is `steps`."""
        if int(steps) <= self.base:
            return self.owner_s
        scaled = self.owner_s * int(steps) / self.base
        if self.left_s is not None:
            scaled = min(scaled, self.left_s)
        return max(self.owner_s, scaled)

    def _arm(self, seconds: float) -> None:
        t = self._timer_cls(max(0.0, seconds), self._cancel)
        t.daemon = True
        self._timer = t
        t.start()

    def start(self) -> None:
        with self._lock:
            self._t0 = self._clock()
            self._arm(self.owner_s)

    def raised(self, steps: object) -> None:
        """The run's step limit is now `steps`: give the timer the matching total, counted from the start of the run."""
        try:
            n = int(steps)
        except (TypeError, ValueError):
            return
        with self._lock:
            if self._ended or self._timer is None or n <= self.base:
                return
            self._timer.cancel()
            self._arm(self.total_s(n) - (self._clock() - self._t0))

    def stop(self) -> None:
        with self._lock:
            self._ended = True
            if self._timer is not None:
                self._timer.cancel()


class WorkerEngine:
    def __init__(self, home: Path, *, caller: str, client: str = "", models_arg: str | None = None,
                 trust_env: bool = True, inherited_depth: int | None = None) -> None:
        self.home = Path(home)
        self.caller, self.client = caller, client
        self.models_arg = models_arg
        self.trust_env = trust_env
        self.inherited_depth = nested.depth() if inherited_depth is None else inherited_depth
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._active: Job | None = None
        self._jobruns: dict[str, JobRun] = {}
        self._jobrun: JobRun | None = None  # the latest job of this server session
        self._runlock = RunLock(self.home)

    # ---- what the caller may see -------------------------------------------------------------------
    def _settings(self) -> wsettings.WorkerSettings:
        try:
            return wsettings.load(self.home)
        except wsettings.WorkerSettingsError as exc:
            raise WorkerError("settings", f"Trigami's worker settings file is damaged: {clean(exc)}") from None

    def _registry(self, settings) -> tuple[dict, Path]:
        path = self._registry_path(settings)
        if path is None:
            raise WorkerError("no_models", "Trigami has no usable models file. Add a model in the Trigami app "
                                           "(Settings > Models), or pass an absolute --models PATH in the server command.")
        try:
            return load_registry(path), path
        except RegistryError as exc:
            print(f"trigami worker: models file problem: {clean(exc)[:300]}", file=sys.stderr)
            raise WorkerError("no_models", "Trigami could not read its models file. The owner can check it in the Trigami app (Settings > Models).") from None

    def _registry_path(self, settings) -> Path | None:
        """Never the caller's current folder: a project the caller works in could plant a models file.
        The owner's setting wins over what the launch command says; a relative path is not accepted."""
        for raw in (settings.models_path, self.models_arg, os.environ.get("TRIGAMI_MODELS")):
            if raw:
                path = Path(raw)
                return path if path.is_absolute() else None
        install = Path(__file__).resolve().parent.parent.parent
        for base in (self.home, install):
            for name in ("models.toml", "models.json"):
                if (base / name).is_file():
                    return base / name
        return None

    @staticmethod
    def _model_allowed(entry, settings) -> bool:
        local = bool(getattr(entry, "pair", "")) or (is_local_host(entry.base_url) and not entry.hosted
                                                      and not entry.api_key_env)  # a model with a key is a paid or remote one
        return local or settings.allow_cloud_models

    def list_models(self) -> dict:
        settings = self._settings()
        reg, _path = self._registry(settings)
        skip = self._skip_names(reg)
        rows = [{"name": e.name, "context_window": e.context_window, "tool_mode": e.tool_mode}
                for e in reg.values() if self._model_allowed(e, settings) and e.name not in skip]
        default = self._default_model(settings, reg)
        return {"models": rows, "default": default,
                "note": "Models that run in the cloud are listed only if the Trigami owner allowed them."}

    def _skip_names(self, reg) -> set[str]:
        """Sign-in, CLI and backup models the owner has not confirmed on Trigami's own screen: a worker never gets one by default or by name,
        because it would spend the owner's Claude or ChatGPT plan (build 69, review)."""
        from ..ui import mainmodel
        from ..ui.store import GuiConfig
        try:
            return mainmodel.untrusted(GuiConfig(self.home), reg)
        except Exception:
            return {n for n, e in reg.items() if mainmodel.is_signin(e)}

    def _default_model(self, settings, reg) -> str:
        from ..ui.store import GuiConfig
        skip = self._skip_names(reg)
        for name in (settings.default_model, GuiConfig(self.home).load().get("model")):
            if isinstance(name, str) and name in reg and name not in skip and self._model_allowed(reg[name], settings):
                return name
        return next((n for n, e in reg.items() if n not in skip and self._model_allowed(e, settings)), "")

    def _projects(self, settings) -> list[dict]:
        from ..ui.projects import ProjectStore
        try:
            allp = ProjectStore(self.home).all()
        except Exception:
            raise WorkerError("projects", "Trigami could not read its project list. Try again in a moment.") from None
        return [p for p in allp if not settings.projects or p["id"] in settings.projects]

    def list_projects(self) -> dict:
        settings = self._settings()
        from ..ui.projects import ProjectStore
        try:
            active = ProjectStore(self.home).active_id()
        except Exception:
            active = ""
        default = settings.default_project
        rows = [{"name": p["name"], "id": p["id"], "description": p["description"],
                 "default": (p["id"] == default or p["name"] == default) if default else p["id"] == active}
                for p in self._projects(settings)]
        return {"projects": rows,
                "note": "Only projects set up in Trigami can be used. Folders cannot be named by the caller."}

    def _resolve_project(self, settings, key: str) -> dict:
        from ..ui.projects import check_folder
        projects = self._projects(settings)
        wanted = key or settings.default_project
        if wanted:
            hits = [p for p in projects if p["id"] == wanted] or [p for p in projects if p["name"].lower() == wanted.lower()]
            if not hits:
                raise WorkerError("unknown_project", f"No Trigami project named '{clean(wanted)[:60]}'. "
                                                     "Call list_projects for the names you can use.")
            if len(hits) > 1:
                raise WorkerError("unknown_project", f"More than one project is named '{clean(wanted)[:60]}'. Use its id.")
            proj = hits[0]
        else:
            from ..ui.projects import ProjectStore
            try:
                active = ProjectStore(self.home).active()
            except Exception:
                active = None
            proj = next((p for p in projects if active and p["id"] == active["id"]), None)
            if proj is None:
                raise WorkerError("unknown_project", "No project was given and no default project is set. "
                                                     "Call list_projects and pass one of its names.")
        folder, problem = check_folder(proj["path"], self.home)
        if problem:
            raise WorkerError("bad_project", f"Project '{proj['name']}' cannot be used: {problem}")
        return {**proj, "path": str(folder)}

    # ---- start ----------------------------------------------------------------------------------------------
    def start(self, task: object, project: object = None, model: object = None, max_steps: object = None) -> Job:
        if self.inherited_depth >= 1:
            raise WorkerError("nested", nested.refusal_text())
        if not isinstance(task, str) or not task.strip():
            raise WorkerError("bad_input", "task must be a non-empty string")
        if len(task) > MAX_TASK_CHARS:
            raise WorkerError("bad_input", f"task is too long (limit {MAX_TASK_CHARS} characters)")
        if project is not None and not isinstance(project, str):
            raise WorkerError("bad_input", "project must be a project name from list_projects")
        if model is not None and not isinstance(model, str):
            raise WorkerError("bad_input", "model must be a model name from list_models")
        settings = self._settings()
        if max_steps is not None and (isinstance(max_steps, bool) or not isinstance(max_steps, int) or max_steps < 1):
            raise WorkerError("bad_input", "max_steps must be a whole number of at least 1")
        reg, reg_path = self._registry(settings)
        proj = self._resolve_project(settings, (project or "").strip())
        name = (model or "").strip() or self._default_model(settings, reg)
        entry = reg.get(name)
        if entry is None or name in self._skip_names(reg) or not self._model_allowed(entry, settings):
            raise WorkerError("unknown_model", f"No usable model named '{clean(name)[:60]}'. Call list_models for the names you can use.")
        from ..ui.store import GuiConfig
        adv = GuiConfig(self.home).advanced()
        steps = min(max_steps if max_steps is not None else adv["max_steps"], settings.max_steps_cap)

        with self._lock:
            if self._active is not None and not self._active.done.is_set():
                raise WorkerError("busy", f"Trigami is already running task {self._active.id} for this caller. "
                                          "Wait for it, or cancel it with cancel_task.", RETRY_AFTER_S)
            if self._job_busy():
                raise WorkerError("busy", f"Trigami is running job {self._jobrun.id} for this caller. "
                                          "Wait for it, or cancel it with cancel_task.", RETRY_AFTER_S)
            if settings.refuse_when_app_open and self._app_open():
                raise WorkerError("busy", "The Trigami app window is open and the owner asked workers to wait "
                                          "while it is. Try again later.", RETRY_AFTER_S)
            if not self._runlock.acquire(f"worker task from {self.caller}"):
                who = self._runlock.owner() or "another program"
                raise WorkerError("busy", f"Trigami is busy with a task from {clean(who)[:80]}. Try again when it finishes.",
                                  RETRY_AFTER_S)
            job = Job(uuid.uuid4().hex[:12], task, proj, entry.name, steps, self.caller)
            try:
                session = self._open(job, entry, reg, reg_path, proj, settings)
            except WorkerError:
                self._runlock.release()
                raise
            except Exception:
                self._runlock.release()
                raise WorkerError("setup", "Trigami could not set up the task.") from None
            self._active = job
            self._jobs[job.id] = job
            limit = threading.Timer(settings.max_minutes * 60, job.cancel)  # no task runs forever
            limit.daemon = True
            job.limit = limit
            limit.start()
            for old in [j for j in self._jobs.values() if j.done.is_set()][:-MAX_KEPT_JOBS]:
                self._jobs.pop(old.id, None)
            compact_at = adv["compact_at"] or entry.compact_at or DEFAULT_COMPACT_AT
            threading.Thread(target=self._run, name=f"trigami-worker-{job.id}", daemon=True,
                             args=(job, session, entry, Path(proj["path"]), compact_at, adv, proj.get("instructions", ""))).start()
        return job

    # ---- jobs (build 27 piece 3) -------------------------------------------------------------------------------
    def _job_busy(self) -> bool:
        jr = self._jobrun
        return jr is not None and not jr.done.is_set()

    def start_job(self, goal: object, project: object = None, model: object = None, planner: object = None) -> dict:
        """Plan a long goal and run it milestone by milestone on a thread of this server; returns the job id at once.
        Same project, model and safety rules as a task; every run (and the acceptance command after it) opens its own
        session under the saved settings, holds the run lock for itself only, and a step that needs approval is
        refused as always. Check-ins do not apply: nobody is at a prompt."""
        if self.inherited_depth >= 1:
            raise WorkerError("nested", nested.refusal_text())
        if not isinstance(goal, str) or not goal.strip():
            raise WorkerError("bad_input", "goal must be a non-empty string")
        if len(goal) > MAX_GOAL_CHARS:
            raise WorkerError("bad_input", f"goal is too long (limit {MAX_GOAL_CHARS} characters)")
        if project is not None and not isinstance(project, str):
            raise WorkerError("bad_input", "project must be a project name from list_projects")
        if model is not None and not isinstance(model, str):
            raise WorkerError("bad_input", "model must be a model name from list_models")
        from ..job.planner import JOB_PLANNERS
        if planner is not None and planner not in JOB_PLANNERS:
            raise WorkerError("bad_input", "planner must be local, signin or api")
        from ..job import gitops
        if gitops.find_git() is None:
            raise WorkerError("no_git", gitops.NO_GIT)
        settings = self._settings()
        reg, reg_path = self._registry(settings)
        proj = self._resolve_project(settings, (project or "").strip())
        name = (model or "").strip() or self._default_model(settings, reg)
        entry = reg.get(name)
        if entry is None or name in self._skip_names(reg) or not self._model_allowed(entry, settings):
            raise WorkerError("unknown_model", f"No usable model named '{clean(name)[:60]}'. Call list_models for the names you can use.")
        ws = Path(proj["path"])
        try:
            workplace.no_job(self.home, ws)
            eff = effective_settings(ws, self.home)
        except workplace.CannotStart as exc:  # build 125: words for the user, not a problem with the safety settings
            raise WorkerError("project_on_machine", clean(exc)) from None
        except (ConfigError, ValueError, OSError) as exc:
            print(f"trigami worker: settings problem: {clean(exc)[:300]}", file=sys.stderr)
            raise WorkerError("unsafe_settings", "Trigami's own safety settings stop this project (see the Safety screen "
                                                 "in the app).") from None
        from ..audit import AuditLog
        from ..config import audit_log_path
        from ..job.cli import with_run_lock
        from ..job.headless import SessionRunner, saved_grow_mode
        from ..job.loop import JobLoop
        from ..job.settings import build_planner
        with self._lock:
            if (self._active is not None and not self._active.done.is_set()) or self._job_busy():
                raise WorkerError("busy", "Trigami is already running a task or job for this caller. Wait for it, or cancel it "
                                          "with cancel_task.", RETRY_AFTER_S)
            if settings.refuse_when_app_open and self._app_open():
                raise WorkerError("busy", "The Trigami app window is open and the owner asked workers to wait "
                                          "while it is. Try again later.", RETRY_AFTER_S)
            jr = JobRun(uuid.uuid4().hex[:12], goal.strip(), proj, entry.name, self.caller)
            audit = AuditLog(audit_log_path(self.home), {"via": "mcp", "caller": self.caller, "client": clean(self.client)[:80],
                                                         "job_id": jr.id, "workspace": str(ws.resolve())})
            adv = self._adv()
            open_fn = with_run_lock(lambda: self._open_job_session(jr, entry, reg, reg_path, ws, settings),
                                    self._runlock, f"worker job from {self.caller}", canceled=jr.cancel_requested.is_set)
            runner = SessionRunner(open_fn, trust_env=self.trust_env, compact_at=adv["compact_at"] or entry.compact_at or DEFAULT_COMPACT_AT,
                                   instructions=proj.get("instructions", ""),
                                   on_event=lambda kind, data: self._on_job_event(jr, kind, data),
                                   agent_kwargs={"caller": f"worker:{self.caller}", "job": jr.id, "project": proj["name"]})
            planner = build_planner(reg, entry, self.home, private=bool(eff.private_mode),
                                    cloud_allowed=bool(settings.allow_cloud_models), trust_env=self.trust_env,
                                    note=lambda text: jr.notes.append(clean(text)[:300]), override=planner)
            # No check-in hook on purpose: the worker is headless, so a job started over MCP never pauses between
            # milestones, whatever the project's job_checkins says (the caller's own agent is the one watching it).
            loop = JobLoop(ws, None, planner, lambda kind, data: self._job_loop_event(jr, kind, data), audit,
                           run_test=runner.run_test, cancel_run=runner.cancel)
            if hasattr(planner, "set_usage"):  # build 81: planning calls go to the usage ledger under this project
                planner.set_usage(self.home, proj["name"], job=jr.id, caller=f"worker:{self.caller}", project_id=str(proj.get("id") or ""))

            def run_once(task, context, plan, base):
                # The owner's limit holds for each run; a run whose step limit earned a raise gets the matching share of
                # time (never past what the job has left), see RunTimer.
                timer = RunTimer(settings.max_minutes, loop.run_limit(), runner.cancel_active, self._job_left_minutes(loop))
                jr.run_timer = timer
                timer.start()
                try:
                    return runner.run_once(task, context, plan, base)
                finally:
                    timer.stop()
                    jr.run_timer = None
            loop.run_once = run_once
            loop.on_grow = lambda text, _p=proj["name"]: self._job_grew(_p, text)
            from .. import stack as stack_mod  # nobody is at a prompt: the tools already installed are used
            loop.stack_hook = stack_mod.job_hook(ws, ask=lambda tool, args, reason: False, worker=True,
                                                 emit=lambda text: jr.notes.append(clean(text)[:300]), audit=audit)
            runner.bind(loop)
            loop.owner_run_cap = settings.max_steps_cap  # build 79: a worker run never grows past the owner's cap
            loop.grow_mode = saved_grow_mode(self.home)
            loop.unmetered = growth.is_unmetered(entry)  # build 85: no ceiling of ours on a model that costs nothing per call (the owner caps above still hold)
            jr.loop, jr.runner = loop, runner
            caps = {"steps_per_run": min(growth.JOB_RUN_START, settings.max_steps_cap)}
            self._jobruns[jr.id] = jr
            self._jobrun = jr
            for old in [j for j in self._jobruns.values() if j.done.is_set()][:-MAX_KEPT_JOBS]:
                self._jobruns.pop(old.id, None)
            threading.Thread(target=self._run_job, name=f"trigami-worker-job-{jr.id}", daemon=True,
                             args=(jr, caps)).start()
        return {"job_id": jr.id, "state": "planning", "project": proj["name"], "model": entry.name,
                "note": "Check progress with job_status. Cancel with cancel_task (pass the job_id)."}

    def _adv(self) -> dict:
        from ..ui.store import GuiConfig
        return GuiConfig(self.home).advanced()

    def _open_job_session(self, jr, entry, reg, reg_path, ws: Path, settings):
        """A fresh session for one run or one acceptance command of a job: the same setup as `_open`."""
        confirm = self._make_confirm(jr, settings.approval)
        try:
            workplace.no_job(self.home, ws)  # again: the project can be moved to a machine while the job runs
            eff = effective_settings(ws, self.home)
            if load_settings(ws, self.home).braveheart and not settings.allow_braveheart:
                raise WorkerError("unsafe_settings", "Braveheart is on in the owner's Trigami settings, so worker tasks are "
                                                     "refused. The owner can allow it for workers in the worker settings.")
            session = open_session(entry=entry, registry=reg, reg_path=reg_path, workspace=ws, home=self.home, settings=eff,
                                   confirm=confirm, trust_env=self.trust_env, braveheart=False, reasoning=self._adv_reasoning(entry.name),
                                   recall=False)  # build 64: the answer goes back to a calling agent, which may be a cloud model
        except workplace.CannotStart as exc:
            raise WorkerError("project_on_machine", clean(exc)) from None
        except (ConfigError, ValueError, OSError) as exc:
            print(f"trigami worker: settings problem: {clean(exc)[:300]}", file=sys.stderr)
            raise WorkerError("unsafe_settings", "Trigami's own safety settings stop this project (see the Safety screen "
                                                 "in the app).") from None
        session.audit.context.update({"via": "mcp", "caller": self.caller, "client": clean(self.client)[:80], "task_id": jr.id,
                                      "job_id": jr.id})
        self._browse_rule(session, settings)
        self._worker_alerts(session, jr)
        return session

    @staticmethod
    def _worker_alerts(session, job) -> None:
        """Build 38a: nobody is at a prompt in worker mode, so a Windows admin prompt gets no card; the status says what the
        task is waiting for (`waiting_note`), and the command's own timeout applies."""
        from .. import adminalert

        def on_wait(active: bool) -> None:
            job.waiting = clean(adminalert.waiting_note()) if active else ""
        session.toolbox.admin = adminalert.Alerts(ask=None, on_wait=on_wait, worker=True)

    def _run_job(self, jr, caps: dict) -> None:
        try:
            jr.packet = jr.loop.start(jr.goal, jr.model, caps, job_id=jr.id)
        except Exception as exc:  # the loop reports its own failures; this is the last net
            jr.error = f"The job stopped unexpectedly ({type(exc).__name__})."
        finally:
            try:
                from ..usage import record_manager
                record_manager(self.home, job=jr.id, caller=f"worker:{self.caller}", project=jr.project["name"], model=jr.model,
                               goal_chars=len(jr.goal), packet_chars=0, project_id=str(jr.project.get("id") or ""))
            except Exception:
                pass
            jr.finished = time.time()
            jr.done.set()

    def _job_loop_event(self, jr, kind: str, data: dict) -> None:
        if kind == "job":
            jr.snapshot = data
        elif kind == "note":
            from ..job.loop import TESTING_AFTER, TESTING_BEFORE
            if str(data.get("message", "")).startswith("The job's limit was raised"):
                return  # job_status reports it as `growth_note`; it must not push the planner's own notes out of the tail
            if data.get("message") in (TESTING_BEFORE, TESTING_AFTER):
                return  # progress only: how the tests ended is a note of its own
            jr.notes.append(clean(data.get("message", ""))[:300])
            del jr.notes[:-MAX_ACTIVITY]

    @staticmethod
    def _job_left_minutes(loop) -> float | None:
        """Minutes the job has left at this moment (its limit minus what it spent, counting the time since the last tick)."""
        try:
            p = loop.packet
            since = max(0.0, loop.clock() - loop._last_tick) / 60.0
            return max(0.0, float(loop.limits()[1]) - float(p.spent["minutes"]) - since)
        except Exception:
            return None

    def _job_grew(self, project: str, text: str) -> None:
        """Build 82 (NEXT_BUILD 200): the one "A job got more room" notice, from this worker process, through a Notifier that
        has no app window (headless_notifier). The per-kind switch is respected inside job_grew; nothing else is sent."""
        from ..notify.notifier import headless_notifier
        headless_notifier(self.home).job_grew(project, text)

    def _on_job_event(self, jr, kind: str, data: dict) -> None:
        if kind == "limit_raised":
            timer = jr.run_timer
            if timer is not None:
                timer.raised(data.get("to"))
        if kind == "tool":
            out = redact.scrub(clean(data.get("output", ""))).replace("\n", " ")[:100]
            jr.activity.append(f"{clean(data.get('name', ''))[:80]} -> {data.get('status', '')}: {out}")
            del jr.activity[:-MAX_ACTIVITY]

    def job_status(self, job_id: object = None, project: object = None) -> dict:
        """The state of a job: its milestone table, what it has spent against its caps and the last digest. A job
        of this server session is read live; any other (or a finished one) from the project's job file."""
        from ..job import packet as pk
        from ..job.headless import saved_grow_mode
        if job_id is not None and not isinstance(job_id, str):
            raise WorkerError("bad_input", "job_id must be the id start_job returned")
        if project is not None and not isinstance(project, str):
            raise WorkerError("bad_input", "project must be a project name from list_projects")
        jr = self._jobruns.get(job_id) if job_id else (None if project else self._jobrun)
        live = False
        proj = None
        if jr is not None:
            live = not jr.done.is_set()
            proj = jr.project
            snap = dict(jr.snapshot) if jr.snapshot else {
                "id": jr.id, "goal": jr.goal[:300], "state": "planning", "model": jr.model, "milestones": [], "current": 0,
                "spent": dict(pk.DEFAULT_SPENT), "caps": dict(pk.DEFAULT_CAPS), "reason": jr.error, "last_digest": ""}
        else:
            proj = self._resolve_project(self._settings(), (project or "").strip())
            try:
                packet = pk.load(proj["path"])
            except pk.PacketError as exc:
                raise WorkerError("bad_job", clean(exc)) from None
            if packet is None or (job_id and packet.id != job_id):
                raise WorkerError("unknown_job", "No job with that id in this project. Start one with start_job.")
            snap = packet.snapshot()
        spent, caps = snap.get("spent", {}), dict(snap.get("caps", {}))
        lim = snap.get("limits")
        if not lim and caps.get("max_total_steps") is not None:  # read from the file: work out what the job may use now
            try:
                try:
                    um = growth.is_unmetered(self._registry(self._settings())[0].get(snap.get("model") or ""))
                except Exception:
                    um = False
                st, mi = growth.job_limits(pk.clean_caps(caps), snap.get("growth"), saved_grow_mode(self.home), um)
                lim = {"steps": st, "minutes": mi}
            except Exception:
                lim = None
        if lim:
            minutes = lim.get("minutes")
            caps["max_total_steps"] = lim.get("steps")
            caps["max_minutes"] = int(minutes) if isinstance(minutes, float) and minutes == int(minutes) else minutes
        state = snap.get("state", "")
        if state in pk.LIVE_STATES and not live:
            state = "stopped"  # the file says running, but no loop of this server is on it
        cur = snap.get("current", -1)
        out = {"job_id": snap.get("id", job_id or ""), "state": state, "live": live, "project": proj["name"],
               "goal": clean(snap.get("goal", "")), "model": snap.get("model", ""),
               "milestones": [{"title": clean(m["title"]), "state": m["state"], "tries": m["tries"], "commit": m["commit"]}
                              for m in snap.get("milestones", [])],
               "current_milestone": cur + 1 if isinstance(cur, int) and cur >= 0 else None,
               "spent": {"steps": {"used": spent.get("steps", 0), "cap": caps.get("max_total_steps")},
                         "minutes": {"used": round(float(spent.get("minutes", 0)), 1), "cap": caps.get("max_minutes")},
                         "planner_dollars": {"used": round(float(spent.get("planner_dollars", 0)), 4),
                                             "cap": caps.get("planner_dollars")}},
               "last_digest": clean(snap.get("last_digest", ""))}
        reason = snap.get("reason") or (jr.error if jr else "")
        if reason:
            out["reason"] = clean(reason)
        grow_note = (snap.get("growth") or {}).get("note")
        if grow_note:
            out["growth_note"] = clean(grow_note)
        if jr is not None:
            out["planner"] = snap.get("planner") or {}
            out["notes"] = list(jr.notes[-6:])  # one more than before: the job ends with how its tests ran
            if live:
                out["last_activity"] = list(jr.activity[-3:])
                if jr.waiting:
                    out["waiting_note"] = jr.waiting
            if jr.approvals:
                out["approvals_refused"] = len(jr.approvals)
                out["note"] = "Some steps needed the user's approval and were refused. Tell the user."
        return out

    def _app_open(self) -> bool:
        """True when the Trigami window's lock names a live process (the window may or may not be running a task)."""
        try:
            from ..ui.lock import pid_alive, read_lock
            held = read_lock(self.home)
            return bool(held) and pid_alive(held["pid"])
        except Exception:
            return False

    def _open(self, job: Job, entry, reg, reg_path, proj, settings):
        ws = Path(proj["path"])
        confirm = self._make_confirm(job, settings.approval)
        try:
            eff = effective_settings(ws, self.home)
            if load_settings(ws, self.home).braveheart and not settings.allow_braveheart:  # effective_settings drops the flag
                raise WorkerError("unsafe_settings", "Braveheart is on in the owner's Trigami settings, so worker tasks are "
                                                     "refused. The owner can allow it for workers in the worker settings.")
            # Build 77 (W8): no `login_context` here on purpose. This engine runs in the separate `serve-mcp` process, which has no app
            # (no broker, notifier or chat) to build a vault context from, so the browse tool reads as kind "unknown" and a saved login
            # never fills. A worker task that browses through the running app (ui/worker_browse.py) does get kind "worker".
            session = open_session(
                entry=entry, registry=reg, reg_path=reg_path, workspace=ws, home=self.home, settings=eff,
                confirm=confirm, trust_env=self.trust_env, braveheart=False,  # the app's switch is per window
                reasoning=self._adv_reasoning(entry.name), recall=False,  # build 64: the answer goes back to a calling agent (maybe a cloud model)
            )
        except workplace.CannotStart as exc:
            raise WorkerError("project_on_machine", clean(exc)) from None
        except (ConfigError, ValueError, OSError) as exc:
            print(f"trigami worker: settings problem: {clean(exc)[:300]}", file=sys.stderr)
            raise WorkerError("unsafe_settings", "Trigami's own safety settings stop this project (see the Safety screen "
                                                 "in the app).") from None
        session.audit.context.update({"via": "mcp", "caller": self.caller, "client": clean(self.client)[:80],
                                      "task_id": job.id})
        job.remote_browse = self._browse_rule(session, settings, self.home, proj, job.id)
        self._worker_alerts(session, job)
        session.audit.record("worker_task", {"task": job.task[:200], "task_chars": len(job.task),
                                             "task_sha256": hashlib.sha256(job.task.encode("utf-8", "replace")).hexdigest()[:16],
                                             "project": proj["name"], "model": entry.name,
                                             "max_steps": job.max_steps},
                             verdict="allow", auto_allowed=False, reason=f"started by {self.caller} over MCP")
        return session

    @staticmethod
    def _browse_rule(session, settings, home=None, proj=None, job_id: str = ""):
        """The browse tool is for the worker only when the worker's own setting says so; otherwise it is denied and not
        even offered to the model. A worker never uses the person's own browser profile (Edge or Chrome folders). Build 51: with
        the worker setting `browse_extension` on and the project set to a paired browser, the browse tool becomes a call to the
        running Trigami app, which does it under its own policy with every question refused (see ui/worker_browse.py).
        Returns the bridge to close at the end of the task, or None."""
        session.policy.browse_worker = "allow" if settings.allow_browse else "deny"
        session.toolbox.browser.forced_own = True  # a worker never uses the person's own browser profile
        session.toolbox.browser.profile_choice = "own"
        if not settings.allow_browse:
            session.toolbox.specs.pop("browse", None)
            return None
        from .. import extbridge
        if not (getattr(settings, "browse_extension", False) and proj and home and extbridge.choice_id(proj.get("browser_profile"))):
            return None
        from ..tools import ToolSpec
        from .browse_bridge import RemoteBrowse
        remote = RemoteBrowse(home, str(proj.get("id", "")), job_id)
        spec = session.toolbox.specs.get("browse") or session.toolbox.browser._browse_spec()
        policy = session.policy

        def ext_browse(args: dict) -> str:
            out = remote.call(args)
            if remote.read:   # from here on this task's other ways out (web, shell, tool servers) are refused (exfil.worker)
                policy.ext_read_hosts.add("your browser")
            return out
        session.toolbox.specs["browse"] = ToolSpec(spec.name, spec.description, spec.parameters, ext_browse)
        return remote

    def _adv_reasoning(self, name: str):
        from ..ui.store import GuiConfig
        return GuiConfig(self.home).reasoning_for(name)

    def _make_confirm(self, job: Job, mode: str):
        def confirm(tool: str, args: dict, reason: str) -> bool:
            if len(job.approvals) < MAX_APPROVALS:
                job.approvals.append({"tool": clean(tool)[:80], "arguments": summarize_args(str(tool), args),
                                      "why": clean(reason)[:300]})
            if mode == "stop":
                job.cancel()
            return False  # nobody is at a prompt; only the user's own settings can say yes
        return confirm

    # ---- the run thread -----------------------------------------------------------------------------------------
    def _run(self, job: Job, session, entry, ws: Path, compact_at, adv, instructions) -> None:
        status, final, steps = "error", "The run stopped unexpectedly.", 0
        before, complete_before = {}, True
        job.session = session
        place = getattr(session.executor, "place", None)
        job.machine = place.machine if place is not None else ""
        look = snapshot if not job.machine else lambda _ws: ({}, True)  # build 125: the copy on this computer is not the project
        try:
            before, complete_before = look(ws)
            tuning = tune_session(session, trust_env=self.trust_env)
            agent = make_agent(session, tuning, max_steps=job.max_steps, compact_at=compact_at,
                               on_event=lambda kind, data: self._on_event(job, kind, data), instructions=instructions,
                               memory=memory_block(session, tuning),
                               caller=f"worker:{job.caller}", job=job.id, project=job.project["name"], guard_stream=True, origin="mcp")
            job.agent = agent
            agent.extend_budget = False  # build 51: the owner's step cap for callers is a hard limit; no automatic raise
            if job.cancel_requested.is_set():
                agent.cancel()
            result = agent.run(job.task)
            status, final, steps = result.status, result.final, result.steps
            job.tidied = result.tidied
        except Exception as exc:
            final = f"The run stopped: {type(exc).__name__}"
        finally:
            try:
                after, complete_after = look(ws)
                changes = diff_snapshots(before, after)
                tracked = complete_before and complete_after
            except Exception:
                changes, tracked = {"added": [], "modified": [], "deleted": []}, False
            job.finished = time.time()
            job.session = None
            job.steps_seen = steps
            job.result = self._result(job, entry, status, final, steps, changes, tracked, ws)
            job.state = "canceled" if status == "canceled" or job.cancel_requested.is_set() else (
                "done" if status == "done" else "failed")
            try:  # what the manager spent on this job, for the usage dashboard (1.20): lengths only, no text kept
                from ..usage import record_manager
                record_manager(self.home, job=job.id, caller=f"worker:{job.caller}", project=job.project["name"],
                               model=entry.name, goal_chars=len(job.task),
                               packet_chars=len(json.dumps(job.result, default=str)) if job.result else 0,
                               project_id=str(job.project.get("id") or ""))
            except Exception:
                pass
            try:
                session.audit.record("worker_task_end", {"task_id": job.id, "status": status, "steps": steps,
                                                         "approvals_refused": len(job.approvals)},
                                     verdict="allow", auto_allowed=False, reason=f"{self.caller} over MCP")
            except Exception:
                pass
            try:
                session.close()
            except Exception:
                pass
            if job.remote_browse is not None:
                job.remote_browse.close()  # the app drops this task's browser session
            if job.limit is not None:
                job.limit.cancel()
            self._runlock.release()
            job.done.set()

    def _on_event(self, job: Job, kind: str, data: dict) -> None:
        if kind == "model_waiting":
            job.waiting = redact.scrub(clean(data.get("message", "")))[:300]  # build 77 (D.10): nothing registered leaves this process
            return
        if kind in ("model", "tool"):
            job.waiting = ""  # the model answered
        if kind == "model":
            job.steps_seen = int(data.get("step", job.steps_seen) or job.steps_seen)
        elif kind == "tool":
            name = clean(data.get("name", ""))[:80]
            args = data.get("args")
            # build 125: in a project on a machine, what was done on that machine is the work: its files and its test runs
            machine = getattr(job, "machine", "")
            local = evidence.LOCAL_NAME.get(name, name) if machine and evidence.machine_of(name, args) == machine else name
            if local == "shell" and data.get("status") == "ok":  # only a command that really ran can have run tests
                summary = find_test_summary(str(data.get("output", "")))
                if summary:
                    job.tests = summary
            job.tool_counts[name] = job.tool_counts.get(name, 0) + 1
            out = redact.scrub(clean(data.get("output", ""))).replace("\n", " ")[:100]
            job.activity.append(f"{name} -> {data.get('status', '')}: {out}")
            del job.activity[:-MAX_ACTIVITY]
            if local in ("write_file", "edit_file") and isinstance(args, dict) and isinstance(args.get("path"), str) and data.get("status") == "ok":
                p = clean(args["path"])[:300]
                if p not in job.written and len(job.written) < 100:
                    job.written.append(p)

    def _result(self, job: Job, entry, status: str, final: str, steps: int, changes: dict, tracked: bool, ws: Path) -> dict:
        text = redact.scrub(clean(final))  # build 77 (D.10): a registered saved-login value is replaced before the answer leaves
        if len(text) > MAX_FINAL_CHARS:
            text = text[:MAX_FINAL_CHARS] + f"\n[... {len(text) - MAX_FINAL_CHARS} more characters cut ...]"
        if status == "canceled":
            outcome = "canceled"
        elif job.approvals:  # work that was refused may be missing even when the model says it is done
            outcome = "needs_approval"
        elif status == "done":
            outcome = "completed"
        else:
            outcome = "incomplete"
        out = {
            "task_id": job.id, "outcome": outcome, "agent_status": status, "final_answer": text, "steps": steps,
            "project": job.project["name"], "model": entry.name,
            "files_changed": changes, "files_written_by_tool": list(job.written),
            "tidied": getattr(job, "tidied", ""),  # "Tidied up: moved N scratch files to .scratch/..." or ""
            "approvals_needed": list(job.approvals),
            "tests": job.tests,  # from shell results that ran; never from the model's own words (build 33)
            "activity": {"tool_calls": dict(job.tool_counts), "last_steps": list(job.activity[-8:])},
            "notes": ["The answer comes from a local model. Review it and the changed files before relying on them."],
        }
        if getattr(job, "machine", ""):
            out["notes"].append(f"The project is on {job.machine}. files_written_by_tool names files there; files_changed looks only at this "
                                "computer, so it is empty.")
        if not tracked:
            out["notes"].append("The project folder is large, so the changed-file list may be incomplete.")
        if job.approvals:
            out["notes"].append("Some steps needed the user's approval and were refused. Tell the user; "
                                "they can run the task in the Trigami app or change Trigami's own settings.")
        return out

    # ---- status and cancel ---------------------------------------------------------------------------------------------
    def get(self, task_id: object) -> Job:
        job = self._jobs.get(task_id) if isinstance(task_id, str) else None
        if job is None:
            raise WorkerError("unknown_task", "No task with that id in this server session.")
        return job

    def cancel(self, task_id: object) -> dict:
        jr = self._jobruns.get(task_id) if isinstance(task_id, str) else None
        if jr is not None:  # a job: the active run is canceled and no more start
            if not jr.done.is_set():
                jr.cancel()
            return {"job_id": jr.id, "state": "stopping" if not jr.done.is_set() else "finished", "cancel_requested": True}
        job = self.get(task_id)
        if job.state == "running":
            job.cancel()
        return {"task_id": job.id, "state": job.state, "cancel_requested": True}

    def shutdown(self) -> None:
        jr = self._jobrun
        if jr is not None and not jr.done.is_set():
            jr.cancel()
            jr.done.wait(15)
        job = self._active
        if job is not None and not job.done.is_set():
            job.cancel()
            job.done.wait(15)
        if job is None or job.done.is_set():
            self._runlock.release()  # while a run is still going the lock stays; the run releases it itself
