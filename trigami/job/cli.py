"""`trigami job start|status|stop|resume`: long goals from the command line (ARCHITECTURE 1.31, build 27 piece 3).

The job lives in the current folder (or `--workspace`): its state is `.trigami/JOB.json` there. `start` and `resume`
run the milestone loop on this process until the job is done, failed or stopped; Ctrl-C stops it (the active run is
canceled, nothing is rolled back until you resume). `stop` from another terminal sets the stop request in the job file,
which the running loop checks between runs. Confirm questions are asked in the terminal exactly as for a normal task, and
the run lock is held for each run only, so the app window or the worker can take its turn between milestones.
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path

from .. import growth, workplace
from ..cli import clean, cli_confirm, workspace_problem
from ..config import ConfigError, audit_log_path, config_home
from ..registry import RegistryError, find_registry_path, load_registry
from ..runlock import RunLock
from . import gitops
from . import packet as pk
from .headless import SessionRunner, saved_grow_mode
from . import team as team_mod
from .loop import JobLoop
from .planner import JOB_PLANNERS
from .settings import build_planner

LOCK_WAIT_S = 60  # between runs another program may hold the run lock; wait this long for it


def _is_tty(stream) -> bool:
    try:
        return bool(stream.isatty())
    except Exception:
        return False


def ask_checkin(loop, index: int, digest: str, diff_stat: str, *, read=input, poll: float = 0.2) -> str:
    """The terminal check-in (build 27 piece 4): show what passed, then ask. Enter continues; text is the note for the
    next milestone. The read runs on its own thread so Ctrl+C (which stops the job) is not stuck behind the prompt."""
    print(clean(digest), file=sys.stderr)
    if diff_stat:
        print(clean(diff_stat), file=sys.stderr)
    got: dict = {}

    def reader() -> None:
        try:
            got["text"] = read(f"Milestone {index + 1} passed. Press Enter to continue, or type a note: ")
        except (EOFError, OSError):
            got["text"] = ""

    t = threading.Thread(target=reader, name="trigami-job-checkin", daemon=True)
    t.start()
    while t.is_alive():
        t.join(poll)
        if loop.stopping:
            return ""
    text = clean(str(got.get("text", ""))).strip()
    return "" if text.lower() in ("continue", "go", "ok") else text


def with_run_lock(open_fn, runlock: RunLock, owner: str, wait_s: float = LOCK_WAIT_S, canceled=lambda: False):
    """Wrap a session opener so the run lock is held exactly as long as the session is open (one run, or one
    acceptance command). Raises RuntimeError when the lock stays taken by another program."""
    def opened(*args):
        end = time.monotonic() + wait_s
        while not runlock.acquire(owner):
            if canceled() or time.monotonic() >= end:
                who = clean(runlock.owner() or "another program")[:80]
                raise RuntimeError(f"Trigami is busy with a task from {who}")
            time.sleep(1.0)
        try:
            session = open_fn(*args)
        except BaseException:
            runlock.release()
            raise
        original = session.close

        def close():
            try:
                original()
            finally:
                runlock.release()
        session.close = close
        return session
    return opened


def status_lines(snap: dict) -> list[str]:
    """Plain lines for a job snapshot (`Packet.snapshot()`)."""
    spent, caps = snap.get("spent", {}), snap.get("caps", {})
    planner = snap.get("planner") or {}
    lines = [f"Job {snap.get('id', '')}: {snap.get('state', '')}" + (f" ({clean(snap['reason'])})" if snap.get("reason") else ""),
             f"Goal: {clean(snap.get('goal', ''))}",
             f"Model: {clean(snap.get('model', '')) or '?'}; planner: {clean(planner.get('model', '')) or '?'}"
             + (" (local)" if planner.get("local") else "")]
    team = snap.get("team") or {}
    if team:
        lines.append(f"Team: plan with {clean(team.get('plan', '')) or 'no one'}, check with {clean(team.get('check', '')) or 'no one'}"
                     + (f", extra {clean(team['extra'])}" if team.get("extra") else "")
                     + (f"; now: {clean(snap['phase'])}" if snap.get("phase") else ""))
    for i, m in enumerate(snap.get("milestones", []), 1):
        mark = ">" if i - 1 == snap.get("current") and snap.get("state") not in ("done",) else " "
        tries = f", {m['tries']} tries" if m.get("tries") else ""
        commit = f", commit {m['commit']}" if m.get("commit") else ""
        lines.append(f" {mark}{i}. [{m.get('state', '')}] {clean(m.get('title', ''))}{tries}{commit}")
    lim = snap.get("limits") or {}
    mins = lim.get("minutes", caps.get("max_minutes", "?"))
    mins = f"{mins:g}" if isinstance(mins, (int, float)) else mins
    lines.append(f"Spent: {spent.get('steps', 0)} of {lim.get('steps', caps.get('max_total_steps', '?'))} steps, "
                 f"{float(spent.get('minutes', 0)):.1f} of {mins} minutes, "
                 f"planner ${float(spent.get('planner_dollars', 0)):.4f} of ${float(caps.get('planner_dollars', 0)):.2f}")
    note = (snap.get("growth") or {}).get("note")
    if note:
        lines.append(clean(note))
    if snap.get("last_digest"):
        lines.append("Last milestone: " + clean(snap["last_digest"]).splitlines()[0][:200])
    return lines


def _snapshot(packet: pk.Packet, unmetered: bool = False) -> dict:
    """The packet's snapshot with the limits it has now (its caps plus what passed milestones earned)."""
    snap = packet.snapshot()
    steps, minutes = growth.job_limits(packet.caps, packet.growth, saved_grow_mode(config_home()), unmetered)
    snap["limits"] = {"steps": steps, "minutes": minutes}
    return snap


def _workspace(args) -> Path:
    return Path(args.workspace).resolve() if args.workspace else Path.cwd().resolve()


def job_main(argv: list[str], *, confirm=cli_confirm, trust_env: bool = True) -> int:
    p = argparse.ArgumentParser(prog="trigami job", description="Run a long goal as milestones, with git checkpoints.")
    p.add_argument("--workspace", help="the project folder (default: the current folder)")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start", help="plan a goal and run it milestone by milestone")
    s.add_argument("goal", help="what to build, in plain words")
    s.add_argument("--plan-with", metavar="NAME", help="team job: this model reads the project and proposes a plan first "
                   "(--model builds)")
    s.add_argument("--check-with", metavar="NAME", help="team job: this model gives a second opinion on the plan and checks "
                   "the finished work")
    s.add_argument("--extra", metavar="NAME", help="team job: this model gives a third opinion on the plan and checks the "
                   "finished work a second time (needs --plan-with and --check-with, and is another model than those)")
    r = sub.add_parser("resume", help="go on with the job in this folder from its last good checkpoint")
    for q in (s, r):
        q.add_argument("--model", help="model name from the registry (default: the one the job used, or the app's)")
        q.add_argument("--models", help="path to models.toml or models.json")
        q.add_argument("--private", action="store_true", help="private mode: the planner is always the job's own model")
        q.add_argument("--planner", choices=JOB_PLANNERS, help="who plans: local (the job's own model), signin (your Claude "
                       "sign-in) or api (a Claude API key); default: the app's setting, which is local")
        q.add_argument("--quiet", action="store_true", help="hide the activity log")
        q.add_argument("--max-output", type=int, default=8000, help="max characters of tool output kept")
    sub.add_parser("status", help="show the job in this folder")
    sub.add_parser("stop", help="ask a running job in this folder to stop after its current run")
    args = p.parse_args(argv)
    workspace = _workspace(args)
    if args.cmd == "status":
        return _status(workspace)
    if args.cmd == "stop":
        try:
            stopped = pk.request_stop(workspace)
        except pk.PacketError as exc:
            print(f"error: {clean(exc)}", file=sys.stderr)
            return 2
        print("Stop requested. The job stops after its current run." if stopped else "There is no running job in this folder.")
        return 0 if stopped else 1
    return _run(args, workspace, confirm, trust_env)


def _status(workspace: Path) -> int:
    try:
        packet = pk.load(workspace)
    except pk.PacketError as exc:
        print(f"error: {clean(exc)}", file=sys.stderr)
        return 2
    if packet is None:
        print("There is no job in this folder.")
        return 1
    unmetered = False  # build 85: a model that costs nothing per call has no ceiling of ours, so the limits shown depend on the job's model
    try:
        unmetered = growth.is_unmetered(load_registry(find_registry_path(None)).get(packet.model))
    except Exception:
        pass
    print("\n".join(status_lines(_snapshot(packet, unmetered))))
    if packet.state in pk.LIVE_STATES:
        print("(The file says this job is running. If nothing is working on it, `trigami job resume` goes on.)")
    return 0


def _pick_model(args, registry: dict, packet, home: Path):
    name = args.model
    if not name and packet is not None and packet.model in registry:
        name = packet.model
    if not name and packet is not None and packet.team:  # the model picked in the app never steps in for a team job
        print(f"error: the job file names no Build model that is set up here ({clean(packet.model) or 'none'}). Say which to use with "
              "--model NAME.", file=sys.stderr)
        return None
    if not name:
        from ..ui.store import GuiConfig
        saved = GuiConfig(home).load().get("model")
        name = saved if isinstance(saved, str) and saved in registry else None
    if not name:
        print("error: --model NAME is required (see `trigami --list-models`)", file=sys.stderr)
        return None
    entry = registry.get(name)
    if entry is None:
        print(f"error: unknown model '{clean(name)}'. Known: {', '.join(registry)}", file=sys.stderr)
    return entry


def _run(args, workspace: Path, confirm, trust_env: bool) -> int:
    from ..audit import AuditLog
    from ..session import TerminalConfirm, effective_settings, open_session
    problem = workspace_problem(workspace)
    if problem:
        print(f"error: refusing to use {problem} as the workspace. Pick a dedicated folder.", file=sys.stderr)
        return 2
    if gitops.find_git() is None:
        print(f"error: {gitops.NO_GIT}", file=sys.stderr)
        return 2
    try:
        reg_path = find_registry_path(args.models)
        registry = load_registry(reg_path)
    except RegistryError as exc:
        print(f"error: {clean(exc)}", file=sys.stderr)
        return 2
    home = config_home()
    packet = None
    if args.cmd == "resume":
        try:
            packet = pk.load(workspace)
        except pk.PacketError as exc:
            print(f"error: {clean(exc)}", file=sys.stderr)
            return 2
        if packet is None:
            print("error: there is no job in this folder to resume.", file=sys.stderr)
            return 2
    entry = _pick_model(args, registry, packet, home)
    if entry is None:
        return 2
    try:
        workplace.no_job(home, workspace)
        workspace.mkdir(parents=True, exist_ok=True)
        settings = effective_settings(workspace, home, private=bool(args.private))
    except ConfigError as exc:
        print(f"error: {clean(exc)}", file=sys.stderr)
        return 2

    def note(text: str) -> None:
        print(clean(text), file=sys.stderr)

    if args.cmd == "resume":
        team = dict(packet.team)
    else:
        team = pk.clean_team({"plan": args.plan_with, "check": args.check_with, "extra": args.extra})
        why = team_mod.extra_clash(team)
        if why:
            print(f"error: {why}.", file=sys.stderr)
            return 2
    if team:  # build 127: a team works on the person's own hardware only; a turn's model is checked again when it is its turn
        given = [entry.name] + ([n for n in team.values() if n] if args.cmd == "start" else [])
        for name in given:
            why = team_mod.not_for_a_team(home, registry, name)
            if why:
                print(f"error: {clean(name)} cannot be in a team: {why}.", file=sys.stderr)
                return 2

    from ..cli import _log
    runlock = RunLock(home)

    def open_run(model: str | None = None, only: frozenset[str] | None = None):
        workplace.no_job(home, workspace)  # again: the project can be moved to a machine while the job runs
        asking = TerminalConfirm(confirm)
        session = open_session(entry=registry[model] if model else entry, registry=registry, reg_path=reg_path, workspace=workspace,
                               home=home, settings=settings, confirm=asking, trust_env=trust_env, max_output=args.max_output,
                               reasoning=None, only=only, fallback=only is None,  # a team's read-only turns stay on their own model
                               recall=False)  # build 64: a job's answers may go to a cloud model, so no `recall`
        asking.provider = session.provider
        return session
    open_fn = with_run_lock(open_run, runlock, "the Trigami command line (job)")
    runner = SessionRunner(open_fn, trust_env=trust_env, compact_at=entry.compact_at or 80,
                           on_event=None if args.quiet else _log)
    if team and args.planner not in (None, "local"):
        note("A team job plans with its Build model, so --planner is not used.")
    planner = build_planner(registry, entry, home, private=bool(settings.private_mode), cloud_allowed=True,
                            trust_env=trust_env, note=note, override="local" if team else args.planner)
    last = {"state": ""}

    def on_event(kind: str, data: dict) -> None:
        if kind == "note":
            note(data.get("message", ""))
        elif kind == "job" and data.get("state") != last["state"]:
            last["state"] = data.get("state")
            note(f"[job] {data.get('state')}")

    audit = AuditLog(audit_log_path(home), {"via": "cli", "workspace": str(workspace)})
    hook = None
    if settings.job_checkins and _is_tty(sys.stdin):  # no terminal, no pause: a piped or scheduled job runs through
        hook = lambda i, digest, diff_stat: ask_checkin(loop, i, digest, diff_stat)
    loop = JobLoop(workspace, runner.run_once, planner, on_event, audit, hook, run_test=runner.run_test, cancel_run=runner.cancel)
    runner.bind(loop)
    if team:
        from ..ui.store import GuiConfig as _Saved
        loop.team = team_mod.Team(registry, home, workspace, runner.judge, trust_env=trust_env,
                                  picked=lambda: _Saved(home).load().get("model"),
                                  record={"project": workspace.name, "caller": "you"})
    if hasattr(planner, "set_usage"):  # build 81: planning calls go to the usage ledger (the CLI names a project by its folder)
        from ..usage import lookup_project_id
        planner.set_usage(home, workspace.name, caller="you", project_id=lookup_project_id(home, workspace))
    loop.grow_mode = saved_grow_mode(home)
    from .. import stack as stack_mod
    from ..ui.store import GuiConfig
    loop.stack_hook = stack_mod.job_hook(workspace, ask=confirm, worker=not _is_tty(sys.stdin), emit=note, audit=audit,
                                         register=stack_mod.default_register(home, audit),
                                         install_scope=lambda: GuiConfig(home).advanced().get("install_scope", "user"))
    result: dict = {}

    def work() -> None:
        try:
            if args.cmd == "start":
                result["packet"] = loop.start(args.goal, entry.name, team=team)
            else:
                result["packet"] = loop.resume(args.model or "")
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {clean(exc)}"

    thread = threading.Thread(target=work, name="trigami-job", daemon=True)
    thread.start()
    interrupted = False
    while thread.is_alive():
        try:
            thread.join(0.5)
        except KeyboardInterrupt:
            if not interrupted:
                interrupted = True
                note("Stopping: the active run is being canceled...")
                loop.cancel()
    if "error" in result:
        print(f"error: {result['error']}", file=sys.stderr)
        return 1
    final = result["packet"]
    print("\n".join(status_lines(_snapshot(final, growth.is_unmetered(entry)))))
    return 0 if final.state == "done" else 1
