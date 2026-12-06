"""Build 61, items 6b, 7a and 7b: a remote command that times out or is canceled is ended ON the machine, the result says what
happened to the program, and an over-limit timeout_s is clamped (not refused). The two wrapper scripts are also run here, on
this computer only, to prove they pass output and exit codes through and that the kill script ends a process tree."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from trigami.remote import gate, procs
from trigami.remote.manager import RemoteManager
from trigami.remote.ssh import Out
from trigami.remote.store import Host, Pin

from .load_helpers import run_until

WIN = sys.platform == "win32"
BASH = shutil.which("bash")


class TextTests(unittest.TestCase):
    def test_ids_are_checked(self):
        for bad in ("", "xyz", "A" * 12, "0123456789ab; rm", "0123456789a"):
            with self.assertRaises(ValueError):
                procs.wrap_run(False, bad, "ls")
            with self.assertRaises(ValueError):
                procs.kill_run(True, bad)

    def test_the_command_is_carried_as_base64_never_as_script_text(self):
        evil = "echo 'x'; rm -rf / # \"$(whoami)\" `id`"
        rid = procs.new_id()
        sh = procs.wrap_run(False, rid, evil)
        self.assertNotIn("rm -rf", sh)
        self.assertNotIn("whoami", sh)
        self.assertEqual(sh.count("'"), 2)  # only the two quotes that wrap the script: nothing can close them early
        win = procs.wrap_run(True, rid, evil)
        self.assertTrue(win.startswith("powershell.exe -NoProfile -NonInteractive"))
        self.assertTrue(re.fullmatch(r"[A-Za-z0-9+/=]+", win.rsplit(" ", 1)[1]))

    def test_too_long_for_cmd_is_not_wrapped(self):
        self.assertIsNone(procs.wrap_run(True, procs.new_id(), "x" * 7000))
        self.assertIsNotNone(procs.wrap_run(False, procs.new_id(), "x" * 7000))

    def test_parse_end(self):
        self.assertEqual(procs.parse_end("ended 1234\n"), "ended 1234")
        self.assertEqual(procs.parse_end("junk\nalive 77\r\n"), "alive 77")
        self.assertEqual(procs.parse_end("gone\n"), "gone")
        self.assertEqual(procs.parse_end("nothing useful"), "")
        self.assertEqual(procs.parse_end("ended abc"), "")

    @unittest.skipUnless(BASH, "no bash")
    def test_posix_scripts_parse(self):
        rid = procs.new_id()
        for line in (procs.wrap_run(False, rid, "echo hi"), procs.kill_run(False, rid)):
            res = subprocess.run([BASH, "-n"], input=line, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)

    @unittest.skipUnless(shutil.which("powershell"), "no PowerShell")
    def test_windows_scripts_parse(self):
        rid = procs.new_id()
        for line in (procs.wrap_run(True, rid, "dir"), procs.kill_run(True, rid)):
            enc = line.rsplit(" ", 1)[1]
            res = subprocess.run(["powershell", "-NoProfile", "-Command",
                                  "$s=[Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($env:ENC));$e=$null;$t=$null;"
                                  "[void][System.Management.Automation.Language.Parser]::ParseInput($s,[ref]$t,[ref]$e);"
                                  "if($e.Count){$e|%{$_.Message};exit 1}"], capture_output=True, text=True, timeout=60,
                                 env={**os.environ, "ENC": enc})
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)


@unittest.skipUnless(BASH and not WIN, "the process-group kill needs a real POSIX system")
class PosixRunTests(unittest.TestCase):
    def test_wrapper_runs_and_the_kill_ends_the_whole_group(self):
        home = Path(tempfile.mkdtemp(prefix="procs-home-"))
        self.addCleanup(shutil.rmtree, home, True)
        env = {**os.environ, "HOME": str(home)}
        rid = procs.new_id()
        p = subprocess.Popen(["sh", "-c", procs.wrap_run(False, rid, "sleep 60 & sleep 61; echo no")], env=env, start_new_session=True,
                             stdout=subprocess.PIPE)
        pidfile = home / ".trigami-jobs" / f"{rid}.pid"
        deadline = time.time() + 10
        while not pidfile.exists() and time.time() < deadline:
            time.sleep(0.1)
        self.assertTrue(pidfile.exists())
        res = subprocess.run(["sh", "-c", procs.kill_run(False, rid)], env=env, capture_output=True, text=True, timeout=30)
        self.assertTrue(procs.parse_end(res.stdout).startswith("ended"), res.stdout + res.stderr)
        p.wait(10)
        self.assertFalse(pidfile.exists())


@unittest.skipUnless(BASH, "no bash")
class PosixPassThroughTests(unittest.TestCase):
    def test_output_exit_code_and_cleanup(self):
        home = Path(tempfile.mkdtemp(prefix="procs-home-"))
        self.addCleanup(shutil.rmtree, home, True)
        env = {**os.environ, "HOME": home.as_posix()}
        rid = procs.new_id()
        res = subprocess.run([BASH, "-c", procs.wrap_run(False, rid, "echo hello-there; exit 3")], env=env, capture_output=True, text=True, timeout=30)
        self.assertIn("hello-there", res.stdout)
        self.assertEqual(res.returncode, 3)
        self.assertFalse((home / ".trigami-jobs" / f"{rid}.pid").exists())
        res = subprocess.run([BASH, "-c", procs.kill_run(False, rid)], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(procs.parse_end(res.stdout), "gone")


@unittest.skipUnless(WIN, "Windows only")
class WindowsRunTests(unittest.TestCase):
    def jobdir(self) -> Path:
        return Path(os.environ["TEMP"]) / "trigami-jobs"

    def test_output_and_exit_code_pass_through(self):
        rid = procs.new_id()
        res = run_until(procs.wrap_run(True, rid, "echo hello-there & exit 3"), lambda r: "#trigami-exit" in r.stdout,
                        capture_output=True, text=True, timeout=120)  # the wrapper's last line: PowerShell may fail to start under load
        self.assertIn("hello-there", res.stdout)
        self.assertEqual(res.returncode, 3)
        self.assertFalse((self.jobdir() / f"{rid}.pid").exists())
        res = run_until(procs.kill_run(True, rid), lambda r: procs.parse_end(r.stdout) != "", capture_output=True, text=True, timeout=120)
        self.assertEqual(procs.parse_end(res.stdout), "gone")

    def test_the_kill_ends_the_command_and_its_children(self):
        rid = procs.new_id()
        # a child of the shell that outlives a plain cut-off: ping runs for a minute
        p = subprocess.Popen(procs.wrap_run(True, rid, "ping -n 60 127.0.0.1 > nul"), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: p.poll() is None and p.kill())
        pidfile = self.jobdir() / f"{rid}.pid"
        deadline = time.time() + 30
        while not pidfile.exists() and time.time() < deadline:
            time.sleep(0.2)
        self.assertTrue(pidfile.exists())
        time.sleep(2)  # let the shell start its child
        res = subprocess.run(procs.kill_run(True, rid), capture_output=True, text=True, timeout=60)
        end = procs.parse_end(res.stdout)
        self.assertTrue(end.startswith("ended"), res.stdout + res.stderr)
        p.wait(15)
        self.assertFalse(pidfile.exists())
        # nothing of the tree remains: the recorded process is gone
        pid = end.split()[1]
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout
        self.assertNotIn(pid + " ", out + " ")

    def test_a_recycled_pid_is_not_killed(self):
        rid = procs.new_id()
        d = self.jobdir()
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{rid}.pid"
        f.write_text(f"{os.getpid()} 1\n", encoding="ascii")  # this very process, wrong start time
        res = run_until(procs.kill_run(True, rid), lambda r: procs.parse_end(r.stdout) != "", capture_output=True, text=True, timeout=120)
        self.assertEqual(procs.parse_end(res.stdout), "gone")
        self.assertFalse(f.exists())


class FakeTransport:
    def __init__(self, out, end):
        self.out, self.end, self.calls = out, end, []

    def run_tracked(self, host, command, timeout):
        self.calls.append((command, timeout))
        return self.out, self.end

    def kill_all(self):
        return 0

    def close(self):
        pass


class ManagerResultTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="procs-mgr-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.host = Host(name="box", address="10.0.0.5", account="claude", os="windows", access="rw", confirm="allow",
                         enabled=True, pin=Pin("ssh-ed25519", "AAAA", "SHA256:x"))

    def mgr(self, out, end):
        m = RemoteManager(self.home, transport=FakeTransport(out, end))
        m._live = lambda h: h  # the saved copy is not what is being tested
        return m

    def go(self, out, end, **args):
        m = self.mgr(out, end)
        text = m.run({"box": self.host}, {"host": "box", "command": "robocopy a b", **args})
        return m, text

    def test_timeout_says_the_program_was_ended(self):
        _m, text = self.go(Out(None, "partial", "", timed_out=True), "ended 4242", timeout_s=30)
        self.assertIn("did not finish in 30s", text)
        self.assertIn("was ended too", text)
        self.assertIn("4242", text)

    def test_timeout_that_could_not_end_it_warns(self):
        _m, text = self.go(Out(None, "", "", timed_out=True), "alive 99", timeout_s=30)
        self.assertIn("could NOT be ended", text)

    def test_untracked_and_unknown_are_honest(self):
        self.assertIn("not known yet", self.go(Out(None, "", "", timed_out=True), "untracked")[1])
        self.assertIn("could not check", self.go(Out(None, "", "", timed_out=True), "unknown")[1])
        self.assertIn("Nothing from this command is still running", self.go(Out(None, "", "", timed_out=True), "gone")[1])

    def test_normal_finish_is_unchanged(self):
        _m, text = self.go(Out(0, "fine", ""), "")
        self.assertIn("exit code 0", text)
        self.assertNotIn("ended", text)

    def test_over_limit_timeout_is_clamped_with_a_note(self):
        m, text = self.go(Out(0, "ok", ""), "", timeout_s=600)
        self.assertEqual(m.transport.calls[0][1], 300.0)
        self.assertIn("300 seconds was used", text)
        self.assertIn("remote_job_start", text)

    def test_gate_no_longer_denies_a_long_timeout_but_still_denies_nonsense(self):
        self.assertEqual(gate.check(self.host, gate.TOOL_RUN, {"host": "box", "command": "dir", "timeout_s": 600}).verdict, "allow")
        for bad in (0, -5, True, "60", 1.5):
            self.assertEqual(gate.check(self.host, gate.TOOL_RUN, {"host": "box", "command": "dir", "timeout_s": bad}).verdict, "deny", bad)


if __name__ == "__main__":
    unittest.main()
