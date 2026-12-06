"""Build 60, item 2: messages sent while a run works wait in a queue and go out when it ends."""

import unittest

from .ui_harness import GuiCase, OPENAI_PATH, oa_text, wait_for


class QueueTests(GuiCase):
    def busy(self):
        self.inst.app.begin_run("busy1")  # a run is active (no thread: only the app state matters here)

    def test_a_message_during_a_run_is_queued_not_refused(self):
        self.busy()
        status, _h, body = self.c.post("/api/run", {"task": "then do B", "queue": True})
        self.assertEqual(status, 200)
        self.assertIn("queued", body)
        self.assertEqual([i["task"] for i in self.state()["queue"]], ["then do B"])
        # without the flag the old answer stays
        self.assertEqual(self.c.post("/api/run", {"task": "x"})[0], 409)

    def test_edit_remove_and_limit(self):
        self.busy()
        ids = [self.c.post("/api/run", {"task": f"m{i}", "queue": True})[2]["queued"] for i in range(10)]
        self.assertEqual(self.c.post("/api/run", {"task": "one too many", "queue": True})[0], 409)
        self.assertEqual(self.c.post("/api/queue/edit", {"id": ids[0], "task": "edited"})[0], 200)
        self.assertEqual(self.c.post("/api/queue/remove", {"id": ids[1]})[0], 200)
        self.assertEqual(self.c.post("/api/queue/remove", {"id": ids[1]})[0], 404)
        q = self.state()["queue"]
        self.assertEqual((len(q), q[0]["task"]), (9, "edited"))

    def test_survives_a_reload_and_is_cleared_by_delete_chat(self):
        self.inst.app.chats.begin("first")
        self.busy()
        self.c.post("/api/run", {"task": "later", "queue": True})
        self.assertEqual(len(self.state()["queue"]), 1)  # the page reads it from /api/state on every load
        self.inst.app.end_run({"run": "busy1", "status": "canceled", "final": "x"})  # canceled: the queue is held
        chat = self.state()["chat"]
        self.assertTrue(chat)
        self.assertEqual(len(self.state()["queue"]), 1)
        self.assertEqual(self.c.delete(f"/api/chats/{chat}")[0], 200)
        self.assertEqual(self.inst.app.runner.queue_view(chat), [])

    def test_next_message_goes_when_the_run_ends_even_after_an_error(self):
        runner = self.inst.app.runner
        self.stub.queue(OPENAI_PATH, oa_text("second answer"), oa_text("PASS"))
        self.busy()
        self.c.post("/api/run", {"task": "second", "queue": True})
        self.inst.app.end_run({"run": "busy1", "status": "error", "final": "boom"})
        runner._drain_queue({"status": "error"})
        wait_for(lambda: self.state()["last_run"] and self.state()["last_run"]["run"] != "busy1")
        self.assertEqual(self.state()["queue"], [])

    def test_cancel_holds_the_queue_and_it_replaces_an_auto_resume(self):
        runner = self.inst.app.runner
        self.busy()
        self.c.post("/api/run", {"task": "kept", "queue": True})
        self.inst.app.end_run({"run": "busy1", "status": "canceled", "final": ""})
        runner._drain_queue({"status": "canceled"})
        self.assertEqual(len(self.state()["queue"]), 1)
        plan = {"total": 3, "done": 0, "steps": []}
        self.assertIsNone(runner._decide_resume(self.inst.app, {"status": "budget", "final": "", "run": "r"}, plan))

    def test_stop_and_send_now_cancels_then_starts_the_first(self):
        app = self.inst.app
        app.runner.CANCEL_WAIT_S = 0.2
        self.stub.queue(OPENAI_PATH, oa_text("answer"), oa_text("PASS"))
        self.busy()
        self.c.post("/api/run", {"task": "urgent", "queue": True})
        status, _h, body = self.c.post("/api/queue/send-now", {})
        self.assertEqual((status, body["started"]), (200, True))
        wait_for(lambda: self.state()["last_run"] and self.state()["last_run"]["run"] != "busy1" or not self.state()["running"])
        self.assertEqual(self.state()["queue"], [])

    def test_a_picture_message_cannot_wait(self):
        self.busy()
        status, _h, _b = self.c.post("/api/run", {"task": "look", "queue": True, "attachments": ["x.png"]})
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
