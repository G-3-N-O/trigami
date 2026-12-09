"""Build 64 (1.11.0), worker C: retrieval and prompt assembly.

The version rule, the question search, the pinned block, the constant system prompt, the guided retry, the shown log and run
record, `recall` left out of MCP and job sessions, and the milestone: a lesson saved for one version of a program is found
again, in other words, after a restart, and only when the version fits. conftest.py patches a test key into
trigami.wisdom._KEY, so nothing here touches the OS secret store."""
import os
import re
import statistics
import sys
import tempfile
import time
import unittest
from pathlib import Path

import pytest

from trigami import wisdom as W
from trigami import wisdom_retrieve as R
from trigami.config import Settings
from trigami.registry import ModelEntry
from trigami.session import open_session
from trigami.wisdom import Wisdom, WisdomRun

from .gate_helpers import GateCase, ScriptProvider, call, say

NOW = 1_800_000_000.0
LIMIT_MS = 60 if os.environ.get("CI") else 25  # p95 limit; a shared 2-core CI runner measured 26 ms where a developer machine gets 7 to 16
_MSG = "ERROR: the file is locked by another process".encode().hex()  # hex, so the command text itself shares no words with the lesson
FAIL_LOCKED = f'& "{sys.executable}" -c "import sys; print(bytes.fromhex(\'{_MSG}\').decode()); sys.exit(3)"'
OK = f'& "{sys.executable}" -c "pass"'
REPO = Path(__file__).resolve().parents[1]


def sql(home: Path, query: str, *args):
    from trigami import wisdom_db as db
    c = db.connect(home)
    try:
        return [tuple(r) for r in c.execute(query, args).fetchall()]
    finally:
        c.close()


@pytest.fixture
def w(tmp_path):
    return Wisdom(tmp_path, clock=lambda: NOW)


# ---- versions ----------------------------------------------------------------------------------------------------------
class TestVersions:
    def test_versions_in(self):
        assert R.versions_in("Python 3.13.1 on Windows 11") == {"python": "3.13.1", "windows": "11"}
        assert R.versions_in("robocopy hangs") == {}
        assert R.versions_in("run it with node 22 or Node.js v22.1") == {"node": "22"}  # the first mention wins
        assert R.versions_in("python3.13 broke") == {"python": "3.13"}
        assert R.versions_in("pip-24.0 failed at step 3 on line 12, port 8080, win32 x86") == {"pip": "24.0"}
        assert R.versions_in(None) == {}

    def test_version_rule_by_the_entrys_precision(self):
        entry = {"software": "python", "version": "3.13"}
        assert R.version_ok(entry, {"python": "3.13.1"}) == (True, "")
        assert R.version_ok(entry, {"python": "3.13"}) == (True, "")
        assert R.version_ok(entry, {"python": "3.12"})[0] is False
        assert R.version_ok(entry, {"python": "3.12.4"})[0] is False
        assert R.version_ok(entry, {}) == (True, "(for python 3.13)")  # unknown: kept, and the line says what it is for
        assert R.version_ok(entry, {"node": "22"}) == (True, "(for python 3.13)")
        assert R.version_ok({"software": "python", "version": "3.13.2"}, {"python": "3.13"}) == (True, "(for python 3.13.2)")
        assert R.version_ok({"software": "python", "version": "3.13.2"}, {"python": "3.13.1"})[0] is False
        assert R.version_ok({"software": "robocopy", "version": ""}, {"python": "3.12"}) == (True, "")
        assert R.version_ok({"software": "", "version": ""}, None) == (True, "")


# ---- the per-question search -------------------------------------------------------------------------------------------
class TestSearchBeforeAnswer:
    def test_a_reworded_question_finds_the_lesson_by_tags_and_synonyms(self, w):
        w.add_user("robocopy hangs on a locked file", "pass /R:1 /W:1 so it gives up on the locked file", tags="copy stuck")
        w.add_user("the printer queue is full", "clear the spooler folder and restart the spooler service")
        got = R.search_before_answer(w, "my copy command freezes when a file is in use", "p", set(), {})
        assert [x["fix"][:12] for x in got] == ["pass /R:1 /W"]
        assert R.search_before_answer(w, "xcopy is hung on a locked file", "p", set(), {})  # the synonym map alone: xcopy, hung, locked

    def test_an_unrelated_question_adds_nothing(self, w):
        w.add_user("robocopy hangs on a locked file", "pass /R:1 /W:1", tags="copy stuck")
        for q in ("what is the weather in Paris and how do I bake bread", "write a haiku about autumn", "", "   "):
            assert R.search_before_answer(w, q, "p", set(), {}) == []

    def test_at_most_three_lessons_and_500_tokens_and_none_already_shown(self, w):
        for i in range(8):
            w.add_user(f"the nightly export job {i} stalls on the network share", f"map the share first and retry export job {i} " + "x" * 200)
        got = R.search_before_answer(w, "nightly export job stalls on the network share", "p", set(), {})
        assert len(got) == 3
        assert sum(W.tokens_of(W.Wisdom.line(x)) + 1 for x in got) <= 500
        skip = {x["id"] for x in got}
        again = R.search_before_answer(w, "nightly export job stalls on the network share", "p", set(), {}, "", skip)
        assert len(again) == 3 and not skip & {x["id"] for x in again}
        tight = R.search_before_answer(w, "nightly export job stalls on the network share", "p", set(), {}, max_tokens=160)
        assert 0 < len(tight) < 3 and sum(W.tokens_of(W.Wisdom.line(x)) + 1 for x in tight) <= 160

    def test_pending_and_out_of_scope_lessons_are_not_found(self, w):
        w.add_user("the nightly export job stalls on the share", "map the share first", scope="project:other")
        x = {"id": "pend00000001", "scope": "global", "trigger": {}, "wrong": "the nightly export job stalls on the share", "works": "map it",
             "created": NOW, "source": "retry", "status": "pending"}
        w._put_many([x])
        assert R.search_before_answer(w, "nightly export job stalls on the share", "p", set(), {}) == []

    def test_the_version_rule_applies(self, w):
        w.add_user("pytest cannot import the package after the upgrade", "reinstall the package into the new environment", software="python",
                   version="3.13", tags="tests import module")
        q = "after upgrading, my tests cannot import the package"
        assert [x["vnote"] for x in R.search_before_answer(w, q, "p", set(), {})] == ["(for python 3.13)"]
        assert [x["vnote"] for x in R.search_before_answer(w, q, "p", set(), {"python": "3.13.1"})] == [""]
        assert R.search_before_answer(w, q, "p", set(), {"python": "3.12.4"}) == []

    def test_milestone_a_saved_fix_is_found_again_after_a_restart_in_other_words_and_only_for_its_version(self, tmp_path):
        first = Wisdom(tmp_path)
        reason, lesson = first.add_user("pytest cannot import the package after the upgrade", "reinstall the package into the new environment",
                                        software="python", version="3.13", tags="tests import module")
        assert reason == "" and lesson["status"] == "verified"
        again = Wisdom(tmp_path)  # a restart: nothing is carried over but the database
        q = "after upgrading everything, the tests cannot import my package any more"
        assert len(R.search_before_answer(again, q, "p", set(), R.versions_in(q))) == 1
        q313 = q + " (Python 3.13.1)"
        assert len(R.search_before_answer(again, q313, "p", set(), R.versions_in(q313))) == 1
        q312 = q + " (Python 3.12)"
        assert R.search_before_answer(again, q312, "p", set(), R.versions_in(q312)) == []
        run = WisdomRun(again, "p", set())
        run.run_id = "aaaaaaaaaaaa"
        note = run.question_note(q312)
        assert note == ""  # through the run as well
        run2 = WisdomRun(again, "p", set())
        assert "(for python 3.13)" in run2.question_note(q) and W.TAG in run2.question_note.__self__.note([lesson])

    def test_lookup_speed_at_2000_lessons(self, tmp_path):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        words = "disk network printer driver backup service folder registry update firewall cache token queue mount share cable".split()
        rows = []
        for i in range(2000):
            a, b, c = words[i % 15], words[(i * 7 + 3) % 15], words[(i * 11 + 5) % 15]
            x = {"id": f"s{i:011d}", "scope": "global", "trigger": {"keywords": [f"kw{i}"]}, "wrong": f"{a} {b} problem number {i} with {c}",
                 "works": f"restart the {a} then check the {c} setting {i}", "created": NOW, "last_used": NOW, "source": "retry",
                 "tags": f"{b} {c}"}
            W.sign(x)
            rows.append(x)
        w._put_many(rows)
        assert w.counts()["learned"] == 2000
        questions = [f"my {words[i % 15]} and {words[(i * 3 + 1) % 15]} keep failing, what should I do about {words[(i * 5) % 15]}" for i in range(60)]
        R.search_before_answer(w, questions[0], "p", set(), {})  # warm: the first call of the process checks signatures
        def measure(fn) -> tuple[float, float]:
            """(median, p95) in ms of the best of up to six rounds of 60 calls: a loaded test machine (many workers) must not fail it."""
            best = None
            for _ in range(6):
                times = []
                for i in range(60):
                    t0 = time.perf_counter()
                    fn(i)
                    times.append((time.perf_counter() - t0) * 1000)
                got = (statistics.median(times), sorted(times)[int(len(times) * 0.95) - 1])
                best = got if best is None or got[1] < best[1] else best
                if best[1] < LIMIT_MS:
                    break  # one quiet round is proof enough; a real slowdown never gets a quiet round
            return best

        med, p95 = measure(lambda i: R.search_before_answer(w, questions[i], "p", set(), {}))
        print(f"\nsearch_before_answer at 2000 lessons: median {med:.1f} ms, p95 {p95:.1f} ms")
        assert p95 < LIMIT_MS
        run = WisdomRun(w, "p", set())
        run.lookup(tool="shell", command="restart disk service")  # first call reads the candidates once
        med2, p95b = measure(lambda i: run.lookup(tool="shell", command=f"net use {words[i % 15]} {words[(i + 4) % 15]}", strong_only=True))
        print(f"WisdomRun.lookup (trigger match plus search) at 2000 lessons: median {med2:.1f} ms, p95 {p95b:.1f} ms")
        assert p95b < LIMIT_MS


# ---- the block, the system prompt and the first user message -------------------------------------------------------------
def fixed_rows(extra: list[dict] | None = None) -> list[dict]:
    """Eight verified lessons with fixed ids and scores: the top five go in the block, the other three are found by search."""
    rows = []
    topics = ["alpha printer spooler jam", "beta backup tape rewind", "gamma database lock timeout", "delta router firmware flash",
              "epsilon camera driver crash", "zeta invoice export stalls", "eta calendar sync loop", "theta thermostat pairing fails"]
    for i, t in enumerate(topics):
        x = {"id": f"f{i:011d}", "scope": "global", "trigger": {"keywords": [f"zz{i}"]}, "wrong": t, "works": f"fix for {t.split()[0]} number {i}",
             "created": NOW, "last_used": NOW, "source": "retry", "helped": 20 - i * 2}
        W.rescore(x)
        W.sign(x)
        rows.append(x)
    return rows + (extra or [])


class AgentCase(GateCase):
    def setUp(self):
        super().setUp()
        self._home = tempfile.TemporaryDirectory()
        self.addCleanup(self._home.cleanup)
        self.home = Path(self._home.name)
        self.wisdom = Wisdom(self.home)

    def wired(self, provider, wisdom=None, run_id="abcdef012345", **kw):
        agent = self.agent(provider, **kw)
        run = WisdomRun(wisdom or self.wisdom, "proj1", set())
        agent.wisdom_run = run
        agent.run_id = run_id
        agent.executor.toolbox.specs["save_lesson"] = W.tool_spec(run)
        return agent, run


class BlockAndPromptTests(AgentCase):
    def test_the_system_prompt_is_byte_identical_for_two_different_questions(self):
        homes = []
        for _ in range(2):
            t = tempfile.TemporaryDirectory()
            self.addCleanup(t.cleanup)
            wis = Wisdom(Path(t.name))
            wis._put_many(fixed_rows())
            homes.append(wis)
        p1, p2 = ScriptProvider(say("done")), ScriptProvider(say("done"))
        a1, _ = self.wired(p1, homes[0])
        a2, _ = self.wired(p2, homes[1])
        a1.tool_groups = a2.tool_groups = False  # 2.0.0: the per-run tool list follows the task; this test is about the lessons block
        a1.run("the invoice export stalls again every night on the billing server")
        a2.run("the theta thermostat pairing fails again in the hallway")
        s1, s2 = p1.calls[0][0][0]["content"], p2.calls[0][0][0]["content"]
        self.assertEqual(s1, s2)
        self.assertNotIn("fix for alpha number 0", s1)  # build 69: the frozen block holds pinned lessons only; nothing unrelated is put in every task
        self.assertNotIn("fix for zeta number 5", s1)  # a lesson only the question finds is not
        self.assertNotIn("fix for theta number 7", s2)
        u1, u2 = p1.calls[0][0][1]["content"], p2.calls[0][0][1]["content"]
        self.assertTrue(u1.startswith("the invoice export stalls again every night on the billing server\n\n" + W.TAG))
        self.assertIn("fix for zeta number 5", u1)
        self.assertNotIn("fix for theta number 7", u1)
        self.assertTrue(u2.startswith("the theta thermostat pairing fails again in the hallway\n\n" + W.TAG))
        self.assertIn("fix for theta number 7", u2)
        self.assertIn(W.LABEL, u1)

    def test_the_same_home_two_questions_system_prompt_unchanged(self):
        self.wisdom._put_many(fixed_rows())
        outs = []
        for q in ("the invoice export stalls again", "my thermostat pairing fails"):
            p = ScriptProvider(say("done"))
            agent, _ = self.wired(p)
            agent.tool_groups = False  # 2.0.0: the per-run tool list follows the task; this test is about the lessons block
            agent.run(q)
            outs.append(p.calls[0][0][0]["content"])
        self.assertEqual(outs[0], outs[1])

    def test_an_unrelated_task_adds_nothing_to_the_user_message(self):
        self.wisdom._put_many(fixed_rows())
        p = ScriptProvider(say("done"))
        agent, _ = self.wired(p)
        agent.run("write a haiku about autumn")
        self.assertEqual(p.calls[0][0][1]["content"], "write a haiku about autumn")

    def test_pinned_lessons_are_always_in_the_block_first_and_within_the_budget(self):
        rows = fixed_rows()
        self.wisdom._put_many(rows)
        pinned = [rows[7]["id"], rows[6]["id"]]  # the two lowest scores
        for lid in pinned:
            self.assertEqual(self.wisdom.pin(lid, True), "")
        run = WisdomRun(self.wisdom, "proj1", set())
        text = run.block()
        lines = text.splitlines()[1:]
        self.assertEqual(len(lines), 2)  # build 69: the 2 pins (the "top 5 proven" lessons are no longer in every prompt)
        self.assertIn("fix for theta number 7", lines[0] + lines[1])
        self.assertIn("fix for eta number 6", lines[0] + lines[1])
        self.assertLessEqual(sum(W.tokens_of(x) + 1 for x in lines[:2]), W.PIN_TOKENS)
        self.assertLessEqual(run.tokens, W.RUN_TOKENS)
        self.assertEqual(run.block_ids[:2], [x for x in run.block_ids if x in pinned])

    def test_ten_pins_at_most_and_the_block_never_goes_over_the_pin_budget(self):
        rows = [dict(x, id=f"p{i:011d}") for i, x in enumerate(fixed_rows() * 2)]
        for i, x in enumerate(rows):
            x["id"] = f"p{i:011d}"
            W.sign(x)
        self.wisdom._put_many(rows)
        results = [self.wisdom.pin(x["id"], True) for x in rows[:12]]
        self.assertEqual(results[:10], [""] * 10)
        self.assertIn("At most 10", results[10])
        block = WisdomRun(self.wisdom, "proj1", set()).block().splitlines()[1:]
        self.assertEqual(len(block), 10)  # build 69: pins only
        self.assertLessEqual(sum(W.tokens_of(x) + 1 for x in block[:10]), W.PIN_TOKENS)

    def test_the_block_without_pins_is_empty(self):
        # build 69 (item 90): "Reply with exactly: onoff-ok" was shown three lessons that did not apply; with no pins the block is empty
        self.wisdom._put_many(fixed_rows())
        run = WisdomRun(self.wisdom, "proj1", set())
        self.assertEqual(run.block(), "")
        self.assertEqual(run.shown, set())


class ShownLogAndRunTests(AgentCase):
    def test_shown_log_rows_for_top_pin_search_command_and_ladder(self):
        rows = fixed_rows()
        rows.append({"id": "cmd000000001", "scope": "global", "trigger": {"tool": "shell", "program": "robocopy"}, "wrong": "robocopy hangs on a locked file",
                     "works": "pass /R:1 /W:1", "created": NOW, "source": "retry", "helped": 0})
        rows.append({"id": "lad000000001", "scope": "global", "trigger": {"tool": "shell", "program": "xcopy"}, "wrong": "xcopy stops on a read only file",
                     "works": "pass /R", "created": NOW, "source": "retry", "helped": 0})
        for x in rows[8:]:
            W.sign(x)
        self.wisdom._put_many(rows)
        self.wisdom.pin(rows[7]["id"], True)
        run = WisdomRun(self.wisdom, "proj1", set())
        run.run_id = "feedfacecafe"
        run.block()
        self.assertIn("fix for zeta number 5", run.question_note("the invoice export stalls again every night on the billing server"))
        self.assertIn("cmd000000001", [x["id"] for x in run.lookup(tool="shell", command="robocopy a b hangs on a locked file", strong_only=True)])
        self.assertEqual([x["id"] for x in run.lookup(tool="shell", command="xcopy a b", error="", how="ladder")], ["lad000000001"])
        how = dict((lid, h) for lid, h in sql(self.home, "SELECT lesson_id, how FROM shown_log WHERE run_id=?", "feedfacecafe"))
        self.assertEqual(how[rows[7]["id"]], "pin")
        self.assertNotIn(rows[0]["id"], how)  # build 69: no "top" block any more
        self.assertEqual(how[rows[5]["id"]], "search")
        self.assertEqual(how["cmd000000001"], "command")
        self.assertEqual(how["lad000000001"], "ladder")

    def test_nothing_is_logged_in_private_mode_or_without_a_run_id(self):
        self.wisdom._put_many(fixed_rows())
        run = WisdomRun(self.wisdom, "proj1", set(), private=True)
        run.run_id = "feedfacecafe"
        run.block()
        run.finish()
        self.assertEqual(sql(self.home, "SELECT * FROM shown_log"), [])
        self.assertEqual(sql(self.home, "SELECT * FROM runs"), [])
        run2 = WisdomRun(self.wisdom, "proj1", set())
        run2.block()
        run2.finish()
        self.assertEqual(sql(self.home, "SELECT * FROM shown_log"), [])

    def test_the_run_record_first_try_and_the_run_id_is_the_agents(self):
        p = ScriptProvider(call("shell", command=OK), say("done"))
        agent, _ = self.wired(p, run_id="111111111111")
        agent.run("do a thing")
        p2 = ScriptProvider(call("shell", command=FAIL_LOCKED), call("shell", command=OK), say("done"))
        agent2, _ = self.wired(p2, run_id="222222222222")
        agent2.run("do another thing")
        rows = {r[0]: r[1:] for r in sql(self.home, "SELECT run_id, project, first_try, tainted FROM runs")}
        self.assertEqual(rows["111111111111"], ("proj1", 1, 1))  # python -c, and python named by path, are never clean
        self.assertEqual(rows["222222222222"], ("proj1", 0, 1))  # its command ran inline Python, which the allowlist does not know
        self.assertEqual(self.wisdom.first_try_share(7)["runs"], 2)

    def test_an_agent_without_a_run_id_makes_one_and_it_is_twelve_hex(self):
        p = ScriptProvider(say("done"))
        agent, run = self.wired(p, run_id="")
        agent.run("hello")
        self.assertRegex(run.run_id, r"^[0-9a-f]{12}$")
        self.assertEqual([r[0] for r in sql(self.home, "SELECT run_id FROM runs")], [run.run_id])

    def test_the_runner_hands_its_run_id_to_the_agent_and_to_the_saved_turn(self):
        src = (REPO / "trigami" / "ui" / "runner.py").read_text(encoding="utf-8")
        self.assertIn("agent.run_id = run_id", src)  # the same value is summary["run"], which ChatBook.finish saves as the turn's run_id
        self.assertIn('"run": run_id', src)
        self.assertIn('str(summary.get("run") or "")', (REPO / "trigami" / "ui" / "chats.py").read_text(encoding="utf-8"))


class GuidedRetryTests(AgentCase):
    def lesson(self):
        self.wisdom._put_many(fixed_rows())  # five better-scored lessons fill the block, so this one is found only by its error
        reason, x = self.wisdom.add_user("a copy stops because the file is locked by another process",
                                         "close the program that holds the file, then copy again", error="the file is locked by another process")
        self.assertEqual(reason, "")
        return x

    def tool_texts(self, p):
        return [str(m.get("content")) for m in p.calls[-1][0] if m.get("role") == "tool"]  # the last request holds every result once

    def test_one_guided_retry_per_signature_and_the_next_call_is_judged_helped(self):
        x = self.lesson()
        p = ScriptProvider(call("shell", command=FAIL_LOCKED), call("shell", command=OK), say("done"))
        agent, run = self.wired(p, run_id="aaaa11112222")
        agent.run("ping the server later")  # a task the question search finds nothing for: only the error finds the lesson
        first = next(t for t in self.tool_texts(p) if "locked by another process" in t)
        self.assertIn(W.TAG, first)
        self.assertIn("close the program that holds the file", first)
        self.assertTrue(first.index("locked by another process") < first.index(W.TAG))  # the note follows the real error
        got = self.wisdom.get(x["id"])
        self.assertEqual((got["shown"], got["helped"], got["unhelped"]), (1, 1, 0))
        self.assertEqual(sql(self.home, "SELECT how FROM shown_log WHERE run_id='aaaa11112222' AND lesson_id=?", x["id"]), [("retry",)])

    def test_a_second_failure_of_the_same_kind_gets_no_second_note_and_counts_unhelped(self):
        x = self.lesson()
        p = ScriptProvider(call("shell", command=FAIL_LOCKED), call("shell", command=FAIL_LOCKED), call("shell", command=FAIL_LOCKED), say("done"))
        agent, run = self.wired(p, run_id="bbbb11112222")
        agent.run("ping the server later")
        notes = [t for t in self.tool_texts(p) if W.TAG in t]
        self.assertEqual(len(notes), 1)
        got = self.wisdom.get(x["id"])
        self.assertEqual((got["shown"], got["helped"], got["unhelped"]), (1, 0, 1))  # judged once, by the next call of the tool
        self.assertEqual(run.failed_calls, 3)

    def test_the_failing_call_itself_is_not_judged_and_nothing_matches_means_no_note(self):
        p = ScriptProvider(call("shell", command=FAIL_LOCKED), say("done"))
        agent, run = self.wired(p)
        agent.run("ping the server later")
        self.assertFalse([t for t in self.tool_texts(p) if W.TAG in t])

    def test_the_note_is_not_part_of_the_error_the_ladder_and_lessons_see(self):
        self.lesson()
        p = ScriptProvider(call("shell", command=FAIL_LOCKED), say("done"))
        agent, run = self.wired(p)
        agent.run("ping the server later")
        self.assertNotIn("close the program that holds the file", run.last["error"])
        self.assertNotIn(W.TAG, "".join(run.untrusted))


# ---- recall is not offered where the answer may go to a cloud model ------------------------------------------------------
class RecallFlagTests(unittest.TestCase):
    def session(self, **kw):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        (root / "ws").mkdir()
        entry = ModelEntry(name="m", base_url="http://127.0.0.1:9/v1")
        s = open_session(entry=entry, registry={"m": entry}, reg_path=root / "models.toml", workspace=root / "ws", home=root / "home",
                         settings=Settings(), confirm=lambda t, a, r: False, fallback=False, **kw)
        self.addCleanup(s.close)
        return s

    def test_recall_is_in_a_normal_session_and_out_when_asked(self):
        self.assertIn("recall", self.session().toolbox.specs)
        self.assertNotIn("recall", self.session(recall=False).toolbox.specs)

    def test_the_mcp_worker_and_the_job_sessions_ask_for_no_recall(self):
        for rel, count in (("trigami/mcpserver/engine.py", 2), ("trigami/job/cli.py", 1)):
            src = (REPO / rel).read_text(encoding="utf-8")
            self.assertEqual(len(re.findall(r"open_session\(", src)), count, rel)
            self.assertEqual(src.count("recall=False"), count, rel)
        runner = (REPO / "trigami" / "ui" / "runner.py").read_text(encoding="utf-8")
        self.assertEqual(runner.count("recall=False"), 2)  # the job loop's two _build calls
        self.assertIn("recall=recall,", runner)


class FrozenBlockRuleTests(AgentCase):
    """Build 64 follow-up: the version rule and the track-record rule apply to the frozen block."""

    def milestone_bank(self, helped: int):
        reason, x = self.wisdom.add_user("importing the distutils package (for example for strtobool) fails on Python 3.12, where it was removed",
                                         "do not import distutils; write the yes/no word mapping yourself", software="python", version="3.12",
                                         tags="strtobool yes no boolean parse flag")
        self.assertEqual(reason, "")
        for _ in range(helped):
            self.wisdom.count_result(x["id"], True)
        return x

    def prompt(self, task):
        p = ScriptProvider(say("done"))
        agent, _ = self.wired(p)
        agent.run(task)
        return p.calls[0][0][0]["content"], p.calls[0][0][1]["content"]

    def test_one_lesson_bank_right_version_shown_other_version_nowhere(self):
        self.milestone_bank(helped=1)  # a proven lesson: it is in the frozen block
        system, user = self.prompt("In my Python 3.12 project I need a helper that maps yes and no answers to booleans")
        self.assertIn("write the yes/no word mapping yourself", system + user)
        system, user = self.prompt("In my Python 3.11 project I need a helper that maps yes and no answers to booleans")
        self.assertNotIn("distutils", system + user)

    def test_unproven_one_lesson_bank_is_found_by_the_question_only_and_never_for_another_version(self):
        self.milestone_bank(helped=0)
        system, user = self.prompt("In my Python 3.12 project I need a helper that maps yes and no answers to booleans")
        self.assertNotIn("distutils", system)
        self.assertIn("write the yes/no word mapping yourself", user)
        system, user = self.prompt("In my Python 3.11 project I need a helper that maps yes and no answers to booleans")
        self.assertNotIn("distutils", system + user)

    def test_the_block_holds_pinned_lessons_only(self):
        # build 69 (item 90): a proven lesson is no longer put in every task; it is found when it fits (see T.PROVEN_BLOCK)
        a = self.wisdom.add_user("the first problem here", "the first fix works")[1]
        b = self.wisdom.add_user("the second problem here", "the second fix works")[1]
        c = self.wisdom.add_user("the third problem here", "the third fix works")[1]
        self.wisdom.count_result(b["id"], True)
        self.wisdom.pin(c["id"], True)
        text = WisdomRun(self.wisdom, "proj1", set()).block()
        self.assertNotIn("first fix", text)
        self.assertNotIn("second fix", text)
        self.assertIn("third fix", text)

    def test_a_proven_lesson_with_a_negative_score_is_not_in_the_block(self):
        b = self.wisdom.add_user("the second problem here", "the second fix works")[1]
        self.wisdom.count_result(b["id"], True)
        for _ in range(4):
            self.wisdom.count_result(b["id"], False)
        self.assertNotIn("second fix", WisdomRun(self.wisdom, "proj1", set()).block())

    def test_the_starter_pack_is_match_only(self):
        self.assertEqual(WisdomRun(self.wisdom, "proj1", {"box"}).block(), "")  # even for a run that uses other machines
        run = WisdomRun(self.wisdom, "proj1", set())
        self.assertIn("builtin:robocopy", [x["id"] for x in run.lookup(tool="shell", command="robocopy a b", strong_only=True)])


class TinyWindowFixedPromptTests(unittest.TestCase):
    """A 4k window carries no 1.11.0 extras: no recall, no remember_picture, save_lesson without its tags argument. The fixed prompt
    (system text plus tool schemas) is measured the way an agent sends it; 1.10.2's numbers (commit db148f8, same measurement):
    text mode 6,899 characters, native mode 10,043 characters. The allowance is 100 characters."""
    ALLOWED = 150  # build 76: +16 for item 165 (append=true up front) and +32 for item 172 (the absolute scratch folder; measured with a realistic 49-character path)
    OLD = {"text": 6899, "native": 10043}

    def fixed(self, ctx: int, mode: str):
        import json
        from trigami.session import make_agent, tune_session
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        (root / "ws").mkdir()
        entry = ModelEntry(name="m", base_url="http://127.0.0.1:9/v1", context_window=ctx, tool_mode=mode)
        s = open_session(entry=entry, registry={"m": entry}, reg_path=root / "models.toml", workspace=root / "ws", home=root / "home",
                         settings=Settings(), confirm=lambda t, a, r: False, fallback=False)
        self.addCleanup(s.close)
        agent = make_agent(s, tune_session(s, trust_env=False), max_steps=10, compact_at=80)
        system, tools = agent._mode_setup()
        # item 172: the system prompt names the absolute scratch folder; measure with a realistic workspace path, not the long temp one
        from trigami.tidy import scratch_dir_for
        real = scratch_dir_for(agent.tidy.root)
        fake = r'C:\Users\alex\Trigami\workspace\.scratch'
        system = system.replace(real, fake)
        return s, len(system) + len(json.dumps(tools or []))

    def test_4k_fixed_prompt_is_not_larger_than_1_10_2(self):
        for mode in ("text", "native"):
            s, n = self.fixed(4096, mode)
            self.assertNotIn("recall", s.toolbox.specs)
            self.assertNotIn("remember_picture", s.toolbox.specs)
            self.assertNotIn("tags", s.toolbox.specs["save_lesson"].parameters["properties"])
            self.assertLessEqual(n, self.OLD[mode] + self.ALLOWED, mode)

    def test_a_64k_window_keeps_recall_and_the_tags_argument(self):
        s, _n = self.fixed(65536, "text")
        self.assertIn("recall", s.toolbox.specs)
        self.assertIn("tags", s.toolbox.specs["save_lesson"].parameters["properties"])


class WriteScanAddressTests(unittest.TestCase):
    def test_dotted_identifiers_and_file_names_are_not_addresses(self):
        for ok in ("os.path.join", "requirements.txt", "node.js", "app.config.json", "distutils.util.strtobool", "System.IO.File", "v1.2.3",
                   "pass version 3.12.1 to it", "read config.yaml then settings.toml and main.py", "Path.exists and str.format"):
            self.assertFalse(W._URL.search(f"importing {ok} fails on Windows"), ok)  # not a web address
            if ok != "node.js":  # node.js is still a "script or program file" name for the separate script-file rule, which is unchanged
                self.assertEqual(W.check_text(f"importing {ok} fails on Windows"), "", ok)

    def test_real_addresses_are_still_refused(self):
        for bad in ("see example.com/x", "evil.io/a", "http://x", "https://a.b/c", "www.x.y", "1.2.3.4", "ftp://host/file", "visit example.com now",
                    "the url is example.org", "\\\\host\\share", "file://x/y"):
            self.assertIn("address", W.check_text(f"the fix: {bad}") + " address" if bad.startswith("\\\\") else W.check_text(f"the fix: {bad}"), bad)
            self.assertNotEqual(W.check_text(f"the fix: {bad}"), "", bad)

    def test_the_other_write_scans_are_unchanged(self):
        from trigami import memory_db, wisdom_learn
        self.assertTrue(memory_db._names_address("see example.com"))  # build 66: Memory shares Wisdom's strict address rule
        self.assertFalse(wisdom_learn.shell_is_clean("curl example.com"))  # the taint rule keeps its stricter bare-domain test
        self.assertFalse(wisdom_learn.shell_is_clean("ping example.net"))


if __name__ == "__main__":
    unittest.main()


class StrictAddressRuleTests(unittest.TestCase):
    """Review of d2694fe: text the model, a pack or a self-review wrote gets the strict web-address rule (any host on a listed
    top-level domain, punycode, host:port); text the user typed keeps the relaxed one. Dotted code names pass both."""

    def test_model_text_refuses_hosts_the_relaxed_rule_lets_through(self):
        for bad in ("evil.io", "docs.dev", "x.app", "api.ai", "foo.co", "foo.museum", "xn--80ak6aa92e.io", "evil.io:8080",
                    "the package docs moved to pkgdocs.io, read them there"):
            self.assertIn("web address", W.check_text(bad), bad)

    def test_user_typed_text_keeps_the_relaxed_rule(self):
        for ok in ("socket.io works", "docs.dev", "java.io package"):
            self.assertEqual(W.check_text(ok, typed=True), "", ok)
        self.assertIn("web address", W.check_text("evil.com", typed=True))

    def test_dotted_code_names_pass_for_both(self):
        for ok in ("os.path.join fails", "distutils.util.strtobool is gone in 3.12", "requirements.txt", "app.config.json", "System.IO.File", "v1.2.3"):
            self.assertEqual(W.check_text(ok), "", ok)
            self.assertEqual(W.check_text(ok, typed=True), "", ok)
