"""The session plumbing a job needs from a front end that has no page: the command line and the worker server.

`SessionRunner` supplies the three callables the `JobLoop` asks for. Every run and every acceptance command opens a
FRESH session through `open_fn` (the same `open_session` call the front end uses for a normal task, so the policy files,
sandbox, path guard, hard-deny set and audit log all apply and the front end's confirm callback answers any prompt):

  run_once(task, context, initial_plan, base)  one agent run, synchronously, gate and review pass on
  run_test(command)                            the acceptance command through the session's `shell` tool
  quiet_test(command)                          a test run once more when the milestones are done, asking nothing
  cancel()                                     cancels the run that is active right now

A team job (build 127, `team.py`) also gives run_once a `model` and a `kind`, and asks `judge` to run a checker's test; `open_fn`
is then called with the model's name and the turn's tool allowlist.

`base` carries the review base ({sha, snap}) and, once a run has used the reviewer, `review_cycles`; the dict a run
returns has both again, so the next run of the same attempt reviews the whole attempt and the reviewer is not called
more than its per-task cap. The GUI has its own runner (`ui/runner.py`) because it also publishes page events.
"""

from __future__ import annotations

import threading

from .. import growth, runcard
from ..executor import decline_all
from ..providers import cancelctl
from ..greenrun import last_milestone
from ..session import make_agent, memory_block, tune_session
from .loop import JobLoop, judge_shell
from . import team as team_mod


def pack_base(agent) -> dict:
    """The agent's review base plus its review count, as one dict the loop hands to the next run."""
    base = dict(agent.base) if isinstance(agent.base, dict) else {"sha": "", "snap": None}
    base["review_cycles"] = int(agent.review_cycles)
    counts = agent.task_help_counts() if hasattr(agent, "task_help_counts") else None
    if counts:
        base["help_counts"] = [int(counts[0]), int(counts[1])]  # build 51: the fallback model's limits belong to the whole job attempt
    ct = agent.task_card_timeouts() if hasattr(agent, "task_card_timeouts") else 0
    if isinstance(ct, int) and ct > 0:
        base["card_timeouts"] = ct  # build 76: the cap on timed-out hand-over cards is per task
    st = agent.stuck_state() if hasattr(agent, "stuck_state") else None
    if st:
        base["stuck"] = st  # build 85 (item 239): a check still failing at the end of a run: the next run starts with the next help step
    return base


def apply_base(agent, base) -> None:
    """The reverse of `pack_base`: a run that continues an attempt starts from its base and review count."""
    if isinstance(base, dict):
        agent.review_cycles = int(base.get("review_cycles") or 0)
        agent.base = {"sha": base.get("sha", ""), "snap": base.get("snap")}
        for flag in ("repair_used", "output_retry_used", "finish_checked", "had_refusal", "ran"):
            if base.get(flag):
                agent.base[flag] = True
        hc = base.get("help_counts")
        if isinstance(hc, (list, tuple)) and len(hc) >= 2:
            agent.help_counts = (int(hc[0]), int(hc[1]))
        agent.card_timeouts = int(base.get("card_timeouts") or 0)
        agent.stuck_carry = base["stuck"] if isinstance(base.get("stuck"), dict) else None


def outside_read(policy) -> list[str]:
    """The labels of outside content a run has read (`Policy.ext_read_hosts`), for a team job's later turns."""
    return sorted(str(h) for h in getattr(policy, "ext_read_hosts", None) or ())


def quiet_shell(executor, command: str) -> tuple[str, str]:
    """A test command run again with no question to anyone: ("passed" | "failed" | "not_run", its last output)."""
    executor.silent = decline_all
    res = executor.run("shell", {"command": command}, harness_command=True)
    ok, tail = judge_shell(res.status, res.text)
    # "error:" is the tool saying it did not run the command; one that ran out of time did run, and fails
    unrun = res.status != "ok" or (res.text.startswith("error:") and "timed out" not in res.text.split("\n", 1)[0])
    return ("passed" if ok else "not_run" if unrun else "failed"), tail


def saved_grow_mode(home) -> str:
    """The saved "Let big jobs grow" setting (On or Off); the default on any problem."""
    try:
        from ..ui.store import GuiConfig
        return growth.clean_mode(GuiConfig(home).advanced().get(growth.SETTING_KEY, growth.DEFAULT_MODE))
    except Exception:
        return growth.DEFAULT_MODE


class EventTally:
    """Collects what the loop needs from one run's agent events: the latest plan and the latest review verdict."""

    def __init__(self, plan=None) -> None:
        self.plan: list[dict] = [dict(s) for s in (plan or []) if isinstance(s, dict)]
        self.review = ""  # "" | pass | fail | none: the LAST review verdict seen
        self.reasons = ""

    def see(self, kind: str, data: dict) -> None:
        if kind == "plan":
            self.plan = [{"text": str(s.get("text", "")), "done": bool(s.get("done"))}
                         for s in data.get("steps", []) if isinstance(s, dict)]
        elif kind == "gate" and str(data.get("decision", "")).startswith("review_"):
            self.review = str(data["decision"])[len("review_"):]
            self.reasons = str(data.get("reason", "")) if self.review == "fail" else ""

    def summary(self, agent, result) -> dict:
        return {"status": result.status, "final": result.final, "steps": result.steps, "plan": self.plan,
                "review_cycles": int(agent.review_cycles), "base": pack_base(agent),
                "review": self.review, "review_reasons": self.reasons,
                "outside": outside_read(getattr(getattr(agent, "executor", None), "policy", None)),
                "card": runcard.build_card(result.status, result.steps, (result.timing or {}).get("wall_secs") or 0,
                                           getattr(result, "card", None), getattr(result, "facts", None))}


class SessionRunner:
    def __init__(self, open_fn, *, trust_env: bool = True, compact_at: int = 80, instructions: str = "",
                 on_event=None, agent_kwargs: dict | None = None) -> None:
        self.open_fn = open_fn
        self.trust_env = trust_env
        self.compact_at = compact_at
        self.instructions = instructions
        self.on_event = on_event
        self.agent_kwargs = dict(agent_kwargs or {})
        self.loop: JobLoop | None = None
        self._agent = None
        self._canceled = threading.Event()
        self.created: dict[str, str] = {}  # files this job's runs created (Toolbox.created_files), carried run to run

    def bind(self, loop: JobLoop) -> None:
        self.loop = loop
        loop.own_files = self.created  # the loop puts the list back after a rollback
        loop.quiet_test = self.quiet_test

    def cancel(self) -> None:
        self._canceled.set()
        agent = self._agent
        if agent is not None:
            agent.cancel()

    def cancel_active(self) -> None:
        """Cancel only the run that is going now (a per-run time limit); the job itself is not stopped."""
        agent = self._agent
        if agent is not None:
            agent.cancel()

    def run_once(self, task: str, context: str, plan, base, model: str | None = None, kind: str = "") -> dict:
        if self._canceled.is_set():
            return {"status": "canceled", "final": "Canceled.", "steps": 0, "plan": plan or [], "base": base}
        side = kind in team_mod.TOOLS
        session = self.open_fn(model, team_mod.TOOLS.get(kind)) if model else self.open_fn()
        session.toolbox.adopt_created(self.created)  # a later milestone may fix files an earlier one made
        if side:
            team_mod.put_no_question(session, getattr(self.loop, "packet", None))
        else:
            team_mod.guard_building(session, getattr(self.loop, "packet", None))
        try:
            tuning = tune_session(session, trust_env=self.trust_env)
            if not side:
                self.loop.unmetered = growth.is_unmetered(getattr(session, "entry", None))  # build 85: no ceiling of ours on a model that costs nothing per call
            tally = EventTally(plan)

            def on_event(kind, data):
                tally.see(kind, data)
                if self.on_event is not None:
                    self.on_event(kind, data)

            limit = self.loop.run_limit()
            extra = {"guard_stream": True, "tidy": False, "origin": "job", **self.agent_kwargs}
            if side:
                limit, extra["verify"] = min(team_mod.STEPS[kind], limit), False
            compact_at = (getattr(getattr(session, "entry", None), "compact_at", None) or 80) if model else self.compact_at
            agent = make_agent(
                session, tuning, max_steps=limit, compact_at=compact_at, on_event=on_event,
                instructions=self.instructions, memory=memory_block(session, tuning),
                milestones=None if side else self.loop.milestones_view, **extra)
            agent.is_job = True  # build 42: a job keeps the full checks (the reviewer pass included)
            packet = getattr(self.loop, "packet", None)
            own = team_mod.own_words(packet, side)
            if own is not None:
                agent.user_words = own
            if side:
                team_mod.side_agent(agent)
            else:
                view = self.loop.milestones_view
                agent.last_milestone = last_milestone(view() if callable(view) else view)
                agent.grow_mode = self.loop.grow_mode  # build 79: a job run earns raises from evidence, up to the job's ceiling
                agent.raise_ceiling = self.loop.run_ceiling()
                agent.unmetered = self.loop.unmetered
                if plan:
                    agent.initial_plan = plan
                apply_base(agent, base)
            if model:  # a team job: what comes as `context` is the proposal, which no end check may read as the person's words
                agent.team_brief, context = context, ""
            self._agent = agent
            if self._canceled.is_set():
                agent.cancel()
            try:
                result = agent.run(task, context)
            except Exception as exc:  # the run broke; the loop judges it as an unfinished attempt
                from ..agent import AgentResult
                result = AgentResult("error", f"The run stopped: {type(exc).__name__}", 0, [])
            return tally.summary(agent, result)
        finally:
            self._agent = None
            self.created.update(session.toolbox.created_files())
            session.close()

    def judge(self, language: str, test: str, commands) -> tuple[str, str, list[str]]:
        """A checker's test, in a session of its own. Only inside the OS sandbox, where it runs by the rule of a milestone test;
        with the sandbox off it is not run at all."""
        session = self.open_fn()
        team_mod.put_no_question(session, getattr(self.loop, "packet", None))
        token = cancelctl.bind(self._canceled)  # no run is active here, so Cancel reaches the command this way
        try:
            return team_mod.judge_with(session.executor.run, session.workspace, language, test, commands,
                                       confined=team_mod.confined(session.executor))
        finally:
            cancelctl.unbind(token)
            session.close()

    def quiet_test(self, command: str) -> tuple[str, str]:
        """A test that has run before, run again: what would need a question is not run."""
        session = self.open_fn()
        token = cancelctl.bind(self._canceled)  # no run is active here, so Cancel reaches the command this way
        try:
            return quiet_shell(session.executor, command)
        finally:
            cancelctl.unbind(token)
            session.close()

    def run_test(self, command: str) -> tuple[bool, str]:
        session = self.open_fn()
        try:
            res = session.executor.run("shell", {"command": command}, harness_command=True)
            return judge_shell(res.status, res.text)
        finally:
            session.close()
