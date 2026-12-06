"""Build 38a: the bundled MinGit and ripgrep. Lookup order (system first, bundled last), the tool-folder lists, the
pinned downloads (verify, refuse a mismatch, safe extraction) and THIRD_PARTY_NOTICES.md. Nothing here touches the
network or the real machine."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from trigami import bundled, stack, toolfolders
from trigami.job import gitops

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("trigami_bundled_tools", ROOT / "packaging" / "bundled_tools.py")
bt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bt)


def make_install(base: Path) -> Path:
    """An install folder with both bundled tools in it."""
    git = base / "tools" / "mingit" / "cmd" / "git.exe"
    rg = base / "tools" / "ripgrep" / "rg.exe"
    for p in (git, rg):
        p.parent.mkdir(parents=True)
        p.write_bytes(b"MZ")
    return base


class LookupOrderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = make_install(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_bundled_path_names_the_installed_programs(self):
        self.assertTrue(bundled.bundled_path("git", self.base).endswith(os.path.join("tools", "mingit", "cmd", "git.exe")))
        self.assertTrue(bundled.bundled_path("rg", self.base).endswith(os.path.join("tools", "ripgrep", "rg.exe")))
        self.assertEqual(bundled.bundled_path("node", self.base), "")

    def test_nothing_bundled_from_source(self):
        with mock.patch.object(bundled, "install_dir", return_value=None):
            self.assertEqual(bundled.bundled_path("git"), "")
            self.assertEqual(bundled.path_folders(), [])
            self.assertEqual(bundled.grant_folders(), [])

    def test_the_system_copy_wins(self):
        self.assertEqual(bundled.find_program("git", which=lambda n: "C:\\Git\\cmd\\git.exe", base=self.base),
                         "C:\\Git\\cmd\\git.exe")

    def test_the_bundled_copy_is_the_fallback(self):
        got = bundled.find_program("rg", which=lambda n: None, base=self.base)
        self.assertTrue(got.endswith("rg.exe") and "ripgrep" in got)

    def test_a_missing_bundled_file_gives_nothing(self):
        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        self.assertEqual(bundled.find_program("git", which=lambda n: None, base=empty), "")

    def test_find_git_order_path_then_program_files_then_bundled(self):
        with mock.patch.object(bundled, "install_dir", return_value=self.base):
            with mock.patch("shutil.which", return_value="C:\\x\\git.exe"):
                self.assertEqual(gitops.find_git(), "C:\\x\\git.exe")
            with mock.patch("shutil.which", return_value=None), \
                    mock.patch("os.path.isfile", side_effect=lambda p: str(p) == gitops.GIT_FALLBACK):
                self.assertEqual(gitops.find_git(), gitops.GIT_FALLBACK)
            with mock.patch("shutil.which", return_value=None), \
                    mock.patch("os.path.isfile", side_effect=lambda p: str(p) != gitops.GIT_FALLBACK and Path(p).is_file()):
                got = gitops.find_git()
                self.assertTrue(got.endswith("git.exe") and "mingit" in got)

    def test_find_git_is_none_when_nothing_exists(self):
        with mock.patch("shutil.which", return_value=None), mock.patch("os.path.isfile", return_value=False), \
                mock.patch.object(bundled, "install_dir", return_value=None):
            self.assertIsNone(gitops.find_git())

    def test_stack_find_tool_falls_back_to_the_bundled_copy_last(self):
        with mock.patch.object(bundled, "install_dir", return_value=self.base):
            self.assertEqual(stack.find_tool("git", which=lambda n: "C:\\sys\\git.exe"), "C:\\sys\\git.exe")
            got = stack.find_tool("rg", which=lambda n: None, exists=os.path.isfile)
            self.assertIn("ripgrep", got)
            self.assertEqual(stack.find_tool("node", which=lambda n: None, exists=lambda p: False, environ={}), "")


class ToolFolderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = make_install(Path(self.tmp.name) / "inst")
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_bundled_folders_are_listed_last_and_granted_whole(self):
        with mock.patch.object(bundled, "install_dir", return_value=self.base):
            folders = toolfolders.folders(self.home)
            self.assertEqual([f.name for f in folders], ["cmd", "ripgrep"])
            grants = {f.name for f in toolfolders.grant_list(self.home)}
            self.assertEqual(grants, {"cmd", "ripgrep", "mingit"})

    def test_a_folder_the_user_removed_stays_removed(self):
        with mock.patch.object(bundled, "install_dir", return_value=self.base):
            data = toolfolders.load(self.home)
            data["removed"].append(str(self.base / "tools" / "ripgrep"))
            toolfolders.save(self.home, data)
            self.assertEqual([f.name for f in toolfolders.folders(self.home)], ["cmd"])

    def test_nothing_is_added_from_source(self):
        with mock.patch.object(bundled, "install_dir", return_value=None):
            self.assertEqual(toolfolders.folders(self.home), [])

    def test_the_install_folder_stays_write_protected_from_the_agent(self):
        """guard lists the install folder (and so tools\\ under it) in the trees the agent may never write."""
        from trigami import guard
        with mock.patch("trigami.frozen.install_dir", return_value=self.base):
            trees = guard._code_and_env_trees()
        self.assertIn(self.base.resolve(), trees)


class DownloadTests(unittest.TestCase):
    def make_zip(self, files: dict) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, data in files.items():
                z.writestr(name, data)
        return buf.getvalue()

    def pin(self, blob: bytes, **kw):
        base = {"name": "tool", "version": "1.0", "url": "https://example.test/tool-1.0.zip",
                "sha256": hashlib.sha256(blob).hexdigest(), "strip": "", "only": None}
        base.update(kw)
        return base

    def test_pins_are_complete_and_well_formed(self):
        self.assertEqual({p["name"] for p in bt.PINS}, {"mingit", "ripgrep"})
        for p in bt.PINS:
            self.assertRegex(p["sha256"], r"^[0-9a-f]{64}$")
            self.assertTrue(p["url"].startswith("https://github.com/"))
            self.assertIn(p["version"].split(".")[0], p["url"])

    def test_verified_download_is_extracted_and_a_rerun_skips_the_download(self):
        blob = self.make_zip({"cmd/git.exe": b"MZ1", "README": b"r"})
        calls = []

        def fetch(url, dest):
            calls.append(url)
            Path(dest).write_bytes(blob)

        with tempfile.TemporaryDirectory() as d:
            pin = self.pin(blob)
            folder = bt.ensure_tool(pin, Path(d), fetch, log=lambda m: None)
            self.assertEqual((folder / "cmd" / "git.exe").read_bytes(), b"MZ1")
            bt.ensure_tool(pin, Path(d), fetch, log=lambda m: None)
            self.assertEqual(len(calls), 1)

    def test_a_hash_mismatch_fails_and_extracts_nothing(self):
        good = self.make_zip({"a.exe": b"MZ"})
        evil = self.make_zip({"a.exe": b"MZ-evil"})

        def fetch(url, dest):
            Path(dest).write_bytes(evil)

        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(bt.ToolError) as cm:
                bt.ensure_tool(self.pin(good), Path(d), fetch, log=lambda m: None)
            self.assertIn("mismatch", str(cm.exception))
            self.assertFalse((Path(d) / "tool").exists())
            self.assertFalse(list((Path(d) / "_downloads").glob("*.zip")))  # the bad file is not kept

    def test_strip_and_only_keep_just_the_program_and_license_files(self):
        blob = self.make_zip({"top/rg.exe": b"MZ", "top/COPYING": b"c", "top/doc/rg.1": b"m", "other/x": b"x"})
        with tempfile.TemporaryDirectory() as d:
            folder = bt.ensure_tool(self.pin(blob, strip="top/", only=("rg.exe", "COPYING")), Path(d),
                                    lambda u, p: Path(p).write_bytes(blob), log=lambda m: None)
            self.assertEqual(sorted(p.name for p in folder.rglob("*") if p.is_file()), ["COPYING", "rg.exe"])

    def test_an_archive_path_that_climbs_out_is_refused(self):
        with self.assertRaises(bt.ToolError):
            bt.safe_members(["ok/a.exe", "../evil.exe"])
        with self.assertRaises(bt.ToolError):
            bt.safe_members(["/abs.exe"])
        with self.assertRaises(bt.ToolError):
            bt.safe_members(["C:/win.exe"])

    def test_the_tools_folder_is_git_ignored_and_the_installer_script_installs_both(self):
        self.assertIn("packaging/tools/", (ROOT / ".gitignore").read_text(encoding="utf-8"))
        iss = (ROOT / "packaging" / "trigami.iss").read_text(encoding="utf-8")
        self.assertIn('DestDir: "{app}\\tools\\mingit"', iss)
        self.assertIn('DestDir: "{app}\\tools\\ripgrep"', iss)
        self.assertIn("THIRD_PARTY_NOTICES.md", iss)
        self.assertIn("PrivilegesRequired=lowest", iss)


class NoticesTests(unittest.TestCase):
    def test_notices_exist_and_name_the_obligations(self):
        text = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        for needle in ("MinGit", "ripgrep", "zeroconf", "certifi", "LGPL", "MPL-2.0", "GNU General Public License",
                       "cryptography", "httpx", "Textual", "pywebview", "pythonnet", "Inter", "JetBrains Mono",
                       "Nayuki", "Python", "three years"):
            self.assertIn(needle, text)

    def test_notices_pin_the_same_versions_as_the_build(self):
        text = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        for p in bt.PINS:
            self.assertIn(p["version"], text)
            self.assertIn(p["sha256"], text)

    def test_the_build_ships_the_notices(self):
        spec = importlib.util.spec_from_file_location("trigami_build2", ROOT / "packaging" / "build.py")
        build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(build)
        cmd = build.nuitka_command("py", "0.1.0", "4", Path("out"), "abc123")
        self.assertTrue(any(c.startswith("--include-data-files=") and c.endswith("=THIRD_PARTY_NOTICES.md") for c in cmd))


if __name__ == "__main__":
    unittest.main()
