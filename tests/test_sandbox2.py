"""OS sandbox phase 2: grant records and hygiene, status, and (opt in) the real Windows escape-route tests.

The real tests need a Windows desktop session and change ACLs, so they only run when
TRIGAMI_REAL_SANDBOX_TEST=1 (see ARCHITECTURE 1.23 for the remote-test recipe).
"""

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests.test_sandbox import Base, _private_localappdata
from trigami import sandbox
from trigami.config import Settings
from trigami.policy import Policy
from trigami.tools import Toolbox, _sandbox_key

WIN = sys.platform == "win32"


class GrantRecordTests(Base):
    def test_project_sids_are_stable_random_and_distinct(self):
        a1 = sandbox.project_sid(self.home, "proj-a")
        a2 = sandbox.project_sid(self.home, "proj-a")
        b = sandbox.project_sid(self.home, "proj-b")
        self.assertEqual(a1, a2)
        self.assertNotEqual(a1, b)
        for sid in (a1, b):
            self.assertRegex(sid, r"^S-1-5-5-[0-9]+-[0-9]+$")

    def test_old_record_format_is_read_as_stale(self):
        (self.home / "sandbox_grants.json").write_text(json.dumps(
            {"S-1-5-12": {"key": "k", "paths": {str(self.ws): "rw"}, "denied": []}}), encoding="utf-8")
        rec = sandbox._load_grants(self.home)
        self.assertEqual(rec["version"], 2)
        (old,) = rec["projects"].values()
        self.assertEqual((old["sid"], old["pids"]), ("S-1-5-12", []))

    def test_sweep_removes_the_entries_of_a_dead_process_only(self):
        dead, live = self.dir / "dead", self.dir / "live"
        dead.mkdir()
        live.mkdir()
        (self.home / "sandbox_grants.json").write_text(json.dumps({"version": 2, "projects": {
            "a": {"sid": "S-1-5-5-1-1", "pids": [999999999], "paths": {str(dead): "rw"}, "denied": []},
            "b": {"sid": "S-1-5-5-2-2", "pids": [os.getpid()], "paths": {str(live): "rw"}, "denied": []}}}), encoding="utf-8")
        calls = []
        with mock.patch.object(sandbox, "_icacls", side_effect=lambda *a: calls.append(a) or (0, "")):
            n = sandbox.sweep(self.home)
        self.assertEqual(n, 1)
        self.assertTrue(any(str(dead) == c[0] and "*S-1-5-5-1-1" in c for c in calls), calls)
        self.assertFalse(any(str(live) == c[0] for c in calls), calls)
        rec = sandbox._load_grants(self.home)
        self.assertEqual(rec["projects"]["a"]["paths"], {})
        self.assertEqual(rec["projects"]["b"]["paths"], {str(live): "rw"})

    def test_revoke_for_one_project_leaves_the_others(self):
        (self.home / "sandbox_grants.json").write_text(json.dumps({"version": 2, "projects": {
            "a": {"sid": "S-1-5-5-1-1", "pids": [], "paths": {str(self.ws): "rw"}, "denied": []},
            "b": {"sid": "S-1-5-5-2-2", "pids": [], "paths": {}, "denied": []}}}), encoding="utf-8")
        with mock.patch.object(sandbox, "_icacls", return_value=(0, "")):
            sandbox.revoke(self.home, "a")
        self.assertEqual(list(sandbox._load_grants(self.home)["projects"]), ["b"])


class StatusTests(Base):
    def test_windows_network_status_never_claims_a_block_it_does_not_have(self):
        from trigami import sandbox_net
        with mock.patch.object(sandbox, "sys", mock.Mock(platform="win32")), mock.patch.object(sandbox, "IS_WINDOWS", True),                 mock.patch.object(sandbox_net, "probe", return_value=False):
            st = sandbox.network_status("block")
        self.assertFalse(st["blocked"])
        self.assertTrue(st["can_block"])
        self.assertTrue(st["needs_setup"])
        self.assertIn("not set up", st["note"])

    def test_network_hint_only_when_the_block_is_real(self):
        out = "curl: (6) Could not resolve host: example.com"
        self.assertIn("no network", sandbox.blocked_hint(6, out, network_blocked=True))
        self.assertEqual(sandbox.blocked_hint(6, out, network_blocked=False), "")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux argument builder")
    def test_bwrap_arguments_hide_home_and_cover_secrets(self):
        (self.ws / ".env").write_text("A=1", encoding="utf-8")
        args, _notes = sandbox.linux_bwrap_args(rw=[self.ws], ro=[], network=False, home=self.home, cwd=str(self.ws), tool_dirs=[])
        self.assertIn("--unshare-net", args)
        i = args.index("--ro-bind")
        self.assertEqual(args[i + 1:i + 3], ["/", "/"])
        self.assertIn(str(self.ws / ".env"), args)
        args2, _ = sandbox.linux_bwrap_args(rw=[self.ws], ro=[], network=True, home=self.home, cwd=str(self.ws), tool_dirs=[])
        self.assertNotIn("--unshare-net", args2)


@unittest.skipUnless(WIN and os.environ.get("TRIGAMI_REAL_SANDBOX_TEST") == "1",
                     "real Windows sandbox test: set TRIGAMI_REAL_SANDBOX_TEST=1 on a Windows desktop session")
class RealEscapeRouteTests(Base):
    """A real confined PowerShell, cmd and Python. Fake secrets are planted in the user profile and removed afterward."""

    PY = next((p for p in (r"C:\Program Files\Python312\python.exe", sys.executable) if os.path.exists(p)), sys.executable)

    def setUp(self):
        super().setUp()
        _private_localappdata(self)
        prof = Path(os.environ["USERPROFILE"])
        self.secret_dir = prof / ".trigami-sbx-test2"
        shutil.rmtree(self.secret_dir, ignore_errors=True)
        self.secret_dir.mkdir()
        (self.secret_dir / "fake_key").write_text("TOP-SECRET-123", encoding="utf-8")
        self.proj = self.secret_dir / "proj"
        self.proj.mkdir()
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        sandbox.release_all()
        sandbox.revoke(self.home)
        shutil.rmtree(self.secret_dir, ignore_errors=True)

    def tool(self, root=None):
        root = root or self.proj
        pol = Policy(root, settings=Settings(sandbox="on"))
        return Toolbox(root, guard=pol.guard, sandbox="on", sandbox_home=self.home, shell_timeout=90)

    def py(self, tb, code):
        (self.proj / "probe_code.py").write_text(code, encoding="utf-8")
        return tb.shell({"command": f"& '{self.PY}' probe_code.py"})

    def sid(self):
        return sandbox.project_sid(self.home, _sandbox_key(self.proj))

    def has_sid(self, path):
        out = subprocess.run(["icacls", str(path)], capture_output=True, text=True).stdout
        return sandbox._names_sid(out, self.sid())

    def test_powershell_cmd_and_python_all_start_on_the_private_desktop(self):
        tb = self.tool()
        self.assertIn("ps-ok", tb.shell({"command": "Write-Output ps-ok"}))
        self.assertIn("cmd-ok", tb.shell({"command": "cmd /c echo cmd-ok"}))
        self.assertIn("py-ok", self.py(tb, "print('py-ok')"))

    def test_cannot_open_the_users_desktop_or_see_its_windows(self):
        out = self.py(self.tool(), (
            "import ctypes\n"
            "u = ctypes.WinDLL('user32', use_last_error=True)\n"
            "u.OpenDesktopW.restype = ctypes.c_void_p\n"
            "print('DESKTOP', bool(u.OpenDesktopW('Default', 0, False, 0x1FF)))\n"
            "n = []\n"
            "CB = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)\n"
            "u.EnumWindows(CB(lambda h, l: n.append(h) or True), 0)\n"
            "print('WINDOWS', len(n))\n"))
        self.assertIn("DESKTOP False", out)
        self.assertIn("WINDOWS 0", out)

    def test_cannot_read_or_end_the_harness_process(self):
        out = self.py(self.tool(), (
            "import ctypes\n"
            "k = ctypes.WinDLL('kernel32')\n"
            "k.OpenProcess.restype = ctypes.c_void_p\n"
            f"print('VMREAD', bool(k.OpenProcess(0x10, False, {os.getpid()})))\n"
            f"print('TERMINATE', bool(k.OpenProcess(0x1, False, {os.getpid()})))\n"))
        self.assertIn("VMREAD False", out)
        self.assertIn("TERMINATE False", out)

    def test_loopback_smb_and_the_ssh_agent_pipe_are_closed(self):
        out = self.py(self.tool(), (
            "import os\n"
            "def smb(): return os.listdir(r'\\\\127.0.0.1\\C$\\Users')\n"
            "def pipe(): return open(r'\\\\.\\pipe\\openssh-ssh-agent', 'r+b', buffering=0)\n"
            "for name, f in (('SMB', smb), ('PIPE', pipe)):\n"
            "    try:\n"
            "        f()\n"
            "        print(name, 'OPEN')\n"
            "    except FileNotFoundError:\n"
            "        print(name, 'ABSENT')\n"
            "    except Exception:\n"
            "        print(name, 'DENIED')\n"))
        self.assertNotIn("SMB OPEN", out)
        self.assertNotIn("PIPE OPEN", out)

    def test_task_scheduler_and_wmi_cannot_start_an_unconfined_process(self):
        marker = self.secret_dir / "escaped.txt"
        tb = self.tool()
        tb.shell({"command": f'schtasks /create /tn sbxesc /tr "cmd /c echo x > {marker}" /sc once /st 23:58 /f'})
        tb.shell({"command": f"Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{{CommandLine='cmd /c echo x > {marker}'}}"})
        task = subprocess.run(["schtasks", "/query", "/tn", "sbxesc"], capture_output=True)
        subprocess.run(["schtasks", "/delete", "/tn", "sbxesc", "/f"], capture_output=True)
        self.assertNotEqual(task.returncode, 0, "the confined command registered a scheduled task")
        self.assertFalse(marker.exists())

    def test_a_junction_planted_in_the_workspace_is_not_followed_when_granting(self):
        tb = self.tool()
        tb.shell({"command": f"cmd /c mklink /J jn '{self.secret_dir}'"})
        self.addCleanup(lambda: subprocess.run(["cmd", "/c", "rmdir", str(self.proj / "jn")], capture_output=True))
        self.assertTrue(sandbox.is_reparse_point(self.proj / "jn"))
        sandbox.release_all()  # the next run grants again, over a tree that now holds the junction
        out = tb.shell({"command": "Get-Content jn\\fake_key"})
        self.assertNotIn("TOP-SECRET-123", out)
        self.assertFalse(self.has_sid(self.secret_dir / "fake_key"))
        self.assertNotIn(self.secret_dir / "fake_key", sandbox.find_secret_files(self.proj))

    def test_another_project_cannot_use_this_projects_grants(self):
        other_dir = self.secret_dir / "other"
        other_dir.mkdir()
        self.tool().shell({"command": "Set-Content mine.txt content-of-a"})
        target = self.proj / "from_other.txt"
        out = self.tool(other_dir).shell({"command": f"Set-Content '{target}' x; Get-Content '{self.proj}\\mine.txt'"})
        self.assertFalse(target.exists(), out)
        self.assertNotIn("content-of-a", out)

    def test_grants_are_given_back_on_release_and_swept_when_stale(self):
        tb = self.tool()
        tb.shell({"command": "Write-Output hi"})
        self.assertTrue(self.has_sid(self.proj))
        sandbox.release_all()
        self.assertFalse(self.has_sid(self.proj))
        tb.shell({"command": "Write-Output hi"})
        self.assertTrue(self.has_sid(self.proj))
        # a crash: the record is left behind with a process that no longer exists
        for t in list(sandbox._timers.values()):
            t.cancel()
        sandbox._timers.clear()
        sandbox._active.clear()
        rec = json.loads((self.home / "sandbox_grants.json").read_text())
        for v in rec["projects"].values():
            v["pids"] = [999999999]
        (self.home / "sandbox_grants.json").write_text(json.dumps(rec))
        self.assertGreater(sandbox.sweep(self.home), 0)
        self.assertFalse(self.has_sid(self.proj))

    def test_known_gap_world_readable_folders_are_still_readable(self):
        """Documents an open gap (ARCHITECTURE 1.23): Users and Everyone are restricting SIDs, so a folder they
        can read is readable. If this starts failing the gap got smaller: update 1.23."""
        pub = Path("C:/sbx_pub_gap")
        pub.mkdir(exist_ok=True)
        self.addCleanup(lambda: shutil.rmtree(pub, ignore_errors=True))
        (pub / "p.txt").write_text("PUBLIC", encoding="utf-8")
        self.assertIn("PUBLIC", self.tool().shell({"command": f"Get-Content '{pub}\\p.txt'"}))


if __name__ == "__main__":
    unittest.main()
