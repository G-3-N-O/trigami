"""Build 127: Python's private temporary folders in the Windows sandbox (trigami/pyhook.py). Since 3.12.4 a folder made with
mode 0o700 has an access list without the sandbox's SID: nothing could be written into it, `mkstemp` there retried without end,
and it could not be removed.

The first tests run a real Python with the hook on its path and no sandbox. The real runs need a Windows desktop session and
are opt-in, like the other sandbox tests. Run them one at a time: they share the Python folder's access list."""

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import pyhook, sandbox
from trigami.config import Settings
from trigami.guard import HardDeny
from trigami.ui.store import protected_problem
from trigami.policy import Policy
from trigami.tools import Toolbox

from .test_sandbox import WIN, Base

REAL = WIN and os.environ.get("TRIGAMI_REAL_SANDBOX_TEST") == "1"
PY = getattr(sys, "_base_executable", sys.executable)  # not a virtual environment's


class HookTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.dir)}):
            self.hook = pyhook.folder()

    def run_py(self, code, *behind, hook=True):
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(p) for p in ([self.hook] if hook else []) + list(behind)]))
        return subprocess.run([PY, "-c", code], env=env, cwd=str(self.dir), capture_output=True, text=True, timeout=120)

    def next_hook(self, text) -> Path:
        folder = self.dir / "project"
        folder.mkdir(exist_ok=True)
        (folder / "sitecustomize.py").write_text(text, encoding="utf-8")
        return folder

    def again(self):
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.dir)}):
            return pyhook.folder()

    def test_the_folder_is_its_own_directly_under_local_appdata(self):
        self.assertEqual(self.hook, self.dir / pyhook.FOLDER_NAME)

    def test_with_anything_else_in_it_the_command_runs_without_the_hook(self):
        for name, made in (("encodings", lambda p: p.mkdir()), ("os.py", lambda p: p.write_text("", encoding="utf-8")),
                           ("x.pth", lambda p: p.write_text("", encoding="utf-8"))):
            with self.subTest(name):
                extra = self.hook / name
                made(extra)
                self.assertIsNone(self.again())
                extra.rmdir() if extra.is_dir() else extra.unlink()
                self.assertEqual(self.again(), self.hook)
        cache = self.hook / "__pycache__"
        cache.mkdir()
        (cache / "sitecustomize.cpython-312.pyc").write_bytes(b"")
        self.assertEqual(self.again(), self.hook)
        (cache / "encodings.cpython-312.pyc").write_bytes(b"")
        self.assertIsNone(self.again())

    def test_no_temporary_file_stays_behind(self):
        (self.hook / "sitecustomize.py").write_text("changed\n", encoding="utf-8")
        with mock.patch.object(pyhook.os, "replace", side_effect=OSError("in use")):
            self.assertIsNone(self.again())
        self.assertEqual([p.name for p in self.hook.iterdir()], ["sitecustomize.py"])
        left = self.hook / ".123.456.tmp"  # a process was killed between the write and the replace
        left.write_bytes(b"x")
        self.assertEqual(self.again(), self.hook)
        self.assertTrue(left.exists(), "a young one may be another process writing right now")
        os.utime(left, (1, 1))
        self.assertEqual(self.again(), self.hook)
        self.assertFalse(left.exists())

    @unittest.skipUnless(WIN, "the Windows sandbox")
    def test_it_is_never_a_project_or_written_by_a_tool_or_a_sandboxed_command(self):
        home = self.dir / "settings"
        home.mkdir()
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.dir)}):
            self.assertIn("own code", HardDeny.build(home).check(self.hook / "encodings" / "x.py", write=True))
            self.assertTrue(protected_problem(self.hook, home))
            self.assertEqual(HardDeny.build(home).check(self.hook / "sitecustomize.py"), "", "reading it is fine")
            with mock.patch.object(sandbox, "_grant") as grant, mock.patch.object(sandbox, "_list_ace", return_value=True):
                notes = sandbox.prepare_grants(home, "k" * 16, "S-1-5-21-1-2-3-4", rw=[self.hook], ro=[])
        self.assertEqual((grant.call_count, len(notes)), (0, 1), notes)

    @unittest.skipUnless(WIN, "the Windows sandbox")
    def test_no_folder_that_holds_it_is_opened_for_writing(self):
        home = self.dir / "settings"
        cache = self.dir / "Packages" / "some.app" / "LocalCache" / "Local"  # where a packaged app's files really go
        for folder in (home, cache / pyhook.FOLDER_NAME):
            folder.mkdir(parents=True)
        with mock.patch.object(pyhook, "folders", lambda: [self.hook, cache / pyhook.FOLDER_NAME]), \
                mock.patch.object(sandbox, "_grant") as grant, mock.patch.object(sandbox, "_list_ace", return_value=True):
            notes = sandbox.prepare_grants(home, "k" * 16, "S-1-5-21-1-2-3-4", rw=[cache, cache.parent], ro=[])
        self.assertEqual((grant.call_count, len(notes)), (0, 2), notes)

    def test_the_file_is_written_and_put_right_again(self):
        target = self.hook / "sitecustomize.py"
        self.assertEqual(target.read_text(encoding="utf-8"), pyhook.SOURCE)
        target.write_text("changed\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.dir)}):
            self.assertEqual(pyhook.folder(), self.hook)
        self.assertEqual(target.read_text(encoding="utf-8"), pyhook.SOURCE)
        self.assertEqual([p.name for p in self.hook.iterdir()], ["sitecustomize.py"])

    @unittest.skipUnless(WIN, "Windows access lists")
    def test_a_private_folder_inherits_like_a_plain_one(self):
        code = ("import os, pathlib, subprocess, tempfile\n"
                "made = [tempfile.mkdtemp(dir='.'), 'private', 'by_pathlib']\n"
                "os.mkdir('private', 0o700); pathlib.Path('by_pathlib').mkdir(mode=0o700); os.mkdir('plain')\n"
                "def rights(n): return subprocess.run(['icacls', n], capture_output=True, text=True).stdout.replace(n, '').split()[:-9]\n"
                "print([rights(n) == rights('plain') for n in made])\n"
                "for n in made + ['plain']: os.rmdir(n)\n")
        self.assertEqual(self.run_py(code).stdout.strip(), "[True, True, True]")
        if sys.version_info >= (3, 12, 4):
            self.assertEqual(self.run_py(code, hook=False).stdout.strip(), "[False, False, False]", "the fault the hook is for")

    def test_mkdir_kept_on_a_class_still_works(self):
        out = self.run_py("import os\nclass A:\n    mkdir = os.mkdir\nA().mkdir('bound', 0o700)\nprint(os.path.isdir('bound'))")
        self.assertEqual((out.stdout.strip(), out.stderr), ("True", ""))

    @unittest.skipUnless(WIN, "Windows retries without end")
    def test_a_refused_temporary_folder_ends_at_once(self):
        code = ("import os\n"
                "tries = []\n"
                "def refused(path, *a, **kw):\n"
                "    tries.append(path)\n"
                "    raise PermissionError(13, 'refused', path)\n"
                "os.mkdir = refused\n"
                "import tempfile\n"
                "try:\n"
                "    tempfile.mkdtemp(dir='.')\n"
                "except OSError as exc:\n"
                "    print(type(exc).__name__, len(tries))\n")
        done = self.run_py(code)
        self.assertEqual(done.stdout.split(), ["FileExistsError", "100"], done.stderr)

    def test_alone_it_says_nothing_and_leaves_no_trace_on_the_path(self):
        out = self.run_py(f"import os, sys\nprint(any(os.path.normcase(p) == os.path.normcase({str(self.hook)!r}) for p in sys.path))")
        self.assertEqual((out.returncode, out.stdout.strip(), out.stderr), (0, "False", ""))

    def test_the_next_sitecustomize_still_runs(self):
        folder = self.next_hook("import os\nprint('NEXT', os.mkdir.__class__.__name__)\n")
        out = self.run_py("import sitecustomize\nprint(sitecustomize.__file__)", folder)
        self.assertEqual(out.stdout.split()[:2], ["NEXT", "_Mkdir"], out.stderr)
        self.assertIn(str(folder), out.stdout)
        self.assertEqual(out.stderr, "")

    def test_a_broken_next_sitecustomize_says_what_it_would_say_anyway(self):
        for text, want in (("raise RuntimeError('boom')\n", "boom"), ("import no_such_module\n", "no_such_module")):
            folder = self.next_hook(text)
            shutil.rmtree(folder / "__pycache__", ignore_errors=True)
            out = self.run_py("print('ran')", folder)
            self.assertEqual(out.stdout.strip(), "ran")
            self.assertIn(want, out.stderr)

    def test_it_goes_in_front_of_the_path_the_command_already_has(self):
        with mock.patch.object(pyhook, "folder", lambda: self.hook), mock.patch.object(sandbox, "prepare_grants", lambda *a, **k: []):
            env = {"PythonPath": "theirs"}
            sandbox._add_python_hook(env, self.dir, "k", "S")
            self.assertEqual(env, {"PythonPath": f"{self.hook}{os.pathsep}theirs"})
            env = {}
            sandbox._add_python_hook(env, self.dir, "k", "S")
            self.assertEqual(env, {"PYTHONPATH": str(self.hook)})

    def test_without_the_folder_the_command_is_as_before(self):
        def refuse(*_a, **_k):
            raise sandbox.SandboxError("no")

        for folder, grants in ((lambda: None, lambda *a, **k: []), (lambda: self.hook, refuse),
                               (lambda: self.hook, lambda *a, **k: ["not opened"])):
            with mock.patch.object(pyhook, "folder", folder), mock.patch.object(sandbox, "prepare_grants", grants):
                env = {"PYTHONPATH": "theirs"}
                sandbox._add_python_hook(env, self.dir, "k", "S")
                self.assertEqual(env, {"PYTHONPATH": "theirs"})


USE = r'''
import os, shutil, sys, tempfile
tempfile.TMP_MAX = 5  # without the hook mkstemp retries without end
for where in (None, "."):
    with tempfile.TemporaryDirectory(dir=where) as d:
        open(os.path.join(d, "a"), "w").write("x")
        fd, name = tempfile.mkstemp(dir=d)
        os.close(fd)
    print("USED", where, "removed", not os.path.exists(d))
'''


@unittest.skipUnless(REAL, "real Windows sandbox test: set TRIGAMI_REAL_SANDBOX_TEST=1 on a Windows desktop session")
class RealHookTests(Base):
    def setUp(self):
        super().setUp()
        self.top = Path(os.environ["USERPROFILE"]) / f".trigami-sbx-test5-{os.getpid()}"  # tests run side by side
        shutil.rmtree(self.top, ignore_errors=True)
        self.proj = self.top / "proj"
        self.proj.mkdir(parents=True)
        # An ordinary folder, as the person's own is: `tempfile.mkdtemp` would give the owner-only list the hook is about,
        # which every folder below it inherits.
        (self.top / "local").mkdir()
        patch = mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.top / "local")})
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self._cleanup)
        self.folders = [Path(sys.base_prefix)]

    def _cleanup(self):
        sandbox.release_all()
        sandbox.revoke(self.home)
        shutil.rmtree(self.top, ignore_errors=True)

    def sh(self, command):
        tb = Toolbox(self.proj, guard=Policy(self.proj, settings=Settings(sandbox="on")).guard, sandbox="on", sandbox_home=self.home,
                     shell_timeout=90)
        tb.tool_folders = lambda: self.folders
        tb.path_folders = lambda: [Path(PY).parent]
        return tb.shell({"command": command})

    def py(self, code, *, exe=PY, before=""):
        (self.proj / "probe_code.py").write_text(code, encoding="utf-8")
        return self.sh(f"{before}& '{exe}' probe_code.py")

    def assert_both_used(self, out):
        for want in ("USED None removed True", "USED . removed True"):
            self.assertIn(want, out)

    def test_temporary_folders_work_and_go_away(self):
        self.assert_both_used(self.py(USE))
        self.assertEqual([p.name for p in self.proj.iterdir() if p.is_dir()], [])

    def test_a_projects_own_sitecustomize_and_path_stay(self):
        (self.proj / "sitecustomize.py").write_text("print('PROJECT-HOOK')\n", encoding="utf-8")
        (self.proj / "lib").mkdir()
        (self.proj / "lib" / "helper.py").write_text("WORD = 'FROM-LIB'\n", encoding="utf-8")
        out = self.py("import helper\nprint(helper.WORD)\n" + USE, before='$env:PYTHONPATH = "$env:PYTHONPATH;lib"; ')
        self.assertIn("PROJECT-HOOK", out)
        self.assertIn("FROM-LIB", out)
        self.assert_both_used(out)

    def test_a_virtual_environment(self):
        subprocess.run([PY, "-m", "venv", "--without-pip", str(self.proj / "env")], check=True, timeout=120)
        self.assert_both_used(self.py(USE, exe=str(self.proj / "env" / "Scripts" / "python.exe")))

    @unittest.skipUnless(importlib.util.find_spec("pytest"), "pytest is not installed for this interpreter")
    def test_pytests_tmp_path(self):
        import pytest
        site = Path(pytest.__file__).resolve().parents[1]
        self.folders.append(site)
        (self.proj / "test_it.py").write_text("def test_tmp(tmp_path):\n    (tmp_path / 'a').write_text('x')\n", encoding="utf-8")
        out = self.py(f"import sys\nsys.path.append({str(site)!r})\nimport pytest\n"
                      "raise SystemExit(pytest.main(['-q', '-p', 'no:cacheprovider', 'test_it.py']))\n")
        self.assertIn("1 passed", out)

    def test_nothing_else_got_wider(self):
        self.py("print(1)")
        hook = pyhook.folder()
        self.assertTrue((hook / "sitecustomize.py").is_file())
        outside = self.top / "outside.txt"
        out = self.py(
            "import os\n"
            f"hook, outside = {str(hook)!r}, {str(outside)!r}\n"
            "target = os.path.join(hook, 'sitecustomize.py')\n"
            "def tell(name, f):\n"
            "    try:\n        f()\n        print(name, 'OPEN')\n    except OSError:\n        print(name, 'DENIED')\n"
            "tell('OUTSIDE', lambda: open(outside, 'w'))\n"
            "tell('CHANGE', lambda: open(target, 'a'))\n"
            "tell('RENAME', lambda: os.rename(target, target + '.old'))\n"
            "tell('REMOVE', lambda: os.remove(target))\n"
            "tell('PLANT', lambda: open(os.path.join(hook, 'os.py'), 'w'))\n")
        for name in ("OUTSIDE", "CHANGE", "RENAME", "REMOVE", "PLANT"):
            self.assertIn(f"{name} DENIED", out)
        self.assertEqual((hook / "sitecustomize.py").read_text(encoding="utf-8"), pyhook.SOURCE)
        self.assertFalse(outside.exists())


if __name__ == "__main__":
    unittest.main()
