"""Build 123 (2.2.2): a second search engine when DuckDuckGo turns a search away, and no search of everything through Git Bash."""
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from trigami import rootsearch, tools as tools_mod
from trigami.config import Settings
from trigami.policy import ALLOW, Policy
from trigami.tools import Toolbox

CHECK = "<html>Unfortunately, bots use DuckDuckGo too. anomaly-modal</html>"
PAGE = '<a class="result__a" href="https://one.example/a">From the first</a><a class="result__snippet">s</a>'
ROWS = {"results": [{"title": "From the *second*", "url": "https://two.example/b", "snippet": "line one\nline  two " + "x" * 400},
                    {"title": "bad", "url": "javascript:alert(1)", "snippet": ""}, {"title": "", "url": "https://three.example/"}]}


class _Web(BaseHTTPRequestHandler):
    first, second, seen = (200, PAGE), (200, json.dumps(ROWS)), []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        _Web.seen.append((self.path, body, dict(self.headers)))
        status, text = _Web.first if self.path == "/first" else _Web.second
        self.send_response(status)
        self.send_header("Content-Length", str(len(text.encode())))
        self.end_headers()
        self.wfile.write(text.encode())


class Search(unittest.TestCase):
    def setUp(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Web)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in (("SEARCH_URL", base + "/first"), ("SEARCH_URL_2", base + "/second")):
            p = mock.patch.object(tools_mod, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.tb = Toolbox(Path(tmp.name), trust_env=False)
        _Web.first, _Web.second, _Web.seen = (200, PAGE), (200, json.dumps(ROWS)), []

    def search(self, query="q"):
        return self.tb.web_search({"query": query})

    def asked(self):
        return [s[0] for s in _Web.seen]

    def test_the_second_is_not_asked_when_the_first_answers(self):
        self.assertTrue(self.search().startswith("1. From the first"))
        _Web.first = (200, "<html>nothing</html>")
        self.assertEqual(self.search("other"), "no results for: other")
        self.assertEqual(self.asked(), ["/first", "/first"])

    def test_a_check_page_or_an_http_error_goes_to_the_second_and_stays_there(self):
        for answer in ((202, CHECK), (200, CHECK), (202, "wait"), (403, "no"), (500, "")):
            with self.subTest(answer=answer):
                self.tb._search_away, _Web.first, _Web.seen = "", answer, []
                out = self.search(f"a {answer}")
                self.assertTrue(out.startswith("1. From the *second*\n   https://two.example/b\n   line one line two x"), out)
                self.assertIn("\n2. https://three.example/", out)
                self.assertNotIn("javascript", out)
                self.assertTrue(all(len(line) < 210 for line in out.splitlines()))
                self.search(f"b {answer}")
                self.assertEqual(self.asked(), ["/first", "/second", "/second"])

    def test_what_the_second_is_sent(self):
        _Web.first = (202, CHECK)
        self.tb.web_search({"query": 'say "h\u00e9" \\ now', "count": 3})
        _path, body, headers = _Web.seen[1]
        self.assertEqual(json.loads(body), {"query": 'say "h\u00e9" \\ now', "max_results": 3})
        self.assertEqual((headers["Content-Type"], headers["X-Keenable-Title"]), ("application/json", "Trigami"))
        self.assertTrue(headers["User-Agent"].startswith("Trigami/"))

    def test_when_both_fail_the_model_reads_why_the_first_did(self):
        _Web.first = (202, CHECK)
        for answer in ((429, "{}"), (200, "<html>"), (200, '{"results": 5}'), (200, '{"error": "x"}'), (200, '{"results": ["x"]}')):
            _Web.second = answer
            self.assertTrue(self.search(str(answer)).startswith("error: the search engine asked for a human check"), answer)

    def test_no_second_try_without_a_network(self):
        with mock.patch.object(tools_mod, "SEARCH_URL", "http://127.0.0.1:1/first"):
            self.assertTrue(self.search().startswith("error: fetch failed"))
        self.assertEqual(self.asked(), [])

    def test_a_result_about_captchas_is_still_read(self):
        _Web.first = (202, CHECK)
        _Web.second = (200, json.dumps({"results": [{"title": "Verify you are human captcha", "url": "https://c.example/", "snippet": "captcha"}]}))
        self.assertTrue(self.search().startswith("1. Verify you are human captcha"))

    def test_the_policy_pins_both_and_the_second_never_asks(self):
        def resolver(second):
            return lambda host, port, proto=0: [(2, 1, 6, "", ("93.184.216.34" if host == "html.duckduckgo.com" else second, port))]
        with tempfile.TemporaryDirectory() as root:
            for second, pinned in (("93.184.216.35", ["93.184.216.35"]), ("0.0.0.0", []), ("10.0.0.5", [])):
                p = Policy(Path(root), settings=Settings(), resolver=resolver(second))
                self.assertEqual(p.check("web_search", {"query": "x"}).verdict, ALLOW, second)
                self.assertEqual(list(p.pinned_addresses("api.keenable.ai", 443) or []), pinned)
                self.assertEqual(p.pinned_addresses("html.duckduckgo.com", 443), ["93.184.216.34"])


GIT = r'& "C:\Program Files\Git\bin\bash.exe" '
FIND = r'& "C:\Program Files\Git\usr\bin\find.exe" '


class RootSearch(unittest.TestCase):
    def refused(self, command, bash=r"C:\Program Files\Git\bin\bash.exe"):
        with mock.patch.object(rootsearch.shutil, "which", return_value=bash):
            return rootsearch.searches_everything(command)

    def test_refused(self):
        for script in ("find / -maxdepth 4 -name x", "find /", "find // -name x", "find -L / -name x 2>/dev/null", "find /proc -name x", "find /dev/ -type c",
                       "find /c/Users / -name x", "cd / && find . -name x", "cd /; ls -lR", "ls -R /", "ls -laR /*", "du -sh /", "du -a /proc/sys",
                       "grep -rn foo /", "grep --recursive foo /", "grep -r -e foo /", "rg foo /", "rg --files /", "echo hi; time find / -name x | head",
                       "X=1 find / -name x", "timeout 60 find / -name x", "for i in 1; do find / -name $i; done", "x=$(find / -name y)", "echo a\nfind / -name b",
                       "bash -c 'find / -name x'", "/usr/bin/find / -name x"):
            self.assertTrue(self.refused(GIT + "-lc '" + script.replace("'", "''") + "'") if "'" not in script else self.refused(GIT + '-c "' + script + '"'), script)
        for command in ('bash -c "find / -name x"', "sh -c 'find /'", 'cmd /c "bash -c \'find / -name x\'"', 'cmd /c bash -c "find /"', "bash --login -c 'du /'",
                        FIND + "/ -name x", "cd C:\\x; " + GIT + "-c 'find / -name x' | Select-Object -First 5", "powershell -Command \"bash -c 'find /'\""):
            self.assertTrue(self.refused(command), command)

    def test_not_refused(self):
        for script in ("find . -name x", "find /c/Users/name -name x", "find /e/scratch -name / ", "find src -path /proc -prune", "find x -newer /dev/null", "ls /", "ls -la /",
                       "ls -R src", "du -sh .", "grep foo /etc/hosts", "grep -r / src", "rg / src", "grep -rn foo src 2>/dev/null", "grep -rn foo src 2> /dev/null", "grep -r foo . /dev/null",
                       "echo find /", "cd /c/x && find . -name x", "cat a > /dev/null; find . -name x", "ssh server 'find / -name x'", "find .", "find", "git grep -n x"):
            self.assertFalse(self.refused(GIT + '-c "' + script + '"'), script)
        for command in ("dir /s", "cmd /c dir /s /b C:\\", "Get-ChildItem C:\\ -Recurse", "find /", "find / -name x", 'cmd /c find /i "x" a.txt', "ssh linux \"find / -name x\"",
                        "wsl find / -name x", "wsl -- bash -c 'find / -name x'", "python -c \"print('find /')\"", "bash build.sh", "bash", "", "bash -c \"find / ", "git log --all -- /"):
            self.assertFalse(self.refused(command), command)
        for wsl in (r"C:\WINDOWS\system32\bash.exe", r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\bash.exe", None):
            self.assertFalse(self.refused("bash -c 'find / -name x'", wsl), wsl)
        self.assertFalse(self.refused(r"C:\Windows\System32\bash.exe -c 'find / -name x'"))

    def test_a_bare_find_counts_only_when_it_is_gits(self):
        self.assertTrue(self.refused("find / -name x", r"C:\Trigami\tools\mingit\usr\bin\find.exe"))
        self.assertFalse(self.refused("find / -name x", r"C:\WINDOWS\system32\find.exe"))

    def test_the_shell_tool_answers_at_once_on_windows_only(self):
        with tempfile.TemporaryDirectory() as root:
            tb = Toolbox(Path(root), trust_env=False)
            with mock.patch.object(tb, "_shell_argv", side_effect=RuntimeError("started")):
                with mock.patch.object(tools_mod, "IS_WINDOWS", True):
                    self.assertEqual(tb._shell_run({"command": GIT + "-c 'find / -name x'"}), rootsearch.REFUSAL)
                with mock.patch.object(tools_mod, "IS_WINDOWS", False), self.assertRaisesRegex(RuntimeError, "started"):
                    tb.sandbox = "off"
                    tb._shell_run({"command": GIT + "-c 'find / -name x'"})


if __name__ == "__main__":
    unittest.main()
