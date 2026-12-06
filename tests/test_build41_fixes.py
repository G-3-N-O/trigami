"""Build 41 product fixes: a named project that cannot be used is an error, Stop waits for the run to end, a new run
waits for a canceled one, and `localhost` given to a remote tool means this computer."""

import threading
import time
import unittest
from types import SimpleNamespace

from trigami.ui import api
from trigami.ui.api import ApiError
from trigami.ui.runner import Runner


class FakeProjects:
    def __init__(self, rows, active):
        self.rows, self._active = rows, active

    def get(self, pid):
        return next((p for p in self.rows if p["id"] == pid), None)

    def all(self):
        return list(self.rows)

    def active_id(self):
        return self._active


class FakeApp:
    def __init__(self, runner=None):
        self.run_id = None
        self.projects = FakeProjects([{"id": "p1", "name": "Alpha"}, {"id": "p2", "name": "Beta"},
                                      {"id": "p3", "name": "beta"}], "p1")
        self.activated = []
        self.runner = runner or SimpleNamespace(
            answer_checkin=lambda t: False, wait_if_stopping=lambda: None, stopping=False, STOPPING_WORDS="x",
            start=lambda *a, **k: "run1")
        self.chats = SimpleNamespace(context=lambda: "", begin=lambda t: None, restore=lambda p: None)

    def activate(self, pid):
        self.activated.append(pid)


class NamedProjectTests(unittest.TestCase):
    def run_with(self, app, **body):
        return api.post_run(app, SimpleNamespace(body={"task": "do it", **body}))

    def test_unknown_project_is_404_and_nothing_starts(self):
        app = FakeApp()
        started = []
        app.runner.start = lambda *a, **k: started.append(1) or "run1"
        with self.assertRaises(ApiError) as cm:
            self.run_with(app, project="Nope")
        self.assertEqual(cm.exception.status, 404)
        self.assertFalse(started)
        self.assertFalse(app.activated)

    def test_blank_or_wrong_type_is_400(self):
        for bad in ("  ", 5, ["Alpha"]):
            with self.assertRaises(ApiError) as cm:
                self.run_with(FakeApp(), project=bad)
            self.assertEqual(cm.exception.status, 400)

    def test_same_name_twice_is_400(self):
        with self.assertRaises(ApiError) as cm:
            self.run_with(FakeApp(), project="BETA")
        self.assertEqual(cm.exception.status, 400)

    def test_name_or_id_switches_the_project_and_runs(self):
        app = FakeApp()
        self.assertEqual(self.run_with(app, project="alpha"), (200, {"run": "run1"}))
        self.assertEqual(app.activated, [])  # already the active one
        self.assertEqual(self.run_with(app, project="p2")[0], 200)
        self.assertEqual(app.activated, ["p2"])

    def test_nothing_named_keeps_the_active_project(self):
        app = FakeApp()
        self.assertEqual(self.run_with(app)[0], 200)
        self.assertEqual(app.activated, [])

    def test_mcp_worker_already_refuses_an_unknown_project(self):
        from trigami.mcpserver.engine import WorkerError
        from trigami.mcpserver.engine import WorkerEngine
        eng = WorkerEngine.__new__(WorkerEngine)
        eng._projects = lambda settings: [{"id": "p1", "name": "Alpha", "path": "."}]
        with self.assertRaises(WorkerError) as cm:
            eng._resolve_project(SimpleNamespace(default_project=""), "Gamma")
        self.assertEqual(cm.exception.code, "unknown_project")


def bare_runner(app):
    r = Runner.__new__(Runner)
    r.app = app
    r._cancel_requested = threading.Event()
    r._thread = None
    return r


class CancelWaitTests(unittest.TestCase):
    def test_wait_idle_returns_when_the_run_ends(self):
        app = SimpleNamespace(run_id="r1")
        r = bare_runner(app)
        threading.Timer(0.2, lambda: setattr(app, "run_id", None)).start()
        t0 = time.monotonic()
        self.assertTrue(r.wait_idle(5))
        self.assertLess(time.monotonic() - t0, 3)

    def test_wait_idle_gives_up_at_the_limit(self):
        r = bare_runner(SimpleNamespace(run_id="r1"))
        self.assertFalse(r.wait_idle(0.1))

    def test_cancel_route_waits_for_idle(self):
        app = SimpleNamespace(runner=SimpleNamespace(cancel=lambda: True, wait_idle=lambda t: t == 15.0, CANCEL_WAIT_S=15.0))
        self.assertEqual(api.post_cancel(app, None), (200, {"ok": True, "idle": True}))

    def test_stopping_means_canceled_and_still_active(self):
        app = SimpleNamespace(run_id="r1")
        r = bare_runner(app)
        self.assertFalse(r.stopping)
        r._cancel_requested.set()
        self.assertTrue(r.stopping)
        app.run_id = None
        self.assertFalse(r.stopping)

    def test_new_run_waits_for_a_stopping_one_then_goes(self):
        app = FakeApp()
        app.run_id = "old"
        r = bare_runner(app)
        r._cancel_requested.set()
        r.START_RETRY_S = 2.0
        r.answer_checkin = lambda t: False
        r.start = lambda *a, **k: "run2"
        app.runner = r
        threading.Timer(0.2, lambda: setattr(app, "run_id", None)).start()
        self.assertEqual(api.post_run(app, SimpleNamespace(body={"task": "go"})), (200, {"run": "run2"}))

    def test_new_run_gets_409_with_the_stopping_words_when_it_never_ends(self):
        app = FakeApp()
        app.run_id = "old"
        r = bare_runner(app)
        r._cancel_requested.set()
        r.START_RETRY_S = 0.1
        r.answer_checkin = lambda t: False
        app.runner = r
        with self.assertRaises(ApiError) as cm:
            api.post_run(app, SimpleNamespace(body={"task": "go"}))
        self.assertEqual(cm.exception.status, 409)
        self.assertEqual(cm.exception.message, "A run is still stopping, try again in a few seconds.")

    def test_a_plain_active_run_still_says_already_active(self):
        app = FakeApp()
        app.run_id = "old"
        r = bare_runner(app)
        r.answer_checkin = lambda t: False
        app.runner = r
        with self.assertRaises(ApiError) as cm:
            api.post_run(app, SimpleNamespace(body={"task": "go"}))
        self.assertEqual(cm.exception.message, "a run is already active")


class LocalHostMappingTests(unittest.TestCase):
    """host: localhost given to a remote_* tool runs the ordinary local tool, with its policy and approval."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        from trigami.executor import Executor
        from trigami.policy import Policy
        from trigami.tools import Toolbox
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        (self.root / "a.txt").write_text("hello from a")
        self.asked = []
        self.answer = True

        def confirm(tool, args, reason):
            self.asked.append((tool, dict(args)))
            return self.answer
        self.ex = Executor(Policy(self.root), Toolbox(self.root, trust_env=False), confirm)
        from trigami.tools import ToolSpec  # the remote tools are exposed while a network machine is on
        for n in ("remote_run", "remote_read_file", "remote_write_file", "remote_list_dir"):
            self.ex.toolbox.specs.setdefault(n, ToolSpec(n, "remote", {"type": "object", "properties": {}, "required": []}, lambda a: "x"))

    def test_read_file_maps_to_the_local_tool_and_says_so(self):
        for host in ("localhost", "LOCALHOST", "127.0.0.1", "::1", "this machine", "Local"):
            res = self.ex.run("remote_read_file", {"host": host, "path": "a.txt"})
            self.assertEqual(res.status, "ok", host)
            self.assertIn("hello from a", res.text)
            self.assertIn("this computer", res.text)

    def test_write_file_runs_as_the_local_write(self):
        res = self.ex.run("remote_write_file", {"host": "localhost", "path": "n.txt", "content": "hi"})
        self.assertEqual(res.status, "ok")
        self.assertIn("this computer", res.text)
        self.assertEqual((self.root / "n.txt").read_text(), "hi")

    def test_local_path_rules_still_apply(self):
        res = self.ex.run("remote_read_file", {"host": "localhost", "path": "../outside.txt"})
        self.assertNotIn("hello", res.text)
        self.assertNotEqual(res.status, "invalid")

    def test_declined_approval_is_not_bypassed(self):
        self.answer = False
        res = self.ex.run("remote_run", {"host": "localhost", "command": "Remove-Item -Recurse -Force a.txt"})
        self.assertTrue((self.root / "a.txt").exists())
        self.assertIn("this computer", res.text)
        self.assertTrue(self.asked or res.status == "denied")  # it asked, or the local deny rules refused it

    def test_run_maps_to_shell_with_its_checks(self):
        res = self.ex.run("remote_run", {"host": "localhost", "command": "echo mapped", "timeout_s": 5})
        self.assertIn("this computer", res.text)
        self.assertNotEqual(res.status, "invalid")

    def test_list_dir_gives_the_use_normal_tools_message(self):
        res = self.ex.run("remote_list_dir", {"host": "localhost", "path": "/"})
        self.assertEqual(res.text, "That is this computer; use the normal tools (shell, read_file, write_file).")

    def test_a_real_machine_with_such_a_name_is_not_mapped_and_other_hosts_are_untouched(self):
        from trigami.remote.gate import local_equivalent
        self.assertIsNone(local_equivalent("remote_run", {"host": "local", "command": "x"}, {"local": object()}))
        self.assertIsNone(local_equivalent("remote_run", {"host": "buildbox", "command": "x"}))
        self.assertIsNone(local_equivalent("shell", {"host": "localhost", "command": "x"}))
        self.assertIsNone(local_equivalent("remote_run", {"host": "localhost"}))  # malformed: the normal error path
        res = self.ex.run("remote_run", {"host": "buildbox", "command": "x"})
        self.assertEqual(res.status, "invalid")  # not exposed and not local: unknown tool, as before


if __name__ == "__main__":
    unittest.main()
