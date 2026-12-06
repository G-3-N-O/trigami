"""Build 71 (NEXT_BUILD 114): a test run never writes to the real %LOCALAPPDATA% (the Wisdom key folder) or the real
"Trigami Wisdom" Credential Manager entry, not even through a process a test starts. tests/conftest.py points LOCALAPPDATA at a
temp folder before anything reads it and checks the real key folder before and after the run."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

from trigami import wisdom

from . import conftest

_ROOT = Path(__file__).resolve().parents[1]


def _under(path: Path, folder: Path) -> bool:
    a, b = os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.abspath(folder))
    return a == b or a.startswith(b + os.sep)


class IsolationTests(unittest.TestCase):
    def test_this_process_does_not_see_the_real_local_app_data(self):
        real = conftest.REAL_LOCALAPPDATA
        if not real:
            self.skipTest("no LOCALAPPDATA on this machine, so there is no real folder to protect")
        self.assertNotEqual(os.path.normcase(os.environ["LOCALAPPDATA"]), os.path.normcase(real))
        self.assertEqual(os.environ["LOCALAPPDATA"], conftest._TEST_LOCALAPPDATA)
        self.assertFalse(_under(wisdom._key_file(), Path(real)))
        for folder in conftest.real_key_folders():
            self.assertFalse(_under(wisdom._key_file(), folder))

    def test_a_child_process_gets_the_same_isolation(self):
        real = conftest.REAL_LOCALAPPDATA
        code = ("import os; from trigami import wisdom; print(os.environ.get('LOCALAPPDATA')); print(wisdom._key_file())")
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, cwd=str(_ROOT),
                             env=dict(os.environ, PYTHONPATH=str(_ROOT))).stdout.split("\n")
        child_local, child_key = out[0].strip(), out[1].strip()
        self.assertEqual(child_local, os.environ["LOCALAPPDATA"])
        if real:
            self.assertNotEqual(os.path.normcase(child_local), os.path.normcase(real))
            self.assertFalse(_under(Path(child_key), Path(real)))

    def test_the_wisdom_key_never_asks_the_credential_manager_in_a_test_started_process(self):
        code = ("import sys\n"
                "import trigami.share.secret_store as ss\n"
                "def boom(*a, **k):\n"
                "    sys.exit(97)\n"
                "ss.default_store = boom\n"
                "ss.WindowsCredentials = boom\n"
                "from trigami import wisdom\n"
                "k = wisdom.wisdom_key()\n"
                "print(len(k))\n")
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, cwd=str(_ROOT),
                           env=dict(os.environ, PYTHONPATH=str(_ROOT)))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "32")

    def test_in_this_process_too(self):
        from unittest import mock
        with mock.patch.object(wisdom, "_KEY", None), mock.patch("trigami.share.secret_store.default_store",
                                                                   side_effect=AssertionError("Credential Manager asked")):
            self.assertEqual(len(wisdom.wisdom_key()), 32)

    def test_the_guard_snapshot_sees_a_new_file_and_a_change(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            f = Path(d)
            (f / "a.sealed").write_text("1", encoding="utf-8")
            before = conftest.snapshot_folder(f)
            self.assertEqual(before, conftest.snapshot_folder(f))
            (f / "b.sealed").write_text("2", encoding="utf-8")
            (f / "a.sealed").write_text("changed", encoding="utf-8")
            after = conftest.snapshot_folder(f)
            self.assertEqual(set(after) - set(before), {"b.sealed"})
            self.assertNotEqual(after["a.sealed"], before["a.sealed"])


if __name__ == "__main__":
    unittest.main()
