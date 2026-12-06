"""Build 61 security review fixes: H1 (the Mac/Linux script writes as the account and refuses links), H2 (Windows reuses an existing
Match User block only when it is safe), M1 (a Stop during job start ends that job), M2 (shutdown ends jobs), M3 (key file and
folder are protected by SID and a failure stops the setup), and the low items L2 and L4."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from trigami.remote import procs, setup as S
from trigami.remote.manager import RemoteManager
from trigami.remote.ssh import Out
from trigami.remote.store import Host, Pin, RemoteConfigError

from .test_remote_setup import KEY, POWERSHELL

BASH = shutil.which("bash")


class H1PosixTests(unittest.TestCase):
    def script(self):
        return S.build_command("posix", "dev", KEY, create=False, admin=False)[1]

    def test_key_files_are_written_as_the_account_and_links_are_refused(self):
        cmd = self.script()
        self.assertIn("su -s /bin/sh \"$ACCT\" -c '/bin/sh -s'", cmd)
        self.assertIn('sudo -u "$ACCT" /bin/sh -s', cmd)
        self.assertIn('[ ! -L "\\$H/.ssh" ]', cmd)
        self.assertIn('[ ! -L "\\$H/.ssh/authorized_keys" ]', cmd)
        self.assertIn("umask 077", cmd)
        self.assertNotIn("chown", cmd)  # nothing is chowned by root any more
        self.assertNotIn('mkdir -p "$HOME_DIR/.ssh"', cmd)  # no file work on the account's home as root
        self.assertEqual(cmd.count("TRIGAMI_SETUP_END"), 2)

    @unittest.skipUnless(BASH, "no bash")
    def test_script_still_parses(self):
        body = self.script().split("\n", 1)[1].rsplit("\n", 1)[0]
        res = subprocess.run([BASH, "-n"], input=body, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

    @unittest.skipUnless(BASH, "no bash")
    def test_the_install_part_refuses_a_link_and_installs_otherwise(self):
        # run just the as-the-account part locally against a temp home (this computer, no root needed)
        body = self.script()
        start = body.index("H='$HOME_DIR'") if "H='$HOME_DIR'" in body else body.index("H='")
        end = body.index("INSTALL_AS_ACCOUNT_END", start)
        part = body[start:end].replace("$HOME_DIR", "@HOME@").replace("$KEY", KEY).replace("\\$", "$")
        home = Path(tempfile.mkdtemp(prefix="h1-"))
        self.addCleanup(shutil.rmtree, home, True)
        run = lambda: subprocess.run([BASH, "-s"], input=part.replace("@HOME@", home.as_posix()), capture_output=True, text=True)  # noqa: E731
        self.assertEqual(run().returncode, 0)
        self.assertEqual(run().returncode, 0)  # twice: still one line
        self.assertEqual((home / ".ssh" / "authorized_keys").read_text().splitlines(), [KEY])
        shutil.rmtree(home / ".ssh")
        target = home / "elsewhere"
        target.mkdir()
        try:
            os.symlink(target, home / ".ssh", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("cannot make symbolic links here")
        seen = subprocess.run([BASH, "-c", f'[ -L "{(home / ".ssh").as_posix()}" ]'], capture_output=True, text=True)
        if seen.returncode != 0:
            self.skipTest("this bash does not see a native Windows symbolic link as a link")
        res = run()
        self.assertNotEqual(res.returncode, 0, f"stdout={res.stdout!r} stderr={res.stderr!r}")
        self.assertIn("link", res.stderr)
        self.assertEqual(list(target.iterdir()), [])


@unittest.skipUnless(POWERSHELL and sys.platform == "win32", "needs Windows PowerShell")
class H2WindowsReuseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="h2-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "funcs.ps1").write_text(S.PS_FUNCTIONS, encoding="utf-8")
        self.cfg = self.tmp / "sshd_config"

    def update(self, text: str) -> str:
        self.cfg.write_bytes(text.encode())
        f = self.tmp / "run.ps1"
        f.write_text(f". '{self.tmp / 'funcs.ps1'}'\n$ErrorActionPreference='Stop'\n"
                     f"Update-TrigamiSshdConfig -Path '{self.cfg}' -Acct 'quant' -DefaultFile '{self.tmp}\\own_keys'\n", encoding="utf-8")
        res = subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(f)], capture_output=True, text=True, timeout=90)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        return res.stdout.strip()

    def block(self, user: str, path: str) -> str:
        return f"Port 22\r\nMatch User {user}\r\n   AuthorizedKeysFile {path}\r\n"

    def test_a_safe_existing_block_is_reused(self):
        pd = os.environ["ProgramData"].replace("\\", "/")
        out = self.update(self.block("quant", f"{pd}/ssh/quant_authorized_keys"))
        self.assertTrue(out.endswith("quant_authorized_keys"))
        self.assertNotIn("# BEGIN trigami", self.cfg.read_text())

    def test_unsafe_blocks_are_not_reused(self):
        pd = os.environ["ProgramData"].replace("\\", "/")
        for user, path in (("quant,admin", f"{pd}/ssh/quant_authorized_keys"),   # names more than one user
                           ("*", f"{pd}/ssh/quant_authorized_keys"),
                           ("quant", "C:/Users/x/authorized_keys"),               # outside ProgramData\ssh
                           ("quant", ".ssh/authorized_keys"),                     # relative
                           ("quant", f"{pd}/ssh/%h/keys"),                        # a % token
                           ("quant", f"{pd}/ssh/../x/keys")):                     # climbs out
            out = self.update(self.block(user, path))
            self.assertTrue(out.endswith("own_keys"), (user, path, out))
            self.assertIn("# BEGIN trigami:quant", self.cfg.read_text())


class FakeT:
    def __init__(self):
        self.ended, self.on_run = [], None

    def run_script(self, host, line, timeout=60.0):
        if self.on_run:
            self.on_run()
        return Out(0, "started 5\n", "")

    def end_remote(self, host, rid):
        self.ended.append(rid)
        return "ended 5"

    def kill_all(self):
        return 0

    def close(self):
        self.closed = True


class JobCancelTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="m1-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.host = Host(name="box", address="10.0.0.5", account="claude", os="posix", access="rw", confirm="allow",
                         enabled=True, pin=Pin("ssh-ed25519", "AAAA", "SHA256:x"))
        self.t = FakeT()
        self.m = RemoteManager(self.home, transport=self.t)
        self.m._live = lambda h: h
        self.m.store.put("box", {"address": "10.0.0.5", "account": "claude", "auth": "agent", "os": "posix"})
        self.hosts = {"box": self.host}

    def start(self):
        return self.m.job_start(self.hosts, {"host": "box", "command": "robocopy a b"})

    def test_a_stop_during_job_start_ends_that_job(self):
        self.t.on_run = self.m.cancel  # the Stop button lands while the start script runs
        text = self.start()
        self.assertIn("job was ended", text)
        self.assertEqual(self.m.jobs("box"), [])
        self.assertEqual(len(self.t.ended), 2)  # once by the cancel (it saw the job registered) and once by the start itself

    def test_no_new_job_starts_while_a_cancel_runs(self):
        self.m._cancelling = True
        self.assertIn("being stopped", self.start())
        self.assertEqual(self.t.ended, [])
        self.m._cancelling = False
        self.assertIn("started", self.start())

    def test_shutdown_ends_the_jobs(self):
        self.start()
        jid = self.m.jobs("box")[0]["id"]
        self.m.shutdown()
        self.assertIn(jid, self.t.ended)
        self.assertTrue(self.t.closed)


class M3ProtectTests(unittest.TestCase):
    def test_windows_grants_by_sid_and_a_failure_stops_the_setup(self):
        calls = []

        class R:
            def __init__(self, code, out=""):
                self.returncode, self.stdout, self.stderr = code, out, ""

        def fake_run(argv):
            calls.append(argv)
            if argv[0] == "whoami":
                return R(0, '"WORKGROUP\\Max","S-1-12-1-111-222-333-444"\n')
            return R(fake_run.icacls_code)

        fake_run.icacls_code = 0
        old_run, old_plat = S._run, S.sys.platform
        S._run, S.sys.platform = fake_run, "win32"
        try:
            S._protect(Path("C:/x/key"))
            icacls = [c for c in calls if c[0] == "icacls"][0]
            self.assertIn("*S-1-12-1-111-222-333-444:F", icacls)
            self.assertIn("*S-1-5-18:F", icacls)
            self.assertFalse(any("USERNAME" in a or a.endswith("Max:F") for a in icacls))
            S._protect(Path("C:/x/folder"), folder=True)
            self.assertIn("*S-1-12-1-111-222-333-444:(OI)(CI)F", [c for c in calls if c[0] == "icacls"][1])
            fake_run.icacls_code = 5
            with self.assertRaises(RemoteConfigError):
                S._protect(Path("C:/x/key"))
        finally:
            S._run, S.sys.platform = old_run, old_plat

    def test_the_key_folder_is_restricted_before_the_key_is_made(self):
        order = []
        old = (S._protect, S._run, S._keygen_exe)
        home = Path(tempfile.mkdtemp(prefix="m3-"))
        self.addCleanup(shutil.rmtree, home, True)

        def fake_protect(path, folder=False):
            order.append("folder" if folder else "key")

        def fake_run(argv):
            order.append("keygen")
            priv = Path(argv[argv.index("-f") + 1])
            priv.write_text("private")
            priv.with_name(priv.name + ".pub").write_text(KEY.rsplit(" ", 1)[0] + " trigami-quant\n")

            class R:
                returncode = 0
            return R()

        S._protect, S._run, S._keygen_exe = fake_protect, fake_run, lambda: "ssh-keygen"
        try:
            S.ensure_key(home, "quant")
        finally:
            S._protect, S._run, S._keygen_exe = old
        self.assertEqual(order, ["folder", "keygen", "key"])


class LowItemTests(unittest.TestCase):
    def test_posix_job_script_uses_umask_and_only_the_pid_marker_check(self):
        line = procs.job_start(False, procs.new_id(), "echo hi")
        self.assertIn("umask 077", line)
        self.assertNotIn("|| kill -0", procs.job_status(False, procs.new_id()))

    def test_windows_script_finds_sshd_from_the_service_and_guards_the_restore(self):
        cmd = S.build_command("windows", "quant", KEY, create=False, admin=False)[1]
        self.assertIn("Win32_Service", cmd)
        self.assertIn("the backup could not be put back", cmd)

    def test_setting_up_an_existing_machine_leaves_it_off(self):
        from tests.test_remote_ssh import MemorySecrets
        home = Path(tempfile.mkdtemp(prefix="l2-"))
        self.addCleanup(shutil.rmtree, home, True)
        mgr = RemoteManager(home, MemorySecrets())
        body = dict(name="quant", address="quant-server", account="quant", os="windows", preset="look")
        old_ensure = S.ensure_key
        S.ensure_key = lambda h, n: (home / "remote" / "keys" / n, KEY)
        try:
            S.run_setup(mgr, body)
            mgr.store.set_pin("quant", Pin("ssh-ed25519", "AAAA", "SHA256:x"), "windows")
            mgr.store.set_enabled("quant", True)
            host, _info = S.run_setup(mgr, body)
        finally:
            S.ensure_key = old_ensure
        self.assertFalse(host.enabled)
        self.assertFalse(mgr.store.get("quant").enabled)


if __name__ == "__main__":
    unittest.main()
