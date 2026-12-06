"""Hardening of the shell text checks (security review round 2).

Every test only asserts the policy decision; none of the commands is executed.
Folders always have spaces in their names and are created under a temp dir, so
nothing depends on where the repo lives.
"""

import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from trigami import guard as guard_mod
from trigami.config import RootSpec, Settings, with_braveheart
from trigami.guard import HardDeny
from trigami.policy import ALLOW, CONFIRM, Policy
from trigami.tools import Toolbox

from .stub_server import StubServer  # noqa: F401  (keeps imports aligned with sibling suites)
from .test_policy import fake_which, public_resolver

NT = os.name == "nt"
SEP = os.sep
LCURLY, RCURLY, LDQ, RDQ = "\u2018", "\u2019", "\u201c", "\u201d"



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
        self.home = self.base / "cfg dir"
        self.home.mkdir()
        (self.home / "audit.jsonl").write_text("log")
        self.code = self.base / "My Projects" / "Tri gami" / "pkg dir"
        self.code.mkdir(parents=True)
        (self.code / "guard.py").write_text("x")
        self.hard = HardDeny(trees=[self.home], files=[], env_dirs=[self.home], write_trees=[self.code])
        self.target = str(self.code / "guard.py")

    def settings_list(self):
        trusted = Settings(profile="trusted-machine", roots=(RootSpec("*", "rw"),))
        return {"safe": Settings(), "trusted": trusted, "braveheart": with_braveheart(Settings())}

    def policy(self, settings):
        return Policy(self.ws, settings=settings, hard_deny=self.hard, resolver=public_resolver, which=fake_which)

    def assert_locked(self, cmd, names=("safe", "trusted", "braveheart")):
        for name, settings in self.settings_list().items():
            if name not in names:
                continue
            with self.subTest(profile=name, cmd=cmd):
                d = self.policy(settings).check("shell", {"command": cmd})
                self.assertEqual((d.verdict, d.locked), (CONFIRM, True), d.reason)

    def assert_not_locked(self, cmd, names=("safe", "trusted", "braveheart")):
        for name, settings in self.settings_list().items():
            if name not in names:
                continue
            with self.subTest(profile=name, cmd=cmd):
                d = self.policy(settings).check("shell", {"command": cmd})
                self.assertFalse(d.locked, d.reason)

    def edit(self, old, new):
        """The protected path with the component `old` rewritten to `new`."""
        return self.target.replace(old, new)


class PathSpellingBypassTests(Base):
    def test_dot_segment(self):
        p = self.edit(SEP + "Tri gami", SEP + "." + SEP + "Tri gami")
        self.assert_locked(f"Set-Content '{p}' x")
        self.assert_locked(f"Set-Content {p} x")

    def test_dot_dot_segment(self):
        p = self.edit(SEP + "Tri gami", SEP + "zz" + SEP + ".." + SEP + "Tri gami")
        self.assert_locked(f"Set-Content '{p}' x")
        p2 = self.edit(SEP + "Tri gami", SEP + "zz yy" + SEP + ".." + SEP + "Tri gami")  # folder name with a space
        self.assert_locked(f"Set-Content '{p2}' x")

    def test_trailing_dot_on_folder(self):
        p = self.edit("My Projects" + SEP, "My Projects." + SEP)
        self.assert_locked(f"Set-Content '{p}' x")
        p2 = self.edit("pkg dir" + SEP, "pkg dir." + SEP)
        self.assert_locked(f"Set-Content '{p2}' x")

    def test_wildcards(self):
        for old, new in [("My Projects", "My?Projects"), ("My Projects", "My Pro*"), ("My Projects", "My*"),
                         ("Tri gami", "Tri*"), ("Tri gami", "Tri [g]ami"), ("pkg dir", "p?g d*"),
                         ("guard.py", "gua*.py"), ("guard.py", "guard.p?")]:
            with self.subTest(new=new):
                self.assert_locked(f"Set-Content '{self.edit(old, new)}' x")

    def test_wildcard_in_all_components(self):
        parts = self.code.parts
        pattern = str(Path(*parts[:-3], "My*", "Tri*", "pkg*", "gu*"))
        self.assert_locked(f"Set-Content {pattern} x")
        self.assert_locked(f"Set-Content '{pattern}' x")

    def test_double_star_crosses_folders(self):
        parts = self.code.parts
        pattern = str(Path(*parts[:-3])) + SEP + "**" + SEP + "guard.py"
        self.assert_locked(f"Set-Content {pattern} x")

    def test_curly_quotes(self):
        p = self.target
        for cmd in [f"Set-Content {LCURLY}{p}{RCURLY} x", f"Set-Content {LDQ}{p}{RDQ} x",
                    f"Set-Content {self.edit('My Projects', 'My P' + RCURLY + 'rojects')} x",
                    f"Set-Content {self.edit('Tri gami', 'Tri ' + LDQ + 'gami')} x",
                    f"Set-Content -Path:{LCURLY}{p}{RCURLY} x"]:
            with self.subTest(cmd=cmd):
                self.assert_locked(cmd)

    def test_parameter_colon_form(self):
        self.assert_locked(f"Set-Content -Path:'{self.target}' x")
        self.assert_locked(f"Set-Content -Path:{self.target.replace(' ', '` ')} x")

    def test_mixed_long_and_short_spellings_on_a_deep_path(self):
        if not NT:
            self.skipTest("8.3 short names exist on Windows")
        deep = self.base / "Dir 00"
        names = [f"Dir {n:02d}" for n in range(1, 11)]
        for n in names:
            deep = deep / n
        deep.mkdir(parents=True)
        (deep / "guard.py").write_text("x")
        if not guard_mod._short_name(str(deep.parent)) or \
                guard_mod._short_name(str(deep.parent)).lower() == str(deep.parent).lower():
            self.skipTest("8.3 short names are disabled on this volume")
        hard = HardDeny(trees=[self.home], files=[], env_dirs=[self.home], write_trees=[deep])
        parts = deep.parts
        mixed = []
        for i in range(len(parts)):
            if i >= len(self.base.parts) and i % 2 == 0:
                short = guard_mod._short_name(str(Path(*parts[: i + 1])))
                mixed.append(short.rstrip(SEP).split(SEP)[-1] if short else parts[i])
            else:
                mixed.append(parts[i])
        path = SEP.join(mixed) + SEP + "guard.py"
        trusted = self.settings_list()["trusted"]
        p = Policy(self.ws, settings=trusted, hard_deny=hard, resolver=public_resolver, which=fake_which)
        d = p.check("shell", {"command": f"Set-Content {path} x"})
        self.assertEqual((d.verdict, d.locked), (CONFIRM, True), path)

    def test_config_home_has_the_same_normalization(self):
        target = str(self.home / "audit.jsonl")
        p = target.replace(SEP + "audit", SEP + "." + SEP + "audit")
        for cmd in [f"Get-Content '{p}'", f"Get-Content {LCURLY}{target}{RCURLY}",
                    "Get-Content '" + target.replace("cfg dir", "cfg*") + "'"]:
            self.assert_locked(cmd)


class LeftBoundaryTests(Base):
    def test_short_single_folder_needles_are_skipped(self):
        hard = HardDeny(write_trees=[Path("C:/usr") if NT else Path("/usr")])
        needles = hard._write_needles()
        self.assertNotIn("/usr", needles)
        if NT:
            self.assertIn("c:/usr", needles)  # the drive-full form stays: a system Python lives there

    def test_bare_drive_root_has_no_needle(self):
        hard = HardDeny(write_trees=[Path(self.base.anchor)])
        self.assertEqual(hard._write_needles(), [])

    @unittest.skipIf(NT, "POSIX shell text")
    def test_shebang_in_text_is_not_locked_with_a_system_python(self):
        hard = HardDeny(write_trees=[Path("/usr")])
        trusted = self.settings_list()["trusted"]
        p = Policy(self.ws, settings=trusted, hard_deny=hard, resolver=public_resolver, which=fake_which)
        d = p.check("shell", {"command": "printf '#!/usr/bin/env python\\n' > a.py"})
        self.assertFalse(d.locked, d.reason)

    def test_name_character_before_a_driveless_path_is_a_different_path(self):
        flat = guard_mod.HardDeny._flat(self.target)
        driveless = flat[2:] if NT else flat
        self.assertNotEqual(self.hard.mentions_write_tree("echo x > zz" + driveless), driveless)
        self.assertTrue(self.hard.mentions_write_tree("echo x > " + driveless))
        self.assertTrue(self.hard.mentions_write_tree("echo x > (" + driveless))
        self.assertTrue(self.hard.mentions_write_tree("Set-Content -Path:" + driveless + " x"))

    def test_mount_style_prefixes_still_match(self):
        flat = HardDeny._flat(self.target)
        if not NT:
            self.skipTest("drive letters exist on Windows")
        for prefix in ("/" + flat[0] + flat[2:], "/mnt/" + flat[0] + flat[2:], "/cygdrive/" + flat[0] + flat[2:]):
            with self.subTest(prefix=prefix):
                self.assertTrue(self.hard.mentions_write_tree("echo x > " + prefix))


class AncestorBackstopTests(Base):
    def test_ancestor_of_protected_code_locks_a_write(self):
        parent = str(self.code.parent.parent)  # ".../My Projects"
        for cmd in [f"Get-ChildItem '{parent}' | Out-File out.txt", f"echo x > '{parent}'",
                    f"Get-ChildItem '{parent}{SEP}' | Out-File out.txt",
                    f"Get-ChildItem '{str(self.code.parent)}' | Out-File out.txt"]:
            self.assert_locked(cmd, names=("trusted", "braveheart"))

    def test_ancestor_locks_with_wildcards_too(self):
        parent = str(self.code.parent.parent).replace("My Projects", "My*")
        self.assert_locked(f"Get-ChildItem '{parent}' | Out-File out.txt", names=("trusted", "braveheart"))

    def test_sibling_and_deeper_unrelated_paths_stay_open(self):
        other = self.base / "My Projects" / "Other app"
        other.mkdir()
        self.assert_not_locked(f"echo x > '{other}{SEP}a.txt'", names=("trusted",))
        self.assert_not_locked(f"echo x > '{self.base}{SEP}note.txt'", names=("trusted",))

    def test_bare_drive_root_does_not_lock(self):
        anchor = self.base.anchor
        self.assert_not_locked(f"echo x > '{anchor}note.txt'", names=("trusted",))
        if NT:
            self.assert_not_locked("Get-ChildItem C:\\ | Out-File out.txt", names=("trusted",))

    def test_read_is_not_affected(self):
        parent = str(self.code.parent.parent)
        d = self.policy(self.settings_list()["trusted"]).check("shell", {"command": f"dir {parent}"})
        self.assertFalse(d.locked, d.reason)


class ShellEscapeHatchTests(Base):
    CD = ["cd .. ; echo x > a.txt", "cd.. ; echo x > a.txt", "Set-Location sub; echo x > a.txt",
          "sl sub; echo x > a.txt", "pushd sub; echo x > a.txt", "Push-Location sub; echo x > a.txt",
          "chdir sub && echo x > a.txt", "cd\\ ; echo x > a.txt", "CD sub; echo x > a.txt"]
    ENC = ["powershell -EncodedCommand ZQBjAGgAbwA= > a.txt", "powershell -enc ZQBjAGgAbwA= > a.txt",
           "powershell -e ZQBjAGgAbwA= > a.txt", "pwsh -ec ZQBjAGgAbwA= > a.txt",
           "powershell -en ZQBjAGgAbwA= > a.txt", "powershell /enc ZQBjAGgAbwA= > a.txt",
           "powershell \u2013enc ZQBjAGgAbwA= > a.txt", "powershell -EncodedArguments x > a.txt"]

    def with_option(self, on):
        return {n: replace(st, ask_on_folder_change=on) for n, st in self.settings_list().items()}

    def check(self, cmd, on, name="trusted"):
        return self.policy(self.with_option(on)[name]).check("shell", {"command": cmd})

    def test_folder_change_lock_is_off_by_default(self):
        self.assertFalse(Settings().ask_on_folder_change)
        for name in ("trusted", "braveheart"):
            for cmd in self.CD:
                d = self.policy(self.settings_list()[name]).check("shell", {"command": cmd})
                self.assertFalse(d.locked, (name, cmd, d.reason))

    def test_folder_change_lock_when_the_option_is_on(self):
        for name in ("trusted", "braveheart"):
            for cmd in self.CD:
                d = self.check(cmd, True, name)
                self.assertEqual((d.verdict, d.locked, d.rule), (CONFIRM, True, "locked.shell_cwd"), (name, cmd))

    def test_encoded_command_stays_locked_with_the_option_off(self):
        for name in ("trusted", "braveheart"):
            for cmd in self.ENC + ["cd sub; powershell -enc ZQBjAGgAbwA= > a.txt"]:
                d = self.check(cmd, False, name)
                self.assertEqual((d.verdict, d.locked, d.rule), (CONFIRM, True, "locked.shell_encoded"), (name, cmd))

    def test_cd_into_protected_folder_then_write_is_still_caught_with_the_option_off(self):
        for cmd in (f"cd '{self.code}'; echo x > a.txt", f"Set-Location '{self.code}'; echo x > a.txt"):
            d = self.check(cmd, False)
            self.assertEqual((d.verdict, d.locked), (CONFIRM, True), cmd)
            self.assertNotEqual(d.rule, "locked.shell_cwd", cmd)

    def test_option_round_trips_through_the_policy_file(self):
        from trigami.config import dump_toml
        import tomllib
        st = replace(Settings(), ask_on_folder_change=True)
        self.assertTrue(Settings.from_dict(tomllib.loads(dump_toml(st))).ask_on_folder_change)
        self.assertFalse(Settings.from_dict({}).ask_on_folder_change)

    def test_cd_with_a_write_locks_where_the_whole_machine_is_a_root(self):
        for cmd in self.CD:
            for name in ("trusted", "braveheart"):
                d = self.check(cmd, True, name)
                self.assertEqual((d.verdict, d.locked), (CONFIRM, True), (name, cmd))

    def test_encoded_command_with_a_write_locks(self):
        for cmd in self.ENC:
            self.assert_locked(cmd, names=("trusted", "braveheart"))

    def test_plain_write_stays_auto_allowed(self):
        for name in ("trusted", "braveheart"):
            d = self.policy(self.settings_list()[name]).check("shell", {"command": "echo hi > a.txt"})
            self.assertEqual((d.verdict, d.locked, d.auto_allowed), (ALLOW, False, True), name)

    def test_cd_alone_locks_too_because_a_non_allowlisted_command_may_write(self):
        """Tradeoff: `cd sub && make` prompts in trusted-machine and braveheart."""
        d = self.check("cd sub", True)
        self.assertEqual((d.verdict, d.locked), (CONFIRM, True))

    def test_other_flags_called_e_are_fine_without_powershell(self):
        d = self.policy(self.settings_list()["trusted"]).check("shell", {"command": "sed -e s/a/b/ in.txt > out.txt"})
        self.assertFalse(d.locked, d.reason)

    def test_safe_profile_behavior_unchanged(self):
        d = self.policy(self.settings_list()["safe"]).check("shell", {"command": "cd sub; echo x > a.txt"})
        self.assertEqual(d.verdict, CONFIRM)


class PathEnvTests(Base):
    def test_environment_script_folders_are_always_removed(self):
        prefix = self.base / "Py Prefix"
        base_prefix = self.base / "Py Base"
        userbase = self.base / "User Base"
        keep = self.base / "Keep Tools"
        for d in (prefix, base_prefix, userbase, keep):
            d.mkdir()
        scripts = "Scripts" if NT else "bin"
        entries = [str(prefix / scripts), str(prefix), str(base_prefix / scripts), str(base_prefix),
                   str(userbase / scripts), str(userbase / "Python312" / "Scripts"), str(keep)]
        for e in entries:
            Path(e).mkdir(parents=True, exist_ok=True)
        tb = Toolbox(self.ws, guard=self.policy(self.settings_list()["trusted"]).guard)
        with mock.patch.object(sys, "prefix", str(prefix)), mock.patch.object(sys, "base_prefix", str(base_prefix)), \
                mock.patch("site.getuserbase", return_value=str(userbase)), \
                mock.patch("site.getusersitepackages", return_value=str(userbase / "Python312" / "site-packages")):
            cleaned = tb._clean_path(os.pathsep.join(entries))
        self.assertEqual(cleaned, str(keep))

    def test_shared_system_bin_is_kept(self):
        """A system Python at /usr must not take /usr/bin off the PATH (that breaks every command)."""
        shared = self.base / "usr"
        (shared / "bin").mkdir(parents=True)
        tb = Toolbox(self.ws, guard=self.policy(self.settings_list()["trusted"]).guard)
        with mock.patch.object(guard_mod, "_is_shared_system_dir", side_effect=lambda p: Path(p) == shared), \
                mock.patch.object(sys, "prefix", str(shared)), mock.patch.object(sys, "base_prefix", str(shared)):
            cleaned = tb._clean_path(str(shared / "bin"))
        self.assertEqual(cleaned, str(shared / "bin"))


class TestNitTests(unittest.TestCase):
    def test_no_duplicate_bs_definition(self):
        text = (Path(__file__).parent / "test_security_fixes.py").read_text(encoding="utf-8")
        self.assertEqual(text.count("BS = chr(92)"), 1)


class QuotedArgumentFalseRefusalTests(Base):
    """Build 31: a lone `/` inside an interpreter's quoted argument and escaped quotes inside a `cmd /c` string
    are no longer refused; the same shapes aimed at the root folder or a protected path still are."""

    def scan(self, cmd):
        return self.policy(Settings()).guard.scan_shell(cmd, write=False)

    def test_division_in_a_quoted_interpreter_argument_is_allowed(self):
        for cmd in ['python -c "print(1 / 0)"', "python -c 'print(1 / 0)'", 'python3 -c "print(8 / 2 / 1)"']:
            self.assert_not_locked(cmd)
            self.assertEqual(self.scan(cmd), "", cmd)

    def test_escaped_quotes_inside_cmd_c_are_allowed(self):
        cmd = 'cmd /c "python -c \\"print(1+2)\\""'
        self.assert_not_locked(cmd)
        self.assertEqual(self.scan(cmd), "")

    def test_root_folder_arguments_still_refused(self):
        for cmd in ["rm -rf /", "Remove-Item -Recurse /", "bash -c 'rm -rf /'",
                    'powershell -Command "Remove-Item / -Recurse"', 'cat "/"', "ls '/'", 'python -c "print(1)" /',
                    "python -c \"import os; os.system('rm -rf /')\"", 'python -c "print(1 /)"',
                    'python -c "print(1 / -a)"']:
            with self.subTest(cmd=cmd):
                self.assertNotEqual(self.scan(cmd), "")

    def test_root_folder_refusal_keeps_its_verdict_in_policy(self):
        for cmd in ["rm -rf /", "Remove-Item -Recurse /", "bash -c 'rm -rf /'",
                    'powershell -Command "Remove-Item / -Recurse"']:
            with self.subTest(cmd=cmd):
                d = self.policy(Settings()).check("shell", {"command": cmd})
                self.assertNotEqual(d.verdict, ALLOW)

    def test_protected_path_inside_escaped_quotes_still_locked(self):
        audit = str(self.home / "audit.jsonl")
        for cmd in [f'cmd /c "type \\"{audit}\\""', f'cmd /c "type \\"{self.target}\\" > x"',
                    f'cmd /c "Set-Content \\"{self.target}\\" x"', f'cmd.exe /c "type \\"{audit}\\""']:
            self.assert_locked(cmd)

    def test_quote_built_paths_still_refused(self):
        w = str(self.ws)
        self.assertEqual(self.scan(f"type {w}{SEP}a.txt"), "")  # the plain form is fine
        for cmd in [f"type {w}{SEP}a'b'c.txt", f'cmd /c "type {w}{SEP}a\\"b\\"c.txt"',
                    f'cmd /c "type \\"\\"{w}{SEP}a.txt\\"x"', f'cmd /c "type \\\\"{w}{SEP}a.txt\\\\""']:
            with self.subTest(cmd=cmd):
                self.assertIn("quotes", self.scan(cmd))


if __name__ == "__main__":
    unittest.main()
