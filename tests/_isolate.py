"""Build 96: one place for the isolation that keeps a test run off the real machine state. tests/__init__.py imports this, so it runs
for every way the tests are started (pytest, `python -m unittest tests.test_x`, a test module run as a script), and tests/conftest.py
reads the same names from here. Before this, `python -m unittest` skipped conftest and wrote origin-*.sealed markers (and a key file)
into the real Wisdom key folder, which inside the packaged Claude app is a redirected copy."""
import atexit
import os
import shutil
import tempfile
from pathlib import Path

_state = {}


def apply():
    """Idempotent: the first call in a process does the work, later calls return the same values."""
    if _state:
        return _state
    # Remember the real %LOCALAPPDATA% once (children and xdist workers inherit it), then point this process, and every child, at a
    # private temp folder.
    real = os.environ.setdefault("TRIGAMI_TEST_REAL_LOCALAPPDATA", os.environ.get("LOCALAPPDATA", ""))
    local = tempfile.mkdtemp(prefix="trigami-localappdata-")
    os.environ["LOCALAPPDATA"] = local
    atexit.register(shutil.rmtree, local, True)
    os.environ["TRIGAMI_UPDATE_URL"] = "http://127.0.0.1:9/none"  # no test reaches trigami.dev; port 9 (discard) refuses
    os.environ["TRIGAMI_TEST_MEMORY_STORE"] = "1"  # a GUI process a test starts keeps the tripwire head in memory, never in the secret store
    from trigami import wisdom
    wisdom._KEY = b"test-wisdom-approval-key-0123456789"
    outside = Path(tempfile.mkdtemp(prefix="trigami-wisdom-outside-"))
    wisdom._OUTSIDE_DIR = outside  # the outside sealed marker never lands in the real profile
    atexit.register(shutil.rmtree, str(outside), True)
    _state.update(real=real, local=local, outside=outside)
    return _state
