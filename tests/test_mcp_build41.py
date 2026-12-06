"""Build 41 backend tests: remote (URL) servers in the store and the approval digest, header secrets, the catalog,
paste/Claude Desktop import, status and log, the runner install, and the Windows cmd.exe argument guard.

Everything is local: a temp config home, an in-memory secret store (the real OS secret store is never touched), a fake
remote server on 127.0.0.1, and fake secret values only."""

import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from trigami.guard import IS_WINDOWS
from trigami.mcp.store import (McpConfigError, McpStore, Server, header_account, env_account, make_plan,
                               validate_url)
from trigami.ui import mcp_api

from .fake_http_mcp import FakeMcp
from .ui_harness import GuiCase, wait_for
from ._pro import needs_pro

SECRET = "FAKE-SECRET-VALUE-123"
BEARER = "Bearer " + SECRET
NPM = "@x/server-thing@1.0.0"


class MemSecrets:
    """Stands in for the OS secret store."""

    def __init__(self):
        self.data: dict[str, str] = {}

    def get(self, account):
        return self.data.get(account)

    def set(self, account, value):
        self.data[account] = value

    def delete(self, account):
        self.data.pop(account, None)


def desktop_text(**servers) -> str:
    return json.dumps({"mcpServers": servers})


def thing(env=None, args=None):
    out = {"command": "npx", "args": args or ["-y", NPM]}
    if env is not None:
        out["env"] = env
    return out


# ---- store level ---------------------------------------------------------------------------------------

class UrlValidationTests(unittest.TestCase):
    def test_rejects_plain_http_to_a_remote_host(self):
        with self.assertRaises(McpConfigError):
            validate_url("http://example.com")

    def test_rejects_credentials_in_the_address(self):
        with self.assertRaises(McpConfigError):
            validate_url("https://user:pw@host/mcp")

    def test_rejects_a_fragment(self):
        with self.assertRaises(McpConfigError):
            validate_url("https://host/mcp#part")

    def test_rejects_secret_looking_query_parameters(self):
        for q in ("?api_key=x", "?token=x", "?a=1&token=x", "?X-Auth=1"):
            with self.subTest(q=q), self.assertRaises(McpConfigError):
                validate_url("https://host/mcp" + q)

    def test_rejects_spaces(self):
        with self.assertRaises(McpConfigError):
            validate_url("https://host/m cp")
        with self.assertRaises(McpConfigError):
            validate_url("https://ho st/mcp")

    def test_rejects_other_schemes_and_non_text(self):
        for bad in ("ftp://host/mcp", "file:///etc/passwd", "javascript:alert(1)", "wss://host/mcp", "host/mcp", "", None, 5):
            with self.subTest(bad=bad), self.assertRaises(McpConfigError):
                validate_url(bad)

    def test_accepts_https_and_loopback_http(self):
        self.assertEqual(validate_url("https://host/mcp"), "https://host/mcp")
        self.assertEqual(validate_url("http://localhost:8000/mcp"), "http://localhost:8000/mcp")
        self.assertEqual(validate_url("http://127.0.0.1"), "http://127.0.0.1/")
        self.assertEqual(validate_url("http://[::1]:9/mcp"), "http://[::1]:9/mcp")

    def test_a_harmless_query_is_kept(self):
        self.assertEqual(validate_url("https://host/mcp?region=eu"), "https://host/mcp?region=eu")


class StoreCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.home, self.ws, self.cwd = self.base / "home", self.base / "ws", self.base / "cwd"
        for d in (self.home, self.ws, self.cwd):
            d.mkdir()
        self.store = McpStore(self.home)

    def plan(self, s: Server):
        return make_plan(s, self.home, [self.ws])

    def remote(self, name="rem", url="https://example.com/mcp", headers=("Authorization",)) -> Server:
        return self.store.put(name, {"url": url, "header_names": list(headers)})

    def stdio(self, name="loc") -> Server:
        return self.store.put(name, {"command": sys.executable, "args": ["-c", "pass"], "cwd": str(self.cwd)})

    def ready(self, s: Server):
        """Approve, turn on and mark one tool always-allowed."""
        self.store.approve(s.name, self.plan(s).digest)
        self.store.set_enabled(s.name, True)
        self.store.set_allow(f"{s.name}__echo", "hash1")
        got = self.store.get(s.name)
        self.assertTrue(got.enabled and got.approved)
        self.assertEqual(self.store.allow_map(), {f"{s.name}__echo": "hash1"})


class RemoteServerValidationTests(StoreCase):
    def test_refused_header_names(self):
        for h in ("Host", "Content-Type", "Cookie", "Mcp-Session-Id", "host", "CONTENT-TYPE", "Set-Cookie",
                  "Transfer-Encoding", "Bad Name", "1abc", "A:B", "", "x" * 70):
            with self.subTest(header=h), self.assertRaises(McpConfigError):
                self.remote(headers=(h,))
        self.assertEqual(self.store.servers(), {})

    def test_the_same_header_twice_is_refused(self):
        with self.assertRaises(McpConfigError):
            self.remote(headers=("Authorization", "authorization"))

    def test_a_remote_server_may_not_also_have_a_program(self):
        for extra in ({"command": "npx"}, {"args": ["-y", "x"]}, {"cwd": str(self.cwd)}, {"env_names": ["A_B"]}):
            with self.subTest(extra=extra), self.assertRaises(McpConfigError):
                self.store.put("rem", {"url": "https://example.com/mcp", **extra})
        self.assertEqual(self.store.servers(), {})

    def test_headers_without_an_address_are_refused(self):
        with self.assertRaises(McpConfigError):
            self.store.put("loc", {"command": sys.executable, "header_names": ["Authorization"]})

    def test_a_remote_server_is_stored_with_its_address_and_names_only(self):
        s = self.remote(headers=("Authorization", "X-Team"))
        self.assertEqual((s.transport, s.url, s.header_names), ("http", "https://example.com/mcp", ("Authorization", "X-Team")))
        raw = json.loads(self.store.path.read_text(encoding="utf-8"))["servers"]["rem"]
        self.assertEqual(raw["url"], "https://example.com/mcp")
        self.assertEqual(raw["header_names"], ["Authorization", "X-Team"])


class RemoteDigestTests(StoreCase):
    def test_digest_is_stable(self):
        a, b = self.remote("one"), self.remote("two")
        self.assertEqual(self.plan(a).digest, self.plan(a).digest)
        self.assertEqual(self.plan(a).digest, self.plan(b).digest)  # the name is not part of what is approved

    def test_digest_changes_with_the_address_even_in_path_or_query_only(self):
        base = self.plan(self.remote("a", "https://example.com/mcp")).digest
        for url in ("https://example.com/mcp2", "https://example.com/mcp?x=1", "https://example.org/mcp",
                    "https://example.com:8443/mcp", "http://127.0.0.1/mcp"):
            with self.subTest(url=url):
                self.assertNotEqual(self.plan(self.remote("b", url)).digest, base)

    def test_digest_changes_with_the_header_names(self):
        one = self.plan(self.remote("a", headers=("Authorization",))).digest
        two = self.plan(self.remote("b", headers=("Authorization", "X-Team"))).digest
        none = self.plan(self.remote("c", headers=())).digest
        self.assertEqual(len({one, two, none}), 3)

    def test_digest_ignores_header_values(self):
        secrets = MemSecrets()
        s = self.remote()
        secrets.set(header_account("rem", "Authorization"), "Bearer FAKE-ONE-111")
        first = self.plan(s).digest
        secrets.set(header_account("rem", "Authorization"), "Bearer FAKE-TWO-222")
        self.assertEqual(self.plan(s).digest, first)

    def test_digest_differs_from_a_program_digest(self):
        self.assertNotEqual(self.plan(self.remote()).digest, self.plan(self.stdio()).digest)

    def test_the_plan_shows_the_address_and_header_names(self):
        d = self.plan(self.remote(headers=("Authorization",))).as_dict()
        self.assertEqual((d["transport"], d["url"], d["header_names"], d["program"], d["args"]),
                         ("http", "https://example.com/mcp", ["Authorization"], "", []))


class ApprovalClearingTests(StoreCase):
    def assert_cleared(self, name, other="keep"):
        got = self.store.get(name)
        self.assertEqual(got.approved, "")
        self.assertFalse(got.enabled)
        self.assertEqual({k for k in self.store.allow_map() if k.startswith(f"{name}__")}, set())
        self.assertIn(f"{other}__echo", self.store.allow_map())  # another server's marks are left alone

    def keep_other(self):
        self.store.set_allow("keep__echo", "h")

    def test_changing_the_url_clears_approval_enabled_and_allow_marks(self):
        s = self.remote()
        self.ready(s)
        self.keep_other()
        got = self.store.put("rem", {"url": "https://example.com/other"})
        self.assertEqual((got.approved, got.enabled), ("", False))
        self.assert_cleared("rem")

    def test_changing_only_the_query_clears_approval(self):
        s = self.remote()
        self.ready(s)
        self.keep_other()
        self.store.put("rem", {"url": "https://example.com/mcp?region=eu"})
        self.assert_cleared("rem")

    def test_changing_the_header_names_clears_approval_enabled_and_allow_marks(self):
        s = self.remote()
        self.ready(s)
        self.keep_other()
        got = self.store.put("rem", {"header_names": ["Authorization", "X-Team"]})
        self.assertEqual((got.approved, got.enabled), ("", False))
        self.assert_cleared("rem")

    def test_an_unchanged_put_keeps_the_approval(self):
        s = self.remote()
        self.ready(s)
        got = self.store.put("rem", {"url": "https://example.com/mcp", "header_names": ["Authorization"]})
        self.assertTrue(got.approved)
        self.assertTrue(got.enabled)
        self.assertEqual(self.store.allow_map(), {"rem__echo": "hash1"})

    def test_switching_from_a_program_to_an_address_clears_approval(self):
        s = self.stdio()
        self.ready(s)
        self.keep_other()
        got = self.store.put("loc", {"url": "https://example.com/mcp", "command": "", "args": [], "cwd": "", "env_names": []})
        self.assertEqual((got.transport, got.approved, got.enabled), ("http", "", False))
        self.assert_cleared("loc")

    def test_switching_to_an_address_without_clearing_the_program_is_refused(self):
        self.stdio()
        with self.assertRaises(McpConfigError):
            self.store.put("loc", {"url": "https://example.com/mcp"})
        self.assertEqual(self.store.get("loc").transport, "stdio")

    def test_switching_from_an_address_to_a_program_clears_approval(self):
        s = self.remote()
        self.ready(s)
        self.keep_other()
        got = self.store.put("rem", {"url": "", "header_names": [], "command": sys.executable, "args": ["-c", "pass"],
                                     "cwd": str(self.cwd)})
        self.assertEqual((got.transport, got.approved, got.enabled), ("stdio", "", False))
        self.assert_cleared("rem")


@unittest.skipUnless(IS_WINDOWS, "the command-script guard is for Windows")
class CmdGuardTests(StoreCase):
    def setUp(self):
        super().setUp()
        self.prog = self.base / "bin" / "x.cmd"
        self.prog.parent.mkdir()
        self.prog.write_text("@echo off\r\n", encoding="utf-8")

    def server(self, *args) -> Server:
        return Server("x", str(self.prog), tuple(args), str(self.cwd))

    def test_arguments_cmd_would_act_on_are_refused(self):
        for arg in ("a&b", "100%", "%PATH%", "x|y", "a>b", "a<b", "a^b", "a!b", 'say "hi"', "a\nb"):
            with self.subTest(arg=arg), self.assertRaises(McpConfigError):
                self.plan(self.server("-y", arg))

    def test_safe_arguments_pass(self):
        plan = self.plan(self.server("-y", "@x/server-thing@1.0.0", str(self.base / "some folder")))
        self.assertEqual(plan.argv[0].lower(), str(self.prog.resolve()).lower())

    def test_an_exe_is_not_held_to_the_cmd_rule(self):
        exe = self.base / "bin" / "y.exe"
        exe.write_bytes(b"MZ")
        plan = self.plan(Server("y", str(exe), ("a&b",), str(self.cwd)))
        self.assertTrue(plan.digest)


# ---- GUI / API level -----------------------------------------------------------------------------------

class Build41Case(GuiCase):
    def setUp(self):
        super().setUp()
        self.mgr = mcp_api.manager(self.inst.app)
        self.secrets = MemSecrets()
        self.mgr.secrets = self.secrets  # never the real OS secret store
        self.addCleanup(self.mgr.shutdown)
        self.share = self.dir / "share"  # outside the workspace
        self.share.mkdir()

    # -- helpers
    def audit_lines(self):
        p = self.home / "audit.jsonl"
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

    def audit_text(self):
        p = self.home / "audit.jsonl"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def mcp_json(self):
        return (self.home / "mcp" / "mcp.json").read_text(encoding="utf-8")

    def home_blob(self):
        parts = []
        for p in self.home.rglob("*"):
            if p.is_file():
                parts.append(p.read_text(encoding="utf-8", errors="replace"))
        return "\n".join(parts)

    def servers(self):
        return self.c.get("/api/mcp")[2]["servers"]

    def view(self, name):
        return next(s for s in self.servers() if s["name"] == name)

    def put_remote(self, name="rem", url="https://example.com/mcp", headers=("Authorization",)):
        status, _h, body = self.c.put(f"/api/mcp/servers/{name}", {"url": url, "header_names": list(headers)})
        self.assertEqual(status, 200, body)
        return body

    def put_stdio(self, name="loc", env=(), **extra):
        body = {"command": sys.executable, "args": ["-c", "pass"], "env_names": list(env), **extra}
        status, _h, out = self.c.put(f"/api/mcp/servers/{name}", body)
        self.assertEqual(status, 200, out)
        return out

    def approve(self, name):
        digest = self.view(name)["plan"]["digest"]
        status, _h, body = self.c.post(f"/api/mcp/servers/{name}/approve", {"digest": digest, "confirmed": True})
        self.assertEqual(status, 200, body)
        return body

    def make_remote_gui(self):
        self.inst.app.bind_host = "192.168.1.5"  # a request now counts as coming over the network

    def set_secret(self, name, key, value):
        return self.c.put(f"/api/mcp/servers/{name}/secret", {"name": key, "value": value})

    def assertNoSecret(self, *blobs, secret=SECRET):
        for b in blobs:
            self.assertNotIn(secret, b if isinstance(b, str) else json.dumps(b))


class RemoteServerApiTests(Build41Case):
    def test_put_with_a_url_works_and_get_shows_http_and_the_plan(self):
        body = self.put_remote(headers=("Authorization", "X-Team"))
        self.assertEqual((body["transport"], body["url"], body["enabled"], body["approved"]),
                         ("http", "https://example.com/mcp", False, False))
        got = self.view("rem")
        self.assertEqual(got["transport"], "http")
        self.assertEqual(got["plan"]["transport"], "http")
        self.assertEqual(got["plan"]["url"], "https://example.com/mcp")
        self.assertEqual(got["plan"]["header_names"], ["Authorization", "X-Team"])
        self.assertEqual(len(got["plan"]["digest"]), 64)
        self.assertEqual(got["headers"], {"Authorization": False, "X-Team": False})

    def test_bad_addresses_and_headers_are_refused_with_a_plain_error(self):
        for body in ({"url": "http://example.com/mcp"}, {"url": "https://u:p@example.com/mcp"},
                     {"url": "https://example.com/mcp?token=x"}, {"url": "https://example.com/mcp", "header_names": ["Host"]},
                     {"url": "https://example.com/mcp", "command": "npx"}):
            with self.subTest(body=body):
                status, _h, err = self.c.put("/api/mcp/servers/rem", body)
                self.assertEqual(status, 400)
                self.assertTrue(err["error"])
        self.assertEqual(self.servers(), [])

    def test_approve_needs_confirmed_and_the_shown_digest(self):
        self.put_remote()
        digest = self.view("rem")["plan"]["digest"]
        self.assertEqual(self.c.post("/api/mcp/servers/rem/approve", {"digest": digest})[0], 400)
        self.assertEqual(self.c.post("/api/mcp/servers/rem/approve", {"digest": digest, "confirmed": "yes"})[0], 400)
        self.assertEqual(self.c.post("/api/mcp/servers/rem/approve", {"digest": "0" * 64, "confirmed": True})[0], 409)
        self.assertFalse(self.view("rem")["approved"])
        self.assertTrue(self.approve("rem")["approved"])
        self.assertTrue(self.view("rem")["approved"])

    def test_a_stale_digest_after_a_url_change_is_refused_with_409(self):
        self.put_remote()
        stale = self.view("rem")["plan"]["digest"]
        self.put_remote(url="https://example.com/mcp-v2")
        status, _h, err = self.c.post("/api/mcp/servers/rem/approve", {"digest": stale, "confirmed": True})
        self.assertEqual(status, 409)
        self.assertIn("changed", err["error"])
        self.assertFalse(self.view("rem")["approved"])
        self.assertTrue(any(a["tool"] == "mcp_approve" and a["verdict"] == "deny" for a in self.audit_lines()))

    def test_enabling_needs_a_current_approval(self):
        self.put_remote()
        status, _h, err = self.c.post("/api/mcp/servers/rem/enable", {"enabled": True})
        self.assertEqual(status, 400)
        self.assertIn("Approve", err["error"])
        self.approve("rem")
        self.assertEqual(self.c.post("/api/mcp/servers/rem/enable", {"enabled": True})[0], 200)
        self.assertTrue(self.view("rem")["enabled"])
        self.put_remote(url="https://example.com/elsewhere")  # a new address: off and unapproved again
        got = self.view("rem")
        self.assertEqual((got["enabled"], got["approved"]), (False, False))
        self.assertEqual(self.c.post("/api/mcp/servers/rem/enable", {"enabled": True})[0], 400)

    def test_changing_header_names_through_the_api_drops_approval_enabled_and_always_allow(self):
        self.put_remote()
        self.approve("rem")
        self.c.post("/api/mcp/servers/rem/enable", {"enabled": True})
        self.mgr.store.set_allow("rem__echo", "h")
        self.put_remote(headers=("Authorization", "X-Team"))
        got = self.view("rem")
        self.assertEqual((got["enabled"], got["approved"]), (False, False))
        self.assertEqual(self.mgr.store.allow_map(), {})

    def test_an_unchanged_put_keeps_the_approval(self):
        self.put_remote()
        self.approve("rem")
        self.c.post("/api/mcp/servers/rem/enable", {"enabled": True})
        body = self.put_remote()
        self.assertEqual((body["approved"], body["enabled"]), (True, True))

    @needs_pro
    def test_a_remote_gui_cannot_create_or_approve(self):
        self.make_remote_gui()
        status, _h, _e = self.c.put("/api/mcp/servers/rem", {"url": "https://example.com/mcp"})
        self.assertEqual(status, 403)
        self.assertEqual(self.mgr.store.servers(), {})
        self.inst.app.bind_host = "127.0.0.1"
        self.put_remote()
        digest = self.view("rem")["plan"]["digest"]
        self.make_remote_gui()
        self.assertEqual(self.c.post("/api/mcp/servers/rem/approve", {"digest": digest, "confirmed": True})[0], 403)
        self.assertEqual(self.mgr.store.get("rem").approved, "")
        self.assertTrue(any(a["tool"] == "mcp_approve" and a["verdict"] == "deny" for a in self.audit_lines()))


class HeaderSecretTests(Build41Case):
    def test_a_header_secret_is_stored_under_the_header_account_and_never_shown(self):
        self.put_remote(headers=("Authorization",))
        status, _h, body = self.set_secret("rem", "Authorization", BEARER)
        self.assertEqual((status, body), (200, {"ok": True}))
        self.assertEqual(self.secrets.data, {"mcp:rem:hdr:authorization": BEARER})
        self.assertEqual(header_account("rem", "Authorization"), "mcp:rem:hdr:authorization")
        got = self.view("rem")
        self.assertEqual(got["headers"], {"Authorization": True})
        self.assertNoSecret(json.dumps(self.c.get("/api/mcp")[2]), self.audit_text(), self.mcp_json(), body, self.home_blob())
        self.assertTrue(any(a["tool"] == "mcp_secret" and a["args"].get("variable") == "Authorization" for a in self.audit_lines())
                        or any(a["tool"] == "mcp_secret" for a in self.audit_lines()))

    def test_an_empty_value_forgets_the_header_secret(self):
        self.put_remote()
        self.set_secret("rem", "Authorization", BEARER)
        self.assertEqual(self.set_secret("rem", "Authorization", "")[0], 200)
        self.assertEqual(self.secrets.data, {})
        self.assertFalse(self.view("rem")["headers"]["Authorization"])

    def test_a_name_that_is_neither_an_env_nor_header_name_is_refused(self):
        self.put_remote()
        status, _h, err = self.set_secret("rem", "Other-Header", SECRET)
        self.assertEqual(status, 400)
        self.assertEqual(self.secrets.data, {})
        self.assertNoSecret(err, self.audit_text(), self.home_blob())
        self.assertEqual(self.c.put("/api/mcp/servers/rem/secret", {"value": SECRET})[0], 400)
        self.assertEqual(self.c.put("/api/mcp/servers/rem/secret", {"name": "Authorization", "value": 5})[0], 400)
        self.assertEqual(self.set_secret("nope", "Authorization", SECRET)[0], 404)

    def test_an_env_name_on_a_program_server_still_uses_the_env_account(self):
        self.put_stdio(env=["FAKE_TOKEN"])
        self.assertEqual(self.set_secret("loc", "FAKE_TOKEN", SECRET)[0], 200)
        self.assertEqual(self.secrets.data, {env_account("loc", "FAKE_TOKEN"): SECRET})
        self.assertEqual(env_account("loc", "FAKE_TOKEN"), "mcp:loc:FAKE_TOKEN")
        self.assertTrue(self.view("loc")["env"]["FAKE_TOKEN"])
        self.assertNoSecret(json.dumps(self.servers()), self.audit_text(), self.mcp_json())

    def test_values_with_line_breaks_or_nul_are_refused_and_not_echoed(self):
        self.put_remote()
        for bad in (SECRET + "\r\nX-Evil: 1", SECRET + "\nmore", SECRET + "\x00", SECRET + "\rmore"):
            with self.subTest(bad=bad):
                status, _h, err = self.set_secret("rem", "Authorization", bad)
                self.assertEqual(status, 400)
                self.assertNoSecret(err)
        self.assertEqual(self.secrets.data, {})
        self.assertEqual(self.set_secret("rem", "Authorization", "x" * 5000)[0], 400)
        self.assertNoSecret(self.audit_text(), self.home_blob())

    def test_removing_a_server_removes_its_env_and_header_secrets(self):
        self.put_stdio("loc", env=["FAKE_TOKEN", "OTHER_TOKEN"])
        self.put_remote("rem", headers=("Authorization", "X-Team"))
        self.set_secret("loc", "FAKE_TOKEN", SECRET)
        self.set_secret("loc", "OTHER_TOKEN", SECRET + "2")
        self.set_secret("rem", "Authorization", BEARER)
        self.set_secret("rem", "X-Team", SECRET + "3")
        self.secrets.set("mcp:untouched:A_B", "keep")
        self.assertEqual(len(self.secrets.data), 5)
        self.assertEqual(self.c.delete("/api/mcp/servers/rem")[0], 200)
        self.assertEqual(sorted(self.secrets.data), ["mcp:loc:FAKE_TOKEN", "mcp:loc:OTHER_TOKEN", "mcp:untouched:A_B"])
        self.assertEqual(self.c.delete("/api/mcp/servers/loc")[0], 200)
        self.assertEqual(self.secrets.data, {"mcp:untouched:A_B": "keep"})
        self.assertEqual(self.servers(), [])

    def test_a_stored_header_value_reaches_the_remote_server_and_a_running_one_shows_running(self):
        fake = FakeMcp(require_auth=BEARER).start()
        self.addCleanup(fake.stop)
        self.put_remote("rem", url=fake.url)
        self.set_secret("rem", "Authorization", BEARER)
        self.approve("rem")
        self.assertEqual(self.c.post("/api/mcp/servers/rem/enable", {"enabled": True})[0], 200)
        snap = self.mgr.snapshot()
        self.assertEqual(snap.warnings, [])
        self.assertIn("rem__echo", snap.tools)
        got = self.view("rem")
        self.assertEqual(got["status"], {"state": "running", "reason": ""})
        self.assertTrue(got["running"])
        self.assertTrue(any(r["headers"].get("authorization") == BEARER for r in fake.requests))
        self.assertNoSecret(json.dumps(self.servers()), self.audit_text(), self.mcp_json(), self.home_blob())

    def test_a_missing_header_value_is_a_plain_failed_status(self):
        fake = FakeMcp().start()
        self.addCleanup(fake.stop)
        self.put_remote("rem", url=fake.url)
        self.approve("rem")
        self.c.post("/api/mcp/servers/rem/enable", {"enabled": True})
        self.assertTrue(self.mgr.snapshot().warnings)
        got = self.view("rem")
        self.assertEqual(got["status"]["state"], "failed")
        self.assertIn("Authorization", got["status"]["reason"])


class CatalogApiTests(Build41Case):
    def add(self, id_, answers=None, **extra):
        return self.c.post("/api/mcp/catalog/add", {"id": id_, "answers": answers or {}, **extra})

    def test_catalog_lists_entries_and_no_values(self):
        status, _h, body = self.c.get("/api/mcp/catalog")
        self.assertEqual(status, 200)
        ids = [e["id"] for e in body["servers"]]
        for want in ("filesystem", "github", "git"):
            self.assertIn(want, ids)
        self.assertEqual(body["version"], 1)
        self.assertEqual(set(body["runners"]), {"node", "uv"})
        self.assertEqual(set(body["can_install"]), {"node", "uv"})
        for e in body["servers"]:
            for i in e["inputs"]:
                self.assertNotIn("default", i)
                self.assertEqual(set(i), {"key", "kind", "label", "hint", "name", "prefix", "required"})

    def test_filesystem_with_a_folder_is_added_off_unapproved_and_pinned(self):
        status, _h, body = self.add("filesystem", {"folder": str(self.share)})
        self.assertEqual(status, 200, body)
        s = body["server"]
        self.assertEqual((s["name"], s["enabled"], s["approved"], s["transport"]), ("filesystem", False, False, "stdio"))
        self.assertEqual(s["command"], "npx")
        self.assertEqual(s["args"], ["-y", "@modelcontextprotocol/server-filesystem@2.1.0", os.path.normpath(str(self.share))])
        self.assertEqual(body["missing_secrets"], [])
        stored = self.mgr.store.get("filesystem")
        self.assertEqual((stored.enabled, stored.approved), (False, ""))
        self.assertEqual(stored.args[2], os.path.normpath(str(self.share)))
        self.assertTrue(any(a["tool"] == "mcp_server" and a["args"].get("from_catalog") == "filesystem" for a in self.audit_lines()))

    def test_a_whole_drive_or_root_is_refused_and_nothing_is_stored(self):
        for path in ("C:\\", "C:/", "/", "D:\\", "\\"):
            with self.subTest(path=path):
                status, _h, err = self.add("filesystem", {"folder": path})
                self.assertEqual(status, 400, err)
                self.assertTrue(err["error"])
                self.assertNotIn("Traceback", err["error"])
        self.assertEqual(self.servers(), [])
        self.assertFalse((self.home / "mcp" / "mcp.json").exists() and "filesystem" in self.mcp_json())

    def test_a_nonexistent_folder_is_refused_with_a_plain_error(self):
        status, _h, err = self.add("filesystem", {"folder": str(self.dir / "no-such-folder")})
        self.assertEqual(status, 400)
        self.assertIn("does not exist", err["error"])
        self.assertEqual(self.servers(), [])

    def test_a_missing_required_folder_is_refused(self):
        status, _h, err = self.add("filesystem", {})
        self.assertEqual(status, 400)
        self.assertEqual(self.servers(), [])

    def test_github_without_a_token_is_added_off_and_reports_the_missing_header(self):
        status, _h, body = self.add("github")
        self.assertEqual(status, 200, body)
        s = body["server"]
        self.assertEqual((s["transport"], s["enabled"], s["approved"], s["url"]),
                         ("http", False, False, "https://api.githubcopilot.com/mcp/"))
        self.assertEqual(body["missing_secrets"], ["Authorization"])
        self.assertEqual(self.secrets.data, {})
        self.assertEqual(s["headers"], {"Authorization": False})

    def test_github_with_a_token_stores_it_under_the_header_account_only(self):
        status, _h, body = self.add("github", {"token": SECRET})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["missing_secrets"], [])
        self.assertEqual(self.secrets.data, {"mcp:github:hdr:authorization": BEARER})
        self.assertEqual(body["server"]["headers"], {"Authorization": True})
        self.assertNoSecret(body, self.audit_text(), self.mcp_json(), self.home_blob(), json.dumps(self.servers()))

    def test_postgres_connection_string_goes_to_the_env_secret_not_to_args(self):
        from ._secret_env_entry import secret_env_entry
        from trigami.mcp import catalog as _cat
        real = _cat.load_catalog()
        with mock.patch.object(_cat, "load_catalog", return_value={**real, "servers": [*real["servers"], {**secret_env_entry(), "id": "postgres"}]}):
            conn = "postgresql://reader:FAKE-SECRET-VALUE-123@db.example.com:5432/app"
            status, _h, body = self.add("postgres", {"connection": conn})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.secrets.data, {"mcp:postgres:DATABASE_URI": conn})
        stored = self.mgr.store.get("postgres")
        self.assertEqual(stored.env_names, ("DATABASE_URI",))
        self.assertFalse(any(SECRET in a or "db.example.com" in a for a in stored.args))
        self.assertEqual(body["missing_secrets"], [])
        self.assertNoSecret(body, self.audit_text(), self.mcp_json(), self.home_blob())
        self.assertNotIn("db.example.com", self.mcp_json())

    def test_a_placeholder_secret_is_refused(self):
        status, _h, err = self.add("github", {"token": "your-api-key"})
        self.assertEqual(status, 400)
        self.assertEqual(self.servers(), [])

    def test_adding_the_same_id_twice_gives_409(self):
        self.assertEqual(self.add("github")[0], 200)
        status, _h, err = self.add("github")
        self.assertEqual(status, 409)
        self.assertIn("already exists", err["error"])
        self.assertEqual(len(self.servers()), 1)

    def test_an_id_that_is_not_in_the_list_gives_404(self):
        self.assertEqual(self.add("no-such-entry")[0], 404)
        self.assertEqual(self.c.post("/api/mcp/catalog/add", {})[0], 400)
        self.assertEqual(self.servers(), [])

    @needs_pro
    def test_a_remote_gui_cannot_add_from_the_catalog(self):
        self.make_remote_gui()
        status, _h, _e = self.add("github", {"token": SECRET})
        self.assertEqual(status, 403)
        self.assertEqual(self.secrets.data, {})
        self.assertEqual(self.mgr.store.servers(), {})
        self.assertTrue(any(a["tool"] == "mcp_server" and a["verdict"] == "deny" for a in self.audit_lines()))
        self.assertNoSecret(self.audit_text())


class ParseImportTests(Build41Case):
    def paste(self, text, *keys, **extra):
        return self.c.post("/api/mcp/import", {"source": "paste", "text": text,
                                               "picks": [{"key": k} if isinstance(k, str) else k for k in keys], **extra})

    def snippet(self):
        return desktop_text(files=thing(env={"THING_API_KEY": SECRET}))

    def test_parse_returns_names_and_flags_but_never_the_secret(self):
        status, _h, body = self.c.post("/api/mcp/parse", {"text": self.snippet()})
        self.assertEqual(status, 200)
        c = body["candidates"][0]
        self.assertEqual((c["key"], c["name"], c["transport"], c["command"]), ("files", "files", "stdio", "npx"))
        self.assertEqual(c["env"], {"THING_API_KEY": {"has_value": True}})
        self.assertNoSecret(json.dumps(body))
        self.assertEqual(self.servers(), [])
        self.assertEqual(self.secrets.data, {})

    def test_parse_of_a_remote_snippet_shows_header_names_without_values(self):
        text = desktop_text(hosted={"url": "https://example.com/mcp", "headers": {"Authorization": BEARER}})
        status, _h, body = self.c.post("/api/mcp/parse", {"text": text})
        self.assertEqual(status, 200)
        c = body["candidates"][0]
        self.assertEqual((c["transport"], c["url"], c["header_names"], c["headers"]),
                         ("http", "https://example.com/mcp", ["Authorization"], {"Authorization": {"has_value": True}}))
        self.assertNoSecret(json.dumps(body))

    def test_parse_marks_a_name_that_is_already_taken(self):
        self.put_stdio("files")
        body = self.c.post("/api/mcp/parse", {"text": self.snippet()})[2]
        self.assertTrue(any("already exists" in w for w in body["candidates"][0]["warnings"]))

    def test_parse_rejects_bad_input(self):
        self.assertEqual(self.c.post("/api/mcp/parse", {"text": 5})[0], 400)
        body = self.c.post("/api/mcp/parse", {"text": "not json at all"})[2]
        self.assertEqual(body["candidates"], [])
        self.assertTrue(body["errors"])

    def test_import_stores_the_secret_in_the_secret_store_and_only_names_in_mcp_json(self):
        status, _h, body = self.paste(self.snippet(), "files")
        self.assertEqual(status, 200, body)
        r = body["results"][0]
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["server"]["enabled"], r["server"]["approved"]), (False, False))
        self.assertEqual(r["missing_secrets"], [])
        self.assertEqual(self.secrets.data, {"mcp:files:THING_API_KEY": SECRET})
        raw = json.loads(self.mcp_json())["servers"]["files"]
        self.assertEqual(raw["env_names"], ["THING_API_KEY"])
        self.assertEqual((raw["enabled"], raw["approved"]), (False, ""))
        self.assertNoSecret(body, self.mcp_json(), self.audit_text(), self.home_blob(), json.dumps(self.servers()))
        self.assertTrue(any(a["tool"] == "mcp_server" and a["args"].get("imported") for a in self.audit_lines()))

    def test_import_of_header_values_goes_to_the_header_account(self):
        text = desktop_text(hosted={"url": "https://example.com/mcp", "headers": {"Authorization": BEARER}})
        status, _h, body = self.paste(text, "hosted")
        self.assertEqual(status, 200, body)
        self.assertTrue(body["results"][0]["ok"], body)
        self.assertEqual(self.secrets.data, {"mcp:hosted:hdr:authorization": BEARER})
        self.assertNoSecret(body, self.mcp_json(), self.audit_text(), self.home_blob())

    def test_an_arg_that_looks_like_a_secret_is_refused_and_not_stored_or_logged(self):
        token = "ghp_" + "a1B2" * 9
        text = desktop_text(files=thing(args=["-y", NPM, "--token=" + token]))
        status, _h, body = self.paste(text, "files")
        self.assertEqual(status, 200, body)
        self.assertFalse(body["results"][0]["ok"], body)
        self.assertIn("secret", body["results"][0]["error"])
        self.assertNoSecret(body, self.audit_text(), secret=token)
        self.assertFalse((self.home / "mcp" / "mcp.json").exists())
        self.assertEqual(self.servers(), [])

    def test_an_existing_name_is_refused_and_the_old_server_is_unchanged(self):
        self.put_stdio("files")
        before = self.mcp_json()
        status, _h, body = self.paste(self.snippet(), "files")
        self.assertEqual(status, 200)
        r = body["results"][0]
        self.assertFalse(r["ok"])
        self.assertIn("already exists", r["error"])
        self.assertEqual(self.mgr.store.get("files").command, sys.executable)
        self.assertEqual(self.mgr.store.get("files").env_names, ())
        self.assertEqual(self.mcp_json(), before)
        self.assertEqual(self.secrets.data, {})
        self.assertNoSecret(body)

    def test_a_pick_with_problems_is_refused_with_the_reason(self):
        text = desktop_text(bad=thing(env={"NODE_OPTIONS": "--require ./x.js"}))
        status, _h, body = self.paste(text, "bad")
        self.assertEqual(status, 200)
        r = body["results"][0]
        self.assertFalse(r["ok"])
        self.assertIn("NODE_OPTIONS", r["error"])
        self.assertEqual(self.servers(), [])
        self.assertEqual(self.secrets.data, {})

    def test_a_key_that_is_not_in_the_text_is_refused(self):
        status, _h, body = self.paste(self.snippet(), "ghost")
        self.assertEqual(status, 200)
        r = body["results"][0]
        self.assertFalse(r["ok"])
        self.assertIn("no longer in the text", r["error"])
        self.assertEqual(self.servers(), [])

    def test_edited_args_and_name_are_honored(self):
        edited = ["-y", NPM, "--flag"]
        status, _h, body = self.paste(self.snippet(), {"key": "files", "args": edited, "name": "renamed"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["results"][0]["ok"], body)
        s = self.mgr.store.get("renamed")
        self.assertEqual(list(s.args), edited)
        self.assertIsNone(self.mgr.store.get("files"))
        self.assertEqual(self.secrets.data, {"mcp:renamed:THING_API_KEY": SECRET})

    def test_edited_args_cannot_smuggle_in_a_problem(self):
        status, _h, body = self.paste(self.snippet(), {"key": "files", "args": "not a list"})
        self.assertFalse(body["results"][0]["ok"])
        self.assertEqual(self.servers(), [])

    def test_more_than_twenty_picks_are_refused(self):
        status, _h, err = self.paste(self.snippet(), *["files"] * 21)
        self.assertEqual(status, 400)
        self.assertEqual(self.paste(self.snippet())[0], 400)  # no picks at all
        self.assertEqual(self.servers(), [])
        self.assertEqual(self.secrets.data, {})

    def test_import_needs_a_known_source(self):
        self.assertEqual(self.c.post("/api/mcp/import", {"source": "elsewhere", "text": self.snippet(), "picks": [{"key": "files"}]})[0], 400)
        self.assertEqual(self.c.post("/api/mcp/import", {"source": "paste", "picks": [{"key": "files"}]})[0], 400)

    def test_import_is_refused_over_a_remote_gui(self):
        self.make_remote_gui()
        status, _h, _e = self.paste(self.snippet(), "files")
        self.assertEqual(status, 403)
        self.assertEqual(self.mgr.store.servers(), {})
        self.assertEqual(self.secrets.data, {})
        self.assertNoSecret(self.audit_text())

    def test_two_differently_named_servers_can_be_imported_in_one_request(self):
        text = desktop_text(alpha=thing(env={"ALPHA_TOKEN": SECRET + "-a"}), beta=thing(env={"BETA_TOKEN": SECRET + "-b"}))
        status, _h, body = self.paste(text, "alpha", "beta")
        self.assertEqual(status, 200, body)
        self.assertEqual([(r["name"], r["ok"]) for r in body["results"]], [("alpha", True), ("beta", True)])
        self.assertEqual(sorted(self.mgr.store.servers()), ["alpha", "beta"])
        self.assertEqual(self.secrets.data, {"mcp:alpha:ALPHA_TOKEN": SECRET + "-a", "mcp:beta:BETA_TOKEN": SECRET + "-b"})

    def test_two_picks_of_the_same_server_in_one_request_do_not_merge(self):
        status, _h, body = self.paste(self.snippet(), "files", "files")
        self.assertEqual([r["ok"] for r in body["results"]], [True, False])
        self.assertIn("already exists", body["results"][1]["error"])

    def test_picks_that_are_not_objects_or_strings_do_not_crash(self):
        status, _h, body = self.c.post("/api/mcp/import", {"source": "paste", "text": self.snippet(), "picks": [7, None, ["x"]]})
        self.assertEqual(status, 200)
        self.assertEqual([r["ok"] for r in body["results"]], [False] * 3)


class ClaudeDesktopTests(Build41Case):
    def write_config(self, **servers) -> Path:
        p = self.dir / "claude_desktop_config.json"
        p.write_text(json.dumps({"theme": "dark", "mcpServers": servers}), encoding="utf-8")
        return p

    def patched(self, path):
        return mock.patch("trigami.mcp.paste.claude_desktop_paths", return_value=[path])

    def test_no_file_means_found_false(self):
        with self.patched(self.dir / "does-not-exist.json"):
            status, _h, body = self.c.get("/api/mcp/claude-desktop")
        self.assertEqual(status, 200)
        self.assertFalse(body["found"])
        self.assertEqual((body["path"], body["candidates"]), ("", []))

    def test_the_file_is_listed_without_secret_values(self):
        p = self.write_config(alpha=thing(env={"ALPHA_TOKEN": SECRET}), beta=thing())
        with self.patched(p):
            status, _h, body = self.c.get("/api/mcp/claude-desktop")
        self.assertEqual(status, 200)
        self.assertTrue(body["found"])
        self.assertEqual(body["path"], str(p))
        self.assertEqual([c["key"] for c in body["candidates"]], ["alpha", "beta"])
        self.assertTrue(body["candidates"][0]["env"]["ALPHA_TOKEN"]["has_value"])
        self.assertNoSecret(json.dumps(body))

    def test_listing_is_refused_over_a_remote_gui(self):
        p = self.write_config(alpha=thing())
        self.make_remote_gui()
        with self.patched(p):
            self.assertEqual(self.c.get("/api/mcp/claude-desktop")[0], 403)

    def test_importing_adds_only_the_server_the_user_picked(self):
        p = self.write_config(alpha=thing(env={"ALPHA_TOKEN": SECRET}), beta=thing(env={"BETA_TOKEN": SECRET + "-b"}))
        with self.patched(p):
            status, _h, body = self.c.post("/api/mcp/import", {"source": "claude-desktop", "picks": [{"key": "beta"}]})
        self.assertEqual(status, 200, body)
        self.assertEqual([(r["name"], r["ok"]) for r in body["results"]], [("beta", True)])
        self.assertEqual(list(self.mgr.store.servers()), ["beta"])
        self.assertEqual(self.secrets.data, {"mcp:beta:BETA_TOKEN": SECRET + "-b"})
        self.assertNoSecret(body, self.audit_text(), self.mcp_json(), self.home_blob())

    def test_importing_when_the_file_is_missing_gives_404(self):
        with self.patched(self.dir / "missing.json"):
            status, _h, err = self.c.post("/api/mcp/import", {"source": "claude-desktop", "picks": [{"key": "alpha"}]})
        self.assertEqual(status, 404)
        self.assertEqual(self.servers(), [])


class StatusAndLogTests(Build41Case):
    def script(self, name, text) -> str:
        d = self.dir / "scripts"  # outside the workspace
        d.mkdir(exist_ok=True)
        p = d / name
        p.write_text(text, encoding="utf-8")
        return str(p)

    def enable(self, name):
        self.approve(name)
        status, _h, body = self.c.post(f"/api/mcp/servers/{name}/enable", {"enabled": True})
        self.assertEqual(status, 200, body)

    def log_path(self, name) -> Path:
        return self.home / "mcp" / "logs" / f"{name}.log"

    def test_a_program_that_exits_at_once_fails_with_its_last_stderr_line_and_no_secret(self):
        prog = self.script("boom.py", "import os, sys\n"
                           "sys.stderr.write('boom: ' + os.environ.get('FAKE_TOKEN', '') + ' something\\n')\n"
                           "sys.stderr.flush()\nsys.exit(3)\n")
        out = self.c.put("/api/mcp/servers/boomer", {"command": sys.executable, "args": [prog], "env_names": ["FAKE_TOKEN"]})
        self.assertEqual(out[0], 200, out)
        self.assertEqual(self.set_secret("boomer", "FAKE_TOKEN", SECRET)[0], 200)
        self.enable("boomer")
        status, _h, err = self.c.post("/api/mcp/servers/boomer/test")
        self.assertEqual(status, 400)
        self.assertNoSecret(err)
        got = self.view("boomer")
        self.assertEqual(got["status"]["state"], "failed")
        self.assertIn("boom", got["status"]["reason"])
        self.assertIn("exit code 3", got["status"]["reason"])
        self.assertNoSecret(json.dumps(got), json.dumps(err))
        wait_for(lambda: self.log_path("boomer").exists() and "boom" in self.log_path("boomer").read_text(encoding="utf-8"))
        status, _h, logged = self.c.get("/api/mcp/servers/boomer/log")
        self.assertEqual(status, 200)
        self.assertIn("boom", logged["log"])
        self.assertNoSecret(logged, self.home_blob())
        self.assertEqual(logged["status"]["state"], "failed")

    def test_a_program_that_does_not_exist_shows_failed_with_a_reason(self):
        missing = str(self.dir / "nowhere" / "prog.exe")
        self.mgr.store.put("gone", {"command": missing})
        self.mgr.store.approve("gone", "a" * 64)
        self.mgr.store.set_enabled("gone", True)
        snap = self.mgr.snapshot()
        self.assertTrue(snap.warnings)
        got = self.view("gone")
        self.assertEqual(got["status"]["state"], "failed")
        self.assertIn("could not find the program", got["status"]["reason"])
        self.assertIsNone(got["fix"])  # not a known runner: nothing to offer to install

    def test_a_running_server_shows_running(self):
        fake = FakeMcp().start()
        self.addCleanup(fake.stop)
        self.put_remote("rem", url=fake.url, headers=())
        self.enable("rem")
        self.assertEqual(self.view("rem")["status"]["state"], "stopped")
        self.mgr.snapshot()
        got = self.view("rem")
        self.assertEqual(got["status"], {"state": "running", "reason": ""})
        self.assertEqual(self.c.post("/api/mcp/servers/rem/enable", {"enabled": False})[0], 200)
        self.assertEqual(self.view("rem")["status"]["state"], "off")

    def test_the_log_hides_stored_secrets_and_common_token_shapes(self):
        self.put_remote("rem", headers=("Authorization",))
        self.put_stdio("loc", env=["FAKE_TOKEN"])
        self.set_secret("rem", "Authorization", "Bearer FAKE-HDR-VALUE-777")
        self.set_secret("loc", "FAKE_TOKEN", "FAKE-ENV-VALUE-888")
        ghp = "ghp_" + "a1B2" * 9
        for name, own in (("rem", "FAKE-HDR-VALUE-777"), ("loc", "FAKE-ENV-VALUE-888")):  # each server hides its own values
            self.log_path(name).parent.mkdir(parents=True, exist_ok=True)
            self.log_path(name).write_text(
                "starting\nsent Bearer FAKE-HDR-VALUE-777 and FAKE-ENV-VALUE-888\n"
                f"token {ghp}\nAuthorization: Bearer abcdefgh12345678\nlast line\n", encoding="utf-8")
            logged = self.c.get(f"/api/mcp/servers/{name}/log")[2]["log"]
            for hidden in (own, ghp, "abcdefgh12345678"):
                self.assertNotIn(hidden, logged)
            self.assertIn("[hidden]", logged)
            self.assertIn("starting", logged)
            self.assertIn("last line", logged)

    def test_the_log_hides_the_token_part_of_a_stored_authorization_header_on_its_own(self):
        self.put_remote("rem", headers=("Authorization",))
        self.set_secret("rem", "Authorization", "Bearer FAKE-HDR-VALUE-777")
        self.log_path("rem").parent.mkdir(parents=True, exist_ok=True)
        self.log_path("rem").write_text("server echoed FAKE-HDR-VALUE-777 back\n", encoding="utf-8")
        self.assertNotIn("FAKE-HDR-VALUE-777", self.c.get("/api/mcp/servers/rem/log")[2]["log"])

    def test_the_log_of_an_unknown_server_is_404_and_a_server_without_a_log_is_empty(self):
        self.assertEqual(self.c.get("/api/mcp/servers/nope/log")[0], 404)
        self.put_remote("rem")
        status, _h, body = self.c.get("/api/mcp/servers/rem/log")
        self.assertEqual((status, body["log"]), (200, ""))

    def test_the_log_is_only_the_tail(self):
        self.put_remote("rem")
        self.log_path("rem").parent.mkdir(parents=True, exist_ok=True)
        self.log_path("rem").write_text("\n".join(f"line {i}" for i in range(500)), encoding="utf-8")
        logged = self.c.get("/api/mcp/servers/rem/log")[2]["log"]
        self.assertIn("line 499", logged)
        self.assertNotIn("line 0\n", logged + "\n")
        self.assertLessEqual(len(logged.splitlines()), 80)

    def test_the_fix_hint_for_npx_names_node(self):
        with mock.patch("shutil.which", return_value=None):
            body = self.put_stdio_cmd("npx", ["-y", NPM])
            self.assertEqual(body["fix"]["tool"], "node")
            self.assertIsInstance(body["fix"]["can_install"], bool)
            self.assertTrue(body["fix"]["url"].startswith("https://"))
            self.assertIn("not installed", body["fix"]["text"])
            self.assertEqual(self.view("tool")["fix"]["tool"], "node")

    def test_the_fix_hint_for_uvx_names_uv(self):
        with mock.patch("shutil.which", return_value=None):
            body = self.put_stdio_cmd("uvx", ["mcp-server-fetch@2026.10.28"])
            self.assertEqual(body["fix"]["tool"], "uv")
            self.assertIsInstance(body["fix"]["can_install"], bool)

    def test_no_fix_hint_for_a_program_that_is_not_a_runner_or_when_it_is_found(self):
        with mock.patch("shutil.which", return_value=None):
            self.assertIsNone(self.put_stdio_cmd("some-tool", [])["fix"])
        found = str(Path(sys.executable))
        with mock.patch("shutil.which", return_value=found):
            self.assertIsNone(self.put_stdio_cmd("npx", ["-y", NPM])["fix"])

    def put_stdio_cmd(self, command, args, name="tool"):
        status, _h, body = self.c.put(f"/api/mcp/servers/{name}", {"command": command, "args": args})
        self.assertEqual(status, 200, body)
        return body

    def test_runner_status_has_the_node_and_uv_keys(self):
        with mock.patch("shutil.which", return_value=None):
            self.assertEqual(mcp_api.runner_status(self.mgr), {"node": False, "uv": False})
        only_npx = lambda cmd, mode=0, path=None: "C:\\x\\npx.cmd" if cmd == "npx" else None  # noqa: E731
        with mock.patch("shutil.which", side_effect=only_npx):
            self.assertEqual(mcp_api.runner_status(self.mgr), {"node": True, "uv": False})
            body = self.c.get("/api/mcp/catalog")[2]
            self.assertEqual(body["runners"], {"node": True, "uv": False})


class InstallRunnerTests(Build41Case):
    def post(self, body):
        return self.c.post("/api/mcp/install-runner", body)

    def test_without_confirmed_it_is_refused(self):
        with mock.patch("trigami.userinstall.install") as inst:
            self.assertEqual(self.post({"tool": "node"})[0], 400)
            self.assertEqual(self.post({"tool": "node", "confirmed": "yes"})[0], 400)
            inst.assert_not_called()
        self.assertEqual(self.c.get("/api/mcp/install-runner")[2]["state"], "idle")

    def test_a_bad_tool_is_refused(self):
        with mock.patch("trigami.userinstall.install") as inst:
            for body in ({"tool": "rm"}, {"tool": "npx", "confirmed": True}, {"confirmed": True}, {"tool": 5, "confirmed": True}):
                with self.subTest(body=body):
                    self.assertEqual(self.post(body)[0], 400)
            inst.assert_not_called()

    def test_over_a_remote_gui_it_is_refused(self):
        self.make_remote_gui()
        with mock.patch("trigami.userinstall.install") as inst:
            self.assertEqual(self.post({"tool": "node", "confirmed": True})[0], 403)
            inst.assert_not_called()

    @unittest.skipUnless(sys.platform.startswith("win"), "automatic install is for Windows")
    def test_confirmed_starts_the_install_and_reports_done(self):
        from trigami import userinstall
        calls = []
        gate = threading.Event()

        def fake_install(package_id, say):
            calls.append(package_id)
            say("fake line")
            gate.wait(10)
            return userinstall.Result(True)

        with mock.patch("trigami.userinstall.install", side_effect=fake_install):
            status, _h, body = self.post({"tool": "node", "confirmed": True})
            self.assertEqual(status, 200, body)
            self.assertEqual((body["state"], body["tool"]), ("running", "node"))
            wait_for(lambda: calls)
            self.assertEqual(self.post({"tool": "uv", "confirmed": True})[0], 409)  # one install at a time
            gate.set()
            done = wait_for(lambda: (lambda s: s if s["state"] != "running" else None)(self.c.get("/api/mcp/install-runner")[2]))
        self.assertEqual(done["state"], "done")
        self.assertEqual(calls, [userinstall.NODE_ID])
        self.assertIn("fake line", done["lines"])
        self.assertIn("Installed", done["message"])
        self.assertTrue(any(a["tool"] == "mcp_install" and a["confirmed"] for a in self.audit_lines()))

    @unittest.skipUnless(sys.platform.startswith("win"), "automatic install is for Windows")
    def test_a_failed_install_says_so_plainly(self):
        from trigami import userinstall
        with mock.patch("trigami.userinstall.install", return_value=userinstall.Result(False, "no network in this test")):
            self.assertEqual(self.post({"tool": "uv", "confirmed": True})[0], 200)
            done = wait_for(lambda: (lambda s: s if s["state"] != "running" else None)(self.c.get("/api/mcp/install-runner")[2]))
        self.assertEqual(done["state"], "failed")
        self.assertIn("no network in this test", done["message"])


if __name__ == "__main__":
    unittest.main()
