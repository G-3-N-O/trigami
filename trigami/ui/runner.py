"""One agent run at a time, on its own thread. Setup goes through trigami.session, the
same code the CLI uses; the tuning probes run on the run thread, never while a request waits."""

from __future__ import annotations

import re
import threading
import time
import uuid
from pathlib import Path
from typing import NamedTuple

from ..cli import _recall, clean, workspace_problem
from ..config import ConfigError, audit_log_path, banner_lines
from ..agent import MAX_AUTO_RESUMES
from ..gate import asks_the_user, plan_key, reports_budget_out, says_finished
from ..greenrun import last_milestone
from ..history import call_path, without_notes
from ..runcard import build_card
from . import mcp_api, remote_api
from ..session import PROTECTED_TOOLS, _in_cloud, effective_settings, make_agent, memory_block, open_session, tune_session
from ..runlock import RunLock
from ..track import DEFAULT_COMPACT_AT
from ..tuning import tuning_line
from ..job import team as team_mod
from ..job.packet import MAX_NOTE
from .. import outcomes, redact
from ..providers import cancelctl
from .. import growth, proctrack, workplace
from . import procsweep
from .store import ApiError

MAX_TASK_CHARS = 100_000
MAX_GOAL_CHARS = 20_000
JOB_LOCK_WAIT_S = 60  # how long a job waits for the run lock when another program has it between runs
MAX_EVENT_STRING = 20_000
CHECKIN_SECONDS_PER_MINUTE = 60.0  # the check-in timer unit; tests patch it to make the minutes tiny
CHECKIN_POLL_S = 0.2  # how often a waiting job looks for Stop
CHECKIN_CONTINUE_WORDS = ("continue", "go", "ok")  # a chat message that is one of these (or empty) answers with no note


def _scrub(value):
    """Control characters out of every string, very long strings clipped (SSE frames stay small)."""
    if isinstance(value, str):
        text = clean(value)
        if len(text) > MAX_EVENT_STRING:
            text = text[:MAX_EVENT_STRING] + f"\n[... {len(text) - MAX_EVENT_STRING} more characters ...]"
        return text
    if isinstance(value, dict):
        return {str(k): _scrub(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub(v) for v in value]
    return value


class _DeltaBatcher:
    """Streamed text arrives a few characters at a time. Publishing each piece would flood the
    event ring and slow every front end, so pieces are joined and sent at most every `interval`
    seconds. Order is kept: `flush` runs before any other event of the same run is published."""

    def __init__(self, publish, interval: float = 0.05) -> None:
        self._publish = publish
        self._interval = interval
        self._lock = threading.Lock()
        self._run = ""
        self._parts: list[str] = []
        self._timer: threading.Timer | None = None

    def add(self, run_id: str, text: str) -> None:
        with self._lock:
            self._run = run_id
            self._parts.append(text)
            if self._timer is None:
                self._timer = threading.Timer(self._interval, self.flush)
                self._timer.daemon = True
                self._timer.start()

    def flush(self) -> None:
        with self._lock:
            timer, self._timer = self._timer, None
            text, self._parts = "".join(self._parts), []
            run = self._run
            if text:  # publish under the lock so two flushes cannot reorder
                self._publish("delta", {"run": run, "text": _scrub(text)})
        if timer is not None:
            timer.cancel()


def run_end_words(status: str, steps: int, final: str) -> str:
    """Why a run ended, in plain words (the same wording the page uses)."""
    s = status or ""
    where = f" after {steps} step{'s' if steps != 1 else ''}" if steps else ""
    if s == "done":
        return f"Finished{where}." if (final or "").strip() else f"The model ended{where} without saying where things stand."
    if s == "canceled":
        return f"Run canceled{where}."
    if s == "tests_failed":
        return f"Not done{where}: the project's tests do not pass."
    if s == "tests_weakened":
        return f"Not done{where}: existing tests were weakened."
    if s == "budget":
        return f"Stopped: it reached the step limit{where}. Say continue to keep going."
    if s == "no_work":
        return "Stopped: the model replied without doing any of the work, even after being asked to start."
    if s == "stall":
        missed = (final or "").strip().split("\n", 1)[0].strip()  # build 87: a run that ended short of the task's own target says so on its first line
        if missed.startswith("Not finished:"):
            return missed
        return "Stopped: it was stuck and the help steps did not get it moving. Answer its question or say continue to keep going."
    if s == "loop":
        return "Stopped: the model was going in circles."
    if s == "parse_failed":
        return "Stopped: the model's replies could not be read several times in a row."
    if s == "provider_error":
        return "Stopped: the model could not be reached" + (f": {final}" if final else ".")
    if s == "context_overflow":
        return "Stopped: the conversation no longer fits the model's memory."
    return f"Run ended: {s.replace('_', ' ')}."


# ---- 2.0 first run (S2, U6): a run that never reached the model says so plainly ----------------------------------------------
# Only a connection that failed counts: a refused or timed-out connect, or the engine Trigami starts itself not coming up. A slow
# model ("sent no reply within"), an HTTP error from a server that did answer, or a canceled run is not "unreachable".
_UNREACHABLE = re.compile(
    r"did not accept the connection|could not connect to|failed: Connect(?:Error|Timeout)\b"
    r"|The model is not running on this computer|The model took too long to start"
    r"|The start command (?:could not run|ended before the model came up)", re.I)


def unreachable_kind(status: str, final: str) -> str:
    """"model_unreachable" when a run ended because the model's address could not be reached, else ""."""
    if status != "provider_error":
        return ""
    return "model_unreachable" if _UNREACHABLE.search(str(final or "")) else ""


def model_address(entry) -> str:
    """scheme://host[:port] of the model's address, never a user name, password, path or query."""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(str(getattr(entry, "base_url", "") or ""))
        host = parts.hostname or ""
        if not parts.scheme or not host:
            return ""
        if ":" in host:
            host = f"[{host}]"
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://{host}{port}"
    except ValueError:
        return ""


# ---- 2.0 first run (S10): "the engine is waking" while the first model call of a run has no answer yet --------------------------
ENGINE_WAKING_AFTER_S = 15.0   # quiet this long on the first call before the line shows
ENGINE_WAKING_EVERY_S = 5.0    # then one event this often
ENGINE_WAKING_MAX_S = 1800.0   # never tick longer than this
WAKING_LABELS = {"starting_engine": "Starting the engine", "loading_model": "Loading the model"}


class WakeTicker:
    """One per run. `begin()` at the first `model_waiting` (a cold model, 15 s quiet) while no model call has answered; `stop()` at the first sign of an answer (a model,
    delta or thinking event), an error, or the end of the run. Publishes `engine_waking` {run, elapsed_s, stage, label, done}."""

    def __init__(self, publish, run_id: str, stage_fn=None, *, clock=time.monotonic,
                 after_s: float = ENGINE_WAKING_AFTER_S, every_s: float = ENGINE_WAKING_EVERY_S, tick_s: float = 1.0) -> None:
        self._publish, self.run_id, self._stage_fn, self._clock = publish, run_id, stage_fn, clock
        self.after_s, self.every_s, self.tick_s = after_s, every_s, tick_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._t0 = 0.0
        self.sent = 0
        self._lock = threading.Lock()

    def begin(self, already_s: float = 0.0) -> None:
        """Start ticking; `already_s` is how long the call has already waited (the first event can then go out at once)."""
        with self._lock:
            if self._thread is not None or self._stop.is_set():
                return
            self._t0 = self._clock() - max(0.0, already_s)
            self._thread = threading.Thread(target=self._loop, daemon=True, name="engine-waking")
            self._thread.start()

    def _stage(self) -> str:
        try:
            s = self._stage_fn() if self._stage_fn else ""
        except Exception:  # noqa: BLE001
            s = ""
        return s if s in WAKING_LABELS else "loading_model"

    def _send(self, done: bool) -> None:
        stage = self._stage()
        try:
            self._publish("engine_waking", {"run": self.run_id, "elapsed_s": int(max(0.0, self._clock() - self._t0)),
                                            "stage": stage, "label": WAKING_LABELS[stage], "done": done})
        except Exception:  # noqa: BLE001
            pass

    def _loop(self) -> None:
        last = None
        while not self._stop.wait(self.tick_s):
            el = self._clock() - self._t0
            if el > ENGINE_WAKING_MAX_S:
                break
            if el >= self.after_s and (last is None or self._clock() - last >= self.every_s):
                last = self._clock()
                with self._lock:
                    if self._stop.is_set():
                        break
                    self.sent += 1
                    self._send(False)  # under the lock: a "done" can never overtake it

    def stop(self) -> None:
        with self._lock:
            if self._stop.is_set():
                return
            self._stop.set()
            t = self._thread
            if self.sent:
                self._send(True)
        if t is not None and t is not threading.current_thread():
            t.join(2.0)


_asks_the_user = asks_the_user  # moved to gate.py (build 27); the old name stays importable


def _tell_phone_how_it_ended(app, summary: dict) -> None:
    """A run that stopped for any reason but a normal finish is worth a line on the phone, so the owner is never
    left with a silent stop. Finished runs with a final word stay quiet (the page shows them)."""
    status, final, steps = str(summary.get("status", "")), str(summary.get("final", "")), int(summary.get("steps") or 0)
    if status == "done" and final.strip():
        return
    phone = getattr(app, "_phone", None)
    if phone is None:
        return
    proj = app.projects.active()
    name = proj["name"] if proj else "Trigami"
    try:
        phone.notify_text(f"{name}: {run_end_words(status, steps, final)}")
    except Exception:
        pass


def _protect_of(app):
    """Build 84: the protect lines the person kept (None = all three, the safe default for an app object without lines)."""
    lines = getattr(app, "lines", None)
    try:
        return lines.protect_on() if lines is not None else None
    except Exception:
        return None


def _remote_gui_check(app, settings) -> None:
    """A GUI that listens beyond this computer is a remote channel (ARCHITECTURE 1.3.6): no run starts there
    while auto-allow, the trusted-machine level or Braveheart is on, unless `remote_allow_auto` is set."""
    from dataclasses import replace
    from ..config import remote_problems, with_braveheart
    from .server import is_loopback_host
    from .windows_admin import require_ready
    require_ready(app, settings)
    if is_loopback_host(getattr(app, "bind_host", "127.0.0.1")):
        return
    live = with_braveheart(settings, protect=_protect_of(app)) if app.braveheart else settings
    problems = remote_problems(replace(live, remote=True))
    if problems:
        from ..config import auto_allow_flags
        flags = ", ".join(auto_allow_flags(live))
        raise ApiError(400, clean("This page is reachable from other computers, and automatic actions are on for this project ("
                                  + flags + "). Automatic actions over the network are off for it. Allow them under Settings > Safety "
                                  "(Automatic actions over the network), or turn those settings off."))


def _note_run_remote_problem(app, settings) -> None:
    """Remember whether THIS run started under auto-allow or Braveheart, so turning either off mid-run
    does not start sending its (still auto-allow-shaped) questions to a phone."""
    from dataclasses import replace
    from ..config import remote_problems, with_braveheart
    live = with_braveheart(settings, protect=_protect_of(app)) if app.braveheart else settings
    problems = remote_problems(replace(live, remote=True))
    app.run_remote_problem = problems[0].replace("remote is on while", "phone approvals are paused while", 1) if problems else ""


def _private_scope(app) -> dict:
    """"Don't ask again for this chat" (private mode): remembered on the app against the id of the chat this run
    belongs to, so a new chat, a reopened chat or a changed private setting starts asking again."""
    rec = app.chats.record
    chat = rec["id"] if rec else ""
    return {"private_skip": lambda: bool(chat) and app.private_skip == chat,
            "private_remember": lambda: setattr(app, "private_skip", chat)}


class _ScreenChatRefused(Exception):
    """Build 69 (R7): a chat that read the screen met a model that is not on this computer."""


SCREEN_CHAT_CLOUD_WORDS = ("This chat read your screen. To keep that on this computer, pick a model that runs on this computer, "
                           "or start a new chat.")


class _Abandoned(Exception):
    """This run was force-ended while it was stuck; it stops without touching shared state."""


class _Resume(NamedTuple):
    """A follow-up belongs to exactly one finished run, even if another start races it."""
    run: str
    chat: str | None
    steps: list
    place: tuple[str, str] | None = None  # build 125: the machine and folder the run worked on (("", "") = this computer); None = not compared


class _Built(NamedTuple):
    """What `Runner._build` hands back: a session ready to run, with the run lock held."""
    run_id: str
    session: object
    entry: object
    max_steps: int
    compact_at: int
    ws: Path
    adv: dict
    instructions: str
    cancel: object = None  # this run's own cancel Event (build 60: one per run, so a late run never sees the next run's)


from ..modelbroker import sniff_mime  # noqa: E402


class _ExecutorRef:
    """The confirm callback is created before the executor exists; this fills the gap."""

    def __init__(self) -> None:
        self.executor = None

    @property
    def last_decision(self):
        return getattr(self.executor, "last_decision", None)

    @property
    def policy(self):
        return self.executor.policy


RESUME_FILES_SHOWN = 25  # build 58: files named in a resume prompt


class Runner:
    def __init__(self, app) -> None:
        self.app = app
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._agent = None
        self._cancel_requested = threading.Event()
        self._task_files = []  # build 58: files written or changed so far in this task
        self._run_audit = None
        self._extra_turns = 0  # build 57: automatic extra turns this task has used (resumes and the goldfish send-back); only the goldfish check reads the cap MAX_EXTRA_TURNS (11), resumes stop at MAX_AUTO_RESUMES (10)
        self._goldfish_done = False  # build 57: the goldfish review was made for this task
        self._deadline: tuple[float, float] | None = None  # build 57: (start, seconds) on time.monotonic of the task's time limit
        self._last_time_limit = None
        self._auto_resumes: dict[str, int] = {}  # chat id -> resumes done on its own for this task
        self._resume_progress: dict[str, tuple[int, int]] = {}  # chat id -> (highest completed count, strikes)
        self._last_stream = False
        self._last_spec_off = False  # build 76: the request asked to skip the finish check for this task
        self._last_max_steps = None  # a resume keeps the step limit the user chose for the task
        self._resume_plan: list | None = None  # the plan the resumed run starts from
        self._run_chat_id: str | None = None  # build 89 review: the chat id captured when the run started
        self._kept_plan: tuple | None = None  # build 89: (chat id, plan steps) of a run that ended provider_error with steps open; the owner's next message in that chat starts from it
        self._start_plan: list | None = None  # build 89: ... moved here by start() for the run it starts
        self.run_origins: dict = {}  # run id -> who started it (raw: ui, telegram, remote_ui, job); the Telegram watcher answers only its own
        self.chat_record = None  # the TUI sets this to its own chat record getter
        self._desktop_carry: tuple = (False, False)  # (desktop control ended in the task, a screen read happened): an automatic resume keeps both
        self._user_request = ""  # build 95: the person's own message that started this task; an automatic resume's checks judge against it
        self._carry: tuple | None = None  # (review cycles, start state) of the task, carried into a resumed run
        self._deltas = _DeltaBatcher(app.bus.publish)
        self._runlock = RunLock(app.home)  # shared with the worker MCP server, which is another process
        self._job = None  # the JobLoop of the job this window is running (build 27), else None
        self._job_grow = None  # build 79: {"mode", "ceiling"} for the job run being set up; _run reads it right after make_agent and it is cleared after
        self._job_thread: threading.Thread | None = None
        self._tally = None  # collects the plan and review verdict of the job run now going (job.headless.EventTally)
        self._checkin_lock = threading.Lock()
        self.compact_event = threading.Event()  # build 61: "Compact now" (button or /compact): the run takes it at its next step
        self._queue: dict[str, list] = {}  # build 60: messages sent while a run works, per chat id, oldest first
        self._checkin: dict | None = None  # {"event", "note"} while a job waits between milestones (build 27 piece 4)

    @property
    def lock(self) -> threading.Lock:
        """Held while a run starts; other changes that must not race a start take it too."""
        return self._lock

    @property
    def running(self) -> bool:
        # app.run_id is set under the lock in start() and cleared in end_run(); the thread
        # object lingers a moment after end_run and must not decide this.
        return self.app.run_id is not None

    def request_compact(self) -> dict:
        """Ask the running agent to summarize its older steps at the start of its next step (the same method as the
        automatic compaction). One request at a time: pressing twice changes nothing. Only a working run has a history to
        compact; between runs each task starts from a short saved-chat summary, so there is nothing to cut."""
        if self.app.run_id is None:
            raise ApiError(409, "Nothing to compact right now. Compact works while a task is running: older steps are "
                                "summarized to make room, and each new task starts from a short summary anyway.")
        already = self.compact_event.is_set()
        self.compact_event.set()
        return {"queued": True, "already": already}

    def send_hint(self, text: object) -> dict:
        """Build 61 (9a): "Send as a hint". The text goes to the running agent as a labeled user note before its next
        step and the run carries on. Only a working run can take one; the text is the user's own (this is called by the
        local API and by the paired phone, never with tool or page text)."""
        agent = self._agent
        if self.app.run_id is None or agent is None:
            raise ApiError(409, "No task is running, so there is nothing to give a hint to. Send it as a message instead.")
        why = agent.hints.add(text)
        if why:
            raise ApiError(400, why)
        self.app.bus.publish("agent", {"run": self.app.run_id, "kind": "hint_sent", "data": {"text": str(text).strip()[:500]}})
        return {"hint": True}

    def join(self, timeout: float | None = None) -> None:
        t = self._thread
        if t:
            t.join(timeout)

    # ---- start -------------------------------------------------------------------
    def start(self, task: object, model: object = None, max_steps: object = None,
              tools_off: object = None, stream: object = False, context: str = "", attachments=(), pre_start=None,
              time_limit_s: object = None, *, origin: str, spec_check: object = None, request: str | None = None,
              _resume: _Resume | None = None) -> str:
        """`pre_start`, when given, is called with the run lock held after the "already running" checks and before the run
        is built; what it returns (a string) replaces `context`. A front end that must change the chat only if its run really
        starts (the Clip key, build 51) does it there, so a run the user starts at the same moment cannot be mixed up with it."""
        app = self.app
        resuming = _resume is not None
        origin = origin if isinstance(origin, str) and origin else "remote_ui"  # no default: a caller that does not say is not the screen
        # Build 76 (item 153): only a JSON false changes anything (that one run skips the finish check, as a Rig Score run does);
        # missing or true keeps what Settings says. It can never switch the check on.
        if spec_check is not None and not isinstance(spec_check, bool):
            raise ApiError(400, "spec_check must be true or false")

        def prepare() -> None:
            if attachments or not resuming:  # build 46: project-relative picture paths; a resume keeps the task's
                self._attachments = list(attachments or ())
                self._task_attachments = list(self._attachments)
            self._last_stream = bool(stream)
            if not resuming:
                self.note_user_start()
                self._user_request = task if isinstance(task, str) else ""
                self._last_max_steps = max_steps
                self._last_origin = origin  # an automatic resume keeps who asked
                self._last_spec_off = spec_check is False  # an automatic resume keeps it too
                # Build 57: a stated time limit is one deadline for the whole task; a resume keeps it (never a fresh clock).
                if time_limit_s is None:
                    self._deadline = None
                else:
                    if isinstance(time_limit_s, bool) or not isinstance(time_limit_s, (int, float)) or not 60 <= time_limit_s <= 86400:
                        raise ApiError(400, "time_limit_s must be a number of seconds from 60 to 86400")
                    self._deadline = (time.monotonic(), float(time_limit_s))

        if not isinstance(task, str) or not task.strip():
            raise ApiError(400, "task must be a non-empty string")
        if len(task) > MAX_TASK_CHARS:
            raise ApiError(400, "task is too long")
        t_queue = time.monotonic()
        self.wait_if_stopping()
        with self._lock:
            queue_secs = time.monotonic() - t_queue  # build 69 (S6): the time spent waiting for the last run to end and for the run lock
            if getattr(app, "update_launching", False):  # build 83: the update worker sets this under this same lock, then checks run_id
                raise ApiError(409, "Trigami is updating")
            if app.run_id is not None:
                raise ApiError(409, self.STOPPING_WORDS if self.stopping else "a run is already active")
            if self.job_active and threading.current_thread() is not self._job_thread:
                raise ApiError(409, "a job is running in this window. Stop it first (Stop in the Job box), then start a run.")
            if _resume is not None:
                if (self._cancel_requested.is_set() or not app.pending_resume
                        or (app.last_run or {}).get("run") != _resume.run
                        or (_resume.chat is not None and self._chat_key() != _resume.chat)):
                    raise ApiError(409, "The automatic follow-up no longer belongs to the active task.")
                if _resume.place is not None and workplace.chosen(app.home, app.workspace) != _resume.place:
                    raise ApiError(409, "Works on was changed during the run, so it does not continue by itself. Send a message to go on.")
                context = app.chats.context()
            elif pre_start is not None:
                got = pre_start()
                if isinstance(got, str):
                    context = got
            prepare()  # a refused start must not reset the active task's progress or pictures
            previous = app.chats.begin(task) if resuming else None
            try:
                b = self._build(model, max_steps, tools_off, stream, origin=origin)
            except Exception:
                if previous is not None:
                    app.chats.restore(previous)
                raise
            self._resume_plan = _resume.steps if _resume is not None else None
            self._agent = None
            self.run_origins[b.run_id] = origin
            for old in list(self.run_origins)[:-20]:
                self.run_origins.pop(old, None)
            app.begin_run(b.run_id)
            self._start_plan = None
            self._start_plan = self._take_kept_plan(app, resuming)
            self._register_run_scope(b.run_id)  # build 71: the run owns its scope from the moment it exists (a Cancel before the thread starts finds it)
            rec = app.chats.record
            self._run_chat_id = str(rec.get("id") or "") if rec else None  # build 89 review: the chat this run belongs to, read now, not at its end
            place = getattr(getattr(b.session, "executor", None), "place", None)
            self._run_place = (place.machine, place.folder) if place is not None else ("", "")  # build 125: where this run works, for its follow-up
            app.broker.set_scope(rec["id"] if rec else "")
            self._thread = threading.Thread(
                target=self._run, name=f"trigami-run-{b.run_id}", daemon=True,
                args=(b.run_id, b.session, b.entry, task, b.max_steps, b.compact_at, b.ws, bool(b.adv["probe_recall"]),
                      stream, context, b.instructions), kwargs={"cancel": b.cancel, "origin": origin, "queue_secs": queue_secs,
                        "resume_from": _resume.run if _resume is not None else "",
                        "spec_check": not self._last_spec_off,
                        "request": request if isinstance(request, str) and request.strip() else None})
            self._thread.start()
            return b.run_id

    def _build(self, model, max_steps, tools_off, stream, recall: bool = True, origin: str | None = None,
               only: frozenset | None = None, warm: bool = True) -> "_Built":
        """Everything a run needs before it can start: the model, the folder, a session and the run lock. Called with
        `self._lock` held; the run lock is taken last, so any error leaves nothing held. The caller starts the run
        (a thread for the app's own runs, the calling thread for a job's). `only` is a team turn's tool allowlist; `warm` False
        leaves the model's engine alone (a team's checker may still be the one that is loaded)."""
        app = self.app
        registry, err, reg_path = app.registry()
        name = model if isinstance(model, str) and model else app.model
        if not name:
            raise ApiError(400, err or "no model selected")
        entry = registry.get(name)
        if entry is None:
            raise ApiError(400, f"unknown model '{clean(name)[:80]}'")
        ws = app.workspace  # a run always uses the active project's folder
        problem = workspace_problem(ws)
        if problem:
            raise ApiError(400, f"refusing to use {problem} as the workspace. Pick a dedicated folder.")
        if max_steps is None:
            max_steps = app.config.advanced()["max_steps"]
        if isinstance(max_steps, bool) or not isinstance(max_steps, int) or not 1 <= max_steps <= 500:
            raise ApiError(400, "max_steps must be a whole number from 1 to 500")
        off = app.tools_off if tools_off is None else tools_off
        if not isinstance(off, (list, tuple, set, frozenset)) or any(not isinstance(n, str) for n in off):
            raise ApiError(400, "tools_off must be a list of tool names")
        app.check_tool_names(off)
        if not isinstance(stream, bool):
            raise ApiError(400, "stream must be true or false")
        adv = app.config.advanced()
        compact_at = adv["compact_at"] or entry.compact_at or DEFAULT_COMPACT_AT
        run_id = uuid.uuid4().hex[:12]
        instructions = app.instructions_for(ws)
        ref = _ExecutorRef()
        cancel = threading.Event()  # this run's own; assigned before anything below reads it
        self._cancel_requested = cancel
        self.compact_event.clear()  # a press from before this run does not carry over
        confirm = app.broker.make_callback(run_id, ref, cancel.is_set)
        app.broker.timeout_s = adv["confirm_timeout_s"]
        try:
            ws.mkdir(parents=True, exist_ok=True)
            # Settings are read from disk now, at the start of every run.
            settings = effective_settings(ws, app.home)
            _remote_gui_check(app, settings)
            _note_run_remote_problem(app, settings)
            look = cancelctl.bind(cancel)  # build 126: Stop ends the look for a project's folder on another machine
            try:
                session = open_session(
                    entry=entry, registry=registry, reg_path=reg_path, workspace=ws, home=app.home,
                    settings=settings, confirm=confirm, trust_env=app.trust_env, braveheart=app.braveheart,
                    tools_off=tuple(off), mcp=mcp_api.manager(app), remote=remote_api.manager(app),
                    reasoning=app.config.reasoning_for(entry.name, adv),
                    project_name=str((app.projects.active() or {}).get("name") or ""),
                    broker=getattr(app, "model_broker", None),
                    on_look=lambda d: app.bus.publish("agent", {"run": run_id, "kind": "look", "data": d}),
                    recall=recall,
                    login_context=self._login_context(app, run_id, origin),
                    desktop=self._desktop_context(app, run_id, entry, origin),
                    **({"only": only, "fallback": False} if only is not None else {}),
                    **_private_scope(app),
                )
            finally:
                cancelctl.unbind(look)
        except (ConfigError, ValueError, OSError) as exc:
            raise ApiError(400, clean(exc)) from None
        ref.executor = session.executor
        session.toolbox.admin = self._admin_alerts(run_id)
        self._wire_commands(session.toolbox, run_id)  # build 69: Cancel and Force stop end the commands' whole process trees
        if not self._runlock.acquire("the Trigami app window"):
            who = self._runlock.owner() or "another program"
            session.close()
            raise ApiError(409, f"Trigami is busy with a task from {clean(who)[:80]}. Try again when it finishes.")
        if warm:
            self._warm_engine(entry)
        return _Built(run_id, session, entry, max_steps, compact_at, ws, adv, instructions, cancel)

    def _warm_engine(self, entry) -> None:
        """Build 70: a run asked for through the API, a schedule or a job starts the same warm-up the Chat page starts, right away, so the
        engine loads while the run gets ready. Only for a model on hardware the user owns that is cold; never raises."""
        try:
            from ..providers import waking
            from .. import agent as _agent
            waking.warm_up(entry, self.app.home, last_answer=_agent._LAST_ANSWER.get)
        except Exception:
            pass

    def _login_context(self, app, run_id: str, origin: str | None = None):
        """Build 69 (S4): the saved-login vault's view of this run (see session.login_context_for). `origin` is the one this run was
        started with (not whatever a later start wrote into `_last_origin`)."""
        from ..session import login_context_for
        job = bool(self.job_active and threading.current_thread() is self._job_thread)
        return login_context_for(app, run_id, origin or getattr(self, "_last_origin", "remote_ui"), job, self._cancel_requested.is_set)

    def _desktop_context(self, app, run_id: str, entry, origin: str | None = None):
        """Build 69 (D3): the desktop-control tool's view of this run (see session.desktop_context_for)."""
        from ..session import desktop_context_for
        job = bool(self.job_active and threading.current_thread() is self._job_thread)
        return desktop_context_for(app, run_id, origin or getattr(self, "_last_origin", "remote_ui"), job, self._cancel_requested.is_set, entry)

    # ---- the run thread ----------------------------------------------------------------
    def _run(self, run_id, session, entry, task, max_steps, compact_at, ws, probe_recall, stream=False,
             context="", instructions="", *, job: bool = False, display: str = "", milestones=None, cancel=None,
             origin: str = "remote_ui", queue_secs: float = 0.0, spec_check: bool = True, request: str | None = None,
             resume_from: str = "", brief: str = "", side: bool = False, words: str | None = None) -> dict:
        """The whole run on the calling thread. `job` marks a run the job loop asked for: no auto-resume, no phone
        line (the job reports for itself), the page is shown `display` instead of the long milestone task, the
        milestones go into PLAN.md, and the return value is the summary the loop judges."""
        app = self.app
        if context and _in_cloud(entry):
            context = without_notes(context)  # build 125: every run of a chat comes through here, whoever started it and whatever wrote the notes
        raw_origin = origin  # before the typed-task mapping below: the summary says who really asked
        cancel = cancel if cancel is not None else self._cancel_requested  # this run's own Event, never the next run's
        status, final, steps = "error", "The run stopped unexpectedly.", 0
        timing = None
        agent = None
        stop_watching = lambda: None  # noqa: E731  build 121: see _free_while_asking
        files_before, files_t0 = None, 0  # build 73 (item 135): the project folder as the run began, to tell what the run made
        started = time.monotonic()  # build 44: the run card says how long it took
        self._first_run_begin(run_id, entry)  # 2.0 (S2, S10): count the model calls that answered; "engine waking" ticks
        model_card: dict = {}
        facts: dict = {}
        # Build 69 (item 85): the run's own flag is the one every model call watches (even a call the agent gave no flag), and the
        # child processes there are now are remembered, so a stuck Cancel can end exactly the ones this run started.
        ambient_token = cancelctl.bind(cancel)
        scope_token = self._begin_stop_watch(run_id)  # kept as a local: a late run must not reset a newer run's scope
        review_token = outcomes.start(app.home, run_id, "" if job else self._run_chat_id, resume_from)
        try:
            tuning = tune_session(session, trust_env=app.trust_env)
            if probe_recall and not tuning.hosted and tuning.input_budget and not cancel.is_set():
                before = tuning
                tuning = _recall(entry, session.provider, tuning, lambda question: app.broker.ask(
                    run_id, "recall_probe", question, "tuning.recall", cancel.is_set))
                if tuning is not before and hasattr(session.provider, "apply_tuning"):
                    session.provider.apply_tuning(tuning)  # once: tune_session applied the first one
            self._still_mine(run_id)
            app.set_tuning(tuning)
            app.bus.publish("run_start", {
                "run": run_id, "task": clean(display or task), "model": entry.name, "workspace": str(ws),
                "resume_from": resume_from,
                "tuning_line": clean(tuning_line(tuning)), "chat": str(getattr(app, "plan_chat", "") or "")})
            here = getattr(session.executor, "place", None) is None  # build 125: False: the project is on a machine, so nothing here looks at the copy on this computer
            if not job and here:
                context = self._chat_stack(run_id, task, context, ws, session.audit, cancel)
                self._still_mine(run_id)
            try:  # build 64: an earlier turn of this chat used Memory (past chats, reference pictures): its text rides along in the
                rec = (self.chat_record or (lambda: app.chats.record))()  # context, so this run counts as having used Memory too
                if rec and any(t.get("memory") for t in rec.get("turns", ())):
                    from ..memory_db import memory_use
                    memory_use(session.toolbox).carried = True
            except Exception:
                pass
            self._apply_chat_desktop_read(session, entry)
            for note in session.mcp_warnings:
                app.bus.publish("agent", {"run": run_id, "kind": "warning", "data": {"message": clean("MCP: " + note)}})
            for note in session.ext_warnings:
                app.bus.publish("agent", {"run": run_id, "kind": "warning", "data": {"message": clean("Extensions: " + note)}})
            for note in session.remote_warnings:
                app.bus.publish("agent", {"run": run_id, "kind": "warning", "data": {"message": clean("Machines: " + note)}})
            app.bus.publish("banner", {"lines": [clean(x) for x in banner_lines(session.settings)]})
            # Telegram and another device's browser are typed tasks for everything but the vault and desktop control (build 69, D4)
            origin = "ui" if origin in ("telegram", "remote_ui") else origin
            agent = make_agent(session, tuning, max_steps=max_steps, compact_at=compact_at,
                               on_event=lambda kind, data: self._on_event(run_id, kind, data), stream=stream,
                               guard_stream=True,  # build 43: read the reply as it arrives so a thinking runaway can be cut off
                               instructions=instructions, memory=memory_block(session, tuning),
                               project=str((app.projects.active() or {}).get("name") or ""), milestones=milestones,
                               project_id=str((app.projects.active() or {}).get("id") or ""),
                               tidy=not job, **({"verify": False} if side else {}),
                               # A web UI task is typed by the user (this screen, or another device holding the session token), so
                               # its origin is clean; a job's runs are not. A run that carries an earlier chat's summary or resumes
                               # on its own is tainted below (the summary may hold text from tools).
                               origin="job" if job else origin)
            self._apply_growth(agent, job, entry)
            if not spec_check:
                agent.spec_check = False  # build 76 (item 153): this one run, asked for in the request (the scoreboard)
            self._still_mine(run_id)
            if queue_secs >= 0.05:
                agent.pre_waits = {"queue": float(queue_secs)}  # the agent names it in the run's timing
            try:  # build 69 (S6): a budget run and its continuation share the chat id, so the Activity screen can show the whole task
                rec_chat = app.chats.record
                if rec_chat and getattr(agent, "usage", None) is not None:
                    agent.usage.chat = str(rec_chat.get("id") or "")
            except Exception:
                pass
            agent.compact_request = self.compact_event  # build 61
            agent.run_id = run_id  # build 64: the id the saved chat turn carries (history `run_id`); Wisdom's shown_log and runs use it too
            agent.is_job = bool(job)  # build 42: a job keeps the full checks
            if side:  # build 127: a team job's ideas or check turn
                team_mod.side_agent(agent)
            if brief:
                agent.team_brief = brief
            if words is not None:
                agent.user_words = words  # not `context`, which the end checks read as the person's earlier words
            agent.last_milestone = last_milestone(milestones() if callable(milestones) else milestones)
            if not job:
                agent.time_limit = self._deadline
                agent.goldfish_done, agent.extra_turns_used = self._goldfish_done, self._extra_turns
            if not job:
                self._give_pictures(agent, session, ws, task)
            self._agent = agent
            self._run_audit = getattr(session, "audit", None)
            if self._resume_plan:
                agent.initial_plan, self._resume_plan = self._resume_plan, None
                if getattr(agent, "wisdom_run", None) is not None:
                    agent.wisdom_run.tainted = True  # an automatic follow-up works from a saved summary of the earlier run
            elif self._start_plan and not job:
                agent.initial_plan, self._start_plan = self._start_plan, None  # build 89: the owner's message after a lost connection keeps the plan
            if self._carry is not None:  # the same task: control that ended stays ended, a screen read still keeps its text here
                self._apply_desktop_carry(run_id, session)
            if self._carry is not None:  # the same task: the review count, the "since the task started" diff and the fallback limits go on
                agent.review_cycles, agent.base = self._carry[0], self._carry[1]
                agent.help_counts = self._carry[2] if len(self._carry) > 2 else None  # build 51: limits belong to the task, not the run
                agent.card_timeouts = self._carry[4] if len(self._carry) > 4 else 0  # build 76: timed-out hand-over cards count per task
                agent.stuck_carry = self._carry[5] if len(self._carry) > 5 else None  # build 85: a check still failing at the end of the last run
                agent.shell_carry = self._carry[6] if len(self._carry) > 6 else None  # build 95: the finish-check menu sees the segment before's runs
                if len(self._carry) > 3:  # ... and so does "a page was read in the person's own browser" (review H4)
                    session.toolbox.browser.ext_read_hosts.update(self._carry[3] or ())
            self._carry = (agent.review_cycles, agent.base, agent.help_counts, tuple(session.toolbox.browser.ext_read_hosts), agent.card_timeouts, agent.stuck_carry, agent.shell_carry)
            if cancel.is_set():
                agent.cancel()
            self._still_mine(run_id)
            files_before, files_t0 = self._files_start(ws) if here else (None, 0)
            self._progress_clear()  # build 81: the last run's step count never shows on this one
            self._live_files_start(ws, run_id, files_before, files_t0)
            stop_watching = self._free_while_asking(run_id, session.provider)
            # Build 95: an automatic resume's `task` is the app's own text; the checks judge the work against what the person asked
            result = agent.run(task, context, request=request) if request else agent.run(task, context)
            self._still_mine(run_id)
            self._carry = (agent.review_cycles, agent.base, agent.task_help_counts(), tuple(session.toolbox.browser.ext_read_hosts),
                           agent.task_card_timeouts(), agent.stuck_state(), agent.shell_records_for_carry())
            self._goldfish_done, self._extra_turns = agent.goldfish_done, agent.extra_turns_used
            status, final, steps = result.status, result.final, result.steps
            if cancel.is_set() and status in ("provider_error", "error"):  # a model call that was dropped because of Cancel
                if str(final).strip().lower() == "canceled":
                    self._dropped_call = True
                status, final = "canceled", "Canceled."
            timing = getattr(result, "timing", None) or None
            model_card, facts = getattr(result, "card", None) or {}, getattr(result, "facts", None) or {}
        except _ScreenChatRefused as exc:  # before any model call; nothing from the screen goes to a cloud model
            status, final, steps = "error", str(exc), 0
        except Exception as exc:  # the run thread must always end with a run_end
            final = f"The run stopped: {type(exc).__name__}"
        finally:
            stop_watching()
            cancelctl.unbind(ambient_token)
            self._live_files_stop()  # build 81: nothing from the live files list after the run's work is over
            self._progress_clear()
            proctrack.unbind(scope_token)
            from ..session import end_desktop_run  # build 69 (D3): a desktop-control session never outlives its run
            if not job:
                self._note_desktop_carry(run_id, session)
            end_desktop_run(run_id, "run")
            if cancel.is_set():  # build 69: Cancel also ends work an earlier command started in the background
                try:
                    session.toolbox.kill_commands()
                except Exception:
                    pass
            if run_id in self._abandoned_runs():  # force_end() already freed the app; only close this run's own session
                outcomes.finish(review_token, "interrupted", agent=agent)
                self._first_run_end(run_id)
                self._kept_plan = None
                try:
                    session.close()
                except Exception:
                    pass
                return {"run": run_id, "status": "canceled", "final": "", "steps": 0, "plan": [], "card": None, "base": None,
                        "review": "", "review_reasons": ""}
            app.broker.cancel_all("cancel")
            self._runlock.release()
            try:
                session.close()
            except Exception:
                pass
            self._deltas.flush()
            plan_at_end = dict(app.plan)  # end_run clears it
            if not job:
                self._keep_plan(app, status, plan_at_end, cancel.is_set())
            self._collect_changed(agent)
            if status == "canceled" and not job:
                final = self._stopped_words(agent)
            kind_ = "" if cancel.is_set() else unreachable_kind(status, final)
            summary = {"run": run_id, "status": status, "final": clean(final), "steps": steps,
                       "model": getattr(entry, "name", "") or "",  # the checklist counts a run only for its own model
                       "model_calls": self._first_run_end(run_id),  # 2.0 (U6): 0 means the model never answered
                       "timing": timing,
                       "used_memory": bool(getattr(getattr(session.toolbox, "memory_used", None), "any", False)),
                       "desktop_read": bool(getattr(session.toolbox, "desktop_read", False)),
                       "origin": "job" if job else raw_origin}
            if kind_:  # 2.0 (S2): the page shows "Could not reach the model at <address>" and an Open Models button, nothing else
                summary["error_kind"], summary["address"] = kind_, model_address(entry)
            self._live_files_stop()
            files = self._files_end(ws, files_before, files_t0, agent)
            if files:
                summary["files"] = files
            if facts.get("reply_help"):  # build 121: the run's own help for unreadable replies did not work: no automatic continue on top of it
                summary["reply_help"] = True
            try:
                summary["card"] = build_card(status, steps, time.monotonic() - started, model_card, facts)
                from .. import offers  # build 69: an offer or question at the end marks the chat "needs you" and sends that alert
                offers.mark(summary)
            except Exception:
                pass
            if not job:
                try:  # build 66: a qualifying task left a skill draft job (queued, or offered in "ask" mode); the card shows it
                    from .. import skills_draft
                    offer = skills_draft.bind(app, run_id)
                    if offer:
                        summary["skill_offer"] = offer
                except Exception:
                    pass
            # Build 58: decide about the automatic follow-up BEFORE the run ends, so `running` never drops to false (and no
            # "done" notice goes out) between two turns of one task.
            was_canceled = cancel.is_set()
            resume = None
            if not job:
                try:
                    resume = self._decide_resume(app, summary, plan_at_end)
                except Exception:
                    resume = None
            summary["pending_resume"] = resume is not None
            outcomes.finish(review_token, status, final, agent, bool(kind_))
            if not job:
                self._leave_notes(summary, agent)
            app.end_run(summary, pending_resume=resume is not None, run_id=run_id)
            try:
                notifier = getattr(app, "notifier", None)  # build 44 (part B): in-app notice + push channels
                if notifier is not None and not job and resume is None:  # a job reports for itself; a task with a resume coming is not done
                    proj = app.projects.active()
                    notifier.run_ended(summary, app.chats.record["id"] if app.chats.record else "",
                                       str((proj or {}).get("name") or ""))
            except Exception:
                pass
            app.bus.publish("run_end", summary)
            if not job:
                if resume is not None:
                    self._launch_resume(app, summary, plan_at_end, resume)
                else:
                    _tell_phone_how_it_ended(app, summary)
                    try:
                        self._drain_queue(summary, was_canceled)
                    except Exception:
                        pass
                    try:  # build 64 (worker D): the self-review, the daily tidy-up and tags, once nothing is running
                        from .. import wisdom_learn
                        wisdom_learn.schedule_idle(app, entry)
                    except Exception:
                        pass
        if not job:
            return summary
        from ..job.headless import outside_read, pack_base
        tally = self._tally
        return {"outside": outside_read(session.policy),  # build 127: a team job's later sessions start with the same mark
                "status": status, "final": summary["final"], "steps": steps, "plan": list(plan_at_end.get("steps") or []),
                "card": summary.get("card"),
                "base": pack_base(agent) if agent is not None else None,
                "review": tally.review if tally else "", "review_reasons": tally.reasons if tally else ""}

    def _free_while_asking(self, run_id: str, provider):
        """Build 121: while a card of this run waits for the person, a model on another computer is let go, so that computer may give
        its cards to another model; the answer takes it back (share/holds.py). Returns the function that stops watching the cards."""
        tell = getattr(provider, "person_waits", None)
        if not callable(tell):
            return lambda: None
        asked: set = set()

        def card(kind: str, data: dict) -> None:
            cid = data.get("id")
            if kind == "pending" and cid and data.get("run") == run_id:
                asked.add(cid)
                tell(True)
            elif kind == "resolved" and cid in asked:
                asked.discard(cid)
                tell(False)
        self.app.broker.add_listener(card)
        return lambda: self.app.broker.remove_listener(card)

    def _give_pictures(self, agent, session, ws, task: str = "") -> None:
        """Build 46: pictures the user attached go straight to a main model that can see (with every call of the
        run); for a text-only one the task text carries `[picture: path]` and the look tool reads them."""
        paths = list(getattr(self, "_attachments", ()) or ())
        if paths and getattr(agent, "wisdom_run", None) is not None:
            agent.wisdom_run.tainted = True  # a picture can hold anyone's words (and instructions): such a run cannot approve lessons itself
        if not paths or getattr(session.toolbox, "picture_route", "try") not in ("direct", "try"):
            return
        import base64
        from .. import attachments
        items = []
        for rel in paths:
            data = attachments.read(ws, rel)
            if data:
                mime = sniff_mime(data[:16]) or "image/png"
                items.append((f"a picture the user attached ({rel})", f"data:{mime};base64," + base64.b64encode(data).decode("ascii")))
        if items:
            agent.attach_pictures(items)
            from ..memory_pictures import give_references  # build 64: saved look-alike references, local model only, first call only
            give_references(session, agent, task)

    def _abandoned_runs(self) -> set:
        """Build 60: run ids force_end() gave up on; their threads must not touch the app or the runner when they finally end."""
        return self.__dict__.setdefault("_abandoned", set())

    def _still_mine(self, run_id: str) -> None:
        if run_id in self._abandoned_runs():
            raise _Abandoned(run_id)

    _extra_turns = 0  # build 57 (class defaults: a Runner built without __init__ in a test)
    _goldfish_done = False
    _deadline = None
    _run_chat_id = None
    _run_place = None
    _task_files: tuple = ()  # build 58 (replaced per instance in __init__)
    _run_audit = None
    MAX_AUTO_RESUMES = MAX_AUTO_RESUMES  # build 76 (item 164): a hard ceiling of 10 per task; the usual stop is "no progress twice in a row"
    MAX_NO_PROGRESS = 2

    def _note_desktop_carry(self, run_id: str, session) -> None:
        """Build 69 (review round 2): remember, before the run's own end marks it, whether control was used (a session open or ended)
        and whether the screen was read, so the automatic follow-up of the same task cannot reopen either."""
        try:
            from ..session import desktop_used_in_run
            used = desktop_used_in_run(run_id)
            read = bool(getattr(session.toolbox, "desktop_read", False))
            self._desktop_carry = (self._desktop_carry[0] or used, self._desktop_carry[1] or read)
        except Exception:  # noqa: BLE001
            pass

    def _apply_chat_desktop_read(self, session, entry=None) -> None:
        """Build 69 (round 3): an earlier turn of this chat read the screen, and its text rides along in the context, so this run is a
        screen-read run too: cloud calls and the fallback refuse, and the screen is a read source for the policy. A cloud main model
        would be sent those earlier answers by the chat history, so without the person's cloud consent the run ends first."""
        try:
            rec = (self.chat_record or (lambda: self.app.chats.record))()
            if rec and any(t.get("desktop") for t in rec.get("turns", ())):
                from ..eyes import model as eyes_model
                if entry is not None and eyes_model.is_cloud(entry) and not getattr(self.app, "_eyes_cloud_ok", False):
                    raise _ScreenChatRefused(SCREEN_CHAT_CLOUD_WORDS)
                from ..session import _mark_provider_desktop_read
                session.toolbox.desktop_read = True
                _mark_provider_desktop_read(session.toolbox)
                session.policy.ext_read_hosts.add("this computer's screen")
        except _ScreenChatRefused:
            raise
        except Exception:  # noqa: BLE001
            # Build 70 (item 95): fail closed. If the check itself broke, the chat counts as a screen-read chat, and a cloud main model
            # is refused unless the person allowed cloud for the screen.
            for step in (lambda: setattr(session.toolbox, "desktop_read", True),
                         lambda: session.policy.ext_read_hosts.add("this computer's screen"),
                         lambda: __import__("trigami.session", fromlist=["x"])._mark_provider_desktop_read(session.toolbox)):
                try:
                    step()
                except Exception:  # noqa: BLE001
                    pass
            if entry is not None and not getattr(self.app, "_eyes_cloud_ok", False):
                try:
                    from ..eyes import model as eyes_model
                    cloud = eyes_model.is_cloud(entry)
                except Exception:  # noqa: BLE001
                    cloud = True
                if cloud:
                    raise _ScreenChatRefused(SCREEN_CHAT_CLOUD_WORDS)

    def _apply_desktop_carry(self, run_id: str, session) -> None:
        ended, read = self._desktop_carry
        try:
            if ended:
                from ..session import mark_desktop_ended
                mark_desktop_ended(run_id)
            if read:
                from ..session import _mark_provider_desktop_read
                session.toolbox.desktop_read = True
                _mark_provider_desktop_read(session.toolbox)
                try:
                    session.policy.ext_read_hosts.add("this computer's screen")
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass

    def _keep_plan(self, app, status: str, plan: dict, canceled: bool) -> None:
        """Build 89: a run lost to a model error (provider_error) with plan steps open keeps its plan for the owner's next message in
        the same chat. begin_run empties the plan for every new run; only an automatic resume used to carry it over, and that never
        happens for provider_error, so the follow-up showed 0/0. Any other ending, or a canceled run, keeps nothing."""
        self._kept_plan = None
        try:
            chat = self._run_chat_id
            if chat is None:  # a caller that never went through start()
                rec = app.chats.record
                chat = str(rec.get("id") or "") if rec else None
            if status == "provider_error" and not canceled and chat and int(plan.get("total") or 0) - int(plan.get("done") or 0) > 0:
                self._kept_plan = (chat, list(plan.get("steps") or []))
        except Exception:
            self._kept_plan = None

    def _take_kept_plan(self, app, resuming: bool) -> list | None:
        """The kept plan for the run being started, once: only for the owner's own message (not a resume) in the same chat."""
        kept, self._kept_plan = self._kept_plan, None
        try:
            rec = app.chats.record
            if kept and not resuming and rec and str(rec.get("id") or "") == kept[0]:
                return kept[1]
        except Exception:
            pass
        return None

    def note_user_start(self) -> None:
        """A run the user started: the resume count for this chat starts over."""
        rec = self.app.chats.record
        key = rec["id"] if rec else ""
        self._auto_resumes.pop(key, None)
        self.app._seg_carry = None  # build 94: a user's new turn is a new run for last_run
        self._resume_progress.pop(key, None)
        self.__dict__.setdefault("_resume_files", {}).pop(key, None)  # build 75
        self._task_passed, self._new_passes, self._task_made = frozenset(), False, frozenset()
        self._task_completed = frozenset()
        self._carry = None
        self._desktop_carry = (False, False)
        self._extra_turns, self._goldfish_done = 0, False
        self._task_files = []

    def _maybe_auto_resume(self, app, summary: dict, plan: dict) -> bool:
        """Decide and launch in one call (the pre-build-58 entry point; the run thread now decides before the run ends)."""
        resume = self._decide_resume(app, summary, plan)
        if resume is None:
            return False
        app.pending_resume = True
        self._launch_resume(app, summary, plan, resume)
        return True

    def _audit(self, kind: str, **fields) -> None:
        """Build 58: one audit.jsonl row for a harness event (time_warning, extra_turn_cap_hit, auto_resume); never raises."""
        try:
            audit = getattr(self, "_run_audit", None)
            if audit is not None:
                audit.event(kind, **fields)
        except Exception:
            pass

    def _files_start(self, ws):
        """Build 73 (item 135): (the project folder's files and times now, the clock now). Never raises."""
        try:
            from .. import runfiles
            return runfiles.snapshot(ws), time.time_ns()
        except Exception:
            return None, 0

    _live_files = None  # build 81: the live list of this run's files (runfiles.LiveFiles), while a run works

    def _live_files_start(self, ws, run_id: str, before, t0: int) -> None:
        """Build 81 (1.18.0): follow the files this run makes, so the page can show them grow. Never raises."""
        self._live_files_stop()
        try:
            if not t0:
                return
            from .. import runfiles
            from .projectfiles_api import _guard
            app = self.app
            def publish(payload, _run=run_id):
                self._live_last = {"run": _run, "data": payload}  # a page opened in the middle of the run gets the last one in /api/state
                app.bus.publish("agent", {"run": _run, "kind": "files_live", "data": payload})

            with self._prog_lock:
                self._run_started = t0 / 1e9
            self._live_files = runfiles.LiveFiles(ws, before, t0, _guard(app), gap=self.LIVE_FILES_GAP, publish=publish)
        except Exception:
            self._live_files = None

    def _live_files_stop(self) -> None:
        live, self._live_files = self._live_files, None
        if live is not None:
            try:
                live.stop()
            except Exception:
                pass
        self._live_last = None

    # ---- build 81 (1.18.0): the step counter and the live files, kept for a page that opens in the middle of a run ----
    _prog_lock = threading.Lock()
    _progress = None   # {"run", "step", "limit", "wrap"} from the agent's `step` and `limit_raised` events, while a run works
    _live_last = None  # {"run", "data"}: the last `files_live` payload of the run
    _run_started = 0.0  # when the run's file walk began (epoch seconds): the quiet minutes count from it until a file changes

    def _progress_note(self, run_id: str, kind: str, data: dict) -> None:
        try:
            with self._prog_lock:
                if kind == "step":
                    step, limit, wrap = int(data.get("step")), int(data.get("limit")), int(data.get("wrap", 2))
                    self._progress = {"run": run_id, "step": step, "limit": limit, "wrap": wrap}
                elif kind == "limit_raised" and self._progress and self._progress.get("run") == run_id:
                    self._progress = {**self._progress, "limit": int(data.get("to"))}
        except (TypeError, ValueError):
            pass

    def _progress_clear(self) -> None:
        with self._prog_lock:
            self._progress, self._run_started = None, 0.0
        self._live_last = None

    def progress_view(self, run_id) -> dict | None:
        """What a page opened in the middle of run `run_id` needs: the step and limit, when the run began, and the last live files payload
        (counts, sizes and relative names only; `now` is this moment so the page's clock offset is right). None when no run works."""
        if not run_id:
            return None
        with self._prog_lock:
            prog, started = self._progress, self._run_started
        last = self._live_last
        if (not prog or prog.get("run") != run_id) and (not last or last.get("run") != run_id):
            return None
        out = {"started": started, "now": int(time.time())}
        if prog and prog.get("run") == run_id:
            out.update({"step": prog["step"], "limit": prog["limit"], "wrap": prog["wrap"]})
        if last and last.get("run") == run_id and isinstance(last.get("data"), dict):
            out["files"] = {**last["data"], "now": int(time.time())}
        return out

    LIVE_FILES_GAP = 2.0

    def _live_files_note(self, name: str, args: object, status: str) -> None:
        live = self._live_files
        if live is None:
            return
        try:
            from .. import runfiles
            ask = runfiles.live_request_for(name, args, status)
            if ask is not None:
                live.request(ask[0], ask[1])
        except Exception:
            pass

    def _files_end(self, ws, before, t0: int, agent) -> dict | None:
        """The files this run made or changed (walk before and after, plus what the write tools wrote), for the page's download links.
        None when there are none or anything goes wrong: the end of a run never depends on this."""
        try:
            if not t0:
                return None
            from .. import runfiles
            from .projectfiles_api import _guard
            got = runfiles.changed(ws, before, t0, runfiles.written_by_tools(agent), _guard(self.app))
            if not got["items"]:
                return None
            pid = ""
            try:  # build 76 (item 142 c): the run's own project, so its links still resolve after a project switch
                pid = str(self.app.projects.active_id() or "")
            except Exception:
                pass
            return {**got, "project": pid} if pid else got
        except Exception:
            return None

    _new_passes = False  # build 75: the run that just ended had a check pass for the first time in this task
    _task_passed: frozenset = frozenset()
    _task_made: frozenset = frozenset()  # build 125: what this task changed so far on the machine its project is on
    _place = None  # build 125: that machine (workplace.Place)
    _task_completed: frozenset[str] = frozenset()

    # Read-only aliases of the growth constants (growth.workspace_content_map reads its own; setting these changes nothing).
    PROGRESS_FILES_MAX = growth.PROGRESS_FILES_MAX  # build 75 (item 156): at most this many task files are looked at per decision
    PROGRESS_FILE_BYTES = growth.PROGRESS_FILE_BYTES
    _NOT_PROGRESS = growth.NOT_PROGRESS_FILES  # files a run regenerates on its own

    @staticmethod
    def _file_digest(path, cap: int) -> str:
        return growth.file_digest(path, cap)

    def _content_map(self, ws, old: dict) -> dict:
        """Build 75 (item 156): the content map of the files THIS TASK wrote (`_task_files`); the rule is growth.workspace_content_map
        (definition 3 of "progress"). The digest function is this class's `_file_digest` (tests count its calls)."""
        return growth.workspace_content_map(ws, self._task_files, old, digest=self._file_digest)

    def _moved_since_last_resume(self, app, chat_id: str) -> bool:
        """Build 75 (item 156): did the run that just ended make real progress without ticking a plan step? True when a file this task
        wrote is new or has different CONTENT than at the previous decision (rewriting the same bytes does not count; a file that
        disappeared does not count; logs, databases and scratch do not count), or when a check or test command passed for the first
        time in this task. Never raises; the first call only records the baseline."""
        passes, self._new_passes = bool(self._new_passes), False
        try:
            ws = getattr(app, "workspace", None)
            if ws is None:
                return passes
            store = self.__dict__.setdefault("_resume_files", {})
            old = store.get(chat_id)
            now = self._content_map(ws, old or {})
            store[chat_id] = now
            if old is None:
                return passes
            moved = growth.workspace_moved(old, now)
            return passes or moved
        except Exception:
            return passes

    def _collect_changed(self, agent) -> None:
        """Build 58: remember the files this task has written or changed so far (the resume prompt lists them)."""
        try:
            if agent is None:
                return
            new = set(agent.passed_commands) - set(self._task_passed)  # build 75: checks newly passing
            self._new_passes = bool(new)
            self._task_passed = frozenset(set(self._task_passed) | new)
            self._place = getattr(agent, "place", None)
            if self._place is not None:  # build 125: files on the project's machine are not read again to compare them
                made = agent.changes_there() - self._task_made
                self._new_passes, self._task_made = self._new_passes or bool(made), self._task_made | made
            files = agent.task_files()
            for f in files:
                f = str(f).replace("\\", "/")
                if f not in self._task_files:
                    self._task_files = list(self._task_files) + [f]
        except Exception:
            pass

    def _files_note(self) -> str:
        """Build 58: the tail of every resume prompt: what is already in the workspace, and not to start over."""
        files = list(self._task_files)
        shown = ", ".join(files[:RESUME_FILES_SHOWN]) + (f" and {len(files) - RESUME_FILES_SHOWN} more" if len(files) > RESUME_FILES_SHOWN else "")
        have = f" Files written or changed so far in this task: {shown}." if files else ""
        if self._place is not None:
            return (have + f" Look at what is already there on {self._place.machine} first. Do not rewrite files that already work; continue from "
                    "what is there.")
        return (have + " Check the workspace first: look at what is already there. Do not rewrite files that already work; "
                "continue from what is there. For a long file, write the first part, then send every later part with "
                "append=true (without it the file is replaced).")

    def _decide_resume(self, app, summary: dict, plan: dict):
        """A run that stopped with plan steps still open, and without a real final answer, picks itself up: the
        step limit, a quiet or misread ending, or replies that could not be read. Up to MAX_AUTO_RESUMES times per task, then it stops for good
        and the owner is told. A canceled run never resumes."""
        status, final = str(summary.get("status", "")), str(summary.get("final", "")).strip()
        if self._cancel_requested.is_set() or status == "canceled":
            return None
        if self.queue_view():  # the person wrote something for the next turn: it replaces the automatic follow-up
            return None
        total, done = int(plan.get("total") or 0), int(plan.get("done") or 0)
        left = total - done
        # Build 54: a "done" whose message says the model-call budget ran out and asks for another run is a budget stop,
        # not a question to the person (it used to end here: the closing "want me to continue?" read as a question).
        budget_text = status == "done" and bool(final) and reports_budget_out(final)
        # Build 56: a "done" that plainly says the work is finished is the end, whatever the plan list still shows (the model
        # never ticked those steps). They are closed here; nothing resumes.
        finished = status == "done" and bool(final) and not budget_text and says_finished(final)
        if finished:
            if left > 0:
                app.bus.publish("agent", {"run": summary.get("run"), "kind": "warning", "data": {
                    "message": f"it said it was done, so {left} of {total} plan steps it never ticked are closed, not resumed"}})
            return None
        report_stop = status == "done" and bool(final) and left > 0 and (not _asks_the_user(final) or budget_text)
        unreadable = status == "parse_failed" and left > 0 and not summary.get("reply_help")
        if not (status == "budget" or (status == "done" and not final) or report_stop or unreadable or budget_text):
            return None
        if total <= 0 and not budget_text:
            return None  # no plan to go on with, or a real ending (a question, all steps done, a cancel, a loop or stall)
        rec = app.chats.record
        chat_id = rec["id"] if rec else ""
        n = self._auto_resumes.get(chat_id, 0)
        best_done, strikes = self._resume_progress.get(chat_id, (-1, 0))
        moved = self._moved_since_last_resume(app, chat_id)  # build 75 (item 156): always called, so the baseline moves on
        # An edited plan can lose a tick and later regain it. Count a step only the first time
        # it finishes in this task, even if it moves. Count-only plans use their high-water mark.
        completed = {plan_key(s["text"]) for s in plan.get("steps") or ()
                     if isinstance(s, dict) and s.get("done") and s.get("text")}
        advanced = bool(completed - self._task_completed) if completed else done > best_done
        self._task_completed |= completed
        strikes = 0 if best_done < 0 or advanced or moved else strikes + 1
        self._resume_progress[chat_id] = (max(done, best_done), strikes)
        if strikes >= self.MAX_NO_PROGRESS or n >= self.MAX_AUTO_RESUMES:
            if strikes >= self.MAX_NO_PROGRESS:
                msg = (f"stopped: no plan step was finished and no project file changed in the last {strikes} resumes, "
                       f"with {left} of {total} plan steps still open; it is stuck. Give it a new instruction, or a hint, to carry on")
            else:  # build 76: the cap, not a stuck run: it was still moving
                self._audit("resume_cap_hit", resumes=n, cap=self.MAX_AUTO_RESUMES, left=left, total=total)
                msg = (f"stopped: it reached the limit of {self.MAX_AUTO_RESUMES} automatic resumes for one task, "
                       f"with {left} of {total} plan steps still open. Type continue to let it go on")
            app.bus.publish("agent", {"run": summary.get("run"), "kind": "warning", "data": {"message": msg}})
            return None
        self._auto_resumes[chat_id] = n + 1
        self._extra_turns += 1  # build 57: a resume is an extra turn (counted, but only the goldfish check reads the cap; resumes stop at MAX_AUTO_RESUMES)
        if unreadable:
            task = (f"Continue: {left} of {total} plan steps are still open. Your last replies could not be read as tool calls. "
                    "Send exactly one tool call in the documented format and nothing after the closing brace, "
                    "then carry on with the next open step. When every step is done, report the result in plain words." + self._files_note())
            why = f"its last replies could not be read and {left} of {total} plan steps are open"
        elif left > 0:
            task = (f"Continue: {left} of {total} plan steps are still open. Carry on with the next open step. "
                    "When every step is done, report the result in plain words." + self._files_note())
            why = (f"it stopped with a progress report and {left} of {total} plan steps open" if report_stop
                   else f"{left} of {total} plan steps left")
        elif budget_text and total <= 0:
            task = ("Continue: your last run ended because it ran out of model calls. Carry on from where you stopped. "
                    "When the work is done, report the result in plain words." + self._files_note())
            why = "its last run said the model-call budget ran out"
        else:
            task = f"All {total} plan steps are done. Report the result in plain words, then stop." + self._files_note()
            why = "the plan is done but nothing was reported"
        reason = ("unreadable" if unreadable else "plan_open" if left > 0 else "budget_text" if budget_text and total <= 0 else "plan_done_no_report")
        self._audit("auto_resume", resume=n + 1, reason=reason, why=why, status=status, left=left, total=total,
                    extra_turns=self._extra_turns, files=len(self._task_files))
        return {"task": task, "why": why, "n": n}

    def _launch_resume(self, app, summary: dict, plan: dict, resume: dict) -> None:
        """Build 58: start the scheduled follow-up (`app.pending_resume` is already set, so `running` stayed true)."""
        task, why, n = resume["task"], resume["why"], resume["n"]
        source = _Resume(str(summary.get("run") or ""), self._run_chat_id, list(plan.get("steps") or ()), self._run_place)
        app.bus.publish("agent", {"run": summary.get("run"), "kind": "warning", "data": {
            "message": f"resuming on its own (resume {n + 1}): {why}"}})

        def fail(text: str) -> None:
            if getattr(app, "run_id", None) is not None or (getattr(app, "last_run", None) or {}).get("run", source.run) != source.run:
                return  # another task already owns the window
            app.clear_pending_resume()
            app.bus.publish("agent", {"run": summary.get("run"), "kind": "warning", "data": {"message": text}})
            app.bus.publish("resume_failed", {"run": summary.get("run")})
            try:
                notifier = getattr(app, "notifier", None)
                if notifier is not None:
                    proj = app.projects.active()
                    notifier.run_ended(summary, app.chats.record["id"] if app.chats.record else "", str((proj or {}).get("name") or ""))
            except Exception:
                pass
            _tell_phone_how_it_ended(app, summary)

        def go() -> None:
            time.sleep(0.5)
            if self._cancel_requested.is_set():
                fail("the automatic follow-up was canceled")
                return
            try:
                # The same model the run used: without it the resume went to whatever model the window had selected
                # (in the engine comparison a llama.cpp run resumed on Basalt, which had no graphics memory left).
                self.start(task, model=str(summary.get("model") or "") or None, max_steps=self._last_max_steps,
                           stream=self._last_stream, _resume=source, origin=getattr(self, "_last_origin", "remote_ui"),
                           request=getattr(self, "_user_request", "") or None)  # build 95: the checks judge the work against what the person asked
            except Exception as exc:
                fail(f"could not resume on its own: {clean(exc)}")

        threading.Thread(target=go, name="trigami-auto-resume", daemon=True).start()

    # ---- 2.0 first run (S2, S10) ----------------------------------------------------------------------------------------------
    _first_calls: dict = {}    # class default; __init__-less test Runners share it harmlessly (keys are run ids)
    _first_tickers: dict = {}

    def _first_run_begin(self, run_id: str, entry) -> None:
        try:
            if "_first_calls" not in self.__dict__:
                self._first_calls, self._first_tickers = {}, {}
            self._first_calls[run_id] = 0
            from .wake_api import waking_stage
            pub = self.app.bus.publish
            self._first_tickers[run_id] = WakeTicker(pub, run_id, lambda e=entry: waking_stage(e), after_s=ENGINE_WAKING_AFTER_S)
        except Exception:  # noqa: BLE001
            pass

    def _first_run_event(self, run_id: str, kind: str) -> None:
        try:
            t = self._first_tickers.get(run_id)
            if kind == "model":
                self._first_calls[run_id] = self._first_calls.get(run_id, 0) + 1
            if t is None:
                return
            if kind in ("model", "delta", "thinking", "error"):
                t.stop()  # the model answered (or the call failed): the waking line goes away for this run
            elif kind == "model_waiting" and not self._first_calls.get(run_id):
                # The agent sends model_waiting only for a cold model (no answer in this process for 30 min) after 15 s of quiet, so a
                # warm model with a slow prefill never shows the line. The count starts at those 15 s.
                t.begin(already_s=ENGINE_WAKING_AFTER_S)
        except Exception:  # noqa: BLE001
            pass

    def _first_run_end(self, run_id: str) -> int:
        """Stop the waking ticks and return how many model calls answered in this run."""
        t = self._first_tickers.pop(run_id, None)
        if t is not None:
            try:
                t.stop()
            except Exception:  # noqa: BLE001
                pass
        return int(self._first_calls.pop(run_id, 0) or 0)

    def _on_event(self, run_id: str, kind: str, data: dict) -> None:
        if run_id in self._abandoned_runs():
            return  # a force-ended run's late events must not reach the page or the next run's plan
        if kind == "retry":
            outcomes.note("retry")
        self._first_run_event(run_id, kind)
        if kind == "delta":  # streamed text: batched, sent as the top-level `delta` event
            self._deltas.add(run_id, str(data.get("text", "")))
            return
        if kind == "thinking":  # the model is thinking: size only, about once a second, never logged
            self.app.bus.publish("thinking", {"run": run_id, "step": data.get("step"), "chars": int(data.get("chars", 0))})
            return
        if kind == "model_waiting":  # from the agent's wait timer thread: its own event, never touches the delta batch
            self.app.bus.publish("model_waiting", {"run": run_id, "step": data.get("step"),
                                                   "message": clean(str(data.get("message", "")))[:300]})
            return
        self._deltas.flush()
        if kind in ("step", "limit_raised"):
            self._progress_note(run_id, kind, data)
        if self._tally is not None:
            self._tally.see(kind, data)
        if kind == "tool" and isinstance(data.get("args"), dict) and isinstance(data["args"].get("content"), str):
            # File contents are sizes only in the activity log (the confirm card has the diff).
            data = {**data, "args": {**data["args"], "content": f"[{len(data['args']['content'])} characters]"}}
        data = _scrub(data)
        if kind == "tool":
            self.app.chats.note_tool(str(data.get("name", "")), call_path(data.get("args")))  # build 76 (item 167): the path only
            self._note_tool_for_stop(data)
            self._live_files_note(str(data.get("name", "")), data.get("args"), str(data.get("status", "")))
        self.app.note_agent_event(kind, data)
        self.app.bus.publish("agent", {"run": run_id, "kind": kind, "data": data})
        if kind == "tool" and data.get("name") in ("remember", "forget") and data.get("status") == "ok":
            # One plain line in the chat: what was saved (or removed) and where.
            line = str(data.get("output", "")).strip()
            if line.startswith(("Saved to", "Removed from")):
                self.app.bus.publish("agent", {"run": run_id, "kind": "memory", "data": {"message": line[:400]}})

    # ---- jobs (build 27 piece 3) --------------------------------------------------------------------
    @property
    def job_active(self) -> bool:
        t = self._job_thread
        return t is not None and t.is_alive()

    def job_snapshot(self) -> dict:
        """The job of the active project as the page shows it, or {}. A job file that says it is running while no
        loop of this window is on it was cut off (the app closed); it is shown as stopped, so Resume is offered."""
        from ..job import packet as pk
        try:
            packet = pk.load(self.app.workspace)
        except pk.PacketError:
            return {}
        if packet is None:
            return {}
        snap = packet.snapshot()
        if packet.state in pk.LIVE_STATES and not self.job_active:
            snap["state"] = "stopped"
            snap["reason"] = snap["reason"] or "The app was closed while this job was running."
        snap["live"] = self.job_active
        if packet.team:
            registry, _err, _path = self.app.registry()
            packet.state = snap["state"]  # a job that is not running shows no turn as running
            snap["turns"] = team_mod.Team(registry, self.app.home, self.app.workspace, None).lines(packet)
        return snap

    # ---- team jobs (build 127) ----------------------------------------------------------------------
    @property
    def team_job_active(self) -> bool:
        """A team job is running. The page's early wake and warm-up wait for it, so they do not push out the model whose turn it is."""
        return self.job_active and getattr(self._job, "team", None) is not None

    def _saved_team(self) -> dict:
        """The team saved with the active project, or {}."""
        team = (self.app.projects.active() or {}).get("team")
        return dict(team) if isinstance(team, dict) and team.get("build") else {}

    def team_choices(self) -> dict:
        """What "Build with a team" offers: the models on the person's own hardware, and what each picker starts on."""
        app = self.app
        registry, _err, _path = app.registry()
        models = [{"name": name, "label": getattr(entry, "label", "") or name} for name, entry in registry.items()
                  if not team_mod.not_for_a_team(app.home, registry, name)]
        allowed = [m["name"] for m in models]
        saved = self._saved_team()
        first = app.model if app.model in allowed else (allowed[0] if allowed else "")
        pick = {k: saved.get(k) if saved.get(k) in allowed else first for k in ("plan", "build", "check")}
        extra = saved.get("extra")  # none unless it was picked and can still be used
        pick["extra"] = extra if extra in allowed and extra not in (pick["plan"], pick["check"]) else ""
        return {"models": models, "saved": bool(saved), "pick": pick}

    def forget_team(self) -> dict:
        """`/job` in this project goes back to the one model that is picked."""
        project = self.app.projects.active()
        if project:
            self.app.projects.update(project["id"], team={})
        return {"ok": True}

    def start_job(self, goal: object, model: object = None, team: object = None) -> dict:
        """Start a job on this window's model and project: the planner cuts the goal into milestones and the loop runs
        them one by one on its own thread. Same checks as starting a run.

        `team` ({plan, build, check, extra}) comes from "Build with a team" and is saved with the project; without it a project's
        saved team is used. A team's Build pick wins over `model`, the one the composer sends along."""
        if not isinstance(goal, str) or not goal.strip():
            raise ApiError(400, "goal must be a non-empty string")
        if len(goal) > MAX_GOAL_CHARS:
            raise ApiError(400, f"goal is too long (limit {MAX_GOAL_CHARS} characters)")
        if model is not None and not isinstance(model, str):
            raise ApiError(400, "model must be a model name")
        if team is not None:
            if not isinstance(team, dict) or not team.get("build") or \
                    any(not isinstance(team.get(k, ""), str) for k in ("plan", "build", "check", "extra")):
                raise ApiError(400, "team must name a Build model, and model names for Plan and Check")
            team = {k: str(team.get(k, ""))[:64] for k in ("plan", "build", "check", "extra") if k != "extra" or team.get(k)}
            why = team_mod.extra_clash(team)
            if why:
                raise ApiError(400, why)
        return self._launch_job("start", goal.strip(), model, team)

    def resume_job(self) -> dict:
        return self._launch_job("resume", "", None)

    def stop_job(self) -> dict:
        """Stop the job: the active run is canceled and nothing more is started. Without a loop in this window the
        stop is written into the job file, which a loop in another program also checks."""
        loop = self._job
        if self.job_active and loop is not None:
            loop.cancel()
            return {"ok": True, "stopping": True}
        from ..job import packet as pk
        try:
            return {"ok": True, "stopping": bool(pk.request_stop(self.app.workspace))}
        except pk.PacketError:
            return {"ok": True, "stopping": False}

    def _launch_job(self, how: str, goal: str, model, picked: dict | None = None) -> dict:
        from ..audit import AuditLog
        from ..job import gitops
        from ..job import packet as pk
        from ..job.loop import JobLoop
        from ..job.settings import build_planner
        app = self.app
        with self._lock:
            if app.run_id is not None:
                raise ApiError(409, "a run is already active")
            if self.job_active:
                raise ApiError(409, "a job is already running in this window")
            registry, err, _reg_path = app.registry()
            ws = app.workspace
            problem = workspace_problem(ws)
            if problem:
                raise ApiError(400, f"refusing to use {problem} as the workspace. Pick a dedicated folder.")
            if gitops.find_git() is None:
                raise ApiError(400, gitops.NO_GIT)
            if how == "resume":
                try:
                    packet = pk.load(ws)
                except pk.PacketError as exc:
                    raise ApiError(400, clean(exc)) from None
                if packet is None:
                    raise ApiError(404, "there is no job in this project to resume")
                if packet.state == "done":
                    raise ApiError(409, "that job already finished")
                model = model or (packet.model if packet.model in registry else None)
                team = dict(packet.team)
                if team:  # its Build model is the job's own; the other turns are skipped if theirs cannot be used any more
                    if packet.model not in registry:  # the picked model never steps in
                        raise ApiError(400, f"the job file names no Build model that is set up here ({clean(packet.model)[:80] or 'none'}). "
                                            "Start a new job, or resume it with `trigami job resume --model NAME`.")
                    model = team["build"] = packet.model
            else:
                team = picked or self._saved_team()
                if team:
                    model = team["build"]
            if team:
                wanted = ("build",) if how == "resume" else ("build", "plan", "check", "extra")
                for who in dict.fromkeys(team.get(k, "") for k in wanted):
                    why = team_mod.not_for_a_team(app.home, registry, who) if who else ""
                    if why:
                        hint = " Pick again in Build with a team." if how == "start" and not picked else ""
                        raise ApiError(400, f"{clean(who)[:80]} cannot be in a team: {why}.{hint}")
            name = model if isinstance(model, str) and model else app.model
            if not name:
                raise ApiError(400, err or "no model selected")
            entry = registry.get(name)
            if entry is None:
                raise ApiError(400, f"unknown model '{clean(name)[:80]}'")
            try:
                workplace.no_job(app.home, ws)
                ws.mkdir(parents=True, exist_ok=True)
                settings = effective_settings(ws, app.home)
                _remote_gui_check(app, settings)
            except (ConfigError, ValueError, OSError) as exc:
                raise ApiError(400, clean(exc)) from None
            planner = build_planner(registry, entry, app.home, private=bool(settings.private_mode), cloud_allowed=True,
                                    trust_env=app.trust_env, note=self._job_note, **({"override": "local"} if team else {}))
            audit = AuditLog(audit_log_path(app.home), {"via": "gui", "workspace": str(ws.resolve())})
            # Check-ins are read once, when the job starts: a project that turns them on later affects the next job.
            # The MCP worker never builds this hook: it is headless, so its jobs never pause (mcpserver/engine.py).
            hook = None
            if settings.job_checkins:
                hook = lambda i, digest, diff_stat: self._job_checkin(loop, i, digest, diff_stat, settings.job_checkin_minutes)
            loop = JobLoop(ws, None, planner, self._job_event, audit, hook, cancel_run=self.cancel)
            loop.grow_mode = self._grow_setting()  # build 79: read once, when the job starts or resumes
            loop.unmetered = growth.is_unmetered(entry)  # build 85: no ceiling of ours on a model that costs nothing per call
            proj_name = str((app.projects.active() or {}).get("name") or "")  # the job's own project, kept if the page switches later
            proj_pid = str((app.projects.active() or {}).get("id") or "")
            if hasattr(planner, "set_usage"):  # build 81: planning calls go to the usage ledger under this project
                planner.set_usage(app.home, proj_name, caller="you", project_id=proj_pid)
            loop.on_grow = lambda text, _p=proj_name: self._job_grew(text, _p)

            def run_once(task, context, plan, base, model=None, kind=""):
                if model is None:
                    return self._job_run_once(loop, name, task, context, plan, base)
                # a team job names the turn's model, and what comes as `context` is its proposal
                return self._job_run_once(loop, model, task, "", plan, base, brief=context, kind=kind)

            loop.run_once = run_once
            loop.run_test = lambda command: self._job_test(loop, name, command)
            loop.quiet_test = lambda command: self._job_quiet_test(loop, name, command)
            mates = {k: team[k] for k in ("plan", "check", "extra") if team.get(k)} if team else {}
            if team and (mates or how == "resume"):
                loop.team = team_mod.Team(registry, app.home, ws, lambda *a: self._job_judge(loop, name, *a), trust_env=app.trust_env,
                                          picked=lambda: app.model or "",
                                          record={"project": proj_name, "project_id": proj_pid, "caller": "you"})
            from .. import stack as stack_mod
            loop.stack_hook = stack_mod.job_hook(ws, **self._stack_args(audit))
            self._cancel_requested.clear()
            self._job = loop
            self._job_thread = threading.Thread(target=self._job_main, name="trigami-job", daemon=True,
                                                args=(loop, how, goal, name, mates))
            self._job_thread.start()
            if picked and proj_pid:
                try:
                    app.projects.update(proj_pid, team=picked)
                except (ApiError, OSError):
                    pass  # the job runs; only the picks are not remembered
        return {"ok": True, "started": True}

    def _job_main(self, loop, how: str, goal: str, name: str, mates: dict | None = None) -> None:
        packet = None
        try:
            if how != "start":
                packet = loop.resume()
            else:
                packet = loop.start(goal, name, team=mates) if mates else loop.start(goal, name)
        except Exception as exc:  # the loop reports its own failures; this is the last net
            self._job_note(f"The job stopped unexpectedly ({type(exc).__name__}).")
        finally:
            self._job = None
            if packet is not None:
                self._job_phone(packet)
                self._job_notice(packet)

    def _job_notice(self, packet) -> None:
        """Build 84 (item 177a, 225 rule 6): a job that ended also goes through the Notifier (in-app notice, web push, ntfy, email), the
        same as a chat run. Telegram is not sent here (its text is `_job_phone`'s; the Telegram channel sends nothing itself), so there
        is no double message. Only a fixed status phrase and the project name leave; never the goal or the reason."""
        # done with a failing test is its own fixed phrase, never just "Finished" (the reason names the step and stays here)
        state = {"done": "finished", "failed": "failed", "stopped": "stopped"}.get(getattr(packet, "state", ""))
        notifier = getattr(self.app, "notifier", None)
        if state is None or notifier is None:
            return
        fails = state == "finished" and bool(getattr(packet, "reason", ""))
        try:
            proj = self.app.projects.active()
            notifier.run_ended({"run": str(getattr(packet, "id", "") or ""), "status": "done" if state == "finished" else state,
                                "card": {"state": "needs_you" if fails else state}, "test_fails": fails},
                               "", str((proj or {}).get("name") or ""))
        except Exception:
            pass

    def _job_phone(self, packet) -> None:
        phone = getattr(self.app, "_phone", None)
        proj = self.app.projects.active()
        if phone is None or packet.state in ("planning", "running", "waiting"):
            return
        words = {"done": "the job is done", "failed": "the job failed", "stopped": "the job stopped"}.get(packet.state, packet.state)
        try:
            phone.notify_text(f"{proj['name'] if proj else 'Trigami'}: {words}" + (f" ({packet.reason[:120]})" if packet.reason else "."))
        except Exception:
            pass

    def answer_checkin(self, task: object) -> bool:
        """A chat message while the job waits between milestones answers the wait instead of starting a run. "continue",
        "go", "ok" or nothing continues with no note; any other text is the note for the next milestone. True when a
        job was waiting and took the message."""
        if task is not None and not isinstance(task, str):
            return False
        with self._checkin_lock:
            wait = self._checkin
            if wait is None:
                return False
            text = (task or "").strip()
            wait["note"] = "" if not text or text.lower() in CHECKIN_CONTINUE_WORDS else clean(text)[:MAX_NOTE]
            wait["event"].set()
            return True

    def _job_checkin(self, loop, index: int, digest: str, diff_stat: str, minutes: int) -> str:
        """The loop's check-in hook (job thread): tell the owner what passed, then wait for an answer. The run lock is
        not held here (each run and acceptance test takes and releases it), so the owner can use the app meanwhile.
        Returns the owner's note or "". Ends early when the job is stopped."""
        p = loop.packet
        total = len(p.milestones)
        title = p.milestones[index]["title"]
        lines = [clean(digest).strip()]
        if diff_stat:
            lines.append("Changes:\n" + clean(diff_stat).strip())
        lines.append("Say continue, or write a note for the next milestone.")
        self.app.bus.publish("agent", _scrub({
            "run": self.app.run_id or getattr(self, "_job_last_run", "") or "", "kind": "job_checkin",
            "data": {"index": index + 1, "total": total, "title": title, "digest": digest, "diff_stat": diff_stat,
                     "message": "\n\n".join(lines)}}))
        phone = getattr(self.app, "_phone", None)
        proj = self.app.projects.active()
        sent = False
        if phone is not None:  # the bridge exists once Settings was opened, paired or not: notify_text says if it sent
            try:
                sent = bool(phone.notify_text(f"{proj['name'] if proj else 'Trigami'}: milestone {index + 1} of {total} "
                                              f"passed ({title}). Say continue or send a note."))
            except Exception:
                sent = False
        if not sent:
            self._job_note("No phone is paired (or the phone link is off), so the check-in was not sent to a phone.")
        wait = {"event": threading.Event(), "note": "", "canceled": False, "title": title, "index": index + 1, "total": total}
        limit = minutes * CHECKIN_SECONDS_PER_MINUTE if minutes > 0 else None
        started = time.monotonic()
        with self._checkin_lock:
            self._checkin = wait
        try:
            while not wait["event"].wait(CHECKIN_POLL_S):
                if loop.stopping or self._cancel_requested.is_set():
                    return ""
                if limit is not None and time.monotonic() - started >= limit:
                    self._job_note(f"No answer after {minutes} minute{'s' if minutes != 1 else ''}; continuing on its own.")
                    return ""
        finally:
            with self._checkin_lock:
                self._checkin = None
        return "" if wait.get("canceled") else wait["note"]

    # ---- the message queue (build 60) ------------------------------------------------------
    MAX_QUEUED = 10
    _queue_lock = threading.Lock()  # class defaults: a Runner built without __init__ in a test still works

    def _queues(self) -> dict:
        return self.__dict__.setdefault("_queue", {})

    def _chat_key(self) -> str:
        app = self.__dict__.get("app")
        rec = app.chats.record if app is not None else None
        return rec["id"] if rec else ""

    def queue_add(self, task: str, model: object = None, *, origin: str) -> str:
        task = task.strip()
        if not task:
            raise ApiError(400, "task must be a non-empty string")
        if len(task) > MAX_TASK_CHARS:
            raise ApiError(400, "task is too long")
        item = {"id": uuid.uuid4().hex[:8], "task": task, "model": model if isinstance(model, str) and model else None,
                "origin": origin if origin in ("ui", "remote_ui") else "remote_ui"}  # who asked is kept, so a waiting message from a phone stays a phone message
        with self._queue_lock:
            q = self._queues().setdefault(self._chat_key(), [])
            if len(q) >= self.MAX_QUEUED:
                raise ApiError(409, f"{self.MAX_QUEUED} messages are already waiting. Remove one first.")
            q.append(item)
        self.app.bus.publish("queue", {"queue": self.queue_view()})
        return item["id"]

    def queue_view(self, chat_id: str | None = None) -> list[dict]:
        with self._queue_lock:
            return [{"id": i["id"], "task": i["task"]} for i in self._queues().get(self._chat_key() if chat_id is None else chat_id, [])]

    def queue_edit(self, qid: str, task: str, origin: str) -> None:
        """An edit from any device but this screen turns the waiting message into a remote one (it is then never a screen task)."""
        task = (task or "").strip()
        if not task or len(task) > MAX_TASK_CHARS:
            raise ApiError(400, "task must be a non-empty string")
        with self._queue_lock:
            for i in self._queues().get(self._chat_key(), []):
                if i["id"] == qid:
                    i["task"] = task
                    if origin != "ui":
                        i["origin"] = "remote_ui"
                    break
            else:
                raise ApiError(404, "that message is no longer waiting")
        self.app.bus.publish("queue", {"queue": self.queue_view()})

    def queue_remove(self, qid: str) -> None:
        with self._queue_lock:
            q = self._queues().get(self._chat_key(), [])
            n = len(q)
            q[:] = [i for i in q if i["id"] != qid]
            if len(q) == n:
                raise ApiError(404, "that message is no longer waiting")
        self.app.bus.publish("queue", {"queue": self.queue_view()})

    def queue_clear(self, chat_id: str) -> None:
        with self._queue_lock:
            self._queues().pop(chat_id, None)

    def queue_pop(self) -> dict | None:
        with self._queue_lock:
            q = self._queues().get(self._chat_key(), [])
            item = q.pop(0) if q else None
        if item is not None:
            self.app.bus.publish("queue", {"queue": self.queue_view()})
        return item

    def queue_start_next(self, start) -> bool:
        """Take the first waiting message and start it with `start(item)`. A start that fails puts it back and says so."""
        item = self.queue_pop()
        if item is None:
            return False
        try:
            start(item)
            return True
        except Exception as exc:
            with self._queue_lock:
                self._queues().setdefault(self._chat_key(), []).insert(0, item)
            self.app.bus.publish("queue", {"queue": self.queue_view()})
            self.app.bus.publish("agent", {"run": "", "kind": "warning", "data": {
                "message": "The next waiting message could not start: " + clean(getattr(exc, "message", None) or exc)[:200]}})
            return False

    def _drain_queue(self, summary: dict, was_canceled: bool = False) -> None:
        """A run ended for good: send the first waiting message. After a Cancel the queue holds (Stop and send now does its own
        start); after an error it still goes, so one failed run does not strand the rest."""
        if str(summary.get("status", "")) == "canceled" or was_canceled:
            return
        from . import api as _api
        self.queue_start_next(lambda item: _api.start_queued(self.app, item))

    def checkin_view(self) -> dict | None:
        """The question a job is waiting on between milestones (for the page's reply box), or None."""
        with self._checkin_lock:
            wait = self._checkin
            if wait is None:
                return None
            return {"title": str(wait.get("title", "")), "index": wait.get("index", 0), "total": wait.get("total", 0)}

    def _leave_notes(self, summary: dict, agent) -> None:
        """Build 125: a run that ends without finishing leaves its newest summary for its chat turn, with secrets taken out. It is not part of
        `summary`, which the page, the add-ons and the phone get."""
        notes = "" if summary.get("status") == "done" else getattr(agent, "newest_summary", "")
        self.app.run_notes = (summary.get("run"), redact.scrub(clean(notes)) if isinstance(notes, str) else "")

    def force_end(self) -> bool:
        """Cancel did not end the run in time (its thread is stuck in a call that ignores the flag). Free the app anyway:
        the run is recorded as canceled, the run lock is released, and the stuck thread's late cleanup is skipped. True
        when a run was ended this way."""
        app = self.app
        with self._lock:
            run_id = app.run_id
            if run_id is None or threading.current_thread() is self._thread:
                return False
            self._abandoned_runs().add(run_id)
            self._first_run_end(run_id)  # 2.0 (S10): no "engine waking" line outlives a run that was force-ended
            ev = self._cancel_requested
        ev.set()  # this run's own Event (nothing newer has started: run_id is still the active one)
        app.broker.cancel_all("cancel")
        self._end_started_processes(run_id)  # build 69: a command or model program still going is ended with the run
        try:
            self._runlock.release()
        except Exception:
            pass
        toolbox = getattr(getattr(self._agent, "executor", None), "toolbox", None)
        summary = {"run": run_id, "status": "canceled", "final": self._stopped_words(self._agent, forced=True),
                   # build 125: the turn can hold notes now, so it carries the same marks as the turn of a run that ended by itself
                   "used_memory": bool(getattr(getattr(toolbox, "memory_used", None), "any", False)),
                   "desktop_read": bool(getattr(toolbox, "desktop_read", False)),
                   "steps": int((self._stop_stats or {}).get("tools", 0)), "model": "", "timing": None, "pending_resume": False,
                   "stopped": True, "forced": True}
        self._leave_notes(summary, self._agent)
        app.end_run(summary, pending_resume=False, run_id=run_id)
        app.bus.publish("run_end", summary)
        return True

    def _job_event(self, kind: str, data: dict) -> None:
        if kind == "job":
            self.app.bus.publish("job", _scrub(data))
        elif kind == "note":
            self._job_note(str(data.get("message", "")))

    def _chat_stack(self, run_id: str, task: str, context: str, ws, audit, cancel=None) -> str:
        """A build-type chat message in a project with no stored tool choice: pick the tools (one locked card at most)
        and tell the model. A project with a stored choice only gets its line. Never stops the run."""
        from .. import stack as stack_mod
        cancel = cancel if cancel is not None else self._cancel_requested
        args = self._stack_args(audit, cancel)
        args["emit"] = lambda text: self.app.bus.publish(
            "agent", {"run": run_id, "kind": "memory", "data": {"message": clean(text)[:600]}})
        args["ask"] = self._install_ask(run_id, cancel)
        args["is_canceled"] = cancel.is_set
        base = str(context or "")
        try:
            out = stack_mod.chat_prepare(ws, task, **args)
            if out is None:
                return base
            if out.note:
                args["emit"](out.note)
            extra = out.line + "." + (f" Tell the user: {out.note}" if out.note else "")
            return (base + "\n\n" + extra).strip()
        except Exception:
            return base

    def _admin_alerts(self, run_id: str, cancel=None):
        """Build 38a: the "Windows will ask for administrator approval" alert for this window: a locked choice card in the
        chat (which the phone and the browser notification also show) and one status line while a prompt is open."""
        from .. import adminalert
        cancel = cancel if cancel is not None else self._cancel_requested
        app = self.app

        def ask(reason: str, command_text: str, still_open) -> str:
            return app.broker.ask_choice(run_id, adminalert.TOOL, reason, adminalert.RULE, adminalert.CHOICES,
                                         cancel.is_set, still_open, command_text)

        def ask_helper(reason: str, command_text: str, still_open) -> str:
            return app.broker.ask_choice(run_id, adminalert.TOOL_HELPER, reason, adminalert.RULE_HELPER, adminalert.CHOICES_HELPER,
                                         cancel.is_set, still_open, command_text)

        def on_wait(active: bool) -> None:
            app.bus.publish("admin_wait", {"run": run_id, "active": bool(active)})
            phone = getattr(app, "_phone", None)
            if active and phone is not None:
                try:
                    phone.notify_text(adminalert.waiting_note())
                except Exception:
                    pass

        def note(text: str) -> None:
            app.bus.publish("agent", {"run": run_id, "kind": "memory", "data": {"message": clean(text)[:600]}})

        return adminalert.Alerts(ask=ask, on_wait=on_wait, note=note, ask_helper=ask_helper)

    def _install_ask(self, run_id: str, cancel=None):
        """The stack.install approval card. Locked: only the "Approve installs too" switch under Braveheart answers it, and
        `auto_install()` lets stack.ensure write that into the audit log."""
        from .. import stack as stack_mod
        app = self.app

        def ask(tool: str, args: dict, reason: str) -> bool:
            return app.broker.ask(run_id, tool, reason, stack_mod.ASK_RULE, (cancel or self._cancel_requested).is_set)

        ask.auto_install = app.broker.installs_auto
        return ask

    def _stack_args(self, audit, cancel=None) -> dict:
        """What stack.ensure needs from this window: the locked approval card, a progress line in the chat and the
        tool-folder registration (build 36 "pick the right tools")."""
        from .. import stack as stack_mod
        from .projects import ProjectStore
        app = self.app
        proj = str((app.projects.active() or {}).get("name") or "")

        def keep_out() -> list:  # same rule as session._attach_tool_folders: no project folder becomes a tool folder
            return [Path(p["path"]) for p in ProjectStore(app.home).all()]

        ask = self._install_ask(app.run_id or "job", cancel)  # a locked card: only "Approve installs too" under Braveheart answers it

        run_id = app.run_id or "job"
        alerts = self._admin_alerts(run_id, cancel)
        return {"ask": ask, "audit": audit, "is_canceled": (cancel or self._cancel_requested).is_set, "register": stack_mod.default_register(app.home, audit, proj, keep_out),
                "emit": self._job_note, "alerts": alerts, "install_scope": lambda: app.config.advanced().get("install_scope", "user")}

    def _job_note(self, text: str) -> None:
        """One plain line in the chat from the job (which model plans, a milestone passed, a rollback)."""
        if text:
            self.app.bus.publish("agent", {"run": self.app.run_id or "", "kind": "memory", "data": {"message": clean(text)[:600]}})

    def _grow_setting(self) -> str:
        """The saved "Let big jobs grow" mode (on or off); the default when it cannot be read."""
        try:
            return self.app.config.grow_mode()
        except Exception:
            return growth.DEFAULT_MODE

    def _apply_growth(self, agent, job: bool, entry=None) -> None:
        """Build 79 (NEXT_BUILD 198): a chat run grows by the saved setting; a job run takes the mode and the most steps the job loop
        allows it (`_job_grow`, set by `_job_run_once`). A run with no job values and no setting keeps the agent's defaults.
        Build 85 (NEXT_BUILD 237): a model that costs nothing per call (growth.is_unmetered, not "localhost") has no ceiling."""
        if job:
            g = self._job_grow
            if g:
                agent.grow_mode = g["mode"]
                agent.raise_ceiling = g["ceiling"]
                agent.unmetered = bool(g.get("unmetered"))
        else:
            agent.grow_mode = self._grow_setting()
            agent.unmetered = growth.is_unmetered(entry)

    def _job_grew(self, text: str, project: str | None = None) -> None:
        """The job's limits were raised for the first time: one notice through the Notifier (per-kind switch respected).
        `project` is the job's own project name, read when the job started (review: the page may have switched since)."""
        notifier = getattr(self.app, "notifier", None)
        if notifier is None:
            return
        if project is None:
            project = str((self.app.projects.active() or {}).get("name") or "")
        notifier.job_grew(project, text)

    def _job_run_once(self, loop, name: str, task: str, context: str, plan, base, *, brief: str = "", kind: str = "") -> dict:
        """One run of the job, synchronously on the job thread. The same setup and run code as a run the user starts
        (`_build`, `_run`), with the run lock held for this run only and `app.run_id` set for it, so Stop, the activity
        view and `run_end` behave as always. Nothing resumes it on its own: the loop decides what comes next."""
        app = self.app
        if loop.stopping:
            return {"status": "canceled", "final": "Canceled.", "steps": 0, "plan": plan or [], "base": base}
        side = kind in team_mod.TOOLS  # build 127: a team job's ideas or check turn: its own tools and steps, no milestones
        label = f"Job, {kind} turn ({loop.team.label(name)})" if side else self._job_label(loop, task)
        from ..job.headless import EventTally
        end = time.monotonic() + JOB_LOCK_WAIT_S
        while True:
            with self._lock:
                self._job_same_folder(loop)
                if app.run_id is not None:
                    raise ApiError(409, "a run is already active")
                prev = app.chats.begin(label)
                try:
                    steps = min(team_mod.STEPS[kind], loop.run_limit()) if side else loop.run_limit()
                    b = self._build(name, steps, None, True, **({"only": team_mod.TOOLS[kind]} if side else {}),
                                    recall=False, origin="job")  # build 64: a job's answer may go to a cloud model
                    break
                except ApiError as exc:
                    app.chats.restore(prev)
                    if not self._lock_busy(exc) or loop.stopping or time.monotonic() >= end:
                        raise
            time.sleep(2.0)  # another program (the worker, the command line) has the run lock between our runs
        with self._lock:
            self._agent = None
            self._tally = EventTally(plan)
            self._resume_plan = [dict(s) for s in (plan or []) if isinstance(s, dict)] or None
            self._carry = None
            if isinstance(base, dict):  # the review base and count of this attempt, carried by the loop
                hc = base.get("help_counts")
                review_base = {"sha": base.get("sha", ""), "snap": base.get("snap")}
                for flag in ("repair_used", "output_retry_used", "finish_checked", "had_refusal", "ran"):
                    if base.get(flag):
                        review_base[flag] = True
                self._carry = (int(base.get("review_cycles") or 0), review_base,
                               tuple(int(x) for x in hc[:2]) if isinstance(hc, (list, tuple)) and len(hc) >= 2 else None, (), 0,
                               base.get("stuck") if isinstance(base.get("stuck"), dict) else None)  # build 85: a check still failing at the end of the last run
            app.begin_run(b.run_id)
            self._register_run_scope(b.run_id)  # build 71: the run owns its scope from the moment it exists (a Cancel before the thread starts finds it)
            self._job_last_run = b.run_id  # a check-in between milestones names the run that just finished
            rec = app.chats.record
            app.broker.set_scope(rec["id"] if rec else "")
        if side:
            team_mod.put_no_question(b.session, loop.packet)
        else:
            team_mod.guard_building(b.session, loop.packet)
        own = loop.__dict__.setdefault("own_files", {})  # files this job's runs created, carried run to run
        b.session.toolbox.adopt_created(own)
        try:
            if not side:
                loop.unmetered = growth.is_unmetered(b.entry)
                ceiling = getattr(loop, "run_ceiling", None)
                self._job_grow = {"mode": getattr(loop, "grow_mode", growth.DEFAULT_MODE),
                                  "ceiling": int(ceiling()) if callable(ceiling) else None, "unmetered": loop.unmetered}
            return self._run(b.run_id, b.session, b.entry, task, b.max_steps, b.compact_at, b.ws,
                             bool(b.adv["probe_recall"]) and not side,  # its question is one a team must not add
                             True, context, b.instructions, job=True, display=label,
                             milestones=None if side else loop.milestones_view, cancel=b.cancel,
                             **({"brief": brief} if brief else {}), **({"side": True} if side else {}),
                             **({} if (mine := team_mod.own_words(loop.packet, side)) is None else {"words": mine}))
        finally:
            self._job_grow = None
            own.update(b.session.toolbox.created_files())
            self._tally = None
            self._carry = None
            self._resume_plan = None

    @staticmethod
    def _lock_busy(exc: ApiError) -> bool:
        return exc.status == 409 and "busy with a task" in exc.message

    def _job_same_folder(self, loop) -> None:
        """A job belongs to the folder it started in. If the active project was switched between two runs, nothing more is
        started in the wrong folder; the loop stops with this reason (the job file stays where it was)."""
        try:
            same = Path(self.app.workspace).resolve() == Path(loop.workspace).resolve()
        except OSError:
            same = False
        if not same:
            raise ApiError(409, "the active project changed while the job was running; switch back to the job's project and resume it")
        try:
            workplace.no_job(self.app.home, self.app.workspace)  # build 125: the project was moved to a machine in the meantime
        except ConfigError as exc:
            raise ApiError(409, clean(exc)) from None

    @staticmethod
    def _job_label(loop, task: str) -> str:
        p = loop.packet
        i = p.current() if p else -1
        if p is None or i < 0:
            return task[:200]
        cont = "continue: " if task.startswith("Continue:") else ""
        return f"Job, milestone {i + 1} of {len(p.milestones)}: {cont}{p.milestones[i]['title']}"

    def _job_test(self, loop, name: str, command: str) -> tuple[bool, str]:
        """The acceptance command, through a fresh session's shell tool: the same policy, audit, sandbox and confirm
        cards as any command the model runs."""
        from ..job.loop import judge_shell

        def run(session):
            res = session.executor.run("shell", {"command": command}, harness_command=True)
            return judge_shell(res.status, res.text)

        return self._job_command(loop, name, run)

    def _job_quiet_test(self, loop, name: str, command: str) -> tuple[str, str]:
        """A test that has run before, run again: what would need a question is not run."""
        from ..job.headless import quiet_shell
        return self._job_command(loop, name, lambda session: quiet_shell(session.executor, command), warm=False)

    def _job_judge(self, loop, name: str, language: str, test: str, commands) -> tuple:
        """A team checker's test, in a session of its own. Only inside the OS sandbox, where it runs by the rule of a milestone
        test; with the sandbox off it is not run at all."""
        def judge(session):
            team_mod.put_no_question(session, loop.packet)
            return team_mod.judge_with(session.executor.run, session.workspace, language, test, commands,
                                       confined=team_mod.confined(session.executor))

        return self._job_command(loop, name, judge, warm=False)

    def _job_command(self, loop, name: str, use, warm: bool = True):
        """`use(session)` on a fresh session of the job's model. Counts as a run while it works (run lock, `app.run_id`)."""
        app = self.app
        end = time.monotonic() + JOB_LOCK_WAIT_S
        while True:
            with self._lock:
                self._job_same_folder(loop)
                if app.run_id is not None:
                    raise ApiError(409, "a run is already active")
                try:
                    b = self._build(name, 1, None, True, **({} if warm else {"warm": False}), recall=False, origin="job")
                    with app.lock:
                        app.run_id = b.run_id
                    break
                except ApiError as exc:
                    if not self._lock_busy(exc) or loop.stopping or time.monotonic() >= end:
                        raise
            time.sleep(2.0)
        try:
            return use(b.session)
        finally:
            app.broker.cancel_all("cancel")
            self._runlock.release()
            try:
                b.session.close()
            except Exception:
                pass
            with app.lock:
                if app.run_id == b.run_id:  # not a newer run's id, if this one was force-ended meanwhile
                    app.run_id = None

    # ---- cancel ---------------------------------------------------------------------------
    STOPPING_WORDS = "A run is still stopping, try again in a few seconds."
    CANCEL_WAIT_S = 6.0  # how long Stop waits for the run thread to end (build 69: was 15; the watchdog below ends a stuck run first)
    STOP_GRACE_S = 2.0  # after Cancel: how long the run gets to stop by itself before what it started is ended
    FORCE_AFTER_S = 5.0  # after Cancel: when a run that is still stuck is freed anyway
    START_RETRY_S = 3.0  # how long a new run waits for a canceled one to finish before it answers 409

    @property
    def stopping(self) -> bool:
        """A run was canceled and its thread has not finished yet."""
        return self.app.run_id is not None and self._cancel_requested.is_set()

    def wait_idle(self, timeout: float) -> bool:
        """Wait up to `timeout` seconds for no run to be active. True when idle. Never waits on the run's own thread."""
        if threading.current_thread() is self._thread:
            return self.app.run_id is None
        end = time.monotonic() + max(0.0, timeout)
        while self.app.run_id is not None:
            if time.monotonic() >= end:
                return False
            time.sleep(0.02)
        return True

    def wait_if_stopping(self) -> None:
        """A new run was asked for while a canceled one is still ending: give it a few seconds, once."""
        if self.stopping:
            self.wait_idle(self.START_RETRY_S)

    # ---- Cancel that always ends (build 69, item 85) ----------------------------------------------
    _stop_stats: dict | None = None
    _killed: list = []
    _dropped_call = False
    _proc_base: set = set()
    _run_procs = None  # build 71: the programs THIS run started (proctrack); the sweep after a Cancel ends only these
    _watchdog_run: str | None = None
    _watchdog: "threading.Thread | None" = None

    _run_scopes: dict | None = None  # run id -> (RunProcs, baseline); the last few runs, so a late Cancel or watchdog finds ITS run's scope
    _run_toolboxes: dict | None = None  # run id -> that run's toolbox (build 71): Force stop and the watchdog end only THEIR run's commands
    _scope_lock = threading.Lock()

    def _register_run_scope(self, run_id: str) -> tuple:
        """Create (once) the scope of run `run_id`: the programs it will start and every pid there was when it began. Called as the
        run begins, so a Cancel that lands before the run thread has started still finds this run's scope and never the previous
        run's."""
        with self._scope_lock:
            if self._run_scopes is None:
                self._run_scopes = {}
            got = self._run_scopes.get(run_id)
            if got is not None:
                return got
            try:
                base = procsweep.baseline()
            except Exception:
                base = set()
            got = (proctrack.RunProcs(), base)
            self._run_scopes[run_id] = got
            for old in list(self._run_scopes)[:-8]:
                self._run_scopes.pop(old, None)
            return got

    def _scope_of(self, run_id) -> tuple:
        """(RunProcs, baseline) of run `run_id`, or (None, None) when there is none (nothing is then swept)."""
        if run_id is None:
            return None, None
        with self._scope_lock:
            return (self._run_scopes or {}).get(run_id, (None, None))

    def _begin_stop_watch(self, run_id: str | None = None):
        """At the start of a run: what to count for the "what was done before the stop" line, and which child processes already exist."""
        self._stop_stats = {"tools": 0, "commands": 0}
        self._killed = []
        self._dropped_call = False
        self._watchdog_run = None
        # Build 71: attribute every program this run starts to the run. A thread the run does not own (another chat, a tool server,
        # a setup job) is never in this scope, so a Cancel cannot end what it started.
        scope, base = self._register_run_scope(run_id if run_id is not None else f"anon-{id(self)}-{time.monotonic()}")
        self._run_procs, self._proc_base = scope, base
        return proctrack.bind(scope)  # the run thread unbinds it itself when the run ends

    def _note_tool_for_stop(self, data: dict) -> None:
        st = self._stop_stats
        if st is not None:
            st["tools"] += 1
            if data.get("name") == "shell":
                st["commands"] += 1

    def _stopped_words(self, agent, forced: bool = False) -> str:
        """The summary of a stopped run, in plain words: what was done before the stop and what had to be ended."""
        st = self._stop_stats or {}
        n, c = int(st.get("tools", 0)), int(st.get("commands", 0))
        parts = ["Stopped."]
        if n:
            parts.append(f"Before the stop it did {n} step{'s' if n != 1 else ''}" + (f" ({c} of them command{'s' if c != 1 else ''})" if c else "") + ".")
        else:
            parts.append("Nothing had run yet.")
        try:
            files = sorted({str(p).replace("\\", "/") for p in agent.written_paths}) if agent is not None else []
        except Exception:
            files = []
        if files:
            parts.append("Files it wrote or changed: " + ", ".join(files[:8]) + (f" and {len(files) - 8} more" if len(files) > 8 else "") + ".")
        if self._killed:
            parts.append("A command or program did not stop in time, so it was ended.")
        if self._dropped_call:
            parts.append("The model did not answer in time, so that call was dropped.")
        if forced and not self._killed and not self._dropped_call:
            parts.append("The run did not stop by itself, so it was ended here.")
        return " ".join(parts)

    def _wire_commands(self, toolbox, run_id: str) -> None:
        """Give the toolbox this run's own cancel flag and a place to say "still running" for the person; remember it for Force stop."""
        toolbox.cancel_flag = self._cancel_requested
        from .. import diaglive

        def command_status(message: str) -> None:
            # Build 69: this used to be a `wait_status` hook, which the live status line reads as "waiting on the engine"; a command
            # that is still running is a command, so the page keeps saying so (and counting from the call's start).
            diaglive.command_status(run_id)
            live = self._live_files   # build 86 (item 241 c): a long command has no step end to refresh the files line; do it on this ~30 s tick
            if live is not None:
                try:
                    live.request("", True)
                except Exception:
                    pass

        toolbox.command_status = command_status
        with self._scope_lock:  # build 71: the toolbox belongs to its run id, like the scope, so a late stop never reaches a newer run's commands
            if self._run_toolboxes is None:
                self._run_toolboxes = {}
            self._run_toolboxes[run_id] = toolbox
            for old in list(self._run_toolboxes)[:-8]:
                self._run_toolboxes.pop(old, None)

    def _end_started_processes(self, run_id: str | None = None, scope=None, base=None) -> list[str]:
        """End the child processes this run started (a shell command, a sandbox helper, a model program). Safe to call twice.
        The scope and baseline are looked up by run id (`run_id`, else the active run), never taken from "the current run": a late
        watchdog or a Force stop never reaches into a newer run, and a run with no scope sweeps nothing. `scope` and `base` may be
        given to override the lookup."""
        if run_id is None:
            run_id = self.app.run_id
        if scope is None:
            scope, found_base = self._scope_of(run_id)
            base = found_base if base is None else base
        base = set() if base is None else base
        try:  # first the job of every command (the whole tree, orphans included); the parent-id sweep below is the fallback
            with self._scope_lock:
                tb = (self._run_toolboxes or {}).get(run_id)  # no recorded toolbox for this run: no commands are killed
            if tb is not None and tb.kill_commands():
                self._killed = list(self._killed) + ["command"]
        except Exception:
            pass
        try:
            ended = procsweep.kill_new(base, scope.live_pids() if scope is not None else ())
        except Exception:
            ended = []
        if ended:
            self._killed = list(self._killed) + ended
            rid = run_id or self.app.run_id
            self.app.bus.publish("agent", {"run": rid, "kind": "warning", "data": {
                "message": "A command or program did not stop when you pressed Cancel, so it was ended: " + ", ".join(sorted(set(ended))[:6])}})
        return ended

    def _stop_watchdog(self, run_id: str, scope=None, base=None) -> None:
        """After Cancel: give the run a moment to stop by itself, then end what it started, then free the app."""
        t0 = time.monotonic()
        while time.monotonic() - t0 < self.STOP_GRACE_S:
            if self.app.run_id != run_id:
                return
            time.sleep(0.05)
        self._end_started_processes(run_id, scope, base)
        while time.monotonic() - t0 < self.FORCE_AFTER_S:
            if self.app.run_id != run_id:
                return
            time.sleep(0.05)
        if self.app.run_id == run_id:
            self.force_end()

    def force_stop(self) -> dict:
        """The second press of Cancel ("Force stop"): end what the run started and free the app now."""
        run_id = self.app.run_id  # this run's id, taken now: a run that starts meanwhile has its own scope
        was = run_id is not None
        self.cancel()
        forced = False
        if was:
            self._end_started_processes(run_id)
            if not self.wait_idle(0.3):
                forced = self.force_end()
        return {"ok": True, "idle": self.app.run_id is None, "forced": forced}

    def stop_status(self) -> dict:
        """For the page: is a run active, is it stopping (Cancel pressed), and may Force stop be offered."""
        active = self.app.run_id is not None
        stopping = active and self._cancel_requested.is_set()
        return {"running": active, "stopping": stopping, "can_force": stopping}

    def cancel(self) -> bool:
        """Cooperative: set the flag, resolve pending confirms as deny. True when a run was active.
        Build 69: a watchdog follows up, so Cancel ends the run within a few seconds even when a call or command ignores it."""
        active = self.app.run_id is not None
        loop = self._job
        if loop is not None:
            loop.stop()  # Stop on the page while a job runs stops the job too, after this run
            loop.canceled.set()  # build 127: and ends a call that is no run (a team's second opinion)
        self._cancel_requested.set()
        with self._checkin_lock:  # a job waiting between milestones wakes at once (build 60)
            wait = self._checkin
            if wait is not None:
                wait["canceled"] = True
                wait["event"].set()
        agent = self._agent
        if agent is not None:
            agent.cancel()
        self.app.broker.cancel_all("cancel")
        if self.app.run_id is not None:
            from ..session import end_desktop_run  # build 69 (D3): Cancel ends the control session in the same step
            end_desktop_run(self.app.run_id, "cancel")
        remote = getattr(self.app, "_remote", None)
        if remote is not None:
            remote.cancel()  # any ssh process a remote tool started
        hub = getattr(self.app, "_ext_hub", None)
        if hub is not None and active:
            try:
                hub.stop("Trigami")  # a step waiting on the person's own browser (a question, a sign-in) ends now
            except Exception:
                pass
        run_id = self.app.run_id
        if active and run_id is not None and self._watchdog_run != run_id and threading.current_thread() is not self._thread:
            self._watchdog_run = run_id
            self._watchdog = threading.Thread(target=self._stop_watchdog, args=(run_id,),
                                              name="trigami-stop-watchdog", daemon=True)
            self._watchdog.start()
        return active


__all__ = ["Runner", "PROTECTED_TOOLS"]
