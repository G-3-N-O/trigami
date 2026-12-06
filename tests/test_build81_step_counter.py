"""Build 81 (1.18.0): the step counter ("Step 142 of 150") and the numbers a page opened in the middle of a run gets.

A real agent through the GUI with a scripted stub model (no network). The agent emits one `step` event before every model call, carrying
the step, the limit the call runs under and the wrap-up margin; an earned raise changes the limit mid-run; /api/state carries the last
step and the last live files payload while a run works and nothing after it."""

from __future__ import annotations

import json
import time
import unittest
from unittest import mock

from trigami import runfiles
from trigami.ui.runner import Runner

from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .test_build79_chat_growth import plan_call, work_pairs
from .ui_harness import GuiCase, SseReader, wait_for


class StepCounterBase(GuiCase):
    def setUp(self):
        p = mock.patch.object(Runner, "LIVE_FILES_GAP", 0.0)
        p.start()
        self.addCleanup(p.stop)
        q = mock.patch.object(runfiles, "_under_private", lambda path: False)  # the temp folder may sit under %LOCALAPPDATA%
        q.start()
        self.addCleanup(q.stop)
        super().setUp()
        self.reader = SseReader(self.inst)
        self.addCleanup(self.reader.close)
        wait_for(lambda: self.reader.events("hello"))

    def agent_events(self, kind):
        return [f["data"]["data"] for f in self.reader.events("agent") if f["data"].get("kind") == kind]

    def finished(self, status=None, n=1):
        def done():
            ends = self.reader.events("run_end")
            return len(ends) >= n and (status is None or ends[-1]["data"]["status"] == status)
        wait_for(done, timeout=60)

    def state(self):
        st, _h, body = self.c.get("/api/state")
        self.assertEqual(st, 200, body)
        return body


class StepEventTests(StepCounterBase):
    def test_every_model_call_is_announced_with_its_step_and_the_limit_it_runs_under(self):
        r = lambda n: oa_calls((f"r{n}", "read_file", {"path": "a.txt"}))  # noqa: E731
        self.stub.queue(OPENAI_PATH, r(1), r(2), r(3), r(4), r(5))
        self.run_task("read it over and over", max_steps=4)
        self.finished("budget")
        evs = self.agent_events("step")
        self.assertEqual([e["step"] for e in evs], [1, 2, 3, 4])
        self.assertEqual({e["limit"] for e in evs}, {4})
        self.assertEqual({e["wrap"] for e in evs}, {2})  # the margin the agent's own "wrap up now" note uses
        # the budget end says the same limit; the page's count stops at the limit, never past it
        self.assertEqual(self.agent_events("budget")[0]["steps"], 4)
        self.assertEqual(self.reader.events("run_end")[-1]["data"]["steps"], 4)
        # numbers only
        self.assertEqual(set(evs[0]), {"step", "limit", "wrap"})

    def test_the_limit_changes_on_screen_when_the_earned_raise_happens(self):
        # build 88: a plan that the 18 work pairs tick off completely (an open plan step now keeps a no-ceiling run from ending on its answer)
        self.stub.queue(OPENAI_PATH, plan_call("\n".join(f"step {i}" for i in range(1, 19))), *work_pairs(18),
                        oa_text("All done."), oa_text("All done."), oa_text("All done."))
        self.run_task("do it", max_steps=6)
        self.finished("done")
        evs = self.agent_events("step")
        limits = [e["limit"] for e in evs]
        self.assertEqual(limits[0], 6)
        self.assertGreater(max(limits), 6)
        self.assertEqual(limits, sorted(limits), "the limit only goes up during a run")
        self.assertEqual([e["step"] for e in evs], list(range(1, len(evs) + 1)), "the step keeps counting through a raise")
        raised = self.agent_events("limit_raised")
        self.assertEqual(raised[0]["from"], 6)
        self.assertEqual(raised[0]["to"], 16)
        # the first call under the new limit shows the new second number, and the plain-words note is there too
        first_new = next(e for e in evs if e["limit"] == 16)
        self.assertGreaterEqual(first_new["step"], 5)
        self.assertTrue(any("the step limit went from 6 to 16 model calls" in w["message"] for w in self.agent_events("warning")))
        # the step count never shows a number past its own limit
        self.assertTrue(all(e["step"] <= e["limit"] for e in evs))


class MidRunStateTests(StepCounterBase):
    def test_a_page_opened_mid_run_gets_the_step_and_the_files_and_nothing_after_the_run(self):
        marker = "UNIQUE-BODY-5521"
        self.assertIsNone(self.state()["progress"])  # no run: nothing
        self.stub.queue(OPENAI_PATH,
                        oa_calls(("w1", "write_file", {"path": "pkg/mid.py", "content": f"# {marker}\n" + "x = 1\n" * 40})),
                        oa_text("Done."), oa_text("Done."), oa_text("Done."))
        self.stub.first_byte_delay = 1.2  # each model call takes a moment, so the run is still open when the page asks
        self.addCleanup(setattr, self.stub, "first_byte_delay", 0.0)
        t0 = time.time()
        self.run_task("write a file")
        got = {}

        def has_files():
            st = self.state()
            # the file is listed the moment the tool finishes, a beat before the second model call counts as step 2; on a slower
            # machine a poll can land in that gap, so wait for both (a counter that never reaches 2 still times out, and fails)
            if st["running"] and st["progress"] and st["progress"].get("files") and (st["progress"].get("step") or 0) >= 2:
                got.update(st["progress"])
                return True
            return False

        wait_for(has_files, timeout=30)
        self.assertGreaterEqual(got["step"], 2)  # the second model call is the one waiting
        self.assertEqual(got["limit"], 150)
        self.assertEqual(got["wrap"], 2)
        self.assertEqual(got["files"]["count"], 1)
        self.assertEqual([i["path"] for i in got["files"]["items"]], ["pkg/mid.py"])
        self.assertAlmostEqual(got["now"], time.time(), delta=5)
        self.assertAlmostEqual(got["files"]["now"], got["now"], delta=2)  # the page's clock offset comes from this moment, not the old payload
        self.assertGreaterEqual(got["started"], t0 - 1)
        blob = json.dumps(got)
        self.assertNotIn(marker, blob)  # counts, sizes and relative names only
        self.assertNotIn(str(self.ws), blob)
        self.stub.first_byte_delay = 0.0
        self.finished("done")
        wait_for(lambda: not self.state()["running"], timeout=30)
        self.assertIsNone(self.state()["progress"])

    def test_a_run_that_only_reads_has_the_step_but_no_files(self):
        self.stub.queue(OPENAI_PATH, oa_calls(("r1", "read_file", {"path": "a.txt"})), oa_text("Done."), oa_text("Done."), oa_text("Done."))
        self.stub.first_byte_delay = 1.0
        self.addCleanup(setattr, self.stub, "first_byte_delay", 0.0)
        self.run_task("read")
        wait_for(lambda: (self.state()["progress"] or {}).get("step", 0) >= 2, timeout=30)
        pr = self.state()["progress"]
        self.assertNotIn("files", pr)
        self.stub.first_byte_delay = 0.0
        self.finished("done")

    def test_the_next_run_starts_clean(self):
        self.stub.queue(OPENAI_PATH, oa_calls(("r1", "read_file", {"path": "a.txt"})), oa_text("Done."), oa_text("Done."), oa_text("Done."))
        self.run_task("one")
        self.finished("done")
        wait_for(lambda: not self.state()["running"], timeout=30)
        self.assertIsNone(self.state()["progress"])
        self.stub.queue(OPENAI_PATH, oa_text("Done."), oa_text("Done."), oa_text("Done."))
        self.stub.first_byte_delay = 1.0
        self.addCleanup(setattr, self.stub, "first_byte_delay", 0.0)
        self.run_task("two")
        wait_for(lambda: (self.state()["progress"] or {}).get("step") == 1, timeout=30)
        self.assertEqual(self.state()["progress"]["step"], 1)  # not the first run's last step
        self.stub.first_byte_delay = 0.0
        self.finished(n=2)


if __name__ == "__main__":
    unittest.main()
