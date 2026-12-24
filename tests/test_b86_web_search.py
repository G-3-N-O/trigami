"""Build 86 (W2): the model is invited to search, there is no cap on how often, an identical query in one run is not sent again.
No network: the search page is a canned string handed to fetch_url."""
import re
import tempfile
import unittest
from pathlib import Path

from trigami import tools as tools_mod
from trigami.tools import Toolbox, WEB_SEARCH_DESCRIPTION

FIXTURES = Path(__file__).parent / "fixtures"
RESULTS = (FIXTURES / "ddg_results.html").read_text(encoding="utf-8")
NO_RESULTS = (FIXTURES / "ddg_no_results.html").read_text(encoding="utf-8")


class SearchTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tb = Toolbox(Path(self._tmp.name), trust_env=False)
        self.sent: list[str] = []
        self.page = RESULTS

        def fake_fetch(args, *, _form=None, _headers=None):
            if _headers:  # the second engine (2.2.2) is out of reach here
                return "HTTP 503\n"
            self.sent.append((_form or b"").decode())
            return "HTTP 200\n" + self.page
        self.tb.fetch_url = fake_fetch

    def test_offered_by_default_and_the_description_invites_use(self):
        spec = Toolbox(Path(self._tmp.name), trust_env=False).specs["web_search"]
        d = spec.description
        self.assertEqual(d, WEB_SEARCH_DESCRIPTION)
        for word in ("unsure", "B-tree", "third attempt", "short description", "never pasted output", "fetch_url"):
            self.assertIn(word, d)
        self.assertNotIn("At most", d)
        self.assertLessEqual(len(d.split()), 70)

    def test_identical_query_is_not_sent_again_and_says_so(self):
        first = self.tb.web_search({"query": "How do B-tree splits work"})
        again = self.tb.web_search({"query": "  how do   b-tree SPLITS work "})
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(again, "(same search as search 1; results reused)\n" + first)
        self.assertEqual(self.tb.searches, 1)
        other = self.tb.web_search({"query": "b-tree page reuse free list"})
        self.assertTrue(other.startswith("1. "))
        self.assertEqual(len(self.sent), 2)

    def test_the_twentieth_distinct_search_is_not_stopped(self):
        for i in range(20):
            out = self.tb.web_search({"query": f"distinct question {i}"})
            self.assertTrue(out.startswith("1. "), (i, out))
        self.assertEqual(len(self.sent), 20)
        self.assertEqual(self.tb.searches, 20)

    def test_errors_are_not_reused(self):
        self.page = "<html>Unfortunately, bots use DuckDuckGo too. anomaly-modal</html>"
        self.assertTrue(self.tb.web_search({"query": "x"}).startswith("error:"))
        self.page = RESULTS
        self.assertTrue(self.tb.web_search({"query": "x"}).startswith("1. "))
        self.assertEqual(len(self.sent), 2)

    def test_result_shape_the_step_line_counts(self):
        # The step list (activity.js) counts the "N. " lines for "Searched the web: <query> - N results"; no results says "no results for:".
        out = self.tb.web_search({"query": "x", "count": 3})
        self.assertEqual(len(re.findall(r"(?m)^\d+\. ", out)), 3)
        self.page = NO_RESULTS
        self.assertTrue(self.tb.web_search({"query": "zzz"}).startswith("no results for:"))


if __name__ == "__main__":
    unittest.main()
