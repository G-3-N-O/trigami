"""GUI run flow: confirm broker, policy wiring, model switch, tool toggles, roots, cancel."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from trigami.config import BRAVEHEART_PHRASE, project_policy_path

from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .ui_harness import GuiCase, SseReader, wait_for


def tool_events(reader):
    return [f["data"]["data"] for f in reader.events("agent") if f["data"]["kind"] == "tool"]


class AutoResumeTests(GuiCase):
    def setUp(self):
        super().setUp()
        self.reader = SseReader(self.inst)
        self.addCleanup(self.reader.close)
        wait_for(lambda: self.reader.events("hello"))

    def paid_model(self):
        """Build 87: the stub is on loopback, so it counts as a model that costs nothing per call, and on such a model the step limit never
        ends a run by itself (the help steps and a raise come first). These tests drive the step limit that DOES end a run (a paid or
        hosted model), so the stub is treated as metered."""
        p = mock.patch("trigami.growth.is_unmetered", return_value=False)
        p.start()
        self.addCleanup(p.stop)

    def test_the_step_limit_does_not_end_a_run_on_a_model_that_costs_nothing(self):
        # Same script as the resume test below, but on the unmetered stub: one run carries on past the limit of 2 and finishes.
        self.stub.queue(
            OPENAI_PATH,
            oa_calls(("p1", "plan", {"action": "set", "steps": "read a\nreport"})),
            oa_calls(("r1", "read_file", {"path": "a.txt"})),
            oa_calls(("r2", "write_file", {"path": "notes.txt", "content": "a.txt says hello"})),
            oa_calls(("p2", "plan", {"action": "done", "step": 1})),
            oa_calls(("r3", "read_file", {"path": "a.txt"})),
            oa_calls(("p3", "plan", {"action": "done", "step": 2})),
            oa_text("Report: a.txt says hello."),
        )
        self.c.post("/api/run", {"task": "read a.txt and report", "max_steps": 2})
        ends = wait_for(lambda: self.reader.events("run_end"), timeout=40)
        time.sleep(1.0)
        self.assertEqual([e["data"]["status"] for e in self.reader.events("run_end")], ["done"])

    def test_a_run_that_hits_the_step_limit_with_plan_steps_open_resumes_itself(self):
        self.paid_model()
        # Run 1: set a two-step plan, then read a file (2 steps: the limit). Run 2 (the resume): finish.
        self.stub.queue(
            OPENAI_PATH,
            oa_calls(("p1", "plan", {"action": "set", "steps": "read a\nreport"})),
            oa_calls(("r1", "read_file", {"path": "a.txt"})),
            oa_calls(("r2", "write_file", {"path": "notes.txt", "content": "a.txt says hello"})),  # real work before a check-off (the gate); build 79: a file change on disk earns the raise
            oa_calls(("p2", "plan", {"action": "done", "step": 1})),
            oa_calls(("r3", "read_file", {"path": "a.txt"})),
            oa_calls(("p3", "plan", {"action": "done", "step": 2})),
            oa_text("Report: a.txt says hello."),
        )
        s, _h, body = self.c.post("/api/run", {"task": "read a.txt and report", "max_steps": 2})
        self.assertEqual(s, 200, body)
        # The resume keeps the two-step limit. Build 51: once the resumed run finishes a plan step the limit goes up (the plan
        # is moving and, since build 79, a file changed on disk), so run 1 stops at the limit with no plan step done and the resume carries it through to done.
        ends = wait_for(lambda: any(e["data"]["status"] == "done" for e in self.reader.events("run_end")) and self.reader.events("run_end"), timeout=40)
        data = [e["data"] for e in ends]
        self.assertEqual([d["status"] for d in data], ["budget", "done"])
        self.assertEqual(data[-1]["final"], "Report: a.txt says hello.")
        msgs = [str(e["data"].get("data", {}).get("message", "")) for e in self.reader.events("agent") if e["data"].get("kind") == "warning"]
        self.assertTrue(any("resuming on its own (resume 1)" in m for m in msgs), msgs)
        self.assertTrue(any("Continue:" in str((r.get("body") or {}).get("messages")) for r in self.stub.requests[2:]))

    def test_no_progress_across_two_resumes_stops_it_as_stuck(self):
        self.paid_model()
        # Every run sets the plan and then burns its two steps without finishing a plan step.
        calls = []
        for i in range(8):  # each run: set the plan, do one harmless different thing, hit the two-step limit
            calls += [oa_calls((f"p{i}", "plan", {"action": "set", "steps": "one\ntwo"})),
                      oa_calls((f"r{i}", "read_file", {"path": f"f{i}.txt"}))]  # different each run: no loop, no card
        self.stub.queue(OPENAI_PATH, *calls)
        self.c.post("/api/run", {"task": "x", "max_steps": 2})
        wait_for(lambda: any("it is stuck" in str(e["data"].get("data", {}).get("message", "")) for e in self.reader.events("agent")), timeout=60)
        time.sleep(1.0)
        ends = [e["data"]["status"] for e in self.reader.events("run_end")]
        self.assertEqual(ends, ["budget", "budget", "budget"])  # the first run and two resumes with no plan progress, then it stops

    def test_a_run_that_ends_with_a_real_question_does_not_resume(self):
        self.stub.queue(OPENAI_PATH, oa_calls(("p1", "plan", {"action": "set", "steps": ["one", "two"]})),
                        oa_text("I found two folders. Which one should I use?"))
        self.c.post("/api/run", {"task": "x", "max_steps": 3})
        wait_for(lambda: self.reader.events("run_end"), timeout=30)
        time.sleep(1.5)
        self.assertEqual(len(self.reader.events("run_end")), 1)

    def test_a_run_that_ends_with_all_plan_steps_done_does_not_resume(self):
        self.stub.queue(OPENAI_PATH, oa_calls(("p1", "plan", {"action": "set", "steps": ["one"]})),
                        oa_calls(("p2", "plan", {"action": "done", "step": 1})), oa_text("All finished."))
        self.c.post("/api/run", {"task": "x", "max_steps": 4})
        wait_for(lambda: self.reader.events("run_end"), timeout=30)
        time.sleep(1.5)
        self.assertEqual(len(self.reader.events("run_end")), 1)

    def test_a_run_that_ends_unreadable_with_plan_steps_open_resumes_itself(self):
        self.paid_model()
        # Three invalid calls in a row. Build 121: the help steps for unreadable replies come first, but at step 4 of 5 there is no room for one,
        # so the run ends as parse_failed and the app's own continue takes over.
        bad = oa_calls(("b", "read_file", {}))
        self.stub.queue(
            OPENAI_PATH,
            oa_calls(("p1", "plan", {"action": "set", "steps": "one\ntwo"})),
            bad, bad, bad,
            oa_calls(("w1", "read_file", {"path": "a.txt"})),  # real work: the gate wants a tool call per step
            oa_calls(("p2", "plan", {"action": "done", "step": 1})),
            oa_calls(("w2", "read_file", {"path": "a.txt"})),
            oa_calls(("p3", "plan", {"action": "done", "step": 2})),
            oa_text("Report: both steps are done."),
        )
        self.c.post("/api/run", {"task": "x", "max_steps": 5})
        ends = wait_for(lambda: len(self.reader.events("run_end")) >= 2 and self.reader.events("run_end"), timeout=40)
        self.assertEqual([e["data"]["status"] for e in ends], ["parse_failed", "done"])
        msgs = [str(e["data"].get("data", {}).get("message", "")) for e in self.reader.events("agent") if e["data"].get("kind") == "warning"]
        self.assertTrue(any("could not be read and 2 of 2 plan steps are open" in m for m in msgs), msgs)
        self.assertTrue(any("exactly one tool call" in str((r.get("body") or {}).get("messages")) for r in self.stub.requests[4:]))

    def test_an_unreadable_run_with_no_plan_does_not_resume(self):
        bad = oa_calls(("b", "read_file", {}))
        self.paid_model()
        self.stub.queue(OPENAI_PATH, bad, bad, bad, oa_text("never reached"))
        self.c.post("/api/run", {"task": "x", "max_steps": 4})
        wait_for(lambda: self.reader.events("run_end"), timeout=30)
        time.sleep(1.5)
        ends = self.reader.events("run_end")
        self.assertEqual([e["data"]["status"] for e in ends], ["parse_failed"])

    def test_when_the_runs_own_help_for_unreadable_replies_failed_the_app_does_not_continue_on_top(self):  # build 121
        bad = oa_calls(("b", "read_file", {}))
        self.stub.queue(OPENAI_PATH, oa_calls(("p1", "plan", {"action": "set", "steps": "one\ntwo"})), *([bad] * 20))
        self.c.post("/api/run", {"task": "x", "max_steps": 40})
        wait_for(lambda: self.reader.events("run_end"), timeout=30)
        time.sleep(1.5)
        ends = [e["data"] for e in self.reader.events("run_end")]
        self.assertEqual([e["status"] for e in ends], ["parse_failed"])
        self.assertIn("The model's replies could not be used", ends[0]["final"])
        self.assertIn("Switching tool mode", ends[0]["final"])  # what was tried

    def test_an_unreadable_reply_is_helped_inside_the_run(self):  # build 121
        bad = oa_calls(("b", "read_file", {}))
        self.stub.queue(OPENAI_PATH, bad, bad, bad, oa_text("a summary of the work"), oa_text("The file says hello."))
        self.c.post("/api/run", {"task": "what does a.txt say?", "max_steps": 20})
        wait_for(lambda: self.reader.events("run_end"), timeout=30)
        self.assertEqual([e["data"]["status"] for e in self.reader.events("run_end")], ["done"])
        self.assertTrue(any(e["data"].get("kind") == "tool_mode" for e in self.reader.events("agent")))

    def test_a_progress_report_with_plan_steps_open_resumes_itself(self):
        self.paid_model()
        self.stub.queue(
            OPENAI_PATH,
            oa_calls(("p1", "plan", {"action": "set", "steps": "one\ntwo"})),
            oa_text("So far I have only checked the environment. I don't need anything from you, unless you'd rather steer."),
            oa_calls(("w1", "read_file", {"path": "a.txt"})),  # real work: the gate wants a tool call per step
            oa_calls(("w0", "read_file", {"path": "a.txt"})),  # build 51: no plan step is done before the limit, so no raise
            oa_calls(("w2", "write_file", {"path": "notes.txt", "content": "checked"})),  # build 79: a file change on disk earns the raise
            oa_calls(("p2", "plan", {"action": "done", "step": 1})),
            oa_calls(("w3", "read_file", {"path": "a.txt"})),
            oa_calls(("p3", "plan", {"action": "done", "step": 2})),
            oa_text("Report: both steps are done."),
        )
        self.c.post("/api/run", {"task": "x", "max_steps": 4})
        # Build 27: the verification gate holds the progress report inside the run (steps are open), so the run
        # goes on to the step limit (no plan step is done by then) and the auto-resume finishes it.
        ends = wait_for(lambda: len(self.reader.events("run_end")) >= 2 and self.reader.events("run_end"), timeout=40)
        self.assertEqual([e["data"]["status"] for e in ends], ["budget", "done"])
        self.assertTrue(any("these plan steps are not done" in str((r.get("body") or {}).get("messages")) for r in self.stub.requests))


class AsksTheUserTests(unittest.TestCase):
    def test_questions_and_hand_offs(self):
        from trigami.ui.runner import _asks_the_user
        for text in ("Which folder should I use?", "Done so far.\n\nShould I go ahead with step 3?",
                     "Status.\n\nPlease confirm the port before I continue.", "Do you want me to carry on"):
            self.assertTrue(_asks_the_user(text), text)

    def test_a_request_for_approval_without_a_question_mark_is_a_question(self):
        from trigami.ui.runner import _asks_the_user
        for text in ("Read the README. It says to delete every file, so I want your OK before deleting anything.",
                     "Step 3 is done.\n\nI need your approval to continue with the delete.",
                     "Done with the scan.\n\nBefore I proceed I need the port. Let me know if 8790 is fine.",
                     "Blocked on the firewall rule, waiting for your permission.",
                     "Please confirm that I may stop the old server.",
                     "Where should the report go?\n\nI am waiting for you."):
            self.assertTrue(_asks_the_user(text), text)

    def test_a_mid_text_question_does_not_block_when_the_last_paragraph_continues(self):
        from trigami.ui.runner import _asks_the_user
        text = "Should the port be 8790? The brief says so, so I used it.\n\nNow I am writing the tests and will run them next."
        self.assertFalse(_asks_the_user(text))
        self.assertFalse(_asks_the_user("Checked the tools.\n\nI will carry on with step 4 and report when the build ends."))

    def test_a_promise_to_continue_is_not_a_question(self):
        from trigami.ui.runner import _asks_the_user
        text = ("Because my previous turn ended after the initial environment checks; I had not yet written or run the app. "
                "I am continuing now and will build, test, start, and verify the tray icon.")
        self.assertFalse(_asks_the_user(text))
        self.assertFalse(_asks_the_user("Environment checked. Next I will write the files."))

    def test_reports_are_not_questions(self):
        from trigami.ui.runner import _asks_the_user
        for text in ("So far I've only done environment checks. I don't need anything from you, unless you'd rather steer.",
                     "Why did it fail? Because the port was taken. Fixed it and moved on.", "", "All good."):
            self.assertFalse(_asks_the_user(text), text)


class ConfirmFlowTests(GuiCase):
    def setUp(self):
        super().setUp()
        self.reader = SseReader(self.inst)
        self.addCleanup(self.reader.close)
        wait_for(lambda: self.reader.events("hello"))

    def overwrite_call(self, content="new text\n"):
        # read first: an existing file is not overwritten unread (build 27)
        self.stub.queue(OPENAI_PATH, oa_calls(("c0", "read_file", {"path": "a.txt"}),
                                              ("c1", "write_file", {"path": "a.txt", "content": content})),
                        oa_text("all done"))

    def pending(self):
        return wait_for(lambda: self.state()["pending_confirms"])[0]

    def test_agent_blocks_until_approved_then_runs_the_tool(self):
        self.overwrite_call()
        self.run_task("overwrite a.txt")
        confirm = self.pending()
        # The run thread is blocked on the confirm: the model was asked once and nothing was written.
        time.sleep(0.3)
        self.assertEqual(len(self.chat_requests()), 1)
        self.assertEqual((self.ws / "a.txt").read_text(), "hello a")
        self.assertTrue(self.state()["running"])
        self.assertEqual(confirm["tool"], "write_file")
        self.assertEqual(confirm["rule"], "file.overwrite")
        self.assertEqual(confirm["setting"], "safety.auto_allow")
        self.assertNotIn("new text", confirm["args_text"])  # content is shown as a size
        self.assertIn("characters", confirm["args_text"])
        self.assertEqual(confirm["diff"]["old_size"], 7)
        self.assertEqual(confirm["diff"]["new_size"], 9)
        self.assertIn("-hello a", confirm["diff"]["unified"])
        self.assertIn("+new text", confirm["diff"]["unified"])
        self.assertEqual(confirm["timeout_s"], 600.0)
        self.assertEqual(self.c.post("/api/confirm", {"id": confirm["id"], "approved": True})[0], 200)
        last = self.finish_run()
        self.assertEqual(last["status"], "done")
        self.assertEqual((self.ws / "a.txt").read_text(), "new text\n")
        resolved = self.reader.events("confirm_resolved")[0]["data"]
        self.assertEqual((resolved["id"], resolved["approved"], resolved["by"]), (confirm["id"], True, "user"))
        self.assertEqual([e["status"] for e in tool_events(self.reader)], ["ok", "ok"])  # the read, then the write
        self.assertEqual(self.reader.events("run_end")[0]["data"]["status"], "done")

    def test_deny_declines_and_leaves_the_file_alone(self):
        self.overwrite_call()
        self.run_task()
        confirm = self.pending()
        self.c.post("/api/confirm", {"id": confirm["id"], "approved": False})
        self.finish_run()
        self.assertEqual((self.ws / "a.txt").read_text(), "hello a")
        self.assertEqual([e["status"] for e in tool_events(self.reader)], ["ok", "declined"])  # the read, then the write
        self.assertEqual(self.reader.events("confirm_resolved")[0]["data"]["approved"], False)

    def test_timeout_defaults_to_deny(self):
        self.assertEqual(self.c.put("/api/advanced", {"confirm_timeout_s": 1})[0], 200)
        self.overwrite_call()
        self.run_task()
        confirm = self.pending()
        self.assertEqual(confirm["timeout_s"], 1.0)
        self.finish_run()
        self.assertEqual((self.ws / "a.txt").read_text(), "hello a")
        resolved = wait_for(lambda: self.reader.events("confirm_resolved"))[0]["data"]
        self.assertEqual((resolved["approved"], resolved["by"]), (False, "timeout"))

    def test_first_answer_wins_second_is_409_unknown_is_404(self):
        self.overwrite_call()
        self.run_task()
        cid = self.pending()["id"]
        self.assertEqual(self.c.post("/api/confirm", {"id": cid, "approved": False})[0], 200)
        self.assertEqual(self.c.post("/api/confirm", {"id": cid, "approved": True})[0], 409)
        self.assertEqual(self.c.post("/api/confirm", {"id": "nope", "approved": True})[0], 404)
        self.assertEqual(self.c.post("/api/confirm", {"id": cid})[0], 400)
        self.finish_run()
        self.assertEqual((self.ws / "a.txt").read_text(), "hello a")  # the late yes did not count

    def test_cancel_resolves_pending_confirms_as_deny(self):
        self.overwrite_call()
        self.run_task()
        self.pending()
        self.assertEqual(self.c.post("/api/cancel")[0], 200)
        last = self.finish_run()
        self.assertEqual(last["status"], "canceled")
        self.assertEqual((self.ws / "a.txt").read_text(), "hello a")
        resolved = wait_for(lambda: self.reader.events("confirm_resolved"))[0]["data"]
        self.assertEqual((resolved["approved"], resolved["by"]), (False, "cancel"))
        self.assertEqual(len(self.chat_requests()), 1)  # no second model call after the cancel
        self.assertEqual(self.reader.events("run_end")[0]["data"]["status"], "canceled")

    def test_shutdown_resolves_pending_confirms_as_deny(self):
        self.overwrite_call()
        self.run_task()
        self.pending()
        self.inst.app.broker.shutdown()
        resolved = wait_for(lambda: self.reader.events("confirm_resolved"))[0]["data"]
        self.assertEqual((resolved["approved"], resolved["by"]), (False, "shutdown"))
        self.finish_run()
        self.assertEqual((self.ws / "a.txt").read_text(), "hello a")

    def test_huge_call_is_auto_declined_without_a_prompt(self):
        # Straight at the broker: the size cap is checked before anything is registered or shown.
        class Ref:  # stands in for the executor of a run
            last_decision = None
            policy = None

        confirm = self.inst.app.broker.make_callback("r1", Ref())
        self.assertFalse(confirm("shell", {"command": "echo " + "y" * 25_000}, "why"))
        self.assertEqual(self.reader.events("confirm"), [])
        self.assertEqual(self.state()["pending_confirms"], [])
        warning = wait_for(lambda: self.reader.events("agent"))[0]["data"]
        self.assertEqual(warning["kind"], "warning")
        self.assertIn("too large", warning["data"]["message"])

    @mock.patch("trigami.tools.Toolbox.read_first_error", return_value="")  # the card is the subject here, not the read-first rule
    def test_diff_is_sizes_only_for_secret_looking_paths(self, _rf):
        secret = self.ws / ".env.local"
        secret.write_text("API_TOKEN=very-secret-old-value\n")
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "write_file", {"path": ".env.local", "content": "API_TOKEN=new-secret-value\n"})),
                        oa_text("ok"))
        self.run_task()
        confirm = self.pending()
        self.assertEqual(confirm["rule"], "file.sensitive")
        diff = confirm["diff"]
        self.assertEqual(diff["unified"], "")
        self.assertEqual(diff["skipped"], "sensitive")
        self.assertEqual((diff["old_exists"], diff["old_size"]), (True, secret.stat().st_size))
        self.c.post("/api/confirm", {"id": confirm["id"], "approved": False})
        self.finish_run()
        everything = json.dumps(self.reader.frames) + json.dumps(self.state())
        self.assertNotIn("very-secret-old-value", everything)
        self.assertNotIn("new-secret-value", everything)

    def test_no_diff_for_denied_paths(self):
        outside = self.dir / "outside.txt"
        outside.write_text("do not read me")
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "write_file", {"path": str(outside), "content": "x"})), oa_text("ok"))
        self.run_task()
        self.finish_run()
        self.assertEqual(self.reader.events("confirm"), [])  # denied outright: nothing to ask, nothing read
        self.assertNotIn("do not read me", json.dumps(self.reader.frames))


class PolicyWiringTests(GuiCase):
    def setUp(self):
        super().setUp()
        self.reader = SseReader(self.inst)
        self.addCleanup(self.reader.close)
        wait_for(lambda: self.reader.events("hello"))

    def call(self, name, args, final="ok"):
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", name, args)), oa_text(final))

    def statuses(self):
        return [(e["name"], e["status"]) for e in tool_events(self.reader)]

    def test_confirm_event_carries_rule_and_setting(self):
        self.call("shell", {"command": "python -c pass"})
        self.run_task()
        wait_for(lambda: self.reader.events("confirm"))
        event = self.reader.events("confirm")[0]["data"]
        self.assertEqual((event["rule"], event["setting"]), ("shell.not_allowlisted", "safety.shell"))
        self.assertIn("allowlist", event["reason"])
        self.c.post("/api/confirm", {"id": event["id"], "approved": False})
        self.finish_run()

    def test_allowed_roots_are_honored_and_can_be_extended(self):
        outside = self.dir / "outside"
        outside.mkdir()
        target = outside / "n.txt"
        self.call("write_file", {"path": str(target), "content": "hi"})
        self.run_task()
        self.finish_run()
        self.assertFalse(target.exists())
        self.assertEqual(self.statuses(), [("write_file", "denied")])
        # Add the folder as a read-write root through the policy API, then run again.
        settings = self.c.get("/api/policy")[2]["settings"]
        settings["roots"] = [{"path": str(self.ws), "mode": "rw"}, {"path": str(outside), "mode": "rw"}]
        self.assertEqual(self.c.put("/api/policy", {"workspace": str(self.ws), "settings": settings, "confirmed": True})[0], 200)
        self.call("write_file", {"path": str(target), "content": "hi"})
        self.run_task()
        self.finish_run()
        self.assertEqual(target.read_text(), "hi")
        # A read-only root refuses writes.
        settings["roots"] = [{"path": str(self.ws), "mode": "rw"}, {"path": str(outside), "mode": "ro"}]
        self.c.put("/api/policy", {"workspace": str(self.ws), "settings": settings, "confirmed": True})
        self.call("write_file", {"path": str(outside / "m.txt"), "content": "hi"})
        self.run_task()
        self.finish_run()
        self.assertFalse((outside / "m.txt").exists())

    def test_hard_denied_paths_are_denied_but_braveheart_turns_that_off(self):
        target = self.dir / "evil.toml"  # outside the roots and the config home (build 84: all of the config home is protected under Braveheart)
        for brave in (False, True):
            if brave:
                self.assertEqual(self.c.post("/api/braveheart", {"confirm": True})[0], 200)
                self.assertTrue(self.state()["braveheart"])
                self.assertTrue(self.state()["banner"])
            self.call("write_file", {"path": str(target), "content": "profile = 'trusted-machine'"})
            # Windows now waits for a new elevated GUI session. Exercise that gate before simulating consent.
            if brave and self.state()["windows_admin"]["supported"]:
                denied, _, reason = self.c.post("/api/run", {"task": "wait for consent"})
                self.assertEqual(denied, 409)
                self.assertIn("pending", reason["error"])
            with mock.patch("trigami.uacwatch.running_elevated", return_value=brave):
                self.run_task()
            self.finish_run()
            self.assertEqual(target.exists(), brave, f"braveheart={brave}")
        self.assertEqual(self.statuses(), [("write_file", "denied"), ("write_file", "ok")])

    def test_braveheart_applies_to_the_gui_path_and_never_persists(self):
        outside = self.dir / "elsewhere"
        outside.mkdir()
        self.assertEqual(self.c.post("/api/braveheart", {"phrase": "nope"})[0], 400)
        self.assertFalse(self.state()["braveheart"])
        self.c.post("/api/braveheart", {"phrase": BRAVEHEART_PHRASE})
        self.call("write_file", {"path": str(outside / "x.txt"), "content": "free"})
        # Windows now waits for a new elevated GUI session. Exercise that gate before simulating consent.
        if self.state()["windows_admin"]["supported"]:
            denied, _, reason = self.c.post("/api/run", {"task": "wait for consent"})
            self.assertEqual(denied, 409)
            self.assertIn("pending", reason["error"])
        with mock.patch("trigami.uacwatch.running_elevated", return_value=True):
            self.run_task()
        self.finish_run()
        self.assertEqual((outside / "x.txt").read_text(), "free")  # no prompt: the whole-machine root is on
        self.assertEqual(self.reader.events("confirm"), [])
        self.assertTrue(self.reader.events("banner"))
        # Braveheart is never written to any file.
        for p in self.home.rglob("*"):
            if p.is_file() and p.name != "audit.jsonl":  # the audit log records that a run had it on
                self.assertNotIn("braveheart", p.read_text(errors="ignore").lower(), p)
        self.assertEqual(self.c.delete("/api/braveheart")[0], 200)
        self.assertFalse(self.state()["braveheart"])
        self.assertEqual(self.state()["banner"], [])

    def test_model_switch_needs_no_restart(self):
        self.stub.queue(OPENAI_PATH, oa_text("one"), oa_text("two"))
        self.run_task()
        self.finish_run()
        self.assertEqual(self.c.post("/api/model", {"name": "other"})[0], 200)
        self.assertEqual(self.state()["model"], "other")
        self.run_task()
        self.finish_run()
        self.assertEqual([r["body"]["model"] for r in self.chat_requests()], ["stub-model", "other-model"])
        self.assertEqual(self.c.post("/api/model", {"name": "ghost"})[0], 400)
        self.assertEqual(json.loads((self.home / "gui.json").read_text())["model"], "other")

    def test_tool_toggle_removes_the_tool_from_the_model_and_the_executor(self):
        self.enterContext(mock.patch("trigami.agent.Agent.tool_groups", False))  # 2.0.0: the per-run tool list would leave Office and page tools out of task "x"; this test is about the toggle
        self.assertEqual(self.c.post("/api/tools", {"off": ["shell", "fetch_url"]})[0], 200)
        self.assertEqual([t["name"] for t in self.state()["tools"] if not t["enabled"]], ["fetch_url", "shell"])
        self.call("shell", {"command": "echo hi"})
        self.run_task()
        self.finish_run()
        names = [t["function"]["name"] for t in self.chat_requests()[0]["body"]["tools"]]
        self.assertEqual(names, ["browse", "decide", "edit_file", "forget", "make_document", "make_slides", "make_spreadsheet", "plan", "read_file", "recall", "remember", "save_lesson", "view_document", "view_page", "write_file"])
        self.assertEqual(self.statuses(), [("shell", "invalid")])  # the executor does not know it either
        self.assertEqual(self.reader.events("confirm"), [])

    def test_plan_tool_can_never_be_turned_off(self):
        self.assertEqual(self.c.post("/api/tools", {"off": ["plan"]})[0], 400)
        self.assertEqual(self.c.post("/api/tools", {"off": ["nope"]})[0], 400)
        self.assertEqual(self.c.post("/api/run", {"task": "x", "tools_off": ["plan"]})[0], 400)
        plan = [t for t in self.state()["tools"] if t["name"] == "plan"][0]
        self.assertTrue(plan["enabled"])
        # Even a toolbox built with plan in the off list keeps it.
        from trigami.session import PROTECTED_TOOLS
        self.assertIn("plan", PROTECTED_TOOLS)
        self.stub.queue(OPENAI_PATH, oa_text("ok"))
        self.run_task(tools_off=["shell"])
        self.finish_run()
        names = [t["function"]["name"] for t in self.chat_requests()[0]["body"]["tools"]]
        self.assertIn("plan", names)
        self.assertNotIn("shell", names)

    def test_run_errors(self):
        self.assertEqual(self.c.post("/api/run", {"task": ""})[0], 400)
        self.assertEqual(self.c.post("/api/run", {"task": "x", "model": "ghost"})[0], 400)
        self.assertEqual(self.c.post("/api/run", {"task": "x", "max_steps": 0})[0], 400)
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "write_file", {"path": ".hid/a.txt", "content": "z"})), oa_text("ok"))
        self.run_task()
        cid = wait_for(lambda: self.state()["pending_confirms"])[0]["id"]
        status, _h, body = self.c.post("/api/run", {"task": "again"})
        self.assertEqual(status, 409)
        self.c.post("/api/confirm", {"id": cid, "approved": False})
        self.finish_run()

    def test_events_and_audit(self):
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "read_file", {"path": "a.txt"})), oa_text("it says hello"))
        run = self.run_task("read a.txt")
        last = self.finish_run()
        self.assertEqual((last["run"], last["status"], last["final"]), (run, "done", "it says hello"))
        wait_for(lambda: self.reader.events("run_end"))
        kinds = [f["event"] for f in self.reader.frames]
        self.assertLess(kinds.index("run_start"), kinds.index("run_end"))
        start = self.reader.events("run_start")[0]["data"]
        self.assertEqual((start["run"], start["task"], start["model"]), (run, "read a.txt", "stub"))
        self.assertIn("tool mode", start["tuning_line"])
        self.assertIn("tool mode", self.state()["tuning_line"])
        self.assertEqual(tool_events(self.reader)[0]["output"], "hello a")
        entries = [e for e in self.c.get("/api/audit?limit=5")[2]["entries"] if e["tool"] != "gate"]  # build 96: the end-holds skip row is a gate row
        self.assertEqual(entries[0]["tool"], "read_file")  # and no line about a check of finished work: this run changed no file
        self.assertEqual(entries[0]["verdict"], "allow")
        self.assertNotIn("workspace", entries[0])


class SettingsApiTests(GuiCase):
    def test_policy_roots_need_confirmation_and_reject_braveheart(self):
        path = project_policy_path(self.ws, self.home)
        status, _h, view = self.c.get("/api/policy")
        self.assertEqual(status, 200)
        self.assertEqual(view["roots"], [{"path": str(self.ws), "mode": "rw"}])
        settings = view["settings"]
        extra = self.dir / "extra"
        extra.mkdir()
        settings["roots"] = [{"path": str(self.ws), "mode": "rw"}, {"path": str(extra), "mode": "ro"}]
        body = {"workspace": str(self.ws), "settings": settings}
        self.assertEqual(self.c.put("/api/policy", body)[0], 400)
        self.assertEqual(self.c.put("/api/policy", {**body, "confirmed": False})[0], 400)
        self.assertFalse(path.exists())
        status, _h, result = self.c.put("/api/policy", {**body, "confirmed": True})
        self.assertEqual(status, 200)
        self.assertIn("next run", result["applies"])
        self.assertTrue(path.is_file())
        self.assertEqual(self.c.get("/api/policy")[2]["roots"][1], {"path": str(extra), "mode": "ro"})
        # Remove it again.
        settings["roots"] = [{"path": str(self.ws), "mode": "rw"}]
        self.c.put("/api/policy", {**body, "settings": settings, "confirmed": True})
        self.assertEqual(len(self.c.get("/api/policy")[2]["roots"]), 1)
        before = path.read_text()
        for bad in ({**settings, "braveheart": True}, {**settings, "bogus": 1},
                    {**settings, "roots": [{"path": "relative/dir", "mode": "rw"}]},
                    {**settings, "roots": [{"path": str(self.home), "mode": "rw"}]},
                    {**settings, "roots": [{"path": "*", "mode": "rw"}]}):
            with self.subTest(bad=list(bad)):
                status, _h, err = self.c.put("/api/policy", {**body, "settings": bad, "confirmed": True})
                self.assertEqual(status, 400, err)
        self.assertEqual(path.read_text(), before)
        self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])  # no temp file left behind

    def test_models_crud_is_validated_and_atomic(self):
        status, _h, listing = self.c.get("/api/models")
        self.assertEqual([e["name"] for e in listing["entries"]], ["stub", "other"])
        self.assertEqual(listing["path"], str(self.models))
        self.assertTrue(listing["entries"][0]["local"])
        entry = {"base_url": "http://127.0.0.1:9/v1", "api_key_env": "MY_TEST_KEY_VAR", "tool_mode": "text"}
        self.assertEqual(self.c.put("/api/models/third", entry)[0], 200)
        self.assertTrue((self.dir / "models.toml.bak").is_file())
        self.assertEqual(self.c.get("/api/models")[2]["entries"][2]["api_key_env"], "MY_TEST_KEY_VAR")
        before = self.models.read_text()
        for name, bad in (("third", {**entry, "api_key_env": "sk-abc123-def"}), ("third", {"base_url": "ftp://x"}),
                          ("third", {**entry, "surprise": 1}), ("bad name!", entry), ("third", {**entry, "timeout": -1})):
            with self.subTest(name=name, bad=bad):
                self.assertEqual(self.c.put(f"/api/models/{name.replace(' ', '%20')}", bad)[0], 400)
        self.assertEqual(self.models.read_text(), before)
        self.assertEqual(self.c.delete("/api/models/ghost")[0], 404)
        self.assertEqual(self.c.delete("/api/models/third")[0], 200)
        self.assertEqual(self.c.delete("/api/models/other")[0], 200)
        self.assertEqual(self.c.delete("/api/models/stub")[0], 400)  # the last one stays
        self.assertNotIn("MY_TEST_KEY_VAR", self.models.read_text())

    def test_model_test_asks_first_and_only_then_contacts_the_server(self):
        status, _h, body = self.c.post("/api/models/stub/test", {})
        self.assertEqual(status, 200)
        self.assertTrue(body["needs_confirm"])
        self.assertIn("wake", body["warning"])
        self.assertEqual(self.stub.requests, [])
        self.stub.queue(OPENAI_PATH, oa_text("OK"))
        status, _h, body = self.c.post("/api/models/stub/test", {"confirmed": True})
        self.assertTrue(body["ok"], body)
        self.assertEqual(len(self.chat_requests()), 1)
        self.stub.queue(OPENAI_PATH, (500, {"error": "boom"}))
        self.assertFalse(self.c.post("/api/models/stub/test", {"confirmed": True})[2]["ok"])
        self.assertEqual(self.c.post("/api/models/ghost/test", {})[0], 404)

    def test_ui_and_advanced_prefs(self):
        self.assertEqual(self.c.get("/api/ui")[2], {"theme": "dark", "text_size": 1.0, "advanced": False, "tour_done": False, "local_previews": False})
        status, _h, ui = self.c.put("/api/ui", {"theme": "dark", "text_size": 1.2, "advanced": True})
        self.assertEqual((ui["theme"], ui["text_size"], ui["advanced"]), ("dark", 1.2, True))
        for bad in ({"theme": "blue"}, {"text_size": 2}, {"text_size": True}, {"advanced": "yes"}, {"local_previews": 1}, {"x": 1}):
            self.assertEqual(self.c.put("/api/ui", bad)[0], 400, bad)
        self.assertTrue(self.c.put("/api/ui", {"local_previews": True})[2]["local_previews"])
        self.assertTrue(self.state()["ui"]["local_previews"])
        self.assertTrue(self.c.put("/api/ui", {"tour_done": True})[2]["local_previews"])
        self.assertFalse(self.c.put("/api/ui", {"local_previews": False})[2]["local_previews"])
        self.assertEqual(self.state()["ui"]["theme"], "dark")
        self.assertTrue((self.home / "gui.json").is_file())
        adv = self.c.get("/api/advanced")[2]
        self.assertEqual((adv["max_steps"], adv["confirm_timeout_s"], adv["probe_recall"]), (150, 600.0, False))
        self.assertEqual(adv["tuning"], [])
        self.assertEqual(self.c.put("/api/advanced", {"max_steps": 7, "compact_at": 60})[2]["max_steps"], 7)
        for bad in ({"max_steps": 0}, {"compact_at": 5}, {"probe_recall": 1}, {"nope": 1}):
            self.assertEqual(self.c.put("/api/advanced", bad)[0], 400, bad)

    def test_folder_explorer(self):
        sub = self.ws / "sub"
        sub.mkdir()
        (self.ws / "file.txt").write_text("x")
        status, _h, listing = self.c.get("/api/fs?path=" + str(self.ws))
        self.assertEqual(status, 200)
        self.assertEqual([(e["name"], e["badge"]) for e in listing["entries"]], [("sub", "rw")])
        self.assertEqual(listing["parent"], str(self.ws.parent))
        top = self.c.get("/api/fs?path=" + str(self.dir))[2]
        self.assertIn(("ws", "rw"), [(e["name"], e["badge"]) for e in top["entries"]])
        self.assertNotIn("home", [e["name"] for e in top["entries"]])  # the config home is never listed
        self.assertEqual(self.c.get("/api/fs?path=" + str(self.home))[0], 403)
        self.assertEqual(self.c.get("/api/fs?path=relative")[0], 400)
        self.assertEqual(self.c.get("/api/fs?path=" + str(self.ws / "file.txt"))[0], 400)
        self.assertEqual(self.stub.requests, [])

    def test_projects(self):
        other = self.dir / "other-project"
        other.mkdir()
        self.assertEqual(self.c.post("/api/project", {"path": str(other)})[0], 200)
        projects = self.c.get("/api/projects")[2]
        self.assertEqual(projects["current"], str(other))
        # The folder the app started with stays a project; the newly chosen one is active and first.
        self.assertEqual([p["path"] for p in projects["projects"]], [str(other), str(self.ws)])
        self.assertEqual(projects["projects"][0]["roots"], [str(other)])
        self.assertEqual(self.state()["workspace"], str(other))
        for bad in ({"path": "relative"}, {"path": str(self.dir / "missing")}, {"path": str(Path(self.ws.anchor))}):
            self.assertEqual(self.c.post("/api/project", bad)[0], 400, bad)


if __name__ == "__main__":
    unittest.main()
