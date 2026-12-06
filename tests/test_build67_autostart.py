"""Build 67 (item H): "Launch when I sign in", backend and routes. Everything runs against a fake backend or a fake registry
module: no real registry write, no real scheduled task, no real start entry is ever made by these tests."""

from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.ui_harness import GuiCase
from trigami import autostart
from trigami.autostart import FakeBackend, WindowsRunKey
from trigami.ui import launch
from trigami.ui.lock import write_lock
from ._pro import needs_pro

ROOT = Path(__file__).resolve().parents[1]

# What `schtasks /query /fo csv /v` prints (trimmed), including the test agent's hand-made logon task.
SCHTASKS = (
    '"HostName","TaskName","Next Run Time","Status","Logon Mode","Last Run Time","Last Result","Author","Task To Run","Scheduled Task State"\r\n'
    '"QUANT","\\Trigami web UI","N/A","Ready","Interactive only","11/14/2026 9:00:00 AM","0","quant",'
    '"C:\\Users\\alex\\AppData\\Local\\Programs\\Trigami\\trigami.exe gui --host 192.0.2.30 --port 8780 --no-window","Enabled"\r\n'
    '"QUANT","\\Defrag","N/A","Ready","Interactive","N/A","0","SYSTEM","%windir%\\system32\\defrag.exe -c","Enabled"\r\n'
    '"HostName","TaskName","Next Run Time","Status","Logon Mode","Last Run Time","Last Result","Author","Task To Run","Scheduled Task State"\r\n'
    '"QUANT","\\Old Trigami","N/A","Ready","Interactive","N/A","0","quant","C:\\x\\trigami.exe gui","Disabled"\r\n'
)


class FakeWinreg:
    """Just enough of winreg, over dicts. Keys: (hive, view-agnostic) -> {name: data}."""
    HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE = "HKCU", "HKLM"
    KEY_READ, KEY_SET_VALUE, KEY_WOW64_64KEY, KEY_WOW64_32KEY, REG_SZ = 1, 2, 0x100, 0x200, 1

    def __init__(self, hkcu=None, hklm=None):
        self.store = {"HKCU": dict(hkcu or {}), "HKLM": dict(hklm or {})}
        self.approved: dict = {}  # Explorer StartupApproved Run (HKCU)
        self.writes: list[tuple] = []

    class _Key:
        def __init__(self, vals):
            self.vals = vals

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def OpenKey(self, hive, sub, reserved=0, access=0):
        return self._Key(self.approved if "StartupApproved" in sub else self.store[hive])

    CreateKeyEx = OpenKey

    def EnumValue(self, key, i):
        items = list(key.vals.items())
        if i >= len(items):
            raise OSError
        n, d = items[i]
        return n, d, 1

    def SetValueEx(self, key, name, _r, _t, data):
        self.writes.append(("set", name, data))
        key.vals[name] = data

    def DeleteValue(self, key, name):
        self.writes.append(("delete", name))
        if name not in key.vals:
            raise FileNotFoundError
        del key.vals[name]


class Ns:  # a parsed `trigami gui` command line
    def __init__(self, **kw):
        self.host, self.port, self.no_window, self.http = "127.0.0.1", 0, False, False
        self.model = self.models = self.workspace = None
        self.print_url = False
        self.__dict__.update(kw)


class HomeCase(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.home = Path(t.name)


class CommandTests(HomeCase):
    def test_packaged_command_uses_the_installed_exe_and_conhost_headless(self):
        cmd = autostart.build_command(["--no-window"], frozen=True, exe=r"C:\Users\a b\AppData\Local\Programs\Trigami\trigami.exe",
                                      platform="win32")
        self.assertIn("conhost.exe", cmd)
        self.assertIn("--headless", cmd)
        self.assertIn(r'"C:\Users\a b\AppData\Local\Programs\Trigami\trigami.exe" gui --no-window', cmd)

    def test_source_command_uses_python_dash_m(self):
        cmd = autostart.build_command([], frozen=False, exe="/venv/bin/python", platform="linux")
        self.assertEqual(cmd, "/venv/bin/python -m trigami gui")

    def test_args_keep_bind_settings_and_never_the_url_or_a_token(self):
        ns = Ns(host="192.0.2.30", port=8780, no_window=True, print_url=True, models=r"C:\m\models.toml")
        args = autostart.args_from_namespace(ns)
        self.assertEqual(args, ["--host", "192.0.2.30", "--port", "8780", "--no-window", "--models", r"C:\m\models.toml"])
        self.assertNotIn("--print-url", args)
        self.assertEqual(autostart.mode_of(args), "web")
        self.assertEqual(autostart.mode_of([]), "window")

    def test_a_hand_edited_record_cannot_add_flags(self):
        (self.home / autostart.LAUNCH_FILE).write_text(json.dumps(
            {"mode": "web", "args": ["--print-url", "--no-window", "--evil", "x"]}))
        self.assertEqual(autostart.read_launch(self.home), {"mode": "window", "args": []})  # the parser refuses unknown flags
        (self.home / autostart.LAUNCH_FILE).write_text(json.dumps({"args": ["--print-url", "--no-window", "--port", "8000"]}))
        self.assertEqual(autostart.read_launch(self.home), {"mode": "web", "args": ["--port", "8000", "--no-window"]})
        (self.home / autostart.LAUNCH_FILE).write_text("not json")
        self.assertEqual(autostart.read_launch(self.home)["mode"], "window")

    def test_a_quote_in_a_value_is_dropped(self):
        self.assertEqual(autostart.args_from_namespace(Ns(workspace='C:\\x" & calc')), [])


class StatusAndSetTests(HomeCase):
    def test_off_by_default_and_nothing_made_by_reading(self):
        be = FakeBackend()
        st = autostart.status(self.home, be)
        self.assertEqual(st, {"supported": True, "enabled": False, "ours": False, "existing": "", "mode": "window"})
        self.assertEqual(be.calls, [])
        self.assertFalse((self.home / autostart.RECORD_FILE).exists())

    def test_unsupported_system(self):
        be = FakeBackend(supported=False)
        self.assertFalse(autostart.status(self.home, be)["supported"])
        with self.assertRaises(autostart.AutostartError):
            autostart.set(self.home, True, be)
        self.assertEqual(be.calls, [])

    def test_on_writes_the_last_launch_mode_and_records_it(self):
        autostart.record_launch(self.home, Ns(no_window=True, host="10.0.0.5", port=9000), backend=FakeBackend())
        be = FakeBackend()
        st = autostart.set(self.home, True, be)
        self.assertTrue(st["enabled"] and st["ours"])
        self.assertEqual(st["mode"], "web")
        self.assertEqual(st["existing"], "")
        (kind, command), = be.calls
        self.assertEqual(kind, "write")
        self.assertIn("--no-window", command)
        self.assertIn("--host 10.0.0.5", command)
        self.assertNotRegex(command, r"token|\?t=|sh_session")
        rec = json.loads((self.home / autostart.RECORD_FILE).read_text())
        self.assertEqual((rec["ours"], rec["value"]), (True, "Trigami"))

    def test_off_removes_only_what_it_made(self):
        be = FakeBackend()
        autostart.set(self.home, True, be)
        st = autostart.set(self.home, False, be)
        self.assertEqual((st["enabled"], st["ours"]), (False, False))
        self.assertIsNone(be.value)
        self.assertFalse((self.home / autostart.RECORD_FILE).exists())

    def test_a_value_named_trigami_that_is_not_ours_is_left_alone(self):
        be = FakeBackend(ours=r'"C:\Tools\trigami.exe" gui')  # someone else's value, no record in this home
        st = autostart.status(self.home, be)
        self.assertFalse(st["ours"])
        self.assertTrue(st["enabled"])
        self.assertIn("did not make", st["existing"])
        with self.assertRaises(autostart.AutostartError):
            autostart.set(self.home, True, be)
        autostart.set(self.home, False, be)
        self.assertEqual(be.value, r'"C:\Tools\trigami.exe" gui')  # off did not remove it
        self.assertNotIn(("remove",), be.calls)

    def test_an_existing_entry_blocks_a_second_one(self):
        be = FakeBackend(others=['the scheduled task "Trigami web UI"'])
        st = autostart.status(self.home, be)
        self.assertEqual((st["enabled"], st["ours"]), (True, False))
        self.assertEqual(st["existing"], 'the scheduled task "Trigami web UI"')
        with self.assertRaises(autostart.AutostartError) as cm:
            autostart.set(self.home, True, be)
        self.assertEqual(cm.exception.status, 409)
        self.assertEqual(be.calls, [])
        self.assertFalse((self.home / autostart.RECORD_FILE).exists())
        # off with nothing of ours does nothing, and leaves their task alone
        autostart.set(self.home, False, be)
        self.assertEqual(be.calls, [])

    def test_more_than_one_existing_entry_is_counted(self):
        be = FakeBackend(others=["a", "b", "c"])
        self.assertTrue(autostart.status(self.home, be)["existing"].endswith("(and 2 more)"))


class RecordLaunchTests(HomeCase):
    def test_records_the_mode_and_does_not_create_an_entry(self):
        be = FakeBackend()
        autostart.record_launch(self.home, Ns(no_window=True), backend=be)
        self.assertEqual(json.loads((self.home / autostart.LAUNCH_FILE).read_text()), {"mode": "web", "args": ["--no-window"]})
        self.assertEqual(be.calls, [])
        self.assertIsNone(be.value)

    def test_when_the_switch_is_on_the_command_follows_the_last_launch(self):
        be = FakeBackend()
        autostart.set(self.home, True, be)
        old = be.value
        autostart.record_launch(self.home, Ns(no_window=True), backend=be)
        self.assertNotEqual(be.value, old)
        self.assertIn("--no-window", be.value)
        self.assertEqual(json.loads((self.home / autostart.RECORD_FILE).read_text())["command"], be.value)

    def test_a_value_that_is_not_ours_is_never_rewritten(self):
        be = FakeBackend(ours="their command trigami.exe")
        autostart.record_launch(self.home, Ns(no_window=True), backend=be)  # no record in this home
        self.assertEqual(be.value, "their command trigami.exe")
        self.assertEqual(be.calls, [])

    def test_never_raises(self):
        autostart.record_launch(self.home / "no" / "such" / "\0", Ns())  # a bad path is swallowed


class DetectionTests(HomeCase):
    def test_schtasks_csv_finds_quants_logon_task_and_skips_disabled_and_others(self):
        self.assertEqual(autostart.parse_schtasks_csv(SCHTASKS), ["Trigami web UI"])
        self.assertEqual(autostart.parse_schtasks_csv(""), [])

    def test_windows_backend_over_a_fake_registry(self):
        wr = FakeWinreg(hkcu={"OneDrive": r"C:\x\OneDrive.exe", "Other": r'"C:\Users\a\Trigami\trigami.exe" gui'},
                        hklm={"Common": r"C:\Program Files\Trigami\trigami.exe gui"})
        startup = self.home / "Startup"
        startup.mkdir()
        (startup / "Web console.lnk").write_bytes(b"L\x00\x00\x00" + "C:\\apps\\TRIGAMI.EXE".encode("utf-16-le") + b"\x00")
        (startup / "Calc.lnk").write_bytes(b"L\x00\x00\x00" + "C:\\apps\\calc.exe".encode("utf-16-le"))
        be = WindowsRunKey(winreg_module=wr, schtasks=lambda: SCHTASKS, startup_dirs=[startup])
        found = be.others()
        self.assertTrue(any('start entry "Other"' in f for f in found), found)
        self.assertTrue(any("computer-wide" in f and "Common" in f for f in found), found)
        self.assertTrue(any('Startup folder item "Web console"' in f for f in found), found)
        self.assertTrue(any('scheduled task "Trigami web UI"' in f for f in found), found)
        self.assertFalse(any("OneDrive" in f or "Calc" in f for f in found), found)
        self.assertEqual(wr.writes, [])  # looking never writes

    def test_windows_backend_write_and_remove_touch_only_the_trigami_value(self):
        wr = FakeWinreg(hkcu={"OneDrive": "x"})
        be = WindowsRunKey(winreg_module=wr, schtasks=lambda: "", startup_dirs=[])
        autostart.set(self.home, True, be)
        self.assertEqual(wr.store["HKCU"]["Trigami"], be.ours_command())
        self.assertEqual(wr.store["HKCU"]["OneDrive"], "x")
        autostart.set(self.home, False, be)
        self.assertEqual(list(wr.store["HKCU"]), ["OneDrive"])
        ops = [w[:2] for w in wr.writes]
        self.assertEqual(ops[0], ("set", "Trigami"))
        self.assertEqual({o for o in ops[1:]}, {("delete", "Trigami")})  # the Run value and the old "off" flag, by our name only

    def test_windows_own_startup_switch_is_respected(self):
        wr = FakeWinreg()
        be = WindowsRunKey(winreg_module=wr, schtasks=lambda: "", startup_dirs=[])
        autostart.set(self.home, True, be)
        self.assertTrue(autostart.status(self.home, be)["enabled"])
        wr.approved["Trigami"] = bytes([3]) + bytes(11)  # Settings > Apps > Startup > off
        st = autostart.status(self.home, be)
        self.assertEqual((st["ours"], st["enabled"]), (True, False))  # still ours, but Windows will not start it
        wr.approved["Trigami"] = bytes([2]) + bytes(11)
        self.assertTrue(autostart.status(self.home, be)["enabled"])
        wr.approved["Trigami"] = bytes([3]) + bytes(11)
        autostart.set(self.home, True, be)  # the person turns our switch on: the old "off" flag is cleared
        self.assertTrue(autostart.status(self.home, be)["enabled"])
        self.assertNotIn("Trigami", wr.approved)
        wr.approved["Trigami"] = bytes([3]) + bytes(11)
        autostart.set(self.home, False, be)
        self.assertEqual((wr.store["HKCU"], wr.approved), ({}, {}))

    def test_our_own_value_is_not_counted_as_an_existing_entry(self):
        wr = FakeWinreg()
        be = WindowsRunKey(winreg_module=wr, schtasks=lambda: "", startup_dirs=[])
        autostart.set(self.home, True, be)
        st = autostart.status(self.home, be)
        self.assertEqual((st["enabled"], st["ours"], st["existing"]), (True, True, ""))

    def test_mac_and_linux_backends_write_plain_files(self):
        for cls, name in ((autostart.LinuxAutostart, "trigami.desktop"), (autostart.MacLaunchAgent, "dev.trigami.login.plist")):
            d = self.home / cls.__name__
            be = cls(d)
            be.supported = lambda: True  # the file logic is the same on every OS; only the folder differs
            autostart.set(self.home, True, be)
            self.assertTrue((d / name).is_file(), cls.__name__)
            self.assertIn("gui", be.ours_command())
            autostart.set(self.home, False, be)
            self.assertFalse((d / name).exists())


class RecordingBackend(FakeBackend):
    """Records every call and never raises (a raising fake would be swallowed by record_launch's catch-all)."""


class NothingStartsOnItsOwn(GuiCase):
    def _real_start(self, argv, backend):
        """A real `launch.main` start (the stale lock of the stopped instance is taken over), with the OS backend replaced."""
        self.inst.stop()
        write_lock(self.home, self.inst.port, "stale-nonce")
        self.set_calls = []
        with mock.patch.object(autostart, "default_backend", return_value=backend), \
                mock.patch.object(autostart, "set", side_effect=lambda *a, **k: self.set_calls.append(a)), \
                mock.patch.object(launch, "config_home", return_value=self.home):
            return launch.main(argv, wait=lambda inst: None, out=io.StringIO(), trust_env=False,
                               window_opener=lambda *a: True, browser_opener=lambda u: True)

    def test_a_fresh_start_never_creates_an_entry(self):
        be = RecordingBackend()
        self.assertEqual(self._real_start(["--no-window"], be), 0)
        self.assertEqual((be.calls, be.value, self.set_calls), ([], None, []))
        self.assertEqual(autostart.read_launch(self.home)["mode"], "web")  # the record was made, nothing else
        self.assertFalse((self.home / autostart.RECORD_FILE).exists())

    def test_an_update_start_with_a_value_that_is_not_ours_leaves_it_alone(self):
        be = RecordingBackend(ours="old command trigami.exe gui")  # e.g. a hand-made entry; no record in this home
        self._real_start([], be)
        self.assertEqual((be.calls, be.value, self.set_calls), ([], "old command trigami.exe gui", []))

    def test_when_the_switch_is_already_on_a_start_only_refreshes_its_own_command(self):
        be = RecordingBackend()
        autostart.set(self.home, True, be)  # the person's switch (the real set, on the fake)
        be.calls.clear()
        self._real_start(["--no-window"], be)
        self.assertEqual([c[0] for c in be.calls], ["write"])
        self.assertIn("--no-window", be.value)
        self.assertEqual(self.set_calls, [])

    def test_importing_the_module_has_no_side_effects(self):
        self.assertFalse((self.home / autostart.RECORD_FILE).exists())
        self.assertEqual(autostart.status(self.home, FakeBackend())["enabled"], False)

    def test_the_installer_makes_no_start_entry(self):
        iss = (ROOT / "packaging" / "trigami.iss").read_text(encoding="utf-8", errors="replace")
        for needle in ("CurrentVersion\\Run", "RunOnce", "[Registry]", "{userstartup}", "{commonstartup}", "{startup}", "schtasks",
                       "Register-ScheduledTask", "HKCU", "HKLM"):
            self.assertNotIn(needle.lower(), iss.lower(), needle)
        # the only [Run] line is the optional "Open Trigami now" after setup, which is not a start entry
        run_block = iss.split("[Run]", 1)[1].split("[", 1)[0]
        lines = [l for l in run_block.splitlines() if l.strip() and not l.strip().startswith(";")]
        self.assertEqual(len(lines), 1)
        self.assertIn("postinstall", lines[0])
        self.assertIn("skipifsilent", lines[0])


class SingleInstanceTests(GuiCase):
    def test_a_second_start_in_the_same_mode_exits_harmlessly(self):
        calls = []
        self.inst.app.focus = lambda: calls.append(1)
        for argv in ([], ["--no-window"], ["--no-window", "--host", "127.0.0.1", "--port", "0"]):  # window mode and web mode
            out = io.StringIO()
            with mock.patch.object(launch, "config_home", return_value=self.home), \
                    mock.patch.object(launch, "start_instance", side_effect=AssertionError("a second server was started")):
                code = launch.main(argv, window_opener=lambda *a: True, browser_opener=lambda u: True, out=out)
            self.assertEqual(code, 0, argv)
            self.assertIn("already running", out.getvalue())
        self.assertEqual(len(calls), 3)  # each one only asked the first to come to the front

    def test_a_failed_second_start_on_a_network_bind_changes_nothing(self):
        """Web mode on a LAN address serves HTTPS only, so the focus call over loopback fails, the port cannot be taken,
        and the live lock says it is already running. That start must not touch the record or the entry."""
        be = RecordingBackend()
        autostart.record_launch(self.home, Ns(no_window=True, host="192.0.2.30", port=8780), backend=be)
        autostart.set(self.home, True, be)
        be.calls.clear()
        before = (self.home / autostart.LAUNCH_FILE).read_text()
        before_cmd = be.value
        (self.home / "gui.lock").write_text(json.dumps({"pid": os.getppid(), "port": 8780, "focus_nonce": "n"}))
        out = io.StringIO()
        with mock.patch.object(launch, "config_home", return_value=self.home), \
                mock.patch.object(launch, "try_focus", return_value=False), \
                mock.patch.object(launch, "pid_alive", return_value=True), \
                mock.patch.object(autostart, "default_backend", return_value=be), \
                mock.patch.object(launch, "start_instance", side_effect=launch.LaunchError("cannot listen on 192.0.2.30:8780: in use")):
            code = launch.main(["--no-window", "--host", "192.0.2.30", "--port", "8780", "--workspace", str(self.ws)],
                               window_opener=lambda *a: True, browser_opener=lambda u: True, out=out)
        self.assertEqual(code, 0)
        self.assertIn("already running", out.getvalue())
        self.assertEqual(be.calls, [])
        self.assertEqual(be.value, before_cmd)
        self.assertEqual((self.home / autostart.LAUNCH_FILE).read_text(), before)

    def test_a_launch_that_fails_to_start_changes_nothing(self):
        be = RecordingBackend()
        autostart.set(self.home, True, be)
        be.calls.clear()
        self.inst.stop()
        (self.home / "gui.lock").unlink(missing_ok=True)  # no live lock: the failure is a real one
        with mock.patch.object(launch, "config_home", return_value=self.home), \
                mock.patch.object(autostart, "default_backend", return_value=be), \
                mock.patch.object(launch, "start_instance", side_effect=launch.LaunchError("refusing to listen on 0.0.0.0")):
            code = launch.main(["--no-window", "--host", "0.0.0.0"], out=io.StringIO())
        self.assertEqual(code, 2)
        self.assertEqual(be.calls, [])
        self.assertFalse((self.home / autostart.LAUNCH_FILE).exists())

    def test_a_second_launch_does_not_overwrite_the_recorded_mode(self):
        autostart.record_launch(self.home, Ns(no_window=True), backend=FakeBackend())
        out = io.StringIO()
        with mock.patch.object(launch, "config_home", return_value=self.home):
            launch.main([], window_opener=lambda *a: True, browser_opener=lambda u: True, out=out)
        self.assertEqual(autostart.read_launch(self.home)["mode"], "web")  # the focus-only launch did not rewrite it

    def test_the_real_start_records_its_mode(self):
        self.inst.stop()  # nothing answers on that port any more: the stale lock is taken over
        write_lock(self.home, self.inst.port, "stale-nonce")
        with mock.patch.object(launch, "config_home", return_value=self.home):
            launch.main(["--no-window"], wait=lambda inst: None, out=io.StringIO(), trust_env=False)
        self.assertEqual(autostart.read_launch(self.home)["mode"], "web")


class RoutesTests(GuiCase):
    def setUp(self):
        super().setUp()
        self.be = FakeBackend()
        self.inst.app.autostart_backend = self.be

    def audit_lines(self):
        from trigami.config import audit_log_path
        p = audit_log_path(self.home)
        return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if "autostart" in l] if p.exists() else []

    def test_get_reports_the_state(self):
        status, _h, body = self.c.get("/api/autostart")
        self.assertEqual(status, 200)
        name = body.pop("name")
        self.assertTrue(isinstance(name, str) and name)   # the computer's name, for "Turn this on at <NAME>."
        self.assertEqual(body, {"supported": True, "enabled": False, "ours": False, "existing": "", "mode": "window", "local": True})

    def test_post_turns_it_on_and_off_and_audits_both(self):
        status, _h, body = self.c.post("/api/autostart", {"enabled": True})
        self.assertEqual(status, 200)
        self.assertTrue(body["enabled"] and body["ours"])
        self.assertIsNotNone(self.be.value)
        status, _h, body = self.c.post("/api/autostart", {"enabled": False})
        self.assertEqual((status, body["enabled"]), (200, False))
        self.assertIsNone(self.be.value)
        lines = [l for l in self.audit_lines() if l.get("tool") == "autostart_set"]
        self.assertEqual([l["args"] for l in lines], [{"enabled": True}, {"enabled": False}])
        self.assertTrue(all(l["verdict"] == "allow" for l in lines))
        self.assertNotIn("trigami.exe", json.dumps(lines))  # no command line in the log

    def test_bad_body(self):
        for body in ({}, {"enabled": "yes"}, {"enabled": 1}):
            self.assertEqual(self.c.post("/api/autostart", body)[0], 400)
        self.assertEqual(self.be.calls, [])

    def test_an_existing_entry_gives_409_and_changes_nothing(self):
        self.be._others = ['the scheduled task "Trigami web UI"']
        status, _h, body = self.c.post("/api/autostart", {"enabled": True})
        self.assertEqual(status, 409)
        self.assertIn("already starts at sign-in", body["error"])
        self.assertEqual(self.be.calls, [])
        lines = [l for l in self.audit_lines() if l.get("tool") == "autostart_set"]
        self.assertEqual([l["verdict"] for l in lines], ["deny"])

    def test_unsupported_system_gives_409(self):
        self.be._supported = False
        self.assertEqual(self.c.get("/api/autostart")[2]["supported"], False)
        self.assertEqual(self.c.post("/api/autostart", {"enabled": True})[0], 409)

    @needs_pro
    def test_a_remote_request_is_refused_and_audited_and_get_still_works(self):
        fwd = {"X-Forwarded-For": "100.64.9.9"}  # a proxy header: not this computer's own screen
        status, _h, _b = self.c.request("POST", "/api/autostart", {"enabled": True}, headers=fwd)
        self.assertEqual(status, 403)
        self.assertEqual(self.be.calls, [])
        self.assertEqual(self.c.request("GET", "/api/autostart", headers=fwd)[0], 200)
        names = [l.get("tool") for l in self.audit_lines()]
        self.assertTrue(any(n in ("autostart_set", "mcp_autostart_set") for n in names), names)
        self.assertTrue(all(l["verdict"] == "deny" for l in self.audit_lines()))

    def test_the_name_is_strict_not_home_unlockable(self):
        src = (ROOT / "trigami" / "ui" / "autostart_api.py").read_text(encoding="utf-8")
        self.assertRegex(src, r'_local_only\(app, "autostart_set"')
        self.assertEqual(len(re.findall(r'"autostart_set"', src)), 2)  # the check, and the one audit record

    def test_routes_are_registered(self):
        from trigami.ui import api
        self.assertIn(r"/api/autostart", api.ROUTE_PATHS_FOR_TESTS)


class RealDetectionIsReadOnly(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_default_backend_lists_without_writing(self):
        be = autostart.default_backend()
        self.assertIsInstance(be, WindowsRunKey)
        with mock.patch.object(WindowsRunKey, "write", side_effect=AssertionError("wrote")), \
                mock.patch.object(WindowsRunKey, "remove", side_effect=AssertionError("removed")):
            found = be.others()
            be.ours_command()
        self.assertIsInstance(found, list)


if __name__ == "__main__":
    unittest.main()
