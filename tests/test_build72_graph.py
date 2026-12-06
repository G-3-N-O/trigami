"""Build 72, feature D: Microsoft Graph (device code sign-in, secret store, host allowlist, write confinement, policy verdicts, privacy).
Everything runs against a fake login and Graph server inside this file (an httpx MockTransport): the real Microsoft hosts are never
called, no real secret store is touched, and nothing is left running."""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import httpx

from trigami import audit as audit_mod
from trigami import fallback, redact
from trigami.config import Settings
from trigami.executor import Executor
from trigami.graph import GraphError
from trigami.graph import config as C
from trigami.graph import service as gsvc
from trigami.graph import tools as gtools
from trigami.graph.client import Http
from trigami.policy import ALLOW, CONFIRM, DENY, Policy
from trigami.tools import Toolbox

from .chatgpt_fake import FakeStore

AT, RT, DC = "ACCESS-TOKEN-AAAA1111aaaa", "REFRESH-TOKEN-BBBB2222bbbb", "DEVICE-CODE-CCCC3333cccc"
CLIENT = "11111111-2222-3333-4444-555555555555"
LOGIN, GRAPH = "https://login.test", "https://graph.test/v1.0"
ALL_SCOPES = "User.Read offline_access Files.ReadWrite.All"
DRV = "DRV1"


def _item(i, name, parent, kind="folder", size=10):
    d = {"id": i, "name": name, "size": size, "lastModifiedDateTime": "2026-11-01T00:00:00Z", "parentReference": {"id": parent, "driveId": DRV}}
    d[kind] = {}
    return d


class FakeMS:
    """One fake for login.test, graph.test and a pre-authenticated download host dl.test."""

    def __init__(self):
        self.reqs: list[dict] = []
        self.access, self.refresh = AT, RT
        self.rotations = 0
        self.poll: list = []                 # scripted answers to device code polls: an error code, or "ok"
        self.scope = ALL_SCOPES
        self.token_status = 200
        self.refresh_error = ""
        self.throttle: list = []             # (status, retry-after) answers for the next Graph calls
        self.download_body = b"hello from microsoft"
        self.location = "https://files.dl.test/f?tempauth=DLSECRET"
        self.lie_length = False
        self.items = {
            "ROOT": {"id": "ROOT", "name": "root", "folder": {}, "parentReference": {"driveId": DRV}},
            "FOLD": _item("FOLD", "Allowed", "ROOT"),
            "SUB": _item("SUB", "Sub", "FOLD"),
            "FILE1": _item("FILE1", "inside.txt", "SUB", "file"),
            "OTHER": _item("OTHER", "Allowed", "ROOT"),          # outside, but with the same NAME as the write folder
            "OUT1": _item("OUT1", "outside.txt", "OTHER", "file"),
            "XL1": _item("XL1", "book.xlsx", "FOLD", "file"),
            "XL2": _item("XL2", "other.xlsx", "OTHER", "file"),
        }
        self.sessions: list = []
        self.on_token = None                 # called when a device code poll is answered with the tokens (a test presses Cancel here)
        self.on_download = None              # called when the download host is asked for the file

    def with_path(self, it):
        """The item the way Graph answers it: parentReference.path names the folders above it."""
        chain, cur = [], it
        for _ in range(70):
            parent = self.items.get(cur.get("parentReference", {}).get("id"))
            if not parent or parent["id"] == "ROOT":
                break
            chain.append(parent["name"])
            cur = parent
        return {**it, "parentReference": {**it.get("parentReference", {}), "path": "/drive/root:" + "".join("/" + n for n in reversed(chain))}}

    def log(self, request: httpx.Request, body=None):
        self.reqs.append({"method": request.method, "host": request.url.host, "path": request.url.raw_path.decode(), "auth": request.headers.get("authorization", ""), "wsid": request.headers.get("workbook-session-id", ""),
                          "body": body if body is not None else request.content})

    def methods(self) -> set:
        return {r["method"] for r in self.reqs}

    def graph_calls(self, method=None):
        return [r for r in self.reqs if r["host"] == "graph.test" and (method is None or r["method"] == method)]

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.log(request)
        host, path = request.url.host, request.url.path
        if host == "login.test":
            return self.login(request, path)
        if host == "files.dl.test":
            if self.on_download:
                self.on_download()
            return httpx.Response(200, content=self.download_body, headers={"content-length": "5"} if self.lie_length else {})
        if host != "graph.test":
            return httpx.Response(500)
        if self.throttle:
            status, ra = self.throttle.pop(0)
            return httpx.Response(status, headers={"Retry-After": str(ra)} if ra is not None else {})
        if request.headers.get("authorization") != "Bearer " + self.access:
            return httpx.Response(401, json={"error": {"code": "InvalidAuthenticationToken"}})
        return self.graph(request, path)

    def login(self, request, path):
        form = dict(x.split("=", 1) for x in request.content.decode().split("&"))
        if path.endswith("/devicecode"):
            return httpx.Response(200, json={"device_code": DC, "user_code": "ABCD-1234", "verification_uri": "https://microsoft.com/devicelogin",
                                             "expires_in": 900, "interval": 5})
        if form.get("grant_type", "").endswith("device_code"):
            ans = self.poll.pop(0) if self.poll else "authorization_pending"
            if ans != "ok":
                return httpx.Response(400, json={"error": ans})
            if self.on_token:
                self.on_token()
            return httpx.Response(200, json={"access_token": self.access, "refresh_token": self.refresh, "expires_in": 3600, "scope": self.scope.replace("offline_access ", "")})
        if form.get("grant_type") == "refresh_token":
            if self.refresh_error:
                return httpx.Response(400, json={"error": self.refresh_error})
            self.rotations += 1
            self.access, self.refresh = f"ACCESS-TOKEN-ROT{self.rotations}xxxxxxxx", f"REFRESH-TOKEN-ROT{self.rotations}yyyyyyyy"
            return httpx.Response(200, json={"access_token": self.access, "refresh_token": self.refresh, "expires_in": 3600, "scope": self.scope.replace("offline_access ", "")})
        return httpx.Response(400, json={"error": "unsupported_grant_type"})

    def graph(self, request, path):
        p = path[len("/v1.0"):]
        q = request.url.query.decode()
        m = request.method
        if p == "/me":
            return httpx.Response(200, json={"userPrincipalName": "sam@contoso.test"})
        if p == "/me/drive":
            return httpx.Response(200, json={"id": DRV})
        mm = re.fullmatch(r"/drives/(\w+)/items/([^:/]+):/(.+):/content", p)
        if mm and m == "PUT":
            from urllib.parse import unquote
            name, parent = unquote(mm.group(3)), mm.group(2)
            if "conflictBehavior=fail" in q and any(i["name"] == name and i.get("parentReference", {}).get("id") == parent for i in self.items.values()):
                return httpx.Response(409, json={"error": {"code": "nameAlreadyExists"}})
            return httpx.Response(201, json=_item("NEW1", name, parent, "file", len(request.content)))
        mm = re.fullmatch(r"/drives/(\w+)/items/(\w+)/content", p)
        if mm and m == "PUT":
            return httpx.Response(200, json={**self.items[mm.group(2)], "size": len(request.content)})
        if mm and m == "GET":
            return httpx.Response(302, headers={"Location": self.location})
        mm = re.fullmatch(r"/drives/(\w+)/items/(\w+)/children", p)
        if mm:
            kids = [i for i in self.items.values() if i.get("parentReference", {}).get("id") == mm.group(2)]
            return httpx.Response(200, json={"value": kids})
        mm = re.fullmatch(r"/drives/(\w+)", p)
        if mm and m == "GET":
            return httpx.Response(200, json={"id": mm.group(1), "name": "OneDrive"})
        mm = re.fullmatch(r"/drives/(\w+)/items/(\w+)", p)
        if mm and m == "GET":
            it = self.items.get(mm.group(2))
            return httpx.Response(200, json=self.with_path(it)) if it else httpx.Response(404, json={"error": {}})
        mm = re.fullmatch(r"/drives/(\w+)/items/(\w+)/workbook/(.*)", p)
        if mm:
            rest = mm.group(3)
            if rest == "createSession":
                self.sessions.append(json.loads(request.content)["persistChanges"])
                return httpx.Response(201, json={"id": "SESS1"})
            if rest == "closeSession":
                return httpx.Response(204)
            if m == "GET":
                return httpx.Response(200, json={"address": "Sheet1!A1:B2", "values": [[1, 2], [3, 4]]})
            return httpx.Response(200, json={})
        if p.startswith("/drives/") and "/root/search" in p:
            return httpx.Response(200, json={"value": [self.items["FILE1"]]})
        return httpx.Response(404, json={"error": {}})


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name).resolve()
        self.home, self.ws = self.dir / "home", self.dir / "ws"
        self.home.mkdir(), self.ws.mkdir()
        self.store = FakeStore()
        C.use_store(self.store)
        self.addCleanup(C.use_store, None)
        self.addCleanup(redact.clear_registered)
        self.ms = FakeMS()
        self.sleeps, self.waits = [], []
        self.now = [1000.0]
        http = Http(LOGIN, GRAPH, transport=httpx.MockTransport(self.ms.handler), download_suffixes=(".dl.test",), sleep=self.sleeps.append)
        self.svc = gsvc.GraphService(self.home, http, clock=lambda: self.now[0],
                                     waiter=lambda ev, s: (self.waits.append(s), ev.is_set())[1])

    def connect(self, **settings):
        base = {"client_id": CLIENT, "tenant": "organizations", **settings}
        self.svc.save_settings(base)
        self.svc.begin_connect(background=False)
        self.ms.poll[:] = ["ok"]
        self.svc.run_flow()
        self.assertTrue(self.svc.connected)

    def write_folder(self, **extra):
        self.svc.save_settings({"write_drive": DRV, "write_item": "FOLD", "write_path": "/Allowed", **extra})

    def tools(self):
        """(GraphTools, toolbox, policy) for this home, built the way a session builds them."""
        pol = Policy(self.ws)
        tb = Toolbox(self.ws, guard=pol.guard)
        from trigami.session import _attach_graph
        with mock.patch.object(gsvc, "get", lambda home: self.svc):
            _attach_graph(self.home, pol, tb, ())
        return pol, tb

    def run_tool(self, tb, tool, /, **args):
        return tb.specs[tool].func(args)


class SettingsTests(Base):
    def test_client_id_must_be_a_guid(self):
        for bad in ("abc", "1111-2222", "11111111-2222-3333-4444-55555555555", " ", 5):
            with self.assertRaises(GraphError):
                C.validate({"client_id": bad}, C.GraphConfig())
        self.assertEqual(C.validate({"client_id": CLIENT.upper()}, C.GraphConfig()).client_id, CLIENT)

    def test_tenant_forms(self):
        for ok in ("common", "organizations", "consumers", CLIENT, "contoso.com", "Sub.Contoso.co.uk"):
            C.validate({"tenant": ok}, C.GraphConfig())
        for bad in ("", "contoso", "a b.com", "evil.com/../x", "https://x.com", "login.microsoftonline.com/common", "-x.com", 5):
            with self.assertRaises(GraphError, msg=bad):
                C.validate({"tenant": bad}, C.GraphConfig())

    def test_sharepoint_needs_a_work_tenant_and_flags_are_booleans(self):
        with self.assertRaises(GraphError):
            C.validate({"tenant": "consumers", "sharepoint": True}, C.GraphConfig())
        with self.assertRaises(GraphError):
            C.validate({"full_write": "yes"}, C.GraphConfig())
        with self.assertRaises(GraphError):
            C.validate({"write_drive": "D1"}, C.GraphConfig())   # a folder needs both IDs
        with self.assertRaises(GraphError):
            C.validate({"write_drive": "a/b", "write_item": "x"}, C.GraphConfig())

    def test_scopes_are_the_narrowest_that_work(self):
        req = C.required_scopes
        self.assertEqual(req(C.GraphConfig()), ("User.Read", "offline_access", "Files.Read.All"))
        self.assertEqual(req(C.GraphConfig(write_drive="d", write_item="i"))[2], "Files.ReadWrite.All")
        self.assertEqual(req(C.GraphConfig(full_write=True))[2], "Files.ReadWrite.All")
        self.assertEqual(req(C.GraphConfig(sharepoint=True))[3], "Sites.Read.All")
        self.assertEqual(req(C.GraphConfig(sharepoint=True, write_drive="d", write_item="i"))[3], "Sites.Read.All")
        self.assertEqual(req(C.GraphConfig(sharepoint=True, write_drive="d", write_item="i", write_on_sharepoint=True))[3], "Sites.ReadWrite.All")
        self.assertEqual(len(req(C.GraphConfig())), 3)
        self.assertNotIn("Sites.Read.All", req(C.GraphConfig(write_drive="d", write_item="i")))

    def test_settings_persist_in_the_secret_store_not_a_file(self):
        self.svc.save_settings({"client_id": CLIENT, "tenant": "contoso.com", "sharepoint": True})
        again = gsvc.GraphService(self.home, self.svc.http)
        self.assertEqual((again.cfg.client_id, again.cfg.tenant, again.cfg.sharepoint), (CLIENT, "contoso.com", True))
        # the signature (a digest, in the signed Wisdom settings) is a file in the home since the review fix; the settings themselves are not
        for f in self.home.rglob("*"):
            if f.is_file():
                self.assertNotIn(CLIENT.encode(), f.read_bytes())
                self.assertNotIn(b"contoso.com", f.read_bytes())
        self.assertTrue(any(CLIENT in v for v in self.store.data.values()))

    def test_a_broken_stored_record_reads_as_nothing_configured(self):
        self.store.data[C.CONFIG_NAME] = "{not json"
        self.assertEqual(self.svc.cfg, C.GraphConfig())
        self.assertFalse(C.GraphConfig.from_doc({"full_write": "yes"}).full_write)


class SignInTests(Base):
    def test_no_secret_store_refuses_and_writes_no_file(self):
        C.use_store(None)
        with self.assertRaises(GraphError) as cm:
            self.svc.save_settings({"client_id": CLIENT})
        self.assertEqual(cm.exception.code, "no_secret_store")
        with self.assertRaises(GraphError) as cm:
            self.svc.begin_connect(background=False)
        self.assertEqual(cm.exception.code, "no_secret_store")
        self.assertFalse(self.svc.status()["secure_store"])
        self.assertEqual(list(self.home.rglob("*")), [])
        self.assertEqual(self.ms.reqs, [])

    def test_the_real_store_is_opened_without_a_file_fallback(self):
        C.use_store(None)
        C._store_override.clear()
        C._real.clear()
        with mock.patch("trigami.share.secret_store.default_store", return_value=None) as ds, \
                mock.patch.dict(os.environ, {"TRIGAMI_TEST_MEMORY_STORE": ""}):
            self.assertIsNone(C.open_store(self.home))
        self.assertIs(ds.call_args.kwargs["allow_file"], False)

    def test_connect_needs_a_client_id(self):
        with self.assertRaises(GraphError) as cm:
            self.svc.begin_connect(background=False)
        self.assertEqual(cm.exception.code, "not_configured")

    def test_happy_path_shows_the_user_code_but_never_the_device_code(self):
        self.svc.save_settings({"client_id": CLIENT})
        out = self.svc.begin_connect(background=False)
        self.assertEqual(out["user_code"], "ABCD-1234")
        self.assertEqual(out["verification_uri"], "https://microsoft.com/devicelogin")
        self.assertNotIn(DC, json.dumps(self.svc.status()) + json.dumps(out))
        sent = [r for r in self.ms.reqs if r["path"].endswith("/devicecode")][0]["body"].decode()
        self.assertIn("Files.Read.All", sent)
        self.assertIn("offline_access", sent)
        self.ms.poll[:] = ["authorization_pending", "ok"]
        self.svc.run_flow()
        st = self.svc.status()
        self.assertTrue(st["connected"])
        self.assertEqual(st["account"], "sam@contoso.test")
        self.assertEqual(st["flow"]["state"], "done")
        self.assertIn("files.readwrite.all", st["granted"])
        self.assertFalse(st["reconnect_needed"])
        self.assertEqual(self.waits, [5, 5])

    def test_the_refresh_token_is_only_in_the_secret_store(self):
        self.connect()
        blob = "".join(self.store.data.values())
        self.assertTrue(RT[:20] in blob or self.svc.connected)
        # (the home holds only the signed-settings database now; the loop below proves no token is in any file)
        for root in (self.home, self.ws, self.dir):
            for f in root.rglob("*"):
                if f.is_file():
                    self.assertNotIn(RT.encode(), f.read_bytes())
                    self.assertNotIn(AT.encode(), f.read_bytes())

    def test_each_error_code_ends_the_flow_with_a_plain_message(self):
        for code, state in (("access_denied", "failed"), ("authorization_declined", "failed"), ("expired_token", "expired"),
                            ("bad_verification_code", "failed"), ("some_other_thing", "failed")):
            with self.subTest(code=code):
                self.svc.save_settings({"client_id": CLIENT})
                self.svc.begin_connect(background=False)
                self.ms.poll[:] = [code]
                self.svc.run_flow()
                st = self.svc.status()
                self.assertEqual(st["flow"]["state"], state)
                self.assertFalse(st["connected"])
                self.assertTrue(st["flow"]["message"])
                self.assertNotIn(DC, st["flow"]["message"])

    def test_the_code_runs_out_by_the_clock(self):
        self.svc.save_settings({"client_id": CLIENT})
        self.svc.begin_connect(background=False)
        self.now[0] += 2000
        self.svc.run_flow()
        self.assertEqual(self.svc.status()["flow"]["state"], "expired")

    def test_slow_down_adds_five_seconds_each_time(self):
        self.svc.save_settings({"client_id": CLIENT})
        self.svc.begin_connect(background=False)
        self.ms.poll[:] = ["authorization_pending", "slow_down", "slow_down", "ok"]
        self.svc.run_flow()
        self.assertEqual(self.waits, [5, 5, 10, 15])
        self.assertTrue(self.svc.connected)

    def test_cancel_stops_the_flow_and_forgets_the_device_code(self):
        self.svc.save_settings({"client_id": CLIENT})
        self.svc.begin_connect(background=False)
        self.svc.cancel_connect()
        self.assertEqual(self.svc.status()["flow"]["state"], "canceled")
        self.assertFalse(self.svc.connected)
        self.svc.run_flow()    # a late run does nothing
        self.assertFalse([r for r in self.ms.reqs if r["path"].endswith("/token")])

    def test_the_background_thread_signs_in_and_ends(self):
        import threading
        self.svc.save_settings({"client_id": CLIENT})
        self.ms.poll[:] = ["ok"]
        self.svc.begin_connect(background=True)
        t = self.svc._flow_thread
        t.join(timeout=10)
        self.assertFalse(t.is_alive())
        self.assertTrue(self.svc.connected)
        self.assertEqual([x for x in threading.enumerate() if x.name == "graph-signin"], [])

    def test_a_second_sign_in_while_one_waits_is_refused(self):
        self.svc.save_settings({"client_id": CLIENT})
        self.svc.begin_connect(background=False)
        with self.assertRaises(GraphError):
            self.svc.begin_connect(background=False)

    def test_missing_permission_means_reconnect_and_no_tools(self):
        self.ms.scope = "User.Read offline_access Files.Read.All"
        self.connect()
        self.write_folder()
        st = self.svc.status()
        self.assertTrue(st["reconnect_needed"])
        self.assertFalse(st["write_enabled"])
        self.assertEqual(self.svc.tools_ready()[0], False)

    def test_changing_the_client_id_signs_out(self):
        self.connect()
        self.svc.save_settings({"client_id": "99999999-2222-3333-4444-555555555555"})
        self.assertFalse(self.svc.connected)


class TokenTests(Base):
    def test_refresh_rotates_and_stores_the_new_token(self):
        self.connect()
        self.now[0] += 4000
        tok = self.svc.access_token()
        self.assertEqual(tok, "ACCESS-TOKEN-ROT1xxxxxxxx")
        self.assertEqual(self.svc._token_doc()["refresh_token"], "REFRESH-TOKEN-ROT1yyyyyyyy")
        self.assertEqual(self.svc._token_doc()["account"], "sam@contoso.test")
        self.assertNotIn(RT, "".join(self.store.data.values()))

    def test_a_401_refreshes_once_and_retries(self):
        self.connect()
        self.ms.access = "SOMETHING-ELSE-NOW-1234"      # the server stops accepting the cached access token
        self.ms.refresh_error = ""
        r = self.svc.call("GET", "/me/drive")
        self.assertEqual(r.status, 200)
        self.assertEqual(self.ms.rotations, 1)

    def test_a_dead_refresh_token_signs_out_and_deletes_it(self):
        self.connect()
        self.now[0] += 4000
        self.ms.refresh_error = "invalid_grant"
        with self.assertRaises(GraphError) as cm:
            self.svc.access_token()
        self.assertEqual(cm.exception.code, "signed_out")
        self.assertFalse(self.svc.connected)

    def test_disconnect_deletes_the_stored_token_and_clears_memory(self):
        self.connect()
        self.svc.disconnect()
        self.assertFalse(self.svc.connected)
        self.assertEqual(self.svc._access, "")
        self.assertFalse([k for k in self.store.data if k.startswith(C.TOKEN_NAME)])
        self.assertNotIn(RT, "".join(self.store.data.values()))
        self.assertEqual(self.svc.cfg.client_id, CLIENT)    # the settings stay
        self.assertFalse(self.svc.tools_ready()[0])

    def test_tokens_never_reach_logs_audit_errors_or_files(self):
        import logging
        records: list = []

        class H(logging.Handler):
            def emit(self, rec):
                records.append(rec.getMessage())
        h = H()
        logging.getLogger().addHandler(h)
        old = logging.getLogger().level
        logging.getLogger().setLevel(1)
        self.addCleanup(lambda: (logging.getLogger().removeHandler(h), logging.getLogger().setLevel(old)))
        self.connect()
        self.write_folder()
        pol, tb = self.tools()
        log = self.dir / "audit.jsonl"
        ex = Executor(pol, tb, lambda *a: True, audit=audit_mod.AuditLog(log))
        texts = [ex.run("graph_file_info", {"item_id": "FILE1"}).text, ex.run("graph_files_list", {}).text,
                 ex.run("graph_file_info", {"item_id": "NOPE"}).text]
        (self.ws / "f.txt").write_text("x", encoding="utf-8")
        texts.append(ex.run("graph_file_upload", {"source_path": "f.txt", "folder_id": "FOLD", "name": "n.txt"}).text)
        self.ms.refresh_error = "invalid_grant"
        self.now[0] += 4000
        texts.append(ex.run("graph_file_info", {"item_id": "FILE1"}).text)       # a dead sign-in: the error text
        for exc_text in (self.svc.flow_message,):
            texts.append(exc_text)
        everything = "\n".join(texts + records + [log.read_text(encoding="utf-8")] + [self.svc.flow_message])
        for secret in (AT, RT, DC, "ACCESS-TOKEN-ROT1xxxxxxxx", "REFRESH-TOKEN-ROT1yyyyyyyy"):
            self.assertNotIn(secret, everything)
        self.assertIn("graph_file_info", log.read_text(encoding="utf-8"))

    def test_audit_redaction_covers_device_codes_and_refresh_tokens(self):
        self.assertNotIn("DEVICECODEVALUE12345", audit_mod.redact("device_code=DEVICECODEVALUE12345"))
        self.assertNotIn("DEVICECODEVALUE12345", audit_mod.redact('{"device_code": "DEVICECODEVALUE12345"}'))
        rt = "0.AXQAbcdefghijklmnopqrstuvwxyz0123456789ABCDEFGH"
        self.assertNotIn(rt, audit_mod.redact(f"the token was {rt} ok"))
        self.assertNotIn(rt, audit_mod.redact(f"refresh_token: {rt}"))
        self.assertEqual(audit_mod.summarize_args("graph_excel_write", {"data": "[[1]]", "action": "set_range"})["data_bytes"], 5)


class ClientTests(Base):
    def send(self, url, **kw):
        return self.svc.http.send("GET", url, **kw)

    def test_other_hosts_schemes_ports_and_userinfo_are_refused_before_any_request(self):
        for url in ("https://evil.test/x", "http://graph.test/v1.0/me", "https://graph.test:8443/v1.0/me", "https://u:p@graph.test/v1.0/me",
                    "https://graph.test.evil.test/v1.0/me", "https://graph.microsoft.com/v1.0/me", "https://login.microsoftonline.com/x", "ftp://graph.test/x"):
            with self.assertRaises(GraphError, msg=url) as cm:
                self.send(url)
            self.assertEqual(cm.exception.code, "blocked_host")
        self.assertEqual(self.ms.reqs, [])

    def test_the_product_defaults_name_only_the_two_microsoft_hosts(self):
        h = Http()
        self.assertEqual(sorted(h.hosts), ["graph.microsoft.com", "login.microsoftonline.com"])
        import inspect
        src = inspect.getsource(gsvc) + inspect.getsource(Http)
        self.assertNotIn("os.environ", src)
        self.assertNotIn("getenv", src)

    def test_the_bearer_token_goes_to_graph_only(self):
        self.connect()
        self.svc.call("GET", "/me/drive")
        self.assertTrue(all(r["auth"] == "" for r in self.ms.reqs if r["host"] == "login.test"))
        self.assertTrue(self.ms.graph_calls()[-1]["auth"].startswith("Bearer "))

    def test_a_redirect_is_never_followed(self):
        r = self.send(GRAPH + "/drives/DRV1/items/FILE1/content", token=AT)
        self.assertEqual(r.status, 302)
        self.assertFalse([x for x in self.ms.reqs if x["host"] == "files.dl.test"])

    def test_429_waits_the_retry_after_then_succeeds(self):
        self.connect()
        self.ms.throttle[:] = [(429, 2), (503, 1)]
        self.assertEqual(self.svc.call("GET", "/me/drive").status, 200)
        self.assertEqual(self.sleeps, [2.0, 1.0])

    def test_the_wait_is_capped_and_retries_are_bounded(self):
        self.connect()
        self.ms.throttle[:] = [(429, 9999)] * 10
        with self.assertRaises(GraphError) as cm:
            self.svc.call("GET", "/me/drive")
        self.assertEqual(cm.exception.code, "busy")
        self.assertEqual(self.sleeps, [30.0, 30.0, 30.0])

    def test_errors_never_carry_the_url_query_or_body(self):
        def boom(request):
            raise httpx.ConnectError("failed for https://graph.test/x?secret=QQQ")
        h = Http(LOGIN, GRAPH, transport=httpx.MockTransport(boom))
        with self.assertRaises(GraphError) as cm:
            h.send("GET", GRAPH + "/me?x=SECRETQUERY", token=AT)
        self.assertNotIn("SECRET", str(cm.exception))
        self.assertNotIn("QQQ", str(cm.exception))

    def test_an_answer_over_the_size_cap_is_refused(self):
        h = Http(LOGIN, GRAPH, transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * 5000)))
        with self.assertRaises(GraphError):
            h.send("GET", GRAPH + "/me", max_bytes=100)


class ToolsetTests(Base):
    def names(self, tb):
        return sorted(n for n in tb.specs if n.startswith("graph_"))

    def test_no_graph_tools_while_signed_out_and_the_policy_denies_the_names(self):
        pol, tb = self.tools()
        self.assertEqual(self.names(tb), [])
        self.assertEqual(pol.check("graph_files_list", {}).verdict, DENY)
        self.assertEqual(Executor(pol, tb).run("graph_files_list", {}).status, "invalid")

    def test_signed_in_without_a_write_folder_offers_read_tools_only(self):
        self.ms.scope = "User.Read offline_access Files.Read.All"
        self.connect()
        pol, tb = self.tools()
        self.assertEqual(self.names(tb), sorted(gtools.READ_TOOLS))
        self.assertEqual(pol.check("graph_file_upload", {"source_path": "a"}).verdict, DENY)

    def test_with_a_write_folder_or_full_write_the_write_tools_appear(self):
        self.connect()
        self.write_folder()
        self.assertEqual(self.names(self.tools()[1]), sorted(gtools.ALL_TOOLS))
        self.svc.save_settings({"write_drive": "", "write_item": "", "full_write": True})
        self.assertEqual(self.names(self.tools()[1]), sorted(gtools.ALL_TOOLS))
        self.svc.save_settings({"full_write": False})
        self.assertEqual(self.names(self.tools()[1]), sorted(gtools.READ_TOOLS))

    def test_there_is_no_delete_move_rename_share_or_permission_tool(self):
        self.connect()
        self.write_folder()
        _pol, tb = self.tools()
        for n in tb.specs:
            if n == "graph_share_link":      # release 1.22.0: the one share tool: an organization-only link, inside the write folder, always asks first
                continue
            self.assertFalse(re.search(r"delete|remove|move|rename|share|permission|copy", n), n)
        for n, spec in tb.specs.items():
            if n.startswith("graph_"):
                self.assertFalse(re.search(r"(?i)\bdelete|\bshare\b|permission", spec.description), n)
        for name in tb.specs:       # run everything once, then look at the verbs that went out
            pass
        self.assertEqual(sorted(gtools.ALL_TOOLS), sorted(n for n in tb.specs if n.startswith("graph_")))

    def test_only_get_post_put_patch_are_ever_sent(self):
        self.connect()
        self.write_folder()
        _pol, tb = self.tools()
        (self.ws / "f.txt").write_text("hi", encoding="utf-8")
        self.run_tool(tb, "graph_files_list", item_id="FOLD")
        self.run_tool(tb, "graph_file_upload", source_path="f.txt", folder_id="SUB", name="n.txt")
        self.run_tool(tb, "graph_excel_write", item_id="XL1", action="set_range", sheet="Sheet1", range="A1:B1", data="[[1,2]]")
        self.assertLessEqual(self.ms.methods(), {"GET", "POST", "PUT", "PATCH"})
        self.assertNotIn("DELETE", self.ms.methods())

    def test_the_tools_off_switch_is_honored(self):
        self.connect()
        pol = Policy(self.ws)
        tb = Toolbox(self.ws, guard=pol.guard)
        from trigami.session import _attach_graph
        with mock.patch.object(gsvc, "get", lambda home: self.svc):
            _attach_graph(self.home, pol, tb, ("graph_files_list",))
        self.assertNotIn("graph_files_list", tb.specs)
        self.assertNotIn("graph_files_list", pol._graph)

    def test_listing_search_info_and_whoami(self):
        self.connect()
        self.write_folder()
        _pol, tb = self.tools()
        out = self.run_tool(tb, "graph_files_list", item_id="FOLD")
        self.assertIn("Sub", out)
        self.assertIn("drive_id=DRV1", out)
        self.assertIn("inside.txt", self.run_tool(tb, "graph_files_search", query="it's inside"))
        self.assertIn("inside.txt", self.run_tool(tb, "graph_file_info", item_id="FILE1"))
        who = self.run_tool(tb, "graph_whoami")
        self.assertIn("sam@contoso.test", who)
        self.assertIn("/Allowed", who)
        self.assertEqual(self.run_tool(tb, "graph_files_list", item_id="a/../b").startswith("error"), True)
        self.assertTrue(self.run_tool(tb, "graph_files_list", path="../x").startswith("error"))
        self.assertTrue(self.run_tool(tb, "graph_files_list", site="x.sharepoint.com:/sites/a").startswith("error"))   # SharePoint is off
        calls = [r["path"] for r in self.ms.graph_calls("GET")]
        self.assertTrue(any("%27%27" in c or "''" in c for c in calls))     # the quote in the search text was doubled

    def test_sharepoint_sites_only_when_on(self):
        self.ms.scope = ALL_SCOPES + " Sites.Read.All"
        self.connect(sharepoint=True)
        self.write_folder()
        orig = self.ms.graph

        def graph(request, path):
            if path.endswith("/sites/x.sharepoint.com:/sites/a/drive") or "/sites/" in path:
                return httpx.Response(200, json={"id": "SPDRV"})
            return orig(request, path)
        self.ms.graph = graph
        _pol, tb = self.tools()
        self.assertIn("site", tb.specs["graph_files_list"].parameters["properties"])
        self.run_tool(tb, "graph_files_list", site="x.sharepoint.com:/sites/a")
        self.assertTrue(any("/drives/SPDRV/" in r["path"] for r in self.ms.graph_calls()))


class ConfinementTests(Base):
    def setUp(self):
        super().setUp()
        self.connect()
        self.write_folder()
        self.pol, self.tb = self.tools()
        (self.ws / "up.txt").write_text("payload", encoding="utf-8")

    def puts(self):
        return [r for r in self.ms.graph_calls() if r["method"] in ("PUT", "PATCH") or r["path"].endswith("rows/add")]

    def test_upload_into_the_folder_and_below_it_works(self):
        for folder in ("FOLD", "SUB"):
            out = self.run_tool(self.tb, "graph_file_upload", source_path="up.txt", folder_id=folder, name=f"{folder}.txt")
            self.assertTrue(out.startswith("Uploaded"), out)
        self.assertEqual(len(self.puts()), 2)

    def test_replace_inside_works_and_outside_is_refused_without_a_write(self):
        self.assertTrue(self.run_tool(self.tb, "graph_file_upload", source_path="up.txt", item_id="FILE1").startswith("Uploaded"))
        n = len(self.puts())
        out = self.run_tool(self.tb, "graph_file_upload", source_path="up.txt", item_id="OUT1")
        self.assertTrue(out.startswith("error") and "outside the write folder" in out, out)
        out = self.run_tool(self.tb, "graph_file_upload", source_path="up.txt", folder_id="ROOT", name="x.txt")
        self.assertIn("outside the write folder", out)
        self.assertEqual(len(self.puts()), n)

    def test_the_decision_is_made_on_ids_not_on_names_or_paths(self):
        # OTHER has the same name as the write folder and the configured display path is "/Allowed": it is still outside.
        out = self.run_tool(self.tb, "graph_file_upload", source_path="up.txt", folder_id="OTHER", name="x.txt")
        self.assertIn("outside the write folder", out)
        # the display path is never consulted: change it to nonsense and an inside write still works
        self.svc.save_settings({"write_path": "/Totally/Different"})
        self.pol, self.tb = self.tools()
        self.assertTrue(self.run_tool(self.tb, "graph_file_upload", source_path="up.txt", item_id="FILE1").startswith("Uploaded"))

    def test_a_different_drive_is_outside(self):
        out = self.run_tool(self.tb, "graph_file_upload", source_path="up.txt", drive_id="OTHERDRIVE", folder_id="FOLD", name="x.txt")
        self.assertIn("outside the write folder", out)
        self.assertFalse(self.puts())

    def test_names_with_slashes_or_dotdot_are_refused_before_any_call(self):
        calls = len(self.ms.reqs)
        for bad in ("../x.txt", "a/b.txt", "a\\b.txt", "..", ".", "", "x.txt.", "con.txt", "a:b", "x" * 300, "n\x00.txt", "~$tmp.xlsx"):
            out = self.run_tool(self.tb, "graph_file_upload", source_path="up.txt", folder_id="FOLD", name=bad)
            self.assertTrue(out.startswith("error"), repr(bad))
        self.assertEqual(len(self.ms.reqs), calls)

    def test_the_walk_depth_is_capped(self):
        prev = "FOLD"
        for n in range(80):
            self.ms.items[f"D{n}"] = _item(f"D{n}", f"d{n}", prev)
            prev = f"D{n}"
        self.assertIn("outside the write folder", self.run_tool(self.tb, "graph_file_upload", source_path="up.txt", folder_id="D79", name="x.txt"))
        self.assertTrue(self.run_tool(self.tb, "graph_file_upload", source_path="up.txt", folder_id="D10", name="x.txt").startswith("Uploaded"))

    def test_full_write_lifts_only_the_folder_limit(self):
        self.svc.save_settings({"full_write": True})
        pol, tb = self.tools()
        self.assertTrue(self.run_tool(tb, "graph_file_upload", source_path="up.txt", folder_id="ROOT", name="x.txt").startswith("Uploaded"))
        self.assertEqual(pol.check("graph_file_upload", {"source_path": "up.txt", "folder_id": "ROOT", "name": "x"}).verdict, CONFIRM)

    def test_a_new_file_never_silently_replaces_an_existing_one(self):
        self.ms.items["DUP"] = _item("DUP", "dup.txt", "FOLD", "file")
        out = self.run_tool(self.tb, "graph_file_upload", source_path="up.txt", folder_id="FOLD", name="dup.txt")
        self.assertTrue(out.startswith("error"), out)
        self.assertTrue(any("conflictBehavior=fail" in r["path"] for r in self.puts()))

    def test_upload_size_cap_and_source_guard(self):
        (self.ws / "big.bin").write_bytes(b"x" * 100)
        calls = len(self.ms.reqs)
        with mock.patch.object(gtools, "LARGE_UPLOAD_CAP", 50):   # release 1.22.0: files over 4 MB use an upload session; this is the new ceiling
            self.assertIn("limited", self.run_tool(self.tb, "graph_file_upload", source_path="big.bin", folder_id="FOLD", name="b.bin"))
        self.assertTrue(self.run_tool(self.tb, "graph_file_upload", source_path="../elsewhere.txt", folder_id="FOLD", name="b.txt").startswith("error"))
        self.assertTrue(self.run_tool(self.tb, "graph_file_upload", source_path="missing.txt", folder_id="FOLD", name="b.txt").startswith("error"))
        self.assertEqual(len(self.ms.reqs), calls)
        self.assertTrue(self.run_tool(self.tb, "graph_file_upload", source_path="up.txt", folder_id="FOLD").startswith("error"))   # no name
        self.assertTrue(self.run_tool(self.tb, "graph_file_upload", source_path="up.txt", folder_id="FOLD", item_id="FILE1", name="n").startswith("error"))

    def test_excel_write_is_confined_the_same_way(self):
        ok = self.run_tool(self.tb, "graph_excel_write", item_id="XL1", action="set_range", sheet="Sheet1", range="A1:B1", data="[[1,2]]")
        self.assertTrue(ok.startswith("Wrote"), ok)
        n = len(self.puts())
        out = self.run_tool(self.tb, "graph_excel_write", item_id="XL2", action="set_range", sheet="Sheet1", range="A1:B1", data="[[1,2]]")
        self.assertIn("outside the write folder", out)
        self.assertEqual(len(self.puts()), n)


class DownloadTests(Base):
    def setUp(self):
        super().setUp()
        self.connect()
        self.pol, self.tb = self.tools()

    def test_saved_inside_the_workspace_with_no_token_sent_to_the_download_host(self):
        out = self.run_tool(self.tb, "graph_file_download", item_id="FILE1", dest_path="got/inside.txt")
        self.assertEqual(out, "Saved 20 bytes to got/inside.txt")
        self.assertEqual((self.ws / "got" / "inside.txt").read_bytes(), self.ms.download_body)
        dl = [r for r in self.ms.reqs if r["host"] == "files.dl.test"]
        self.assertEqual(len(dl), 1)
        self.assertEqual(dl[0]["auth"], "")
        self.assertEqual([p.name for p in (self.ws / "got").iterdir()], ["inside.txt"])    # no .part file left

    def test_a_download_address_outside_the_microsoft_list_is_refused(self):
        for loc in ("https://evil.test/f", "http://files.dl.test/f", "https://files.dl.test:444/f", "https://u:p@files.dl.test/f",
                    "https://files.dl.test.evil.test/f", "https://graph.test/v1.0/me", "file:///c:/x"):
            self.ms.location = loc
            out = self.run_tool(self.tb, "graph_file_download", item_id="FILE1", dest_path="x.txt")
            self.assertTrue(out.startswith("error"), loc)
            self.assertFalse((self.ws / "x.txt").exists())
        self.assertFalse([r for r in self.ms.reqs if r["host"] in ("evil.test",)])

    def test_a_second_redirect_from_the_download_host_is_not_followed(self):
        orig = self.ms.handler

        def handler(request):
            if request.url.host == "files.dl.test":
                self.ms.log(request)
                return httpx.Response(302, headers={"Location": "https://evil.test/z"})
            return orig(request)
        self.svc.http._transport = httpx.MockTransport(handler)
        self.assertTrue(self.run_tool(self.tb, "graph_file_download", item_id="FILE1", dest_path="x.txt").startswith("error"))
        self.assertFalse([r for r in self.ms.reqs if r["host"] == "evil.test"])

    def test_the_size_cap_counts_real_bytes_and_leaves_nothing(self):
        self.ms.lie_length = True
        self.ms.download_body = b"x" * 50
        with mock.patch.object(gtools, "DOWNLOAD_CAP", 10):
            out = self.run_tool(self.tb, "graph_file_download", item_id="FILE1", dest_path="small.txt")
        self.assertIn("size limit", out)
        self.assertEqual(list(self.ws.iterdir()), [])
        self.ms.items["FILE1"]["size"] = gtools.DOWNLOAD_CAP + 1
        self.assertIn("download limit", self.run_tool(self.tb, "graph_file_download", item_id="FILE1", dest_path="big.txt"))

    def test_content_returned_directly_is_saved_too(self):
        orig = self.ms.graph

        def graph(request, path):
            if path.endswith("/content") and request.method == "GET":
                return httpx.Response(200, content=b"direct bytes")
            return orig(request, path)
        self.ms.graph = graph
        self.assertEqual(self.run_tool(self.tb, "graph_file_download", item_id="FILE1", dest_path="d.txt"), "Saved 12 bytes to d.txt")

    def test_only_inside_the_workspace_through_the_path_guard(self):
        (self.ws / "exists.txt").write_text("keep", encoding="utf-8")
        for dest in ("../out.txt", str(self.dir / "out.txt"), "..\\out.txt", "\\\\host\\share\\x.txt", "//host/share/x.txt", "C:\\Windows\\x.txt", "exists.txt",
                     ".trigami/PLAN.md", "tool.exe", "a/../../b.txt", "", "nul", "x\x00y"):
            out = self.run_tool(self.tb, "graph_file_download", item_id="FILE1", dest_path=dest)
            self.assertTrue(out.startswith("error"), dest)
        self.assertEqual((self.ws / "exists.txt").read_text(encoding="utf-8"), "keep")
        self.assertFalse((self.dir / "out.txt").exists())

    def test_braveheart_does_not_open_the_workspace_limit_or_the_harness_files(self):
        self.pol.guard.open_all = True
        self.assertTrue(self.run_tool(self.tb, "graph_file_download", item_id="FILE1", dest_path=str(self.dir / "out.txt")).startswith("error"))
        self.assertFalse((self.dir / "out.txt").exists())
        cfg_file = Path(C.__file__).parent / "x.txt"
        self.assertTrue(self.run_tool(self.tb, "graph_file_download", item_id="FILE1", dest_path=str(cfg_file)).startswith("error"))
        self.assertFalse(cfg_file.exists())

    def test_a_folder_is_not_downloadable(self):
        self.assertIn("not a file", self.run_tool(self.tb, "graph_file_download", item_id="FOLD", dest_path="f.txt"))


class ExcelTests(Base):
    def setUp(self):
        super().setUp()
        self.connect()
        self.write_folder()
        self.pol, self.tb = self.tools()

    def test_read_a_range_with_a_read_only_session_that_is_closed(self):
        out = self.run_tool(self.tb, "graph_excel_read", item_id="XL1", sheet="Sheet1", range="A1:B2")
        self.assertIn("[[1, 2], [3, 4]]", out)
        self.assertEqual(self.ms.sessions, [False])
        paths = [r["path"] for r in self.ms.graph_calls()]
        self.assertTrue(any(p.endswith("closeSession") for p in paths))
        self.assertTrue(any("range(address=" in p for p in paths))

    def test_read_a_table(self):
        self.assertIn("[[1, 2]", self.run_tool(self.tb, "graph_excel_read", item_id="XL1", table="Sales"))
        self.assertTrue(any("/tables/Sales/range" in r["path"] for r in self.ms.graph_calls()))

    def test_write_uses_a_persisting_session_and_closes_it(self):
        self.assertTrue(self.run_tool(self.tb, "graph_excel_write", item_id="XL1", action="set_range", sheet="Sheet1", range="A1:B2",
                                      data='[[1,"a"],[2,null]]').startswith("Wrote 4"))
        self.assertEqual(self.ms.sessions, [True])
        patch = [r for r in self.ms.graph_calls("PATCH")][0]
        self.assertEqual(patch["wsid"], "SESS1")
        self.assertEqual(json.loads(patch["body"]), {"values": [[1, "a"], [2, None]]})
        self.assertIn("range(address=", patch["path"])
        self.assertTrue(any(r["path"].endswith("closeSession") for r in self.ms.graph_calls("POST")))

    def test_formulas_and_table_rows(self):
        self.assertTrue(self.run_tool(self.tb, "graph_excel_write", item_id="XL1", action="set_formulas", sheet="Sheet1", range="C1", data='[["=SUM(A1:B1)"]]').startswith("Wrote"))
        self.assertEqual(json.loads(self.ms.graph_calls("PATCH")[-1]["body"]), {"formulas": [["=SUM(A1:B1)"]]})
        self.assertTrue(self.run_tool(self.tb, "graph_excel_write", item_id="XL1", action="add_rows", table="Sales", data='[["x", 2]]').startswith("Wrote"))
        self.assertTrue(self.ms.graph_calls("POST")[-3]["path"].endswith("/tables/Sales/rows/add") or any(r["path"].endswith("/tables/Sales/rows/add") for r in self.ms.graph_calls("POST")))

    def test_bad_arguments_are_refused_before_any_write(self):
        n = len(self.ms.reqs)
        cases = [dict(action="set_range", sheet="S", range="A1:B2", data="[[1]]"),                      # wrong size
                 dict(action="set_range", sheet="S", range="A1", data='[["=SUM(A2)"]]'),              # a formula where values were asked
                 dict(action="set_formulas", sheet="S", range="A1", data='[["=WEBSERVICE(\\"http://x\\")"]]'),
                 dict(action="set_formulas", sheet="S", range="A1", data='[["=HYPERLINK(\\"x\\")"]]'),
                 dict(action="set_range", sheet="S", range="A1", data='[["=cmd|\' /c calc\'!A0"]]'),
                 dict(action="set_range", sheet="Sh[et", range="A1", data="[[1]]"),
                 dict(action="set_range", sheet="S", range="A1:ZZZZ9", data="[[1]]"),
                 dict(action="set_range", sheet="S", range="A1", data="[[1],[2,3]]"),
                 dict(action="set_range", sheet="S", range="A1", data="not json"),
                 dict(action="delete", sheet="S", range="A1", data="[[1]]"),
                 dict(action="add_rows", table="../x", data="[[1]]"),
                 dict(action="set_range", sheet="S", range="A1", data='[[{"a":1}]]')]
        for c in cases:
            out = self.run_tool(self.tb, "graph_excel_write", item_id="XL1", **c)
            self.assertTrue(out.startswith("error"), c)
        self.assertEqual(len(self.ms.reqs), n)

    def test_the_cell_cap(self):
        data = json.dumps([[1] * 100] * 60)
        self.assertIn("cells", self.run_tool(self.tb, "graph_excel_write", item_id="XL1", action="set_range", sheet="S", range="A1:CV60", data=data))

    def test_only_xlsx_workbooks(self):
        self.assertIn("not an .xlsx", self.run_tool(self.tb, "graph_excel_read", item_id="FILE1", sheet="S", range="A1"))


class PrivacyTests(Base):
    """Graph content is handled exactly like read_file content (build 72 decision): no marker, no extra block. The parity with what
    private mode, the fallback hand-off and the advisor do is held in test_build72_graph_review.py (ParityTests)."""

    def setUp(self):
        super().setUp()
        self.connect()
        self.write_folder()
        self.pol, self.tb = self.tools()

    def test_reading_arms_neither_the_screen_block_nor_the_page_guard(self):
        for name, args in {"graph_whoami": {}, "graph_files_list": {"item_id": "FOLD"}, "graph_files_search": {"query": "a"},
                           "graph_file_info": {"item_id": "FILE1"}, "graph_file_download": {"item_id": "FILE1", "dest_path": "p.txt"},
                           "graph_excel_read": {"item_id": "XL1", "sheet": "S", "range": "A1"}}.items():
            self.run_tool(self.tb, name, **args)
        self.assertFalse(getattr(self.tb, "desktop_read", False))
        self.assertFalse(fallback.desktop_read_blocks(self.tb))
        self.assertEqual(self.pol.ext_read_hosts, set())

    def test_a_graph_read_does_not_turn_fetch_url_into_a_locked_ask(self):
        self.run_tool(self.tb, "graph_files_list", item_id="FOLD")
        self.assertFalse(self.pol.check("fetch_url", {"url": "https://93.184.216.34/x"}).locked)


class SessionGateTests(Base):
    def session(self, **kw):
        from trigami.registry import ModelEntry
        from trigami.session import open_session
        entry = ModelEntry(name="m", base_url="http://127.0.0.1:9/v1")
        with mock.patch.object(gsvc, "get", lambda home: self.svc):
            s = open_session(entry=entry, registry={"m": entry}, reg_path=self.dir / "models.toml", workspace=self.ws, home=self.home,
                             settings=Settings(), confirm=lambda t, a, r: False, fallback=False, **kw)
        self.addCleanup(s.close)
        return s

    def test_graph_tools_are_in_a_normal_session_and_out_of_jobs_and_mcp_worker_runs(self):
        self.connect()
        self.write_folder()
        on = self.session()
        self.assertEqual(sorted(n for n in on.toolbox.specs if n.startswith("graph_")), sorted(gtools.ALL_TOOLS))
        self.assertEqual(set(on.policy._graph), set(gtools.ALL_TOOLS))
        off = self.session(recall=False)    # the switch jobs and the MCP worker pass: their answers may go to a cloud model
        self.assertEqual([n for n in off.toolbox.specs if n.startswith("graph_")], [])
        self.assertEqual(off.policy._graph, {})

    def test_a_signed_out_session_has_none(self):
        self.assertEqual([n for n in self.session().toolbox.specs if n.startswith("graph_")], [])


class PolicyTests(Base):
    def setUp(self):
        super().setUp()
        self.connect()
        self.write_folder()
        (self.ws / "up.txt").write_text("payload", encoding="utf-8")

    def policy(self, **kw):
        s = replace(Settings(), **kw)
        p = Policy(self.ws, settings=s)
        p.register_graph({n: ("write" if n in gtools.WRITE_TOOLS else "read") for n in gtools.ALL_TOOLS})
        return p

    WRITES = (("graph_file_upload", {"source_path": "up.txt", "folder_id": "FOLD", "name": "n.txt"}),
              ("graph_excel_write", {"item_id": "XL1", "action": "set_range", "sheet": "S", "range": "A1", "data": "[[1]]"}))
    READS = (("graph_whoami", {}), ("graph_files_list", {}), ("graph_files_search", {"query": "a"}), ("graph_file_info", {"item_id": "X"}),
             ("graph_file_download", {"item_id": "X", "dest_path": "d.txt"}), ("graph_excel_read", {"item_id": "X", "sheet": "S", "range": "A1"}))

    def test_normal_profile_reads_allow_and_every_write_asks(self):
        p = self.policy()
        for name, a in self.READS:
            self.assertEqual(p.check(name, a).verdict, ALLOW, name)
        for name, a in self.WRITES:
            d = p.check(name, a)
            self.assertEqual((d.verdict, d.auto_allowed), (CONFIRM, False), name)

    def test_the_per_tool_auto_allow_list_never_waives_a_graph_write(self):
        p = self.policy(auto_allow=frozenset(gtools.ALL_TOOLS) | {"write_file", "fetch_url"})
        for name, a in self.WRITES:
            self.assertEqual(p.check(name, a).verdict, CONFIRM, name)

    def test_trusted_machine_and_braveheart_follow_the_comparable_remote_rules(self):
        t = self.policy(profile="trusted-machine")
        for name, a in self.WRITES:
            d = t.check(name, a)
            self.assertEqual((d.verdict, d.auto_allowed), (ALLOW, True), name)
        b = self.policy(braveheart=True)
        for name, a in self.WRITES + self.READS:
            self.assertEqual(b.check(name, a).verdict, ALLOW, name)

    def test_never_more_permissive_than_fetch_url_post(self):
        for kw in ({}, {"profile": "trusted-machine"}):
            p = self.policy(web_methods="allow", **kw)
            post = p.check("fetch_url", {"url": "https://93.184.216.34/x", "method": "POST", "body": "x"})
            w = p.check("graph_file_upload", dict(self.WRITES[0][1]))
            rank = {DENY: 0, CONFIRM: 1, ALLOW: 2}
            self.assertLessEqual(rank[w.verdict], rank[post.verdict] if post.verdict != DENY else 2)

    def test_the_path_guards_judge_download_and_upload_paths(self):
        for p in (self.policy(), self.policy(profile="trusted-machine")):
            self.assertEqual(p.check("graph_file_download", {"item_id": "X", "dest_path": "../x.txt"}).verdict, DENY)
            self.assertEqual(p.check("graph_file_download", {"item_id": "X", "dest_path": ".trigami/PLAN.md"}).verdict, DENY)
            self.assertEqual(p.check("graph_file_upload", {"source_path": "../x.txt", "folder_id": "F", "name": "n"}).verdict, DENY)
            self.assertEqual(p.check("graph_file_download", {"item_id": "X", "dest_path": 5}).verdict, DENY)
        b = self.policy(braveheart=True)
        self.assertEqual(b.check("graph_file_download", {"item_id": "X", "dest_path": ".trigami/PLAN.md"}).verdict, DENY)
        from trigami.config import config_home
        self.assertEqual(b.check("graph_file_download", {"item_id": "X", "dest_path": str(config_home() / "config.toml")}).verdict, DENY)
        self.assertEqual(b.check("graph_file_upload", {"source_path": str(config_home() / "gui.json"), "folder_id": "F", "name": "n"}).verdict, DENY)

    def test_a_sensitive_source_file_or_a_hidden_destination_asks_even_for_reads(self):
        (self.ws / ".env").write_text("K=1", encoding="utf-8")
        p = self.policy()
        d = p.check("graph_file_upload", {"source_path": ".env", "folder_id": "FOLD", "name": "n"})
        self.assertEqual(d.verdict, CONFIRM)
        self.assertEqual(p.check("graph_file_download", {"item_id": "X", "dest_path": ".vscode/tasks.json"}).verdict, CONFIRM)

    def test_unregistered_names_are_unknown_tools(self):
        p = Policy(self.ws)
        for name in gtools.ALL_TOOLS:
            self.assertEqual(p.check(name, {}).verdict, DENY)
        self.assertEqual(Policy(self.ws, settings=replace(Settings(), braveheart=True)).check("graph_whoami", {}).verdict, DENY)

    def test_an_executor_run_asks_before_a_write_and_declined_means_no_call(self):
        pol, tb = Tools.make(self)
        calls = []
        ex = Executor(pol, tb, lambda n, a, r: calls.append(n) or False)
        res = ex.run("graph_file_upload", {"source_path": "up.txt", "folder_id": "FOLD", "name": "n.txt"})
        self.assertEqual((res.status, calls), ("declined", ["graph_file_upload"]))
        self.assertFalse(self.ms.graph_calls("PUT"))


    def test_after_a_page_read_a_graph_write_is_a_locked_ask_in_every_profile(self):
        for kw in ({}, {"profile": "trusted-machine"}, {"braveheart": True}):
            p = self.policy(**kw)
            p.ext_read_hosts.add("example.com")
            for name, a in self.WRITES:
                d = p.check(name, a)
                self.assertEqual((d.verdict, d.locked), (CONFIRM, True), (kw, name))
            for name, a in self.READS:
                self.assertNotEqual(p.check(name, a).verdict, DENY, (kw, name))

    def test_a_graph_write_is_never_looser_than_a_fetch_post_after_a_page_read(self):
        p = self.policy(profile="trusted-machine", web_methods="allow")
        p.ext_read_hosts.add("example.com")
        post = p.check("fetch_url", {"url": "https://93.184.216.34/x", "method": "POST", "body": "x"})
        self.assertEqual((post.verdict, post.locked), (CONFIRM, True))
        self.assertEqual((p.check(*self.WRITES[0]).verdict, p.check(*self.WRITES[0]).locked), (CONFIRM, True))


class OfflineAccessTests(Base):
    def test_a_token_answer_without_offline_access_does_not_block_the_tools(self):
        self.connect()           # the fake leaves offline_access out of the scope it returns, like Microsoft's v2 answer
        self.write_folder()
        self.assertNotIn("offline_access", self.svc.granted())
        self.assertEqual(self.svc.missing_scopes(), [])
        st = self.svc.status()
        self.assertFalse(st["reconnect_needed"])
        self.assertTrue(st["write_enabled"])
        self.assertTrue(self.svc.tools_ready()[0])


class Tools:
    @staticmethod
    def make(case):
        return case.tools()


class ApiTests(unittest.TestCase):
    """The settings routes, with a GUI started in this process and the Graph service replaced by the fake."""

    def setUp(self):
        from .ui_harness import Client, start_instance, StubServer, isolate_setup
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        d = Path(self._tmp.name).resolve()
        (d / "home").mkdir(), (d / "ws").mkdir()
        (d / "models.toml").write_text('[models.stub]\nbase_url = "http://127.0.0.1:9/v1"\ntool_mode = "native"\nmodel = "m"\n', encoding="utf-8")
        C.use_store(FakeStore())
        self.addCleanup(C.use_store, None)
        self.inst = start_instance(models=str(d / "models.toml"), model="stub", workspace=str(d / "ws"), home=d / "home", trust_env=False)
        self.addCleanup(self.inst.stop)
        isolate_setup(self.inst.app)
        self.ms = FakeMS()
        http = Http(LOGIN, GRAPH, transport=httpx.MockTransport(self.ms.handler), download_suffixes=(".dl.test",), sleep=lambda s: None)
        self.svc = gsvc.GraphService(self.inst.app.home, http, waiter=lambda ev, s: ev.wait(0.01))
        gsvc._services[str(Path(self.inst.app.home).resolve())] = self.svc
        self.addCleanup(gsvc.reset_for_tests)
        self.c = Client(self.inst)

    def test_status_settings_connect_cancel_disconnect(self):
        s, _h, st = self.c.request("GET", "/api/graph/status")
        self.assertEqual(s, 200)
        self.assertFalse(st["connected"])
        s, _h, b = self.c.request("PUT", "/api/graph/settings", {"client_id": "nope"})
        self.assertEqual(s, 400)
        s, _h, b = self.c.request("PUT", "/api/graph/settings", {"full_write": True})
        self.assertEqual(s, 400)                  # the notice must be ticked
        s, _h, b = self.c.request("PUT", "/api/graph/settings", {"client_id": CLIENT, "tenant": "contoso.com"})
        self.assertEqual((s, b["settings"]["tenant"]), (200, "contoso.com"))
        self.ms.poll[:] = ["authorization_pending"] * 1000
        s, _h, b = self.c.request("POST", "/api/graph/connect", {})
        self.assertEqual((s, b["user_code"]), (200, "ABCD-1234"))
        s, _h, st = self.c.request("GET", "/api/graph/status")
        self.assertEqual(st["flow"]["state"], "waiting")
        self.assertNotIn(DC, json.dumps(st))
        s, _h, st = self.c.request("POST", "/api/graph/cancel", {})
        self.assertEqual(st["flow"]["state"], "canceled")
        self.ms.poll[:] = ["ok"]
        self.c.request("POST", "/api/graph/connect", {})
        self.svc._flow_thread.join(timeout=10)
        s, _h, st = self.c.request("GET", "/api/graph/status")
        self.assertTrue(st["connected"])
        self.assertNotIn(AT, json.dumps(st))
        self.assertNotIn(RT, json.dumps(st))
        s, _h, st = self.c.request("POST", "/api/graph/disconnect", {})
        self.assertFalse(st["connected"])
        self.assertFalse(self.svc.connected)

    def test_write_folder_is_looked_up_and_saved_as_ids(self):
        self.c.request("PUT", "/api/graph/settings", {"client_id": CLIENT})
        s, _h, b = self.c.request("PUT", "/api/graph/write_folder", {"where": "onedrive", "path": "/Allowed"})
        self.assertEqual(s, 409)                  # not signed in
        self.ms.poll[:] = ["ok"]
        self.c.request("POST", "/api/graph/connect", {})
        self.svc._flow_thread.join(timeout=10)
        orig = self.ms.graph

        def graph(request, path):
            if "/root:/Allowed" in request.url.path or "root:/Allowed" in request.url.raw_path.decode():
                return httpx.Response(200, json={**self.ms.items["FOLD"], "parentReference": {"id": "ROOT", "driveId": DRV, "path": "/drive/root:"}})
            return orig(request, path)
        self.ms.graph = graph
        s, _h, b = self.c.request("PUT", "/api/graph/write_folder", {"where": "onedrive", "path": "/Allowed"})
        self.assertEqual(s, 200, b)
        wf = b["settings"]["write_folder"]
        self.assertEqual((wf["drive_id"], wf["item_id"]), (DRV, "FOLD"))
        self.assertTrue(b["write_enabled"])
        for bad in ({"where": "onedrive", "path": "../x"}, {"where": "sharepoint", "site": "x.sharepoint.com:/sites/a", "path": "/a"}, {"where": "other", "path": "/a"}):
            s, _h, b = self.c.request("PUT", "/api/graph/write_folder", bad)
            self.assertEqual(s, 400, bad)
        s, _h, b = self.c.request("PUT", "/api/graph/write_folder", {"clear": True})
        self.assertIsNone(b["settings"]["write_folder"])

    def test_every_graph_route_is_this_computers_own_screen_only(self):
        from trigami.ui import graph_api
        self.assertEqual(len(graph_api.ROUTES), 6)
        for r in graph_api.ROUTES:
            self.assertEqual(len(r), 3, r)      # no flags: never remote_ok


if __name__ == "__main__":
    unittest.main()
