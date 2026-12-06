"""Build 71 review M2 and L2: the Cancel sweep never takes a stranger for a run's child (stale parent pids), and a Cancel, a watchdog or a
Force stop always uses the scope of the run it belongs to."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import unittest
from unittest import mock

from trigami import proctrack
from trigami.ui import procsweep

from .ui_harness import GuiCase

KILL = lambda killed: (lambda pid: killed.append(pid) or True)  # noqa: E731


class StalePidTests(unittest.TestCase):
    PROCS = {  # pid: (parent, name)
        10: (1, "trigami.exe"),
        11: (10, "powershell.exe"),   # the run's shell (a root)
        12: (11, "python.exe"),       # really started by the shell
        13: (12, "node.exe"),         # really started by python
        50: (11, "stranger.exe"),     # its parent died long ago; the pid 11 was reused by the run's shell
        51: (50, "stranger-child.exe"),
        52: (11, "nameless.exe"),     # no readable creation time
        20: (1, "notepad.exe"),
    }
    TIMES = {10: 100, 11: 200, 12: 210, 13: 220, 50: 150, 51: 160, 20: 90}  # 52 has none

    def sweep(self, roots=(11,), base=frozenset(), procs=None, times=None):
        killed = []
        ended = procsweep.kill_new(set(base), set(roots), lister=lambda: procs or self.PROCS, kill=KILL(killed),
                                   times=lambda pids: dict(self.TIMES if times is None else times))
        return killed, ended

    def test_a_stranger_with_a_stale_parent_pid_is_not_ended_and_real_descendants_are(self):
        killed, _ = self.sweep()
        self.assertEqual(sorted(killed), [11, 12, 13])
        for stranger in (50, 51, 52, 20):
            self.assertNotIn(stranger, killed)

    def test_a_process_whose_creation_time_cannot_be_read_is_not_ended(self):
        killed, _ = self.sweep(times={10: 100, 11: 200})  # nothing below the root is readable
        self.assertEqual(killed, [11])

    def test_a_root_whose_time_cannot_be_read_is_still_ended_but_nothing_below_it_is(self):
        killed, _ = self.sweep(times={12: 210, 13: 220})
        self.assertEqual(killed, [11])

    def test_a_child_created_in_the_same_instant_as_its_parent_counts(self):
        killed, _ = self.sweep(times={11: 200, 12: 200, 13: 200})
        self.assertEqual(sorted(killed), [11, 12, 13])

    def test_the_stale_link_is_cut_below_an_intermediate_process_too(self):
        procs = dict(self.PROCS)
        procs[60] = (12, "old.exe")  # parent pid 12 was reused: the old process is older than the process now holding 12
        killed, _ = self.sweep(procs=procs, times={**self.TIMES, 60: 205})
        self.assertNotIn(60, killed)
        self.assertEqual(sorted(killed), [11, 12, 13])

    def test_the_registered_root_is_ended_even_when_its_pid_was_in_the_baseline(self):
        killed, _ = self.sweep(base={10, 11, 12, 13, 20, 50, 51})
        self.assertEqual(killed, [11])  # a dead process had held that pid at the start; its children are in the baseline

    def test_the_baseline_covers_every_pid_on_the_system(self):
        self.assertEqual(procsweep.baseline(lambda: self.PROCS, me=10), set(self.PROCS))
        self.assertIn(20, procsweep.baseline(lambda: self.PROCS, me=10))  # not below the app, still listed

    def test_descendants_without_times_is_unchanged(self):
        self.assertEqual(set(procsweep.descendants(11, self.PROCS)), {12, 13, 50, 52, 51})

    @unittest.skipUnless(sys.platform == "win32", "creation times are read on Windows")
    def test_the_real_creation_times_order_a_parent_before_its_child(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            got = procsweep.creation_times([os.getpid(), child.pid, 0x7FFFFFF0])
            self.assertIn(os.getpid(), got)
            self.assertIn(child.pid, got)
            self.assertNotIn(0x7FFFFFF0, got)  # no such process: no time
            self.assertGreaterEqual(got[child.pid], got[os.getpid()])
            procs = procsweep.list_processes()
            self.assertIn(child.pid, procsweep.descendants(os.getpid(), procs, times=procsweep.creation_times(list(procs))))
        finally:
            child.kill()
            child.wait(timeout=10)


class ScopeOfTheRunTests(GuiCase):
    def setUp(self):
        super().setUp()
        self.runner = self.inst.app.runner
        self.runner.STOP_GRACE_S = 0.05
        self.runner.FORCE_AFTER_S = 0.3
        self.runner.CANCEL_WAIT_S = 0.2

    def tearDown(self):
        app = self.inst.app
        if app.run_id is not None:
            app.end_run({"run": app.run_id, "status": "canceled", "final": ""})
        watchdog = getattr(self.runner, "_watchdog", None)
        if watchdog is not None:
            watchdog.join(10)
            self.assertFalse(watchdog.is_alive(), "the stop watchdog outlived its test")
        super().tearDown()

    @staticmethod
    def live(pid):
        p = mock.Mock(pid=pid)
        p.poll.return_value = None
        return p

    def own(self, run_id, pid):
        scope, _base = self.runner._register_run_scope(run_id)
        scope.add(self.live(pid))
        return scope

    def test_force_stop_uses_the_scope_of_the_run_it_stops_not_a_newer_runs(self):
        app, runner = self.inst.app, self.runner
        app.begin_run("old1")
        self.own("old1", 111)
        newer = self.own("new1", 222)
        runner._run_procs = newer  # a newer run's thread has begun meanwhile: the run thread sets the "current" scope
        with mock.patch.object(procsweep, "kill_new", return_value=[]) as kill:
            runner.force_stop()
        roots = [set(c.args[1]) for c in kill.call_args_list]
        self.assertIn({111}, roots)
        self.assertNotIn({222}, roots)

    def test_a_cancel_before_the_run_thread_starts_does_not_use_the_previous_runs_scope(self):
        app, runner = self.inst.app, self.runner
        # the previous run left its scope as the "current" one and one of its programs is still listed
        old = self.own("prev1", 111)
        runner._run_procs = old
        runner._proc_base = set()
        app.begin_run("r2")  # what a new run does ...
        runner._register_run_scope("r2")  # ... and its scope exists before its thread does
        with mock.patch.object(procsweep, "kill_new", return_value=[]) as kill:
            runner.cancel()  # lands before the run thread has called _begin_stop_watch
            watchdog = runner._watchdog
            watchdog.join(10)
        for c in kill.call_args_list:
            self.assertFalse(set(c.args[1]) & {111}, "the watchdog ended the previous run's program")

    def test_a_run_with_no_scope_sweeps_nothing(self):
        app, runner = self.inst.app, self.runner
        old = self.own("prev2", 111)
        runner._run_procs = old
        app.begin_run("no-scope")
        with mock.patch.object(procsweep, "kill_new", return_value=[]) as kill:
            runner._end_started_processes("no-scope")
        for c in kill.call_args_list:
            self.assertFalse(set(c.args[1]))

    def test_a_late_stop_kills_only_its_own_runs_commands(self):
        app, runner = self.inst.app, self.runner
        tb_a, tb_b = mock.Mock(), mock.Mock()
        tb_a.kill_commands.return_value = tb_b.kill_commands.return_value = False
        runner._wire_commands(tb_a, "toolbox-a")
        runner._wire_commands(tb_b, "toolbox-b")  # the newer run
        with mock.patch.object(procsweep, "kill_new", return_value=[]):
            runner._end_started_processes("toolbox-a")  # a late watchdog or Force stop of the older run
            self.assertEqual(tb_a.kill_commands.call_count, 1)
            self.assertEqual(tb_b.kill_commands.call_count, 0, "a late stop reached into the newer run's commands")
            runner._end_started_processes("never-wired")  # a run with no recorded toolbox kills no commands
        self.assertEqual(tb_a.kill_commands.call_count, 1)
        self.assertEqual(tb_b.kill_commands.call_count, 0)

    def test_the_watchdog_ends_the_programs_of_its_own_run(self):
        app, runner = self.inst.app, self.runner
        app.begin_run("r3")
        self.own("r3", 333)
        with mock.patch.object(procsweep, "kill_new", return_value=[]) as kill:
            runner.cancel()
            runner._watchdog.join(10)
        self.assertIn({333}, [set(c.args[1]) for c in kill.call_args_list])

    def test_scopes_are_kept_for_a_few_runs_only(self):
        for i in range(12):
            self.runner._register_run_scope(f"many{i}")
        self.assertEqual(self.runner._scope_of("many0"), (None, None))
        self.assertIsNotNone(self.runner._scope_of("many11")[0])


class DocumentationTests(unittest.TestCase):
    def test_the_sweep_says_mcp_and_extension_processes_are_not_swept(self):
        for mod in (procsweep, proctrack):
            doc = (mod.__doc__ or "").lower()
            self.assertIn("mcp", doc)
            self.assertIn("extension", doc)


if __name__ == "__main__":
    unittest.main()
