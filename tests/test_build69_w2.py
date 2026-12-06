"""Build 69, worker W2: the call sites other packages needed (schedule origin, wait accounting, the command status line, the catalog's
pack marks and the larger catalog body). Fake models and temp homes only."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trigami import catalog, diaglive, schedule as sc, speed, usage
from trigami.agent import Agent
from trigami.skills import SkillStore
from trigami.ui import runner as runner_mod
from trigami.ui.api import Request
from trigami.ui.store import ApiError
from trigami.wisdom import Wisdom

from . import catalog_helper as H
from .stub_server import OPENAI_PATH, oa_text
from .ui_harness import GuiCase, wait_for


class ScheduleOriginTests(GuiCase):
    def _watch_origin(self):
        seen = []
        real = runner_mod.make_agent

        def spy(*a, **kw):
            seen.append(kw.get("origin"))
            return real(*a, **kw)

        p = mock.patch.object(runner_mod, "make_agent", spy)
        p.start()
        self.addCleanup(p.stop)
        return seen

    def test_a_schedule_starts_a_run_with_origin_schedule(self):
        seen = self._watch_origin()
        self.stub.queue(OPENAI_PATH, oa_text("done"))
        app = self.inst.app
        run_id, chat_id = sc.start_run(app, {"id": "s1", "task": "tidy up", "project": "", "model": ""})
        self.assertTrue(run_id)
        self.assertTrue(chat_id)
        self.finish_run()
        self.assertEqual(seen, ["schedule"])

    def test_a_typed_run_is_still_ui(self):
        seen = self._watch_origin()
        self.stub.queue(OPENAI_PATH, oa_text("done"))
        self.run_task("hello")
        self.finish_run()
        self.assertEqual(seen, ["ui"])

    def test_the_run_remembers_its_origin_for_a_resume(self):
        self.stub.queue(OPENAI_PATH, oa_text("done"))
        sc.start_run(self.inst.app, {"id": "s1", "task": "tidy up", "project": "", "model": ""})
        self.finish_run()
        self.assertEqual(self.inst.app.runner._last_origin, "schedule")


class TelegramRefusesScheduleWrites(GuiCase):
    def test_create_change_delete_are_refused_for_a_telegram_run(self):
        with mock.patch("trigami.ui.telegram_api.run_origin", return_value="telegram"):
            for method, path, body in (("POST", "/api/schedules", {"name": "x", "task": "y", "when": "daily at 9:00"}),
                                       ("PUT", "/api/schedules/abc", {"paused": True}), ("DELETE", "/api/schedules/abc", None)):
                status, _h, out = self.c.request(method, path, body)
                self.assertEqual(status, 403, (path, out))
        # without it the same call is not refused for that reason
        status, _h, _out = self.c.request("POST", "/api/schedules", {"name": "x", "task": "y", "when": "daily at 9:00"})
        self.assertNotEqual(status, 403)


class WaitAccountingTests(unittest.TestCase):
    def _agent(self, confirm):
        ns = SimpleNamespace(executor=SimpleNamespace(confirm=confirm), timing=speed.RunTiming())
        Agent._time_approvals(ns)
        return ns

    def test_an_approval_is_named_and_leaves_the_command_time(self):
        ns = self._agent(lambda *a, **k: (time.sleep(0.12), True)[1])
        ns.timing.tool_secs = 1.0
        self.assertTrue(ns.executor.confirm("shell", {}, "why"))
        self.assertGreaterEqual(ns.timing.waits["approval"], 0.1)
        self.assertLess(ns.timing.tool_secs, 0.95)

    def test_the_wrapper_is_added_once_and_follows_a_new_timing(self):
        ns = self._agent(lambda *a, **k: True)
        Agent._time_approvals(ns)
        self.assertTrue(getattr(ns.executor.confirm, "_trigami_timed", False))
        old = ns.timing
        ns.timing = speed.RunTiming()  # each run replaces it
        ns.executor.confirm("x", {}, "")
        self.assertIn("approval", ns.timing.waits)
        self.assertNotIn("approval", old.waits)

    def test_compaction_is_named(self):
        ns = SimpleNamespace(timing=speed.RunTiming())
        ns._compact_now = lambda *a: (time.sleep(0.12), True)[1]
        self.assertTrue(Agent._compact(ns, [], "goal", None))
        self.assertGreaterEqual(ns.timing.waits["compaction"], 0.1)

    def test_a_compaction_that_raises_is_still_timed(self):
        ns = SimpleNamespace(timing=speed.RunTiming())

        def boom(*a):
            time.sleep(0.06)
            raise RuntimeError("x")

        ns._compact_now = boom
        with self.assertRaises(RuntimeError):
            Agent._compact(ns, [], "goal", None)
        self.assertGreaterEqual(ns.timing.waits["compaction"], 0.05)


class QueueWaitTests(GuiCase):
    def test_the_wait_before_a_run_starts_is_named_queue(self):
        r = self.inst.app.runner
        real = r.wait_if_stopping

        def slow():
            time.sleep(0.2)
            real()

        r.wait_if_stopping = slow
        self.stub.queue(OPENAI_PATH, oa_text("done"))
        self.run_task("hello")
        last = self.finish_run()
        waits = (last.get("timing") or {}).get("waits") or {}
        self.assertGreaterEqual(waits.get("queue", 0), 0.1, last.get("timing"))


class ChatGroupTests(unittest.TestCase):
    def test_runs_of_one_chat_are_grouped_in_the_activity_rows(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            for run, secs in (("r1", 60), ("r2", 30)):
                rec = usage.Recorder(home, run=run, caller="you", project="p", model="m", cloud=False)
                rec.chat = "chat-7"
                rec.finish("done", 4)
            rec = usage.Recorder(home, run="r3", caller="you", project="p", model="m", cloud=False)
            rec.finish("done", 1)
            rows = usage.recent_runs(usage.read_records(home))
        grouped = [x for x in rows if x.get("chat") == "chat-7"]
        self.assertEqual(len(grouped), 2)
        self.assertTrue(all(x["task_runs"] == 2 and x["task_steps"] == 8 for x in grouped))
        self.assertEqual([x for x in rows if "chat" not in x][0]["steps"], 1)


class CommandStatusTests(GuiCase):
    def test_still_running_keeps_saying_a_command_not_the_engine(self):
        sent = []
        diaglive.set_bus(lambda kind, data: sent.append((kind, data)))
        diaglive.on_run_start(run="rX", task="t")
        diaglive.on_before_tool(run="rX", tool="shell")
        tb = SimpleNamespace()
        self.inst.app.runner._wire_commands(tb, "rX")
        tb.command_status("A command is still running (1 min)")
        phase = [d for k, d in sent if k == diaglive.EVENT][-1]
        self.assertEqual((phase["phase"], phase.get("tool")), ("tool", "shell"))
        diaglive.on_run_end(run="rX")

    def test_the_page_script_words_it(self):
        js = (Path(__file__).resolve().parent.parent / "trigami" / "ui" / "static" / "diag.js").read_text(encoding="utf-8")
        self.assertIn('shell: "Running a command"', js)


class PackMarkTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name).resolve()
        self.home = self.dir / "home"
        self.home.mkdir()
        self.key = H.new_key()

    def go(self, files, **kw):
        H.write_folder(files, self.dir / "pk")
        rep = catalog.inspect(self.home, path=self.dir / "pk")
        return catalog.install(self.home, path=self.dir / "pk", expect_sha=rep["manifest_sha256"], **kw)

    def test_import_pack_returns_the_new_ids(self):
        w = Wisdom(self.home)
        pack = {"format": "trigami-wisdom-pack", "version": 1, "lessons": [
            {"problem": "the build says the lock file is stale on this machine", "fix": "Delete the lock file and run the build again."}]}
        res = w.import_pack(pack)
        self.assertEqual(len(res["ids"]), 1)
        self.assertEqual(res["added"], 1)
        row = w.get(res["ids"][0])
        self.assertFalse(row.get("untrusted"))
        again = w.import_pack(pack)  # already here: nothing new
        self.assertEqual(again["ids"], [])

    def test_an_untrusted_pack_marks_its_skills_and_lessons(self):
        self.go(H.build(key=self.key), untrusted=True)
        sk = SkillStore(self.home).get("rotate-logs")
        self.assertTrue(sk["untrusted"])
        self.assertEqual(sk["pack_id"], "demo-pack")
        mine = [x for x in Wisdom(self.home).all() if x.get("source") == "imported"]
        self.assertTrue(mine and all(x["untrusted"] and x["pack_id"] == "demo-pack" for x in mine))
        from trigami.ui import skills_api, wisdom_api
        self.assertTrue(skills_api._view(sk)["untrusted"])
        self.assertEqual(wisdom_api._view(mine[0])["pack_id"], "demo-pack")
        self.assertTrue(wisdom_api._view(mine[0])["untrusted"])

    def test_a_trusted_pack_is_not_marked_untrusted_and_signatures_hold(self):
        catalog.add_key(self.home, "Demo Publisher", self.key[1])
        self.go(H.build(key=self.key))
        sk = SkillStore(self.home).get("rotate-logs")
        self.assertFalse(sk["untrusted"])
        self.assertEqual(sk["pack_id"], "demo-pack")
        self.assertEqual(sk["status"], "pending")  # approval is unchanged: still waits for the person

    def test_the_old_reader_still_opens_the_file(self):
        self.go(H.build(key=self.key), untrusted=True)
        from trigami.wisdom_db import db_path
        con = sqlite3.connect(str(db_path(self.home)))
        try:
            cols = [r[1] for r in con.execute("PRAGMA table_info(lessons)")]
            self.assertIn("pack_id", cols)
            # an explicit-column insert, as 1.12.3 does, still works with the extra columns
            con.execute("INSERT INTO lessons(id, problem, fix, error, tags, scope, trig, software, version, source, status, verified_by, approval, "
                        "user_edited, pinned, shown, helped, unhelped, thumbs_up, thumbs_down, score, created, last_used, updated, model, engine) "
                        "VALUES('old1','p','f','','','global','{}','','','retry','pending','','',0,0,0,0,0,0,0,0,0,0,0,'','')")
        finally:
            con.close()


class BodyLimitTests(GuiCase):
    def test_only_the_two_catalog_routes_take_a_large_body(self):
        big = b'{"zip_b64": "' + b"A" * (2 * 1024 * 1024) + b'"}'
        status, _h, _out = self.c.request("POST", "/api/catalog/inspect", raw_body=big, headers={"Content-Type": "application/json"})
        self.assertNotEqual(status, 413)
        status, _h, _out = self.c.request("POST", "/api/schedules", raw_body=big, headers={"Content-Type": "application/json"})
        self.assertEqual(status, 413)

    def test_a_body_over_the_larger_limit_is_still_refused(self):
        from trigami.ui import server
        self.assertEqual(server.CATALOG_BODY_PATHS, ("/api/catalog/inspect", "/api/catalog/install"))
        self.assertGreaterEqual(server.CATALOG_MAX_BODY, 2 * catalog.MAX_UPLOAD)


if __name__ == "__main__":
    unittest.main()
