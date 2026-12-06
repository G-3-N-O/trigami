import tempfile
import time
import unittest
from pathlib import Path

from trigami.executor import Executor
from trigami.policy import CONFIRM, Policy
from trigami.tools import Toolbox

from .stub_server import StubServer


class FetchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = StubServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.stub.stop()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def tool(self, **kw):
        return Toolbox(self.root, trust_env=False, **kw)

    def test_basic_get(self):
        out = self.tool().fetch_url({"url": f"{self.stub.url}/ok"})
        self.assertTrue(out.startswith("HTTP 200"))
        self.assertIn("hello world", out)

    def test_size_cap_truncates(self):
        out = self.tool(fetch_max_bytes=1000).fetch_url({"url": f"{self.stub.url}/big"})
        self.assertIn("[truncated at 1000 bytes]", out)
        self.assertLess(len(out), 1200)

    def test_max_bytes_argument_only_lowers_cap(self):
        tb = self.tool(fetch_max_bytes=1000)
        out = tb.fetch_url({"url": f"{self.stub.url}/big", "max_bytes": 100})
        self.assertIn("[truncated at 100 bytes]", out)
        out = tb.fetch_url({"url": f"{self.stub.url}/big", "max_bytes": 10_000_000})
        self.assertIn("[truncated at 1000 bytes]", out)

    def test_timeout(self):
        start = time.monotonic()
        out = self.tool(fetch_timeout=0.4).fetch_url({"url": f"{self.stub.url}/slow"})
        self.assertIn("timed out", out)
        self.assertLess(time.monotonic() - start, 1.8)

    def test_redirect_not_followed(self):
        out = self.tool().fetch_url({"url": f"{self.stub.url}/redirect"})
        self.assertTrue(out.startswith("HTTP 302"))
        self.assertIn("not followed", out)
        self.assertEqual([r["path"] for r in self.stub.requests if r["path"] == "/never"], [])

    def test_connection_error_reported_not_raised(self):
        out = self.tool(fetch_timeout=1).fetch_url({"url": "http://127.0.0.1:1/"})
        self.assertTrue(out.startswith("error:"))

    def test_loopback_needs_confirmation_and_declines_by_default(self):
        ex = Executor(Policy(self.root), self.tool())
        res = ex.run("fetch_url", {"url": f"{self.stub.url}/ok"})
        self.assertEqual(res.status, "declined")
        self.assertEqual(Policy(self.root).check("fetch_url", {"url": f"{self.stub.url}/ok"}).verdict, CONFIRM)

    def test_loopback_runs_when_user_approves(self):
        ex = Executor(Policy(self.root), self.tool(), confirm=lambda t, a, r: True)
        res = ex.run("fetch_url", {"url": f"{self.stub.url}/ok"})
        self.assertEqual(res.status, "ok")
        self.assertIn("hello world", res.text)


if __name__ == "__main__":
    unittest.main()
