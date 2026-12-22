"""The session plumbing a job needs from a front end that has no page: the command line and the worker server.

`SessionRunner` supplies the three callables the `JobLoop` asks for. Every run and every acceptance command opens a
FRESH session through `open_fn` (the same `open_session` call the front end uses for a normal task, so the policy files,
sandbox, path guard, hard-deny set and audit log all apply and the front end's confirm callback answers any prompt):

  run_once(task, context, initial_plan, base)  one agent run, synchronously, gate and review pass on
  run_test(command)                            the acceptance command through the session's `shell` tool
  cancel()                                     cancels the run that is active right now

`base` carries the review base ({sha, snap}) and, once a run has used the reviewer, `review_cycles`; the dict a run
returns has both again, so the next run of the same attempt reviews the whole attempt and the reviewer is not called
more than its per-task cap. The GUI has its own runner (`ui/runner.py`) because it also publishes page events.
"""

from __future__ import annotations

import threading

from .. import growth, runcard
from ..greenrun import last_milestone
from ..session import make_agent, memory_block, tune_session
from .loop import JobLoop, judge_shell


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

    def run_once(self, task: str, context: str, plan, base) -> dict:
        if self._canceled.is_set():
            return {"status": "canceled", "final": "Canceled.", "steps": 0, "plan": plan or [], "base": base}
        session = self.open_fn()
        session.toolbox.adopt_created(self.created)  # a later milestone may fix files an earlier one made
        try:
            tuning = tune_session(session, trust_env=self.trust_env)
            self.loop.unmetered = growth.is_unmetered(getattr(session, "entry", None))  # build 85: no ceiling of ours on a model that costs nothing per call
            tally = EventTally(plan)

            def on_event(kind, data):
                tally.see(kind, data)
                if self.on_event is not None:
                    self.on_event(kind, data)

            agent = make_agent(
                session, tuning, max_steps=self.loop.run_limit(), compact_at=self.compact_at, on_event=on_event,
                instructions=self.instructions, memory=memory_block(session, tuning),
                milestones=self.loop.milestones_view, **{"guard_stream": True, "tidy": False, "origin": "job", **self.agent_kwargs})
            agent.is_job = True  # build 42: a job keeps the full checks (the reviewer pass included)
            view = self.loop.milestones_view
            agent.last_milestone = last_milestone(view() if callable(view) else view)
            agent.grow_mode = self.loop.grow_mode  # build 79: a job run earns raises from evidence, up to the job's ceiling
            agent.raise_ceiling = self.loop.run_ceiling()
            agent.unmetered = self.loop.unmetered
            if plan:
                agent.initial_plan = plan
            apply_base(agent, base)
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

    def run_test(self, command: str) -> tuple[bool, str]:
        session = self.open_fn()
        try:
            res = session.executor.run("shell", {"command": command}, harness_command=True)
            return judge_shell(res.status, res.text)
        finally:
            session.close()
