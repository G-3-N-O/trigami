"""Jobs from the command line and from the worker server (build 27 piece 3): `trigami job ...`, MCP `start_job` and
`job_status`. Stub model only; a real temporary git repository (tests skip with a reason when git is missing)."""

import contextlib
import io
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from trigami import cli
from trigami.config import Settings, project_policy_path, save_settings
from trigami.job import cli as jobcli
from trigami.job import gitops
from trigami.job import packet as pk
from trigami.mcpserver.engine import WorkerEngine, WorkerError
from trigami.mcpserver.server import TOOLS
from trigami.runlock import RunLock

from .stub_server import OPENAI_PATH, StubServer, oa_calls, oa_text
from .test_worker_mcp import Env

GIT = gitops.find_git()
needs_git = unittest.skipUnless(GIT, "git is not installed on this computer")


def run_script(name):
    """A stub milestone: plan, one file, step checked, a final answer, the harness's one "did you run it" nudge, PASS."""
    return [oa_calls(("p1", "plan", {"action": "set", "steps": f"write {name}"})),
            oa_calls(("w1", "write_file", {"path": name, "content": "print('hi')\n"})),
            oa_calls(("p2", "plan", {"action": "done", "step": 1})),
            oa_text(f"Wrote {name}."), oa_text(f"Wrote {name}; plain script."), oa_text("PASS")]


UNPLANNABLE = [oa_text("not json"), oa_text("still not json"), oa_text("no")]  # three bad replies: the job fails before any work
PLAN2 = json.dumps({"milestones": [{"title": "First file", "task": "write a.py", "test": "echo ok"},
                                   {"title": "Second file", "task": "write b.py", "test": "echo ok"}]})
# a good plan, the first milestone, the planner's "no change" after it, the second milestone
TWO_FILES = [oa_text(PLAN2), *run_script("a.py"), oa_text('{"unchanged": true}'), *run_script("b.py")]


class CliCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = StubServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.stub.stop()

    def setUp(self):
        self.stub.script.clear()
        self.stub.requests.clear()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.home, self.ws = self.dir / "home", self.dir / "ws"
        self.home.mkdir()
        self.ws.mkdir()
        self.models = self.dir / "models.toml"
        self.models.write_text(f'[models.stub]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\nmodel = "stub-model"\n', encoding="utf-8")
        patcher = mock.patch.dict(os.environ, {"TRIGAMI_HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_cli(self, *argv, **kw):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv), **kw)
        return code, out.getvalue(), err.getvalue()


class CliStatusTests(CliCase):
    def test_status_stop_and_resume_without_a_job(self):
        code, out, _ = self.run_cli("job", "--workspace", str(self.ws), "status")
        self.assertEqual((code, out.strip()), (1, "There is no job in this folder."))
        code, out, _ = self.run_cli("job", "--workspace", str(self.ws), "stop")
        self.assertEqual(code, 1)
        self.assertIn("no running job", out)

    def test_status_prints_the_milestone_table_and_the_spending(self):
        p = pk.Packet(goal="build a note taker", state="stopped", model="stub", reason="stopped by the owner")
        p.milestones = [pk.new_milestone("Storage", "t", "x"), pk.new_milestone("Commands", "t", "x")]
        p.milestones[0].update(state="passed", commit="abcdef1234567890", tries=1)
        p.spent.update(steps=42, minutes=3.5, planner_dollars=0.0123)
        p.last_digest = "Milestone 1 \"Storage\" passed.\nFiles changed: store.py"
        pk.save(self.ws, p)
        code, out, _ = self.run_cli("job", "--workspace", str(self.ws), "status")
        self.assertEqual(code, 0)
        self.assertIn(f"Job {p.id}: stopped (stopped by the owner)", out)
        self.assertIn("Goal: build a note taker", out)
        self.assertIn("1. [passed] Storage, 1 tries, commit abcdef123456", out)
        self.assertIn(">2. [pending] Commands", out)
        self.assertIn("Spent: 42 of 800 steps, 3.5 of 480 minutes, planner $0.0123 of $1.00", out)
        self.assertIn("Last milestone: Milestone 1", out)

    def test_a_running_job_file_is_flagged_and_stop_sets_the_request(self):
        pk.save(self.ws, pk.Packet(goal="g", state="running"))
        code, out, _ = self.run_cli("job", "--workspace", str(self.ws), "status")
        self.assertIn("The file says this job is running", out)
        code, out, _ = self.run_cli("job", "--workspace", str(self.ws), "stop")
        self.assertEqual(code, 0)
        self.assertTrue(pk.load(self.ws).stop_requested)

    def test_start_without_git_or_with_a_bad_model_is_a_plain_error(self):
        with mock.patch("trigami.job.gitops.find_git", return_value=None):
            code, _o, err = self.run_cli("job", "--workspace", str(self.ws), "start", "g", "--models", str(self.models), "--model", "stub")
        self.assertEqual(code, 2)
        self.assertIn("Install Git", err)
        if GIT:
            code, _o, err = self.run_cli("job", "--workspace", str(self.ws), "start", "g", "--models", str(self.models), "--model", "nope")
            self.assertEqual(code, 2)
            self.assertIn("unknown model", err)
            code, _o, err = self.run_cli("job", "--workspace", str(self.ws), "resume", "--models", str(self.models), "--model", "stub")
            self.assertEqual(code, 2)
            self.assertIn("no job", err)

    def test_the_run_lock_wrapper_holds_the_lock_only_while_a_session_is_open(self):
        class Sess:
            closed = 0

            def close(self):
                Sess.closed += 1
        lock = RunLock(self.home)
        other = RunLock(self.home)
        opener = jobcli.with_run_lock(lambda: Sess(), lock, "test", wait_s=0.1)
        s = opener()
        self.assertFalse(other.acquire("someone"))
        with self.assertRaises(RuntimeError):
            jobcli.with_run_lock(lambda: Sess(), RunLock(self.home), "second", wait_s=0.1)()
        s.close()
        self.assertEqual(Sess.closed, 1)
        self.assertTrue(other.acquire("someone"))
        other.release()


@needs_git
class CliRunTests(CliCase):
    def test_start_runs_a_two_milestone_job_and_status_reports_it(self):
        save_settings(project_policy_path(self.ws, self.home), Settings(sandbox="off"))
        self.stub.queue(OPENAI_PATH, *TWO_FILES)
        code, out, err = self.run_cli("job", "--workspace", str(self.ws), "start", "make a.py and b.py", "--models", str(self.models),
                                      "--model", "stub", "--quiet", confirm=lambda *a: True, trust_env=False)
        self.assertEqual(code, 0, err)
        self.assertIn("[passed] First file", out)
        self.assertIn("[passed] Second file", out)
        self.assertIn("Planning with stub (this job's own model).", err)
        self.assertTrue((self.ws / "a.py").exists())
        self.assertEqual(pk.load(self.ws).state, "done")
        code, out, _ = self.run_cli("job", "--workspace", str(self.ws), "status")
        self.assertIn(": done", out)
        code, _o, err = self.run_cli("job", "--workspace", str(self.ws), "resume", "--models", str(self.models), "--model", "stub",
                                     "--quiet", confirm=lambda *a: True, trust_env=False)
        self.assertEqual(code, 0, "resuming a finished job is a no-op")

    def test_a_planner_that_keeps_returning_junk_fails_the_job_before_any_work(self):
        save_settings(project_policy_path(self.ws, self.home), Settings(sandbox="off"))
        self.stub.queue(OPENAI_PATH, *UNPLANNABLE)
        code, out, err = self.run_cli("job", "--workspace", str(self.ws), "start", "make a.py", "--models", str(self.models),
                                      "--model", "stub", "--quiet", confirm=lambda *a: True, trust_env=False)
        self.assertEqual(code, 1)
        self.assertIn("did not produce a milestone list after three tries", err)
        self.assertFalse((self.ws / "a.py").exists())
        packet = pk.load(self.ws)  # the file on disk, not a leftover "planning"
        self.assertEqual(packet.state, "failed")
        self.assertIn("did not produce a milestone list after three tries, so the job stopped before any work", packet.reason)
        self.assertIn("(stub-model)", packet.reason)
        self.assertEqual(packet.milestones, [])
        self.assertEqual(len(self.stub.requests), 3, "three tries, no run")

    def test_planner_flag_is_parsed_and_passed_to_the_planner(self):
        save_settings(project_policy_path(self.ws, self.home), Settings(sandbox="off"))
        seen = []
        real = jobcli.build_planner

        def spy(*a, **kw):
            seen.append(kw.get("override"))
            return real(*a, **kw)
        for args, want in (((), None), (("--planner", "signin"), "signin"), (("--planner", "api"), "api")):
            self.stub.script.clear()
            self.stub.queue(OPENAI_PATH, *UNPLANNABLE)
            with mock.patch.object(jobcli, "build_planner", spy):
                self.run_cli("job", "--workspace", str(self.ws), "start", "g", *args, "--models", str(self.models),
                             "--model", "stub", "--quiet", confirm=lambda *a: True, trust_env=False)
            self.assertEqual(seen[-1], want)
        for sub_args in (("start", "g"), ("resume",)):  # a bad value is a parser error on both commands
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
                cli.main(["job", "--workspace", str(self.ws), *sub_args, "--planner", "nope", "--model", "stub"])
            self.assertIn("--planner", err.getvalue())


# ---- the worker ----------------------------------------------------------------------------------------------------------
class SchemaTests(unittest.TestCase):
    def test_job_tools_follow_the_house_rules(self):
        tools = {t["name"]: t for t in TOOLS}
        for name in ("start_job", "job_status"):
            schema = tools[name]["inputSchema"]
            self.assertIs(schema["additionalProperties"], False)
            self.assertEqual(schema["type"], "object")
        self.assertEqual(tools["start_job"]["inputSchema"]["required"], ["goal"])
        self.assertEqual(set(tools["start_job"]["inputSchema"]["properties"]), {"goal", "project", "model", "planner"})
        self.assertEqual(tools["start_job"]["inputSchema"]["properties"]["planner"]["enum"], ["local", "signin", "api"])
        self.assertEqual(tools["job_status"]["inputSchema"]["required"], [])
        self.assertEqual(set(tools["job_status"]["inputSchema"]["properties"]), {"job_id", "project"})
        self.assertTrue(tools["job_status"]["annotations"]["readOnlyHint"])
        self.assertIn("OWN saved safety settings", tools["start_job"]["description"])

    def test_the_server_refuses_unknown_job_arguments(self):
        from trigami.mcpserver.server import McpServer
        server = McpServer(Path(tempfile.gettempdir()), caller="x", models_arg=None, out=io.BytesIO())
        for bad in ({"goal": "g", "workspace": "C:\\"}, {"goal": "g", "braveheart": True}):
            with self.assertRaises(WorkerError) as cm:
                server._run_tool("start_job", bad, threading.Event())
            self.assertEqual(cm.exception.code, "bad_input")


@needs_git
class WorkerJobTests(unittest.TestCase):
    def setUp(self):
        self.env = Env(self)
        # The owner's project policy: no OS sandbox (icacls is slow here) and file writes allowed without a prompt,
        # since nobody is at a prompt in the worker.
        save_settings(project_policy_path(self.env.project, self.env.home), Settings(sandbox="off", auto_allow=("write_file",)))
        self.eng = WorkerEngine(self.env.home, caller="claude-code", client="t", models_arg=str(self.env.models), trust_env=False)
        self.addCleanup(self.eng.shutdown)

    def wait(self, job_id, timeout=90):
        jr = self.eng._jobruns[job_id]
        self.assertTrue(jr.done.wait(timeout), self.eng.job_status(job_id))
        return self.eng.job_status(job_id)

    def test_start_job_returns_at_once_and_job_status_reports_the_table(self):
        self.env.stub.queue(OPENAI_PATH, *TWO_FILES)
        out = self.eng.start_job("make a.py", "demo")
        self.assertEqual(set(out), {"job_id", "state", "project", "model", "note"})
        st = self.wait(out["job_id"])
        self.assertEqual(st["state"], "done", st)
        self.assertFalse(st["live"])
        self.assertEqual([(m["title"], m["state"], m["tries"]) for m in st["milestones"]],
                         [("First file", "passed", 0), ("Second file", "passed", 0)])
        self.assertTrue(all(m["commit"] for m in st["milestones"]))
        self.assertEqual(st["spent"]["steps"]["cap"], 1200)  # build 79: two passed milestones raised the limit
        self.assertIn("raised from 1000 to 1200 steps", st["growth_note"])
        self.assertGreater(st["spent"]["steps"]["used"], 0)
        self.assertEqual(st["spent"]["planner_dollars"]["used"], 0.0)
        self.assertIn("Milestone 2", st["last_digest"])
        self.assertTrue((self.env.project / "a.py").exists())
        # the same answer from the job file, by project, in a fresh engine (a restart)
        fresh = WorkerEngine(self.env.home, caller="claude-code", models_arg=str(self.env.models), trust_env=False)
        again = fresh.job_status(None, "demo")
        self.assertEqual((again["state"], again["job_id"]), ("done", out["job_id"]))
        self.assertEqual(fresh.job_status(out["job_id"], "demo")["state"], "done")
        with self.assertRaises(WorkerError) as cm:
            fresh.job_status("nope", "demo")
        self.assertEqual(cm.exception.code, "unknown_job")
        # the run lock is free again and the audit log names the job
        probe = RunLock(self.env.home)
        self.assertTrue(probe.acquire("t"))
        probe.release()
        rows = self.env.audit()
        self.assertTrue(any(r.get("job_id") == out["job_id"] for r in rows))

    def test_a_cloud_planner_is_not_used_without_allow_cloud_models(self):
        reg = self.env.models
        reg.write_text(reg.read_text(encoding="utf-8") + '[models.claude-api]\nprotocol = "anthropic"\nbase_url = "https://api.anthropic.com"\n'
                       'model = "claude-sonnet-5-5"\napi_key_env = "TRIGAMI_TEST_KEY"\nhosted = true\nprobe = false\n', encoding="utf-8")
        self.env.stub.queue(OPENAI_PATH, *TWO_FILES)
        with mock.patch.dict(os.environ, {"TRIGAMI_TEST_KEY": "k"}):
            out = self.eng.start_job("make a.py", "demo", None, "api")  # asked for, but the owner has not allowed cloud models
            st = self.wait(out["job_id"])
        self.assertEqual(st["planner"]["local"], True)
        self.assertEqual(st["planner"]["kind"], "local")
        self.assertTrue(any("not allowed" in n for n in st["notes"]), st["notes"])

    def test_the_planner_argument_is_validated_and_the_default_plans_locally(self):
        for bad in ("cloud", "", 5, ["api"], {"a": 1}):
            with self.assertRaises(WorkerError) as cm:
                self.eng.start_job("g", "demo", None, bad)
            self.assertEqual(cm.exception.code, "bad_input")
            self.assertIn("planner must be", cm.exception.message)
        self.env.stub.queue(OPENAI_PATH, *TWO_FILES)
        out = self.eng.start_job("make a.py and b.py", "demo")
        st = self.wait(out["job_id"])
        self.assertEqual((st["state"], st["planner"]["kind"]), ("done", "local"), st)
        self.assertTrue(any("this job's own model" in n for n in st["notes"]), st["notes"])

    def test_a_planner_that_keeps_returning_junk_fails_the_job(self):
        self.env.stub.queue(OPENAI_PATH, *UNPLANNABLE)
        out = self.eng.start_job("make a.py", "demo")
        st = self.wait(out["job_id"])
        self.assertEqual(st["state"], "failed", st)
        self.assertIn("did not produce a milestone list after three tries", st["reason"])
        self.assertEqual(st["milestones"], [])

    def test_bad_input_and_busy(self):
        for goal in (None, "", "  ", 5, "x" * 20_001):
            with self.assertRaises(WorkerError) as cm:
                self.eng.start_job(goal)
            self.assertEqual(cm.exception.code, "bad_input")
        with self.assertRaises(WorkerError) as cm:
            self.eng.start_job("g", "no such project")
        self.assertEqual(cm.exception.code, "unknown_project")
        with self.assertRaises(WorkerError) as cm:
            self.eng.job_status(5)
        self.assertEqual(cm.exception.code, "bad_input")
        with mock.patch("trigami.job.gitops.find_git", return_value=None):
            with self.assertRaises(WorkerError) as cm:
                self.eng.start_job("g", "demo")
        self.assertEqual(cm.exception.code, "no_git")

    def test_cancel_task_stops_a_job_and_a_task_cannot_start_meanwhile(self):
        # The first model call is a write that needs approval under the default policy; here it is slow to arrive
        # because the planner reply is delayed, so the job is live when we look.
        self.env.stub.first_byte_delay = 1.5
        self.env.stub.queue(OPENAI_PATH, *TWO_FILES)
        out = self.eng.start_job("make a.py", "demo")
        with self.assertRaises(WorkerError) as cm:
            self.eng.start("a task", "demo")
        self.assertEqual(cm.exception.code, "busy")
        with self.assertRaises(WorkerError) as cm:
            self.eng.start_job("another", "demo")
        self.assertEqual(cm.exception.code, "busy")
        res = self.eng.cancel(out["job_id"])
        self.assertTrue(res["cancel_requested"])
        self.env.stub.first_byte_delay = 0.0
        st = self.wait(out["job_id"])
        self.assertEqual(st["state"], "stopped", st)  # canceled while the planner call was still out: no run ever started
        self.assertEqual(st["milestones"][0]["state"], "pending")


if __name__ == "__main__":
    unittest.main()
