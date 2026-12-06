"""Build 58 (Trigami 1.9.7): four fixes from the build 57 scoreboard analysis.

1. "done" means done: `running` stays true while an automatic follow-up is scheduled   2. the resume prompt lists the files and says not to start over
3. the goldfish review is logged, filtered, and its send-back is one bounded turn      4. audit rows for time_warning, extra_turn_cap_hit and auto_resume
"""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from trigami import __version__, brand, goldfish
from trigami.agent import GOLDFISH_FOLLOWUP_STEPS, MAX_EXTRA_TURNS
from trigami.audit import AuditLog
from trigami.track import Tracker

from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .test_agent import Base
from .test_build57 import SPEC_TASK

ROOT = Path(__file__).resolve().parent.parent


class FakeAudit:
    def __init__(self):
        self.rows = []

    def event(self, kind, **fields):
        self.rows.append((kind, fields))
        return True

    def kinds(self):
        return [k for k, _ in self.rows]


class VersionTests(unittest.TestCase):
    def test_version(self):
        self.assertEqual(__version__, "2.0.0")
        self.assertEqual(brand.BUILD, "105")


def make_runner():
    from trigami.ui.runner import Runner
    r = Runner.__new__(Runner)
    r._cancel_requested = threading.Event()
    r._auto_resumes, r._resume_progress = {}, {}
    r._last_max_steps, r._last_stream = None, False
    r._task_files = []
    r._run_audit = FakeAudit()
    r.started = []
    r.start = lambda task, **kw: r.started.append(task)
    events = []
    app = SimpleNamespace(chats=SimpleNamespace(record={"id": "c1"}, context=lambda: "", begin=lambda t: None),
                          bus=SimpleNamespace(publish=lambda k, d: events.append((k, d))), pending_resume=False,
                          clear_pending_resume=lambda: None)
    return r, app, events


BUDGET = {"status": "budget", "final": "", "run": "r", "model": "m"}
PLAN = {"total": 5, "done": 1, "steps": ["s"] * 5}


# ---- 1. done means done ------------------------------------------------------------------------------------------------
class PendingResumeTests(unittest.TestCase):
    def test_state_keeps_the_flag_while_a_resume_is_scheduled(self):
        from trigami.ui.state import GuiApp as AppState
        st = AppState.__new__(AppState)
        st.lock = threading.RLock()
        st.run_id = "r1"
        st.pending_resume = False
        st.plan = {}
        st.chats = SimpleNamespace(finish=lambda s: False)
        st.bus = SimpleNamespace(publish=lambda *a: None)
        st.end_run({"status": "budget"}, pending_resume=True)
        self.assertIsNone(st.run_id)
        self.assertTrue(st.pending_resume)
        st.begin_run("r2")  # the follow-up has started
        self.assertFalse(st.pending_resume)
        st.end_run({"status": "done"})
        self.assertFalse(st.pending_resume)

    def test_snapshot_reports_running_for_a_pending_resume(self):
        src = (ROOT / "trigami" / "ui" / "state.py").read_text(encoding="utf-8")
        self.assertIn('"running": self.run_id is not None or self.pending_resume, "pending_resume": self.pending_resume', src)

    def test_deciding_starts_nothing(self):
        r, app, _ = make_runner()
        self.assertIsNotNone(r._decide_resume(app, dict(BUDGET), dict(PLAN)))
        self.assertFalse(r.started)

    def test_a_finished_run_has_no_resume(self):
        r, app, _ = make_runner()
        done = {"status": "done", "final": "Done. I have implemented everything.", "run": "r", "model": "m"}
        self.assertIsNone(r._decide_resume(app, done, {"total": 3, "done": 1, "steps": ["s"] * 3}))

    def test_the_run_thread_decides_before_end_run_and_holds_the_notice(self):
        src = (ROOT / "trigami" / "ui" / "runner.py").read_text(encoding="utf-8")
        a = src.index("resume = self._decide_resume")
        b = src.index("app.end_run(summary, pending_resume=resume is not None, run_id=run_id)")
        c = src.index("and resume is None:")
        d = src.index('app.bus.publish("run_end", summary)')
        self.assertTrue(a < b < c < d)
        self.assertIn('summary["pending_resume"]', src)

    def test_the_page_does_not_show_done_between_turns(self):
        js = (ROOT / "trigami" / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("setRunning(!!p.pending_resume)", js)
        self.assertIn('setRunState(p.pending_resume ? "running"', js)
        self.assertIn('"resume_failed"', js)

    def test_a_failed_follow_up_clears_the_flag_and_tells_the_page(self):
        r, app, events = make_runner()
        cleared = []
        app.clear_pending_resume = lambda: cleared.append(1)
        app.projects = SimpleNamespace(active=lambda: None)
        app.notifier = None

        def boom(task, **kw):
            raise RuntimeError("busy")
        r.start = boom
        resume = r._decide_resume(app, dict(BUDGET), dict(PLAN))
        r._launch_resume(app, dict(BUDGET), {"steps": []}, resume)
        time.sleep(0.9)
        self.assertEqual(cleared, [1])
        self.assertIn("resume_failed", [k for k, _ in events])

    def test_the_wrapper_still_decides_and_launches(self):
        r, app, _ = make_runner()
        self.assertTrue(r._maybe_auto_resume(app, dict(BUDGET), dict(PLAN)))
        time.sleep(0.8)
        self.assertEqual(len(r.started), 1)


# ---- 2. no restart from scratch ------------------------------------------------------------------------------------------
class ResumePromptTests(unittest.TestCase):
    def test_the_prompt_lists_the_files_and_says_not_to_start_over(self):
        r, app, _ = make_runner()
        r._task_files = ["app.js", "index.html", "tests/test_app.py"]
        t = r._decide_resume(app, dict(BUDGET), dict(PLAN))["task"]
        self.assertIn("app.js, index.html, tests/test_app.py", t)
        self.assertIn("Check the workspace first", t)
        self.assertIn("Do not rewrite files that already work", t)
        self.assertIn("continue from what is there", t)

    def test_no_files_still_says_check_first(self):
        r, app, _ = make_runner()
        t = r._decide_resume(app, dict(BUDGET), dict(PLAN))["task"]
        self.assertNotIn("Files written", t)
        self.assertIn("Do not rewrite files that already work", t)

    def test_a_long_list_is_cut(self):
        r, _, _ = make_runner()
        r._task_files = [f"f{i}.py" for i in range(40)]
        self.assertIn("and 15 more", r._files_note())

    def test_every_variant_carries_it(self):
        cases = (({"status": "parse_failed", "final": "", "run": "r", "model": "m"}, {"total": 4, "done": 1, "steps": []}),
                 ({"status": "done", "final": "", "run": "r", "model": "m"}, {"total": 4, "done": 4, "steps": []}),
                 ({"status": "done", "final": "I ran out of model calls. Want me to continue?", "run": "r", "model": "m"},
                  {"total": 0, "done": 0, "steps": []}))
        for summary, plan in cases:
            r, app, _ = make_runner()
            got = r._decide_resume(app, summary, plan)
            self.assertIsNotNone(got, summary)
            self.assertIn("Do not rewrite files that already work", got["task"])

    def test_files_are_collected_across_runs_without_repeats(self):
        r, _, _ = make_runner()
        r._collect_changed(SimpleNamespace(task_files=lambda: ["a.py", "b.py"], passed_commands=frozenset()))
        r._collect_changed(SimpleNamespace(task_files=lambda: ["b.py", "c.py"], passed_commands=frozenset()))
        self.assertEqual(r._task_files, ["a.py", "b.py", "c.py"])

    def test_a_new_user_task_forgets_the_files(self):
        r, app, _ = make_runner()
        r.app = app
        r._task_files = ["a.py"]
        r._extra_turns, r._goldfish_done = 0, False
        r.note_user_start()
        self.assertEqual(r._task_files, [])


# ---- 3. goldfish ------------------------------------------------------------------------------------------------------
class GoldfishFilterTests(unittest.TestCase):
    def test_noise_gaps_are_dropped(self):
        gaps = ["The final report must include a line with the test result",
                "Rule 4 cannot be verified from the shown code",
                "The patch file is not in the supplied files",
                "The answer should state which rule is untested",
                "Options after the file name are not handled: patch.py f.txt --dry fails"]
        kept = goldfish.filter_gaps(gaps)
        self.assertEqual(list(kept), [gaps[-1]])
        self.assertEqual(kept.dropped, 4)

    def test_real_gaps_with_similar_words_are_kept(self):
        kept = goldfish.filter_gaps(["The tool does not validate the hunk header | CHECK: a bad header must exit 2",
                                     "Comments starting with a hash are not kept"])
        self.assertEqual(len(kept), 2)

    def test_review_filters(self):
        provider = SimpleNamespace(chat=lambda m, t, **kw: SimpleNamespace(
            text="GAP: the report must include a test line | CHECK: x\nGAP: hunks fail | CHECK: y"))
        gaps, _turn = goldfish.review(provider, "task", [("a.py", "x")])
        self.assertEqual(list(gaps), ["hunks fail | CHECK: y"])
        self.assertEqual(gaps.dropped, 1)

    def test_turn_tokens(self):
        self.assertEqual(goldfish.turn_tokens(None), (None, None))
        t = SimpleNamespace(prompt_tokens=900, timings={"completion_tokens": 40})
        self.assertEqual(goldfish.turn_tokens(t), (900, 40))


class GoldfishAuditTests(Base):
    def prep(self):
        self.confirm_answer = True
        agent = self.make_agent()
        agent.fake_audit = FakeAudit()
        agent._audit_event = lambda kind, **f: agent.fake_audit.event(kind, **f)
        return agent

    def test_review_row_has_files_gaps_and_tokens(self):
        self.stub.queue(
            OPENAI_PATH,
            oa_calls(("c1", "write_file", {"path": "notes.txt", "content": "patch text"})),
            oa_text("Done."),
            oa_text("GAP: options after the file name | CHECK: patch.py f.txt --dry gives a dry run\n"
                    "GAP: the report must include a test line | CHECK: none"),
            oa_text("Fixed."),
        )
        agent = self.prep()
        agent.run(SPEC_TASK)
        rows = [f for k, f in agent.fake_audit.rows if k == "goldfish_review"]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["files"], rows[0]["gaps"], rows[0]["dropped"]), (1, 1, 1))
        for key in ("prompt_tokens", "completion_tokens", "seconds"):
            self.assertIn(key, rows[0])

    def test_only_noise_gaps_means_accept(self):
        self.stub.queue(
            OPENAI_PATH,
            oa_calls(("c1", "write_file", {"path": "notes.txt", "content": "x = 1"})),
            oa_text("Done."),
            oa_text("GAP: this is not verifiable from the supplied files | CHECK: none"),
        )
        agent = self.prep()
        res = agent.run(SPEC_TASK)
        self.assertEqual(res.final, "Done.")
        self.assertEqual(agent.extra_turns_used, 0)
        self.assertEqual(len(self.stub.requests), 3)

    def test_the_reader_call_samples_at_the_mechanical_temperature(self):
        self.stub.queue(
            OPENAI_PATH,
            oa_calls(("c1", "write_file", {"path": "notes.txt", "content": "x = 1"})),
            oa_text("Done."),
            oa_text("ALL MET"),
        )
        self.prep().run(SPEC_TASK)
        bodies = [r["body"] for r in self.stub.requests]
        self.assertEqual(len(bodies), 3)
        self.assertEqual(bodies[2]["temperature"], 0.2)
        # the main agent steps send no temperature when no tuning override is set
        self.assertNotIn("temperature", bodies[0])
        self.assertNotIn("temperature", bodies[1])

    def test_a_failed_reader_call_is_logged(self):
        self.stub.queue(
            OPENAI_PATH,
            oa_calls(("c1", "write_file", {"path": "notes.txt", "content": "x = 1"})),
            oa_text("Done."),
        )
        agent = self.prep()
        orig = agent.provider.chat

        def chat(messages, tools, **kw):
            if messages and messages[0]["role"] == "system" and "check finished work" in str(messages[0]["content"]):
                raise RuntimeError("boom")
            return orig(messages, tools, **kw)
        agent.provider.chat = chat
        res = agent.run(SPEC_TASK)
        self.assertEqual(res.final, "Done.")
        self.assertIn("goldfish_error", agent.fake_audit.kinds())
        self.assertNotIn("goldfish_review", agent.fake_audit.kinds())

    def test_the_send_back_gets_a_bounded_allowance_not_a_fresh_budget(self):
        self.stub.queue(
            OPENAI_PATH,
            oa_calls(("c1", "write_file", {"path": "notes.txt", "content": "x = 1"})),
            oa_text("Done."),
            oa_text("GAP: hunks fail | CHECK: y"),
            oa_text("Fixed."),
        )
        agent = self.prep()
        agent.max_steps = agent._configured_steps = 4
        agent.run(SPEC_TASK)
        self.assertLessEqual(agent.max_steps, 4 + GOLDFISH_FOLLOWUP_STEPS)
        self.assertLess(GOLDFISH_FOLLOWUP_STEPS, 20)

    def test_the_cap_hit_is_logged(self):
        self.stub.queue(
            OPENAI_PATH,
            oa_calls(("c1", "write_file", {"path": "notes.txt", "content": "x = 1"})),
            oa_text("Done."),
        )
        agent = self.prep()
        agent.extra_turns_used = MAX_EXTRA_TURNS
        agent.run(SPEC_TASK)
        rows = [f for k, f in agent.fake_audit.rows if k == "extra_turn_cap_hit"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["where"], "goldfish")


# ---- 4. audit rows ---------------------------------------------------------------------------------------------------
class AuditRowTests(unittest.TestCase):
    def test_time_warning_row(self):
        now = [0.0]
        t = Tracker("goal", 100)
        t.clock = lambda: now[0]
        t.time_limit = (0.0, 1200.0)
        rows = []
        t.on_event = lambda kind, **f: rows.append((kind, f))
        t.anchor(1)
        self.assertEqual(rows, [])
        now[0] = 1000.0
        t.anchor(2)
        t.anchor(3)
        self.assertEqual([k for k, _ in rows], ["time_warning"])  # once
        self.assertEqual(rows[0][1]["minutes_left"], 3)

    def test_auto_resume_row_has_the_reason(self):
        r, app, _ = make_runner()
        r._decide_resume(app, dict(BUDGET), dict(PLAN))
        rows = [f for k, f in r._run_audit.rows if k == "auto_resume"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["reason"], "plan_open")
        self.assertEqual(rows[0]["resume"], 1)

    def test_cap_hit_row_from_the_runner(self):  # build 76: the resume cap is MAX_AUTO_RESUMES; the row is resume_cap_hit
        r, app, _ = make_runner()
        r._auto_resumes["c1"] = r.MAX_AUTO_RESUMES
        self.assertIsNone(r._decide_resume(app, dict(BUDGET), dict(PLAN)))
        rows = [f for k, f in r._run_audit.rows if k == "resume_cap_hit"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["cap"], 10)

    def test_rows_reach_audit_jsonl(self):
        with tempfile.TemporaryDirectory() as d:
            log = AuditLog(Path(d) / "audit.jsonl", {"via": "test"})
            log.event("auto_resume", resume=1, reason="plan_open", left=4)
            row = json.loads((Path(d) / "audit.jsonl").read_text(encoding="utf-8").splitlines()[-1])
            self.assertEqual(row["tool"], "auto_resume")
            self.assertEqual(row["reason"], "plan_open")


if __name__ == "__main__":
    unittest.main()
