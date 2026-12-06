"""Build 71 security review finding 1: a configured UNC root (or `*`, or Braveheart) must never let a loopback or administrative-share
UNC spelling reach the local disk past the harness protections. Path resolution only: nothing here touches a network share."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import guard
from trigami.config import RootSpec, Settings, with_braveheart
from trigami.guard import HardDeny, RootSet, resolve_path
from trigami.policy import ALLOW, DENY, Policy
from trigami.tools import Toolbox

from .test_policy import fake_which, public_resolver

B = chr(92)
NT = os.name == "nt"
FAKE_ROOT = B + B + "fileserver.example" + B + "team"


def _identity_resolve(self, strict=False):
    return self


@unittest.skipUnless(NT, "UNC drives exist on Windows")
class UncHardeningTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name).resolve()
        self.home = base / "cfg"
        self.home.mkdir()
        self.ws = base / "ws"
        self.ws.mkdir()
        (self.home / "config.toml").write_text("x")
        local = base / "Local"
        self.keydir = local / "TrigamiWisdomKey"
        self.keydir.mkdir(parents=True)
        (self.keydir / "approval.key").write_text("k")
        env = mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local)})
        env.start()
        self.addCleanup(env.stop)
        self.hard = HardDeny.build(self.home)
        self.computer = os.environ.get("COMPUTERNAME") or "THISPC"

    def policy(self, brave: bool):
        roots = (RootSpec(str(self.ws), "rw"), RootSpec(FAKE_ROOT, "ro")) if brave else \
            (RootSpec("*", "rw"), RootSpec(FAKE_ROOT, "ro"))
        s = with_braveheart(Settings(roots=roots)) if brave else Settings(profile="trusted-machine", roots=roots)
        return Policy(self.ws, settings=s, hard_deny=self.hard, resolver=public_resolver, which=fake_which)

    def spellings(self, target: Path) -> list[str]:
        rel = str(target)[3:]
        out = []
        for host in ("localhost", "127.0.0.1", "127.1", "2130706433", self.computer, "[::1]", "0--1.ipv6-literal.net",
                     "localhost.", "LOCALHOST"):
            out.append(B + B + host + B + "c$" + B + rel)
        out.append("//localhost/c$/" + rel.replace(B, "/"))
        out.append(B + B + "?" + B + "UNC" + B + "localhost" + B + "c$" + B + rel)
        out.append(B + B + "?" + B + str(target))
        out.append(B + B + "." + B + str(target))
        return out

    def test_loopback_and_device_spellings_are_refused_for_key_and_config(self):
        for brave in (False, True):
            p = self.policy(brave)
            for target in (self.keydir / "approval.key", self.home / "config.toml"):
                for raw in self.spellings(target):
                    with self.subTest(brave=brave, raw=raw):
                        self.assertIsNone(p.guard.resolve(raw)[0])
                        self.assertIsNone(p.guard.resolve(raw, write=True)[0])
                        if brave:  # Braveheart: the policy lets file tools through and the toolbox's guard is the check
                            box = Toolbox(self.ws, guard=p.guard)
                            self.assertTrue(box.read_file({"path": raw}).startswith("error"))
                            self.assertTrue(box.write_file({"path": raw, "content": "x"}).startswith("error"))
                        else:
                            for tool, args in (("write_file", {"path": raw, "content": "x"}), ("read_file", {"path": raw})):
                                self.assertEqual(p.check(tool, args).verdict, DENY, tool)

    def test_a_file_under_the_configured_unc_root_is_still_allowed(self):
        with mock.patch.object(Path, "resolve", _identity_resolve):
            for brave in (False, True):
                p = self.policy(brave)
                raw = FAKE_ROOT + B + "docs" + B + "a.txt"
                self.assertEqual(p.check("read_file", {"path": raw}).verdict, ALLOW, brave)

    def test_the_wildcard_and_braveheart_never_take_a_unc_target_outside_a_unc_root(self):
        with mock.patch.object(Path, "resolve", _identity_resolve):
            for brave in (False, True):
                p = self.policy(brave)
                raw = B + B + "otherserver.example" + B + "share" + B + "a.txt"
                self.assertIsNone(p.guard.resolve(raw)[0], brave)
                if not brave:
                    self.assertEqual(p.check("read_file", {"path": raw}).verdict, DENY)

    def test_an_admin_share_on_another_host_is_refused_unless_a_root_is_exactly_that_share(self):
        with mock.patch.object(Path, "resolve", _identity_resolve):
            p = self.policy(False)
            raw = FAKE_ROOT.replace("team", "c$") + B + "x.txt"
            self.assertEqual(p.check("read_file", {"path": raw}).verdict, DENY)
            exact = B + B + "fileserver.example" + B + "d$"
            rs = RootSet([(exact, "ro")])
            self.assertEqual(guard.unc_refusal(exact + B + "x", rs), "")
            self.assertTrue(guard.unc_refusal(exact + B + "x", RootSet([(FAKE_ROOT, "ro")])))
            # a loopback host is refused even when a root is exactly that share
            lb = B + B + "localhost" + B + "c$"
            self.assertTrue(guard.unc_refusal(lb + B + "x", RootSet([(lb, "rw")])))

    def test_resolve_path_refuses_device_text_even_when_unc_is_allowed(self):
        for raw in (B + B + "?" + B + "UNC" + B + "host" + B + "share" + B + "x", B + B + "." + B + "C:" + B + "x",
                    "//?/UNC/host/share/x"):
            target, why = resolve_path(self.ws, raw, allow_unc=True)
            self.assertIsNone(target, raw)
            self.assertIn("UNC", why)

    def test_loopback_host_forms(self):
        for h in ("localhost", "LocalHost.", "127.0.0.1", "127.9.9.9", "127.1", "2130706433", "0.0.0.0", "::1", "[::1]",
                  "0--1.ipv6-literal.net", "0--ffff-127.0.0.1.ipv6-literal.net", ".", "?", "", self.computer):
            self.assertTrue(guard._is_loopback_host(h), h)
        with mock.patch.object(guard, "_OWN_ADDRS", frozenset()):  # this machine's real LAN address might be 10.0.0.5
            for h in ("fileserver.example", "10.0.0.5", "nas"):
                self.assertFalse(guard._is_loopback_host(h), h)

    def test_this_machines_qualified_name_and_own_addresses_are_refused(self):
        """Second security recheck: DEVBOX.local, devbox.lan, or the machine's own LAN address name the local disk too."""
        own = frozenset({guard.ipaddress.ip_address("10.0.0.42"), guard.ipaddress.ip_address("fd00::42")})
        with mock.patch.object(guard, "_OWN_ADDRS", own):
            for h in (self.computer + ".local", self.computer.lower() + ".lan", self.computer.upper() + ".example.com.",
                      "10.0.0.42", "[fd00::42]", "fd00--42.ipv6-literal.net", "0--ffff-10.0.0.42.ipv6-literal.net"):
                self.assertTrue(guard._is_loopback_host(h), h)
            self.assertFalse(guard._is_loopback_host("10.0.0.43"))
            raw = B + B + "10.0.0.42" + B + "Users" + B + "x.txt"
            self.assertTrue(guard.unc_refusal(raw, RootSet([(B + B + "10.0.0.42" + B + "Users", "rw")])))

    def test_webdav_host_forms_are_refused(self):
        for h in ("localhost@80", "localhost@SSL", "localhost@SSL@443", "fileserver.example@SSL"):
            self.assertTrue(guard._is_loopback_host(h), h)
            self.assertTrue(guard.unc_refusal(B + B + h + B + "DavWWWRoot" + B + "x", RootSet([(FAKE_ROOT, "ro")])), h)

    def test_a_failed_own_address_lookup_refuses_nothing_extra_and_does_not_raise(self):
        with mock.patch.object(guard, "_OWN_ADDRS", None), mock.patch("socket.getaddrinfo", side_effect=OSError("no")):
            self.assertEqual(guard._own_addresses(), frozenset())
            self.assertTrue(guard._is_loopback_host("127.0.0.1"))
            self.assertTrue(guard._is_loopback_host(self.computer))
            self.assertFalse(guard._is_loopback_host("10.0.0.5"))


if __name__ == "__main__":
    unittest.main()
