"""Build 38a: per-user installs ("Just me"). Fakes for the network, the signature check, the hash and the runner, so
nothing here downloads, runs or installs anything."""

from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from trigami import toolfolders, userinstall
from trigami.userinstall import Deps


def zip_bytes(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


class Fakes:
    """A tiny internet: url -> bytes. Records every call so a test can say what was (not) run."""

    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.web: dict[str, bytes] = {}
        self.sig = ("Valid", "CN=Microsoft Corporation, O=Microsoft Corporation, L=Redmond, S=WA, C=US")
        self.runs: list[list[str]] = []
        self.run_code = 0
        self.downloads: list[str] = []
        self.hash_override: str | None = None
        self.on_run = lambda argv: None
        self.sig_calls = 0
        self.order: list[str] = []
        self.counter = 0
        self.which_has = {"winget"}

    def get(self, url):
        if url not in self.web:
            raise OSError("404")
        return self.web[url]

    def download(self, url, dest):
        self.downloads.append(url)
        self.order.append("download")
        dest.write_bytes(self.get(url))

    def hasher(self, path):
        self.order.append("hash")
        return self.hash_override or hashlib.sha256(Path(path).read_bytes()).hexdigest()

    def run(self, argv, timeout, on_line, is_canceled=None):
        self.order.append("run")
        self.runs.append(list(argv))
        self.on_run(argv)
        on_line("working\n")
        return self.run_code

    def signature(self, path):
        self.order.append("signature")
        self.sig_calls += 1
        return self.sig

    def mkdtemp(self):
        self.counter += 1
        d = self.tmp / f"dl{self.counter}"
        d.mkdir()
        return d

    def deps(self, **kw):
        base = dict(get=self.get, download=self.download, hasher=self.hasher, run=self.run, signature=self.signature,
                    mkdtemp=self.mkdtemp, which=lambda n: "C:\\w\\winget.exe" if n in self.which_has else None)
        base.update(kw)
        return Deps(**base)


class Base(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.tmp = Path(self._t.name).resolve()
        self.local = self.tmp / "Local"
        self.local.mkdir()
        self.env = {"LOCALAPPDATA": str(self.local)}
        self.fk = Fakes(self.tmp)
        self.lines: list[str] = []


class DotnetTests(Base):
    def make_install(self):
        def on_run(argv):
            target = Path(argv[argv.index("-InstallDir") + 1])
            target.mkdir(parents=True, exist_ok=True)
            (target / "dotnet.exe").write_bytes(b"MZ")
        self.fk.on_run = on_run
        self.fk.web[userinstall.DOTNET_SCRIPT_URL] = b"# script"

    def test_signed_script_runs_with_the_right_arguments(self):
        self.make_install()
        res = userinstall.install_dotnet(self.lines.append, self.fk.deps(), self.env)
        self.assertTrue(res.ok, res.why)
        argv = self.fk.runs[0]
        self.assertEqual(argv[argv.index("-Channel") + 1], "8.0")
        self.assertEqual(Path(argv[argv.index("-InstallDir") + 1]), self.local / "Microsoft" / "dotnet")
        self.assertIn("-NoPath", argv)
        self.assertEqual(self.fk.order, ["download", "signature", "run"])  # signature is checked before anything runs
        self.assertTrue((self.local / "Microsoft" / "dotnet" / "dotnet.exe").exists())
        self.assertTrue(any("signed by Microsoft" in x for x in self.lines))

    def test_a_bad_signature_or_signer_refuses_to_run_the_script(self):
        self.make_install()
        for sig in (("NotSigned", ""), ("HashMismatch", "O=Microsoft Corporation"), ("Valid", "CN=Evil Corp, O=Evil Corp"),
                    ("Valid", "")):
            self.fk.runs.clear()
            self.fk.sig = sig
            res = userinstall.install_dotnet(self.lines.append, self.fk.deps(), self.env)
            self.assertFalse(res.ok, sig)
            self.assertIn("not signed by Microsoft", res.why)
            self.assertEqual(self.fk.runs, [], sig)  # never run

    def test_a_failing_installer_is_a_plain_failure(self):
        self.make_install()
        self.fk.run_code = 1
        res = userinstall.install_dotnet(self.lines.append, self.fk.deps(), self.env)
        self.assertFalse(res.ok)
        self.assertIn("exit code", res.why)

    def test_the_download_folder_is_removed(self):
        self.make_install()
        userinstall.install_dotnet(self.lines.append, self.fk.deps(), self.env)
        self.assertFalse((self.tmp / "dl1").exists())

    def test_the_signature_check_is_a_powershell_command_with_the_path_quoted(self):
        seen = []
        path = Path("C:/odd'name/x.ps1")
        userinstall._signature(path, run=lambda argv, t, cb: seen.append(argv))
        self.assertIn("Get-AuthenticodeSignature -LiteralPath '" + str(path).replace("'", "''") + "'", seen[0][-1])


INDEX = [
    {"version": "v23.1.0", "lts": False, "files": ["win-x64-zip"]},
    {"version": "v22.11.0", "lts": "Jod", "files": ["win-x64-zip", "win-x64-msi"]},
    {"version": "v20.18.0", "lts": "Iron", "files": ["win-x64-zip"]},
]


class NodeTests(Base):
    def stage(self, good_hash=True):
        name = "node-v22.11.0-win-x64.zip"
        z = zip_bytes({"node-v22.11.0-win-x64/node.exe": b"MZ", "node-v22.11.0-win-x64/npm.cmd": b"@echo"})
        h = hashlib.sha256(z).hexdigest() if good_hash else "0" * 64
        self.fk.web[userinstall.NODE_INDEX_URL] = json.dumps(INDEX).encode()
        self.fk.web[f"{userinstall.NODE_DIST}/v22.11.0/SHASUMS256.txt"] = f"{'a' * 64}  other.zip\n{h}  {name}\n".encode()
        self.fk.web[f"{userinstall.NODE_DIST}/v22.11.0/{name}"] = z

    def test_picks_the_latest_lts_not_the_current_release(self):
        self.assertEqual(userinstall.latest_node_lts(json.dumps(INDEX)), "v22.11.0")

    def test_installs_into_the_per_user_folder(self):
        self.stage()
        res = userinstall.install_node(self.lines.append, self.fk.deps(), self.env)
        self.assertTrue(res.ok, res.why)
        node = self.local / "Programs" / "Trigami Tools" / "node"
        self.assertTrue((node / "node.exe").exists() and (node / "npm.cmd").exists())
        self.assertEqual(self.fk.order, ["download", "hash"])  # the archive was hashed before it was unpacked

    def test_a_hash_mismatch_installs_nothing(self):
        self.stage(good_hash=False)
        res = userinstall.install_node(self.lines.append, self.fk.deps(), self.env)
        self.assertFalse(res.ok)
        self.assertIn("checksum", res.why)
        self.assertFalse((self.local / "Programs" / "Trigami Tools" / "node").exists())

    def test_a_missing_checksum_line_installs_nothing(self):
        self.stage()
        self.fk.web[f"{userinstall.NODE_DIST}/v22.11.0/SHASUMS256.txt"] = b"nothing useful\n"
        res = userinstall.install_node(self.lines.append, self.fk.deps(), self.env)
        self.assertFalse(res.ok)

    def test_a_previous_copy_is_replaced(self):
        self.stage()
        old = self.local / "Programs" / "Trigami Tools" / "node"
        old.mkdir(parents=True)
        (old / "stale.txt").write_text("x")
        self.assertTrue(userinstall.install_node(self.lines.append, self.fk.deps(), self.env).ok)
        self.assertFalse((old / "stale.txt").exists())


class GitTests(Base):
    def release(self, digest=True, body=""):
        asset = {"name": "MinGit-2.47.0-64-bit.zip", "browser_download_url": "https://github.com/x/MinGit-2.47.0-64-bit.zip"}
        z = zip_bytes({"cmd/git.exe": b"MZ", "mingw64/bin/x.dll": b"d"})
        h = hashlib.sha256(z).hexdigest()
        if digest:
            asset["digest"] = "sha256:" + h
        rel = {"assets": [{"name": "MinGit-2.47.0-busybox-64-bit.zip", "browser_download_url": "https://github.com/x/b.zip"},
                          {"name": "MinGit-2.47.0-arm64.zip", "browser_download_url": "https://github.com/x/a.zip"}, asset],
               "body": body or f"| MinGit-2.47.0-64-bit.zip | {h} |"}
        self.fk.web[userinstall.GIT_RELEASE_URL] = json.dumps(rel).encode()
        self.fk.web[asset["browser_download_url"]] = z
        return h

    def test_installs_from_the_asset_digest(self):
        self.release()
        res = userinstall.install_git(self.lines.append, self.fk.deps(), self.env)
        self.assertTrue(res.ok, res.why)
        self.assertTrue((self.local / "Programs" / "Trigami Tools" / "git" / "cmd" / "git.exe").exists())

    def test_falls_back_to_the_release_notes_table(self):
        self.release(digest=False)
        self.assertTrue(userinstall.install_git(self.lines.append, self.fk.deps(), self.env).ok)

    def test_no_published_hash_means_no_install(self):
        self.release(digest=False, body="no table here")
        res = userinstall.install_git(self.lines.append, self.fk.deps(), self.env)
        self.assertFalse(res.ok)
        self.assertEqual(self.fk.downloads, [])

    def test_a_hash_mismatch_installs_nothing(self):
        self.release()
        self.fk.hash_override = "f" * 64
        res = userinstall.install_git(self.lines.append, self.fk.deps(), self.env)
        self.assertFalse(res.ok)
        self.assertFalse((self.local / "Programs" / "Trigami Tools" / "git").exists())

    def test_a_bundled_copy_is_used_first_with_no_download(self):
        z = self.tmp / "bundled.zip"
        z.write_bytes(zip_bytes({"cmd/git.exe": b"MZ"}))
        res = userinstall.install_git(self.lines.append, self.fk.deps(bundled_git=lambda: z), self.env)
        self.assertTrue(res.ok, res.why)
        self.assertEqual((self.fk.downloads, self.fk.web), ([], {}))


class ZipSafetyTests(Base):
    def test_a_zip_slip_entry_refuses_the_whole_zip(self):
        for name in ("../evil.txt", "a/../../evil.txt", "/abs.txt", "C:/abs.txt"):
            z = self.tmp / "bad.zip"
            z.write_bytes(zip_bytes({"good.txt": b"1", name: b"2"}))
            out = self.tmp / "out"
            out.mkdir(exist_ok=True)
            with self.assertRaises(OSError, msg=name):
                userinstall.safe_extract(z, out)
            self.assertFalse((out / "good.txt").exists(), name)  # nothing was extracted
            self.assertFalse((self.tmp / "evil.txt").exists())


class WingetUserTests(Base):
    def test_scope_user_is_passed(self):
        res = userinstall.install_winget_user("JRSoftware.InnoSetup", self.lines.append, self.fk.deps())
        self.assertTrue(res.ok)
        argv = self.fk.runs[0]
        self.assertEqual(argv[argv.index("--scope") + 1], "user")
        self.assertIn("JRSoftware.InnoSetup", argv)

    def test_no_per_user_installer_says_it_needs_everyone(self):
        self.fk.run_code = userinstall.NO_APPLICABLE_INSTALLER
        res = userinstall.install_winget_user("Some.Package", self.lines.append, self.fk.deps())
        self.assertFalse(res.ok)
        self.assertTrue(res.needs_machine)
        self.assertIn("needs Everyone on this PC", res.why)

    def test_no_winget(self):
        self.fk.which_has = set()
        self.assertFalse(userinstall.install_winget_user("X", self.lines.append, self.fk.deps()).ok)

    def test_dispatch_only_knows_the_table(self):
        self.assertFalse(userinstall.install("Evil.Package", self.lines.append, self.fk.deps(), self.env).ok)


class CommandEnvTests(Base):
    def test_dotnet_root_and_telemetry_opt_out(self):
        env = userinstall.command_env(self.env)
        self.assertEqual(env, {})  # no per-user .NET yet: nothing is added
        d = self.local / "Microsoft" / "dotnet"
        d.mkdir(parents=True)
        (d / "dotnet.exe").write_bytes(b"MZ")
        env = userinstall.command_env(self.env)
        self.assertEqual(env["DOTNET_ROOT"], str(d))
        self.assertEqual(env["DOTNET_CLI_TELEMETRY_OPTOUT"], "1")

    def test_path_folders_lists_only_what_exists(self):
        self.assertEqual(userinstall.path_folders(self.env), [])
        for rel in ("Microsoft/dotnet", "Programs/Trigami Tools/node", "Programs/Trigami Tools/git/cmd"):
            (self.local / rel).mkdir(parents=True)
        got = [Path(p) for p in userinstall.path_folders(self.env)]
        self.assertEqual(got, [self.local / "Microsoft" / "dotnet", self.local / "Programs" / "Trigami Tools" / "node",
                               self.local / "Programs" / "Trigami Tools" / "git" / "cmd"])

    def test_known_paths_feed_stack_find_tool(self):
        from trigami import stack
        d = self.local / "Microsoft" / "dotnet"
        d.mkdir(parents=True)
        (d / "dotnet.exe").write_bytes(b"MZ")
        found = stack.find_tool("dotnet", which=lambda n: None, environ=self.env,
                                exists=lambda p: str(p).startswith(str(self.local)) and os.path.exists(p))
        self.assertEqual(found, str(d / "dotnet.exe"))

    def test_the_shell_env_carries_dotnet_root(self):
        from unittest import mock
        from trigami.tools import Toolbox
        d = self.local / "Microsoft" / "dotnet"
        d.mkdir(parents=True)
        (d / "dotnet.exe").write_bytes(b"MZ")
        ws = self.tmp / "ws"
        ws.mkdir()
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.local)}):
            tb = Toolbox(ws)
            env = tb._shell_env()
        if os.name == "nt":
            self.assertEqual(env.get("DOTNET_ROOT"), str(d))
            self.assertEqual(env.get("DOTNET_CLI_TELEMETRY_OPTOUT"), "1")


class ToolFolderExceptionTests(Base):
    """The per-user .NET folder is inside the profile, which tool folders normally refuse; exactly that folder is allowed."""

    def test_only_the_dotnet_home_is_allowed(self):
        from unittest import mock
        if os.name != "nt":
            self.skipTest("tool folders are Windows only")
        prof = self.tmp / "Users" / "me"
        local = prof / "AppData" / "Local"
        dn = local / "Microsoft" / "dotnet"
        other = local / "Microsoft" / "other"
        dn.mkdir(parents=True)
        other.mkdir(parents=True)
        (dn / "sub").mkdir()
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local), "USERPROFILE": str(prof)}):
            self.assertTrue(toolfolders.safe_folder(dn)[0])
            self.assertFalse(toolfolders.safe_folder(other)[0])
            self.assertFalse(toolfolders.safe_folder(dn / "sub")[0])
            (dn / "dotnet.exe").write_bytes(b"MZ")
            ok, folder = toolfolders.check_program(self.tmp / "home", dn / "dotnet.exe")
            self.assertTrue(ok)
            self.assertEqual(Path(folder), dn.resolve())


class SwapAndRedirectTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def _tree(self, name, files):
        d = self.tmp / name
        d.mkdir()
        for f, data in files.items():
            p = d / f
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        return d

    def test_swap_replaces_and_removes_old(self):
        final = self._tree("node", {"node.exe": b"old"})
        new = self._tree("new", {"node.exe": b"new"})
        userinstall._swap_in(new, final, "node.exe")
        self.assertEqual((final / "node.exe").read_bytes(), b"new")
        self.assertFalse((self.tmp / "node.old").exists())
        self.assertFalse((final / "new").exists())

    def test_swap_rename_failure_is_a_plain_message(self):
        from unittest import mock
        final = self._tree("node", {"node.exe": b"old"})
        new = self._tree("new", {"node.exe": b"new"})
        with mock.patch("os.replace", side_effect=PermissionError):
            with self.assertRaises(userinstall.SwapError) as cm:
                userinstall._swap_in(new, final, "node.exe")
        self.assertIn("close programs using node", str(cm.exception))
        self.assertEqual((final / "node.exe").read_bytes(), b"old")

    def test_swap_missing_program_restores_old(self):
        final = self._tree("git", {"cmd/git.exe": b"old"})
        new = self._tree("new", {"readme.txt": b"x"})
        with self.assertRaises(userinstall.SwapError):
            userinstall._swap_in(new, final, "cmd/git.exe")
        self.assertEqual((final / "cmd" / "git.exe").read_bytes(), b"old")
        self.assertFalse((self.tmp / "git.old").exists())

    def test_redirect_hosts(self):
        ok = userinstall.redirect_allowed
        self.assertTrue(ok("https://objects.githubusercontent.com/x"))
        self.assertTrue(ok("https://release-assets.githubusercontent.com/x"))
        self.assertFalse(ok("http://github.com/x"))
        self.assertFalse(ok("https://evil.example.com/x"))
        self.assertFalse(ok("https://notgithub.com/x"))

    def test_redirect_handler_refuses_http_and_foreign(self):
        import urllib.request
        h = userinstall._SafeRedirect()
        req = urllib.request.Request("https://github.com/a")
        for bad in ("http://github.com/b", "https://evil.example.com/b"):
            with self.assertRaises(OSError):
                h.redirect_request(req, None, 302, "Found", {}, bad)
        got = h.redirect_request(req, None, 302, "Found", {}, "https://objects.githubusercontent.com/b")
        self.assertEqual(got.full_url, "https://objects.githubusercontent.com/b")


if __name__ == "__main__":
    unittest.main()
