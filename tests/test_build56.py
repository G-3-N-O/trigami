"""Build 56 (Trigami 1.9.5): four agent-loop fixes found by the scoreboard.

1. spec check before finishing   2. no auto-continue after "done"   3. atomic writes (cancel never cuts one)   4. 80% step warning
"""
import os
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trigami import __version__, brand, gate, tools
from trigami.gate import says_finished, spec_rules
from trigami.track import NEAR_LIMIT_SHARE, Tracker

from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .test_agent import Base

SPEC_TASK = ("Write patch.py, a small patch tool.\n"
             "Rules:\n"
             "- Options may come after the patch file name.\n"
             "- A hunk that only inserts lines must be applied at the right place.\n"
             "- Never leave a half-applied file: if any hunk fails, change nothing.\n"
             "Lines starting with a hash are comments and must be kept.")


class VersionTests(unittest.TestCase):
    def test_version(self):
        self.assertEqual(__version__, "2.0.1")
        self.assertEqual(brand.BUILD, "106")


# ---- 1. spec check ---------------------------------------------------------------------------------------------------
class SpecRuleTests(unittest.TestCase):
    def test_rules_are_taken_from_bullets_and_rule_sentences(self):
        rules = spec_rules(SPEC_TASK)
        self.assertGreaterEqual(len(rules), 4)
        self.assertTrue(any(r.startswith("Options may come after") for r in rules))
        self.assertTrue(any("must be kept" in r for r in rules))
        self.assertTrue(all(len(r) <= gate.SPEC_RULE_CHARS for r in rules))

    def test_a_short_instruction_is_not_a_spec(self):
        self.assertEqual(spec_rules("write tool.py that prints hello"), [])
        self.assertEqual(spec_rules("Add a button. It must be blue."), [])
        self.assertEqual(spec_rules(""), [])

    def test_the_list_is_capped(self):
        task = "\n".join(f"- rule number {i} is stated here" for i in range(40))
        self.assertEqual(len(spec_rules(task)), gate.SPEC_RULES_MAX)


# ---- 2. no auto-continue after done ----------------------------------------------------------------------------------
class FinishedTests(unittest.TestCase):
    def test_plain_endings(self):
        for text in ("Done. All 16 tests pass.", "All done - patch.py handles every case.", "I have implemented the tool and run it.",
                     "Finished.\n\nWhat I did: wrote patch.py."):
            self.assertTrue(says_finished(text), text)

    def test_progress_budget_and_questions_are_not_endings(self):
        for text in ("Done with the first part. Next, I will add the parser.",
                     "Steps 1-3 are done. Still need step 4.",
                     "I ran out of model calls. Please start another run and I will continue.",
                     "Done. Want me to add docs?",
                     "I cannot finish the remaining steps in this run.",
                     "", "working on it"):
            self.assertFalse(says_finished(text), text)


class NoResumeAfterDoneTests(unittest.TestCase):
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

    def go(self, r, app, status, final, total, done):
        got = r._maybe_auto_resume(app, {"status": status, "final": final, "run": "r", "model": "m"},
                                   {"total": total, "done": done, "steps": ["s"] * total})
        time.sleep(0.7)
        return got

    def test_a_done_with_open_steps_does_not_continue_and_says_so(self):
        r, app, events = self.runner()
        self.assertFalse(self.go(r, app, "done", "Done. All 16 tests pass and the tool handles every rule.", 4, 0))
        self.assertEqual(r.started, [])
        self.assertTrue(any("4 of 4 plan steps" in str(e["data"]["message"]) and "closed" in str(e["data"]["message"]) for e in events))

    def test_a_progress_report_with_open_steps_still_continues(self):
        r, app, _ = self.runner()
        self.assertTrue(self.go(r, app, "done", "Steps 1 and 2 are done. Next, I will write the tests.", 4, 2))
        self.assertIn("2 of 4 plan steps are still open", r.started[0])

    def test_the_step_limit_and_an_empty_done_still_continue(self):
        r, app, _ = self.runner()
        self.assertTrue(self.go(r, app, "budget", "", 4, 1))
        r2, app2, _ = self.runner()
        self.assertTrue(self.go(r2, app2, "done", "", 4, 1))

    def test_a_budget_report_still_continues(self):
        r, app, _ = self.runner()
        self.assertTrue(self.go(r, app, "done", "Done for now: I ran out of model calls. Start another run and I will continue.", 4, 1))


# ---- 3. atomic writes ------------------------------------------------------------------------------------------------
class AtomicWriteTests(Base):
    def toolbox(self):
        return tools.Toolbox(self.root, trust_env=False)

    def test_a_write_replaces_the_file_and_leaves_no_temp_file(self):
        tb = self.toolbox()
        out = tb.write_file({"path": "new.txt", "content": "one"})
        self.assertIn("wrote 3 bytes", out)
        self.assertEqual((self.root / "new.txt").read_text(), "one")
        tb.read_file({"path": "new.txt"})
        tb.write_file({"path": "new.txt", "content": "two!"})
        self.assertEqual((self.root / "new.txt").read_text(), "two!")
        self.assertEqual([p.name for p in self.root.iterdir() if "trigami-tmp" in p.name], [])

    def test_a_failure_in_the_middle_leaves_the_old_file_whole(self):
        target = self.root / "keep.txt"
        target.write_text("old content, complete")
        with mock.patch.object(os, "replace", side_effect=OSError("disk gone")):
            with self.assertRaises(OSError):
                tools.Toolbox._write_atomic(target, b"new content that never lands")
        self.assertEqual(target.read_text(), "old content, complete")
        self.assertEqual([p.name for p in self.root.iterdir() if "trigami-tmp" in p.name], [])

    def test_a_refused_swap_falls_back_to_a_direct_write(self):
        target = self.root / "held.txt"
        target.write_text("old")
        real = os.replace
        calls = []

        def refuse(src, dst):
            calls.append(1)
            raise PermissionError("held open")
        with mock.patch.object(os, "replace", side_effect=refuse), mock.patch.object(time, "sleep"):
            tools.Toolbox._write_atomic(target, b"new")
        self.assertEqual(len(calls), 5)
        self.assertEqual(target.read_text(), "new")
        self.assertEqual([p.name for p in self.root.iterdir() if "trigami-tmp" in p.name], [])
        self.assertIsNotNone(real)

    def test_a_cancel_during_a_write_lets_the_write_finish_and_skips_the_rest(self):
        # The cancel lands while write_file is running; the file is whole, the next call in the same reply is not run.
        self.confirm_answer = True
        agent = self.make_agent()
        real = tools.Toolbox._write_atomic
        seen = []

        def slow(target, data):
            agent.cancel()  # cancel arrives in the middle of the write
            real(target, data)
            seen.append(Path(target).read_bytes())
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "write_file", {"path": "big.txt", "content": "A" * 5000}),
                                              ("c2", "write_file", {"path": "second.txt", "content": "B"})))
        with mock.patch.object(tools.Toolbox, "_write_atomic", staticmethod(slow)):
            res = agent.run("write big.txt and second.txt")
        self.assertEqual(res.status, "canceled")
        self.assertEqual((self.root / "big.txt").read_text(), "A" * 5000)
        self.assertFalse((self.root / "second.txt").exists())
        self.assertEqual(seen, [b"A" * 5000])


# ---- 4. the 80% warning ----------------------------------------------------------------------------------------------
class NearLimitTests(unittest.TestCase):
    def test_the_warning_goes_out_once_at_eighty_percent(self):
        t = Tracker("goal", 40)
        notes = {step: t.anchor(step) for step in range(1, 41)}
        warned = [s for s, n in notes.items() if "Start wrapping up now" in n]
        self.assertEqual(warned[0], int(40 * NEAR_LIMIT_SHARE))  # call 32
        self.assertNotIn(31, warned)
        self.assertIn("save what runs", notes[32])
        self.assertIn("8 model calls are left", notes[32])
        self.assertNotIn("Start wrapping up now", notes[33])  # sent once; later notes are not repeated until a refresh is due

    def test_a_raised_limit_re_arms_it(self):
        t = Tracker("goal", 40)
        for s in range(1, 34):
            t.anchor(s)
        t.max_steps = 60
        self.assertEqual(t.anchor(34), "")  # 34 < 48
        self.assertIn("Start wrapping up now", t.anchor(48))

    def test_tiny_budgets_get_only_the_last_two_calls_note(self):
        t = Tracker("goal", 5)
        notes = [t.anchor(s) for s in range(1, 6)]
        self.assertFalse(any("Start wrapping up now" in n for n in notes))
        self.assertIn("nearly used up", notes[4])

    def test_the_final_wrap_up_note_still_comes(self):
        t = Tracker("goal", 40)
        for s in range(1, 39):
            t.anchor(s)
        self.assertIn("nearly used up", t.anchor(40))


if __name__ == "__main__":
    unittest.main()
