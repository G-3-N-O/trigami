"""Build 85 (NEXT_BUILD 237): no step ceiling on a model that costs nothing per call.

Covers the setting (On / Off, older saved values), the "not paid or metered" test (a LAN machine counts, a paid or hosted
model does not), the chat and job limits for both kinds of model, and a real job loop on an unmetered model going past the
old ceilings. The agent-loop tests are in test_b85_growth_agent.py."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from trigami import growth
from trigami.job import packet as pk
from trigami.job.loop import JobLoop
from trigami.registry import ModelEntry

from .test_build79_job_growth import Fixture, StubPlanner
from .test_job import needs_git, ms


def entry(base_url="http://127.0.0.1:8080/v1", **kw):
    return ModelEntry("m", base_url, model="m-1", **kw)


class ModeTests(unittest.TestCase):
    def test_the_modes_are_on_and_off(self):
        self.assertEqual(growth.MODES, ("on", "off"))
        self.assertEqual(growth.DEFAULT_MODE, "on")
        self.assertEqual(set(growth.MODE_WORDS), {"on", "off"})
        self.assertFalse(hasattr(growth, "NO_CEILING_HARD_STOP"))

    def test_old_stored_values_read_as_on_and_off_is_kept(self):
        for raw, want in (("ceiling", "on"), ("none", "on"), ("on", "on"), ("off", "off"), (None, "on"), ("", "on"),
                          ("Off", "on"), ("banana", "on"), (5, "on"), (["off"], "on"), (True, "on")):
            self.assertEqual(growth.clean_mode(raw), want, repr(raw))


class UnmeteredTests(unittest.TestCase):
    def test_a_machine_on_this_computer_or_its_network_costs_nothing_per_call(self):
        for url in ("http://127.0.0.1:8080/v1", "http://localhost:8080/v1", "http://192.168.1.50:8080/v1",
                    "http://10.0.0.7:8080/v1", "http://basalt-box:8080/v1", "http://buildhost.local:8080/v1"):
            self.assertTrue(growth.is_unmetered(entry(url)), url)  # NOT just localhost: Basalt on another LAN machine counts

    def test_a_paired_trigami_computer_costs_nothing_per_call(self):
        self.assertTrue(growth.is_unmetered(entry("https://127.0.0.1:9/v1", pair="quant")))

    def test_a_paid_or_hosted_model_is_metered(self):
        for e in (entry("https://api.anthropic.com", protocol="anthropic"),
                  entry("http://192.168.1.50:8080/v1", protocol="anthropic"),
                  entry("cli://claude", protocol="claude-cli"),
                  entry("http://192.168.1.50:8080/v1", hosted=True),
                  entry("https://api.openai.com/v1"),
                  entry("https://models.example.org/v1"),
                  entry("http://192.168.1.50:8080/v1", api_key_env="SOME_KEY")):
            self.assertFalse(growth.is_unmetered(e), (e.base_url, e.protocol))

    def test_what_it_cannot_tell_is_metered(self):
        self.assertFalse(growth.is_unmetered(None))
        self.assertFalse(growth.is_unmetered(SimpleNamespace()))


class LimitMathTests(unittest.TestCase):
    def test_chat_ceiling(self):
        self.assertEqual(growth.chat_ceiling("on", 150), growth.CHAT_CEILING)
        self.assertEqual(growth.chat_ceiling("on", 5000), 5000, "a larger limit the owner set is kept")
        self.assertIsNone(growth.chat_ceiling("on", 150, unmetered=True))
        self.assertIsNone(growth.chat_ceiling("ceiling", 150, unmetered=True))  # an old saved value reads as On
        self.assertEqual(growth.chat_ceiling("off", 150), 150)
        self.assertEqual(growth.chat_ceiling("off", 150, unmetered=True), 150, "Off never raises, whatever the model")

    def test_a_raise_still_adds_a_few_steps_at_a_time(self):
        self.assertEqual(growth.raise_step(150), 50)
        self.assertEqual(growth.raise_step(6), 10)

    def test_job_run_ceiling(self):
        self.assertEqual(growth.job_run_ceiling("on", 40, 5000), growth.JOB_RUN_CEILING)
        self.assertEqual(growth.job_run_ceiling("on", 40, 5000, unmetered=True), 5000)
        self.assertEqual(growth.job_run_ceiling("on", 40, 60, unmetered=True), 60, "never past what the job has left")
        self.assertEqual(growth.job_run_ceiling("on", 40, 5000, owner_cap=90, unmetered=True), 90, "a worker keeps the owner's cap")
        self.assertEqual(growth.job_run_ceiling("off", 40, 5000, unmetered=True), 40)

    def test_job_limits_and_the_one_hard_number(self):
        caps = pk.clean_caps({"max_total_steps": 800})
        big = {**growth.new_growth(), "steps": 50_000, "minutes": 100_000}
        self.assertEqual(growth.job_limits(caps, big, "on"), (growth.JOB_STEPS_CEILING, float(growth.JOB_MINUTES_CEILING)))
        self.assertEqual(growth.job_limits(caps, big, "on", unmetered=True), (growth.FILE_LIMIT_STEPS, float(growth.FILE_LIMIT_MINUTES)))
        self.assertEqual((growth.FILE_LIMIT_STEPS, growth.FILE_LIMIT_MINUTES), (pk.CAP_LIMITS["max_total_steps"][1], pk.CAP_LIMITS["max_minutes"][1]))
        self.assertEqual(growth.job_limits(caps, big, "off", unmetered=True), (800, 480.0))
        some = {**growth.new_growth(), "steps": 2600, "minutes": 1000}
        self.assertEqual(growth.job_limits(caps, some, "on")[0], 3000)
        self.assertEqual(growth.job_limits(caps, some, "on", unmetered=True)[0], 3400, "past the paid ceiling")

    def test_a_milestone_raise_past_the_paid_ceiling_says_so_on_an_unmetered_model(self):
        caps = pk.clean_caps({"max_total_steps": 2900})
        g = {**growth.new_growth(), "steps": 100, "minutes": 60}
        same, words = growth.grow_job(caps, g, "on", done=2)
        self.assertEqual(same["steps"], 300)
        self.assertEqual(growth.job_limits(caps, same, "on")[0], 3000)
        more, words = growth.grow_job(caps, g, "on", done=2, unmetered=True)
        self.assertIn("from 3000 to 3200 steps", words)
        self.assertIn("because 2 milestones are done", words)
        self.assertEqual(more["limit_steps"], 3200)


class CapMathNoRuns(unittest.TestCase):
    def loop(self, unmetered, spent=0):
        lp = JobLoop("unused", None, StubPlanner([]), None, None)
        lp.packet = pk.Packet(goal="g", caps=pk.clean_caps({"max_total_steps": 800}))
        lp.packet.spent["steps"] = spent
        lp.packet.growth = {**growth.new_growth(), "steps": 6000, "minutes": 3000}
        lp.unmetered = unmetered
        return lp

    def test_the_loop_gives_an_unmetered_job_room_past_the_old_ceilings(self):
        paid, free = self.loop(False), self.loop(True)
        self.assertEqual(paid.limits(), (3000, 1440.0))
        self.assertEqual(free.limits(), (6800, 3480.0))
        self.assertEqual(paid.run_ceiling(), growth.JOB_RUN_CEILING)
        self.assertEqual(free.run_ceiling(), 6800)
        self.assertEqual(self.loop(True, spent=6790).run_ceiling(), 10, "never past what the job has left")


@needs_git
class UnmeteredJobRunTests(Fixture):
    """The REAL JobLoop with REAL Agent runs on the stub model."""

    def test_a_job_run_on_an_unmetered_model_goes_past_the_old_run_ceiling(self):
        lp = self.make_loop(self.long_script, ms("Big"), unmetered=True)
        caps = {"max_total_steps": 1000, "steps_per_run": 10, "runs_per_attempt": 1, "tries": 1}
        with mock.patch.object(growth, "JOB_RUN_CEILING", 25):
            lp.start("big", "stub", caps=caps)
        self.assertEqual(self.runs[0]["limit"], 10)
        self.assertEqual(self.runs[0]["ceiling"], 1000, "no run ceiling of ours: only what the job has left")
        self.assertGreater(self.runs[0]["steps"], 25, "the run earned raises past the paid ceiling")

    def test_a_job_run_on_a_paid_model_still_stops_at_the_run_ceiling(self):
        lp = self.make_loop(self.long_script, ms("Big"), unmetered=False)
        caps = {"max_total_steps": 1000, "steps_per_run": 10, "runs_per_attempt": 1, "tries": 1}
        with mock.patch.object(growth, "JOB_RUN_CEILING", 25):
            lp.start("big", "stub", caps=caps)
        self.assertEqual((self.runs[0]["ceiling"], self.runs[0]["steps"]), (25, 25))

    def test_the_owners_step_limit_still_ends_a_job_that_cannot_pass_on_an_unmetered_model(self):
        self.accept = lambda cmd: (False, "nope")
        lp = self.make_loop(self.long_script, ms("Never passes"), unmetered=True)
        caps = {"max_total_steps": 100, "steps_per_run": 10, "runs_per_attempt": 20, "tries": 10}
        p = lp.start("a job that cannot pass", "stub", caps=caps)
        self.assertEqual(p.spent["steps"], 100, "growth adds nothing for a failed try, so the job's own cap holds")
        self.assertEqual(p.growth, growth.new_growth())

    def test_passed_milestones_lift_an_unmetered_job_past_the_paid_ceiling(self):
        with mock.patch.object(growth, "JOB_STEPS_CEILING", 300):
            lp = self.make_loop(self.passing_script, ms("A", "B", "C", "D"), unmetered=True)
            p = lp.start("four", "stub", caps={"max_total_steps": 100, "steps_per_run": 10})
            self.assertEqual(p.state, "done", p.reason)
            self.assertEqual(lp.limits()[0], 900)  # 100 + 4 * 200


class WiringTests(unittest.TestCase):
    """Every front end that starts a job or a chat run tells it whether the model is unmetered."""

    def test_each_front_end_sets_it(self):
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent / "trigami"
        for rel, want in (("ui/runner.py", "agent.unmetered = growth.is_unmetered(entry)"),
                          ("ui/runner.py", "loop.unmetered = growth.is_unmetered(b.entry)"),
                          ("ui/runner.py", "loop.unmetered = growth.is_unmetered(entry)"),
                          ("job/headless.py", "self.loop.unmetered = growth.is_unmetered("),
                          ("job/headless.py", "agent.unmetered = self.loop.unmetered"),
                          ("mcpserver/engine.py", "loop.unmetered = growth.is_unmetered(entry)")):
            self.assertIn(want, (root / rel).read_text(encoding="utf-8"), (rel, want))


if __name__ == "__main__":
    unittest.main()
