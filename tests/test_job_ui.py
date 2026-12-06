"""Jobs in the GUI (build 27 piece 3): the routes, the `/job` chat text, the `job` event, Stop and Resume, and a whole
job run against the stub model. A real temporary git repository is made in the project folder (skipped without git)."""

import json
import subprocess
import threading
import time
import unittest
from unittest import mock

from trigami.job import gitops
from trigami.job import packet as pk

from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .ui_harness import GuiCase, SseReader, wait_for

GIT = gitops.find_git()
needs_git = unittest.skipUnless(GIT, "git is not installed on this computer")

PLAN2 = json.dumps({"milestones": [
    {"title": "First file", "task": "Write a.py", "test": "echo ok"},
    {"title": "Second file", "task": "Write b.py", "test": "echo ok"}]})


def git(ws, *args):
    return subprocess.run([GIT, *args], cwd=str(ws), capture_output=True, text=True, check=True).stdout


def one_milestone_run(name):
    """What the stub model says for a milestone: a plan, one file, the step checked off, a final answer, then the
    reviewer's PASS."""
    return [oa_calls(("p1", "plan", {"action": "set", "steps": f"write {name}"})),
            oa_calls(("w1", "write_file", {"path": name, "content": "print('hi')\n"})),
            oa_calls(("p2", "plan", {"action": "done", "step": 1})),
            oa_text(f"Wrote {name}."),  # the harness asks once whether it was run
            oa_text(f"Wrote {name}; it is a plain script."),
            oa_text("PASS")]


class Approver:
    """Approves every confirm card that appears (the acceptance command and the files are policy questions)."""

    def __init__(self, case, reader):
        self.case, self.reader, self.seen, self._stop = case, reader, set(), False
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()
        case.addCleanup(self.close)

    def _loop(self):
        while not self._stop:
            for ev in self.reader.events("confirm"):
                cid = ev["data"]["id"]
                if cid not in self.seen:
                    self.seen.add(cid)
                    try:
                        self.case.c.post("/api/confirm", {"id": cid, "approved": True})
                    except Exception:
                        pass
            time.sleep(0.05)

    def close(self):
        self._stop = True


class JobCase(GuiCase):
    def setUp(self):
        super().setUp()
        self.reader = SseReader(self.inst)
        self.addCleanup(self.reader.close)
        wait_for(lambda: self.reader.events("hello"))

    def job_states(self):
        return [e["data"]["state"] for e in self.reader.events("job")]

    def wait_job_end(self, timeout=60):
        try:
            wait_for(lambda: self.job_states() and self.job_states()[-1] in ("done", "failed", "stopped")
                     and not self.inst.app.runner.job_active, timeout)
        except AssertionError:
            frames = [(f["event"], json.dumps(f["data"])[:300]) for f in self.reader.frames if f["event"] not in ("delta", "thinking")]
            lines = [str(x) for x in frames[-25:]] + ["stub requests: %d" % len(self.stub.requests)]
            raise AssertionError("job did not end; events: " + " || ".join(lines)) from None
        return self.reader.events("job")[-1]["data"]

    def notes(self):
        return [str(e["data"]["data"].get("message", "")) for e in self.reader.events("agent") if e["data"]["kind"] == "memory"]


class JobRouteTests(JobCase):
    def test_no_job_means_an_empty_object(self):
        s, _h, body = self.c.get("/api/job")
        self.assertEqual((s, body), (200, {}))

    def test_start_validates_the_body(self):
        for body in ({}, {"goal": ""}, {"goal": 5}, {"goal": "x" * 20_001}, {"goal": "g", "model": 3}):
            s, _h, out = self.c.post("/api/job/start", body)
            self.assertEqual(s, 400, body)
        s, _h, out = self.c.post("/api/job/start", {"goal": "g", "model": "nope"})
        self.assertIn(s, (400,))

    def test_the_routes_need_the_token_like_every_other(self):
        for method, path in (("GET", "/api/job"), ("POST", "/api/job/start"), ("POST", "/api/job/stop"), ("POST", "/api/job/resume")):
            s, _h, _b = self.c.request(method, path, {} if method == "POST" else None, cookie=False, header=False)
            self.assertIn(s, (401, 403), path)

    def test_stop_and_resume_without_a_job(self):
        s, _h, body = self.c.post("/api/job/stop")
        self.assertEqual((s, body["stopping"]), (200, False))
        s, _h, body = self.c.post("/api/job/resume")
        self.assertIn(s, (404, 400))

    def test_job_chat_text_needs_a_goal(self):
        s, _h, body = self.c.post("/api/run", {"task": "/job"})
        self.assertEqual(s, 400)
        self.assertIn("goal", body["error"])
        s, _h, body = self.c.post("/api/run", {"task": "/jobs are fun"})  # not the /job command: an ordinary task
        self.assertEqual(s, 200)
        self.finish_run()

    def test_a_job_file_left_running_shows_as_stopped_so_resume_is_offered(self):
        p = pk.Packet(goal="old goal", state="running", model="stub")
        p.milestones = [pk.new_milestone("One", "t", "x")]
        pk.save(self.ws, p)
        s, _h, body = self.c.get("/api/job")
        self.assertEqual(s, 200)
        self.assertEqual(body["state"], "stopped")
        self.assertIn("closed", body["reason"])
        self.assertFalse(body["live"])
        self.assertEqual(body["milestones"][0]["title"], "One")
        self.assertNotIn("task", body["milestones"][0])

    def test_stop_with_no_loop_writes_the_request_into_the_file(self):
        pk.save(self.ws, pk.Packet(goal="g", state="running"))
        s, _h, body = self.c.post("/api/job/stop")
        self.assertEqual((s, body["stopping"]), (200, True))
        self.assertTrue(pk.load(self.ws).stop_requested)

    def test_advanced_settings_hold_the_planner_choice(self):
        s, _h, body = self.c.get("/api/advanced")
        self.assertEqual((body["planner_model"], body["planner_model_id"]), ("claude-api", "claude-haiku-5-5"))
        s, _h, body = self.c.put("/api/advanced", {"planner_model_id": "claude-haiku-5-5-x"})
        self.assertEqual(s, 200)
        self.assertEqual(self.c.put("/api/advanced", {"planner_model": ""})[0], 400)
        self.assertEqual(self.c.put("/api/advanced", {"planner_model": 4})[0], 400)
        self.assertEqual(self.c.put("/api/advanced", {"planner_model": "a;b"})[0], 400)
        from trigami.job.settings import planner_settings
        self.assertEqual(planner_settings(self.home)["planner_model_id"], "claude-haiku-5-5-x")
        self.assertEqual(planner_settings(self.home)["job_planner"], "local")  # the default, also with planner_model saved

    def test_advanced_settings_hold_who_plans(self):
        self.assertEqual(self.c.get("/api/advanced")[2]["job_planner"], "local")
        for good in ("signin", "api", "local"):
            s, _h, body = self.c.put("/api/advanced", {"job_planner": good})
            self.assertEqual((s, body["job_planner"]), (200, good))
        for bad in ("", "cloud", 4, None, True):
            self.assertEqual(self.c.put("/api/advanced", {"job_planner": bad})[0], 400, bad)
        self.c.put("/api/advanced", {"job_planner": "signin"})
        from trigami.job.settings import planner_settings
        self.assertEqual(planner_settings(self.home)["job_planner"], "signin")

    def test_the_checkin_note_says_when_no_phone_is_paired(self):
        loop = mock.Mock()
        loop.packet.milestones = [{"title": "One"}]
        loop.stopping = True  # ends the wait at once
        self.inst.app._phone = None
        runner = self.inst.app.runner
        with mock.patch.object(runner, "_job_note") as note:
            runner._job_checkin(loop, 0, "digest", "", 0)
        msg = "No phone is paired (or the phone link is off), so the check-in was not sent to a phone."
        note.assert_any_call(msg)
        # A bridge that exists but is not paired (Settings was opened) sends nothing: the note is still written.
        self.inst.app._phone = mock.Mock(notify_text=mock.Mock(return_value=False))
        with mock.patch.object(runner, "_job_note") as note:
            runner._job_checkin(loop, 0, "digest", "", 0)
        note.assert_any_call(msg)
        # A paired phone that took the notice: no note.
        self.inst.app._phone = mock.Mock(notify_text=mock.Mock(return_value=True))
        with mock.patch.object(runner, "_job_note") as note:
            runner._job_checkin(loop, 0, "digest", "", 0)
        self.assertNotIn(mock.call(msg), note.call_args_list)


@needs_git
class JobRunTests(JobCase):
    def setUp(self):
        super().setUp()
        # The Windows sandbox grants folder rights with icacls, which is slow and not what these tests are about.
        from trigami.config import Settings, project_policy_path, save_settings
        save_settings(project_policy_path(self.ws, self.home), Settings(sandbox="off"))

    def test_a_whole_job_with_two_milestones(self):
        Approver(self, self.reader)
        self.stub.queue(OPENAI_PATH, oa_text(PLAN2), *one_milestone_run("a.py"), oa_text('{"unchanged": true}'),
                        *one_milestone_run("b.py"))
        s, _h, body = self.c.post("/api/run", {"task": "/job build two small files"})
        self.assertEqual((s, body), (200, {"job": True}))
        final = self.wait_job_end()
        self.assertEqual(final["state"], "done", final)
        self.assertEqual([m["state"] for m in final["milestones"]], ["passed", "passed"])
        self.assertEqual(final["goal"], "build two small files")
        states = self.job_states()
        self.assertEqual(states[0], "planning")
        self.assertIn("running", states)
        self.assertIn("planning with", " ".join(self.notes()).lower())
        self.assertTrue(any("this job's own model" in n for n in self.notes()), self.notes())
        # one run per milestone, each with its own run_start and run_end, and nothing resumed on its own
        self.assertEqual(len(self.reader.events("run_start")), 2)
        ends = [e["data"]["status"] for e in self.reader.events("run_end")]
        self.assertEqual(ends, ["done", "done"])
        warnings = [str(e["data"]["data"].get("message", "")) for e in self.reader.events("agent") if e["data"]["kind"] == "warning"]
        self.assertFalse(any("resuming on its own" in w for w in warnings), warnings)
        starts = [e["data"]["task"] for e in self.reader.events("run_start")]
        self.assertTrue(starts[0].startswith("Job, milestone 1 of 2: First file"), starts)
        # the files exist and each milestone is a commit
        self.assertTrue((self.ws / "a.py").exists() and (self.ws / "b.py").exists())
        self.assertEqual(git(self.ws, "log", "--format=%s").split(), ["Second", "file", "First", "file", "Trigami", "job", "baseline"])
        s, _h, snap = self.c.get("/api/job")
        self.assertEqual((snap["state"], snap["live"]), ("done", False))
        self.assertEqual(self.state()["running"], False)
        # the acceptance command ran through the shell tool and left audit rows
        audit = (self.home / "audit.jsonl")
        text = audit.read_text(encoding="utf-8") if audit.exists() else ""
        self.assertIn('"tool": "shell"', text)
        self.assertIn("milestone_passed", text)
        self.assertIn("job_git", text)

    def test_a_run_cannot_start_while_a_job_is_live(self):
        Approver(self, self.reader)
        self.stub.queue(OPENAI_PATH, oa_text(PLAN2), oa_calls(("s1", "shell", {"command": "python -c pass"})))
        self.c.post("/api/job/start", {"goal": "build two small files"})
        wait_for(lambda: self.reader.events("run_start"), 30)
        s, _h, body = self.c.post("/api/run", {"task": "hello"})
        self.assertEqual(s, 409)
        s, _h, body = self.c.post("/api/job/start", {"goal": "another"})
        self.assertEqual(s, 409)
        self.c.post("/api/job/stop")
        self.wait_job_end()

    def test_stop_cancels_the_active_run_and_the_job_stops(self):
        # The model's first call is a shell command that needs a card; nobody answers it. Stop denies it.
        self.stub.queue(OPENAI_PATH, oa_text(PLAN2), oa_calls(("s1", "shell", {"command": "python -c pass"})))
        s, _h, _b = self.c.post("/api/job/start", {"goal": "build two small files"})
        self.assertEqual(s, 200)
        wait_for(lambda: self.reader.events("confirm"), 30)
        self.assertEqual(self.c.post("/api/job/stop")[2]["stopping"], True)
        final = self.wait_job_end()
        self.assertEqual(final["state"], "stopped")
        self.assertEqual([m["state"] for m in final["milestones"]], ["pending", "pending"])
        self.assertEqual([e["data"]["status"] for e in self.reader.events("run_end")], ["canceled"])
        self.assertEqual(pk.load(self.ws).state, "stopped")

    def test_resume_goes_on_from_the_last_good_checkpoint(self):
        Approver(self, self.reader)
        # A stopped job: milestone one passed and is committed; a half-done file from the interrupted second one is left.
        (self.ws / "a.py").write_text("print('hi')\n", encoding="utf-8")
        git(self.ws, "init", "-q")
        git(self.ws, "add", "-A")
        git(self.ws, "-c", "user.name=T", "-c", "user.email=t@t", "commit", "-q", "-m", "First file")
        sha = git(self.ws, "rev-parse", "HEAD").strip()
        (self.ws / "half.txt").write_text("half done", encoding="utf-8")
        p = pk.Packet(goal="build two small files", state="stopped", model="stub", base_commit=sha, last_good=sha)
        p.milestones = [pk.new_milestone("First file", "Write a.py", "echo ok"), pk.new_milestone("Second file", "Write b.py", "echo ok")]
        p.milestones[0].update(state="passed", commit=sha, digest="Milestone 1 passed.")
        pk.save(self.ws, p)
        self.stub.queue(OPENAI_PATH, *one_milestone_run("b.py"))
        s, _h, body = self.c.post("/api/job/resume")
        self.assertEqual((s, body["started"]), (200, True))
        final = self.wait_job_end()
        self.assertEqual(final["state"], "done", final)
        self.assertFalse((self.ws / "half.txt").exists())
        self.assertTrue((self.ws / "b.py").exists())
        self.assertEqual(len(self.reader.events("run_start")), 1, "only the second milestone ran")
        self.assertEqual(self.c.post("/api/job/resume")[0], 409, "a finished job cannot be resumed")

    def test_a_project_switch_between_runs_never_sends_the_job_into_the_other_folder(self):
        from types import SimpleNamespace
        from trigami.ui.store import ApiError
        runner = self.inst.app.runner
        other = SimpleNamespace(workspace=self.dir / "somewhere-else", stopping=False, packet=None, run_limit=lambda: 5)
        with self.assertRaises(ApiError) as cm:
            runner._job_run_once(other, "stub", "do it", "", None, None)
        self.assertEqual(cm.exception.status, 409)
        self.assertIn("project changed", cm.exception.message)
        with self.assertRaises(ApiError):
            runner._job_test(other, "stub", "echo ok")
        self.assertIsNone(self.inst.app.run_id)
        self.assertEqual(self.reader.events("run_start"), [])

    def test_job_without_git_is_refused_in_plain_words(self):
        from unittest import mock
        with mock.patch("trigami.job.gitops.find_git", return_value=None):
            s, _h, body = self.c.post("/api/job/start", {"goal": "g"})
        self.assertEqual(s, 400)
        self.assertIn("git", body["error"])


if __name__ == "__main__":
    unittest.main()
