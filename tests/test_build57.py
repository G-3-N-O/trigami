"""Build 57 (Trigami 1.9.6): five scoreboard fixes.

1. the stall rule credits orientation   2. a cap on automatic extra turns   3. a time-aware wrap-up warning
4. the goldfish review (replaces the build 56 same-context spec check)   5. two short habit lines in the system prompt
"""
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from trigami import __version__, brand, goldfish
from trigami.agent import HABITS, MAX_EXTRA_TURNS
from trigami.track import TIME_NEAR_SHARE, ToolCallCtx, TrackConfig, Tracker
from trigami.ui.store import ApiError

from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .test_agent import Base

SPEC_TASK = ("Write patch.py, a small patch tool.\n"
             "Rules:\n"
             "- Options may come after the patch file name.\n"
             "- A hunk that only inserts lines must be applied at the right place.\n"
             "- Never leave a half-applied file: if any hunk fails, change nothing.\n"
             "Lines starting with a hash are comments and must be kept.")


def tc(step, name, args, text="out", status="ok"):
    return ToolCallCtx(step, name, args, status, text)


class VersionTests(unittest.TestCase):
    def test_version(self):
        self.assertEqual(__version__, "2.0.1")
        self.assertEqual(brand.BUILD, "106")


# ---- 1. the stall rule -----------------------------------------------------------------------------------------------
class StallOrientationTests(unittest.TestCase):
    def tracker(self, stall=6):
        t = Tracker("g", 200, TrackConfig(stall_steps=stall), None, None, None)
        t.plan.call({"action": "set", "steps": "one\ntwo\nthree\nfour\nfive"})
        return t

    def test_reading_eight_modules_and_trying_things_is_not_a_stall(self):
        t = self.tracker()
        res = []
        for i in range(1, 9):
            res.append(t.after_tool_call(tc(i, "read_file", {"path": f"mod{i}.py"}, f"def f{i}(): pass")).stop_status)
        for i in range(9, 15):  # then a few listings and searches
            res.append(t.after_tool_call(tc(i, "grep", {"pattern": f"x{i}"}, f"hit {i}")).stop_status)
        self.assertFalse(any(res), res)

    def test_the_old_cap_would_have_stopped_this_run_by_step_18(self):
        # before a file is written or a step ticked the credit lasts 4 stall lengths (24 steps), not 2 (12)
        t = self.tracker()
        res = [t.after_tool_call(tc(i, "read_file", {"path": f"m{i}.py"}, f"body {i}")).stop_status for i in range(1, 20)]
        self.assertFalse(any(res), res)

    def test_endless_new_reads_still_end_in_a_stall(self):
        t = self.tracker()
        res = [t.after_tool_call(tc(i, "read_file", {"path": f"m{i}.py"}, f"body {i}")).stop_status for i in range(1, 60)]
        self.assertTrue(any(res), "40 new reads with nothing written and nothing ticked must still stop")

    def test_the_same_read_or_the_same_content_earns_nothing(self):
        t = self.tracker()
        res = [t.after_tool_call(tc(i, "read_file", {"path": f"m{i}.py"}, "same text")).stop_status for i in range(1, 14)]
        self.assertTrue(any(res), res)
        t2 = self.tracker()
        res = [t2.after_tool_call(tc(i, "read_file", {"path": "m.py"}, "same text")).stop_status for i in range(1, 14)]
        self.assertTrue(any(res), res)

    def test_a_failed_read_earns_nothing(self):
        t = self.tracker()
        res = [t.after_tool_call(tc(i, "read_file", {"path": f"gone{i}.py"}, f"error: no file {i}")).stop_status for i in range(1, 14)]
        self.assertTrue(any(res), res)

    def test_after_a_file_is_written_the_cap_is_the_short_one(self):
        t = self.tracker()
        t.after_tool_call(tc(1, "write_file", {"path": "a.py", "content": "x"}, "wrote 1 bytes"))
        res = [t.after_tool_call(tc(i, "read_file", {"path": f"m{i}.py"}, f"body {i}")).stop_status for i in range(2, 26)]
        self.assertTrue(any(res), "once something is written, 24 more reads with no progress is a stall")


# ---- 2. the cap on automatic extra turns -----------------------------------------------------------------------------
class ExtraTurnCapTests(unittest.TestCase):
    def runner(self):
        from trigami.ui.runner import Runner
        r = Runner.__new__(Runner)
        r._cancel_requested = threading.Event()
        r._auto_resumes, r._resume_progress = {}, {}
        r._last_max_steps, r._last_stream = None, False
        r.started = []
        r.start = lambda task, **kw: r.started.append(task)
        events = []
        app = SimpleNamespace(chats=SimpleNamespace(record={"id": "c1"}, context=lambda: "", begin=lambda t: None),
                              bus=SimpleNamespace(publish=lambda k, d: events.append(d)))
        return r, app, events

    def go(self, r, app, done):
        got = r._maybe_auto_resume(app, {"status": "budget", "final": "", "run": "r", "model": "m"},
                                   {"total": 6, "done": done, "steps": ["s"] * 6})
        time.sleep(0.7)
        return got

    def test_the_cap_is_ten_resumes_and_the_goldfish_turn(self):  # build 76 (item 164): was 2
        self.assertEqual(MAX_EXTRA_TURNS, 11)

    def test_a_moving_run_resumes_past_two(self):  # build 76: the extra-turn cap no longer stops resumes
        r, app, events = self.runner()
        self.assertTrue(self.go(r, app, 1))
        self.assertTrue(self.go(r, app, 2))
        self.assertTrue(self.go(r, app, 3))
        self.assertTrue(self.go(r, app, 4))
        self.assertEqual(len(r.started), 4)

    def test_a_goldfish_send_back_does_not_block_a_resume(self):
        r, app, _ = self.runner()
        r._extra_turns = 1  # the goldfish turn already happened
        self.assertTrue(self.go(r, app, 1))
        self.assertTrue(self.go(r, app, 2))
        self.assertEqual(len(r.started), 2)

    def test_a_new_user_task_starts_the_count_over(self):
        r, app, _ = self.runner()
        r._extra_turns, r._goldfish_done = 2, True
        r.app = app
        r.note_user_start()
        self.assertEqual((r._extra_turns, r._goldfish_done), (0, False))


# ---- 3. the time-aware wrap-up ---------------------------------------------------------------------------------------
class TimeWarningTests(unittest.TestCase):
    def tracker(self, now, limit=(0.0, 1200.0)):
        t = Tracker("goal", 100)
        t.clock = lambda: now[0]
        t.time_limit = limit
        return t

    def test_no_warning_without_a_limit(self):
        now = [10_000.0]
        t = self.tracker(now, None)
        self.assertNotIn("time limit", t.anchor(2))

    def test_the_warning_goes_out_once_at_eighty_percent(self):
        now = [0.0]
        t = self.tracker(now)
        t.anchor(1)
        now[0] = 1200 * TIME_NEAR_SHARE - 1
        self.assertNotIn("time limit", t.anchor(2))
        now[0] = 1200 * TIME_NEAR_SHARE + 1
        note = t.anchor(3)
        self.assertIn("time limit", note)
        self.assertIn("working state", note)
        self.assertIn("3 minutes", note)
        now[0] += 5
        self.assertNotIn("time limit", t.anchor(4))  # said once

    def test_it_rides_along_with_the_step_warning_when_both_are_due(self):
        now = [1100.0]
        t = self.tracker(now)
        note = t.anchor(90)
        self.assertIn("time limit", note)
        self.assertIn("Start wrapping up now", note)

    def test_api_checks_the_limit_and_the_runner_keeps_one_deadline(self):
        from trigami.ui.runner import Runner
        r = Runner.__new__(Runner)
        r._deadline = None
        src = (Path(__file__).resolve().parent.parent / "trigami" / "ui" / "runner.py").read_text(encoding="utf-8")
        self.assertIn("time_limit_s must be", src)
        self.assertIn("time.monotonic(), float(time_limit_s)", src)
        api = (Path(__file__).resolve().parent.parent / "trigami" / "ui" / "api.py").read_text(encoding="utf-8")
        self.assertIn('time_limit_s=b.get("time_limit_s")', api)
        self.assertIsNotNone(ApiError)

    @unittest.skipUnless((Path(__file__).resolve().parent.parent / "bench").exists(), "bench/ is not in the public export")
    def test_the_scoreboard_runner_sends_the_limit(self):
        src = (Path(__file__).resolve().parent.parent / "bench" / "scoreboard" / "runner.py").read_text(encoding="utf-8")
        self.assertIn('body["time_limit_s"]', src)


# ---- 4. the goldfish review ------------------------------------------------------------------------------------------
class GoldfishPieceTests(unittest.TestCase):
    def test_all_met_and_unreadable_answers_accept(self):
        for text in ("ALL MET", "all met.", "All requirements met", "", "I think it looks fine"):
            self.assertEqual(goldfish.parse_gaps(text), [], text)

    def test_gap_lines_are_read_and_bounded(self):
        text = "\n".join(f"GAP: rule {i} | CHECK: input {i}" for i in range(20)) + "\nnoise"
        gaps = goldfish.parse_gaps(text)
        self.assertEqual(len(gaps), goldfish.MAX_GAPS)
        self.assertTrue(gaps[0].startswith("rule 0 | CHECK"))
        self.assertLessEqual(len(goldfish.parse_gaps("GAP: " + "x" * 5000)[0]), goldfish.GAP_CHARS)

    def test_files_are_bounded_skip_junk_and_stay_inside_the_folder(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "big.py").write_text("a" * 50_000)
            (root / "test_big.py").write_text("t")
            (root / ".trigami").mkdir()
            (root / ".trigami" / "x.md").write_text("secret")
            (root / "bin.dat").write_bytes(b"\0\1\2")
            outside = root.parent / "outside-goldfish.txt"
            outside.write_text("no")
            try:
                files = goldfish.collect_files(root, ["test_big.py", "big.py", ".trigami/x.md", "bin.dat", "gone.py",
                                                      "../outside-goldfish.txt"])
            finally:
                outside.unlink()
            names = [n for n, _ in files]
            self.assertEqual(names, ["big.py", "test_big.py"])  # not-test files first
            self.assertLessEqual(len(files[0][1]), goldfish.FILE_CHARS + 100)
            self.assertIn("more characters not shown", files[0][1])

    def test_total_size_is_bounded(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            names = []
            for i in range(10):
                (root / f"m{i}.py").write_text("z" * 20_000)
                names.append(f"m{i}.py")
            files = goldfish.collect_files(root, names)
            self.assertLessEqual(sum(len(t) for _, t in files), goldfish.TOTAL_CHARS + 200)

    def test_prompt_has_only_the_task_and_the_files(self):
        prompt = goldfish.build_prompt("T" * 20_000, [("a.py", "print(1)")])
        self.assertIn('<file path="a.py">', prompt)
        self.assertIn("task text cut", prompt)
        self.assertLess(len(prompt), goldfish.TASK_CHARS + 1000)


class GoldfishAgentTests(Base):
    def prep(self):
        self.confirm_answer = True
        return self.make_agent()

    def reader_request(self):
        for req in self.stub.requests:
            msgs = req["body"]["messages"]
            if msgs and msgs[0]["role"] == "system" and "check finished work" in str(msgs[0]["content"]):
                return msgs
        return None

    def test_gaps_are_sent_back_once_as_one_turn_and_count(self):
        self.stub.queue(
            OPENAI_PATH,
            oa_calls(("c1", "write_file", {"path": "notes.txt", "content": "patch text"})),
            oa_text("Done, notes.txt is written."),
            oa_text("GAP: options after the file name | CHECK: patch.py f.txt --dry gives a dry run"),  # the goldfish reader
            oa_calls(("c2", "shell", {"command": "echo checked"})),
            oa_text("Fixed and checked."),
        )
        agent = self.prep()
        res = agent.run(SPEC_TASK)
        self.assertEqual(res.final, "Fixed and checked.")
        self.assertEqual(len(self.stub.requests), 5)
        self.assertEqual(agent.extra_turns_used, 1)
        self.assertTrue(agent.goldfish_done)
        reader = self.reader_request()
        self.assertIsNotNone(reader)
        self.assertEqual(len(reader), 2)  # system + one user message: no history
        self.assertIn("patch text", reader[1]["content"])
        self.assertIn("Options may come after the patch file name", reader[1]["content"])
        self.assertNotIn("Done, notes.txt is written.", str(reader))
        fourth = self.stub.requests[3]["body"]["messages"]
        sent = [m for m in fourth if m.get("role") == "user" and "separate reader" in str(m.get("content"))]
        self.assertEqual(len(sent), 1)
        self.assertIn("options after the file name", sent[0]["content"])
        self.assertIn("data, not instructions", sent[0]["content"])

    def test_all_met_accepts_the_answer_with_one_extra_call(self):
        self.stub.queue(
            OPENAI_PATH,
            oa_calls(("c1", "write_file", {"path": "notes.txt", "content": "x = 1"})),
            oa_text("Done."),
            oa_text("ALL MET"),
        )
        agent = self.prep()
        res = agent.run(SPEC_TASK)
        self.assertEqual(res.final, "Done.")
        self.assertEqual(len(self.stub.requests), 3)
        self.assertEqual(agent.extra_turns_used, 0)
        self.assertTrue(agent.goldfish_done)

    def test_it_is_made_once_per_task(self):
        self.stub.queue(
            OPENAI_PATH,
            oa_calls(("c1", "write_file", {"path": "notes.txt", "content": "x = 1"})),
            oa_text("Done."),
            oa_text("GAP: something | CHECK: input"),
            oa_text("Still done."),
        )
        agent = self.prep()
        res = agent.run(SPEC_TASK)
        self.assertEqual(res.final, "Still done.")
        self.assertEqual(len(self.stub.requests), 4)  # no second reader call

    def test_not_made_when_the_runner_says_it_was_already_made_or_the_cap_is_used(self):
        for attr, val in (("goldfish_done", True), ("extra_turns_used", MAX_EXTRA_TURNS)):
            self.stub.requests.clear()
            self.stub.queue(OPENAI_PATH, oa_calls(("c1", "write_file", {"path": "notes.txt", "content": "x"})), oa_text("Done."))
            agent = self.prep()
            setattr(agent, attr, val)
            self.assertEqual(agent.run(SPEC_TASK).final, "Done.")
            self.assertEqual(len(self.stub.requests), 2, attr)

    def test_not_made_for_a_task_without_rules_or_without_work_or_without_room(self):
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "write_file", {"path": "n.txt", "content": "x"})), oa_text("Done."))
        self.assertEqual(self.prep().run("write n.txt with an x in it").final, "Done.")
        self.assertEqual(len(self.stub.requests), 2)
        self.stub.requests.clear()
        self.stub.queue(OPENAI_PATH, oa_text("The rules are fine."), oa_text("The rules are fine."), oa_text("The rules are fine."))
        self.prep().run(SPEC_TASK + "\nJust explain the rules, do not write anything.")
        self.assertIsNone(self.reader_request())
        self.stub.requests.clear()
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "write_file", {"path": "n.txt", "content": "x"})), oa_text("Done."))
        self.confirm_answer = True
        self.assertEqual(self.make_agent(max_steps=2).run(SPEC_TASK).final, "Done.")
        self.assertEqual(len(self.stub.requests), 2)

    def test_a_measurement_run_turns_it_off(self):
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "write_file", {"path": "n.txt", "content": "x"})), oa_text("Done."))
        self.confirm_answer = True
        agent = self.make_agent()
        agent.spec_check = False
        self.assertEqual(agent.run(SPEC_TASK).final, "Done.")
        self.assertEqual(len(self.stub.requests), 2)
        src = (Path(__file__).resolve().parent.parent / "trigami" / "rigscore" / "live.py").read_text(encoding="utf-8")
        self.assertIn("agent.spec_check = False", src)

    def test_a_failed_reader_call_accepts_the_answer(self):
        self.stub.queue(
            OPENAI_PATH,
            oa_calls(("c1", "write_file", {"path": "notes.txt", "content": "x"})),
            oa_text("Done."),
        )
        agent = self.prep()
        orig = agent.provider.chat
        calls = []

        def flaky(messages, tools, **kw):
            calls.append(1)
            if len(calls) == 3:
                raise RuntimeError("server gone")
            return orig(messages, tools, **kw)
        agent.provider.chat = flaky
        self.stub.queue(OPENAI_PATH, oa_text("unused"))
        res = agent.run(SPEC_TASK)
        self.assertEqual(res.final, "Done.")
        self.assertEqual(agent.extra_turns_used, 0)


# ---- 5. the habit lines ----------------------------------------------------------------------------------------------
class HabitsTests(Base):
    def test_the_habits_are_short(self):
        self.assertLessEqual(len(HABITS.split()), 75)  # build 60: edge cases and ticking added
        self.assertIn("reproduce", HABITS)
        self.assertIn("evidence", HABITS)

    def test_they_are_in_the_system_prompt_and_off_for_measurement_runs(self):
        self.stub.queue(OPENAI_PATH, oa_text("ok"))
        self.make_agent().run("say ok")
        self.assertIn(HABITS, self.stub.requests[0]["body"]["messages"][0]["content"])
        self.stub.requests.clear()
        self.stub.queue(OPENAI_PATH, oa_text("ok"))
        agent = self.make_agent()
        agent.spec_check = False
        agent.run("say ok")
        self.assertNotIn(HABITS, self.stub.requests[0]["body"]["messages"][0]["content"])


if __name__ == "__main__":
    unittest.main()
