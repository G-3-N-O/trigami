"""Build 79 (NEXT_BUILD 198): step and time limits that grow while the work earns it.

Every number lives here so it is easy to change. Three things use them:

* A chat run (agent._maybe_extend): near its step limit the limit goes up by half the configured number (at least
  RAISE_MIN, at most RAISE_MAX), as often as the run earns it. A model that is not paid or metered (`is_unmetered`)
  has NO ceiling: the run ends when it finishes, stops earning raises, or the person presses Stop. A paid or hosted
  model keeps CHAT_CEILING model calls (and its own daily and dollar caps, which a raise never lifts). A worker run
  keeps the owner's cap and never grows.
* A job run: the same earned raise, from JOB_RUN_START; no ceiling on an unmetered model (never past what the job has
  left), JOB_RUN_CEILING on a paid or hosted one.
* A job: every milestone that passes its check adds MILESTONE_STEPS steps and MILESTONE_MINUTES minutes to the job's
  limits. A paid or hosted model stops at JOB_STEPS_CEILING and JOB_MINUTES_CEILING; an unmetered one has no ceiling
  of ours, only the job file format's own validation limit (packet.CAP_LIMITS: FILE_LIMIT_STEPS and
  FILE_LIMIT_MINUTES below). A failed try adds nothing.

A raise lasts for that run (or that job) only; nothing is written to settings. The one setting, "Let big jobs grow"
(SETTING_KEY in the web UI's advanced settings), is On (default) or Off. Older saved values "ceiling" and "none" read
as On; an explicit Off is kept.

**Earned means evidence, not claims.** `EvidenceJudge` watches the run's tool results and grants a raise only when,
since the last raise, at least one hard signal was seen:
  (a) a check passed that is new evidence: a check command (a test runner, a test script, an import or smoke check;
      printed text alone is not a check) passes, passes after it failed, or shows more passing tests, and project
      files changed since that command last ran (since the last raise, for a command not run before);
  (b) a real change on disk: a project file's content (by SHA-256, read from disk) became something it never was
      before in this run, through write_file or a shell command that is not a check and is not a rerun of the same
      command with nothing else changed since its last run (a check's own reports, and a rerun's output, are not work).
It refuses while the run repeats itself: the same command failing with the same output REPEAT_SAME_ERROR times, or a
file rewritten back to content it had earlier in the run, unless a check passed after the repeat. Plan ticks alone
earn nothing. File changes earn a raise only together with a check run or a ticked plan step since the last raise.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from . import evidence
from .track import Hook, HookResult, ToolCallCtx

# ---- the setting -------------------------------------------------------------------------------------------------
SETTING_KEY = "grow_jobs"
MODES = ("on", "off")
DEFAULT_MODE = "on"
MODE_WORDS = {"on": "On", "off": "Off"}
_LEGACY_ON = ("ceiling", "none")  # build 79 values ("Up to the ceiling", "No ceiling"): both read as On now

# ---- chat runs ---------------------------------------------------------------------------------------------------
CHAT_CEILING = 1000  # model calls one chat run may grow to on a paid or hosted model (an unmetered model has no ceiling)
RAISE_MIN = 10  # one raise adds half the configured limit, at least this ...
RAISE_MAX = 50  # ... and at most this

# ---- job runs and job totals -------------------------------------------------------------------------------------
JOB_RUN_START = 40  # steps a job run starts with (packet.DEFAULT_CAPS["steps_per_run"], the MCP worker's job runs)
JOB_RUN_CEILING = 150  # a job run on a paid or hosted model may earn raises up to this many steps
MILESTONE_STEPS = 200  # each passed milestone adds this many steps to the job's total ...
MILESTONE_MINUTES = 60  # ... and this many minutes
JOB_STEPS_CEILING = 3000  # a job's total on a paid or hosted model never grows past this (a larger cap the owner set is kept)
JOB_MINUTES_CEILING = 1440  # 24 hours
# The one hard number left for an unmetered model: the job file format's validation limit (packet.CAP_LIMITS, 20,000 steps
# and 7 days). It is not a ceiling we chose; a bigger number cannot be saved in the file. packet.py is unchanged.
FILE_LIMIT_STEPS = 20000
FILE_LIMIT_MINUTES = 10080
PLANNER_STEPS_PER_MILESTONE = 60  # the planner cuts work into milestones of about this many tool steps

# ---- the judge ---------------------------------------------------------------------------------------------------
REPEAT_SAME_ERROR = 3  # the same command failing with the same output this often (since the last raise) is a loop
HASH_FILES_PER_CHECK = 200  # changed files hashed at one decision (more are counted as changed without a hash)
HASH_BYTES_LIMIT = 5_000_000  # larger files are not hashed (their size and time stand in)
ERROR_TAIL_LINES = 8
# Folders and files that change by themselves when a check runs: never a sign of work.
NOISE_DIRS = evidence.GATE_SKIP_DIRS | {"htmlcov", ".tox", ".nox", ".ruff_cache", ".coverage_html", "coverage", ".next",
                                         ".parcel-cache", ".gradle", ".idea", ".vs", ".vscode"}
NOISE_SUFFIXES = (".log", ".pyc", ".pyo", ".tmp", ".temp", ".db-journal", ".swp", ".lock")
NOISE_PREFIXES = (".coverage", "~$")

_DIGITS = re.compile(r"\d+")
_HEX = re.compile(r"\b(?:0x)?[0-9a-f]{8,}\b", re.I)
_PASSED = re.compile(r"(\d+) passed")
_RAN = re.compile(r"Ran (\d+) tests?: (OK|FAILED)(.*)")
_FAILS = re.compile(r"(?:failures|errors)=(\d+)")


def clean_mode(value: object) -> str:
    """"on" or "off". The build 79 values "ceiling" and "none" read as On; anything else is the default."""
    if isinstance(value, str):
        if value == "off":
            return "off"
        if value == "on" or value in _LEGACY_ON:
            return "on"
    return DEFAULT_MODE


def is_unmetered(entry) -> bool:
    """True when the model costs nothing per call: a model on this computer or its network, or a paired Trigami computer.
    This is NOT "localhost": Basalt on another machine on the LAN is unmetered. It is the same test the planner
    (job/planner.py is_local) and the worker's model filter (mcpserver/engine.py _model_allowed) use, plus the hosted
    protocols (tuning.is_hosted: Claude API, sign-in routes, hosted hosts), which apispend.is_metered and the daily
    caps (fallback.CappedProvider) bound. Anything it cannot tell is treated as metered (the old ceilings apply)."""
    try:
        if entry is None:
            return False
        if getattr(entry, "pair", ""):
            return True
        from .tuning import is_hosted, is_local_host
        return bool(is_local_host(entry.base_url) and not is_hosted(entry) and not getattr(entry, "api_key_env", ""))
    except Exception:
        return False


def raise_step(configured: int) -> int:
    """How much one raise adds for a run whose configured limit is `configured`."""
    return max(RAISE_MIN, min(int(configured) // 2, RAISE_MAX))


def chat_ceiling(mode: str, configured: int, unmetered: bool = False) -> int | None:
    """The most model calls a chat run may grow to; None: no ceiling (an unmetered model, every raise still earned).
    Off: the configured limit (no raise)."""
    if clean_mode(mode) == "off":
        return int(configured)
    if unmetered:
        return None
    return max(int(configured), CHAT_CEILING)


def job_run_ceiling(mode: str, steps_per_run: int, left: int, owner_cap: int | None = None, unmetered: bool = False) -> int:
    """The most steps one job run may grow to: JOB_RUN_CEILING on a paid or hosted model, whatever the job has left on an
    unmetered one (Off: the run's own limit), never more than the owner's cap for worker runs and never more than the
    job has left."""
    mode = clean_mode(mode)
    if mode == "off":
        top = int(steps_per_run)
    elif unmetered:
        top = max(int(steps_per_run), int(left))
    else:
        top = max(int(steps_per_run), JOB_RUN_CEILING)
    if owner_cap is not None:
        top = min(top, max(1, int(owner_cap)))
    return max(1, min(top, int(left)))


def new_growth() -> dict:
    """What passed milestones earned a job (kept in JOB.json under "growth"; 1.16.1 ignores the key). `note` is the
    last plain sentence; `limit_steps` and `limit_minutes` the limits it gave (0: never grown), for the job card."""
    return {"milestones": 0, "steps": 0, "minutes": 0, "notified": False, "note": "", "limit_steps": 0, "limit_minutes": 0}


def clean_growth(raw: object) -> dict:
    out = new_growth()
    if isinstance(raw, dict):
        for k in ("milestones", "steps", "minutes", "limit_steps", "limit_minutes"):
            v = raw.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1_000_000:
                out[k] = int(v)
        out["notified"] = bool(raw.get("notified"))
        out["note"] = raw["note"].strip()[:300] if isinstance(raw.get("note"), str) else ""
    return out


def job_limits(caps: dict, growth: dict | None, mode: str, unmetered: bool = False) -> tuple[int, float]:
    """(steps, minutes) a job may use now: its own caps plus what passed milestones earned, up to the ceiling (an
    unmetered model: up to the job file format's limit).
    The owner's own caps are never lowered; Off gives the caps unchanged."""
    steps, minutes = int(caps["max_total_steps"]), float(caps["max_minutes"])
    mode = clean_mode(mode)
    g = clean_growth(growth)
    if mode == "off" or not (g["steps"] or g["minutes"]):
        return steps, minutes
    top_s = max(steps, FILE_LIMIT_STEPS if unmetered else JOB_STEPS_CEILING)
    top_m = max(minutes, float(FILE_LIMIT_MINUTES if unmetered else JOB_MINUTES_CEILING))
    return min(steps + g["steps"], top_s), min(minutes + g["minutes"], top_m)


def grow_job(caps: dict, growth: dict, mode: str, done: int, unmetered: bool = False) -> tuple[dict, str]:
    """A milestone passed: (new growth, plain sentence or ""). `done` is how many milestones have passed now.
    Off: nothing is added. The sentence is empty when the limits did not move (already at the ceiling)."""
    g = clean_growth(growth)
    if clean_mode(mode) == "off":
        return g, ""
    before = job_limits(caps, g, mode, unmetered)
    g["milestones"] += 1
    g["steps"] += MILESTONE_STEPS
    g["minutes"] += MILESTONE_MINUTES
    after = job_limits(caps, g, mode, unmetered)
    if after == before:
        return g, ""
    words = raised_words(before, after, done)
    g.update(note=words, limit_steps=int(after[0]), limit_minutes=int(after[1]))
    return g, words


def raised_words(before: tuple[int, float], after: tuple[int, float], done: int) -> str:
    ms = f"{done} milestone{'s' if done != 1 else ''} {'are' if done != 1 else 'is'} done"
    parts = []
    if after[0] != before[0]:
        parts.append(f"from {before[0]} to {after[0]} steps")
    if after[1] != before[1]:
        parts.append(f"from {_hours(before[1])} to {_hours(after[1])}")
    return f"The job's limit was raised {' and '.join(parts)} because {ms}."


def _hours(minutes: float) -> str:
    m = int(round(minutes))
    if m % 60 == 0:
        h = m // 60
        return f"{h} hour{'s' if h != 1 else ''}"
    return f"{m} minutes"


# ---- the judge ---------------------------------------------------------------------------------------------------
@dataclass
class Verdict:
    ok: bool
    reason: str  # plain words: why the limit went up, or why it did not


def _is_noise(rel: str) -> bool:
    parts = rel.replace("\\", "/").split("/")
    if any(p in NOISE_DIRS for p in parts[:-1]):
        return True
    name = parts[-1].lower()
    return name.endswith(NOISE_SUFFIXES) or name.startswith(NOISE_PREFIXES)


_SUITES = {**dict.fromkeys(("python", "python3", "py", "pytest", "tox", "nox", "uv"), "python"),
           **dict.fromkeys(("node", "npm", "npx", "yarn", "pnpm", "bun", "deno", "jest", "vitest", "mocha"), "node")}


_PARTS = re.compile(r"&&|\|\||(?<!>)&|[;|\n]")  # what separates the commands in one shell line
_ENV = re.compile(r"""^\s*(?:(?:cross-)?env\s+)?(?:\w+=(?:'[^']*'|"[^"]*"|\S*)\s+)+""")  # NAME=value in front of a command
_REDIRECT = re.compile(r"(?i)>(?!&|\s*(?:/dev/null|\$null|nul)\b)")
_BESIDE_TESTS = frozenset("cd pushd popd set-location tail head grep findstr select-object select-string out-string".split())


def suites(cmd: str) -> set[str]:
    """The kinds of test suite a command runs. A run of a few files and a run of all of them are the same kind."""
    from .gate import is_test_command
    first = [evidence.program_names(_ENV.sub("", part))[:1] for part in _PARTS.split(cmd) if is_test_command(part)]
    return {_SUITES.get(p[0], p[0]) for p in first if p} or {""}


def only_tests(cmd: str) -> bool:
    """Every part of the command runs tests, changes the folder or filters what the tests print, so any file it wrote is the tests' own. The
    program must be a test runner or the script it runs a test file: `python fix.py tests/test_a.py` only names one."""
    from .gate import _TEST_RUNNER, _build_tool_test
    from .testguard import is_test_path

    def ok(part: str) -> bool:
        part = _ENV.sub("", part)
        names = evidence.program_names(part) or [""]
        if names[0] in _BESIDE_TESTS:
            return True
        if names[0] in evidence._INTERPRETERS:
            return names[-1] in ("pytest", "unittest", "py.test") or is_test_path(names[-1])
        return _build_tool_test(part) or _TEST_RUNNER.search(" ".join(part.split()[:3])) is not None
    return not _REDIRECT.search(cmd) and all(ok(p) for p in _PARTS.split(cmd) if p.strip())


def _test_command(cmd: str) -> bool:
    try:
        from .gate import is_test_command, real_check  # build 96: one shared classifier; import and smoke checks count as checks here only
        return bool(is_test_command(cmd) or real_check(cmd))
    except Exception:
        return False


def passed_count(summary: str) -> int | None:
    """Passing tests in a summary from evidence.find_test_summary, or None when it cannot be told."""
    m = _RAN.match(summary)
    if m:
        total = int(m.group(1))
        if m.group(2) == "OK":
            return total
        return max(0, total - sum(int(x) for x in _FAILS.findall(m.group(3))))
    m = _PASSED.search(summary)
    return int(m.group(1)) if m else (0 if summary else None)


def _error_key(cmd: str, text: str) -> str:
    tail = "\n".join(str(text).splitlines()[-ERROR_TAIL_LINES:])
    tail = _DIGITS.sub("#", _HEX.sub("#", tail.lower()))
    tail = " ".join(tail.split())
    return hashlib.sha256(f"{cmd}\x00{tail}".encode("utf-8", "replace")).hexdigest()[:20]


# ---- what "progress" means: four different questions, each answered in ONE place ---------------------------------
# They are NOT one rule, and the code that uses them depends on the differences:
#   1. run_made_progress / call_wrote_new_content / passed_new_check  (this section; the agent's stall counter): was the CALL new work?
#      Judged by the hash of what the model sent (write_file content, edit_file old/new text) and by a check command passing for
#      the first time in this run. Needs no disk access.
#   2. EvidenceJudge.wrote_new_content (below; step raises): did the BYTES ON DISK become something they never were in this run?
#      SHA-256 read from the file after the call; shell-made changes are found against a snapshot.
#   3. workspace_content_map / workspace_moved (this section; the runner's auto-resume strikes): between two resume decisions,
#      did a file this task wrote get new or different content (blake2b of the file; size and mtime only skip re-reading)?
#   4. The plan tick (track.Plan.progressed) and the clock rule (Tracker._no_progress_reason) are about the PLAN and the CLOCK,
#      not about evidence; they stay in track.py (which this module imports, so track cannot import this one).

CHECK_COMMAND = re.compile(r"smoke|validat|verif|self[-_ ]?test|\bcheck(?!out)|\blint|\btest|\bbuild", re.I)  # a shell command that looks like a check
PROGRESS_FILES_MAX = 200  # definition 3: at most this many task files are looked at per resume decision
PROGRESS_FILE_BYTES = 8 * 1024 * 1024  # definition 3: digest at most this many leading bytes of a file
NOT_PROGRESS_FILES = ("*.log", "*.db", "*.db-*", "*.sqlite*", "*.lock", "*.pyc")  # definition 3: files a run regenerates on its own


def call_wrote_new_content(written: set, last_write: dict, tool: str, args: dict) -> bool:
    """Definition 1, files. True when this write_file or edit_file call changed what the file holds: an edit that was made always
    does (the tool refuses old_text == new_text), and a full write counts unless it sends the same content as the last write of that
    path. Going back to an older version (A, B, A) is a change; the same bytes twice is not. An append counts unless the identical
    (path, content, append) call was already made. `written` (keys of (path, hash, mode)) and `last_write` (path -> hash of the last
    full write) are updated in place. Paths are compared lower-cased. Any other tool returns False. Build 125: the same two calls on another
    machine count the same way, each machine's files apart (evidence.place)."""
    machine = evidence.machine_of(tool, args)
    tool = evidence.LOCAL_NAME.get(tool, tool)
    if tool == "edit_file":
        path = evidence.place(str(args.get("path", "")).lower(), machine)
        last_write.pop(path, None)  # the file holds new bytes: writing an older version back is a change
        written.add((path, hash((str(args.get("old_text", "")), str(args.get("new_text", "")))), "edit"))
        return True
    if tool == "write_file":
        path = evidence.place(str(args.get("path", "")).lower(), machine)
        digest = hash(str(args.get("content", "")))
        key = (path, digest, args.get("append") is True)
        if args.get("append") is not True:
            if last_write.get(path) == digest:
                return False
            last_write[path] = digest
        else:
            last_write.pop(path, None)  # an append changes the file: the next full write is different from what it held
            if key in written:
                return False
        written.add(key)
        return True
    return False


def passed_new_check(passed_cmds: set, command: str, text: str, machine: str = "") -> bool:
    """Definition 1, checks. True the first time in this run that `command` passes (on this `machine`): its output has a test summary that
    passes, or (no summary) it exited 0 and its name looks like a check (CHECK_COMMAND). `passed_cmds` is updated in place. Judged on the
    output only."""
    summary = evidence.find_test_summary(text or "")
    passed = evidence.summary_passes(summary) if summary else (evidence.shell_exit_code(text or "") == 0 and bool(CHECK_COMMAND.search(command)))
    command += evidence.on_machine(machine)
    if passed and command not in passed_cmds:
        passed_cmds.add(command)
        return True
    return False


def run_made_progress(written: set, last_write: dict, passed_cmds: set, tool: str, args: object, status: str, text: str) -> bool:
    """Definition 1 (build 36): did this one tool call do new work, even with no plan step ticked? A call that failed (status not ok, or
    a result starting with "error") or has no argument dict is never progress. Otherwise see `call_wrote_new_content` and `passed_new_check`."""
    if status != "ok" or (text or "").startswith("error") or not isinstance(args, dict):
        return False
    if tool in evidence.WRITE_TOOLS:
        return call_wrote_new_content(written, last_write, tool, args)
    if tool in evidence.RUN_TOOLS:
        return passed_new_check(passed_cmds, str(args.get("command", "")).strip(), text, evidence.machine_of(tool, args))
    return False


def file_digest(path, cap: int = PROGRESS_FILE_BYTES) -> str:
    """Definition 3: blake2b (16 bytes, hex) of the first `cap` bytes of a file."""
    h = hashlib.blake2b(digest_size=16)
    with open(path, "rb") as fh:
        h.update(fh.read(cap))
    return h.hexdigest()


def workspace_content_map(ws, task_files, old: dict, digest=file_digest) -> dict:
    """Definition 3: {relative path: (size, mtime_ns, digest)} for the files THIS TASK wrote or changed (`task_files`, as the agent reported
    them): never `.trigami`, `.scratch` or `__pycache__`, never outside the project, never logs, databases, lock files or bytecode
    (NOT_PROGRESS_FILES), at most PROGRESS_FILES_MAX of them. A file whose size and time match `old` keeps its digest, so only changed
    files are read, and a file the task wrote that is gone is simply left out. The project folder is not walked."""
    from . import runfiles  # kept local: runfiles is a UI-side module, so importing growth stays light
    root = Path(ws)
    try:
        real_root = root.resolve()
    except OSError:
        return {}
    out: dict = {}
    for name in list(task_files):
        if len(out) >= PROGRESS_FILES_MAX:
            break
        rel = runfiles._relative(root, name)
        if not rel or rel in out:
            continue
        parts = rel.split("/")
        if ".trigami" in parts or ".scratch" in parts or "__pycache__" in parts or any(fnmatch.fnmatch(parts[-1].lower(), g) for g in NOT_PROGRESS_FILES):
            continue
        path = root / rel
        try:
            st = path.lstat()
            if not stat.S_ISREG(st.st_mode):
                continue
            path.resolve().relative_to(real_root)
            prev = old.get(rel)
            if prev and prev[0] == st.st_size and prev[1] == st.st_mtime_ns:
                out[rel] = prev
            else:
                out[rel] = (st.st_size, st.st_mtime_ns, digest(path, PROGRESS_FILE_BYTES))
        except (OSError, ValueError):
            continue
    return out


def workspace_moved(before: dict, after: dict) -> bool:
    """Definition 3: between two `workspace_content_map` results, did a file become new or get different CONTENT? Rewriting the same bytes
    does not count (only the digest is compared, not size or time), and a file that disappeared does not count."""
    return any(k not in before or v[2] != before[k][2] for k, v in after.items())


def _sent_hash(args: dict) -> str:
    """What a write to another machine put in the file, as a hash: the whole content of a full write, the two texts of an edit."""
    sent = [args["content"]] if isinstance(args.get("content"), str) else [str(args.get("old_text")), str(args.get("new_text"))]
    return hashlib.sha256("\0".join(sent).encode("utf-8", "replace")).hexdigest()


class EvidenceJudge(Hook):
    """One per run. Sees every tool result (as a hook) and answers `verdict()` when the run asks for a raise.
    Never raises: anything it cannot read counts as no evidence."""

    def __init__(self, root: Path | str | None) -> None:
        self.root = Path(root).resolve() if root else None
        self._hist: dict[str, list[str]] = {}  # path -> content hashes seen this run, oldest first
        self._checks: dict[str, dict] = {}  # command -> {"ok", "passed", "files"} of its last run
        self._files = 0  # count of real file changes this run (a check that ran before this many changes is stale)
        self._errors: dict[str, int] = {}  # error key -> failures since the last raise
        self._snap: dict | None = None  # project snapshot at the last raise (shell-made changes are found against it)
        self._win_step = 0
        self._plan_mark = 0
        self._check_sig: tuple[int, str] | None = None  # (step, words) of the newest check signal since the last raise
        self._file_sig: tuple[int, str] | None = None
        self._file_count = 0  # real file changes since the last raise
        self._repeat: tuple[int, str] | None = None  # (step, words) of the newest repeat since the last raise
        self.checks_seen = False  # a check ran at some point in this run
        self._win_checks = False  # a check ran since the last raise
        self._cmd_files: dict[str, int] = {}  # shell command -> self._files after its last run (a rerun with nothing else changed is not new work)
        self._step = 0
        # Build 94: the end-of-run stale-check rule. `_chg` counts changes to project files (Markdown excluded, and what a check wrote
        # during its own run excluded); `_seen` has one record per distinct check command (see _note_check / stale_check).
        self._chg = 0
        self._quiet = False
        self._seq = 0
        self._seen: dict[str, dict] = {}
        self.failed_states: set[int] = set()  # 2.1.4: the change counts at which a test command failed after an edit (greenrun)
        self._suite_at: dict[str, int] = {}  # 2.1.4: kind of test suite -> `_chg` at its newest run
        self._rerun_at: dict[str, int] = {}  # 2.1.4: the same for the reruns the harness made itself
        self._by_check: set[str] = set()  # 2.1.4: files that commands which only run tests changed
        self._by_other: set[str] = set()  # 2.1.4: files anything else in this run wrote
        self._chg_at: dict[str, int] = {}  # build 96: file -> `_chg` after its latest counted change (shell-made changes too)
        self._wrote_seq: dict[str, int] = {}  # build 95: file -> check-run number (`_seq`) at its latest write; newest write last
        self.on_first_pass = None  # build 99: set by the agent: called once as (command, step) when the run's own test command first passes
        self._first_pass_done = False
        self._tool = ""
        self._take_snapshot()

    # ---- window ------------------------------------------------------------------------------------------------
    def start(self, plan_done: int = 0) -> None:
        """Start of the run (or a resume of the same agent): nothing earned yet."""
        self.mark(plan_done, self._step)

    def mark(self, plan_done: int, step: int | None = None) -> None:
        """A raise was granted: what comes after it has to earn the next one."""
        self._plan_mark = int(plan_done)
        self._win_step = self._step if step is None else int(step)
        self._check_sig = self._file_sig = self._repeat = None
        self._file_count = 0
        self._win_checks = False
        self._errors.clear()
        self._take_snapshot()

    def _take_snapshot(self) -> None:
        self._snap = None
        if self.root is None:
            return
        try:
            snap, _complete = evidence.snapshot(self.root, frozenset(NOISE_DIRS))
            self._snap = {k: v for k, v in snap.items() if not _is_noise(k)}
        except Exception:
            self._snap = None

    # ---- the hook ----------------------------------------------------------------------------------------------
    def after_tool_call(self, ctx: ToolCallCtx) -> HookResult:
        try:
            self._see(ctx)
        except Exception:
            pass
        return HookResult()

    def _see(self, ctx: ToolCallCtx) -> None:
        self._step = int(ctx.step)
        self._tool = str(ctx.name or "")
        if ctx.status != "ok":
            return
        args = ctx.args if isinstance(ctx.args, dict) else {}
        text = str(ctx.text or "")
        if ctx.name == "read_file" and not text.startswith("error"):
            rel = self._rel(args.get("path"))
            if rel and rel not in self._hist:
                h = self._hash(rel)
                if h:
                    self._hist[rel] = [h]  # the content before any write: writing it back later is a repeat
        elif ctx.name in evidence.WRITE_TOOLS and not text.startswith("error"):
            machine = evidence.machine_of(ctx.name, args)
            # Build 125: a file on another machine is known by what the call sent; nothing is read back for it.
            path = str(args.get("path") or "").strip()
            rel = ("" if not path or _is_noise(path) else evidence.place(path, machine)) if machine else self._rel(args.get("path"))
            if rel:
                self._by_other.add(rel)
                self.wrote_new_content(rel, _sent_hash(args) if machine else self._hash(rel))
        elif ctx.name in evidence.RUN_TOOLS:
            self._shell(" ".join(str(args.get("command") or "").split()), text, str(args.get("command") or "").strip(), evidence.machine_of(ctx.name, args))

    def _shell(self, cmd: str, text: str, raw: str = "", machine: str = "") -> None:
        """`cmd` with its machine is what every record below is kept under, so a pass on one machine never answers for another."""
        if not cmd:
            return
        raw, on = raw or cmd, evidence.on_machine(machine)
        summary = evidence.find_test_summary(text)
        # Only a command that runs a test runner, a test script or a smoke/import check is a check: printed text alone
        # ("echo 5 passed in 0.1s") is not (review H1).
        is_check = _test_command(cmd)
        cmd += on
        # What the command itself wrote is not work when it is a check (its reports, caches and databases: review H2), or when
        # the same command runs again with no other project file changed since its last run. Other commands (a generator, a
        # formatter, a script) count.
        rerun = cmd in self._cmd_files and self._cmd_files[cmd] == self._files
        # Build 94: a check by the wider rule (a test command, or output that shows a test result) never makes itself stale: whatever it
        # wrote while it ran is taken in without counting toward the stale-check counter (the growth credit above is unchanged).
        score = evidence.score_of(text)
        wide_check = bool(is_check or summary or score is not None)
        self._quiet = wide_check
        try:
            self._pick_up_shell_changes(credit=not (is_check or rerun), tests=only_tests(raw))
        finally:
            self._quiet = False
        self._cmd_files[cmd] = self._files
        if wide_check:
            self._note_check(cmd, raw, text, summary, score, on)
        if evidence.shell_exit_code(text) is None and not summary:
            return  # a background start or a result that says nothing about how it ended
        failed = evidence.shell_failed(text) or bool(summary and not evidence.summary_passes(summary))
        if failed:
            key = _error_key(cmd, text)
            n = self._errors[key] = self._errors.get(key, 0) + 1
            if n >= REPEAT_SAME_ERROR:
                self._repeat = (self._step, f"the same command failed the same way {n} times")
        if not is_check:
            return
        if not failed and not self._first_pass_done and self._tool == "shell" and self.on_first_pass is not None:
            self._first_pass(cmd)
        self.checks_seen = self._win_checks = True
        prev = self._checks.get(cmd)
        passed = passed_count(summary) if summary else None
        # A check result is new evidence only when project files changed since this command last ran (since the last
        # raise for a command not run before): a rerun with no edits, a flaky pass or a new filter proves nothing.
        fresh = self._files > prev["files"] if prev is not None else self._file_count > 0
        words = ""
        if fresh and not failed and prev is not None and not prev["ok"]:
            words = "a check that was failing now passes"
        elif fresh and not failed:
            words = "a check passes after the files changed"
        elif fresh and passed is not None and prev is not None and prev.get("passed") is not None and passed > prev["passed"]:
            words = f"{passed - prev['passed']} more tests pass ({passed} now)"
        if words:
            self._check_sig = (self._step, words)
        self._checks[cmd] = {"ok": not failed, "passed": passed, "files": self._files}

    def _first_pass(self, cmd: str) -> None:
        """Build 99: the first time a test command (not an import or smoke check) passes in this run, tell the agent once. The flag is
        set first, so an error still counts as the one try. Never raises."""
        try:
            from .gate import is_test_command
            if not is_test_command(cmd):
                return
            self._first_pass_done = True
            self.on_first_pass(cmd, self._step)
        except Exception:
            pass

    # ---- build 94: the stale check ------------------------------------------------------------------------------
    def _note_check(self, cmd: str, raw: str, text: str, summary: str, score: float | None, on: str = "") -> None:
        """One record per distinct check command: how often it ran, the change counter at its last run, and how that run ended. `on` names the
        machine it ran on (" on box"), for the words of a hold."""
        failed = bool(evidence.shell_failed(text) or (summary and not evidence.summary_passes(summary)) or (score is not None and score < 100))
        lines = [ln.strip() for ln in evidence.plain(text).splitlines() if ln.strip() and not ln.startswith("exit code")]
        detail = summary or (lines[-1] if lines else "")
        self._seq += 1
        rec = self._seen.setdefault(cmd, {"n": 0})
        passed, total = evidence.stated_test_count(text)  # build 97: only what this run's own output states
        rec.update(n=rec["n"] + 1, chg=self._chg, seq=self._seq, raw=raw, on=on, failed=failed, detail=detail[:160], passed=passed, total=total)
        from .gate import is_test_command
        rec["test"] = is_test_command(raw)
        if rec["test"]:
            self._suite_at.update(dict.fromkeys((kind + on for kind in suites(raw)), self._chg))
        if failed and rec["test"] and self._chg:
            self.failed_states.add(self._chg)

    # ---- 2.1.4: what greenrun asks ------------------------------------------------------------------------------
    @property
    def changes(self) -> int:
        """How many project file changes this run made so far (Markdown and what a check wrote itself are not counted)."""
        return self._chg

    def changed_since(self, mark: int) -> list[str]:
        return sorted(rel for rel, n in self._chg_at.items() if n > mark)

    def changed_after_last_test(self, reruns: bool = False) -> list[str] | None:
        """The files changed after the newest run of any of the test suites this run used, or after the model's own newest test run; None when
        no test command ran. A rerun by the harness brings a suite up to date. `reruns`: it stands in for the model's own run as well."""
        if not self._suite_at:
            return None
        at = min(max(n, self._rerun_at.get(kind, 0)) for kind, n in self._suite_at.items())
        return self.changed_since(at if reruns else min(at, max(self._suite_at.values())))

    def harness_ran(self, cmd: str) -> None:
        """The harness ran this command itself, on the files as they are now."""
        from .gate import is_test_command
        if is_test_command(cmd):
            self._pick_up_shell_changes(credit=False, tests=only_tests(cmd))
            self._rerun_at.update(dict.fromkeys(suites(cmd), self._chg))

    @property
    def by_other(self) -> set[str]:
        """The files this run wrote other than by only running tests."""
        return set(self._by_other)

    def only_checks_wrote(self, rel: str) -> bool:
        """The file changed in this run, and only while a command ran that does nothing but run tests (its report or cache)."""
        return rel in self._by_check and rel not in self._by_other

    def touched(self) -> set[str]:
        """Every project file this run read or changed."""
        return set(self._hist)

    def stale_check(self, skip=()) -> dict | None:
        """The check command run most often (ties: the most recent) whose project files changed after its last run, or None.
        `skip` holds normalized commands the harness itself reran after the last change."""
        stale = [r | {"cmd": c} for c, r in self._seen.items() if r["chg"] < self._chg and c not in skip]
        return max(stale, key=lambda r: (r["n"], r["seq"])) if stale else None

    def stale_report(self, report_names=(), skip=()) -> tuple[str, dict] | None:
        """Build 95: (file, check record) for the newest-written report file that a check run came after, or None. A report file is a file
        this run wrote named REPORT.md (any case), or a .md file whose base name is in `report_names` (lowercase names from the task text).
        The record is the check run most often among those after the report's write (ties: the most recent), as stale_check picks. `skip` holds normalized commands the harness itself reran: the report hold never names those."""
        names = {str(n).lower() for n in report_names}
        for rel in reversed(list(self._wrote_seq)):
            base = rel.rsplit("/", 1)[-1].lower()
            if base != "report.md" and base not in names:
                continue
            after = [r | {"cmd": c} for c, r in self._seen.items() if r["seq"] > self._wrote_seq[rel] and c not in skip]
            if after:
                return rel, max(after, key=lambda r: (r["n"], r["seq"]))
        return None

    def report_before_last_test(self, report_names=()) -> tuple[str, dict] | None:
        """Build 97: (report file, record of the last test run) when the newest-written report file was last written before the newest test run
        this judge recorded, else None. A report file is as in `stale_report`. A test run is a command `gate.is_test_command` accepts (the
        strict classifier: a later grade.py or smoke check is not one). The record carries `raw`, `passed` and `total` (None when the run's
        own output stated none)."""
        try:
            from .gate import is_test_command
            tests = [r | {"cmd": c} for c, r in self._seen.items() if is_test_command(str(r.get("raw") or c))]
        except Exception:
            return None
        if not tests:
            return None
        names = {str(n).lower() for n in report_names}
        for rel in reversed(list(self._wrote_seq)):
            base = rel.rsplit("/", 1)[-1].lower()
            if base != "report.md" and base not in names:
                continue
            last = max(tests, key=lambda r: r["seq"])
            return (rel, last) if last["seq"] > self._wrote_seq[rel] else None
        return None

    def changed_after_last_check(self) -> tuple[str, list[str]] | None:
        """Build 96: (the command as typed of the newest check run, the sorted project files changed after that run), or None when no check ran
        or nothing changed after it. Markdown and what a check wrote during its own run are not counted (same rule as `_chg`)."""
        if not self._seen:
            return None
        rec = max(self._seen.values(), key=lambda r: r["seq"])
        files = sorted(rel for rel, n in self._chg_at.items() if n > rec["chg"])
        return (str(rec["raw"]), files) if files else None

    @property
    def newest_check_on(self) -> str:
        """Where the newest check ran: " on box", or "" for this computer."""
        return max(self._seen.values(), key=lambda r: r["seq"])["on"] if self._seen else ""

    def check_after(self, cmd: str, seq: int) -> dict | None:
        """The record of `cmd` (normalized) when it ran after check-run number `seq`, else None."""
        r = self._seen.get(cmd)
        return r if r is not None and r["seq"] > seq else None

    # ---- files ---------------------------------------------------------------------------------------------------
    def _rel(self, path: object) -> str:
        if self.root is None or not isinstance(path, str) or not path.strip():
            return ""
        try:
            p = Path(path)
            full = (p if p.is_absolute() else self.root / p).resolve()
            rel = full.relative_to(self.root).as_posix()
        except (OSError, ValueError):
            return ""
        return "" if _is_noise(rel) else rel

    def _hash(self, rel: str) -> str:
        try:
            full = self.root / rel
            if not full.is_file():
                return "gone"
            if full.stat().st_size > HASH_BYTES_LIMIT:
                st = full.stat()
                return f"big:{st.st_size}:{st.st_mtime_ns}"
            return hashlib.sha256(full.read_bytes()).hexdigest()
        except OSError:
            return ""

    def wrote_new_content(self, rel: str, h: str) -> None:
        """Definition 2: a project file now has content hash `h` (SHA-256 read from disk after a write). The same hash as the newest one
        is no change; a hash never seen for this path in this run is a real change (it counts toward a raise); a hash seen earlier is a
        write back to an old version (a repeat, which refuses a raise). An empty hash (unreadable file) is ignored."""
        if not h:
            return
        self._wrote_seq.pop(rel, None)
        self._wrote_seq[rel] = self._seq  # build 95: a report written before the latest check run is behind it (see stale_report)
        hist = self._hist.setdefault(rel, [])
        if hist and hist[-1] == h:
            return  # the same bytes again: no change
        if not self._quiet and not rel.lower().endswith(".md"):
            self._chg += 1  # build 94: the files differ from what any earlier check saw (Markdown is the report, not the work)
            self._chg_at[rel] = self._chg  # build 96: the judge's own record of what changed after which check
        if h in hist:
            self._repeat = (self._step, f"{rel} was written back to an earlier version")
        else:
            self._files += 1
            self._file_count += 1
            self._file_sig = (self._step, f"{self._file_count} file change{'s' if self._file_count != 1 else ''} on disk")
        hist.append(h)

    def _pick_up_shell_changes(self, credit: bool = True, tests: bool = False) -> None:
        """Files changed on disk since the last look that no write_file explained (a script, a formatter, a generator).
        With credit=False the changes are only taken in (a check's own output): the snapshot moves on, nothing is counted.
        `tests`: the command did nothing but run tests."""
        if self.root is None or self._snap is None:
            return
        try:
            now, _complete = evidence.snapshot(self.root, frozenset(NOISE_DIRS))
        except Exception:
            return
        now = {k: v for k, v in now.items() if not _is_noise(k)}
        changed = [k for k in now if self._snap.get(k) != now[k]] + [k for k in self._snap if k not in now]
        (self._by_check if tests else self._by_other).update(changed)
        if not credit:
            for rel in changed[:HASH_FILES_PER_CHECK]:
                h = self._hash(rel) if rel in now else "gone"
                hist = self._hist.setdefault(rel, [])
                if h and (not hist or hist[-1] != h):
                    hist.append(h)  # known content from here on, so a later write of the same bytes is no change
                    if rel in now and rel.lower().endswith(".md"):
                        # Build 97: a report this command wrote itself (content nobody wrote before) counts as written by this run (a check
                        # about to be recorded gets seq + 1), not before it: moved to the end of the write order like a write_file would
                        self._wrote_seq.pop(rel, None)
                        self._wrote_seq[rel] = self._seq + 1 if self._quiet else self._seq
            self._snap = now
            return
        for rel in changed[:HASH_FILES_PER_CHECK]:
            # A file whose earlier content was never read or written in this run has nothing to compare with: its change counts.
            self.wrote_new_content(rel, self._hash(rel) if rel in now else "gone")
        self._snap = now

    # ---- the decision -----------------------------------------------------------------------------------------------
    def verdict(self, plan_done: int, plan_total: int) -> Verdict:
        try:
            self._pick_up_shell_changes()
        except Exception:
            pass
        plan_moved = int(plan_done) > self._plan_mark
        rep, chk, fil = self._repeat, self._check_sig, self._file_sig
        if rep is not None and (chk is None or chk[0] < rep[0]):
            return Verdict(False, f"it is repeating itself ({rep[1]})")
        if chk is not None:
            return Verdict(True, chk[1])
        if fil is not None and (self._win_checks or plan_moved):
            moved = int(plan_done) - self._plan_mark
            extra = f" and {moved} plan step{'s' if moved != 1 else ''} done" if moved > 0 else ""
            return Verdict(True, fil[1] + extra)
        if fil is not None:
            return Verdict(False, "files changed but no check has run and no plan step was finished since the last raise")
        if plan_moved:
            return Verdict(False, "plan steps were ticked, but no check passed and no file changed on disk")
        return Verdict(False, "no check passed and no file changed on disk since the last raise")
