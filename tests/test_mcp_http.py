"""The Streamable HTTP MCP client against an in-process fake server (127.0.0.1 only, fake tokens)."""

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from tests.fake_http_mcp import PROTOCOL, FakeMcp
from trigami.mcp import McpManager
from trigami.mcp.client import McpAuthRequired, McpError, McpTimeout
from trigami.mcp.http_client import HttpClient
from trigami.mcp.redact import make_redactor
from trigami.mcp.store import make_plan

TOKEN = "FAKE-TOKEN-ABC123"
AUTH = f"Bearer {TOKEN}"


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.fakes: list[FakeMcp] = []
        self.clients: list[HttpClient] = []

    def tearDown(self):
        for c in self.clients:
            c.close()
        for f in self.fakes:
            f.stop()
        self._tmp.cleanup()

    def fake(self, **kw) -> FakeMcp:
        f = FakeMcp(**kw).start()
        self.fakes.append(f)
        return f

    def client(self, fake, headers=None, redact=None, url=None) -> HttpClient:
        c = HttpClient("fake", url or fake.url, headers or {}, self.dir / "fake.log", redact)
        self.clients.append(c)
        return c

    def log_file(self) -> str:
        return (self.dir / "fake.log").read_text(encoding="utf-8")


class FlowTests(Base):
    def run_flow(self, mode):
        f = self.fake(mode=mode)
        c = self.client(f, {"X-Custom": "hello", "Content-Type": "text/plain"})
        c.start(5)
        self.assertEqual(c.server_info["name"], "fake")
        self.assertEqual(c.protocol_version, PROTOCOL)
        self.assertTrue(c.alive)
        tools = c.list_tools(5)
        self.assertEqual([t["name"] for t in tools], ["echo", "fail"])
        out = c.call_tool("echo", {"text": "hi there"}, 5)
        self.assertEqual(out["content"][0]["text"], "hi there")
        bad = c.call_tool("fail", {}, 5)
        self.assertIs(bad["isError"], True)
        sid = next(iter(f.sessions))
        calls = [r for r in f.requests if r["method"] == "POST" and r["body"].get("method") == "tools/list"]
        h = calls[0]["headers"]
        self.assertEqual(h["mcp-session-id"], sid)
        self.assertEqual(h["mcp-protocol-version"], PROTOCOL)
        self.assertEqual(h["x-custom"], "hello")
        self.assertEqual(h["content-type"], "application/json")  # a user header cannot change the framing
        self.assertIn("text/event-stream", h["accept"])
        self.assertEqual(h["user-agent"], "Trigami/1 (MCP client)")
        self.assertEqual(f.count("notifications/initialized"), 1)
        c.close()
        c.close()  # idempotent
        self.assertEqual(f.deleted, [sid])
        self.assertFalse(c.alive)
        with self.assertRaises(McpError):
            c.request("tools/list", {}, 1)
        return f, c

    def test_json_flow(self):
        f, c = self.run_flow("json")
        self.assertIn("POST tools/call -> 200 (JSON)", c.stderr_tail_text())
        self.assertIn("DELETE", c.stderr_tail_text())
        self.assertIn("POST tools/call", self.log_file())

    def test_sse_flow_with_notification_and_server_request(self):
        f, c = self.run_flow("sse")
        self.assertIn("(SSE, 3 events)", c.stderr_tail_text())
        replies = [r for r in f.client_replies if r.get("id") == "srv-1"]
        self.assertTrue(replies)
        self.assertEqual(replies[0]["error"]["code"], -32601)

    def test_no_capabilities_advertised(self):
        f = self.fake()
        self.client(f).start(5)
        self.assertEqual(f.init_params["capabilities"], {})
        self.assertEqual(f.init_params["protocolVersion"], PROTOCOL)

    def test_server_without_sessions(self):
        f = self.fake(sessions=False)
        c = self.client(f)
        c.start(5)
        self.assertEqual(c.call_tool("echo", {"text": "x"}, 5)["content"][0]["text"], "x")
        self.assertNotIn("mcp-session-id", f.requests[-1]["headers"])
        c.close()
        self.assertEqual(f.deleted, [])

    def test_concurrent_calls_and_unique_ids(self):
        f = self.fake(mode="sse")
        c = self.client(f)
        c.start(5)
        results, errors = {}, []

        def work(i):
            try:
                results[i] = c.call_tool("echo", {"text": f"msg{i}"}, 10)["content"][0]["text"]
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(15)
        self.assertEqual(errors, [])
        self.assertEqual(results, {i: f"msg{i}" for i in range(8)})
        ids = [r["body"]["id"] for r in f.requests if isinstance(r["body"], dict) and r["body"].get("method") == "tools/call"]
        self.assertEqual(len(ids), 8)
        self.assertEqual(len(set(ids)), 8)


class AuthTests(Base):
    def test_oauth_message_when_no_credentials(self):
        f = self.fake(require_auth=AUTH)
        c = self.client(f)
        with self.assertRaises(McpAuthRequired) as cm:
            c.start(5)
        self.assertIn("OAuth", str(cm.exception))
        self.assertIn("Authorization header", str(cm.exception))
        self.assertFalse(c.alive)

    def test_wrong_token_message_and_no_secret_anywhere(self):
        f = self.fake(require_auth=AUTH)
        wrong = "Bearer FAKE-WRONG-ZZZ999"
        c = self.client(f, {"Authorization": wrong}, make_redactor([wrong]))
        with self.assertRaises(McpError) as cm:
            c.start(5)
        self.assertNotIsInstance(cm.exception, McpAuthRequired)
        self.assertIn("rejected the credentials", str(cm.exception))
        self.assertNotIn("ZZZ999", str(cm.exception))
        self.assertEqual(f.requests[0]["headers"]["authorization"], wrong)  # it did arrive
        self.assertNotIn("ZZZ999", c.stderr_tail_text())
        self.assertNotIn("ZZZ999", self.log_file())

    def test_good_token_arrives_but_never_shows_in_log_or_errors(self):
        f = self.fake(require_auth=AUTH, mode="sse")
        c = self.client(f, {"Authorization": AUTH}, make_redactor([AUTH]))
        c.start(5)
        c.list_tools(5)
        posts = [r for r in f.requests if r["method"] == "POST"]
        self.assertTrue(all(r["headers"].get("authorization") == AUTH for r in posts))
        f.require_auth = "Bearer something-else"
        with self.assertRaises(McpError) as cm:
            c.call_tool("echo", {"text": "x"}, 5)
        self.assertNotIn(TOKEN, str(cm.exception))
        self.assertFalse(c.alive)
        self.assertNotIn(TOKEN, c.stderr_tail_text(1000, 100000))
        self.assertNotIn(TOKEN, self.log_file())

    def test_secret_in_error_body_is_redacted(self):
        f = self.fake(behavior="http500", body_secret="BODYSECRET-77")
        c = self.client(f, redact=make_redactor(["BODYSECRET-77"]))
        with self.assertRaises(McpError) as cm:
            c.start(5)
        self.assertIn("HTTP 500", str(cm.exception))
        self.assertIn("[hidden]", str(cm.exception))
        self.assertNotIn("BODYSECRET-77", str(cm.exception))
        self.assertNotIn("BODYSECRET-77", c.stderr_tail_text())

    def test_secret_in_rpc_error_is_redacted(self):
        f = self.fake(behavior="rpc_error", body_secret="BODYSECRET-88")
        c = self.client(f, redact=make_redactor(["BODYSECRET-88"]))
        c.start(5)
        with self.assertRaises(McpError) as cm:
            c.call_tool("echo", {"text": "x"}, 5)
        self.assertIn("code -32000", str(cm.exception))
        self.assertNotIn("BODYSECRET-88", str(cm.exception))
        self.assertTrue(c.alive)


class FailureTests(Base):
    def test_redirect_refused_and_nothing_sent_to_target(self):
        target = self.fake()
        f = self.fake(behavior="redirect", redirect_to=target.url)
        c = self.client(f, {"Authorization": AUTH}, make_redactor([AUTH]))
        with self.assertRaises(McpError) as cm:
            c.start(5)
        self.assertIn("redirected", str(cm.exception))
        self.assertIn("127.0.0.1", str(cm.exception))
        self.assertNotIn("/mcp", str(cm.exception))
        self.assertEqual(target.requests, [])
        self.assertEqual(len(f.requests), 1)

    def test_legacy_sse_server(self):
        f = self.fake(behavior="legacy405")
        with self.assertRaises(McpError) as cm:
            self.client(f).start(5)
        self.assertIn("older SSE", str(cm.exception))

    def test_404_at_initialize(self):
        f = self.fake(behavior="notfound")
        with self.assertRaises(McpError) as cm:
            self.client(f).start(5)
        self.assertIn("nothing answers at that address", str(cm.exception))

    def test_wrong_content_type(self):
        f = self.fake(behavior="html")
        with self.assertRaises(McpError) as cm:
            self.client(f).start(5)
        self.assertIn("something other than JSON", str(cm.exception))

    def test_session_loss(self):
        f = self.fake()
        c = self.client(f)
        c.start(5)
        f.forget_session()
        with self.assertRaises(McpError) as cm:
            c.call_tool("echo", {"text": "x"}, 5)
        self.assertIn("forgot this session", str(cm.exception))
        self.assertFalse(c.alive)
        c.close()
        self.assertEqual(f.deleted, [])

    def test_timeout(self):
        f = self.fake(slow_seconds=5)
        c = self.client(f)
        c.start(5)
        f.behavior = "slow"
        t0 = time.monotonic()
        with self.assertRaises(McpTimeout):
            c.call_tool("echo", {"text": "x"}, 0.6)
        self.assertLess(time.monotonic() - t0, 3)

    def test_sse_without_our_answer(self):
        f = self.fake(mode="sse")
        c = self.client(f)
        c.start(5)
        f.behavior = "noanswer"
        with self.assertRaises(McpTimeout):
            c.call_tool("echo", {"text": "x"}, 5)

    def test_oversize_json_and_sse(self):
        for mode in ("json", "sse"):
            f = self.fake(mode=mode)
            c = self.client(f)
            c.start(5)
            f.behavior = "oversize"
            with self.assertRaises(McpError) as cm:
                c.call_tool("echo", {"text": "x"}, 20)
            self.assertIn("too large", str(cm.exception))
            self.assertTrue(c.alive)

    def test_oversize_request(self):
        f = self.fake()
        c = self.client(f)
        c.start(5)
        with self.assertRaises(McpError) as cm:
            c.call_tool("echo", {"text": "x" * 1_100_000}, 5)
        self.assertIn("too large", str(cm.exception))

    def test_non_loopback_http_refused_at_construction(self):
        for url in ("http://example.com/mcp", "http://192.168.1.5:8000/mcp", "ftp://127.0.0.1/mcp"):
            with self.assertRaises(McpError):
                HttpClient("x", url, {})

    def test_secret_in_query_refused(self):
        with self.assertRaises(McpError):
            HttpClient("x", "https://example.com/mcp?api_key=abc", {})

    def test_bad_header_value_refused_without_echo(self):
        with self.assertRaises(McpError) as cm:
            HttpClient("x", "https://example.com/mcp", {"Authorization": "Bearer FAKE\r\nX: y"})
        self.assertNotIn("FAKE", str(cm.exception))

    def test_https_to_plain_server_fails_plainly(self):
        f = self.fake()
        c = self.client(f, {"Authorization": AUTH}, url=f"https://127.0.0.1:{f.port}/mcp")
        t0 = time.monotonic()
        with self.assertRaises(McpError) as cm:
            c.start(5)
        self.assertLess(time.monotonic() - t0, 6)
        msg = str(cm.exception)
        self.assertRegex(msg, r"secure connection|closed unexpectedly|certificate|could not")
        self.assertNotIn(TOKEN, msg)
        self.assertEqual(f.count("initialize"), 0)

    def test_connection_refused(self):
        f = self.fake()
        url = f.url
        f.stop()
        c = HttpClient("x", url, {})
        with self.assertRaises(McpError) as cm:
            c.start(3)
        self.assertIn("127.0.0.1", str(cm.exception))

    def test_no_proxy_environment_is_read(self):
        old = os.environ.get("HTTP_PROXY")
        os.environ["HTTP_PROXY"] = "http://127.0.0.1:9"
        try:
            f = self.fake()
            c = self.client(f)
            c.start(5)
            self.assertEqual(c.call_tool("echo", {"text": "p"}, 5)["content"][0]["text"], "p")
        finally:
            if old is None:
                os.environ.pop("HTTP_PROXY", None)
            else:
                os.environ["HTTP_PROXY"] = old


class Secrets:
    def __init__(self, data):
        self.data = data

    def get(self, account):
        return self.data.get(account)


class ManagerTests(Base):
    def test_manager_test_and_snapshot_against_the_fake(self):
        f = self.fake(mode="sse", require_auth=AUTH)
        home = self.dir / "home"
        mgr = McpManager(home, lambda: [], Secrets({"mcp:rem:hdr:authorization": AUTH}))
        try:
            srv = mgr.store.put("rem", {"url": f.url, "header_names": ["Authorization"], "enabled": True})
            mgr.store.approve("rem", make_plan(srv, home, []).digest)
            tools, _notes = mgr.test("rem")
            self.assertEqual(sorted(t.full for t in tools), ["rem__echo", "rem__fail"])
            self.assertEqual(mgr.status(mgr.store.get("rem"))["state"], "stopped")
            snap = mgr.snapshot()
            self.assertEqual(sorted(snap.tools), ["rem__echo", "rem__fail"])
            self.assertEqual(snap.warnings, [])
            self.assertTrue(mgr.is_up("rem"))
            out = mgr.call(snap.tools["rem__echo"], {"text": "via manager"})
            self.assertIn("via manager", out)
            self.assertEqual(mgr.status(mgr.store.get("rem"))["state"], "running")
            log = mgr.log_text("rem")
            self.assertIn("POST", log)
            self.assertNotIn(TOKEN, log)
            mgr.shutdown()
            # a failed start is recorded with its reason
            f.require_auth = "Bearer FAKE-OTHER-TOKEN-999"
            with self.assertRaises(McpError):
                mgr.test("rem")
            st = mgr.status(mgr.store.get("rem"))
            self.assertEqual(st["state"], "failed")
            self.assertIn("rejected the credentials", st["reason"])
            self.assertNotIn(TOKEN, st["reason"])
        finally:
            mgr.shutdown()


if __name__ == "__main__":
    unittest.main()
