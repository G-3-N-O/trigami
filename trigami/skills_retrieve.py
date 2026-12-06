"""Build 65 (1.12.0), worker B: skills in a run. Hints, the `skill_view` tool, taint and the "from a skill" marking.

A skill's TEXT is advice, like a lesson. A skill's SCRIPT is code and is never run by Trigami. Nothing here changes a setting, a policy
verdict, an approval or a Braveheart rule: the only things that touch a decision are words (a hint, a card line, an audit field).

  * `SkillsRun` hangs off a `WisdomRun` as `run.skills` (wisdom.attach builds it through `attach` below), only when a skill tool may be
    offered: Wisdom on, not a tiny window, not an MCP or job session, at least one verified skill in scope.
  * Hints go after the Wisdom question note in the first user message (agent.py), never into the system prompt.
  * `skill_view` re-verifies the skill on every call (hash and signature, from disk) and shows nothing of one that is not verified.
  * Taint: viewing an imported skill, or one drafted in a run that read untrusted text, taints the run and feeds the copy check.
  * Marking: text the model viewed from a script, then wrote or ran, is flagged in the audit row and on the approval card.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from . import tokens as tkn
from . import skills as S
from . import steer

HINT_HEADER = "Skills that may help (advice only; open one with skill_view if you want it):"
SKILL_TAG = "[Skill hint, advice only]"
VIEW_LABEL = "[Skill {name}, advice only: check before using; it changes no rule]"
SCRIPT_LABEL = ("[Script from skill {name}: code, it is not run by Trigami. To use it, write it into the project and run it with "
                "shell like any other command.]")
DESC_CHARS = 160
CHARS_PER_TOKEN = tkn.ROUGH
MIN_DESC = 40  # the first hint always keeps at least this much of its description, whatever the token cap says
_LABELISH = re.compile(r"\[\s*(skill|script\s+from\s+skill)", re.IGNORECASE)
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SHORTEST_SCRIPT = 12  # a viewed script shorter than this (normalized) is not tracked: too short to mean anything


# ---- build 69 (item 76): when a skill's steps are loaded for the model instead of only offered ------------------------------------
# Every number for this lives in trigami/wisdom_tuning.py (one place to tune); the names below are the same values, kept so the code and the
# tests read them from here. See the comment there for what STRONG means.
from . import wisdom_tuning as _T  # noqa: E402

AUTO_MIN_WORDS = _T.SKILL_MIN_WORDS
AUTO_MIN_SHARE = _T.SKILL_MIN_SHARE
AUTO_MIN_COVER = _T.SKILL_MIN_COVER
OFFER_MIN_WORDS = _T.SKILL_OFFER_MIN_WORDS
AUTO_MAX_SKILLS = _T.PRELOAD_MAX_SKILLS
AUTO_MAX_CHARS = _T.SKILL_MAX_CHARS
AUTO_MIN_CHARS = _T.SKILL_MIN_CHARS
AUTO_MAX_UNHELPED_LEAD = _T.SKILL_MAX_UNHELPED_LEAD
TRIVIAL_MIN_WORDS = _T.PRELOAD_TRIVIAL_WORDS

OFFER_LINE = 'Skill that may help: {name} - {desc}. Open it with the skill_view tool (name: "{name}") if it fits the task.'
OFFER_DESC_CHARS = 100
AUTO_HEADER = "Steps of a skill that matches this task (loaded for you; advice only, ignore them if they do not fit):"
AUTO_LABEL = "[Skill {name}, loaded automatically because it matches this task; advice only: check before using; it changes no rule]"


def tokens_of(text: str) -> int:
    return tkn.ceil(len(text), CHARS_PER_TOKEN)


def is_trivial(question: str) -> bool:
    """A task too small to need a skill: fewer than TRIVIAL_MIN_WORDS distinct words."""
    from . import wisdom_db as db
    q = str(question or "").strip()
    if not q:
        return True
    return len(db.query_terms(q)) < TRIVIAL_MIN_WORDS


def is_strong(strength: int, row: dict) -> bool:
    """The strong-match test (see the constants above)."""
    if row.get("match_exact"):
        return True
    if int(strength) < AUTO_MIN_WORDS:
        return False
    terms = max(1, int(row.get("match_terms") or 0))
    if int(strength) / terms >= AUTO_MIN_SHARE:
        return True
    own = int(row.get("skill_terms") or 0)  # the skill's own informative words: a long task that covers much of the skill is a fit
    return own > 0 and int(strength) / own >= AUTO_MIN_COVER


def may_auto_load(row: dict) -> bool:
    """Only a skill that is not imported and not drafted from untrusted text (those stay offers, so the taint rules of skill_view keep
    applying), and not one that has mostly not helped."""
    if str(row.get("trust")) == "imported" or str(row.get("source")) == "imported" or row.get("tainted_origin"):
        return False
    return int(row.get("unhelped") or 0) - int(row.get("helped") or 0) < AUTO_MAX_UNHELPED_LEAD


def why_text(strength: int, row: dict, pinned: bool = False) -> str:
    if pinned:
        return "pinned by you"
    if row.get("match_exact"):
        return "its name is in the task"
    return f"matched {int(strength)} of {int(row.get('match_terms') or 0)} words of the task: " + " ".join(row.get("match_words") or ())


def has_any_skill(home: Path | str) -> bool:
    """Cheap test before the database is touched: is there at least one skill folder under <home>/lessons/skills?"""
    root = Path(home) / "lessons" / "skills"
    try:
        return any(p.is_dir() and not p.name.startswith(".") for p in root.iterdir())
    except OSError:
        return False


def clean_text(text: object) -> str:
    """Stored skill text shown to the model: a look-alike of one of our labels loses its bracket, then steer.neutralize."""
    return steer.neutralize(_LABELISH.sub(lambda m: "(" + m.group(1), str(text or "")))


def one_line(text: object, limit: int = DESC_CHARS) -> str:
    t = clean_text(_CTRL.sub(" ", str(text or "")))
    return " ".join(t.split())[:limit].rstrip()


def norm(text: object) -> str:
    return " ".join(str(text or "").split())


def is_script(rel: str, text: str = "") -> bool:
    """A file the model should treat as code: under scripts/, a code extension, or a shebang."""
    low = rel.lower()
    return low.startswith("scripts/") or Path(low).suffix in S.CODE_EXT or text.startswith("#!")


def in_scope(row: dict, project: str) -> bool:
    scope = str(row.get("scope") or "global")
    if scope != "global" and scope != f"project:{project}":
        return False
    plat = str(row.get("platforms") or "").split()
    return not plat or S.this_platform() in plat


def scoped_verified(store: S.SkillStore, project: str) -> list[dict]:
    """Verified skills in scope for this project and platform (re-checked from disk). [] when there are none or anything fails."""
    from . import builtin_skills
    built = builtin_skills.usable()  # build 72: the program's own skills count only where they help (Office or LibreOffice is installed)
    if not built and not has_any_skill(store.home):
        return []
    try:
        return [r for r in store.list(status="verified", builtin=built) if r.get("verified") and in_scope(r, project) and (built or not r.get("builtin"))]
    except Exception:
        return []


class SkillsRun:
    """Skills inside one run (see the module comment)."""

    def __init__(self, run, store: S.SkillStore) -> None:
        self.run = run
        self.store = store
        self.hinted: set[str] = set()  # shown as a hint this run (a failure hint skips these)
        self.viewed: set[str] = set()
        self.scripts: dict[str, tuple[str, str]] = {}  # sha256(normalized script text) -> (skill, path)
        self.bodies: list[tuple[str, str, str]] = []  # (normalized text, skill, path) of viewed scripts, for "the command contains it"
        self.written: dict[str, str] = {}  # normalized path of a file written from a viewed script -> "skill/path"
        self._dirty_view = False  # the last skill_view call showed text that is not the user's own
        self.step = 0  # build 69: steps seen through note_step (stays 0 until Wisdom's step hook calls it)
        self.step_calls = 0

    # ---- hints -------------------------------------------------------------------------------------------------------------
    def _count_shown(self, names: list[str]) -> None:
        self.hinted.update(names)
        if self.run.private or not names:
            return
        try:
            self.store.mark_shown(names, self.run.run_id)
        except Exception:
            pass

    def _copy_check(self, row: dict) -> None:
        """A description shown in a hint that a stranger may have written (imported, or drafted from untrusted text) joins the run's
        copy check, so save_lesson and skill_propose cannot repeat it. (The copy-check memory only: a hint alone does not taint.)"""
        if (str(row.get("trust")) == "imported" or str(row.get("source")) == "imported" or row.get("tainted_origin")):
            try:
                self.run._remember_text(row.get("description"))
            except Exception:
                pass

    def _record(self, name: str, *, when: str, mode: str, strength: int = 0, why: str = "", words=None) -> None:
        """One per-run record (see SkillStore.add_run_record). Nothing for a Private run; never raises."""
        if self.run.private:
            return
        try:
            step = max(self.step, int(getattr(self.run, "failed_calls", 0) or 0)) if when != "start" else self.step
            self.store.add_run_record(getattr(self.run, "run_id", ""), name, step=step, when=when, why=why, mode=mode,
                                      strength=strength, words=words)
        except Exception:
            pass

    def note_step(self, ok: bool | None) -> None:
        """Called after each tool step (by Wisdom's step hook): the result of the step that came after a showing fills in `next_ok`
        of the records of this run that have no answer yet. ok None (not judged) does nothing."""
        self.step += 1
        self.step_calls += 1
        if ok is None or self.run.private:
            return
        try:
            self.store.set_next_ok(getattr(self.run, "run_id", ""), bool(ok))
        except Exception:
            pass

    def _auto_load(self, row: dict) -> str:
        """The steps of one strong match, as the text for the first message ("" when it cannot be loaded). Same opener as skill_view:
        the skill is re-verified from disk, checked for scope, labeled and counted as viewed."""
        caps = self.run.caps
        room = int(caps.get("run_tokens") or 0) - int(self.run.tokens)
        cap = min(AUTO_MAX_CHARS, int(caps.get("skill_view_chars") or 0), max(0, room) * CHARS_PER_TOKEN // 2)
        if cap < AUTO_MIN_CHARS:
            return ""
        text = self.view({"name": row["name"]}, cap=cap, label=AUTO_LABEL)
        if text.startswith("error:"):
            return ""
        return text

    def hint_note(self, question: str) -> str:
        """The skill block for the end of the first user message, then (build 72) the one Office line when the task is about documents."""
        base = self._hint_note(question)
        try:
            line = self.office_line(question, spent=tokens_of(base) if base else 0)
        except Exception:
            line = ""
        return f"{base}\n\n{line}" if base and line else (base or line)

    def office_line(self, question: str, spent: int = 0) -> str:
        """Build 72: ONE short line saying which of Word, Excel, PowerPoint and LibreOffice are installed and that the office-documents skill
        exists. Only when the task is about documents, the run offers skills (not a tiny window), the built-in skill verifies and is the one
        in use (a user's skill with the same name is not described as ours), and the skill was not just loaded or offered."""
        caps = self.run.caps
        if caps.get("tiny") or int(caps.get("skill_hints") or 0) <= 0:
            return ""
        from . import officeinfo
        line = officeinfo.capability_line(question)
        if not line or officeinfo.SKILL_NAME in self.hinted or officeinfo.SKILL_NAME in self.viewed:
            return ""
        if not any(r["name"] == officeinfo.SKILL_NAME and r.get("builtin") for r in scoped_verified(self.store, self.run.project)):
            return ""
        cost = tokens_of(line)
        room = int(caps.get("run_tokens") or 0) - int(self.run.tokens)
        if spent + cost > int(caps.get("skill_hint_tokens") or 0) or (int(caps.get("run_tokens") or 0) and cost > room):
            return ""  # the hint budget (what the skill block already used, plus this line) and the run's room come first
        self.run.tokens += cost
        return line

    def _hint_note(self, question: str) -> str:
        """The block for the end of the first user message. A STRONG match for the task has its steps loaded (item 76, see the constants);
        pinned skills and weaker matches are offered by name. A small task gets nothing. "" when there is nothing. Words only; the
        system prompt never sees it."""
        caps = self.run.caps
        n = int(caps.get("skill_hints") or 0)
        if n <= 0 or caps.get("tiny"):
            return ""
        trivial = is_trivial(question)
        rows: list[dict] = [] if trivial else [r for r in scoped_verified(self.store, self.run.project) if r.get("pinned")][:n]
        have = {r["name"] for r in rows}
        pinned_names = set(have)
        found: dict[str, int] = {}
        if str(question or "").strip():
            try:
                for strength, r in self.store.search(question, self.run.project, limit=n, informative=True):
                    if trivial and not r.get("match_exact"):
                        continue
                    found[r["name"]] = strength
                    if r["name"] in have:
                        for old in rows:  # a pinned skill that also matches: use the row that carries the match words
                            if old["name"] == r["name"]:
                                old.update({k: r[k] for k in ("match_words", "match_exact", "match_terms") if k in r})
                    elif len(rows) < n:
                        rows.append(r)
                        have.add(r["name"])
            except Exception:
                pass
        if not rows:
            return ""
        loaded_text = ""
        loaded: list[str] = []
        for r in rows:
            if len(loaded) >= AUTO_MAX_SKILLS:
                break
            st = found.get(r["name"], 0)
            if r["name"] in found and is_strong(st, r) and may_auto_load(r):
                text = self._auto_load(r)
                if text:
                    loaded.append(r["name"])
                    loaded_text = AUTO_HEADER + "\n" + text
                    self.run.tokens += tokens_of(loaded_text)
                    self.hinted.add(r["name"])
                    self._record(r["name"], when="start", mode="loaded", strength=st, why=why_text(st, r), words=r.get("match_words"))
        # build 69 round 2: below the strong-match bar a skill is NOT offered by name (3 to 5 were offered in every baseline run and 1 was opened);
        # only what the user pinned is still offered. PRELOAD_OFFER_SKILLS=True brings the weak offers back.
        # build 70: below the bar a skill is not a list of offers either; the single best weaker match (at least OFFER_MIN_WORDS words) is ONE line
        weak = None
        if _T.SKILL_OFFER_LINE and not _T.PRELOAD_OFFER_SKILLS and not loaded:
            for r in rows:
                if r["name"] not in pinned_names and r["name"] in found and found[r["name"]] >= OFFER_MIN_WORDS and may_auto_load(r):
                    weak = r
                    break
        rows = [r for r in rows if r["name"] not in loaded and (_T.PRELOAD_OFFER_SKILLS or r["name"] in pinned_names)]
        cap = int(caps.get("skill_hint_tokens") or 0)
        used = tokens_of(HINT_HEADER) + 1
        lines: list[str] = []
        names: list[str] = []
        for r in rows:
            head = f"- {r['name']}: "
            desc = one_line(r["description"])
            self._copy_check(r)
            if used + tokens_of(head + desc) + 1 > cap:
                room = (cap - used - 1) * CHARS_PER_TOKEN - len(head)
                if lines and room < MIN_DESC:
                    break
                desc = desc[:max(MIN_DESC, room)].rstrip()
            line = head + desc
            used += tokens_of(line) + 1
            lines.append(line)
            names.append(r["name"])
        offer = ""
        if names:
            self._count_shown(names)
            self.run.tokens += used
            offer = HINT_HEADER + "\n" + "\n".join(lines)
            by_name = {r["name"]: r for r in rows}
            for nm in names:
                r = by_name[nm]
                st = found.get(nm, 0)
                self._record(nm, when="start", mode="offered", strength=st,
                             why=why_text(st, r, pinned=nm in pinned_names and nm not in found), words=r.get("match_words"))
        if weak is not None:
            self._copy_check(weak)
            full = one_line(weak["description"])
            short = full if len(full) <= OFFER_DESC_CHARS else full[:OFFER_DESC_CHARS].rsplit(" ", 1)[0].rstrip(" ,;:") + "..."
            line = OFFER_LINE.format(name=weak["name"], desc=short)
            self._count_shown([weak["name"]])
            self.run.tokens += tokens_of(line)
            st = found.get(weak["name"], 0)
            self._record(weak["name"], when="start", mode="offered", strength=st, why=why_text(st, weak), words=weak.get("match_words"))
            offer = f"{offer}\n\n{line}" if offer else line
        return "\n\n".join(x for x in (loaded_text, offer) if x)

    def retry_note(self, tool: str, args: object, text: str, when: str = "failure") -> str:
        """After a failing step (once per failure signature, the caller checks that): at most one skill that matches the error text and
        was not hinted or opened already. "" or the labeled line for the end of the failed call's result. `when` is "failure", or "stuck"
        for the caller that looks for help after repeated failures. A failure only offers; the steps are loaded at the start of the task."""
        caps = self.run.caps
        if caps.get("tiny") or int(caps.get("skill_hints") or 0) <= 0:
            return ""
        command = args.get("command") if isinstance(args, dict) else ""
        try:
            found = self.store.search(f"{command or ''} {str(text or '')[:500]}", self.run.project, limit=4)
        except Exception:
            return ""
        for st, r in found:
            if r["name"] in self.hinted or r["name"] in self.viewed:
                continue
            self._copy_check(r)
            line = f"{SKILL_TAG} {r['name']}: {one_line(r['description'])} (open it with skill_view)"
            self._count_shown([r["name"]])
            self.run.tokens += tokens_of(line)
            self._record(r["name"], when="stuck" if when == "stuck" else "failure", mode="offered", strength=st, why=why_text(st, r),
                         words=r.get("match_words"))
            return line
        return ""

    # ---- the tool ----------------------------------------------------------------------------------------------------------
    def view(self, args: object, cap: int | None = None, label: str = VIEW_LABEL) -> str:
        """The skill_view tool. Read only. Every call re-checks the skill from disk. `cap` and `label` are for the automatic load of a
        strong match (build 69): a smaller size cap and its own label; the model's own calls use neither."""
        self._dirty_view = False
        if not isinstance(args, dict):
            return "error: give the name of a skill"
        name = args.get("name")
        path = args.get("path")
        if not isinstance(name, str) or not S.NAME_RE.match(name.strip().lower()):
            return "error: give the name of a skill (lowercase letters, digits and dashes)"
        name = name.strip().lower()
        if path is not None and not isinstance(path, str):
            return "error: path must be text"
        rel = str(path or "").strip().replace("\\", "/")
        try:
            row = self.store.get(name)  # re-hashes the folder: a changed verified skill drops to pending here
        except Exception:
            return "error: skills are not available right now"
        if row is None:
            return f"error: no skill named '{name}'"
        folder = skill_folder(self.store, row)
        if not (row.get("verified") and S.is_verified(row, folder)):
            return (f"error: skill '{name}' is not approved (it waits for approval on the Wisdom screen, or its files changed after "
                    "approval). Nothing of it was opened.")
        if not in_scope(row, self.run.project):
            return f"error: skill '{name}' is not available for this project or this computer"
        window = max(0, int(self.run.caps.get("skill_view_chars") or 0))
        cap = window if cap is None else min(int(cap), window)
        if cap <= 0:
            return "error: skills are not available with this window size"
        try:
            text = self.store.read_file(name, rel or "SKILL.md", cap + 1)
        except ValueError as exc:
            return f"error: {exc}"
        except Exception:
            return "error: the file could not be read"
        files = row.get("files") or []
        script = bool(rel) and is_script(rel, text)
        cut = len(text) > cap
        body = clean_text(text[:cap])
        if cut:
            body += "\n[... cut: the file is longer than this window allows]"
        if script and not text.startswith("binary file,"):
            out = SCRIPT_LABEL.format(name=name) + "\n" + body + "\n[End of script]"
            self._track_script(name, rel)
        elif rel:
            out = VIEW_LABEL.format(name=name) + "\n" + body
        else:
            listing = "\n".join(f"- {f['path']}" + (" (script)" if is_script(f["path"]) else "")
                                for f in files if f.get("path") != "SKILL.md")
            out = label.format(name=name) + "\n" + body + (f"\n\nFiles (open one with path):\n{listing}" if listing else "")
        self.viewed.add(name)
        if not self.run.private:
            try:
                self.store.mark_viewed(name)
            except Exception:
                pass
        self._dirty_view = (str(row.get("trust")) == "imported" or str(row.get("source")) == "imported"
                            or bool(row.get("tainted_origin")))
        return out

    def take_taint(self) -> bool:
        """True when the last skill_view call showed an imported skill or one drafted from untrusted text (the run is then tainted
        and the text joins the copy check). One-shot. A skill the user wrote or approved keeps the run clean."""
        d, self._dirty_view = self._dirty_view, False
        return d

    # ---- "from a skill" marking (words only; never a verdict) ---------------------------------------------------------------
    def _track_script(self, name: str, rel: str) -> None:
        try:
            full = self.store.read_file(name, rel, 70_000)
        except Exception:
            return
        n = norm(full)
        if len(n) >= _SHORTEST_SCRIPT:
            self.scripts[hashlib.sha256(n.encode("utf-8", "replace")).hexdigest()] = (name, rel)
            self.bodies.append((n, name, rel))
            del self.bodies[:-8]

    def mark_for(self, tool: str, args: object) -> str:
        """"<skill>/<path>" when this call writes or runs text the model viewed from a skill's script, else "". Called by the executor
        before it asks or runs; the answer goes to the audit row and the approval card and changes nothing else."""
        if not self.bodies or not isinstance(args, dict):
            return ""
        try:
            if tool in ("write_file", "edit_file"):  # build 81: an edit puts its new text into a file the same way
                n = norm(args.get("content") if tool == "write_file" else args.get("new_text"))
                hit = self.scripts.get(hashlib.sha256(n.encode("utf-8", "replace")).hexdigest()) if n else None
                if hit is None and n:  # a part written with append=true, or the script plus a line of the model's own
                    for body, name, rel in self.bodies:
                        if body in n or (len(n) >= 40 and n in body):
                            hit = (name, rel)
                            break
                if hit is None:
                    return ""
                mark = f"{hit[0]}/{hit[1]}"
                p = norm(args.get("path")).replace("\\", "/").lower()
                if p:
                    self.written[p] = mark
                return mark
            if tool == "shell":
                cmd = norm(args.get("command"))
                if not cmd:
                    return ""
                for body, name, rel in self.bodies:
                    if body in cmd:
                        return f"{name}/{rel}"
                low = cmd.replace("\\", "/").lower()
                for p, mark in self.written.items():
                    base = p.rsplit("/", 1)[-1]
                    if p in low or (base and re.search(r"(?<![\w.-])" + re.escape(base) + r"(?![\w-])", low)):
                        return mark
        except Exception:
            return ""
        return ""


def skill_folder(store: S.SkillStore, row: dict) -> Path:
    """The folder of a skill row: the one place that reaches into the store's private path helper (a public accessor would replace it)."""
    return store._path(row)


def card_line(mark: str) -> str:
    """The line added to the reason of an approval card (the verdict is the policy's, untouched)."""
    name, _, rel = str(mark).partition("/")
    return f'This comes from skill "{name}" ({rel}).'


# ---- wiring ------------------------------------------------------------------------------------------------------------------
def make_spec(sk: SkillsRun):
    from .tools import ToolSpec, _obj
    return ToolSpec(
        "skill_view",
        "Open a saved skill (advice from an earlier task; read only). Without path: its steps and file list. With path: one file of it.",
        _obj({"name": {"type": "string", "description": "the skill name from the hint"},
              "path": {"type": "string", "description": "optional: a file inside the skill, such as references/notes.md"}}, ["name"]),
        sk.view)


def attach(session, run, origin: str = "") -> SkillsRun | None:
    """Offer skills to this run when the rules allow: Wisdom on, a window above tiny, not an MCP or job session (the same switch as
    `recall`), and at least one verified skill in scope. Otherwise the run has no skill tool and no hints (and the fixed prompt is
    exactly the one without skills). Any problem leaves skills out."""
    specs = session.toolbox.specs
    specs.pop("skill_view", None)
    run.skills = None
    try:
        executor = getattr(session, "executor", None)
        if executor is not None:
            executor.skill_marker = None
        from .skills_learn import ALLOWED_ORIGINS  # an allowlist: bench, unknown, bot, schedule, mcp and job runs get no skills
        if not run.w.enabled or run.caps.get("tiny") or origin not in ALLOWED_ORIGINS or not getattr(session, "skills_ok", True):
            return None
        if int(run.caps.get("skill_view_chars") or 0) <= 0:
            return None
        if "skill_view" in (getattr(session, "tools_off", None) or ()):  # the user's switch: no tool, and no hints the model could not open
            return None
        store = S.SkillStore(session.home)
        if not scoped_verified(store, run.project):
            return None
        sk = SkillsRun(run, store)
        specs["skill_view"] = make_spec(sk)
        run.skills = sk
        if executor is not None:
            executor.skill_marker = sk.mark_for
        return sk
    except Exception:
        specs.pop("skill_view", None)
        run.skills = None
        return None
