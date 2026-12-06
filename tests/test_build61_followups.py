"""Build 61 follow-ups: no "needs you" badge on a chat while a run works in it; the watchdog nudge reads as a plain sentence."""

import unittest
from pathlib import Path
from types import SimpleNamespace

from trigami.ui import chats

APP = (Path(__file__).resolve().parent.parent / "trigami" / "ui" / "static" / "app.js").read_text(encoding="utf-8")


def rec(rid="aaaaaaaaaaaa", state="needs_you"):
    return {"id": rid, "title": "t", "updated": 1.0, "turns": [{"card": {"state": state}}], "model": "m", "unread": False,
            "workspace": "C:/p"}


class WorkingChat(unittest.TestCase):
    def test_a_working_chat_is_not_needs_you(self):
        r = rec()
        self.assertTrue(chats.summary_row(r)["needs_you"])
        row = chats.summary_row(r, working=True)
        self.assertFalse(row["needs_you"])
        self.assertTrue(row["working"])

    def test_is_working_needs_an_active_run_in_that_chat(self):
        r = rec()
        app = SimpleNamespace(run_id="x", chats=SimpleNamespace(record={"id": r["id"]}))
        self.assertTrue(chats.is_working(app, r))
        self.assertFalse(chats.is_working(app, rec("bbbbbbbbbbbb")))  # another chat keeps its badge
        app.run_id = None
        self.assertFalse(chats.is_working(app, r))  # the run ended: its own card is saved now
        self.assertFalse(chats.is_working(SimpleNamespace(run_id="x", chats=SimpleNamespace(record=None)), r))

    def test_project_count_leaves_a_working_chat_out(self):
        from trigami.ui import api
        r = rec()
        store = SimpleNamespace(list=lambda: [r])
        app = SimpleNamespace(run_id="x", chats=SimpleNamespace(record={"id": r["id"]}, store=store))
        key = api._projects.norm_path(r["workspace"])
        self.assertNotIn(("needs_you", key), api._chat_counts(app))
        app.run_id = None
        self.assertEqual(api._chat_counts(app)[("needs_you", key)], 1)

    def test_page_shows_working_and_refreshes_at_run_start(self):
        self.assertIn('c.working ? h("span", { cls: "chip working", text: "Working" })', APP)
        self.assertRegex(APP, r'case "run_start": \{[^}]*?loadRecents\(\)')


class StallNudge(unittest.TestCase):
    def test_nudge_is_a_muted_sentence_and_stop_keeps_the_red_wording(self):
        self.assertIn("No plan step finished for a while; nudging the model.", APP)
        self.assertRegex(APP, r'if \(d\.action && d\.action !== "stop"\)')
        self.assertIn("if (why) m = why.charAt(0).toUpperCase()", APP)


if __name__ == "__main__":
    unittest.main()
