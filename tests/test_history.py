"""Saved conversations: shape validation, atomic writes, list, branch, context text."""

import json
import tempfile
import unittest
from pathlib import Path

from trigami import history
from trigami.guard import HardDeny


class HistoryStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.store = history.HistoryStore(self.home)

    def record(self, n=2):
        rec = history.new_record("stub", "C:/work")
        for i in range(n):
            history.add_turn(rec, f"task {i}", f"answer {i}", "done", i + 1, ["shell", "shell", "read_file"])
        return rec

    def test_round_trip_and_title(self):
        rec = self.record()
        self.store.save(rec)
        got = self.store.load(rec["id"])
        self.assertEqual(got["title"], "task 0")
        self.assertEqual([t["final"] for t in got["turns"]], ["answer 0", "answer 1"])
        self.assertEqual(got["turns"][0]["tools"], ["shell", "read_file"])  # de-duplicated, in order
        self.assertEqual(got["turns"][0]["calls"], ["shell", "shell", "read_file"])  # build 69 (C4): every call, so a reload shows all steps
        self.assertEqual([r["id"] for r in self.store.list()], [rec["id"]])

    def test_empty_conversations_are_not_listed(self):
        self.store.save(history.new_record("m", "w"))
        self.assertEqual(self.store.list(), [])

    def test_damaged_and_planted_files_are_ignored_or_cleaned(self):
        rec = self.record()
        self.store.save(rec)
        d = self.store.dir
        (d / "aaaaaaaaaaaa.json").write_text("{not json", encoding="utf-8")
        (d / "bbbbbbbbbbbb.json").write_text(json.dumps({"id": "bbbbbbbbbbbb", "turns": "no"}), encoding="utf-8")
        (d / "cccccccccccc.json").write_text(json.dumps({"id": "dddddddddddd", "turns": []}), encoding="utf-8")
        (d / "notanid.json").write_text("{}", encoding="utf-8")
        evil = {"id": "eeeeeeeeeeee", "title": "x" * 10000, "model": 5, "created": "soon",
                "turns": [{"task": "t" * 100000, "final": ["not", "text"], "status": 3, "steps": True,
                           "tools": ["ok", 5, None, "y" * 500]}, "junk", {"no": "task"}]}
        (d / "eeeeeeeeeeee.json").write_text(json.dumps(evil), encoding="utf-8")
        listed = {r["id"]: r for r in self.store.list()}
        self.assertEqual(set(listed), {rec["id"], "eeeeeeeeeeee"})
        e = listed["eeeeeeeeeeee"]
        self.assertEqual(len(e["title"]), 120)
        self.assertEqual(len(e["turns"]), 1)
        self.assertEqual(len(e["turns"][0]["task"]), history.MAX_TEXT)
        self.assertEqual(e["turns"][0]["final"], "")
        self.assertEqual(e["turns"][0]["steps"], 0)
        self.assertEqual(e["turns"][0]["tools"], ["ok", "y" * 40])
        self.assertEqual((e["model"], e["created"]), ("", 0.0))

    def test_ids_cannot_reach_other_files(self):
        for bad in ("../../etc/passwd", "..\\x", "abc", "ABCDEFABCDEF", "", None, 5):
            self.assertIsNone(self.store.load(bad))

    def test_writes_leave_no_temp_files(self):
        self.store.save(self.record())
        self.assertEqual([p.name for p in self.store.dir.iterdir() if p.name.startswith(".tmp")], [])

    def test_oldest_are_pruned(self):
        old = history.MAX_SESSIONS
        history.MAX_SESSIONS = 3
        self.addCleanup(setattr, history, "MAX_SESSIONS", old)
        ids = []
        for _ in range(5):
            r = self.record(1)
            self.store.save(r)
            ids.append(r["id"])
        self.assertEqual(len(list(self.store.dir.glob("*.json"))), 3)

    def test_branch_copies_the_first_turns_only(self):
        rec = self.record(3)
        out = history.branch(rec, 2)
        self.assertNotEqual(out["id"], rec["id"])
        self.assertEqual(out["branched_from"], rec["id"])
        self.assertEqual([t["task"] for t in out["turns"]], ["task 0", "task 1"])
        out["turns"][0]["tools"].append("x")
        self.assertNotIn("x", rec["turns"][0]["tools"])  # a real copy
        self.assertEqual(history.branch(rec, 0)["turns"], [])
        self.assertEqual(len(history.branch(rec, 99)["turns"]), 3)

    def test_context_text_and_limit(self):
        rec = self.record(2)
        text = history.context_for(rec)
        self.assertIn("USER: task 0\nASSISTANT (done): answer 0", text)
        self.assertIn("(tools used: shell, read_file)", text)
        big = history.new_record("m", "w")
        for i in range(20):
            history.add_turn(big, f"q{i}", "a" * 3000, "done", 1, [])
        ctx = history.context_for(big)
        self.assertLessEqual(len(ctx), history.MAX_CONTEXT_CHARS + 40)
        self.assertTrue(ctx.startswith("[earlier turns omitted]"))
        self.assertIn("q19", ctx)

    def test_sessions_folder_is_inside_the_protected_config_home(self):
        hard = HardDeny.build(self.home)
        self.assertNotEqual(hard.check(self.store.dir / "abcdefabcdef.json", write=True), "")
        self.assertNotEqual(hard.check(self.store.dir / "abcdefabcdef.json"), "")


if __name__ == "__main__":
    unittest.main()
