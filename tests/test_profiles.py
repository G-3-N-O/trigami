"""Profiles, allowed roots, per-project policy, braveheart, hard-deny, audit, remote."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import cli
from trigami.audit import AuditLog, redact, summarize_args
from trigami.config import (
    AUTO_TOOLS, BRAVEHEART_PHRASE, ConfigError, RootSpec, Settings, auto_allow_flags, banner_lines,
    check_config_outside_roots, config_home, dump_toml, ensure_remote_safe, load_settings, project_key,
    project_policy_path, remote_problems, save_settings, with_braveheart,
)
from trigami.executor import Executor
from trigami.guard import HardDeny
from trigami.policy import ALLOW, CONFIRM, DENY, Policy
from trigami.tools import Toolbox

from .stub_server import OPENAI_PATH, StubServer, oa_calls, oa_text
from .test_policy import make_link, public_resolver



from dataclasses import replace as _dc_replace
_real_braveheart = with_braveheart


def with_braveheart(settings):
    """Every toggle on, the old way: rules, locks and the OS sandbox setting stay as they were. The real
    Braveheart (no rules at all) is _real_braveheart; tests/test_braveheart.py covers it."""
    return _dc_replace(_real_braveheart(settings), braveheart=False, sandbox="on")


def local_resolver(host, port, proto=0):
    return [(2, 1, 6, "", ("127.0.0.1", port))]


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.ws = self.base / "ws"
        self.ws.mkdir()
        (self.ws / "a.txt").write_text("hello")
        self.home = self.base / "cfg"  # the harness config dir, outside every root
        self.home.mkdir()
        self.hard = HardDeny.build(self.home)

    def policy(self, settings=None, **kw):
        kw.setdefault("resolver", public_resolver)
        return Policy(self.ws, settings=settings or Settings(), hard_deny=self.hard, **kw)

    def v(self, policy, tool, **args):
        return policy.check(tool, args).verdict


class RootTests(Base):
    def setUp(self):
        super().setUp()
        self.ro = self.base / "ro"
        self.ro.mkdir()
        (self.ro / "r.txt").write_text("r")
        self.other = self.base / "other"
        self.other.mkdir()

    def test_ro_root_reads_but_cannot_write(self):
        p = self.policy(roots=[(self.ws, "rw"), (self.ro, "ro")])
        self.assertEqual(self.v(p, "read_file", path=str(self.ro / "r.txt")), ALLOW)
        self.assertEqual(self.v(p, "write_file", path=str(self.ro / "new.txt"), content="x"), DENY)
        self.assertEqual(self.v(p, "write_file", path="new.txt", content="x"), ALLOW)

    def test_outside_every_root_denied(self):
        p = self.policy(roots=[(self.ws, "rw"), (self.ro, "ro")])
        self.assertEqual(self.v(p, "read_file", path=str(self.other / "x")), DENY)
        self.assertEqual(self.v(p, "read_file", path="../other/x"), DENY)

    def test_longest_prefix_decides_on_nesting(self):
        (self.ro / "rwsub").mkdir()
        p = self.policy(roots=[(self.ro, "ro"), (self.ro / "rwsub", "rw")])
        self.assertEqual(self.v(p, "write_file", path=str(self.ro / "rwsub" / "x.txt"), content="x"), ALLOW)
        self.assertEqual(self.v(p, "write_file", path=str(self.ro / "x.txt"), content="x"), DENY)
        # and the other way around: ro nested inside rw
        (self.ws / "frozen").mkdir()
        p2 = self.policy(roots=[(self.ws, "rw"), (self.ws / "frozen", "ro")])
        self.assertEqual(self.v(p2, "write_file", path="frozen/x.txt", content="x"), DENY)
        self.assertEqual(self.v(p2, "write_file", path="x.txt", content="x"), ALLOW)

    def test_link_out_of_ro_root_does_not_escape(self):
        link = self.ro / "out"
        if not make_link(link, self.other):
            self.skipTest("cannot create a symlink or junction here")
        (self.other / "o.txt").write_text("o")
        p = self.policy(roots=[(self.ws, "rw"), (self.ro, "ro")])
        # the link resolves to `other`, which is in no root at all
        self.assertEqual(self.v(p, "read_file", path=str(link / "o.txt")), DENY)
        self.assertEqual(self.v(p, "write_file", path=str(link / "n.txt"), content="x"), DENY)
        tb = Toolbox(self.ws, guard=p.guard)
        self.assertTrue(tb.write_file({"path": str(link / "n.txt"), "content": "x"}).startswith("error"))
        self.assertFalse((self.other / "n.txt").exists())

    def test_link_from_rw_root_into_ro_root_cannot_write(self):
        link = self.ws / "toro"
        if not make_link(link, self.ro):
            self.skipTest("cannot create a symlink or junction here")
        p = self.policy(roots=[(self.ws, "rw"), (self.ro, "ro")])
        self.assertEqual(self.v(p, "write_file", path="toro/n.txt", content="x"), DENY)
        self.assertEqual(self.v(p, "read_file", path="toro/r.txt"), ALLOW)

    def test_existing_jail_checks_hold_per_root(self):
        p = self.policy(roots=[(self.ws, "rw")])
        for bad in ["..\\x" if os.name == "nt" else "../x", "//server/share/x"]:
            self.assertEqual(self.v(p, "read_file", path=bad), DENY)
        if os.name == "nt":
            for bad in ["C:foo", "a.txt:stream", "CON", "\\\\?\\C:\\x"]:
                self.assertEqual(self.v(p, "read_file", path=bad), DENY, bad)

    def test_shell_args_use_all_roots_for_reading(self):
        p = self.policy(roots=[(self.ws, "rw"), (self.ro, "ro")])
        self.assertEqual(self.v(p, "shell", command=f"cat {self.ro / 'r.txt'}"), ALLOW)
        self.assertEqual(self.v(p, "shell", command=f"cat {self.other}"), CONFIRM)

    def test_wildcard_needs_trusted_machine(self):
        with self.assertRaises(ConfigError):
            Settings.from_dict({"roots": [{"path": "*", "mode": "rw"}]})
        s = Settings.from_dict({"profile": "trusted-machine", "roots": [{"path": "*", "mode": "ro"}]})
        p = self.policy(s)
        self.assertEqual(self.v(p, "read_file", path=str(self.other / "x.txt")), ALLOW)
        self.assertEqual(self.v(p, "write_file", path=str(self.other / "x.txt"), content="x"), DENY)
        with self.assertRaises(ValueError):
            Policy(self.ws, roots=[("*", "rw")], hard_deny=self.hard)  # safe profile

    def test_specific_root_beats_wildcard(self):
        s = Settings.from_dict({"profile": "trusted-machine", "roots": [
            {"path": "*", "mode": "rw"}, {"path": str(self.ro), "mode": "ro"}]})
        p = self.policy(s)
        self.assertEqual(self.v(p, "write_file", path=str(self.ro / "x.txt"), content="x"), DENY)
        self.assertEqual(self.v(p, "write_file", path=str(self.other / "x.txt"), content="x"), ALLOW)


class ProfileTests(Base):
    def test_safe_is_today(self):
        p = self.policy()
        self.assertEqual(self.v(p, "write_file", path="a.txt", content="x"), CONFIRM)
        self.assertEqual(self.v(p, "shell", command="rm foo"), CONFIRM)
        self.assertEqual(self.v(p, "read_file", path=".env"), CONFIRM)
        self.assertEqual(self.v(p, "fetch_url", url="http://example.com/"), ALLOW)

    def test_trusted_machine_turns_confirm_into_allow(self):
        p = self.policy(Settings(profile="trusted-machine"))
        for tool, args in [
            ("write_file", {"path": "a.txt", "content": "x"}),
            ("shell", {"command": "rm foo"}),
            ("read_file", {"path": ".env"}),
        ]:
            d = p.check(tool, args)
            self.assertEqual((d.verdict, d.auto_allowed), (ALLOW, True), tool)

    def test_per_tool_auto_allow(self):
        p = self.policy(Settings(auto_allow=frozenset({"write_file"})))
        self.assertEqual(self.v(p, "write_file", path="a.txt", content="x"), ALLOW)
        self.assertEqual(self.v(p, "shell", command="rm foo"), CONFIRM)

    def test_destructive_and_huge_still_denied_in_trusted_machine(self):
        p = self.policy(Settings(profile="trusted-machine"))
        self.assertEqual(self.v(p, "shell", command="rm -rf /"), DENY)
        self.assertEqual(self.v(p, "write_file", path="big.txt", content="x" * 2_000_000), DENY)

    def test_shell_modes(self):
        self.assertEqual(self.v(self.policy(Settings(shell="allowlist")), "shell", command="ls"), ALLOW)
        ask = self.policy(Settings(shell="ask"))
        self.assertEqual(self.v(ask, "shell", command="ls"), CONFIRM)
        allow = self.policy(Settings(shell="allow-all"))
        d = allow.check("shell", {"command": "echo hi > out.txt"})
        self.assertEqual((d.verdict, d.auto_allowed), (ALLOW, True))
        self.assertEqual(self.v(allow, "write_file", path="a.txt", content="x"), CONFIRM)  # only shell

    def test_web_modes(self):
        self.assertEqual(self.v(self.policy(Settings(web="ask")), "fetch_url", url="http://example.com/"), CONFIRM)
        broken = Policy(self.ws, settings=Settings(), hard_deny=self.hard, resolver=lambda *a, **k: (_ for _ in ()).throw(OSError()))
        self.assertEqual(self.v(broken, "fetch_url", url="http://nowhere.invalid/"), CONFIRM)
        broken_all = Policy(self.ws, settings=Settings(web="allow-all"), hard_deny=self.hard,
                            resolver=lambda *a, **k: (_ for _ in ()).throw(OSError()))
        self.assertEqual(self.v(broken_all, "fetch_url", url="http://nowhere.invalid/"), ALLOW)

    def test_local_network_toggle(self):
        ask = self.policy(resolver=local_resolver)
        self.assertEqual(self.v(ask, "fetch_url", url="http://box.lan/"), CONFIRM)
        allow = self.policy(Settings(local_network="allow"), resolver=local_resolver)
        d = allow.check("fetch_url", {"url": "http://box.lan/"})
        self.assertEqual((d.verdict, d.auto_allowed), (ALLOW, True))
        # web=allow-all does not open the local network by itself
        web = self.policy(Settings(web="allow-all"), resolver=local_resolver)
        self.assertEqual(self.v(web, "fetch_url", url="http://box.lan/"), CONFIRM)

    def test_methods_default_get_only(self):
        p = self.policy()
        self.assertEqual(self.v(p, "fetch_url", url="http://example.com/", method="POST", body="x"), DENY)
        self.assertEqual(self.v(p, "fetch_url", url="http://example.com/", method="HEAD"), DENY)
        self.assertEqual(self.v(p, "fetch_url", url="http://example.com/", method="GET"), ALLOW)
        self.assertEqual(self.v(p, "fetch_url", url="http://example.com/", body="x"), DENY)  # body needs non-GET
        self.assertEqual(self.v(p, "fetch_url", url="http://example.com/", method="TRACE"), DENY)

    def test_methods_ask_and_allow(self):
        ask = self.policy(Settings(web_methods="ask"))
        self.assertEqual(self.v(ask, "fetch_url", url="http://example.com/", method="POST", body="x"), CONFIRM)
        allow = self.policy(Settings(web_methods="allow"))
        d = allow.check("fetch_url", {"url": "http://example.com/", "method": "post", "body": "x"})
        self.assertEqual((d.verdict, d.auto_allowed), (ALLOW, True))
        self.assertEqual(self.v(allow, "fetch_url", url="http://example.com/", method="POST", body="x" * 2_000_000), DENY)

    def test_mcp_schema(self):
        s = Settings.from_dict({"mcp_default": "ask", "mcp": {"files": "allow"}})
        p = self.policy(s)
        self.assertEqual(p.mcp_verdict("files"), ALLOW)
        self.assertEqual(p.mcp_verdict("other"), CONFIRM)
        with self.assertRaises(ConfigError):
            Settings.from_dict({"mcp": {"x": "yes"}})

    def test_escalation_schema_only(self):
        self.assertFalse(Settings().escalation)
        self.assertTrue(Settings.from_dict({"escalation": True}).escalation)
        with self.assertRaises(ConfigError):
            Settings.from_dict({"escalation": "on"})

    def test_bad_values_rejected(self):
        for bad in [{"shell": "yolo"}, {"profile": "wild"}, {"web": 1}, {"nonsense": 1},
                    {"auto_allow": {"shell": "yes"}}, {"auto_allow": {"rm": True}},
                    {"roots": [{"path": "relative/dir", "mode": "rw"}]},
                    {"roots": [{"path": str(Path.cwd()), "mode": "rwx"}]}]:
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                Settings.from_dict(bad)


class FetchMethodToolTests(Base):
    @classmethod
    def setUpClass(cls):
        cls.stub = StubServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.stub.stop()

    def test_post_runs_only_when_enabled(self):
        self.stub.queue("/post", {"ok": True})
        off = Toolbox(self.ws, trust_env=False)
        self.assertNotIn("method", off.specs["fetch_url"].parameters["properties"])
        self.assertTrue(off.fetch_url({"url": f"{self.stub.url}/post", "method": "POST"}).startswith("error"))
        on = Toolbox(self.ws, trust_env=False, allow_methods=True)
        self.assertIn("method", on.specs["fetch_url"].parameters["properties"])
        pol = self.policy(Settings(web_methods="allow", local_network="allow"))
        ex = Executor(pol, on)
        res = ex.run("fetch_url", {"url": f"{self.stub.url}/post", "method": "POST", "body": json.dumps({"a": 1})})
        self.assertEqual(res.status, "ok", res.text)
        self.assertIn("HTTP 200", res.text)
        self.assertEqual(self.stub.requests[-1]["body"], {"a": 1})

    def policy(self, settings):
        # real resolver: the stub is on loopback, so local_network must be allowed
        return Policy(self.ws, settings=settings, hard_deny=self.hard)


class ProjectPolicyTests(Base):
    def test_project_overrides_global(self):
        (self.home / "config.toml").write_text(
            'shell = "ask"\nweb = "ask"\n[auto_allow]\nshell = true\n', encoding="utf-8")
        pp = project_policy_path(self.ws, self.home)
        pp.parent.mkdir(parents=True)
        pp.write_text('shell = "allow-all"\n[auto_allow]\nwrite_file = true\n', encoding="utf-8")
        s = load_settings(self.ws, self.home)
        self.assertEqual(s.shell, "allow-all")  # project wins
        self.assertEqual(s.web, "ask")  # global default kept
        self.assertEqual(s.auto_allow, frozenset({"shell", "write_file"}))  # tables overlay

    def test_each_project_has_its_own_file(self):
        other = self.base / "other-project"
        other.mkdir()
        self.assertNotEqual(project_key(self.ws), project_key(other))
        self.assertEqual(project_key(self.ws), project_key(str(self.ws) + os.sep + "."))
        self.assertEqual(project_policy_path(self.ws, self.home).parent, self.home / "projects")
        pp = project_policy_path(self.ws, self.home)
        pp.parent.mkdir(parents=True)
        pp.write_text('shell = "allow-all"\n', encoding="utf-8")
        self.assertEqual(load_settings(other, self.home).shell, "allowlist")

    def test_missing_files_mean_safe_defaults(self):
        self.assertEqual(load_settings(self.ws, self.home), Settings())

    def test_bad_file_is_an_error_not_a_default(self):
        (self.home / "config.toml").write_text("shell = [\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_settings(self.ws, self.home)

    def test_save_and_reload_round_trip(self):
        s = Settings(
            profile="trusted-machine", shell="ask", web="allow-all", web_methods="ask",
            local_network="allow", mcp_default="allow", mcp=(("srv", "ask"),), escalation=True,
            auto_allow=frozenset({"shell"}), remote=True, remote_allow_auto=True,
            roots=(RootSpec(str(self.ws), "rw"), RootSpec("*", "ro")),
        )
        path = project_policy_path(self.ws, self.home)
        save_settings(path, s)
        self.assertEqual(load_settings(self.ws, self.home), s)
        self.assertNotIn("braveheart", path.read_text(encoding="utf-8"))

    def test_saving_never_writes_braveheart(self):
        path = project_policy_path(self.ws, self.home)
        save_settings(path, with_braveheart(Settings()))
        self.assertNotIn("braveheart", path.read_text(encoding="utf-8"))
        self.assertFalse(load_settings(self.ws, self.home).braveheart)

    def test_settings_are_frozen_and_loaded_once(self):
        pp = project_policy_path(self.ws, self.home)
        save_settings(pp, Settings())
        s = load_settings(self.ws, self.home)
        p = self.policy(s)
        save_settings(pp, Settings(shell="allow-all", profile="trusted-machine"))  # changed mid-run
        self.assertEqual(self.v(p, "shell", command="rm foo"), CONFIRM)  # policy did not notice
        with self.assertRaises(Exception):
            s.shell = "allow-all"  # frozen

    def test_config_dir_must_not_overlap_a_root(self):
        check_config_outside_roots(self.home, [self.ws, "*"])
        with self.assertRaises(ConfigError):
            check_config_outside_roots(self.home, [self.base])  # contains the config dir
        with self.assertRaises(ConfigError):
            check_config_outside_roots(self.home, [self.home / "projects"])  # inside it

    def test_config_home_env_override(self):
        with mock.patch.dict(os.environ, {"TRIGAMI_HOME": str(self.home)}):
            self.assertEqual(config_home(), self.home)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TRIGAMI_HOME", None)
            self.assertEqual(config_home(), Path.home() / ".trigami")


class HardDenyTests(Base):
    def setUp(self):
        super().setUp()
        (self.home / "projects").mkdir()
        self.pp = self.home / "projects" / "abc.toml"
        self.pp.write_text('shell = "ask"\n', encoding="utf-8")
        self.cfg = self.home / "config.toml"
        self.cfg.write_text("", encoding="utf-8")
        self.audit = self.home / "audit.jsonl"
        self.audit.write_text("", encoding="utf-8")
        self.ledger = self.home / "spend_ledger.json"
        self.ledger.write_text("{}", encoding="utf-8")
        self.homeenv = self.home / ".env"
        self.homeenv.write_text("K=1", encoding="utf-8")
        self.registry = self.base / "reg" / "models.toml"
        self.registry.parent.mkdir()
        self.registry.write_text("x", encoding="utf-8")
        self.registry_env = self.registry.parent / ".env.local"
        self.registry_env.write_text("K=1", encoding="utf-8")
        self.hard = HardDeny.build(self.home, registry_path=self.registry)

    def protected(self):
        return [self.pp, self.cfg, self.audit, self.ledger, self.homeenv, self.registry, self.registry_env]

    def profiles(self):
        yield "safe", Settings()
        yield "trusted", Settings(profile="trusted-machine")
        yield "braveheart", with_braveheart(Settings())
        yield "star", Settings.from_dict({"profile": "trusted-machine", "roots": [{"path": "*", "mode": "rw"}]})

    def test_every_profile_denies_read_and_write(self):
        for name, s in self.profiles():
            p = self.policy(s)
            for f in self.protected():
                with self.subTest(profile=name, file=f.name):
                    self.assertEqual(self.v(p, "read_file", path=str(f)), DENY)
                    self.assertEqual(self.v(p, "write_file", path=str(f), content="x"), DENY)

    def test_deny_beats_a_root_that_contains_the_config_dir(self):
        s = Settings.from_dict({"roots": [{"path": str(self.base), "mode": "rw"}]})
        p = self.policy(s)
        self.assertEqual(self.v(p, "write_file", path=str(self.cfg), content="x"), DENY)
        self.assertEqual(self.v(p, "read_file", path=str(self.pp)), DENY)

    def test_new_file_inside_config_dir_denied(self):
        p = self.policy(with_braveheart(Settings()))
        self.assertEqual(self.v(p, "write_file", path=str(self.home / "projects" / "new.toml"), content="x"), DENY)

    def test_case_insensitive_on_windows(self):
        if os.name != "nt":
            self.skipTest("case-insensitive file systems only")
        p = self.policy(with_braveheart(Settings()))
        self.assertEqual(self.v(p, "read_file", path=str(self.cfg).upper()), DENY)

    def test_symlink_or_junction_to_config_dir_denied(self):
        link = self.ws / "sneaky"
        if not make_link(link, self.home):
            self.skipTest("cannot create a symlink or junction here")
        for name, s in self.profiles():
            p = self.policy(s)
            with self.subTest(profile=name):
                self.assertEqual(self.v(p, "read_file", path="sneaky/config.toml"), DENY)
                self.assertEqual(self.v(p, "write_file", path="sneaky/projects/abc.toml", content="x"), DENY)
        tb = Toolbox(self.ws, guard=self.policy(with_braveheart(Settings())).guard)
        self.assertTrue(tb.read_file({"path": "sneaky/config.toml"}).startswith("error"))
        self.assertEqual(self.pp.read_text(encoding="utf-8"), 'shell = "ask"\n')

    def test_toolbox_enforces_hard_deny_itself(self):
        tb = Toolbox(self.ws, guard=self.policy(with_braveheart(Settings())).guard)
        self.assertTrue(tb.read_file({"path": str(self.cfg)}).startswith("error"))
        self.assertTrue(tb.write_file({"path": str(self.pp), "content": "shell = 'allow-all'"}).startswith("error"))
        self.assertEqual(self.pp.read_text(encoding="utf-8"), 'shell = "ask"\n')

    def test_workspace_env_file_is_not_hard_denied(self):
        # Only the harness's own .env files are protected; a project's .env is a normal confirm.
        (self.ws / ".env").write_text("A=1", encoding="utf-8")
        self.assertEqual(self.v(self.policy(), "read_file", path=".env"), CONFIRM)

    def test_shell_naming_a_protected_path_stays_confirm_everywhere(self):
        cmds = [
            f"cat {self.cfg}",
            f"cat {str(self.cfg).replace(chr(92), '/')}",
            f'type "{self.pp}"',
            f"echo hi > {self.audit}",
            f"cat {str(self.registry).upper()}",
            "cat ~/.trigami/config.toml",
        ]
        for name, s in self.profiles():
            p = self.policy(s)
            for c in cmds:
                with self.subTest(profile=name, cmd=c):
                    d = p.check("shell", {"command": c})
                    self.assertEqual(d.verdict, CONFIRM)
                    self.assertFalse(d.auto_allowed)
        self.assertEqual(self.v(self.policy(Settings(shell="allow-all")), "shell", command=f"cat {self.cfg}"), CONFIRM)

    def test_shell_destructive_list_still_denies_first(self):
        p = self.policy(with_braveheart(Settings()))
        self.assertEqual(self.v(p, "shell", command=f"rm -rf / {self.cfg}"), DENY)


class BraveheartTests(Base):
    def test_sets_every_toggle(self):
        s = _real_braveheart(Settings())
        self.assertTrue(s.braveheart)
        self.assertEqual((s.profile, s.shell, s.web, s.web_methods, s.local_network, s.mcp_default),
                         ("trusted-machine", "allow-all", "allow-all", "allow", "allow", "allow"))
        self.assertEqual(s.auto_allow, frozenset(AUTO_TOOLS))
        self.assertTrue(s.escalation)
        self.assertIn(RootSpec("*", "rw"), s.roots)
        self.assertEqual(s.sandbox, "off")

    def test_allows_everything_including_what_used_to_be_denied(self):
        (self.home / "config.toml").write_text("", encoding="utf-8")
        p = self.policy(_real_braveheart(Settings()), resolver=local_resolver)
        self.assertEqual(self.v(p, "write_file", path="a.txt", content="x"), ALLOW)
        self.assertEqual(self.v(p, "shell", command="echo hi > f.txt"), ALLOW)
        self.assertEqual(self.v(p, "fetch_url", url="http://box.lan/", method="POST", body="x"), ALLOW)
        # build 33: the config home's settings files (the API cap, the page token) stay out of reach even now
        self.assertEqual(self.v(p, "write_file", path=str(self.home / "config.toml"), content="x"), DENY)
        # build 84: a command that wipes a drive stays blocked by the protect line "Block commands that wipe a drive"; with it off it runs
        self.assertEqual(self.v(p, "shell", command="rm -rf /"), DENY)
        off = self.policy(_real_braveheart(Settings(), frozenset()), resolver=local_resolver)
        self.assertEqual(self.v(off, "shell", command="rm -rf /"), ALLOW)
        self.assertEqual(self.v(off, "write_file", path=str(self.home / "config.toml"), content="x"), ALLOW)
        self.assertEqual(self.v(p, "shell", command="type " + str(self.home / "audit.jsonl")), ALLOW)
        self.assertEqual(self.v(p, "nope", x=1), DENY)  # an unknown tool has nothing to run

    def test_global_file_line_turns_it_on_and_off(self):
        (self.home / "config.toml").write_text("braveheart = true\n", encoding="utf-8")
        s = load_settings(self.ws, self.home)
        self.assertTrue(s.braveheart)
        self.assertEqual(s.sandbox, "off")
        (self.home / "config.toml").write_text('braveheart = false\nshell = "ask"\n', encoding="utf-8")
        s = load_settings(self.ws, self.home)
        self.assertFalse(s.braveheart)
        self.assertEqual((s.shell, s.sandbox), ("ask", "on"))
        (self.home / "config.toml").write_text('braveheart = "yes"\n', encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_settings(self.ws, self.home)

    def test_a_project_file_cannot_carry_it(self):
        pp = project_policy_path(self.ws, self.home)
        pp.parent.mkdir(parents=True, exist_ok=True)
        pp.write_text("braveheart = true\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_settings(self.ws, self.home)
        with self.assertRaises(ConfigError):
            Settings.from_dict({"braveheart": True})

    def test_off_restores_the_settings_underneath(self):
        base = Settings(shell="ask", web="ask", sandbox="on")
        on = _real_braveheart(base)
        self.assertEqual((on.shell, on.sandbox), ("allow-all", "off"))
        self.assertEqual((base.shell, base.web, base.sandbox), ("ask", "ask", "on"))  # frozen: the base is untouched

    def test_not_from_environment(self):
        with mock.patch.dict(os.environ, {"BRAVEHEART": "1", "TRIGAMI_BRAVEHEART": "1"}):
            self.assertFalse(load_settings(self.ws, self.home).braveheart)

    def test_example_and_default_configs_never_contain_it(self):
        repo = Path(__file__).resolve().parent.parent
        self.assertNotIn("braveheart", (repo / "models.example.toml").read_text(encoding="utf-8").lower())
        self.assertNotIn("braveheart", dump_toml(Settings()).lower())

    def test_banner(self):
        self.assertEqual(banner_lines(Settings()), [])
        text = " ".join(banner_lines(_real_braveheart(Settings())))
        self.assertIn("BRAVEHEART IS ON", text)
        self.assertIn("AUTO-ALLOW", " ".join(banner_lines(Settings(auto_allow=frozenset({"shell"})))))
        self.assertIn("auto-allow shell", auto_allow_flags(Settings(auto_allow=frozenset({"shell"}))))
        buf = io.StringIO()
        cli.print_banner(_real_braveheart(Settings()), buf)
        self.assertIn("BRAVEHEART IS ON", buf.getvalue())
        self.assertNotIn("\x1b", buf.getvalue())  # not a tty: plain

        class Tty(io.StringIO):
            def isatty(self):
                return True

        tty = Tty()
        cli.print_banner(Settings(profile="trusted-machine"), tty)
        self.assertIn("\x1b[1;97;41m", tty.getvalue())  # red background

    def test_warning_function_takes_no_arguments(self):
        self.assertTrue(BRAVEHEART_PHRASE)
        self.assertEqual(cli.warn_braveheart.__defaults__, None)  # takes no arguments


class CliTests(Base):
    def setUp(self):
        super().setUp()
        self.stub = StubServer().start()
        self.addCleanup(self.stub.stop)
        self.models = self.base / "models.toml"
        self.models.write_text(f'[models.s]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\n', encoding="utf-8")
        env = mock.patch.dict(os.environ, {"TRIGAMI_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)

    def run_cli(self, *argv, prompt=None, confirm=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--models", str(self.models), "--workspace", str(self.ws), *argv],
                            confirm=confirm or (lambda t, a, r: False), trust_env=False,
                            braveheart_prompt=prompt or (lambda: ""))
        return code, out.getvalue(), err.getvalue()

    def test_braveheart_wrong_phrase_refused_and_nothing_runs(self):
        for typed in ["", "yes", BRAVEHEART_PHRASE.lower(), BRAVEHEART_PHRASE + " ", " " + BRAVEHEART_PHRASE]:
            with self.subTest(typed=typed):
                code, _, err = self.run_cli("--braveheart", "--model", "s", "go", prompt=lambda t=typed: t)
                self.assertEqual(code, 2)
                self.assertIn("NOT on", err)
        self.assertEqual(self.stub.requests, [])

    def test_braveheart_default_prompt_is_one_plain_warning(self):
        buf = io.StringIO()
        with mock.patch("sys.stderr", buf):
            self.assertEqual(cli.warn_braveheart(), BRAVEHEART_PHRASE)  # no typing: the flag is the consent
        self.assertIn("BRAVEHEART", buf.getvalue())

    def test_braveheart_right_phrase_runs_with_banner_and_audit(self):
        self.stub.queue(OPENAI_PATH,
                        oa_calls(("c0", "read_file", {"path": "a.txt"}),  # read first (build 27)
                                 ("c1", "write_file", {"path": "a.txt", "content": "changed"})), oa_text("done"))
        asked = []
        code, out, err = self.run_cli("--braveheart", "--quiet", "--model", "s", "go",
                                      prompt=lambda: BRAVEHEART_PHRASE,
                                      confirm=lambda t, a, r: asked.append(t) or False)
        self.assertEqual(code, 0, err)
        self.assertEqual(asked, [])  # never asked
        self.assertEqual((self.ws / "a.txt").read_text(), "changed")
        self.assertIn("BRAVEHEART IS ON", err)  # banner shown even with --quiet
        entries = [e for e in (json.loads(line) for line in (self.home / "audit.jsonl").read_text().splitlines()) if e["tool"] not in ("gate", "finish_level", "fresh_eyes")]  # build 96, 2.1.4, fresh eyes on: rows about the run, not tool calls
        self.assertEqual([e["tool"] for e in entries], ["read_file", "write_file"])
        self.assertTrue(all(e["auto_allowed"] and e["braveheart"] for e in entries))
        self.assertNotIn("changed", json.dumps(entries[1]))  # content is never logged

    def test_prompt_called_once_and_only_with_flag(self):
        calls = []
        self.run_cli("--model", "s", "--max-steps", "0", "t", prompt=lambda: calls.append(1) or "")
        self.assertEqual(calls, [])
        self.run_cli("--braveheart", "--model", "s", "--max-steps", "0", "t",
                     prompt=lambda: calls.append(1) or BRAVEHEART_PHRASE)
        self.assertEqual(calls, [1])

    def test_no_banner_by_default(self):
        _, _, err = self.run_cli("--model", "s", "--max-steps", "0", "t")
        self.assertNotIn("ON", err)

    def test_banner_for_project_auto_allow(self):
        save_settings(project_policy_path(self.ws, self.home), Settings(auto_allow=frozenset({"shell"})))
        _, _, err = self.run_cli("--model", "s", "--max-steps", "0", "t")
        self.assertIn("AUTO-ALLOW IS ON", err)

    def test_braveheart_lets_the_model_write_anywhere_but_still_audits(self):
        pp = self.base / "anywhere.toml"  # outside the config home (build 84: every file inside it is protected under Braveheart)
        pp.write_text("x = 1", encoding="utf-8")
        self.stub.queue(OPENAI_PATH,
                        oa_calls(("c0", "read_file", {"path": str(pp)}),  # read first (build 27)
                                 ("c1", "write_file", {"path": str(pp), "content": 'shell = "allow-all"'})),
                        oa_text("done"))
        code, _, err = self.run_cli("--braveheart", "--model", "s", "go", prompt=lambda: BRAVEHEART_PHRASE)
        self.assertEqual(code, 0, err)
        self.assertEqual(pp.read_text(encoding="utf-8"), 'shell = "allow-all"')
        entries = [e for e in (json.loads(line) for line in (self.home / "audit.jsonl").read_text().splitlines()) if e["tool"] != "gate"]  # build 96: the end-holds skip row is a gate row, not a tool call
        self.assertEqual([e["verdict"] for e in entries], ["allow", "allow"])  # the read, then the write
        self.assertTrue(all(e["braveheart"] for e in entries))

    def test_root_flag_and_profile_flag(self):
        code, _, err = self.run_cli("--root", "*=rw", "--model", "s", "t")
        self.assertEqual(code, 2)  # '*' needs trusted-machine
        code, _, err = self.run_cli("--root", "nonsense", "--model", "s", "t")
        self.assertEqual(code, 2)
        code, _, err = self.run_cli("--profile", "trusted-machine", "--root", "*=ro", "--model", "s",
                                    "--max-steps", "0", "t")
        self.assertIn("AUTO-ALLOW IS ON", err)

    def test_config_inside_a_root_refuses_to_start(self):
        code, _, err = self.run_cli("--root", f"{self.base}=rw", "--model", "s", "t")
        self.assertEqual(code, 2)
        self.assertIn("config directory", err)

    def test_remote_with_auto_allow_refuses_to_start(self):
        save_settings(project_policy_path(self.ws, self.home), Settings(remote=True, shell="allow-all"))
        code, _, err = self.run_cli("--model", "s", "t")
        self.assertEqual(code, 2)
        self.assertIn("remote", err)
        save_settings(project_policy_path(self.ws, self.home),
                      Settings(remote=True, shell="allow-all", remote_allow_auto=True))
        code, _, _ = self.run_cli("--model", "s", "--max-steps", "0", "t")
        self.assertNotEqual(code, 2)

    def test_init_and_show_policy(self):
        code, out, _ = self.run_cli("--init-policy", "--show-policy")
        self.assertEqual(code, 0)
        path = project_policy_path(self.ws, self.home)
        self.assertTrue(path.is_file())
        self.assertIn(str(path), out)
        self.assertEqual(load_settings(self.ws, self.home), Settings())
        # the project file lives outside the workspace
        self.assertFalse(str(path).startswith(str(self.ws)))


class RemoteTests(unittest.TestCase):
    def test_refuses_remote_with_any_auto_allow(self):
        risky = [
            Settings(remote=True, profile="trusted-machine"),
            Settings(remote=True, shell="allow-all"),
            Settings(remote=True, web="allow-all"),
            Settings(remote=True, web_methods="allow"),
            Settings(remote=True, local_network="allow"),
            Settings(remote=True, mcp_default="allow"),
            Settings(remote=True, auto_allow=frozenset({"write_file"})),
            with_braveheart(Settings(remote=True)),
        ]
        for s in risky:
            with self.subTest(s=s):
                self.assertTrue(remote_problems(s))
                with self.assertRaises(ConfigError):
                    ensure_remote_safe(s)

    def test_explicit_opt_in_allows(self):
        s = Settings(remote=True, shell="allow-all", remote_allow_auto=True)
        self.assertEqual(remote_problems(s), [])
        ensure_remote_safe(s)

    def test_remote_safe_defaults_and_local_auto_allow_fine(self):
        self.assertEqual(remote_problems(Settings(remote=True)), [])
        self.assertEqual(remote_problems(Settings(shell="allow-all")), [])  # remote off


class AuditTests(Base):
    def log(self):
        return AuditLog(self.home / "audit.jsonl", {"profile": "safe", "braveheart": False})

    def lines(self):
        return [json.loads(x) for x in (self.home / "audit.jsonl").read_text().splitlines()]

    def test_every_decision_is_logged(self):
        ex = Executor(self.policy(Settings(auto_allow=frozenset({"write_file"}))), Toolbox(self.ws, guard=self.policy().guard),
                      confirm=lambda t, a, r: t == "shell", audit=self.log())
        ex.run("read_file", {"path": "a.txt"})                       # allow
        ex.run("write_file", {"path": "a.txt", "content": "x"})      # auto-allowed
        ex.run("shell", {"command": "echo hi"})                      # allowlisted
        ex.run("shell", {"command": "echo a; echo b"})               # confirm, approved
        ex.run("read_file", {"path": "../zz"})                       # deny
        got = [(e["tool"], e["verdict"], e["auto_allowed"], e["confirmed"]) for e in self.lines()]
        self.assertEqual(got, [
            ("read_file", "allow", False, None),
            ("write_file", "allow", True, None),
            ("shell", "allow", False, None),
            ("shell", "confirm", False, True),
            ("read_file", "deny", False, None),
        ])
        for e in self.lines():
            self.assertTrue(e["ts"])

    def test_declined_confirm_is_logged(self):
        ex = Executor(self.policy(), Toolbox(self.ws, guard=self.policy().guard), audit=self.log())
        ex.run("read_file", {"path": "a.txt"})  # an unread existing file is refused before any card (build 33)
        ex.run("write_file", {"path": "a.txt", "content": "x"})
        e = self.lines()[-1]
        self.assertEqual((e["verdict"], e["confirmed"]), ("confirm", False))

    def test_no_secrets_or_contents_logged(self):
        key = "sk-live-ABCDEFGH12345678"
        log = self.log()
        log.record("write_file", {"path": "p.txt", "content": "TOPSECRETCONTENT"}, verdict="allow", auto_allowed=True)
        log.record("shell", {"command": f"curl -H 'Authorization: Bearer {key}' http://x.test --password hunter22 "
                                         f"api_key={key} TOKEN=abc123"},
                   verdict="confirm", auto_allowed=False)
        log.record("fetch_url", {"url": f"https://user:pw@example.com/p?token={key}", "method": "POST",
                                 "body": "BODYSECRET"}, verdict="allow", auto_allowed=True)
        raw = (self.home / "audit.jsonl").read_text()
        for secret in ["TOPSECRETCONTENT", key, "hunter22", "abc123", "BODYSECRET", "user:pw", "token="]:
            self.assertNotIn(secret, raw)
        self.assertIn("content_bytes", raw)
        self.assertIn("example.com", raw)

    def test_summaries_are_bounded(self):
        s = summarize_args("shell", {"command": "x" * 5000})
        self.assertEqual(len(s["command"]), 5000)  # a few thousand characters are kept whole
        s = summarize_args("shell", {"command": "x" * 20000})
        self.assertLess(len(s["command"]), 16500)
        self.assertEqual(redact("plain text"), "plain text")

    def test_auto_allowed_action_does_not_run_if_log_unwritable(self):
        class Broken(AuditLog):
            def record(self, *a, **k):
                return False

        ex = Executor(self.policy(Settings(auto_allow=frozenset({"write_file"}))),
                      Toolbox(self.ws, guard=self.policy().guard), audit=Broken(self.home / "x"))
        res = ex.run("write_file", {"path": "a.txt", "content": "x"})  # overwrite: auto-allowed
        self.assertEqual(res.status, "denied")
        self.assertEqual((self.ws / "a.txt").read_text(), "hello")
        self.assertEqual(ex.run("read_file", {"path": "a.txt"}).status, "ok")  # plain allow still fine

    def test_audit_log_is_hard_denied(self):
        p = self.policy(with_braveheart(Settings()))
        self.assertEqual(self.v(p, "write_file", path=str(self.home / "audit.jsonl"), content=""), DENY)


if __name__ == "__main__":
    unittest.main()
