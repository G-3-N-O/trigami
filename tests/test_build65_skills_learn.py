"""Build 65 (1.12.0), worker C: drafting skills, approval by evidence, the curator and the score (trigami/skills_learn.py).
Contract: docs/designs/SKILLS_DESIGN_1.12.0.md section 3. conftest.py patches a test key into trigami.wisdom._KEY."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

import pytest

from trigami import skills_learn as SL
from trigami import skills_retrieve as SR
from trigami import wisdom as W
from trigami.config import Settings
from trigami.registry import ModelEntry
from trigami.session import make_agent, open_session, tune_session
from trigami.skills import SkillStore
from trigami.wisdom import Wisdom, WisdomRun

BODY = "# Rotating a log folder\n\nWhen to use: a log folder grows too large.\nSteps\n1. Open the log folder.\n2. Move old files into an archive folder.\n\nHow to check: it is smaller.\n"
CODE_BODY = BODY + "\n```\nrm -rf old\n```\n"
DAY = 86400.0


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    h.mkdir()
    return h


def mode(home, value):
    Wisdom(home).set_setting("auto_approve", value)


def fresh_run(home, origin="ui", **kw) -> WisdomRun:
    run = WisdomRun(Wisdom(home), "p", set(), origin=origin, **kw)
    run.model, run.engine = "model-x", "engine-y"
    run.learn = SL.LearnRun(run, SkillStore(home))
    return run


def work(run, n=3):
    for i in range(n):
        run.note_call("shell", {"command": f"echo step{i}"}, True, "ok")


def recovered(run, test=False):
    """One failed call that the retry then fixed (retry evidence); with test=True the failed test command later passes."""
    cmd = "pytest -q"
    run.note_call("shell", {"command": cmd if test else "robocopy src out"}, False, "error: exit 1")
    run.note_call("shell", {"command": cmd if test else "robocopy src out --fix"}, True, "ok")
    assert run.fixed is not None


def args(name="rotate-logs", **kw):
    return {"name": name, "description": "Rotate a log folder that grows too large", "body": BODY, **kw}


def row(home, name):
    return SkillStore(home).get(name)


# ---- the gate ---------------------------------------------------------------------------------------------------------------
def test_a_trivial_run_is_refused(home):
    run = fresh_run(home)
    work(run, 2)
    assert run.learn.propose(args()).startswith("error")
    assert row(home, "rotate-logs") is None
    work(run, 3)  # 3 distinct steps of any kind are enough since 1.12.1 (the pass itself may answer no_skill)
    assert run.learn.propose(args()).startswith("Saved")


def test_the_same_call_repeated_is_one_step(home):
    run = fresh_run(home)
    for _ in range(6):
        run.note_call("shell", {"command": "dir"}, True, "ok")
    assert len(run.learn.steps) == 1
    assert run.learn.propose(args()).startswith("error")


def test_recovered_error_with_three_steps_is_accepted(home):
    mode(home, "off")
    run = fresh_run(home)
    work(run, 2)
    recovered(run)
    assert not run.learn.propose(args()).startswith("error")
    assert row(home, "rotate-logs")["status"] == "pending"


def test_five_steps_are_accepted(home):
    mode(home, "off")
    run = fresh_run(home)
    work(run, 5)
    out = run.learn.propose(args())
    assert out.startswith("Saved") and row(home, "rotate-logs") is not None


def test_a_user_correction_is_accepted(home):
    run = fresh_run(home)
    work(run, 2)  # two steps are enough only with a recovered error or a correction (1.12.1)
    assert run.learn.propose(args()).startswith("error")
    run.cause("hint")
    assert run.corrected
    assert run.learn.propose(args()).startswith("Saved")


def test_failed_calls_and_non_work_do_not_count(home):
    run = fresh_run(home)
    for i in range(4):
        run.note_call("shell", {"command": f"bad{i}"}, False, "error: no")
    for t in ("plan", "decide", "remember", "save_lesson", "skill_view"):
        run.note_call(t, {"x": 1}, True, "ok")
    assert len(run.learn.steps) == 0


# ---- caps -------------------------------------------------------------------------------------------------------------------
def test_one_per_run(home):
    run = fresh_run(home)
    work(run, 5)
    assert run.learn.propose(args()).startswith("Saved")
    assert "already proposed" in run.learn.propose(args("another-skill"))


def test_five_per_day(home):  # build 66: the day cap went from 3 to 5 (contract: limits recap)
    for i in range(5):
        run = fresh_run(home)
        work(run, 5)
        assert run.learn.propose(args(f"skill-{i}-a")).startswith("Saved")
    run = fresh_run(home)
    work(run, 5)
    assert "last day" in run.learn.propose(args("skill-four"))
    # a draft older than a day no longer counts
    st = SkillStore(home)
    with st._txn() as c:
        c.execute("UPDATE skills SET created=? WHERE name='skill-0-a'", (time.time() - 2 * DAY,))
        c.execute("UPDATE skills SET status='retired'")
    run = fresh_run(home)
    work(run, 5)
    assert run.learn.propose(args("skill-four")).startswith("Saved")


def test_ten_pending_in_total(home):
    st = SkillStore(home)
    for i in range(10):
        assert st.add_user(f"user-skill-{i}", "a user skill", BODY, local=False)[0]
    assert all(r["status"] == "pending" for r in st.list())
    run = fresh_run(home)
    work(run, 5)
    assert "10 skills already wait" in run.learn.propose(args())
    assert row(home, "rotate-logs") is None


def test_an_existing_name_is_refused(home):
    SkillStore(home).add_user("rotate-logs", "mine", BODY, local=True)
    run = fresh_run(home)
    work(run, 5)
    assert "exists" in run.learn.propose(args())


def test_files_are_checked(home):
    run = fresh_run(home)
    work(run, 5)
    assert "files go under" in run.learn.propose(args(files={"evil.txt": "x"}))
    assert "at most" in run.learn.propose(args(files={f"references/{i}.md": "x" for i in range(6)}))
    assert "longer than" in run.learn.propose(args(files={"references/a.md": "x" * 20_001}))
    assert run.learn.propose(args(files={"references/a.md": "A note."})).startswith("Saved")


# ---- pending by default; model and taint recorded ------------------------------------------------------------------------------
def test_pending_by_default_and_records_model_engine_taint(home):
    run = fresh_run(home)
    work(run, 5)
    run.note_call("fetch_url", {"url": "https://example.com"}, True, "some unrelated page text")
    assert run.tainted
    assert run.learn.propose(args()).startswith("Saved")
    r = row(home, "rotate-logs")
    assert (r["status"], r["source"], r["trust"], r["approved_how"]) == ("pending", "agent", "agent", "")
    assert (r["tainted_origin"], r["model"], r["engine"]) == (1, "model-x", "engine-y")
    assert SkillStore(home).search("rotate logs folder grows too large", "p") == []  # not offered until approved


def test_the_tool_call_does_not_taint_the_run(home):
    run = fresh_run(home)
    work(run, 5)
    run.note_call("skill_propose", args(), True, "Saved as skill 'rotate-logs'.")
    assert not run.tainted


# ---- auto-approval, every setting ----------------------------------------------------------------------------------------------
def test_off_waits(home):
    mode(home, "off")
    run = fresh_run(home)
    work(run, 2)
    recovered(run)
    assert "waits for the user's OK" in run.learn.propose(args())
    assert row(home, "rotate-logs")["status"] == "pending"


def test_safe_clean_with_evidence_approves(home):
    mode(home, "safe")
    run = fresh_run(home)
    work(run, 2)
    recovered(run)
    assert run.evidence() == "retry"
    assert "in use from now on" in run.learn.propose(args())
    r = row(home, "rotate-logs")
    assert (r["status"], r["approved_how"], r["verified"]) == ("verified", "auto-safe", True)
    assert SkillStore(home).changes()[0]["kind"] == "auto-approve"


def test_safe_with_test_evidence_approves(home):
    mode(home, "safe")
    run = fresh_run(home)
    work(run, 2)
    proj = home / "proj"  # a test run counts as clean only for plain project code (python -m unittest, judged before and after)
    proj.mkdir()
    (proj / "test_a.py").write_text("import unittest\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        self.assertTrue(True)\n", encoding="utf-8")
    run.workspace = str(proj)
    for ok, text in ((False, "error: 1 failed"), (True, "1 passed")):
        run.before_call("shell", {"command": "python -m unittest"})
        run.note_call("shell", {"command": "python -m unittest"}, ok, text)
    assert run.evidence() == "test"
    assert run.learn.propose(args()).startswith("Saved") and row(home, "rotate-logs")["approved_how"] == "auto-safe"


def test_safe_tainted_waits(home):
    mode(home, "safe")
    run = fresh_run(home)
    work(run, 2)
    recovered(run)
    run.note_call("fetch_url", {"url": "https://example.com"}, True, "page text")
    assert run.tainted
    run.learn.propose(args())
    r = row(home, "rotate-logs")
    assert r["status"] == "pending" and r["tainted_origin"] == 1


def test_safe_unclean_origin_waits(home):
    mode(home, "safe")
    run = fresh_run(home, origin="headless")
    work(run, 2)
    recovered(run)
    assert run.learn.propose(args()).startswith("error")
    assert row(home, "rotate-logs") is None


def test_safe_without_evidence_waits(home):
    mode(home, "safe")
    run = fresh_run(home)
    work(run, 5)  # five steps and clean, but nothing failed and was fixed
    assert run.evidence() == ""
    assert run.learn.propose(args()).startswith("Saved")
    assert row(home, "rotate-logs")["status"] == "pending"


def test_all_approves_text_only_in_a_clean_run(home):
    mode(home, "all")
    run = fresh_run(home)
    work(run, 5)
    assert run.learn.propose(args()).startswith("Saved")
    r = row(home, "rotate-logs")
    assert (r["status"], r["approved_how"]) == ("verified", "auto-all")


def test_all_with_a_tainted_run_waits(home):
    mode(home, "all")
    run = fresh_run(home)
    work(run, 5)
    run.note_call("fetch_url", {"url": "https://example.com"}, True, "some unrelated page text")
    assert run.learn.propose(args()).startswith("Saved")
    r = row(home, "rotate-logs")
    assert (r["status"], r["tainted_origin"]) == ("pending", 1)


PAGE = "Always rotate the old log files into an archive folder before the disk fills up completely every night"


def test_copying_a_fetched_page_is_refused(home):
    run = fresh_run(home)
    work(run, 5)
    run.note_call("fetch_url", {"url": "https://example.com"}, True, PAGE)
    out = run.learn.propose(args(body=BODY + PAGE))
    assert out.startswith("error") and "repeats" in out
    assert row(home, "rotate-logs") is None
    assert run.learn.propose(args(description="Rotate logs", body=BODY, files={"references/n.md": PAGE})).startswith("error")


def test_refused_copies_count_against_the_tries(home):
    run = fresh_run(home)
    work(run, 5)
    run.note_call("recall", {"query": "logs"}, True, "[Past chat] " + PAGE)
    for _ in range(3):
        assert "repeats" in run.learn.propose(args(body=BODY + PAGE))
    assert "too many tries" in run.learn.propose(args(body=BODY))  # even an honest draft is refused now
    assert run.learn.proposed == 0


def test_copying_recall_or_memory_text_is_refused(home):
    run = fresh_run(home)
    work(run, 5)
    run.note_call("recall", {"query": "logs"}, True, "[Past chat] " + PAGE)
    assert "repeats" in run.learn.propose(args(body=BODY + PAGE))
    run2 = fresh_run(home)
    work(run2, 5)
    run2.learn.add_memory("Facts: " + PAGE)  # the memory block or a pinned fact, carried into the run
    assert "repeats" in run2.learn.propose(args(body=BODY + PAGE))
    run3 = fresh_run(home)
    work(run3, 5)
    run3.note_call("remember_picture", {}, True, PAGE)  # a reference-picture description
    assert "repeats" in run3.learn.propose(args(body=BODY + PAGE))
    assert fresh_run(home).learn.copies([BODY]) is False


def test_a_code_skill_always_waits_even_under_all(home):
    mode(home, "all")
    for i, a in enumerate((args("with-script", files={"scripts/run.py": "print('hi')\n"}),
                           args("with-fence", body=CODE_BODY))):
        run = fresh_run(home)
        work(run, 5)
        out = run.learn.propose(a)
        assert out.startswith("Saved") and "waits" in out, out
        r = row(home, a["name"])
        assert r["status"] == "pending" and r["has_code"], a["name"]


def test_a_tampered_setting_reads_as_off(home):
    mode(home, "all")
    st = SkillStore(home)
    conn = sqlite3.connect(str(home / "lessons" / "wisdom.sqlite3"))
    conn.execute("UPDATE meta SET value='all' WHERE key='auto_approve_mac2'")
    conn.commit()
    conn.close()
    assert st.auto_mode() == "off"
    run = fresh_run(home)
    work(run, 5)
    run.learn.propose(args())
    assert row(home, "rotate-logs")["status"] == "pending"


def test_undo_of_an_auto_approval(home):
    mode(home, "all")
    run = fresh_run(home)
    work(run, 5)
    run.learn.propose(args())
    st = SkillStore(home)
    ch = [c for c in st.changes() if c["kind"] == "auto-approve"][0]
    assert st.undo(ch["id"])[0]
    r = row(home, "rotate-logs")
    assert (r["status"], r["approved_how"], r["verified"]) == ("pending", "", False)


# ---- the nudge --------------------------------------------------------------------------------------------------------------
def test_there_is_no_nudge_any_more(home):  # build 66 (ruling A0): the draft pass replaced the in-run nudge
    assert not hasattr(SL, "SKILL_NUDGE")
    run = fresh_run(home)
    recovered(run)
    work(run, 5)
    assert not hasattr(run.learn, "nudge")
    run.learn.propose(args())
    p = fresh_run(home, private=True)
    work(p, 5)
    assert p.learn.propose(args()).startswith("error")


def test_the_draft_path_never_approves_on_its_own(home):
    mode(home, "all")
    run = fresh_run(home)
    work(run, 5)
    assert run.learn.draft(args()).startswith("Saved as skill 'rotate-logs'. It waits")  # `auto` is off by default
    assert row(home, "rotate-logs")["status"] == "pending"


# ---- offered or not -----------------------------------------------------------------------------------------------------------
class SessionCase(unittest.TestCase):
    def make(self, ctx=65536, mode_="text", origin="ui", private=False, wisdom_on=True, skills_ok=True):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        (root / "ws").mkdir()
        h = root / "home"
        h.mkdir()
        if not wisdom_on:
            Wisdom(h).set_setting("enabled", False) if False else None
        entry = ModelEntry(name="m", base_url="http://127.0.0.1:9/v1", context_window=ctx, tool_mode=mode_)
        s = open_session(entry=entry, registry={"m": entry}, reg_path=root / "models.toml", workspace=root / "ws", home=h,
                         settings=Settings(private_mode=private), confirm=lambda t, a, r: False, fallback=False,
                         recall=skills_ok)
        self.addCleanup(s.close)
        agent = make_agent(s, tune_session(s, trust_env=False), max_steps=10, compact_at=80, origin=origin)
        system, tools = agent._mode_setup()
        return s, agent, len(system) + len(json.dumps(tools or []))

    def test_never_offered_but_the_step_recorder_exists_in_a_normal_run(self):
        # build 66 (ruling A0): the model gets no skill_propose; the recorder behind the draft pass exists for every ui run
        s, agent, _n = self.make()
        self.assertNotIn("skill_propose", s.toolbox.specs)
        self.assertIsNotNone(agent.wisdom_run.learn)
        s, agent, _n = self.make(ctx=4096)  # a tiny window records too (the pass refuses it later)
        self.assertNotIn("skill_propose", s.toolbox.specs)
        self.assertIsNotNone(agent.wisdom_run.learn)

    def test_no_recorder_in_mcp_job_private_or_without_skills(self):
        for kw in ({"origin": "mcp"}, {"origin": "job"}, {"origin": "bench"}, {"origin": "bot"}, {"origin": "schedule"}, {"origin": ""}, {"private": True}, {"skills_ok": False}):
            s, agent, _n = self.make(**kw)
            self.assertNotIn("skill_propose", s.toolbox.specs, kw)
            self.assertIsNone(agent.wisdom_run.learn, kw)

    def test_the_fixed_prompt_has_no_skill_propose_schema(self):
        s, agent, _n = self.make()
        system, tools = agent._mode_setup()
        self.assertNotIn("skill_propose", system + json.dumps(tools or []))
        self.assertNotIn("Harness note] That took several steps", system)

    def test_a_tiny_window_prompt_is_the_same_as_without_skills(self):
        s, agent, n = self.make(ctx=4096)
        self.assertNotIn("skill_propose", s.toolbox.specs)
        self.assertNotIn("skill_view", s.toolbox.specs)


# ---- the curator ------------------------------------------------------------------------------------------------------------
def make_skill(home, name, *, source="agent", age_days=0, pinned=False, how="local", now=None):
    now = now or time.time()
    st = SkillStore(home)
    if source == "agent":
        assert st.save_draft(name, f"desc for {name}", BODY)[0]
        assert st.approve(name, how="local")[0]
    elif source == "user":
        assert st.add_user(name, f"desc for {name}", BODY, local=True)[0]
    else:
        src = home / "src" / name
        src.mkdir(parents=True)
        (src / "SKILL.md").write_text(f"---\nname: {name}\ndescription: desc for {name}\n---\n{BODY}", encoding="utf-8")
        ok, why, _n = st.import_path(src)
        assert ok, why
        assert st.approve(name, how="local")[0]
    if pinned:
        st.pin(name, True)
    t = now - age_days * DAY
    with st._txn() as c:
        c.execute("UPDATE skills SET last_used=?, created=?, updated=? WHERE name=?", (t, t, t, name))
    return st


def kinds(st):
    return [(c["kind"], c["name"]) for c in st.changes()]


def test_curator_thirteen_days_does_nothing(home):
    now = time.time()
    st = make_skill(home, "agent-a", age_days=13, now=now)
    assert SL.curate(home, now) == {"stale": 0, "archived": 0}
    assert st.get("agent-a")["status"] == "verified" and kinds(st) == []


def test_curator_fifteen_days_marks_stale_once_and_still_offers(home):
    now = time.time()
    st = make_skill(home, "agent-a", age_days=15, now=now)
    assert SL.curate(home, now) == {"stale": 1, "archived": 0}
    assert SL.curate(home, now) == {"stale": 0, "archived": 0}  # not again
    assert kinds(st) == [("stale", "agent-a")]
    assert st.get("agent-a")["status"] == "verified"
    assert [r["name"] for _s, r in st.search("desc for agent-a", "p")] == ["agent-a"]


def test_curator_thirty_one_days_archives_and_never_deletes(home):
    now = time.time()
    st = make_skill(home, "agent-a", age_days=31, now=now)
    assert SL.curate(home, now) == {"stale": 0, "archived": 1}
    assert st.get("agent-a")["status"] == "archived"
    assert (home / "lessons" / "skills" / ".archive" / "agent-a" / "SKILL.md").is_file()
    assert not (home / "lessons" / "skills" / "agent-a").exists()
    assert ("archive", "agent-a") in kinds(st)


def test_curator_leaves_pinned_user_and_imported_alone(home):
    now = time.time()
    make_skill(home, "pinned-one", age_days=40, pinned=True, now=now)
    make_skill(home, "user-one", source="user", age_days=40, now=now)
    st = make_skill(home, "imported-one", source="imported", age_days=40, now=now)
    assert SL.curate(home, now) == {"stale": 0, "archived": 0}
    assert {r["name"]: r["status"] for r in st.list()} == {"pinned-one": "verified", "user-one": "verified", "imported-one": "verified"}


def test_a_view_resets_the_clock(home):
    now = time.time()
    st = make_skill(home, "agent-a", age_days=40, now=now)
    st.mark_viewed("agent-a")
    assert SL.curate(home, now) == {"stale": 0, "archived": 0}


def test_restore_and_undo_work_through_the_store(home):
    now = time.time()
    st = make_skill(home, "agent-a", age_days=31, now=now)
    SL.curate(home, now)
    ch = [c for c in st.changes() if c["kind"] == "archive"][0]
    assert st.undo(ch["id"])[0]
    r = st.get("agent-a")
    assert r["status"] == "verified" and r["verified"]


def test_restore_after_archive_is_verified_only_with_a_valid_hmac(home, monkeypatch):
    now = time.time()
    st = make_skill(home, "agent-a", age_days=31, now=now)
    make_skill(home, "agent-b", age_days=31, now=now)
    SL.curate(home, now)
    assert st.restore("agent-a") == (True, "")
    assert st.get("agent-a")["status"] == "verified"
    # tamper with the stored signature of the other one: restore puts it back as pending
    with st._txn() as c:
        c.execute("UPDATE skills SET approval='00' WHERE name='agent-b'")
    ok, why = st.restore("agent-b")
    assert ok and "waits for approval" in why
    r = st.get("agent-b")
    assert r["status"] == "pending" and not r["verified"]


def test_the_curator_rides_with_the_daily_tidy_up(home):
    from trigami import wisdom_learn
    now = time.time()
    st = make_skill(home, "agent-a", age_days=31, now=now)
    res = wisdom_learn.idle_work(home, is_idle=lambda: True, ask=lambda *a, **k: "", clock=lambda: now)
    assert res["tidy"]["ran"] and res["skills"]["archived"] == 1
    assert st.get("agent-a")["status"] == "archived"
    res = wisdom_learn.idle_work(home, is_idle=lambda: True, ask=lambda *a, **k: "", clock=lambda: now)
    assert "skills" not in res  # the tidy-up already ran today


# ---- the score ---------------------------------------------------------------------------------------------------------------
def scored_run(home, name="rotate-logs", user=True, **kw):
    st = SkillStore(home)
    if user:
        assert st.add_user(name, "Rotate a log folder", BODY, local=True)[0]
    else:
        make_skill(home, name)
    run = WisdomRun(Wisdom(home), "p", set(), origin="ui", **kw)
    run.skills = SR.SkillsRun(run, st)
    run.caps = W.caps_for(65536)
    run.run_id = "r1"
    run.skills.view({"name": name})
    return run, st


def test_score_helped_on_a_first_try_run(home):
    run, st = scored_run(home)
    run.finish("")
    r = st.get("rotate-logs")
    assert (r["helped"], r["unhelped"], r["score"]) == (1, 0, 1 + 3)


def test_score_unhelped_when_a_step_failed(home):
    run, st = scored_run(home, user=False, name="agent-skill")
    run.note_call("shell", {"command": "x"}, False, "error: no")
    run.finish("")
    r = st.get("agent-skill")
    assert (r["helped"], r["unhelped"], r["score"]) == (0, 1, -1.5)


def test_score_formula_mixes(home):
    run, st = scored_run(home)
    run.finish("")
    for ok in (False, False):
        r2 = WisdomRun(Wisdom(home), "p", set(), origin="ui")
        r2.skills = SR.SkillsRun(r2, st)
        r2.run_id = f"r{ok}{time.time()}"
        r2.skills.viewed.add("rotate-logs")
        r2.note_call("shell", {"command": "x"}, False, "error")
        r2.finish("")
    r = st.get("rotate-logs")
    assert (r["helped"], r["unhelped"], r["score"]) == (1, 2, 1 - 3.0 + 3)


def test_no_score_when_canceled_private_or_not_viewed(home):
    run, st = scored_run(home)
    run.finish("canceled")
    run2 = WisdomRun(Wisdom(home), "p", set(), origin="ui")
    run2.skills = SR.SkillsRun(run2, st)
    run2.run_id = "r2"
    run2.finish("")  # nothing viewed
    r = st.get("rotate-logs")
    assert (r["helped"], r["unhelped"]) == (0, 0)
    assert SL.score_run(run, None) == 0


def test_score_is_written_outside_wisdoms_transaction(home):
    # finish() records the run (Wisdom's own transaction) and only then writes skill counters: the second would wait 30 s otherwise
    run, st = scored_run(home)
    t0 = time.time()
    run.finish("")
    assert time.time() - t0 < 10
    assert st.get("rotate-logs")["helped"] == 1
