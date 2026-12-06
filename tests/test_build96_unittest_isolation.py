"""Build 96: `python -m unittest tests.test_x` (no conftest) must not write into the real %LOCALAPPDATA% Wisdom key folder.
About 105 origin-*.sealed files had gathered in the packaged Claude app's copy of it from runs started that way."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _run(args, stand_in_real):
    env = dict(os.environ)
    env.pop("TRIGAMI_TEST_REAL_LOCALAPPDATA", None)
    env["LOCALAPPDATA"] = str(stand_in_real)
    return subprocess.run([sys.executable, *args], cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=300)


def test_unittest_run_writes_nothing_to_the_real_key_folder(tmp_path):
    real = tmp_path / "real-localappdata"
    real.mkdir()
    done = _run(["-m", "unittest", "tests.test_build95_lesson_per_fix"], real)
    assert done.returncode == 0, done.stderr[-800:]
    assert list(real.iterdir()) == [], "the unittest run touched the stand-in real LOCALAPPDATA"


def test_child_sees_private_folders_not_the_real_one(tmp_path):
    real = tmp_path / "real-localappdata"
    real.mkdir()
    code = ("import tests; from trigami import wisdom; print(wisdom._key_file()); print(wisdom._OUTSIDE_DIR); "
            "print(os.environ['TRIGAMI_TEST_REAL_LOCALAPPDATA'])")
    done = _run(["-c", "import os; " + code], real)
    assert done.returncode == 0, done.stderr[-800:]
    key, outside, remembered = done.stdout.strip().splitlines()
    assert str(real) not in key and str(real) not in outside
    assert remembered == str(real)
