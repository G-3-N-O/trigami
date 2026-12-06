"""Build 69 (package A12): plug-in route hardening, snapshot extras, offers at the end of a run, audit scrubbing, CLI cancel."""
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trigami import redact
from trigami.audit import AuditLog
from trigami.ui import api, state

from .test_build69_plugins import PluginTableCase
from .ui_harness import GuiCase, OPENAI_PATH, oa_text

H = lambda app, req: (200, {})  # noqa: E731


class ShadowTests(PluginTableCase):
    def refused(self, name, routes):
        with self.assertLogs("trigami.ui.plugins", "WARNING"):
            self.assertEqual(self.load(name, routes), 0)

    def test_a_grouped_post_under_a_builtin_folder_is_refused(self):
        self.refused("t12_a_api", [("POST", "/api/safety/([^/]+)", H, ("remote_ok",))])

    def test_a_catch_all_get_is_refused(self):
        self.refused("t12_b_api", [("GET", "/api/([^/]+)", H, ("remote_ok",))])

    def test_a_literal_may_take_a_builtin_capture_groups_place(self):
        self.assertEqual(self.load("t12_c_api", [("GET", "/api/projects/t12-search", H, ("remote_ok",))]), 1)

    def test_a_grouped_plugin_path_that_misses_every_builtin_is_fine(self):
        self.assertEqual(self.load("t12_d_api", [("GET", "/api/t12/item/([^/]+)", H, ("remote_ok", "takes_name"))]), 1)

    def test_a_different_method_is_not_a_clash(self):
        self.assertEqual(self.load("t12_e_api", [("DELETE", "/api/t12/([^/]+)", H, ("remote_ok", "takes_name"))]), 1)

    def test_server_owned_paths_are_refused(self):
        self.refused("t12_f_api", [("GET", "/api/notify/t12", H), ("POST", "/api/notify/([^/]+)", H, ("remote_ok",)),
                                   ("GET", "/api/ext/t12", H), ("GET", "/api/events", H, ("remote_ok",))])

    def test_every_module_on_disk_still_loads(self):
        # 294 routes (built-ins and plug-ins together) before this change; the loader log must stay quiet too.
        import importlib
        total = 0
        for name in api.PLUGIN_MODULES:
            try:
                mod = importlib.import_module(f"trigami.ui.{name}")
            except ModuleNotFoundError:
                continue
            total += len(list(getattr(mod, "ROUTES", None) or ()))
        builtin = [r for r in api.ROUTES]
        saved = list(api.ROUTES)
        try:
            # Rebuild the table from the built-ins alone: everything the plug-ins added sits in front of them.
            plug = total
            base = saved[plug:]
            api.ROUTES[:] = base
            with self.assertNoLogs("trigami.ui.plugins", "WARNING"):
                self.assertEqual(api.load_plugin_routes(), plug)
            self.assertEqual(len(api.ROUTES), len(builtin))
        finally:
            api.ROUTES[:] = saved


class SnapshotTests(GuiCase):
    def setUp(self):
        super().setUp()
        self._saved = (dict(state.SNAPSHOT_EXTRAS), set(state.SNAPSHOT_LOCAL_ONLY), state.SNAPSHOT_EXTRA_SECONDS)

        def restore():
            state.SNAPSHOT_EXTRAS.clear()
            state.SNAPSHOT_EXTRAS.update(self._saved[0])
            state.SNAPSHOT_LOCAL_ONLY.clear()
            state.SNAPSHOT_LOCAL_ONLY.update(self._saved[1])
            state.SNAPSHOT_EXTRA_SECONDS = self._saved[2]
        self.addCleanup(restore)

    def test_a_local_only_extra_is_left_out_for_a_remote_request(self):
        state.add_snapshot_extra("t12_local", lambda app: 1, local_only=True)
        state.add_snapshot_extra("t12_open", lambda app: 2)
        with mock.patch("trigami.ui.localaccess.physically_remote", return_value=True):
            snap = self.state()
        self.assertNotIn("t12_local", snap)
        self.assertEqual(snap["t12_open"], 2)
        with mock.patch("trigami.ui.localaccess.physically_remote", return_value=False):
            self.assertEqual(self.state()["t12_local"], 1)

    def test_a_conditional_builtin_key_cannot_be_filled(self):
        with self.assertRaises(ValueError):
            state.add_snapshot_extra("registry_error", lambda app: "x")
        state.SNAPSHOT_EXTRAS["registry_error"] = lambda app: "hijacked"  # even a direct insert is ignored
        self.assertNotEqual(self.state().get("registry_error"), "hijacked")

    def test_a_slow_extra_cannot_stall_the_snapshot(self):
        state.SNAPSHOT_EXTRA_SECONDS = 0.1
        gate = threading.Event()
        self.addCleanup(gate.set)
        calls = []
        state.add_snapshot_extra("t12_slow", lambda app: calls.append(1) or gate.wait(5) or "late")
        t0 = time.monotonic()
        self.assertIsNone(self.state()["t12_slow"])
        self.assertIsNone(self.state()["t12_slow"])  # the first call is still running: not started again
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertEqual(len(calls), 1)


class RunOfferTests(GuiCase):
    def test_an_offer_at_the_end_of_a_run_marks_the_chat_and_sends_the_needs_you_alert(self):
        from trigami.notify.notifier import kind_for
        from trigami.ui import chats
        self.stub.queue(OPENAI_PATH, oa_text("I merged the 151 daily files into 9 archives.\n\nSay the word and I'll prune the 151 originals."))
        self.run_task("merge the logs")
        last = self.finish_run()
        self.assertEqual(last["card"]["state"], "needs_you")
        self.assertEqual(kind_for(last), "run_needs_you")
        self.assertTrue(chats.needs_you(self.inst.app.chats.get(self.inst.app.chats.current_id)))


class AuditTests(unittest.TestCase):
    def test_a_registered_value_never_reaches_the_log_and_ordinary_rows_are_unchanged(self):
        redact.register("hunter2-vault-pass")
        self.addCleanup(redact.unregister, "hunter2-vault-pass")
        with tempfile.TemporaryDirectory() as d:
            log = AuditLog(Path(d) / "a.jsonl")
            log.record("shell", {"command": "echo hunter2-vault-pass"}, verdict="allow", auto_allowed=True, reason="typed hunter2-vault-pass")
            log.record("shell", {"command": "dir C:\\work"}, verdict="allow", auto_allowed=True, reason="listing")
            text = (Path(d) / "a.jsonl").read_text()
            rows = [json.loads(x) for x in text.splitlines()]
        self.assertNotIn("hunter2-vault-pass", text)
        self.assertEqual(rows[1]["args"], {"command": "dir C:\\work"})
        self.assertEqual((rows[1]["verdict"], rows[1]["reason"]), ("allow", "listing"))


class CliCancelTests(unittest.TestCase):
    def test_a_cli_call_is_dropped_on_the_ambient_cancel(self):
        from trigami.providers import cancelctl, cli
        script = Path(tempfile.mkdtemp()) / "slow.py"
        script.write_text("import time\ntime.sleep(30)\n")
        self.addCleanup(lambda: script.unlink(missing_ok=True))
        entry = SimpleNamespace(name="cl", terms_ok=True, model="default", timeout=60)
        prov = cli.ClaudeCliProvider(entry)
        flag = threading.Event()
        token = cancelctl.bind(flag)
        self.addCleanup(cancelctl.unbind, token)
        threading.Timer(0.5, flag.set).start()
        t0 = time.monotonic()
        with mock.patch.object(cli, "find_program", return_value=[sys.executable, str(script)]):
            with self.assertRaises(cli.ProgramError) as cm:
                prov.chat([{"role": "user", "content": "hi"}], None)
        self.assertEqual(cm.exception.kind, "canceled")
        self.assertLess(time.monotonic() - t0, 15)


if __name__ == "__main__":
    unittest.main()
