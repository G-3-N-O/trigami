"""Build 99, change 2: a copy of the project when the run's own check first passes (.trigami/first_pass.zip)."""
import hashlib
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from trigami import firstpass
from trigami.growth import EvidenceJudge
from trigami.track import ToolCallCtx

PASS = "exit code 0\nRan 5 tests in 0.1s\n\nOK"
FAIL = "exit code 1\nRan 5 tests in 0.1s\n\nFAILED (failures=2)"


def tree_hash(root: Path) -> dict:
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


class ZipTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.root.mkdir()
        self.dest = self.root / ".trigami" / "first_pass.zip"

    def put(self, rel, data=b"x"):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def names(self):
        with zipfile.ZipFile(self.dest) as z:
            return sorted(z.namelist())

    def test_skips_the_listed_folders_at_any_depth(self):
        self.put("app.py")
        self.put("src/mod.py")
        for d in (".git", ".trigami", ".scratch", "node_modules", "build", "dist", "bin", "obj", ".gradle", "target"):
            self.put(f"{d}/inner.txt")
            self.put(f"src/{d}/inner.txt")
        n, _b, _e = firstpass.write_zip(self.root, self.dest)
        self.assertEqual(self.names(), ["app.py", "src/mod.py"])
        self.assertEqual(n, 2)

    def test_files_over_the_file_cap_are_left_out(self):
        self.put("small.txt", b"a" * 10)
        self.put("big.bin", b"b" * 100)
        n, b, _e = firstpass.write_zip(self.root, self.dest, max_file=50)
        self.assertEqual(self.names(), ["small.txt"])
        self.assertEqual((n, b), (1, 10))

    def test_the_total_cap_stops_adding(self):
        for i in range(5):
            self.put(f"f{i}.txt", b"z" * 40)
        n, b, _e = firstpass.write_zip(self.root, self.dest, max_total=100)
        self.assertEqual(self.names(), ["f0.txt", "f1.txt"])
        self.assertEqual((n, b), (2, 80))

    def test_the_real_caps(self):
        self.assertEqual(firstpass.MAX_FILE_BYTES, 5 * 1024 * 1024)
        self.assertEqual(firstpass.MAX_TOTAL_BYTES, 50 * 1024 * 1024)

    def test_it_only_reads_the_project(self):
        self.put("app.py", b"print(1)")
        self.put("data/a.txt", b"hello")
        before = tree_hash(self.root)
        firstpass.write_zip(self.root, self.dest)
        after = tree_hash(self.root)
        after.pop(os.path.join(".trigami", "first_pass.zip"))
        self.assertEqual(before, after)
        self.assertFalse((self.root / ".trigami" / "first_pass.zip.tmp").exists())

    def test_a_locked_file_is_skipped_not_fatal(self):
        self.put("a.py")
        self.put("b.py")
        real = zipfile.ZipFile.write

        def flaky(self_, path, *a, **k):
            if str(path).endswith("a.py"):
                raise PermissionError("locked")
            return real(self_, path, *a, **k)

        with mock.patch.object(zipfile.ZipFile, "write", flaky):
            n, _b, errs = firstpass.write_zip(self.root, self.dest)
        self.assertEqual((n, errs), (1, 1))
        self.assertEqual(self.names(), ["b.py"])


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.root.mkdir()
        (self.root / "app.py").write_text("v0", encoding="utf-8")
        self.rows = []

    def audit(self, kind, **f):
        self.rows.append((kind, f))

    def test_row_has_command_step_count_and_size(self):
        firstpass.snapshot(self.root, "python -m unittest", 7, self.audit)
        (kind, f), = self.rows
        self.assertEqual(kind, "first_pass_snapshot")
        self.assertEqual((f["command"], f["step"], f["files"], f["bytes"]), ("python -m unittest", 7, 1, 2))
        self.assertTrue((self.root / ".trigami" / "first_pass.zip").exists())

    def test_an_error_is_logged_and_never_raised(self):
        with mock.patch.object(firstpass, "write_zip", side_effect=OSError("disk full")):
            firstpass.snapshot(self.root, "t", 1, self.audit)
        (_k, f), = self.rows
        self.assertEqual(f["decision"], "error")
        self.assertIn("disk full", f["error"])

    def test_a_failing_audit_never_raises(self):
        def bad(*a, **k):
            raise RuntimeError("no audit")
        firstpass.snapshot(self.root, "t", 1, bad)


class JudgeTriggerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.root.mkdir()
        (self.root / "app.py").write_text("v0", encoding="utf-8")
        self.j = EvidenceJudge(self.root)
        self.j.start(0)
        self.calls = []
        self.j.on_first_pass = lambda cmd, step: self.calls.append((cmd, step))
        self.step = 0

    def call(self, name, cmd, text):
        self.step += 1
        self.j.after_tool_call(ToolCallCtx(self.step, name, {"command": cmd}, "ok", text))

    def test_a_failing_run_does_not_fire_then_the_first_pass_fires_once(self):
        self.call("shell", "python -m unittest discover", FAIL)
        self.assertEqual(self.calls, [])
        self.call("shell", "python -m unittest discover", PASS)
        self.call("shell", "python -m unittest discover", PASS)
        (self.root / "app.py").write_text("v1", encoding="utf-8")
        self.call("shell", "python -m unittest -v", PASS)
        self.assertEqual(self.calls, [("python -m unittest discover", 2)])

    def test_an_import_check_is_not_the_trigger(self):
        self.call("shell", 'python -c "import app; print(1)"', "exit code 0\n1")
        self.assertEqual(self.calls, [])

    def test_a_remote_command_is_not_the_trigger(self):
        self.call("remote_run", "python -m unittest discover", PASS)
        self.assertEqual(self.calls, [])

    def test_an_error_in_the_callback_does_not_stop_the_run_and_counts_as_the_one_try(self):
        def boom(cmd, step):
            self.calls.append(step)
            raise RuntimeError("boom")
        self.j.on_first_pass = boom
        self.call("shell", "python -m unittest discover", PASS)
        self.call("shell", "python -m unittest discover", PASS)
        self.assertEqual(self.calls, [1])


if __name__ == "__main__":
    unittest.main()
