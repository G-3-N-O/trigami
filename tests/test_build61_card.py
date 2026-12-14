"""Build 61, 9f: the honest end-of-run card (done, not done, left behind, not verified)."""
import unittest

from trigami import runcard

from .gate_helpers import GateCase, ScriptProvider, call, say


class CardFactsTests(unittest.TestCase):
    def test_every_card_has_the_three_parts(self):
        c = runcard.build_card("done", 5, 12, {}, {"plan_done": ["write the script"], "plan_open": ["test it"], "written": ["bot.py"],
                                                    "remote_written": ["box: C:\\work\\scratch.ps1"], "jobs_running": ["box: robocopy a b"]})
        self.assertEqual(c["done"][0], "write the script")
        self.assertIn("Wrote or changed 1 file", c["done"][1])
        self.assertEqual(c["not_done"], ["test it"])
        self.assertTrue(any("Still running on another machine" in x for x in c["left_behind"]))
        self.assertTrue(any("scratch.ps1" in x for x in c["left_behind"]))
        for key in ("done", "not_done", "left_behind"):
            self.assertIn(key, c)

    def test_it_says_when_the_changes_were_not_checked(self):
        c = runcard.build_card("done", 3, 5, {}, {"written": ["a.py"]})
        self.assertIn("The changes were not checked by running tests", c["not_verified"])
        c2 = runcard.build_card("done", 3, 5, {}, {"written": ["a.py"], "tests": "passed"})
        self.assertNotIn("The changes were not checked by running tests", c2["not_verified"])
        self.assertTrue(c2["verified"])

    def test_a_stopped_run_says_why_in_not_done(self):
        c = runcard.build_card("budget", 40, 90, {}, {})
        self.assertIn("step limit", c["not_done"][0])
        self.assertEqual(c["state"], "stopped")

    def test_the_model_cannot_fill_the_new_parts(self):
        c = runcard.build_card("done", 1, 1, {"done": ["I did everything"], "left_behind": ["nothing"]}, {})
        self.assertEqual((c["done"], c["left_behind"]), ([], []))

    def test_clean_card_and_lines_keep_the_parts(self):
        c = runcard.build_card("done", 5, 12, {}, {"plan_done": ["a"], "plan_open": ["b"], "jobs_running": ["box: x"]})
        again = runcard.clean_card(c)
        self.assertEqual((again["done"], again["not_done"]), (["a"], ["b"]))
        text = runcard.card_text(c)
        for head in ("Done:", "Not done:", "Left behind:"):
            self.assertIn(head, text)


class AgentCardTests(GateCase):
    def test_declining_the_edit_is_not_a_finished_task(self):
        from trigami.notify.notifier import kind_for
        provider = ScriptProvider(call("read_file", path="a.txt"),
                                  call("edit_file", path="a.txt", old_text="hello", new_text="hi"),
                                  say("The change was not applied."))
        agent = self.agent(provider)
        agent.executor.confirm = lambda *args: False
        res = agent.run("Change hello to hi in a.txt")
        self.assertEqual(res.status, "done")  # the model answered, so there is no automatic retry
        self.assertEqual((self.root / "a.txt").read_text(), "hello from a")
        card = runcard.clean_card(runcard.build_card(res.status, res.steps, 1, {"next_steps": ["Try again"]}, res.facts))
        self.assertEqual(card["state"], "stopped")
        self.assertIn("The file change was declined.", card["not_done"])
        self.assertEqual(kind_for({"status": res.status, "card": card}), "run_stopped")

    def test_later_file_success_and_new_runs_clear_a_decline(self):
        agent = self.agent(ScriptProvider(say("A new answer.")))
        agent._card_note("write_file", {"path": "a.txt"}, "declined", "")
        agent._card_note("read_file", {"path": "a.txt"}, "ok", "hello")
        agent._card_note("write_file", {"path": "b.txt"}, "ok", "written")
        agent._card_note("edit_file", {"path": "a.txt"}, "ok", "error: no match")
        self.assertTrue(agent._card_facts().get("file_change_declined"))
        agent._card_note("edit_file", {"path": "./a.txt"}, "ok", "edited")
        self.assertFalse(agent._card_facts().get("file_change_declined"))
        agent._card_note("edit_file", {"path": "a.txt"}, "declined", "")
        res = agent.run("Say hello")
        self.assertFalse(res.facts.get("file_change_declined"))
        self.assertEqual(runcard.build_card("done", 1, 1, res.card, res.facts)["state"], "finished")

    def test_the_agent_reports_what_it_saw_not_what_it_claims(self):
        provider = ScriptProvider(call("plan", action="set", steps="read the file\nwrite the notes"), call("read_file", path="a.txt"),
                                  call("plan", action="done", step=1), say("All done, everything is finished."))
        res = self.agent(provider).run("read a and write notes")
        c = runcard.build_card(res.status, res.steps, 1, res.card, res.facts)
        self.assertIn("read the file", c["done"])
        self.assertIn("write the notes", c["not_done"])

    def test_remote_jobs_and_files_are_tracked(self):
        agent = self.agent(ScriptProvider())
        agent._card_note("remote_write_file", {"host": "box", "path": "C:\\w\\s.ps1"}, "ok", "written")
        agent._card_note("remote_job_start", {"host": "box", "command": "robocopy a b"}, "ok", "background job j1 started. Check on it")
        facts = agent._card_facts()
        self.assertEqual(len(facts["jobs_running"]), 1)
        self.assertEqual(len(facts["remote_written"]), 1)
        agent._card_note("remote_job_stop", {"host": "box", "job": "j1"}, "ok", "stopped")
        self.assertEqual(agent._card_facts()["jobs_running"], [])


if __name__ == "__main__":
    unittest.main()
