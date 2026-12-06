"""Build 71 security review fixes H1, H2 and H3.

H1: the key folder's spellings are protected by the normal checks (HardDeny.check, hard links), not only under Braveheart.
H2: the package cache spelling is protected even when approval.key does not exist (only origin-*.sealed markers are there).
H3: a device prefix (backslash backslash question mark backslash) gets no path past the Braveheart file guards."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import guard
from trigami.config import RootSpec, Settings, with_braveheart
from trigami.guard import HardDeny, _key_dir_spellings
from trigami.policy import ALLOW, DENY, Policy
from trigami.tools import Toolbox

from .test_policy import fake_which, public_resolver

_REAL_RESOLVE = Path.resolve
BS = chr(92)


class Base(unittest.TestCase):
    redirect = "any"  # "any": every path under the folder is redirected; "existing": only files that exist in the cache; "none"
    pkg_name = None   # what the patched GetCurrentPackageFamilyName helper returns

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
        self.cache = self.local / "Packages" / "X" / "LocalCache" / "Local" / "TrigamiWisdomKey"
        self.cache.mkdir(parents=True)
        for patcher in (mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.local)}),
                        mock.patch.object(guard, "_package_family_name", lambda: self.pkg_name, create=True)):
            patcher.start()
            self.addCleanup(patcher.stop)
        if self.redirect != "none":
            kd, cache, mode = self.key_dir, self.cache, self.redirect

            def fake_resolve(path, strict=False):
                r = _REAL_RESOLVE(path, strict=strict)
                if r != kd and kd in r.parents:
                    moved = cache.joinpath(*r.relative_to(kd).parts)
                    if mode == "any" or moved.exists():
                        return moved
                return r
            patch = mock.patch.object(Path, "resolve", fake_resolve)
            patch.start()
            self.addCleanup(patch.stop)

    def policy(self, kind: str) -> Policy:
        hard = HardDeny.build(self.home)
        if kind == "brave":
            s = with_braveheart(Settings())
        elif kind == "trusted":
            s = Settings(profile="trusted-machine", roots=(RootSpec("*", "rw"),))
        else:
            s = Settings(roots=(RootSpec(str(self.base), "rw"),))
        return Policy(self.ws, settings=s, hard_deny=hard, resolver=public_resolver, which=fake_which)

    def assert_denied_everywhere(self, paths, kinds=("trusted", "safe", "brave")):
        for kind in kinds:
            p = self.policy(kind)
            for path in paths:
                for tool, args in (("read_file", {"path": str(path)}), ("write_file", {"path": str(path), "content": "x"})):
                    with self.subTest(kind=kind, path=str(path), tool=tool):
                        d = p.check(tool, args)
                        self.assertEqual(d.verdict, DENY, d.reason)


class H1Tests(Base):
    pkg_name = None

    def setUp(self):
        super().setUp()
        self.key_file.write_text("not a real key", encoding="utf-8")

    def test_normal_profiles_deny_both_spellings(self):
        paths = [self.key_file, self.cache / "approval.key", self.cache / "origin-1.sealed", self.key_dir / "new.txt"]
        self.assert_denied_everywhere(paths, kinds=("trusted", "safe"))
        for kind in ("trusted", "safe"):
            for path in paths:
                d = self.policy(kind).check("read_file", {"path": str(path)})
                self.assertEqual(d.rule, "hard_deny", f"{kind} {path}")

    def test_hard_deny_check_covers_both_spellings(self):
        hard = HardDeny.build(self.home)
        for target in (self.key_dir, self.key_file, self.cache / "approval.key", self.cache / "origin-1.sealed"):
            for write in (False, True):
                self.assertTrue(hard.check(target, write=write), str(target))

    def test_a_hard_link_to_the_cached_key_is_denied(self):
        (self.cache / "approval.key").write_text("k", encoding="utf-8")
        link = self.ws / "innocent.txt"
        os.link(self.cache / "approval.key", link)
        d = self.policy("trusted").check("read_file", {"path": str(link)})
        self.assertEqual((d.verdict, d.rule), (DENY, "hard_deny"))

    def test_an_ordinary_workspace_file_is_still_fine(self):
        (self.ws / "notes.txt").write_text("hi", encoding="utf-8")
        for kind in ("trusted", "safe"):
            self.assertEqual(self.policy(kind).check("read_file", {"path": str(self.ws / "notes.txt")}).verdict, ALLOW)


class H2MissingKeyFileTests(Base):
    """approval.key does not exist (the key lives in Credential Manager); only origin-1.sealed is in the package cache."""
    redirect = "existing"
    pkg_name = "X"

    def setUp(self):
        super().setUp()
        (self.cache / "origin-1.sealed").write_text("m", encoding="utf-8")
        (self.key_dir / "origin-1.sealed").write_text("m", encoding="utf-8")  # the plain spelling lists the same marker

    def test_the_cache_spelling_is_found_without_approval_key(self):
        got = _key_dir_spellings(self.key_file)
        self.assertIn(self.key_dir, got)
        self.assertIn(self.cache, got)

    def test_markers_are_denied_under_every_profile(self):
        self.assert_denied_everywhere([self.cache / "origin-1.sealed", self.cache / "origin-2.sealed",
                                       self.key_dir / "origin-1.sealed", self.cache / "approval.key"])


class H2NoFamilyNameTests(Base):
    """The package family name is not available. A marker that exists is still found by resolving the folder's entries."""
    redirect = "existing"
    pkg_name = None

    def test_entries_are_resolved(self):
        (self.cache / "origin-1.sealed").write_text("m", encoding="utf-8")
        (self.key_dir / "origin-1.sealed").write_text("m", encoding="utf-8")
        self.assertIn(self.cache, _key_dir_spellings(self.key_file))


class H2PatternOnlyTests(Base):
    """Not recognized as packaged (helper returns None), the cache folder only exists as a Packages folder of another name."""
    redirect = "none"
    pkg_name = None

    def test_the_component_pattern_covers_a_folder_the_policy_did_not_know(self):
        other = self.local / "Packages" / "Y" / "LocalCache" / "Local" / "TrigamiWisdomKey"
        other.mkdir(parents=True)
        (other / "origin-9.sealed").write_text("m", encoding="utf-8")
        self.assert_denied_everywhere([other / "origin-9.sealed", other / "later.txt"])


class H2NotPackagedTests(Base):
    redirect = "none"
    pkg_name = None

    def test_exactly_the_old_spellings(self):
        self.assertEqual(_key_dir_spellings(self.key_file), [self.key_dir])

    def test_unrelated_package_folders_are_not_denied(self):
        other = self.local / "Packages" / "Other" / "LocalCache" / "Local" / "Else"
        other.mkdir(parents=True)
        (other / "f.txt").write_text("x", encoding="utf-8")
        near = self.local / "Packages" / "Other" / "LocalCache" / "Roaming" / "TrigamiWisdomKey"
        near.mkdir(parents=True)
        (near / "f.txt").write_text("x", encoding="utf-8")
        for kind in ("trusted", "safe"):
            for f in (other / "f.txt", near / "f.txt"):
                with self.subTest(kind=kind, f=str(f)):
                    self.assertEqual(self.policy(kind).check("read_file", {"path": str(f)}).verdict, ALLOW)


class H2ResolveFailureTests(Base):
    redirect = "none"

    def test_the_plain_folder_stays_protected_if_the_extra_lookups_fail(self):
        with mock.patch.object(guard, "_key_dir_spellings", side_effect=OSError("boom")):
            hard = HardDeny.build(self.home)
        self.assertTrue(hard.check(self.key_file))


class H3Tests(Base):
    redirect = "none"

    def setUp(self):
        super().setUp()
        self.key_file.write_text("k", encoding="utf-8")
        (self.home / "projects").mkdir()
        (self.home / "projects" / "p.toml").write_text("x", encoding="utf-8")
        (self.home / "remote").mkdir()
        (self.home / "remote" / "hosts.json").write_text("{}", encoding="utf-8")

    def spellings(self, path: Path):
        s = str(path)
        return [BS * 2 + "?" + BS + s, "//?/" + s.replace(BS, "/"), BS * 2 + "." + BS + s]

    def refused(self, p: Policy, raw: str) -> None:
        """Under Braveheart the policy lets file tools through; the toolbox's guard (session.py hands it policy.guard) is the check."""
        self.assertIsNone(p.guard.resolve(raw)[0], raw)
        self.assertIsNone(p.guard.resolve(raw, write=True)[0], raw)
        box = Toolbox(self.ws, guard=p.guard)
        self.assertTrue(box.read_file({"path": raw}).startswith("error: "), raw)
        self.assertTrue(box.write_file({"path": raw, "content": "x"}).startswith("error"), raw)

    def test_device_prefixes_are_refused_under_braveheart(self):
        p = self.policy("brave")
        targets = [self.key_file, self.home / "projects" / "p.toml", self.home / "remote" / "hosts.json",
                   self.home / "fallback.json", self.home / "config.toml"]
        for t in targets:
            for raw in self.spellings(t):
                with self.subTest(raw=raw):
                    self.refused(p, raw)
        self.assertFalse((self.home / "fallback.json").exists())
        self.assertEqual(self.key_file.read_text(encoding="utf-8"), "k")

    def test_unc_device_forms_are_refused(self):
        p = self.policy("brave")
        for raw in (BS * 2 + "?" + BS + "UNC" + BS + "srv" + BS + "share" + BS + "a.txt", "//?/UNC/srv/share/a.txt",
                    BS * 2 + "srv" + BS + "share" + BS + "a.txt"):
            with self.subTest(raw=raw):
                self.refused(p, raw)

    def test_plain_paths_still_work_under_braveheart(self):
        (self.ws / "a.txt").write_text("hi", encoding="utf-8")
        p = self.policy("brave")
        self.assertEqual(p.check("read_file", {"path": str(self.ws / "a.txt")}).verdict, ALLOW)
        self.assertEqual(p.check("write_file", {"path": str(self.ws / "b.txt"), "content": "x"}).verdict, ALLOW)


if __name__ == "__main__":
    unittest.main()
