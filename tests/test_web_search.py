import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from trigami import tools as tools_mod
from trigami.agent import Agent
from trigami.audit import AuditLog
from trigami.config import Settings
from trigami.executor import Executor
from trigami.policy import ALLOW, CONFIRM, DENY, Policy
from trigami.tools import Toolbox, parse_search_results

from . import test_agent
from .stub_server import OPENAI_PATH, oa_calls, oa_text

FIXTURES = Path(__file__).parent / "fixtures"
RESULTS = (FIXTURES / "ddg_results.html").read_text(encoding="utf-8")
NO_RESULTS = (FIXTURES / "ddg_no_results.html").read_text(encoding="utf-8")


def public_resolver(host, port, proto=0):
    return [(2, 1, 6, "", ("93.184.216.34", port))]


class ParserTests(unittest.TestCase):
    def test_redirect_links_are_decoded_and_ads_skipped(self):
        res = parse_search_results(RESULTS, 20)
        self.assertEqual(res[0][1], "https://docs.python.org/3/library/venv.html?x=1&y=2")
        self.assertNotIn("Buy things now", [t for t, _a, _s in res])
        self.assertTrue(all("duckduckgo.com" not in a for _t, a, _s in res))
        self.assertEqual(res[-1][1], "http://plain.example.com/direct")  # an unwrapped link stays as it is

    def test_title_and_snippet_text_is_plain(self):
        title, _addr, snippet = parse_search_results(RESULTS)[0]
        self.assertEqual(title, "venv — Creation of virtual environments")
        self.assertTrue(snippet.startswith('The venv module supports creating lightweight "virtual environments"'))
        self.assertNotIn("<", title + snippet)

    def test_caps_on_count_title_and_snippet(self):
        self.assertEqual(len(parse_search_results(RESULTS, 3)), 3)
        long = parse_search_results(RESULTS, 20)[2]
        self.assertEqual(len(long[0]), 120)
        self.assertEqual(len(long[2]), 200)
        self.assertTrue(long[0].endswith("...") and long[2].endswith("..."))

    def test_no_results_page(self):
        self.assertEqual(parse_search_results(NO_RESULTS), [])
        self.assertEqual(parse_search_results(""), [])


class _Handler(BaseHTTPRequestHandler):
    page = RESULTS
    seen: list = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        form = self.rfile.read(length).decode("ascii") if length else ""
        type(self).seen.append((self.path, self.headers.get("Host"), form, self.headers.get("User-Agent"),
                                self.headers.get("Content-Type")))
        body = type(self).page.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/html/"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _Handler.page = RESULTS
        _Handler.seen = []
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        p = mock.patch.object(tools_mod, "SEARCH_URL", self.url)
        p.start()
        self.addCleanup(p.stop)
        self.tb = Toolbox(Path(self._tmp.name), trust_env=False)

    def test_format_and_default_count(self):
        out = self.tb.web_search({"query": "python venv"})
        self.assertTrue(out.startswith("1. venv"))
        self.assertIn("\n   https://docs.python.org/3/library/venv.html?x=1&y=2\n   The venv module", out)
        self.assertEqual(sum(1 for line in out.splitlines() if line[:3] in ("1. ", "5. ")), 2)
        self.assertNotIn("\n6. ", out)

    def test_count_is_clamped_to_eight(self):
        out = self.tb.web_search({"query": "x", "count": 50})
        self.assertIn("\n8. ", out)
        self.assertNotIn("\n9. ", out)

    def test_it_goes_through_fetch_url_with_the_encoded_query(self):
        calls = []
        real = self.tb.fetch_url
        self.tb.fetch_url = lambda a, **kw: (calls.append((a, kw)), real(a, **kw))[1]
        self.tb.web_search({"query": "ModuleNotFoundError: No module named 'x y'"})
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0]["url"], self.url)
        # A form POST, as the page's own search box sends it, with Trigami named in the User-Agent (no browser disguise).
        path, _host, form, agent, ctype = _Handler.seen[0]
        self.assertEqual((path, form), ("/html/", "q=ModuleNotFoundError%3A+No+module+named+%27x+y%27"))
        self.assertTrue(agent.startswith("Trigami/"), agent)
        self.assertEqual(ctype, "application/x-www-form-urlencoded")

    def test_a_check_page_is_an_error_not_no_results(self):
        _Handler.page = "<html><body>Unfortunately, bots use DuckDuckGo too. anomaly-modal</body></html>"
        self.assertTrue(self.tb.web_search({"query": "x"}).startswith("error: the search engine asked for a human check"))

    def test_fetch_url_itself_still_refuses_post_when_methods_are_off(self):
        self.assertEqual(self.tb.fetch_url({"url": self.url, "method": "POST"}), "error: only GET is enabled")

    def test_it_uses_the_pinned_address(self):
        pins = []
        tb = Toolbox(Path(self._tmp.name), trust_env=False, pin_source=lambda h, p: (pins.append((h, p)), ["127.0.0.1"])[1])
        tb.web_search({"query": "x"})
        self.assertEqual(pins, [("127.0.0.1", self.server.server_address[1])])

    def test_query_is_capped_at_300_characters(self):
        self.tb.web_search({"query": "a" * 1000})
        self.assertEqual(len(_Handler.seen[0][2]), len("q=") + 300)

    def test_no_results_line(self):
        _Handler.page = NO_RESULTS
        self.assertEqual(self.tb.web_search({"query": "zzz"}), "no results for: zzz")

    def test_empty_query_and_provider_error(self):
        self.assertTrue(self.tb.web_search({"query": "  "}).startswith("error:"))
        with mock.patch.object(tools_mod, "SEARCH_URL", "http://127.0.0.1:1/html/"):
            self.assertTrue(self.tb.web_search({"query": "x"}).startswith("error:"))

    def test_no_search_cap_and_a_new_toolbox_has_its_own_cache(self):  # build 86: the per-run cap of 10 is gone
        for i in range(25):
            self.assertTrue(self.tb.web_search({"query": f"q{i}"}).startswith("1. "))
        self.assertEqual(len(_Handler.seen), 25)
        self.assertTrue(Toolbox(Path(self._tmp.name), trust_env=False).web_search({"query": "q0"}).startswith("1. "))


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def policy(self, **kw):
        return Policy(self.root, settings=Settings(**kw), resolver=public_resolver)

    def test_allowed_in_every_profile_without_a_confirm(self):
        for profile in ("safe", "trusted-machine"):
            d = self.policy(profile=profile).check("web_search", {"query": "x"})
            self.assertEqual((d.verdict, d.rule), (ALLOW, "web.search"), profile)
        self.assertEqual(self.policy().settings.profile, "safe")

    def test_braveheart_still_allows(self):
        from trigami.config import with_braveheart
        d = Policy(self.root, settings=with_braveheart(Settings()), resolver=public_resolver).check("web_search", {"query": "x"})
        self.assertEqual(d.verdict, ALLOW)

    def test_bad_arguments_are_denied(self):
        p = self.policy()
        for args in ({}, {"query": ""}, {"query": 5}, {"query": "x", "count": "3"}, {"query": "x", "url": "http://a/"}):
            self.assertEqual(p.check("web_search", args).verdict, DENY, args)

    def test_the_host_is_resolved_and_pinned_for_the_toolbox(self):
        p = self.policy()
        p.check("web_search", {"query": "x"})
        self.assertEqual(p.pinned_addresses("html.duckduckgo.com", 443), ["93.184.216.34"])

    def test_a_private_answer_for_the_host_needs_a_confirm(self):
        p = Policy(self.root, settings=Settings(), resolver=lambda h, port, proto=0: [(2, 1, 6, "", ("10.0.0.5", port))])
        self.assertEqual(p.check("web_search", {"query": "x"}).verdict, CONFIRM)

    def test_default_session_exposes_it_and_the_audit_records_it(self):
        tb = Toolbox(self.root, trust_env=False)
        self.assertIn("web_search", tb.specs)
        self.assertIn("web_search", [s["name"] for s in tb.schemas()])
        log_path = self.root / "audit.jsonl"
        ex = Executor(self.policy(), tb, audit=AuditLog(log_path))
        with mock.patch.dict(tb.specs, {"web_search": tools_mod.ToolSpec(
                "web_search", "d", tb.specs["web_search"].parameters, lambda a: "1. x")}):
            res = ex.run("web_search", {"query": "x"})
        self.assertEqual(res.status, "ok")
        self.assertIn("web_search", log_path.read_text(encoding="utf-8"))


class PromptAndStuckTests(test_agent.Base):
    def test_system_prompt_names_web_search_and_says_to_search_first(self):
        system, _tools = self.make_agent()._mode_setup()
        self.assertIn("web_search", system)
        self.assertIn("Search before you ask the user or call ask_for_help", system)
        self.assertNotIn("duckduckgo.com/html", system)

    def test_old_hint_stays_when_only_fetch_url_is_present(self):
        agent = self.make_agent()
        agent.executor.toolbox.specs.pop("web_search")
        system, _tools = agent._mode_setup()
        self.assertIn("duckduckgo.com/html", system)
        self.assertNotIn("web_search", system)

    def test_stuck_path_nudges_a_search_first_then_hands_off(self):
        hints = []
        calls = [oa_calls(("c%d" % i, "shell", {"command": "type nope.txt # %d" % i})) for i in range(1, 10)] + [oa_text("I give up.")]
        self.stub.queue(OPENAI_PATH, *calls)
        self.confirm_answer = True
        agent = self.make_agent()
        agent.provider.note_stuck_hint = lambda: hints.append(len(self.stub.requests))
        res = agent.run("read nope.txt")
        self.assertEqual(res.status, "done")
        self.assertEqual(len(hints), 1)
        self.assertGreaterEqual(hints[0], 9)  # build 48: an ignored nudge is repeated once; only then the hand-off
        seventh = str(self.stub.requests[6]["body"]["messages"])
        self.assertEqual(seventh.count("search the web for the error text"), 2)
        fourth = str(self.stub.requests[3]["body"]["messages"])
        self.assertIn("web_search", fourth)
        self.assertIn("search the web for the error text", fourth)
        self.assertNotIn("search the web for the error text", str(self.stub.requests[2]["body"]["messages"]))

    def test_a_search_since_progress_goes_straight_to_the_hint(self):
        hints = []
        agent = self.make_agent()
        agent.provider.note_stuck_hint = lambda: hints.append(1)
        agent._note_progress("web_search", "ok", "1. x")
        for _ in range(3):
            agent._note_progress("shell", "error", "error: boom")
        self.assertEqual(len(hints), 1)
        self.assertEqual(agent._nudges, [])

    def test_without_web_search_the_hint_is_not_delayed(self):
        hints = []
        agent = self.make_agent()
        agent.executor.toolbox.specs.pop("web_search")
        agent.provider.note_stuck_hint = lambda: hints.append(1)
        for _ in range(3):
            agent._note_progress("shell", "error", "error: boom")
        self.assertEqual(len(hints), 1)


@unittest.skipUnless(os.environ.get("TRIGAMI_LIVE_SEARCH") == "1", "set TRIGAMI_LIVE_SEARCH=1 to search DuckDuckGo for real")
class LiveSearchTest(unittest.TestCase):
    def test_live_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Toolbox(Path(tmp), trust_env=False).web_search({"query": "python venv documentation", "count": 3})
        print(out)
        self.assertTrue(out.startswith("1. "), out)
        self.assertIn("https://", out)


if __name__ == "__main__":
    unittest.main()
