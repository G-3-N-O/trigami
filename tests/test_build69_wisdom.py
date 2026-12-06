"""Build 69 (A4), item 90 and friends: Wisdom steps in at the moment it is needed.

At the start of a task only what fits (nothing for a trivial one); at every failed call the best one or two matches by the real error text;
before a command only a lesson about that program and shape; "Used a lesson" lines; per-run records with whether the next step worked;
ranking by what helped; a lesson that keeps not helping is held back (item 70); the one-time repair of old triggers (item 66); new learned
lessons are global (item 82); and a lookup writes nothing (the counters wait for the end of the run)."""
import hashlib
import json
import sqlite3
import sys
import time
from types import SimpleNamespace

import pytest

from trigami import wisdom as W
from trigami import wisdom_db as db
from trigami import wisdom_tuning as T
from trigami.wisdom import Wisdom, WisdomRun
from trigami.wisdom_index import Matcher

from .gate_helpers import ScriptProvider, call, say
from .test_build64_retrieve import FAIL_LOCKED, OK, AgentCase, fixed_rows, sql

NOW = 1_800_000_000.0
SIG = "permission denied writing the package cache directory"  # a specific signature (the real harness keeps the first error line)
ERR = "error: permission denied writing the package cache directory"
_FULL = "ERROR: no space left: the disk is full on this volume".encode().hex()
FAIL_FULL = f'& "{sys.executable}" -c "import sys; print(bytes.fromhex(\'{_FULL}\').decode()); sys.exit(3)"'


def lesson(i, prog="pip", sig=SIG, problem=None, fix=None, **kw):
    x = {"id": f"L{i:011d}", "scope": "global", "trigger": {"tool": "shell", "program": prog, "signature": sig},
         "wrong": problem or f"pip failed with permission denied writing its cache, number {i}", "works": fix or f"run it from an elevated prompt {i}",
         "created": NOW - 30 * 86400, "last_used": NOW, "source": "retry", "status": "verified", **kw}
    W.sign(x)
    return x


# ---- the on/off data point: "Reply with exactly: onoff-ok" was shown 3 lessons, none applicable --------------------------------
class TestOneLineTask(AgentCase):
    def test_a_one_line_task_gets_no_lessons_even_with_a_bank_of_proven_ones(self):
        self.wisdom._put_many(fixed_rows())  # eight lessons, helped 20 down to 6 times each: "proven"
        p = ScriptProvider(say("onoff-ok"))
        agent, run = self.wired(p, run_id="onoffonoff01")
        agent.run("Reply with exactly: onoff-ok")
        system, user = p.calls[0][0][0]["content"], p.calls[0][0][1]["content"]
        self.assertEqual(user, "Reply with exactly: onoff-ok")
        self.assertNotIn("Past lessons", system)
        self.assertNotIn("fix for", system + user)
        self.assertEqual(run.used, set())
        self.assertEqual(sql(self.home, "SELECT COUNT(*) FROM shown_log"), [(0,)])
        self.assertEqual([e for e in self.events if e[0] == "memory"], [])

    def test_the_block_is_pinned_lessons_only_and_the_old_block_is_one_switch_away(self):
        self.wisdom._put_many(fixed_rows())
        self.assertEqual(WisdomRun(self.wisdom, "proj1", set()).block(), "")
        orig = T.PROVEN_BLOCK
        T.PROVEN_BLOCK = True
        try:
            self.assertIn("fix for alpha number 0", WisdomRun(self.wisdom, "proj1", set()).block())
        finally:
            T.PROVEN_BLOCK = orig

    def test_a_task_a_lesson_clearly_fits_still_gets_it_at_the_start(self):
        self.wisdom._put_many(fixed_rows())
        p = ScriptProvider(say("done"))
        agent, run = self.wired(p, run_id="startstart01")
        agent.run("the invoice export stalls again every night on the billing server")
        self.assertIn("fix for zeta number 5", p.calls[0][0][1]["content"])
        self.assertEqual(run.used, {"f00000000005"})  # the lesson the task's own words fit: recorded as used (and nothing else)
        self.assertTrue([e for e in self.events if e[0] == "memory" and e[1]["message"].startswith("Remembered from an earlier task:")])


# ---- at a failure, and before a command ----------------------------------------------------------------------------------------
class TestAtAFailure(AgentCase):
    def lessons(self):
        a = self.wisdom.add_user("a copy stops because the file is locked by another process", "close the program that holds the file, then copy again",
                                 error="the file is locked by another process")[1]
        b = self.wisdom.add_user("a save stops because the disk is full", "free some space first, then save again", error="no space left: the disk is full on this volume")[1]
        return a, b

    def texts(self, p):
        return [str(m.get("content")) for m in p.calls[-1][0] if m.get("role") == "tool"]

    def test_the_failure_note_wording_the_live_line_the_record_and_the_end_of_run_write(self):
        a, _b = self.lessons()
        p = ScriptProvider(call("shell", command=FAIL_LOCKED), call("shell", command=OK), say("done"))
        agent, run = self.wired(p, run_id="aaaa11112222")
        run.defer_writes = True  # what a real run does: nothing is written until the run ends
        agent.run("ping the server later")
        first = next(t for t in self.texts(p) if "locked by another process" in t)
        self.assertIn("This happened before: a copy stops because the file is locked by another process. What worked: close the program that holds the file, then copy again.", first)
        self.assertTrue(first.index("locked by another process") < first.index(W.TAG))
        lines = [d["message"] for k, d in self.events if k == "memory"]
        self.assertTrue(any(m.startswith("Remembered from an earlier task: a copy stops") and "after a failed step" in m for m in lines), lines)
        got = self.wisdom.get(a["id"])  # written once, when the run ended
        self.assertEqual((got["shown"], got["helped"], got["unhelped"]), (1, 1, 0))
        recs = self.wisdom.run_records("aaaa11112222")
        self.assertEqual(len(recs), 1)
        r = recs[0]
        self.assertEqual((r["kind"], r["id"], r["run_id"], r["when"], r["step"], r["next_ok"]), ("lesson", a["id"], "aaaa11112222", "failure", 1, True))
        self.assertTrue(r["why"].startswith("the same"), r["why"])
        self.assertEqual(sorted(r), sorted(["kind", "id", "name", "run_id", "step", "when", "stage", "why", "mode", "next_ok", "confidence", "at", "record"]))
        self.assertEqual(run.take_uses(), [])  # the agent already took them

    def test_every_failed_call_is_looked_up_not_once_per_kind(self):
        a, b = self.lessons()
        p = ScriptProvider(call("shell", command=FAIL_LOCKED), call("shell", command=FAIL_FULL), call("shell", command=OK), say("done"))
        agent, run = self.wired(p, run_id="bbbb11112222")
        agent.run("ping the server later")
        notes = [t for t in self.texts(p) if W.TAG in t]
        self.assertEqual(len(notes), 2)
        self.assertIn("file is locked", notes[0])
        self.assertIn("free some space", notes[1])
        self.assertEqual({r["id"] for r in self.wisdom.run_records("bbbb11112222")}, {a["id"], b["id"]})

    def test_a_lookup_writes_nothing_until_the_run_ends(self):
        a, _b = self.lessons()
        run = WisdomRun(self.wisdom, "proj1", set())
        run.run_id, run.defer_writes = "cccc11112222", True
        rows = run.lookup(tool="shell", command=FAIL_LOCKED, error="ERROR: the file is locked by another process\nexit code 3", how="retry")
        self.assertEqual([x["id"] for x in rows], [a["id"]])
        self.assertEqual((self.wisdom.get(a["id"])["shown"], sql(self.home, "SELECT COUNT(*) FROM shown_log"), sql(self.home, "SELECT COUNT(*) FROM lesson_run_records")),
                         (0, [(0,)], [(0,)]))
        run.note_call("shell", {"command": OK}, True, "exit code 0")
        run.finish("done")
        self.assertEqual(self.wisdom.get(a["id"])["shown"], 1)
        self.assertEqual(sql(self.home, "SELECT COUNT(*) FROM lesson_run_records"), [(1,)])

    def test_before_a_command_only_a_lesson_about_that_program_and_shape(self):
        x = lesson(1, prog="robocopy", sig="access is denied", problem="robocopy cannot read a system folder because access is denied",
                   fix="copy the project folder only, not system folders")
        self.wisdom._put(x)
        run = WisdomRun(self.wisdom, "proj1", set())
        ids = lambda cmd: [r["id"] for r in run.lookup(tool="shell", command=cmd, how="command")]  # noqa: E731
        self.assertIn(x["id"], ids("robocopy C:\\system\\folder D:\\bak /E"))
        run.shown.clear()
        self.assertNotIn(x["id"], ids("robocopy C:\\notes D:\\bak /E"))  # same program, another shape: not shown before the run of it
        run.shown.clear()
        self.assertNotIn(x["id"], ids("git status system folder"))  # another program


# ---- ranking: what helped, never how often it was shown ------------------------------------------------------------------------
class TestRanking:
    def order(self, *xs, **kw):
        m = Matcher(list(xs), now=NOW)
        rows = m.find(tool="shell", programs={"pip"}, error=ERR, floor=T.FLOOR_FAILURE, second_gap=1.0, limit=10, **kw)
        return [x["id"] for _c, _k, x in rows]

    def test_helped_rate_beats_raw_times_shown(self):
        popular = lesson(1, shown=100, helped=1, unhelped=9)   # the pip PATH lesson: shown a lot, helped once
        useful = lesson(2, shown=4, helped=4, unhelped=0)
        assert self.order(popular, useful)[0] == useful["id"]
        assert self.order(useful, popular)[0] == useful["id"]

    def test_times_shown_alone_never_raises_a_rank(self):
        a, b = lesson(1, shown=0), lesson(2, shown=5000)
        assert self.order(a, b) == [a["id"], b["id"]]
        assert self.order(b, a) == [b["id"], a["id"]]  # order decided by nothing but position: shown is not an input

    def test_a_rate_needs_a_minimum_of_judged_showings_and_a_new_lesson_gets_a_fair_try(self):
        thin = lesson(1, helped=0, unhelped=T.MIN_JUDGED - 1)       # two bad marks: too few to count against it
        new = lesson(2)
        assert self.order(thin, new) == [thin["id"], new["id"]] and self.order(new, thin) == [new["id"], thin["id"]]  # equal footing: position decides
        bad = lesson(3, helped=0, unhelped=T.MIN_JUDGED)            # enough marks, all bad
        assert self.order(bad, new) == [new["id"], bad["id"]]
        great = lesson(4, helped=9, unhelped=1)
        assert self.order(new, great)[0] == great["id"]

    def test_relevance_comes_first_a_popular_lesson_that_does_not_fit_is_never_shown(self):
        other = lesson(1, prog="git", sig="not a git repository", helped=50, unhelped=0)
        fits = lesson(2)
        assert self.order(other, fits) == [fits["id"]]

    def test_recent_help_and_a_matching_version_break_ties(self):
        old, recent = lesson(1, helped=5, unhelped=0), lesson(2, helped=5, unhelped=0, last_helped=NOW - 86400)
        assert self.order(old, recent)[0] == recent["id"]
        m = Matcher([old, lesson(3, helped=5, unhelped=0)], now=NOW)
        rows = m.find(tool="shell", programs={"pip"}, error=ERR, floor=T.FLOOR_FAILURE, second_gap=1.0, limit=10,
                      version_match=lambda x: x["id"] == lesson(3)["id"])
        assert rows[0][2]["id"] == lesson(3)["id"]


# ---- item 70: a lesson that keeps not helping is held back, not shown unchanged -------------------------------------------------
class TestRewriteFlag:
    def test_flagged_after_repeated_marks_stays_approved_and_is_held_back(self, tmp_path):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        x = lesson(1)
        w._put(x)
        for _ in range(T.FLAG_MIN_UNHELPED):
            w.count_result(x["id"], False)
        got = w.get(x["id"])
        assert got["flag"] == "rewrite" and got["status"] == "verified" and W.is_verified(got)  # the approval is untouched
        assert x["id"] not in {c["id"] for c in w.candidates()}
        from trigami.ui import wisdom_api
        assert wisdom_api._marks(got)["needs_rewrite"] is True
        assert w.changes()[0]["kind"] == "flag"
        assert w.restore(x["id"]) and w.get(x["id"])["flag"] == ""  # "Use it again": the marks start over
        assert x["id"] in {c["id"] for c in w.candidates()}

    def test_editing_a_flagged_lesson_is_the_rewrite(self, tmp_path):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        x = lesson(1)
        w._put(x)
        for _ in range(3):
            w.count_result(x["id"], False)
        assert w.edit(x["id"], "pip failed with permission denied on a locked folder", "close the program that holds the folder, then run it again") == ""
        got = w.get(x["id"])
        assert (got["flag"], got["unhelped"]) == ("", 0)

    def test_helped_lessons_are_not_flagged(self, tmp_path):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        x = lesson(1)
        w._put(x)
        for ok in (True, False, True, False, True, False):
            w.count_result(x["id"], ok)
        assert w.get(x["id"])["flag"] == ""


# ---- item 66: the one-time repair ----------------------------------------------------------------------------------------------
class TestRepair:
    def garbled(self, w):
        x = {"id": "69e80b88d892", "scope": "global", "trigger": {"tool": "shell", "program": "--user", "signature": "harness note next the command failed"},
             "wrong": "pip install --user puts the scripts where PATH does not look", "works": "run the tool through python instead of by its script name",
             "tags": "pip path warning", "created": NOW - 86400, "last_used": NOW - 86400, "updated": NOW - 86400, "source": "retry", "status": "verified"}
        W.sign(x)
        w._put(x)
        return x

    def test_the_signed_trigger_is_kept_the_repaired_one_sits_beside_it_and_nothing_reads_as_pending_or_changed(self, tmp_path):
        from trigami import tripwire
        w = Wisdom(tmp_path, clock=lambda: NOW)
        x = self.garbled(w)
        before = w.get(x["id"])
        res = w.repair_triggers(force=True)
        after = w.get(x["id"])
        assert res["repaired"] == 1
        assert after["trigger"] == x["trigger"], "the signed trigger is never rewritten"
        assert after["trigger_fix"] == {"tool": "shell", "program": "pip"}
        assert W.is_verified(after) and W.content_hash(after) == W.content_hash(before)
        assert after["updated"] == before["updated"] and after["approval"] == before["approval"] and after["scope"] == before["scope"]
        assert x["id"] not in tripwire.held(tmp_path, "lesson")
        assert w.counts()["pending"] == 0
        assert x["id"] in {c["id"] for c in w.candidates()}
        assert w.repair_triggers()["already"] is True and w.repair_triggers(force=True)["repaired"] == 0  # once; and nothing left to repair

    def test_the_repaired_lesson_matches_its_real_failure(self, tmp_path):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        x = self.garbled(w)
        w.repair_triggers(force=True)
        run = WisdomRun(w, "p", set())
        # a real failure the lesson is about: the program is pip, the words are the lesson's
        rows = run.lookup(tool="shell", command="pip install --user uvicorn", how="command")
        assert x["id"] in [r["id"] for r in rows]
        run.shown.clear()
        assert x["id"] not in [r["id"] for r in run.lookup(tool="shell", command="git push", how="command")]

    def test_a_flag_program_with_no_known_program_in_the_text_is_dropped_and_a_shell_is_never_inferred(self, tmp_path):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        x = {"id": "ac67c5dd225d", "scope": "global", "trigger": {"tool": "shell", "program": "-compressionlevel", "signature": "categoryinfo objectnotfound compress archive"},
             "wrong": "the built-in archive cmdlet fails in PowerShell when its module cannot load", "works": "use the dotnet compression classes", "created": NOW,
             "last_used": NOW, "source": "retry", "status": "verified"}
        W.sign(x)
        w._put(x)
        w.repair_triggers(force=True)
        assert w.get(x["id"])["trigger_fix"] == {"tool": "shell", "signature": "categoryinfo objectnotfound compress archive"}

    def test_1_12_3_still_opens_the_file_and_its_writes_work(self, tmp_path):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        x = self.garbled(w)
        w.repair_triggers(force=True)
        c = sqlite3.connect(str(db.db_path(tmp_path)))
        try:
            assert c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "2", "the schema version a 1.12.3 build checks is unchanged"
            old_cols = ("id", "problem", "fix", "error", "tags", "scope", "trig", "software", "version", "source", "status", "verified_by", "approval", "user_edited",
                        "pinned", "shown", "helped", "unhelped", "thumbs_up", "thumbs_down", "score", "created", "last_used", "updated", "model", "engine")
            assert c.execute(f"SELECT {', '.join(old_cols)} FROM lessons").fetchall()  # what 1.12.3 reads
            c.execute(f"INSERT INTO lessons({', '.join(old_cols)}) VALUES({', '.join('?' * len(old_cols))})",
                      ("old1", "p", "f", "", "", "global", "{}", "", "", "retry", "pending", "", "", 0, 0, 0, 0, 0, 0, 0, 0, NOW, NOW, NOW, "", ""))
            c.execute("UPDATE lessons SET problem='changed', shown=shown+1 WHERE id='old1'")  # the full-text triggers 1.12.3 relies on still fire
            c.commit()
            assert c.execute("SELECT COUNT(*) FROM lessons_fts WHERE lessons_fts MATCH 'changed'").fetchone()[0] == 1
        finally:
            c.close()

    def test_the_repair_of_2000_old_lessons_is_quick(self, tmp_path):
        from tests import wisdom_synth as S
        w = Wisdom(tmp_path, clock=lambda: NOW)
        rows = S.make_lessons(2000)
        for i, r in enumerate(rows):
            if i % 2:
                r["trigger"] = {"tool": "shell", "program": "--user", "signature": "harness note next the command failed"}
                W.sign(r)
        w._put_many(rows)
        res = w.repair_triggers(force=True)
        print(f"\nfirst-start repair of {len(rows)} lessons: repaired {res['repaired']}, search words filled for {res['terms']}, {res['ms']:.0f} ms")
        assert res["repaired"] == 1000 and res["ms"] < 5000


# ---- item 82 part 1: where a lesson applies ------------------------------------------------------------------------------------
class TestScope:
    def test_a_learned_lesson_is_global_by_default_and_a_machine_one_stays_with_its_machine(self, tmp_path):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        run = WisdomRun(w, "p1", {"box"})
        run.note_call("shell", {"command": "robocopy a b"}, False, "error: the process cannot access the file because it is being used by another process")
        run.note_call("shell", {"command": "robocopy a b /R:1"}, True, "exit code 0")
        assert run.save("robocopy hit a locked file", "pass retry limits").startswith("Saved")
        assert w._bank_view()[0]["scope"] == "global"
        run2 = WisdomRun(w, "p1", {"box"})
        run2.note_call("remote_run", {"host": "box", "command": "robocopy c d"}, False, "error: the process cannot access the file because it is being used by another process")
        run2.note_call("remote_run", {"host": "box", "command": "robocopy c d /R:1"}, True, "exit code 0")
        assert run2.save("a remote copy was blocked by a lock", "wait and retry the remote copy").startswith("Saved")
        assert sorted(x["scope"] for x in w._bank_view()) == ["global", "machine:box"]

    def test_set_scope_signs_a_verified_lesson_again_and_leaves_a_waiting_one_waiting(self, tmp_path):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        ok = lesson(1)
        w._put(ok)
        waiting = lesson(2)
        waiting.update(status="pending", approval="", verified_by="")
        w._put(waiting)
        assert w.set_scope(ok["id"], "project:abc") == ""
        got = w.get(ok["id"])
        assert got["scope"] == "project:abc" and W.is_verified(got)
        assert w.set_scope(waiting["id"], "project:abc") == ""
        got = w.get(waiting["id"])
        assert got["scope"] == "project:abc" and got["status"] == "pending" and got["approval"] == ""  # still waiting for the user's OK
        assert w.set_scope(ok["id"], "global") == "" and W.is_verified(w.get(ok["id"]))
        assert "must be" in w.set_scope(ok["id"], "everywhere") and w.set_scope("nope", "global") == "No such lesson."

    def test_set_scope_refuses_a_lesson_held_by_the_tripwire(self, tmp_path, monkeypatch):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        x = lesson(1)
        w._put(x)
        monkeypatch.setattr(W, "_held_lessons", lambda home: {x["id"]: "changed outside"})
        assert "on hold" in w.set_scope(x["id"], "project:abc")
        assert w.get(x["id"])["scope"] == "global"

    def test_a_global_save_finds_an_older_project_twin_instead_of_duplicating_it(self, tmp_path):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        trig = {"tool": "shell", "program": "robocopy", "signature": "locked"}
        assert w.add(scope="project:old", trigger=trig, wrong="robocopy hit a lock", works="pass retry limits", source="retry")[0] == ""
        why, got = w.add(scope="global", trigger=trig, wrong="robocopy hit a lock", works="pass retry limits", source="retry")
        assert why == "" and len(w._bank_view()) == 2 and got["scope"] == "global"  # review L2: the twin of ANOTHER project is not touched
        why, got = w.add(scope="global", trigger=trig, wrong="robocopy hit a lock", works="pass retry limits", source="retry", project="old")
        assert why == "" and len(w._bank_view()) == 2 and got["scope"] == "project:old"  # the project it was learned in: found, not duplicated


# ---- per-run records: lessons and skills in one list ----------------------------------------------------------------------------
class TestRunRecords:
    def test_one_list_with_lessons_and_skills_in_the_same_shape(self, tmp_path):
        from trigami.skills import SkillStore
        from trigami.ui import wisdom_api
        w = Wisdom(tmp_path, clock=lambda: NOW)
        x = lesson(1)
        w._put(x)
        run = WisdomRun(w, "p", set())
        run.run_id = "dddd11112222"
        run.lookup(tool="shell", command="pip install x", error=ERR, how="retry")  # the call that just failed was step 1
        run.note_call("shell", {"command": "pip install x"}, False, ERR)
        run.note_call("shell", {"command": "pip install x --user"}, True, "exit code 0")  # the step after it worked
        SkillStore(tmp_path).add_run_record("dddd11112222", "tidy-logs", step=0, when="start", why="matched 4 words", mode="loaded")
        code, out = wisdom_api.get_run_used(SimpleNamespace(home=tmp_path), None, "dddd11112222")
        assert code == 200 and (out["lessons"], out["skills"]) == (1, 1)
        kinds = {r["kind"]: r for r in out["used"]}
        assert set(kinds) == {"lesson", "skill"}
        want = {"kind", "id", "name", "run_id", "step", "when", "why", "mode", "next_ok"}
        assert want <= set(kinds["lesson"]) and want <= set(kinds["skill"])
        assert kinds["lesson"]["when"] == "failure" and kinds["lesson"]["next_ok"] is True and kinds["lesson"]["why"]
        assert out["used"][0]["kind"] == "skill"  # step 0 (the start) comes before step 1
        with pytest.raises(Exception):
            wisdom_api.get_run_used(SimpleNamespace(home=tmp_path), None, "../x")

    def test_the_step_judging_tells_the_skills_side_too(self, tmp_path):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        run = WisdomRun(w, "p", set())
        seen = []
        run.skills = SimpleNamespace(note_step=lambda ok: seen.append(ok))
        run.note_call("shell", {"command": "pip install x"}, False, "error: boom")
        run.note_call("shell", {"command": "pip install y"}, True, "exit code 0")
        assert seen == [False, True]

    def test_private_runs_leave_no_record(self, tmp_path):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        w._put(lesson(1))
        run = WisdomRun(w, "p", set(), private=True)
        run.run_id = "eeee11112222"
        rows = run.lookup(tool="shell", command="pip install x", error=ERR, how="retry")
        run.finish("done")
        assert rows and w.run_records("eeee11112222") == []


# ---- the card line facts -----------------------------------------------------------------------------------------------------
class TestCardFacts(AgentCase):
    def test_used_saved_and_waiting_are_whole_numbers(self):
        self.wisdom.add_user("a copy stops because the file is locked by another process", "close the program that holds the file, then copy again",
                             error="the file is locked by another process")
        p = ScriptProvider(call("shell", command=FAIL_LOCKED), call("shell", command=OK), say("done"))
        agent, run = self.wired(p, run_id="ffff11112222")
        agent.run("ping the server later")
        facts = agent._card_facts()
        self.assertEqual(facts["wisdom_used"], 1)
        self.assertEqual((facts["wisdom_saved"], facts["skills_used"]), (0, 0))
        self.assertIsInstance(facts["waiting"], int)
        self.assertEqual((facts["fallback_failed"], facts["tidied"]), ("", []))


# ---- the counters written at the end of a run touch nothing the tripwire hashes or counts -------------------------------------------
class TestTripwireStaysQuiet(AgentCase):
    def test_a_full_deferred_run_leaves_the_tripwire_with_nothing_to_say(self):
        from trigami import tripwire
        a = self.wisdom.add_user("a copy stops because the file is locked by another process", "close the program that holds the file, then copy again",
                                 error="the file is locked by another process")[1]
        tripwire.scan(self.home)  # what start-up does once
        p = ScriptProvider(call("shell", command=FAIL_LOCKED), call("shell", command=OK), say("done"))
        agent, run = self.wired(p, run_id="abab11112222")
        run.defer_writes = True
        agent.run("ping the server later")
        self.assertEqual(self.wisdom.get(a["id"])["helped"], 1)  # the counters really were written
        out = tripwire.scan(self.home)
        self.assertEqual((out["items"], out["older"], out["restore"]), ([], False, False))
        self.assertNotIn(a["id"], tripwire.held(self.home, "lesson"))
        self.assertEqual(self.wisdom.get(a["id"])["updated"], a["updated"])  # a counter bump is not an edit

    def test_a_flag_is_a_tracked_write_and_leaves_nothing_held(self):
        from trigami import tripwire
        x = lesson(1)
        self.wisdom._put(x)
        tripwire.scan(self.home)
        for _ in range(T.FLAG_MIN_UNHELPED):
            self.wisdom.count_result(x["id"], False)
        self.assertEqual(self.wisdom.get(x["id"])["flag"], "rewrite")
        out = tripwire.scan(self.home)
        self.assertEqual((out["items"], out["older"]), ([], False))


class TestNewRun(AgentCase):
    def test_a_second_run_on_the_same_object_starts_its_counts_over(self):
        self.wisdom._put_many(fixed_rows())
        run = WisdomRun(self.wisdom, "proj1", set())
        run.new_run("run-one")
        run.question_note("the invoice export stalls again every night on the billing server")
        self.assertEqual(len(run.used), 1)
        run.new_run("run-two")
        self.assertEqual((run.run_id, run.used, run.shown, run.calls), ("run-two", set(), set(), 0))


# ---- the scope change is a local-screen act ---------------------------------------------------------------------------------
class TestScopeRoute:
    def env(self, tmp_path, monkeypatch, remote):
        from trigami.ui import wisdom_api as api
        w = Wisdom(tmp_path, clock=lambda: NOW)
        x = lesson(1)
        w._put(x)
        app = SimpleNamespace(home=tmp_path, workspace=tmp_path, bus=None)
        monkeypatch.setattr("trigami.ui.remote_api._is_remote_request", lambda a: remote)
        monkeypatch.setattr("trigami.ui.localaccess.physically_remote", lambda a: remote)
        monkeypatch.setattr(api, "_audit", lambda *a, **k: None)
        return api, app, w, x

    def test_a_remote_request_is_refused_and_nothing_changes(self, tmp_path, monkeypatch):
        from trigami.ui.store import ApiError
        api, app, w, x = self.env(tmp_path, monkeypatch, remote=True)
        with pytest.raises(ApiError):
            api.post_edit(app, None, {"id": x["id"], "scope": "project"})
        assert w.get(x["id"])["scope"] == "global"

    def test_from_this_computers_screen_it_narrows_and_widens_and_the_lesson_stays_approved(self, tmp_path, monkeypatch):
        api, app, w, x = self.env(tmp_path, monkeypatch, remote=False)
        code, out = api.post_edit(app, None, {"id": x["id"], "scope": "project"})
        assert code == 200 and out["scope"].startswith("project:") and W.is_verified(w.get(x["id"]))
        view = api._view(w.get(x["id"]))
        assert view["only_project"] is True
        code, out = api.post_edit(app, None, {"id": x["id"], "scope": "global"})
        assert out["scope"] == "global" and W.is_verified(w.get(x["id"]))
