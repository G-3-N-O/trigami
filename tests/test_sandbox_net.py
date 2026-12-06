"""The sandbox_network switch (ARCHITECTURE 1.23): setting, token marker, honest status, the WFP filter plan and
the elevation helper, all with fakes. Nothing here changes a firewall, opens a socket or starts an elevated process;
the real filters are tested on a Windows test PC only (see tests/real_sandbox_net_check.py)."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import config, sandbox, sandbox_net
from trigami.config import ConfigError, Settings, with_braveheart


class SettingTests(unittest.TestCase):
    def test_default_is_block_and_it_round_trips(self):
        s = Settings()
        self.assertEqual(s.sandbox_network, "block")
        self.assertEqual(Settings.from_dict({}).sandbox_network, "block")
        allow = Settings.from_dict({"sandbox_network": "allow"})
        self.assertEqual(allow.sandbox_network, "allow")
        self.assertEqual(allow.to_dict()["sandbox_network"], "allow")
        self.assertIn('sandbox_network = "allow"', config.dump_toml(allow))

    def test_bad_value_is_refused(self):
        with self.assertRaises(ConfigError):
            Settings.from_dict({"sandbox_network": "maybe"})

    def test_braveheart_turns_it_off_and_it_is_not_flagged_twice(self):
        bh = with_braveheart(Settings())
        self.assertEqual(bh.sandbox_network, "allow")
        self.assertNotIn("sandbox network allowed", config.auto_allow_flags(bh))

    def test_allowing_the_network_with_the_sandbox_on_is_a_flagged_setting(self):
        self.assertIn("sandbox network allowed", config.auto_allow_flags(Settings(sandbox_network="allow")))
        self.assertNotIn("sandbox network allowed", config.auto_allow_flags(Settings()))
        self.assertNotIn("sandbox network allowed", config.auto_allow_flags(Settings(sandbox="off", sandbox_network="allow")))


class TokenTests(unittest.TestCase):
    def test_marker_only_when_the_network_is_blocked(self):
        with mock.patch.object(sandbox, "_logon_sid", return_value="S-1-5-5-0-1"):
            plain = sandbox.restricting_sids("S-1-5-5-1-2")
            marked = sandbox.restricting_sids("S-1-5-5-1-2", block_network=True)
        self.assertNotIn(sandbox.NET_MARKER_SID, plain)
        self.assertEqual(marked[-1], sandbox.NET_MARKER_SID)
        self.assertEqual(marked[:-1], plain)
        self.assertIn("S-1-1-0", marked)  # Everyone stays: the filters' own check needs it

    def test_marker_is_a_logon_style_sid_no_project_can_collide_with(self):
        self.assertRegex(sandbox.NET_MARKER_SID, r"^S-1-5-5-\d+-\d+$")
        self.assertEqual(sandbox._new_sid().count("-"), sandbox.NET_MARKER_SID.count("-"))

    @unittest.skipUnless(sandbox.IS_WINDOWS, "Windows launcher")
    def test_run_windows_adds_the_marker_unless_the_network_is_allowed(self):
        specs = []

        class FakeProc:
            def communicate(self, data, timeout=None):
                specs.append(json.loads(data.decode()))
                return b'\n{"rc": 0, "out": "", "err": "", "timed_out": false}\n', b""

        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(sandbox, "_win_api"), mock.patch.object(sandbox, "temp_dir", return_value=Path(d)), \
                mock.patch.object(sandbox, "_tool_dirs", return_value=[]), mock.patch.object(sandbox, "project_sid", return_value="S-1-5-5-1-2"), \
                mock.patch.object(sandbox, "_begin"), mock.patch.object(sandbox, "_end"), mock.patch.object(sandbox, "_protect_process"), \
                mock.patch.object(sandbox, "prepare_grants", return_value=[]), mock.patch.object(sandbox, "_logon_sid", return_value="S-1-5-5-0-1"), \
                mock.patch("subprocess.Popen", return_value=FakeProc()):
            for net in (False, True):
                sandbox.run_windows(["cmd"], cwd=d, env={"PATH": ""}, timeout=5, rw=[], ro=[], network=net, home=Path(d), key="k")
        self.assertIn(sandbox.NET_MARKER_SID, specs[0]["sids"])
        self.assertNotIn(sandbox.NET_MARKER_SID, specs[1]["sids"])


class StatusTests(unittest.TestCase):
    def win(self, probe):
        return mock.patch.multiple(sandbox, IS_WINDOWS=True), mock.patch.object(sandbox_net, "probe", return_value=probe), \
            mock.patch.object(sandbox, "sys", mock.Mock(platform="win32"))

    def status(self, mode, probe, **kw):
        a, b, c = self.win(probe)
        with a, b, c:
            return sandbox.network_status(mode, **kw)

    def test_windows_block_is_reported_only_when_the_probe_proves_it(self):
        st = self.status("block", True)
        self.assertTrue(st["blocked"])
        self.assertIn("127.0.0.1", st["note"])  # says what is still open
        self.assertIn("DNS", st["note"])
        missing = self.status("block", False)
        self.assertFalse(missing["blocked"])
        self.assertTrue(missing["needs_setup"])
        self.assertIn("administrator", missing["note"])
        unknown = self.status("block", None)
        self.assertFalse(unknown["blocked"])
        self.assertIn("Could not check", unknown["note"])

    def test_windows_checking_state_and_allow(self):
        st = self.status("block", sandbox_net.CHECKING, fresh=False)
        self.assertTrue(st["checking"])
        self.assertFalse(st["blocked"])
        allow = self.status("allow", True)
        self.assertFalse(allow["blocked"])
        self.assertFalse(allow["needs_setup"])

    def test_the_setting_alone_never_makes_a_windows_claim(self):
        # setting block + filters absent must read as not blocked
        self.assertFalse(self.status("block", False)["blocked"])

    def test_linux_follows_the_setting(self):
        with mock.patch.object(sandbox, "sys", mock.Mock(platform="linux")), mock.patch.object(sandbox, "IS_WINDOWS", False), \
                mock.patch.object(sandbox, "availability", return_value=sandbox.Availability(True, "linux")):
            self.assertTrue(sandbox.network_status("block")["blocked"])
            self.assertFalse(sandbox.network_status("allow")["blocked"])
            self.assertTrue(sandbox.network_status(False)["blocked"])  # old bool form: network wanted?
            self.assertFalse(sandbox.network_status(True)["blocked"])

    def test_mac_says_not_available_yet(self):
        with mock.patch.object(sandbox, "sys", mock.Mock(platform="darwin")), mock.patch.object(sandbox, "IS_WINDOWS", False):
            st = sandbox.network_status("block")
        self.assertFalse(st["can_block"])
        self.assertIn("not available", st["note"])

    def test_access_denied_socket_text_reads_as_a_network_block(self):
        out = "OSError: [WinError 10013] An attempt was made to access a socket in a way forbidden by its access permissions"
        self.assertIn("no network", sandbox.blocked_hint(1, out, network_blocked=True))
        self.assertTrue(sandbox.has_net_marker(out))
        self.assertEqual(sandbox.blocked_hint(1, out, network_blocked=False), "")


class FilterPlanTests(unittest.TestCase):
    def test_keys_are_unique_and_cover_every_layer(self):
        keys = sandbox_net.filter_keys()
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len(keys), 2 * len(sandbox_net._LAYERS))
        loop = {sandbox_net._filter_key(i, 1) for i in range(len(sandbox_net._LAYERS))}
        self.assertFalse(loop & set(keys))
        self.assertEqual(len(sandbox_net._LAYERS), 4)  # connect and accept, IPv4 and IPv6

    def test_security_descriptors_pair_a_deny_of_the_marker_with_a_plain_everyone_check(self):
        permit = sandbox_net.SDDL_PERMIT.format(marker=sandbox.NET_MARKER_SID)
        self.assertIn(f"(D;;CC;;;{sandbox.NET_MARKER_SID})", permit)
        self.assertTrue(permit.endswith("(A;;CC;;;WD)"))
        self.assertEqual(sandbox_net.SDDL_BLOCK, "D:(A;;CC;;;WD)")
        self.assertNotIn("S-1-", sandbox_net.SDDL_BLOCK)

    def test_nothing_in_the_module_touches_windows_firewall_rules(self):
        src = Path(sandbox_net.__file__).read_text(encoding="utf-8")
        for word in ("netsh", "NetFirewallRule", "INetFwRule", "advfirewall"):
            self.assertNotIn(word, src)

    def test_not_windows_reads_as_unknown(self):
        with mock.patch.object(sandbox_net, "IS_WINDOWS", False):
            self.assertIsNone(sandbox_net.installed())
            self.assertIsNone(sandbox_net.probe())
            self.assertEqual(sandbox_net.run_elevated("install")[0], False)


class ProbeTests(unittest.TestCase):
    def setUp(self):
        # Build 71: a real background refresh started by an earlier test on the same xdist worker (any caller of
        # probe(wait=False)) can still hold the module's lock; a wait=False probe here then rightly starts no second refresh, and
        # the "a refresh is started" check failed under the parallel suite. Wait until that refresh has finished first.
        self.assertTrue(sandbox_net._probe_lock.acquire(timeout=60), "a background probe refresh never finished")
        sandbox_net._probe_lock.release()
        sandbox_net.forget_probe()
        self.addCleanup(sandbox_net.forget_probe)

    def probe(self, marked, plain, **kw):
        # a background refresh left by an earlier wait=False probe may still hold the lock and write the cache: let it finish first
        if sandbox_net._probe_lock.acquire(timeout=10):
            sandbox_net._probe_lock.release()
        sandbox_net.forget_probe()
        seq = iter([marked, plain])
        with mock.patch.object(sandbox_net, "IS_WINDOWS", True), mock.patch.object(sandbox_net, "_connect_refused", side_effect=lambda s: next(seq)), \
                mock.patch.object(sandbox, "_new_sid", return_value="S-1-5-5-9-9"), mock.patch.object(sandbox, "_logon_sid", return_value="S-1-5-5-0-1"):
            return sandbox_net.probe(**kw)

    def test_blocked_only_if_the_marked_connect_is_refused_and_the_plain_one_is_not(self):
        self.assertIs(self.probe(True, False), True)
        self.assertIs(self.probe(False, False), False)

    def test_a_control_that_is_refused_too_means_something_else_blocks_the_probe(self):
        self.assertIsNone(self.probe(True, True))

    def test_probe_that_cannot_run_is_unknown(self):
        self.assertIsNone(self.probe(None, False))

    def test_answers_are_cached(self):
        self.assertIs(self.probe(True, False), True)
        with mock.patch.object(sandbox_net, "IS_WINDOWS", True), mock.patch.object(sandbox_net, "_connect_refused", side_effect=AssertionError):
            self.assertIs(sandbox_net.probe(), True)

    def test_no_wait_gives_checking_until_a_first_answer_exists(self):
        sandbox_net.forget_probe()
        with mock.patch.object(sandbox_net, "IS_WINDOWS", True), mock.patch.object(sandbox_net.threading, "Thread") as th:
            self.assertEqual(sandbox_net.probe(wait=False), sandbox_net.CHECKING)
            th.return_value.start.assert_called_once()
        sandbox_net._probe_lock.release()  # the fake thread never ran its release


class ElevationTests(unittest.TestCase):
    def test_cli_reports_admin_needed_and_writes_the_message(self):
        with tempfile.TemporaryDirectory() as d:
            out = str(Path(d) / "m.txt")
            with mock.patch.object(sandbox_net, "install", side_effect=PermissionError("x")):
                self.assertEqual(sandbox_net._cli("install", out), sandbox_net.ERR_NOT_ADMIN)
            self.assertIn("administrator", Path(out).read_text(encoding="utf-8"))
            with mock.patch.object(sandbox_net, "remove") as rm:
                self.assertEqual(sandbox_net._cli("remove", out), sandbox_net.ERR_OK)
                rm.assert_called_once()
            self.assertEqual(sandbox_net._cli("bogus", out), sandbox_net.ERR_FAILED)

    def test_cli_installs_with_the_token_marker(self):
        with mock.patch.object(sandbox_net, "install") as inst:
            sandbox_net._cli("install")
        inst.assert_called_once_with(sandbox.NET_MARKER_SID)

    def test_run_elevated_refuses_unknown_actions(self):
        with self.assertRaises(ValueError):
            sandbox_net.run_elevated("format")


class ApiTests(unittest.TestCase):
    def test_route_needs_confirmation_and_a_known_action(self):
        from trigami.ui import sandbox_net_api
        from trigami.ui.store import ApiError
        app = mock.Mock()
        with self.assertRaises(ApiError):
            sandbox_net_api.post_setup(app, None, {"action": "install"})
        with self.assertRaises(ApiError):
            sandbox_net_api.post_setup(app, None, {"action": "wipe", "confirmed": True})
        with mock.patch.object(sandbox_net, "IS_WINDOWS", False), self.assertRaises(ApiError):
            sandbox_net_api.post_setup(app, None, {"action": "install", "confirmed": True})

    def test_route_runs_the_elevated_step_and_returns_the_new_status(self):
        from trigami.ui import sandbox_net_api
        app = mock.Mock(workspace=Path("."), home=Path("."))
        with mock.patch.object(sandbox_net, "IS_WINDOWS", True), \
                mock.patch.object(sandbox_net, "run_elevated", return_value=(False, "You declined the administrator prompt.")) as run, \
                mock.patch.object(sandbox_net_api, "sandbox_status", return_value={"network": {"needs_setup": True}}):
            code, body = sandbox_net_api.post_setup(app, None, {"action": "install", "confirmed": True})
        run.assert_called_once_with("install")
        self.assertEqual(code, 200)
        self.assertFalse(body["ok"])
        self.assertIn("declined", body["message"])
        self.assertTrue(body["sandbox_status"]["network"]["needs_setup"])

    def test_cli_command_status_and_bad_action(self):
        from trigami import cli
        with mock.patch.object(sandbox, "network_status", return_value={"blocked": True, "note": "ok."}), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(cli._sandbox_network_command(["status"]), 0)
        self.assertIn("ON", out.getvalue())
        with mock.patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(cli._sandbox_network_command(["nope"]), 2)


class RealCheckScriptIsInertTests(unittest.TestCase):
    """Build 71: tests/real_sandbox_net_check.py installs machine-wide network filters. pytest once collected it when it was
    named on the command line and it ran on DEVBOX. Importing it must do nothing, and its main() refuses without the opt-in."""

    def test_importing_the_script_and_calling_main_without_the_opt_in_change_nothing(self):
        import importlib.util
        path = Path(__file__).resolve().parent / "real_sandbox_net_check.py"
        if not path.exists():
            self.skipTest("the lab-only real check is not in the public export")
        with tempfile.TemporaryDirectory() as profile,                 mock.patch.dict(os.environ, {"USERPROFILE": profile}),                 mock.patch.object(sandbox_net, "run_elevated", side_effect=AssertionError("must not run")) as elevated,                 mock.patch.object(sandbox, "run_windows", side_effect=AssertionError("must not run")):
            os.environ.pop("TRIGAMI_REAL_NET_CHECK", None)
            spec = importlib.util.spec_from_file_location("real_sandbox_net_check_inert", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            with mock.patch("sys.stdout", new_callable=io.StringIO):
                self.assertEqual(mod.main(), 2)
            elevated.assert_not_called()
            self.assertEqual(list(Path(profile).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
