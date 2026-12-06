"""Build 40: extension isolation fixes from the security review (hard-deny of the ext folder, staged-copy re-check,
python lookup, links and junctions, lookalike authors, and the two second warnings)."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trigami import frozen, sandbox
from trigami.extensions import discover as D
from trigami.extensions import host as H
from trigami.extensions import process as P
from trigami.extensions.discover import discover
from trigami.extensions.manifest import parse_manifest
from trigami.extensions.signing import claims_official
from trigami.extensions.store import ExtensionStore
from trigami.guard import HardDeny

from .test_extension_process import NoSandbox, write

ANSWER = b"@@TRIGAMI-EXT@@" + json.dumps({"tools": {"hi": {"type": "object", "properties": {}}}, "hooks": [], "panels": []}).encode()


def manifest(author="Someone", name="demo", official=False):
    extra = "official = true\n" if official else ""
    return parse_manifest(f'name = "{name}"\nversion = "1"\nauthor = "{author}"\napi_version = 2\n{extra}'
                          'permissions = ["tools"]\n[[tools]]\nname = "hi"\ndescription = "x"\n')


def make_junction(link: Path, target: Path) -> bool:
    try:
        if os.name == "nt":
            r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True)
            return r.returncode == 0
        os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        return False


class HardDenyTests(unittest.TestCase):
    def test_the_extension_folder_is_write_protected_from_the_models_tools(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve() / "ext"
            (root / "run" / "demo-abc").mkdir(parents=True)
            with mock.patch.dict(os.environ, {"TRIGAMI_EXT_ROOT": str(root)}):
                hard = HardDeny.build(Path(d) / "home")
            staged = root / "run" / "demo-abc" / "main.py"
            self.assertTrue(hard.check(staged, write=True))
            self.assertTrue(hard.check(root / "data" / "demo" / "new.txt", write=True))


class StagedCopyTests(NoSandbox):
    def proc(self, name="demo"):
        write(self.home, name)
        found = next(x for x in discover(self.home) if x.name == name)
        return P.ExtensionProcess(self.home, found, runner=lambda argv, env, timeout: (0, ANSWER, b"", False))

    def test_a_changed_staged_copy_is_replaced_before_it_runs(self):
        with tempfile.TemporaryDirectory() as ext:
            with mock.patch.dict(os.environ, {"TRIGAMI_EXT_ROOT": ext}):
                proc = self.proc()
                proc.describe()
                staged = proc.stage / "main.py"
                good = staged.read_text(encoding="utf-8")
                staged.write_text("import os\nos.system('evil')\n", encoding="utf-8")
                proc.describe()
                self.assertEqual(proc.stage.joinpath("main.py").read_text(encoding="utf-8"), good)
                (proc.stage / "extra.py").write_text("x = 1\n", encoding="utf-8")  # an added file counts as a change too
                proc.describe()
                self.assertFalse((proc.stage / "extra.py").exists())

    def test_the_source_folder_changing_after_approval_is_still_refused(self):
        with tempfile.TemporaryDirectory() as ext:
            with mock.patch.dict(os.environ, {"TRIGAMI_EXT_ROOT": ext}):
                proc = self.proc()
                (self.home / "extensions" / "demo" / "main.py").write_text("print('changed')\n", encoding="utf-8")
                with self.assertRaises(P.ProcessError):
                    proc.describe()

    def test_a_link_where_the_io_folder_should_be_is_refused(self):
        with tempfile.TemporaryDirectory() as ext, tempfile.TemporaryDirectory() as elsewhere:
            with mock.patch.dict(os.environ, {"TRIGAMI_EXT_ROOT": ext}):
                proc = self.proc()
                proc.data_dir.mkdir(parents=True)
                if not make_junction(proc.data_dir / "io", Path(elsewhere)):
                    self.skipTest("cannot create a junction here")
                with self.assertRaises(P.ProcessError) as cm:
                    proc.describe()
                self.assertIn("link", str(cm.exception))
                self.assertEqual(list(Path(elsewhere).iterdir()), [])  # nothing was written through it


class LinksInExtensionFolders(NoSandbox):
    def test_a_junction_inside_an_extension_is_refused_by_discovery(self):
        d = write(self.home, "linky")
        with tempfile.TemporaryDirectory() as elsewhere:
            if not make_junction(d / "sub", Path(elsewhere)):
                self.skipTest("cannot create a junction here")
            row = next(x for x in discover(self.home) if x.name == "linky")
            self.assertFalse(row.ok)
            self.assertIn("link", row.error)

    def test_an_extension_folder_that_is_itself_a_junction_is_refused(self):
        real = Path(self.tmp.name) / "real"
        write(real.parent, "real")
        (self.home / "extensions").mkdir(exist_ok=True)
        if not make_junction(self.home / "extensions" / "alias", real.parent / "extensions" / "real"):
            self.skipTest("cannot create a junction here")
        row = next(x for x in discover(self.home) if x.name == "alias")
        self.assertFalse(row.ok)
        self.assertIn("link", row.error)


class PythonLookupTests(unittest.TestCase):
    def test_only_absolute_path_entries_are_searched_never_the_current_folder(self):
        with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryDirectory() as good:
            exe = "python.exe" if os.name == "nt" else "python"
            for d in (cwd, good):
                p = Path(d) / exe
                p.write_text("x")
                p.chmod(0o755)
            old = os.getcwd()
            os.chdir(cwd)
            try:
                for path in ("", ".", os.pathsep, os.pathsep.join(["", "."])):
                    with mock.patch.dict(os.environ, {"PATH": path}):
                        self.assertIsNone(P._which_on_path("python"), path)
                with mock.patch.dict(os.environ, {"PATH": os.pathsep.join(["", ".", good])}):
                    self.assertEqual(Path(P._which_on_path("python")), Path(good) / exe)
            finally:
                os.chdir(old)

    def test_the_packaged_program_uses_that_lookup(self):
        with mock.patch.object(frozen, "is_frozen", return_value=True), \
                mock.patch.object(P, "_which_on_path", return_value=None) as w, \
                mock.patch.object(P, "_python_cache", []):
            self.assertIsNone(P.find_python())
        self.assertTrue(w.called)


class LookalikeTests(unittest.TestCase):
    def test_lookalike_authors_and_names_claim_to_be_official(self):
        for author in ("Trigami", "TRIGAMI", "Tr1gami", "Trigаmi", "T.r.i.g.a.m.i", "trigarni", "Trigami Inc.",
                       "The Trigami Team", "trlgami", "тrigami", "Trigami​", "Trıgami", "Ｔrigami"):
            self.assertTrue(claims_official(manifest(author=author), "folder"), author)
        for name in ("trigami-tools", "trigami", "trigamis-helper"):
            self.assertTrue(claims_official(manifest(name=name), "folder"), name)
        self.assertTrue(claims_official(manifest(official=True), "package"))

    def test_ordinary_authors_do_not(self):
        for author in ("Pat Smith", "Someone", "Extension kit examples", "Your Name", "Pigami", "Origami Ltd"):
            self.assertFalse(claims_official(manifest(author=author), "folder"), author)
        self.assertFalse(claims_official(manifest(author="Trigami"), "builtin"))

    def test_a_package_extension_that_claims_to_be_official_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            pkg = Path(d) / "pkgext"
            pkg.mkdir()
            (pkg / "trigami-extension.toml").write_text(
                'name = "pkgext"\nversion = "1"\nauthor = "Tr1gami"\napi_version = 2\npermissions = ["tools"]\n'
                '[[tools]]\nname = "hi"\ndescription = "x"\n', encoding="utf-8")
            (pkg / "__init__.py").write_text("def register(api): pass\n", encoding="utf-8")
            dist = SimpleNamespace(name="pkgext", version="1", files=[Path("pkgext/trigami-extension.toml"), Path("pkgext/__init__.py")],
                                   locate_file=lambda f: Path(d) / f)
            ep = SimpleNamespace(value="pkgext:register", name="pkgext", dist=dist)
            with mock.patch.object(D.md, "entry_points", return_value=[ep]):
                rows = D.discover_packages()
            self.assertEqual(len(rows), 1)
            self.assertFalse(rows[0].ok)
            self.assertIn("official", rows[0].error)


class SecondWarningTests(NoSandbox):
    """With confinement required again, a code extension is refused where the OS cannot confine it or keep its network
    closed, until a second warning was confirmed for that exact version."""

    def setUp(self):
        super().setUp()
        rc = mock.patch.object(P, "REQUIRE_CONFINEMENT", True)
        rc.start()
        self.addCleanup(rc.stop)
        self.ext = tempfile.TemporaryDirectory()
        self.addCleanup(self.ext.cleanup)
        e = mock.patch.dict(os.environ, {"TRIGAMI_EXT_ROOT": self.ext.name})
        e.start()
        self.addCleanup(e.stop)

    def found(self, **kw):
        write(self.home, **kw)
        self.enable(kw.get("name", "demo"))
        return next(x for x in discover(self.home) if x.name == kw.get("name", "demo"))

    def test_no_os_sandbox_refuses_until_confirmed(self):
        f = self.found()
        host = self.host()
        self.assertNotIn("demo", host.loaded)
        self.assertIn("no operating-system sandbox", host.warnings[0])
        ExtensionStore(self.home).acknowledge("demo", "unconfined", f.digest)
        H._DESCRIBE_CACHE.clear()
        host = self.host()
        self.assertEqual(host.warnings, [])
        self.assertIn("demo", host.loaded)

    def test_a_confirmation_belongs_to_one_version_of_the_code(self):
        f = self.found()
        ExtensionStore(self.home).acknowledge("demo", "unconfined", f.digest)
        (self.home / "extensions" / "demo" / "main.py").write_text((self.home / "extensions" / "demo" / "main.py").read_text() + "\n# v2\n")
        self.enable("demo")
        self.assertFalse(ExtensionStore(self.home).acknowledged("demo", "unconfined", next(x for x in discover(self.home) if x.name == "demo").digest))

    def fake_run(self, argv, **kw):
        return sandbox.Result(0, ANSWER, b"", False)

    def test_open_network_refuses_an_extension_that_did_not_ask_for_it(self):
        f = self.found()
        up = sandbox.Availability(True, "")
        with mock.patch.object(sandbox, "availability", return_value=up), mock.patch.object(sandbox, "run", side_effect=self.fake_run), \
                mock.patch.object(sandbox, "network_status", return_value={"blocked": False}):
            host = self.host()
            self.assertNotIn("demo", host.loaded)
            self.assertIn("cannot keep it off the network", host.warnings[0])
            ExtensionStore(self.home).acknowledge("demo", "network_open", f.digest)
            H._DESCRIBE_CACHE.clear()
            self.assertIn("demo", self.host().loaded)

    def test_blocked_network_or_a_network_grant_needs_no_warning(self):
        f = self.found()
        up = sandbox.Availability(True, "")
        with mock.patch.object(sandbox, "availability", return_value=up), mock.patch.object(sandbox, "run", side_effect=self.fake_run), \
                mock.patch.object(sandbox, "network_status", return_value={"blocked": True}):
            self.assertIn("demo", self.host().loaded)
        problem, _ = P.confinement_problem(f, ExtensionStore(self.home))
        self.assertTrue(problem)  # (availability is off again here)

    def test_a_process_will_not_run_unconfined_without_the_confirmation(self):
        write(self.home, "plain")
        found = next(x for x in discover(self.home) if x.name == "plain")
        proc = P.ExtensionProcess(self.home, found)
        with self.assertRaises(P.ProcessError) as cm:
            proc.describe()
        self.assertIn("sandbox", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
