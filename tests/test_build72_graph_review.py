"""Build 72, feature D, review fixes (security review S-*, code review C-*, NEXT_BUILD 118). Same fake Microsoft as test_build72_graph.py:
the real hosts are never called, no real secret store is touched, nothing is left running."""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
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

from .test_build72_graph import AT, CLIENT, DC, DRV, GRAPH, LOGIN, RT, Base, FakeMS, _item  # noqa: F401  (Base has no tests of its own)
from .test_private_mode import HISTORY, PrivateBase, Spy

OTHER_CLIENT = "99999999-2222-3333-4444-555555555555"


def tools_for(case, **settings):
    """(policy, toolbox) built the way a session builds them, with these Settings fields."""
    pol = Policy(case.ws, settings=replace(Settings(), **settings))
    tb = Toolbox(case.ws, guard=pol.guard)
    from trigami.session import _attach_graph
    with mock.patch.object(gsvc, "get", lambda home: case.svc):
        _attach_graph(case.home, pol, tb, ())
    return pol, tb


# ---- S-M1: the settings document is signed ----------------------------------------------------------------------
class SigningTests(Base):
    def tamper(self, **changes):
        v = self.svc._vault()
        d = v.get(C.CONFIG_NAME)
        d.update(changes)
        v.put(C.CONFIG_NAME, d)

    def test_an_edited_document_reads_as_not_configured_never_as_a_looser_one(self):
        self.svc.save_settings({"client_id": CLIENT})
        self.assertEqual(self.svc.cfg.client_id, CLIENT)
        self.tamper(full_write=True)
        self.assertEqual(self.svc.cfg, C.GraphConfig())
        self.assertFalse(self.svc.cfg.full_write)
        st = self.svc.status()
        self.assertIn("save", st["settings_problem"].lower())
        self.assertFalse(self.svc.tools_ready()[0])

    def test_an_unsigned_document_is_not_configured(self):
        self.svc._vault().put(C.CONFIG_NAME, C.GraphConfig(client_id=CLIENT, full_write=True).to_doc())
        self.assertEqual(self.svc.cfg, C.GraphConfig())
        self.assertTrue(self.svc.status()["settings_problem"])

    def test_an_older_signed_document_put_back_is_refused(self):
        self.svc.save_settings({"client_id": CLIENT, "full_write": True})
        older = self.svc._vault().get(C.CONFIG_NAME)
        self.svc.save_settings({"full_write": False})
        self.assertFalse(self.svc.cfg.full_write)
        self.svc._vault().put(C.CONFIG_NAME, older)
        self.assertEqual(self.svc.cfg, C.GraphConfig())

    def test_nothing_saved_is_not_a_problem_and_saving_again_repairs_it(self):
        self.assertEqual(self.svc.status()["settings_problem"], "")
        self.svc.save_settings({"client_id": CLIENT})
        self.tamper(sharepoint=True)
        self.assertTrue(self.svc.status()["settings_problem"])
        self.svc.save_settings({"client_id": CLIENT, "tenant": "organizations"})
        self.assertEqual(self.svc.status()["settings_problem"], "")
        self.assertEqual(self.svc.cfg.client_id, CLIENT)

    def test_a_tampered_document_offers_no_tools_even_when_signed_in(self):
        self.connect()
        self.write_folder()
        self.assertTrue(self.tools()[1].specs.get("graph_file_upload"))
        self.tamper(write_drive="OTHERDRIVE")
        pol, tb = self.tools()
        self.assertEqual([n for n in tb.specs if n.startswith("graph_")], [])

    def test_no_file_in_the_config_home_holds_the_settings_or_a_token(self):
        self.connect()
        self.write_folder()
        for f in self.home.rglob("*"):
            if f.is_file():
                raw = f.read_bytes()
                for secret in (CLIENT, RT, AT, DC):
                    self.assertNotIn(secret.encode(), raw, f.name)


class SecretStoreCommandTests(Base):
    """The signing key and the stored settings live in the OS secret store: a shell command that writes or deletes there asks, always."""
    CMDS = ("cmdkey /add:x /user:y /pass:z", "[Win32]::CredWrite($c, 0)", "[Win32]::CredDelete('Trigami Microsoft 365', 1, 0)",
            "New-StoredCredential -Target x -Password y", "Remove-StoredCredential -Target 'Trigami Microsoft 365'",
            "Get-StoredCredential -Target x")

    def test_a_locked_ask_in_the_normal_and_trusted_machine_profiles(self):
        for kw in ({}, {"profile": "trusted-machine"}):
            p = Policy(self.ws, settings=replace(Settings(), **kw))
            for cmd in self.CMDS:
                d = p.check("shell", {"command": cmd})
                self.assertEqual((d.verdict, d.locked, d.rule), (CONFIRM, True, "locked.secret_store"), (kw, cmd))

    def test_braveheart_is_unchanged(self):
        p = Policy(self.ws, settings=replace(Settings(), braveheart=True))
        for cmd in self.CMDS[1:]:      # (the cmdkey line is already refused under Braveheart by another rule; unchanged)
            d = p.check("shell", {"command": cmd})
            self.assertEqual((d.verdict, d.rule), (ALLOW, "braveheart"), cmd)


# ---- S-L3, S-L4: IDs ---------------------------------------------------------------------------------------------
class IdTests(Base):
    def setUp(self):
        super().setUp()
        self.connect()
        self.write_folder()
        self.pol, self.tb = self.tools()
        (self.ws / "up.txt").write_text("payload", encoding="utf-8")

    def test_ids_made_only_of_dots_are_refused_before_any_request(self):
        self.svc.my_drive_id()                  # the default drive is looked up once; everything after must be refused without a request
        n = len(self.ms.reqs)
        for bad in (".", "..", "...", "...."):
            for tool, args in (("graph_file_info", {"item_id": bad}), ("graph_files_list", {"item_id": bad}),
                               ("graph_files_list", {"drive_id": bad}), ("graph_file_download", {"item_id": bad, "dest_path": "d.txt"}),
                               ("graph_file_upload", {"source_path": "up.txt", "folder_id": bad, "name": "n.txt"}),
                               ("graph_file_upload", {"source_path": "up.txt", "item_id": bad}),
                               ("graph_excel_read", {"item_id": bad, "sheet": "S", "range": "A1"})):
                self.assertTrue(self.run_tool(self.tb, tool, **args).startswith("error"), (tool, bad))
        self.assertEqual(len(self.ms.reqs), n)

    def test_settings_refuse_an_id_made_only_of_dots(self):
        for key in ("write_drive", "write_item"):
            with self.assertRaises(GraphError):
                C.validate({"write_drive": "D1", "write_item": "I1", key: ".."}, C.GraphConfig())
        self.assertEqual(C.validate({"write_drive": "D.1", "write_item": "I1"}, C.GraphConfig()).write_drive, "D.1")

    def test_empty_path_segments_are_refused(self):
        for bad in ("/a//b", "a//b", "//"):
            with self.assertRaises(GraphError, msg=bad):
                gtools.clean_segments(bad)
        self.assertEqual(gtools.clean_segments("/a/b/"), ["a", "b"])
        self.assertEqual(gtools.clean_segments(""), [])

    def test_an_item_id_that_differs_only_in_case_is_a_different_item(self):
        self.ms.items["fold"] = _item("fold", "Allowed", "ROOT")       # not the write folder FOLD
        out = self.run_tool(self.tb, "graph_file_upload", source_path="up.txt", folder_id="fold", name="x.txt")
        self.assertIn("outside the write folder", out)
        self.assertFalse([r for r in self.ms.graph_calls("PUT")])

    def test_a_drive_that_differs_only_in_case_is_a_different_drive(self):
        self.ms.items["LOW"] = {**_item("LOW", "x", "FOLD"), "parentReference": {"id": "FOLD", "driveId": "drv1"}}
        out = self.run_tool(self.tb, "graph_file_upload", source_path="up.txt", folder_id="LOW", name="x.txt")
        self.assertIn("outside the write folder", out)
        self.assertFalse([r for r in self.ms.graph_calls("PUT")])

    def test_the_real_write_folder_still_works(self):
        self.assertTrue(self.run_tool(self.tb, "graph_file_upload", source_path="up.txt", folder_id="SUB", name="ok.txt").startswith("Uploaded"))


# ---- S-L5: the sign-in is dropped when it was canceled or changed meanwhile --------------------------------------
class SignInRaceTests(Base):
    def start(self):
        self.svc.save_settings({"client_id": CLIENT})
        self.before = redact.registered_count()
        self.svc.begin_connect(background=False)
        self.ms.poll[:] = ["ok"]

    def assert_nothing_kept(self):
        self.assertFalse(self.svc.connected)
        self.assertEqual(self.svc._access, "")
        self.assertFalse([k for k in self.store.data if k.startswith(C.TOKEN_NAME)])
        self.assertNotIn(RT, "".join(self.store.data.values()))
        self.assertEqual(redact.registered_count(), self.before)      # the tokens were never registered either (and the device code is forgotten)
        self.assertIn(self.svc.flow_state, ("canceled", "idle"))

    def test_cancel_pressed_as_the_tokens_arrive_keeps_nothing(self):
        self.start()
        self.ms.on_token = self.svc.cancel_connect
        self.svc.run_flow()
        self.assert_nothing_kept()

    def test_disconnect_pressed_as_the_tokens_arrive_keeps_nothing(self):
        self.start()
        self.ms.on_token = self.svc.disconnect
        self.svc.run_flow()
        self.assert_nothing_kept()

    def test_a_changed_client_id_as_the_tokens_arrive_keeps_nothing(self):
        self.start()
        self.ms.on_token = lambda: self.svc.save_settings({"client_id": OTHER_CLIENT})
        self.svc.run_flow()
        self.assert_nothing_kept()
        self.assertEqual(self.svc.cfg.client_id, OTHER_CLIENT)

    def test_a_changed_tenant_as_the_tokens_arrive_keeps_nothing(self):
        self.start()
        self.ms.on_token = lambda: self.svc.save_settings({"tenant": "contoso.com"})
        self.svc.run_flow()
        self.assert_nothing_kept()

    def test_the_polls_use_the_tenant_the_sign_in_started_with(self):
        self.svc.save_settings({"client_id": CLIENT, "tenant": "organizations"})
        self.svc.begin_connect(background=False)
        self.svc.save_settings({"tenant": "contoso.com"})
        self.ms.poll[:] = ["authorization_pending"]
        self.svc.cancel_connect()
        self.svc.run_flow()
        self.assertFalse([r for r in self.ms.reqs if "contoso.com" in r["path"] and r["path"].endswith("/token")])

    def test_the_account_lookup_does_not_bring_back_a_token_after_disconnect(self):
        self.start()
        orig = self.ms.graph

        def graph(request, path):
            if path == "/v1.0/me":
                self.svc.disconnect()           # Disconnect pressed while the name is being looked up
            return orig(request, path)
        self.ms.graph = graph
        self.svc.run_flow()
        self.assertFalse(self.svc.connected)
        self.assertFalse([k for k in self.store.data if k.startswith(C.TOKEN_NAME + ":")])

    def test_a_normal_sign_in_still_works(self):
        self.start()
        self.svc.run_flow()
        self.assertTrue(self.svc.connected)
        self.assertEqual(self.svc.status()["account"], "sam@contoso.test")
        self.assertEqual(self.svc.flow_state, "done")


# ---- S-L6: no automatic retry of a request that is not safe to repeat -----------------------------------------------
class RetryTests(Base):
    def setUp(self):
        super().setUp()
        self.connect()
        self.write_folder()
        self.pol, self.tb = self.tools()
        (self.ws / "up.txt").write_text("payload", encoding="utf-8")

    def busy(self, suffix, status=503, times=1):
        orig = self.ms.graph
        left = [times]

        def graph(request, path):
            if path.endswith(suffix) and left[0] > 0:
                left[0] -= 1
                return httpx.Response(status, headers={"Retry-After": "1"})
            return orig(request, path)
        self.ms.graph = graph

    def count(self, suffix, method="POST"):
        return len([r for r in self.ms.graph_calls(method) if r["path"].split("?")[0].endswith(suffix)])

    def test_a_post_that_opens_a_workbook_session_is_not_repeated(self):
        self.busy("createSession", 429)
        out = self.run_tool(self.tb, "graph_excel_write", item_id="XL1", action="set_range", sheet="Sheet1", range="A1", data="[[1]]")
        self.assertTrue(out.startswith("error"), out)
        self.assertEqual(self.count("createSession"), 1)
        self.assertEqual(self.sleeps, [])
        self.assertRegex(out, r"(?i)did not repeat|not repeated")
        self.assertRegex(out, r"(?i)may or may not")

    def test_adding_rows_is_never_sent_twice(self):
        self.busy("rows/add", 503)
        out = self.run_tool(self.tb, "graph_excel_write", item_id="XL1", action="add_rows", table="Sales", data='[["x", 2]]')
        self.assertTrue(out.startswith("error"), out)
        self.assertEqual(self.count("rows/add"), 1)
        self.assertEqual(self.sleeps, [])

    def test_a_patch_is_not_repeated(self):
        self.busy("range(address='A1')", 503)
        out = self.run_tool(self.tb, "graph_excel_write", item_id="XL1", action="set_range", sheet="Sheet1", range="A1", data="[[1]]")
        self.assertTrue(out.startswith("error"), out)
        self.assertEqual(self.count("range(address='A1')", "PATCH"), 1)

    def test_a_get_is_still_retried(self):
        self.busy("/children", 503)
        self.assertIn("Sub", self.run_tool(self.tb, "graph_files_list", item_id="FOLD"))
        self.assertEqual(self.sleeps, [1.0])

    def test_replacing_a_file_is_an_idempotent_put_and_is_retried(self):
        self.busy("/items/FILE1/content", 503)
        self.assertTrue(self.run_tool(self.tb, "graph_file_upload", source_path="up.txt", item_id="FILE1").startswith("Uploaded"))
        self.assertEqual(self.count("/items/FILE1/content", "PUT"), 2)

    def test_a_new_file_put_is_not_repeated(self):
        self.busy("/content", 503)
        out = self.run_tool(self.tb, "graph_file_upload", source_path="up.txt", folder_id="FOLD", name="new.txt")
        self.assertTrue(out.startswith("error"), out)
        self.assertEqual(len([r for r in self.ms.graph_calls("PUT")]), 1)

    def test_the_sign_in_host_polls_are_still_retried(self):
        self.svc.disconnect()
        self.svc.save_settings({"client_id": CLIENT})
        self.svc.begin_connect(background=False)
        orig = self.ms.login
        left = [1]

        def login(request, path):
            if path.endswith("/token") and left[0]:
                left[0] -= 1
                return httpx.Response(429, headers={"Retry-After": "1"})
            return orig(request, path)
        self.ms.login = login
        self.ms.poll[:] = ["ok"]
        self.svc.run_flow()
        self.assertTrue(self.svc.connected)
        self.assertEqual(self.sleeps, [1.0])


# ---- S-L7, C-L9: the stored refresh token is registered when loaded; status reads each document once ------------------
class SecretHandlingTests(Base):
    def test_a_stored_refresh_token_is_registered_when_it_is_loaded(self):
        self.connect()
        redact.clear_registered()                     # a restart: nothing is registered yet
        fresh = gsvc.GraphService(self.home, self.svc.http)
        self.assertTrue(fresh.connected)
        self.assertNotIn(RT, redact.scrub(f"the saved value {RT} leaked"))
        fresh.disconnect()
        self.assertIn(RT, redact.scrub(f"the saved value {RT} leaked"))      # forgotten once it is dead

    def counting(self):
        counts: dict = {}
        real = C.open_vault

        class Spy_:
            def __init__(s, v):
                s.v = v

            def get(s, name):
                counts[name] = counts.get(name, 0) + 1
                return s.v.get(name)

            def __getattr__(s, n):
                return getattr(s.v, n)
        return counts, mock.patch.object(C, "open_vault", lambda home: Spy_(real(home)))

    def test_status_reads_the_config_and_the_token_once_each(self):
        self.connect()
        self.write_folder()
        counts, patch = self.counting()
        with patch:
            st = self.svc.status()
        self.assertTrue(st["write_enabled"])
        self.assertEqual(counts, {C.CONFIG_NAME: 1, C.TOKEN_NAME: 1})

    def test_tools_ready_reads_each_once_too(self):
        self.connect()
        counts, patch = self.counting()
        with patch:
            self.assertTrue(self.svc.tools_ready()[0])
        self.assertEqual(counts, {C.CONFIG_NAME: 1, C.TOKEN_NAME: 1})

    def test_polling_status_during_a_sign_in_reads_two_documents_per_poll(self):
        self.svc.save_settings({"client_id": CLIENT})
        self.svc.begin_connect(background=False)
        counts, patch = self.counting()
        with patch:
            for _ in range(5):
                self.assertEqual(self.svc.status()["flow"]["state"], "waiting")
        self.assertEqual(counts, {C.CONFIG_NAME: 5, C.TOKEN_NAME: 5})


# ---- C-L7: a tiny context window gets no Graph tool ---------------------------------------------------------------
class TinyWindowTests(Base):
    def attach(self, window):
        from trigami import wisdom as W
        self.connect()
        self.write_folder()
        pol, tb = self.tools()
        self.assertTrue([n for n in tb.specs if n.startswith("graph_")])
        session = SimpleNamespace(home=self.dir / "wh", workspace=self.ws, policy=pol, settings=SimpleNamespace(private_mode=False),
                                  provider=SimpleNamespace(), toolbox=tb, entry=None)
        agent = SimpleNamespace(track_cfg=SimpleNamespace(context_window=window))
        self.assertIsNotNone(W.attach(session, agent, origin="ui"))
        return pol, tb

    def test_an_8k_window_drops_every_graph_tool_and_the_policy_forgets_them(self):
        pol, tb = self.attach(8192)
        self.assertEqual([n for n in tb.specs if n.startswith("graph_")], [])
        self.assertEqual(pol._graph, {})
        self.assertEqual(pol.check("graph_files_list", {}).verdict, DENY)

    def test_a_4k_window_too(self):
        pol, tb = self.attach(4096)
        self.assertEqual([n for n in tb.specs if n.startswith("graph_")], [])

    def test_a_bigger_window_keeps_them(self):
        pol, tb = self.attach(32768)
        self.assertEqual(sorted(n for n in tb.specs if n.startswith("graph_")), sorted(gtools.ALL_TOOLS))
        self.assertEqual(set(pol._graph), set(gtools.ALL_TOOLS))


# ---- S-M4: formulas are an allowlist --------------------------------------------------------------------------------
class FormulaTests(Base):
    def setUp(self):
        super().setUp()
        self.connect()
        self.write_folder()
        self.pol, self.tb = self.tools()

    def write(self, cell, action="set_formulas"):
        return self.run_tool(self.tb, "graph_excel_write", item_id="XL1", action=action, sheet="Sheet1", range="A1", data=json.dumps([[cell]]))

    GOOD = ("=SUM(A1:B2)", "=sum(a1:a3)", '=IF(A1>1,"yes","no")', "=XLOOKUP(A1,B:B,C:C)", '=TEXT(A1,"0.00")', "=STDEV.S(A1:A9)",
            "='Sheet 2'!A1+1", "=SEQUENCE(3)", '=A1&"x"', "=IFERROR(VLOOKUP(A1,B1:C9,2,FALSE),0)", "=SUMIFS(A:A,B:B,\">1\")",
            '=TEXTJOIN(", ",TRUE,A1:A5)', "=EOMONTH(TODAY(),1)", "=UNIQUE(FILTER(A1:A9,B1:B9>1))", "=RANK.EQ(A1,A1:A9)", '={1,2,3}',
            '=A1&" see (note)"', "=_xlfn.XLOOKUP(A1,B:B,C:C)")
    BAD = ('=IMAGE("https://x.test/a.png")', '=WEBSERVICE("http://x.test")', '=HYPERLINK("http://x.test")', '=FILTERXML(A1,"//a")', "=RTD(\"a\",\"b\",\"c\")",
           '=CALL("a")', '=REGISTER("a")', "=LAMBDA(x,x)(1)", "=LET(x,1,x+1)", "=[Book.xlsx]Sheet1!A1", "='C:\\dir\\[b.xlsx]S'!A1",
           "='[b.xlsx]S'!A1", '=A1+Table1[Col]', "=cmd|' /c calc'!A0", '=_xlfn.IMAGE("x")', "=INDIRECT(A1)", "=NOSUCH(1)", "=SUM (1)(2)",
           '=A1&"http://x.test/a"', '=CONCAT("\\\\\\\\evil\\\\share")', '=A1&"file://host/x"', '=A1&"a://b"',
           "=SUM(A1)\n+WEBSERVICE(\"x\")", "=_xll.EVIL(1)", "=" + "SUM(A1)+" * 2000 + "1")

    def test_safe_formulas_are_written(self):
        for f in self.GOOD:
            out = self.write(f)
            self.assertTrue(out.startswith("Wrote"), (f, out))

    def test_anything_not_on_the_list_is_refused_before_a_request(self):
        n = len(self.ms.reqs)
        for f in self.BAD:
            out = self.write(f)
            self.assertTrue(out.startswith("error"), (f[:60], out))
        self.assertEqual(len(self.ms.reqs), n)

    def test_values_that_start_like_a_formula_are_held_to_the_same_list(self):
        n = len(self.ms.reqs)
        for v in ("+cmd|' /c calc'!A0", '-WEBSERVICE("http://x.test")', '@IMAGE("http://x")', "+[b.xlsx]S!A1", "-LET(a,1,a)", "=SUM(1)"):
            out = self.write(v, "set_range")
            self.assertTrue(out.startswith("error"), (v, out))
        self.assertEqual(len(self.ms.reqs), n)

    def test_plain_numbers_and_ordinary_text_are_still_values(self):
        for v in ("-5", "+3.5", "-0.25e3", "-hello", "@mention", "plain text", "12:30"):
            self.assertTrue(self.write(v, "set_range").startswith("Wrote"), v)
        self.assertTrue(self.run_tool(self.tb, "graph_excel_write", item_id="XL1", action="set_range", sheet="Sheet1", range="A1:B1",
                                      data='[[-1, "x"]]').startswith("Wrote"))

    def test_add_rows_goes_through_the_same_list(self):
        out = self.run_tool(self.tb, "graph_excel_write", item_id="XL1", action="add_rows", table="Sales", data='[["+IMAGE(\\"http://x\\")", 2]]')
        self.assertTrue(out.startswith("error"), out)

    def test_the_checker_names_the_function_it_refused(self):
        self.assertIn("IMAGE", gtools.formula_problem("=IMAGE(A1)"))
        self.assertEqual(gtools.formula_problem("=SUM(A1:A3)"), "")


# ---- S-M4 card: the data is shown on the exfil card; S-... the target is a readable path ----------------------------------
class CardTests(Base):
    def setUp(self):
        super().setUp()
        self.connect()
        self.write_folder()
        (self.ws / "up.txt").write_text("payload", encoding="utf-8")

    def after_page_read(self, **kw):
        pol, tb = tools_for(self, **kw)
        pol.ext_read_hosts.add("example.com")
        return pol, tb

    def test_the_exfil_card_shows_a_capped_preview_of_the_data_formulas_first(self):
        pol, _tb = self.after_page_read()
        cells = [["note " + "x" * 60] * 3 for _ in range(20)] + [["=SUM(A1:A3)", "=AVERAGE(B1:B3)", 7]]
        d = pol.check("graph_excel_write", {"item_id": "XL1", "action": "set_formulas", "sheet": "S", "range": "A1:C21", "data": json.dumps(cells)})
        self.assertEqual((d.verdict, d.locked, d.rule), (CONFIRM, True, "exfil.after_read"))
        self.assertIn("=SUM(A1:A3)", d.reason)
        self.assertLess(d.reason.index("=SUM(A1:A3)"), d.reason.index("note"))
        self.assertLess(len(d.reason), 1200)
        self.assertNotIn("x" * 200, d.reason)
        self.assertRegex(d.reason, r"more cells")

    def test_the_normal_card_has_the_whole_call(self):
        from trigami.cli import describe_call
        shown = describe_call("graph_excel_write", {"item_id": "XL1", "data": '[["=SUM(A1)"]]'})
        self.assertIn("=SUM(A1)", shown)

    def test_a_write_card_names_the_target_as_a_readable_path_and_the_id(self):
        pol, _tb = tools_for(self)
        d = pol.check("graph_file_upload", {"source_path": "up.txt", "item_id": "FILE1"})
        self.assertEqual(d.verdict, CONFIRM)
        self.assertIn("Allowed/Sub/inside.txt", d.reason)
        self.assertIn("OneDrive", d.reason)
        self.assertIn("FILE1", d.reason)
        d = pol.check("graph_file_upload", {"source_path": "up.txt", "folder_id": "SUB", "name": "fresh.txt"})
        self.assertIn("Allowed/Sub", d.reason)
        self.assertIn("fresh.txt", d.reason)
        self.assertIn("SUB", d.reason)
        d = pol.check("graph_excel_write", {"item_id": "XL1", "action": "set_range", "sheet": "S", "range": "A1", "data": "[[1]]"})
        self.assertIn("Allowed/book.xlsx", d.reason)
        self.assertIn("XL1", d.reason)

    def test_the_audit_line_and_the_exfil_card_and_braveheart_name_it_too(self):
        pol, tb = tools_for(self)
        log = self.dir / "audit.jsonl"
        ex = Executor(pol, tb, lambda *a: False, audit=audit_mod.AuditLog(log))
        ex.run("graph_file_upload", {"source_path": "up.txt", "item_id": "FILE1"})
        row = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(row["verdict"], CONFIRM)
        self.assertIn("Allowed/Sub/inside.txt", row["reason"])
        self.assertIn("FILE1", row["reason"])
        pol, _tb = self.after_page_read()
        d = pol.check("graph_file_upload", {"source_path": "up.txt", "item_id": "FILE1"})
        self.assertIn("Allowed/Sub/inside.txt", d.reason)
        pol, _tb = tools_for(self, braveheart=True)
        d = pol.check("graph_file_upload", {"source_path": "up.txt", "item_id": "FILE1"})
        self.assertEqual(d.verdict, ALLOW)
        self.assertIn("Allowed/Sub/inside.txt", d.reason)

    def test_a_lookup_that_fails_still_names_the_ids_and_never_raises(self):
        pol, _tb = tools_for(self)
        d = pol.check("graph_file_upload", {"source_path": "up.txt", "item_id": "NOPE"})
        self.assertEqual(d.verdict, CONFIRM)
        self.assertIn("NOPE", d.reason)
        self.assertRegex(d.reason, r"(?i)could not be looked up")

    def test_names_from_microsoft_are_cleaned(self):
        self.ms.items["FILE1"]["name"] = "evil\x1b[2J\nname\u202e.txt"
        pol, _tb = tools_for(self)
        d = pol.check("graph_file_upload", {"source_path": "up.txt", "item_id": "FILE1"})
        self.assertNotRegex(d.reason, r"[\x00-\x09\x0b-\x1f\x7f\u202e]")

    def test_reads_are_not_looked_up(self):
        pol, _tb = tools_for(self)
        n = len(self.ms.reqs)
        self.assertEqual(pol.check("graph_file_info", {"item_id": "FILE1"}).verdict, ALLOW)
        self.assertEqual(len(self.ms.reqs), n)


# ---- S-L1, S-L2: the downloaded file ----------------------------------------------------------------------------------
class DownloadReviewTests(Base):
    def setUp(self):
        super().setUp()
        self.connect()
        self.pol, self.tb = self.tools()

    def test_the_temp_file_is_created_exclusively_under_a_random_name(self):
        seen = []
        real = os.open

        def spy(path, flags, *a, **kw):
            if Path(path).parent.resolve() == self.ws.resolve():  # 1.22.1: only the download's own files (the settings are re-read per call)
                seen.append((Path(path).name, flags))
            return real(path, flags, *a, **kw)
        with mock.patch.object(gtools.os, "open", spy):
            self.assertTrue(self.run_tool(self.tb, "graph_file_download", item_id="FILE1", dest_path="one.txt").startswith("Saved"))
            self.assertTrue(self.run_tool(self.tb, "graph_file_download", item_id="FILE1", dest_path="two.txt").startswith("Saved"))
        self.assertEqual(len(seen), 2)
        for name, flags in seen:
            self.assertTrue(flags & os.O_EXCL and flags & os.O_CREAT, name)
            self.assertNotIn(f".part-{os.getpid()}", name)
        self.assertEqual(len({re.sub(r"(one|two)", "", n) for n, _f in seen}), 2)      # the random part differs
        self.assertEqual(sorted(p.name for p in self.ws.iterdir()), ["one.txt", "two.txt"])

    def test_a_file_that_appeared_at_the_destination_meanwhile_is_not_overwritten(self):
        self.ms.on_download = lambda: (self.ws / "race.txt").write_text("theirs", encoding="utf-8")
        out = self.run_tool(self.tb, "graph_file_download", item_id="FILE1", dest_path="race.txt")
        self.assertTrue(out.startswith("error"), out)
        self.assertIn("already exists", out)
        self.assertEqual((self.ws / "race.txt").read_text(encoding="utf-8"), "theirs")
        self.assertEqual([p.name for p in self.ws.iterdir()], ["race.txt"])        # no temp file left

    def test_a_planted_file_at_the_old_predictable_temp_name_is_not_touched(self):
        (self.ws / f"p.txt.part-{os.getpid()}").write_text("planted", encoding="utf-8")
        self.assertTrue(self.run_tool(self.tb, "graph_file_download", item_id="FILE1", dest_path="p.txt").startswith("Saved"))
        self.assertEqual((self.ws / f"p.txt.part-{os.getpid()}").read_text(encoding="utf-8"), "planted")

    def test_the_file_is_marked_as_coming_from_the_internet(self):
        self.assertTrue(self.run_tool(self.tb, "graph_file_download", item_id="FILE1", dest_path="z.txt").startswith("Saved"))
        if os.name == "nt":
            with open(str(self.ws / "z.txt") + ":Zone.Identifier", encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn("ZoneId=3", text)
            self.assertNotIn("ReferrerUrl", text)
            self.assertNotIn("evil", text)
        self.assertEqual((self.ws / "z.txt").read_bytes(), self.ms.download_body)

    def test_the_mark_is_best_effort(self):
        gtools.mark_downloaded(self.dir / "no" / "such" / "file")       # a failure is ignored, never raised
        with mock.patch("builtins.open", side_effect=OSError("not NTFS")):
            gtools.mark_downloaded(self.ws / "x")

    def test_more_program_document_with_macros_and_shortcut_types_are_refused(self):
        exts = (".docm", ".dotm", ".xlsm", ".xltm", ".xlam", ".pptm", ".potm", ".ppam", ".wsf", ".wsh", ".psm1", ".psd1", ".cpl", ".msc", ".url",
                ".appref-ms", ".lnk", ".scf", ".hta", ".jar", ".reg", ".vbe", ".jse", ".DOCM")
        for ext in exts:
            out = self.run_tool(self.tb, "graph_file_download", item_id="FILE1", dest_path=f"a{ext}")
            self.assertTrue(out.startswith("error"), ext)
            self.assertFalse((self.ws / f"a{ext}").exists(), ext)
        self.assertFalse([r for r in self.ms.reqs if r["host"] == "files.dl.test"])
        self.assertTrue(self.run_tool(self.tb, "graph_file_download", item_id="FILE1", dest_path="fine.docx").startswith("Saved"))


# ---- S-H2 / C-H1, S-L9, S-L8: what the text says is true -----------------------------------------------------------------
class WordingTests(Base):
    def setUp(self):
        super().setUp()
        self.connect()
        self.write_folder()

    def specs(self):
        return self.tools()[1].specs

    def test_no_tool_says_the_content_stays_on_this_computer(self):
        for n, s in self.specs().items():
            if n.startswith("graph_"):
                self.assertNotRegex(s.description.lower(), r"stays on this computer|is private|never leaves", n)
        for n in ("graph_files_list", "graph_files_search", "graph_file_info", "graph_file_download", "graph_excel_read"):
            d = self.specs()[n].description.lower()
            self.assertIn("model", d, n)
            self.assertIn("file the assistant reads", d, n)

    def test_the_write_tools_do_not_promise_a_question_the_profile_may_not_ask(self):
        for n in ("graph_file_upload", "graph_excel_write"):
            d = self.specs()[n].description
            self.assertNotRegex(d, r"(?i)approves each|asks first|every write asks", n)
            self.assertRegex(d, r"(?i)safety profile", n)

    def test_whoami_says_what_the_profile_in_force_does(self):
        said = {}
        for name, kw in (("normal", {}), ("trusted", {"profile": "trusted-machine"}), ("brave", {"braveheart": True})):
            _pol, tb = tools_for(self, **kw)
            said[name] = self.run_tool(tb, "graph_whoami")
        self.assertIn("asks first", said["normal"])
        for k in ("trusted", "brave"):
            self.assertNotIn("each write asks first", said[k])
            self.assertIn("does not ask first", said[k])
        self.assertIn("trusted-machine", said["trusted"])
        self.assertIn("Braveheart", said["brave"])
        self.assertIn("/Allowed", said["brave"])

    def test_the_old_marker_is_gone_and_a_read_changes_no_flag(self):
        _pol, tb = self.tools()
        self.run_tool(tb, "graph_files_list", item_id="FOLD")
        self.run_tool(tb, "graph_excel_read", item_id="XL1", sheet="S", range="A1")
        self.assertFalse(hasattr(tb, "graph_read"))
        import inspect
        self.assertNotIn("graph_read", inspect.getsource(gtools))

    def test_the_module_doc_does_not_claim_a_screen_read_block(self):
        self.assertNotIn("graph_read", (gtools.__doc__ or ""))


# ---- S-H2 verification: Graph results go through exactly the paths read_file results do -------------------------------
SENTINEL = "GRAPHCONTENTSENTINEL jane@contoso.test salary 123456"


def history_with(tool: str, args: dict) -> list:
    return [{"role": "system", "content": "SYSTEMSENTINEL"},
            {"role": "user", "content": "summarize the file"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": tool, "arguments": json.dumps(args)}}]},
            {"role": "tool", "tool_call_id": "c1", "content": SENTINEL}]


def text_history_with(tool: str, args: dict) -> list:
    return [{"role": "user", "content": "summarize the file"},
            {"role": "assistant", "content": json.dumps({"tool": tool, "args": args})},
            {"role": "user", "content": f"Result of {tool} (ok):\n{SENTINEL}"}]


class ParityTests(PrivateBase):
    """A Graph tool result is treated exactly like a read_file result by the fallback hand-off, private mode and the advisor. These tests
    pass before and after the wording fix: they are the check that the new text ("handled like a file the assistant reads") is true."""
    PAIRS = (("read_file", {"path": "a.txt"}), ("graph_file_info", {"item_id": "FILE1"}), ("graph_files_list", {}),
             ("graph_excel_read", {"item_id": "XL1", "sheet": "S", "range": "A1"}))

    def test_the_hand_off_filter_treats_both_alike(self):
        def tool_texts(msgs):
            return [m["content"] for m in msgs if m.get("role") == "tool" or str(m.get("content", "")).startswith("Result of")]
        for make in (history_with, text_history_with):
            for local in (False, True):
                ref = tool_texts(fallback._for_handoff(make(*self.PAIRS[0]), local))
                self.assertTrue(ref and SENTINEL in json.dumps(ref))        # a read_file result is not filtered out of a hand-off ...
                for tool, args in self.PAIRS[1:]:
                    got = tool_texts(fallback._for_handoff(make(tool, args), local))
                    self.assertEqual([t.replace(tool, "T") for t in got], [t.replace("read_file", "T") for t in ref], (tool, local))   # ... and neither is a Graph one

    def test_private_ask_for_help_sends_the_same_scrubbed_question_for_each(self):
        sent = []
        for tool, args in self.PAIRS:
            self.fb.requests.clear()
            w = self.make(Spy([]))
            w._last_messages = history_with(tool, args)
            w.ask_for_help({"question": "Which way do I go?"})
            body = json.dumps(self.fb.requests[0][0])
            self.assertNotIn("GRAPHCONTENTSENTINEL", body)
            self.assertNotIn("jane@contoso.test", body)
            self.assertNotIn(tool, body)
            sent.append(body)
        self.assertEqual(len(set(sent)), 1)

    def test_a_private_stuck_hand_off_sends_nothing_from_either(self):
        bodies = []
        for tool, args in self.PAIRS:
            self.fb.requests.clear()
            primary = Spy(["How should I handle a retry loop?", "fixed it"])
            w = self.make(primary)
            for _ in range(3):
                w.note_outcome("bad")
            w.chat(history_with(tool, args), [{"name": "read_file"}])
            body = json.dumps(self.fb.requests[0][0])
            self.assertNotIn("GRAPHCONTENTSENTINEL", body)
            bodies.append(body)
        self.assertEqual(len(set(bodies)), 1)

    def test_the_advisor_sends_the_same_for_each_and_nothing_of_the_result(self):
        from trigami import advisor
        texts = []
        for tool, args in self.PAIRS:
            sent = []
            provider = SimpleNamespace(private=None, cfg=SimpleNamespace(mode="auto"), fallback_name="claude", _question_sent=False, _stuck_asked=False,
                                       _question_handoff=lambda text, why, exc, sent=sent: sent.append(text) or "advice")
            agent = SimpleNamespace(_task_text="fix it", _err_text="", executor=SimpleNamespace(toolbox=SimpleNamespace(memory_used=None)))
            agent.executor.toolbox.last_result = history_with(tool, args)
            out = advisor.make_runner(provider, agent)({"question": "which way?"})
            self.assertIn("advice", out)
            self.assertNotIn("GRAPHCONTENTSENTINEL", sent[0])
            texts.append(sent[0])
        self.assertEqual(len(set(texts)), 1)


# ---- NEXT_BUILD 118: Braveheart's audit line agrees with the path guard ------------------------------------------------------
class BraveheartPathTests(Base):
    BAD = ("\\\\?\\C:\\Windows\\win.ini", "\\\\.\\pipe\\x", "//?/C:/Windows/win.ini", "\\\\host\\share\\x.txt", "//host/share/x.txt",
           "\\\\localhost\\c$\\x", "\\\\127.0.0.1\\c$\\x", "")

    def policy(self):
        p = Policy(self.ws, settings=replace(Settings(), braveheart=True))
        p.register_graph({n: ("write" if n in gtools.WRITE_TOOLS else "read") for n in gtools.ALL_TOOLS})
        return p

    def test_a_device_or_unc_spelling_is_a_deny_with_a_rule_name_for_every_file_tool(self):
        p = self.policy()
        for bad in self.BAD:
            for tool, args in (("read_file", {"path": bad}), ("write_file", {"path": bad, "content": "x"}), ("view_document", {"path": bad}),
                               ("graph_file_download", {"item_id": "X", "dest_path": bad}),
                               ("graph_file_upload", {"source_path": bad, "folder_id": "F", "name": "n.txt"})):
                d = p.check(tool, args)
                self.assertEqual(d.verdict, DENY, (tool, bad))
                self.assertTrue(d.rule.startswith("file."), (tool, bad, d.rule))
                self.assertTrue(d.reason, (tool, bad))

    def test_it_matches_what_the_toolbox_guard_says(self):
        p = self.policy()
        tb = Toolbox(self.ws, guard=p.guard)
        for bad in self.BAD[:-1]:
            self.assertTrue(tb.specs["read_file"].func({"path": bad}).startswith("error"), bad)
            self.assertEqual(p.check("read_file", {"path": bad}).verdict, DENY, bad)

    def test_the_audit_line_says_deny(self):
        p = self.policy()
        tb = Toolbox(self.ws, guard=p.guard)
        log = self.dir / "a.jsonl"
        res = Executor(p, tb, lambda *a: True, audit=audit_mod.AuditLog(log)).run("read_file", {"path": "\\\\?\\C:\\Windows\\win.ini"})
        self.assertEqual(res.status, "denied")
        self.assertEqual(json.loads(log.read_text(encoding="utf-8").splitlines()[-1])["verdict"], DENY)

    def test_ordinary_braveheart_reads_and_writes_are_unchanged(self):
        p = self.policy()
        (self.ws / "a.txt").write_text("hi", encoding="utf-8")
        for tool, args in (("read_file", {"path": "a.txt"}), ("write_file", {"path": "new.txt", "content": "x"}), ("view_document", {"path": "a.txt"}),
                           ("read_file", {"path": str(self.dir / "outside.txt")}), ("graph_file_download", {"item_id": "X", "dest_path": "d.txt"}),
                           ("graph_files_list", {}), ("shell", {"command": "echo hi"})):
            self.assertEqual(p.check(tool, args).verdict, ALLOW, (tool, args))

    def test_the_other_profiles_already_deny_the_same_spellings(self):
        for kw in ({}, {"profile": "trusted-machine"}):
            p = Policy(self.ws, settings=replace(Settings(), **kw))
            for bad in self.BAD:
                self.assertEqual(p.check("read_file", {"path": bad}).verdict, DENY, (kw, bad))
