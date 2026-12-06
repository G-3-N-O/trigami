"""Every wait limit and threshold of the "ask for help before giving up" system (build 69, package A11), in one place.

A run must not end failed, stalled or timed out while help it is allowed to use is still untried. The numbers that decide WHEN the
when-stuck steps start, how long each step waits, and how much of a task may leave the computer live here and nowhere else. The
user-facing three (USER_KEYS) are saved in `<home>/run_tuning.json`; everything else is a plain constant to change in a build.

The saved file is its own file on purpose: `fallback.json` rejects a key it does not know and then reads as "fallback off", so a new
key there would switch the user's fallback off after a rollback to 1.12.3. 1.12.3 never reads run_tuning.json.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

# ---- when the when-stuck steps start (no-progress detection, beside failure detection) -------------------------------------
NO_PROGRESS_SECONDS = 480.0      # no plan step finished and nothing new was changed for 8 minutes (user-facing, in minutes)
MIN_NO_PROGRESS_SECONDS = 60.0   # the shortest the user may set (and the floor for a share of a stated time limit)
MAX_NO_PROGRESS_SECONDS = 7200.0
TIME_LIMIT_SHARE = 0.2           # with a stated time limit for the task, help starts after this share of it passed without progress
SILENT_GAP_SECONDS = 240.0       # one step (the model thinking or answering) took this long with no sign of work: a long silent gap
NO_TOOL_STEPS = 3                # this many model replies in a row with no tool call (and not a finished answer) count as not moving
RUNG_WAIT_SECONDS = 45.0         # after a step, the next one may start once this many seconds passed (or WAIT_STEPS model calls)
WAIT_STEPS = 3                   # ... or this many model calls, whichever comes first
BUDGET_EXTENSION_STEPS = 6       # model calls added once when the step limit is reached and help is still untried
ADVICE_WAIT_STEPS = 10           # build 98: after an escalate rung that delivered an answer, the next rung waits for a shell command or this many steps (not 3 calls / 45 s)
ADVICE_ROOM_STEPS = 50           # build 98: ... and only while a run with a step ceiling still has this many steps before its limit (closer, the usual wait applies so the help steps can finish)
# ---- what each help step may send or keep -----------------------------------------------------------------------------------
SEARCH_QUERY_CHARS = 160         # the web search the harness makes by itself: the query is the error line, cut to this
EARLY_RESULT_CHARS = 700        # build 87: the part of an early harness search (second failure, new plan step) given to the model: a few lines
SEARCH_RESULT_CHARS = 1800       # the part of the results given to the model
SECOND_LOOK_CHARS = 1450         # the whole second-look question (the fallback path cuts everything at 1,500 characters)
SECOND_LOOK_TASK_CHARS = 450
SECOND_LOOK_FILES = 12
SECOND_LOOK_FILES_CHARS = 260
SECOND_LOOK_TESTS_CHARS = 140
SECOND_LOOK_FINAL_CHARS = 320
SECOND_LOOK_ANSWER_CHARS = 1200  # the fallback's points handed to the model
# ---- the per-run record of help ---------------------------------------------------------------------------------------------
HELP_LOG_MAX_ROWS = 4000         # oldest rows are dropped past this
HELP_LINE_CHARS = 160            # one question or answer as kept in the record
# ---- the finish check (build 74) -------------------------------------------------------------------------------------------
FINISH_CHECK_STEPS = 15          # model calls the one fix round may use at most (a user setting, limits below)
MIN_FINISH_CHECK_STEPS = 5
MAX_FINISH_CHECK_STEPS = 60
FINISH_MAX_REQUIREMENTS = 12     # the requirements list is cut to this
FINISH_MENU_ITEMS = 40           # evidence menu: shell runs (E) and tests (T) listed, each kind
FINISH_REQUEST_CHARS = 3000      # the request text given to the check
FINISH_EARLIER_CHARS = 1500      # the summary of earlier turns of the chat
SECOND_LOOK_FULL_CHARS = 8000    # the whole full second-look question (the short one is cut at 1,500)
SECOND_LOOK_FULL_REQUEST_CHARS = 1200
SECOND_LOOK_FULL_LIST_CHARS = 1800
USER_KEYS = ("no_progress_minutes", "second_look", "web_search_when_stuck", "finish_check", "finish_check_steps", "second_look_full")
# Keys added in 1.15.0: left out of the saved file while they hold their default, so a rollback to 1.14.1 (which rejects an unknown key
# and then reads every setting as the default) keeps the three older settings.
NEW_KEYS = ("finish_check", "finish_check_steps", "second_look_full")


@dataclass(frozen=True)
class RunTuning:
    no_progress_minutes: float = NO_PROGRESS_SECONDS / 60
    second_look: bool = False               # OFF: before "done" the fallback model gets a short summary and one question
    web_search_when_stuck: bool = True      # the harness searches the web by itself when stuck (still needs web search allowed)
    finish_check: bool = True               # build 74: before "done" each stated requirement is matched to evidence (one model call)
    finish_check_steps: int = FINISH_CHECK_STEPS  # the most model calls the one fix round after the check may use
    second_look_full: bool = False          # OFF: a larger second look by the fallback model (request, requirement list, diff); replaces the short one

    @property
    def no_progress_seconds(self) -> float:
        return float(self.no_progress_minutes) * 60

    def to_dict(self) -> dict:
        return {"no_progress_minutes": self.no_progress_minutes, "second_look": self.second_look,
                "web_search_when_stuck": self.web_search_when_stuck, "finish_check": self.finish_check,
                "finish_check_steps": self.finish_check_steps, "second_look_full": self.second_look_full}

    def to_saved(self) -> dict:
        """What is written to run_tuning.json: the new keys only when they differ from their defaults (see NEW_KEYS)."""
        out, defaults = self.to_dict(), RunTuning().to_dict()
        return {k: v for k, v in out.items() if k not in NEW_KEYS or v != defaults[k]}

    @classmethod
    def from_dict(cls, raw: object) -> "RunTuning":
        """Checked field by field; an unknown key or a wrong value is an error (ValueError)."""
        if not isinstance(raw, dict):
            raise ValueError("settings must be an object")
        unknown = set(raw) - set(USER_KEYS)
        if unknown:
            raise ValueError(f"unknown settings {sorted(str(k)[:40] for k in unknown)}")
        d = {**cls().to_dict(), **raw}
        for k in ("second_look", "web_search_when_stuck", "finish_check", "second_look_full"):
            if not isinstance(d[k], bool):
                raise ValueError(f"{k} must be true or false")
        m = d["no_progress_minutes"]
        lo, hi = MIN_NO_PROGRESS_SECONDS / 60, MAX_NO_PROGRESS_SECONDS / 60
        if isinstance(m, bool) or not isinstance(m, (int, float)) or not lo <= m <= hi:
            raise ValueError(f"no_progress_minutes must be a number from {lo:g} to {hi:g}")
        n = d["finish_check_steps"]
        if isinstance(n, bool) or not isinstance(n, int) or not MIN_FINISH_CHECK_STEPS <= n <= MAX_FINISH_CHECK_STEPS:
            raise ValueError(f"finish_check_steps must be a whole number from {MIN_FINISH_CHECK_STEPS} to {MAX_FINISH_CHECK_STEPS}")
        return cls(no_progress_minutes=float(m), second_look=d["second_look"], web_search_when_stuck=d["web_search_when_stuck"],
                   finish_check=d["finish_check"], finish_check_steps=n, second_look_full=d["second_look_full"])


def path(home) -> Path:
    return Path(home) / "run_tuning.json"


def load(home) -> RunTuning:
    """The saved settings, or the defaults when the file is missing or unreadable. Never raises."""
    if home is None:
        return RunTuning()
    try:
        return RunTuning.from_dict(json.loads(path(home).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return RunTuning()


_lock = threading.Lock()


def save(home, cfg: RunTuning) -> None:
    RunTuning.from_dict(cfg.to_dict())
    p = path(home)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    with _lock:
        tmp.write_text(json.dumps(cfg.to_saved(), indent=2), encoding="utf-8")
        for attempt in range(5):
            try:
                os.replace(tmp, p)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.02)
        try:
            tmp.unlink()
        except OSError:
            pass


def no_progress_limit(seconds: float, time_limit: tuple | None = None) -> float:
    """Seconds without progress that start the when-stuck steps. With a stated time limit for the task it is the smaller of the
    user's value and TIME_LIMIT_SHARE of that limit (never under the minimum), so help is tried well before the clock runs out."""
    try:
        secs = float(seconds)
    except (TypeError, ValueError):
        secs = NO_PROGRESS_SECONDS
    try:
        if time_limit and time_limit[1] > 0:
            secs = min(secs, max(MIN_NO_PROGRESS_SECONDS, float(time_limit[1]) * TIME_LIMIT_SHARE))
    except (TypeError, ValueError, IndexError):
        pass
    return secs


# ---- one shell command (build 69, item 85) -------------------------------------------------------------------------------------
# Every command runs in its own job (trigami/jobtree.py); these decide when Trigami itself ends one. A command that is ended gets
# the result "stopped after N minutes: <reason>", which the when-stuck steps see as a failed call with nothing changed.
COMMAND_LONG_SECONDS = 600.0         # a command that looks like a build, install or test suite (gradle, npm test, pytest, ...)
COMMAND_CAP_SECONDS = 1800.0         # the most the model may ask for with timeout_seconds
COMMAND_REPEAT_SECONDS = 300.0       # output keeps coming but nothing in it is new for this long: the same lines over and over
COMMAND_REPEAT_MIN_LINES = 4         # ... and at least this many repeated lines arrived (a quiet command is only ended at its limit)
COMMAND_QUIET_SECONDS = NO_PROGRESS_SECONDS  # a command that is not a build or test run, with nothing new on its output for this long
                                             # (silent or repeating), is ended: the run's own no-progress limit, since the tracker cannot
                                             # fire while one command blocks the run
COMMAND_UNEXPLAINED_SECONDS = 120.0  # build 70: the most a timeout_seconds WITHOUT a timeout_reason may raise a plain command to (a build/test
                                     # run keeps COMMAND_LONG_SECONDS, a configured shell timeout is never lowered); a stated reason allows
                                     # up to COMMAND_CAP_SECONDS
COMMAND_CYCLE_SECONDS = 75.0         # build 70: going in circles: for this long every line that arrived had been printed before (the "same
                                     # block again" case: a request loop that starts over at page one), so it ends far sooner than the 300 s
                                     # repeat rule. A line that is new (a rising counter, page numbers, new data) is progress and resets it.
COMMAND_CYCLE_MIN_LINES = 6          # ... and at least this many lines arrived in that window (a quiet command is not a loop)
COMMAND_CYCLE_MIN_KINDS = 2          # ... made of at least this many different lines (one line over and over is the plain repeat rule's,
                                     # so a "waiting..." poll is not taken for a cycle)
COMMAND_CYCLE_COUNTER_LINES = 4      # build 71: a counter loop (a number rises next to a flat running total, e.g. "page 8: kept_total=25") needs this
                                     # many lines of one shape in the window, and that shape must have been printing for the whole window
COMMAND_STATUS_SECONDS = 30.0        # how often the person is told "still running" (and the last line of output)
COMMAND_OUTPUT_KEPT = 4_000_000      # bytes of each stream kept
