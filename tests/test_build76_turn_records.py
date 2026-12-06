"""Build 76 (item 167): turn records keep the whole call list and the path of file calls, and older versions still read the chat."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from trigami import history
from trigami.history import MAX_CALL_PATH, MAX_CALLS, add_turn, call_path, clean_record, new_record


def _old_clean_turn(raw):
    """What 1.15.0 and 1.15.1 do to a stored turn (the code of `_clean_turn` before build 76, calls and tools only)."""
    tools = raw.get("tools")
    return {
        "tools": [t[:40] for t in tools[:50] if isinstance(t, str)] if isinstance(tools, list) else [],
        **({"calls": [t[:40] for t in raw["calls"][:50] if isinstance(t, str)]} if isinstance(raw.get("calls"), list) and raw["calls"] else {}),
    }


class TestCallPath(unittest.TestCase):
    def test_only_the_path_is_taken(self):
        self.assertEqual(call_path({"path": "src/a.py", "content": "SECRET BODY", "append": True}), "src/a.py")
        self.assertEqual(call_path({"file_path": "b.txt", "content": "x"}), "b.txt")
        self.assertEqual(call_path({"command": "rm -rf /"}), "")
        self.assertEqual(call_path(None), "")
        self.assertEqual(call_path({"path": 5}), "")

    def test_a_long_path_is_cut(self):
        self.assertEqual(len(call_path({"path": "p" * 1000})), MAX_CALL_PATH)


class TestTurnRecord(unittest.TestCase):
    def test_whole_list_and_paths_are_kept(self):
        rec = new_record("m", "w")
        names = ["write_file", "shell"] * 60  # 120 calls: more than the old limit of 50
        paths = ["src/f%d.py" % i if n == "write_file" else "" for i, n in enumerate(names)]
        add_turn(rec, "t", "f", "done", 3, names, call_paths=paths)
        turn = rec["turns"][0]
        self.assertEqual(turn["calls"], names)
        self.assertEqual(turn["call_paths"], paths)
        self.assertEqual(turn["tools"], ["write_file", "shell"])  # still de-duplicated, as before

    def test_lists_are_bounded_and_parallel(self):
        rec = new_record("m", "w")
        n = MAX_CALLS + 500
        add_turn(rec, "t", "f", "done", 1, ["read_file"] * n, call_paths=["x" * 900] * n)
        turn = rec["turns"][0]
        self.assertEqual(len(turn["calls"]), MAX_CALLS)
        self.assertEqual(len(turn["call_paths"]), MAX_CALLS)
        self.assertTrue(all(len(p) == MAX_CALL_PATH for p in turn["call_paths"]))

    def test_no_paths_means_no_field(self):
        rec = new_record("m", "w")
        add_turn(rec, "t", "f", "done", 1, ["shell", "shell"], call_paths=["", ""])
        self.assertNotIn("call_paths", rec["turns"][0])
        add_turn(rec, "t", "f", "done", 1, ["shell"])
        self.assertNotIn("call_paths", rec["turns"][1])

    def test_a_short_paths_list_is_padded(self):
        got = history.clean_calls(["a", "b", "c"], ["p"])
        self.assertEqual(got, (["a", "b", "c"], ["p", "", ""]))
        self.assertEqual(history.clean_calls(["a", 5, "c"], ["p", "q", "r"]), (["a", "c"], ["p", "r"]))

    def test_round_trip_through_a_saved_file(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("TRIGAMI_TEST_TMP") or None) as d:
            store = history.HistoryStore(Path(d))
            rec = new_record("m", "w")
            add_turn(rec, "t", "f", "done", 1, ["write_file", "shell"], call_paths=["a/b.txt", ""])
            store.save(rec)
            back = store.load(rec["id"])
            self.assertEqual(back["turns"][0]["calls"], ["write_file", "shell"])
            self.assertEqual(back["turns"][0]["call_paths"], ["a/b.txt", ""])

    def test_older_versions_still_load_a_chat_saved_now(self):
        rec = new_record("m", "w")
        names = ["write_file", "shell", "read_file"] * 30
        add_turn(rec, "t", "f", "done", 1, names, call_paths=["a.txt", "", "b.txt"] * 30,
                 files={"root": "R", "items": [{"path": "a.txt", "name": "a.txt", "size": 1, "mtime": 2.0, "open": False}], "more": 0,
                        "complete": True, "project": "0123456789ab"})
        stored = json.loads(json.dumps(rec))  # what is on disk
        old = _old_clean_turn(stored["turns"][0])
        self.assertEqual(old["calls"], names[:50])  # strings, as the old reader expects; it just keeps its first 50
        self.assertTrue(all(isinstance(c, str) for c in old["calls"]))
        self.assertEqual(old["tools"], ["write_file", "shell", "read_file"])
        # and a chat saved by 1.15.1 (no new fields) loads here
        legacy = {"id": "0123456789ab", "turns": [{"task": "t", "final": "f", "status": "done", "steps": 1, "tools": ["shell"], "calls": ["shell"]}]}
        got = clean_record(legacy)["turns"][0]
        self.assertEqual(got["calls"], ["shell"])
        self.assertNotIn("call_paths", got)
        self.assertNotIn("files", got)


class TestChatBook(unittest.TestCase):
    def test_note_tool_keeps_paths_in_step_with_names(self):
        from trigami.ui.chats import ChatBook
        with tempfile.TemporaryDirectory(dir=os.environ.get("TRIGAMI_TEST_TMP") or None) as d:
            app = SimpleNamespace(home=Path(d), model="m", workspace=Path(d))
            book = ChatBook(app)
            book._write_marker = lambda *a, **k: None
            book.begin("do it")
            book.note_tool("write_file", "out/a.txt")
            book.note_tool("plan", "ignored")
            book.note_tool("shell")
            book.note_tool("read_file", "out/a.txt")
            self.assertEqual(book._tools, ["write_file", "shell", "read_file"])
            self.assertEqual(book._paths, ["out/a.txt", "", "out/a.txt"])
            book._index = lambda rec: None
            book.finish({"final": "ok", "status": "done", "steps": 3})
            turn = book.record["turns"][0]
            self.assertEqual(turn["calls"], ["write_file", "shell", "read_file"])
            self.assertEqual(turn["call_paths"], ["out/a.txt", "", "out/a.txt"])


if __name__ == "__main__":
    unittest.main()
