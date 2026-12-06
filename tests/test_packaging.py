"""M8 packaging: the pure parts of packaging/build.py, the frozen-build helpers and the uninstall steps.
Nothing here runs Nuitka, Inno Setup or a real model."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import brand, frozen, uninstall, __version__

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("trigami_build", ROOT / "packaging" / "build.py")
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)


class VersionTests(unittest.TestCase):
    def test_reads_version_and_build_from_the_source(self):
        self.assertEqual(build.read_version(), __version__)
        self.assertEqual(build.read_build(), brand.BUILD)

    def test_windows_version_has_four_numeric_parts(self):
        self.assertEqual(build.windows_version("0.1.0", "7"), "0.1.0.7")
        self.assertEqual(build.windows_version("1.2", "x"), "1.2.0.0")
        self.assertEqual(build.windows_version("2.0.1rc1", "3"), "2.0.0.3")


class DataFileTests(unittest.TestCase):
    def test_every_runtime_data_kind_is_found_without_a_list(self):
        files = build.runtime_data_files()
        for needle in ("ui/static/app.js", "ui/static/index.html", "ui/static/trigami.ico", "ui/help/index.json",
                       "ui/help/getting-started.md", "rigscore/calibration.json", "setup/catalog.json",
                       "extensions/builtin/word_count/trigami-extension.toml", "licensing/plans.json",
                       "extensions/sdk/trigami_sdk.py.txt"):
            self.assertIn(needle, files)
        self.assertTrue(any(f.startswith("ui/static/fonts/") for f in files))
        self.assertTrue(any(f.startswith("ui/static/logo") for f in files))
        self.assertFalse(any(f.endswith(".py") or "__pycache__" in f for f in files))

    def test_nuitka_takes_the_whole_package_data_by_pattern(self):
        cmd = build.nuitka_command("py", "0.1.0", "1", Path("out"), "abc123")
        self.assertIn("--include-package-data=trigami", cmd)
        self.assertIn("--include-package=trigami", cmd)

    def test_source_hash_changes_with_a_file(self):
        with tempfile.TemporaryDirectory() as d:
            pkg = Path(d)
            (pkg / "a.txt").write_text("1")
            first = build.source_hash(pkg)
            (pkg / "a.txt").write_text("2")
            self.assertNotEqual(first, build.source_hash(pkg))
            self.assertEqual(len(first), 10)


class CommandTests(unittest.TestCase):
    def test_nuitka_command(self):
        cmd = build.nuitka_command("py", "0.1.0", "4", Path("out"), "abc123")
        self.assertEqual(cmd[:3], ["py", "-m", "nuitka"])
        for flag in ("--mode=onefile", "--windows-console-mode=force", "--file-version=0.1.0.4",
                     "--output-filename=trigami.exe", "--onefile-tempdir-spec={CACHE_DIR}/Trigami/0.1.0-abc123"):
            self.assertIn(flag, cmd)
        self.assertTrue(cmd[-1].endswith("entry.py"))
        self.assertNotIn("--include-package=webview", cmd)  # Nuitka's always-on pywebview plugin owns it; both together crash

    def test_pyinstaller_fallback_command(self):
        cmd = build.pyinstaller_command("py", Path("out"), Path("work"))
        self.assertIn("--onefile", cmd)
        self.assertIn("trigami", cmd)

    def test_iscc_command_passes_versions_and_paths(self):
        cmd = build.iscc_command("ISCC.exe", "0.1.0", "4", Path("dist/trigami.exe"), Path("dist"))
        self.assertIn("/DAppVersion=0.1.0", cmd)
        self.assertIn("/DAppBuild=4", cmd)
        self.assertIn("/DWinVersion=0.1.0.4", cmd)
        self.assertNotIn("/DSigned=1", cmd)
        self.assertTrue(cmd[-1].endswith("trigami.iss"))

    def test_iscc_command_signs_only_with_a_template(self):
        cmd = build.iscc_command("ISCC.exe", "0.1.0", "4", Path("t.exe"), Path("dist"), sign_template="signtool sign $f")
        self.assertIn("/DSigned=1", cmd)
        self.assertIn("/Strigami=signtool sign $f", cmd)

    def test_the_installer_script_exists_and_is_per_user(self):
        text = (ROOT / "packaging" / "trigami.iss").read_text(encoding="utf-8")
        self.assertIn("PrivilegesRequired=lowest", text)
        self.assertIn("--internal-uninstall-cleanup", text)
        self.assertIn("--internal-terminal", text)


class SigningTests(unittest.TestCase):
    def test_skipped_without_a_certificate(self):
        self.assertIsNone(build.signing_config({}))
        self.assertIsNone(build.signing_config({"TRIGAMI_SIGN_PASSWORD": "x"}))

    def test_pfx_and_store_configs(self):
        pfx = build.signing_config({"TRIGAMI_SIGN_PFX": "c.pfx", "TRIGAMI_SIGN_PASSWORD": "pw"})
        cmd = build.signtool_command("signtool.exe", pfx, Path("trigami.exe"))
        self.assertEqual(cmd[:2], ["signtool.exe", "sign"])
        self.assertIn("/f", cmd)
        self.assertIn("pw", cmd)
        self.assertIn("/tr", cmd)
        store = build.signing_config({"TRIGAMI_SIGN_THUMBPRINT": "ABCD", "TRIGAMI_SIGN_TIMESTAMP": "http://t"})
        cmd = build.signtool_command("signtool.exe", store, Path("trigami.exe"))
        self.assertIn("/sha1", cmd)
        self.assertIn("http://t", cmd)
        self.assertTrue(build.inno_sign_template("st.exe", store).endswith("$f"))

    AZURE_ENV = {"TRIGAMI_SIGN_ENDPOINT": "https://eus.codesigning.azure.net/", "TRIGAMI_SIGN_ACCOUNT": "ExampleAccount",
                 "TRIGAMI_SIGN_PROFILE": "example-profile"}

    def test_azure_needs_all_three_variables(self):
        for missing in self.AZURE_ENV:
            env = {k: v for k, v in self.AZURE_ENV.items() if k != missing}
            self.assertIsNone(build.signing_config(env))
        cfg = build.signing_config(self.AZURE_ENV)
        self.assertEqual(cfg["kind"], "azure")
        self.assertEqual(cfg["timestamp"], "http://timestamp.acs.microsoft.com")

    def test_azure_metadata_file_and_signtool_command(self):
        cfg = build.signing_config(self.AZURE_ENV)
        dlib = r"C:\t\bin\x64\Azure.CodeSigning.Dlib.dll"
        with tempfile.TemporaryDirectory() as d:
            meta = build.write_azure_metadata(cfg, Path(d))
            self.assertEqual(json.loads(meta.read_text(encoding="utf-8")),
                             {"Endpoint": "https://eus.codesigning.azure.net/", "CodeSigningAccountName": "ExampleAccount",
                              "CertificateProfileName": "example-profile"})
            cfg = dict(cfg, dlib=dlib, metadata=str(meta))
        cmd = build.signtool_command("signtool.exe", cfg, Path("trigami.exe"))
        self.assertEqual(cmd[:10], ["signtool.exe", "sign", "/v", "/debug", "/fd", "SHA256", "/tr",
                                    "http://timestamp.acs.microsoft.com", "/td", "SHA256"])
        self.assertEqual(cmd[10:12], ["/dlib", dlib])
        self.assertEqual(cmd[12], "/dmdf")
        self.assertEqual(cmd[-1], "trigami.exe")
        tpl = build.inno_sign_template(r"C:\Program Files\st.exe", cfg)
        self.assertIn("/dlib", tpl)
        self.assertNotIn('"', tpl)
        self.assertTrue(tpl.endswith(" $f"))

    def test_find_dlib_in_package_layout(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(build.find_dlib(Path(d)))
            bin_ = Path(d) / "Pkg" / "bin"
            (bin_ / "x64").mkdir(parents=True)
            (bin_ / "x86").mkdir()
            (bin_ / "x86" / "Azure.CodeSigning.Dlib.dll").write_bytes(b"x")
            self.assertIsNone(build.find_dlib(Path(d)))
            (bin_ / "x64" / "Azure.CodeSigning.Dlib.dll").write_bytes(b"x")
            self.assertEqual(build.find_dlib(Path(d)), bin_ / "x64" / "Azure.CodeSigning.Dlib.dll")

    def test_sign_stage_is_skipped_and_never_runs_a_tool_when_unconfigured(self):
        with mock.patch.dict("os.environ", {}, clear=True), mock.patch.object(build, "run") as run:
            self.assertEqual(build.sign(Path("trigami.exe")), "skipped")
            run.assert_not_called()

    def test_find_iscc_honors_an_explicit_missing_path(self):
        self.assertIsNone(build.find_iscc("Z:/nope/ISCC.exe", env={}))


class FrozenTests(unittest.TestCase):
    def test_not_frozen_from_source(self):
        self.assertFalse(frozen.is_frozen())
        self.assertIsNone(frozen.install_dir())

    def test_pyinstaller_style_flag_counts_as_frozen(self):
        with mock.patch.object(frozen.sys, "frozen", True, create=True):
            self.assertTrue(frozen.is_frozen())

    def test_dispatch_ignores_normal_commands(self):
        for argv in ([], ["gui"], ["--version"], ["do a task"]):
            self.assertIsNone(frozen.dispatch_internal(argv))

    def test_dispatch_runs_the_sandbox_helper(self):
        with mock.patch("trigami.sandbox._helper_main") as helper:
            self.assertEqual(frozen.dispatch_internal([frozen.SANDBOX_HELPER]), 0)
            helper.assert_called_once()

    def test_dispatch_runs_the_askpass_helper_once_from_the_exe(self):
        """The packaged exe is its own SSH_ASKPASS helper: it prints the stored password for a nonce, once."""
        import io
        import os
        from trigami.remote.store import remote_dir
        from trigami.share.secret_store import FileSecrets
        with tempfile.TemporaryDirectory() as home:
            store = FileSecrets(remote_dir(Path(home)) / "client-secrets.json")
            store.set("remote:password:lab", "p@ss w0rd & 1")
            store.set("remote:askpass:abc", "lab")
            env = {"TRIGAMI_HOME": home, "TRIGAMI_ASKPASS_NONCE": "abc", "TRIGAMI_ASKPASS_STORE": "file"}
            with mock.patch.dict(os.environ, env):
                for expected in ("p@ss w0rd & 1" + chr(10), ""):  # the nonce is spent after the first answer
                    out = io.StringIO()
                    with mock.patch("sys.stdout", out):
                        code = frozen.dispatch_internal([frozen.ASKPASS, "ignored prompt text"])
                    self.assertEqual(out.getvalue(), expected)
                    self.assertEqual(code, 0 if expected else 1)

    def test_packaged_ssh_password_shim_starts_the_exe_not_python(self):
        from trigami.remote.ssh import Transport
        with tempfile.TemporaryDirectory() as home:
            t = Transport(Path(home))
            with mock.patch.object(frozen, "is_frozen", return_value=True),                     mock.patch.object(frozen, "executable_path", return_value="C:/App/trigami.exe"):
                text = t._askpass_shim().read_text()
            self.assertIn("C:/App/trigami.exe", text)
            self.assertIn(frozen.ASKPASS, text)
            self.assertNotIn("askpass.py", text)

    def test_terminal_command_prefers_windows_terminal_then_a_console(self):
        self.assertEqual(frozen.terminal_command("t.exe", which=lambda n: "C:/wt.exe"),
                         ["C:/wt.exe", "-p", "Trigami Terminal"])
        self.assertEqual(frozen.terminal_command("t.exe", which=lambda n: None), ["conhost.exe", "t.exe", "tui"])

    def test_mcp_setup_text_uses_the_exe_when_packaged(self):
        from trigami.mcpserver import setup_text
        with mock.patch.object(setup_text, "is_frozen", return_value=True), \
                mock.patch.object(setup_text, "executable_path", return_value="C:/x/trigami.exe"):
            self.assertEqual(setup_text.server_command(), ("C:/x/trigami.exe", ["serve-mcp"]))

    def test_packaged_default_workspace_is_under_the_home_folder(self):
        from trigami import cli
        with mock.patch.object(cli, "is_frozen", return_value=True):
            ws = cli.default_workspace()
        self.assertEqual(ws, Path.home() / "Trigami" / "workspace")


class PackagedRegistryTests(unittest.TestCase):
    def test_from_source_a_new_registry_goes_in_the_current_folder(self):
        from trigami import registry
        with mock.patch.object(registry, "is_frozen", return_value=False):
            self.assertEqual(registry.default_registry_path(Path("proj")), Path("proj") / "models.toml")

    def test_packaged_a_new_registry_goes_in_the_data_dir_and_is_found_there(self):
        from trigami import registry
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as elsewhere,                 mock.patch.dict("os.environ", {"TRIGAMI_HOME": home}),                 mock.patch.dict("os.environ", {}, clear=False),                 mock.patch.object(registry, "is_frozen", return_value=True):
            os_env = __import__("os").environ
            os_env.pop("TRIGAMI_MODELS", None)
            self.assertEqual(registry.default_registry_path(Path(elsewhere)), Path(home) / "models.toml")
            with self.assertRaises(registry.RegistryError):
                registry.find_registry_path(None, Path(elsewhere))
            (Path(home) / "models.toml").write_text("[models]\n", encoding="utf-8")
            self.assertEqual(registry.find_registry_path(None, Path(elsewhere)), Path(home) / "models.toml")


class NewInstallCliTests(unittest.TestCase):
    def test_list_models_with_no_registry_is_not_an_error(self):
        import contextlib
        import io
        import os
        from trigami import cli
        old = os.getcwd()
        with tempfile.TemporaryDirectory() as empty, mock.patch.dict("os.environ", {}, clear=False):
            os.environ.pop("TRIGAMI_MODELS", None)
            os.chdir(empty)
            try:
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = cli.main(["--list-models"])
            finally:
                os.chdir(old)
        self.assertEqual(code, 0)
        self.assertIn("No models yet", out.getvalue())


class UninstallTests(unittest.TestCase):
    def test_every_step_runs_and_a_failing_step_does_not_stop_the_rest(self):
        calls = []

        def ok(home):
            calls.append("ok")
            return "fine"

        def bad(home):
            raise RuntimeError("boom")

        with mock.patch.object(uninstall, "CLEANUP_STEPS", [bad, ok]):
            notes = uninstall.run_cleanup(Path("."))
        self.assertEqual(calls, ["ok"])
        self.assertEqual(len(notes), 2)
        self.assertIn("skipped", notes[0])

    def test_the_network_block_is_removed_on_uninstall(self):
        self.assertIn(uninstall.remove_network_block, uninstall.CLEANUP_STEPS)

    def test_net_helper_dispatches_to_the_elevated_cli(self):
        with mock.patch("trigami.sandbox_net._cli", return_value=0) as cli:
            self.assertEqual(frozen.dispatch_internal([frozen.NET_HELPER, "remove", "out.txt"]), 0)
            cli.assert_called_once_with("remove", "out.txt")

class ReleaseLicensingFlagTests(unittest.TestCase):
    def test_the_repo_ships_with_test_keys_off(self):
        from trigami.licensing import buildflags
        self.assertFalse(buildflags.ALLOW_TEST_KEYS)
        self.assertFalse(build.read_test_key_flag())
        self.assertEqual(build.licensing_problems(qa=False, required=False), [])

    def test_a_release_build_refuses_the_flag_being_on_and_a_qa_build_does_not(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "trigami" / "licensing"
            f.mkdir(parents=True)
            (f / "buildflags.py").write_text("ALLOW_TEST_KEYS = True\n", encoding="utf-8")
            self.assertTrue(build.licensing_problems(Path(d), qa=False, required=False))
            self.assertEqual(build.licensing_problems(Path(d), qa=True, required=False), [])

    def test_flag_is_written_and_restored(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "buildflags.py"
            p.write_text('"""x"""\n\nALLOW_TEST_KEYS = False\n', encoding="utf-8")
            build.write_test_key_flag(True, p)
            self.assertTrue(build.read_test_key_flag(p))
            build.write_test_key_flag(False, p)
            self.assertFalse(build.read_test_key_flag(p))

    def test_main_qa_build_sets_the_flag_only_for_the_build(self):
        # Never the real repo file: a parallel test worker reading it mid-build would see True (flaky). Work on a temp copy.
        real = build.BUILDFLAGS
        real_before = real.read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as d:
            copy = Path(d) / "buildflags.py"
            copy.write_text(real_before, encoding="utf-8")
            seen = []
            with mock.patch.object(build, "BUILDFLAGS", copy), \
                    mock.patch.object(build, "_build", side_effect=lambda a, qa: seen.append((build.read_test_key_flag(), qa)) or 0), \
                    mock.patch.object(build.sys, "platform", "win32"),                     mock.patch.object(build, "pro_source", lambda private=None: Path(d)):  # open core: as if private/ were here
                self.assertEqual(build.main(["--qa-test-keys"]), 0)
                self.assertEqual(build.main([]), 0)
            self.assertEqual(seen, [(True, True), (False, False)])
            self.assertEqual(copy.read_text(encoding="utf-8"), real_before)
        self.assertEqual(real.read_text(encoding="utf-8"), real_before)  # the real file was never touched

    def test_the_default_path_helpers_follow_the_patched_module_file(self):
        with tempfile.TemporaryDirectory() as d:
            copy = Path(d) / "buildflags.py"
            copy.write_text("ALLOW_TEST_KEYS = False\n", encoding="utf-8")
            with mock.patch.object(build, "BUILDFLAGS", copy):
                build.write_test_key_flag(True)
                self.assertTrue(build.read_test_key_flag())
            self.assertIn("True", copy.read_text(encoding="utf-8"))
        self.assertFalse(build.read_test_key_flag())  # the real file is still off

    def test_licensing_required_off_by_default_and_checks_keys_when_on(self):
        self.assertFalse(build.licensing_required(config=Path(tempfile.gettempdir()) / "no-such-config.json", env={}))  # 2.0.0: the shipped config.json now turns it on
        self.assertTrue(build.licensing_required(env={}))
        self.assertTrue(build.licensing_required(env={"TRIGAMI_LICENSING_REQUIRED": "1"}))
        # the real check runs in a subprocess, so an in-process patch cannot reach it: simulate the empty table
        empty = build.licensing_problems(qa=False, required=True,
                                         runner=lambda root: {"keys": 0, "bad": [], "configured": False})
        self.assertTrue(any("empty" in p for p in empty))
        real = build.licensing_problems(qa=False, required=True)  # the real table has the production key
        self.assertFalse(any("empty" in p for p in real))
        ok = build.licensing_problems(qa=False, required=True, runner=lambda root: {"keys": 1, "bad": [], "configured": True})
        self.assertEqual(ok, [])
        bad = build.licensing_problems(qa=False, required=True, runner=lambda root: {"keys": 2, "bad": ["k2"], "configured": True})
        self.assertTrue(any("k2" in p for p in bad))


if __name__ == "__main__":
    unittest.main()
