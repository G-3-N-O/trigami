"""Build 33, backend side: the model-waking notice, the worker's test line, and job-loop details."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from trigami import agent as agent_mod
from trigami.agent import MODEL_WAIT_MESSAGE, Agent
from trigami.executor import Executor
from trigami.policy import Policy
from trigami.providers.base import AssistantTurn
from trigami.tools import Toolbox


class SlowProvider:
    """Answers after `delay` seconds; with `stream` it first sends a streamed piece."""
    supports_stream = False

    def __init__(self, delay: float, first_delta_after: float | None = None):
        self.delay, self.first = delay, first_delta_after

    def chat(self, messages, tools, **kw):
        if self.first is not None and kw.get("on_delta"):
            time.sleep(self.first)
            kw["on_delta"]("hi")
            time.sleep(max(0.0, self.delay - self.first))
        else:
            time.sleep(self.delay)
        return AssistantTurn(text="done")


class ModelWaitingTests(unittest.TestCase):
    def run_agent(self, provider, **kw):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        events = []
        ex = Executor(Policy(root), Toolbox(root, trust_env=False))
        agent = Agent(provider, ex, tool_mode="native", on_event=lambda k, d: events.append((k, d)), **kw)
        return agent.run("say hi"), events

    def test_one_notice_when_the_call_is_slow(self):
        with mock.patch.object(agent_mod, "MODEL_WAIT_SECONDS", 0.1):
            res, events = self.run_agent(SlowProvider(0.5))
        waits = [d for k, d in events if k == "model_waiting"]
        self.assertEqual(res.status, "done")
        self.assertEqual(len(waits), 1)
        self.assertEqual(waits[0]["message"], MODEL_WAIT_MESSAGE)
        self.assertEqual(waits[0]["type"], "model_waiting")

    def test_no_notice_for_a_model_that_answered_recently(self):
        # a front end that does not stream (the worker, a headless job) waits for whole replies: a slow reply from a
        # model that answered a moment ago is a long answer, not a model waking up
        provider = SlowProvider(0.3)
        provider.entry = mock.Mock(base_url="http://127.0.0.1:1/v1", model="m-recent-test")
        with mock.patch.object(agent_mod, "MODEL_WAIT_SECONDS", 0.1), mock.patch.dict(agent_mod._LAST_ANSWER, clear=True):
            _res, first = self.run_agent(provider)
            _res, second = self.run_agent(provider)
        self.assertEqual(len([k for k, _d in first if k == "model_waiting"]), 1)
        self.assertEqual([k for k, _d in second if k == "model_waiting"], [])

    def test_no_notice_for_a_quick_call(self):
        with mock.patch.object(agent_mod, "MODEL_WAIT_SECONDS", 0.5):
            _res, events = self.run_agent(SlowProvider(0.05))
        self.assertEqual([k for k, _d in events if k == "model_waiting"], [])

    def test_streamed_text_ends_the_wait(self):
        provider = SlowProvider(0.5, first_delta_after=0.02)
        provider.supports_stream = True
        with mock.patch.object(agent_mod, "MODEL_WAIT_SECONDS", 0.2):
            _res, events = self.run_agent(provider, stream=True)
        self.assertEqual([k for k, _d in events if k == "model_waiting"], [])

    def test_the_gui_publishes_it_as_its_own_event(self):
        from trigami.ui.runner import Runner
        published = []

        class Bus:
            def publish(self, name, data):
                published.append((name, data))

        mgr = Runner.__new__(Runner)
        mgr.app = mock.Mock(bus=Bus())
        mgr._on_event("r1", "model_waiting", {"message": MODEL_WAIT_MESSAGE, "step": 3})
        self.assertEqual(published, [("model_waiting", {"run": "r1", "step": 3, "message": MODEL_WAIT_MESSAGE})])


class WorkerReportTests(unittest.TestCase):
    def job(self):
        from trigami.mcpserver.engine import Job
        return Job("t1", "task", {"name": "p", "path": "."}, "m", 10, "caller")

    def engine(self):
        from trigami.mcpserver.engine import WorkerEngine
        eng = WorkerEngine.__new__(WorkerEngine)
        return eng

    def test_the_waiting_note_shows_in_the_status_until_the_model_answers(self):
        job, eng = self.job(), self.engine()
        eng._on_event(job, "model_waiting", {"message": MODEL_WAIT_MESSAGE})
        self.assertEqual(job.status_dict()["waiting_note"], MODEL_WAIT_MESSAGE)
        eng._on_event(job, "model", {"step": 1})
        self.assertNotIn("waiting_note", job.status_dict())

    def test_tests_come_only_from_shell_results_that_ran(self):
        job, eng = self.job(), self.engine()
        # all shell steps were refused: the model still claims a result in its own words
        eng._on_event(job, "tool", {"name": "shell", "status": "declined", "output": "Ran 2 tests: OK", "args": {}})
        eng._on_event(job, "tool", {"name": "read_file", "status": "ok", "output": "Ran 2 tests ... OK", "args": {}})
        self.assertEqual(job.tests, "")

        class Entry:
            name = "m"
        res = eng._result(job, Entry(), "done", "I ran the tests.\n\nRan 2 tests in 0.01s\n\nOK", 3,
                          {"added": [], "modified": [], "deleted": []}, True, Path("."))
        self.assertEqual(res["tests"], "", "the model's own words are not test evidence")
        eng._on_event(job, "tool", {"name": "shell", "status": "ok",
                                    "output": "exit code 0\nRan 2 tests in 0.01s\n\nOK", "args": {}})
        self.assertEqual(job.tests, "Ran 2 tests: OK")


class HardStopTests(unittest.TestCase):
    def test_a_cancel_ends_a_model_call_that_never_answers(self):
        import socket
        import threading
        from trigami.mcpserver import engine as eng_mod
        from trigami.providers import ProviderError, make_provider
        from trigami.registry import ModelEntry

        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        self.addCleanup(srv.close)
        held = []
        threading.Thread(target=lambda: held.append(srv.accept()), daemon=True).start()
        entry = ModelEntry("hang", f"http://127.0.0.1:{srv.getsockname()[1]}/v1", protocol="openai", model="m", timeout=600)
        provider = make_provider(entry, trust_env=False)
        outcome = []

        def call():
            try:
                provider.chat([{"role": "user", "content": "hi"}], None)
                outcome.append("answered")
            except ProviderError as exc:
                outcome.append("provider_error")

        t = threading.Thread(target=call, daemon=True)
        t.start()
        time.sleep(0.3)
        job = eng_mod.Job("t1", "task", {"name": "p", "path": "."}, "m", 10, "caller")
        job.session = mock.Mock(provider=provider)
        with mock.patch.object(eng_mod, "HARD_STOP_S", 0.2):
            job.cancel()
        t.join(10)
        self.assertEqual(outcome, ["provider_error"], "the blocked call failed instead of holding the lock")


class JobGitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name).resolve()

    def git(self, *args):
        import subprocess
        from trigami.job.gitops import find_git
        return subprocess.run([find_git(), *args], cwd=self.ws, capture_output=True, text=True).stdout

    def test_a_project_without_a_gitignore_gets_one_and_no_pyc_is_committed(self):
        from trigami.job.gitops import Git
        (self.ws / "__pycache__").mkdir()
        (self.ws / "__pycache__" / "m.cpython-312.pyc").write_bytes(b"x")
        (self.ws / "m.py").write_text("x = 1\n", encoding="utf-8")
        g = Git(self.ws)
        g.prepare()
        text = (self.ws / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("__pycache__/", text.splitlines())
        self.assertIn("*.pyc", text.splitlines())
        files = self.git("ls-files").split()
        self.assertIn("m.py", files)
        self.assertFalse([f for f in files if f.endswith(".pyc")], files)

    def test_an_existing_gitignore_is_never_changed(self):
        from trigami.job.gitops import Git
        (self.ws / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
        (self.ws / "a.txt").write_text("a", encoding="utf-8")
        Git(self.ws).prepare()
        self.assertEqual((self.ws / ".gitignore").read_text(encoding="utf-8"), "node_modules/\n")

    def test_the_programs_own_gitignore_gets_a_removed_line_back(self):
        from trigami.job.gitops import GITIGNORE_MARK, Git
        (self.ws / ".gitignore").write_text(GITIGNORE_MARK + "\n__pycache__/\n", encoding="utf-8")
        (self.ws / "a.txt").write_text("a", encoding="utf-8")
        Git(self.ws).prepare()
        self.assertEqual((self.ws / ".gitignore").read_text(encoding="utf-8").splitlines()[-1], "*.pyc")


class CheckinRunIdTests(unittest.TestCase):
    def test_the_checkin_event_names_the_run_that_just_finished(self):
        from trigami.ui.runner import Runner
        published = []

        class Bus:
            def publish(self, name, data):
                published.append((name, data))

        class Ev:
            def wait(self, _t):
                return True

            def set(self):
                pass

        mgr = Runner.__new__(Runner)
        mgr.app = mock.Mock(bus=Bus(), run_id=None)
        mgr._job_last_run = "run42"
        mgr._job_note = lambda text: None
        import threading
        mgr._checkin_lock = threading.Lock()
        mgr._checkin = None
        loop = mock.Mock(stopping=False)
        loop.packet.milestones = [{"title": "one"}]
        with mock.patch("trigami.ui.runner.threading.Event", return_value=Ev()):
            mgr._job_checkin(loop, 0, "digest", "", 1)
        agent_events = [d for n, d in published if n == "agent"]
        self.assertEqual(agent_events[0]["run"], "run42")


if __name__ == "__main__":
    unittest.main()


class ToolFoldersOnPathTests(unittest.TestCase):
    """Build 33: a bare `python` in a command (the job's own acceptance checks use one) must find the Python
    the tool-folder discovery found, not the Microsoft Store stub in WindowsApps."""

    def box(self, folders):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tb = Toolbox(Path(tmp.name).resolve(), trust_env=False)
        tb.path_folders = lambda: [Path(f) for f in folders]
        return tb

    def test_a_tool_folder_goes_in_front_of_windowsapps(self):
        tb = self.box([r"C:\Program Files\Python312"])
        path = r"C:\Windows\system32;C:\Users\u\AppData\Local\Microsoft\WindowsApps;C:\tools"
        with mock.patch("trigami.tools.IS_WINDOWS", True):
            got = tb._with_tool_folders(path).split(";")
        self.assertEqual(got, [r"C:\Windows\system32", r"C:\Program Files\Python312",
                               r"C:\Users\u\AppData\Local\Microsoft\WindowsApps", r"C:\tools"])

    def test_a_folder_already_on_path_keeps_its_place_and_none_means_unchanged(self):
        path = r"C:\Program Files\Git\cmd;C:\Users\u\AppData\Local\Microsoft\WindowsApps"
        with mock.patch("trigami.tools.IS_WINDOWS", True):
            self.assertEqual(self.box([r"C:\Program Files\Git\cmd"])._with_tool_folders(path), path)
            self.assertEqual(self.box([r"C:\Py"])._with_tool_folders(r"C:\a;C:\b"), r"C:\a;C:\b;C:\Py")
            tb = self.box([])
            tb.path_folders = None
            self.assertEqual(tb._with_tool_folders(path), path)


class SandboxGrantMessageTests(unittest.TestCase):
    def test_access_denied_says_why_in_plain_words(self):
        from trigami import sandbox
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(sandbox, "_icacls", return_value=(5, "folder: Access is denied.\r\nFailed processing 1 files")):
            with self.assertRaises(sandbox.SandboxError) as cm:
                sandbox._grant(Path(d), "S-1-15-2-1", "rw")
        self.assertIn("does not own that folder", str(cm.exception))
        self.assertNotIn("Failed processing", str(cm.exception))


class GitStdinTests(unittest.TestCase):
    def test_the_review_git_call_never_inherits_stdin(self):
        # In the MCP worker, stdin is the client's pipe with a read pending: an inheriting git blocked until the
        # client's next message (5 minutes of silence before the first model call on a Windows test PC, 2026-11-02).
        import subprocess
        from trigami import review
        import tempfile
        with tempfile.TemporaryDirectory() as d, mock.patch.object(review.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=0, stdout=b"abc\n")
            review._git(Path(d), "rev-parse", "HEAD")  # not the checkout itself: a git worktree's .git is a pointer file
        self.assertIs(run.call_args.kwargs.get("stdin"), subprocess.DEVNULL)
