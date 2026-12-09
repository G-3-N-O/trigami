"""Tests for the security-review fixes (UNC, protected code, shell lock, DNS pinning,
PATH planting, effective roots, hard links, audit redaction, env allowlist, tree kill)."""

import contextlib
import io
import os
import site
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import trigami
from trigami import cli, guard as guard_mod, tools as tools_mod
from trigami.audit import redact, summarize_args
from trigami.config import ConfigError, RootSpec, Settings, check_config_outside_roots, with_braveheart
from trigami.guard import HardDeny, PathGuard, RootSet, resolve_path
from trigami.policy import ALLOW, CONFIRM, DENY, Policy, destructive_label
from trigami.tools import Toolbox

from .stub_server import StubServer
from .test_policy import fake_which, public_resolver

NT = os.name == "nt"
BS = chr(92)



from dataclasses import replace as _dc_replace
_real_braveheart = with_braveheart


def with_braveheart(settings):
    """Every toggle on, the old way: rules, locks and the OS sandbox setting stay as they were. The real
    Braveheart (no rules at all) is _real_braveheart; tests/test_braveheart.py covers it."""
    return _dc_replace(_real_braveheart(settings), braveheart=False, sandbox="on")


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.ws = self.base / "ws"
        self.ws.mkdir()
        (self.ws / "a.txt").write_text("hello")
        (self.ws / "sub").mkdir()
        self.outside = self.base / "outside"
        self.outside.mkdir()
        self.home = self.base / "cfg"
        self.home.mkdir()
        (self.home / "audit.jsonl").write_text("secret log")
        self.hard = HardDeny.build(self.home)

    def policy(self, settings=None, **kw):
        kw.setdefault("resolver", public_resolver)
        kw.setdefault("which", fake_which)
        return Policy(self.ws, settings=settings or Settings(), hard_deny=self.hard, **kw)

    def v(self, policy, tool, **args):
        return policy.check(tool, args).verdict


# ---- 1. UNC and device paths ------------------------------------------------

class UncTests(Base):
    PATHS = [
        "/\\localhost\\C$\\x",
        "\\/host/share",
        "/\\.\\PhysicalDrive0",
        "//host/share/x",
        "\\\\host\\share\\x",
        "\\\\?\\C:\\Windows",
        "\\\\.\\C:",
    ]

    def test_all_slash_mixes_rejected(self):
        for raw in self.PATHS:
            with self.subTest(raw=raw):
                target, why = resolve_path(self.ws, raw)
                self.assertIsNone(target)
                self.assertIn("UNC", why)
                self.assertEqual(self.v(self.policy(), "read_file", path=raw), DENY)

    @unittest.skipUnless(NT, "UNC drives exist on Windows")
    def test_resolved_unc_drive_rejected_unless_root_is_unc(self):
        self.assertTrue(guard_mod._has_unc_drive(Path(r"\\host\share\x")))
        self.assertFalse(guard_mod._has_unc_drive(self.ws))
        unc_root = RootSet([(r"\\host\share", "rw")])
        self.assertTrue(unc_root.has_unc)
        self.assertFalse(RootSet([(self.ws, "rw")]).has_unc)
        with mock.patch.object(guard_mod, "_has_unc_drive", return_value=True):
            target, why = resolve_path(self.ws, "a.txt")
        self.assertIsNone(target)
        self.assertIn("UNC", why)

    def test_shell_token_with_unc_is_locked(self):
        p = self.policy(Settings(shell="allow-all"))
        d = p.check("shell", {"command": "cat /\\localhost\\C$\\x"})
        self.assertEqual((d.verdict, d.locked), (CONFIRM, True))


# ---- 2. The harness's own code and environment -------------------------------

class ProtectedCodeTests(Base):
    def targets(self):
        pkg = Path(trigami.__file__).resolve().parent
        out = [pkg / "evil_new_file.py", pkg / "guard.py", Path(sys.prefix) / "evil_new_file.txt"]
        for sp in site.getsitepackages():
            out.append(Path(sp) / "evil_new_file.pth")
        return out

    def profiles(self):
        trusted = Settings(profile="trusted-machine", roots=(RootSpec("*", "rw"),))
        return [Settings(), trusted, with_braveheart(trusted)]

    def test_writes_and_new_files_denied_in_every_profile(self):
        for settings in self.profiles():
            p = self.policy(settings)
            for t in self.targets():
                with self.subTest(profile=settings.profile, braveheart=settings.braveheart, target=str(t)):
                    self.assertEqual(self.v(p, "write_file", path=str(t), content="x"), DENY)
                    self.assertFalse(t.name == "evil_new_file.py" and t.exists())

    def test_toolbox_second_line_also_refuses(self):
        trusted = Settings(profile="trusted-machine", roots=(RootSpec("*", "rw"),))
        tb = Toolbox(self.ws, guard=self.policy(trusted).guard)
        target = Path(trigami.__file__).resolve().parent / "evil_new_file.py"
        out = tb.write_file({"path": str(target), "content": "x"})
        self.assertTrue(out.startswith("error:"))
        self.assertFalse(target.exists())

    def test_reading_the_package_is_still_possible_with_a_wildcard_root(self):
        trusted = Settings(profile="trusted-machine", roots=(RootSpec("*", "rw"),))
        p = self.policy(trusted)
        self.assertNotEqual(self.v(p, "read_file", path=str(Path(trigami.__file__).resolve())), DENY)


# ---- 3. Shell lock ------------------------------------------------------------

class ShellLockTests(Base):
    def locked(self, settings, cmd, **kw):
        d = self.policy(settings, **kw).check("shell", {"command": cmd})
        return d.verdict == CONFIRM and d.locked

    def all_profiles(self):
        trusted = Settings(profile="trusted-machine")
        return [Settings(shell="allow-all"), trusted, _real_braveheart(Settings()),
                Settings(shell="allow-all", auto_allow=frozenset({"shell"}))]

    def test_outside_roots_token_locks_in_every_mode(self):
        for settings in self.all_profiles():
            for cmd in [f"echo hi > {self.outside / 'x.txt'}", "echo hi > ../outside/x.txt", "cat ../outside/secret"]:
                if settings.braveheart:
                    continue  # braveheart's "*" root covers the whole machine; see test below
                with self.subTest(cmd=cmd, profile=settings.profile):
                    self.assertTrue(self.locked(settings, cmd))

    def test_wildcard_root_does_not_lock_ordinary_paths(self):
        trusted = Settings(profile="trusted-machine", roots=(RootSpec("*", "rw"),))
        d = self.policy(trusted).check("shell", {"command": f"echo hi > {self.outside / 'x.txt'}"})
        self.assertEqual(d.verdict, ALLOW)

    def test_inside_roots_still_auto_allowed(self):
        d = self.policy(Settings(shell="allow-all")).check("shell", {"command": "echo hi > sub/new.txt"})
        self.assertEqual((d.verdict, d.auto_allowed), (ALLOW, True))

    def test_protected_set_locks_even_with_wildcard_root(self):
        for settings in [Settings(profile="trusted-machine", roots=(RootSpec("*", "rw"),)),
                         Settings(shell="allow-all")]:
            for cmd in [f"cat {self.home / 'audit.jsonl'}", f"type {self.home}\\audit.jsonl",
                        f"echo x > {Path(trigami.__file__).resolve().parent / 'new.py'}"]:
                with self.subTest(cmd=cmd, profile=settings.profile):
                    self.assertTrue(self.locked(settings, cmd))

    def test_protected_code_path_with_spaces_locks_in_every_spelling(self):
        """The harness's code folder lives under a path with spaces (as on a
        machine that keeps it in 'C:/My Projects'): a shell write must lock
        however the path is written, with no dependence on where the repo is."""
        code = self.base / "My Projects" / "Tri gami" / "pkg"
        code.mkdir(parents=True)
        hard = HardDeny(trees=[self.home], files=[], env_dirs=[self.home], write_trees=[code])
        trusted = Settings(profile="trusted-machine", roots=(RootSpec("*", "rw"),))
        for settings in [trusted, Settings(shell="allow-all"), with_braveheart(Settings())]:
            p = Policy(self.ws, settings=settings, hard_deny=hard, resolver=public_resolver, which=fake_which)
            native = str(code / "new.py")
            fwd = native.replace("\\", "/")
            variants = [
                f"echo x > {native}", f'echo x > "{native}"', f"echo x > '{native}'",
                f"echo x > {fwd}", f'echo x > "{fwd}"', f"echo x > {native.upper()}",
                f"echo x > {native.lower()}", f"echo x > {fwd.replace('/', '//')}",
                f'echo x>"{native}"', f"copy a.txt {native}", f"cd {code} && echo x > new.py",
            ]
            if NT:
                variants.append(f"echo x > {native.replace(chr(92), chr(92) * 2)}")
                variants.append("echo x > /" + fwd[0].lower() + fwd[2:])  # /c/My Projects/...
            for cmd in variants:
                with self.subTest(cmd=cmd, profile=settings.profile, braveheart=settings.braveheart):
                    d = p.check("shell", {"command": cmd})
                    self.assertEqual((d.verdict, d.locked), (CONFIRM, True))

    def test_protected_code_path_short_name_mix_locks(self):
        """A short (8.3) parent plus a long component with spaces: the token scan sees
        harmless pieces, so only the whole-text match catches it."""
        if not NT:
            self.skipTest("8.3 short names exist on Windows")
        parent = self.base / "Long Folder Name"
        code = parent / "Sub Dir With Spaces" / "pkg"
        code.mkdir(parents=True)
        short = guard_mod._short_name(str(parent))
        if not short or short.lower() == str(parent).lower():
            self.skipTest("8.3 short names are disabled on this volume")
        hard = HardDeny(trees=[self.home], files=[], env_dirs=[self.home], write_trees=[code])
        trusted = Settings(profile="trusted-machine", roots=(RootSpec("*", "rw"),))
        p = Policy(self.ws, settings=trusted, hard_deny=hard, resolver=public_resolver, which=fake_which)
        tail = BS.join(["", "Sub Dir With Spaces", "pkg", "new.py"])
        for cmd in [f"echo x > {short}{tail}", f'echo x > "{short}{tail}"']:
            with self.subTest(cmd=cmd):
                d = p.check("shell", {"command": cmd})
                self.assertEqual((d.verdict, d.locked), (CONFIRM, True))

    def test_protected_config_home_with_spaces_and_short_names_locks_reads_and_writes(self):
        """The config home under a folder with spaces (a user profile like 'John Smith'),
        spelled long, with forward slashes, upper case or with a short parent."""
        parent = self.base / "John Smith"
        home = parent / ".datahome"
        home.mkdir(parents=True)
        (home / "audit.jsonl").write_text("secret log")
        hard = HardDeny.build(home)
        trusted = Settings(profile="trusted-machine", roots=(RootSpec("*", "rw"),))
        p = Policy(self.ws, settings=trusted, hard_deny=hard, resolver=public_resolver, which=fake_which)
        target = str(home / "audit.jsonl")
        cmds = [f"cat {target}", f'cat "{target}"', f"cat {target.replace(chr(92), '/')}", f"cat {target.upper()}",
                f"echo x > {target}", f"type {target}"]
        short = guard_mod._short_name(str(parent)) if NT else ""
        if short and short.lower() != str(parent).lower():
            cmds.append(f"cat {short}{BS}.datahome{BS}audit.jsonl")
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                d = p.check("shell", {"command": cmd})
                self.assertEqual((d.verdict, d.locked), (CONFIRM, True))

    def test_plain_read_of_protected_code_is_not_newly_locked(self):
        """Reading harness code stays possible: the write lock does not touch a read."""
        code = self.base / "MyProjects" / "pkg"
        code.mkdir(parents=True)
        (code / "a.py").write_text("x")
        hard = HardDeny(trees=[self.home], files=[], env_dirs=[self.home], write_trees=[code])
        trusted = Settings(profile="trusted-machine", roots=(RootSpec("*", "rw"),))
        p = Policy(self.ws, settings=trusted, hard_deny=hard, resolver=public_resolver, which=fake_which)
        reader = "Get-Content" if NT else "cat"
        d = p.check("shell", {"command": f"{reader} {code / 'a.py'}"})
        self.assertEqual((d.verdict, d.locked), (ALLOW, False), d.reason)
        # ...while a write to the same file locks
        w = p.check("shell", {"command": f"echo x > {code / 'a.py'}"})
        self.assertEqual((w.verdict, w.locked), (CONFIRM, True))
        # an ordinary workspace command that does not name the protected tree is untouched
        d = p.check("shell", {"command": "echo hi > sub/new.txt"})
        self.assertEqual((d.verdict, d.auto_allowed), (ALLOW, True))

    def test_read_only_root_respected_by_allow_all(self):
        p = self.policy(Settings(shell="allow-all"), roots=[(self.ws, "ro")])
        for cmd in ["echo hi > a.txt", "touch newfile", "echo hi > sub/new.txt"]:
            with self.subTest(cmd=cmd):
                d = p.check("shell", {"command": cmd})
                self.assertEqual((d.verdict, d.locked), (CONFIRM, True))
        # a plain allowlisted read in a read-only root is still fine
        self.assertEqual(p.check("shell", {"command": "cat a.txt"}).verdict, ALLOW)

    def test_file_name_needles(self):
        s = Settings(shell="allow-all")
        # harness file names count where the harness keeps them (its config home)...
        for name in ["models.toml", "models.json", ".env", ".env.local", "config.toml", "audit.jsonl",
                     "spend-ledger.json"]:
            with self.subTest(name=name):
                self.assertTrue(self.locked(s, f"cat {self.home / name}"))
        # ...and not for a project's own file of the same name in the workspace
        for name in [".env.example", "config.toml", "ledger.csv", "models.json"]:
            with self.subTest(name=name):
                self.assertFalse(self.locked(s, f"cat {name}"))

    def test_string_building_and_expansion_lock(self):
        s = Settings(shell="allow-all")
        for cmd in [
            "cat 'mod'+'els.toml'", 'cat "mo"dels.toml', "cat mo''dels.toml", "Get-Content ('a'+'.txt')",
            "cat $HOME/.trigami/audit.jsonl", "cat $env:USERPROFILE\\x.txt", "cat %USERPROFILE%\\x.txt",
            "cat sub/`a.txt", "cat ^a.txt", "cat ~/x.txt",
        ]:
            with self.subTest(cmd=cmd):
                self.assertTrue(self.locked(s, cmd))

    def test_ordinary_allow_all_commands_unaffected(self):
        s = Settings(shell="allow-all")
        for cmd in ["echo hello", "ls sub", "cat a.txt"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.policy(s).check("shell", {"command": cmd}).verdict, ALLOW)


# ---- 4. DNS rebinding -----------------------------------------------------------

class PinTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = StubServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.stub.stop()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.port = int(self.stub.url.rsplit(":", 1)[1])

    def test_policy_pin_is_used_and_name_never_resolved_again(self):
        def boom(*a, **k):
            raise AssertionError("fetch_url must not resolve the name again")

        tb = Toolbox(self.root, pin_source=lambda h, p: ["127.0.0.1"] if h == "rebind.test" else [], fetch_resolver=boom)
        before = len(self.stub.requests)
        out = tb.fetch_url({"url": f"http://rebind.test:{self.port}/ok"})
        self.assertTrue(out.startswith("HTTP 200"), out)
        req = self.stub.requests[before]
        self.assertEqual(req["headers"]["Host"], f"rebind.test:{self.port}")

    def test_unpinned_host_is_refused_when_policy_pins(self):
        tb = Toolbox(self.root, pin_source=lambda h, p: [])
        out = tb.fetch_url({"url": f"http://nowhere.test:{self.port}/ok"})
        self.assertTrue(out.startswith("error:"))

    def test_standalone_resolves_exactly_once(self):
        calls = []

        def resolver(host, port, proto=0):
            calls.append(host)
            ip = "127.0.0.1" if len(calls) == 1 else "169.254.169.254"  # rebinding answer
            return [(2, 1, 6, "", (ip, port))]

        tb = Toolbox(self.root, fetch_resolver=resolver)
        out = tb.fetch_url({"url": f"http://rebind.test:{self.port}/ok"})
        self.assertTrue(out.startswith("HTTP 200"), out)
        self.assertEqual(len(calls), 1)

    def test_policy_records_what_it_resolved(self):
        def resolver(host, port, proto=0):
            return [(2, 1, 6, "", ("93.184.216.34", port))]

        p = Policy(self.root, resolver=resolver)
        self.assertEqual(p.check("fetch_url", {"url": "https://example.test/x"}).verdict, ALLOW)
        self.assertEqual(p.pinned_addresses("example.test", 443), ["93.184.216.34"])
        self.assertEqual(p.pinned_addresses("other.test", 443), [])

    def test_connects_to_ip_with_sni_and_ignores_proxy_env(self):
        seen = {}

        class FakeClient:
            def __init__(self, **kw):
                seen["init"] = kw

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def stream(self, method, url, **kw):
                seen["url"] = str(url)
                seen["kw"] = kw
                import httpx
                raise httpx.ConnectError("blocked in test")

        tb = Toolbox(self.root, trust_env=True, pin_source=lambda h, p: ["93.184.216.34"])
        with mock.patch.object(tools_mod.httpx, "Client", FakeClient):
            tb.fetch_url({"url": "https://example.test/path"})
        self.assertFalse(seen["init"]["trust_env"])
        self.assertEqual(seen["url"], "https://93.184.216.34/path")
        self.assertEqual(seen["kw"]["headers"]["Host"], "example.test")
        self.assertEqual(seen["kw"]["extensions"], {"sni_hostname": "example.test"})


# ---- 5. PATH planting -------------------------------------------------------------

class PathPlantingTests(Base):
    def test_command_found_inside_a_root_is_dropped(self):
        planted = lambda name: str(self.ws / "sub" / (name + ".exe"))
        p = self.policy(which=planted)
        self.assertNotIn("grep", p.shell_allowlist)
        self.assertNotIn("head", p.shell_allowlist)
        self.assertEqual(self.v(p, "shell", command="grep hello a.txt"), CONFIRM)

    def test_command_not_found_is_not_allowlisted(self):
        p = self.policy(which=lambda name: None)
        self.assertNotIn("wc", p.shell_allowlist)
        self.assertEqual(self.v(p, "shell", command="wc a.txt"), CONFIRM)

    def test_system_command_and_builtins_kept(self):
        p = self.policy(which=fake_which)
        self.assertIn("grep", p.shell_allowlist)
        self.assertEqual(self.v(p, "shell", command="grep hello a.txt"), ALLOW)
        self.assertEqual(self.v(self.policy(which=lambda n: None), "shell", command="echo hi"), ALLOW)

    def test_shell_path_variable_drops_entries_in_roots(self):
        tb = Toolbox(self.ws, guard=self.policy().guard)
        cleaned = tb._clean_path(os.pathsep.join([str(self.ws / "sub"), str(self.outside), "relative", ""]))
        self.assertEqual(cleaned, str(self.outside))


# ---- 6. Effective roots in the config check ------------------------------------------

class EffectiveRootsTests(Base):
    def test_default_workspace_counts_as_a_root(self):
        self.assertEqual(cli.effective_root_paths(Settings(), self.ws), [str(self.ws)])
        inside = self.ws / ".cfg"
        inside.mkdir()
        with self.assertRaises(ConfigError):
            check_config_outside_roots(inside, cli.effective_root_paths(Settings(), self.ws))

    def test_main_refuses_config_inside_default_workspace(self):
        inside = self.ws / "cfg"
        models = self.base / "models.toml"
        models.write_text('[models.s]\nbase_url = "http://127.0.0.1:1/v1"\n', encoding="utf-8")
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"TRIGAMI_HOME": str(inside)}), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = cli.main(["--models", str(models), "--workspace", str(self.ws), "--model", "s", "task"],
                            trust_env=False)
        self.assertEqual(code, 2)
        self.assertIn("overlaps", err.getvalue())


# ---- 7. Hard links ----------------------------------------------------------------------

class HardLinkTests(Base):
    def link(self, src, dst):
        try:
            os.link(src, dst)
        except (OSError, NotImplementedError):
            self.skipTest("hard links not available here")

    def test_link_to_protected_file_denied_for_read_and_write(self):
        self.link(self.home / "audit.jsonl", self.ws / "innocent.txt")
        p = self.policy()
        self.assertEqual(self.v(p, "read_file", path="innocent.txt"), DENY)
        self.assertEqual(self.v(p, "write_file", path="innocent.txt", content="x"), DENY)

    def test_any_multi_link_file_cannot_be_written(self):
        self.link(self.ws / "a.txt", self.ws / "b.txt")
        p = self.policy()
        self.assertEqual(self.v(p, "write_file", path="b.txt", content="x"), DENY)
        self.assertEqual(self.v(p, "write_file", path="a.txt", content="x"), DENY)
        self.assertEqual(self.v(p, "read_file", path="b.txt"), ALLOW)
        tb = Toolbox(self.ws, guard=p.guard)
        self.assertTrue(tb.write_file({"path": "b.txt", "content": "x"}).startswith("error:"))
        self.assertEqual((self.ws / "a.txt").read_text(), "hello")


# ---- 8. Audit redaction, destructive commands, env, tree kill -------------------------------

class AuditUrlTests(unittest.TestCase):
    def test_telegram_token_segment_redacted(self):
        out = summarize_args("fetch_url", {"url": "https://api.telegram.org/bot123456:ABCdefGhIJKlmNoPqrstuv/sendMessage?chat_id=5"})
        self.assertNotIn("ABCdef", str(out))
        self.assertNotIn("123456", str(out))
        self.assertIn("sendMessage", out["url"])
        self.assertEqual(out["query"], "[omitted]")

    def test_long_token_like_segments_redacted_but_plain_ones_kept(self):
        out = summarize_args("fetch_url", {"url": "https://x.example/v1/abcdef1234567890abcdef12/items"})
        self.assertNotIn("abcdef1234567890abcdef12", out["url"])
        self.assertIn("/v1/", out["url"])
        out = summarize_args("fetch_url", {"url": "https://x.example/docs/readme"})
        self.assertEqual(out["url"], "https://x.example/docs/readme")

    def test_urls_inside_shell_text_and_reasons(self):
        text = redact("curl https://api.telegram.org/bot123456:ABCdefGhIJKlmNoPqrstuv/getMe?x=secret now")
        self.assertNotIn("ABCdef", text)
        self.assertNotIn("secret", text)
        self.assertIn("now", text)
        self.assertEqual(redact("see https://example.com/docs/page"), "see https://example.com/docs/page")


class DestructiveTests(unittest.TestCase):
    def test_flag_orders_and_forms(self):
        for cmd in [
            "rm -rf /", "rm -r -f /", "rm -f -r /", "rm --recursive --force /", "rm -fr ~", "rm -Rf /*",
            "sudo rm -r -f /","rm --recursive /", "Remove-Item -Recurse -Force C:\\", "rm -r C:\\",
            "rd /s /q C:\\", "rd /q /s C:\\", "rd /s/q C:\\", "rmdir /s", "rmdir /S sub", "erase /s *.txt",
            "del /s /q x", "cmd /c rd /s /q C:\\", 'cmd /c "rmdir /s /q D:\\"', "echo hi; rm -rf /",
            "rd -Recurse C:\\",
        ]:
            with self.subTest(cmd=cmd):
                self.assertTrue(destructive_label(cmd), cmd)

    def test_harmless_commands_not_blocked(self):
        for cmd in ["rm file.txt", "rm -r sub", "rm -rf ./build", "rd sub", "rmdir empty", "ls -la", "echo format"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(destructive_label(cmd), "")

    def test_policy_denies_these_everywhere_except_braveheart(self):
        with tempfile.TemporaryDirectory() as d:
            p = Policy(d, settings=with_braveheart(Settings()))  # every toggle on, rules still on
            b = Policy(d, settings=_real_braveheart(Settings(), frozenset()))  # build 84: Braveheart with the wipe line off
            keep = Policy(d, settings=_real_braveheart(Settings()))  # Braveheart with its default protect lines
            for cmd in ["rm -r -f /", "rm --recursive --force /", "rd /s /q C:\\", "rmdir /s", "erase /s"]:
                with self.subTest(cmd=cmd):
                    self.assertEqual(p.check("shell", {"command": cmd}).verdict, DENY)
                    self.assertEqual(b.check("shell", {"command": cmd}).verdict, ALLOW)  # braveheart, line off: no rules
                    wipes = cmd in ("rm -r -f /", "rm --recursive --force /", "rd /s /q C:\\")
                    self.assertEqual(keep.check("shell", {"command": cmd}).verdict, DENY if wipes else ALLOW)  # a relative folder stays allowed


class ShellEnvTests(unittest.TestCase):
    def test_only_allowlisted_names_pass(self):
        with tempfile.TemporaryDirectory() as d:
            tb = Toolbox(d)
            env = {"PATH": "x", "Path": "y", "SYSTEMROOT": "r", "LC_ALL": "C", "MY_NEW_SERVICE_CRED": "s",
                   "AWS_PROFILE": "p", "OPENAI_API_KEY": "k", "TEMP": "t", "HOME": "h"}
            with mock.patch.dict(os.environ, env, clear=True):
                out = tb._shell_env()
            out.pop("NoDefaultCurrentDirectoryInExePath", None)  # added by the harness on Windows
            self.assertEqual({k.upper() for k in out}, {"PATH", "SYSTEMROOT", "LC_ALL", "TEMP", "HOME", "PYTHONPATH", "PYTHONUNBUFFERED", "PYTHONDONTWRITEBYTECODE"})  # PYTHONPATH: the project folder (build 35); PYTHONUNBUFFERED: live output (build 71); PYTHONDONTWRITEBYTECODE: no __pycache__ beside a script, so Wisdom can judge the run


class TreeKillTests(unittest.TestCase):
    def test_timeout_kills_grandchildren(self):
        with tempfile.TemporaryDirectory() as d:
            marker = Path(d) / "marker.txt"
            tb = Toolbox(d, shell_timeout=2.0)
            if NT:
                cmd = ('powershell -NoProfile -Command "Start-Sleep 6; Set-Content -Path marker.txt -Value x"')
            else:
                cmd = "sh -c 'sleep 4; touch marker.txt'; sleep 30"
            start = time.monotonic()
            out = tb.shell({"command": cmd})
            self.assertIn("timed out", out)
            self.assertLess(time.monotonic() - start, 12)
            time.sleep(7 if NT else 5)
            self.assertFalse(marker.exists(), "a grandchild survived the timeout")


if __name__ == "__main__":
    unittest.main()
