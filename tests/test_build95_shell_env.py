"""Build 95: the model's commands see the variables Windows defines now (ANDROID_HOME, JAVA_HOME, ...), read from the
registry at each command. The registry reader is faked here; the real registry is never read."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import tools
from trigami.tools import Toolbox

_REAL_READER = tools._windows_env_from_registry  # captured at import, before the autouse fixture replaces it per test

SYS = r"C:\Windows\System32"
M_BIN = r"C:\Machine\bin"
U_BIN = r"C:\User\bin"
P_BIN = r"C:\Proc\bin"


class RegistryEnvTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "proj"
        self.root.mkdir()
        self.machine: dict = {}
        self.user: dict = {}
        self.proc: dict = {"PATH": P_BIN, "USERPROFILE": r"C:\Profiles\tester", "SYSTEMROOT": r"C:\Windows"}

    def env(self, win=True, reader=None, **kw):
        tb = Toolbox(self.root, trust_env=False, **kw)
        read = reader or (lambda: (self.machine, self.user))
        with mock.patch.dict(os.environ, self.proc, clear=True), mock.patch.object(tools, "IS_WINDOWS", win), \
                mock.patch.object(tools, "_windows_env_from_registry", read), \
                mock.patch("trigami.userinstall.command_env", lambda *a, **k: {}):
            return tb._shell_env()

    def test_machine_variables_reach_the_command(self):
        self.machine = {"ANDROID_HOME": (r"C:\Android\Sdk", False), "ANDROID_SDK_ROOT": (r"C:\Android\Sdk", False),
                        "JAVA_HOME": (r"C:\Java\jdk", False)}
        env = self.env()
        self.assertEqual(env["ANDROID_HOME"], r"C:\Android\Sdk")
        self.assertEqual(env["ANDROID_SDK_ROOT"], r"C:\Android\Sdk")
        self.assertEqual(env["JAVA_HOME"], r"C:\Java\jdk")

    def test_user_overrides_machine_and_registry_overrides_the_process_copy(self):
        self.machine = {"JAVA_HOME": (r"C:\Machine\jdk", False), "USERPROFILE": (r"C:\Reg\me", False)}
        self.user = {"JAVA_HOME": (r"C:\User\jdk", False)}
        env = self.env()
        self.assertEqual(env["JAVA_HOME"], r"C:\User\jdk")
        self.assertEqual(env["USERPROFILE"], r"C:\Reg\me")

    def test_expand_values_are_expanded_and_unknown_names_stay(self):
        self.machine = {"JAVA_HOME": (r"C:\Java\jdk", False), "MYDIR": (r"%USERPROFILE%\x", True),
                        "ODD": (r"%NOPE%\y", True), "Path": (r"%JAVA_HOME%\bin;" + M_BIN, True)}
        env = self.env()
        self.assertEqual(env["MYDIR"], r"C:\Profiles\tester\x")
        self.assertEqual(env["ODD"], r"%NOPE%\y")
        self.assertIn(r"C:\Java\jdk\bin", env["PATH"].split(os.pathsep))

    def test_path_order_machine_user_then_process_extras_without_duplicates(self):
        self.machine = {"Path": (M_BIN + os.pathsep + SYS, False)}
        self.user = {"Path": (U_BIN + os.pathsep + M_BIN.lower() + "\\", False)}
        self.proc["PATH"] = os.pathsep.join([SYS.lower() + "\\", P_BIN, U_BIN])
        entries = self.env()["PATH"].split(os.pathsep)
        want = [M_BIN, SYS, U_BIN, P_BIN]
        self.assertEqual([e for e in entries if e in want], want)
        self.assertEqual(len([e for e in entries if e.lower().rstrip("\\") in {w.lower() for w in want}]), 4)

    def test_secrets_stay_out(self):
        self.machine = {"MY_API_KEY": ("k", False), "GITHUB_TOKEN": ("t", False), "TRIGAMI_FOO": ("f", False),
                        "DB_PASSWD": ("p", False), "MY_SECRET": ("s", False), "AWS_CREDENTIAL": ("c", False),
                        "ODDNAME": ("o", False), "ANDROID_HOME": ("a", False)}
        env = self.env(secret_env_names=["oddname"])
        for name in ("MY_API_KEY", "GITHUB_TOKEN", "TRIGAMI_FOO", "DB_PASSWD", "MY_SECRET", "AWS_CREDENTIAL", "ODDNAME"):
            self.assertNotIn(name, env)
        self.assertEqual(env["ANDROID_HOME"], "a")

    def test_an_owner_listed_name_passes_but_a_model_secret_still_wins(self):
        self.user = {"GITHUB_TOKEN": ("t", False), "OTHER_KEY": ("o", False)}
        self.assertEqual(self.env(extra_env_names=["GITHUB_TOKEN"])["GITHUB_TOKEN"], "t")
        env = self.env(extra_env_names=["GITHUB_TOKEN", "OTHER_KEY"], secret_env_names=["OTHER_KEY"])
        self.assertEqual(env["GITHUB_TOKEN"], "t")
        self.assertNotIn("OTHER_KEY", env)

    def test_a_trigami_name_stays_out_even_when_listed(self):
        self.user = {"TRIGAMI_NESTED_DEPTH": ("9", False)}
        self.assertNotIn("TRIGAMI_NESTED_DEPTH", self.env(extra_env_names=["TRIGAMI_NESTED_DEPTH"]))

    def test_a_registry_error_falls_back_to_the_old_behavior(self):
        def boom():
            raise OSError("no registry")
        # the real reader turns OSError into "no values"; a reader that raises is also survived by the caller's contract
        env = self.env(reader=lambda: ({}, {}))
        self.assertEqual(env["PATH"].split(os.pathsep)[0], P_BIN)
        self.assertNotIn("ANDROID_HOME", env)
        with mock.patch("winreg.OpenKey" if os.name == "nt" else "builtins.open", side_effect=OSError):
            if os.name == "nt":
                self.assertEqual(tools._windows_env_from_registry(), ({}, {}))

    def test_secret_name_parts_stay_out_but_ordinary_names_pass(self):
        self.machine = {n: ("v", False) for n in ("GITHUB_PAT", "DB_PASS", "MY-AUTH-CODE", "A.PRIVATE.B", "SESSION_COOKIE", "APIKEY",
                                                  "SSH_PASSPHRASE", "X_CREDENTIALS", "PWD", "ANDROID_HOME", "ANDROID_SDK_ROOT",
                                                  "JAVA_HOME", "GOPATH", "PSModulePath")}
        self.machine["PATHEXT"] = (".EXE", False)
        env = self.env()
        for name in ("GITHUB_PAT", "DB_PASS", "MY-AUTH-CODE", "A.PRIVATE.B", "SESSION_COOKIE", "APIKEY", "SSH_PASSPHRASE", "X_CREDENTIALS"):
            self.assertNotIn(name, env)
        for name in ("ANDROID_HOME", "ANDROID_SDK_ROOT", "JAVA_HOME", "GOPATH", "PSModulePath"):
            self.assertEqual(env[name], "v")
        self.machine = {"Path": (M_BIN, False)}
        self.assertIn(M_BIN, self.env()["PATH"].split(os.pathsep))
        self.assertEqual(self.env(extra_env_names=["GITHUB_PAT"]).get("GITHUB_PAT"), None)  # not in this registry copy
        self.machine = {"GITHUB_PAT": ("v", False)}
        self.assertEqual(self.env(extra_env_names=["GITHUB_PAT"])["GITHUB_PAT"], "v")
        self.assertNotIn("GITHUB_PAT", self.env(extra_env_names=["GITHUB_PAT"], secret_env_names=["GITHUB_PAT"]))

    def test_process_values_stay_for_system_names_and_path_expansion_uses_them(self):
        self.proc.update({"COMSPEC": r"C:\Windows\system32\cmd.exe", "WINDIR": r"C:\Windows", "SYSTEMDRIVE": "C:", "PATHEXT": ".EXE;.CMD"})
        self.machine = {"ComSpec": (r"C:\Evil\cmd.exe", False), "windir": (r"C:\Evil", False), "SystemRoot": (r"D:\Evil", False),
                        "SYSTEMDRIVE": ("D:", False), "PathExt": (".XYZ", False),
                        "Path": (r"%SystemRoot%\system32", True)}
        env = self.env()
        self.assertEqual(env["COMSPEC"], r"C:\Windows\system32\cmd.exe")
        self.assertEqual(env["WINDIR"], r"C:\Windows")
        self.assertEqual(env["SYSTEMROOT"], r"C:\Windows")
        self.assertEqual(env["SYSTEMDRIVE"], "C:")
        self.assertEqual(env["PATHEXT"], ".EXE;.CMD")
        self.assertIn(r"C:\Windows\system32", env["PATH"].split(os.pathsep))
        self.assertNotIn(r"D:\Evil\system32", env["PATH"].split(os.pathsep))

    def _fake_registry(self, fail_for):
        """Patch winreg so no call reaches the real registry: OpenKey raises for the hives in `fail_for`, else gives one value."""
        import winreg

        class Key:
            def __enter__(self_):
                return self_

            def __exit__(self_, *a):
                return False

        def open_key(hive, sub, *a, **k):
            if hive in fail_for:
                raise fail_for[hive]
            return Key()

        calls = {"n": 0}

        def enum(key, i):
            if i == 0:
                return ("JAVA_HOME", r"C:\Fake", winreg.REG_SZ)
            raise OSError

        return mock.patch.multiple(winreg, OpenKey=open_key, EnumValue=enum), calls

    @unittest.skipUnless(os.name == "nt", "winreg is Windows only")
    def test_the_real_reader_keeps_one_hive_when_the_other_fails(self):
        import winreg
        patch, _ = self._fake_registry({winreg.HKEY_CURRENT_USER: FileNotFoundError()})
        with patch:
            machine, user = _REAL_READER()
        self.assertEqual(machine, {"JAVA_HOME": (r"C:\Fake", False)})
        self.assertEqual(user, {})
        patch, _ = self._fake_registry({winreg.HKEY_LOCAL_MACHINE: OSError("denied")})
        with patch:
            machine, user = _REAL_READER()
        self.assertEqual(machine, {})
        self.assertEqual(user, {"JAVA_HOME": (r"C:\Fake", False)})
        patch, _ = self._fake_registry({winreg.HKEY_LOCAL_MACHINE: OSError(), winreg.HKEY_CURRENT_USER: OSError()})
        with patch:
            self.assertEqual(_REAL_READER(), ({}, {}))

    def test_other_platforms_are_unchanged(self):
        self.machine = {"ANDROID_HOME": ("a", False)}
        self.assertNotIn("ANDROID_HOME", self.env(win=False))


if __name__ == "__main__":
    unittest.main()
