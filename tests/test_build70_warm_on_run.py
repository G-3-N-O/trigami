"""Build 70, item D: a run asked for through the API (or a schedule, or a job) warms a cold own-hardware engine at once, and a run that
waits on the engine loading says "Loading the model" and names the wait in its timing record. Fakes only: no real engine."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from trigami import agent, diaglive, speed
from trigami.providers import waking
from trigami.ui.runner import Runner

from .test_build69_diagnostics import entry
from .ui_harness import OPENAI_PATH, GuiCase, oa_text, wait_for


class WarmOnRunTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        waking.reset_warm_for_tests()
        diaglive.reset_for_tests()
        agent._LAST_ANSWER.clear()
        self.addCleanup(waking.reset_warm_for_tests)
        self.addCleanup(diaglive.reset_for_tests)
        self.addCleanup(agent._LAST_ANSWER.clear)
        self.runner = Runner.__new__(Runner)
        self.runner.app = mock.Mock(home=self.home)
        p = mock.patch("httpx.post", side_effect=AssertionError("must never reach the network"))
        p.start()
        self.addCleanup(p.stop)
        self.calls = []
        real = self.real = waking.warm_up
        q = mock.patch.object(waking, "warm_up", lambda e, h, **kw: real(
            e, h, check=lambda: self.calls.append(1) or True, background=False, **kw))
        q.start()
        self.addCleanup(q.stop)

    def test_a_run_build_warms_a_cold_own_hardware_engine_once(self):
        self.runner._warm_engine(entry())
        self.runner._warm_engine(entry())   # a second run right after: warm already
        self.assertEqual(self.calls, [1])

    def test_nothing_starts_for_a_cloud_model_or_a_recent_answer(self):
        self.runner._warm_engine(entry(protocol="anthropic"))
        agent._LAST_ANSWER[waking.warm_key(entry())] = time.monotonic()
        self.runner._warm_engine(entry())
        self.assertEqual(self.calls, [])

    def test_a_failing_warm_up_never_breaks_the_run(self):
        with mock.patch.object(waking, "warm_up", side_effect=RuntimeError("boom")):
            self.runner._warm_engine(entry())

    def test_the_status_says_loading_while_a_warm_up_is_in_flight(self):
        sent = []
        diaglive.set_bus(lambda kind, data: sent.append(data))
        waking._WARM_BUSY.add("k")   # a warm-up is in flight
        self.addCleanup(waking._WARM_BUSY.discard, "k")
        self.assertTrue(waking.warming_now())
        diaglive.on_run_start(run="r1", task="x")
        self.assertEqual(sent[-1]["phase"], "loading")
        diaglive.on_wait_status(run="r1", step=1, message="")
        self.assertEqual(sent[-1]["phase"], "loading")
        diaglive.note_token()
        self.assertEqual(sent[-1]["phase"], "writing")

    def test_no_warm_up_means_the_old_reading_status(self):
        sent = []
        diaglive.set_bus(lambda kind, data: sent.append(data))
        diaglive.on_run_start(run="r2", task="x")
        self.assertEqual(sent[-1]["phase"], "reading")

    def test_warm_secs_counts_the_overlap_with_a_call(self):
        clock = [100.0]
        e = entry()
        key = waking.warm_key(e)
        self.real(e, self.home, check=lambda: clock.__setitem__(0, 190.0) or True, background=False, now=lambda: clock[0])
        # the warm-up ran from 100 to 190 (the fake check moved the clock); a call that began at 120 waited 70 s of it
        self.assertEqual(waking.warm_secs(key, 120.0, 400.0), 70.0)
        self.assertEqual(waking.warm_secs(key, 200.0, 400.0), 0.0)
        self.assertEqual(waking.warm_secs("other|key", 0.0, 400.0), 0.0)


class LoadingInTheTimingRecordTests(unittest.TestCase):
    def test_the_loading_seconds_leave_the_model_time_and_the_parts_add_up(self):
        rt = speed.RunTiming()
        t0 = rt._t0
        clock = {"now": t0}
        with mock.patch("trigami.speed.time.monotonic", lambda: clock["now"]):
            turn = mock.Mock(prompt_tokens=100, text="hi", tool_calls=[], timings={"prefill_ms": 2000, "decode_ms": 3000, "completion_tokens": 10})
            clock["now"] = t0 + 210.0          # a 200 s first call, 195 s of it the engine loading
            rt.model_call(1, "main", turn, 200.0)
            rt.move_to_wait("loading", 195.0)
            s = rt.summary()
        self.assertEqual((s["waits"], s["model_secs"], s["prep_secs"]), ({"loading": 195.0}, 5.0, 10.0))
        self.assertLess(s["other_secs"], 1.0)
        parts = s["model_secs"] + s["prep_secs"] + s["wrap_secs"] + s["other_secs"] + sum(s["waits"].values())
        self.assertAlmostEqual(parts, s["wall_secs"], delta=0.3)
        w = speed.wait_breakdown(s)
        self.assertEqual(w["loading"], 195.0)
        self.assertIn("loading the model 195 s", speed.plain_wait(w))

    def test_more_loading_than_the_call_took_is_capped(self):
        rt = speed.RunTiming()
        turn = mock.Mock(prompt_tokens=1, text="a", tool_calls=[], timings={})
        rt.model_call(1, "main", turn, 4.0)
        rt.move_to_wait("loading", 50.0)
        self.assertEqual((rt.rows[-1].secs, rt.waits["loading"]), (0.0, 4.0))


class RunThroughTheApiTests(GuiCase):
    warm_on_run = True

    def setUp(self):
        super().setUp()
        waking.reset_warm_for_tests()
        agent._LAST_ANSWER.clear()
        self.addCleanup(waking.reset_warm_for_tests)
        self.addCleanup(agent._LAST_ANSWER.clear)

    def test_post_api_run_on_a_cold_engine_sends_one_warm_up_request_besides_the_runs_own(self):
        self.stub.script[OPENAI_PATH] = [oa_text("ok"), oa_text("ok")]
        s, _h, _b = self.c.post("/api/run", {"task": "Reply with exactly: ok"})
        self.assertEqual(s, 200)
        self.finish_run()
        wait_for(lambda: len(self.chat_requests()) >= 2)
        self.assertEqual(len(self.chat_requests()), 2)   # the warm-up (one token) and the run's own call, once each


if __name__ == "__main__":
    unittest.main()
