"""Build 69 (1.13.0), package A5: skills are used without being asked for (item 76), the per-run skill records, the "viewed 0" counting
check (item 74b) and the home approval round trip against the 1.12.3 module (item 55).

conftest.py patches a test key into trigami.wisdom._KEY, so nothing here touches the OS secret store. No model, no network."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from trigami import skills as S
from trigami import skills_learn as SL
from trigami import skills_retrieve as SR
from trigami.ui import skills_api
from trigami.ui.store import ApiError

from .test_build65_skills_retrieve import mk, run_for

ROOT = Path(__file__).resolve().parent.parent

STEPS = "# Archive and prune old logs\n\nSteps\n1. List the log files older than 30 days.\n2. Zip them into one archive.\n3. Delete the originals only after the zip opens.\n"
LOGS = ("archive-prune-logs", "Archive and prune old log files in a folder, then report the sizes", "logs archive cleanup")
TASK = "Please archive and prune the old log files in the logs folder and report the sizes before and after."


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    h.mkdir()
    return h


def records(home, rid):
    return S.SkillStore(home).run_records(rid)


def run(home, rid="run1", **kw):
    r = run_for(home, **kw)
    r.run_id = rid
    return r


# ---- item 74b: is "viewed 0" real? -----------------------------------------------------------------------------------------------
class TestViewedCount:
    def test_an_offer_alone_counts_shown_and_never_viewed(self, home):
        mk(home, *LOGS, body=STEPS)
        r = run(home)
        note = r.skills.hint_note("archive the old logs")  # a weak, short task: offered only
        assert note == "" or "loaded for you" not in note
        st = S.SkillStore(home)
        assert st.get("archive-prune-logs")["viewed"] == 0

    def test_only_a_skill_view_call_counts_viewed(self, home):
        mk(home, *LOGS, body=STEPS)
        r = run(home)
        assert r.skills.view({"name": "archive-prune-logs"}).startswith("[Skill archive-prune-logs")
        assert S.SkillStore(home).get("archive-prune-logs")["viewed"] == 1

    def test_a_refused_view_does_not_count(self, home):
        mk(home, *LOGS, body=STEPS)
        r = run(home)
        assert r.skills.view({"name": "no-such-skill"}).startswith("error:")
        assert S.SkillStore(home).get("archive-prune-logs")["viewed"] == 0


# ---- item 76: a strong match loads the steps; a weaker one stays an offer -------------------------------------------------------
class TestAutoLoad:
    def test_a_strong_match_loads_the_steps_and_counts_them_as_viewed(self, home):
        mk(home, *LOGS, body=STEPS)
        r = run(home)
        note = r.skills.hint_note(TASK)
        assert SR.AUTO_HEADER in note and "loaded automatically" in note
        assert "Zip them into one archive" in note
        assert "archive-prune-logs: " not in note  # loaded, not also offered
        row = S.SkillStore(home).get("archive-prune-logs")
        assert row["viewed"] == 1 and row["shown"] == 0
        assert "archive-prune-logs" in r.skills.viewed and r.tokens > 0
        rec = records(home, "run1")
        assert [(x["name"], x["mode"], x["when"]) for x in rec] == [("archive-prune-logs", "loaded", "start")]
        assert "matched" in rec[0]["why"] and rec[0]["next_ok"] is None

    def test_the_exact_name_loads_even_in_a_short_task(self, home):
        mk(home, *LOGS, body=STEPS)
        note = run(home).skills.hint_note("run archive-prune-logs now")
        assert "Zip them into one archive" in note

    def test_a_weaker_match_stays_an_offer(self, home):
        mk(home, *LOGS, body=STEPS)
        long_task = ("Build me a small web page that lists my recipes, groups them by season, adds a print button, "
                     "and also please archive one old file if that is easy.")
        r = run(home)
        note = r.skills.hint_note(long_task)
        assert "Zip them into one archive" not in note
        rec = records(home, "run1")
        assert all(x["mode"] == "offered" for x in rec)
        assert S.SkillStore(home).get("archive-prune-logs")["viewed"] == 0

    def test_a_one_line_task_loads_and_offers_nothing_even_with_a_pinned_skill(self, home):
        mk(home, "reply-format-notes", "How to reply with exactly the text asked for", "reply exactly", body=STEPS, pinned=True)
        r = run(home)
        assert r.skills.hint_note("Reply with exactly: onoff-ok") == ""
        assert records(home, "run1") == []
        assert S.SkillStore(home).get("reply-format-notes")["shown"] == 0

    def test_a_pending_skill_is_never_loaded(self, home):
        st = S.SkillStore(home)
        ok, why = st.save_draft(*LOGS[:1], LOGS[1], STEPS, LOGS[2])
        assert ok, why
        assert st.get("archive-prune-logs")["status"] == "pending"
        note = run(home).skills.hint_note(TASK)
        assert note == "" and records(home, "run1") == []

    def test_an_imported_or_unhelpful_skill_is_offered_not_loaded(self):
        base = {"trust": "own", "source": "user", "tainted_origin": 0, "helped": 0, "unhelped": 0}
        assert SR.may_auto_load(base)
        assert not SR.may_auto_load({**base, "trust": "imported"})
        assert not SR.may_auto_load({**base, "source": "imported"})
        assert not SR.may_auto_load({**base, "tainted_origin": 1})
        assert not SR.may_auto_load({**base, "unhelped": SR.AUTO_MAX_UNHELPED_LEAD})
        assert SR.may_auto_load({**base, "helped": 3, "unhelped": 4})

    def test_at_most_one_skill_is_loaded(self, home):
        mk(home, *LOGS, body=STEPS)
        mk(home, "prune-old-logs-too", "Archive and prune old log files in a folder and report sizes", "logs archive cleanup", body=STEPS)
        note = run(home).skills.hint_note(TASK)
        assert note.count("loaded automatically") == 1

    def test_the_steps_are_cut_to_the_cap(self, home):
        mk(home, *LOGS, body=STEPS + "x" * 20_000)
        note = run(home).skills.hint_note(TASK)
        assert len(note) < SR.AUTO_MAX_CHARS + 900 and "cut" in note

    def test_strength_rules(self):
        assert SR.is_strong(5, {"match_exact": True, "match_terms": 30})
        assert SR.is_strong(4, {"match_terms": 8})
        assert not SR.is_strong(3, {"match_terms": 3})  # fewer than AUTO_MIN_WORDS words
        assert not SR.is_strong(4, {"match_terms": 20})  # a long task that shares four common words is not strong

    def test_a_private_run_loads_but_writes_no_records_and_no_counter(self, home):
        mk(home, *LOGS, body=STEPS)
        note = run(home, private=True).skills.hint_note(TASK)
        assert "Zip them into one archive" in note
        assert records(home, "run1") == [] and S.SkillStore(home).get("archive-prune-logs")["viewed"] == 0


# ---- per-run records ----------------------------------------------------------------------------------------------------------
class TestRecords:
    def test_failure_and_stuck_records_and_next_ok(self, home):
        mk(home, "fix-pip-path", "Fix the pip PATH warning after installing a python package", "pip python path", body=STEPS)
        r = run(home)
        line = r.skills.retry_note("shell", {"command": "pip install requests"}, "WARNING: the pip scripts are not on PATH; python package")
        assert "fix-pip-path" in line
        rec = records(home, "run1")
        assert len(rec) == 1 and rec[0]["when"] == "failure" and rec[0]["mode"] == "offered" and rec[0]["next_ok"] is None
        r.skills.note_step(True)
        assert records(home, "run1")[0]["next_ok"] is True
        r.skills.note_step(False)  # an answered record is not changed
        assert records(home, "run1")[0]["next_ok"] is True and r.skills.step == 2

    def test_the_stuck_moment(self, home):
        mk(home, "fix-pip-path", "Fix the pip PATH warning after installing a python package", "pip python path", body=STEPS)
        run(home).skills.retry_note("shell", {"command": "pip install x"}, "pip scripts not on PATH python package", when="stuck")
        assert records(home, "run1")[0]["when"] == "stuck"

    def test_score_run_answers_next_ok_when_no_step_hook_did(self, home):
        mk(home, *LOGS, body=STEPS)
        r = run(home)
        r.skills.hint_note(TASK)
        assert SL.score_run(r, True) == 1
        assert records(home, "run1")[0]["next_ok"] is True

    def test_records_of_other_runs_are_separate_and_capped(self, home):
        st = S.SkillStore(home)
        for i in range(S.RECORD_PER_RUN + 5):
            st.add_run_record("a", f"skill-{i}", when="start", mode="offered")
        st.add_run_record("b", "skill-x")
        assert len(st.run_records("a")) == S.RECORD_PER_RUN and len(st.run_records("b")) == 1
        assert st.run_records("missing") == []

    def test_the_skills_table_is_untouched_by_records(self, home):
        mk(home, *LOGS, body=STEPS)
        before = S.SkillStore(home).get("archive-prune-logs")
        run(home).skills.hint_note(TASK)
        after = S.SkillStore(home).get("archive-prune-logs")
        for k in ("status", "approval", "approved_how", "content_hash", "has_code", "scope", "trust", "source", "tainted_origin"):
            assert before[k] == after[k]
        assert after["verified"]  # still approved: the new table is not part of the signature

    def test_the_route_returns_the_records(self, home):
        mk(home, *LOGS, body=STEPS)
        run(home).skills.hint_note(TASK)
        app = SimpleNamespace(home=home)
        code, out = skills_api.get_run_skills(app, None, "run1")
        assert code == 200 and out["run_id"] == "run1"
        assert out["skills"] == [{"kind": "skill", "id": "archive-prune-logs", "name": "archive-prune-logs", "run_id": "run1", "step": 0,
                                  "when": "start", "why": out["skills"][0]["why"], "mode": "loaded", "next_ok": None}]
        assert skills_api.get_run_skills(app, None, "nothing-here")[1]["skills"] == []
        with pytest.raises(ApiError):
            skills_api.get_run_skills(app, None, "../etc")

    def test_the_route_is_declared_for_the_loader(self):
        assert [(m, bool(takes)) for m, _p, _f, takes in skills_api.ROUTES] == [("GET", True)]
        import re
        pat = skills_api.ROUTES[0][1]
        assert re.fullmatch(pat, "/api/skills/runs/abc123") and not re.fullmatch(r"/api/skills/([^/]+)", "/api/skills/runs/abc123")

    def test_the_list_shows_how_often_a_skill_was_loaded(self, home):
        mk(home, *LOGS, body=STEPS)
        run(home).skills.hint_note(TASK)
        assert S.SkillStore(home).auto_loaded_counts() == {"archive-prune-logs": 1}


# ---- item 55: a home approval survives a rollback to 1.12.3 and back ---------------------------------------------------------------
def old_module(tmp_path):
    out = subprocess.run(["git", "show", "8ffad35:trigami/skills.py"], capture_output=True, cwd=str(ROOT))
    if out.returncode != 0:
        pytest.skip("git history for 1.12.3 not available")
    path = tmp_path / "skills_1_12_3.py"
    path.write_bytes(out.stdout)
    spec = importlib.util.spec_from_file_location("trigami.skills_1_12_3", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["trigami.skills_1_12_3"] = mod
    spec.loader.exec_module(mod)
    return mod


class TestHomeApprovalRollback:
    def test_1_12_3_already_accepts_home_and_the_signature_is_unchanged(self, tmp_path):
        old = old_module(tmp_path)
        assert "home" in old.HOWS and old.HOWS == S.HOWS
        row = {"name": "n", "version": "", "scope": "global", "source": "agent", "trust": "agent", "tainted_origin": 0}
        assert old._signature(row, "h" * 64, False, "home") == S._signature(row, "h" * 64, False, "home")

    def test_a_home_approved_skill_is_still_approved_under_1_12_3_and_after_returning(self, home, tmp_path):
        old = old_module(tmp_path)
        st = S.SkillStore(home)
        ok, why = st.save_draft("home-skill", "Archive old logs from a folder", STEPS, "logs")
        assert ok, why
        ok, why = st.approve("home-skill", how="home")
        assert ok, why
        assert st.get("home-skill")["approved_how"] == "home" and st.get("home-skill")["verified"]
        back = old.SkillStore(home)  # the rolled-back app reads the same database and folder
        row = back.get("home-skill")
        assert row["approved_how"] == "home" and row["status"] == "verified" and row["verified"]
        back.search("archive old logs from a folder", "")  # the 1.12.3 run-time sync must not demote it
        again = S.SkillStore(home).get("home-skill")
        assert again["status"] == "verified" and again["approved_how"] == "home" and again["verified"]
