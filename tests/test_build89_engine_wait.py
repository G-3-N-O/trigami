"""Build 89: a model on the owner's own hardware whose engine drops does not end the run: it waits, retries with backoff for up to
15 minutes in total, and goes on with messages and plan intact. A cloud model ends at once. Cancel stops the wait. A follow-up
message after a provider_error keeps the plan."""
import dataclasses
import tempfile
import threading
import time
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

import httpx

from trigami.agent import ENGINE_WAIT_MESSAGE, ENGINE_WAIT_TOTAL_S, Agent
from trigami.executor import Executor
from trigami.policy import Policy
from trigami.providers import AssistantTurn, ProviderError, ToolCall
from trigami.providers.base import http_error, transport_message
from trigami.registry import ModelEntry
from trigami.tools import Toolbox
from trigami.track import Tracker
from trigami.ui.runner import Runner


def refused():
    return ProviderError(transport_message("quant", httpx.ConnectError("refused")))


def stopped():
    return http_error("quant", 503, '{"error": "engine stopped"}', "")


def no_reply():
    return ProviderError(transport_message("quant", httpx.ReadTimeout("slow"), 300))


class Stub:
    schema_ok = False
    supports_stream = False

    def __init__(self, base_url, errors, then="All done.", warm=True):
        self.entry = ModelEntry("quant", base_url, protocol="openai", tool_mode="text", model="m")
        self.errors = list(errors)
        self.then = then
        self.calls = 0
        self.warm = warm  # the first call succeeds (and asks for a tool), so the engine was up in this run before it dropped

    def chat(self, messages, tools, **kw):
        self.calls += 1
        if self.warm and self.calls == 1:
            return AssistantTurn(tool_calls=[ToolCall("w1", "list_dir", {"path": "."})])
        if self.errors:
            raise self.errors.pop(0)
        return AssistantTurn(text=self.then)

    def close(self):
        pass


class Clock:
    def __init__(self, cancel_at=None):
        self.t = 0.0
        self.sleeps = []
        self.cancel_at = cancel_at
        self.agent = None

    def now(self):
        return self.t

    def sleep(self, secs):
        self.sleeps.append(secs)
        self.t += secs
        if self.cancel_at is not None and len(self.sleeps) >= self.cancel_at:
            self.agent.cancel()
        return self.agent._cancel.is_set()


class WaitBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.addCleanup(self._tmp.cleanup)

    def make(self, provider, clock):
        ex = Executor(Policy(self.root), Toolbox(self.root, trust_env=False), lambda *a: False)
        events = []
        agent = Agent(provider, ex, tool_mode="text", on_event=lambda k, d: events.append((k, d)))
        agent._engine_clock = clock.now
        agent._engine_sleep = clock.sleep
        clock.agent = agent
        agent.initial_plan = [{"text": "step one", "done": True}, {"text": "step two", "done": False}]
        return agent, events

    @staticmethod
    def warnings(events):
        return [d["message"] for k, d in events if k == "warning"]


class EngineWaitTests(WaitBase):
    def test_local_model_waits_and_goes_on_with_the_plan_intact(self):
        clock = Clock()
        stub = Stub("http://127.0.0.1:8080/v1", [refused(), stopped(), no_reply()])
        agent, events = self.make(stub, clock)
        res = agent.run("do the work")
        self.assertEqual(res.status, "done", res.final)
        self.assertEqual(stub.calls, 5)
        self.assertEqual(clock.sleeps, [10.0, 20.0, 40.0])
        self.assertEqual(agent._tracker.plan.steps, ["step one", "step two"])
        w = self.warnings(events)
        self.assertEqual(w.count(ENGINE_WAIT_MESSAGE), 1)  # once, not per retry
        self.assertEqual(ENGINE_WAIT_MESSAGE, "waiting for the model engine to come back")
        self.assertIn("the model engine is back; going on", w)
        self.assertEqual(agent.timing.waits.get("engine"), 70.0)
        self.assertFalse([1 for k, d in events if k == "error"])

    def test_waiting_does_not_use_a_step(self):
        clock = Clock()
        stub = Stub("http://127.0.0.1:8080/v1", [refused()] * 5, then="Finished.")
        agent, events = self.make(stub, clock)
        res = agent.run("do the work")
        self.assertEqual(res.status, "done", res.final)
        steps = [d["step"] for k, d in events if k == "step"]
        self.assertEqual(stub.calls, 7)  # build 92: the same request goes out again in place; no new step event per retry
        self.assertEqual(steps, sorted(set(steps)))

    def test_gives_up_after_fifteen_minutes_as_provider_error(self):
        clock = Clock()
        stub = Stub("http://127.0.0.1:8080/v1", [refused()] * 500)
        agent, events = self.make(stub, clock)
        res = agent.run("do the work")
        self.assertEqual(res.status, "provider_error")
        self.assertEqual(clock.t, ENGINE_WAIT_TOTAL_S)
        self.assertEqual(clock.sleeps[:5], [10.0, 20.0, 40.0, 60.0, 60.0])
        w = self.warnings(events)
        self.assertEqual(w.count(ENGINE_WAIT_MESSAGE), 1)
        self.assertIn("the model engine did not come back in 15 minutes", w)

    def test_a_marked_own_hardware_host_waits_too(self):
        clock = Clock()
        stub = Stub("http://192.168.1.50:8080/v1", [refused()])
        stub.entry = dataclasses.replace(stub.entry, own_hardware=True, own_hardware_for="192.168.1.50")
        agent, _ = self.make(stub, clock)
        self.assertEqual(agent.run("x").status, "done")
        self.assertEqual(clock.sleeps, [10.0])

    def test_cloud_model_ends_at_once_as_before(self):
        clock = Clock()
        stub = Stub("https://api.openai.com/v1", [refused()])
        agent, events = self.make(stub, clock)
        res = agent.run("do the work")
        self.assertEqual(res.status, "provider_error")
        self.assertEqual(stub.calls, 2)
        self.assertEqual(clock.sleeps, [])
        self.assertNotIn(ENGINE_WAIT_MESSAGE, self.warnings(events))

    def test_a_lan_host_without_the_flag_waits(self):
        clock = Clock()
        stub = Stub("http://192.168.1.50:8080/v1", [refused()])
        agent, _ = self.make(stub, clock)
        self.assertEqual(agent.run("x").status, "done")
        self.assertEqual(clock.sleeps, [10.0])

    def test_a_paired_share_host_waits_without_the_flag(self):
        clock = Clock()
        stub = Stub("http://127.0.0.1:8080/v1", [refused()])
        stub.entry = dataclasses.replace(stub.entry, pair="p1")
        agent, _ = self.make(stub, clock)
        self.assertEqual(agent.run("x").status, "done")
        self.assertEqual(clock.sleeps, [10.0])

    def test_a_hosted_provider_does_not_wait(self):
        clock = Clock()
        stub = Stub("http://192.168.1.50:8080/v1", [refused()])
        stub.entry = dataclasses.replace(stub.entry, hosted=True)
        agent, _ = self.make(stub, clock)
        self.assertEqual(agent.run("x").status, "provider_error")
        self.assertEqual(clock.sleeps, [])

    def test_a_cloud_proxy_name_does_not_wait(self):
        clock = Clock()
        stub = Stub("http://127.0.0.1:11434/v1", [refused()])
        stub.entry = dataclasses.replace(stub.entry, model="gpt-oss:cloud")
        agent, _ = self.make(stub, clock)
        self.assertEqual(agent.run("x").status, "provider_error")
        self.assertEqual(clock.sleeps, [])

    def test_no_entry_counts_as_cloud(self):
        clock = Clock()
        stub = Stub("http://127.0.0.1:8080/v1", [refused()])
        stub.entry = None
        agent, _ = self.make(stub, clock)
        self.assertEqual(agent.run("x").status, "provider_error")
        self.assertEqual(clock.sleeps, [])

    def test_other_errors_on_a_local_model_end_at_once(self):
        clock = Clock()
        stub = Stub("http://127.0.0.1:8080/v1", [http_error("quant", 400, '{"error": "bad request"}', "")])
        agent, _ = self.make(stub, clock)
        self.assertEqual(agent.run("x").status, "provider_error")
        self.assertEqual(clock.sleeps, [])

    def test_cancel_during_the_wait_ends_promptly(self):
        clock = Clock(cancel_at=2)
        stub = Stub("http://127.0.0.1:8080/v1", [refused()] * 50)
        agent, _ = self.make(stub, clock)
        res = agent.run("x")
        self.assertEqual(res.status, "canceled")
        self.assertEqual(len(clock.sleeps), 2)

    def test_the_real_wait_wakes_on_cancel(self):
        stub = Stub("http://127.0.0.1:8080/v1", [refused()] * 50)
        agent, _ = self.make(stub, Clock())
        agent._engine_sleep = None  # the real wait, on the cancel event
        timer = threading.Timer(0.2, agent.cancel)
        timer.start()
        self.addCleanup(timer.cancel)
        t0 = time.monotonic()
        res = agent.run("x")
        self.assertEqual(res.status, "canceled")
        self.assertLess(time.monotonic() - t0, 5.0)


class ReviewFixTests(WaitBase):
    def test_the_waking_notice_is_stopped_before_the_backoff_sleeps(self):
        order = []

        class Notice:
            cold = True

            def __init__(self, fire):
                pass

            def wrap(self, cb):
                return cb

            def start(self):
                order.append("start")

            def stop(self):
                order.append("stop")

        clock = Clock()
        real_sleep = clock.sleep
        clock.sleep = lambda secs: (order.append("sleep"), real_sleep(secs))[1]
        agent, _ = self.make(Stub("http://127.0.0.1:8080/v1", [refused()]), clock)
        with mock.patch("trigami.agent._ModelWaitNotice", Notice):
            agent.run("x")
        i = order.index("sleep")
        self.assertIn("stop", order[:i])  # stopped before the first sleep, not only in the finally after the retry decision

    def test_an_engine_that_never_answered_in_this_run_ends_at_once(self):
        clock = Clock()
        stub = Stub("http://127.0.0.1:8080/v1", [refused()] * 5, warm=False)
        agent, _ = self.make(stub, clock)
        res = agent.run("x")
        self.assertEqual(res.status, "provider_error")
        self.assertEqual(stub.calls, 1)
        self.assertEqual(clock.sleeps, [])

    def test_ten_minutes_of_waiting_do_not_count_as_nothing_moving(self):
        clock = Clock()

        class T(Tracker):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                self.clock = clock.now

        agent, _ = self.make(Stub("http://127.0.0.1:8080/v1", [refused()] * 13), clock)
        agent.time_limit = (0.0, 3600.0)  # a stated time limit that started with the run
        with mock.patch("trigami.agent.Tracker", T):
            res = agent.run("x")
        self.assertEqual(res.status, "done", res.final)
        tr = agent._tracker
        self.assertGreaterEqual(clock.t, 600.0)
        self.assertNotIn("nothing has moved", tr._no_progress_reason(clock.t, 5) or "")
        self.assertGreaterEqual(tr.time_limit[0], 600.0)  # the time limit started later by the waited seconds
        self.assertGreaterEqual(tr._progress_time, 600.0)

    def test_a_stale_outage_start_is_not_reused(self):
        clock = Clock()
        stub = Stub("http://127.0.0.1:8080/v1", [refused(), ProviderError("the server does not support images")])
        agent, _ = self.make(stub, clock)
        agent.run("x")
        self.assertIsNone(agent._down_since)
        self.assertEqual(agent._down_n, 0)


class KeptPlanTests(unittest.TestCase):
    def setUp(self):
        r = Runner.__new__(Runner)
        r._kept_plan = None
        r._run_chat_id = "c1"
        self.r = r
        self.app = SimpleNamespace(chats=SimpleNamespace(record={"id": "c1"}))
        self.plan = {"steps": [{"text": "a", "done": True}, {"text": "b", "done": False}], "done": 1, "total": 2}

    def test_a_follow_up_in_the_same_chat_keeps_the_plan_after_provider_error(self):
        self.r._keep_plan(self.app, "provider_error", self.plan, False)
        self.assertEqual(self.r._take_kept_plan(self.app, False), self.plan["steps"])
        self.assertIsNone(self.r._take_kept_plan(self.app, False))  # once

    def test_another_chat_a_cancel_or_another_ending_keeps_nothing(self):
        self.r._keep_plan(self.app, "provider_error", self.plan, False)
        self.app.chats.record = {"id": "c2"}
        self.assertIsNone(self.r._take_kept_plan(self.app, False))
        self.app.chats.record = {"id": "c1"}
        self.r._keep_plan(self.app, "provider_error", self.plan, True)
        self.assertIsNone(self.r._take_kept_plan(self.app, False))
        self.r._keep_plan(self.app, "done", self.plan, False)
        self.assertIsNone(self.r._take_kept_plan(self.app, False))

    def test_the_plan_is_stored_under_the_chat_the_run_started_in(self):
        self.app.chats.record = {"id": "c9"}  # the owner switched chats while the run was going
        self.r._keep_plan(self.app, "provider_error", self.plan, False)
        self.app.chats.record = {"id": "c1"}
        self.assertEqual(self.r._take_kept_plan(self.app, False), self.plan["steps"])

    def test_a_finished_plan_is_not_kept_and_a_resume_does_not_use_it(self):
        self.r._keep_plan(self.app, "provider_error", {"steps": [], "done": 2, "total": 2}, False)
        self.assertIsNone(self.r._take_kept_plan(self.app, False))
        self.r._keep_plan(self.app, "provider_error", self.plan, False)
        self.assertIsNone(self.r._take_kept_plan(self.app, True))


class KeptPlanShowsTests(WaitBase):
    def test_the_kept_plan_is_the_agents_starting_plan(self):
        agent, events = self.make(Stub("http://127.0.0.1:1/v1", []), Clock())
        agent.run("follow up")
        plans = [d for k, d in events if k == "plan"]
        self.assertTrue(plans)
        self.assertEqual([s["text"] for s in plans[0]["steps"]], ["step one", "step two"])


if __name__ == "__main__":
    unittest.main()
