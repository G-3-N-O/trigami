"""Build 81: shell speed. Two pure-overhead cuts and the proof that nothing else changed.

1. A finished command is noticed at once (`shellwait`), not at the next 0.2 s tick. The cadence of every other check
   (cancel, time limit, repeated output, quiet, cycle, status) is the same.
2. The sandbox's "does this folder already carry my entry" check reads the access list in this process first; a yes is
   final, anything else still asks icacls.

What was NOT built, and why (measured and written up in the build 81 notes): a pre-started PowerShell. The command line
is fixed when a process is created, so a waiting process could only get its command through stdin, and stdin is not the
same input path as `-Command <text>` (see `StdinIsNotTheSameTests`). Every shell call still starts a fresh process in the
workspace with no carried folder, variables or environment; `FreshProcessTests` proves it. Temp folders only; the sandbox
tests use a fresh random SID on a folder made by tempfile and take it away again."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests._ci import SLOWDOWN
from trigami import cmdwatch, sandbox, shellwait
from trigami.tools import Toolbox

WIN = sys.platform == "win32"


def _pid_alive(pid: int) -> bool:
    if WIN:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class WakingTests(unittest.TestCase):
    def test_an_ended_command_is_reported_at_once(self):
        # A python child that ends the moment its stdin closes. The old 0.2 s tick reported it up to 0.2 s later.
        worst = 0.0
        for _ in range(5):
            proc = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.addCleanup(lambda p=proc: p.kill() if p.poll() is None else None)
            result: dict = {}

            def run():
                result["why"] = cmdwatch.supervise(shellwait.Waking(proc), cmdwatch.LiveOutput(), 30, poll=0)
                result["t"] = time.monotonic()

            t = threading.Thread(target=run)
            t.start()
            time.sleep(0.6)  # python is up and the supervisor is waiting
            closed = time.monotonic()
            proc.stdin.close()
            t.join(5)
            self.assertEqual(result["why"], "")
            worst = max(worst, result["t"] - closed)
        self.assertLess(worst, 0.15 * SLOWDOWN * 2, f"slowest report {worst:.3f}s after the command ended")

    def test_the_time_limit_still_ends_a_running_command(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(proc.kill)
        t0 = time.monotonic()
        why = cmdwatch.supervise(shellwait.Waking(proc), cmdwatch.LiveOutput(), 0.5, poll=0)
        took = time.monotonic() - t0
        self.assertEqual(why, "timeout")
        self.assertTrue(0.5 <= took < 1.0, took)

    def test_cancel_is_seen_within_one_tick(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(proc.kill)
        flag = threading.Event()
        threading.Timer(0.3, flag.set).start()
        t0 = time.monotonic()
        why = cmdwatch.supervise(shellwait.Waking(proc), cmdwatch.LiveOutput(), 30, canceled=flag.is_set, poll=0)
        self.assertEqual(why, "canceled")
        self.assertLess(time.monotonic() - t0, 0.8)

    def test_the_first_pass_is_immediate_like_before(self):
        proc = mock.Mock()
        proc.poll.return_value = 0
        t0 = time.monotonic()
        self.assertEqual(shellwait.Waking(proc).poll(), 0)
        self.assertLess(time.monotonic() - t0, 0.05)

    def test_a_stand_in_process_without_a_real_wait_still_works(self):
        class Fake:  # what several tests pass to supervise: poll() only
            def __init__(self):
                self.calls = 0

            def poll(self):
                self.calls += 1
                return 0 if self.calls >= 4 else None

        fake = Fake()
        with mock.patch.object(shellwait.time, "sleep") as nap:
            why = cmdwatch.supervise(shellwait.Waking(fake), cmdwatch.LiveOutput(), 30, poll=0)
        self.assertEqual(why, "")
        self.assertEqual(fake.calls, 4)  # the first poll is plain; each later one waits (here: a mocked sleep) before it answers
        self.assertTrue(nap.called)

    def test_event_done_is_zero_only_after_the_event(self):
        done = threading.Event()
        d = shellwait.EventDone(done, nap=0.05)
        self.assertIsNone(d.poll())  # first pass, not set
        t0 = time.monotonic()
        self.assertIsNone(d.poll())  # waits one nap
        self.assertGreaterEqual(time.monotonic() - t0, 0.04)
        long_nap = shellwait.EventDone(done, nap=2.0)
        long_nap.poll()  # the first pass
        threading.Timer(0.1, done.set).start()
        t0 = time.monotonic()
        self.assertEqual(long_nap.poll(), 0)  # ends its 2 s wait the moment the event is set
        self.assertLess(time.monotonic() - t0, 0.6)
        self.assertEqual(d.poll(), 0)


@unittest.skipUnless(WIN, "the shell here is Windows PowerShell")
class FreshProcessTests(unittest.TestCase):
    """Every call is a new process in the workspace; nothing from an earlier call carries. (There is no waiting process.)"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.tb = Toolbox(self.root, trust_env=False, sandbox="off", shell_timeout=20)
        self.addCleanup(self.tb.kill_commands)

    def shell(self, command: str, **kw) -> str:
        return self.tb.shell({"command": command, **kw})

    def test_exit_codes_output_and_stderr(self):
        self.assertTrue(self.shell("'hello'").startswith("exit code 0\nhello"))
        self.assertTrue(self.shell("exit 7").startswith("exit code 7"))
        out = self.shell("[Console]::Error.WriteLine('oops'); 'fine'")
        self.assertTrue(out.startswith("exit code 0"), out)
        self.assertIn("fine", out)
        self.assertIn("oops", out)
        self.assertTrue(self.shell("cmd /c exit 4").startswith("exit code 1"))  # the same rule as before: a failed program ends the call with 1

    def test_the_folder_is_the_workspace_and_a_cd_does_not_carry(self):
        (self.root / "sub").mkdir()
        first = self.shell("(Get-Location).Path")
        self.assertIn(str(self.root), first)
        self.shell("cd sub")
        self.assertIn(str(self.root), self.shell("(Get-Location).Path"))
        self.assertNotIn("sub", self.shell("(Get-Location).Path").split("\n", 1)[1].strip().replace(str(self.root), ""))

    def test_variables_and_environment_do_not_carry(self):
        self.shell("$x = 'kept'; $env:B81_PROBE = 'kept'; $global:y = 1")
        out = self.shell("\"x=[$x] env=[$env:B81_PROBE] y=[$y] last=[$LASTEXITCODE]\"")
        self.assertIn("x=[] env=[] y=[] last=[]", out)

    def test_stdin_is_closed(self):
        out = self.shell("[Console]::In.ReadToEnd().Length; $input | Measure-Object | Select-Object -ExpandProperty Count")
        self.assertEqual(out.replace("\r\n", "\n").strip(), "exit code 0\n0\n0")

    def test_multi_line_commands_run_as_one_block(self):
        out = self.shell("if ($true) {\n 'multi'\n}\n'end'")
        self.assertIn("multi", out)
        self.assertIn("end", out)

    def test_a_timeout_ends_the_whole_tree_and_leaves_no_process(self):
        pid_file = self.root / "pid.txt"
        code = f"import os,time; open(r'{pid_file}','w').write(str(os.getpid())); time.sleep(120)"
        self.tb.shell_timeout = 3
        cmd = f"& '{sys.executable}' -c \"{code}\""
        t0 = time.monotonic()
        out = self.shell(cmd)
        self.assertIn("timed out", out)
        self.assertLess(time.monotonic() - t0, 12)
        pid = int(pid_file.read_text())
        for _ in range(30):
            if not _pid_alive(pid):
                break
            time.sleep(0.2)
        self.assertFalse(_pid_alive(pid), "the program the command started is still running")

    def test_a_quick_command_does_not_wait_for_the_old_tick(self):
        self.shell("1")  # warm the disk cache so only our own waiting is measured
        times = []
        for i in range(5):
            t0 = time.monotonic()
            self.shell(f"'q{i}'")
            times.append(time.monotonic() - t0)
        # PowerShell's own start-up is about 0.17 s; the old tick made every call at least 0.2 s plus the end-of-pass work
        self.assertLess(min(times), (0.2 + 0.1) * SLOWDOWN * 2, times)  # a CI runner starts PowerShell in 0.5 to 1.2 s

    def test_no_job_is_left_active_after_a_normal_call(self):
        self.shell("'x'")
        deadline = time.monotonic() + 1.0  # the job is marked finished a moment after the call returns; under load that can be late
        while time.monotonic() < deadline and sum(j.active() for j in list(self.tb.jobs._jobs)) != 0:
            time.sleep(0.02)
        self.assertEqual(sum(j.active() for j in list(self.tb.jobs._jobs)), 0)


@unittest.skipUnless(WIN, "needs the Windows PowerShell")
class StdinIsNotTheSameTests(unittest.TestCase):
    """Why a waiting, pre-started PowerShell was left out: its command could only arrive on stdin, and that is not the same
    input as `-Command <text>`. A multi-line block that runs today prints nothing through `-Command -`."""

    def test_a_block_sent_on_stdin_does_not_behave_like_the_argument(self):
        ps = os.path.join(os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        text = "if ($true) {\n 'multi'\n}\n'end'"
        arg = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command", text], stdin=subprocess.DEVNULL, capture_output=True, creationflags=flags)
        pipe = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command", "-"], input=(text + "\n").encode(), capture_output=True, creationflags=flags)
        self.assertIn(b"multi", arg.stdout)
        self.assertNotEqual(arg.stdout, pipe.stdout)


@unittest.skipUnless(WIN, "ACL entries are a Windows thing")
class FastAceTests(unittest.TestCase):
    """The in-process access-list check agrees with icacls wherever it says yes, and never says yes when icacls says no."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="b81-ace-")).resolve()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.sid = sandbox._new_sid()
        self.other = sandbox._new_sid()
        self.addCleanup(lambda: sandbox._icacls(str(self.dir), "/remove:g", f"*{self.sid}"))
        (self.dir / "inside.txt").write_text("x")

    def slow(self, path) -> bool:
        rc, out = sandbox._icacls(str(path))
        return rc == 0 and sandbox._names_sid(out, self.sid)

    def test_a_granted_folder_and_the_file_inside_it(self):
        self.assertFalse(sandbox._has_ace_fast(self.dir, self.sid))
        self.assertFalse(self.slow(self.dir))
        sandbox._grant(self.dir, self.sid, "rw")
        for p in (self.dir, self.dir / "inside.txt"):  # the file carries the entry by inheritance
            self.assertTrue(sandbox._has_ace_fast(p, self.sid), p)
            self.assertTrue(self.slow(p), p)
            self.assertTrue(sandbox._has_ace(p, self.sid), p)

    def test_a_sid_that_was_never_granted_is_a_no_in_both(self):
        sandbox._grant(self.dir, self.sid, "ro")
        self.assertFalse(sandbox._has_ace_fast(self.dir, self.other))
        self.assertFalse(sandbox._has_ace(self.dir, self.other))

    def test_a_sid_that_only_starts_the_same_way_is_not_a_match(self):
        sandbox._grant(self.dir, self.sid, "rw")
        self.assertFalse(sandbox._has_ace_fast(self.dir, self.sid + "9"))

    def test_the_entry_taken_away_is_a_no_again(self):
        sandbox._grant(self.dir, self.sid, "rw")
        self.assertTrue(sandbox._has_ace_fast(self.dir, self.sid))
        sandbox._icacls(str(self.dir), "/remove:g", f"*{self.sid}")
        self.assertFalse(sandbox._has_ace_fast(self.dir, self.sid))
        self.assertFalse(sandbox._has_ace(self.dir, self.sid))

    def test_a_list_only_entry_is_found(self):
        self.assertTrue(sandbox._list_ace(self.dir, self.sid, True))
        self.addCleanup(sandbox._list_ace, self.dir, self.sid, False)
        self.assertTrue(sandbox._has_ace_fast(self.dir, self.sid))
        self.assertTrue(self.slow(self.dir))

    def test_a_missing_path_is_a_quiet_no(self):
        self.assertFalse(sandbox._has_ace_fast(self.dir / "nope", self.sid))
        self.assertFalse(sandbox._has_ace(self.dir / "nope", self.sid))

    def test_when_the_fast_check_cannot_read_icacls_decides(self):
        sandbox._grant(self.dir, self.sid, "rw")
        with mock.patch.object(sandbox, "_dacl_sddl", side_effect=sandbox.SandboxError("no")):
            self.assertFalse(sandbox._has_ace_fast(self.dir, self.sid))
            self.assertTrue(sandbox._has_ace(self.dir, self.sid))  # icacls still says yes

    def test_a_fast_no_never_hides_a_real_entry(self):
        sandbox._grant(self.dir, self.sid, "rw")
        with mock.patch.object(sandbox, "_dacl_sddl", return_value="D:(A;;FA;;;BA)"):  # reads fine but names nothing
            self.assertTrue(sandbox._has_ace(self.dir, self.sid))  # the icacls answer wins


@unittest.skipUnless(WIN, "ACL entries are a Windows thing")
class PrepareGrantsCostTests(unittest.TestCase):
    """With every standing entry in place, a sandboxed command's grant check starts no icacls at all (it started about 20)."""

    def test_standing_grants_are_checked_in_process(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        home, ws = base / "home", base / "ws"
        home.mkdir()
        ws.mkdir()
        sid = "S-1-5-5-2222222222-3333333333"
        key = "k" * 16
        grants = {"version": 2, "projects": {key: {"sid": sid, "pids": [], "paths": {
            str(ws): "rw", **{str(p): "list" for p in ws.parents if len(p.parts) > 1}}, "denied": []}}}
        sandbox._save_grants(home, grants)
        calls = []
        with mock.patch.object(sandbox, "_icacls", side_effect=lambda *a: calls.append(a) or (0, "")), \
                mock.patch.object(sandbox, "_dacl_sddl", return_value=f"D:(A;OICI;0x1301bf;;;{sid})"), \
                mock.patch.object(sandbox, "too_broad", return_value=""):
            notes = sandbox.prepare_grants(home, key, sid, rw=[ws], ro=[])
        self.assertEqual(calls, [])
        self.assertEqual(notes, [])


if __name__ == "__main__":
    unittest.main()
