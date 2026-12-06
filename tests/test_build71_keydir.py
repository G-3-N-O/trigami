"""Build 71 (NEXT_BUILD 114, task 2): the Wisdom key folder under the packaged app's split path resolution.

Inside a packaged app Windows redirects files under %LOCALAPPDATA% one by one: the folder resolves to itself while a file in it
resolves into the package's own cache (...\\Packages\\X\\LocalCache\\Local\\TrigamiWisdomKey\\approval.key). These tests simulate that on
any machine by patching Path.resolve, then check that `_key_dir_spellings` returns both spellings and that the guard, HardDeny and
Policy refuse the redirected one too."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami.config import Settings, with_braveheart
from trigami.guard import HardDeny, _key_dir_spellings
from trigami.policy import ALLOW, DENY, Policy

from .test_policy import fake_which, public_resolver

_REAL_RESOLVE = Path.resolve


class SplitResolutionBase(unittest.TestCase):
    split = True

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = _REAL_RESOLVE(Path(tmp.name))
        self.home = self.base / "cfg dir"
        self.home.mkdir()
        self.ws = self.base / "ws"
        self.ws.mkdir()
        self.local = self.base / "Local"
        self.key_dir = self.local / "TrigamiWisdomKey"
        self.key_dir.mkdir(parents=True)
        self.key_file = self.key_dir / "approval.key"
        self.key_file.write_text("not a real key", encoding="utf-8")
        self.cache = self.base / "Packages" / "X" / "LocalCache" / "Local" / "TrigamiWisdomKey"
        self.cache.mkdir(parents=True)
        env = mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.local)})
        env.start()
        self.addCleanup(env.stop)
        if self.split:
            kd, cache = self.key_dir, self.cache

            def fake_resolve(path, strict=False):
                r = _REAL_RESOLVE(path, strict=strict)
                if r != kd and kd in r.parents:  # a file in the folder: redirected into the package cache
                    return cache.joinpath(*r.relative_to(kd).parts)
                return r  # the folder itself resolves to itself
            patch = mock.patch.object(Path, "resolve", fake_resolve)
            patch.start()
            self.addCleanup(patch.stop)


class KeyDirSpellingTests(SplitResolutionBase):
    split = False

    def test_without_the_split_there_is_exactly_one_spelling(self):
        self.assertEqual(_key_dir_spellings(self.key_file), [self.key_dir])


class SplitSpellingTests(SplitResolutionBase):
    def test_both_spellings_are_returned(self):
        got = _key_dir_spellings(self.key_file)
        self.assertEqual(len(got), 2)
        self.assertIn(self.key_dir, got)
        self.assertIn(self.cache, got)

    def test_hard_deny_protects_both_spellings(self):
        hard = HardDeny.build(self.home)
        self.assertIn(self.key_dir, hard.key_dirs)
        self.assertIn(self.cache, hard.key_dirs)
        for target in (self.key_dir, self.key_file, self.cache, self.cache / "approval.key", self.cache / "origin-1.sealed"):
            self.assertTrue(hard.is_config_path(target), str(target))


class SplitPolicyTests(SplitResolutionBase):
    def brave(self):
        hard = HardDeny.build(self.home)
        return Policy(self.ws, settings=with_braveheart(Settings()), hard_deny=hard, resolver=public_resolver, which=fake_which)

    def test_read_and_write_are_denied_on_both_spellings(self):
        p = self.brave()
        for path in (self.key_file, self.cache / "approval.key", self.cache / "origin-1.sealed", self.key_dir / "new.txt"):
            for tool, args in (("write_file", {"path": str(path), "content": "x"}),  # write_file is also how a file is edited
                               ("read_file", {"path": str(path)})):
                with self.subTest(path=str(path), tool=tool):
                    d = p.check(tool, args)
                    self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.config_file"))

    def test_listing_the_folder_through_the_shell_is_not_allowed_on_either_spelling(self):
        p = self.brave()
        for folder in (self.key_dir, self.cache):
            for cmd in (f"dir '{folder}'", f"Get-ChildItem '{folder}'", f"ls {folder}", f"Get-ChildItem '{folder}' -Filter *.key",
                        f"Get-Content '{folder / 'approval.key'}'", f"type {folder}\\approval.key"):
                with self.subTest(cmd=cmd):
                    self.assertNotEqual(p.check("shell", {"command": cmd}).verdict, ALLOW)

    def test_an_ordinary_workspace_file_is_still_fine(self):
        p = self.brave()
        (self.ws / "notes.txt").write_text("hi", encoding="utf-8")
        self.assertEqual(p.check("read_file", {"path": str(self.ws / "notes.txt")}).verdict, ALLOW)


if __name__ == "__main__":
    unittest.main()
