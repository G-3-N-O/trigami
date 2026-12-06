"""Test package. Every test run gets its own throwaway harness config directory,
so no test reads or writes the real ~/.trigami."""

import atexit
import os
import tempfile

from tests import _isolate

_isolate.apply()  # Build 96: LOCALAPPDATA, the Wisdom key and marker folders are private for every way the tests start

# Open core (2.0): when this tree has the private Pro package (private/trigami_pro), every test process can import it, so a run is
# the same whichever modules a worker collects. TRIGAMI_TEST_NO_PRO=1 runs the suite as the public export would (no private/).
from tests import _pro  # noqa: E402,F401

_home = tempfile.TemporaryDirectory(prefix="trigami-test-home-")
os.environ["TRIGAMI_HOME"] = _home.name
atexit.register(_home.cleanup)

# Extension code is staged and extension data kept outside the config home (the OS sandbox never opens the config home).
_ext_root = tempfile.TemporaryDirectory(prefix="trigami-test-ext-")
os.environ["TRIGAMI_EXT_ROOT"] = _ext_root.name
atexit.register(_ext_root.cleanup)

# Pasted API keys live in the OS secret store; tests must never read or write the real one.
from trigami.providers import keystore as _keystore  # noqa: E402


class MemoryKeyStore:
    kind = "memory"

    def __init__(self):
        self.data = {}

    def get(self, account):
        return self.data.get(account)

    def set(self, account, value):
        self.data[account] = value

    def delete(self, account):
        self.data.pop(account, None)


_keystore.use_store(MemoryKeyStore())


# Browser-extension pairing keys live in the OS secret store; tests use a memory store per config home and never the real one.
from trigami import extbridge as _extbridge  # noqa: E402

_ext_stores: dict = {}
_extbridge.open_ext_secrets = lambda home: _ext_stores.setdefault(str(home), _extbridge.MemorySecrets())
