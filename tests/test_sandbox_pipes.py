"""Build 127: a program in the Windows sandbox can use pipes, so it can capture another program's output. The default access list
of the confined token, which new pipes get, names a SID made for that one run. The same list covers processes, so a SID that two
runs shared would let one write into the other: a command run without a click into an approved one, a command without network into
one that has it (ARCHITECTURE 1.23).

The real runs need a Windows desktop session and are opt-in, like the other sandbox tests."""

import ctypes
import os
import shutil
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from trigami import sandbox
from trigami.config import Settings
from trigami.executor import Executor
from trigami.job import team
from trigami.policy import Policy
from trigami.tools import Toolbox, _sandbox_key

from .test_sandbox import WIN, Base, _private_localappdata

REAL = WIN and os.environ.get("TRIGAMI_REAL_SANDBOX_TEST") == "1"
PROJECT, RUN = "S-1-5-5-1234-5678", "S-1-5-5-8765-4321"
INTO = ("VM_WRITE", "CREATE_THREAD", "DUP_HANDLE", "ALL")  # rights that let one process put something into another
REACH = (
    "import ctypes\n"
    "k = ctypes.WinDLL('kernel32', use_last_error=True)\n"
    "k.OpenProcess.restype = ctypes.c_void_p\n"
    "pid = int(open('victim.pid').read())\n"
    "for name, right in (('VM_WRITE', 0x20), ('CREATE_THREAD', 0x2), ('DUP_HANDLE', 0x40), ('ALL', 0x1FFFFF)):\n"
    "    ctypes.set_last_error(0)\n"
    "    print(name, 'OPEN' if k.OpenProcess(right, False, pid) else 'DENIED', ctypes.get_last_error())\n")


def default_list(token) -> list[str]:
    """The entries of a token's default access list, as SDDL."""
    from ctypes import wintypes as w
    a = sandbox._win_api()
    need = w.DWORD(0)
    a.advapi.GetTokenInformation(token, 6, None, 0, ctypes.byref(need))  # TokenDefaultDacl
    buf = ctypes.create_string_buffer(need.value)
    assert a.advapi.GetTokenInformation(token, 6, buf, need, ctypes.byref(need))
    acl = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi.SetSecurityDescriptorDacl.argtypes = [ctypes.c_void_p, w.BOOL, ctypes.c_void_p, w.BOOL]
    sd = ctypes.create_string_buffer(64)
    assert advapi.InitializeSecurityDescriptor(sd, 1) and advapi.SetSecurityDescriptorDacl(sd, True, acl, False)
    out = ctypes.c_void_p()
    assert a.advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(sd, 1, 4, ctypes.byref(out), None)
    text = ctypes.wstring_at(out.value)
    a.k32.LocalFree(out)
    return ["(" + part.rstrip(")") + ")" for part in text.split("(")[1:]]


@unittest.skipUnless(WIN, "a Windows token")
class DefaultListTests(unittest.TestCase):
    """Runs nothing: only builds the token and reads it back."""

    def entries(self, sids, **kw):
        a = sandbox._win_api()
        token, owned = sandbox._restricted_token(sids, **kw)
        try:
            return default_list(token)
        finally:
            a.k32.CloseHandle(token)
            for p in owned:
                a.k32.LocalFree(p)

    def test_one_entry_for_the_run_and_for_no_other_sid(self):
        for block in (False, True):
            sids = sandbox.restricting_sids(PROJECT, block_network=block) + [RUN]
            before, after = self.entries(sids), self.entries(sids, own=RUN)
            self.assertEqual(after, before + [f"(A;;GA;;;{RUN})"])
            self.assertNotIn(PROJECT, "".join(after))

    def test_this_processs_own_list_is_left_alone(self):
        from ctypes import wintypes as w
        a = sandbox._win_api()

        def mine():
            tok = w.HANDLE()
            assert a.advapi.OpenProcessToken(a.k32.GetCurrentProcess(), 0x8, ctypes.byref(tok))
            try:
                return default_list(tok)
            finally:
                a.k32.CloseHandle(tok)

        before = mine()
        self.entries(sandbox.restricting_sids(PROJECT) + [RUN], own=RUN)
        self.assertEqual(mine(), before)


@unittest.skipUnless(REAL, "real Windows sandbox test: set TRIGAMI_REAL_SANDBOX_TEST=1 on a Windows desktop session")
class RealPipeTests(Base):
    PY = getattr(sys, "_base_executable", sys.executable)  # not a virtual environment's: it is opened to the sandbox below

    def setUp(self):
        super().setUp()
        _private_localappdata(self)
        self.top = Path(os.environ["USERPROFILE"]) / ".trigami-sbx-test3"
        shutil.rmtree(self.top, ignore_errors=True)
        self.top.mkdir()
        (self.top / "fake_key").write_text("TOP-SECRET-123", encoding="utf-8")
        self.addCleanup(self._cleanup)
        self.proj = self.project("proj")

    def _cleanup(self):
        sandbox.release_all()
        sandbox.revoke(self.home)
        shutil.rmtree(self.top, ignore_errors=True)

    def project(self, name) -> Path:
        (self.top / name).mkdir()
        return self.top / name

    def tool(self, root=None, network=False, guarded=False):
        root = root or self.proj
        pol = Policy(root, settings=Settings(sandbox="on"))
        tb = Toolbox(root, guard=pol.guard, sandbox="on", sandbox_network=network, sandbox_home=self.home, shell_timeout=90)
        tb.shell_guarded = guarded
        # as a session does for a registered tool: opened for reading, and "python" on the shell's PATH
        tb.tool_folders = lambda: [Path(sys.base_prefix)]
        tb.path_folders = lambda: [Path(self.PY).parent]
        return tb

    def py(self, code, root=None, name="probe_code.py", **kw):
        ((root or self.proj) / name).write_text(code, encoding="utf-8")
        return self.tool(root, **kw).shell({"command": f"& '{self.PY}' {name}"})

    def test_a_confined_python_captures_and_pipes_output(self):
        code = (
            "import subprocess, sys\n"
            "py = sys.executable\n"
            "print('CAPTURE', subprocess.run([py, '-c', 'print(11*3)'], capture_output=True, text=True).stdout.strip())\n"
            "print('CHECK', subprocess.check_output([py, '-c', 'print(11*4)'], text=True).strip())\n"
            "a = subprocess.Popen([py, '-c', 'print(\"through\")'], stdout=subprocess.PIPE)\n"
            "b = subprocess.Popen([py, '-c', 'import sys; print(sys.stdin.read().upper())'], stdin=a.stdout, stdout=subprocess.PIPE, text=True)\n"
            "print('TWO', b.communicate()[0].strip())\n")
        for network in (False, True):
            out = self.py(code, network=network)
            for want in ("CAPTURE 33", "CHECK 44", "TWO THROUGH"):
                self.assertIn(want, out)

    def test_a_child_whose_output_is_captured_is_confined_the_same_way(self):
        outside = self.top / "outside.txt"
        child = (
            "import ctypes\n"
            "def tell(name, f):\n"
            "    try:\n"
            "        f()\n"
            "        print(name, 'OPEN')\n"
            "    except Exception:\n"
            "        print(name, 'DENIED')\n"
            f"tell('WRITE', lambda: open(r'{outside}', 'w').write('x'))\n"
            f"tell('READ', lambda: open(r'{self.top / 'fake_key'}').read())\n"
            "k = ctypes.WinDLL('kernel32')\n"
            "k.OpenProcess.restype = ctypes.c_void_p\n"
            f"print('VMREAD', bool(k.OpenProcess(0x10, False, {os.getpid()})))\n"
            f"print('TERMINATE', bool(k.OpenProcess(0x1, False, {os.getpid()})))\n")
        (self.proj / "child.py").write_text(child, encoding="utf-8")
        out = self.py("import subprocess, sys\n"
                      "print(subprocess.run([sys.executable, 'child.py'], capture_output=True, text=True).stdout)\n")
        for want in ("WRITE DENIED", "READ DENIED", "VMREAD False", "TERMINATE False"):
            self.assertIn(want, out)
        self.assertFalse(outside.exists())

    def test_every_run_has_a_new_sid_that_is_on_no_file(self):
        self.py("print(1)")  # the project's own SID is made on the first run
        project = sandbox.project_sid(self.home, _sandbox_key(self.proj))
        made: list = []
        new_sid = sandbox._new_sid

        def spy():
            made.append(new_sid())
            return made[-1]

        with mock.patch.object(sandbox, "_new_sid", spy):
            self.py("print(2)")
            self.py("print(3)")
        self.assertEqual(len(made), 2)
        self.assertEqual(len({project, *made}), 3)
        written = "".join(p.read_text(encoding="utf-8", errors="replace") for p in self.home.rglob("*") if p.is_file())
        self.assertIn(project, written, "the grants record is among the files read")
        acls = subprocess.run(["icacls", str(self.proj)], capture_output=True, text=True).stdout
        for sid in made:
            self.assertNotIn(sid, written)
            self.assertFalse(sandbox._names_sid(acls, sid))

    def reach(self, reacher_root=None, victim_network=False, **kw) -> str:
        """What a confined run may open on a live confined run of the project "proj"."""
        pid, stop = self.proj / "victim.pid", self.proj / "stop"
        victim = ("import os, time\n"
                  "open('victim.pid', 'w').write(str(os.getpid()))\n"
                  "end = time.monotonic() + 60\n"
                  "while not os.path.exists('stop') and time.monotonic() < end:\n"
                  "    time.sleep(0.1)\n")
        said: list = []
        thread = threading.Thread(target=lambda: said.append(self.py(victim, name="victim.py", network=victim_network)), daemon=True)
        thread.start()
        try:
            end = time.monotonic() + 60
            while not (pid.exists() and pid.read_text()) and thread.is_alive() and time.monotonic() < end:
                time.sleep(0.1)
            self.assertTrue(pid.exists(), said)
            if reacher_root is not None:
                (reacher_root / "victim.pid").write_text(pid.read_text())
            out = self.py(REACH, reacher_root, name="reach.py", **kw)
            self.assertTrue(thread.is_alive(), "the run that was reached for was still going")
            return out
        finally:
            stop.write_text("x", encoding="utf-8")
            thread.join(90)

    def assert_cannot_write_into(self, out: str):
        for name in INTO:
            self.assertIn(f"{name} DENIED 5", out)

    def test_a_run_without_a_click_cannot_write_into_an_approved_one(self):
        self.assert_cannot_write_into(self.reach(guarded=True))

    def test_a_run_without_network_cannot_write_into_one_with_it(self):
        self.assert_cannot_write_into(self.reach(victim_network=True))

    def test_another_projects_run_cannot_write_into_this_ones(self):
        self.assert_cannot_write_into(self.reach(self.project("other")))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_known_gap_node_cannot_capture_another_programs_output(self):
        """Documents an open gap (ARCHITECTURE 1.23): Node makes a child's pipes as named pipes, which get Windows' own access
        list and not the token's. If this starts failing the gap got smaller: update 1.23, the Safety help and CHECK_TASK."""
        (self.proj / "a.test.js").write_text(
            "const test = require('node:test'), assert = require('node:assert');\n"
            "test('child output', () => { assert.strictEqual(require('node:child_process')"
            ".execFileSync(process.execPath, ['-e', 'console.log(5)']).toString().trim(), '5'); });\n", encoding="utf-8")
        self.assertIn("EPERM", self.tool().shell({"command": "node --test"}))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_node_runs_a_test_file_that_starts_no_program(self):
        (self.proj / "b.test.js").write_text(
            "require('node:test')('adds', () => require('node:assert').strictEqual(2 + 2, 4));\n", encoding="utf-8")
        out = self.tool().shell({"command": "node b.test.js"})
        self.assertTrue(out.startswith("exit code 0"), out)
        self.assertRegex(out, r"pass 1\b")

    def check(self, language, test, command):
        """One checker's test, run and judged the way a team check does it."""
        policy = Policy(self.proj, settings=Settings(sandbox="on"))
        # yes to the command, no to the offer to run it again outside the sandbox
        executor = Executor(policy, self.tool(), lambda name, args, reason: "without the sandbox" not in reason)
        result, output, _notes = team.judge_with(executor.run, self.proj, language, test, [command], confined=team.confined(executor))
        self.assertEqual(result, "asserted", output)

    def test_a_check_test_that_captures_output_counts_as_an_assertion(self):
        (self.proj / "app.py").write_text("print('total 1')\n", encoding="utf-8")
        self.check("python",
                   "import subprocess, sys\n"
                   "out = subprocess.run([sys.executable, '../../app.py'], capture_output=True, text=True).stdout\n"
                   "assert out.strip() == 'total 2', out\n", "python -m unittest")

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_a_javascript_check_that_imports_the_module_counts_as_an_assertion(self):
        (self.proj / "app.js").write_text("module.exports = { total: () => 1 };\n", encoding="utf-8")
        self.check("javascript",
                   "import assert from 'node:assert';\n"
                   "import { createRequire } from 'node:module';\n"
                   "const { total } = createRequire(import.meta.url)('../../app.js');\n"
                   "assert.strictEqual(total(), 2);\n", "node --test")


if __name__ == "__main__":
    unittest.main()
