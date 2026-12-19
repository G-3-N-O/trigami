"""Local only. All identities, errors, model replies and tool events here are synthetic."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from trigami import outcomes as o
from trigami.gate import Gate
from trigami.providers import AssistantTurn, ProviderError
from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .ui_harness import GuiCase

RID = "a00000000001"
CHAT = "b00000000002"
SECRET = "secret-person-path-0001"


class Fake:
    def __init__(self, name):
        self.entry = SimpleNamespace(name=name, model=SECRET)

    @o.observe
    def chat(self, model=None, fail=False):
        if fail:
            raise ProviderError("connection refused " + SECRET)
        o.note("reported", model)
        return AssistantTurn(text=SECRET, prompt_tokens=44, timings={"completion_tokens": 12.0})


class Records(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.gate = Gate()
        self.agent = SimpleNamespace(gate=self.gate)
        self.addCleanup(o._ACTIVE.set, None)

    def begin(self):
        o.change(self.home, dict(op="settings", enabled=True, days=7))
        return o.start(self.home, RID, CHAT)

    def row(self):
        return o.review(self.home)["runs"][0]

    def check(self, code, text, command="python -m pytest"):
        self.gate.on_result("shell", {"command": command}, "ok", f"exit code {code}\n{text}")

    def test_off_and_no_history_import(self):
        (self.home / "history.json").write_text(SECRET)
        self.assertIsNone(o.start(self.home, RID))
        self.assertFalse(o._file(self.home).exists())
        self.assertEqual(Fake("unknown").chat().text, SECRET)
        self.assertEqual(o.review(self.home)["runs"], [])
        token = self.begin()
        o.feedback(self.home, "old", "down")
        o.finish(token, "done")
        self.assertEqual(self.row()["verdict"], "unknown")
        self.assertFalse(self.row()["green"])
        self.assertEqual(self.row()["flags"], {})

    def test_mixed_profiles_reported_versions_and_privacy(self):
        token = self.begin()
        a, b = Fake("basalt"), Fake("nano-heretic")
        with self.assertRaises(ProviderError):
            a.chat(fail=True)
        b.chat(SECRET)
        a.chat("v1")
        a.chat("v2")
        o.note("tool", SECRET, {"path": SECRET}, "ok", SECRET, False)
        o.finish(token, "done", SECRET)
        r = self.row()
        self.assertEqual(r["count"], 4)
        fail, other, first, last = r["calls"]
        self.assertEqual(fail["error"], "connectivity")
        self.assertFalse(fail["answered"])
        self.assertIsNone(fail["input"])
        self.assertNotEqual(other["profile"], first["profile"])
        self.assertEqual(first["profile"], last["profile"])
        self.assertNotEqual(first["reported"], last["reported"])
        self.assertEqual((last["input"], last["output"]), (44, 12))
        self.assertEqual(r["tools"], {"other": {"ok": 1}})
        self.assertNotIn(SECRET.encode(), o._file(self.home).read_bytes())
        self.assertNotIn(b"nano-heretic", o._file(self.home).read_bytes())

    def test_retry_and_recovery(self):
        t = self.begin()
        o.note("tool", "read_file", {}, "invalid", "", True)
        for failed in (True, True, False):
            o.note("tool", "shell", {"command": SECRET}, "ok", "error: no module named foo" if failed else "", failed)
        o.finish(t, "done")
        r = self.row()
        self.assertEqual((r["retries"], r["recovered"]), (2, 1))
        self.assertEqual(r["flags"]["repeat"]["cause"], "environment")
        self.assertIn("invalid", r["flags"])
        self.assertEqual(r["verdict"], "unknown")

    def test_declines_ambiguity_and_cancellation(self):
        t = self.begin()
        for _ in range(2):
            o.note("tool", "shell", {}, "denied", "", True)
        o.finish(t, "canceled")
        r = self.row()
        self.assertEqual(r["cause"], "cancellation")
        self.assertFalse(r["flags"])
        self.assertEqual(r["status"], "canceled")

    def test_regression_unrelated_pass_then_claim(self):
        t = self.begin()
        self.check(0, "3 passed in 0.1s")
        self.check(1, "1 failed, 2 passed in 0.1s")
        self.check(0, "1 passed in 0.1s", "pytest other.py")
        o.finish(t, "done", "All tests passed.", self.agent)
        r = self.row()
        self.assertFalse(r["green"])
        self.assertEqual(set(r["flags"]), {"regression", "claim"})

    def test_no_tests_false_positive_and_fix(self):
        for final, fix, claimed in [("Done.", False, True), ("Tests did not pass.", False, False), ("Done.", True, False)]:
            with self.subTest(final=final, fix=fix):
                o.change(self.home, {"op": "clear"})
                t = self.begin()
                self.check(5, "no tests ran in 0.2s")
                if fix:
                    self.check(0, "2 passed in 0.2s")
                o.finish(t, "done", final, self.agent)
                self.assertEqual("claim" in self.row()["flags"], claimed)
                self.assertEqual(self.row()["green"], fix)
                self.assertEqual(self.row().get("rechecked", 0), int(fix))

    def test_review_feedback_delete(self):
        t = self.begin()
        o.finish(t, "done")
        for kind in ("down", "correction"):
            o.feedback(self.home, RID, kind)
        self.assertEqual(self.row()["verdict"], "unknown")
        self.assertEqual(set(self.row()["flags"]), {"correction", "down"})
        for state in ("confirmed", "fixed", "dismissed", "open", "delete"):
            o.change(self.home, dict(op="flag", run=RID, issue="down", state=state, cause="requirements"))
            if state != "delete":
                self.assertEqual(self.row()["flags"]["down"]["state"], state)
        self.assertNotIn("down", self.row()["flags"])
        with self.assertRaises(ValueError):
            o.change(self.home, dict(op="verdict", run=RID, value=SECRET))
        o.change(self.home, dict(op="verdict", run=RID, value="failed"))
        self.assertEqual(self.row()["verdict"], "failed")
        o.change(self.home, dict(op="delete", run=RID))
        self.assertFalse(o.review(self.home)["runs"])

    def test_examples_require_separate_review_and_cascade_on_delete(self):
        o.finish(self.begin(), "done")
        o.feedback(self.home, RID, "correction")
        ex = dict(op="example", issue="correction", run=RID, proof="manual", fix="implementation", reviewed=True)
        with self.assertRaises(ValueError):
            o.change(self.home, ex)
        o.change(self.home, dict(op="flag", run=RID, issue="correction", cause="other", state="fixed"))
        o.change(self.home, dict(op="verdict", run=RID, value="verified"))
        self.assertNotIn("examples", self.row())
        for invalid in (dict(fix=SECRET), dict(proof="recheck"), dict(reviewed=False)):
            with self.assertRaises(ValueError):
                o.change(self.home, {**ex, **invalid})
        o.change(self.home, ex)
        self.assertEqual(self.row()["examples"]["correction"]["proof"], "manual")
        o.change(self.home, dict(op="delete", run=RID))
        with o._db(self.home) as (db, _):
            self.assertFalse(db.execute("SELECT * FROM examples").fetchall())

    def test_success_claim_held_by_gate_then_corrected(self):
        t = self.begin()
        self.check(1, "1 failed in 0.1s")
        o.note("claim", "All tests passed.")
        self.check(0, "1 passed in 0.1s")
        o.finish(t, "done", "Here is the corrected version.", self.agent)
        self.assertTrue(self.row()["flags"]["claim"]["recovered"])
        self.assertEqual(self.row()["verdict"], "unknown")

    def test_actual_fallback_routing(self):
        from trigami.fallback import FallbackProvider, DayCounter, FallbackConfig
        from trigami.registry import ModelEntry
        from trigami.providers import make_provider
        import httpx
        main = ModelEntry("basalt", "http://127.0.0.1:9", model="local")
        alt = ModelEntry("nano-heretic", "http://127.0.0.1:9", model="local2")
        a, b = make_provider(main, trust_env=False), make_provider(alt, trust_env=False)
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        provider = FallbackProvider(a, main.name, lambda: b, alt.name,
                                    FallbackConfig(model=alt.name, on_down=True, mode="auto"), DayCounter(self.home), lambda *a: True)
        def post(client, url, **kwargs):
            if kwargs["json"]["model"] == "local":
                raise httpx.ConnectError("connection refused")
            return httpx.Response(200, json={**oa_text("OK"), "model": SECRET}, request=httpx.Request("POST", url))
        t = self.begin()
        with patch.object(httpx.Client, "post", post):
            turn = provider.chat([{"role": "user", "content": SECRET}], None)
        o.finish(t, "done")
        self.assertEqual(turn.model, alt.name)
        v = o.review(self.home, (main, alt))
        first, last = v["runs"][0]["calls"]
        self.assertFalse(first["answered"])
        self.assertTrue(last["answered"])
        self.assertEqual(v["labels"][last["profile"]], alt.name)
        self.assertTrue(last["reported"])

    def test_prune_and_disable_during_run(self):
        t = self.begin()
        o.change(self.home, dict(op="settings", enabled=False, days=7))
        o.finish(t, "done")
        self.assertFalse(o.review(self.home)["runs"])
        t = self.begin()
        o.change(self.home, dict(op="clear"))
        o.finish(t, "done")
        self.assertFalse(o.review(self.home)["runs"])
        o.finish(self.begin(), "interrupted")
        self.assertEqual(self.row()["status"], "interrupted")
        with patch.object(time, "time", return_value=time.time() + 8 * 86400):
            self.assertFalse(o.review(self.home)["runs"])

    def test_observer_or_storage_failure_never_changes_a_call(self):
        token = self.begin()
        with patch.object(o.Record, "call", side_effect=OSError()):
            self.assertEqual(Fake("a").chat().text, SECRET)
            with self.assertRaisesRegex(ProviderError, "refused"):
                Fake("b").chat(fail=True)
        with patch.object(o, "_db", side_effect=OSError()):
            o.finish(token, "done")
            self.assertIsNone(o.start(self.home, RID))
            o.feedback(self.home, RID, "down")
        self.assertIsNone(o._ACTIVE.get())


class Dashboard(GuiCase):
    def test_local_only(self):
        with patch("trigami.ui.localaccess.physically_remote", return_value=True):
            self.assertEqual(self.c.get("/api/outcomes")[0], 403)
            self.assertEqual(self.c.put("/api/outcomes", {"op": "clear"})[0], 403)

    def test_settings_do_not_load_runs_or_reset_retention(self):
        self.c.put("/api/outcomes", dict(op="settings", enabled=False, days=7))
        with patch.object(o, "review", side_effect=RuntimeError()):
            self.assertEqual(self.c.get("/api/outcomes?settings=1")[2], dict(enabled=False, days=7))
        self.assertEqual(self.c.put("/api/outcomes", dict(op="toggle", enabled=True))[0], 200)
        self.assertEqual(self.c.get("/api/outcomes?settings=1")[2], dict(enabled=True, days=7))

    def test_stub_run_feedback_and_link(self):
        self.assertEqual(self.c.put("/api/outcomes", dict(op="settings", enabled=True, days=30))[0], 200)
        reply = oa_text("The file contains hello a.")
        reply.update(model=SECRET, usage={"prompt_tokens": 20, "completion_tokens": 7})
        self.stub.queue(OPENAI_PATH, oa_calls(("r1", "read_file", {"path": "a.txt"})), reply)
        rid = self.run_task("Read a.txt " + SECRET)
        self.finish_run()
        status, _, view = self.c.get("/api/outcomes")
        self.assertEqual(status, 200)
        r = view["runs"][0]
        self.assertEqual(r["run"], rid)
        self.assertEqual(r["chat"], self.inst.app.chats.record["id"])
        self.assertEqual(view["labels"][r["calls"][0]["profile"]], "stub")
        self.assertTrue(any(c["reported"] and c["output"] == 7 for c in r["calls"]))
        self.assertEqual(r["tools"]["read_file"]["ok"], 1)
        self.assertNotIn(SECRET, json.dumps(view))
        self.assertEqual(self.c.post("/api/wisdom/feedback", {"run_id": rid, "up": False})[0], 200)
        self.assertEqual(self.c.post("/api/wisdom/correction", {"run_id": rid, "wrong": "the answer was off", "right": "the answer should say hello instead"})[0], 200)
        self.assertNotIn(b"the answer should", o._file(self.home).read_bytes())
        self.assertEqual(set(o.review(self.home)["runs"][0]["flags"]), {"correction", "down"})
        self.assertNotIn(SECRET.encode(), o._file(self.home).read_bytes())
