"""Build 84 security review fixes (F1): the token wildcard read, the wipe and program lines, encoded commands, MCP arguments.

Everything runs against temp folders and the temp LOCALAPPDATA of tests/conftest.py. Commands are only judged, never run."""

from __future__ import annotations

import base64
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami.config import Settings, with_braveheart
from trigami.guard import HardDeny
from trigami.policy import Policy
from trigami.wisdom import _key_file

from .test_build84_bh_today import Env, rooted_wildcard
from .test_build84_protect_lines import ALL, PKG
from .test_policy import fake_which, public_resolver


def enc(text: str) -> str:
    return base64.b64encode(text.encode("utf-16-le")).decode()


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = Env()
        cls.addClassCleanup(cls.env.tmp.cleanup)

    def pol(self, protect=ALL, *, bh=True, hard=None, ws=None) -> Policy:
        st = with_braveheart(Settings(), protect) if bh else Settings()
        return Policy(ws or self.env.ws, settings=st, hard_deny=hard or self.env.hard, resolver=public_resolver, which=fake_which)

    def sh(self, cmd, protect=ALL, **kw):
        return self.pol(protect, **kw).check("shell", {"command": cmd})

    def assertDenied(self, cmd, rule, protect=ALL, **kw):
        d = self.sh(cmd, protect, **kw)
        self.assertEqual((d.verdict, d.rule), ("deny", rule), f"{cmd[:100]} -> {d.reason}")
        return d


class TokenWildcardRead(Base):
    """H2: `type %USERPROFILE%\\.trigami\\gu*.json` names no literal gui.json, yet reads the page's sign-in token."""

    def spellings(self, tail):
        h = self.env.home
        return [rf"%USERPROFILE%\.trigami\{tail}", rf"$env:USERPROFILE\.trigami\{tail}", rf"${{env:USERPROFILE}}\.trigami\{tail}",
                rf"$HOME\.trigami\{tail}", f"~/.trigami/{tail.replace(chr(92), '/')}", rf"{h}\{tail}",
                rf"%USERPROFILE%\.tr*\{tail}", rf"$env:TRIGAMI_HOME\{tail}", rf"%TRIGAMI_HOME%\{tail}"]

    def test_every_reader_every_spelling_is_refused(self):
        readers = ("type {p}", "Get-Content {p}", "cat {p}", "gc {p}", "Select-String -Pattern token {p}", "findstr token {p}",
                   "copy {p} x.txt", "more {p}", "Get-Content -Path:{p}")
        for tail in ("gu*.json", "g?i.json", "*.json", "*", "[g]ui.json", "gui.js*"):
            for p in self.spellings(tail):
                for r in readers:
                    cmd = r.format(p=p)
                    with self.subTest(cmd=cmd[:90]):
                        self.assertDenied(cmd, "braveheart.config_file")

    def test_line_off_allows(self):
        d = self.sh(r"type %USERPROFILE%\.trigami\gu*.json", ALL - {"protect_settings"})
        self.assertEqual((d.verdict, d.rule), ("allow", "braveheart"))

    def test_other_reads_of_the_home_stay_allowed(self):
        h = self.env.home
        for cmd in (rf"type {h}\audit.jsonl", rf"type %USERPROFILE%\.trigami\logs\*.log", rf"dir {h}\logs\*.log",
                    rf"type {h}\audit.j*"):
            with self.subTest(cmd=cmd):
                d = self.sh(cmd)
                self.assertEqual((d.verdict, d.rule), ("allow", "braveheart"), d.reason)

    def test_the_key_folder_with_a_wildcard(self):
        keydir = _key_file().parent
        for cmd in (rf"type {keydir.parent}\{keydir.name[:6]}*\approval.key", rf"type %LOCALAPPDATA%\{keydir.name[:6]}*\approval.key",
                    rf"gc $env:LOCALAPPDATA\Trigami?isdomKey\*", rf"type %LOCALAPPDATA%\Packages\*\LocalCache\Local\{keydir.name}\x"):
            with self.subTest(cmd=cmd):
                self.assertDenied(cmd, "braveheart.config_file")
        self.assertEqual(self.sh(r"type %LOCALAPPDATA%\Programs\*.txt").rule, "braveheart")

    def test_an_encoded_command_with_the_wildcard(self):
        cmd = "powershell -enc " + enc(r"type $env:USERPROFILE\.trigami\gu*.json")
        self.assertDenied(cmd, "braveheart.config_file")

    def test_the_rooted_path_after_a_parameter_name(self):
        """L2: `-Path:\\Users\\...\\.tr*\\config.toml` is a drive-less rooted path too."""
        for param in ("-Path:", "-LiteralPath:", "-path:"):
            cmd = f"Set-Content {param}{rooted_wildcard(self.env.home)}\\config.toml x"
            with self.subTest(cmd=cmd[-60:]):
                self.assertDenied(cmd, "braveheart.config_file")
        guard = self.env.hard
        self.assertEqual(guard._rooted_glob_hit(r"Get-Content C:\nowhere\x.txt", str(self.env.ws)), "")

    def test_relative_home_ends_at_a_redirect_or_brace(self):
        for tail in (">x", "<x", "}", "}x"):
            self.assertTrue(HardDeny._RELATIVE_HOME.search(f"cd .trigami{tail}"), tail)
        self.assertFalse(HardDeny._RELATIVE_HOME.search("cd .trigami2"))


class EncodedCommands(Base):
    """M3: an encoded command is read; the text it carries is judged by the wipe and program lines."""

    ONLY_DESTRUCTIVE = frozenset({"protect_destructive"})
    ONLY_PROGRAM = frozenset({"protect_program"})

    def test_an_encoded_wipe_is_denied_with_settings_off(self):
        for flag in ("-enc", "-e", "-ec", "-EncodedCommand", "-en", "/enc"):
            for exe in ("powershell", "pwsh", "powershell.exe"):
                cmd = f"{exe} -NoProfile {flag} " + enc(r"Remove-Item -Recurse -Force C:\ ")
                with self.subTest(cmd=cmd[:50]):
                    self.assertDenied(cmd, "braveheart.destructive", self.ONLY_DESTRUCTIVE)
        for text in (r"Format-Volume -DriveLetter D", "format /q D:", "rd /s /q %USERPROFILE%"):
            self.assertDenied("powershell -enc " + enc(text), "braveheart.destructive", self.ONLY_DESTRUCTIVE)

    def test_an_encoded_write_into_the_program_folder(self):
        cmd = "powershell -EncodedCommand " + enc(rf"Set-Content {PKG}\guard.py x")
        self.assertDenied(cmd, "braveheart.program_files", self.ONLY_PROGRAM)

    def test_nested_encoding(self):
        inner = "powershell -enc " + enc(r"Remove-Item -Recurse -Force C:\ ")
        self.assertDenied("powershell -enc " + enc(inner), "braveheart.destructive", self.ONLY_DESTRUCTIVE)

    def test_one_that_cannot_be_read_is_refused_under_either_line(self):
        cmd = "powershell -enc A///////////////////"
        self.assertDenied(cmd, "braveheart.destructive", self.ONLY_DESTRUCTIVE)
        self.assertDenied(cmd, "braveheart.program_files", self.ONLY_PROGRAM)
        off = self.sh(cmd, frozenset())
        self.assertEqual((off.verdict, off.rule), ("allow", "braveheart"))

    def test_a_harmless_encoded_command_stays_allowed(self):
        cmd = "powershell -enc " + enc("Get-Date; Write-Output hello")
        d = self.sh(cmd, self.ONLY_DESTRUCTIVE | self.ONLY_PROGRAM)
        self.assertEqual((d.verdict, d.rule), ("allow", "braveheart"), d.reason)

    def test_line_off_allows_the_wipe(self):
        cmd = "powershell -enc " + enc(r"Remove-Item -Recurse -Force C:\ ")
        d = self.sh(cmd, frozenset())
        self.assertEqual((d.verdict, d.rule), ("allow", "braveheart"))


class WipeList(Base):
    WIPES = (
        "Format-Volume -DriveLetter D", "Get-Volume | Format-Volume", "Clear-Disk -Number 1 -RemoveData", "Clear-Disk -Number 1",
        "Initialize-Disk -Number 1 -RemoveData", "Remove-Partition -DriveLetter D", "Get-Partition | Remove-Partition", "diskpart",
        "diskpart /s wipe.txt", r"cipher /w:C:\ ", "cipher /w:D:", "format /q D:", "format /fs:ntfs /q d:", "format.com D:", "format d: /q",
        "Remove-Item -Recurse:$true C:\\", "Remove-Item C:\\ -Recurse:$true -Force", "rm -r:1 /", "Remove-Item -Path:C:\\ -Recurse",
        "Remove-Item -LiteralPath:$HOME -Recurse", "gci C:\\ | ri -r", "gci C:\\ -Force | Remove-Item -Recurse -Force",
        "Get-ChildItem C:\\ -Recurse | Remove-Item", "Get-ChildItem -Path:C:\\ -Recurse | Remove-Item -Force", "ls $HOME -rec | rm",
        "Get-ChildItem C:\\ -Recurse | Where-Object Name -like x | Remove-Item", "dir %SystemDrive%\\ -Recurse | ri", "gci C:\\* -r | ri",
    )
    NOT_WIPES = (
        "Initialize-Disk -Number 1", "Remove-Item -Recurse:$false C:\\", "Get-ChildItem C:\\ | Select-Object Name",
        "Get-ChildItem C:\\ -Recurse | Select-String x", "gci .\\build | ri -r", "Get-ChildItem build -Recurse | Remove-Item",
        "echo format c:", "Write-Output 'Format-Volume is dangerous'", "ri -r build", "cipher /e secret.txt", "cipher",
        "$s = '{0:N2}' -f 3; echo $s", "gci C:\\ | Select-Object -First 3", "Remove-Item C:\\temp\\x.txt",
        "gci C:\\Users\\me\\proj | ri -r",
    )

    def test_each_wipe_is_denied_and_the_line_off_allows(self):
        for cmd in self.WIPES:
            with self.subTest(cmd=cmd):
                self.assertDenied(cmd, "braveheart.destructive")
                d = self.sh(cmd, ALL - {"protect_destructive"})
                self.assertEqual((d.verdict, d.rule), ("allow", "braveheart"), d.reason)

    def test_what_is_not_a_wipe_stays_allowed(self):
        for cmd in self.NOT_WIPES:
            with self.subTest(cmd=cmd):
                d = self.sh(cmd)
                self.assertEqual((d.verdict, d.rule), ("allow", "braveheart"), d.reason)

    def test_the_variable_and_home_deletes_deny(self):
        """H3: checked, not assumed (commit 496eb19)."""
        for cmd in (r"Remove-Item -Recurse -Force $HOME", r"Remove-Item -Recurse -Force $env:USERPROFILE",
                    r"Remove-Item -Recurse -Force %USERPROFILE%", r"Remove-Item -Recurse -Force ~", r"Remove-Item -Recurse -Force %SystemDrive%\ ",
                    r"rd /s /q %USERPROFILE%", "rm -rf $HOME", r"Remove-Item -Recurse -Force ${env:USERPROFILE}"):
            with self.subTest(cmd=cmd):
                d = self.sh(cmd)
                self.assertEqual(d.verdict, "deny", cmd)
                self.assertTrue(d.rule.startswith("braveheart."), d.rule)
                d = self.sh(cmd, frozenset())
                self.assertEqual((d.verdict, d.rule), ("allow", "braveheart"))

    def test_braveheart_off_verdicts_are_unchanged(self):
        """The shared deny list is untouched: with Braveheart off none of the new wipes is a `shell.blocked` deny by the new rules."""
        for cmd in ("Format-Volume -DriveLetter D", "diskpart", "cipher /w:C:\\", "Clear-Disk -Number 1 -RemoveData",
                    "Remove-Item -Recurse:$true C:\\", "gci C:\\ | ri -r", "format.com D:", "format /q D:"):
            with self.subTest(cmd=cmd):
                d = self.sh(cmd, bh=False)
                self.assertNotIn("braveheart", d.rule)
                self.assertNotEqual(d.reason, "braveheart does not unlock a command that wipes a drive")
        # Remove-Partition and the rest were never in the normal deny list: still not a `shell.blocked` verdict
        self.assertNotEqual(self.sh("Format-Volume -DriveLetter D", bh=False).rule, "shell.blocked")
        self.assertNotEqual(self.sh("Remove-Item -Recurse:$true C:\\", bh=False).rule, "shell.blocked")


class ProgramFolder(unittest.TestCase):
    """M5 and L1: a packaged install folder under LOCALAPPDATA, spelled with variables, and the folders above it."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        base = Path(cls.tmp.name).resolve()
        cls.localapp = base / "AppData" / "Local"
        cls.install = cls.localapp / "Programs" / "Trigami"
        cls.install.mkdir(parents=True)
        cls.ws = base / "ws"
        cls.ws.mkdir()
        cls.home = base / "user" / ".trigami"
        cls.home.mkdir(parents=True)
        cls.patches = [mock.patch.dict(os.environ, {"LOCALAPPDATA": str(cls.localapp)}),
                       mock.patch("trigami.frozen.install_dir", return_value=cls.install)]
        for p in cls.patches:
            p.start()
            cls.addClassCleanup(p.stop)
        cls.hard = HardDeny.build(cls.home)

    def check(self, cmd, protect=ALL):
        pol = Policy(self.ws, settings=with_braveheart(Settings(), protect), hard_deny=self.hard, resolver=public_resolver,
                     which=fake_which)
        return pol.check("shell", {"command": cmd})

    ONLY_PROGRAM = frozenset({"protect_program"})

    def test_variable_spellings_of_the_install_folder(self):
        for cmd in (r"Set-Content $env:LOCALAPPDATA\Programs\Trigami\Trigami.exe x", r"del %LOCALAPPDATA%\Programs\Trigami\Trigami.exe",
                    r"Set-Content ${env:LOCALAPPDATA}\Programs\Trigami\a x", r"rm -r $env:localappdata\programs\trigami",
                    rf"Set-Content {self.install}\x.exe y"):
            with self.subTest(cmd=cmd):
                d = self.check(cmd, self.ONLY_PROGRAM)
                self.assertEqual((d.verdict, d.rule), ("deny", "braveheart.program_files"), d.reason)
                d = self.check(cmd, ALL - {"protect_program"})
                self.assertEqual(d.verdict, "allow", d.reason)

    def test_removing_or_moving_a_parent_folder(self):
        parent = self.install.parent
        for cmd in (rf"rm -r {parent}", rf"Remove-Item -Recurse -Force {parent}", rf"cd {parent}; rm -r Trigami",
                    rf"cd {parent}; Remove-Item -Recurse Trigami", r"rm -r $env:LOCALAPPDATA\Programs", r"Remove-Item -Recurse %LOCALAPPDATA%\Programs",
                    rf"mv {parent} {parent}x", rf"Move-Item {parent} elsewhere", rf"cd {parent}; ren Trigami T2",
                    r"Remove-Item -Recurse $env:LOCALAPPDATA"):
            with self.subTest(cmd=cmd):
                d = self.check(cmd, self.ONLY_PROGRAM)
                self.assertEqual((d.verdict, d.rule), ("deny", "braveheart.program_files"), d.reason)

    def test_reading_the_parent_stays_allowed(self):
        parent = self.install.parent
        for cmd in (rf"dir {parent}", rf"cd {parent}; dir", r"Get-ChildItem $env:LOCALAPPDATA\Programs", rf"rm {parent}\other.txt",
                    r"Remove-Item $env:LOCALAPPDATA\Temp\x.txt"):
            with self.subTest(cmd=cmd):
                d = self.check(cmd, self.ONLY_PROGRAM)
                self.assertEqual((d.verdict, d.rule), ("allow", "braveheart"), d.reason)

    def test_mcp_argument_with_a_non_ascii_path(self):
        """L1: the strings are looked at, not their JSON, which escapes a non-ASCII profile path."""
        base = Path(self.tmp.name) / "profil\u00e9"
        install = base / "Programs" / "Trigami"
        install.mkdir(parents=True)
        with mock.patch("trigami.frozen.install_dir", return_value=install):
            hard = HardDeny.build(self.home)
        pol = Policy(self.ws, settings=with_braveheart(Settings(), self.ONLY_PROGRAM), hard_deny=hard, resolver=public_resolver,
                     which=fake_which)
        pol.register_mcp({"srv__fs": ("srv", "h")}, lambda: {}, lambda s: True)
        d = pol.check("srv__fs", {"path": str(install / "x.exe")})
        self.assertEqual((d.verdict, d.rule), ("deny", "braveheart.program_files"), d.reason)
        d = pol.check("srv__fs", {"path": str(self.ws / "x.txt")})
        self.assertEqual(d.verdict, "allow")


class McpArguments(Base):
    """M6: every string of an MCP call is judged like an extension's, so any file of the home is covered under protect_settings."""

    def policy(self, protect=ALL):
        pol = self.pol(protect)
        pol.register_mcp({"srv__fs": ("srv", "h")}, lambda: {}, lambda s: True)
        return pol

    def test_files_of_the_home_beyond_the_named_list(self):
        keydir = _key_file().parent
        for name in ("audit.jsonl", "integrity.json", "wisdom.sqlite3", "license.json", "memory.sqlite3"):
            with self.subTest(name=name):
                d = self.policy().check("srv__fs", {"path": str(self.env.home / name)})
                self.assertEqual((d.verdict, d.rule), ("deny", "braveheart.config_file"), d.reason)
                d = self.policy(ALL - {"protect_settings"}).check("srv__fs", {"path": str(self.env.home / name)})
                self.assertEqual((d.verdict, d.rule), ("allow", "braveheart"))
        d = self.policy().check("srv__fs", {"nested": [{"p": str(keydir / "approval.key")}]})
        self.assertEqual((d.verdict, d.rule), ("deny", "braveheart.config_file"), d.reason)

    def test_ordinary_arguments_are_untouched(self):
        d = self.policy().check("srv__fs", {"path": str(self.env.ws / "a.txt"), "text": "hello"})
        self.assertEqual((d.verdict, d.rule), ("allow", "braveheart"))

    def test_a_non_ascii_home_in_the_spend_and_config_branches(self):
        base = Path(self.env.tmp.name) / "us\u00e9r"
        home = base / ".trigami"
        home.mkdir(parents=True)
        hard = HardDeny.build(home)
        pol = Policy(self.env.ws, settings=with_braveheart(Settings()), hard_deny=hard, resolver=public_resolver, which=fake_which)
        pol.register_mcp({"srv__fs": ("srv", "h")}, lambda: {}, lambda s: True)
        d = pol.check("srv__fs", {"path": str(home / "audit.jsonl")})
        self.assertEqual((d.verdict, d.rule), ("deny", "braveheart.config_file"), d.reason)


class EditFileSize(Base):
    """Info: under Braveheart the 1 MB check judges the text an edit inserts, not the file it leaves."""

    def edit(self, new_text, whole, protect=ALL):
        pol = self.pol(protect)
        pol.edit_result = lambda args: whole
        return pol.check("edit_file", {"path": str(self.env.ws / "big.txt"), "old_text": "a", "new_text": new_text})

    def test_a_small_edit_to_a_big_file_is_allowed(self):
        d = self.edit("b", "x" * 2_000_000)
        self.assertEqual((d.verdict, d.rule), ("allow", "braveheart"), d.reason)

    def test_a_big_insert_is_refused(self):
        d = self.edit("b" * 1_000_001, "x" * 1_000_002)
        self.assertEqual((d.verdict, d.rule), ("deny", "braveheart.too_large"), d.reason)
        d = self.edit("b" * 1_000_001, "x" * 1_000_002, ALL - {"protect_destructive"})
        self.assertEqual(d.verdict, "allow")

    def test_write_file_still_judges_its_content_and_the_edit_leaves_no_state(self):
        pol = self.pol()
        big = {"path": str(self.env.ws / "w.txt"), "content": "a" * 1_000_001}
        self.assertEqual(pol.check("write_file", big).rule, "braveheart.too_large")
        pol.edit_result = lambda args: "x" * 10
        pol.check("edit_file", {"path": str(self.env.ws / "w.txt"), "old_text": "a", "new_text": "b"})
        self.assertEqual(pol.check("write_file", big).rule, "braveheart.too_large")
        self.assertEqual(pol.check("write_file", {**big, "new_text": "tiny"}).rule, "braveheart.too_large")


if __name__ == "__main__":
    unittest.main()
