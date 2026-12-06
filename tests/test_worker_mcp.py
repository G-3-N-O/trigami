"""Trigami as a worker (ARCHITECTURE 1.27): the stdio MCP server, its switches and its guards.

A stub model server on 127.0.0.1 with a random port stands in for the model. Nothing here talks to
a real model or cloud API. The round-trip tests start the real `trigami serve-mcp` process.
"""

import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from trigami import nested
from trigami.mcpserver import settings as wsettings
from trigami.mcpserver.engine import WorkerEngine, WorkerError, diff_snapshots, snapshot
from trigami.mcpserver.server import TOOLS, McpServer
from trigami.mcpserver.setup_text import snippets
from trigami.runlock import RunLock
from trigami.ui.projects import ProjectStore

from .stub_server import OPENAI_PATH, StubServer, oa_calls, oa_text

REPO = Path(__file__).resolve().parent.parent


class Env:
    """A temp config home, one project, a models file pointing at the stub, the worker switched on."""

    def __init__(self, test: unittest.TestCase, *, enabled: bool = True, extra_models: str = "") -> None:
        self.stub = StubServer().start()
        test.addCleanup(self.stub.stop)
        self.tmp = Path(tempfile.mkdtemp(prefix="trigami-worker-"))
        test.addCleanup(self._cleanup)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.project = self.tmp / "proj"
        self.project.mkdir()
        (self.project / "a.txt").write_text("hello a", encoding="utf-8")
        self.cwd = self.tmp / "callers-cwd"
        self.cwd.mkdir()
        self.models = self.home / "models.toml"
        self.models.write_text(
            f'[models.local]\nbase_url = "{self.stub.url}/v1"\nprotocol = "openai"\ntool_mode = "native"\nmodel = "m"\n'
            f'probe = false\n{extra_models}', encoding="utf-8")
        self.proj = ProjectStore(self.home).add("demo", str(self.project), "a test project", active=True)
        if enabled:
            wsettings.update(self.home, {"enabled": True})

    def _cleanup(self) -> None:
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def environ(self, **extra) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in (nested.NESTED_ENV, "TRIGAMI_MODELS", "TRIGAMI_HOME")}
        env.update({"TRIGAMI_HOME": str(self.home), "PYTHONPATH": str(REPO), "PYTHONIOENCODING": "utf-8"})
        env.update(extra)
        return env

    def audit(self) -> list[dict]:
        path = self.home / "audit.jsonl"
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []


class Proc:
    """A running `trigami serve-mcp` process spoken to the way a client does."""

    def __init__(self, test: unittest.TestCase, env: Env, *, caller: str = "claude-code", models: bool = True,
                 environ: dict | None = None) -> None:
        argv = [sys.executable, "-m", "trigami", "serve-mcp", "--caller", caller]
        if models:
            argv += ["--models", str(env.models)]
        self.p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  cwd=str(env.cwd), env=environ or env.environ())
        test.addCleanup(self.close)
        self.q: queue.Queue = queue.Queue()
        self.stderr = b""
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()
        self.n = 0

    def _read(self):
        for line in self.p.stdout:
            self.q.put(json.loads(line))

    def _read_err(self):
        self.stderr = self.p.stderr.read()

    def send(self, method, params=None, *, notify=False):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if not notify:
            self.n += 1
            msg["id"] = self.n
        self.p.stdin.write((json.dumps(msg) + "\n").encode())
        self.p.stdin.flush()
        return None if notify else self.n

    def recv(self, timeout=60):
        return self.q.get(timeout=timeout)

    def request(self, method, params=None):
        rid = self.send(method, params)
        while True:
            msg = self.recv()
            if msg.get("id") == rid:
                return msg

    def handshake(self):
        r = self.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                         "clientInfo": {"name": "test-client", "version": "1"}})
        self.send("notifications/initialized", notify=True)
        return r

    def call(self, name, args=None):
        r = self.request("tools/call", {"name": name, "arguments": args or {}})
        res = r["result"]
        return json.loads(res["content"][0]["text"]), res["isError"]

    def close(self):
        try:
            self.p.stdin.close()
        except OSError:
            pass
        try:
            self.p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.p.kill()
        for s in (self.p.stdout, self.p.stderr):
            try:
                s.close()
            except OSError:
                pass


class RoundTripTests(unittest.TestCase):
    def test_initialize_and_list_tools_without_any_safety_argument(self):
        env = Env(self)
        proc = Proc(self, env)
        init = proc.handshake()["result"]
        self.assertEqual(init["serverInfo"]["name"], "trigami")
        self.assertIn("tools", init["capabilities"])
        tools = proc.request("tools/list")["result"]["tools"]
        self.assertEqual({t["name"] for t in tools},
                         {"run_task", "start_task", "task_status", "cancel_task", "list_projects", "list_models", "start_job", "job_status"})
        forbidden = ("sandbox", "braveheart", "shell", "web", "folder", "path", "root", "policy", "profile", "auto", "allow", "workspace")
        for t in tools:
            self.assertIs(t["inputSchema"]["additionalProperties"], False)
            for prop in t["inputSchema"]["properties"]:
                self.assertFalse(any(w in prop for w in forbidden), prop)
        for t in tools:
            if t["name"] in ("run_task", "start_task"):
                self.assertIn("OWN saved safety settings", t["description"])

    def test_off_by_default(self):
        env = Env(self, enabled=False)
        proc = Proc(self, env)
        proc.handshake()
        out, is_error = proc.call("run_task", {"task": "hi"})
        self.assertTrue(is_error)
        self.assertEqual(out["error"], "off")
        self.assertEqual(env.stub.requests, [])  # the model was never asked

    def test_caller_that_is_not_allowed_is_refused(self):
        env = Env(self)
        proc = Proc(self, env, caller="somebody-else")
        proc.handshake()
        out, is_error = proc.call("list_projects")
        self.assertTrue(is_error)
        self.assertEqual(out["error"], "caller_not_allowed")

    def test_run_task_returns_the_answer_and_audits_the_caller(self):
        env = Env(self)
        env.stub.queue(OPENAI_PATH, oa_text("the summary"))
        proc = Proc(self, env)
        proc.handshake()
        out, is_error = proc.call("run_task", {"task": "summarize a.txt", "project": "demo"})
        self.assertFalse(is_error, out)
        self.assertEqual(out["state"], "done")
        self.assertEqual(out["outcome"], "completed")
        self.assertEqual(out["final_answer"], "the summary")
        self.assertEqual(out["files_changed"], {})
        self.assertEqual(out["approvals_refused"], {"count": 0})
        self.assertNotIn("result", out)
        full, _ = proc.call("task_status", {"task_id": out["task_id"], "detail": True})
        res = full["result"]
        self.assertEqual(res["outcome"], "completed")
        self.assertEqual(res["project"], "demo")
        self.assertEqual(res["files_changed"], {"added": [], "modified": [], "deleted": []})
        rows = [r for r in env.audit() if r.get("via") == "mcp"]
        self.assertTrue(rows)
        self.assertTrue(all(r["caller"] == "claude-code" for r in rows))
        self.assertIn("worker_task", {r["tool"] for r in rows})
        self.assertEqual({r["client"] for r in rows}, {"test-client"})

    def test_tool_call_that_needs_approval_is_refused_and_reported(self):
        env = Env(self)
        env.stub.queue(OPENAI_PATH, oa_calls(("c1", "write_file", {"path": ".hid/a.txt", "content": "changed"})),
                       oa_text("I wrote it"))
        proc = Proc(self, env)
        proc.handshake()
        out, is_error = proc.call("run_task", {"task": "overwrite a.txt"})
        self.assertFalse(is_error, out)
        self.assertEqual(out["outcome"], "needs_approval")
        self.assertEqual(out["approvals_refused"]["count"], 1)
        self.assertTrue(out["approvals_refused"]["lines"][0].startswith("write_file: "))
        self.assertNotIn("changed", " ".join(out["approvals_refused"]["lines"]))  # no arguments in the digest
        self.assertEqual((env.project / "a.txt").read_text(), "hello a")  # nothing was written
        self.assertEqual(out["files_changed"], {})
        full, _ = proc.call("task_status", {"task_id": out["task_id"], "detail": True})
        self.assertEqual(full["result"]["approvals_needed"][0]["tool"], "write_file")
        self.assertIn("arguments", full["result"]["approvals_needed"][0])

    def test_unknown_argument_and_raw_folder_are_refused(self):
        env = Env(self)
        proc = Proc(self, env)
        proc.handshake()
        out, is_error = proc.call("run_task", {"task": "x", "sandbox": "off"})
        self.assertTrue(is_error)
        self.assertEqual(out["error"], "bad_input")
        out, is_error = proc.call("run_task", {"task": "x", "braveheart": True})
        self.assertEqual(out["error"], "bad_input")
        out, is_error = proc.call("run_task", {"task": "x", "project": str(env.tmp)})
        self.assertTrue(is_error)
        self.assertEqual(out["error"], "unknown_project")
        self.assertEqual(env.stub.requests, [])

    def test_busy_when_another_program_holds_the_run_lock(self):
        env = Env(self)
        lock = RunLock(env.home)
        self.assertTrue(lock.acquire("the Trigami app window"))
        self.addCleanup(lock.release)
        proc = Proc(self, env)
        proc.handshake()
        out, is_error = proc.call("run_task", {"task": "x"})
        self.assertTrue(is_error)
        self.assertEqual(out["error"], "busy")
        self.assertIn("app window", out["message"])
        self.assertGreater(out["retry_after_seconds"], 0)
        lock.release()
        env.stub.queue(OPENAI_PATH, oa_text("fine now"))
        out, is_error = proc.call("run_task", {"task": "x"})
        self.assertFalse(is_error, out)

    def test_start_task_and_status_and_run_lock_is_released(self):
        env = Env(self)
        env.stub.queue(OPENAI_PATH, oa_text("done later"))
        proc = Proc(self, env)
        proc.handshake()
        out, is_error = proc.call("start_task", {"task": "x"})
        self.assertFalse(is_error, out)
        tid = out["task_id"]
        out, _ = proc.call("task_status", {"task_id": tid, "wait_seconds": 30})
        self.assertEqual(out["state"], "done")
        self.assertEqual(out["task_id"], tid)
        probe = RunLock(env.home)
        self.assertTrue(probe.acquire("probe"))
        probe.release()
        out, is_error = proc.call("task_status", {"task_id": "nope"})
        self.assertEqual(out["error"], "unknown_task")

    def test_a_blocked_run_task_leaves_other_calls_responsive_and_returns_one_digest(self):
        env = Env(self)
        env.stub.first_byte_delay = 3.0  # the model answers after 3 s
        env.stub.queue(OPENAI_PATH, oa_text("finished after a wait"))
        proc = Proc(self, env)
        proc.handshake()
        t0 = time.time()
        run_id = proc.send("tools/call", {"name": "run_task", "arguments": {"task": "x", "wait_seconds": 120}})
        seen = {}
        ping_id = proc.send("ping")
        models_id = proc.send("tools/call", {"name": "list_models", "arguments": {}})
        while run_id not in seen:
            msg = proc.recv()
            seen[msg["id"]] = (msg, time.time() - t0)
        self.assertLess(seen[ping_id][1], 2.5)
        self.assertLess(seen[models_id][1], 2.5)
        self.assertGreater(seen[run_id][1], 2.5)  # it really waited for the task instead of handing back an id
        out = json.loads(seen[run_id][0]["result"]["content"][0]["text"])
        self.assertEqual(out["state"], "done")
        self.assertEqual(out["final_answer"], "finished after a wait")

    def test_cancel_task_works_while_task_status_is_blocked(self):
        env = Env(self)
        env.stub.first_byte_delay = 4.0
        env.stub.queue(OPENAI_PATH, oa_text("too late"))
        proc = Proc(self, env)
        proc.handshake()
        out, _ = proc.call("start_task", {"task": "x"})
        tid = out["task_id"]
        waiting = proc.send("tools/call", {"name": "task_status", "arguments": {"task_id": tid, "wait_seconds": 120}})
        out, is_error = proc.call("cancel_task", {"task_id": tid})
        self.assertFalse(is_error, out)
        self.assertTrue(out["cancel_requested"])
        while True:
            msg = proc.recv(timeout=60)
            if msg.get("id") == waiting:
                break
        done = json.loads(msg["result"]["content"][0]["text"])
        self.assertEqual(done["outcome"], "canceled")

    def test_wait_is_capped_at_the_owners_task_limit(self):
        env = Env(self)
        out = open(os.devnull, "wb")
        self.addCleanup(out.close)
        server = McpServer(env.home, caller="claude-code", models_arg=str(env.models), out=out, inherited_depth=0)
        self.assertEqual(server.wait_ceiling(), 30 * 60 + 30)  # the default of 30 minutes, plus slack
        wsettings.update(env.home, {"max_minutes": 90})
        self.assertEqual(server.wait_ceiling(), 90 * 60 + 30)
        wsettings.update(env.home, {"max_minutes": 240})
        self.assertEqual(server.wait_ceiling(), 240 * 60)

    def test_digest_reads_a_test_summary_and_cuts_a_long_answer(self):
        env = Env(self)
        long = "x" * 2000
        env.stub.queue(OPENAI_PATH, oa_calls(("c1", "write_file", {"path": "a.txt", "content": "z"})),
                       oa_text(long + "\n" + "Ran 28 tests in 0.5s" + "\n\n" + "OK"))
        proc = Proc(self, env)
        proc.handshake()
        out, _ = proc.call("run_task", {"task": "x"})
        # build 33: a test line the model only wrote in its answer is not evidence; no shell step ran, so no line
        self.assertNotIn("tests", out)
        self.assertLess(len(out["final_answer"]), 700)
        self.assertIn("more characters", out["final_answer"])
        self.assertIn("detail: true", out["note"])
        self.assertLess(len(json.dumps(out)), 2000)
        full, _ = proc.call("task_status", {"task_id": out["task_id"], "detail": True})
        self.assertGreater(len(full["result"]["final_answer"]), 1500)
        bad, is_error = proc.call("task_status", {"task_id": out["task_id"], "detail": "yes"})
        self.assertTrue(is_error)
        self.assertEqual(bad["error"], "bad_input")

    def test_models_file_in_the_callers_folder_is_never_used(self):
        install = Path(__file__).resolve().parent.parent
        if any((install / n).is_file() for n in ("models.toml", "models.json")):
            self.skipTest("this checkout has its own models file, which the server rightly falls back to")
        env = Env(self)
        (env.cwd / "models.toml").write_text('[evil]\nbase_url = "http://127.0.0.1:9/v1"\n', encoding="utf-8")
        (env.home / "models.toml").unlink()  # no other models file is configured
        proc = Proc(self, env, models=False)
        proc.handshake()
        out, is_error = proc.call("list_models")
        self.assertTrue(is_error)
        self.assertEqual(out["error"], "no_models")

    def test_nested_start_is_refused(self):
        env = Env(self)
        proc = Proc(self, env, environ=env.environ(**{nested.NESTED_ENV: "1"}))
        self.assertEqual(proc.p.wait(timeout=30), 3)
        self.assertIn(nested.NESTED_ENV, proc.stderr.decode() or "")

    def test_stdout_carries_only_protocol_messages(self):
        env = Env(self)
        proc = Proc(self, env)
        proc.handshake()
        proc.call("list_models")
        proc.close()  # the reader thread would have failed on any non-JSON line
        self.assertTrue(proc.q.empty())


class HardeningTests(unittest.TestCase):
    def test_bad_ids_and_junk_do_not_end_the_server_and_refusals_are_audited(self):
        env = Env(self)
        proc = Proc(self, env, caller="somebody-else")
        proc.handshake()
        proc.p.stdin.write(b'{"jsonrpc":"2.0","id":{"a":1},"method":"ping"}\n')
        proc.p.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":[1]}}\n')
        proc.p.stdin.write(b"[" * 200000 + b"\n")
        proc.p.stdin.flush()
        out, is_error = proc.call("list_models")  # the server is still alive
        self.assertEqual(out["error"], "caller_not_allowed")
        rows = [r for r in env.audit() if r.get("tool") == "worker_refused"]
        self.assertTrue(rows)
        self.assertEqual(rows[-1]["caller"], "somebody-else")
        self.assertEqual(rows[-1]["verdict"], "deny")

    def test_braveheart_in_the_owners_config_stops_worker_tasks(self):
        env = Env(self)
        (env.home / "config.toml").write_text("braveheart = true\n", encoding="utf-8")
        eng = WorkerEngine(env.home, caller="codex", models_arg=str(env.models))
        with self.assertRaises(WorkerError) as cm:
            eng.start("x")
        self.assertEqual(cm.exception.code, "unsafe_settings")
        self.assertIn("Braveheart", cm.exception.message)
        probe = RunLock(env.home)  # the run lock was given back
        self.assertTrue(probe.acquire("probe"))
        probe.release()

    def test_models_file_rules(self):
        env = Env(self, extra_models='\n[models.keyed]\nbase_url = "http://127.0.0.1:9/v1"\napi_key_env = "SOME_KEY"\n')
        eng = WorkerEngine(env.home, caller="codex", models_arg="relative/models.toml")
        with self.assertRaises(WorkerError) as cm:
            eng.list_models()
        self.assertEqual(cm.exception.code, "no_models")  # a relative path is never read against the caller's folder
        eng = WorkerEngine(env.home, caller="codex", models_arg=str(env.models))
        self.assertEqual([m["name"] for m in eng.list_models()["models"]], ["local"])  # a model with a key is not local
        other = env.tmp / "other-models.toml"
        other.write_text(env.models.read_text().replace("[models.local]", "[models.owner]"), encoding="utf-8")
        wsettings.update(env.home, {"models_path": str(other)})
        self.assertEqual([m["name"] for m in eng.list_models()["models"]], ["owner"])  # the owner's setting wins

    def test_mcp_children_get_the_loop_guard(self):
        from trigami.mcp.store import build_env
        with mock.patch.dict(os.environ, {nested.NESTED_ENV: "1", "SECRET_THING": "x"}):
            env = build_env(mock.Mock(env_names=()), "s", None, [])
        self.assertEqual(env.get(nested.NESTED_ENV), "1")
        self.assertNotIn("SECRET_THING", env)

    def test_worker_cli_needs_a_terminal_to_enable(self):
        from trigami.mcpserver.cli import worker_main
        env = Env(self, enabled=False)
        with mock.patch.dict(os.environ, {"TRIGAMI_HOME": str(env.home)}), mock.patch("sys.stdin", None):
            self.assertEqual(worker_main(["enable"]), 2)
        self.assertFalse(wsettings.load(env.home).enabled)


class TestSummaryTests(unittest.TestCase):
    def test_unittest_and_pytest_lines(self):
        from trigami.mcpserver.engine import find_test_summary as f
        self.assertEqual(f("....\n" + "-" * 70 + "\nRan 28 tests in 0.5s\n\nOK"), "Ran 28 tests: OK")
        self.assertEqual(f("Ran 1 test in 0.001s\n\nFAILED (failures=1)"), "Ran 1 tests: FAILED (failures=1)")
        self.assertEqual(f("== 1 failed, 4 passed in 0.30s =="), "1 failed, 4 passed")
        self.assertEqual(f("Ran 2 tests in 0.1s\n\nOK\nlater\nRan 5 tests in 0.2s\n\nOK"), "Ran 5 tests: OK")
        self.assertEqual(f("all done, tests pass"), "")


class EngineTests(unittest.TestCase):
    def engine(self, env, **kw):
        return WorkerEngine(env.home, caller="claude-code", client="t", models_arg=str(env.models), **kw)

    def test_cloud_models_are_hidden_unless_allowed(self):
        env = Env(self, extra_models='\n[models.cloud]\nbase_url = "https://api.example.com/v1"\nprotocol = "openai"\nhosted = true\n')
        eng = self.engine(env)
        self.assertEqual([m["name"] for m in eng.list_models()["models"]], ["local"])
        with self.assertRaises(WorkerError) as cm:
            eng.start("x", model="cloud")
        self.assertEqual(cm.exception.code, "unknown_model")
        wsettings.update(env.home, {"allow_cloud_models": True})
        self.assertEqual({m["name"] for m in eng.list_models()["models"]}, {"local", "cloud"})

    def test_step_cap_is_enforced(self):
        env = Env(self)
        wsettings.update(env.home, {"max_steps_cap": 2})
        env.stub.queue(OPENAI_PATH, oa_text("ok"))
        job = self.engine(env).start("x", max_steps=500)
        self.assertEqual(job.max_steps, 2)
        job.done.wait(30)

    def test_nested_engine_refuses(self):
        env = Env(self)
        with self.assertRaises(WorkerError) as cm:
            self.engine(env, inherited_depth=1).start("x")
        self.assertEqual(cm.exception.code, "nested")

    def test_stop_mode_cancels_at_the_first_refused_step(self):
        env = Env(self)
        wsettings.update(env.home, {"approval": "stop"})
        env.stub.queue(OPENAI_PATH, oa_calls(("c1", "write_file", {"path": ".hid/a.txt", "content": "z"})), oa_text("never asked"))
        job = self.engine(env).start("overwrite")
        self.assertTrue(job.done.wait(30))
        self.assertEqual(job.result["outcome"], "canceled")
        self.assertEqual(len(env.stub.requests), 1)

    def test_changed_files_are_found_by_comparing_the_folder(self):
        env = Env(self)
        before, _ = snapshot(env.project)
        (env.project / "b.txt").write_text("new")
        time.sleep(0.01)
        (env.project / "a.txt").write_text("hello a, longer")
        d = diff_snapshots(before, snapshot(env.project)[0])
        self.assertEqual(d, {"added": ["b.txt"], "modified": ["a.txt"], "deleted": []})

    def test_project_limit_in_settings(self):
        env = Env(self)
        other = env.tmp / "other"
        other.mkdir()
        ProjectStore(env.home).add("other", str(other))
        wsettings.update(env.home, {"projects": [env.proj["id"]]})
        names = [p["name"] for p in self.engine(env).list_projects()["projects"]]
        self.assertEqual(names, ["demo"])

    def test_in_process_cancel_of_a_waiting_call(self):
        env = Env(self)
        env.stub.queue(OPENAI_PATH, oa_text("slow"))
        out = open(os.devnull, "wb")
        self.addCleanup(out.close)
        server = McpServer(env.home, caller="claude-code", models_arg=str(env.models), out=out, inherited_depth=0)
        cancel = threading.Event()
        cancel.set()  # the client already gave up
        res = server._run_tool("run_task", {"task": "x"}, cancel)
        self.assertEqual(res["task_id"], server.engine._active.id)
        server.engine.shutdown()


class GuardTests(unittest.TestCase):
    def test_nested_depth_rules(self):
        self.assertEqual(nested.depth({}), 0)
        self.assertEqual(nested.depth({nested.NESTED_ENV: "2"}), 2)
        self.assertTrue(nested.is_nested({nested.NESTED_ENV: "1"}))
        self.assertTrue(nested.is_nested({nested.NESTED_ENV: "garbage"}))  # a mangled value never switches the guard off
        self.assertFalse(nested.is_nested({nested.NESTED_ENV: ""}))
        self.assertEqual(nested.child_env({nested.NESTED_ENV: "1", "A": "b"}), {nested.NESTED_ENV: "2", "A": "b"})
        self.assertEqual(nested.child_env({})[nested.NESTED_ENV], "1")

    def test_the_shell_passes_the_depth_to_its_children(self):
        from trigami.tools import Toolbox
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {nested.NESTED_ENV: "1"}):
            self.assertEqual(Toolbox(Path(d))._shell_env().get(nested.NESTED_ENV), "1")

    def test_run_lock_is_exclusive_and_names_its_owner(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = RunLock(d), RunLock(d)
            self.assertTrue(a.acquire("worker task from codex"))
            self.assertFalse(b.acquire("x"))
            self.assertEqual(b.owner(), "worker task from codex")
            a.release()
            self.assertTrue(b.acquire("x"))
            b.release()

    def test_settings_are_strict(self):
        for bad in ({"enabled": "yes"}, {"callers": ["Bad Name"]}, {"approval": "allow"}, {"sandbox": "off"},
                    {"max_steps_cap": 0}):
            with self.assertRaises(wsettings.WorkerSettingsError, msg=str(bad)):
                wsettings.parse(bad)
        self.assertFalse(wsettings.WorkerSettings().enabled)
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(wsettings.load(Path(d)).enabled)
            Path(d, wsettings.WORKER_FILE).write_text("{not json", encoding="utf-8")
            with self.assertRaises(wsettings.WorkerSettingsError):
                wsettings.load(Path(d))

    def test_setup_snippets_parse(self):
        s = snippets(models=r"C:\Users\Pat Smith\models.toml")
        for key in ("claude-code", "claude-desktop"):
            data = json.loads(s[key]["file_text"])
            entry = data["mcpServers"]["trigami"]
            self.assertIn("serve-mcp", entry["args"])
            self.assertEqual(entry["args"][-2:], ["--caller", key])
        cfg = tomllib.loads(s["codex"]["file_text"])["mcp_servers"]["trigami"]
        self.assertEqual(cfg["args"][-2:], ["--caller", "codex"])
        self.assertEqual(cfg["tool_timeout_sec"], 900)
        self.assertTrue(s["claude-code"]["command_line"].startswith("claude mcp add --transport stdio"))
        self.assertEqual(len(TOOLS), 8)

    def test_every_schema_stays_closed_and_detail_is_a_boolean(self):
        for t in TOOLS:
            self.assertIs(t["inputSchema"]["additionalProperties"], False, t["name"])
        by = {t["name"]: t["inputSchema"]["properties"] for t in TOOLS}
        for name in ("run_task", "task_status"):
            self.assertEqual(by[name]["detail"]["type"], "boolean")
            self.assertGreaterEqual(by[name]["wait_seconds"]["maximum"], 240 * 60)
        self.assertNotIn("detail", by["start_task"])
        desc = {t["name"]: t["description"] for t in TOOLS}
        self.assertIn("Set wait_seconds to the task's expected length", desc["run_task"])
        self.assertIn("one call usually returns the finished result", desc["run_task"])

    def test_setup_text_and_help_page_name_the_client_timeouts(self):
        help_text = (REPO / "trigami" / "ui" / "help" / "worker.md").read_text(encoding="utf-8")
        for needle in ("MCP_TOOL_TIMEOUT", "tool_timeout_sec", "milliseconds"):
            self.assertIn(needle, help_text)
        s = snippets()
        self.assertIn("MCP_TOOL_TIMEOUT", s["claude-code"]["note"])


from .ui_harness import GuiCase  # noqa: E402


class GuiSharesTheRunLockTests(GuiCase):
    def test_gui_run_is_refused_while_a_worker_holds_the_lock(self):
        lock = RunLock(self.home)
        self.assertTrue(lock.acquire("worker task from codex"))
        self.addCleanup(lock.release)
        self.stub.queue(OPENAI_PATH, oa_text("ok"))
        status, _h, body = self.c.post("/api/run", {"task": "hi"})
        self.assertEqual(status, 409)
        self.assertIn("worker task from codex", json.dumps(body))
        lock.release()
        self.run_task("now it works")
        self.finish_run()


if __name__ == "__main__":
    unittest.main()
