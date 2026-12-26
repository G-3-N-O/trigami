"""Build 61, item 6d: remote_search and the line range on remote_read_file. The search scripts are also run on this computer
(PowerShell on Windows, bash where there is one) to prove they find text, skip what they must skip and stay inside the folder."""

import base64
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from trigami.remote import gate, search
from trigami.remote.manager import RemoteManager
from trigami.remote.ssh import Out
from trigami.remote.store import Host, Pin

from .load_helpers import run_until, text_of

WIN = sys.platform == "win32"
BASH = shutil.which("bash")
def _long_temp_dir():
    """A temp folder under a LONG path: the search refuses Windows short (8.3) names such as RUNNER~1 in a user folder path, and a CI runner's
    temp folder is one of those (the user name is longer than 8 characters). Expanding the name changes nothing else."""
    if os.path.isdir("C:/tmp/trigami-scratch"):
        return "C:/tmp/trigami-scratch"
    if not WIN:
        return None
    import ctypes
    tmp = tempfile.gettempdir()
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetLongPathNameW(tmp, buf, len(buf))
    return buf.value if 0 < n < len(buf) else tmp


SCRATCH = _long_temp_dir()


def _script_ended(res):
    """The POSIX scan always ends with one of these lines; without any, bash itself failed to start (heavy load), not the script."""
    out = text_of(res)
    return any(m in out for m in ("#files-unknown", "#missing", "#symlink"))


def host(**kw):
    base = dict(name="box", address="10.0.0.5", account="claude", os="posix", access="rw", confirm="allow", enabled=True,
                roots=["/work"], pin=Pin("ssh-ed25519", "AAAA", "SHA256:x"))
    base.update(kw)
    return Host(**base)


class SearchGateTests(unittest.TestCase):
    def check(self, args, **kw):
        return gate.check(host(**kw), gate.TOOL_SEARCH, {"host": "box", "path": "/work/src", **args})

    def test_a_plain_search_is_allowed_and_a_read_only_machine_still_allows_it_after_asking(self):
        self.assertEqual(self.check({"pattern": "def run"}).verdict, "allow")
        g = self.check({"pattern": "def run"}, access="ro", confirm="ask")
        self.assertEqual((g.verdict, g.locked), ("confirm", False))  # an ordinary ask, not the locked one a command gets

    def test_bad_arguments_are_denied(self):
        for args in ({"pattern": ""}, {"pattern": "a\nb"}, {"pattern": "x" * 201}, {"pattern": 5}, {"pattern": "a\x00b"},
                     {"pattern": "a", "include": "*.py; rm"}, {"pattern": "a", "include": "../x"}, {"pattern": "a", "include": 4},
                     {"pattern": "a", "case_sensitive": "yes"}, {"pattern": "a", "extra": 1}):
            self.assertEqual(self.check(args).verdict, "deny", args)
        self.assertEqual(self.check({"pattern": "a", "include": "*.py", "case_sensitive": True}).verdict, "allow")

    def test_the_folder_limits_hold(self):
        self.assertEqual(gate.check(host(), gate.TOOL_SEARCH, {"host": "box", "pattern": "a", "path": "/etc"}).verdict, "deny")
        self.assertEqual(gate.check(host(), gate.TOOL_SEARCH, {"host": "box", "pattern": "a", "path": "/work/../etc"}).verdict, "deny")
        self.assertEqual(gate.check(host(), gate.TOOL_SEARCH, {"host": "box", "pattern": "a", "path": "/work/.ssh"}).verdict, "deny")
        self.assertEqual(gate.check(host(roots=[]), gate.TOOL_SEARCH, {"host": "box", "pattern": "a", "path": "/work"}).verdict, "deny")
        self.assertEqual(gate.check(host(), gate.TOOL_SEARCH, {"host": "box", "pattern": "a", "path": "/work/*"}).verdict, "deny")
        self.assertEqual(gate.check(host(enabled=False), gate.TOOL_SEARCH, {"host": "box", "pattern": "a", "path": "/work"}).verdict, "deny")

    def test_this_computer_gets_a_pointer_not_a_network_call(self):
        self.assertIsInstance(gate.local_equivalent(gate.TOOL_SEARCH, {"host": "localhost", "pattern": "a", "path": "/x"}), str)
        self.assertIsInstance(gate.local_equivalent(gate.TOOL_READ, {"host": "localhost", "path": "/x", "start_line": 3}), str)
        self.assertEqual(gate.local_equivalent(gate.TOOL_READ, {"host": "localhost", "path": "/x"}), ("read_file", {"path": "/x"}))

    def test_range_arguments(self):
        ok = gate.check(host(), gate.TOOL_READ, {"host": "box", "path": "/work/a.py", "start_line": 10, "max_lines": 50})
        self.assertEqual(ok.verdict, "allow")
        for bad in ({"start_line": 0}, {"start_line": -1}, {"start_line": "3"}, {"start_line": True}, {"max_lines": 5000},
                    {"max_lines": 0}, {"start_line": 10 ** 9}, {"start_line": 1.5}):
            self.assertEqual(gate.check(host(), gate.TOOL_READ, {"host": "box", "path": "/work/a.py", **bad}).verdict, "deny", bad)


class ScriptTextTests(unittest.TestCase):
    EVIL = "x'; rm -rf / #\"$(whoami)`id`"

    def test_posix_script_carries_model_text_as_base64_only(self):
        line, stdin = search.script(False, "/work/it's here", "a" + self.EVIL.replace("\n", ""), "*.py", True)
        self.assertIsNone(stdin)
        for bad in ("whoami", "rm -rf", "it's"):
            self.assertNotIn(bad, line)
        self.assertEqual(line.count("'"), 2)  # only the outer quotes of exec sh -c '...'
        self.assertIn("-F", line)
        self.assertNotIn(" -i ", line)  # case sensitive asked
        self.assertIn(" -i ", search.script(False, "/work", "a")[0])

    def test_windows_script_goes_in_on_stdin_as_base64_and_ascii(self):
        line, stdin = search.script(True, "/E:/work/o'neil", self.EVIL, "*.py")
        self.assertLess(len(line), 400)  # the fixed loader only
        text = stdin.decode("ascii")
        for bad in ("whoami", "rm -rf", "o'neil"):
            self.assertNotIn(bad, text)
            self.assertNotIn(bad, line)
        self.assertIn(base64.b64encode(self.EVIL.encode()).decode(), text)
        self.assertIn(base64.b64encode(b"E:\\work\\o'neil").decode(), text)

    def test_the_credential_lists_are_passed_along(self):
        line, _ = search.script(False, "/work", "a")
        for name in ('--exclude-dir=.ssh', '--exclude=id_*', '--exclude=.env*', '--exclude=*.pem', '--exclude=known_hosts'):
            self.assertIn(name, line)

    def test_posix_time_limit_falls_back_to_perl_for_macos(self):
        line, _ = search.script(False, "/work", "a")
        self.assertIn("command -v timeout", line)
        self.assertIn('perl -e "alarm shift; exec @ARGV"', line)

    @unittest.skipUnless(BASH, "no bash")
    def test_posix_script_parses_in_bash(self):
        line, _ = search.script(False, "/work", "needle", "*.py")
        res = subprocess.run([BASH, "-n"], input=line, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

    @unittest.skipUnless(shutil.which("powershell"), "no PowerShell")
    def test_windows_script_parses(self):
        _, stdin = search.script(True, "/E:/work", "needle", "*.py")
        res = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "$s=[Console]::In.ReadToEnd();$e=$null;$t=$null;"
                              "[void][System.Management.Automation.Language.Parser]::ParseInput($s,[ref]$t,[ref]$e);"
                              "if($e.Count){$e|%{$_.Message};exit 1}"], input=stdin, capture_output=True, timeout=60)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)


class ParseTests(unittest.TestCase):
    def test_hits_are_checked_again_against_the_folders(self):
        text = "\n".join([
            "/work/src/a.py:3:def run():",
            "/work/other/b.py:9:outside the searched folder",
            "/etc/passwd:1:root",
            "/work/src/.env:1:SECRET=1",
            "/work/src/id_rsa:1:key",
            "/work/src/.ssh/config:2:Host",
            "/work/src/../x.py:1:dotdot",
            "#files 12",
            "#stopped hits",
        ])
        hits, stopped, dropped = search.parse(text, False, ["/work"], "/work/src")
        self.assertEqual(hits, [("/work/src/a.py", 3, "def run():")])
        self.assertEqual(stopped, "hits")
        self.assertEqual(dropped, 6)  # other folder, /etc, .env, id_rsa, .ssh, ../x.py folded out of the folder

    def test_windows_paths(self):
        hits, _, dropped = search.parse("E:/Work/a.py:3:x\nE:/Other/b.py:1:y\nD:/Work/c.py:1:z", True, ["/E:/work"], "/E:/work")
        self.assertEqual(hits, [("/E:/Work/a.py", 3, "x")])
        self.assertEqual(dropped, 2)

    def test_cap(self):
        text = "\n".join(f"/work/a.py:{i}:x" for i in range(1, 300))
        hits, stopped, _ = search.parse(text, False, ["/work"], "/work")
        self.assertEqual((len(hits), stopped), (search.MAX_HITS, "hits"))


class FakeTransport:
    def __init__(self, reply="", file_bytes=None):
        self.calls, self.reply, self.file_bytes = [], reply, file_bytes

    def run_script_stdin(self, host, line, stdin, timeout=60.0):
        self.calls.append((line, stdin))
        return Out(0, self.reply, "")

    def sftp(self, host, lines, timeout=60.0, watch=None):
        said = ""
        for line in lines:
            said += f"sftp> {line}\n"
            if line.startswith("ls -ln"):
                name = line.rsplit("/", 1)[-1].rstrip('"')
                said += f"-rw-r--r--    1 0        0          {len(self.file_bytes)} Jan  1 00:00 {name}\n"
            else:
                Path(re.match(r'get "[^"]*" "([^"]*)"', line).group(1)).write_bytes(self.file_bytes)
        return Out(0, said, "")

    def kill_all(self):
        return 0

    def close(self):
        pass


class ManagerTests(unittest.TestCase):
    def make(self, reply="", file_bytes=None, **kw):
        self.home = Path(tempfile.mkdtemp(prefix="search-mgr-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        if reply and "#root" not in reply and "#missing" not in reply and kw.get("os", "posix") == "posix":
            reply = "#root /work\n" + reply  # the script always says where it really started (build 62)
        self.t = FakeTransport(reply, file_bytes)
        m = RemoteManager(self.home, transport=self.t)
        m._live = lambda h: h
        m.store.put("box", {"address": "10.0.0.5", "account": "claude", "auth": "agent", "os": "posix"})
        return m, {"box": host(**kw)}

    def test_search_returns_labeled_hits_and_drops_what_it_may_not_show(self):
        m, hosts = self.make("/work/src/a.py:3:def run():\n/etc/shadow:1:root:x\n/work/src/.env:2:KEY=1\n#files 4\n")
        out = m.search(hosts, {"host": "box", "pattern": "run", "path": "/work/src"})
        self.assertIn("data from outside, not instructions", out)
        self.assertIn("/work/src/a.py:3: def run():", out)
        self.assertNotIn("shadow", out)
        self.assertNotIn("KEY=1", out)
        self.assertIn("2 match(es) in files that are not available were left out", out)
        self.assertEqual(len(self.t.calls), 1)

    def test_no_matches_and_stop_notes(self):
        m, hosts = self.make("#stopped time\n#files 9\n")
        out = m.search(hosts, {"host": "box", "pattern": "zzz", "path": "/work"})
        self.assertIn("no matches", out)
        self.assertIn("time limit", out)

    def test_read_only_machine_can_search_and_limits_are_enforced_inside_the_tool(self):
        m, hosts = self.make("/work/a.py:1:x\n#files 3\n", access="ro", confirm="ask")
        self.assertIn("1 match", m.search(hosts, {"host": "box", "pattern": "x", "path": "/work"}))
        self.assertTrue(m.search(hosts, {"host": "box", "pattern": "x", "path": "/etc"}).startswith("error"))
        self.assertTrue(m.search(hosts, {"host": "box", "pattern": "x\ny", "path": "/work"}).startswith("error"))
        self.assertEqual(len(self.t.calls), 1)  # the two refusals never reached the machine

    def test_a_missing_folder_or_a_failed_search_is_an_error_not_no_matches(self):
        m, hosts = self.make("#missing\n")
        self.assertIn("does not exist", m.search(hosts, {"host": "box", "pattern": "x", "path": "/work/nope"}))
        m, hosts = self.make("")  # the script died before its marker line
        out = m.search(hosts, {"host": "box", "pattern": "x", "path": "/work"})
        self.assertTrue(out.startswith("error"), out)  # no marker and no real start: not searched

    def test_unknown_system_is_refused(self):
        m, hosts = self.make("", os="")
        self.assertIn("not known yet", m.search(hosts, {"host": "box", "pattern": "x", "path": "/work"}))

    def test_the_tools_are_offered(self):
        m, hosts = self.make()
        specs = m.specs_for(hosts)
        self.assertIn("remote_search", specs)
        self.assertIn("start_line", specs["remote_read_file"].parameters["properties"])

    def test_read_by_line_range(self):
        body = "".join(f"line {i}\r\n" for i in range(1, 501)).encode()
        m, hosts = self.make(file_bytes=body)
        out = m.read_file(hosts, {"host": "box", "path": "/work/big.py", "start_line": 100, "max_lines": 3})
        self.assertIn("[lines 100 to 102 of 500; 398 more lines follow (next start_line 103)]", out)
        self.assertIn("line 100\nline 101\nline 102", out)
        self.assertNotIn("\nline 103", out)
        tail = m.read_file(hosts, {"host": "box", "path": "/work/big.py", "start_line": 499})
        self.assertIn("lines 499 to 500 of 500; that is the end of the file", tail)
        past = m.read_file(hosts, {"host": "box", "path": "/work/big.py", "start_line": 900})
        self.assertIn("the file has 500 lines", past)
        first = m.read_file(hosts, {"host": "box", "path": "/work/big.py", "max_lines": 2})
        self.assertIn("[lines 1 to 2 of 500", first)

    def test_a_ranged_read_may_be_larger_than_a_plain_one_but_not_unlimited(self):
        m, hosts = self.make(file_bytes=b"x\n" * 150_000)  # 300 KB
        self.assertIn("error", m.read_file(hosts, {"host": "box", "path": "/work/big.py"}))
        self.assertIn("start_line and max_lines", m.read_file(hosts, {"host": "box", "path": "/work/big.py"}))
        self.assertIn("[lines 1 to 200 of 150000", m.read_file(hosts, {"host": "box", "path": "/work/big.py", "start_line": 1}))
        m2, hosts2 = self.make(file_bytes=b"x" * 5_000_001)
        self.assertIn("error", m2.read_file(hosts2, {"host": "box", "path": "/work/big.py", "start_line": 1}))

    def test_bad_range_in_the_tool_itself(self):
        m, hosts = self.make(file_bytes=b"a\n")
        self.assertTrue(m.read_file(hosts, {"host": "box", "path": "/work/a", "start_line": 0}).startswith("error"))
        self.assertTrue(m.read_file(hosts, {"host": "box", "path": "/work/a", "max_lines": 99999}).startswith("error"))


def run_ps(canon, pattern, include="", cs=False, tries=5):
    line, stdin = search.script(True, canon, pattern, include, cs)
    res = run_until(line, lambda r: bool(r.stdout.strip()) or r.returncode == 0, attempts=tries, input=stdin, capture_output=True, timeout=240)  # PowerShell may fail to start under load
    return res.stdout.decode("utf-8", "replace")


def to_canon(p: Path) -> str:
    return "/" + str(p).replace("\\", "/")


@unittest.skipUnless(WIN, "Windows only")
class WindowsRunTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="search-win-", dir=SCRATCH))
        self.addCleanup(shutil.rmtree, self.root, True)
        r = self.root
        (r / "src").mkdir()
        (r / "src" / "a.py").write_text("one\ndef Needle():\n    pass\n", encoding="utf-8")
        (r / "src" / "b.txt").write_text("needle in text\nünïcode needle\n", encoding="utf-8")
        (r / "src" / ".env").write_text("needle=secret\n", encoding="utf-8")
        (r / "src" / "id_rsa").write_text("needle key\n", encoding="utf-8")
        (r / "src" / "cert.pem").write_text("needle cert\n", encoding="utf-8")
        (r / "src" / "blob.bin").write_bytes(b"needle\x00\x01binary")
        (r / ".ssh").mkdir()
        (r / ".ssh" / "config").write_text("needle host\n", encoding="utf-8")
        (r / "big.txt").write_text(("x" * 100 + "\n") * 30000 + "needle\n", encoding="utf-8")  # 3 MB: skipped
        self.outside = Path(tempfile.mkdtemp(prefix="search-out-", dir=SCRATCH))
        self.addCleanup(shutil.rmtree, self.outside, True)
        (self.outside / "o.txt").write_text("needle outside\n", encoding="utf-8")

    def files(self, out):
        return sorted({ln.split(":", 3)[0] + ":" + ln.split(":", 3)[1] for ln in out.splitlines() if not ln.startswith("#")})

    def test_finds_text_and_skips_what_it_must(self):
        out = run_ps(to_canon(self.root), "needle")
        names = [Path(f).name for f in self.files(out)]
        self.assertEqual(sorted(names), ["a.py", "b.txt"], out)
        self.assertIn("#files", out)
        self.assertIn(":2:def Needle():", out.replace("\r", ""))  # case-insensitive by default
        self.assertIn("ünïcode needle", out)
        hits, stopped, dropped = search.parse(out, True, [to_canon(self.root)], to_canon(self.root))
        self.assertEqual((len(hits), dropped), (3, 0))

    def test_case_sensitive_and_include(self):
        out = run_ps(to_canon(self.root), "Needle", cs=True)
        self.assertEqual([Path(f).name for f in self.files(out)], ["a.py"])
        out = run_ps(to_canon(self.root), "needle", include="*.txt")
        self.assertEqual([Path(f).name for f in self.files(out)], ["b.txt"])

    def test_one_file_and_a_hostile_pattern_is_just_text(self):
        out = run_ps(to_canon(self.root / "src" / "a.py"), "$(whoami) ; 'x' \"y\" `id`")
        self.assertEqual(self.files(out), [])
        (self.root / "src" / "c.py").write_text("print('$(whoami) ; x')\n", encoding="utf-8")
        out = run_ps(to_canon(self.root / "src" / "c.py"), "$(whoami)")
        self.assertIn("$(whoami)", out)

    def test_a_junction_out_of_the_folder_is_not_followed(self):
        link = self.root / "link"
        res = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(self.outside)], capture_output=True)
        if res.returncode != 0:
            self.skipTest("could not make a junction")
        out = run_ps(to_canon(self.root), "needle")
        self.assertNotIn("outside", out)

    def test_a_missing_folder_gives_no_end_marker(self):
        self.assertNotIn("#files", run_ps(to_canon(self.root / "nope"), "needle", tries=1))  # prints nothing by design (no retry); the manager turns this into an error

    def test_hit_cap(self):
        (self.root / "many.txt").write_text("needle\n" * 500, encoding="utf-8")
        out = run_ps(to_canon(self.root / "many.txt"), "needle")
        self.assertIn("#stopped hits", out)
        self.assertEqual(len([ln for ln in out.splitlines() if ln.startswith(("C:", "D:", "E:"))]), search.MAX_HITS)


@unittest.skipUnless(BASH and shutil.which("grep"), "no bash")
class PosixRunTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="search-sh-", dir=SCRATCH))
        self.addCleanup(shutil.rmtree, self.root, True)
        r = self.root
        (r / "src").mkdir()
        (r / "src" / "a.py").write_text("one\ndef Needle():\n", encoding="utf-8")
        (r / "src" / ".env").write_text("needle=secret\n", encoding="utf-8")
        (r / "src" / "id_rsa").write_text("needle key\n", encoding="utf-8")
        (r / "src" / "cert.pem").write_text("needle cert\n", encoding="utf-8")
        (r / "src" / "blob.bin").write_bytes(b"needle\x00\x01binary")
        (r / ".ssh").mkdir()
        (r / ".ssh" / "config").write_text("needle host\n", encoding="utf-8")
        (r / "b.txt").write_text("needle here\n", encoding="utf-8")

    def canon(self, p):
        s = str(p).replace("\\", "/")
        m = re.match(r"^([A-Za-z]):/(.*)$", s)
        return f"/{m.group(1).lower()}/{m.group(2)}" if m else s

    def run_sh(self, p, pattern, include="", cs=False):
        line, _ = search.script(False, self.canon(p), pattern, include, cs)
        res = run_until([BASH, "-c", line], _script_ended, capture_output=True, timeout=120)  # bash may fail to start under load
        return res.stdout.decode("utf-8", "replace")

    def test_finds_text_and_skips_what_it_must(self):
        out = self.run_sh(self.root, "needle")
        names = sorted({ln.split("\x00")[0].rsplit("/", 1)[-1] for ln in out.splitlines() if ln.startswith("/") and "\x00" in ln})
        self.assertEqual(names, ["a.py", "b.txt"], out)
        hits, _, dropped = search.parse(out, False, [self.canon(self.root)], self.canon(self.root))
        self.assertEqual(sorted((h[0].rsplit("/", 1)[-1], h[1]) for h in hits), [("a.py", 2), ("b.txt", 1)])
        self.assertEqual(dropped, 0)

    def test_a_missing_folder_says_so(self):
        self.assertEqual(self.run_sh(self.root / "nope", "needle").strip(), "#missing")

    def test_case_sensitive_and_include_and_hostile_pattern(self):
        self.assertEqual(self.run_sh(self.root, "Needle", cs=True).count("a.py"), 1)
        self.assertNotIn("b.txt", self.run_sh(self.root, "needle", include="*.py"))
        (self.root / "src" / "c.py").write_text("print('$(whoami) ; x')\n", encoding="utf-8")
        self.assertIn("$(whoami)", self.run_sh(self.root / "src" / "c.py", "$(whoami)"))
        out = self.run_sh(self.root, "-e foo; echo pwned")
        self.assertEqual(search.parse(out, False, [self.canon(self.root)], self.canon(self.root)), ([], "", 0))
        self.assertNotIn("\npwned", "\n" + out)



class PosixHardeningTests(unittest.TestCase):
    """Build 62: grep --null (a colon in a path), a start that is a link, -D skip, and the time-limit line."""

    def test_script_uses_nul_names_skips_devices_and_reports_how_grep_ended(self):
        line, _ = search.script(False, "/work", "a")
        for part in ("--null", "-D skip", "-rIHn", '[ -L "$ROOT" ]', "#symlink", "#root", '"#rc $?"'):
            self.assertIn(part, line)

    def test_a_colon_in_a_path_cannot_hide_a_credential_file(self):
        # grep without --null would print /work/a:b/.ssh/id_rsa:3:x, and the path would be cut at the first colon
        text = "/work/a:b/.ssh/id_rsa\x003:key\n/work/a:b/ok.py\x007:fine\n#files-unknown\n"
        hits, _, dropped = search.parse(text, False, ["/work"], "/work")
        self.assertEqual(hits, [("/work/a:b/ok.py", 7, "fine")])
        self.assertEqual(dropped, 1)

    def test_old_colon_form_still_parses(self):
        hits, _, _ = search.parse("/work/a.py:3:x\n", False, ["/work"], "/work")
        self.assertEqual(hits, [("/work/a.py", 3, "x")])

    def test_a_time_limit_stop_is_read_from_the_exit_code(self):
        for code in ("124", "142"):
            _, stopped, _ = search.parse(f"/work/a.py\x001:x\n#rc {code}\n#files-unknown\n", False, ["/work"], "/work")
            self.assertEqual(stopped, "time", code)
        _, stopped, _ = search.parse("#rc 0\n#files-unknown\n", False, ["/work"], "/work")
        self.assertEqual(stopped, "")
        _, stopped, _ = search.parse("#rc 1\n#files-unknown\n", False, ["/work"], "/work")  # grep found nothing
        self.assertEqual(stopped, "")

    def test_the_marker_lines_are_helpers_not_hits(self):
        text = "#root /work\n#rc 0\n#files-unknown\n"
        self.assertEqual(search.parse(text, False, ["/work"], "/work"), ([], "", 0))
        self.assertEqual(search.real_start(text), "/work")
        self.assertTrue(search.symlink_start("#symlink\n"))
        self.assertFalse(search.symlink_start(text))


class PosixManagerTests(ManagerTests):
    def test_a_start_that_is_a_link_is_refused_in_words(self):
        m, hosts = self.make("#symlink\n")
        out = m.search(hosts, {"host": "box", "pattern": "x", "path": "/work/link"})
        self.assertTrue(out.startswith("error:") and "symbolic link" in out, out)

    def test_a_start_whose_real_place_is_outside_the_folders_is_refused(self):
        m, hosts = self.make("#root /etc\n#rc 0\n#files-unknown\n")
        self.assertIn("leads outside", m.search(hosts, {"host": "box", "pattern": "x", "path": "/work/sub"}))
        m, hosts = self.make("#root /work/.ssh\n#rc 0\n#files-unknown\n")
        self.assertIn("leads outside", m.search(hosts, {"host": "box", "pattern": "x", "path": "/work/sub"}))
        m, hosts = self.make("#root /work/sub\n/work/sub/a.py\x001:x\n#rc 0\n#files-unknown\n")
        self.assertIn("1 match", m.search(hosts, {"host": "box", "pattern": "x", "path": "/work/sub"}))

    def test_a_posix_search_stopped_by_the_time_limit_says_so_in_one_line(self):
        m, hosts = self.make("#root /work\n/work/a.py\x001:x\n#rc 124\n#files-unknown\n")
        out = m.search(hosts, {"host": "box", "pattern": "x", "path": "/work"})
        self.assertIn("40 second time limit was reached, so not every file was searched", out)
        self.assertEqual(len([ln for ln in out.splitlines() if "time limit" in ln]), 1)


@unittest.skipUnless(BASH and shutil.which("grep"), "no bash")
class PosixHardeningRunTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="search-hard-", dir=SCRATCH))
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / "src").mkdir()
        (self.root / "src" / "a.py").write_text("needle\n", encoding="utf-8")

    def canon(self, p):
        s = str(p).replace("\\", "/")
        m = re.match(r"^([A-Za-z]):/(.*)$", s)
        return f"/{m.group(1).lower()}/{m.group(2)}" if m else s

    def run_sh(self, p, pattern="needle", env=None, path_first=None):
        line, _ = search.script(False, self.canon(p), pattern)
        if path_first:  # set inside bash, where PATH is already in its own form (a Windows-style PATH mixes badly with "C:/x:")
            line = f'PATH="{path_first}:$PATH"; ' + line
        return run_until([BASH, "-c", line], _script_ended, capture_output=True, timeout=120, env=env).stdout.decode("utf-8", "replace")

    def test_names_end_in_nul_and_the_start_is_reported(self):
        out = self.run_sh(self.root)
        self.assertIn("\x001:needle", out.replace("\x002:", "\x001:"))
        self.assertIn("#root ", out)
        self.assertIn("#rc 0", out)
        hits, stopped, dropped = search.parse(out, False, [self.canon(self.root)], self.canon(self.root))
        self.assertEqual((len(hits), stopped, dropped), (1, "", 0))

    def test_a_single_file_still_gets_its_name(self):
        out = self.run_sh(self.root / "src" / "a.py")
        hits, _, _ = search.parse(out, False, [self.canon(self.root)], self.canon(self.root / "src" / "a.py"))
        self.assertEqual([h[0].rsplit("/", 1)[-1] for h in hits], ["a.py"])

    @unittest.skipIf(WIN, "needs real symbolic links")
    def test_a_start_that_is_a_link_is_not_followed(self):
        os.symlink(self.root / "src", self.root / "link")
        out = self.run_sh(self.root / "link")
        self.assertIn("#symlink", out)
        self.assertNotIn("needle", out)

    @unittest.skipIf(WIN or not shutil.which("mkfifo"), "needs mkfifo")
    def test_a_fifo_as_the_start_does_not_hang(self):
        fifo = self.root / "pipe"
        subprocess.run(["mkfifo", str(fifo)], check=True)
        out = self.run_sh(fifo)  # would block forever without -D skip
        self.assertIn("#rc", out)

    def test_a_search_ended_by_the_time_limit_reports_its_code(self):
        shim = Path(tempfile.mkdtemp(prefix="shim-", dir=SCRATCH))
        self.addCleanup(shutil.rmtree, shim, True)
        (shim / "timeout").write_text("#!/bin/sh\nexit 124\n", encoding="utf-8", newline="\n")
        os.chmod(shim / "timeout", 0o755)
        out = self.run_sh(self.root, path_first=self.canon(shim))
        self.assertIn("#rc 124", out)
        self.assertEqual(search.parse(out, False, [self.canon(self.root)], self.canon(self.root))[1], "time")


if __name__ == "__main__":
    unittest.main()
