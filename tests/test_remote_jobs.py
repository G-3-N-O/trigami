"""Build 61, item 6a (and the tips of 6c and 7d): background jobs on a network machine. The Windows scripts are also run on
this computer only, to prove a job reports output and the exit code and that stop ends a job's whole tree."""

import base64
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


def decode_line(line: str) -> str:
    return base64.b64decode(line.rsplit(" ", 1)[1]).decode("utf-16-le")


class JobTextTests(unittest.TestCase):
    def test_job_scripts_carry_the_command_as_base64_only(self):
        evil = "echo 'x'; rm -rf / # \"$(whoami)\" `id`"
        rid = procs.new_id()
        sh = procs.job_start(False, rid, evil)
        self.assertNotIn("whoami", sh)
        self.assertNotIn("rm -rf", sh)
        win = procs.job_start(True, rid, evil)
        self.assertTrue(re.fullmatch(r"[A-Za-z0-9+/=]+", win.rsplit(" ", 1)[1]))
        self.assertIsNone(procs.job_start(True, rid, "x" * 1001))
        self.assertIsNone(procs.job_start(False, rid, "x" * 1001))

    def test_status_parse_and_tail_clamp(self):
        self.assertEqual(procs.parse_status("state running\n--- output ---\nhi\n--- errors ---\n"),
                         ("running", "--- output ---\nhi\n--- errors ---"))
        self.assertEqual(procs.parse_status("noise\nstate finished 4\nx")[0], "finished 4")
        self.assertEqual(procs.parse_status("state evil; rm")[0], "unknown")
        rid = procs.new_id()
        self.assertIn("$tail = 200", decode_line(procs.job_status(True, rid, 99999)))
        self.assertIn("$tail = 1\n", decode_line(procs.job_status(True, rid, -4)))

    @unittest.skipUnless(BASH, "no bash")
    def test_job_scripts_parse_in_bash(self):
        rid = procs.new_id()
        for line in (procs.job_start(False, rid, "echo it's here"), procs.job_status(False, rid), procs.job_stop(False, rid)):
            res = subprocess.run([BASH, "-n"], input=line, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)

    @unittest.skipUnless(shutil.which("powershell"), "no PowerShell")
    def test_windows_job_scripts_parse(self):
        rid = procs.new_id()
        for line in (procs.job_start(True, rid, "dir"), procs.job_status(True, rid), procs.job_stop(True, rid)):
            res = subprocess.run(["powershell", "-NoProfile", "-Command",
                                  "$s=[Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($env:ENC));$e=$null;$t=$null;"
                                  "[void][System.Management.Automation.Language.Parser]::ParseInput($s,[ref]$t,[ref]$e);"
                                  "if($e.Count){$e|%{$_.Message};exit 1}"], capture_output=True, text=True, timeout=60,
                                 env={**os.environ, "ENC": line.rsplit(" ", 1)[1]})
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)


@unittest.skipUnless(WIN, "Windows only")
class WindowsJobTests(unittest.TestCase):
    def tidy(self, rid):
        for ext in ("out", "err", "code", "pid"):
            (Path(os.environ["TEMP"]) / "trigami-jobs" / f"{rid}.{ext}").unlink(missing_ok=True)

    def wait_state(self, rid, want, secs=150):
        end = time.time() + secs
        state, rest = "", ""
        while time.time() < end:
            res = run_until(procs.job_status(True, rid, 20), lambda r: "state " in r.stdout, capture_output=True, text=True, timeout=120)
            state, rest = procs.parse_status(res.stdout)
            if state.startswith(want):
                return state, rest
            time.sleep(1)
        self.fail(f"job never reached {want}: {state}")

    def test_job_runs_in_the_background_and_reports_output_and_exit_code(self):
        rid = procs.new_id()
        self.addCleanup(self.tidy, rid)
        res = run_until(procs.job_start(True, rid, "echo job-says-hi & echo oops 1>&2 & exit 4"), lambda r: "started" in r.stdout,
                        capture_output=True, text=True, timeout=120)
        self.assertIn("started", res.stdout, res.stdout + res.stderr)
        state, rest = self.wait_state(rid, "finished")
        self.assertEqual(state, "finished 4")
        self.assertIn("job-says-hi", rest)
        self.assertIn("oops", rest)

    def test_stop_ends_a_running_job_and_its_children(self):
        rid = procs.new_id()
        self.addCleanup(self.tidy, rid)
        run_until(procs.job_start(True, rid, "ping -n 90 127.0.0.1"), lambda r: "started" in r.stdout, capture_output=True, text=True, timeout=120)
        self.wait_state(rid, "running")
        time.sleep(2)
        res = run_until(procs.job_stop(True, rid), lambda r: procs.parse_end(r.stdout) != "", capture_output=True, text=True, timeout=120)
        self.assertTrue(procs.parse_end(res.stdout).startswith("ended"), res.stdout + res.stderr)
        state, _rest = self.wait_state(rid, "stopped", 90)
        self.assertEqual(state, "stopped")


class FakeJobTransport:
    def __init__(self):
        self.scripts, self.ended = [], []
        self.reply = "started 321\n"

    def run_script(self, host, line, timeout=60.0):
        self.scripts.append(line)
        return Out(0, self.reply, "")

    def end_remote(self, host, rid):
        self.ended.append(rid)
        return "ended 321"

    def kill_all(self):
        return 0

    def close(self):
        pass


class JobManagerTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="jobs-mgr-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.host = Host(name="box", address="10.0.0.5", account="claude", os="posix", access="rw", confirm="allow",
                         enabled=True, pin=Pin("ssh-ed25519", "AAAA", "SHA256:x"))
        self.t = FakeJobTransport()
        self.m = RemoteManager(self.home, transport=self.t)
        self.m._live = lambda h: h
        self.hosts = {"box": self.host}
        self.m.store.put("box", {"address": "10.0.0.5", "account": "claude", "auth": "agent", "os": "posix"})

    def start(self, cmd="robocopy a b /R:1 /W:1"):
        return self.m.job_start(self.hosts, {"host": "box", "command": cmd})

    def test_start_check_and_finish(self):
        text = self.start()
        self.assertIn("started", text)
        jid = self.m.jobs("box")[0]["id"]
        self.assertIn(jid, text)
        self.t.reply = "state running\n--- output ---\nhalf\n--- errors ---\n"
        self.assertIn("still running", self.m.job_check(self.hosts, {"host": "box", "job": jid}))
        self.assertEqual(len(self.m.jobs("box")), 1)
        self.t.reply = "state finished 0\n--- output ---\ndone\n--- errors ---\n"
        out = self.m.job_check(self.hosts, {"host": "box", "job": jid, "tail_lines": 5})
        self.assertIn("finished with exit code 0", out)
        self.assertIn("done", out)
        self.assertEqual(self.m.jobs("box"), [])

    def test_at_most_three_jobs_per_machine(self):
        for _ in range(3):
            self.assertIn("started", self.start())
        self.assertIn("error", self.start())

    def test_unknown_job_and_unknown_system_are_refused(self):
        self.assertIn("error", self.m.job_check(self.hosts, {"host": "box", "job": "0" * 12}))
        self.hosts = {"box": Host(**{**self.host.__dict__, "os": ""})}
        self.assertIn("not known yet", self.start())

    def test_a_start_that_does_not_report_started_leaves_no_job(self):
        self.t.reply = "Access is denied\n"
        self.assertIn("did not start", self.start())
        self.assertEqual(self.m.jobs("box"), [])

    def test_too_long_command_is_refused_with_advice(self):
        self.assertIn("remote_write_file", self.start("x" * 1001))

    def test_stop_ends_it_and_cancel_ends_the_rest(self):
        self.start()
        self.start()
        a, b = [j["id"] for j in self.m.jobs("box")]
        self.assertIn("was ended", self.m.job_stop(self.hosts, {"host": "box", "job": a}))
        self.assertEqual([j["id"] for j in self.m.jobs("box")], [b])
        self.m.cancel()
        self.assertEqual(self.m.jobs("box"), [])
        self.assertIn(b, self.t.ended)

    def test_gate_treats_job_tools_like_the_run_tool(self):
        ro = Host(**{**self.host.__dict__, "access": "ro", "confirm": "ask"})
        start = gate.check(ro, gate.TOOL_JOB_START, {"host": "box", "command": "dir"})
        self.assertEqual((start.verdict, start.locked), ("confirm", True))  # read only: a command cannot be checked
        self.assertEqual(gate.check(self.host, gate.TOOL_JOB_START, {"host": "box", "command": "sudo reboot"}).verdict, "deny")
        self.assertEqual(gate.check(self.host, gate.TOOL_JOB_START, {"host": "box", "command": "dir", "timeout_s": 5}).verdict, "deny")
        self.assertEqual(gate.check(self.host, gate.TOOL_JOB_CHECK, {"host": "box", "job": "x; rm"}).verdict, "deny")
        self.assertEqual(gate.check(self.host, gate.TOOL_JOB_CHECK, {"host": "box", "job": "0" * 12, "tail_lines": 500}).verdict, "deny")
        self.assertEqual(gate.check(self.host, gate.TOOL_JOB_STOP, {"host": "box", "job": "0" * 12}).verdict, "allow")
        self.assertEqual(gate.check(ro, gate.TOOL_JOB_CHECK, {"host": "box", "job": "0" * 12}).verdict, "confirm")  # asks like any remote tool
        self.assertIsInstance(gate.local_equivalent(gate.TOOL_JOB_START, {"host": "localhost", "command": "x"}), str)

    def test_the_tools_are_offered_and_the_tips_moved_to_wisdom(self):
        from trigami.wisdom import BUILTIN
        specs = self.m.specs_for(self.hosts)
        for name in gate.JOB_TOOLS:
            self.assertIn(name, specs)
        self.assertNotIn("/R:1 /W:1", specs["remote_run"].description)  # build 61: not repeated in every description
        tips = " ".join(b["wrong"] + " " + b["works"] for b in BUILTIN)
        self.assertIn("/R:1 /W:1", tips)
        self.assertIn("code and config files only", tips.replace("Back up the code and config files only", "code and config files only"))


if __name__ == "__main__":
    unittest.main()
