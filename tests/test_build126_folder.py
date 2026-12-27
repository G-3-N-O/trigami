"""Build 126, part A: a project on a machine whose folder is not there is refused in plain words before anything starts.

The far end is a stand-in for the connection; no network and no real machine. The answers in it are the ones a real sftp client gave."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import threading
import time
import unittest
from unittest import mock

from trigami import cli
from trigami.providers import cancelctl
from trigami.remote.manager import CHECK_TIMEOUT_S, RemoteManager
from trigami.remote.ssh import Out, SshError, Transport
from trigami.remote.store import HostStore, Pin
from trigami.workplace import CannotStart

from .far_helpers import FarBox, add_machine, add_project, open_run, standard_home
from .stub_server import OPENAI_PATH, oa_text
from .test_worker_mcp import Env
from .ui_harness import GuiCase, wait_for

SAYS = ("This project works on box, but there is no folder /work/gone on it. Correct the folder on the project page, or set this "
        "project to This computer.")
STOPPED = "Stopped. The task was not started."
FOUND = (0, "")
MISSING = (1, "stat remote: No such file or directory\r\n")
CLEAR = {
    "missing": MISSING,
    "older client": (1, "Connected to box.\nCouldn't stat remote file: No such file or directory\n"),
    "a file, not a folder": (1, "Can't change directory: \"/C:/work/notes.txt\" is not a directory\r\n"),
}
UNCLEAR = {
    "no access": (1, "stat remote: Permission denied\n"),
    "unknown words": (1, "something went wrong\n"),
    "another file is missing": (1, "Warning: Identity file /x not accessible: No such file or directory.\n"),
    "other exit code": (255, "stat remote: No such file or directory\n"),
    "time-out": Out(None, "", "stat remote: No such file or directory\n", timed_out=True),
    "no connection": SshError("box: no answer from 192.0.2.5:22."),
    "a fault of its own": RuntimeError("boom"),
}


class Far(FarBox):
    """Answers `cd` with `self.reply`: (exit code, stderr), an Out, an exception to raise, or a function."""

    def __init__(self, reply=FOUND):
        super().__init__()
        self.reply, self.asked, self.limits, self.closed = reply, [], [], False

    def sftp(self, host, lines, timeout=60.0, **kw):
        if not lines[0].startswith("cd "):
            return super().sftp(host, lines, timeout, **kw)
        self.asked.append(lines)
        self.limits.append(timeout)
        reply = self.reply() if callable(self.reply) else self.reply
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, Out) else Out(reply[0], f"sftp> {lines[0]}\n", reply[1])

    def close(self):
        self.closed = True


def rows(home):
    path = home / "audit.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [r for r in map(json.loads, lines) if r["tool"] == "remote_folder_check"]


class Base(unittest.TestCase):
    machine: dict = {}

    def setUp(self):
        import tempfile
        from pathlib import Path
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.home, self.ws = standard_home(self.dir / "home"), self.dir / "ws"
        self.ws.mkdir()
        add_machine(self.home, **self.machine)
        self.far = Far()
        self.manager = RemoteManager(self.home, transport=self.far)

    def host(self):
        return HostStore(self.home).get("box")

    def ask(self, folder="/work/gone", host=None):
        return self.manager.folder_missing(host or self.host(), folder)


class AnswerTests(Base):
    def test_only_a_clear_answer_counts(self):
        for name, reply in CLEAR.items():
            with self.subTest(name):
                self.far.reply = reply
                self.assertEqual(self.ask(), "there is no folder /work/gone on it. Correct the folder on the project page")
        for name, reply in {**UNCLEAR, "found": FOUND}.items():
            with self.subTest(name):
                self.far.reply = reply
                self.assertEqual(self.ask(f"/work/{name.split()[0]}-{len(self.far.asked)}"), "")

    def test_one_cd_with_a_short_time_limit(self):
        self.ask("/work/my app/")
        self.assertEqual(self.far.asked, [['cd "/work/my app"']])
        self.assertTrue(0 < self.far.limits[0] <= CHECK_TIMEOUT_S <= 10)

    def test_a_folder_that_was_found_is_not_asked_about_again(self):
        self.assertEqual((self.ask("/work/app"), self.ask("/work/app/"), len(self.far.asked)), ("", "", 1))
        self.ask("/work/other")
        self.assertEqual(len(self.far.asked), 2)

    def test_a_missing_folder_and_an_unclear_answer_are_asked_again(self):
        for reply in (MISSING, UNCLEAR["no access"], UNCLEAR["no connection"]):
            self.far.reply, before = reply, len(self.far.asked)
            self.ask(), self.ask()
            self.assertEqual(len(self.far.asked) - before, 2)
        self.far.reply = FOUND
        self.assertEqual(self.ask(), "")  # it was made meanwhile

    def test_changed_settings_of_the_machine_are_asked_again(self):
        self.ask("/work/app")
        store = HostStore(self.home)
        for n, change in enumerate(({"address": "192.0.2.6"}, {"account": "other"}, "pin"), start=2):
            with self.subTest(str(change)):
                if change == "pin":
                    store.set_pin("box", Pin("ssh-ed25519", "BBBB", "SHA256:y"))
                else:
                    add_machine(self.home, pin=False, **change)
                    if store.get("box").pin is None:
                        store.set_pin("box", Pin("ssh-ed25519", "AAAA", "SHA256:x"))
                store.set_enabled("box", True)
                self.ask("/work/app")
                self.assertEqual(len(self.far.asked), n)

    def test_a_machine_that_is_off_or_a_folder_outside_the_rules_is_not_asked(self):
        host = self.host()
        self.assertEqual(self.ask("/etc", host), "")
        HostStore(self.home).set_enabled("box", False)
        self.assertEqual(self.ask("/work/app", host), "")
        self.assertEqual(self.far.asked, [])

    def test_one_audit_row_for_each_time_the_machine_is_asked(self):
        self.ask()  # found
        self.ask()  # remembered
        self.far.reply = MISSING
        self.ask("/work/x")
        self.assertEqual([(r["args"]["path"], r["args"]["answer"]) for r in rows(self.home)], [("/work/gone", "found"), ("/work/x", "missing")])


class WindowsTests(Base):
    machine = {"os": "windows", "roots": ["C:/work"]}

    def test_a_windows_path_with_spaces(self):
        self.far.reply = MISSING
        why = self.ask("C:\\work\\My App")
        self.assertEqual(self.far.asked, [['cd "/C:/work/My App"']])
        self.assertIn("there is no folder C:\\work\\My App on it", why)  # as the user typed it


class SessionTests(Base):
    def setUp(self):
        super().setUp()
        add_project(self.home, self.ws, "box", "/work/gone")

    def test_the_run_does_not_start(self):
        self.far.reply = MISSING
        banners = []
        with self.assertRaises(CannotStart) as no:
            open_run(self.home, self.ws, self.far, on_banner=banners.append)
        self.assertEqual((str(no.exception), banners), (SAYS, []))
        self.assertFalse(self.far.closed)  # the manager belongs to the caller

    def test_an_unclear_answer_starts_the_run_as_before(self):
        for name, reply in UNCLEAR.items():
            with self.subTest(name):
                self.far.reply = reply
                s = open_run(self.home, self.ws, self.far)
                self.assertEqual(s.executor.place.folder, "/work/gone")
                s.close()

    def test_a_manager_made_for_the_run_is_closed_when_it_does_not_start(self):
        self.far.reply = MISSING
        with mock.patch("trigami.remote.manager.Transport", lambda *a, **k: self.far), self.assertRaises(CannotStart):
            open_run(self.home, self.ws)
        self.assertTrue(self.far.closed)

    def test_stop_during_the_question(self):
        flag = threading.Event()
        token = cancelctl.bind(flag)
        self.addCleanup(cancelctl.unbind, token)

        def stop():
            flag.set()
            return Out(None, "", "", timed_out=True)
        self.far.reply = stop
        with self.assertRaises(CannotStart) as no:
            open_run(self.home, self.ws, self.far)
        self.assertEqual(str(no.exception), STOPPED)


class NoCostTests(Base):
    def boom(self):
        raise AssertionError("the machine was asked")

    def test_a_project_on_this_computer_asks_no_machine(self):
        add_project(self.home, self.ws)
        with mock.patch.object(self.far, "sftp", lambda *a, **k: self.boom()):
            open_run(self.home, self.ws, self.far).close()
        self.assertEqual(rows(self.home), [])

    def test_no_machines_set_up(self):
        home = standard_home(self.dir / "bare")
        with mock.patch.object(RemoteManager, "folder_missing", lambda *a: self.boom()):
            open_run(home, self.ws).close()


class TransportTests(unittest.TestCase):
    def test_stop_ends_the_client_at_once(self):
        """The real process handling: a child that would sleep far past the limit ends as soon as the run's flag is set."""
        import tempfile
        with tempfile.TemporaryDirectory() as home:
            flag = threading.Event()
            token = cancelctl.bind(flag)
            try:
                threading.Timer(0.3, flag.set).start()
                t0 = time.monotonic()
                out = Transport(home)._spawn([sys.executable, "-c", "import time; time.sleep(60)"], dict(os.environ), None, 60)
            finally:
                cancelctl.unbind(token)
        self.assertTrue(out.timed_out)
        self.assertLess(time.monotonic() - t0, 30)


class PageTests(GuiCase):
    def setUp(self):
        super().setUp()
        add_machine(self.home)
        pid = self.c.get("/api/projects")[2]["active"]
        self.assertEqual(self.c.put(f"/api/projects/{pid}", {"machine": "box", "machine_folder": "/work/gone"})[0], 200)
        self.app = self.inst.app
        self.far = self.use(Far())

    def use(self, far):
        self.app._remote = RemoteManager(self.home, transport=far)
        return far

    def assert_nothing_started(self):
        self.assertIsNone(self.app.run_id)
        self.assertIsNone(self.app.runner._thread)
        self.assertIsNone(self.app.last_run)
        self.assertEqual(self.app.chats.current_id, "")
        self.assertEqual(self.app.runner.run_origins, {})
        self.assertEqual(self.chat_requests(), [])
        self.assertTrue(self.app.runner._runlock.acquire("the test"))
        self.app.runner._runlock.release()

    def test_the_page_is_told_and_nothing_starts(self):
        self.far.reply = MISSING
        status, _h, body = self.c.post("/api/run", {"task": "do it"})
        self.assertEqual((status, body["error"]), (400, SAYS))
        self.assert_nothing_started()
        self.far.reply = FOUND
        self.stub.queue(OPENAI_PATH, oa_text("Hello."))
        self.run_task("hello")
        self.assertEqual(self.finish_run()["status"], "done")

    def stop_during_the_look(self, heeds_stop: bool):
        asked, go = threading.Event(), threading.Event()

        def slow():
            asked.set()
            end = time.monotonic() + 30
            while time.monotonic() < end and not go.is_set() and not (heeds_stop and cancelctl.run_is_canceled()):
                time.sleep(0.02)
            return Out(None, "", "", timed_out=True) if heeds_stop else Out(0, "", "")
        self.far.reply = slow
        answer: list = []
        sender = threading.Thread(target=lambda: answer.append(self.c.post("/api/run", {"task": "do it"})), daemon=True)
        sender.start()
        self.assertTrue(asked.wait(20))
        t0 = time.monotonic()
        self.assertFalse(self.state()["running"])  # the page is answered while the machine is being asked
        self.assertEqual(self.c.post("/api/cancel")[0], 200)
        self.assertLess(time.monotonic() - t0, 10)
        if not heeds_stop:
            go.set()  # the answer "found" comes in after Stop
        wait_for(lambda: answer, 20)
        sender.join(5)
        status, _h, body = answer[0]
        self.assertEqual((status, body["error"]), (400, STOPPED))
        self.assert_nothing_started()

    def test_stop_ends_the_look_and_the_task_does_not_start(self):
        self.stop_during_the_look(True)

    def test_stop_also_holds_when_the_answer_still_comes_in(self):
        self.stop_during_the_look(False)


class TerminalTests(unittest.TestCase):
    def test_the_command_line(self):
        env = Env(self)
        add_machine(env.home)
        add_project(env.home, env.project, "box", "/work/gone")
        far = Far(MISSING)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict("os.environ", {"TRIGAMI_HOME": str(env.home)}), mock.patch("trigami.remote.manager.Transport", lambda *a, **k: far), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--workspace", str(env.project), "--models", str(env.models), "--model", "local", "--quiet", "do it"])
        self.assertEqual((code, err.getvalue()), (2, f"error: {SAYS}\n"))
        self.assertTrue(far.closed)
        self.assertEqual(env.stub.requests, [])


if __name__ == "__main__":
    unittest.main()
