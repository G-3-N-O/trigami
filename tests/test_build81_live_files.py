"""Build 81 (1.18.0): the live list of files a run is making (trigami.runfiles.LiveFiles and its hook in the runner).

Unit tests drive LiveFiles directly in a temp folder; the run tests drive a real agent through the GUI with a scripted stub model (no
network) and read the `files_live` agent events the page receives."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from trigami import runfiles
from trigami.ui.runner import Runner

from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .ui_harness import GuiCase, SseReader, wait_for


class Fix(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.not_private()

    def not_private(self):
        """The temp folder may sit under %LOCALAPPDATA%, which `resolve` refuses on purpose; this test is not about that rule."""
        p = mock.patch.object(runfiles, "_under_private", lambda path: False)
        p.start()
        self.addCleanup(p.stop)

    def live(self, **kw):
        before = runfiles.snapshot(self.root)
        opts = dict(gap=0.0, inline=True)
        opts.update(kw)
        return runfiles.LiveFiles(self.root, before, time.time_ns(), **opts)

    def put(self, rel, text="", *, mode="w", mtime=None):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, mode, encoding="utf-8", newline="") as f:
            f.write(text)
        if mtime is not None:
            os.utime(p, (mtime, mtime))
        return p


class GrowthTests(Fix):
    def test_a_file_written_twice_shows_its_growth_size_and_lines(self):
        lf = self.live()
        self.put("src/executor.py", "x = 1\n" * 100)
        r1 = lf.update(["src/executor.py"])
        self.assertEqual(r1["count"], 1)
        it = r1["items"][0]
        self.assertEqual((it["path"], it["size"], it["lines"], it["grew"]), ("src/executor.py", 600, 100, 600))  # new: grew == size
        self.put("src/executor.py", "y = 2\n" * 200, mode="a")
        r2 = lf.update(["src/executor.py"])
        it = r2["items"][0]
        self.assertEqual((it["size"], it["lines"], it["grew"]), (1800, 300, 1800))
        self.assertEqual((r2["bytes"], r2["grew_bytes"]), (1800, 1800))

    def test_a_file_that_existed_at_the_start_grows_from_its_old_size(self):
        self.put("old.txt", "a" * 500)
        lf = self.live()
        time.sleep(0.02)
        self.put("old.txt", "b" * 300, mode="a")
        r = lf.update(["old.txt"])
        it = r["items"][0]
        self.assertEqual((it["size"], it["grew"]), (800, 300))
        self.assertEqual(r["grew_bytes"], 300)

    def test_files_followed_are_looked_at_again_without_being_named(self):
        lf = self.live()
        self.put("a.py", "1\n")
        lf.update(["a.py"])
        self.put("a.py", "2\n3\n", mode="a")
        r = lf.update()  # no path, no walk: the file already in the list is re-read
        self.assertEqual(r["items"][0]["size"], 6)
        self.assertEqual(r["items"][0]["lines"], 3)

    def test_a_deleted_file_leaves_the_list(self):
        lf = self.live()
        p = self.put("tmp.txt", "x")
        self.assertEqual(lf.update(["tmp.txt"])["count"], 1)
        p.unlink()
        self.assertEqual(lf.update()["count"], 0)

    def test_binary_and_big_files_have_no_line_count(self):
        lf = self.live()
        (self.root / "pic.bin").write_bytes(b"\x89PNG\r\n\x1a\n\0\0\0" + b"x" * 100)
        (self.root / "big.txt").write_bytes(b"line\n" * (runfiles.LIVE_LINE_BYTES // 5 + 10))
        r = lf.update(["pic.bin", "big.txt"])
        by = {i["path"]: i for i in r["items"]}
        self.assertIsNone(by["pic.bin"]["lines"])
        self.assertIsNone(by["big.txt"]["lines"])
        self.assertGreater(by["big.txt"]["size"], runfiles.LIVE_LINE_BYTES)

    def test_line_counts_are_not_redone_when_nothing_changed(self):
        lf = self.live()
        self.put("a.txt", "a\nb\n")
        lf.update(["a.txt"])
        with mock.patch.object(runfiles, "count_lines", side_effect=AssertionError("recounted")):
            lf.update(["a.txt"])  # same size and time: the cached count is used

    def test_count_lines(self):
        self.put("t.txt", "a\nb")
        self.assertEqual(runfiles.count_lines(self.root / "t.txt", 3), 2)
        self.put("n.txt", "a\nb\n")
        self.assertEqual(runfiles.count_lines(self.root / "n.txt", 4), 2)
        self.put("e.txt", "")
        self.assertEqual(runfiles.count_lines(self.root / "e.txt", 0), 0)

    def test_growth_in_the_last_five_minutes_uses_the_clock_it_is_given(self):
        now = [10_000.0]
        lf = self.live(clock=lambda: now[0])
        self.put("a.txt", "x" * 1000)
        self.assertEqual(lf.update(["a.txt"])["recent_bytes"], 1000)
        now[0] += 100
        self.put("a.txt", "x" * 2000, mode="a")
        self.assertEqual(lf.update(["a.txt"])["recent_bytes"], 3000)
        now[0] += 250  # the first 1000 bytes are now older than the window
        r = lf.update(["a.txt"])
        self.assertEqual(r["recent_bytes"], 2000)
        now[0] += 400
        r = lf.update(["a.txt"])
        self.assertEqual(r["recent_bytes"], 0)
        self.assertEqual(r["grew_bytes"], 3000)

    def test_the_last_change_is_the_newest_file_time(self):
        lf = self.live()
        self.put("a.txt", "a", mtime=time.time() - 50)
        self.put("b.txt", "b", mtime=time.time() - 5)
        r = lf.update(["a.txt", "b.txt"])
        self.assertEqual([i["path"] for i in r["items"]], ["b.txt", "a.txt"])
        self.assertEqual(r["last_change"], r["items"][0]["changed"])
        self.assertAlmostEqual(r["last_change"], time.time() - 5, delta=3)
        self.assertEqual(lf.update()["now"], int(time.time()))


class WalkTests(Fix):
    def test_a_shell_made_file_is_found_by_the_walk(self):
        self.put("keep.txt", "was here")
        lf = self.live()
        time.sleep(0.02)
        self.put("made/by/shell.py", "print(1)\n")
        r = lf.update(walk=True)
        self.assertEqual([i["path"] for i in r["items"]], ["made/by/shell.py"])  # keep.txt did not change

    def test_excluded_folders_never_appear(self):
        lf = self.live()
        for rel in ("node_modules/pkg/index.js", ".git/objects/ab", ".scratch/tmp.py", ".venv/lib/x.py", "venv/lib/y.py", "env/z.py",
                    "__pycache__/m.pyc", ".trigami/state.json", "src/__pycache__/n.pyc", "sub/node_modules/q.js"):
            self.put(rel, "x")
        self.put("real.py", "ok\n")
        self.assertEqual([i["path"] for i in lf.update(walk=True)["items"]], ["real.py"])
        # a write tool that names a file in one of those folders does not put it on the list either
        r = lf.update([".scratch/tmp.py", "node_modules/pkg/index.js", ".git/objects/ab", "sub/node_modules/q.js"])
        self.assertEqual([i["path"] for i in r["items"]], ["real.py"])

    def test_names_outside_the_project_and_secret_files_are_left_out(self):
        lf = self.live()
        self.put(".env", "KEY=1")
        self.put("cert.pem", "x")
        self.put("fine.txt", "x")
        outside = self.root.parent / "outside_live_test.txt"
        r = lf.update([".env", "cert.pem", "../outside_live_test.txt", str(outside), "fine.txt"], walk=True)
        self.assertEqual([i["path"] for i in r["items"]], ["fine.txt"])

    def test_the_list_is_capped_and_keeps_the_newest(self):
        lf = self.live()
        base = time.time()
        for n in range(12):
            self.put(f"f{n:02d}.txt", "x", mtime=base - 0.1 * (12 - n))  # f11 is the newest, all inside the start slack
        with mock.patch.object(runfiles, "LIVE_TRACKED", 5):
            r = lf.update(walk=True)
        self.assertEqual(r["count"], 5)
        self.assertTrue(r["capped"])
        self.assertEqual([i["path"] for i in r["items"]], ["f11.txt", "f10.txt", "f09.txt", "f08.txt", "f07.txt"])

    def test_the_event_carries_at_most_100_names_and_says_so(self):
        lf = self.live()
        for n in range(130):
            self.put(f"many/f{n:03d}.txt", "x")
        r = lf.update(walk=True)
        self.assertEqual(r["count"], 130)
        self.assertEqual(len(r["items"]), runfiles.LIVE_EVENT_ROWS)
        self.assertTrue(r["capped"])

    def test_the_walk_stops_at_the_file_limit(self):
        lf = self.live()
        for n in range(30):
            self.put(f"d/f{n}.txt", "x")
        with mock.patch.object(runfiles.evidence, "SNAPSHOT_FILE_LIMIT", 10):
            r = lf.update(walk=True)
        self.assertLessEqual(r["count"], 10)

    def test_the_payload_has_only_numbers_and_relative_names(self):
        lf = self.live()
        secret = "SECRET-CONTENT-MARKER-91ac"
        self.put("a/b.txt", secret * 5)
        r = lf.update(walk=True)
        self.assertNotIn(secret, json.dumps(r))
        self.assertNotIn(str(self.root), json.dumps(r))
        self.assertEqual(set(r), {"count", "bytes", "grew_bytes", "recent_bytes", "last_change", "now", "items", "capped", "data_count", "data_bytes", "big"})
        for it in r["items"]:
            self.assertEqual(set(it), {"path", "size", "lines", "grew", "changed", "data"})
            self.assertFalse(os.path.isabs(it["path"]))


class ThrottleTests(Fix):
    def test_requests_in_a_burst_make_one_update_now_and_one_later(self):
        got = []
        lf = self.live(gap=1.0, inline=False, publish=got.append)
        self.put("a.txt", "a")
        for _ in range(25):
            lf.request("a.txt")
        wait_for(lambda: len(got) >= 1, 3)
        self.put("a.txt", "b" * 40, mode="a")
        lf.request("a.txt")  # inside the gap: folded into the update that runs when the gap is over
        wait_for(lambda: len(got) >= 2, 3)
        time.sleep(1.6)
        lf.stop()
        self.assertEqual(lf.updates, 2)
        self.assertEqual(got[-1]["items"][0]["size"], 41)

    def test_an_update_that_is_still_running_is_not_started_twice(self):
        started, release = threading.Event(), threading.Event()
        lf = self.live(gap=0.0, inline=False)
        orig = lf.update

        def slow(paths=(), walk=False):
            started.set()
            release.wait(5)
            return orig(paths, walk)

        lf.update = slow
        calls = []
        lf.publish = calls.append
        lf.request("a.txt")
        self.assertTrue(started.wait(3))
        for _ in range(10):
            lf.request("b.txt")  # while the first is running these only note what to look at
        self.assertEqual(sum(1 for t in threading.enumerate() if t.name == "trigami-live-files"), 1)
        release.set()
        wait_for(lambda: len(calls) >= 1, 3)
        lf.stop()

    def test_nothing_is_published_after_stop(self):
        got = []
        lf = self.live(gap=0.3, inline=False, publish=got.append)
        self.put("a.txt", "a")
        lf.request("a.txt")
        wait_for(lambda: len(got) == 1, 3)
        lf.request("a.txt")  # waits for the gap
        lf.stop()
        time.sleep(0.6)
        self.assertEqual(len(got), 1)
        lf.request("a.txt")
        time.sleep(0.2)
        self.assertEqual(len(got), 1)


class RequestRulesTests(unittest.TestCase):
    def test_which_tool_calls_ask_for_an_update(self):
        f = runfiles.live_request_for
        self.assertEqual(f("write_file", {"path": "a.py", "content": "x"}, "ok"), ("a.py", False))
        self.assertEqual(f("edit_file", {"file_path": "b.py"}, "ok"), ("b.py", False))
        self.assertEqual(f("shell", {"command": "ls"}, "ok"), ("", True))
        self.assertEqual(f("shell", {"command": "false"}, "error"), ("", True))  # a failed command may still have written something
        self.assertIsNone(f("read_file", {"path": "a.py"}, "ok"))
        self.assertIsNone(f("plan", {"action": "set"}, "ok"))
        self.assertIsNone(f("web_search", {"query": "x"}, "ok"))
        self.assertIsNone(f("write_file", {"path": "a.py"}, "invalid"))
        self.assertIsNone(f("write_file", {"path": "a.py"}, "denied"))
        self.assertIsNone(f("remote_write_file", {"path": "a.py"}, "ok"))


class RunTests(GuiCase):
    """A real agent, a scripted stub model: the page gets `files_live` events as the run goes."""

    def setUp(self):
        p = mock.patch.object(Runner, "LIVE_FILES_GAP", 0.0)
        p.start()
        self.addCleanup(p.stop)
        q = mock.patch.object(runfiles, "_under_private", lambda path: False)  # the temp folder may sit under %LOCALAPPDATA%
        q.start()
        self.addCleanup(q.stop)
        super().setUp()
        self.reader = SseReader(self.inst)
        self.addCleanup(self.reader.close)
        wait_for(lambda: self.reader.events("hello"))

    def live_events(self):
        return [f["data"]["data"] for f in self.reader.events("agent") if f["data"].get("kind") == "files_live"]

    def finish(self):
        wait_for(lambda: any(e["data"]["status"] == "done" for e in self.reader.events("run_end")), timeout=40)

    @staticmethod
    def fake_shell_run(toolbox, args, *, unsandboxed=False):
        """Stands in for running a command (PowerShell does not start inside the test sandbox): makes one real file and a file in each
        folder the list must ignore, exactly where a command run in the project folder would."""
        root = Path(toolbox.root)
        for d in ("node_modules", ".venv", ".scratch"):
            (root / d).mkdir(exist_ok=True)
            (root / d / "z.txt").write_text("x", encoding="utf-8")
        (root / "made_by_shell.txt").write_text("hello", encoding="utf-8")
        return "exit code 0"

    def test_writes_and_a_shell_command_show_up_while_the_run_works(self):
        from trigami.tools import Toolbox
        patch = mock.patch.object(Toolbox, "_shell_run", RunTests.fake_shell_run)
        patch.start()
        self.addCleanup(patch.stop)
        marker = "UNIQUE-FILE-BODY-7731"
        shell = "make the files"  # what the command does is done by the stand-in below
        self.stub.queue(
            OPENAI_PATH,
            oa_calls(("w1", "write_file", {"path": "pkg/executor.py", "content": ("# " + marker + "\n") + "a = 1\n" * 50})),
            oa_calls(("w2", "write_file", {"path": "pkg/executor.py", "content": "b = 2\n" * 100, "append": True})),
            oa_calls(("s1", "shell", {"command": shell})),
            oa_text("Done."),
            oa_text("Done."),
            oa_text("Done."),
        )
        self.run_task("write some files")
        # the shell command is not on the allowlist: approve its card the way the page does
        cid = wait_for(lambda: next(iter(f["data"]["id"] for f in self.reader.events("confirm")), None), 30)
        self.assertEqual(self.c.post("/api/confirm", {"id": cid, "approved": True})[0], 200)
        self.finish()
        wait_for(lambda: len(self.live_events()) >= 3, 10)
        evs = self.live_events()
        # after the first write: one new file
        first = next(e for e in evs if e["count"] >= 1)
        self.assertEqual(first["items"][0]["path"], "pkg/executor.py")
        # after the append the same file is bigger and keeps counting from zero (new file: grew equals size)
        grown = [e for e in evs if e["items"] and e["items"][0]["path"] == "pkg/executor.py" and e["items"][0]["size"] > first["items"][0]["size"]]
        self.assertTrue(grown, evs)
        self.assertEqual(grown[0]["items"][0]["grew"], grown[0]["items"][0]["size"])
        self.assertGreater(grown[0]["items"][0]["lines"], 100)
        # after the shell command the file it made is there; the excluded folders are not
        last = evs[-1]
        paths = [i["path"] for i in last["items"]]
        self.assertIn("made_by_shell.txt", paths)
        self.assertIn("pkg/executor.py", paths)
        for bad in ("node_modules/z.txt", ".venv/z.txt", ".scratch/z.txt"):
            self.assertNotIn(bad, paths)
        # numbers and names only: no file body, no absolute path
        blob = json.dumps(evs)
        self.assertNotIn(marker, blob)
        self.assertNotIn(str(self.ws), blob)
        # the end-of-run list is still there, from the run_end event
        end = [e["data"] for e in self.reader.events("run_end")][-1]
        self.assertIn("pkg/executor.py", [i["path"] for i in (end.get("files") or {}).get("items", [])])

    def test_a_run_that_only_reads_sends_no_live_files_event(self):
        self.stub.queue(OPENAI_PATH, oa_calls(("r1", "read_file", {"path": "a.txt"})), oa_text("Done."))
        self.run_task("read it")
        self.finish()
        time.sleep(0.3)
        self.assertEqual(self.live_events(), [])

    def test_nothing_is_sent_after_the_run_ends(self):
        self.stub.queue(OPENAI_PATH, oa_calls(("w1", "write_file", {"path": "n.txt", "content": "hi"})), oa_text("Done."), oa_text("Done."), oa_text("Done."))
        self.run_task("write")
        self.finish()
        time.sleep(0.3)
        n = len(self.live_events())
        self.assertGreaterEqual(n, 1)
        (self.ws / "late.txt").write_text("late", encoding="utf-8")
        time.sleep(0.5)
        self.assertEqual(len(self.live_events()), n)


if __name__ == "__main__":
    unittest.main()
