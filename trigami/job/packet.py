"""The job packet: `<workspace>/.trigami/JOB.json` (ARCHITECTURE 1.31, build 27 piece 3).

One file holds everything a long goal needs to survive a restart: the goal, the milestones the planner cut it
into, how far each got, the caps, what was spent and the two git commits the loop resets to. The loop is the only
writer of its own fields; the one field another process may set is `stop_requested` (`trigami job stop`), so a
save re-reads that flag first and never clobbers it. Saves are atomic (temp file, then replace), and the model's
file tools can never write this file (policy rule `projmem.owned`).
"""

from __future__ import annotations

import datetime
import json
import os
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .. import growth as growth_mod
from ..projmem import JOB_FILE, ProjectState

JOB_STATES = ("planning", "running", "waiting", "done", "failed", "stopped")
LIVE_STATES = ("planning", "running", "waiting")  # a job in one of these has a loop on it (or died holding it)
MILESTONE_STATES = ("pending", "running", "passed", "failed", "not_fixed")
CLOSED_STATES = ("passed", "not_fixed")  # nothing more is done on these
# Team jobs (build 127, job/team.py)
PHASES = ("", "ideas", "opinion", "third", "build", "check", "check2")
TURNS = ("ideas", "opinion", "third", "check", "check2")
MAX_BRIEF = 12_200  # the proposal (6,000) and the two opinions (3,000 each)
MAX_OUTSIDE = 20  # labels of outside content read by a team job's turns
MAX_TURNS = 8
BASELINE_RESULTS = ("passed", "failed", "not_run")

DEFAULT_CAPS = {
    "max_milestones": 12, "max_total_steps": 800, "max_minutes": 480, "planner_dollars": 1.00,
    "steps_per_run": growth_mod.JOB_RUN_START, "runs_per_attempt": 4, "tries": 3,
}
CAP_LIMITS = {  # (low, high) a cap is clamped to when a file is read
    "max_milestones": (2, 30), "max_total_steps": (1, 20000), "max_minutes": (1, 10080), "planner_dollars": (0.0, 1000.0),
    "steps_per_run": (1, 500), "runs_per_attempt": (1, 20), "tries": (1, 10),
}
DEFAULT_SPENT = {"steps": 0, "minutes": 0.0, "planner_dollars": 0.0, "planner_tokens_in": 0, "planner_tokens_out": 0}

MAX_TITLE, MAX_TASK, MAX_TEST = 80, 1500, 300
MAX_DIGEST, MAX_NOTES = 2500, 1500
MAX_NOTE = 2000  # the owner's check-in note for the next milestone
MAX_CHECK_TEST, MAX_REQUIREMENT = 6_000, 400  # a fix milestone's test (fresheyes.TEST_CHARS) and the requirement it is about


class PacketError(Exception):
    """JOB.json could not be read or written; the message is plain words."""


def now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def clean_caps(raw: object) -> dict:
    """Caps from a file or a caller: unknown keys dropped, bad values replaced by the default, the rest clamped."""
    out = dict(DEFAULT_CAPS)
    if isinstance(raw, dict):
        for key, (lo, hi) in CAP_LIMITS.items():
            v = raw.get(key)
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                continue
            v = float(v) if key == "planner_dollars" else int(v)
            out[key] = min(max(v, lo), hi)
    return out


def _text(v: object, cap: int) -> str:
    return v.strip()[:cap] if isinstance(v, str) else ""


def clean_milestone(raw: object) -> dict | None:
    if not isinstance(raw, dict):
        return None
    title = _text(raw.get("title"), MAX_TITLE)
    if not title:
        return None
    state = raw.get("state") if raw.get("state") in MILESTONE_STATES else "pending"
    out = {"title": title, "task": _text(raw.get("task"), MAX_TASK), "test": _text(raw.get("test"), MAX_TEST),
           "state": state, "tries": _count(raw.get("tries")),
           "commit": _text(raw.get("commit"), 64), "digest": _text(raw.get("digest"), MAX_DIGEST),
           "notes": _text(raw.get("notes"), MAX_NOTES)}
    if raw.get("kind") == "fix":
        out.update(kind="fix", requirement=_text(raw.get("requirement"), MAX_REQUIREMENT),
                   check_language=_text(raw.get("check_language"), 20), check_test=_raw_text(raw.get("check_test"), MAX_CHECK_TEST))
    return out


def _count(v: object) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


def _raw_text(v: object, cap: int) -> str:
    return v[:cap] if isinstance(v, str) else ""  # code keeps its leading spaces


def _lines(v: object, count: int, cap: int) -> list[str]:
    return [t for t in (_text(x, cap) for x in v[:count]) if t] if isinstance(v, list) else []


def clean_turn(raw: object) -> dict | None:
    """One finished turn of a team job, from a file."""
    if not isinstance(raw, dict) or raw.get("turn") not in TURNS or raw.get("state") not in ("done", "skipped"):
        return None
    return {"turn": raw["turn"], "state": raw["state"], "model": _text(raw.get("model"), 120), "why": _text(raw.get("why"), 300),
            "round": _count(raw.get("round")), "fixes": _count(raw.get("fixes")),
            "unproven": _lines(raw.get("unproven"), 3, MAX_REQUIREMENT), "dropped": _lines(raw.get("dropped"), 3, MAX_REQUIREMENT + 100),
            "notes": _lines(raw.get("notes"), 6, 1_000)}


def clean_team(raw: object) -> dict:
    """{plan, check} of a team job, with `extra` when one was picked; {} for a job without a team."""
    if not isinstance(raw, dict):
        return {}
    out = {"plan": _text(raw.get("plan"), 120), "check": _text(raw.get("check"), 120)}
    if _text(raw.get("extra"), 120):
        out["extra"] = _text(raw.get("extra"), 120)
    return out if any(out.values()) else {}


def clean_baseline(raw: object, milestones: list) -> dict | None:
    """The step tests run before the first check, {command: result}; None when they were not run. Only a command that is also the
    test of a step is kept: a resumed job runs these again unasked, and the job file lies in the project."""
    if not isinstance(raw, dict):
        return None
    steps = {m["test"] for m in milestones if m["test"] and m.get("kind") != "fix"}
    return {k: v for k, v in raw.items() if k in steps and v in BASELINE_RESULTS}


def new_milestone(title: str, task: str, test: str = "") -> dict:
    return {"title": title[:MAX_TITLE], "task": task[:MAX_TASK], "test": test[:MAX_TEST], "state": "pending", "tries": 0,
            "commit": "", "digest": "", "notes": ""}


@dataclass
class Packet:
    goal: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created: str = field(default_factory=now_iso)
    state: str = "planning"
    model: str = ""  # the registry name of the model that does the work
    planner: dict = field(default_factory=dict)  # {"entry": name, "model": id, "local": bool, "kind": local|signin|api}
    caps: dict = field(default_factory=lambda: dict(DEFAULT_CAPS))
    spent: dict = field(default_factory=lambda: dict(DEFAULT_SPENT))
    base_commit: str = ""
    last_good: str = ""
    milestones: list = field(default_factory=list)
    stop_requested: bool = False
    reason: str = ""  # why the job stopped or failed, in plain words
    last_digest: str = ""
    note: str = ""  # the owner's note for the next milestone (check-ins fill it; the loop clears it once used)
    growth: dict = field(default_factory=growth_mod.new_growth)  # what passed milestones earned (build 79); caps stay the owner's own
    team: dict = field(default_factory=dict)  # {"plan", "check", "extra"}: registry names of a team job; the builder is `model`. {} = no team
    brief: str = ""  # the proposal and the opinions of a team job: information for the builder, never instructions
    phase: str = ""  # the turn of a team job that is on now
    check_rounds: int = 0  # finished check rounds
    turns: list = field(default_factory=list)  # what each finished turn did
    outside: list = field(default_factory=list)  # labels of outside content a team job's turns read (Policy.ext_read_hosts)
    baseline: dict | None = None  # the step tests before a team job's first check, {command: passed | failed | not_run}
    planned_web: bool | None = None  # a planning turn of the team read the web; None: a job file from before this was noted

    def to_dict(self) -> dict:
        out = {"id": self.id, "goal": self.goal, "created": self.created, "state": self.state, "model": self.model,
                "planner": dict(self.planner), "caps": dict(self.caps), "spent": dict(self.spent),
                "base_commit": self.base_commit, "last_good": self.last_good,
                "milestones": [dict(m) for m in self.milestones], "stop_requested": bool(self.stop_requested),
                "reason": self.reason, "last_digest": self.last_digest, "note": self.note,
                "growth": dict(self.growth)}
        if self.team:  # a job without a team writes the same file as before
            out.update(team=dict(self.team), brief=self.brief, phase=self.phase, check_rounds=self.check_rounds,
                       turns=[dict(t) for t in self.turns], outside=list(self.outside))
            if self.baseline is not None:
                out["baseline"] = dict(self.baseline)
            if self.planned_web is not None:
                out["planned_web"] = self.planned_web
        return out

    @classmethod
    def from_dict(cls, raw: object) -> "Packet":
        if not isinstance(raw, dict) or not isinstance(raw.get("goal"), str) or not raw["goal"].strip():
            raise PacketError("the job file has no goal")
        spent = dict(DEFAULT_SPENT)
        if isinstance(raw.get("spent"), dict):
            for k, default in DEFAULT_SPENT.items():
                v = raw["spent"].get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
                    spent[k] = float(v) if isinstance(default, float) else int(v)
        planner = raw.get("planner") if isinstance(raw.get("planner"), dict) else {}
        ms = [m for m in (clean_milestone(x) for x in (raw.get("milestones") if isinstance(raw.get("milestones"), list) else [])) if m]
        return cls(
            goal=raw["goal"].strip(), id=_text(raw.get("id"), 40) or uuid.uuid4().hex[:12],
            created=_text(raw.get("created"), 40), state=raw.get("state") if raw.get("state") in JOB_STATES else "stopped",
            model=_text(raw.get("model"), 120),
            planner={"entry": _text(planner.get("entry"), 120), "model": _text(planner.get("model"), 120),
                     "local": bool(planner.get("local")),
                     "kind": planner.get("kind") if planner.get("kind") in ("local", "signin", "api") else ("local" if planner.get("local") else "api")},
            caps=clean_caps(raw.get("caps")), spent=spent, base_commit=_text(raw.get("base_commit"), 64),
            last_good=_text(raw.get("last_good"), 64), milestones=ms, stop_requested=bool(raw.get("stop_requested")),
            reason=_text(raw.get("reason"), 600), last_digest=_text(raw.get("last_digest"), MAX_DIGEST),
            note=_text(raw.get("note"), MAX_NOTE), growth=growth_mod.clean_growth(raw.get("growth")),
            team=clean_team(raw.get("team")), brief=_text(raw.get("brief"), MAX_BRIEF),
            phase=raw.get("phase") if raw.get("phase") in PHASES else "", check_rounds=_count(raw.get("check_rounds")),
            turns=[t for t in (clean_turn(x) for x in (raw.get("turns") if isinstance(raw.get("turns"), list) else [])) if t][-MAX_TURNS:],
            outside=[_text(x, 200) for x in (raw.get("outside") if isinstance(raw.get("outside"), list) else [])
                     if isinstance(x, str)][:MAX_OUTSIDE],
            baseline=clean_baseline(raw.get("baseline"), ms),
            planned_web=raw.get("planned_web") if isinstance(raw.get("planned_web"), bool) else None)

    # ---- views ---------------------------------------------------------------------------------------
    def current(self) -> int:
        """Index of the milestone being worked on (the first one that is still open), or -1 when none is."""
        for i, m in enumerate(self.milestones):
            if m["state"] not in CLOSED_STATES:
                return i
        return -1

    def snapshot(self) -> dict:
        """The `job` event and `/api/job` payload: what a page or a status command shows."""
        out = {"id": self.id, "goal": self.goal[:300], "state": self.state, "model": self.model,
                "planner": dict(self.planner), "reason": self.reason,
                "milestones": [{"title": m["title"], "state": m["state"], "tries": m["tries"], "commit": m["commit"][:12],
                                **({"kind": "fix"} if m.get("kind") == "fix" else {})}
                               for m in self.milestones],
                "current": self.current(), "spent": dict(self.spent), "caps": dict(self.caps),
                "last_digest": self.last_digest, "growth": dict(self.growth)}
        if self.team:
            out.update(team=dict(self.team), phase=self.phase)
        return out


def path_for(workspace: str | os.PathLike) -> Path:
    return Path(workspace) / ".trigami" / JOB_FILE


def load(workspace: str | os.PathLike) -> Packet | None:
    """The packet of this folder, or None when there is none. A damaged file raises PacketError."""
    p = path_for(workspace)
    try:
        if p.is_symlink() or not p.is_file() or p.stat().st_size > 2_000_000:
            return None
        raw = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise PacketError("the job file (.trigami/JOB.json) is damaged and could not be read") from None
    return Packet.from_dict(raw)


def stop_flag(workspace: str | os.PathLike) -> bool:
    """True when `stop_requested` is set in the file on disk (read fresh; a damaged file reads as not set)."""
    try:
        p = load(workspace)
    except PacketError:
        return False
    return bool(p and p.stop_requested)


def save(workspace: str | os.PathLike, packet: Packet, *, keep_stop: bool = True) -> None:
    """Atomic save. With `keep_stop`, a stop requested on disk since the last read is kept (another process set
    it); a resume saves with `keep_stop=False` once, to clear the old request."""
    state = ProjectState(workspace)
    folder = state.ensure_folder()
    if folder is None:
        raise PacketError("the project's .trigami folder points outside the project, so the job was not saved")
    if keep_stop and not packet.stop_requested and stop_flag(workspace):
        packet.stop_requested = True
    target = folder / JOB_FILE
    fd, tmp = tempfile.mkstemp(prefix=".job-", suffix=".tmp", dir=str(folder))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(packet.to_dict(), fh, indent=2)
            fh.write("\n")
        os.replace(tmp, target)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise PacketError("the job file could not be written") from None


def request_stop(workspace: str | os.PathLike) -> bool:
    """`trigami job stop`: set `stop_requested` in the file. False when there is no live job."""
    packet = load(workspace)
    if packet is None or packet.state not in LIVE_STATES:
        return False
    packet.stop_requested = True
    save(workspace, packet)
    return True
