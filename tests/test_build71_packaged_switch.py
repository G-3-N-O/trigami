"""Build 71 review M1: the test-only TRIGAMI_TEST_MEMORY_STORE switch is ignored in a packaged build. The release is a Nuitka build
and Nuitka never sets sys.frozen, so the check has to be frozen.is_frozen() (which also sees __compiled__)."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from trigami import frozen, wisdom
from trigami.providers import keystore


class _FakeStore:
    def __init__(self, service=None):
        self.d = {}

    def get(self, k):
        return self.d.get(k)

    def set(self, k, v):
        self.d[k] = v

    def delete(self, k):
        self.d.pop(k, None)


def _nuitka_like(test):
    """Run `test` as if inside a Nuitka build: __compiled__ exists in the frozen module, sys.frozen does not."""
    def wrapper(self):
        self.assertFalse(getattr(sys, "frozen", False))
        with mock.patch.dict(frozen.__dict__, {"__compiled__": object()}):
            self.assertTrue(frozen.is_frozen())
            test(self)
    wrapper.__name__ = test.__name__
    return wrapper


class PackagedSwitchTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(os.environ.get("TRIGAMI_TEST_MEMORY_STORE"))  # the suite sets it (conftest.py)

    @_nuitka_like
    def test_wisdom_key_ignores_the_switch_when_packaged(self):
        fake = _FakeStore()
        with mock.patch.object(wisdom, "_KEY", None), \
                mock.patch("trigami.share.secret_store.default_store", return_value=fake) as ds:
            key = wisdom.wisdom_key()
        self.assertEqual(len(key), 32)
        self.assertTrue(ds.called, "the packaged build must use the OS secret store")
        self.assertIn("approval-key", fake.d)

    def test_wisdom_key_uses_the_switch_when_not_packaged(self):
        with mock.patch.object(wisdom, "_KEY", None), \
                mock.patch("trigami.share.secret_store.default_store", side_effect=AssertionError("secret store asked")):
            self.assertEqual(len(wisdom.wisdom_key()), 32)

    def test_wisdom_key_ignores_the_switch_when_is_frozen_says_packaged(self):
        fake = _FakeStore()
        with mock.patch.object(wisdom, "_KEY", None), mock.patch("trigami.frozen.is_frozen", return_value=True), \
                mock.patch("trigami.share.secret_store.default_store", return_value=fake) as ds:
            wisdom.wisdom_key()
        self.assertTrue(ds.called)

    def test_wisdom_key_ignores_the_switch_when_the_signal_cannot_be_read(self):
        fake = _FakeStore()
        with mock.patch.object(wisdom, "_KEY", None), mock.patch("trigami.frozen.is_frozen", side_effect=RuntimeError("x")), \
                mock.patch("trigami.share.secret_store.default_store", return_value=fake) as ds:
            wisdom.wisdom_key()
        self.assertTrue(ds.called)

    @_nuitka_like
    def test_keystore_ignores_the_switch_when_packaged(self):
        with mock.patch.object(keystore, "_vstore", None), mock.patch.object(keystore, "_vprobed", False), \
                mock.patch.object(sys, "platform", "win32"), \
                mock.patch("trigami.share.secret_store.WindowsCredentials", _FakeStore):
            st = keystore.vault_store()
        self.assertIsInstance(st, _FakeStore)
        self.assertNotIsInstance(st, keystore._MemoryVault)

    def test_keystore_uses_the_switch_when_not_packaged(self):
        with mock.patch.object(keystore, "_vstore", None), mock.patch.object(keystore, "_vprobed", False):
            self.assertIsInstance(keystore.vault_store(), keystore._MemoryVault)

    def test_keystore_ignores_the_switch_when_is_frozen_says_packaged(self):
        with mock.patch.object(keystore, "_vstore", None), mock.patch.object(keystore, "_vprobed", False), \
                mock.patch("trigami.frozen.is_frozen", return_value=True), mock.patch.object(sys, "platform", "win32"), \
                mock.patch("trigami.share.secret_store.WindowsCredentials", _FakeStore):
            self.assertNotIsInstance(keystore.vault_store(), keystore._MemoryVault)

    def test_no_other_sys_frozen_gate_is_left_in_the_package(self):
        root = Path(frozen.__file__).parent
        bad = []
        for f in root.rglob("*.py"):
            if f.name == "frozen.py":
                continue
            for n, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                code = line.strip()
                if ('getattr(sys, "frozen"' in code) and not code.startswith("#"):
                    bad.append(f"{f.name}:{n}")
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
