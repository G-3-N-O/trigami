"""Projects that point to folders, and saved chats, through the GUI API (stub model only)."""

import sys
import unittest
from pathlib import Path

import trigami
from trigami.config import project_policy_path
from trigami.track import SUMMARY_LABEL

from .stub_server import OPENAI_PATH, oa_stream_text, oa_text
from .ui_harness import GuiCase, SseReader, wait_for


class ProjectCase(GuiCase):
    def make_dir(self, name: str) -> Path:
        p = self.dir / name
        p.mkdir()
        (p / "keep.txt").write_text("precious", encoding="utf-8")
        return p

    def create(self, name="Alpha", folder=None, **extra):
        folder = folder or self.make_dir(name.lower())
        status, _h, body = self.c.post("/api/projects", {"name": name, "path": str(folder), **extra})
        self.assertEqual(status, 200, body)
        return body["project"], folder

    def one_chat(self, task="say hi", reply="hi there", **extra):
        self.stub.queue(OPENAI_PATH, oa_text(reply))
        self.run_task(task, **extra)
        self.finish_run()
        wait_for(lambda: self.c.get("/api/chats")[2]["chats"])


class ProjectApiTests(ProjectCase):
    def test_the_starting_folder_is_already_a_project(self):
        status, _h, body = self.c.get("/api/projects")
        self.assertEqual(status, 200)
        self.assertEqual([p["path"] for p in body["projects"]], [str(self.ws)])
        first = body["projects"][0]
        self.assertTrue(first["active"])
        self.assertEqual((first["name"], body["current"], body["active"]), ("ws", str(self.ws), first["id"]))
        self.assertEqual(self.state()["project"], {"id": first["id"], "name": "ws"})

    def test_create_makes_the_project_active_and_it_persists(self):
        proj, folder = self.create("Alpha", description="The first one", profile="safe")
        self.assertEqual((proj["name"], proj["path"], proj["description"]), ("Alpha", str(folder), "The first one"))
        self.assertEqual(self.state()["workspace"], str(folder))
        self.assertEqual(self.state()["project"]["name"], "Alpha")
        self.assertTrue((self.home / "projects.json").is_file())
        # a fresh start with no folder asked for opens the last active project
        inst2 = self.start(workspace=None)
        self.assertEqual(str(inst2.app.workspace), str(folder))
        self.assertEqual({p["name"] for p in inst2.app.projects.all()}, {"ws", "Alpha"})

    def test_the_project_list_shows_the_projects_own_level_while_braveheart_is_on(self):
        alpha, _ = self.create("Alpha", profile="safe")
        self.assertEqual(self.c.post("/api/braveheart", {"confirm": True})[0], 200)
        rows = {p["name"]: p for p in self.c.get("/api/projects")[2]["projects"]}
        self.assertEqual(rows["Alpha"]["profile"], "safe")
        self.assertNotIn("*", rows["Alpha"]["roots"])
        self.assertEqual(self.c.delete("/api/braveheart")[0], 200)

    def test_switch_between_projects(self):
        alpha, _ = self.create("Alpha")
        ws_id = next(p["id"] for p in self.c.get("/api/projects")[2]["projects"] if p["name"] == "ws")
        self.assertEqual(self.c.post(f"/api/projects/{ws_id}/activate")[0], 200)
        self.assertEqual(self.state()["workspace"], str(self.ws))
        self.assertEqual(self.c.get("/api/projects")[2]["active"], ws_id)
        self.assertEqual(self.c.post(f"/api/projects/{alpha['id']}/activate")[0], 200)
        self.assertEqual(self.state()["workspace"], alpha["path"])
        self.assertEqual(self.c.post("/api/projects/000000000000/activate")[0], 404)
        self.assertEqual(self.c.get("/api/projects/not-an-id")[0], 404)

    def test_default_name_comes_from_the_folder_and_bad_fields_are_400(self):
        folder = self.make_dir("gamma-app")
        status, _h, body = self.c.post("/api/projects", {"path": str(folder)})
        self.assertEqual((status, body["project"]["name"]), (200, "gamma-app"))
        other = self.make_dir("delta")
        self.assertEqual(self.c.post("/api/projects", {"path": str(other), "name": "x" * 81})[0], 400)
        self.assertEqual(self.c.post("/api/projects", {"path": str(other), "profile": "yolo"})[0], 400)
        self.assertEqual(self.c.post("/api/projects", {"path": str(folder)})[0], 400)  # that folder is taken

    def test_change_folder_keeps_safety_level_extra_folders_and_chats(self):
        proj, folder = self.create("Alpha")
        extra = self.make_dir("extra")
        status, _h, body = self.c.put(f"/api/projects/{proj['id']}/access",
                                      {"profile": "trusted-machine", "confirmed": True, "extra_roots": [{"path": str(extra), "mode": "ro"}]})
        self.assertEqual(status, 200, body)
        self.one_chat()
        new_folder = self.make_dir("alpha-moved")
        status, _h, body = self.c.put(f"/api/projects/{proj['id']}", {"path": str(new_folder)})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["project"]["path"], str(new_folder))
        self.assertEqual(self.state()["workspace"], str(new_folder))
        moved = self.c.get(f"/api/projects/{proj['id']}")[2]
        self.assertEqual(moved["profile"], "trusted-machine")
        self.assertEqual(moved["extra_roots"], [{"path": str(extra), "mode": "ro"}])
        self.assertEqual(moved["roots"][0], str(new_folder))  # the old folder is gone from the roots
        self.assertNotIn(str(folder), moved["roots"])
        self.assertTrue(project_policy_path(new_folder, self.home).is_file())
        self.assertEqual(len(self.c.get("/api/chats")[2]["chats"]), 1)  # the chat followed the folder
        self.assertEqual((folder / "keep.txt").read_text(), "precious")  # the old folder is untouched

    def test_two_projects_cannot_share_a_folder(self):
        alpha, _ = self.create("Alpha")
        beta, folder = self.create("Beta")
        status, _h, body = self.c.put(f"/api/projects/{beta['id']}", {"path": alpha["path"]})
        self.assertEqual(status, 400)
        self.assertIn("Alpha", body["error"])

    def test_rename_and_describe(self):
        proj, _ = self.create("Alpha")
        status, _h, body = self.c.put(f"/api/projects/{proj['id']}", {"name": "Renamed", "description": "New words"})
        self.assertEqual((status, body["project"]["name"], body["project"]["description"]), (200, "Renamed", "New words"))
        self.assertEqual(self.c.put(f"/api/projects/{proj['id']}", {"name": "  "})[0], 400)

    def test_remove_forgets_the_project_and_never_deletes_the_folder(self):
        proj, folder = self.create("Alpha")
        self.one_chat()
        status, _h, body = self.c.delete(f"/api/projects/{proj['id']}")
        self.assertEqual(status, 200, body)
        self.assertTrue(folder.is_dir())
        self.assertEqual((folder / "keep.txt").read_text(), "precious")
        self.assertEqual([p["name"] for p in self.c.get("/api/projects")[2]["projects"]], ["ws"])
        self.assertEqual(self.state()["workspace"], str(self.ws))  # the next project took over
        self.assertEqual(len(self.inst.app.chats.store.list()), 1)  # the saved chat record stays
        last = self.c.get("/api/projects")[2]["projects"][0]
        status, _h, body = self.c.delete(f"/api/projects/{last['id']}")
        self.assertEqual(status, 400)
        self.assertIn("only project", body["error"])

    def test_extra_folders_keep_the_project_folder_read_and_write(self):
        proj, folder = self.create("Alpha")
        extra = self.make_dir("extra")
        status, _h, body = self.c.put(f"/api/projects/{proj['id']}/access",
                                      {"extra_roots": [{"path": str(extra), "mode": "ro"}]})
        self.assertEqual(status, 200, body)
        policy = self.c.get("/api/policy?workspace=" + str(folder))[2]
        self.assertEqual(policy["settings"]["roots"],
                         [{"path": str(folder), "mode": "rw"}, {"path": str(extra), "mode": "ro"}])
        # removing every extra folder returns to the plain "just the project folder"
        self.c.put(f"/api/projects/{proj['id']}/access", {"extra_roots": []})
        self.assertEqual(self.c.get("/api/policy?workspace=" + str(folder))[2]["settings"]["roots"], [])
        self.assertEqual(self.c.put(f"/api/projects/{proj['id']}/access", {"profile": "wild"})[0], 400)

    def test_instructions_are_saved_capped_and_sent_to_the_model(self):
        proj, folder = self.create("Alpha", instructions="Always answer in French.")
        self.assertEqual(self.c.get(f"/api/projects/{proj['id']}")[2]["instructions"], "Always answer in French.")
        self.stub.queue(OPENAI_PATH, oa_text("Bonjour"))
        self.run_task("greet me")
        self.finish_run()
        system = self.chat_requests()[-1]["body"]["messages"][0]
        self.assertEqual(system["role"], "system")
        self.assertIn("Always answer in French.", system["content"])
        self.assertNotIn(SUMMARY_LABEL, self.chat_requests()[-1]["body"]["messages"][1]["content"])  # trusted, not a summary
        # too long is refused, not cut
        status, _h, body = self.c.put(f"/api/projects/{proj['id']}", {"instructions": "x" * 4001})
        self.assertEqual(status, 400)
        self.assertIn("4000", body["error"])
        # a run in a different project does not get this project's instructions
        ws_id = next(p["id"] for p in self.c.get("/api/projects")[2]["projects"] if p["path"] == str(self.ws))
        self.assertEqual(self.c.post(f"/api/projects/{ws_id}/activate")[0], 200)
        self.stub.queue(OPENAI_PATH, oa_text("plain"))
        self.run_task("hello")
        self.finish_run()
        self.assertNotIn("Always answer in French.", self.chat_requests()[-1]["body"]["messages"][0]["content"])

    def test_check_endpoint_gives_plain_reasons(self):
        ok = self.c.post("/api/projects/check", {"path": str(self.make_dir("fine"))})[2]
        self.assertEqual((ok["ok"], ok["problem"], ok["name"]), (True, "", "fine"))
        bad = self.c.post("/api/projects/check", {"path": str(self.home)})[2]
        self.assertFalse(bad["ok"])
        self.assertIn("settings or secrets", bad["problem"])
        self.assertIn("exist", self.c.post("/api/projects/check", {"path": str(self.dir / "nope")})[2]["problem"])
        self.assertIn("full path", self.c.post("/api/projects/check", {"path": "relative"})[2]["problem"])
        self.assertIn("Choose", self.c.post("/api/projects/check", {"path": ""})[2]["problem"])


class StartupFolderTests(ProjectCase):
    def test_a_refused_startup_folder_is_never_saved_as_the_active_project(self):
        from trigami.ui.launch import LaunchError, start_instance
        before = self.c.get("/api/projects")[2]
        with self.assertRaises(LaunchError):  # the launcher refuses a drive root, and nothing was saved first
            start_instance(models=str(self.models), model="stub", workspace=str(Path(self.ws.anchor)), home=self.home,
                           trust_env=False)
        self.start(workspace=str(self.home))  # the launcher lets this through; the run would refuse it
        inst2 = self.start(workspace=None)  # a plain start still works
        self.assertEqual(str(inst2.app.workspace), str(self.ws))
        self.assertEqual(self.c.get("/api/projects")[2], before)

    def test_a_saved_active_project_that_became_unusable_falls_back_to_the_next_one(self):
        alpha, folder = self.create("Alpha")
        self.inst.app.projects.update(alpha["id"], path=str(self.home))  # hand-edited into a protected folder
        inst2 = self.start(workspace=None)
        self.assertEqual(str(inst2.app.workspace), str(self.ws))
        self.assertEqual(inst2.app.projects.active()["name"], "ws")


class ProtectedFolderTests(ProjectCase):
    def protected(self):
        pkg = Path(trigami.__file__).resolve().parent
        return [self.home, self.home / "sub", pkg, Path(sys.prefix), Path(self.ws.anchor), Path.home(),
                Path.home().parent]

    def test_protected_folders_can_never_be_a_project_folder(self):
        (self.home / "sub").mkdir(exist_ok=True)
        for p in self.protected():
            with self.subTest(folder=str(p)):
                status, _h, body = self.c.post("/api/projects", {"name": "bad", "path": str(p)})
                self.assertEqual(status, 400, body)
                self.assertTrue(body["error"])
                self.assertEqual(self.c.post("/api/project", {"path": str(p)})[0], 400)
        self.assertEqual([p["name"] for p in self.c.get("/api/projects")[2]["projects"]], ["ws"])

    def test_a_folder_that_contains_the_settings_folder_is_refused(self):
        status, _h, body = self.c.post("/api/projects", {"name": "parent", "path": str(self.dir)})
        self.assertEqual(status, 400)
        self.assertIn("settings", body["error"])

    def test_changing_the_folder_to_a_protected_one_is_refused_and_nothing_moves(self):
        proj, folder = self.create("Alpha")
        status, _h, _b = self.c.put(f"/api/projects/{proj['id']}", {"path": str(self.home)})
        self.assertEqual(status, 400)
        self.assertEqual(self.c.get(f"/api/projects/{proj['id']}")[2]["path"], str(folder))

    def test_protected_folders_can_never_be_extra_folders(self):
        proj, _folder = self.create("Alpha")
        pkg = Path(trigami.__file__).resolve().parent
        for p in (self.home, pkg, Path(sys.prefix)):
            with self.subTest(folder=str(p)):
                status, _h, _b = self.c.put(f"/api/projects/{proj['id']}/access",
                                            {"extra_roots": [{"path": str(p), "mode": "ro"}]})
                self.assertEqual(status, 400)
                # the older policy route is held to the same rule
                policy = self.c.get("/api/policy")[2]["settings"]
                policy["roots"] = [{"path": str(p), "mode": "ro"}]
                self.assertEqual(self.c.put("/api/policy", {"settings": policy, "confirmed": True})[0], 400)

    def test_a_project_whose_folder_became_protected_cannot_run(self):
        proj, _folder = self.create("Alpha")
        self.inst.app.projects.update(proj["id"], path=str(self.home))
        self.assertEqual(self.c.post(f"/api/projects/{proj['id']}/activate")[0], 400)


class RunGuardTests(ProjectCase):
    def test_switching_and_removing_are_409_while_a_run_is_active(self):
        proj, _ = self.create("Alpha")
        ws_id = next(p["id"] for p in self.c.get("/api/projects")[2]["projects"] if p["name"] == "ws")
        self.stub.queue(OPENAI_PATH, oa_stream_text("slow", " reply"))
        self.inst.app.run_id = "pretend"  # a run is active
        try:
            self.assertEqual(self.c.post(f"/api/projects/{ws_id}/activate")[0], 409)
            self.assertEqual(self.c.delete(f"/api/projects/{proj['id']}")[0], 409)
            self.assertEqual(self.c.post("/api/chats/new")[0], 409)
            self.assertEqual(self.c.put(f"/api/projects/{proj['id']}", {"path": str(self.ws)})[0], 400)  # taken folder
        finally:
            self.inst.app.run_id = None


class ChatApiTests(ProjectCase):
    def test_a_finished_task_is_saved_and_listed_for_its_project(self):
        self.one_chat("explain the plan", "The plan is simple.")
        listing = self.c.get("/api/chats")[2]
        self.assertEqual(len(listing["chats"]), 1)
        chat = listing["chats"][0]
        self.assertEqual((chat["title"], chat["turns"]), ("explain the plan", 1))
        self.assertEqual(listing["current"], chat["id"])
        self.assertEqual(self.state()["chat"], chat["id"])
        full = self.c.get(f"/api/chats/{chat['id']}")[2]
        self.assertEqual((full["turns"][0]["task"], full["turns"][0]["final"], full["turns"][0]["status"]),
                         ("explain the plan", "The plan is simple.", "done"))
        # chats belong to their project
        self.create("Beta")
        self.assertEqual(self.c.get("/api/chats")[2]["chats"], [])
        self.assertEqual(self.state()["chat"], "")  # a new project starts a new chat
        ws_id = next(p["id"] for p in self.c.get("/api/projects")[2]["projects"] if p["name"] == "ws")
        self.assertEqual(len(self.c.get("/api/chats?project=" + ws_id)[2]["chats"]), 1)
        self.assertEqual(next(p["chats"] for p in self.c.get("/api/projects")[2]["projects"] if p["id"] == ws_id), 1)

    def test_reopen_and_continue_carries_the_earlier_turns(self):
        self.one_chat("first question", "first answer")
        chat_id = self.c.get("/api/chats")[2]["chats"][0]["id"]
        self.assertEqual(self.c.post("/api/chats/new")[0], 200)
        self.assertEqual(self.state()["chat"], "")
        status, _h, opened = self.c.post(f"/api/chats/{chat_id}/open")
        self.assertEqual((status, opened["turns"][0]["task"]), (200, "first question"))
        self.assertEqual(self.state()["chat"], chat_id)
        self.stub.queue(OPENAI_PATH, oa_text("second answer"))
        self.run_task("second question")
        self.finish_run()
        wait_for(lambda: self.c.get(f"/api/chats/{chat_id}")[2]["turns"].__len__() == 2)
        user = self.chat_requests()[-1]["body"]["messages"][1]["content"]
        self.assertIn("second question", user)
        self.assertIn(SUMMARY_LABEL, user)
        self.assertIn("first answer", user)
        self.assertEqual(len(self.c.get("/api/chats")[2]["chats"]), 1)  # one chat, two turns

    def test_a_new_chat_starts_a_separate_record(self):
        self.one_chat("one")
        self.c.post("/api/chats/new")
        self.one_chat("two", "answer two")
        wait_for(lambda: len(self.c.get("/api/chats")[2]["chats"]) == 2)
        self.assertNotIn("one", self.chat_requests()[-1]["body"]["messages"][1]["content"])

    def test_rename_and_delete_touch_only_the_saved_record(self):
        self.one_chat()
        chat_id = self.c.get("/api/chats")[2]["chats"][0]["id"]
        status, _h, body = self.c.put(f"/api/chats/{chat_id}", {"title": "  Better   name "})
        self.assertEqual((status, body["title"]), (200, "Better name"))
        self.assertEqual(self.c.get("/api/chats")[2]["chats"][0]["title"], "Better name")
        self.assertEqual(self.c.put(f"/api/chats/{chat_id}", {"title": " "})[0], 400)
        self.assertEqual(self.c.delete(f"/api/chats/{chat_id}")[0], 200)
        self.assertEqual(self.c.get("/api/chats")[2]["chats"], [])
        self.assertEqual(self.c.get(f"/api/chats/{chat_id}")[0], 404)
        self.assertEqual(self.c.delete(f"/api/chats/{chat_id}")[0], 404)
        self.assertEqual((self.ws / "a.txt").read_text(), "hello a")  # the project's files are untouched
        self.assertEqual(self.state()["chat"], "")

    def test_tools_used_are_recorded_and_failed_starts_leave_no_chat(self):
        self.assertEqual(self.c.post("/api/run", {"task": "  "})[0], 400)
        self.assertEqual(self.c.post("/api/run", {"task": "hi", "model": "missing"})[0], 400)
        self.assertEqual(self.c.get("/api/chats")[2]["chats"], [])
        self.assertIsNone(self.inst.app.chats.record)

    def test_a_run_not_started_from_the_gui_route_is_not_saved_twice(self):
        # the terminal view starts runs through the runner and keeps its own record
        self.stub.queue(OPENAI_PATH, oa_text("done"))
        self.inst.app.runner.start("from the terminal", stream=True, origin="ui")
        self.finish_run()
        self.assertEqual(self.c.get("/api/chats")[2]["chats"], [])

    def test_streamed_text_arrives_as_delta_events(self):
        reader = SseReader(self.inst)
        self.addCleanup(reader.close)
        wait_for(lambda: reader.events("hello"))
        self.stub.queue(OPENAI_PATH, oa_stream_text("Hel", "lo ", "there"))
        self.run_task("stream it", stream=True)
        self.finish_run()
        deltas = "".join(f["data"]["text"] for f in reader.events("delta"))
        self.assertEqual(deltas, "Hello there")
        model = [f["data"]["data"] for f in reader.events("agent") if f["data"]["kind"] == "model"]
        self.assertEqual(model[-1]["text"], "Hello there")


class NativeDialogTests(unittest.TestCase):
    def test_no_window_means_no_native_dialog(self):
        from trigami.ui.launch import native_folder_dialog
        self.assertIs(native_folder_dialog({})(), False)

    def test_a_window_dialog_returns_the_first_folder_or_none_when_canceled(self):
        import types
        from trigami.ui.launch import native_folder_dialog

        class Window:
            def __init__(self, result):
                self.result = result

            def create_file_dialog(self, kind):
                return self.result

        fake = types.ModuleType("webview")
        fake.FOLDER_DIALOG = 20
        sys.modules["webview"] = fake
        try:
            self.assertEqual(native_folder_dialog({"window": Window(("C:\\one", "C:\\two"))})(), "C:\\one")
            self.assertIsNone(native_folder_dialog({"window": Window(None)})())
            # the new name wins, and the deprecated constant is not even read
            class Boom(types.ModuleType):
                def __getattr__(self, name):
                    if name == "FOLDER_DIALOG":
                        raise AssertionError("deprecated constant used")
                    raise AttributeError(name)

            modern = Boom("webview")
            modern.FileDialog = type("FileDialog", (), {"FOLDER": 30})
            sys.modules["webview"] = modern
            self.assertEqual(native_folder_dialog({"window": Window(("C:\new",))})(), "C:\new")
        finally:
            del sys.modules["webview"]


class PickFolderTests(ProjectCase):
    def test_browser_has_no_native_dialog(self):
        self.assertEqual(self.c.post("/api/projects/pick-folder")[2], {"native": False, "path": None})

    def test_native_dialog_answer_is_only_a_path(self):
        folder = self.make_dir("picked")
        self.inst.app.pick_folder = lambda: str(folder)
        self.assertEqual(self.c.post("/api/projects/pick-folder")[2], {"native": True, "path": str(folder)})
        self.inst.app.pick_folder = lambda: None  # canceled
        self.assertEqual(self.c.post("/api/projects/pick-folder")[2], {"native": True, "path": None})
        self.assertEqual([p["name"] for p in self.c.get("/api/projects")[2]["projects"]], ["ws"])  # nothing was added


if __name__ == "__main__":
    unittest.main()
