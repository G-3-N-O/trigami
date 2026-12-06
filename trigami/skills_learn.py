"""Build 65 (1.12.0), worker C: drafting skills, approval by evidence, the curator and the score.
Contract: docs/designs/SKILLS_DESIGN_1.12.0.md section 3; build 66 (1.12.1): docs/designs/SKILL_DRAFT_DESIGN_1.12.1.md section A.

  * Since 1.12.1 the model is no longer offered `skill_propose` and gets no nudge: after a qualifying task Trigami itself runs one short
    separate call (`skills_draft.py`) that drafts a skill. `LearnRun.propose` / `draft` stays: it writes a PENDING draft through
    `SkillStore.save_draft` (every scan, strict address rule, copy check). Nothing here changes a setting, a policy verdict or an
    approval rule: auto-approval goes through `SkillStore.approve`, which refuses code, imported and tainted skills by itself.
  * `LearnRun` hangs off a `WisdomRun` as `run.learn`, counts the run's distinct successful work calls and keeps their ordered record
    (tool and a short `what`: the command line or the file path, never output or file contents).
  * `curate(home, now)` is the daily curator (stale at 14 days without a view, archived at 30; agent-made, verified, unpinned only).
  * `score_run` writes helped/unhelped for the skills a run viewed, after the run was judged.

Never call a SkillStore method while holding Wisdom's own transaction on the same thread (both take `lessons/.lock`).
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from . import skills as S

DAY = 86400.0
STALE_DAYS = 14
ARCHIVE_DAYS = 30
PER_RUN = 1
PER_DAY = 5
MAX_PENDING = 10
MAX_ATTEMPTS = 3  # tries (scan failures) in one run, so a model cannot loop on a refusal
MIN_WORK = 3
MANY_STEPS = 5
MAX_FILES = 5
MAX_RECORD = 20  # steps kept in the ordered record
WHAT_CHARS = 160
MAX_FILE_CHARS = 20_000
FILE_DIRS = ("scripts", "references", "templates")
ALLOWED_ORIGINS = ("ui", "tui")  # an allowlist: unknown, bench, mcp, job, bot, schedule and headless runs never draft skills
NON_WORK = frozenset({"plan", "decide", "remember", "forget", "save_lesson", "skill_view", "skill_propose", "recall", "remember_picture",
                      "look", "ask_for_help", "ask_advisor"})  # tools whose arguments or results are Memory text or the model's own words
_ARG_TOOLS = frozenset({"shell", "read_file", "write_file", "fetch_url", "web_search", "view_page", "browse"})  # only these record an argument

_MAIN_ARG = ("command", "path", "url", "query", "name", "pattern", "question", "text", "host")


class LearnRun:
    """Skill drafting inside one run."""

    def __init__(self, run, store: S.SkillStore) -> None:
        self.run = run
        self.store = store
        self.steps: set[str] = set()  # distinct successful work calls: tool + arguments
        self.record: list[dict] = []  # the same steps in order of first success: {"tool", "what"} (at most MAX_RECORD)
        self.tools: set[str] = set()  # distinct tools among the steps
        self.proposed = 0
        self.attempts = 0
        self.status = ""  # how the run ended (the agent sets it when the run is over): the draft pass needs "done"
        self.pass_off = False  # the user's tool switch for skill_propose: it switches the draft pass off
        self.memory: list[str] = []  # text taken from Memory in this run (memory block, pinned facts, recall, picture descriptions)

    # ---- what happened -----------------------------------------------------------------------------------------------------
    def note(self, tool: str, args: object, ok: bool, text: str = "") -> None:
        if tool in ("recall", "remember_picture", "look"):
            self.add_memory(text)
        if not ok or tool in NON_WORK:
            return
        try:
            key = tool + "\0" + json.dumps(args, sort_keys=True, default=str)[:600]
        except Exception:
            key = tool + "\0" + str(args)[:600]
        if key in self.steps:
            return
        self.steps.add(key)
        self.tools.add(tool)
        if len(self.record) < MAX_RECORD:
            self.record.append({"tool": tool, "what": _what(tool, args)})

    def add_memory(self, text: object) -> None:
        t = str(text or "")
        if t.strip():
            self.memory.append(t[:50_000])
            del self.memory[:-20]

    def copies(self, parts: list[str]) -> bool:
        from . import wisdom
        seen = [*self.run.untrusted, *self.run.recent_large, *self.memory]
        return any(p and wisdom.copies_untrusted(p, seen) for p in parts)

    def gate(self) -> str:
        """"" when a skill may be proposed now, else the reason (short, for the model)."""
        n = len(self.steps)
        run = self.run
        if n < MIN_WORK and not (n >= 2 and (run.fixed is not None or run.corrected)):
            return (f"only {n} distinct steps worked so far; a skill needs a task of at least {MIN_WORK} steps that worked "
                    "(2 when an error was fixed or the user corrected the approach)")
        return ""

    # ---- the tool ----------------------------------------------------------------------------------------------------------
    def counts(self) -> tuple[int, int]:
        """(drafts by the model in the last 24 hours, pending skills in total)."""
        with self.store._read() as c:
            day = c.execute("SELECT COUNT(*) FROM skills WHERE source='agent' AND created>=?", (time.time() - DAY,)).fetchone()[0]
            pend = c.execute("SELECT COUNT(*) FROM skills WHERE status='pending'").fetchone()[0]
        return int(day), int(pend)

    def propose(self, args: object) -> str:
        """The old in-run tool's path (kept for the tests and for any caller that wants the auto-approval): `draft` plus the
        "Let Trigami approve its own lessons" setting."""
        return self.draft(args, auto=True)

    def draft(self, args: object, auto: bool = False) -> str:
        """Check and save one draft, always pending unless `auto` and the approval rules say otherwise (the draft pass never asks
        for that). Returns the words the old tool returned: "Saved as skill ..." or "error: ..."."""
        run = self.run
        if run.private:
            return "error: Private mode is on, so nothing is written to Wisdom."
        if not run.active:
            return "error: Wisdom is switched off."
        if getattr(run, "origin", "") not in ALLOWED_ORIGINS:
            return "error: skills are drafted only in a task the user typed."
        if not isinstance(args, dict):
            return "error: give name, description and body."
        if self.proposed >= PER_RUN:
            return f"error: {PER_RUN} skill was already proposed in this run; no more."
        if self.attempts >= MAX_ATTEMPTS:
            return "error: too many tries in this run; no more."
        why = self.gate()
        if why:
            return f"error: not saved: {why}."
        name, desc, body, tags = args.get("name"), args.get("description"), args.get("body"), args.get("tags")
        if not all(isinstance(x, str) for x in (name, desc, body)):
            return "error: give name, description and body as text."
        if tags is not None and not isinstance(tags, str):
            return "error: tags must be text."
        files, why = _clean_files(args.get("files"))
        if why:
            return f"error: not saved: {why}."
        try:
            day, pend = self.counts()
        except Exception:
            return "error: skills are not available right now."
        if day >= PER_DAY:
            return f"error: {PER_DAY} skills were already drafted in the last day; no more for now."
        if pend >= MAX_PENDING:
            return f"error: {MAX_PENDING} skills already wait for the user's OK; no more until some are approved or retired."
        self.attempts += 1  # counted before the copy check, so refused copies use up the tries too
        if self.copies([name, desc, body, *(files or {}).values()]):
            return ("error: not saved: it repeats text from a web page, a file, another machine or Memory. Write the steps in your "
                    "own words, without copying.")
        name = name.strip().lower()
        ok, why = self.store.save_draft(name, " ".join(desc.split()), body, tags or "", files, tainted=bool(run.tainted),
                                        model=run.model, engine=run.engine)
        if not ok:
            return f"error: not saved: {why}."
        self.proposed += 1
        if auto and self._auto_approve(name):
            return f"Saved as skill '{name}' and in use from now on."
        return f"Saved as skill '{name}'. It waits for the user's OK on the Wisdom screen and is not used until then."

    def _auto_approve(self, name: str) -> bool:
        """The "Let Trigami approve its own lessons" setting. The store refuses code, imported, non-agent and tainted-under-safe by
        itself; the run's own rules (clean origin, evidence) are checked here."""
        try:
            mode = self.store.auto_mode()
            if mode == "all":
                if self.run.tainted:
                    return False  # a run that read outside text never approves its own draft
                return self.store.approve(name, how="auto-all")[0]
            if mode == "safe":
                run = self.run
                if run.tainted or getattr(run, "origin", "") not in ("ui", "tui") or not run.evidence():
                    return False
                return self.store.approve(name, how="auto-safe", evidence=True)[0]
        except Exception:
            pass
        return False


def _clean_files(files: object) -> tuple[dict | None, str]:
    if files is None or files == {}:
        return None, ""
    if not isinstance(files, dict):
        return None, "files must be an object of path -> text"
    if len(files) > MAX_FILES:
        return None, f"at most {MAX_FILES} extra files"
    out: dict[str, str] = {}
    for rel, text in files.items():
        if not isinstance(rel, str) or not isinstance(text, str):
            return None, "files must map a path to text"
        r = rel.strip().replace("\\", "/")
        if r.split("/")[0] not in FILE_DIRS or "/" not in r:
            return None, f"files go under {', '.join(d + '/' for d in FILE_DIRS)}"
        if len(text) > MAX_FILE_CHARS:
            return None, f"{rel} is longer than {MAX_FILE_CHARS} characters"
        out[r] = text
    return out, ""


# ---- wiring ------------------------------------------------------------------------------------------------------------------
def make_spec(learn: LearnRun):
    """The old `skill_propose` tool. Not offered to the model since 1.12.1 (the draft pass replaced it); kept for callers and tests."""
    from .tools import ToolSpec, _obj
    return ToolSpec(
        "skill_propose",
        "After a multi-step task that worked, save its procedure as a skill for next time. Own words; no web addresses or secrets. "
        "It waits for the user's OK.",
        _obj({"name": {"type": "string", "description": "lowercase words with dashes"},
              "description": {"type": "string", "description": "one line: when to use it"},
              "body": {"type": "string", "description": "When to use, Steps, Pitfalls, How to check"},
              "tags": {"type": "string", "description": "optional search words"},
              "files": {"type": "object", "description": "optional {scripts|references|templates/<file>: text}, at most 5"}},
             ["name", "description", "body"]),
        learn.propose)


def _what(tool: str, args: object) -> str:
    """The short words of a step: the shell command line, the file path, or the tool's main argument. Never contents or output."""
    from .wisdom_learn import _plain
    val: object = ""
    if tool not in _ARG_TOOLS:
        return _plain(tool, WHAT_CHARS)  # an unknown tool (an MCP tool, a new one): its name only, never a guess at its arguments
    if isinstance(args, dict):
        for k in _MAIN_ARG:
            if isinstance(args.get(k), str) and args[k].strip():
                val = args[k]
                break
        else:
            val = next((v for v in args.values() if isinstance(v, str) and v.strip() and len(v) <= 300), "")
    elif isinstance(args, str):
        val = args
    return _plain(val, WHAT_CHARS)


def attach(session, run, origin: str = "") -> LearnRun | None:
    """Since 1.12.1 `skill_propose` is NOT offered: this only creates the step recorder, for every ui or tui run with Wisdom on and
    not Private (a tiny window too: the draft pass refuses it later). Anything else gets no recorder. The user's tool switch for
    `skill_propose` is kept as `learn.pass_off`, which switches the draft pass off."""
    session.toolbox.specs.pop("skill_propose", None)
    run.learn = None
    try:
        if (not run.w.enabled or run.private or origin not in ALLOWED_ORIGINS or not getattr(session, "skills_ok", True)):
            return None
        learn = LearnRun(run, S.SkillStore(session.home))
        learn.pass_off = "skill_propose" in (getattr(session, "tools_off", ()) or ())
        run.learn = learn
        return learn
    except Exception:
        run.learn = None
        return None


# ---- score -------------------------------------------------------------------------------------------------------------------
def score_run(run, first_try: bool | None) -> int:
    """After a run was judged: every skill the run viewed gets helped (first try) or unhelped (a step failed). Not judged (canceled)
    or Private: nothing. Returns how many skills were touched. Called outside Wisdom's transaction."""
    sk = getattr(run, "skills", None)
    if first_try is None or sk is None or run.private or not sk.viewed:
        return 0
    touched = 0
    try:
        with sk.store._txn() as c:
            for name in sorted(sk.viewed):
                row = c.execute("SELECT helped, unhelped, source FROM skills WHERE name=?", (name,)).fetchone()
                if not row:
                    continue
                h, u = int(row["helped"]) + (1 if first_try else 0), int(row["unhelped"]) + (0 if first_try else 1)
                score = h - 1.5 * u + (3 if row["source"] == "user" else 0)
                c.execute("UPDATE skills SET helped=?, unhelped=?, score=? WHERE name=?", (h, u, score, name))
                touched += 1
    except Exception:
        return touched
    if not getattr(sk, "step_calls", 0):  # build 69: no step hook ever answered, so the run's own result stands in for "the next step worked"
        for name in sorted(sk.viewed):
            try:
                sk.store.set_next_ok(getattr(run, "run_id", ""), bool(first_try), skill=name)
            except Exception:
                break
    return touched


# ---- curator -----------------------------------------------------------------------------------------------------------------
def curate(home: Path | str, now: float | None = None) -> dict:
    """Agent-made, verified, unpinned skills only: 14 days without a view -> a `stale` change row (still offered); 30 days -> archived
    (folder to .archive, change row). Never deletes. User and imported skills are never touched. Returns {"stale", "archived"}."""
    now = time.time() if now is None else float(now)
    res = {"stale": 0, "archived": 0}
    try:
        store = S.SkillStore(home)
        rows = [r for r in store.list(status="verified") if r.get("source") == "agent" and not r.get("pinned")]
    except Exception:
        return res
    for r in rows:
        try:
            ref = max(float(r.get("last_used") or 0), float(r.get("created") or 0), float(r.get("updated") or 0))
            idle = now - ref
            if idle >= ARCHIVE_DAYS * DAY:
                if store.archive(r["name"], f"not opened for {int(idle // DAY)} days")[0]:
                    res["archived"] += 1
            elif idle >= STALE_DAYS * DAY:
                with store._txn() as c:
                    seen = c.execute("SELECT 1 FROM skill_changes WHERE kind='stale' AND name=? AND at>?", (r["name"], ref)).fetchone()
                    if not seen:
                        store._change(c, "stale", r["name"], "verified", "verified (stale)", f"not opened for {int(idle // DAY)} days")
                        res["stale"] += 1
        except Exception:
            continue
    return res
