"""Regression tests for the second code review: races, wrong-project and data-loss fixes."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import integrity
from trigami.ui.api import ApiError
from trigami.ui.projects import ProjectStore
from trigami.ui.store import GuiConfig

from .stub_server import OPENAI_PATH, oa_text
from .test_ui_projects import ProjectCase
from .ui_harness import wait_for


class RunEndTests(ProjectCase):
    def test_the_turn_is_saved_before_the_run_counts_as_over(self):
        app = self.inst.app
        seen = []
        real = app.chats.finish

        def spy(summary):
            seen.append(app.run_id)
            return real(summary)

        app.chats.finish = spy
        app.chats.begin("a task")
        app.begin_run("abc123")
        app.end_run({"final": "ok", "status": "done", "steps": 1})
        self.assertEqual(seen, ["abc123"])  # run_id was still set, so no new run could have begun
        self.assertIsNone(app.run_id)


class WrongProjectTests(ProjectCase):
    def test_a_chat_from_another_project_cannot_be_opened(self):
        self.one_chat("in the first project", "done here")
        sid = self.c.get("/api/chats")[2]["chats"][0]["id"]
        self.create("Beta")  # becomes active
        status, _h, body = self.c.post(f"/api/chats/{sid}/open")
        self.assertEqual(status, 409, body)
        self.assertEqual(self.state()["chat"], "")

    def test_finish_keeps_the_chats_own_workspace(self):
        app = self.inst.app
        app.chats.begin("t")
        app.chats.record["workspace"] = str(self.dir / "elsewhere")
        app.begin_run("r1")
        app.end_run({"final": "ok", "status": "done", "steps": 1})
        self.assertEqual(app.chats.record["workspace"], str(self.dir / "elsewhere"))


class WorkspaceArgTests(ProjectCase):
    def test_run_ignores_a_workspace_field(self):
        self.stub.queue(OPENAI_PATH, oa_text("ok"))
        rel = "relative-folder-that-must-not-appear"
        status, _h, body = self.c.post("/api/run", {"task": "x", "workspace": rel})
        self.assertEqual(status, 200, body)
        self.finish_run()
        self.assertFalse((Path.cwd() / rel).exists())
        self.assertEqual(self.state()["workspace"], str(self.ws))

    def test_put_policy_checks_the_folder(self):
        good = {"workspace": str(self.ws), "settings": self.c.get("/api/policy")[2]["settings"], "confirmed": True}
        self.assertEqual(self.c.put("/api/policy", good)[0], 200)
        self.assertEqual(self.c.put("/api/policy", {**good, "workspace": "relative/dir"})[0], 400)
        self.assertEqual(self.c.put("/api/policy", {**good, "workspace": str(self.home)})[0], 400)
        self.assertEqual(self.c.put("/api/policy", {**good, "workspace": str(self.dir / "missing")})[0], 400)


class DataLossTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_a_busy_projects_file_is_not_read_as_empty(self):
        store = ProjectStore(self.tmp)
        store.add("One", str(self.tmp))
        before = store.path.read_text(encoding="utf-8")
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("locked")):
            with mock.patch("time.sleep"):
                with self.assertRaises(ApiError) as cm:
                    store.add("Two", str(self.tmp / "two"))
        self.assertEqual(cm.exception.status, 503)
        self.assertEqual(store.path.read_text(encoding="utf-8"), before)

    def test_a_missing_file_is_empty_and_a_damaged_one_is_backed_up(self):
        store = ProjectStore(self.tmp)
        self.assertEqual(store.all(), [])
        store.path.write_text("{not json", encoding="utf-8")
        store.add("One", str(self.tmp))
        self.assertEqual((self.tmp / "projects.json.bak").read_text(encoding="utf-8"), "{not json")
        self.assertEqual(len(store.all()), 1)

    def test_gui_config_busy_file_is_not_overwritten(self):
        cfg = GuiConfig(self.tmp)
        cfg.set_value("a", 1)
        before = cfg.path.read_text(encoding="utf-8")
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("locked")):
            with mock.patch("time.sleep"):
                with self.assertRaises(ApiError):
                    cfg.set_value("b", 2)
        self.assertEqual(cfg.path.read_text(encoding="utf-8"), before)
        cfg.path.write_text("garbage", encoding="utf-8")
        cfg.set_value("c", 3)
        self.assertEqual((self.tmp / "gui.json.bak").read_text(encoding="utf-8"), "garbage")

    def test_integrity_temp_name_is_per_process(self):
        seen = []
        real = os.replace
        with mock.patch("os.replace", side_effect=lambda a, b: (seen.append(Path(a).name), real(a, b))[1]):
            integrity._save(self.tmp / "manifest.json", "1", {})
        self.assertIn(str(os.getpid()), seen[0])


class ProjectEditTests(ProjectCase):
    def test_removing_the_active_project_fails_cleanly_when_the_next_cannot_activate(self):
        alpha, _ = self.create("Alpha")
        moved = self.dir / "ws-moved"
        shutil.move(str(self.ws), str(moved))
        try:
            status, _h, body = self.c.delete(f"/api/projects/{alpha['id']}")
        finally:
            shutil.move(str(moved), str(self.ws))
        self.assertEqual(status, 400, body)
        self.assertEqual(self.c.get("/api/projects")[2]["active"], alpha["id"])
        self.assertEqual(self.state()["workspace"], alpha["path"])

    def test_a_refused_folder_change_leaves_the_text_fields_alone(self):
        alpha, _ = self.create("Alpha")
        status, _h, body = self.c.put(f"/api/projects/{alpha['id']}", {"name": "Renamed", "path": str(self.ws)})
        self.assertEqual(status, 400, body)  # that folder belongs to another project
        self.assertEqual(self.c.get(f"/api/projects/{alpha['id']}")[2]["name"], "Alpha")

    def test_trusted_machine_needs_confirmed(self):
        folder = self.make_dir("trusty")
        post = {"name": "T", "path": str(folder), "profile": "trusted-machine"}
        self.assertEqual(self.c.post("/api/projects", post)[0], 400)
        status, _h, body = self.c.post("/api/projects", {**post, "confirmed": True})
        self.assertEqual(status, 200, body)
        pid = body["project"]["id"]
        other, _ = self.create("Plain")
        self.assertEqual(self.c.put(f"/api/projects/{other['id']}/access", {"profile": "trusted-machine"})[0], 400)
        self.assertEqual(self.c.put(f"/api/projects/{other['id']}/access",
                                    {"profile": "trusted-machine", "confirmed": True})[0], 200)
        self.assertEqual(self.c.put(f"/api/projects/{other['id']}/access", {"profile": "safe"})[0], 200)


if __name__ == "__main__":
    unittest.main()
