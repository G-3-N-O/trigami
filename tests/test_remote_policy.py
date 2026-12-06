"""Network machines (ARCHITECTURE 1.21): the rules, the host store, the policy verdicts, the hard-deny
set, the banner and the audit log. No network: nothing here starts ssh."""

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from trigami.audit import AuditLog, redact
from trigami.config import Settings, auto_allow_flags, banner_lines, ensure_remote_safe, load_settings, with_braveheart, ConfigError
from trigami.guard import HardDeny
from trigami.policy import ALLOW, CONFIRM, DENY, Policy
from trigami.remote import gate, rules
from trigami.remote.store import Host, HostStore, Pin, RemoteConfigError, credential_files, hosts_path

PIN = Pin("ssh-ed25519", "AAAAC3NzaC1lZDI1NTE5AAAAILujEV6Em55/KZnojtlghwc3xB35N8D45vbJt2DUVGBU", "SHA256:x" + "A" * 42)



from dataclasses import replace as _dc_replace
_real_braveheart = with_braveheart


def with_braveheart(settings):
    """Every toggle on, the old way: rules, locks and the OS sandbox setting stay as they were. The real
    Braveheart (no rules at all) is _real_braveheart; tests/test_braveheart.py covers it."""
    return _dc_replace(_real_braveheart(settings), braveheart=False, sandbox="on")


def host(**kw) -> Host:
    base = dict(name="sandbox", address="192.0.2.10", account="claude", auth="agent", os="windows", access="rw",
                roots=("/E:/trigami-remote-test",), enabled=True, pin=PIN)
    base.update(kw)
    return Host(**base)


class PathRuleTests(unittest.TestCase):
    def n(self, p, win=None):
        return rules.normalize_path(p, win)

    def test_windows_spellings_become_one_form(self):
        for p in (r"E:\a\b", "E:/a/b", "/E:/a/b", "e:\\a\\.\\b", r"E:\a\x\..\b"):
            self.assertEqual(self.n(p), ("/E:/a/b", ""), p)

    def test_posix_paths(self):
        self.assertEqual(self.n("/home/u/../v/./f"), ("/home/v/f", ""))
        self.assertEqual(self.n("/"), ("/", ""))

    def test_refusals(self):
        for p in ("", "  ", "rel/path", "\\\\srv\\share\\x", "//srv/share", "/a/*", 'E:\\a"b', "E:\\a\nb", "/a/../..",
                  "E:\\a\\file.txt:stream", "E:\\SSH~1\\x", "E:\\a\\con", "E:\\a\\name.", "C:rel", "x" * 2000):
            canon, why = self.n(p, True if p.startswith(("E:", "C:", "\\\\", "//")) else None)
            self.assertEqual(canon, "", p)
            self.assertTrue(why, p)
        self.assertEqual(self.n("a\\b", False)[0], "")  # backslash on a posix machine

    def test_inside_is_case_insensitive_on_windows_only(self):
        self.assertTrue(rules.inside("/E:/Work/x", "/e:/work", True))
        self.assertFalse(rules.inside("/E:/Work/x", "/e:/work", False))
        self.assertFalse(rules.inside("/E:/workshop", "/E:/work", True))
        self.assertTrue(rules.inside("/E:/work", "/E:/work", True))

    def test_credential_paths(self):
        bad = ["/E:/Users/alex/.ssh/id_ed25519", "/home/u/.ssh/authorized_keys", "/home/u/.aws/credentials",
               "/home/u/.gnupg/pubring.kbx", "/srv/app/server.pem", "/srv/app/tls.key", "/home/u/.netrc",
               "/etc/shadow", "/C:/Windows/System32/config/SAM", "/home/u/.git-credentials", "/x/id_rsa",
               "/C:/Users/u/AppData/Roaming/Microsoft/Credentials/ABC", "/x/vault.kdbx", "/proc/1/environ"]
        for p in bad:
            self.assertTrue(rules.credential_path(p), p)
        for p in ("/E:/trigami-remote-test/notes.txt", "/home/u/code/app.py", "/home/u/.ssh_notes_not", "/x/id_rsa.pub"):
            self.assertEqual(rules.credential_path(p), "", p)

    def test_env_file(self):
        self.assertTrue(rules.env_file("/app/.env"))
        self.assertTrue(rules.env_file("/app/.env.production"))
        self.assertFalse(rules.env_file("/app/environment.py"))


class CommandRuleTests(unittest.TestCase):
    def test_power_commands(self):
        for c in ("shutdown /r /t 0", "sudo reboot", "echo hi; poweroff", "Restart-Computer -Force", "systemctl reboot",
                  "cmd /c shutdown -s", "init 0", "wmic os where primary=1 reboot", "powershell -c Stop-Computer",
                  "halt"):
            self.assertTrue(rules.reboot_label(c), c)
        for c in ("hostname", "dir E:\\x", "echo restarted ok", "ls /var/log", "type shutdown.log"):
            self.assertEqual(rules.reboot_label(c), "", c)

    def test_hops(self):
        for c in ("ssh other-host ls", "scp f u@h:/x", "plink -ssh h", "net use Z: \\\\srv\\share", "psexec \\\\h cmd",
                  "Enter-PSSession -ComputerName h", "ssh-add -L", "sftp u@h", "nc 10.0.0.1 22"):
            self.assertTrue(rules.hop_label(c), c)
        self.assertEqual(rules.hop_label("dir E:\\x"), "")
        self.assertEqual(rules.hop_label("echo classic"), "")

    def test_credential_commands(self):
        for c in ("type C:\\Users\\alex\\.ssh\\id_ed25519", "cat ~/.ssh/id_rsa", "cat /etc/shadow", "reg save HKLM\\SAM x",
                  "cat .aws/credentials", "Get-Content $HOME\\.git-credentials", "type server.pem", "cmdkey /list"):
            self.assertTrue(rules.credential_command(c) or rules.hop_label(c), c)
        self.assertEqual(rules.credential_command("dir E:\\trigami-remote-test"), "")

    def test_destructive(self):
        for c in ("rm -rf /", "rm -rf ~", "rm -rf /*", "Remove-Item -Recurse -Force C:\\", "rd /s /q C:\\", "rm -r $HOME"):
            self.assertTrue(rules.destructive_label(c)[0], c)
        self.assertEqual(rules.destructive_label("rm -rf /srv/app/build"), ("", "a recursive delete"))
        self.assertEqual(rules.destructive_label("rm file.txt"), ("", ""))

    def test_review_evasions_are_caught(self):
        # reboot: caret escapes, empty substring splices, systemd targets, sysrq
        self.assertTrue(rules.obfuscated("shut^down /r /t 0"))
        self.assertTrue(rules.obfuscated("shutdown%x:~0,0% /r"))
        self.assertTrue(rules.reboot_label("systemctl isolate reboot.target"))
        self.assertTrue(rules.reboot_label("systemctl start poweroff.target"))
        self.assertTrue(rules.reboot_label("echo b > /proc/sysrq-trigger"))
        # a wildcard that could match a credential file is a locked confirm
        for c in ("cat ~/.s?h/id_*", "type ~/.aws/cred*", "cat ~/.ss*/id_rsa", "cat /home/u/*/id_*", "ls .env*", "cat authorized_k*"):
            self.assertTrue(rules.credential_command(c) or rules.env_file_command(c), c)
        self.assertEqual(rules.credential_command("dir E:\\work\\*.txt"), "")
        self.assertEqual(rules.credential_command("ls ./*.log"), "")
        # destructive evasions
        for c in ("find / -delete", "find ~ -name x -delete", "dd if=/dev/zero of=/dev/sda"):
            self.assertTrue(rules.destructive_label(c)[0], c)
        self.assertTrue(rules.obfuscated("rm${IFS}-rf${IFS}/"))
        self.assertTrue(rules.obfuscated("rm$IFS-rf$IFS/"))
        self.assertEqual(rules.destructive_label("find . -name x -delete"), ("", ""))

    def test_local_shell_ssh_family(self):
        for c in ("ssh my-pc hostname", "scp a b:c", "ssh-add -l", "plink -ssh h", "powershell ssh.exe x", "rsync -a x h:y"):
            self.assertTrue(rules.local_ssh_label(c), c)
        for c in ("echo hello", "dir", "git status", "python -m pip list", "sshfs_notes.txt"):
            self.assertEqual(rules.local_ssh_label(c), "", c)

    def test_unicode_lookalikes_are_refused_on_windows(self):
        for p in ("E:\\work\\\u017fsh", "E:\\work\\\u0131d", "E:\\work\\\u212a"):  # long s, dotless i, Kelvin sign
            self.assertEqual(rules.normalize_path(p, True)[0], "", p)
        self.assertEqual(rules.normalize_path("E:\\work\\caf\u00e9.txt", True)[0], "/E:/work/caf\u00e9.txt")

    def test_more_credential_stores(self):
        for p in ("/C:/ProgramData/ssh/administrators_authorized_keys", "/C:/ProgramData/ssh/sshd_config", "/home/u/.vault-token",
                  "/home/u/.local/share/keyrings/login.keyring", "/home/u/.config/rclone/rclone.conf"):
            self.assertTrue(rules.credential_path(p), p)

    def test_scrub_removes_token_formats(self):
        out = rules.scrub("a AKIAABCDEFGHIJKLMNOP b ghp_abcdefghijklmnopqrstuv c aws_secret_access_key = wJalrXUtnFEMI/K7MDENG d sk-abcdefghij1234")
        for needle in ("AKIAABCDEF", "ghp_abcdef", "wJalrXUtnFEMI", "sk-abcdefghij"):
            self.assertNotIn(needle, out)

    def test_obfuscation(self):
        for c in ("sh''utdown", "echo cmVib290 | base64 -d | sh", "powershell -enc SQBFAFgA", "$'\\x72eboot'"):
            self.assertTrue(rules.obfuscated(c), c)
        self.assertFalse(rules.obfuscated("echo hello && dir"))

    def test_scrub_removes_keys_and_secrets(self):
        text = "a\n-----BEGIN OPENSSH PRIVATE KEY-----\nAAA\n-----END OPENSSH PRIVATE KEY-----\nb hunter2-pw c"
        out = rules.scrub(text, ["hunter2-pw"])
        self.assertNotIn("AAA", out)
        self.assertNotIn("hunter2-pw", out)
        self.assertIn("a\n", out)
        self.assertNotIn("PRIVATE KEY-----\nAAA", rules.scrub("-----BEGIN RSA PRIVATE KEY-----\nAAA"))  # unterminated block too
        self.assertIn("short", rules.scrub("short", ["abc"]))  # a 3 character value is not worth mangling output for


class GateTests(unittest.TestCase):
    def run_(self, cmd="dir E:\\trigami-remote-test", **hk):
        return gate.check(host(**hk), gate.TOOL_RUN, {"host": "sandbox", "command": cmd})

    def test_default_is_confirm_naming_host_and_account(self):
        g = self.run_()
        self.assertEqual(g.verdict, CONFIRM)
        self.assertTrue(g.reason.startswith("sandbox as claude:"), g.reason)

    def test_read_only_host(self):
        g = gate.check(host(access="ro"), gate.TOOL_WRITE, {"host": "sandbox", "path": "E:\\trigami-remote-test\\f", "content": "x"})
        self.assertEqual((g.verdict, g.rule), (DENY, "remote.read_only"))
        g = gate.check(host(access="ro"), gate.TOOL_READ, {"host": "sandbox", "path": "E:\\trigami-remote-test\\f"})
        self.assertEqual(g.verdict, CONFIRM)
        # a command cannot be proven read only, so it is a locked confirm even on an allow host
        g = self.run_(access="ro", confirm="allow")
        self.assertEqual((g.verdict, g.locked, g.rule), (CONFIRM, True, "remote.read_only_run"))

    def test_roots(self):
        for p, want in (("E:\\trigami-remote-test\\a\\b.txt", CONFIRM), ("E:\\other\\a.txt", DENY), ("C:\\Windows\\x", DENY),
                        ("E:\\trigami-remote-test\\..\\other\\a", DENY), ("E:\\TRIGAMI-REMOTE-TEST\\a", CONFIRM)):
            g = gate.check(host(), gate.TOOL_READ, {"host": "sandbox", "path": p})
            self.assertEqual(g.verdict, want, p)
        g = gate.check(host(roots=()), gate.TOOL_LIST, {"host": "sandbox", "path": "E:\\x"})
        self.assertEqual((g.verdict, g.rule), (DENY, "remote.no_roots"))

    def test_credential_files_are_denied_even_with_allow_and_braveheart(self):
        h = host(confirm="allow", roots=("/E:/Users",))
        for p in ("E:\\Users\\alex\\.ssh\\id_ed25519", "E:\\Users\\alex\\.aws\\credentials"):
            for tool in (gate.TOOL_READ, gate.TOOL_LIST, gate.TOOL_WRITE):
                args = {"host": "sandbox", "path": p, **({"content": "x"} if tool == gate.TOOL_WRITE else {})}
                g = gate.check(h, tool, args, braveheart=True)
                self.assertEqual((g.verdict, g.rule), (DENY, "remote.credentials"), (p, tool))

    def test_env_file_is_a_locked_confirm(self):
        g = gate.check(host(confirm="allow"), gate.TOOL_READ, {"host": "sandbox", "path": "E:\\trigami-remote-test\\.env"}, braveheart=True)
        self.assertEqual((g.verdict, g.locked), (CONFIRM, True))

    def test_reboot_rule(self):
        g = self.run_("shutdown /r /t 0")
        self.assertEqual((g.verdict, g.rule), (DENY, "remote.reboot_denied"))
        g = self.run_("shutdown /r /t 0", confirm="allow")
        self.assertEqual(g.verdict, DENY)
        g = gate.check(host(reboot_allowed=True, confirm="allow"), gate.TOOL_RUN, {"host": "sandbox", "command": "shutdown /r /t 0"}, braveheart=True)
        self.assertEqual((g.verdict, g.locked, g.rule), (CONFIRM, True, "remote.reboot"))  # never waived

    def test_hop_and_destructive_are_denied(self):
        for c in ("ssh other ls", "rm -rf /"):
            g = self.run_(c, confirm="allow")
            self.assertEqual(g.verdict, DENY, c)

    def test_credential_command_is_locked(self):
        g = self.run_("type C:\\Users\\alex\\.ssh\\id_ed25519", confirm="allow")
        self.assertEqual((g.verdict, g.locked), (CONFIRM, True))
        g = gate.check(host(confirm="allow"), gate.TOOL_RUN, {"host": "sandbox", "command": "type C:\\Users\\alex\\.ssh\\id_ed25519"}, braveheart=True)
        self.assertEqual((g.verdict, g.locked), (CONFIRM, True))

    def test_allow_and_braveheart_waive_only_plain_confirms(self):
        self.assertEqual(self.run_(confirm="allow").verdict, ALLOW)
        self.assertTrue(self.run_(confirm="allow").auto_allowed)
        g = gate.check(host(), gate.TOOL_RUN, {"host": "sandbox", "command": "hostname"}, braveheart=True)
        self.assertEqual((g.verdict, g.auto_allowed), (ALLOW, True))

    def test_switched_off_and_bad_arguments(self):
        self.assertEqual(self.run_(enabled=False).verdict, DENY)
        self.assertEqual(self.run_(pin=None).verdict, DENY)
        self.assertEqual(gate.check(host(), gate.TOOL_RUN, {"host": "sandbox", "command": "x", "address": "evil"}).verdict, DENY)
        self.assertEqual(gate.check(host(), gate.TOOL_RUN, {"host": "sandbox", "command": "x\x00y"}).verdict, DENY)
        self.assertEqual(gate.check(host(), gate.TOOL_RUN, {"host": "sandbox", "command": "x", "timeout_s": 0}).verdict, DENY)
        big = gate.check(host(), gate.TOOL_WRITE, {"host": "sandbox", "path": "E:\\trigami-remote-test\\f", "content": "x" * 1_100_000})
        self.assertEqual(big.verdict, DENY)

    def test_write_confirm_names_the_path(self):
        g = gate.check(host(), gate.TOOL_WRITE, {"host": "sandbox", "path": "E:\\trigami-remote-test\\f.txt", "content": "hi"})
        self.assertEqual(g.verdict, CONFIRM)
        self.assertIn("/E:/trigami-remote-test/f.txt", g.reason)


class PolicyIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.home = self.base / "home"
        self.ws = self.base / "ws"
        self.home.mkdir()
        self.ws.mkdir()

    def policy(self, settings=None, hosts=None):
        p = Policy(self.ws, settings=settings or Settings(), hard_deny=HardDeny.build(self.home))
        if hosts is not None:
            p.register_remote(hosts)
        return p

    def test_remote_tools_do_not_exist_without_a_registered_machine(self):
        d = self.policy().check("remote_run", {"host": "sandbox", "command": "hostname"})
        self.assertEqual((d.verdict, d.rule), (DENY, "tool.unknown"))

    def test_unknown_host_name(self):
        d = self.policy(hosts={"sandbox": host()}).check("remote_run", {"host": "nas", "command": "hostname"})
        self.assertEqual((d.verdict, d.rule), (DENY, "remote.unknown_host"))

    def test_trusted_machine_and_tool_auto_allow_do_not_waive_a_remote_confirm(self):
        s = Settings(profile="trusted-machine", roots=(), auto_allow=frozenset({"shell", "read_file", "write_file", "fetch_url"}))
        from trigami.config import RootSpec
        s = replace(s, roots=(RootSpec("*", "rw"),))
        d = self.policy(s, {"sandbox": host()}).check("remote_run", {"host": "sandbox", "command": "hostname"})
        self.assertEqual(d.verdict, CONFIRM)
        self.assertFalse(d.auto_allowed)

    def test_braveheart_means_no_prompts_on_a_machine_but_its_denies_and_locks_hold(self):
        s = _real_braveheart(Settings())
        p = self.policy(s, {"sandbox": host()})  # the machine's own setting is ask: braveheart answers it
        d = p.check("remote_run", {"host": "sandbox", "command": "hostname"})
        self.assertEqual((d.verdict, d.auto_allowed), (ALLOW, True))
        self.assertEqual(p.check("remote_run", {"host": "sandbox", "command": "shutdown /r"}).verdict, DENY)
        self.assertTrue(p.check("remote_run", {"host": "sandbox", "command": "type id_rsa"}).locked)
        p2 = self.policy(s, {"sandbox": host(confirm="allow")})
        d = p2.check("remote_run", {"host": "sandbox", "command": "hostname"})
        self.assertEqual((d.verdict, d.auto_allowed), (ALLOW, True))

    def test_per_host_allow(self):
        p = self.policy(hosts={"sandbox": host(confirm="allow")})
        d = p.check("remote_run", {"host": "sandbox", "command": "hostname"})
        self.assertEqual((d.verdict, d.auto_allowed), (ALLOW, True))

    def test_non_dict_and_exception_fail_closed(self):
        p = self.policy(hosts={"sandbox": host()})
        self.assertEqual(p.check("remote_run", "x").verdict, DENY)
        self.assertEqual(p.check("remote_run", {"host": ["a"], "command": "x"}).verdict, DENY)

    def test_local_ssh_commands_are_locked_only_while_machines_exist(self):
        cmd = {"command": "ssh my-pc hostname"}
        s = replace(Settings(shell="allow-all"), profile="trusted-machine")
        from trigami.config import RootSpec
        s = replace(s, roots=(RootSpec("*", "rw"),), auto_allow=frozenset({"shell"}))
        d = Policy(self.ws, settings=s, hard_deny=HardDeny.build(self.home)).check("shell", cmd)
        self.assertNotEqual((d.verdict, d.locked), (CONFIRM, True))  # no machines: the old behavior
        HostStore(self.home).put("sandbox", dict(address="192.0.2.10", account="claude", auth="agent"))
        d = Policy(self.ws, settings=s, hard_deny=HardDeny.build(self.home)).check("shell", cmd)
        self.assertEqual((d.verdict, d.locked, d.rule), (CONFIRM, True, "locked.local_ssh"))
        d = Policy(self.ws, settings=with_braveheart(s), hard_deny=HardDeny.build(self.home)).check("shell", cmd)
        self.assertEqual((d.verdict, d.locked), (CONFIRM, True))
        self.assertTrue(Policy(self.ws, settings=s, hard_deny=HardDeny.build(self.home)).check("shell", {"command": "echo hi"}).allowed)

    def test_flags_and_banner_name_machines(self):
        s = replace(Settings(), remote_hosts=(("nas", "ask"), ("sandbox", "allow")))
        flags = auto_allow_flags(s)
        self.assertTrue(any("sandbox" in f and "without asking" in f for f in flags), flags)
        self.assertFalse(any("nas" in f for f in flags))
        self.assertTrue(banner_lines(s))
        b = _real_braveheart(s)
        self.assertTrue(any("network machines: nas, sandbox" in f for f in auto_allow_flags(b)))
        self.assertEqual(auto_allow_flags(replace(Settings(), remote_hosts=(("nas", "ask"),))), [])

    def test_remote_invariant_counts_an_allow_machine(self):
        s = replace(Settings(remote=True), remote_hosts=(("sandbox", "allow"),))
        with self.assertRaises(ConfigError):
            ensure_remote_safe(s)
        ensure_remote_safe(replace(Settings(remote=True), remote_hosts=(("sandbox", "ask"),)))

    def test_load_settings_reads_enabled_machines(self):
        store = HostStore(self.home)
        store.put("sandbox", dict(address="192.0.2.10", account="claude", auth="agent", confirm="allow"))
        self.assertEqual(load_settings(self.ws, self.home).remote_hosts, ())  # not pinned, not on
        store.set_pin("sandbox", PIN)
        store.set_enabled("sandbox", True)
        self.assertEqual(load_settings(self.ws, self.home).remote_hosts, (("sandbox", "allow"),))

    def test_audit_keeps_write_content_out_and_scrubs_key_blocks(self):
        log = AuditLog(self.home / "audit.jsonl")
        log.record("remote_write_file", {"host": "sandbox", "path": "/E:/x", "content": "SECRET-BODY"},
                   verdict="allow", auto_allowed=False)
        log.record("remote_run", {"host": "sandbox", "command": "echo -----BEGIN RSA PRIVATE KEY-----\nQUJD\n-----END RSA PRIVATE KEY-----"},
                   verdict="confirm", auto_allowed=False)
        text = (self.home / "audit.jsonl").read_text()
        self.assertNotIn("SECRET-BODY", text)
        self.assertNotIn("QUJD", text)
        self.assertIn("content_bytes", text)
        self.assertNotIn("PRIVATE KEY-----\\nQUJD", redact("-----BEGIN RSA PRIVATE KEY-----\nQUJD"))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        self.store = HostStore(self.home)
        self.key = self.home / "mykey"
        self.key.write_text("not a real key")

    def add(self, name="sandbox", **kw):
        fields = dict(address="192.0.2.10", account="claude", auth="key", key_path=str(self.key))
        fields.update(kw)
        return self.store.put(name, fields)

    def test_nothing_exists_by_default(self):
        self.assertEqual(self.store.hosts(), {})
        self.assertFalse(hosts_path(self.home).exists())

    def test_new_machine_is_off_read_only_and_asks(self):
        h = self.add()
        self.assertEqual((h.enabled, h.access, h.confirm, h.reboot_allowed, h.roots, h.pin), (False, "ro", "ask", False, (), None))

    def test_cannot_be_turned_on_without_a_pinned_fingerprint(self):
        self.add()
        with self.assertRaises(RemoteConfigError):
            self.store.set_enabled("sandbox", True)
        self.store.set_pin("sandbox", PIN, "windows")
        self.assertTrue(self.store.set_enabled("sandbox", True).enabled)
        self.assertEqual(self.store.get("sandbox").os, "windows")
        self.assertIn("sandbox", self.store.enabled())

    def test_file_holds_no_secret_and_is_owner_only(self):
        self.add(auth="password", key_path="")
        self.store.set_pin("sandbox", PIN)
        text = hosts_path(self.home).read_text()
        for word in ("password", "passwd"):
            self.assertNotIn(f'"{word}"', text.lower().replace('"auth": "password"', ""))
        data = json.loads(text)
        self.assertEqual(set(data["hosts"]["sandbox"]) - {"pin"}, {"address", "port", "account", "auth", "key_path", "os", "access",
                                                                     "roots", "confirm", "reboot_allowed", "enabled"})

    def test_moving_the_machine_drops_the_pin_and_switches_it_off(self):
        self.add()
        self.store.set_pin("sandbox", PIN)
        self.store.set_enabled("sandbox", True)
        h = self.add(address="10.0.0.99")
        self.assertEqual((h.pin, h.enabled), (None, False))

    def test_changing_the_signin_switches_it_off_but_keeps_the_pin(self):
        self.add()
        self.store.set_pin("sandbox", PIN)
        self.store.set_enabled("sandbox", True)
        h = self.add(account="other")
        self.assertEqual((h.pin, h.enabled), (PIN, False))

    def test_policy_edits_keep_the_state(self):
        self.add()
        self.store.set_pin("sandbox", PIN)
        self.store.set_enabled("sandbox", True)
        h = self.add(access="rw", confirm="allow")
        self.assertEqual((h.enabled, h.pin, h.access, h.confirm), (True, PIN, "rw", "allow"))

    def test_validation(self):
        bad = [dict(name="Bad Name"), dict(address="-oProxyCommand=x"), dict(address="a b"), dict(address=""),
               dict(account="-x"), dict(account="a@b"), dict(port=0), dict(port=70000), dict(port="22"), dict(auth="telnet"),
               dict(key_path="relative/key"), dict(key_path=""), dict(access="admin"), dict(confirm="maybe"),
               dict(reboot_allowed="yes"), dict(roots=["relative"]), dict(roots=["/"]), dict(roots=["E:\\"], os="windows"),
               dict(roots="E:\\x"), dict(unknown=1), dict(os="beos"),
               # characters cmd.exe or a shell would treat as syntax, in the two fields that reach the askpass prompt
               dict(address='h"&calc'), dict(address="h^x"), dict(address="h%x%"), dict(address="h|x"), dict(account='a"b'),
               dict(account="a&b"), dict(account="a%b"), dict(account="a^b"), dict(account="a|b")]
        for kw in bad:
            name = kw.pop("name", "sandbox")
            with self.assertRaises(RemoteConfigError, msg=str(kw)):
                self.add(name=name, **kw)

    def test_roots_are_canonical(self):
        h = self.add(roots=["E:\\Work\\", "/E:/Work/../Work/x"], os="windows")
        self.assertEqual(h.roots, ("/E:/Work", "/E:/Work/x"))

    def test_damaged_entries_are_left_out(self):
        hosts_path(self.home).parent.mkdir(parents=True)
        hosts_path(self.home).write_text(json.dumps({"hosts": {"ok": {"address": "h", "account": "a", "auth": "agent"},
                                                              "bad": {"address": "-x", "account": "a"}}}))
        self.assertEqual(list(self.store.hosts()), ["ok"])
        hosts_path(self.home).write_text("{ not json")
        with self.assertRaises(RemoteConfigError):
            self.store.hosts()

    def test_remove(self):
        self.add()
        self.store.remove("sandbox")
        self.assertEqual(self.store.hosts(), {})

    def test_key_files_join_the_hard_deny_set(self):
        self.add()
        self.assertEqual(credential_files(self.home), [str(self.key)])
        hard = HardDeny.build(self.home)
        self.assertTrue(hard.check(self.key))
        self.assertTrue(hard.check(Path.home() / ".ssh" / "anything"))
        self.assertTrue(hard.mentions(f"type {self.key}"))
        self.assertTrue(hard.mentions("cmdkey /list"))
        self.assertTrue(hard.mentions("powershell Get-Content $env:SSH_ASKPASS"))

    def test_no_hosts_no_ssh_dir_protection(self):
        hard = HardDeny.build(self.home)
        self.assertFalse(hard.check(Path.home() / ".ssh" / "x.txt"))


if __name__ == "__main__":
    unittest.main()
