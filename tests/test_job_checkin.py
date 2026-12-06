"""Milestone check-ins (build 27 piece 4): the two project settings, the GUI pause between milestones (answered by a chat
message, ended by Stop or a timer, announced on the phone) and the command line prompt."""

import json
import threading
import tomllib
import unittest
from dataclasses import replace

from trigami.config import ConfigError, Settings, dump_toml, project_policy_path, save_settings
from trigami.job import cli as job_cli
from trigami.job import packet as pk
from trigami.job.loop import JobLoop
from trigami.ui import runner as runner_mod

from .stub_server import OPENAI_PATH, oa_text
from .test_job_ui import PLAN2, Approver, JobCase, needs_git, one_milestone_run
from .ui_harness import wait_for


class SettingsTests(unittest.TestCase):
    def test_defaults_and_round_trip(self):
        s = Settings()
        self.assertEqual((s.job_checkins, s.job_checkin_minutes), (False, 0))
        s2 = replace(s, job_checkins=True, job_checkin_minutes=45)
        self.assertEqual(Settings.from_dict(s2.to_dict()), s2)
        back = Settings.from_dict(tomllib.loads(dump_toml(s2)))
        self.assertEqual((back.job_checkins, back.job_checkin_minutes), (True, 45))

    def test_validation(self):
        for bad in ({"job_checkins": "yes"}, {"job_checkins": 1}, {"job_checkin_minutes": -1},
                    {"job_checkin_minutes": 1441}, {"job_checkin_minutes": "5"}, {"job_checkin_minutes": True},
                    {"job_checkin_minutes": 1.5}):
            with self.assertRaises(ConfigError, msg=bad):
                Settings.from_dict(bad)
        self.assertEqual(Settings.from_dict({"job_checkin_minutes": 1440}).job_checkin_minutes, 1440)


class RouteTests(JobCase):
    def test_project_access_route_saves_and_validates(self):
        projects = self.c.get("/api/projects")[2]
        proj = (projects["projects"] if isinstance(projects, dict) else projects)[0]
        url = f"/api/projects/{proj['id']}/access"
        for bad in ({"job_checkins": "x"}, {"job_checkin_minutes": 2000}, {"job_checkin_minutes": -3},
                    {"job_checkin_minutes": True}):
            self.assertEqual(self.c.put(url, bad)[0], 400, bad)
        self.assertEqual(self.c.put(url, {"job_checkins": True, "job_checkin_minutes": 20})[0], 200)
        pol = self.c.get("/api/policy")[2]["settings"]
        self.assertEqual((pol["job_checkins"], pol["job_checkin_minutes"]), (True, 20))

    def test_policy_route_round_trip(self):
        pol = self.c.get("/api/policy")[2]["settings"]
        self.assertEqual((pol["job_checkins"], pol["job_checkin_minutes"]), (False, 0))
        body = dict(pol, job_checkins=True, job_checkin_minutes=5)
        self.assertEqual(self.c.put("/api/policy", {"settings": body, "confirmed": True})[0], 200)
        pol = self.c.get("/api/policy")[2]["settings"]
        self.assertEqual((pol["job_checkins"], pol["job_checkin_minutes"]), (True, 5))
        self.assertEqual(self.c.put("/api/policy", {"settings": dict(pol, job_checkin_minutes=-1), "confirmed": True})[0], 400)


class FakePhone:
    def __init__(self):
        self.lines = []

    def notify_text(self, text):
        self.lines.append(text)
        return True

    def shutdown(self):
        pass


@needs_git
class GuiCheckinTests(JobCase):
    def setUp(self):
        super().setUp()
        self.setup_policy(True, 0)
        self.phone = FakePhone()
        self.inst.app._phone = self.phone

    def setup_policy(self, on, minutes):
        # The Windows sandbox grants folder rights with icacls, which is slow and not what these tests are about.
        save_settings(project_policy_path(self.ws, self.home),
                      Settings(sandbox="off", job_checkins=on, job_checkin_minutes=minutes))

    def queue_two(self):
        Approver(self, self.reader)
        self.stub.queue(OPENAI_PATH, oa_text(PLAN2), *one_milestone_run("a.py"), oa_text('{"unchanged": true}'),
                        *one_milestone_run("b.py"))

    def checkins(self):
        return [e["data"] for e in self.reader.events("agent") if e["data"]["kind"] == "job_checkin"]

    def start_and_wait(self):
        self.assertEqual(self.c.post("/api/run", {"task": "/job build two small files"})[0], 200)
        wait_for(lambda: self.checkins(), 60)
        wait_for(lambda: "waiting" in self.job_states(), 10)
        wait_for(lambda: self.inst.app.runner._checkin is not None, 10)

    def test_pauses_after_the_first_milestone_and_continue_resumes(self):
        self.queue_two()
        self.start_and_wait()
        ck = self.checkins()[0]["data"]
        self.assertEqual((ck["index"], ck["total"], ck["title"]), (1, 2, "First file"))
        self.assertIn("passed", ck["digest"])
        self.assertIn("Say continue", ck["message"])
        self.assertEqual(len(self.phone.lines), 1)
        self.assertIn("milestone 1 of 2 passed (First file)", self.phone.lines[0])
        self.assertEqual(pk.load(self.ws).state, "waiting")
        self.assertIsNone(self.inst.app.run_id)  # the run lock is not held while waiting
        self.assertEqual(len(self.reader.events("run_start")), 1)
        s, _h, body = self.c.post("/api/run", {"task": "Continue"})
        self.assertEqual((s, body), (200, {"checkin": True}))
        final = self.wait_job_end()
        self.assertEqual(final["state"], "done", final)
        self.assertEqual(len(self.checkins()), 1)  # none after the last milestone
        self.assertEqual(len(self.reader.events("run_start")), 2)
        self.assertNotIn("Note from the owner", json.dumps(self.chat_requests()))

    def test_a_note_reaches_the_next_milestone_task(self):
        self.queue_two()
        self.start_and_wait()
        s, _h, body = self.c.post("/api/run", {"task": "use tabs, not spaces"})
        self.assertEqual((s, body), (200, {"checkin": True}))
        final = self.wait_job_end()
        self.assertEqual(final["state"], "done", final)
        self.assertIn("Note from the owner: use tabs, not spaces", json.dumps(self.chat_requests()))

    def test_a_message_while_nothing_waits_is_not_taken(self):
        self.assertFalse(self.inst.app.runner.answer_checkin("continue"))
        self.assertFalse(self.inst.app.runner.answer_checkin(5))

    def test_stop_during_the_wait_stops_the_job(self):
        self.queue_two()
        self.start_and_wait()
        self.c.post("/api/job/stop")
        final = self.wait_job_end()
        self.assertEqual(final["state"], "stopped", final)
        self.assertEqual([m["state"] for m in final["milestones"]], ["passed", "pending"])
        self.assertEqual(len(self.reader.events("run_start")), 1)

    def test_it_continues_on_its_own_after_the_minutes(self):
        self.setup_policy(True, 1)
        old = runner_mod.CHECKIN_SECONDS_PER_MINUTE
        runner_mod.CHECKIN_SECONDS_PER_MINUTE = 0.3
        self.addCleanup(setattr, runner_mod, "CHECKIN_SECONDS_PER_MINUTE", old)
        self.queue_two()
        self.assertEqual(self.c.post("/api/run", {"task": "/job build two small files"})[0], 200)
        final = self.wait_job_end()
        self.assertEqual(final["state"], "done", final)
        self.assertEqual(len(self.checkins()), 1)
        self.assertTrue(any("continuing on its own" in n for n in self.notes()), self.notes())

    def test_off_means_no_pause(self):
        self.setup_policy(False, 0)
        self.queue_two()
        self.assertEqual(self.c.post("/api/run", {"task": "/job build two small files"})[0], 200)
        final = self.wait_job_end()
        self.assertEqual(final["state"], "done", final)
        self.assertEqual(self.checkins(), [])
        self.assertNotIn("waiting", self.job_states())
        self.assertFalse(any("milestone 1 of 2" in line for line in self.phone.lines), self.phone.lines)


class LoopHookTests(unittest.TestCase):
    def test_no_hook_by_default(self):
        self.assertIsNone(JobLoop("x", None, None, None, None).checkin)


class CliTests(unittest.TestCase):
    class Loop:
        stopping = False

    def test_enter_continues_and_text_is_the_note(self):
        self.assertEqual(job_cli.ask_checkin(self.Loop(), 0, "Milestone 1 passed.", "", read=lambda prompt: ""), "")
        self.assertEqual(job_cli.ask_checkin(self.Loop(), 0, "d", "a.py | 1 +", read=lambda prompt: " keep it short "), "keep it short")
        self.assertEqual(job_cli.ask_checkin(self.Loop(), 0, "d", "", read=lambda prompt: "Continue"), "")

    def test_the_prompt_text(self):
        seen = []
        job_cli.ask_checkin(self.Loop(), 1, "d", "", read=lambda prompt: seen.append(prompt) or "")
        self.assertEqual(seen, ["Milestone 2 passed. Press Enter to continue, or type a note: "])

    def test_stop_ends_the_prompt(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        loop = self.Loop()
        loop.stopping = True
        self.assertEqual(job_cli.ask_checkin(loop, 0, "d", "", read=lambda prompt: gate.wait(5) and "x", poll=0.01), "")

    def test_not_a_tty_never_pauses(self):
        class NoTty:
            def isatty(self):
                return False

        class Tty:
            def isatty(self):
                return True

        self.assertFalse(job_cli._is_tty(NoTty()))
        self.assertTrue(job_cli._is_tty(Tty()))
        self.assertFalse(job_cli._is_tty(object()))


if __name__ == "__main__":
    unittest.main()
