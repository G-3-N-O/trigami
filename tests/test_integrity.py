"""Startup integrity check of the program files (manifest in the protected config home)."""

import contextlib
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from trigami import cli, integrity
from trigami.guard import HardDeny
from trigami.ui.state import GuiApp


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name).resolve()
        self.pkg = root / "Program Files copy" / "trigami"  # a folder with spaces, not the real package
        (self.pkg / "sub dir").mkdir(parents=True)
        (self.pkg / "a.py").write_text("print('a')\n")
        (self.pkg / "sub dir" / "b.py").write_text("print('b')\n")
        (self.pkg / "__pycache__").mkdir()
        (self.pkg / "__pycache__" / "a.cpython-312.pyc").write_bytes(b"one")
        self.home = root / "cfg home"

    def check(self, version="1.0", build="1"):
        return integrity.check(self.home, self.pkg, version, build)


class CheckTests(Base):
    def test_first_run_creates_the_manifest_without_a_warning(self):
        self.assertEqual(self.check(), [])
        data = json.loads(integrity.manifest_path(self.home).read_text())
        self.assertEqual(sorted(data["files"]), ["a.py", "sub dir/b.py"])
        self.assertEqual(data["version"], "1.0")

    def test_unchanged_files_are_quiet(self):
        self.check()
        self.assertEqual(self.check(), [])

    def test_changed_added_and_removed_files_warn(self):
        self.check()
        (self.pkg / "a.py").write_text("print('evil')\n")
        (self.pkg / "new.py").write_text("x = 1\n")
        (self.pkg / "sub dir" / "b.py").unlink()
        warning = self.check()
        self.assertEqual(len(warning), 1)
        for needle in ("changed: a.py", "added: new.py", "removed: sub dir/b.py", "delete"):
            self.assertIn(needle, warning[0])
        self.assertIn(str(integrity.manifest_path(self.home)), warning[0])
        self.assertEqual(self.check(), warning)  # still warns: the manifest is not rewritten

    def test_a_planted_pyc_next_to_the_sources_warns_but_pycache_does_not(self):
        self.check()
        (self.pkg / "__pycache__" / "a.cpython-312.pyc").write_bytes(b"two")
        self.assertEqual(self.check(), [])
        (self.pkg / "guard.pyc").write_bytes(b"planted")
        self.assertIn("added: guard.pyc", self.check()[0])

    def test_a_new_version_refreshes_the_manifest(self):
        self.check("1.0")
        (self.pkg / "a.py").write_text("print('new release')\n")
        self.assertEqual(self.check("1.1"), [])
        self.assertEqual(self.check("1.1"), [])
        self.assertEqual(json.loads(integrity.manifest_path(self.home).read_text())["version"], "1.1")

    def test_a_damaged_manifest_is_rebuilt(self):
        self.check()
        integrity.manifest_path(self.home).write_text("{not json")
        self.assertEqual(self.check(), [])
        self.assertEqual(self.check(), [])

    def test_a_home_that_cannot_be_written_does_not_break_the_check(self):
        with mock.patch("trigami.fsutil.os.replace", side_effect=OSError("read-only")):
            self.assertEqual(self.check(), [])

    def test_many_changes_are_summarized(self):
        self.check()
        for i in range(9):
            (self.pkg / f"extra{i}.py").write_text("x")
        self.assertIn("and 4 more", self.check()[0])

    def test_the_real_package_hashes_quickly(self):
        start = time.perf_counter()
        files = integrity.hash_package(integrity.package_dir())
        elapsed = time.perf_counter() - start
        self.assertIn("integrity.py", files)
        self.assertLess(elapsed, 2.0)  # a loose bound; the real figure is a few milliseconds
        print(f"\n[integrity] hashed {len(files)} package files in {elapsed * 1000:.1f} ms")

    def test_a_new_build_with_the_same_version_rerecords_silently_and_is_audited(self):
        self.check("1.0", "3")
        (self.pkg / "a.py").write_text("print('build 4')\n")
        (self.pkg / "new.py").write_text("x = 1\n")
        (self.pkg / "sub dir" / "b.py").unlink()
        self.assertEqual(self.check("1.0", "4"), [])
        self.assertEqual(self.check("1.0", "4"), [])
        data = json.loads(integrity.manifest_path(self.home).read_text())
        self.assertEqual(data["build"], "4")
        self.assertIn("new.py", data["files"])
        audit = (self.home / "audit.jsonl").read_text(encoding="utf-8")
        self.assertIn("program updated to build 4", audit)
        self.assertEqual(audit.count("program updated"), 1)

    def test_a_change_within_the_same_build_still_warns(self):
        self.check("1.0", "4")
        (self.pkg / "a.py").write_text("print('tampered')\n")
        warning = self.check("1.0", "4")
        self.assertEqual(len(warning), 1)
        self.assertIn("changed: a.py", warning[0])
        self.assertIn("build 4", warning[0])
        self.assertFalse((self.home / "audit.jsonl").exists())

    def test_a_manifest_from_before_builds_were_recorded_rerecords(self):
        self.check("1.0", "4")
        path = integrity.manifest_path(self.home)
        data = json.loads(path.read_text())
        del data["build"]
        path.write_text(json.dumps(data))
        (self.pkg / "a.py").write_text("print('upgraded')\n")
        self.assertEqual(self.check("1.0", "4"), [])

    def test_the_manifest_lives_in_the_protected_config_home(self):
        self.check()
        hard = HardDeny.build(self.home)
        self.assertTrue(hard.check(integrity.manifest_path(self.home)))


class FrontEndTests(Base):
    def test_gui_snapshot_carries_the_warning_and_it_is_not_red(self):
        with mock.patch.object(integrity, "package_dir", return_value=self.pkg), \
                mock.patch.object(integrity, "__version__", "1.0"):
            GuiApp(home=self.home)
            (self.pkg / "a.py").write_text("print('evil')\n")
            app = GuiApp(home=self.home)
        snap = app.snapshot()
        self.assertEqual(len(snap["integrity"]), 1)
        self.assertIn("changed: a.py", snap["integrity"][0])
        self.assertNotIn(snap["integrity"][0], snap["banner"])  # the red banner is for braveheart and auto-allow only

    def test_cli_prints_the_warning_and_goes_on(self):
        models = Path(self._tmp.name) / "models.toml"
        models.write_text('[models.s]\nbase_url = "http://models.invalid/v1"\ntool_mode = "native"\n')
        ws = Path(self._tmp.name) / "ws"
        reached = []

        def stop(**kw):  # the run gets this far: the warning did not stop it
            reached.append(True)
            raise cli.ConfigError("stop here")

        env = {"TRIGAMI_HOME": str(self.home)}
        with mock.patch.object(integrity, "package_dir", return_value=self.pkg), \
                mock.patch.dict("os.environ", env), mock.patch.object(cli, "open_session", stop):
            integrity.check(self.home, self.pkg)
            (self.pkg / "a.py").write_text("print('evil')" + chr(10))
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                cli.main(["--models", str(models), "--workspace", str(ws), "--model", "s", "go"], trust_env=False)
        self.assertIn("warning: The program files changed", err.getvalue())
        self.assertEqual(reached, [True])

    def test_static_ui_has_a_non_red_notice_strip(self):
        static = Path(integrity.__file__).parent / "ui" / "static"
        self.assertIn('id="integrity"', (static / "index.html").read_text(encoding="utf-8"))
        self.assertIn("setIntegrity(st.integrity)", (static / "app.js").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
