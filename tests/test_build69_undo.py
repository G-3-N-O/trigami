"""Build 69 (package B3): undo for ordinary chat runs. No model is called; the store lives in a temporary config home."""
import os
import re
import shutil
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from trigami import hooks, undo
from trigami.guard import IS_WINDOWS
from trigami.tools import Toolbox
from trigami.ui import api
from trigami.ui.store import ApiError
from trigami.ui import undo_api


def shell_write(name: str, text: str) -> dict:
    if IS_WINDOWS:
        return {"command": f"Set-Content -Path '{name}' -Value '{text}' -NoNewline"}
    return {"command": f"printf '%s' '{text}' > '{name}'"}


def shell_delete(name: str) -> dict:
    return {"command": f"Remove-Item '{name}'" if IS_WINDOWS else f"rm '{name}'"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="b69undo-")).resolve()
        self.home = self.tmp / "home"
        self.root = self.tmp / "proj"
        self.home.mkdir()
        self.root.mkdir()
        self._env = mock.patch.dict(os.environ, {"TRIGAMI_HOME": str(self.home)})
        self._env.start()
        self.addCleanup(self._env.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.tb = Toolbox(self.root, shell_timeout=150.0)
        self.tb.quiet_seconds = 150.0  # starting PowerShell can take well over the product's 30 seconds when every core is busy
        self.runs = []
        self.addCleanup(self._end_all)

    def sh(self, args):
        """Run a shell command through the toolbox. On a machine with every core busy, PowerShell sometimes dies at start-up
        (seen: "exit code 15", no output, for a command that cannot fail); that is the machine, not the code under test, so a
        command that ended that way without printing anything is run again (up to four times). Every command here is safe to repeat."""
        out = ""
        for _try in range(4):
            out = self.tb.shell(args)
            if not re.fullmatch(r"exit code (?!0)\d+\s*", out):
                break
            time.sleep(2)
        return out

    def _end_all(self):
        for r in list(self.runs):
            undo.on_run_end(run=r)

    def start(self, run="run1"):
        undo.on_run_start(run=run, task="t")
        self.runs.append(run)
        return run

    def end(self, run="run1"):
        undo.on_run_end(run=run, status="done", steps=1)
        self.runs.remove(run)

    def write(self, rel, text, **kw):
        out = self.tb.write_file({"path": rel, "content": text, **kw})
        self.assertFalse(out.startswith("error"), out)

    def read(self, rel):
        return (self.root / rel).read_text(encoding="utf-8")

    def view(self):
        return types.SimpleNamespace(workspace=self.root, run_id=None, home=self.home)

    def req(self, method, path, query=None, body=None):
        return api.Request(method, path, query or {}, body)


class UndoWriteTests(Base):
    def test_write_then_undo(self):
        (self.root / "a.txt").write_text("old", encoding="utf-8")
        self.tb._seen.clear()
        self.start()
        self.tb.read_file({"path": "a.txt"})
        self.write("a.txt", "new")
        self.end()
        self.assertEqual(self.read("a.txt"), "new")
        res = undo.undo_run(self.root, "run1")
        self.assertEqual(res["restored"], ["a.txt"])
        self.assertEqual(self.read("a.txt"), "old")

    def test_create_then_undo_removes_it_and_its_new_folder(self):
        self.start()
        self.write("sub/deep/new.txt", "hello")
        self.end()
        res = undo.undo_run(self.root, "run1")
        self.assertEqual(res["removed"], ["sub/deep/new.txt"])
        self.assertFalse((self.root / "sub").exists())

    def test_append_is_undone_too(self):
        (self.root / "log.txt").write_text("one\n", encoding="utf-8")
        self.start()
        self.tb.read_file({"path": "log.txt"})
        self.write("log.txt", "two\n", append=True)
        self.end()
        undo.undo_run(self.root, "run1")
        self.assertEqual(self.read("log.txt"), "one\n")

    def test_the_earliest_copy_wins_when_a_file_is_written_twice(self):
        (self.root / "a.txt").write_text("v0", encoding="utf-8")
        self.start()
        self.tb.read_file({"path": "a.txt"})
        self.write("a.txt", "v1")
        self.write("a.txt", "v2")
        self.end()
        undo.undo_run(self.root, "run1")
        self.assertEqual(self.read("a.txt"), "v0")

    def test_no_run_means_nothing_is_saved_and_the_write_is_unchanged(self):
        self.write("x.txt", "hi")
        self.assertFalse((self.home / "undo").exists())
        self.assertEqual(self.read("x.txt"), "hi")


class UndoShellTests(Base):
    def test_a_shell_command_that_changes_and_creates_files(self):
        (self.root / "keep.txt").write_text("orig", encoding="utf-8")
        (self.root / "gone.txt").write_text("bye", encoding="utf-8")
        time.sleep(0.05)
        self.start()
        self.sh(shell_write("keep.txt", "changed"))
        self.sh(shell_write("made.txt", "made"))
        self.sh(shell_delete("gone.txt"))
        self.end()
        self.assertEqual(self.read("keep.txt").strip(), "changed")
        res = undo.undo_run(self.root, "run1")
        self.assertEqual(self.read("keep.txt"), "orig")
        self.assertEqual(self.read("gone.txt"), "bye")
        self.assertFalse((self.root / "made.txt").exists())
        self.assertEqual(sorted(res["restored"]), ["gone.txt", "keep.txt"])

    def test_skipped_folders_are_not_saved(self):
        (self.root / "node_modules").mkdir()
        (self.root / "node_modules" / "m.js").write_text("x", encoding="utf-8")
        (self.root / ".git").mkdir()
        (self.root / ".git" / "HEAD").write_text("ref", encoding="utf-8")
        self.start()
        out = self.sh(shell_write("a.txt", "1"))
        self.assertTrue(out.startswith("exit code 0"), out)  # the command itself ran
        self.end()
        man = undo._Store(self.root).load("run1")
        self.assertEqual(list(man["files"]), ["a.txt"])

    def test_a_broken_store_never_changes_what_a_command_returns(self):
        self.start()
        with mock.patch.object(undo, "scan", side_effect=RuntimeError("boom")):
            out = self.sh({"command": "echo hi"})
        self.assertTrue(out.startswith("exit code 0"), out)
        with mock.patch.object(undo, "_Store", side_effect=RuntimeError("boom")):
            self.write("w.txt", "still written")
        self.assertEqual(self.read("w.txt"), "still written")


class LaterEditsTests(Base):
    def make(self):
        (self.root / "a.txt").write_text("old", encoding="utf-8")
        (self.root / "b.txt").write_text("b-old", encoding="utf-8")
        self.start()
        self.tb.read_file({"path": "a.txt"})
        self.tb.read_file({"path": "b.txt"})
        self.write("a.txt", "run")
        self.write("b.txt", "run-b")
        self.end()

    def test_a_manual_edit_after_the_run_is_kept(self):
        self.make()
        (self.root / "a.txt").write_text("mine", encoding="utf-8")
        res = undo.undo_run(self.root, "run1")
        self.assertEqual(res["kept"], ["a.txt"])
        self.assertEqual(self.read("a.txt"), "mine")
        self.assertEqual(self.read("b.txt"), "b-old")

    def test_also_undo_my_later_changes(self):
        self.make()
        (self.root / "a.txt").write_text("mine", encoding="utf-8")
        undo.undo_run(self.root, "run1", also_later=True)
        self.assertEqual(self.read("a.txt"), "old")

    def test_a_created_file_the_user_changed_is_not_deleted(self):
        self.start()
        self.write("n.txt", "run")
        self.end()
        (self.root / "n.txt").write_text("user", encoding="utf-8")
        res = undo.undo_run(self.root, "run1")
        self.assertEqual(res["kept"], ["n.txt"])
        self.assertTrue((self.root / "n.txt").exists())

    def test_undo_one_file(self):
        self.make()
        res = undo.undo_run(self.root, "run1", ["b.txt"])
        self.assertEqual(res["restored"], ["b.txt"])
        self.assertEqual(self.read("a.txt"), "run")
        with self.assertRaises(undo.UndoError):
            undo.undo_run(self.root, "run1", ["zzz.txt"])


class UndoOfUndoTests(Base):
    def test_undo_of_undo_once(self):
        (self.root / "a.txt").write_text("old", encoding="utf-8")
        self.start()
        self.tb.read_file({"path": "a.txt"})
        self.write("a.txt", "run")
        self.write("c.txt", "created")
        self.end()
        first = undo.undo_run(self.root, "run1")
        self.assertEqual(self.read("a.txt"), "old")
        self.assertFalse((self.root / "c.txt").exists())
        with self.assertRaises(undo.UndoError):
            undo.undo_run(self.root, "run1")  # already undone
        second = undo.undo_run(self.root, first["undo_run"])
        self.assertEqual(self.read("a.txt"), "run")
        self.assertEqual(self.read("c.txt"), "created")
        self.assertTrue(second["undo_run"])
        with self.assertRaises(undo.UndoError):
            undo.undo_run(self.root, second["undo_run"])  # only once


class CapAndPruneTests(Base):
    def test_a_file_over_the_cap_is_not_saved_and_never_touched(self):
        big = self.root / "big.bin"
        big.write_bytes(b"A" * 2000)
        self.start()
        with mock.patch.object(undo, "FILE_CAP", 1000):
            self.tb.read_file({"path": "big.bin"}) if False else None
            self.tb._seen.clear()
            undo.before_write(self.root, big)
            big.write_bytes(b"B" * 2000)
        self.end()
        info = undo.list_changes(self.root, "run1")
        self.assertFalse(info["files"][0]["undoable"])
        res = undo.undo_run(self.root, "run1")
        self.assertEqual(big.read_bytes(), b"B" * 2000)
        self.assertTrue(res["skipped"])

    def test_the_run_cap_stops_copying(self):
        for i in range(3):
            (self.root / f"f{i}.txt").write_text("x" * 600 + str(i), encoding="utf-8")
        self.start()
        with mock.patch.object(undo, "RUN_CAP", 1000):
            for i in range(3):
                undo.before_write(self.root, self.root / f"f{i}.txt")
        self.end()
        man = undo._Store(self.root).load("run1")
        states = [e["before"] for e in man["files"].values()]
        self.assertEqual(states.count(undo.UNSAVED), 2)
        self.assertTrue(man["partial"])

    def test_old_runs_are_pruned_oldest_first_and_unused_blobs_go(self):
        store = undo._Store(self.root)
        with mock.patch.object(undo, "KEEP_RUNS", 3):
            for i in range(6):
                (self.root / "a.txt").write_text(f"v{i}", encoding="utf-8")
                rid = f"r{i}"
                undo.on_run_start(run=rid)
                undo.before_write(self.root, self.root / "a.txt")
                (self.root / "a.txt").write_text(f"w{i}", encoding="utf-8")
                undo.on_run_end(run=rid)
                time.sleep(0.02)
        self.assertEqual([r for r, _ in store.manifests()], ["r3", "r4", "r5"])

    def test_the_project_cap_drops_unreferenced_blobs_then_old_runs(self):
        store = undo._Store(self.root)
        (self.root / "a.txt").write_text("a" * 500, encoding="utf-8")
        undo.on_run_start(run="r0")
        undo.before_write(self.root, self.root / "a.txt")
        (self.root / "a.txt").write_text("b" * 500, encoding="utf-8")
        undo.on_run_end(run="r0")
        time.sleep(0.02)
        undo.on_run_start(run="r1")
        undo.before_write(self.root, self.root / "a.txt")
        (self.root / "a.txt").write_text("c" * 500, encoding="utf-8")
        with mock.patch.object(undo, "PROJECT_CAP", 600):
            undo.on_run_end(run="r1")
        self.assertEqual([r for r, _ in store.manifests()], ["r1"])
        undo.undo_run(self.root, "r1")  # r1's pre-image was r0's end state: pruning r0 must not have taken that copy
        self.assertEqual((self.root / "a.txt").read_text(encoding="utf-8"), "b" * 500)
        total = sum(p.stat().st_size for p in store.blobs.glob("*/*"))
        self.assertLessEqual(total, 600 + 500)

    def test_the_store_is_outside_the_project(self):
        self.start()
        self.write("a.txt", "1")
        self.end()
        self.assertTrue(str(undo.store_dir(self.root)).startswith(str(self.home)))
        self.assertFalse(any(str(p).startswith(str(self.root / "undo")) for p in self.root.rglob("*")))


class BaselineAndNestingTests(Base):
    def test_an_unfinished_baseline_never_makes_an_existing_file_look_new(self):
        for i in range(10):
            (self.root / f"f{i}.txt").write_text(f"v{i}", encoding="utf-8")
        self.start()
        with mock.patch.object(undo, "SCAN_LIMIT", 3):
            undo.before_shell(self.root)
        self.sh(shell_write("extra.txt", "x"))
        self.end()
        undo.undo_run(self.root, "run1")
        for i in range(10):
            self.assertEqual(self.read(f"f{i}.txt"), f"v{i}")

    def test_a_nested_run_does_not_cut_off_the_outer_one(self):
        (self.root / "a.txt").write_text("old", encoding="utf-8")
        self.start("outer")
        self.tb.read_file({"path": "a.txt"})
        self.write("a.txt", "outer-wrote")
        undo.on_run_start(run="inner")
        self.write("in.txt", "inner")
        undo.on_run_end(run="inner")
        self.write("b.txt", "outer-again")
        self.end("outer")
        self.assertEqual(sorted(undo._Store(self.root).load("outer")["files"]), ["a.txt", "b.txt"])
        undo.undo_run(self.root, "outer")
        self.assertEqual(self.read("a.txt"), "old")

    def test_the_same_run_id_started_twice_keeps_one_record(self):
        self.start("same")
        self.write("a.txt", "1")
        undo.on_run_start(run="same")
        self.write("b.txt", "2")
        undo.on_run_end(run="same")
        self.write("c.txt", "3")
        self.end("same")
        self.assertEqual(sorted(undo._Store(self.root).load("same")["files"]), ["a.txt", "b.txt", "c.txt"])


class SafetyTests(Base):
    def forge(self, files, root=None, run="evil"):
        store = undo._Store(self.root)
        store.save(run, {"run": run, "root": root or undo._norm(self.root), "files": files, "dirs": [], "kind": "run", "finished": True})
        return run

    def test_paths_outside_the_project_are_refused(self):
        outside = self.tmp / "outside.txt"
        outside.write_text("keep", encoding="utf-8")
        blob = b"owned"
        store = undo._Store(self.root)
        digest = undo._sha(blob)
        store.put(digest, blob)
        for bad in ("../outside.txt", "..\\outside.txt", str(outside), "C:/Windows/x.txt", "/etc/passwd", "a/../../outside.txt", "//server/share/x", "a.txt:stream", "C:x"):
            run = self.forge({bad: {"before": digest, "left": None}})
            res = undo.undo_run(self.root, run)
            self.assertEqual(res["restored"], [], bad)
        self.assertEqual(outside.read_text(encoding="utf-8"), "keep")

    def test_git_and_protected_files_are_untouched(self):
        (self.root / ".git").mkdir()
        (self.root / ".git" / "config").write_text("[core]", encoding="utf-8")
        (self.root / ".env").write_text("SECRET=1", encoding="utf-8")
        (self.root / ".vscode").mkdir()
        (self.root / ".vscode" / "tasks.json").write_text("{}", encoding="utf-8")
        blob = b"owned"
        digest = undo._sha(blob)
        undo._Store(self.root).put(digest, blob)
        run = self.forge({".git/config": {"before": digest, "left": None}, ".env": {"before": digest, "left": None},
                          ".vscode/tasks.json": {"before": digest, "left": None}, "sub/.git/hooks/x": {"before": digest, "left": None},
                          ".git/new": {"before": undo.ABSENT, "left": None}})
        (self.root / ".git" / "new").write_text("n", encoding="utf-8")
        res = undo.undo_run(self.root, run)
        self.assertEqual(res["restored"] + res["removed"], [])
        self.assertEqual((self.root / ".git" / "config").read_text(encoding="utf-8"), "[core]")
        self.assertEqual((self.root / ".env").read_text(encoding="utf-8"), "SECRET=1")
        self.assertTrue((self.root / ".git" / "new").exists())

    def test_git_is_not_recorded_during_a_run(self):
        (self.root / ".git").mkdir()
        (self.root / ".git" / "HEAD").write_text("ref: a", encoding="utf-8")
        self.start()
        undo.before_write(self.root, self.root / ".git" / "HEAD")
        self.sh(shell_write(".git/HEAD", "ref: b"))
        self.end()
        self.assertIsNone(undo._Store(self.root).load("run1"))

    def test_a_manifest_for_another_folder_is_refused(self):
        run = self.forge({"a.txt": {"before": undo.ABSENT, "left": None}}, root="c:\\somewhere\\else")
        with self.assertRaises(undo.UndoError):
            undo.undo_run(self.root, run)

    def test_a_bad_run_id_is_refused(self):
        for bad in ("../x", "a/b", "", "x" * 65, "a b"):
            with self.assertRaises(undo.UndoError):
                undo.undo_run(self.root, bad)

    def test_a_tampered_blob_is_not_written(self):
        (self.root / "a.txt").write_text("old", encoding="utf-8")
        self.start()
        self.tb.read_file({"path": "a.txt"})
        self.write("a.txt", "new")
        self.end()
        man = undo._Store(self.root).load("run1")
        bp = undo._Store(self.root).blob_path(man["files"]["a.txt"]["before"])
        bp.write_bytes(b"tampered")
        res = undo.undo_run(self.root, "run1")
        self.assertEqual(self.read("a.txt"), "new")
        self.assertTrue(res["skipped"])

    @unittest.skipUnless(hasattr(os, "symlink"), "needs symlinks")
    def test_a_link_in_the_way_is_refused(self):
        outside = self.tmp / "out"
        outside.mkdir()
        try:
            os.symlink(outside, self.root / "lnk", target_is_directory=True)
        except OSError:
            self.skipTest("no symlink right")
        blob = b"owned"
        digest = undo._sha(blob)
        undo._Store(self.root).put(digest, blob)
        run = self.forge({"lnk/x.txt": {"before": digest, "left": None}})
        res = undo.undo_run(self.root, run)
        self.assertEqual(res["restored"], [])
        self.assertFalse((outside / "x.txt").exists())


class RouteTests(Base):
    def test_routes_are_local_only_and_registered(self):
        mine = [(m, p.pattern, fn) for m, p, fn, _n in api.ROUTES if p.pattern.startswith("/api/undo/")]
        self.assertEqual(sorted(p for _m, p, _f in mine), ["/api/undo/changes", "/api/undo/diff", "/api/undo/file", "/api/undo/last", "/api/undo/run"])
        for entry in undo_api.ROUTES:
            self.assertEqual(len(entry), 3, "no flags: no remote_ok")

    def test_a_remote_client_is_refused_every_route(self):
        app = types.SimpleNamespace(home=None, bind_host="127.0.0.1", workspace=self.root, run_id=None)
        with mock.patch("trigami.ui.console_link.request_is_remote", lambda: True), \
                mock.patch("trigami.ui.localaccess.switch_on", lambda a: True), \
                mock.patch("trigami.ui.console_link.request_on_home_network", lambda: True), \
                mock.patch("trigami.ui.localaccess._default_audit", lambda *a, **k: None):
            # build 73: a home device is trusted for the acts (POST) and for the two list reads in HOME_READS; the diff text is not
            # a listed read, so a GET of it stays refused
            with mock.patch("trigami.ui.console_link.request_method", lambda: "GET"):
                with self.assertRaises(ApiError) as cm:
                    api.dispatch(app, api.Request("GET", "/api/undo/diff", {"run": "x"}, {"run": "x"}))
                self.assertEqual(cm.exception.status, 403)
            with mock.patch("trigami.ui.console_link.request_on_home_network", lambda: False):  # a proxy or another network
                for method, path in (("GET", "/api/undo/last"), ("GET", "/api/undo/changes"), ("GET", "/api/undo/diff"),
                                     ("POST", "/api/undo/run"), ("POST", "/api/undo/file")):
                    with mock.patch("trigami.ui.console_link.request_method", lambda m=method: m):
                        with self.assertRaises(ApiError) as cm:
                            api.dispatch(app, api.Request(method, path, {"run": "x"}, {"run": "x"}))
                    self.assertEqual(cm.exception.status, 403, path)

    def test_end_to_end_through_the_routes(self):
        (self.root / "a.txt").write_text("old", encoding="utf-8")
        self.start("abc123")
        self.tb.read_file({"path": "a.txt"})
        self.write("a.txt", "new\nline")
        self.write("b.txt", "fresh")
        self.end("abc123")
        app = types.SimpleNamespace(home=None, bind_host="127.0.0.1", workspace=self.root, run_id=None)
        with mock.patch("trigami.ui.console_link.request_is_remote", lambda: False):
            st, ch = api.dispatch(app, self.req("GET", "/api/undo/changes", {"run": "abc123"}))
            self.assertEqual({f["path"] for f in ch["files"]}, {"a.txt", "b.txt"})
            st, df = api.dispatch(app, self.req("GET", "/api/undo/diff", {"run": "abc123", "path": "a.txt"}))
            self.assertIn("+new", df["files"][0]["diff"])
            app.run_id = "busy"
            with self.assertRaises(ApiError) as cm:
                api.dispatch(app, self.req("POST", "/api/undo/run", body={"run": "abc123"}))
            self.assertEqual(cm.exception.status, 409)
            app.run_id = None
            st, one = api.dispatch(app, self.req("POST", "/api/undo/file", body={"run": "abc123", "path": "b.txt"}))
            self.assertEqual(one["removed"], ["b.txt"])
            st, allr = api.dispatch(app, self.req("POST", "/api/undo/run", body={"run": "abc123", "also_later": False}))
            self.assertEqual(self.read("a.txt"), "old")
            with self.assertRaises(ApiError):
                api.dispatch(app, self.req("POST", "/api/undo/run", body={"run": "../x"}))

    def test_the_note_says_remote_machines_are_not_covered(self):
        self.assertIn("other machines", undo_api.NOT_COVERED)


class CostTests(Base):
    def test_a_large_project_baseline_is_reused_by_the_next_run(self):
        for i in range(600):
            d = self.root / f"d{i % 20}"
            d.mkdir(exist_ok=True)
            (d / f"f{i}.txt").write_text(f"file {i}\n" * 5, encoding="utf-8")
        self.start("r1")
        t0 = time.monotonic()
        self.sh(shell_write("one.txt", "1"))
        first = time.monotonic() - t0
        self.end("r1")
        store = undo._Store(self.root)
        blobs_first = len(list(store.blobs.glob("*/*")))
        self.start("r2")
        with mock.patch.object(undo, "_save_blob", wraps=undo._save_blob) as sb:
            self.sh(shell_write("two.txt", "2"))
        self.end("r2")
        self.assertLessEqual(sb.call_count, 1, "the second run copies only what is new since the first (the file the first run made)")
        self.assertGreaterEqual(blobs_first, 600)
        self.assertLess(first, 60)


if __name__ == "__main__":
    unittest.main()
