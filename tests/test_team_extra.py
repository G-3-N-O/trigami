"""Team jobs, the next part of build 127: the Extra model (a third opinion and a second check), the tests that run again when
the milestones are done, and what a fix has to keep passing."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trigami.config import Settings, project_policy_path, save_settings
from trigami.executor import Executor
from trigami.job import headless
from trigami.job import packet as pk
from trigami.job import team as tm
from trigami.job.gitops import GitError
from trigami.job.loop import JobLoop
from trigami.notify.notifier import Notifier
from trigami.policy import Policy
from trigami.tools import Toolbox

from .stub_server import OPENAI_PATH, oa_text
from .test_job_front import CliCase, run_script
from .test_job_ui import Approver, JobCase
from .test_team import GOAL, MODELS, TeamCase, needs_git, problem, registry_in

SECOND = '[models.second]\nbase_url = "http://127.0.0.1:9/v1"\nlabel = "Second 9B"\n'
TEST = "assert total == 2"
ONE, TWO = "run-One", "run-Two"  # FakePlanner's two step tests


class ExtraCase(TeamCase):
    def setUp(self):
        super().setUp()
        self.registry = registry_in(self.dir, MODELS + SECOND)
        self.results: dict[str, list] = {}  # step test -> what it does each time it is run again
        self.again: list[str] = []
        self.runs.checks = ["ALL GOOD", "ALL GOOD"]

    def quiet(self, command):
        self.again.append(command)
        queue = self.results.get(command)
        got = queue.pop(0) if queue else "passed"
        if callable(got):
            got = got()
        if isinstance(got, Exception):
            raise got
        return got, "exit code 0" if got == "passed" else "exit code 1"

    def loop(self, team=True, **kw):
        loop = super().loop(team)
        loop.quiet_test = self.quiet
        if team:
            self.team.opinions = ["1. Handle an empty list.", "Neither saw the empty file."]
        return loop

    def run_job(self, plan="thinker", check="checker", extra="second", team=True, **caps):
        loop = self.loop(team)
        if caps:
            loop.grow_mode = "off"
        picks = {"plan": plan, "check": check, **({"extra": extra} if extra else {})} if team else None
        return loop.start(GOAL, "builder", caps or None, team=picks)

    def lines(self):
        return [d["message"] for k, d in self.events if k == "note"]


@needs_git
class EndTestTests(ExtraCase):
    """Every job ends by running its steps' tests again."""

    def test_a_plain_job_runs_them_once_and_says_so_first(self):
        p = self.run_job(team=False)
        self.assertEqual((p.state, p.reason), ("done", ""))
        self.assertEqual(self.again, [ONE, TWO])
        said = self.lines()
        self.assertEqual(said[-2:], ["All 2 tests pass.", "The job is done: every milestone passed."])
        self.assertNotIn("baseline", p.to_dict())
        self.assertNotIn("team", p.to_dict())

    def test_a_failing_one_leaves_the_job_done_and_is_named(self):
        self.results[ONE] = ["failed"]
        p = self.run_job(team=False)
        self.assertEqual((p.state, p.reason), ("done", "a test fails: step 1 (One)"))
        self.assertEqual(self.lines()[-2:], ["1 of 2 tests fails: step 1 (One).",
                                             "The job is done: every milestone passed, but a test fails: step 1 (One)."])

    def test_one_that_would_need_a_question_is_named_as_not_run(self):
        self.results[TWO] = ["not_run"]
        p = self.run_job(team=False)
        self.assertEqual((p.state, p.reason), ("done", ""))
        self.assertEqual(self.lines()[-2], "1 of 2 tests passes. Not run: step 2 (Two).")

    def test_one_that_cannot_be_started_never_fails_the_job(self):
        self.results[ONE] = [RuntimeError("a run is already active")]
        p = self.run_job(team=False)
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual(self.again, [ONE], "the rest is not started")
        self.assertEqual(self.lines()[-2], "Not run: step 1 (One), step 2 (Two).")

    def test_git_failing_to_put_back_never_fails_the_job(self):
        loop = self.loop(False)
        with mock.patch.object(JobLoop, "_put_back", side_effect=GitError("locked")):
            p = loop.start(GOAL, "builder")
        self.assertEqual(p.state, "done", p.reason)
        self.assertIn("After the tests: locked", self.lines())

    def test_what_they_change_is_put_back(self):
        def write():
            (self.ws / "app.py").write_text("changed by a test\n", encoding="utf-8")
            (self.ws / "made.db").write_text("x", encoding="utf-8")
            return "passed"

        self.results[TWO] = [write]
        p = self.run_job(team=False)
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual((self.ws / "app.py").read_text(encoding="utf-8"), "total = 1\n")
        self.assertFalse((self.ws / "made.db").exists())
        self.assertIn("Files that changed during the tests were put back", "\n".join(self.lines()))

    def test_past_their_time_the_rest_is_not_run(self):
        now = [0.0]
        loop = self.loop(False)
        loop.clock = lambda: now[0]

        def slow():
            now[0] += 11 * 60
            return "passed"

        self.results[ONE] = [slow]
        p = loop.start(GOAL, "builder")
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual(self.again, [ONE])
        self.assertIn("1 of 2 tests passes. Not run: step 2 (Two).", self.lines())

    def test_a_stop_while_they_run_stops_the_job_and_a_resume_runs_them_again(self):
        loop = self.loop(False)

        def stop():
            loop.cancel()
            return "failed"

        self.results[ONE] = [stop]
        p = loop.start(GOAL, "builder")
        self.assertEqual(p.state, "stopped", p.reason)
        self.assertNotIn("tests", self.lines()[-1])
        self.again.clear()
        p = self.loop(False).resume()
        self.assertEqual((p.state, self.again), ("done", [ONE, TWO]))

    def test_without_a_way_to_run_them_nothing_changes(self):
        loop = self.loop(False)
        loop.quiet_test = None
        p = loop.start(GOAL, "builder")
        self.assertEqual((p.state, self.again), ("done", []))
        self.assertEqual(self.lines()[-1], "The job is done: every milestone passed.")


@needs_git
class ExtraTurnTests(ExtraCase):
    def test_the_extra_model_gives_a_third_opinion_and_checks_again(self):
        p = self.run_job()
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual(self.runs.kinds(), ["ideas", "build", "build", "check", "check"])
        self.assertEqual([c.model for c in self.runs.calls], ["thinker", "builder", "builder", "checker", "second"])
        self.assertEqual([name for name, _s, _u in self.team.asked], ["checker", "second"])
        _name, system, user = self.team.asked[1]
        self.assertEqual(system, tm.THIRD_SYSTEM)
        self.assertIn("The second opinion:\n<data>\n1. Handle an empty list.", user)
        self.assertIn(tm.THIRD_HEAD.strip(), p.brief)
        self.assertIn("Neither saw the empty file.", p.brief)
        self.assertIn("Neither saw the empty file.", self.runs.calls[1].context, "the builder is told it")
        self.assertEqual(self.turns(p), [(t, "done") for t in ("ideas", "opinion", "third", "check", "check2")])
        self.assertEqual([(x["turn"], x["state"]) for x in self.team.lines(p)],
                         [(t, "done") for t in ("ideas", "opinion", "third", "build", "check", "check2")])
        self.assertIn("checker and Second 9B checked the work and found no problem.", self.said())
        self.assertEqual(self.again, [ONE, TWO, ONE, TWO], "before the first check, and at the end")
        self.assertEqual(p.baseline, {ONE: "passed", TWO: "passed"})

    def test_it_checks_even_when_the_first_check_could_not(self):
        self.runs.checks = [RuntimeError("no model"), "ALL GOOD"]
        p = self.run_job()
        self.assertEqual(self.turns(p)[-2:], [("check", "skipped"), ("check2", "done")])
        self.assertIn("Second 9B checked the work and found no problem.", self.said())
        self.assertNotIn("The work was not checked", self.said())

    def test_one_that_was_removed_since_is_skipped_and_the_job_is_done(self):
        p = self.run_job(extra="gone")
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual([t for t in self.turns(p) if t[0] in ("third", "check2")],
                         [("third", "skipped"), ("check2", "skipped")])
        self.assertIn("The second check was skipped: no model of that name is set up.", self.said())

    def test_a_resume_after_it_was_removed_skips_its_turns(self):
        loop = self.loop()
        self.team.opinions = ["1. A.", lambda: (loop.cancel(), "late")[1]]
        loop.start(GOAL, "builder", team={"plan": "thinker", "check": "checker", "extra": "second"})
        self.registry = registry_in(self.dir)  # "second" is not in it any more
        p = self.loop().resume()
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual(p.team["extra"], "second")
        self.assertEqual([t for t in self.turns(p) if t[0] in ("third", "check2")],
                         [("third", "skipped"), ("check2", "skipped")])

    def test_the_engines_of_all_the_models_are_let_go(self):
        seen = []
        loop = self.loop()
        self.team.release = lambda using, others: seen.append((using, set(others))) or []
        loop.start(GOAL, "builder", team={"plan": "thinker", "check": "checker", "extra": "second"})
        self.assertIn("second", seen[0][1])

    def test_it_reads_the_proposal_alone_when_plan_and_check_are_one_model(self):
        self.run_job(check="thinker")
        self.assertEqual([name for name, _s, _u in self.team.asked], ["second"])
        self.assertNotIn("The second opinion:", self.team.asked[0][2])

    def test_a_stop_in_the_third_opinion_is_picked_up_there(self):
        loop = self.loop()
        self.team.opinions = ["1. A.", lambda: (loop.cancel(), "late")[1]]
        p = loop.start(GOAL, "builder", team={"plan": "thinker", "check": "checker", "extra": "second"})
        self.assertEqual(p.state, "stopped")
        self.assertEqual(self.turns(p), [("ideas", "done"), ("opinion", "done")])
        loop = self.loop()
        self.team.opinions = ["1. B."]
        p = loop.resume()
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual([name for name, _s, _u in self.team.asked], ["second"])
        self.assertEqual(self.runs.kinds().count("ideas"), 1)

    def test_a_step_that_already_fails_is_told_to_the_checker(self):
        self.results[ONE] = ["failed", "failed"]
        self.runs.checks = [problem("total return 2", TEST), "ALL GOOD"]
        loop = self.loop()
        self.team.results[TEST] = ["asserted", "passed"]
        p = loop.start(GOAL, "builder", team={"plan": "thinker", "check": "checker", "extra": "second"})
        check = next(c for c in self.runs.calls if c.kind == "check")
        self.assertIn("no longer passes", check.task)
        self.assertIn("step 1 (One)", check.task)
        fix = next(m for m in p.milestones if m.get("kind") == "fix")
        self.assertEqual(fix["test"], TWO, "a fix keeps what passed")
        self.assertEqual((p.state, p.reason), ("done", "a test fails: step 1 (One)"))

    def test_a_fix_that_breaks_a_step_that_passed_is_rolled_back(self):
        self.runs.checks = [problem("total return 2", TEST), "ALL GOOD"]
        # before the check it passes; after each try of the fix it fails; at the end it passes again
        self.results[ONE] = ["passed", "failed", "failed", "passed"]
        loop = self.loop()
        self.team.results[TEST] = ["asserted", "passed", "passed"]
        p = loop.start(GOAL, "builder", team={"plan": "thinker", "check": "checker", "extra": "second"})
        self.assertEqual(p.state, "done", p.reason)
        fix = next(m for m in p.milestones if m.get("kind") == "fix")
        self.assertEqual(fix["state"], "not_fixed")
        self.assertIn("the test of step 1 (One) passed before this fix and fails now", fix["notes"])
        self.assertEqual(sorted(f.name for f in self.ws.glob("step*.txt")), ["step1.txt", "step2.txt"], "rolled back")
        self.assertIn("Not fixed: total return 2.", self.said())

    def test_a_fix_keeps_a_step_test_that_could_not_be_run_before_the_check(self):
        self.runs.checks = [problem("total return 2", TEST), "ALL GOOD"]
        self.results = {ONE: ["not_run", "not_run"], TWO: ["not_run", "not_run"]}
        loop = self.loop()
        self.team.results[TEST] = ["asserted", "passed"]
        p = loop.start(GOAL, "builder", team={"plan": "thinker", "check": "checker", "extra": "second"})
        fix = next(m for m in p.milestones if m.get("kind") == "fix")
        self.assertEqual((fix["test"], fix["state"]), (TWO, "passed"))
        self.assertEqual(self.tests, [ONE, TWO, TWO], "asked for as any milestone's test is")

    def test_a_fix_that_breaks_the_test_it_carries_is_not_taken(self):
        self.runs.checks = [problem("total return 2", TEST), "ALL GOOD"]
        loop = self.loop()
        self.team.results[TEST] = ["asserted"]
        ran: list = []
        loop.run_test = lambda c: (ran.append(c) or ran.count(TWO) < 2, "exit code 1")
        p = loop.start(GOAL, "builder", team={"plan": "thinker", "check": "checker", "extra": "second"})
        self.assertEqual([m["state"] for m in p.milestones if m.get("kind") == "fix"], ["not_fixed"])

    def test_the_reruns_of_a_fix_have_the_same_time(self):
        self.runs.checks = [problem("total return 2", TEST), "ALL GOOD"]
        now = [0.0]

        def slow():
            now[0] += 11 * 60
            return "passed"

        self.results["run-Zero"] = ["passed", slow, slow]  # the first one eats all the time
        self.planner = type(self.planner)(("Zero", "One", "Two"))
        loop = self.loop()
        loop.clock = lambda: now[0]
        self.team.results[TEST] = ["asserted", "passed", "passed"]
        p = loop.start(GOAL, "builder", team={"plan": "thinker", "check": "checker", "extra": "second"})
        fix = next(m for m in p.milestones if m.get("kind") == "fix")
        self.assertEqual(fix["state"], "not_fixed")
        self.assertIn("passed before this fix and could not be run now", fix["notes"])

    def test_a_later_fix_has_to_keep_the_earlier_one(self):
        other = "assert size == 2"
        self.runs.checks = [problem("total return 2", TEST), problem("It counts", other)]
        loop = self.loop()
        # proven, fixed; the second proven, then its own passes but the first one's fails: twice, then at the end it passes
        self.team.results = {TEST: ["asserted", "passed", "asserted", "asserted", "passed"],
                             other: ["asserted", "passed", "passed"]}
        p = loop.start(GOAL, "builder", team={"plan": "thinker", "check": "checker", "extra": "second"})
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual([m["state"] for m in p.milestones if m.get("kind") == "fix"], ["passed", "not_fixed"])
        self.assertIn("All 3 tests pass.", self.lines())

    def test_a_job_checked_before_this_judges_its_fix_as_before(self):
        self.runs.checks = [problem("total return 2", TEST), "ALL GOOD"]
        loop = self.loop()
        loop.quiet_test = None  # as an older Trigami: no tests before the check

        def stop(*_a):
            loop.stop()
            return "asserted"

        self.team.fake_judge = stop
        self.team.judge = stop
        p = loop.start(GOAL, "builder", team={"plan": "thinker", "check": "checker"})
        data = json.loads(pk.path_for(self.ws).read_text(encoding="utf-8"))
        self.assertNotIn("baseline", data)
        self.assertNotIn("extra", data["team"])
        data.update(check_rounds=1, turns=[*data["turns"], pk.clean_turn({"turn": "check", "model": "checker", "state": "done",
                                                                          "fixes": 1})])
        data["milestones"].append({**pk.new_milestone("Fix: total return 2", "fix it", TWO), "kind": "fix",
                                   "requirement": "total return 2", "check_language": "python", "check_test": TEST})
        pk.path_for(self.ws).write_text(json.dumps(data), encoding="utf-8")
        p = self.loop().resume()
        self.assertEqual(p.state, "done", p.reason)
        self.assertEqual(p.milestones[-1]["state"], "passed")
        self.assertIsNone(p.baseline)
        self.assertEqual(self.again, [ONE, TWO], "only the tests at the end")


class PacketTests(unittest.TestCase):
    def test_the_extra_model_and_the_baseline_survive_the_file(self):
        steps = [pk.new_milestone("one", "do it", "t"), pk.new_milestone("two", "do it", "u")]
        p = pk.Packet(goal="g", team=pk.clean_team({"plan": "a", "check": "b", "extra": "c"}), baseline={"t": "passed", "u": "odd"},
                      milestones=steps)
        back = pk.Packet.from_dict(p.to_dict())
        self.assertEqual((back.team, back.baseline), ({"plan": "a", "check": "b", "extra": "c"}, {"t": "passed"}))
        self.assertEqual(pk.clean_team({"plan": "a", "check": "b", "extra": ""}), {"plan": "a", "check": "b"})
        self.assertIsNone(pk.Packet.from_dict(pk.Packet(goal="g").to_dict()).baseline)

    def test_only_a_steps_own_test_is_run_again_from_the_file(self):
        steps = [pk.new_milestone("one", "do it", "t"), {**pk.new_milestone("Fix: x", "fix it", "f"), "kind": "fix"}]
        data = pk.Packet(goal="g", team=pk.clean_team({"plan": "a", "check": "b"}), milestones=steps).to_dict()
        data["baseline"] = {"t": "passed", "anything else": "passed", "f": "passed"}
        self.assertEqual(pk.Packet.from_dict(data).baseline, {"t": "passed"})
        data["baseline"] = {"anything else": "passed"}
        self.assertEqual(pk.Packet.from_dict(data).baseline, {}, "run, with nothing to run again: not the same as not run")

    def test_the_extra_model_is_another_one(self):
        self.assertEqual(tm.extra_clash({"plan": "a", "check": "b"}), "")
        self.assertEqual(tm.extra_clash({"plan": "a", "check": "b", "extra": "c"}), "")
        for team in ({"plan": "a", "check": "b", "extra": "a"}, {"plan": "a", "check": "b", "extra": "b"},
                     {"plan": "", "check": "b", "extra": "c"}, {"plan": "a", "extra": "c"}):
            self.assertTrue(tm.extra_clash(team), team)


class QuietShellTests(unittest.TestCase):
    """A test run again asks nothing: a real policy and executor, only the shell stubbed."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "ws"
        self.root.mkdir()
        (self.root / "app.py").write_text("x = 1\n", encoding="utf-8")
        self.asked, self.ran = [], []

    def run_quiet(self, command, shell="default", output="exit code 0"):
        tb = Toolbox(self.root)
        run = lambda args, **_: self.ran.append(args["command"]) or output
        tb.shell = run
        tb.specs["shell"] = __import__("dataclasses").replace(tb.specs["shell"], func=run)
        ex = Executor(Policy(self.root, settings=Settings(sandbox="off", shell=shell)), tb,
                      lambda *a: self.asked.append(a) or True)
        return headless.quiet_shell(ex, command)[0]

    def test_results(self):
        self.assertEqual(self.run_quiet("python app.py"), "passed")
        self.assertEqual(self.run_quiet("python app.py", output="exit code 1"), "failed")
        self.assertEqual(self.run_quiet("python app.py", output="error: cannot start shell: OSError"), "not_run")
        self.assertEqual(self.run_quiet("python app.py", output="error: command timed out after 5s and the program was ended."),
                         "failed")
        self.assertEqual(self.asked, [])

    def test_what_needs_a_question_is_not_run_and_not_asked(self):
        other = self.root.parent / "other"
        other.mkdir()
        (other / "python.exe").write_text("", encoding="utf-8")
        call = "& " if sys.platform == "win32" else ""
        for command, shell in ((f'{call}"{other / "python.exe"}" app.py', "default"), ("python app.py", "ask"),
                               ("python ../outside.py", "default")):
            with self.subTest(command):
                self.assertEqual(self.run_quiet(command, shell), "not_run")
        self.assertEqual((self.asked, self.ran), ([], []))


class NoticeTests(unittest.TestCase):
    def test_done_with_a_failing_test_is_not_announced_as_finished(self):
        from trigami.ui import runner as runner_mod

        notifier = Notifier.__new__(Notifier)
        sent: list = []
        notifier._announce = lambda kind, title, *a: sent.append((kind, title))
        r = runner_mod.Runner.__new__(runner_mod.Runner)
        r.app = SimpleNamespace(notifier=notifier, projects=SimpleNamespace(active=lambda: {"name": "demo"}))
        for reason in ("", "a test fails: step 1 (SECRET)"):
            r._job_notice(SimpleNamespace(id="j", state="done", reason=reason))
        self.assertEqual(sent, [("run_finished", "demo: Finished"), ("run_needs_you", "demo: Done, but a test fails")])


@needs_git
class CliExtraTests(CliCase):
    def setUp(self):
        super().setUp()
        self.models.write_text("".join(f'[models.{n}]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\nmodel = "{n}-model"\n'
                                       for n in ("stub", "thinker", "checker", "second")), encoding="utf-8")
        save_settings(project_policy_path(self.ws, self.home), Settings(sandbox="off"))

    def start(self, *extra):
        return self.run_cli("job", "--workspace", str(self.ws), "start", "make a.py and b.py", *extra, "--models",
                            str(self.models), "--model", "stub", "--quiet", confirm=lambda *a: True, trust_env=False)

    def test_extra_needs_two_other_models(self):
        for picks in (("--extra", "second"), ("--plan-with", "thinker", "--check-with", "checker", "--extra", "thinker")):
            code, _out, err = self.start(*picks)
            self.assertEqual(code, 2, err)
            self.assertIn("Extra model", err)
        self.assertEqual(self.stub.requests, [])

    def test_a_hosted_extra_is_refused(self):
        with self.models.open("a", encoding="utf-8") as f:
            f.write('[models.far]\nbase_url = "https://api.example.com/v1"\n')
        code, _out, err = self.start("--plan-with", "thinker", "--check-with", "checker", "--extra", "far")
        self.assertEqual(code, 2)
        self.assertIn("far cannot be in a team", err)
        self.assertEqual(self.stub.requests, [])

    def test_a_whole_job_with_an_extra_model(self):
        plan = json.dumps({"milestones": [{"title": "First file", "task": "write a.py", "test": "echo ok"},
                                          {"title": "Second file", "task": "write b.py", "test": "echo ok"}]})
        self.stub.queue(OPENAI_PATH, oa_text("Write a.py and b.py."), oa_text("1. Fine."), oa_text("Nothing to add."), oa_text(plan),
                        *run_script("a.py"), oa_text('{"unchanged": true}'), *run_script("b.py"), oa_text("ALL GOOD"),
                        oa_text("ALL GOOD"))
        code, out, err = self.start("--plan-with", "thinker", "--check-with", "checker", "--extra", "second")
        self.assertEqual(code, 0, err + out)
        used = [r["body"]["model"] for r in self.stub.requests if r.get("body")]
        self.assertEqual(used[:3], ["thinker-model", "checker-model", "second-model"])
        self.assertEqual(used[-2:], ["checker-model", "second-model"])
        self.assertIn("extra second", out)
        self.assertIn("The job's one test passes.", err)


@needs_git
class WindowExtraTests(JobCase):
    def setUp(self):
        super().setUp()
        save_settings(project_policy_path(self.ws, self.home), Settings(sandbox="off"))
        self.models.write_text("".join(f'[models.{n}]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\nmodel = "{n}-model"\n'
                                       for n in ("stub", "other", "checker", "second")), encoding="utf-8")

    def test_the_picks_offer_no_extra_until_one_was_chosen(self):
        s, _h, body = self.c.get("/api/job/team")
        self.assertEqual((s, body["pick"]["extra"]), (200, ""))

    def keep(self):
        """A team with an extra, saved with the project and started once without a model being called."""
        started: list = []
        runner = self.inst.app.runner
        with mock.patch.object(runner, "_job_main", lambda *a: started.append(a)):
            team = {"plan": "other", "build": "stub", "check": "checker", "extra": "second"}
            s, _h, body = self.c.post("/api/job/start", {"goal": "g", "team": team})
            self.assertEqual(s, 200, body)
            runner._job_thread.join(5)
        return runner, started

    def test_job_in_the_same_project_takes_the_extra_model_too(self):
        runner, started = self.keep()
        with mock.patch.object(runner, "_job_main", lambda *a: started.append(a)):
            s, _h, body = self.c.post("/api/job/start", {"goal": "g"})
            self.assertEqual(s, 200, body)
            runner._job_thread.join(5)
        self.assertEqual(started[-1][4], {"plan": "other", "check": "checker", "extra": "second"})

    def test_an_extra_model_removed_since_is_refused_for_a_new_job_and_skipped_by_a_resume(self):
        runner, started = self.keep()
        self.models.write_text(self.models.read_text(encoding="utf-8").replace("[models.second]", "[models.renamed]"),
                               encoding="utf-8")
        s, _h, body = self.c.post("/api/job/start", {"goal": "g"})
        self.assertEqual(s, 400, body)
        self.assertIn("second", json.dumps(body))
        pk.save(self.ws, pk.Packet(goal="g", model="stub", state="stopped", team={"plan": "other", "check": "checker",
                                                                                  "extra": "second"}))
        with mock.patch.object(runner, "_job_main", lambda *a: started.append(a)):
            s, _h, body = self.c.post("/api/job/resume")
            self.assertEqual(s, 200, body)
            runner._job_thread.join(5)
        self.assertEqual(pk.load(self.ws).team["extra"], "second", "the job keeps its team; the turn says it was skipped")

    def test_an_extra_that_is_the_planner_or_checker_is_refused(self):
        s, _h, body = self.c.post("/api/job/start", {"goal": "g", "team": {"plan": "other", "build": "stub", "check": "checker",
                                                                           "extra": "other"}})
        self.assertEqual(s, 400)
        self.assertIn("Extra model", json.dumps(body))

    def test_a_whole_job_with_an_extra_model_asks_nothing_at_the_end(self):
        Approver(self, self.reader)
        plan = json.dumps({"milestones": [{"title": "First file", "task": "write a.py", "test": "echo ok"},
                                          {"title": "Second file", "task": "write b.py", "test": "echo ok"}]})
        self.stub.queue(OPENAI_PATH, oa_text("Write a.py and b.py."), oa_text("1. Fine."), oa_text("Nothing to add."), oa_text(plan),
                        *run_script("a.py"), oa_text('{"unchanged": true}'), *run_script("b.py"), oa_text("ALL GOOD"),
                        oa_text("ALL GOOD"))
        team = {"plan": "other", "build": "stub", "check": "checker", "extra": "second"}
        s, _h, body = self.c.post("/api/job/start", {"goal": "make a.py and b.py", "team": team})
        self.assertEqual(s, 200, body)
        final = self.wait_job_end(120)
        self.assertEqual(final["state"], "done", final)
        self.assertEqual([t["turn"] for t in final["turns"]], ["ideas", "opinion", "third", "build", "check", "check2"])
        notes = [e["data"]["data"]["message"] for e in self.reader.events("agent") if e["data"]["kind"] == "memory"]
        self.assertIn("The job's one test passes.", notes)
        self.assertEqual(self.reader.events("confirm"), [])
        s, _h, body = self.c.get("/api/job/team")
        self.assertEqual(body["pick"]["extra"], "second", "kept with the project")


if __name__ == "__main__":
    unittest.main()
