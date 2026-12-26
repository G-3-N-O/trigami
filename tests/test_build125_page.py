"""Build 125, part B: "Works on" on the project page (what `PUT /api/projects/<id>` checks and what a page is told), and every way the GUI can
start a run in such a project."""

from __future__ import annotations

import contextlib
import io
import json
import types
import unittest
from unittest import mock

from trigami import cli, schedule
from trigami.job import cli as job_cli
from trigami.job import gitops
from trigami.mcpserver.engine import WorkerEngine, WorkerError
from trigami.remote.manager import RemoteManager
from trigami.remote.store import HostStore

from .far_helpers import FarBox, add_machine, add_project
from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .test_worker_mcp import Env
from .ui_harness import GuiCase

OFF = "This project works on box, but that machine is switched off. Turn it on under Network machines, or set this project to This computer."
NO_JOB = ("This project works on box, and a multi-step job works only on this computer, because it tests and saves each step here. Ask for the "
          "work in a chat instead, or set this project to This computer.")
NOT_RUN = ("This project is on box, so Trigami did not run its tests again at the end and did not look through the changed files and tests itself")
EDIT = {"path": "/work/app/calc.py", "old_text": "VALUE = 1", "new_text": "VALUE = 42"}


class PageCase(GuiCase):
    def setUp(self):
        super().setUp()
        self.pid = self.c.get("/api/projects")[2]["active"]

    def save(self, **body):
        status, _h, out = self.c.put(f"/api/projects/{self.pid}", body)
        return status, out.get("error", "") if status != 200 else out["project"]

    def row(self):
        return self.c.get(f"/api/projects/{self.pid}")[2]


class WorksOnTests(PageCase):
    def test_a_project_is_on_this_computer_until_someone_says_otherwise(self):
        row = self.row()
        self.assertEqual((row["machine"], row["machine_folder"], row["machines"]), ("", "", []))

    def test_a_machine_that_is_on_can_be_chosen(self):
        add_machine(self.home)
        add_machine(self.home, "dark", on=False)
        hosts = (self.home / "remote" / "hosts.json").read_bytes()
        self.assertEqual(self.row()["machines"], [{"name": "box", "on": True}])  # only the machines that are on are offered
        status, row = self.save(machine="box", machine_folder=" /work/app ")
        self.assertEqual((status, row["machine"], row["machine_folder"]), (200, "box", "/work/app"))
        self.assertEqual((self.home / "remote" / "hosts.json").read_bytes(), hosts)  # it switches nothing on and allows nothing
        self.assertNotIn("10.0.0.5", json.dumps(self.row()))
        self.assertEqual(self.save(machine="")[1]["machine_folder"], "")

    def test_the_chat_page_is_told_where_the_project_works(self):
        self.assertEqual(set(self.c.get("/api/state")[2]["project"]), {"id", "name"})  # on this computer: as before
        add_machine(self.home)
        self.save(machine="box", machine_folder="/work/app")
        told = self.c.get("/api/state")[2]["project"]
        self.assertEqual((told["machine"], told["machine_folder"]), ("box", "/work/app"))

    def test_what_cannot_work_is_not_saved(self):
        add_machine(self.home)
        self.save(machine="box", machine_folder="/work/app")
        add_machine(self.home, "dark", on=False)
        add_machine(self.home, "new", pin=False, on=False)
        for body, words in (
                ({"machine": "gone"}, "Not saved: that machine was removed. Add it again under Network machines."),
                ({"machine": "dark"}, "Not saved: that machine is switched off. Turn it on under Network machines."),
                ({"machine": "new"}, "Not saved: that machine has no accepted fingerprint. Test it and turn it on under Network machines."),
                ({"machine_folder": ""}, "Not saved: it has no folder there. Give the full path of the folder on the project page."),
                ({"machine_folder": "/etc"}, "Not saved: its folder there (/etc) cannot be used: that path is outside the folders allowed on "
                                             "this machine. Choose another folder on the project page."),
                ({"machine_folder": "app"}, "Not saved: its folder there (app) cannot be used: use a full path that starts with /. Choose "
                                            "another folder on the project page."),
                ({"machine": 5}, "The machine must be text"), ({"machine_folder": ["/work"]}, "The folder on the machine must be text")):
            self.assertEqual(self.save(**body, instructions="not this either"), (400, words), body)
        row = self.row()
        self.assertEqual((row["machine"], row["machine_folder"], row["instructions"]), ("box", "/work/app", ""))

    def test_the_rest_of_the_page_can_be_saved_while_the_machine_is_off(self):
        add_machine(self.home)
        self.save(machine="box", machine_folder="/work/app")
        HostStore(self.home).set_enabled("box", False)
        status, row = self.save(instructions="Use tabs.", name="Camera")
        self.assertEqual((status, row["instructions"], row["machine"]), (200, "Use tabs.", "box"))
        self.assertEqual(row["machines"], [{"name": "box", "on": False}])  # still shown, as off
        self.assertEqual(self.save(machine="")[0], 200)
        self.assertEqual(self.row()["machines"], [])

    def test_a_list_of_machines_that_cannot_be_read(self):
        add_machine(self.home)
        self.save(machine="box", machine_folder="/work/app")
        (self.home / "remote" / "hosts.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(self.row()["machines"], [{"name": "box", "on": False}])
        self.assertEqual(self.save(machine="box"), (400, "Not saved: Trigami cannot read its list of machines. Look at Network machines."))


def far_app() -> FarBox:
    return FarBox({"/work/app/calc.py": "VALUE = 1\n"}, on_run=lambda command: (0, "3 passed in 0.1s"))


class StartTests(PageCase):
    """Every start in the app window (a chat, a schedule, a paired phone, the terminal screen) goes through one place."""

    def setUp(self):
        super().setUp()
        add_machine(self.home)
        self.far = far_app()
        self.inst.app._remote = RemoteManager(self.home, transport=self.far)
        self.assertEqual(self.save(machine="box", machine_folder="/work/app")[0], 200)

    def work(self):
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "remote_edit_file", EDIT)))
        self.stub.queue(OPENAI_PATH, oa_calls(("c2", "remote_run", {"command": "cd /work/app && python3 -m pytest"})))
        self.stub.queue(OPENAI_PATH, oa_text("Done: 42 on box."))
        self.stub.queue(OPENAI_PATH, oa_text('{"requirements": []}'))

    def test_a_chat_works_on_the_machine(self):
        self.work()
        with mock.patch("trigami.stack.chat_prepare", side_effect=AssertionError("the tools of this computer were looked at")), \
                mock.patch("trigami.runfiles.snapshot", side_effect=AssertionError("the folder on this computer was looked at")):
            self.run_task("Set the value to 42 and run the tests.")
            last = self.finish_run()
        self.assertEqual(last["status"], "done", last)
        self.assertEqual(self.far.text("/work/app/calc.py"), "VALUE = 42\n")
        self.assertEqual(sorted(p.name for p in self.ws.iterdir() if p.name != ".trigami"), ["a.txt"])
        card = last["card"]
        self.assertIn(NOT_RUN, card["not_verified"])
        self.assertIn("Wrote or changed 1 file: box: /work/app/calc.py", card["done"])
        self.assertEqual(card.get("left", []), [])
        self.assertTrue(any("Tests passed" in line for line in card["verified"]), card)

    def test_a_run_that_changed_nothing_there_gets_no_such_line(self):
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "remote_list_dir", {"path": "/work/app"})))
        self.stub.queue(OPENAI_PATH, oa_text("It holds calc.py."))
        self.run_task("What is in the folder?")
        self.assertNotIn(NOT_RUN, json.dumps(self.finish_run()["card"]))

    def test_a_chat_whose_machine_is_off_does_not_start(self):
        HostStore(self.home).set_enabled("box", False)
        status, _h, body = self.c.post("/api/run", {"task": "do it"})
        self.assertEqual((status, body["error"]), (400, OFF))
        self.assertFalse(self.state()["running"])
        self.assertEqual(self.chat_requests(), [])
        self.assertEqual(self.save(machine="")[0], 200)  # one of the two ways out the message names
        self.stub.queue(OPENAI_PATH, oa_text("Hello."))
        self.run_task("hello")
        self.assertEqual(self.finish_run()["status"], "done")

    def test_a_schedule_whose_machine_is_off_says_so(self):
        HostStore(self.home).set_enabled("box", False)
        with self.assertRaises(schedule.ScheduleError) as no:
            schedule.start_run(self.inst.app, {"task": "do it", "project": None, "model": ""})
        self.assertEqual(str(no.exception), OFF)

    @unittest.skipUnless(gitops.find_git(), "git is not installed on this computer")
    def test_a_multi_step_job_is_refused_before_it_touches_anything(self):
        before = sorted(p.name for p in self.ws.iterdir())
        status, _h, body = self.c.post("/api/job/start", {"goal": "build two small files"})
        self.assertEqual((status, body["error"]), (400, NO_JOB))
        self.assertEqual(sorted(p.name for p in self.ws.iterdir()), before)
        loop = types.SimpleNamespace(workspace=self.ws)  # a job that was going when the project was moved to a machine
        from trigami.ui.store import ApiError
        with self.assertRaises(ApiError) as no:
            self.inst.app.runner._job_same_folder(loop)
        self.assertEqual((no.exception.status, no.exception.message), (409, NO_JOB))

    def test_an_automatic_resume_sees_that_a_run_moved_on(self):
        """A resume reads the files on this computer to see progress; on the machine it counts what the run changed there."""
        runner = self.inst.app.runner
        place = types.SimpleNamespace(machine="box")

        def ran(*made):
            runner._collect_changed(types.SimpleNamespace(passed_commands=[], place=place, changes_there=lambda: set(made), task_files=lambda: ["box: /work/app/calc.py"]))
            return runner._moved_since_last_resume(self.inst.app, "c")
        runner.note_user_start()
        self.assertEqual([ran("edit 1"), ran("edit 1"), ran("edit 1", "edit 2"), ran()], [True, False, True, False])
        note = runner._files_note()
        self.assertIn("box: /work/app/calc.py", note)
        self.assertIn("already there on box", note)
        self.assertNotIn("append=true", note)


class TerminalTests(unittest.TestCase):
    def setUp(self):
        self.env = Env(self)
        add_machine(self.env.home)
        add_project(self.env.home, self.env.project, "box", "/work/app")
        self.far = far_app()
        for patch in (mock.patch.dict("os.environ", {"TRIGAMI_HOME": str(self.env.home)}),
                      mock.patch("trigami.remote.manager.RemoteManager", lambda home, secrets=None: RemoteManager(home, transport=self.far))):
            patch.start()
            self.addCleanup(patch.stop)

    def main(self, run, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = run(argv)
        return code, out.getvalue(), err.getvalue()

    def args(self, *more):
        return ["--workspace", str(self.env.project), "--models", str(self.env.models), "--model", "local", *more]

    def script(self):
        self.env.stub.queue(OPENAI_PATH, oa_calls(("c1", "remote_edit_file", EDIT)), oa_calls(("c2", "remote_run", {"command": "python3 -m pytest /work/app"})),
                            oa_text("Done: 42 on box."), oa_text('{"requirements": []}'))

    def test_the_command_line(self):
        self.script()
        code, out, err = self.main(cli.main, self.args("--quiet", "Set the value to 42 and run the tests."))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.far.text("/work/app/calc.py"), "VALUE = 42\n")
        self.assertIn(NOT_RUN, out)  # never a silent pass
        HostStore(self.env.home).set_enabled("box", False)
        self.assertEqual(self.main(cli.main, self.args("--quiet", "again"))[::2], (2, f"error: {OFF}\n"))

    @unittest.skipUnless(gitops.find_git(), "git is not installed on this computer")
    def test_a_job_on_the_command_line(self):
        before = sorted(p.name for p in self.env.project.iterdir())
        code, _out, err = self.main(job_cli.job_main, ["--workspace", str(self.env.project), "start", *self.args()[2:], "build two files"])
        self.assertEqual((code, err), (2, f"error: {NO_JOB}\n"))
        self.assertEqual(sorted(p.name for p in self.env.project.iterdir()), before)

    def test_the_worker_for_other_agents(self):
        self.script()
        engine = WorkerEngine(self.env.home, caller="claude-code", client="t", models_arg=str(self.env.models))
        with mock.patch("trigami.mcpserver.engine.snapshot", side_effect=AssertionError("the folder on this computer was looked at")):
            job = engine.start("Set the value to 42 and run the tests.")
            self.assertTrue(job.done.wait(30))
        self.assertEqual((job.result["outcome"], job.result["tests"]), ("completed", "3 passed"), job.result)
        self.assertEqual(job.result["files_written_by_tool"], ["/work/app/calc.py"])
        self.assertTrue(any("The project is on box" in n for n in job.result["notes"]))
        if gitops.find_git():
            with self.assertRaises(WorkerError) as no:
                engine.start_job("build two files")
            self.assertEqual((no.exception.code, no.exception.message), ("project_on_machine", NO_JOB))
        HostStore(self.env.home).set_enabled("box", False)
        with self.assertRaises(WorkerError) as no:
            engine.start("again")
        self.assertEqual((no.exception.code, no.exception.message), ("project_on_machine", OFF))
