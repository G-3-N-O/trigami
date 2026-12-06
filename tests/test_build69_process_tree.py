"""Build 69, item 85: Cancel, a time limit and Force stop end the WHOLE process tree of a command, and a command that loops or
runs too long is ended with a plain reason.

The tree under test: the shell starts a python script that starts a detached grandchild (a loop that writes a heartbeat file)
and exits, so the grandchild is an ORPHAN: the old parent-id sweep and `taskkill /T` cannot find it. The proof is that the
heartbeat stops and the grandchild's process id is gone."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path

from trigami import cmdwatch, jobtree, sandbox
from trigami.tools import Toolbox
from trigami.ui import procsweep

WIN = sys.platform == "win32"

SPAWNER = textwrap.dedent('''
    import os, subprocess, sys
    hb, pidfile = sys.argv[1], sys.argv[2]
    code = ("import time,sys\\n"
            "while True:\\n"
            "    open(sys.argv[1],'w').write(str(time.time()))\\n"
            "    time.sleep(0.1)\\n")
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True  # its own session: killpg of the shell's group cannot reach it either
    p = subprocess.Popen([sys.executable, "-c", code, hb], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, **kw)
    open(pidfile, "w").write(str(p.pid))
''')

LOOP = "import time\nwhile True:\n    print('same line', flush=True)\n    time.sleep(0.1)\n"


def alive(pid: int) -> bool:
    return pid in procsweep.list_processes()


def kill_pid(pid: int) -> None:
    try:
        if WIN:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=15)
        else:
            os.kill(pid, 9)
    except Exception:
        pass


def wait_for(fn, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if fn():
            return True
        time.sleep(0.05)
    return False


class TreeBase(unittest.TestCase):
    sandboxed = False

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="b69tree-")
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name) / "ws"
        self.ws.mkdir()
        self.home = Path(self._tmp.name) / "home"
        self.home.mkdir()
        (self.ws / "spawn.py").write_text(SPAWNER, encoding="utf-8")
        (self.ws / "loop.py").write_text(LOOP, encoding="utf-8")
        self.hb = self.ws / "heartbeat.txt"
        self.pidfile = self.ws / "grandchild.pid"
        self.pids: list[int] = []
        self.addCleanup(lambda: [kill_pid(p) for p in self.pids])
        self.threads: list[threading.Thread] = []

    def toolbox(self, **kw) -> Toolbox:
        kw.setdefault("trust_env", False)
        if self.sandboxed:
            kw.update(sandbox="on", sandbox_home=self.home)
        tb = Toolbox(self.ws, **kw)
        tb.cancel_flag = threading.Event()
        return tb

    def tree_command(self) -> str:
        py = sys.executable
        if WIN:
            return f'& "{py}" spawn.py heartbeat.txt grandchild.pid; Start-Sleep -Seconds 120'
        return f'"{py}" spawn.py heartbeat.txt grandchild.pid; sleep 120'

    def start(self, tb: Toolbox, command: str, out: dict) -> threading.Thread:
        def work():
            out["text"] = tb.shell({"command": command})
            out["done"] = time.monotonic()

        t = threading.Thread(target=work, daemon=True)
        t.start()
        self.threads.append(t)
        return t

    def grandchild_up(self) -> int:
        self.assertTrue(wait_for(lambda: self.pidfile.exists() and self.pidfile.read_text().strip().isdigit(), 30), "no grandchild")
        pid = int(self.pidfile.read_text().strip())
        self.pids.append(pid)
        self.assertTrue(wait_for(lambda: self.hb.exists() and self.hb.stat().st_size > 0, 10), "no heartbeat")
        self.assertTrue(alive(pid))
        return pid

    def assert_tree_gone(self, pid: int) -> None:
        self.assertTrue(wait_for(lambda: not alive(pid), 8), "the grandchild is still alive")
        m1 = self.hb.stat().st_mtime_ns
        time.sleep(1.0)
        self.assertEqual(m1, self.hb.stat().st_mtime_ns, "the heartbeat kept going")

    # the three ways a tree must end ------------------------------------------------------------------
    def _cancel(self):
        tb = self.toolbox()
        out: dict = {}
        t = self.start(tb, self.tree_command(), out)
        pid = self.grandchild_up()
        t0 = time.monotonic()
        tb.cancel_flag.set()
        t.join(15)
        self.assertFalse(t.is_alive(), "the command did not end on Cancel")
        self.assertLess(out["done"] - t0, 8)
        self.assertIn("canceled", out["text"])
        self.assert_tree_gone(pid)

    def _timeout(self):
        tb = self.toolbox(shell_timeout=4)
        out: dict = {}
        t = self.start(tb, self.tree_command(), out)
        pid = self.grandchild_up()
        t.join(20)
        self.assertFalse(t.is_alive())
        self.assertIn("timed out after 4s", out["text"])
        self.assertIn("Stopped after", out["text"])
        self.assert_tree_gone(pid)

    def _force_stop(self):
        tb = self.toolbox()
        out: dict = {}
        t = self.start(tb, self.tree_command(), out)
        pid = self.grandchild_up()
        self.assertGreaterEqual(tb.kill_commands(), 1)  # what the runner's Force stop calls first
        t.join(15)
        self.assertFalse(t.is_alive())
        self.assert_tree_gone(pid)


@unittest.skipUnless(WIN or sys.platform.startswith("linux"), "needs Windows or Linux")
class TestTreeEnds(TreeBase):
    def test_cancel_ends_the_orphaned_grandchild(self):
        self._cancel()

    def test_timeout_ends_the_orphaned_grandchild(self):
        self._timeout()

    def test_force_stop_ends_the_orphaned_grandchild(self):
        self._force_stop()

    def test_normal_end_parks_background_work_and_force_stop_ends_it(self):
        tb = self.toolbox()
        py = sys.executable
        cmd = (f'& "{py}" spawn.py heartbeat.txt grandchild.pid' if WIN else f'"{py}" spawn.py heartbeat.txt grandchild.pid')
        text = tb.shell({"command": cmd})
        self.assertTrue(text.startswith("exit code 0"), text)
        pid = self.grandchild_up()  # background work the command started on purpose keeps running ...
        self.assertTrue(alive(pid))
        tb.kill_commands()  # ... until Cancel or Force stop
        self.assert_tree_gone(pid)


NESTED = textwrap.dedent('''
    import subprocess, sys
    from trigami import jobtree
    # what sandbox._launch does inside the helper: a child made suspended and put in a job of its own, while the helper is in ours
    proc, job, note = jobtree.spawn([sys.executable, "-c", "print('inner')"], None, stdout=subprocess.PIPE)
    out, _ = proc.communicate(timeout=30)
    print(repr(note), out.strip().decode())
''')

HELPER = textwrap.dedent('''
    import sys, time
    sys.argv = [sys.argv[0], "heartbeat.txt", "grandchild.pid"]
    exec(open("spawn.py").read())
    time.sleep(120)
''')


@unittest.skipUnless(WIN, "job objects")
class TestSandboxedPath(TreeBase):
    """The real confined launch needs a desktop session and changes ACLs, so it stays opt-in (TRIGAMI_REAL_SANDBOX_TEST). Here the
    sandbox call is replaced by a stand-in that starts a helper process the way sandbox.run does and hands it to `on_started`."""

    def _fake_run(self, argv, **kw):
        (self.ws / "helper.py").write_text(HELPER, encoding="utf-8")
        p = subprocess.Popen([sys.executable, "helper.py"], cwd=self.ws, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=0x08000000)
        kw["on_started"](p)
        p.wait()
        return sandbox.Result(p.returncode, b"", b"", False)

    def setUp(self):
        super().setUp()
        from unittest import mock
        for m in (mock.patch.object(sandbox, "availability", return_value=sandbox.Availability(True, "windows", "test")),
                  mock.patch.object(sandbox, "run", self._fake_run)):
            m.start()
            self.addCleanup(m.stop)

    def toolbox(self, **kw):
        tb = super().toolbox(**kw)
        tb.sandbox = "on"
        return tb

    def test_nested_job_assignment_works(self):
        (self.ws / "nested.py").write_text(NESTED, encoding="utf-8")
        helper = subprocess.Popen([sys.executable, "nested.py"], cwd=self.ws, stdout=subprocess.PIPE, creationflags=0x4 | 0x08000000,
                                  env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent)})
        outer = jobtree.attach(helper)  # the helper is in our job BEFORE it runs; assigning a job inside it must still work
        self.assertIsNotNone(outer)
        jobtree._win()[2].NtResumeProcess(int(helper._handle))
        out, _ = helper.communicate(timeout=60)
        self.assertEqual(out.decode().split(), ["''", "inner"], out)
        outer.terminate()
        outer.close()

    def test_a_sandboxed_loop_is_ended_without_touching_background_work_of_earlier_commands(self):
        # an earlier (unsandboxed) command left work running in the background
        tb = self.toolbox()
        tb.sandbox = "off"
        self.assertTrue(tb.shell({"command": f'& "{sys.executable}" spawn.py heartbeat.txt grandchild.pid'}).startswith("exit code 0"))
        pid = self.grandchild_up()
        # now a sandboxed command whose helper copies the SAME line to the spool file over and over (as sandbox._launch does)
        (self.ws / "spooler.py").write_text(
            "import sys, time\nf = open(sys.argv[1] + '.out', 'ab', buffering=0)\n"
            "while True:\n    f.write(b'same line\\n')\n    time.sleep(0.1)\n", encoding="utf-8")

        def fake(argv, **kw):
            p = subprocess.Popen([sys.executable, "spooler.py", kw["spool"]], cwd=self.ws, stdin=subprocess.DEVNULL,
                                 creationflags=0x08000000)
            kw["on_started"](p)
            p.wait()
            return sandbox.Result(p.returncode, b"", b"", False)

        tb.sandbox = "on"
        tb.repeat_seconds = 1.5
        from unittest import mock
        with mock.patch.object(sandbox, "run", fake):
            text = tb.shell({"command": "loop", "timeout_seconds": 60})
        self.assertTrue(text.startswith("error: command stopped after"), text)
        self.assertIn("repeating", text)
        self.assertIn("same line", text)
        self.assertTrue(alive(pid), "the earlier command's background work was ended too")
        tb.kill_commands()
        self.assert_tree_gone(pid)

    def test_sandboxed_cancel_ends_the_helper_and_its_orphans(self):
        self._cancel()

    def test_sandboxed_force_stop_ends_the_helper_and_its_orphans(self):
        self._force_stop()


class TestLoopsAndLimits(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="b69loop-")
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name)
        (self.ws / "loop.py").write_text(LOOP, encoding="utf-8")
        (self.ws / "count.py").write_text(
            "import time\nfor i in range(30):\n    print('page', i, flush=True)\n    time.sleep(0.1)\n", encoding="utf-8")
        (self.ws / "quiet.py").write_text("import time\ntime.sleep(3)\nprint('done')\n", encoding="utf-8")
        self.tb = Toolbox(self.ws, trust_env=False)
        self.tb.repeat_seconds = 1.5
        self.tb.quiet_seconds = 60.0

    def run_py(self, name: str, **args) -> str:
        py = sys.executable
        return self.tb.shell({"command": (f'& "{py}" {name}' if WIN else f'"{py}" {name}'), **args})

    def test_the_same_output_over_and_over_ends_the_command(self):
        t0 = time.monotonic()
        text = self.run_py("loop.py", timeout_seconds=60)
        self.assertLess(time.monotonic() - t0, 20)
        self.assertTrue(text.startswith("error: command stopped after"), text)
        self.assertIn("repeating", text)
        self.assertIn("same line", text)  # the last output is shown

    def test_a_counter_is_progress_and_is_not_ended(self):
        text = self.run_py("count.py")
        self.assertTrue(text.startswith("exit code 0"), text)
        self.assertIn("page 29", text)

    def test_a_quiet_command_is_ended_only_by_its_limit(self):
        text = self.run_py("quiet.py")
        self.assertTrue(text.startswith("exit code 0"), text)
        self.assertIn("done", text)

    def test_nothing_new_for_the_quiet_limit_ends_a_command_that_is_not_a_build(self):
        self.tb.quiet_seconds = 1.5
        text = self.run_py("quiet.py")
        self.assertTrue(text.startswith("error: command stopped after"), text)
        self.assertIn("nothing new", text)

    def test_a_test_or_build_command_may_be_quiet(self):
        self.tb.quiet_seconds = 1.0
        self.assertIsNone(self.tb._quiet_for({"command": "python -m pytest -q"}))
        self.assertEqual(self.tb._quiet_for({"command": "python x.py"}), 1.0)

    def test_status_is_reported_while_a_command_runs(self):
        seen: list[str] = []
        self.tb.command_status = seen.append
        self.tb.status_seconds = 0.5
        self.run_py("quiet.py")
        self.assertTrue(seen and "still running" in seen[0], seen)

    def test_limits_follow_the_command_kind(self):
        self.assertEqual(self.tb.command_timeout({"command": "echo hi"}), 30.0)
        self.assertEqual(self.tb.command_timeout({"command": "python -m pytest -q"}), 600.0)
        self.assertEqual(self.tb.command_timeout({"command": "echo hi", "timeout_seconds": 5000, "timeout_reason": "x"}), 1800.0)
        self.assertEqual(self.tb.command_timeout({"command": "echo hi", "timeout_seconds": 5000}), 120.0)


class TestPieces(unittest.TestCase):
    def test_live_output_tells_repeats_from_progress(self):
        live = cmdwatch.LiveOutput()
        for i in range(10):
            live.feed("out", f"page {i}\n".encode())
        live.last_new -= 100
        self.assertFalse(live.stale(1.0))  # nothing repeated yet
        for _ in range(6):
            live.feed("out", b"page 3\n")
        live.last_new -= 100
        self.assertTrue(live.stale(1.0))
        live.feed("out", b"page 99\n")
        self.assertFalse(live.stale(1.0))  # a new line is progress again

    def test_minutes_text(self):
        self.assertEqual(cmdwatch.minutes_text(45), "45 seconds")
        self.assertEqual(cmdwatch.minutes_text(300), "5 minutes")
        self.assertEqual(cmdwatch.minutes_text(100), "2 minutes")

    @unittest.skipUnless(WIN, "job objects")
    def test_a_job_that_cannot_hold_the_process_still_resumes_it(self):
        jobs = jobtree.JobSet()
        real = jobtree.Job.assign
        try:
            jobtree.Job.assign = lambda self, proc: False
            proc, job, note = jobtree.spawn([sys.executable, "-c", "print('ran')"], jobs, stdout=subprocess.PIPE)
        finally:
            jobtree.Job.assign = real
        out, _ = proc.communicate(timeout=20)
        self.assertEqual(out.strip(), b"ran")
        self.assertIsNone(job)
        self.assertIn("job", note)

    def _posix_job(self, poll):
        from types import SimpleNamespace
        from unittest import mock
        job = jobtree.Job()
        job.pgid, job.proc = 4242, SimpleNamespace(poll=lambda: poll[0])
        return job, mock.patch.object(jobtree.sys, "platform", "linux")

    def test_posix_parked_job_is_dropped_once_leader_ended_and_group_is_gone(self):
        from unittest import mock
        poll = [None]
        job, plat = self._posix_job(poll)
        calls = []

        def killpg(pgid, sig):
            calls.append((pgid, sig))
            raise ProcessLookupError()
        with plat, mock.patch.object(jobtree.os, "killpg", killpg, create=True):
            self.assertEqual(job.active(), 1)          # the leader still runs: no need to ask the group
            self.assertEqual(calls, [])
            poll[0] = 0
            self.assertEqual(job.active(), 0)          # leader ended and the group is gone
            jobs = jobtree.JobSet()
            jobs._jobs = [job]
            job2 = jobtree.Job()
            jobs.add(job2)
            self.assertEqual(jobs._jobs, [job2])        # the dead one was dropped

    def test_posix_parked_job_with_a_live_group_stays(self):
        from unittest import mock
        job, plat = self._posix_job([0])
        with plat, mock.patch.object(jobtree.os, "killpg", lambda pgid, sig: None, create=True):
            self.assertEqual(job.active(), 1)

    def test_end_parked_ends_finished_commands_and_old_ones_age_out(self):
        from types import SimpleNamespace
        ended = []

        class Fake(jobtree.Job):
            def terminate(self):
                ended.append(self)

            def active(self):
                return 1
        running, parked, old = Fake(), Fake(), Fake()
        running.proc = SimpleNamespace(poll=lambda: None)
        parked.proc = SimpleNamespace(poll=lambda: 0)
        old.proc = SimpleNamespace(poll=lambda: 0)
        old.started -= 10 * 3600
        jobs = jobtree.JobSet()
        jobs._jobs = [running, parked, old]
        jobs.add(jobtree.Job())                      # adding ends the ones past their maximum life
        self.assertEqual(ended, [old])
        self.assertEqual(jobs.end_parked(), 1)       # the end of a run ends the parked one
        self.assertEqual(ended, [old, parked])
        self.assertIn(running, jobs._jobs)           # a command that is still running is left to its own watcher

    @unittest.skipUnless(WIN, "job objects")
    def test_ending_a_tree_closes_its_handle(self):
        proc, job, _note = jobtree.spawn([sys.executable, "-c", "import time; time.sleep(30)"], jobtree.JobSet(), stdout=subprocess.PIPE)
        try:
            self.assertIsNotNone(job.handle)
            job.terminate()
            self.assertIsNone(job.handle)
            proc.wait(timeout=10)
        finally:
            proc.kill()
            proc.stdout.close()


if __name__ == "__main__":
    unittest.main()
