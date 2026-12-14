"""Build 86 (1.21.1), worker W3: the run backlog for a page that joins mid-run, the stale "Running a command" label, and the files figure
that leaves data and big binary outputs out of the growth."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from trigami import diaglive, runfiles
from trigami.ui import sse

from .ui_harness import GuiCase, SseReader, wait_for


class BacklogTests(unittest.TestCase):
    def bus(self):
        return sse.Broadcaster()

    def test_a_late_joiner_gets_the_run_so_far(self):
        b = self.bus()
        b.publish("run_start", {"run": "r1", "task": "build it"})
        b.publish("agent", {"run": "r1", "kind": "tool", "data": {"id": "1", "name": "shell", "status": "running"}})
        b.publish("agent", {"run": "r1", "kind": "warning", "data": {"message": "heads up"}})
        b.publish("delta", {"text": "streamed words are not kept"})
        got = b.backlog()
        self.assertEqual([g["t"] for g in got], ["run_start", "agent", "agent"])
        self.assertEqual(got[0]["d"]["task"], "build it")

    def test_noise_events_are_left_out_and_only_the_newest_plan_is_kept(self):
        b = self.bus()
        b.publish("run_start", {"run": "r1", "task": "t"})
        for k in ("files_live", "step", "context_pct", "timing", "cache"):
            b.publish("agent", {"run": "r1", "kind": k, "data": {}})
        b.publish("agent", {"run": "r1", "kind": "plan", "data": {"steps": ["a"]}})
        b.publish("agent", {"run": "r1", "kind": "plan", "data": {"steps": ["a", "b"]}})
        got = b.backlog()
        plans = [g for g in got if g["d"].get("kind") == "plan"]
        self.assertEqual(len(got), 2)
        self.assertEqual(plans[0]["d"]["data"]["steps"], ["a", "b"])

    def test_run_end_clears_it_but_a_follow_up_keeps_the_history(self):
        b = self.bus()
        b.publish("run_start", {"run": "r1", "task": "t"})
        b.publish("run_end", {"run": "r1", "status": "done"})
        self.assertEqual(b.backlog(), [])
        b.publish("run_start", {"run": "r2", "task": "t"})
        b.publish("run_end", {"run": "r2", "pending_resume": True})
        b.publish("run_start", {"run": "r3", "task": "t"})
        self.assertEqual([g["d"]["run"] for g in b.backlog()], ["r2", "r3"])

    def test_failed_follow_up_does_not_carry_history_into_the_next_task(self):
        b = self.bus()
        b.publish("run_start", {"run": "r1", "task": "first"})
        b.publish("run_end", {"run": "r1", "pending_resume": True})
        b.publish("agent", {"run": "r1", "kind": "warning", "data": {"message": "canceled"}})
        b.publish("resume_failed", {"run": "r1"})
        self.assertEqual(b.backlog(), [])
        b.publish("run_start", {"run": "r2", "task": "new task"})
        b.publish("resume_failed", {"run": "r1"})
        self.assertEqual([g["d"]["run"] for g in b.backlog()], ["r2"])
        b.publish("run_end", {"run": "r2", "pending_resume": True})
        b.publish("resume_failed", {"run": "r1"})
        b.publish("run_start", {"run": "r3", "task": "continue"})
        self.assertEqual([g["d"]["run"] for g in b.backlog()], ["r2", "r3"])

    def test_late_events_do_not_replace_a_continuations_plan_or_clear_its_history(self):
        b = self.bus()
        b.publish("run_start", {"run": "a", "task": "original"})
        b.publish("run_end", {"run": "a", "pending_resume": True})
        b.publish("run_start", {"run": "b", "resume_from": "a"})
        b.publish("agent", {"run": "b", "kind": "plan", "data": {"steps": ["new"]}})
        wanted = b.backlog()
        b.publish("agent", {"run": "a", "kind": "plan", "data": {"steps": ["stale"]}})
        b.publish("run_end", {"run": "a", "status": "canceled"})
        self.assertEqual(b.backlog(), wanted)
        b.publish("run_end", {"run": "b", "pending_resume": True})
        b.publish("run_end", {"run": "a", "pending_resume": True})
        b.publish("run_start", {"run": "c", "resume_from": "b"})
        self.assertEqual(b.backlog()[:-1], wanted)
        b.publish("run_end", {"run": "c", "status": "done"})
        self.assertEqual(b.backlog(), [])

    def test_only_the_scheduled_follow_up_inherits_the_previous_segments(self):
        for source, expected in [("r1", ["r1", "r2"]), ("", ["r2"]), ("other", ["r2"])]:
            with self.subTest(source=source):
                b = self.bus()
                b.publish("run_start", {"run": "r1", "task": "first"})
                b.publish("run_end", {"run": "r1", "pending_resume": True})
                b.publish("run_start", {"run": "r2", "task": "next", "resume_from": source})
                self.assertEqual([g["d"]["run"] for g in b.backlog()], expected)

    def test_it_is_bounded_in_count_and_keeps_the_task(self):
        b = self.bus()
        b.publish("run_start", {"run": "r1", "task": "the task"})
        for i in range(sse.BACKLOG_MAX_EVENTS + 300):
            b.publish("agent", {"run": "r1", "kind": "warning", "data": {"message": f"n{i}"}})
        got = b.backlog()
        self.assertLessEqual(len(got), sse.BACKLOG_MAX_EVENTS)
        self.assertEqual(got[0]["t"], "run_start")
        self.assertEqual(got[-1]["d"]["data"]["message"], f"n{sse.BACKLOG_MAX_EVENTS + 299}")

    def test_it_is_bounded_in_bytes_and_long_output_is_cut(self):
        b = self.bus()
        b.publish("run_start", {"run": "r1", "task": "t"})
        big = "x" * 100_000
        for i in range(60):
            b.publish("agent", {"run": "r1", "kind": "tool", "data": {"id": str(i), "name": "shell", "output": big}})
        got = b.backlog()
        self.assertLessEqual(sum(len(str(g)) for g in got), sse.BACKLOG_MAX_BYTES + 5000)
        self.assertLess(len(got[-1]["d"]["data"]["output"]), sse.BACKLOG_CLIP + 10)

    def test_the_snapshot_and_backlog_come_from_one_lock_hold(self):
        b = self.bus()
        b.publish("run_start", {"run": "r1", "task": "t"})
        _c, _replay, _n, snap = b.subscribe_with_snapshot(None, lambda: ("state", b.backlog_locked()))
        self.assertEqual(snap[0], "state")
        self.assertEqual(len(snap[1]), 1)


class HelloBacklogTests(GuiCase):
    def test_a_page_that_connects_mid_run_gets_the_run_in_its_hello(self):
        bus = self.inst.app.bus
        bus.publish("run_start", {"run": "abc", "task": "the task"})
        bus.publish("agent", {"run": "abc", "kind": "warning", "data": {"message": "a notice"}})
        r = SseReader(self.inst)
        self.addCleanup(r.close)
        wait_for(lambda: any(f["event"] == "hello" for f in r.frames))
        hello = [f for f in r.frames if f["event"] == "hello"][0]["data"]
        self.assertEqual([b["t"] for b in hello["backlog"]], ["run_start", "agent"])
        r2 = SseReader(self.inst, last_event_id=bus.last_id)   # a reconnect is replayed from the ring, not sent the backlog again
        self.addCleanup(r2.close)
        wait_for(lambda: any(f["event"] == "hello" for f in r2.frames))
        self.assertNotIn("backlog", [f for f in r2.frames if f["event"] == "hello"][0]["data"])


class StaleLabelTests(unittest.TestCase):
    def setUp(self):
        diaglive.reset_for_tests()
        self.sent = []
        diaglive.set_bus(lambda kind, data: self.sent.append(data))
        self.addCleanup(diaglive.reset_for_tests)

    def test_a_late_command_tick_does_not_bring_the_label_back(self):
        diaglive.on_before_tool(run="r", tool="shell")
        diaglive.command_status("r")
        self.assertEqual(self.sent[-1]["phase"], "tool")
        diaglive.on_after_tool_result(run="r", step=1, tool="shell")   # the command returned
        before = len(self.sent)
        diaglive.command_status("r")                                    # the watcher's last tick arrives late
        self.assertEqual(len(self.sent), before)
        self.assertEqual(self.sent[-1]["phase"], "engine")

    def test_no_tick_after_the_run_ended(self):
        diaglive.on_before_tool(run="r", tool="shell")
        diaglive.on_run_end(run="r")
        n = len(self.sent)
        diaglive.command_status("r")
        self.assertEqual(len(self.sent), n)
        self.assertEqual(self.sent[-1]["phase"], "")


class DataFilesTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        p = mock.patch.object(runfiles, "_under_private", lambda path: False)
        p.start()
        self.addCleanup(p.stop)

    def live(self):
        return runfiles.LiveFiles(self.root, runfiles.snapshot(self.root), time.time_ns(), gap=0.0, inline=True)

    def test_a_database_stays_out_of_the_figure_but_is_listed(self):
        lf = self.live()
        (self.root / "app.py").write_text("x = 1\n" * 10)
        (self.root / "scratch.db").write_bytes(b"\0" * 4096)
        r = lf.update(["app.py", "scratch.db"])
        size = (self.root / "app.py").stat().st_size
        self.assertEqual(r["count"], 1)
        self.assertEqual(r["bytes"], size)
        self.assertEqual(r["data_count"], 1)
        self.assertEqual(r["grew_bytes"], size)
        flags = {i["path"]: i["data"] for i in r["items"]}
        self.assertEqual(flags, {"app.py": False, "scratch.db": True})

    def test_a_file_over_a_gigabyte_is_named_in_big(self):
        lf = self.live()
        f = self.root / "out.bin"
        with open(f, "wb") as fh:
            fh.truncate(runfiles.LIVE_BIG_BYTES + 1)   # a sparse file: little real disk is used
        r = lf.update(["out.bin"])
        self.assertEqual(r["big"][0]["path"], "out.bin")
        self.assertEqual(r["count"], 0)
        self.assertEqual(r["grew_bytes"], 0)

    def test_a_small_text_file_is_code_and_a_huge_one_is_data(self):
        self.assertFalse(runfiles.is_data_file("a.py", 1000))
        self.assertTrue(runfiles.is_data_file("a.txt", runfiles.LIVE_DATA_MIN_BYTES))
        self.assertTrue(runfiles.is_data_file("x/Data.SQLITE", 10))


if __name__ == "__main__":
    unittest.main()
