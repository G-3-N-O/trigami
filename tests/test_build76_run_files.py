"""Build 76 (item 142 b, c): the files a run made are saved with its chat turn, and their download links resolve against the run's own project."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from trigami import history
from trigami.history import add_turn, clean_files, new_record
from trigami.ui import api, projectfiles_api, runfiles_api
from trigami.ui.store import ApiError

PID_A = "aaaaaaaaaaaa"
PID_B = "bbbbbbbbbbbb"


def _files(project=PID_A):
    return {"root": "C:/p/a", "items": [{"path": "out/Essay.docx", "name": "Essay.docx", "size": 10, "mtime": 5.5, "open": False},
                                         {"path": "x.pdf", "name": "x.pdf", "size": 3, "mtime": 6.0, "open": True}],
            "more": 2, "complete": False, "project": project}


class TestSavedFiles(unittest.TestCase):
    def test_files_are_saved_with_the_turn(self):
        rec = new_record("m", "w")
        add_turn(rec, "t", "f", "done", 1, ["write_file"], files=_files())
        self.assertEqual(rec["turns"][0]["files"], _files())

    def test_no_files_no_field(self):
        rec = new_record("m", "w")
        add_turn(rec, "t", "f", "done", 1, [], files=None)
        add_turn(rec, "t", "f", "done", 1, [], files={"root": "r", "items": []})
        self.assertNotIn("files", rec["turns"][0])
        self.assertNotIn("files", rec["turns"][1])

    def test_junk_is_dropped_and_rows_are_bounded(self):
        raw = {"root": "r" * 900, "items": [{"path": "a" * 900, "name": "n", "size": "big", "mtime": None}, {"path": 5}, "x"] + [{"path": "f%d" % i} for i in range(200)],
               "more": -3, "project": "../../etc"}
        got = clean_files(raw)
        self.assertEqual(len(got["items"]), history.MAX_FILE_ROWS)
        self.assertEqual(len(got["items"][0]["path"]), history.MAX_CALL_PATH)
        self.assertEqual(got["items"][0]["size"], 0)
        self.assertEqual(got["more"], 0)
        self.assertEqual(len(got["root"]), 500)
        self.assertNotIn("project", got)  # not a project id

    def test_a_reload_keeps_the_files(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("TRIGAMI_TEST_TMP") or None) as d:
            store = history.HistoryStore(Path(d))
            rec = new_record("m", "w")
            add_turn(rec, "t", "f", "done", 1, ["write_file"], files=_files())
            store.save(rec)
            self.assertEqual(store.load(rec["id"])["turns"][0]["files"], _files())

    def test_the_chat_view_carries_files_and_call_paths(self):
        rec = new_record("m", "w")
        add_turn(rec, "t", "f", "done", 1, ["write_file"], call_paths=["a.txt"], files=_files())
        view = api._chat_view(rec)["turns"][0]
        self.assertEqual(view["files"], _files())
        self.assertEqual(view["call_paths"], ["a.txt"])
        old = new_record("m", "w")
        add_turn(old, "t", "f", "done", 1, ["write_file"])
        v2 = api._chat_view(old)["turns"][0]
        self.assertIsNone(v2["files"])
        self.assertEqual(v2["call_paths"], [])


class TestDownloadAcrossProjects(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TRIGAMI_TEST_TMP") or None)
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name).resolve()
        self.a, self.b, self.home = base / "a", base / "b", base / "home"
        for p in (self.a, self.b, self.home):
            p.mkdir()
        (self.a / "Essay.txt").write_bytes(b"from A")
        (self.b / "Essay.txt").write_bytes(b"from B")
        (base / "outside.txt").write_bytes(b"outside")
        projs = {PID_A: {"id": PID_A, "path": str(self.a)}, PID_B: {"id": PID_B, "path": str(self.b)}}
        # the current project is B (the person switched after the run in A)
        self.app = SimpleNamespace(workspace=self.b, home=self.home, registry_path=lambda: None,
                                   projects=SimpleNamespace(get=lambda pid: projs.get(pid)))
        projectfiles_api._GUARDS.clear()

    def get(self, rel, project=None):
        q = {"path": rel}
        if project is not None:
            q["project"] = project
        return runfiles_api.get_download(self.app, api.Request("GET", "/api/files/download", q))

    def test_no_project_means_the_current_one_as_before(self):
        self.assertEqual(self.get("Essay.txt").data, b"from B")

    def test_the_runs_own_project_is_used(self):
        self.assertEqual(self.get("Essay.txt", PID_A).data, b"from A")

    def test_unknown_or_malformed_project_is_refused(self):
        for bad in ("cccccccccccc", "../a", "A" * 12, "x", PID_A + "0"):
            with self.assertRaises(ApiError) as cm:
                self.get("Essay.txt", bad)
            self.assertEqual(cm.exception.status, 404, bad)

    def test_the_path_checks_still_hold_in_the_other_project(self):
        for rel in ("../outside.txt", "..\\outside.txt", str(self.a.parent / "outside.txt"), ".env", ".git/config", "nul"):
            with self.assertRaises(ApiError) as cm:
                self.get(rel, PID_A)
            self.assertEqual(cm.exception.status, 404, rel)

    def test_the_link_in_the_page_carries_the_project(self):
        import json, subprocess, shutil
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        js = Path(runfiles_api.__file__).parent / "static" / "runfiles.js"
        code = ("const R=require(%s);console.log(JSON.stringify([R.url('a b.pdf',false,'%s'),R.url('a.pdf',true),R.url('a.pdf',false,'../x')]))"
                % (json.dumps(str(js)), PID_A))
        out = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=30).stdout
        self.assertEqual(json.loads(out), ["/api/files/download?path=a%20b.pdf&project=" + PID_A,
                                           "/api/files/download?path=a.pdf&inline=1", "/api/files/download?path=a.pdf"])


if __name__ == "__main__":
    unittest.main()
