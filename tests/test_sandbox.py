"""The OS sandbox setting, the Braveheart overlay, the block-and-ask flow, and (opt in) real Windows runs.

The real-OS tests need a Windows desktop session and change ACLs, so they only run when
TRIGAMI_REAL_SANDBOX_TEST=1 (see ARCHITECTURE 1.26 for the remote-test recipe).
"""

import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from trigami import sandbox
from trigami.config import (
    ConfigError, Settings, auto_allow_flags, banner_lines, dump_toml, load_settings, with_braveheart,
)
from trigami.executor import Executor
from trigami.guard import HardDeny
from trigami.policy import ALLOW, CONFIRM, Policy
from trigami.tools import Toolbox

WIN = sys.platform == "win32"


def _private_localappdata(case):
    """Build 82 (NEXT_BUILD 212): a real confined run makes a `trigami-sandbox-<key>` folder under %LOCALAPPDATA%\Temp that nothing
    removed (about 150 piled up). Point LOCALAPPDATA at a folder of the test's own for the run and delete it afterward (registered
    first, so it runs after the test's own revoke). A run through pytest already has this from conftest; a plain unittest run does not."""
    import shutil
    la = tempfile.mkdtemp(prefix="trigami-test-localappdata-")
    case.addCleanup(shutil.rmtree, la, True)
    patch = mock.patch.dict(os.environ, {"LOCALAPPDATA": la})
    patch.start()
    case.addCleanup(patch.stop)
    return la


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.ws = self.dir / "ws"
        self.ws.mkdir()
        self.home = self.dir / "home"
        self.home.mkdir()


class SettingTests(Base):
    def test_default_is_on(self):
        self.assertEqual(Settings().sandbox, "on")
        self.assertNotIn("OS sandbox off", auto_allow_flags(Settings()))

    def test_round_trip_and_validation(self):
        s = Settings.from_dict({"sandbox": "off"})
        self.assertEqual(s.sandbox, "off")
        self.assertIn('sandbox = "off"', dump_toml(s))
        for bad in ("maybe", True, 1):
            with self.assertRaises(ConfigError):
                Settings.from_dict({"sandbox": bad})

    def test_off_is_a_flagged_risky_setting(self):
        s = Settings(sandbox="off")
        self.assertIn("OS sandbox off", auto_allow_flags(s))
        self.assertTrue(banner_lines(s))

    def test_loaded_from_the_project_and_global_files(self):
        (self.home / "config.toml").write_text('sandbox = "off"\n', encoding="utf-8")
        self.assertEqual(load_settings(self.ws, self.home).sandbox, "off")


class BraveheartTests(Base):
    @property
    def LOCKED(self):  # a command naming a protected harness file: a locked confirm normally
        return f'cat "{self.home}/audit.jsonl"'  # (config.toml stays denied even under Braveheart since build 33)

    def pol(self, settings):
        return Policy(self.ws, settings=settings, hard_deny=HardDeny.build(self.home))

    def run_cmd(self, settings, cmd, confirm):
        pol = self.pol(settings)
        tb = Toolbox(self.ws, guard=pol.guard, sandbox=settings.sandbox, sandbox_home=self.home)
        return Executor(pol, tb, confirm).run("shell", {"command": cmd})

    def test_on_runs_a_locked_command_with_no_prompt_and_no_sandbox(self):
        asked = []
        (self.ws / "marker.txt").write_text("x", encoding="utf-8")
        s = with_braveheart(Settings())
        self.assertEqual(s.sandbox, "off")
        with mock.patch.object(sandbox, "run_windows", side_effect=AssertionError("sandbox used")):
            res = self.run_cmd(s, "echo hi", lambda *a: asked.append(a) or False)
            self.assertEqual(res.status, "ok")
            d = self.pol(s).check("shell", {"command": self.LOCKED})
            self.assertEqual((d.verdict, d.locked), (ALLOW, False))
        self.assertEqual(asked, [])

    def test_off_brings_the_locks_and_the_sandbox_back(self):
        base = Settings()
        d = self.pol(base).check("shell", {"command": self.LOCKED})
        self.assertEqual((d.verdict, d.locked), (CONFIRM, True))
        self.assertEqual(base.sandbox, "on")
        self.assertEqual(replace(with_braveheart(base), braveheart=False, sandbox=base.sandbox).sandbox, "on")

    def test_it_is_the_only_switch_that_clears_locks(self):
        s = Settings(shell="allow-all", sandbox="off")
        d = self.pol(s).check("shell", {"command": self.LOCKED})
        self.assertEqual((d.verdict, d.locked), (CONFIRM, True))


class BlockFlowTests(Base):
    def make(self, confirm, sandbox_mode="on"):
        s = Settings(sandbox=sandbox_mode)
        pol = Policy(self.ws, settings=s)
        tb = Toolbox(self.ws, guard=pol.guard, sandbox=sandbox_mode, sandbox_home=self.home)
        return Executor(pol, tb, confirm), tb

    def test_unavailable_sandbox_never_runs_the_command(self):
        asked = []
        ex, tb = self.make(lambda tool, args, reason: asked.append(reason) or False)
        cmd = "echo hi > made.txt" if WIN else "echo hi > made.txt"
        with mock.patch.object(sandbox, "availability", return_value=sandbox.Availability(False, "linux", "no sandbox here")):
            res = ex.run("shell", {"command": "echo hi"})
        self.assertTrue(any("Blocked by the sandbox" in r for r in asked), asked)
        self.assertIn("did not allow", res.text)
        self.assertFalse((self.ws / "made.txt").exists())
        self.assertIn("Blocked by the sandbox", tb.last_block)

    def test_allow_once_runs_it_without_the_sandbox(self):
        ex, tb = self.make(lambda tool, args, reason: True)
        with mock.patch.object(sandbox, "availability", return_value=sandbox.Availability(False, "linux", "no sandbox here")):
            res = ex.run("shell", {"command": "echo hi"})
        self.assertIn("exit code 0", res.text)
        self.assertIn("hi", res.text)
        self.assertEqual(tb.sandbox, "on")  # only that one run was unsandboxed

    def test_denied_by_the_user_reports_the_block(self):
        seen = {}
        ex, tb = self.make(lambda tool, args, reason: seen.update(rule=ex.last_decision.rule) or False)
        with mock.patch.object(sandbox, "availability", return_value=sandbox.Availability(False, "macos", "not yet")):
            res = ex.run("shell", {"command": "echo hi"})
        self.assertEqual(seen["rule"], "sandbox.blocked")
        self.assertEqual(res.status, "ok")
        self.assertIn("Blocked by the sandbox", res.text)

    def test_sandbox_off_never_touches_the_sandbox_module(self):
        ex, tb = self.make(lambda *a: self.fail("asked"), sandbox_mode="off")
        with mock.patch.object(sandbox, "availability", side_effect=AssertionError("used")):
            res = ex.run("shell", {"command": "echo hi"})
        self.assertIn("exit code 0", res.text)

    def test_blocked_hint(self):
        self.assertEqual(sandbox.blocked_hint(0, "Access is denied"), "")
        self.assertEqual(sandbox.blocked_hint(1, "all fine"), "")
        h = sandbox.blocked_hint(1, "Set-Content : Access to the path 'C:\\Users\\x\\a.txt' is denied.")
        self.assertIn("Blocked by the sandbox", h)
        self.assertIn("C:\\Users\\x\\a.txt", h)
        self.assertIn("Blocked by the sandbox", sandbox.blocked_hint(1, "Permission denied"))


class SecretNameTests(Base):
    def test_names(self):
        for n in (".env", ".env.local", "id_rsa", "server.pem", "a.KEY", ".netrc"):
            self.assertTrue(sandbox.is_secret_name(n), n)
        for n in (".env.example", "readme.md", "keyboard.py", "environment.txt"):
            self.assertFalse(sandbox.is_secret_name(n), n)

    def test_finder_is_bounded_and_skips_dependency_folders(self):
        (self.ws / ".env").write_text("A=1", encoding="utf-8")
        (self.ws / "sub").mkdir()
        (self.ws / "sub" / "k.pem").write_text("x", encoding="utf-8")
        (self.ws / "node_modules").mkdir()
        (self.ws / "node_modules" / ".env").write_text("A=1", encoding="utf-8")
        got = {p.name for p in sandbox.find_secret_files(self.ws)}
        self.assertEqual(got, {".env", "k.pem"})


class ApiTests(Base):
    class FakeReq:
        def __init__(self, body):
            self.body = body
            self.query = {}

    def test_braveheart_endpoint_needs_confirm_and_the_old_phrase_still_works(self):
        from trigami.ui import api
        from trigami.config import BRAVEHEART_PHRASE
        calls = []
        app = mock.Mock()
        app.bind_host = "127.0.0.1"  # build 84: turning Braveheart on checks the request came from this computer's own screen
        app.set_braveheart = lambda on: calls.append(on)
        with mock.patch.object(api, "_body", side_effect=lambda req: req.body):
            with self.assertRaises(api.ApiError):
                api.post_braveheart(app, self.FakeReq({}))
            with self.assertRaises(api.ApiError):
                api.post_braveheart(app, self.FakeReq({"confirm": "true"}))
            self.assertEqual(calls, [])
            api.post_braveheart(app, self.FakeReq({"confirm": True}))
            api.post_braveheart(app, self.FakeReq({"phrase": BRAVEHEART_PHRASE}))
            api.delete_braveheart(app, self.FakeReq({}))
        self.assertEqual(calls, [True, True, False])

    def test_policy_view_reports_the_sandbox_and_never_the_braveheart_overlay(self):
        from trigami.ui.store import policy_view
        (self.home / "config.toml").write_text("braveheart = true" + chr(10) + 'shell = "ask"' + chr(10), encoding="utf-8")
        v = policy_view(self.ws, self.home)
        self.assertEqual(v["settings"]["shell"], "ask")  # the settings underneath, so a save never writes the overlay
        self.assertEqual(v["settings"]["sandbox"], "on")
        self.assertIn("available", v["sandbox_status"])
        self.assertTrue(load_settings(self.ws, self.home).braveheart)


@unittest.skipUnless(WIN and os.environ.get("TRIGAMI_REAL_SANDBOX_TEST") == "1",
                     "real Windows sandbox test: set TRIGAMI_REAL_SANDBOX_TEST=1 on a Windows desktop session")
class RealWindowsTests(Base):
    """A real confined PowerShell. A fake secret is planted in the user profile; it is removed afterward."""

    def setUp(self):
        super().setUp()
        _private_localappdata(self)
        prof = Path(os.environ["USERPROFILE"])
        self.secret_dir = prof / ".trigami-sbx-test"
        self.secret_dir.mkdir(exist_ok=True)
        self.secret = self.secret_dir / "fake_key"
        self.secret.write_text("TOP-SECRET-123", encoding="utf-8")
        self.addCleanup(self._cleanup)
        # the workspace lives inside the profile, like a real project
        self.proj = prof / ".trigami-sbx-test" / "proj"
        self.proj.mkdir(exist_ok=True)
        (self.proj / ".env").write_text("TOKEN=ABC", encoding="utf-8")

    def _cleanup(self):
        sandbox.revoke(self.home)
        import shutil
        shutil.rmtree(self.secret_dir, ignore_errors=True)

    def tool(self, mode):
        pol = Policy(self.proj, settings=Settings(sandbox=mode))
        return Toolbox(self.proj, guard=pol.guard, sandbox=mode, sandbox_home=self.home, shell_timeout=90)

    def test_confined_command_works_inside_the_workspace(self):
        out = self.tool("on").shell({"command": "Set-Content inside.txt hello; Get-Content inside.txt"})
        self.assertIn("hello", out)
        self.assertTrue((self.proj / "inside.txt").is_file())

    def test_cannot_write_outside_the_workspace(self):
        target = self.secret_dir / "outside.txt"
        tb = self.tool("on")
        out = tb.shell({"command": f"Set-Content '{target}' nope"})
        self.assertFalse(target.exists(), out)
        self.assertIn("Blocked by the sandbox", tb.last_block)

    def test_cannot_read_the_planted_secret(self):
        tb = self.tool("on")
        out = tb.shell({"command": f"Get-Content '{self.secret}'"})
        self.assertNotIn("TOP-SECRET-123", out)
        self.assertIn("Blocked by the sandbox", tb.last_block)

    def test_cannot_read_an_env_file_in_the_workspace(self):
        out = self.tool("on").shell({"command": "Get-Content .env"})
        self.assertNotIn("TOKEN=ABC", out)

    def test_temp_is_writable(self):
        out = self.tool("on").shell({"command": "Set-Content $env:TEMP\\t.txt ok; Get-Content $env:TEMP\\t.txt"})
        self.assertIn("ok", out)

    def test_off_gives_full_access_back(self):
        tb = self.tool("off")
        out = tb.shell({"command": f"Get-Content '{self.secret}'"})
        self.assertIn("TOP-SECRET-123", out)
        target = self.secret_dir / "outside.txt"
        tb.shell({"command": f"Set-Content '{target}' fine"})
        self.assertTrue(target.exists())
        self.assertEqual(tb.last_block, "")

    def test_timeout_kills_the_tree(self):
        tb = self.tool("on")
        tb.shell_timeout = 4
        out = tb.shell({"command": "Start-Sleep 60"})
        self.assertIn("timed out", out)


LINUX_OK = sys.platform.startswith("linux") and sandbox.availability().ok


@unittest.skipUnless(LINUX_OK, "needs Linux with a working bubblewrap")
class RealLinuxTests(Base):
    """Real bubblewrap runs (Linux). A fake secret is planted in the home folder; it is removed afterward."""

    def setUp(self):
        super().setUp()
        h = Path(os.path.expanduser("~"))
        self.secret_dir = h / ".trigami-sbx-test"
        self.secret_dir.mkdir(exist_ok=True)
        self.addCleanup(lambda: __import__("shutil").rmtree(self.secret_dir, ignore_errors=True))
        (self.secret_dir / "fake_key").write_text("TOP-SECRET-123", encoding="utf-8")
        (self.ws / ".env").write_text("TOKEN=ABC", encoding="utf-8")

    def run_sh(self, cmd, network=False, timeout=30, rw=None):
        return sandbox.run_linux(["sh", "-c", cmd], cwd=str(self.ws), env=dict(os.environ), timeout=timeout,
                                 rw=[self.ws] if rw is None else rw, ro=[], network=network, home=self.home, key="t")

    def text(self, r):
        return (r.stdout + r.stderr).decode("utf-8", "replace")

    def test_writes_inside_the_workspace(self):
        r = self.run_sh("echo hello > inside.txt && cat inside.txt")
        self.assertEqual(r.returncode, 0, self.text(r))
        self.assertTrue((self.ws / "inside.txt").is_file())

    def test_cannot_write_outside_or_to_the_system(self):
        target = self.secret_dir / "outside.txt"
        r = self.run_sh(f"echo x > '{target}'; echo y > /etc/trigami_sbx_test")
        self.assertFalse(target.exists())
        self.assertFalse(Path("/etc/trigami_sbx_test").exists())
        self.assertNotEqual(r.returncode, 0)

    def test_home_secrets_are_hidden(self):
        r = self.run_sh(f"cat '{self.secret_dir}/fake_key' 2>/dev/null; ls -a ~ | head -20")
        self.assertNotIn("TOP-SECRET-123", self.text(r))
        self.assertNotIn(".trigami-sbx-test", self.text(r))

    def test_env_file_in_the_workspace_is_hidden(self):
        r = self.run_sh("cat .env")
        self.assertNotIn("TOKEN=ABC", self.text(r))

    def test_host_tmp_and_run_are_not_visible(self):
        marker = Path(tempfile.gettempdir()) / "trigami_sbx_marker"
        marker.write_text("x")
        self.addCleanup(lambda: marker.unlink(missing_ok=True))
        r = self.run_sh(f"ls /tmp; ls /run | head -5")
        self.assertNotIn("trigami_sbx_marker", self.text(r))

    def test_network_off_blocks_and_on_allows(self):
        import socket
        import threading
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(5)
        port = srv.getsockname()[1]
        self.addCleanup(srv.close)
        threading.Thread(target=lambda: [srv.accept() for _ in range(2)], daemon=True).start()
        probe = f"python3 -c \"import socket; socket.create_connection(('127.0.0.1', {port}), timeout=3); print('CONNECTED')\""
        self.assertNotIn("CONNECTED", self.text(self.run_sh(probe, network=False)))
        self.assertIn("CONNECTED", self.text(self.run_sh(probe, network=True)))

    def test_timeout_kills_the_tree(self):
        r = self.run_sh("sleep 60", timeout=3)
        self.assertTrue(r.timed_out)

    def test_refuses_to_open_home_or_root(self):
        notes = sandbox.linux_bwrap_args(rw=[Path("/"), Path(os.path.expanduser("~"))], ro=[], network=False,
                                         home=self.home, cwd=str(self.ws), tool_dirs=[])[1]
        self.assertEqual(len(notes), 2, notes)

    def test_network_status_is_honest(self):
        self.assertTrue(sandbox.network_status(False)["blocked"])
        self.assertFalse(sandbox.network_status(True)["blocked"])


if __name__ == "__main__":
    unittest.main()
