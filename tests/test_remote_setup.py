"""Build 61, items 2 and 3: the "Set up a machine" helper (key + one paste-in command) and turning machines on from
other devices (a setting that is off by default, plus a tap on the paired phone). Nothing here touches a real machine."""

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from trigami.remote import setup as S
from trigami.remote.store import RemoteConfigError, read_settings

from .test_remote_ssh import HAVE_SSH
from .test_remote_ui import RemoteGuiCase
from .ui_harness import wait_for
from ._pro import needs_pro

KEY = "ssh-ed25519 " + base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + b"k" * 32).decode() + " trigami-quant"
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")


class FieldTests(unittest.TestCase):
    def test_built_in_accounts_are_refused_on_both_systems(self):
        for name in ("Administrator", "administrator", "ADMINISTRATOR", "Guest", "DefaultAccount", "WDAGUtilityAccount"):
            with self.assertRaises(RemoteConfigError, msg=name):
                S.check_account(name, "windows")
        for name in ("root", "ROOT"):
            with self.assertRaises(RemoteConfigError, msg=name):
                S.check_account(name, "posix")

    def test_account_allow_list(self):
        for bad in ("", "a b", "a;b", "a'b", 'a"b', "a`b", "a$b", "a\\b", "dom\\user", "-x", ".x", "a\nb", "a" * 21, "x&y", "$(id)"):
            with self.assertRaises(RemoteConfigError, msg=repr(bad)):
                S.check_account(bad, "windows")
        for bad in ("", "a b", "a;b", "a'b", "-rf", "a/b", "a\nb", "a" * 33, "$(id)", "a`b"):
            with self.assertRaises(RemoteConfigError, msg=repr(bad)):
                S.check_account(bad, "posix")
        self.assertEqual(S.check_account("quant", "windows"), "quant")
        self.assertEqual(S.check_account("dev_1-a", "posix"), "dev_1-a")

    def test_build_command_rejects_unvalidated_values(self):
        for acct in ("a'; Remove-Item C:\\ -Recurse; '", "x$(whoami)", "Administrator"):
            with self.assertRaises(RemoteConfigError):
                S.build_command("windows", acct, KEY, create=False, admin=False)
        for key in ("ssh-ed25519 AAAA'; rm -rf / #", KEY + "'; rm -rf / #", "ssh-rsa " + KEY.split(" ", 1)[1], KEY.replace("trigami-quant", "x y")):
            with self.assertRaises(RemoteConfigError, msg=key):
                S.build_command("posix", "quant", key, create=False, admin=False)

    def test_form_checks(self):
        ok = dict(name="quant", address="quant-server", account="quant", os="windows", preset="folders", roots=["E:\\work"])
        self.assertEqual(S.setup_fields(ok)["preset"], "folders")
        for change in (dict(name="Bad Name"), dict(address="-oProxyCommand=x"), dict(address="a b"), dict(os="beos"), dict(preset="root"),
                       dict(roots=[]), dict(port=0), dict(new_account="yes"), dict(extra=1), dict(account="Administrator")):
            body = dict(ok)
            body.update(change)
            with self.assertRaises(RemoteConfigError, msg=str(change)):
                S.setup_fields(body)


class ScriptTextTests(unittest.TestCase):
    def test_windows_script_shape(self):
        shell, cmd = S.build_command("windows", "quant", KEY, create=True, admin=True)
        self.assertEqual(shell, "powershell")
        self.assertIn("$acct = 'quant'", cmd)
        self.assertIn(f"$key = '{KEY}'", cmd)
        self.assertIn("$createAccount = $true", cmd)
        self.assertIn("$makeAdmin = $true", cmd)
        # the address and folders are not in the command at all
        self.assertNotIn("quant-server", cmd)
        # no password handling in Trigami: the script asks for it on the other machine
        self.assertIn("Read-Host -AsSecureString", cmd)
        self.assertNotIn("-Encoding UTF8", cmd)  # PowerShell 5.1 would add a byte-order mark
        self.assertIn("UTF8Encoding($false)", cmd)
        self.assertIn("*S-1-5-18:F", cmd)  # SIDs, so a translated Windows works
        self.assertIn("*S-1-5-32-544:F", cmd)
        self.assertIn("# BEGIN trigami:", cmd)
        self.assertIn("trigami-bak-", cmd)  # sshd_config is backed up before it is edited
        self.assertIn("-t -f", cmd)  # and checked before the service restarts
        self.assertIn("-like '*-500'", cmd)  # the built-in Administrator is refused by SID too
        self.assertIn("ERROR while", cmd)
        self.assertNotIn("administrators_authorized_keys", cmd)  # the shared admin key file is never written

    def test_windows_flags_off(self):
        _s, cmd = S.build_command("windows", "quant", KEY, create=False, admin=False)
        self.assertIn("$createAccount = $false", cmd)
        self.assertIn("$makeAdmin = $false", cmd)

    def test_posix_script_shape(self):
        shell, cmd = S.build_command("posix", "dev", KEY, create=True, admin=False)
        self.assertEqual(shell, "sh")
        self.assertTrue(cmd.startswith("sudo sh <<'TRIGAMI_SETUP_END'\n"))
        self.assertTrue(cmd.endswith("\nTRIGAMI_SETUP_END"))
        self.assertEqual(cmd.count("TRIGAMI_SETUP_END"), 2)  # the delimiter appears only as the opener and the closer
        self.assertIn("ACCT='dev'", cmd)
        self.assertIn(f"KEY='{KEY}'", cmd)
        self.assertIn("CREATE=1", cmd)
        self.assertIn("ADMIN=0", cmd)
        self.assertIn("grep -qxF", cmd)  # the key line is added only when missing
        self.assertIn("chmod 700", cmd)
        self.assertIn("chmod 600", cmd)
        self.assertIn("</dev/tty", cmd)  # the password prompt reads the keyboard, not the script
        self.assertNotIn("PermitRootLogin", cmd)

    @unittest.skipUnless(shutil.which("bash"), "no bash")
    def test_posix_script_parses(self):
        for create, admin in ((False, False), (True, True)):
            _s, cmd = S.build_command("posix", "dev", KEY, create=create, admin=admin)
            body = cmd.split("\n", 1)[1].rsplit("\n", 1)[0]
            res = subprocess.run([shutil.which("bash"), "-n"], input=body.encode("utf-8"), capture_output=True)  # the found bash, not System32\bash.exe (the WSL stub a bare "bash" reaches first); bytes keep LF
            self.assertEqual(res.returncode, 0, res.stderr.decode("utf-8", "replace"))

    @unittest.skipUnless(POWERSHELL, "no PowerShell")
    def test_windows_script_parses(self):
        for create, admin in ((False, False), (True, True)):
            _s, cmd = S.build_command("windows", "quant", KEY, create=create, admin=admin)
            tmp = Path(tempfile.mkdtemp(prefix="ps-syntax-"))
            self.addCleanup(shutil.rmtree, tmp, True)
            f = tmp / "cmd.ps1"
            f.write_text(cmd, encoding="utf-8")
            res = subprocess.run([POWERSHELL, "-NoProfile", "-Command",
                                  "$e=$null;$t=$null;[void][System.Management.Automation.Language.Parser]::ParseFile($env:PS_SYNTAX_FILE,[ref]$t,[ref]$e);"
                                  "if($e.Count){$e|%{$_.Message};exit 1}"], capture_output=True, text=True, timeout=60,
                                 env={**os.environ, "PS_SYNTAX_FILE": str(f)})
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)


@unittest.skipUnless(POWERSHELL and sys.platform == "win32", "needs Windows PowerShell")
class SshdConfigEditTests(unittest.TestCase):
    """Runs only the sshd_config and key-file functions of the script against sample files in a temp folder."""
    DEFAULT = (
        "#Port 22\r\nAuthorizedKeysFile\t.ssh/authorized_keys\r\nSubsystem\tsftp\tsftp-server.exe\r\n\r\n"
        "Match Group administrators\r\n       AuthorizedKeysFile __PROGRAMDATA__/ssh/administrators_authorized_keys\r\n")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sshdcfg-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "funcs.ps1").write_text(S.PS_FUNCTIONS, encoding="utf-8")

    def ps(self, body: str) -> str:
        script = f". '{self.tmp / 'funcs.ps1'}'\n$ErrorActionPreference='Stop'\n{body}"
        f = self.tmp / "run.ps1"
        f.write_text(script, encoding="utf-8")
        res = subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(f)], capture_output=True, text=True, timeout=90)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        return res.stdout.strip()

    def test_block_goes_before_the_first_match_and_a_rerun_changes_nothing(self):
        cfg = self.tmp / "sshd_config"
        cfg.write_bytes(self.DEFAULT.encode())
        call = f"Update-TrigamiSshdConfig -Path '{cfg}' -Acct 'quant' -DefaultFile '{self.tmp}\\quant_authorized_keys'"
        out1 = self.ps(call)
        first = cfg.read_bytes()
        text = first.decode()
        self.assertLess(text.index("# BEGIN trigami:quant"), text.index("Match Group administrators"))
        self.assertIn("Match User quant", text)
        self.assertEqual(text.count("# BEGIN trigami:quant"), 1)
        self.assertFalse(first.startswith(b"\xef\xbb\xbf"))  # no byte-order mark
        self.assertEqual(len(list(self.tmp.glob("sshd_config.trigami-bak-*"))), 1)  # one backup, made before the change
        self.ps(call)
        self.assertEqual(cfg.read_bytes(), first)  # byte-identical after a second run
        self.assertEqual(len(list(self.tmp.glob("sshd_config.trigami-bak-*"))), 1)  # unchanged config: no new backup
        self.assertTrue(out1.endswith("quant_authorized_keys"))

    def test_second_account_gets_its_own_block(self):
        cfg = self.tmp / "sshd_config"
        cfg.write_bytes(self.DEFAULT.encode())
        for acct in ("quant", "dev"):
            self.ps(f"Update-TrigamiSshdConfig -Path '{cfg}' -Acct '{acct}' -DefaultFile '{self.tmp}\\{acct}_authorized_keys'")
        text = cfg.read_text()
        self.assertEqual(text.count("Match User "), 2)
        self.assertLess(text.rindex("Match User "), text.index("Match Group administrators"))

    def test_config_without_any_match_gets_the_block_at_the_end(self):
        cfg = self.tmp / "sshd_config"
        cfg.write_bytes(b"Port 22\r\n")
        call = f"Update-TrigamiSshdConfig -Path '{cfg}' -Acct 'quant' -DefaultFile '{self.tmp}\\q'"
        self.ps(call)
        first = cfg.read_bytes()
        self.ps(call)
        self.assertEqual(cfg.read_bytes(), first)
        self.assertTrue(first.decode().startswith("Port 22"))

    def test_an_existing_hand_made_block_is_reused_not_shadowed(self):
        cfg = self.tmp / "sshd_config"
        hand = "Port 22\r\nMatch Group administrators User *,!quant\r\n   AuthorizedKeysFile __PROGRAMDATA__/ssh/administrators_authorized_keys\r\nMatch User quant\r\n   AuthorizedKeysFile C:/ProgramData/ssh/quant_authorized_keys\r\n"
        cfg.write_bytes(hand.encode())
        out = self.ps(f"Update-TrigamiSshdConfig -Path '{cfg}' -Acct 'quant' -DefaultFile '{self.tmp}\\other'")
        self.assertTrue(out.endswith("quant_authorized_keys"))
        self.assertEqual(cfg.read_bytes(), hand.encode())  # untouched
        self.assertEqual(list(self.tmp.glob("sshd_config.trigami-bak-*")), [])

    def test_key_line_is_added_once_and_other_keys_stay(self):
        f = self.tmp / "keys"
        f.write_bytes(b"ssh-ed25519 AAAAother someone\n")
        call = f"Add-TrigamiKeyLine -File '{f}' -Key '{KEY}'"
        self.ps(call)
        self.ps(call)
        data = f.read_bytes()
        self.assertFalse(data.startswith(b"\xef\xbb\xbf"))
        lines = data.decode().splitlines()
        self.assertEqual(lines, ["ssh-ed25519 AAAAother someone", KEY])


@unittest.skipUnless(HAVE_SSH, "needs the OpenSSH client")
class SetupApiTests(RemoteGuiCase):
    def body(self, **kw):
        b = dict(name="quant", address="quant-server", account="quant", os="windows", preset="admin", new_account=False, roots=[])
        b.update(kw)
        return b

    def test_setup_saves_a_machine_that_is_off_and_returns_one_command(self):
        status, _h, r = self.c.post("/api/remote/setup", self.body())
        self.assertEqual(status, 200, r)
        self.assertEqual(r["shell"], "powershell")
        self.assertIn("$makeAdmin = $true", r["command"])
        self.assertIn(r["public_key"], r["command"])
        h = r["host"]
        self.assertEqual((h["enabled"], h["pin"], h["access"], h["auth"], h["confirm"]), (False, None, "rw", "key", "ask"))
        self.assertTrue(Path(h["key_path"]).is_file())
        self.assertTrue(Path(h["key_path"] + ".pub").is_file())
        self.assertEqual(Path(h["key_path"]).parent, self.home / "remote" / "keys")
        # no private key text anywhere in the response
        self.assertNotIn("PRIVATE KEY", json.dumps(r))
        self.assertTrue(any(a["tool"] == "remote_setup" for a in self.audit_lines()))

    def test_running_setup_again_reuses_the_key_and_gives_the_same_command(self):
        a = self.c.post("/api/remote/setup", self.body())[2]
        b = self.c.post("/api/remote/setup", self.body())[2]
        self.assertEqual(a["command"], b["command"])
        self.assertEqual(a["public_key"], b["public_key"])

    def test_presets_map_to_access(self):
        look = self.c.post("/api/remote/setup", self.body(name="a", preset="look"))[2]["host"]
        folders = self.c.post("/api/remote/setup", self.body(name="b", preset="folders", roots=["E:\\work"]))[2]["host"]
        self.assertEqual(look["access"], "ro")
        self.assertEqual(folders["access"], "rw")
        self.assertEqual(folders["roots"], ["/E:/work"])
        self.assertEqual(self.c.post("/api/remote/setup", self.body(name="c", preset="folders"))[0], 400)

    def test_bad_account_is_refused_and_nothing_is_saved(self):
        for acct in ("Administrator", "x'; calc; '", "dom\\u"):
            status, _h, err = self.c.post("/api/remote/setup", self.body(account=acct))
            self.assertEqual(status, 400, acct)
        self.assertEqual(self.c.get("/api/remote")[2], {"hosts": []})
        self.assertFalse((self.home / "remote" / "keys").exists() and list((self.home / "remote" / "keys").iterdir()))

    def test_setup_is_this_computers_own_screen_only(self):
        self.inst.app.bind_host = "0.0.0.0"
        try:
            self.assertEqual(self.c.post("/api/remote/setup", self.body())[0], 403)
        finally:
            self.inst.app.bind_host = "127.0.0.1"
        self.assertFalse((self.home / "remote" / "keys").exists())

    def test_removing_the_machine_removes_its_own_key_only(self):
        h = self.c.post("/api/remote/setup", self.body())[2]["host"]
        outside = self.home / "elsewhere-key"
        outside.write_text("x")
        self.put("manual", auth="key", key_path=str(outside))
        self.assertEqual(self.c.delete("/api/remote/hosts/manual")[0], 200)
        self.assertTrue(outside.exists())  # a key the user brought is never deleted
        self.assertEqual(self.c.delete("/api/remote/hosts/quant")[0], 200)
        self.assertFalse(Path(h["key_path"]).exists())
        self.assertFalse(Path(h["key_path"] + ".pub").exists())


class FakePhone:
    def __init__(self, active=True, blocked=""):
        self._active, self._blocked = active, blocked

    def active(self):
        return self._active

    def shutdown(self):
        pass

    def blocked_reason(self):
        return self._blocked


class RemoteEnableTests(RemoteGuiCase):
    def setUp(self):
        super().setUp()
        self.put("box")
        # give it a pin so it can be turned on (a fingerprint is trusted from this computer in real use)
        from trigami.remote.store import Pin
        self.inst.app._remote.store.set_pin("box", Pin("ssh-ed25519", "AAAA", "SHA256:" + "A" * 43), "posix")
        self.inst.app._phone = FakePhone()

    def remote(self):
        self.inst.app.bind_host = "0.0.0.0"
        self.addCleanup(setattr, self.inst.app, "bind_host", "127.0.0.1")

    def answer_when_pending(self, approve: bool, by: str):
        def go():
            payload = wait_for(lambda: next(iter(self.inst.app.broker.pending_payloads()), None))
            self.inst.app.broker.answer(payload["id"], approve, by=by)
        t = threading.Thread(target=go, daemon=True)
        t.start()
        return t

    @needs_pro
    def test_default_is_off_and_remote_enable_is_refused(self):
        self.assertEqual(self.c.get("/api/remote/settings")[2], {"allow_remote_enable": False})
        self.remote()
        status, _h, _e = self.c.post("/api/remote/hosts/box/enable", {"enabled": True})
        self.assertEqual(status, 403)
        self.assertFalse(self.inst.app._remote.store.get("box").enabled)
        self.assertTrue(any(a["tool"] == "remote_enable" and a["verdict"] == "deny" for a in self.audit_lines()))

    @needs_pro
    def test_the_setting_turns_on_only_from_this_computer_but_off_from_anywhere(self):
        self.remote()
        self.assertEqual(self.c.put("/api/remote/settings", {"allow_remote_enable": True})[0], 403)
        self.assertFalse(read_settings(self.home)["allow_remote_enable"])
        self.inst.app.bind_host = "127.0.0.1"
        self.assertEqual(self.c.put("/api/remote/settings", {"allow_remote_enable": True})[2], {"allow_remote_enable": True})
        self.remote()
        self.assertEqual(self.c.put("/api/remote/settings", {"allow_remote_enable": False})[2], {"allow_remote_enable": False})
        self.assertEqual(self.c.put("/api/remote/settings", {"allow_remote_enable": "yes"})[0], 400)
        self.assertGreaterEqual(len([a for a in self.audit_lines() if a["tool"] == "remote_setting"]), 2)

    def test_local_enable_is_unchanged(self):
        status, _h, body = self.c.post("/api/remote/hosts/box/enable", {"enabled": True})
        self.assertEqual((status, body["enabled"]), (200, True))

    @needs_pro
    def test_remote_enable_needs_the_phone_and_works_after_approval(self):
        self.c.put("/api/remote/settings", {"allow_remote_enable": True})
        self.remote()
        t = self.answer_when_pending(True, "phone")
        status, _h, body = self.c.post("/api/remote/hosts/box/enable", {"enabled": True})
        t.join(5)
        self.assertEqual((status, body.get("enabled")), (200, True), body)
        tools = [(a["tool"], a["verdict"]) for a in self.audit_lines()]
        self.assertIn(("remote_enable_request", "allow"), tools)
        self.assertIn(("remote_enable", "allow"), tools)

    def test_a_remote_gui_cannot_approve_its_own_request(self):
        self.c.put("/api/remote/settings", {"allow_remote_enable": True})
        self.remote()
        t = self.answer_when_pending(True, "user")  # what POST /api/confirm does
        status, _h, _b = self.c.post("/api/remote/hosts/box/enable", {"enabled": True})
        t.join(5)
        self.assertEqual(status, 403)
        self.assertFalse(self.inst.app._remote.store.get("box").enabled)

    def test_denied_on_the_phone_stays_off(self):
        self.c.put("/api/remote/settings", {"allow_remote_enable": True})
        self.remote()
        t = self.answer_when_pending(False, "phone")
        self.assertEqual(self.c.post("/api/remote/hosts/box/enable", {"enabled": True})[0], 403)
        t.join(5)
        self.assertFalse(self.inst.app._remote.store.get("box").enabled)

    def test_no_answer_times_out_and_stays_off(self):
        from trigami.ui import remote_api
        self.c.put("/api/remote/settings", {"allow_remote_enable": True})
        self.remote()
        old = remote_api.ENABLE_APPROVAL_S
        remote_api.ENABLE_APPROVAL_S = 0.3
        self.addCleanup(setattr, remote_api, "ENABLE_APPROVAL_S", old)
        status, _h, _b = self.c.post("/api/remote/hosts/box/enable", {"enabled": True})
        self.assertEqual(status, 403)
        self.assertFalse(self.inst.app._remote.store.get("box").enabled)

    @needs_pro
    def test_no_phone_connected_is_refused_early(self):
        self.c.put("/api/remote/settings", {"allow_remote_enable": True})
        self.inst.app._phone = FakePhone(active=False)
        self.remote()
        status, _h, err = self.c.post("/api/remote/hosts/box/enable", {"enabled": True})
        self.assertEqual(status, 409)
        self.assertIn("phone", err["error"])
        self.assertEqual(list(self.inst.app.broker.pending_payloads()), [])

    def test_braveheart_does_not_answer_it(self):
        self.c.put("/api/remote/settings", {"allow_remote_enable": True})
        self.inst.app.broker.set_braveheart(True)
        self.addCleanup(self.inst.app.broker.set_braveheart, False)
        from trigami.ui import remote_api
        old = remote_api.ENABLE_APPROVAL_S
        remote_api.ENABLE_APPROVAL_S = 0.3
        self.addCleanup(setattr, remote_api, "ENABLE_APPROVAL_S", old)
        self.remote()
        self.assertEqual(self.c.post("/api/remote/hosts/box/enable", {"enabled": True})[0], 403)

    @needs_pro
    def test_turning_off_is_allowed_from_anywhere_without_the_setting(self):
        self.c.post("/api/remote/hosts/box/enable", {"enabled": True})
        self.remote()
        status, _h, body = self.c.post("/api/remote/hosts/box/enable", {"enabled": False})
        self.assertEqual((status, body["enabled"]), (200, False))

    def test_trusting_and_passwords_stay_local_only_even_with_the_setting_on(self):
        self.c.put("/api/remote/settings", {"allow_remote_enable": True})
        self.remote()
        self.assertEqual(self.c.post("/api/remote/hosts/box/test", {"accept": "SHA256:" + "A" * 43})[0], 403)
        self.assertEqual(self.c.put("/api/remote/hosts/box/password", {"value": "x"})[0], 403)


if __name__ == "__main__":
    unittest.main()
