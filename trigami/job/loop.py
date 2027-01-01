"""The milestone loop: runs a long goal as bounded milestones, each judged by the harness and checkpointed in git.

The front end (GUI, CLI or MCP worker) supplies the pieces that need a session:

  run_once(task, context, initial_plan, base) -> dict
      One agent run, synchronously, with the gate and review pass on. Returns
      {status, final, steps, plan, base} plus optionally review ("pass" | "fail" | "none", the last review verdict
      seen) and review_reasons. `plan` is the final plan as [{text, done}] and `base` the review base (a dict from
      review.capture_base, plus `review_cycles`, how many reviews were used); the loop hands both back in on the next
      run of the same attempt, so a continued run still reviews the whole attempt and the reviewer's cap holds.
  run_test(command) -> (passed, output_tail)
      The milestone's acceptance command, run through a session's shell tool so policy, audit and the sandbox apply.
      The command was written by the planner and is untrusted input. `judge_shell` turns a tool result into the pair.
  cancel_run()
      Cancels the run that is active right now (Stop).
  quiet_test(command) -> ("passed" | "failed" | "not_run", output_tail), optional (`loop.quiet_test`)
      A test that has run before, run again without a question: what would need one is "not_run".

Per milestone (ARCHITECTURE 1.31): up to `runs_per_attempt` fresh runs make one attempt, a run continues the attempt
only while it stopped on its step limit, unreadable replies or a progress report with plan steps open, and it made
plan progress (the GUI's auto-resume rule, applied here). The attempt is then judged: the last run ended `done`, no
plan step is open, the last review verdict is not FAIL, and the acceptance command passes. Pass: commit, remember
the commit as `last_good`, store a digest, offer the check-in hook, let the planner revise the rest. Fail: reset to
`last_good` (`git reset --hard`, `git clean -fd`, never `-x`), count the try and go again with a note saying what
failed; after `tries` failures the job stops `failed`. A cancel, a Stop or a cap is a stop, not a failed try: nothing
is reset until the owner resumes, and resume goes back to `last_good` first.

When the milestones are done, the steps' tests run once more and the final message starts with how they ended. A job with a
failing one is still done, and says which. With a team that has a Check model the tests also run before the first check: what
passes then, and the earlier fixes, every later fix has to keep passing.

Team jobs (build 127, `team.py`): the front end sets `loop.team`, and `run_once` is then also given `model` and `kind`
("ideas", "check" or "" for a building run), and `context` carries the proposal as information for the builder.
"""

from __future__ import annotations

import hashlib
import re
import sys
import threading
import time

from .. import evidence, growth
from ..gate import asks_the_user
from ..projmem import ProjectState
from . import packet as pk
from . import team as team_mod
from .gitops import Git, GitError
from .planner import PlanFailed

TAIL_LINES = 20
TAIL_CHARS = 1500
FINAL_CHARS = 600
NOTE_TAIL_CHARS = 1200
DIGEST_FILES = 8
CONTINUE_STATUSES = ("budget", "parse_failed", "done", "no_work")
# A run cut off by the model server, or by a history that no longer fits, is not a judgment on the work: the attempt
# goes on in a fresh run (after a short wait for the server) instead of rolling back and spending a try. Seen in the
# build 27 smoke job: one provider_error threw away a working storage module.
RETRY_STATUSES = ("provider_error", "context_overflow")
PROVIDER_WAIT_S = 30.0
MAX_NO_PROGRESS = 2  # consecutive continued runs without a finished plan step, as in the GUI's auto-resume
TESTS_MINUTES = 10.0  # the steps' tests run again, all together (each also has its own time limit)
TESTING_BEFORE, TESTING_AFTER = "Running the tests of all steps before the check.", "Running all the tests once more."


def shell_ready(command: str) -> str:
    """The acceptance command as the shell tool must see it. On Windows the tool runs PowerShell, where a command that
    starts with a quoted program path ("C:\\Program Files\\...\\python.exe" -m unittest) is a string, not a call: it
    needs the call operator `&`. Planners write it the cmd.exe way often enough (build 28 smoke job) to fix it here."""
    text = str(command).strip()
    if sys.platform == "win32" and text[:1] in ("\"", "'"):
        return "& " + text
    return text


def judge_shell(status: str, full_text: str) -> tuple[bool, str]:
    """(passed, last output lines) for a shell tool result. Passed needs the call to have run (status ok), a parsed
    `exit code N` line, no failure by the evidence rule (nonzero exit and no passing test summary), and no failing
    test summary in the output even when the exit code was 0."""
    text = str(full_text or "")
    tail = "\n".join(text.splitlines()[-TAIL_LINES:])[-TAIL_CHARS:]
    if status != "ok":
        return False, (tail or "the command was not run")
    if evidence.shell_exit_code(text) is None or evidence.shell_failed(text):
        return False, tail
    summary = evidence.find_test_summary(text)
    if summary and not evidence.summary_passes(summary):
        return False, tail
    return True, tail


# Windows PowerShell's words for a command line it cannot parse, from the very first line: nothing of it ran. A script of the
# project that cannot be parsed names its file there instead.
_UNPARSED = re.compile(r"\Aexit code 1\r?\nAt line:1 char:\d+\r?\n\+ (.*)")


def shell_could_not_parse(command: str, tail: str) -> bool:
    found = _UNPARSED.match(tail or "")
    if not found:
        return False
    echo = found.group(1).strip().removeprefix("...").removesuffix("...").strip()  # a long line is cut at its ends
    return bool(echo) and echo in command and "ParserError" in tail[found.end():]


def judged(command: str, ok: bool, tail: str) -> tuple[bool, str]:
    """A test that exited well can still prove nothing: (passed, what to say about it)."""
    # "The exe is still running" is not proof (build 38a): a launch needs a smoke run, an import check or a window
    # title that is not an error, and an error dialog in the output fails the check outright.
    from ..evidence import find_test_summary
    from ..gate import alive_only, blind_exe_run, error_dialog, real_check
    if real_check(command) and blind_exe_run(command, tail):
        return False, ("A windowed exe started straight from the shell returns at once with no exit code, so this "
                       "check proves nothing. Run it as $p = Start-Process <exe> -ArgumentList --smoke-test -Wait "
                       "-PassThru; exit $p.ExitCode\n" + tail)
    if error_dialog(tail):
        return False, "The program showed an error dialog or crash report:\n" + tail
    if not find_test_summary(tail) and alive_only(command, tail):
        return False, ("This check only shows the program is still running, which proves nothing for a GUI app or a "
                       "packaged exe (it can be sitting on an error dialog). Make the program prove itself: its own "
                       "exit code from a --smoke-test / --self-test / --version run, or an import check.\n" + tail)
    return bool(ok), tail


def plan_counts(plan) -> tuple[int, int]:
    """(done, total) of a plan given as [{text, done}]."""
    steps = [s for s in (plan or []) if isinstance(s, dict)]
    return sum(1 for s in steps if s.get("done")), len(steps)


def _hashes(path: str) -> tuple[str, str]:
    """The hash of a file's bytes, and of the same bytes with CRLF folded to LF (a binary file has only its own). Both from one
    read, so they are of the same content. ("", "") when it cannot be read."""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return "", ""
    exact = hashlib.sha256(data).hexdigest()
    return exact, exact if b"\0" in data else hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


class JobLoop:
    """One job in one project folder. Create it, then call `start(goal, model)` or `resume()` on the thread that
    should do the work; both return when the job is done, failed or stopped. `stop()` and `cancel()` may be called
    from any thread."""

    def __init__(self, workspace, run_once, planner, on_event, audit, checkin=None, *, run_test=None, cancel_run=None,
                 git=None, clock=time.monotonic) -> None:
        self.workspace = workspace
        self.run_once = run_once
        self.own_files: dict[str, str] = {}  # files this job's runs created, with the hash of its last write to each (the front end)
        self._own_then: dict[str, tuple[str, str | None]] = {}  # of those, what the last checkpoint holds (`_keep_own`)
        self.planner = planner
        self.on_event = on_event or (lambda kind, data: None)
        self.audit = audit
        self.checkin = checkin
        self.run_test = run_test
        self.quiet_test = None  # set by the front end: a test run again without a question (None: the tests are not run again)
        self._ran_again: list[tuple[str, str]] = []  # (what was tested, result) of the run that ends the job
        self._retested: set[int] = set()  # milestones whose unparsable test the planner has been asked to replace
        self.cancel_run = cancel_run
        self.git = git
        self.clock = clock
        self.packet: pk.Packet | None = None
        self._stop = threading.Event()
        self._halt = ""  # why the loop is stopping, when it is not a plain Stop
        self._last_tick = clock()
        self._steps: list = []  # the plan steps of the latest run, for PLAN.md
        self._state = ProjectState(workspace)
        self._tidy = None  # tidy.Tidy for this job (scratch files are moved at each milestone pass)
        # stack_hook(goal) -> stack.Outcome: picks the tools for the goal before planning (trigami/stack.py). None = no check.
        self.stack_hook = None
        self.stack_line = ""
        # Build 79 (NEXT_BUILD 198): limits that grow while milestones pass. grow_mode is the saved "Let big jobs grow"
        # setting; owner_run_cap is the most one run may use (a worker keeps the owner's cap); on_grow(text) is the
        # one notification the page shows the first time a job's limits are raised.
        self.grow_mode = growth.DEFAULT_MODE
        self.unmetered = False  # build 85: the front end sets growth.is_unmetered(model): no ceiling of ours on a model that costs nothing per call
        self.owner_run_cap: int | None = None
        self.on_grow = None
        self.team: team_mod.Team | None = None  # build 127: set by the front end for a team job
        self.speaker = ""  # a team job's lines name the model that is working
        self.canceled = threading.Event()  # Cancel: also ends a call that is not a run (the second opinion)

    # ---- controls (any thread) ----------------------------------------------------------------------------------
    def stop(self) -> None:
        """Stop after the active run ends."""
        self._stop.set()

    def cancel(self) -> None:
        """Stop now: the active run is canceled too."""
        self._stop.set()
        self.canceled.set()
        if self.cancel_run is not None:
            try:
                self.cancel_run()
            except Exception:
                pass

    @property
    def stopping(self) -> bool:
        return self._stop.is_set() or pk.stop_flag(self.workspace) or bool(self.packet and self.packet.stop_requested)

    # ---- what the front end needs while a run is going -------------------------------------------------------------
    def limits(self) -> tuple[int, float]:
        """(total steps, total minutes) the job may use now: its own caps plus what passed milestones earned."""
        p = self.packet
        return growth.job_limits(p.caps, p.growth, self.grow_mode, self.unmetered)

    def _left(self) -> int:
        return int(self.limits()[0]) - int(self.packet.spent["steps"])

    def run_limit(self) -> int:
        """Step limit for the next run: the per-run cap, cut down to what the job's total limit still allows."""
        return max(1, min(int(self.packet.caps["steps_per_run"]), self._left()))

    def run_ceiling(self) -> int:
        """The most steps the next run may grow to by earning raises: never past what the job has left (spent steps are
        added only when a run returns), and for a worker never past the owner's cap."""
        return growth.job_run_ceiling(self.grow_mode, int(self.packet.caps["steps_per_run"]), self._left(), self.owner_run_cap, self.unmetered)

    def milestones_view(self) -> list[dict]:
        """[{title, state}] for PLAN.md (`make_agent(milestones=...)`)."""
        return [{"title": m["title"], "state": m["state"]} for m in (self.packet.milestones if self.packet else [])]

    # ---- start and resume -----------------------------------------------------------------------------------------------
    def start(self, goal: str, model: str, caps: dict | None = None, job_id: str = "", team: dict | None = None) -> pk.Packet:
        p = self.packet = pk.Packet(goal=goal.strip(), model=model, caps=pk.clean_caps(caps))
        p.team = pk.clean_team(team) if self.team is not None else {}
        if job_id:
            p.id = job_id
        self.planner.bind(p.caps, p.spent)
        _u = getattr(self.planner, "_usage", None)  # build 81: the job id, once the packet exists, for the planner's ledger lines
        if isinstance(_u, dict) and not _u.get("job"):
            _u["job"] = p.id
        p.planner = self.planner.describe()
        self._last_tick = self.clock()
        try:
            pk.save(self.workspace, p, keep_stop=False)  # a new job never inherits the old job's stop request
            self._emit()
            self._audit("start", f"job {p.id}: {len(p.goal)} characters, model {model}")
            self._ensure_git()
            self._start_tidy()  # what is in the folder now is the job's own starting point
            if not self._plan():
                return p
        except (GitError, pk.PacketError) as exc:
            return self._finish("failed", str(exc))
        except Exception as exc:
            return self._finish("failed", f"the job stopped unexpectedly ({type(exc).__name__})")
        return self._loop()

    def resume(self, model: str = "") -> pk.Packet:
        """Go on with the job in this folder: reset the project to the last good checkpoint and carry on from the
        first milestone that has not passed. Milestones that failed get their tries back. `model` replaces a team job's
        Build model."""
        p = self.packet = pk.load(self.workspace)
        if p is None:
            raise pk.PacketError("there is no job in this folder to resume")
        if p.state == "done":
            return p
        if p.team and self.team is None:
            raise pk.PacketError("this is a team job: resume it in the Trigami window or with `trigami job resume`")
        if model and p.team:
            p.model = model
        self.planner.bind(p.caps, p.spent)
        _u = getattr(self.planner, "_usage", None)  # build 81: the job id, once the packet exists, for the planner's ledger lines
        if isinstance(_u, dict) and not _u.get("job"):
            _u["job"] = p.id
        p.planner = self.planner.describe()
        self._stop.clear()
        self.canceled.clear()
        self._halt = ""
        self._last_tick = self.clock()
        p.stop_requested, p.reason, p.state = False, "", "running"
        try:
            pk.save(self.workspace, p, keep_stop=False)
            self._ensure_git(resuming=True)
            self._start_tidy()  # after the rollback: what is in the folder now is the job's own starting point
            for m in p.milestones:
                if m["state"] not in pk.CLOSED_STATES:
                    m["state"], m["tries"] = "pending", 0
            self._audit("resume", f"job {p.id}")
            self._save()
            self._emit()
            if not p.milestones:
                if not self._plan():
                    return p
            else:
                self._pick_stack()
        except (GitError, pk.PacketError) as exc:
            return self._finish("failed", str(exc))
        except Exception as exc:
            return self._finish("failed", f"the job stopped unexpectedly ({type(exc).__name__})")
        return self._loop()

    def _ensure_git(self, resuming: bool = False) -> None:
        p = self.packet
        if self.git is None:
            self.git = Git(self.workspace, audit=self.audit)
        self.git.say = self._say
        if resuming and (p.last_good or p.base_commit):
            self.git._exclude_state_folder()
            self._put_back(p.last_good or p.base_commit, "Files that had changed since the last checkpoint were put back",
                           team_mod.KEPT_FOLDER if p.team else team_mod.JOB_KEPT_FOLDER)
            return
        sha, created = self.git.prepare()
        p.base_commit = p.last_good = sha
        self._keep_own(sha)
        if created:
            self._say("This folder was not a git repository, so Trigami made one here to keep checkpoints "
                      "(a hidden .git folder; your files are untouched).")
        self._save()

    def _pick_stack(self) -> None:
        """Choose (and, with the person's yes, install) the tools for the goal; the planner and every run are told."""
        if self.stack_hook is None:
            return
        try:
            out = self.stack_hook(self.packet.goal)
        except Exception:
            return  # tool choice is a convenience: a break in it never stops the job
        self.stack_line = out.line
        self.planner.stack_line = out.line
        if out.note:
            self._say(out.note)

    def _plan(self) -> bool:
        """Cut the goal into milestones. False when the job had to stop (a stop was asked for during planning)."""
        p = self.packet
        if p.team:
            p.state = "planning"
            if self.team.before_plan(self) == "stopped":
                self._finish("stopped", self._halt or "stopped by the owner")
                return False
        self._pick_stack()
        p.state = "planning"
        if p.team:
            self.team.build_turn(self)  # a team job cuts and revises with the Build model
            self.planner.brief = p.brief
        self._save()
        self._emit()
        self._say(self.planner.choice.why)
        try:
            p.milestones = self.planner.plan(p.goal)
        except PlanFailed as exc:  # no one-milestone fallback: the job file says failed, with the reason
            self._finish("failed", str(exc))
            return False
        p.planner = self.planner.describe()
        self._tick()
        p.state = "running"
        self._save()
        self._emit()
        self._plan_file()
        if self.stopping:
            self._finish("stopped", "stopped by the owner")
            return False
        return True

    # ---- the loop ----------------------------------------------------------------------------------------------------------
    def _loop(self) -> pk.Packet:
        p = self.packet
        try:
            while True:
                if self.stopping:
                    return self._finish("stopped", self._halt or "stopped by the owner")
                i = p.current()
                if i < 0:
                    turn = team_mod.check_due(p) if p.team else ""
                    if turn:
                        # before the first check: what works now, which every fix has to keep working
                        if p.baseline is None and turn == "check" and team_mod.turn_entry(p, "check") is None \
                                and not self._baseline():
                            return self._finish("stopped", self._halt or "stopped by the owner")
                        cap = self._cap_hit()
                        if cap:  # finished work stays finished: the job is done, and says it was not checked
                            self.team.skip_check(self, cap, turn)
                        elif self.team.check(self, turn) == "stopped":
                            return self._finish("stopped", self._halt or "stopped by the owner")
                        continue
                    if not self._final_tests():
                        return self._finish("stopped", self._halt or "stopped by the owner")
                    failed = [what for what, result in self._ran_again if result == "failed"]
                    return self._finish("done", f"a test fails: {team_mod.named(failed)}" if failed else "")
                cap = self._cap_hit()
                if cap:
                    if self._drop_fixes(i, cap):
                        continue
                    return self._finish("stopped", cap)
                if p.team:
                    self.team.build_turn(self)
                outcome = self._milestone(i)
                if outcome == "stopped":
                    cap = "" if self.stopping else self._cap_hit()
                    if cap and self._drop_fixes(i, cap):
                        continue
                    return self._finish("stopped", self._halt or "stopped by the owner")
                if outcome == "failed":
                    return self._finish("failed", p.milestones[i].get("notes") or f"milestone {i + 1} failed")
        except (GitError, pk.PacketError) as exc:
            return self._finish("failed", str(exc))
        except Exception as exc:
            return self._finish("failed", f"the job stopped unexpectedly ({type(exc).__name__})")
        finally:
            self.planner.close()

    def _drop_fixes(self, i: int, why: str) -> bool:
        """No room left for a fix of the check's: the fixes are given up and the finished work stays (True). Else False."""
        p = self.packet
        if not p.team or p.milestones[i].get("kind") != "fix":
            return False
        self._put_back(p.last_good, "The unfinished fix was put back")
        for m in p.milestones:
            if m.get("kind") == "fix" and m["state"] not in pk.CLOSED_STATES:
                m.update(state="not_fixed", notes=why[:pk.MAX_NOTES])
        self._halt = ""
        self._save()
        self._emit()
        self._say(f"The fixes were given up: {why}.")
        return True

    def restore_after_check(self) -> list[str]:
        """Put the project back to the last good checkpoint after a check run. Returns what the person has to know."""
        return self._put_back(self.packet.last_good, "Files that changed during the check were put back")

    def _put_back(self, sha: str, head: str, folder: str = team_mod.KEPT_FOLDER) -> list[str]:
        """Roll back to `sha`, copying what differs first, and say which files and where the copies are. Raises GitError when a
        file could not be copied: nothing is put back or deleted then."""
        self.git.guard_links(sha)  # before git looks at the files
        names = [n for n in self.git.differing(sha) if not team_mod.junk(n)]
        place, copied, failed = team_mod.keep_copies(self.workspace, names, folder)
        if failed:
            raise GitError("these files differ from the last checkpoint and could not be copied, so nothing was put back: "
                           + team_mod.named(failed))
        where = f" (the other versions are kept in {place}/)" if copied else ""
        try:
            self.git.rollback(sha)
            left = self.git.not_put_back(sha, names)
        except GitError as exc:
            raise GitError(f"{exc}{where}") from None
        self._restore_own()
        notes = []
        if [n for n in names if n not in left]:
            notes.append(f"{head}{where}: {team_mod.named([n for n in names if n not in left])}.")
        if left:
            notes.append(f"Git could not put these back, so they are as they were found: {team_mod.named(left)}.")
        for note in notes:
            self._say(note)
        return notes

    # ---- the job's own files ------------------------------------------------------------------------------------------------
    # A run may rewrite a file the job created, while the file is as the job last wrote it, without a question. A rollback puts
    # an older content back in the files git holds, so for those the list has to go back with it.
    def _own_now(self) -> dict[str, str]:
        """The listed files that are still byte for byte what the job wrote."""
        return {path: digest for path, digest in self.own_files.items() if _hashes(path)[0] == digest}

    def _keep_own(self, sha: str) -> None:
        """At a checkpoint: which files are the job's own. For those the commit holds, also their hash with CRLF folded to LF,
        since git may write them back with other line endings. Git is not asked what changed: a filter, `ident` or a setting of
        the person's can make an edit of theirs read as no change."""
        own = {path: found for path, found in ((p, _hashes(p)) for p in self.own_files) if found[0] == self.own_files[path]}
        try:
            held = set(self.git.tracked(sha, own))
        except GitError:
            held = set()  # in doubt it asks
        self._own_then = {path: (digest, folded if path in held else None) for path, (digest, folded) in own.items()}

    def _restore_own(self) -> None:
        """After a rollback: a file git put back is the job's own if it holds what it held at that checkpoint, and one the
        rollback left alone (git-ignored, `.scratch/`) if it is still as the job last wrote it. A file the rollback removed is
        gone from the list; one the person changed never gets on it."""
        keep = self._own_now()
        for path, (digest, folded) in self._own_then.items():
            now, now_folded = _hashes(path)
            if now and (now == digest or now_folded == folded):
                keep[path] = now
        self.own_files.clear()
        self.own_files.update(keep)

    def _milestone(self, i: int) -> str:
        """Work on milestone `i` until it passes, fails for good or the job stops. 'passed' | 'failed' | 'stopped'."""
        p = self.packet
        m = p.milestones[i]
        fix = m.get("kind") == "fix"
        limit = team_mod.FIX_TRIES if fix else int(p.caps["tries"])
        while True:
            m["state"] = "running"
            self._steps = []
            self._plan_file()
            self._save()
            self._emit()
            result = self._attempt(i)
            if result[0] == "stopped":
                return "stopped"
            if result[0] == "passed":
                self._passed(i, result[1])
                return "passed"
            # failed attempt: back to the last good checkpoint, with a note for the next try
            self.git.rollback(p.last_good)
            self._restore_own()
            m["tries"] += 1
            m["notes"] = result[1][:pk.MAX_NOTES]
            self._audit("milestone_failed", f"milestone {i + 1} try {m['tries']}: {result[1][:200]}")
            if m["tries"] >= limit and fix:  # a fix that does not work never fails the job or undoes good work
                m["state"] = "not_fixed"
                self._save()
                self._emit()
                self._plan_file()
                self._say(f"Not fixed after {m['tries']} tries: {m['requirement']}. The project was put back to the last good "
                          "checkpoint and the job goes on.")
                return "not_fixed"
            if m["tries"] >= limit:
                m["state"] = "failed"
                self._save()
                self._emit()
                self._say(f"Milestone {i + 1} ({m['title']}) failed {m['tries']} times. The project was put back to the last "
                          "good checkpoint and the job stopped.")
                return "failed"
            self._say(f"Milestone {i + 1} did not pass ({(result[1].splitlines() or [""])[0][:200]}). Rolled back; trying again "
                      f"({m['tries']} of {limit} tries used).")
            self._save()
            self._emit()
            if self.stopping:
                return "stopped"

    def _attempt(self, i: int) -> tuple[str, object]:
        """One attempt: ('passed', evidence dict) | ('failed', note) | ('stopped', '')."""
        p, m = self.packet, self.packet.milestones[i]
        from .. import review as review_mod
        try:
            base = review_mod.capture_base(self.workspace)
        except Exception:
            base = {"sha": p.last_good, "snap": None}
        plan, verdict, reasons_text = None, None, ""
        task = self._task_text(i)
        prev_done, strikes, last = -1, 0, {}
        for run_no in range(int(p.caps["runs_per_attempt"])):
            if self.stopping:
                return "stopped", ""
            cap = self._cap_hit()
            if cap:
                self._halt = cap
                return "stopped", ""
            try:
                if p.team:
                    note = team_mod.brief_note(p.brief) if p.brief else ""
                    last = self.run_once(task, note, plan, base, model=p.model, kind="") or {}
                    team_mod.mark_outside(p, last)
                else:
                    last = self.run_once(task, "", plan, base) or {}
            except Exception as exc:  # a run that could not even start (the owner started one, or setup broke)
                self._tick()
                self._halt = "a run could not start: " + str(getattr(exc, "message", None) or type(exc).__name__)[:200]
                return "stopped", ""
            self._tick()
            p.spent["steps"] = int(p.spent["steps"]) + max(0, int(last.get("steps") or 0))
            self._save()
            status, final = str(last.get("status", "")), str(last.get("final", ""))
            base = last.get("base") or base
            plan = last.get("plan") if isinstance(last.get("plan"), list) else plan
            self._steps = [s for s in (plan or []) if isinstance(s, dict)]
            if last.get("review"):
                verdict, reasons_text = last["review"], str(last.get("review_reasons") or reasons_text)
            if status == "canceled" or self.stopping:
                if not self._halt and not self._stop.is_set() and not pk.stop_flag(self.workspace):
                    self._halt = "the run was canceled"
                return "stopped", ""
            done, total = plan_counts(plan)
            left = total - done
            if not self._continues(status, final, left):
                break
            strikes = strikes + 1 if done <= prev_done else 0
            prev_done = done
            if strikes >= MAX_NO_PROGRESS:
                break
            if status == "provider_error" and self._stop.wait(PROVIDER_WAIT_S):
                return "stopped", ""
            task = (f"Continue: {left} of {total} plan steps are still open. Carry on with the next open step. "
                    "When every step is done, report the result in plain words.")
        # ---- judge ----
        done, total = plan_counts(plan)
        status = str(last.get("status", ""))
        reasons: list[str] = []
        if status != "done":
            why = " ".join(str(last.get("final", "")).split())[:300] if status in ("provider_error", "context_overflow", "parse_failed") else ""
            reasons.append(f"the run ended with status {status or 'unknown'}, not finished" + (f" ({why})" if why else ""))
        if total - done > 0:
            reasons.append(f"{total - done} of {total} plan steps are still open")
        if verdict == "fail":
            reasons.append("the review of the changes still found problems" + (f": {reasons_text[:300]}" if reasons_text else ""))
        accept_ok, tail = True, ""
        if m["test"]:
            accept_ok, tail = self._acceptance(m["test"])
            if accept_ok is False and m.get("kind") != "fix" and shell_could_not_parse(shell_ready(m["test"]), tail) \
                    and self._new_test(i, tail):
                accept_ok, tail = self._acceptance(m["test"])
            if accept_ok is None:
                return "stopped", ""
            if not accept_ok:
                reasons.append(f"the acceptance command `{m['test']}` did not pass")
        if m.get("kind") == "fix" and not reasons and not self.stopping:
            fixed = self._fix_test(m)
            if fixed is None:
                return "stopped", ""
            if fixed[0]:
                reasons.append(fixed[0])
                accept_ok, tail = False, fixed[1]
        if m.get("kind") == "fix" and not reasons and not self.stopping and p.baseline is not None:
            broke = self._still_passing(i)
            if broke is None:
                return "stopped", ""
            if broke[0]:
                reasons.append(broke[0])
                accept_ok, tail = False, broke[1]
        if self.stopping:
            return "stopped", ""
        if reasons:
            note = "; ".join(reasons)
            if not accept_ok and tail:
                note += f". Its last output:\n{tail[-NOTE_TAIL_CHARS:]}"
            return "failed", note
        return "passed", {"last": last, "verdict": verdict, "tail": tail}

    @staticmethod
    def _continues(status: str, final: str, left: int) -> bool:
        """The auto-resume rule: a run that stopped on its step limit, on unreadable replies, or with a progress report
        (or nothing) instead of a real ending, while plan steps are open. A run the model server or the context
        window cut off goes on as well, plan or no plan (RETRY_STATUSES)."""
        if status in RETRY_STATUSES:
            return True
        if left <= 0 or status not in CONTINUE_STATUSES:
            return False
        if status == "done":
            return not final.strip() or not asks_the_user(final)
        return True

    def _acceptance(self, command: str) -> tuple[bool | None, str]:
        if self.run_test is None:
            return True, ""
        try:
            ok, tail = self.run_test(shell_ready(command))
        except Exception as exc:  # the command could not even start (run lock, settings): the job stops, nothing is judged
            self._tick()
            self._halt = "the acceptance command could not be run: " + str(getattr(exc, "message", None) or type(exc).__name__)[:200]
            return None, ""
        self._tick()
        tail = str(tail or "")
        return judged(command, ok, tail) if ok else (False, tail)

    def _new_test(self, i: int, said: str) -> bool:
        """A test the shell cannot parse ran nothing, so it says nothing about the work, which stays: the planner is asked, once
        for a milestone, for another one. True when the milestone has it."""
        p, m = self.packet, self.packet.milestones[i]
        if i in self._retested or self.stopping:
            return False
        self._retested.add(i)
        test = self.planner.new_test(p.goal, m, said)
        p.planner = self.planner.describe()
        self._tick()
        if not test or self.stopping:
            return False
        m["test"] = test
        self._save()
        self._emit()
        self._plan_file()
        self._say(f"Milestone {i + 1}: the shell could not read its test, so the planner wrote another one.")
        return True

    def _fix_test(self, m: dict) -> tuple[str, str] | None:
        """A fix milestone's own test: ("", "") when it passes, (why not, its output) else, None when the job has to stop."""
        if self.team is None:
            return "Trigami could not run the check's test", ""
        try:
            ok, why, output = self.team.judge_fix(m, self._commands(m))
        except Exception as exc:
            self._tick()
            self._halt = "a check test could not be run: " + str(getattr(exc, "message", None) or type(exc).__name__)[:200]
            return None
        self._tick()
        return ("", "") if ok else (why, str(output)[-TAIL_CHARS:])

    # ---- tests run again: before a team's first check, and when the job ends ---------------------------------------------------
    def _step_tests(self) -> list[tuple[str, str]]:
        """[(command, "step 2 (Title)")] of the build steps, each command once."""
        found: dict[str, list[str]] = {}
        for i, m in enumerate(self.packet.milestones, 1):
            if m["test"] and m.get("kind") != "fix":
                found.setdefault(m["test"], []).append(f"step {i} ({m['title']})")
        return [(command, ", ".join(names)) for command, names in found.items()]

    def broken_steps(self) -> list[str]:
        """The steps whose test failed before the first check."""
        return [what for command, what in self._step_tests() if (self.packet.baseline or {}).get(command) == "failed"]

    def _again(self, command: str) -> tuple[str, str]:
        """A test run again: ("passed" | "failed" | "not_run", its last output). Raises when it could not be started."""
        result, tail = self.quiet_test(shell_ready(command))
        tail = str(tail or "")
        if result == "passed":
            ok, tail = judged(command, True, tail)
            result = "passed" if ok else "failed"
        return result, tail

    def _fix_again(self, m: dict) -> tuple[str, str]:
        """The same for the test of a problem a check found."""
        result, output, _notes = self.team.judge(m["check_language"], m["check_test"], self._commands(m))
        return {"passed": "passed", "not_run": "not_run"}.get(result, "failed"), str(output)[-TAIL_CHARS:]

    def _tests_end(self) -> float:
        """By when tests that run again have to be through: their own time, and never past the job's."""
        return self.clock() + max(0.0, min(TESTS_MINUTES, self.limits()[1] - float(self.packet.spent["minutes"]))) * 60.0

    def _run_again(self, tests: list) -> list[str] | None:
        """Run `tests` (callables) and give their results in order; None when the job has to stop. Past the time they have,
        and after one that could not be started, the rest is "not_run". What they changed in the project is put back, unless
        it differed from the last checkpoint already."""
        p = self.packet
        self.speaker = ""  # no model is at work here
        self._tick()
        end = self._tests_end()
        try:
            clean = not [n for n in self.git.differing(p.last_good) if not team_mod.junk(n)]
        except Exception:
            clean = False  # in doubt nothing is put back; whatever git says, the job stays done
        results, broken = [], False
        for run in tests:
            if self.stopping:
                return None
            result = "not_run"
            if not broken and self.clock() < end:
                try:
                    result = run()[0]
                except Exception:
                    broken = True  # another run is on, or the project was switched: the job stays done
                self._tick()
            results.append(result)
        if self.stopping:
            return None
        if clean and not broken:  # after one that could not start, someone else may be at work in the folder
            try:
                self._put_back(p.last_good, "Files that changed during the tests were put back")
            except Exception as exc:
                self._say(f"After the tests: {exc}")
        return results

    def _baseline(self) -> bool:
        """The steps' tests before a team job's first check. False when the job has to stop."""
        if self.quiet_test is None:
            return True
        tests = self._step_tests()
        if tests:
            self._say(TESTING_BEFORE)
        results = self._run_again([lambda c=command: self._again(c) for command, _what in tests])
        if results is None:
            return False
        self.packet.baseline = {command: result for (command, _what), result in zip(tests, results)}
        self._save()
        return True

    def _final_tests(self) -> bool:
        """The tests of every step and of every problem that was fixed, once more. False when the job has to stop."""
        self._ran_again = []
        if self.quiet_test is None:
            return True
        tests = [(what, lambda c=command: self._again(c)) for command, what in self._step_tests()]
        if self.team is not None:
            tests += [(f"the fix for \"{m['requirement']}\"", lambda m=m: self._fix_again(m))
                      for m in self.packet.milestones if m.get("kind") == "fix" and m["state"] == "passed"]
        if not tests:
            return True
        self._say(TESTING_AFTER)
        results = self._run_again([run for _what, run in tests])
        if results is None:
            return False
        self._ran_again = [(what, result) for (what, _run), result in zip(tests, results)]
        return True

    def _tests_line(self) -> str:
        """How the tests ended, the first thing the final message says ("" when none were there to run)."""
        total = len(self._ran_again)
        if not total:
            return ""
        passed, failed, unrun = ([what for what, result in self._ran_again if result == r] for r in ("passed", "failed", "not_run"))
        if len(passed) == total:
            return f"All {total} tests pass." if total > 1 else "The job's one test passes."
        parts = []
        if failed:
            parts.append(f"{len(failed)} of {total} tests fail{'s' if len(failed) == 1 else ''}: {team_mod.named(failed)}.")
        elif passed:
            parts.append(f"{len(passed)} of {total} tests pass{'es' if len(passed) == 1 else ''}.")
        if unrun:
            parts.append(f"Not run: {team_mod.named(unrun)}.")
        return " ".join(parts)

    def _still_passing(self, i: int) -> tuple[str, str] | None:
        """For fix `i`: the tests that passed before the check and those of the problems fixed before it. ("", "") when all
        pass, (why not, the output) for the first that does not, None when the job has to stop."""
        p, m = self.packet, self.packet.milestones[i]
        if self.quiet_test is None:
            return "", ""
        steps = dict(self._step_tests())
        tests = [(steps.get(c, c), lambda c=c: self._again(c))
                 for c, result in p.baseline.items() if result == "passed" and c != m["test"]]
        tests += [(f"the fix for \"{x['requirement']}\"", lambda x=x: self._fix_again(x))
                  for x in p.milestones[:i] if x.get("kind") == "fix" and x["state"] == "passed"]
        self._tick()
        end = self._tests_end()
        for what, run in tests:
            if self.stopping:
                return None
            try:
                result, tail = run() if self.clock() < end else ("not_run", "")  # not shown to pass: the fix is not taken
            except Exception as exc:
                self._tick()
                self._halt = "a test could not be run again: " + str(getattr(exc, "message", None) or type(exc).__name__)[:200]
                return None
            self._tick()
            if result != "passed":
                return f"the test of {what} passed before this fix and {'fails' if result == 'failed' else 'could not be run'} now", tail
        return "", ""

    def _commands(self, m: dict) -> list[str]:
        """The test commands a checker's test takes its interpreter from: the fix's own first, then the newest."""
        return [c for c in dict.fromkeys([m["test"], *(x["test"] for x in reversed(self.packet.milestones))]) if c]

    def _task_text(self, i: int) -> str:
        p, m = self.packet, self.packet.milestones[i]
        parts = [f"This is milestone {i + 1} of {len(p.milestones)} of a larger job. The job's goal: {p.goal[:600]}",
                 f"Milestone: {m['title']}", m["task"]]
        if self.stack_line:
            parts.append(self.stack_line + ".")
        if p.note:
            parts.append(f"Note from the owner: {p.note}")
        if m["test"]:
            parts.append(f"Trigami will check this milestone by running: {m['test']}\nMake that command pass before you finish.")
        if m.get("kind") == "fix":
            parts.append(team_mod.FIX_TEST.format(folder=team_mod.TEST_FOLDER, language=m["check_language"], test=m["check_test"]))
        if m["notes"]:
            parts.append("An earlier attempt at this milestone failed and was rolled back. Why: " + m["notes"])
        return "\n\n".join(parts)

    def _digest(self, i: int, last: dict, verdict, tail: str, before: str, sha: str) -> str:
        """What the planner and the owner are told about a passed milestone (names and one-line results only)."""
        m = self.packet.milestones[i]
        lines = [f"Milestone {i + 1} \"{m['title']}\" passed."]
        files = self.git.changed_files(before, sha) if self.git and before != sha else []
        if files:
            shown = ", ".join(files[:DIGEST_FILES]) + (f" (+{len(files) - DIGEST_FILES} more)" if len(files) > DIGEST_FILES else "")
            lines.append(f"Files changed: {shown}")
        summary = evidence.find_test_summary(tail) if tail else ""
        if summary:
            lines.append(f"Tests: {summary}")
        if m["test"]:
            lines.append(f"Acceptance `{m['test']}` passed. Last output:\n{tail[-700:]}")
        lines.append(f"Review: {verdict or 'not run'}")
        final = " ".join(str(last.get("final", "")).split())
        if final:
            lines.append("Answer: " + final[:FINAL_CHARS])
        return "\n".join(lines)[:pk.MAX_DIGEST]

    def _passed(self, i: int, evidence_: dict) -> None:
        p, m = self.packet, self.packet.milestones[i]
        before = p.last_good
        tidied = self._tidy_up()  # before the commit, so scratch files are not checkpointed
        sha, made = self.git.commit_all(m["title"])
        digest = self._digest(i, evidence_["last"], evidence_["verdict"], evidence_["tail"], before, sha)
        if tidied:
            digest = digest[:max(0, pk.MAX_DIGEST - len(tidied) - 1)] + "\n" + tidied
            self._say(tidied)
        # A milestone whose work was already in the tree (an earlier milestone did it) makes no commit of its own: it
        # records none, rather than the previous milestone's id, and says so.
        m.update(state="passed", commit=sha if made else "", digest=digest,
                 notes="" if made else "No new work: an earlier milestone already did it, so there is no commit of its own.")
        p.last_good, p.last_digest = sha, digest
        self._keep_own(sha)
        self._audit("milestone_passed", f"milestone {i + 1} of {len(p.milestones)}: {m['title'][:80]}")
        self._save()
        self._emit()
        self._plan_file()
        self._say(f"Milestone {i + 1} of {len(p.milestones)} passed: {m['title']}")
        if made:  # review M2: a milestone with no work of its own (no commit) passes, but earns the job no more room
            self._grow(sum(1 for x in p.milestones if x["state"] == "passed"))
        last = p.current() < 0
        if last:
            p.note = ""
            return
        note = ""
        if self.checkin is not None:
            p.state = "waiting"
            self._save()
            self._emit()
            try:
                note = self.checkin(i, digest, self.git.diff_stat(before, sha) if before != sha else "") or ""
            except Exception:
                note = ""
            p.state = "running"
            self._last_tick = self.clock()  # the wait does not count against the job's time
            p.note = str(note).strip()[:pk.MAX_NOTE]
            self._save()
            self._emit()
        if self.stopping or m.get("kind") == "fix":  # a revise would rewrite or drop the other fixes and their proven tests
            return
        done_digests = [x["digest"] for x in p.milestones[:i + 1] if x["digest"]]
        rest = p.milestones[i + 1:]
        room = int(p.caps["max_milestones"]) - (i + 1)
        new = self.planner.revise(p.goal, done_digests, rest, p.note, room)
        p.planner = self.planner.describe()
        self._tick()
        if new:
            p.milestones[i + 1:] = new
            self._say(f"The plan for the remaining work was revised ({len(new)} milestones left).")
        self._save()
        self._emit()

    def _grow(self, done: int) -> None:
        """A milestone passed its check: raise the job's limits (build 79). A failed try never comes here."""
        p = self.packet
        p.growth, words = growth.grow_job(p.caps, p.growth, self.grow_mode, done=done, unmetered=self.unmetered)
        if words:
            self._say(words)
            self._audit("job_grew", words[:200])
            if not p.growth["notified"]:
                if self.on_grow is not None:
                    try:
                        self.on_grow(words)
                    except Exception:
                        pass
                p.growth["notified"] = True
        self._save()
        self._emit()

    def _start_tidy(self) -> None:
        try:
            from ..tidy import Tidy
            self._tidy = Tidy(self.workspace, run_id=f"job-{self.packet.id}")
            self._tidy.start()
        except Exception:
            self._tidy = None

    def _tidy_up(self) -> str:
        """Move the scratch files this job made to .scratch/job-<id>/ and return the summary line ("" if none).
        Whatever the goal, any milestone or the owner's note names stays."""
        if self._tidy is None:
            return ""
        p = self.packet
        keep = "\n".join([p.goal, p.note, *("\n".join((m["title"], m["task"], m["test"], m.get("check_test", "")))
                                             for m in p.milestones)])
        out = self._tidy.finish(keep)
        return out.get("line", "")

    # ---- caps, time and bookkeeping ----------------------------------------------------------------------------------
    def _tick(self) -> None:
        now = self.clock()
        self.packet.spent["minutes"] = round(float(self.packet.spent["minutes"]) + max(0.0, now - self._last_tick) / 60.0, 3)
        self._last_tick = now

    def _cap_hit(self) -> str:
        p = self.packet
        self._tick()
        steps, minutes = self.limits()
        if int(p.spent["steps"]) >= steps:
            return f"the job used its whole step limit ({steps} steps)"
        if float(p.spent["minutes"]) >= minutes:
            return f"the job used its whole time limit ({minutes:g} minutes)"
        return ""

    def _finish(self, state: str, reason: str) -> pk.Packet:
        p = self.packet
        p.state, p.reason = state, reason[:600]
        for m in p.milestones:
            if m["state"] == "running":
                m["state"] = "pending"  # a stopped or failed job has nothing running
        p.planner = self.planner.describe()
        self.speaker = ""  # the last words are the job's, not the last model's
        try:
            self._tick()
            self._save()
            self._plan_file()
        except pk.PacketError:
            pass
        self._emit()
        self._audit(state, reason[:200] or "all milestones passed")
        if p.team and self.team is not None:
            self.team.finish(self)
        but = f", but {p.reason}" if state == "done" and p.reason else ""  # a failing test: never a bare "done"
        words = {"done": f"The job is done: every milestone passed{but}.",
                 "failed": f"The job failed: {reason}", "stopped": f"The job stopped: {reason}. Resume it to go on from the last good checkpoint."}
        summary = []
        if state == "done" and p.team and self.team is not None:
            if any(m["state"] == "not_fixed" for m in p.milestones):
                words["done"] = f"The job is done: every build milestone passed{but}."
            summary = self.team.summary(p)
        ended = self._tests_line() if state == "done" else ""
        if ended:
            self._say(ended)
        self._say(words.get(state, state))
        for line in summary:  # one line each: a long one would be cut in the chat
            self._say(line)
        self.planner.close()
        return p

    def _save(self) -> None:
        pk.save(self.workspace, self.packet)

    def _emit(self) -> None:
        try:
            snap = self.packet.snapshot()
            steps, minutes = self.limits()
            snap["limits"] = {"steps": steps, "minutes": minutes}
            if self.packet.team and self.team is not None:
                snap["turns"] = self.team.lines(self.packet)
            self.on_event("job", snap)
        except Exception:
            pass

    def _say(self, text: str) -> None:
        if self.speaker:
            text = f"{self.speaker}: {text}"
        try:
            self.on_event("note", {"message": text})
        except Exception:
            pass

    def _audit(self, decision: str, reason: str) -> None:
        if self.audit is None:
            return
        try:
            self.audit.event("job", decision=decision, reason=reason)
        except Exception:
            pass

    def _plan_file(self) -> None:
        """Keep PLAN.md's milestone list current between plan events (best effort)."""
        try:
            self._state.write_plan({"steps": self._steps}, self.milestones_view())
        except Exception:
            pass
