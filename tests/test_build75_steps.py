"""Build 75 (1.15.1): the default "Most steps per run" goes from 40 to 150 (item 161), the plan-moving raise is capped,
and an automatic resume gets the same raise a first turn gets (item 157)."""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from trigami.agent import Agent
from trigami.cli import build_parser
from trigami.mcpserver import settings as wsettings
from trigami.ui.store import ADVANCED_DEFAULTS, GuiConfig, check_advanced

from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .test_agent import Base


class DefaultTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def write(self, adv) -> None:
        (self.home / "gui.json").write_text(json.dumps({"advanced": adv}), encoding="utf-8")

    def test_the_default_is_150_everywhere(self):
        self.assertEqual(ADVANCED_DEFAULTS["max_steps"], 150)
        self.assertEqual(GuiConfig(self.home).advanced()["max_steps"], 150)  # no file at all
        self.assertEqual(wsettings.parse({}).max_steps_cap, 150)
        self.assertEqual(wsettings.WorkerSettings().max_steps_cap, 150)

    def test_the_cli_default_is_150(self):
        self.assertEqual(build_parser().parse_args(["task"]).max_steps, 150)

    def test_no_key_reads_150(self):
        self.write({"compact_at": 70})
        self.assertEqual(GuiConfig(self.home).advanced()["max_steps"], 150)

    def test_a_stored_40_from_an_unrelated_save_reads_150(self):
        # the Advanced page saves every field it shows, so an untouched install has max_steps 40 on disk
        self.write({"max_steps": 40, "confirm_timeout_s": 600.0, "probe_recall": False, "install_scope": "user"})
        self.assertEqual(GuiConfig(self.home).advanced()["max_steps"], 150)

    def test_a_chosen_number_is_kept(self):
        for n in (1, 39, 41, 80, 150, 500):
            self.write({"max_steps": n})
            self.assertEqual(GuiConfig(self.home).advanced()["max_steps"], n)

    def test_the_file_stays_readable_by_the_old_loader(self):
        cfg = GuiConfig(self.home)
        self.write({"max_steps": 40, "probe_recall": True})
        cfg.update("advanced", {"confirm_timeout_s": 300.0})  # a later save of something else
        saved = json.loads((self.home / "gui.json").read_text(encoding="utf-8"))["advanced"]
        self.assertEqual(saved["max_steps"], 40)  # nothing is rewritten and no marker key is added
        self.assertTrue(set(saved) <= set(ADVANCED_DEFAULTS))  # 1.15.0 and 1.14.1 drop a whole section on an unknown key
        check_advanced(saved)  # the old loader's validator accepts it
        self.assertEqual(cfg.advanced()["probe_recall"], True)
        self.assertEqual(cfg.advanced()["max_steps"], 150)
        self.assertEqual(cfg.advanced()["confirm_timeout_s"], 300.0)

    def test_the_range_is_still_1_to_500(self):
        for bad in (0, 501, True, 1.5, "40"):
            with self.assertRaises(Exception):
                check_advanced({"max_steps": bad})
        self.assertEqual(check_advanced({"max_steps": 500}), {"max_steps": 500})


class RaiseTests(Base):
    """Build 79: no fixed count; each raise needs hard evidence (here a real new file on disk plus a ticked plan step)."""

    @staticmethod
    def plan(done: int, total: int = 12):
        return SimpleNamespace(total=total, done_count=done)

    def raises(self, configured: int, rounds: int = 11, **attrs) -> list[int]:
        from trigami import growth
        agent = self.make_agent(max_steps=configured)
        for k, v in attrs.items():
            setattr(agent, k, v)
        agent._judge = growth.EvidenceJudge(self.root)
        agent._judge.start(0)
        tracker = SimpleNamespace(plan=self.plan(0), max_steps=configured)
        out = []
        for i in range(1, rounds + 1):
            (self.root / "work.txt").write_text("v" * i)  # something the file never was before
            tracker.plan = self.plan(i)
            if agent._maybe_extend(tracker, i):
                out.append(agent.max_steps)
        return out

    def test_40_gives_60_80_100_and_keeps_going_in_a_chat(self):
        self.assertEqual(self.raises(40), [60, 80, 100, 120, 140, 160, 180, 200, 220, 240, 260])

    def test_40_in_a_job_run_stops_at_its_ceiling(self):
        self.assertEqual(self.raises(40, is_job=True, raise_ceiling=150), [60, 80, 100, 120, 140, 150])

    def test_150_gives_200_250_300(self):
        self.assertEqual(self.raises(150, rounds=5), [200, 250, 300, 350, 400])

    def test_small_limits_still_add_at_least_ten(self):
        self.assertEqual(self.raises(10, rounds=5), [20, 30, 40, 50, 60])

    def test_plan_ticks_without_evidence_raise_nothing(self):
        from trigami import growth
        agent = self.make_agent(max_steps=40)
        agent._judge = growth.EvidenceJudge(self.root)
        agent._judge.start(0)
        tracker = SimpleNamespace(plan=self.plan(0), max_steps=40)
        for i in range(1, 6):
            tracker.plan = self.plan(i)
            self.assertFalse(agent._maybe_extend(tracker, i))
        self.assertEqual(agent.max_steps, 40)


class ResumeTests(Base):
    """Item 157: a resumed run has no limit of its own. It starts from the person's number and earns the same plan-moving
    raise a first turn does, but only for plan steps it finishes itself."""
    STEPS = [{"text": "one", "done": True}, {"text": "two", "done": False}, {"text": "three", "done": False},
             {"text": "four", "done": False}]

    def resumed(self, max_steps=4):
        agent = self.make_agent(max_steps=max_steps)
        agent.initial_plan = [dict(s) for s in self.STEPS]
        return agent

    def test_a_resume_that_ticks_a_step_gets_the_raise(self):
        done = lambda n: oa_calls((f"d{n}", "plan", {"action": "done", "step": n}))  # noqa: E731
        read = oa_calls(("r", "read_file", {"path": "a.txt"}))
        write = lambda n: oa_calls((f"w{n}", "write_file", {"path": f"out{n}.txt", "content": "new work " * n}))  # noqa: E731
        self.stub.queue(OPENAI_PATH, read, write(1), done(2), write(2), done(3), read, read, oa_text("All steps are done."))
        agent = self.resumed()
        res = agent.run("Continue: 3 of 4 plan steps are still open.")
        self.assertEqual(res.status, "done", res.final)
        self.assertGreater(len(self.stub.requests), 4)
        self.assertGreater(agent.max_steps, 4)
        self.assertGreaterEqual(agent._ext_count, 1)

    def test_inherited_progress_alone_earns_no_raise(self):
        for n in range(3):
            (self.root / f"f{n}.txt").write_text(f"file {n}")
        reads = [oa_calls((f"r{n}", "read_file", {"path": f"f{n % 3}.txt" if n % 2 else "a.txt"})) for n in range(30)]
        self.stub.queue(OPENAI_PATH, *reads)
        agent = self.resumed()
        res = agent.run("Continue: 3 of 4 plan steps are still open.")
        self.assertEqual(res.status, "budget")
        self.assertEqual(len(self.stub.requests), 4)
        self.assertEqual(agent._ext_count, 0)

    def test_the_resume_starts_from_the_persons_setting(self):
        from trigami.ui.runner import Runner
        r = Runner.__new__(Runner)
        r._cancel_requested = threading.Event()
        r._auto_resumes, r._resume_progress = {}, {}
        r._last_stream, r._resume_plan = False, None
        started = []
        r.start = lambda task, **kw: started.append(kw)
        events = []
        app = SimpleNamespace(chats=SimpleNamespace(record={"id": "c1"}, context=lambda: "", begin=lambda t: None),
                              bus=SimpleNamespace(publish=lambda k, d: events.append(d)),
                              clear_pending_resume=lambda: None)
        summary = {"run": "r", "model": "m"}
        plan = {"steps": [dict(s) for s in self.STEPS]}
        for first_start in (None, 80):  # the first start passed nothing (the setting applies) or an explicit number
            started.clear()
            r._last_max_steps = first_start
            r._launch_resume(app, summary, plan, {"task": "Continue", "why": "x", "n": 0})
            time.sleep(1.2)
            self.assertEqual(len(started), 1)
            self.assertEqual(started[0]["max_steps"], first_start)  # never a hard 40


class DefaultsPinnedTests(unittest.TestCase):
    def test_agent_library_default_stays_40(self):
        import inspect
        self.assertEqual(inspect.signature(Agent.__init__).parameters["max_steps"].default, 40)

    @unittest.skipUnless((Path(__file__).resolve().parent.parent / "bench").exists(), "bench/ is not in the public export")
    def test_the_scoreboard_runner_pins_40(self):
        import importlib.util
        path = Path(__file__).resolve().parent.parent / "bench" / "scoreboard" / "runner.py"
        text = path.read_text(encoding="utf-8")
        self.assertRegex(text, r'"max_steps": 40,')
        tl = (path.parent / "tune" / "tunelib.py").read_text(encoding="utf-8")
        self.assertIn("BASELINE_STEPS = 40", tl)


if __name__ == "__main__":
    unittest.main()
