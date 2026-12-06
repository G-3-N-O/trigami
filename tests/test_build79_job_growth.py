"""Build 79 (NEXT_BUILD 198): a job's limits grow while its milestones pass, and a job run earns raises from evidence.

The behavior tests drive the REAL `JobLoop` with REAL `Agent` runs against the scripted stub model server (the same
shape as `headless.SessionRunner.run_once`: a fresh agent per run, `is_job`, `grow_mode`, `raise_ceiling`, the run limit
and `EventTally.summary`). Only the model and the git-free parts are stand-ins."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import growth
from trigami.job import packet as pk
from trigami.job import planner as pl
from trigami.job.headless import EventTally, apply_base, saved_grow_mode
from trigami.job.loop import JobLoop

from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .test_agent import Base as AgentBase
from .test_job import GIT, StubPlanner, needs_git, ms

ROOT = Path(__file__).resolve().parent.parent


class Fixture(AgentBase):
    """One workspace (self.root), one stub model, a real JobLoop whose run_once builds a real Agent."""

    def setUp(self):
        super().setUp()
        self.events: list = []
        self.runs: list[dict] = []  # per run: limit, ceiling, steps, status
        self.grown: list[str] = []
        self.counter = 0
        self.warnings: list = []
        self.accept = lambda cmd: (True, "ok output")

    # ---- scripts the stub model plays ------------------------------------------------------------------------
    def _write(self, tag: str, k: int):
        self.counter += 1
        return oa_calls((f"w{self.counter}", "write_file", {"path": f"f_{tag}_{self.counter}.txt", "content": f"content {tag} {k} {self.counter}"}))

    def _done(self, step: int):
        self.counter += 1
        return oa_calls((f"d{self.counter}", "plan", {"action": "done", "step": step}))

    def passing_script(self, plan):
        """A short run that does real work, ticks every plan step and ends with an answer."""
        out = []
        if not plan:
            out.append(oa_calls(("p", "plan", {"action": "set", "steps": "one\ntwo"})))
            total, start = 2, 0
        else:
            total, start = len(plan), sum(1 for s in plan if s.get("done"))
        for n in range(start + 1, total + 1):
            out += [self._write("ok", n), self._done(n)]
        out.append(oa_text("Milestone finished: the files are written."))
        return out

    def long_script(self, plan, pairs=40):
        """A run that keeps writing new files and ticking plan steps (so it keeps earning raises) and never ends by itself (a plan holds 20 steps at most)."""
        out = []
        if not plan:
            out.append(oa_calls(("p", "plan", {"action": "set", "steps": "\n".join(f"step {i}" for i in range(1, 61))})))
            start = 0
        else:
            start = sum(1 for s in plan if s.get("done"))
        for k in range(pairs):  # four real file changes, then one plan tick: the plan (20 steps at most) lasts about 100 calls
            step = start + k + 1
            out += [self._write("long", k) for _ in range(4)]
            out.append(self._done(step) if step <= 20 else self._write("extra", k))
        return out

    # ---- the real loop -------------------------------------------------------------------------------------------
    def make_loop(self, script, milestones, *, mode=None, owner_cap=None, on_grow=True, unmetered=False):
        def run_once(task, context, plan, base):
            limit, ceiling = self.loop.run_limit(), self.loop.run_ceiling()
            self.stub.script.clear()
            self.stub.queue(OPENAI_PATH, *script(plan))
            tally = EventTally(plan)
            def seen(kind, data):
                tally.see(kind, data)
                if kind == "warning":
                    self.warnings.append((len(self.runs), data.get("message", "")))
            agent = self.make_agent(max_steps=limit, on_event=seen)
            agent.is_job = True
            agent.grow_mode = self.loop.grow_mode
            agent.raise_ceiling = ceiling
            if plan:
                agent.initial_plan = plan
            apply_base(agent, base)
            res = agent.run(task, context)
            self.runs.append({"limit": limit, "ceiling": ceiling, "steps": res.steps, "status": res.status})
            return tally.summary(agent, res)

        self.planner = StubPlanner(milestones)
        self.loop = JobLoop(self.root, run_once, self.planner, lambda k, d: self.events.append((k, d)), None, None,
                            run_test=lambda cmd: self.accept(cmd))
        if mode is not None:
            self.loop.grow_mode = mode
        self.loop.owner_run_cap = owner_cap
        self.loop.unmetered = unmetered
        if on_grow:
            self.loop.on_grow = self.grown.append
        return self.loop

    def notes(self):
        return [d["message"] for k, d in self.events if k == "note"]


@needs_git
class JobGrowsTests(Fixture):
    def test_passed_milestones_raise_the_job_limits_and_notify_once(self):
        lp = self.make_loop(self.passing_script, ms("One", "Two", "Three"))
        seen = []
        orig = lp._grow

        def watch(done):
            orig(done)
            seen.append(lp.limits())
        lp._grow = watch
        p = lp.start("three things", "stub")
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual(seen, [(1000, 540.0), (1200, 600.0), (1400, 660.0)])
        self.assertEqual(p.caps["max_total_steps"], 800, "the owner's own caps are never overwritten")
        self.assertEqual(p.caps["max_minutes"], 480)
        self.assertEqual(p.growth["milestones"], 3)
        words = [n for n in self.notes() if n.startswith("The job's limit was raised")]
        self.assertEqual(len(words), 3)
        self.assertIn("raised from 800 to 1000 steps", words[0])
        self.assertIn("because 1 milestone is done", words[0])
        self.assertEqual(self.grown, [words[0]], "the one notification is made exactly once")
        self.assertTrue(p.growth["notified"])
        self.assertEqual(pk.load(self.root).growth["milestones"], 3, "the growth is saved with the job")
        snap = [d for k, d in self.events if k == "job"][-1]
        self.assertEqual(snap["limits"], {"steps": 1400, "minutes": 660.0})
        self.assertEqual(snap["caps"]["max_total_steps"], 800)

    def test_growth_stops_at_the_ceiling(self):
        titles = [f"M{i}" for i in range(17)]
        def one_step(plan):  # a 1-step plan keeps 17 real runs short
            return [oa_calls(("p", "plan", {"action": "set", "steps": "only"})), self._write("c", 1), self._done(1), oa_text("Done: written.")]
        self.make_loop(one_step, [pk.new_milestone(t, f"build {t}", "check") for t in titles])
        p = self.loop.start("many", "stub")
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual(self.loop.limits(), (3000, 1440.0))
        self.assertEqual(p.growth["limit_steps"], 3000)
        self.assertEqual(len(self.grown), 1)

    def test_a_milestone_with_no_work_of_its_own_earns_no_room(self):
        # Review M2: the second milestone writes the same bytes again, so it passes with no commit of its own and adds nothing.
        def same(plan):
            return [oa_calls(("p", "plan", {"action": "set", "steps": "only"})),
                    oa_calls((f"w{len(self.runs)}", "write_file", {"path": "same.txt", "content": "unchanged"})),
                    self._done(1), oa_text("Done: written.")]
        self.make_loop(same, ms("First", "Second"))
        p = self.loop.start("two", "stub")
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual(p.milestones[1]["commit"], "")
        self.assertEqual(p.growth["milestones"], 1)
        self.assertEqual(self.loop.limits(), (1000, 540.0))

    def test_a_failed_try_adds_nothing(self):
        self.accept = lambda cmd: (False, "AssertionError: still wrong")
        lp = self.make_loop(self.passing_script, ms("Hard"))
        p = lp.start("one hard thing", "stub", caps={"tries": 2})
        self.assertEqual(p.state, "failed", p.reason)
        self.assertEqual(p.growth, growth.new_growth())
        self.assertEqual(lp.limits(), (800, 480.0))
        self.assertEqual(self.grown, [])
        self.assertFalse([n for n in self.notes() if "raised" in n])

    def test_a_failing_milestone_runs_out_at_the_owners_step_limit_even_when_runs_earn_raises(self):
        self.accept = lambda cmd: (False, "nope")
        lp = self.make_loop(self.long_script, ms("Never passes"))
        caps = {"max_total_steps": 100, "steps_per_run": 10, "runs_per_attempt": 20, "tries": 10}
        with mock.patch.object(growth, "JOB_RUN_CEILING", 150):
            p = lp.start("a job that cannot pass", "stub", caps=caps)
        self.assertEqual(p.state, "stopped")
        self.assertEqual(p.spent["steps"], 100, "spent never goes past the job's limit")
        self.assertIn("whole step limit (100 steps)", p.reason)
        self.assertGreater(self.runs[0]["steps"], 10, "the first run earned raises beyond its 10 steps")
        self.assertEqual(self.runs[0]["ceiling"], 100, "the raised run is clamped to what the job has left")
        self.assertLessEqual(sum(r["steps"] for r in self.runs), 100)
        self.assertEqual(p.growth, growth.new_growth())

    def test_at_the_default_caps_a_failing_milestone_runs_out_at_800(self):
        # Item 166's concern at the real numbers: 40-step runs that earn raises toward 150, 4 runs per attempt, 3 tries,
        # a check that never passes. The job stops at exactly 800 steps and gets no growth.
        self.accept = lambda cmd: (False, "AssertionError: still wrong")
        lp = self.make_loop(lambda plan: self.long_script(plan, pairs=60), ms("Never passes"))
        p = lp.start("a job that cannot pass", "stub")
        self.assertEqual(p.caps["max_total_steps"], 800)
        self.assertEqual(p.state, "failed", "at the defaults the 3 tries run out first")
        self.assertLessEqual(p.spent["steps"], 800)
        self.assertEqual(p.growth, growth.new_growth())
        # With tries to spare (every other cap at its default) the job's 800 steps run out, exactly, and nothing grows.
        self.runs.clear()
        self.loop.git.rollback(p.base_commit) if self.loop.git else None
        lp = self.make_loop(lambda plan: self.long_script(plan, pairs=60), ms("Never passes"))
        p = lp.start("a job that cannot pass", "stub", caps={"tries": 10})
        self.assertEqual(p.caps["max_total_steps"], 800)
        self.assertEqual(p.spent["steps"], 800, p.reason)
        self.assertIn("whole step limit (800 steps)", p.reason)
        self.assertTrue(any(r["steps"] > 40 for r in self.runs), "runs earned raises past their 40 steps")
        self.assertTrue(all(r["steps"] <= 150 for r in self.runs))
        self.assertEqual(p.growth, growth.new_growth())

    def test_a_job_run_earns_raises_up_to_its_ceiling_and_the_raise_is_gone_next_run(self):
        lp = self.make_loop(self.long_script, ms("Big"))
        caps = {"max_total_steps": 1000, "steps_per_run": 10, "runs_per_attempt": 2, "tries": 1}
        with mock.patch.object(growth, "JOB_RUN_CEILING", 25):
            p = lp.start("big", "stub", caps=caps)
        self.assertEqual(p.state, "failed")
        self.assertEqual([r["limit"] for r in self.runs], [10, 10], "every run starts at steps_per_run again")
        self.assertEqual([r["ceiling"] for r in self.runs], [25, 25])
        self.assertEqual([r["steps"] for r in self.runs], [25, 25], "a run grows to the ceiling and not beyond")
        self.assertEqual(p.spent["steps"], 50)

    def test_off_means_no_run_raise_and_no_job_growth(self):
        lp = self.make_loop(self.long_script, ms("Big"), mode="off")
        caps = {"max_total_steps": 1000, "steps_per_run": 10, "runs_per_attempt": 2, "tries": 1}
        with mock.patch.object(growth, "JOB_RUN_CEILING", 25):
            p = lp.start("big", "stub", caps=caps)
        self.assertEqual([r["steps"] for r in self.runs], [10, 10])
        self.assertEqual([r["ceiling"] for r in self.runs], [10, 10])
        self.assertEqual(p.growth, growth.new_growth())

    def test_off_keeps_the_limits_when_milestones_pass(self):
        lp = self.make_loop(self.passing_script, ms("One", "Two"), mode="off")
        p = lp.start("two", "stub")
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual(lp.limits(), (800, 480.0))
        self.assertEqual(self.grown, [])
        self.assertEqual(p.growth["milestones"], 0)

    SMALL = {"max_total_steps": 100, "steps_per_run": 10}

    def test_a_paid_or_hosted_model_keeps_a_small_job_at_its_ceiling(self):
        with mock.patch.object(growth, "JOB_STEPS_CEILING", 300), mock.patch.object(growth, "FILE_LIMIT_STEPS", 1000):
            lp = self.make_loop(self.passing_script, ms("A", "B", "C", "D"), mode="on")
            p = lp.start("four", "stub", caps=self.SMALL)
            self.assertEqual(p.state, "done", p.reason)
            self.assertEqual(lp.limits()[0], 300)
            self.assertEqual(len(self.grown), 1)

    def test_an_unmetered_model_goes_past_the_paid_ceiling(self):
        with mock.patch.object(growth, "JOB_STEPS_CEILING", 300), mock.patch.object(growth, "FILE_LIMIT_STEPS", 1000):
            lp = self.make_loop(self.passing_script, ms("A", "B", "C", "D"), mode="on", unmetered=True)
            p = lp.start("four", "stub", caps=self.SMALL)
            self.assertEqual(p.state, "done", p.reason)
            self.assertEqual(lp.limits()[0], 900)  # 100 + 4 * 200, past the "ceiling" of 300


class CapMathTests(unittest.TestCase):
    """Cap math with no runs at all."""

    def loop(self, caps=None, spent=0, mode="on", owner=None):
        lp = JobLoop("unused", None, StubPlanner([]), None, None)
        lp.packet = pk.Packet(goal="g", caps=pk.clean_caps(caps))
        lp.packet.spent["steps"] = spent
        lp.grow_mode, lp.owner_run_cap = mode, owner
        return lp

    def test_a_raised_run_never_overshoots_what_the_job_has_left(self):
        lp = self.loop({"max_total_steps": 100, "steps_per_run": 40}, spent=95)
        self.assertEqual(lp.run_limit(), 5)
        self.assertEqual(lp.run_ceiling(), 5)
        lp = self.loop({"max_total_steps": 800}, spent=0)
        self.assertEqual((lp.run_limit(), lp.run_ceiling()), (40, 150))

    def test_the_limits_include_growth_and_the_owner_cap_holds_for_workers(self):
        lp = self.loop({"max_total_steps": 800}, spent=790)
        lp.packet.growth = {**growth.new_growth(), "steps": 200, "minutes": 60}
        self.assertEqual(lp.limits(), (1000, 540.0))
        self.assertEqual(lp.run_limit(), 40)
        lp.owner_run_cap = 60
        self.assertEqual(lp.run_ceiling(), 60)
        lp.grow_mode = "off"
        self.assertEqual(lp.limits(), (800, 480.0))
        self.assertEqual((lp.run_limit(), lp.run_ceiling()), (10, 10))

    def test_the_cap_messages_name_the_effective_numbers(self):
        lp = self.loop({"max_total_steps": 800}, spent=1000)
        lp.packet.growth = {**growth.new_growth(), "steps": 200, "minutes": 60}
        self.assertEqual(lp._cap_hit(), "the job used its whole step limit (1000 steps)")
        lp.packet.spent["steps"] = 0
        lp.packet.spent["minutes"] = 541
        lp._last_tick = lp.clock()
        self.assertEqual(lp._cap_hit(), "the job used its whole time limit (540 minutes)")


class PacketAndWiringTests(unittest.TestCase):
    def test_defaults_and_planner_prompt(self):
        self.assertEqual(pk.DEFAULT_CAPS["steps_per_run"], 40)
        self.assertEqual(pk.DEFAULT_CAPS["steps_per_run"], growth.JOB_RUN_START)
        self.assertEqual(pk.DEFAULT_CAPS["max_total_steps"], 800)
        self.assertEqual(pk.DEFAULT_CAPS["max_minutes"], 480)
        self.assertIn("about {steps} tool steps", pl.PLAN_SYSTEM)
        filled = pl._fill(pl.PLAN_SYSTEM, shell="x", lo=2, cap=5, steps=growth.PLANNER_STEPS_PER_MILESTONE)
        self.assertIn("about 60 tool steps", filled)
        self.assertNotIn("under 40", filled)

    def test_a_1_16_1_job_file_has_no_growth_and_loads_with_none(self):
        raw = pk.Packet(goal="old job").to_dict()
        raw.pop("growth")
        p = pk.Packet.from_dict(raw)
        self.assertEqual(p.growth, growth.new_growth())
        self.assertEqual(growth.job_limits(p.caps, p.growth, "on"), (800, 480.0))

    def test_growth_round_trips_through_the_job_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pk.Packet(goal="g")
            p.growth = {"milestones": 2, "steps": 400, "minutes": 120, "notified": True, "note": "raised", "limit_steps": 1200,
                        "limit_minutes": 600}
            pk.save(tmp, p)
            q = pk.load(tmp)
            self.assertEqual(q.growth, p.growth)
            self.assertEqual(q.snapshot()["growth"], p.growth)
            self.assertEqual(q.caps, p.caps)

    def test_a_damaged_growth_block_is_repaired(self):
        p = pk.Packet.from_dict({"goal": "g", "growth": {"steps": "lots", "milestones": -3, "note": 5, "notified": 1}})
        self.assertEqual(p.growth["steps"], 0)
        self.assertEqual(p.growth["milestones"], 0)
        self.assertEqual(p.growth["note"], "")

    def test_the_saved_setting_is_read_with_a_safe_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(saved_grow_mode(tmp), "on")

            class Cfg:
                def __init__(self, home):
                    pass

                def advanced(self):
                    return {growth.SETTING_KEY: "off"}
            with mock.patch("trigami.ui.store.GuiConfig", Cfg):
                self.assertEqual(saved_grow_mode(tmp), "off")

            class Bad(Cfg):
                def advanced(self):
                    return {growth.SETTING_KEY: "banana"}
            with mock.patch("trigami.ui.store.GuiConfig", Bad):
                self.assertEqual(saved_grow_mode(tmp), "on")

            class Boom(Cfg):
                def advanced(self):
                    raise OSError("broken")
            with mock.patch("trigami.ui.store.GuiConfig", Boom):
                self.assertEqual(saved_grow_mode(tmp), "on")

    def test_the_worker_engine_uses_the_job_run_start_and_the_owners_cap(self):
        text = (ROOT / "trigami" / "mcpserver" / "engine.py").read_text(encoding="utf-8")
        self.assertIn('{"steps_per_run": min(growth.JOB_RUN_START, settings.max_steps_cap)}', text)
        self.assertIn("loop.owner_run_cap = settings.max_steps_cap", text)
        self.assertIn("loop.grow_mode = saved_grow_mode(self.home)", text)
        self.assertIn("agent.extend_budget = False", text)  # single tasks keep the old behavior

    def test_the_runner_hands_the_job_ceiling_to_every_run(self):
        text = (ROOT / "trigami" / "job" / "headless.py").read_text(encoding="utf-8")
        self.assertIn("agent.grow_mode = self.loop.grow_mode", text)
        self.assertIn("agent.raise_ceiling = self.loop.run_ceiling()", text)

    def test_the_status_line_shows_the_effective_limits_and_the_note(self):
        from trigami.job.cli import status_lines
        p = pk.Packet(goal="g")
        p.growth = {**growth.new_growth(), "note": "The job's limit was raised from 800 to 1000 steps because 1 milestone is done."}
        snap = p.snapshot()
        snap["limits"] = {"steps": 1000, "minutes": 540.0}
        text = "\n".join(status_lines(snap))
        self.assertIn("of 1000 steps", text)
        self.assertIn("of 540 minutes", text)
        self.assertIn("raised from 800 to 1000 steps", text)


if __name__ == "__main__":
    unittest.main()
