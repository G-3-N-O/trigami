"""Build 43 fixes: a host that names this computer means "here", the setup fit table warns about small contexts,
a run cut off by a restart is recorded in its chat, and the GUI API docs match the code."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from trigami.remote.gate import drop_local_host, local_equivalent
from trigami.setup import fit
from trigami.ui.chats import INTERRUPTED_NOTE, MARKER_NAME, ChatBook


class LocalHostTests(unittest.TestCase):
    def test_empty_host_on_a_remote_tool_is_not_made_local(self):
        # review finding: a forgotten host must not run a remote command on this computer
        self.assertIsNone(local_equivalent("remote_run", {"host": "", "command": "dir"}))
        self.assertIsNone(local_equivalent("remote_read_file", {"host": "  ", "path": "a.txt"}))
        self.assertEqual(local_equivalent("remote_run", {"host": "localhost", "command": "dir"}), ("shell", {"command": "dir"}))

    def test_a_real_name_is_not_this_computer(self):
        self.assertIsNone(local_equivalent("remote_run", {"host": "buildbox", "command": "dir"}))
        self.assertIsNone(local_equivalent("remote_run", {"host": "", "command": "dir"}, {"": object()}))

    def test_drop_local_host_only_drops_this_computer_names(self):
        for h in ("localhost", "LOCAL", "127.0.0.1", "::1", "this machine", ""):
            self.assertEqual(drop_local_host({"host": h, "command": "x"}), {"command": "x"}, h)
        self.assertEqual(drop_local_host({"host": "buildbox", "command": "x"}), {"host": "buildbox", "command": "x"})
        self.assertEqual(drop_local_host({"host": 5}), {"host": 5})
        self.assertEqual(drop_local_host("text"), "text")

    def test_shell_with_host_localhost_runs_locally(self):
        from trigami.executor import Executor
        from trigami.policy import Policy
        from trigami.tools import Toolbox
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            (root / "a.txt").write_text("hello from a")
            ex = Executor(Policy(root), Toolbox(root, trust_env=False), lambda tool, args, reason: True)
            res = ex.run("read_file", {"host": "localhost", "path": "a.txt"})
            self.assertEqual(res.status, "ok")
            self.assertIn("hello from a", res.text)
            bad = ex.run("read_file", {"host": "buildbox", "path": "a.txt"})
            self.assertEqual(bad.status, "invalid")  # a real machine name is still not accepted by a local tool


class SmallContextFitTests(unittest.TestCase):
    MODEL = {"id": "devstral-small-2-24b", "name": "Devstral Small 2 24B", "context_max": 393216, "moe": False,
             "active_fraction": 1.0, "engines": ["llamacpp"], "source": {"name": "x"}, "license": "x"}
    QUANT = {"id": "Q4_K_M", "label": "Q4_K_M", "rule": "standard", "file_bytes": 14334446752, "kv_bytes_per_token": 163840}

    def scan(self, mib):
        return {"os": {"system": "windows"}, "ram": {"total": 64 << 30, "free": 32 << 30}, "disks": [],
                "gpus": [{"index": 0, "name": "NVIDIA GeForce RTX 5060 Ti", "vram_total": mib * 1024 * 1024, "unified": False}]}

    def test_a_24b_model_on_a_16_gb_card_warns_about_12k(self):
        out = fit.evaluate(self.MODEL, self.QUANT, self.scan(16311), 12288, kv_quant="q8_0")
        self.assertEqual(out["fit"], "gpu")
        self.assertEqual(out["small_context"], 12288)
        self.assertTrue(any("12K tokens of context" in w for w in out["warnings"]))

    def test_a_bigger_card_has_no_such_warning(self):
        out = fit.evaluate(self.MODEL, self.QUANT, self.scan(24576), 32768, kv_quant="q8_0")
        self.assertNotIn("small_context", out)


class InterruptedRunTests(unittest.TestCase):
    def make(self, home):
        app = SimpleNamespace(home=home, model="m1", workspace=Path(home) / "ws", last_run=None, private_skip="")
        app.chats = ChatBook(app)
        return app

    def test_a_run_that_never_finished_is_noted_on_the_next_start(self):
        with tempfile.TemporaryDirectory() as d:
            first = self.make(d)
            first.chats.begin("install the thing")
            self.assertTrue((Path(d) / MARKER_NAME).exists())
            second = self.make(d)  # the next process
            self.assertTrue(second.chats.recover_interrupted())
            self.assertFalse((Path(d) / MARKER_NAME).exists())
            rows = second.chats.store.list()
            self.assertEqual(len(rows), 1)
            turn = rows[0]["turns"][-1]
            self.assertEqual((turn["task"], turn["final"], turn["status"]), ("install the thing", INTERRUPTED_NOTE, "interrupted"))
            self.assertEqual(second.last_run["status"], "interrupted")
            self.assertFalse(second.chats.recover_interrupted())  # only once

    def test_a_finished_run_leaves_no_marker(self):
        with tempfile.TemporaryDirectory() as d:
            app = self.make(d)
            app.chats.begin("task")
            self.assertTrue(app.chats.finish({"final": "ok", "status": "done", "steps": 1}))
            self.assertFalse((Path(d) / MARKER_NAME).exists())
            self.assertFalse(self.make(d).chats.recover_interrupted())

    def test_a_run_that_did_not_start_leaves_no_marker(self):
        with tempfile.TemporaryDirectory() as d:
            app = self.make(d)
            prev = app.chats.begin("task")
            app.chats.restore(prev)
            self.assertFalse((Path(d) / MARKER_NAME).exists())

    def test_a_damaged_marker_is_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / MARKER_NAME).write_text("{not json", encoding="utf-8")
            self.assertFalse(self.make(d).chats.recover_interrupted())
            (Path(d) / MARKER_NAME).write_text(json.dumps({"task": "  "}), encoding="utf-8")
            self.assertFalse(self.make(d).chats.recover_interrupted())

    def test_an_existing_chat_gets_the_note_as_a_new_turn(self):
        with tempfile.TemporaryDirectory() as d:
            first = self.make(d)
            first.chats.begin("one")
            first.chats.finish({"final": "ok", "status": "done", "steps": 1})
            first.chats.begin("two")  # cut off
            second = self.make(d)
            second.chats.recover_interrupted()
            rows = second.chats.store.list()
            self.assertEqual(len(rows), 1)
            self.assertEqual([t["task"] for t in rows[0]["turns"]], ["one", "two"])


class DocsTests(unittest.TestCase):
    def test_gui_api_doc_describes_project_and_cancel_idle(self):
        text = (Path(__file__).resolve().parent.parent / "docs" / "GUI_API.md").read_text(encoding="utf-8")
        self.assertIn("`POST /api/run` `{task, model?, project?,", text)
        self.assertIn("`POST /api/cancel` -> `{ok, idle}`", text)
        self.assertIn("never falls back to the active project", text)


if __name__ == "__main__":
    unittest.main()
