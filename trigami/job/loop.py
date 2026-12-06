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

Per milestone (ARCHITECTURE 1.31): up to `runs_per_attempt` fresh runs make one attempt, a run continues the attempt
only while it stopped on its step limit, unreadable replies or a progress report with plan steps open, and it made
plan progress (the GUI's auto-resume rule, applied here). The attempt is then judged: the last run ended `done`, no
plan step is open, the last review verdict is not FAIL, and the acceptance command passes. Pass: commit, remember
the commit as `last_good`, store a digest, offer the check-in hook, let the planner revise the rest. Fail: reset to
`last_good` (`git reset --hard`, `git clean -fd`, never `-x`), count the try and go again with a note saying what
failed; after `tries` failures the job stops `failed`. A cancel, a Stop or a cap is a stop, not a failed try: nothing
is reset until the owner resumes, and resume goes back to `last_good` first.
"""

from __future__ import annotations

import sys
import threading
import time

from .. import evidence, growth
from ..gate import asks_the_user
from ..projmem import ProjectState
from . import packet as pk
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


def plan_counts(plan) -> tuple[int, int]:
    """(done, total) of a plan given as [{text, done}]."""
    steps = [s for s in (plan or []) if isinstance(s, dict)]
    return sum(1 for s in steps if s.get("done")), len(steps)


class JobLoop:
    """One job in one project folder. Create it, then call `start(goal, model)` or `resume()` on the thread that
    should do the work; both return when the job is done, failed or stopped. `stop()` and `cancel()` may be called
    from any thread."""

    def __init__(self, workspace, run_once, planner, on_event, audit, checkin=None, *, run_test=None, cancel_run=None,
                 git=None, clock=time.monotonic) -> None:
        self.workspace = workspace
        self.run_once = run_once
        self.planner = planner
        self.on_event = on_event or (lambda kind, data: None)
        self.audit = audit
        self.checkin = checkin
        self.run_test = run_test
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

    # ---- controls (any thread) ----------------------------------------------------------------------------------
    def stop(self) -> None:
        """Stop after the active run ends."""
        self._stop.set()

    def cancel(self) -> None:
        """Stop now: the active run is canceled too."""
        self._stop.set()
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
    def start(self, goal: str, model: str, caps: dict | None = None, job_id: str = "") -> pk.Packet:
        p = self.packet = pk.Packet(goal=goal.strip(), model=model, caps=pk.clean_caps(caps))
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

    def resume(self) -> pk.Packet:
        """Go on with the job in this folder: reset the project to the last good checkpoint and carry on from the
        first milestone that has not passed. Milestones that failed get their tries back."""
        p = self.packet = pk.load(self.workspace)
        if p is None:
            raise pk.PacketError("there is no job in this folder to resume")
        if p.state == "done":
            return p
        self.planner.bind(p.caps, p.spent)
        _u = getattr(self.planner, "_usage", None)  # build 81: the job id, once the packet exists, for the planner's ledger lines
        if isinstance(_u, dict) and not _u.get("job"):
            _u["job"] = p.id
        p.planner = self.planner.describe()
        self._stop.clear()
        self._halt = ""
        self._last_tick = self.clock()
        p.stop_requested, p.reason, p.state = False, "", "running"
        try:
            pk.save(self.workspace, p, keep_stop=False)
            self._ensure_git(resuming=True)
            self._start_tidy()  # after the rollback: what is in the folder now is the job's own starting point
            for m in p.milestones:
                if m["state"] != "passed":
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
        if resuming and (p.last_good or p.base_commit):
            self.git._exclude_state_folder()
            self.git.rollback(p.last_good or p.base_commit)
            return
        sha, created = self.git.prepare()
        p.base_commit = p.last_good = sha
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
        self._pick_stack()
        p.state = "planning"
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
                    return self._finish("done", "")
                cap = self._cap_hit()
                if cap:
                    return self._finish("stopped", cap)
                outcome = self._milestone(i)
                if outcome == "stopped":
                    return self._finish("stopped", self._halt or "stopped by the owner")
                if outcome == "failed":
                    return self._finish("failed", p.milestones[i].get("notes") or f"milestone {i + 1} failed")
        except (GitError, pk.PacketError) as exc:
            return self._finish("failed", str(exc))
        except Exception as exc:
            return self._finish("failed", f"the job stopped unexpectedly ({type(exc).__name__})")
        finally:
            self.planner.close()

    def _milestone(self, i: int) -> str:
        """Work on milestone `i` until it passes, fails for good or the job stops. 'passed' | 'failed' | 'stopped'."""
        p = self.packet
        m = p.milestones[i]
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
            m["tries"] += 1
            m["notes"] = result[1][:pk.MAX_NOTES]
            self._audit("milestone_failed", f"milestone {i + 1} try {m['tries']}: {result[1][:200]}")
            if m["tries"] >= int(p.caps["tries"]):
                m["state"] = "failed"
                self._save()
                self._emit()
                self._say(f"Milestone {i + 1} ({m['title']}) failed {m['tries']} times. The project was put back to the last "
                          "good checkpoint and the job stopped.")
                return "failed"
            self._say(f"Milestone {i + 1} did not pass ({(result[1].splitlines() or [""])[0][:200]}). Rolled back; trying again "
                      f"({m['tries']} of {p.caps['tries']} tries used).")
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
            if accept_ok is None:
                return "stopped", ""
            if not accept_ok:
                reasons.append(f"the acceptance command `{m['test']}` did not pass")
        if self.stopping:
            return "stopped", ""
        if reasons:
            note = "; ".join(reasons)
            if m["test"] and not accept_ok and tail:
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
        if ok:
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
        self._audit("milestone_passed", f"milestone {i + 1} of {len(p.milestones)}: {m['title'][:80]}")
        self._save()
        self._emit()
        self._plan_file()
        self._say(f"Milestone {i + 1} of {len(p.milestones)} passed: {m['title']}")
        if made:  # review M2: a milestone with no work of its own (no commit) passes, but earns the job no more room
            self._grow(sum(1 for x in p.milestones if x["state"] == "passed"))
        last = i == len(p.milestones) - 1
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
        if self.stopping:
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
        keep = "\n".join([p.goal, p.note, *("\n".join((m["title"], m["task"], m["test"])) for m in p.milestones)])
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
        try:
            self._tick()
            self._save()
            self._plan_file()
        except pk.PacketError:
            pass
        self._emit()
        self._audit(state, reason[:200] or "all milestones passed")
        words = {"done": "The job is done: every milestone passed.",
                 "failed": f"The job failed: {reason}", "stopped": f"The job stopped: {reason}. Resume it to go on from the last good checkpoint."}
        self._say(words.get(state, state))
        self.planner.close()
        return p

    def _save(self) -> None:
        pk.save(self.workspace, self.packet)

    def _emit(self) -> None:
        try:
            snap = self.packet.snapshot()
            steps, minutes = self.limits()
            snap["limits"] = {"steps": steps, "minutes": minutes}
            self.on_event("job", snap)
        except Exception:
            pass

    def _say(self, text: str) -> None:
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
