"""Build 69 (A3): New project from a name (item 82 part 2), the once-only "Start this as its own project?" offer (part 3),
the pasted folder path and the folder dialog's start folder and timing (item 86). Fakes only: no dialog is ever shown."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from trigami.ui import launch, projects_api
from trigami.ui.api import Request
from trigami.ui.projects import ProjectStore
from trigami.ui.projects_new import (app_entries, check_project_name, default_projects_base, new_app_offer, plan_new_project,
                                     reads_like_new_app)
from trigami.ui.store import ApiError

from .ui_harness import GuiCase


def post(path, body):
    return Request("POST", path, {}, body)


class NameTests(unittest.TestCase):
    def test_good_names(self):
        for name in ("Recipe Box", "chess-1", "My App (v2)", "Ünïcode ok", "a"):
            with self.subTest(name=name):
                self.assertEqual(check_project_name(name), (name, ""))

    def test_bad_names_get_a_plain_reason(self):
        for bad in ("", "   ", None, 5, "a/b", "a\\b", "what?", "a:b", "x" * 81, "CON", "nul.txt", "lpt1", "name.", "...", ".."):
            with self.subTest(bad=bad):
                name, why = check_project_name(bad)
                self.assertEqual(name, "")
                self.assertTrue(why and why[0].isupper(), why)
        self.assertEqual(check_project_name("  spaced  "), ("spaced", ""))  # the ends are trimmed, not refused

    def test_the_default_place_is_the_trigami_folder_unless_overridden(self):
        with mock.patch.dict(os.environ, {"TRIGAMI_PROJECTS_BASE": ""}):
            self.assertEqual(default_projects_base(), Path.home() / "Trigami")
        with mock.patch.dict(os.environ, {"TRIGAMI_PROJECTS_BASE": "E:/x/y"}):
            self.assertEqual(default_projects_base(), Path("E:/x/y"))

    def test_plan_creates_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = plan_new_project("Notes", Path(tmp) / "base")
            self.assertEqual((plan["problem"], plan["exists"]), ("", False))
            self.assertFalse((Path(tmp) / "base").exists())


class NewProjectTests(GuiCase):
    def setUp(self):
        super().setUp()
        self.base = self.dir / "projects-base"
        patcher = mock.patch.dict(os.environ, {"TRIGAMI_PROJECTS_BASE": str(self.base)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app = self.inst.app

    def new(self, name, **extra):
        return projects_api.post_new_project(self.app, post("/api/projects/new", {"name": name, **extra}))

    def test_a_name_alone_makes_the_folder_and_the_project(self):
        status, body = self.new("Recipe Box")
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"] and body["created"])
        folder = self.base / "Recipe Box"
        self.assertTrue(folder.is_dir())
        self.assertEqual(os.path.normcase(body["project"]["path"]), os.path.normcase(str(folder)))
        self.assertEqual(body["project"]["name"], "Recipe Box")
        self.assertTrue(body["activated"])
        self.assertEqual(self.app.projects.active()["name"], "Recipe Box")
        self.assertEqual(os.path.normcase(str(self.app.workspace)), os.path.normcase(str(folder.resolve())))
        self.assertEqual(list(folder.iterdir()), [])  # nothing is put inside

    def test_bad_names_are_refused_in_plain_words_and_nothing_is_made(self):
        for bad in ("", "a/b", "CON", "x" * 90):
            with self.subTest(bad=bad):
                with self.assertRaises(ApiError) as cm:
                    self.new(bad)
                self.assertEqual(cm.exception.status, 400)
        self.assertFalse(self.base.exists())

    def test_an_existing_folder_is_offered_never_overwritten(self):
        folder = self.base / "Taken"
        folder.mkdir(parents=True)
        (folder / "keep.txt").write_text("precious", encoding="utf-8")
        status, body = self.new("Taken")
        self.assertEqual(status, 200)
        self.assertFalse(body["ok"])
        self.assertTrue(body["exists"])
        self.assertIn("Use that folder", body["message"])
        self.assertEqual(self.app.projects.find_path(str(folder)), None)  # no project yet: the person decides
        status, body = self.new("Taken", use_existing=True)
        self.assertTrue(body["ok"])
        self.assertFalse(body["created"])
        self.assertEqual((folder / "keep.txt").read_text(encoding="utf-8"), "precious")  # untouched
        self.assertEqual([p.name for p in folder.iterdir()], ["keep.txt"])
        self.assertIsNotNone(self.app.projects.find_path(str(folder)))

    def test_a_name_that_is_already_a_project_is_refused(self):
        self.new("Twice")
        with self.assertRaises(ApiError) as cm:
            self.new("Twice")
        self.assertIn("already a project", cm.exception.message)

    def test_a_file_in_the_way_and_a_place_that_cannot_be_made(self):
        self.base.mkdir()
        (self.base / "Clash").write_text("a file", encoding="utf-8")
        with self.assertRaises(ApiError) as cm:
            self.new("Clash")
        self.assertIn("file named", cm.exception.message)
        blocker = self.dir / "blocker"
        blocker.write_text("x", encoding="utf-8")
        with mock.patch.dict(os.environ, {"TRIGAMI_PROJECTS_BASE": str(blocker)}):  # the place is a file
            with self.assertRaises(ApiError) as cm:
                self.new("Fine")
        self.assertIn("could not make the folder", cm.exception.message)

    def test_a_folder_that_cannot_be_a_project_is_not_left_behind(self):
        with mock.patch("trigami.ui.api.post_projects", side_effect=ApiError(400, "That folder is protected.")):
            with self.assertRaises(ApiError):
                self.new("Nope")
        self.assertFalse((self.base / "Nope").exists())  # the empty folder it made is removed again


class OfferTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "workspace"
        self.root.mkdir()

    def make_app(self, name, marker="package.json"):
        d = self.root / name
        d.mkdir()
        (d / marker).write_text("{}", encoding="utf-8")
        return d

    def test_the_rule_reads_a_task_that_starts_a_new_app(self):
        yes = {"Build a recipe app": "Recipe App", "create a new chess game": "Chess Game", "Please make me a simple invoice tool": "Invoice Tool",
               "Can you write a small calculator": "Calculator", "let's build the todo website with dark mode": "Todo Website",
               "Make another word counter app": "Word Counter App"}
        for task, name in yes.items():
            with self.subTest(task=task):
                self.assertEqual(reads_like_new_app(task), name)

    def test_the_rule_leaves_other_tasks_alone(self):
        no = ["Fix the bug in the invoice tool", "Add a dark mode to the recipe app", "Update the README", "what is 2+2",
              "Continue building the game", "Explain how the chess game works", "Run the tests", "", "x" * 3000,
              "Reply with exactly: onoff-ok", "Write a summary of the report", "Test the calculator app"]
        for task in no:
            with self.subTest(task=task):
                self.assertEqual(reads_like_new_app(task), "")

    def test_a_task_that_names_an_app_already_there_is_more_work_on_it(self):
        self.assertEqual(reads_like_new_app("Build a recipe app", ["InvoiceMaker"]), "Recipe App")
        self.assertEqual(reads_like_new_app("Build a new tab for the InvoiceMaker app", ["InvoiceMaker"]), "")
        self.assertEqual(reads_like_new_app("Build the chess game again", ["chess"]), "")

    def test_what_counts_as_an_app_here(self):
        self.make_app("InvoiceMaker")
        self.make_app("WordFreq", "pyproject.toml")
        (self.root / ".trigami").mkdir()
        (self.root / "node_modules").mkdir()
        (self.root / "notes").mkdir()
        self.assertEqual(app_entries(self.root), ["InvoiceMaker", "WordFreq"])  # hidden and tool folders and empty ones do not count
        loose = self.root / "RecipeSite"
        loose.mkdir()
        for i in range(3):
            (loose / f"f{i}.html").write_text("x", encoding="utf-8")
        self.assertIn("RecipeSite", app_entries(self.root))
        self.assertEqual(app_entries(self.root / "missing"), [])

    def test_the_offer_needs_other_apps_a_new_chat_and_a_new_app_task(self):
        self.make_app("InvoiceMaker")
        self.assertIsNone(new_app_offer(self.root, "Build a recipe app"))  # one app: still a one-app project
        self.make_app("WordFreq")
        offer = new_app_offer(self.root, "Build a recipe app")
        self.assertEqual(offer["question"], "Start this as its own project?")
        self.assertEqual((offer["suggested_name"], offer["apps_here"]), ("Recipe App", 2))
        self.assertIsNone(new_app_offer(self.root, "Build a recipe app", first_message=False))  # a follow-up in a chat
        self.assertIsNone(new_app_offer(self.root, "Fix the bug in WordFreq"))
        self.assertIsNone(new_app_offer(self.root, "Build another feature for WordFreq app"))  # names an app that is there


class NudgeApiTests(GuiCase):
    def setUp(self):
        super().setUp()
        self.app = self.inst.app
        for name in ("InvoiceMaker", "WordFreq"):
            (self.ws / name).mkdir()
            (self.ws / name / "package.json").write_text("{}", encoding="utf-8")

    def nudge(self, task, **extra):
        status, body = projects_api.post_nudge(self.app, post("/api/projects/nudge", {"task": task, **extra}))
        self.assertEqual(status, 200)
        return body

    def test_the_offer_comes_once_and_never_again_for_that_project(self):
        pid = self.app.projects.active_id()
        first = self.nudge("Build a recipe app")
        self.assertTrue(first["offer"])
        self.assertEqual((first["question"], first["suggested_name"], first["project"]), ("Start this as its own project?", "Recipe App", pid))
        self.assertEqual(self.nudge("Build a recipe app"), {"offer": False})  # never twice
        self.assertEqual(self.nudge("Make a chess game"), {"offer": False})  # not for another new-app task either
        # persisted: a fresh store reading the same file still knows
        self.assertTrue(ProjectStore(self.home).get(pid)["new_app_offered"])
        self.assertEqual(self.app.projects.get(pid)["new_app_offered"], True)

    def test_a_task_that_is_not_a_new_app_does_not_use_up_the_offer(self):
        self.assertEqual(self.nudge("Fix the bug in WordFreq"), {"offer": False})
        self.assertEqual(self.nudge("Build a recipe app", first_message=False), {"offer": False})
        self.assertTrue(self.nudge("Build a recipe app")["offer"])  # still there for the first real chance

    def test_showing_the_offer_does_not_reorder_the_project_list(self):
        pid = self.app.projects.active_id()
        before = self.app.projects.get(pid)["updated"]
        self.assertTrue(self.nudge("Build a recipe app")["offer"])
        self.assertEqual(self.app.projects.get(pid)["updated"], before)

    def test_a_project_with_one_app_never_gets_the_offer(self):
        status, body = self.c.post("/api/projects", {"name": "Solo", "path": str(self.dir / "solo")}) if False else (0, 0)
        solo = self.dir / "solo"
        solo.mkdir()
        (solo / "package.json").write_text("{}", encoding="utf-8")
        proj = self.app.projects.add("Solo", str(solo))
        self.assertEqual(self.nudge("Build a recipe app", project=proj["id"]), {"offer": False})
        with self.assertRaises(ApiError) as cm:
            self.nudge("Build a recipe app", project="0" * 12)
        self.assertEqual(cm.exception.status, 404)

    def test_no_model_is_called(self):
        self.nudge("Build a recipe app")
        self.assertEqual(self.stub.requests, [])


class PastedPathTests(GuiCase):
    def check(self, raw):
        status, body = projects_api.post_check_path(self.inst.app, post("/api/projects/check-path", {"path": raw}))
        self.assertEqual(status, 200)
        return body

    def test_what_people_paste_is_cleaned(self):
        target = self.dir / "My App"
        target.mkdir()
        for raw in (str(target), f'"{target}"', f"  {target}  ", str(target) + os.sep, f"'{target}'",
                    "file:///" + str(target).replace("\\", "/").replace(" ", "%20")):
            with self.subTest(raw=raw):
                body = self.check(raw)
                self.assertTrue(body["ok"], body)
                self.assertEqual((os.path.normcase(body["path"]), body["name"]), (os.path.normcase(str(target.resolve())), "My App"))
                self.assertFalse(body["network"])
        with mock.patch.dict(os.environ, {"B69_PASTE": str(self.dir)}):
            self.assertTrue(self.check("%B69_PASTE%\\My App" if sys.platform == "win32" else "$B69_PASTE/My App")["ok"])

    def test_problems_are_plain(self):
        self.assertIn("Paste the folder", self.check("")["problem"])
        self.assertIn("Paste the folder", self.check(None)["problem"])
        self.assertIn("does not exist", self.check(str(self.dir / "nope"))["problem"])
        self.assertIn("full path", self.check("relative\\folder")["problem"])
        (self.dir / "afile.txt").write_text("x", encoding="utf-8")
        self.assertFalse(self.check(str(self.dir / "afile.txt"))["ok"])
        self.assertIn("does not look like", self.check("a\x00b")["problem"])

    def test_a_folder_that_is_already_a_project_says_which(self):
        body = self.check(str(self.ws))
        self.assertTrue(body["ok"])
        self.assertEqual(body["already_project"]["id"], self.inst.app.projects.active_id())

    def test_a_network_drive_that_does_not_answer_is_reported_without_a_long_wait(self):
        with mock.patch.object(launch, "_drive_kind", return_value="network"), mock.patch.object(launch, "_exists_quickly", return_value=False):
            body = self.check("Z:\\projects\\app")
        self.assertFalse(body["ok"])
        self.assertTrue(body["network"])
        self.assertIn("network drive that did not answer", body["problem"])


class FolderDialogTests(GuiCase):
    """The native dialog is never opened: a fake window records what it was asked."""

    class Window:
        def __init__(self, answer=("C:/picked",), delay=0.0):
            self.calls, self.answer, self.delay = [], answer, delay

        def create_file_dialog(self, kind, **kw):
            self.calls.append((kind, kw))
            time.sleep(self.delay)
            return self.answer

    def fake_webview(self):
        mod = types.ModuleType("webview")
        mod.FileDialog = types.SimpleNamespace(FOLDER=20)
        return mock.patch.dict(sys.modules, {"webview": mod})

    def test_it_starts_in_the_projects_parent_folder(self):
        win = self.Window()
        pick = launch.native_folder_dialog({"window": win}, start_dir=lambda: launch.project_start_folder(self.inst.app))
        with self.fake_webview():
            self.assertEqual(pick(), "C:/picked")
        kind, kw = win.calls[0]
        self.assertEqual(kind, 20)
        self.assertEqual(os.path.normcase(kw["directory"]), os.path.normcase(str(self.ws.parent)))

    def test_it_asks_for_nothing_extra_when_there_is_no_start_folder(self):
        win = self.Window(answer=None)
        pick = launch.native_folder_dialog({"window": win})
        with self.fake_webview():
            self.assertIsNone(pick())  # canceled
        self.assertEqual(win.calls, [(20, {})])

    def test_no_window_means_no_native_dialog(self):
        self.assertIs(launch.native_folder_dialog({})(), False)

    def test_a_network_or_missing_start_folder_is_never_used(self):
        kinds = {"Z:\\share": "network", "\\\\server\\share": "network", "C:\\here": "local", "D:\\gone": "local", "Q:\\odd": "unknown"}
        have = {"C:\\here"}
        pick = lambda *c: launch.safe_start_folder(*c, drive_kind=lambda p: kinds[p], exists=lambda p: p in have)  # noqa: E731
        self.assertEqual(pick("Z:\\share", "\\\\server\\share", "C:\\here"), "C:\\here")
        self.assertEqual(pick("Z:\\share", "D:\\gone", "Q:\\odd"), "")  # nothing safe: the dialog picks its own
        self.assertEqual(pick("", None, "C:\\here"), "C:\\here")

    def test_when_the_projects_parent_is_a_network_path_the_project_folder_or_home_is_used(self):
        proj_dir = str(self.ws)
        with mock.patch.object(launch, "_drive_kind", lambda p: "network" if Path(p) == Path(proj_dir).parent else "local"):
            self.assertEqual(os.path.normcase(launch.project_start_folder(self.inst.app)), os.path.normcase(proj_dir))

    def test_a_start_folder_check_never_waits_on_a_hanging_path(self):
        def hang(path):
            time.sleep(5)
            return True

        t0 = time.monotonic()
        with mock.patch("trigami.ui.launch.os.path.isdir", hang):
            found = launch.safe_start_folder("C:\\hangs", drive_kind=lambda p: "local")
        self.assertEqual(found, "")
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_where_the_time_goes_is_measured_and_readable_from_the_api(self):
        """Own work before the dialog is asked for stays tiny; the rest belongs to the operating system's dialog."""
        win = self.Window(delay=0.25)
        pick = launch.native_folder_dialog({"window": win}, start_dir=lambda: launch.project_start_folder(self.inst.app))
        self.inst.app.pick_folder = pick
        with self.fake_webview():
            pick()
        status, body = projects_api.get_dialog_timing(self.inst.app, Request("GET", "/api/folder-dialog/timing"))
        self.assertEqual(status, 200)
        timing = body["timing"]
        self.assertTrue(body["native"])
        self.assertLess(timing["prepare_ms"], 300)  # choosing the start folder: well under the second the dialog must open in
        self.assertGreaterEqual(timing["dialog_ms"], 240)  # the fake dialog took 250 ms: it all lands in the dialog column
        self.assertTrue(timing["start_dir"])
        print(f"\nfolder dialog (fake window): prepare {timing['prepare_ms']} ms, dialog {timing['dialog_ms']} ms")

    def test_the_timing_route_is_quiet_without_a_window(self):
        self.inst.app.pick_folder = lambda: False
        self.assertEqual(projects_api.get_dialog_timing(self.inst.app, Request("GET", "/x"))[1], {"native": False, "timing": {}})


class RoutesTests(unittest.TestCase):
    def test_the_routes_follow_the_loader_contract(self):
        import re
        flags_by_path = {}
        for entry in projects_api.ROUTES:
            method, pattern, handler, flags = entry
            re.compile(pattern)
            self.assertTrue(callable(handler))
            self.assertIn(method, ("GET", "POST"))
            flags_by_path[(method, pattern)] = tuple(flags)
        self.assertEqual(flags_by_path[("GET", r"/api/folder-dialog/timing")], ())  # local-only
        self.assertIn("remote_ok", flags_by_path[("POST", r"/api/cancel/force")])
        self.assertEqual(len(flags_by_path), len(projects_api.ROUTES))

    def test_a_stored_project_survives_the_new_field(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ProjectStore(tmp)
            folder = Path(tmp) / "f"
            folder.mkdir()
            p = store.add("A", str(folder))
            self.assertFalse(p["new_app_offered"])
            self.assertTrue(store.claim_new_app_offer(p["id"]))
            self.assertFalse(store.claim_new_app_offer(p["id"]))
            # an older version's file has no such key: it simply reads as "not offered yet"
            data = (Path(tmp) / "projects.json").read_text(encoding="utf-8").replace('"new_app_offered": true', '"x": 1')
            (Path(tmp) / "projects.json").write_text(data, encoding="utf-8")
            self.assertFalse(ProjectStore(tmp).get(p["id"])["new_app_offered"])


if __name__ == "__main__":
    unittest.main()
