"""M3 review fixes: lock without the token, api_key_env, UNC paths, recall probe through the
confirm broker, run start races, registry repair, allowed hosts, atomic SSE subscribe."""

import http.server
import json
import os
import sys
import threading
import time
import unittest
from dataclasses import replace
from unittest import mock

from trigami.ui import runner as runner_mod
from trigami.ui.api import Request, post_project
from trigami.ui.lock import FOCUS_HEADER, lock_path, pid_alive, read_lock, try_focus, write_lock
from trigami.ui.server import allowed_hosts_for
from trigami.ui.sse import Broadcaster
from trigami.ui.store import ApiError, clean_entry, list_folder

from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .ui_harness import Client, GuiCase, wait_for


class _Answer(http.server.BaseHTTPRequestHandler):
    body = b"{}"

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *a):
        pass


class LockTests(GuiCase):
    def test_try_focus_with_the_real_server_works_and_the_nonce_is_not_the_token(self):
        lock = read_lock(self.home)
        self.assertNotEqual(lock["focus_nonce"], self.inst.token)
        self.assertTrue(try_focus(lock))

    def test_nonce_does_only_focus(self):
        calls = []
        self.inst.app.focus = lambda: calls.append(1)
        nonce = self.inst.app.focus_nonce
        bare = Client(self.inst, cookie=False, header=False)
        status, _h, body = bare.request("POST", "/api/focus", {}, headers={FOCUS_HEADER: nonce})
        self.assertEqual((status, body["ok"], body["pid"]), (200, True, os.getpid()))
        self.assertEqual(calls, [1])
        for method, path in (("GET", "/api/state"), ("GET", "/api/events"), ("POST", "/api/run"),
                             ("PUT", "/api/ui"), ("POST", "/api/cancel"), ("DELETE", "/api/braveheart")):
            with self.subTest(path=path):
                self.assertEqual(bare.request(method, path, {} if method != "GET" else None,
                                              headers={FOCUS_HEADER: nonce})[0], 401)
        status, _h, _b = bare.request("POST", "/api/focus", {}, headers={FOCUS_HEADER: "wrong"})
        self.assertEqual(status, 401)
        self.assertEqual(calls, [1])

    def test_dead_pid_is_stale_even_if_something_answers(self):
        lock = read_lock(self.home)
        self.assertTrue(try_focus(lock))
        with mock.patch("trigami.ui.lock.pid_alive", return_value=False):
            self.assertFalse(try_focus(lock))

    def test_an_answer_that_is_not_ours_is_stale(self):
        pid = os.getpid()
        for body in (b'{"ok": true}', b'{"ok": true, "app": "other", "pid": %d}' % pid,
                     b'{"ok": true, "app": "trigami", "pid": 1}', b"not json"):
            with self.subTest(body=body):
                handler = type("H", (_Answer,), {"body": body})
                srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    lock = {"pid": pid, "port": srv.server_address[1], "focus_nonce": "n"}
                    self.assertFalse(try_focus(lock))
                finally:
                    srv.shutdown()
                    srv.server_close()

    def test_pid_alive(self):
        self.assertTrue(pid_alive(os.getpid()))
        self.assertFalse(pid_alive(0))
        self.assertFalse(pid_alive(-5))

    @unittest.skipIf(sys.platform == "win32", "POSIX modes")
    def test_files_are_private(self):
        self.assertEqual(lock_path(self.home).stat().st_mode & 0o777, 0o600)
        self.c.put("/api/ui", {"theme": "dark"})
        self.assertEqual((self.home / "gui.json").stat().st_mode & 0o777, 0o600)

    @unittest.skipIf(sys.platform == "win32", "POSIX modes")
    def test_new_config_home_is_private(self):
        home = self.dir / "fresh" / "home"
        write_lock(home, 1, "n")
        self.assertEqual(home.stat().st_mode & 0o777, 0o700)


class ModelEntryTests(GuiCase):
    def test_api_key_env_pattern(self):
        for ok in ("MY_KEY", "_x", "a1", "A" * 64):
            self.assertEqual(clean_entry({"base_url": "http://127.0.0.1:1/v1", "api_key_env": ok})["api_key_env"], ok)
        for bad in ("1ABC", "has-dash", "sp ace", "A" * 65, "$(x)", "a=b", 5, ["X"]):
            with self.subTest(bad=bad):
                with self.assertRaises(ApiError):
                    clean_entry({"base_url": "http://127.0.0.1:1/v1", "api_key_env": bad})
        status, _h, _b = self.c.put("/api/models/zz", {"base_url": "http://127.0.0.1:1/v1", "api_key_env": "bad name"})
        self.assertEqual(status, 400)

    def test_test_route_names_the_variable_and_host_before_sending_it(self):
        entry = {"base_url": "http://api.example.invalid/v1", "api_key_env": "SH_TEST_SECRET_VAR", "model": "m"}
        self.assertEqual(self.c.put("/api/models/remote", entry)[0], 200)
        with mock.patch.dict(os.environ, {"SH_TEST_SECRET_VAR": "s3cret-value"}):
            with mock.patch("trigami.ui.api.make_provider") as mp:
                status, _h, body = self.c.post("/api/models/remote/test", {})
                self.assertEqual(status, 200)
                self.assertTrue(body["needs_confirm"])
                self.assertIn("This will send the value of SH_TEST_SECRET_VAR to api.example.invalid", body["warning"])
                self.assertNotIn("s3cret-value", json.dumps(body))
                mp.assert_not_called()  # nothing is built, let alone sent, without confirmed: true

    def test_key_present_lists_registry_names_only(self):
        with mock.patch.dict(os.environ, {"SH_TEST_SECRET_VAR": "x", "AWS_SECRET_ACCESS_KEY": "y"}):
            self.c.put("/api/models/remote", {"base_url": "http://api.example.invalid/v1",
                                              "api_key_env": "SH_TEST_SECRET_VAR"})
            body = self.c.get("/api/models")[2]
            self.assertEqual(body["key_present"], {"stub": False, "other": False, "remote": True})
            self.assertNotIn("AWS_SECRET_ACCESS_KEY", json.dumps(body))


class RegistryRepairTests(GuiCase):
    def test_broken_registry_can_be_repaired_by_delete(self):
        self.models.write_text(self.models.read_text() + '[models.broken]\nbase_url = "ftp://nope"\n', encoding="utf-8")
        body = self.c.get("/api/models")[2]
        self.assertTrue(body.get("error"))
        self.assertEqual(body["entries"], [])
        status, _h, out = self.c.delete("/api/models/broken")
        self.assertEqual(status, 200, out)
        self.assertNotIn("error", out)
        body = self.c.get("/api/models")[2]
        self.assertNotIn("error", body)
        self.assertEqual([e["name"] for e in body["entries"]], ["stub", "other"])

    def test_delete_that_leaves_the_registry_broken_reports_the_error(self):
        self.models.write_text(self.models.read_text() + '[models.b1]\nbase_url = "ftp://a"\n'
                               '[models.b2]\nbase_url = "ftp://b"\n', encoding="utf-8")
        status, _h, out = self.c.delete("/api/models/b1")
        self.assertEqual(status, 200)
        self.assertTrue(out["error"])
        self.assertNotIn("b1", self.models.read_text())
        self.assertEqual(self.c.delete("/api/models/ghost")[0], 404)

    def test_put_repairs_a_bad_entry(self):
        self.models.write_text(self.models.read_text() + '[models.broken]\nbase_url = "ftp://nope"\n', encoding="utf-8")
        status, _h, out = self.c.put("/api/models/broken", {"base_url": "http://127.0.0.1:9/v1"})
        self.assertEqual(status, 200, out)
        self.assertNotIn("error", self.c.get("/api/models")[2])

    def test_bak_is_the_text_before_the_latest_save(self):
        bak = self.dir / "models.toml.bak"
        e = {"base_url": "http://127.0.0.1:9/v1"}
        self.c.put("/api/models/one", e)
        first_saved = self.models.read_text()
        self.c.put("/api/models/two", e)
        self.assertEqual(bak.read_text(), first_saved)
        second_saved = self.models.read_text()
        self.c.delete("/api/models/one")
        self.assertEqual(bak.read_text(), second_saved)


class FsTests(GuiCase):
    def test_unc_and_device_paths_are_refused(self):
        for raw in ("\\\\server\\share", "//server/share", "\\\\?\\C:\\", "\\\\.\\pipe\\x", "/\\server\\share"):
            with self.subTest(raw=raw):
                from urllib.parse import quote
                status, _h, body = self.c.get("/api/fs?path=" + quote(raw, safe=""))
                self.assertEqual(status, 400, body)
                self.assertIn("UNC", body["error"])

    def test_unc_is_not_refused_when_a_root_is_unc(self):
        settings = mock.Mock(roots=[mock.Mock(path="\\\\server\\share\\proj", mode="rw")])
        try:
            list_folder("\\\\server\\share\\proj", self.home, settings, self.ws)
        except ApiError as exc:
            self.assertNotIn("UNC", exc.message)  # it may fail later (no such server), not on the UNC rule


class RunnerTests(GuiCase):
    def test_runs_back_to_back_never_get_a_spurious_409(self):
        for i in range(5):
            self.stub.queue(OPENAI_PATH, oa_text("done"))
            status, _h, body = self.c.post("/api/run", {"task": f"t{i}"})
            self.assertEqual(status, 200, (i, body))
            wait_for(lambda: (self.state()["last_run"] or {}).get("run") == body["run"])
        # build 33: the summary names the model, so the setup checklist counts a run only for that model
        self.assertEqual(self.state()["last_run"]["model"], self.state()["model"])

    def test_running_follows_run_id_not_the_thread(self):
        runner = self.inst.app.runner
        runner._thread = threading.Thread(target=time.sleep, args=(0.5,))
        runner._thread.start()
        self.assertFalse(runner.running)
        self.inst.app.run_id = "x"
        self.assertTrue(runner.running)
        self.inst.app.run_id = None
        runner._thread.join()

    def test_a_second_start_while_active_is_409(self):
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "write_file", {"path": ".hid/a.txt", "content": "n"})), oa_text("ok"))
        self.run_task("one")
        wait_for(lambda: self.state()["pending_confirms"])
        self.assertEqual(self.c.post("/api/run", {"task": "two"})[0], 409)
        self.c.post("/api/cancel")
        self.finish_run()

    def test_post_project_takes_the_runner_lock_and_rechecks(self):
        app = self.inst.app
        other = self.dir / "other"
        other.mkdir()
        result = {}

        def call():
            try:
                result["r"] = post_project(app, Request("POST", "/api/project", {}, {"path": str(other)}))
            except ApiError as exc:
                result["status"] = exc.status

        with app.runner.lock:
            t = threading.Thread(target=call)
            t.start()
            t.join(0.4)
            self.assertTrue(t.is_alive())  # waiting on the lock, not racing a run start
            app.run_id = "started-meanwhile"
        t.join(5)
        app.run_id = None
        self.assertEqual(result.get("status"), 409)
        self.assertEqual(app.workspace, self.ws)


class RecallThroughBrokerTests(GuiCase):
    def run_with(self, approve, wait_answer=True):
        """Run once with probe_recall on and a fake _recall that asks. Returns (confirm, answer, apply_calls)."""
        seen, applied = {}, []
        real_tune = runner_mod.tune_session

        def tune(session, **kw):
            t = replace(real_tune(session, **kw), input_budget=4000, hosted=False)
            orig = getattr(session.provider, "apply_tuning", None)
            if orig:
                session.provider.apply_tuning = lambda x: (applied.append(1), orig(x))[1]
            return t

        def fake_recall(entry, provider, tuning, ask_ok):
            seen["ok"] = ask_ok("Send two long prompts?")
            return replace(tuning, recall={"ok_fraction": 1.0}) if seen["ok"] else tuning

        self.c.put("/api/advanced", {"probe_recall": True})
        self.stub.queue(OPENAI_PATH, oa_text("done"))
        confirm = None
        with mock.patch.object(runner_mod, "_recall", fake_recall), mock.patch.object(runner_mod, "tune_session", tune):
            self.run_task("go")
            if wait_answer:
                confirm = wait_for(lambda: self.state()["pending_confirms"])[0]
                self.c.post("/api/confirm", {"id": confirm["id"], "approved": approve})
            self.finish_run(timeout=20)
        return confirm, seen.get("ok"), len(applied)

    def test_probe_waits_for_the_user_and_approval_reapplies_once(self):
        confirm, ok, applied = self.run_with(True)
        self.assertEqual((confirm["tool"], confirm["rule"]), ("recall_probe", "tuning.recall"))
        self.assertIn("long prompts", confirm["reason"])
        self.assertFalse(confirm["locked"])
        self.assertTrue(ok)
        self.assertEqual(applied, 1)  # tune_session's own apply is not counted: the wrapper comes after it

    def test_probe_denied_by_the_user_applies_nothing_more(self):
        _c, ok, applied = self.run_with(False)
        self.assertIs(ok, False)
        self.assertEqual(applied, 0)

    def test_probe_times_out_as_deny(self):
        self.c.put("/api/advanced", {"confirm_timeout_s": 1})
        _c, ok, applied = self.run_with(False, wait_answer=False)
        self.assertIs(ok, False)
        self.assertEqual(applied, 0)


class AllowedHostsTests(unittest.TestCase):
    def test_hosts(self):
        base = {"127.0.0.1:5", "localhost:5", "[::1]:5"}
        self.assertEqual(allowed_hosts_for("127.0.0.1", 5), base)
        self.assertEqual(allowed_hosts_for("0.0.0.0", 5), base)
        self.assertEqual(allowed_hosts_for("::", 5), base)
        self.assertEqual(allowed_hosts_for("100.64.1.2", 5), base | {"100.64.1.2:5"})
        self.assertEqual(allowed_hosts_for("FD7A::1", 5), base | {"[fd7a::1]:5"})


class SseAtomicTests(unittest.TestCase):
    def test_snapshot_and_live_queue_partition_the_events(self):
        bus = Broadcaster()
        stop = threading.Event()

        def pump():
            while not stop.is_set():
                bus.publish("x", {"n": 1})

        t = threading.Thread(target=pump)
        t.start()
        try:
            time.sleep(0.05)
            for _ in range(20):
                client, _replay, newest, snap = bus.subscribe_with_snapshot(None, lambda: bus._next_id - 1)
                self.assertEqual(snap, newest)
                time.sleep(0.005)
                bus.unsubscribe(client)
                ids = []
                while not client.queue.empty():
                    ids.append(int(client.queue.get().split(b"\n", 1)[0].split(b": ")[1]))
                if ids:
                    self.assertEqual(ids[0], snap + 1)
                    self.assertEqual(ids, list(range(ids[0], ids[0] + len(ids))))
        finally:
            stop.set()
            t.join()

    def test_replay_stops_at_the_snapshot(self):
        bus = Broadcaster()
        for _ in range(5):
            bus.publish("x", {})
        _c, replay, newest, snap = bus.subscribe_with_snapshot(2, lambda: bus._next_id - 1)
        self.assertEqual((len(replay), newest, snap), (3, 5, 5))


if __name__ == "__main__":
    unittest.main()
