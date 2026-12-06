"""default_store layers the OS store over the private file: a token saved through the file in a session
without a usable OS store is found (and moved) from a session where it works. Fakes only."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami.share import secret_store
from trigami.share.secret_store import FileSecrets, LayeredSecrets

from .share_harness import FakeSecrets


class Broken:
    kind = "broken"

    def get(self, account):
        raise OSError("no profile")

    set = delete = get


class LayeredSecretsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = FileSecrets(Path(self.tmp.name) / "client-secrets.json")
        self.os = FakeSecrets()
        self.store = LayeredSecrets(self.os, self.file)

    def test_file_token_is_readable_and_migrated(self):
        self.file.set("host", "tok")
        self.assertEqual(self.store.get("host"), "tok")
        self.assertEqual(self.os.data, {"host": "tok"})
        self.assertIsNone(self.file.get("host"))
        self.assertEqual(self.store.get("host"), "tok")

    def test_file_token_stays_when_os_store_is_unusable(self):
        self.file.set("host", "tok")
        store = LayeredSecrets(Broken(), self.file)
        self.assertEqual(store.get("host"), "tok")
        self.assertEqual(self.file.get("host"), "tok")

    def test_os_store_wins(self):
        self.file.set("host", "old")
        self.os.set("host", "new")
        self.assertEqual(self.store.get("host"), "new")

    def test_set_clears_stale_file_copy(self):
        self.file.set("host", "old")
        self.store.set("host", "new")
        self.assertEqual(self.os.data, {"host": "new"})
        self.assertIsNone(self.file.get("host"))

    def test_delete_clears_both(self):
        self.file.set("host", "a")
        self.os.set("host", "b")
        self.store.delete("host")
        self.assertIsNone(self.os.get("host"))
        self.assertIsNone(self.file.get("host"))
        self.assertIsNone(self.store.get("host"))

    def test_default_store_layers_only_when_files_are_allowed(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(secret_store.sys, "platform", "win32"),                 mock.patch.object(secret_store, "WindowsCredentials", FakeSecrets):
            layered = secret_store.default_store(Path(d))
            plain = secret_store.default_store(Path(d), allow_file=False)
        self.assertIsInstance(layered, LayeredSecrets)
        self.assertIsInstance(layered.fallback, FileSecrets)
        self.assertIsInstance(plain, FakeSecrets)
        self.assertFalse(hasattr(plain, "fallback"))

    def test_broken_os_store_gives_the_file_store(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(secret_store.sys, "platform", "win32"),                 mock.patch.object(secret_store, "WindowsCredentials", Broken):
            self.assertIsInstance(secret_store.default_store(Path(d)), FileSecrets)


if __name__ == "__main__":
    unittest.main()
