"""Per-user uv install (build 41): offline, with injected Deps and fake zips."""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from trigami import userinstall
from tests.test_userinstall import Fakes, zip_bytes

X64 = "uv-x86_64-pc-windows-msvc.zip"
ARM = "uv-aarch64-pc-windows-msvc.zip"
BASE = userinstall.UV_RELEASE_URL
GOOD = {"uv.exe": b"MZ1", "uvx.exe": b"MZ2", "uvw.exe": b"MZ3"}


class UvTests(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.tmp = Path(self._t.name).resolve()
        self.local = self.tmp / "Local"
        self.local.mkdir()
        self.env = {"LOCALAPPDATA": str(self.local)}
        self.fk = Fakes(self.tmp)
        self.lines: list[str] = []
        self.final = self.local / "Programs" / "Trigami Tools" / "uv"

    def publish(self, name=X64, files=None, sha=None, sums=True):
        data = zip_bytes(files if files is not None else GOOD)
        self.fk.web[f"{BASE}/{name}"] = data
        if sums:
            self.fk.web[f"{BASE}/{name}.sha256"] = f"{sha or hashlib.sha256(data).hexdigest()}  {name}\n".encode()

    def run_install(self, machine="AMD64"):
        return userinstall.install_uv(self.lines.append, self.fk.deps(), self.env, machine=machine)

    def test_success_with_matching_hash(self):
        self.publish()
        res = self.run_install()
        self.assertTrue(res.ok, res.why)
        for n in GOOD:
            self.assertTrue((self.final / n).exists())
        self.assertEqual(self.fk.downloads, [f"{BASE}/{X64}"])
        self.assertTrue(any("Checksum matches" in x for x in self.lines))

    def test_hash_mismatch_refused(self):
        self.publish(sha="0" * 64)
        res = self.run_install()
        self.assertFalse(res.ok)
        self.assertIn("does not match its published checksum", res.why)
        self.assertFalse(self.final.exists())

    def test_missing_sha_file_refused(self):
        self.publish(sums=False)
        res = self.run_install()
        self.assertFalse(res.ok)
        self.assertEqual(self.fk.downloads, [])
        self.assertFalse(self.final.exists())

    def test_sha_file_for_another_name_refused(self):
        self.publish()
        self.fk.web[f"{BASE}/{X64}.sha256"] = (("a" * 64) + "  other.zip\n").encode()
        res = self.run_install()
        self.assertFalse(res.ok)
        self.assertIn("checksum file does not mention", res.why)

    def test_zip_slip_refused(self):
        self.publish(files={"uv.exe": b"x", "uvx.exe": b"x", "../evil.exe": b"x"})
        res = self.run_install()
        self.assertFalse(res.ok)
        self.assertFalse(self.final.exists())
        self.assertFalse((self.tmp / "evil.exe").exists())

    def test_zip_without_uvx_refused(self):
        self.publish(files={"uv.exe": b"x"})
        res = self.run_install()
        self.assertFalse(res.ok)
        self.assertIn("did not contain", res.why)

    def test_redirect_to_other_host_refused(self):
        self.assertTrue(userinstall.redirect_allowed(f"{BASE}/{X64}"))
        self.assertTrue(userinstall.redirect_allowed("https://release-assets.githubusercontent.com/x"))
        self.assertFalse(userinstall.redirect_allowed("https://evil.example.com/uv.zip"))
        self.assertFalse(userinstall.redirect_allowed("http://github.com/uv.zip"))
        with self.assertRaises(OSError):
            userinstall._SafeRedirect().redirect_request(None, None, 302, "Found", {}, "https://evil.example.com/uv.zip")

    def test_download_failure_is_a_plain_sentence(self):
        res = self.run_install()  # nothing published: the fake web answers 404
        self.assertFalse(res.ok)
        self.assertEqual(res.why, "the uv download or install failed (OSError)")

    def test_arm64_asset_choice(self):
        self.assertEqual(userinstall.uv_asset_name("ARM64"), ARM)
        self.assertEqual(userinstall.uv_asset_name("aarch64"), ARM)
        self.assertEqual(userinstall.uv_asset_name("AMD64"), X64)
        self.publish(name=ARM)
        res = self.run_install(machine="ARM64")
        self.assertTrue(res.ok, res.why)
        self.assertEqual(self.fk.downloads, [f"{BASE}/{ARM}"])

    def test_known_paths_and_path_folders(self):
        self.assertEqual(userinstall.known_paths("uv", self.env), [str(self.final / "uv.exe")])
        self.assertEqual(userinstall.known_paths("uvx", self.env), [str(self.final / "uvx.exe")])
        self.assertNotIn(str(self.final), userinstall.path_folders(self.env))
        self.final.mkdir(parents=True)
        self.assertIn(str(self.final), userinstall.path_folders(self.env))
        self.assertIsNone(userinstall.uv_dir({}))

    def test_install_dispatches_uv_id(self):
        self.publish()
        res = userinstall.install(userinstall.UV_ID, self.lines.append, self.fk.deps(), self.env)
        self.assertTrue(res.ok, res.why)
        self.assertTrue((self.final / "uvx.exe").exists())
        self.assertEqual(self.fk.runs, [])  # never goes through winget


if __name__ == "__main__":
    unittest.main()
