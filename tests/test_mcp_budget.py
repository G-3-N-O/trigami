"""Big gateway servers and small models (ARCHITECTURE 1.25): the tool budget, and turning single tools off.

Fake data only; the one stdio server is the test double in fake_mcp_server.py."""

import json
import sys
import unittest
from types import SimpleNamespace

from trigami.mcp import budget as B
from trigami.mcp import McpConfigError
from trigami.mcp.manager import make_tool
from trigami.ui import mcp_api

from .test_mcp import McpCase
from .test_mcp_build41 import Build41Case


def fake_tool(server="srv", name="t", desc="Does a thing.", pad=0):
    schema = {"type": "object", "properties": {"q": {"type": "string", "description": "x" * pad}}}
    tool, why = make_tool(server, {"name": name, "description": desc, "inputSchema": schema}, set())
    assert tool is not None, why
    return tool


def many(n, server="srv", pad=0):
    return [fake_tool(server, f"tool{i}", pad=pad) for i in range(n)]


class BudgetMathTests(unittest.TestCase):
    def test_nothing_enabled_is_zero_and_quiet(self):
        b = B.compute([], (8192, True))
        self.assertEqual((b["tools"], b["tokens"], b["warn"], b["text"]), (0, 0, False, ""))

    def test_tokens_are_chars_over_four_plus_overhead(self):
        t = fake_tool(name="x", desc="d" * 400)
        want = (len(t.full) + 400 + len(json.dumps(t.parameters, separators=(",", ":"))) + 3) // 4 + B.PER_TOOL_OVERHEAD
        self.assertEqual(B.tool_tokens(t), want)
        self.assertEqual(B.compute([t, t], 8192)["tokens"], 2 * want)

    def test_warns_by_tokens_past_ten_percent_of_the_window(self):
        tools = many(3, pad=1100)  # a few hundred tokens each
        one = B.tool_tokens(tools[0])
        window = 3 * one * 8  # the three are about 12.5% of it
        b = B.compute(tools, (window, True))
        self.assertTrue(b["warn"])
        self.assertGreater(b["percent"], 10)
        self.assertEqual(b["context_tokens"], window)
        self.assertTrue(b["text"].startswith(f"Your tool servers add about {b['tokens']:,} tokens per message ("))
        self.assertIn("of this model's memory); turn off tools you don't need.", b["text"])
        self.assertNotIn("assuming", b["text"])
        quiet = B.compute(tools, (3 * one * 12, True))  # about 8%
        self.assertFalse(quiet["warn"])
        self.assertEqual(quiet["text"], "")

    def test_warns_by_count_past_forty_tools_even_with_a_big_window(self):
        b = B.compute(many(40), (200_000, True))
        self.assertFalse(b["warn"])
        b = B.compute(many(41), (200_000, True))
        self.assertTrue(b["warn"])
        self.assertIn("41 tools", b["text"])
        self.assertIn("turn off tools you don't need", b["text"])
        self.assertLess(b["percent"], 10)

    def test_unknown_window_assumes_8192_and_says_so(self):
        b = B.compute(many(41), None)
        self.assertEqual(b["context_tokens"], 8192)
        self.assertIn("assuming 8,192 tokens", b["text"])
        self.assertTrue(b["short"])

    def test_window_comes_from_the_registry_entry(self):
        ollama = SimpleNamespace(protocol="ollama", num_ctx=None, context_window=32768)
        self.assertEqual(B.window_of(ollama), (32768, True))
        ollama_default = SimpleNamespace(protocol="ollama", num_ctx=None, context_window=None)
        self.assertEqual(B.window_of(ollama_default), (8192, True))
        plain = SimpleNamespace(protocol="openai", num_ctx=None, context_window=None)
        self.assertEqual(B.window_of(plain), (8192, False))
        self.assertEqual(B.window_of(SimpleNamespace(protocol="openai", num_ctx=None, context_window=131072)), (131072, True))
        self.assertEqual(B.window_of(None), (8192, False))


class StoreAndSnapshotTests(McpCase):
    def test_store_round_trip_and_the_file_key(self):
        self.add(enable=False)
        s = self.mgr.store
        self.assertEqual(s.disabled_tools("fake"), [])
        self.assertNotIn("disabled_tools", (self.home / "mcp" / "mcp.json").read_text())
        self.assertEqual(s.set_disabled_tools("fake", ["slow", "echo", "echo"]), ["echo", "slow"])
        self.assertEqual(s.disabled_tools("fake"), ["echo", "slow"])
        data = json.loads((self.home / "mcp" / "mcp.json").read_text())
        self.assertEqual(data["disabled_tools"], {"fake": ["echo", "slow"]})
        s.set_disabled_tools("fake", [])
        self.assertEqual(s.disabled_tools("fake"), [])
        self.assertNotIn("disabled_tools", json.loads((self.home / "mcp" / "mcp.json").read_text()))

    def test_store_validation(self):
        self.add(enable=False)
        s = self.mgr.store
        for bad in ("echo", [1], [""], ["x" * 201], None):
            with self.subTest(bad=bad), self.assertRaises(McpConfigError):
                s.set_disabled_tools("fake", bad)
        with self.assertRaises(McpConfigError):
            s.set_disabled_tools("fake", [f"t{i}" for i in range(501)])
        with self.assertRaises(McpConfigError):
            s.set_disabled_tools("nope", ["a"])

    def test_hand_edited_garbage_is_ignored(self):
        self.add(enable=False)
        p = self.home / "mcp" / "mcp.json"
        data = json.loads(p.read_text())
        data["disabled_tools"] = {"fake": ["ok", 5, None], "x": "no", "y": []}
        p.write_text(json.dumps(data))
        self.assertEqual(self.mgr.store.disabled_tools("fake"), ["ok"])

    def test_not_part_of_the_approval_digest(self):
        self.add()
        before = self.mgr.store.get("fake")
        self.mgr.store.set_disabled_tools("fake", ["echo"])
        after = self.mgr.store.get("fake")
        self.assertEqual((after.approved, after.enabled), (before.approved, before.enabled))
        self.assertTrue(after.enabled)

    def test_removing_a_server_forgets_its_entry(self):
        self.add(enable=False)
        self.mgr.store.set_disabled_tools("fake", ["echo"])
        self.mgr.store.remove("fake")
        self.assertEqual(self.mgr.store.disabled_tools("fake"), [])
        self.assertNotIn("disabled_tools", json.loads((self.home / "mcp" / "mcp.json").read_text()))

    def test_other_writes_keep_the_entry(self):
        self.add()
        self.mgr.store.set_disabled_tools("fake", ["echo"])
        self.mgr.store.set_allow("fake__slow", "h")
        self.mgr.store.set_enabled("fake", True)
        self.assertEqual(self.mgr.store.disabled_tools("fake"), ["echo"])

    def test_snapshot_leaves_out_disabled_tools(self):
        self.add()
        self.assertIn("fake__echo", self.mgr.snapshot().tools)
        self.mgr.store.set_disabled_tools("fake", ["echo", "slow"])
        names = set(self.mgr.snapshot().tools)
        self.assertNotIn("fake__echo", names)
        self.assertNotIn("fake__slow", names)
        self.assertIn("fake__big", names)

    def test_a_disabled_tool_called_by_the_model_gets_the_unknown_tool_deny(self):
        self.add()
        self.mgr.store.set_disabled_tools("fake", ["echo"])
        asked = []
        policy, toolbox, ex, _w = self.build(confirm=lambda t, a, r: asked.append(t) or True)
        self.assertNotIn("fake__echo", toolbox.specs)
        self.assertNotIn("fake__echo", policy._mcp)
        self.assertIn("fake__big", policy._mcp)
        res = ex.run("fake__echo", {"text": "hi"})
        self.assertEqual((res.status, res.kind), ("invalid", "unknown_tool"))
        self.assertEqual(asked, [])
        self.assertEqual(policy.check("fake__echo", {"text": "hi"}).verdict, "deny")

    def test_always_allow_mark_stays_but_is_inert_while_off(self):
        self.add()
        tool = self.mgr.snapshot().tools["fake__echo"]
        self.mgr.store.set_allow("fake__echo", tool.def_hash)
        self.mgr.store.set_disabled_tools("fake", ["echo"])
        self.assertEqual(self.mgr.store.allow_map(), {"fake__echo": tool.def_hash})
        _p, toolbox, ex, _w = self.build()
        self.assertEqual(ex.run("fake__echo", {"text": "hi"}).kind, "unknown_tool")
        self.mgr.store.set_disabled_tools("fake", [])
        _p, _t, ex, _w = self.build()
        self.assertEqual(ex.run("fake__echo", {"text": "hi"}).status, "ok")

    def test_budget_counts_only_enabled_tools(self):
        self.add(enable=True)
        self.mgr.snapshot()  # starts the server and lists its tools
        full = self.mgr.budget((8192, True))
        listed = len(self.mgr.listed("fake"))
        self.assertEqual(full["tools"], listed)
        self.mgr.store.set_disabled_tools("fake", ["echo", "slow", "spawn"])
        fewer = self.mgr.budget((8192, True))
        self.assertEqual(fewer["tools"], listed - 3)
        self.assertLess(fewer["tokens"], full["tokens"])

    def test_budget_ignores_servers_that_are_off_or_not_approved(self):
        self.add("a", enable=False)
        self.add("b", approve=False, enable=True)
        self.mgr._listed["a"] = many(5, "a")
        self.mgr._listed["b"] = many(5, "b")
        self.assertEqual(self.mgr.budget(None)["tools"], 0)


class BudgetApiTests(Build41Case):
    def big_window(self, n=65536):
        self.models.write_text(self.models.read_text(encoding="utf-8").replace(
            'model = "stub-model"', f'model = "stub-model"\ncontext_window = {n}', 1), encoding="utf-8")

    def start_server(self, name="gw", tools=()):
        self.put_stdio(name)
        self.approve(name)
        self.c.post(f"/api/mcp/servers/{name}/enable", {"enabled": True})
        self.mgr._listed[name] = list(tools)

    def test_get_mcp_has_the_budget_and_rows_have_enabled(self):
        self.start_server(tools=many(3, "gw"))
        status, _h, body = self.c.get("/api/mcp")
        self.assertEqual(status, 200)
        b = body["budget"]
        self.assertEqual((b["tools"], b["context_tokens"], b["warn"]), (3, 8192, False))
        self.assertEqual(set(b), {"tools", "tokens", "context_tokens", "percent", "warn", "text", "short"})
        self.assertEqual([t["enabled"] for t in body["servers"][0]["tools"]], [True, True, True])

    def test_budget_in_the_state_payload_and_the_warning_text(self):
        self.start_server(tools=many(3, "gw", pad=1100))
        b = self.c.get("/api/state")[2]["mcp_budget"]
        self.assertTrue(b["warn"])  # by size, against the assumed 8,192
        self.assertIn("assuming 8,192 tokens", b["text"])
        self.mgr._listed["gw"] = many(41, "gw")
        self.big_window()
        status, _h, st = self.c.get("/api/state")
        self.assertEqual(status, 200)
        self.assertTrue(st["mcp_budget"]["warn"])  # by count alone
        self.assertIn("41 tools", st["mcp_budget"]["text"])
        self.assertNotIn("assuming", st["mcp_budget"]["text"])
        self.assertIn("turn off tools you don't need", st["mcp_budget"]["short"])

    def test_big_context_window_uses_the_registry(self):
        self.models.write_text(self.models.read_text(encoding="utf-8").replace(
            'model = "stub-model"', 'model = "stub-model"\ncontext_window = 65536', 1), encoding="utf-8")
        self.start_server(tools=many(3, "gw"))
        self.assertEqual(self.c.get("/api/mcp")[2]["budget"]["context_tokens"], 65536)

    def test_put_tools_switches_tools_off_and_lowers_the_budget(self):
        self.big_window()
        self.start_server(tools=many(41, "gw"))
        self.assertTrue(self.c.get("/api/mcp")[2]["budget"]["warn"])
        off = [f"tool{i}" for i in range(5)]
        status, _h, body = self.c.put("/api/mcp/servers/gw/tools", {"disabled": off})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["budget"]["tools"], 36)
        self.assertFalse(body["budget"]["warn"])
        rows = {t["tool"]: t["enabled"] for t in body["tools"]}
        self.assertEqual([n for n, on in rows.items() if not on], off)
        self.assertEqual(self.mgr.store.disabled_tools("gw"), sorted(off))
        self.assertEqual(self.view("gw")["tools"][0]["enabled"], False)
        status, _h, body = self.c.put("/api/mcp/servers/gw/tools", {"disabled": []})
        self.assertEqual((status, body["budget"]["tools"]), (200, 41))

    def test_put_tools_validates(self):
        self.start_server(tools=many(3, "gw"))
        put = lambda body, name="gw": self.c.put(f"/api/mcp/servers/{name}/tools", body)
        self.assertEqual(put({"disabled": ["nope"]})[0], 400)  # not a tool it listed
        self.assertEqual(put({"disabled": "tool0"})[0], 400)
        self.assertEqual(put({"disabled": [3]})[0], 400)
        self.assertEqual(put({"disabled": [""]})[0], 400)
        self.assertEqual(put({"disabled": ["x" * 300]})[0], 400)
        self.assertEqual(put({"disabled": [f"tool{i}" for i in range(501)]})[0], 400)
        self.assertEqual(put({})[0], 400)
        self.assertEqual(put({"disabled": []}, "nosuch")[0], 404)
        self.assertEqual(self.mgr.store.disabled_tools("gw"), [])

    def test_a_stale_name_that_is_already_off_can_still_be_cleared(self):
        self.start_server(tools=many(2, "gw"))
        self.mgr.store.set_disabled_tools("gw", ["gone", "tool0"])
        self.assertEqual(self.c.put("/api/mcp/servers/gw/tools", {"disabled": ["tool0"]})[0], 200)
        self.assertEqual(self.mgr.store.disabled_tools("gw"), ["tool0"])

    def test_put_tools_is_local_only_and_audited_with_counts(self):
        self.start_server(tools=many(3, "gw"))
        self.make_remote_gui()
        status, _h, body = self.c.put("/api/mcp/servers/gw/tools", {"disabled": ["tool0"]})
        self.assertEqual(status, 403, body)
        self.assertEqual(self.mgr.store.disabled_tools("gw"), [])
        self.inst.app.bind_host = "127.0.0.1"
        self.assertEqual(self.c.put("/api/mcp/servers/gw/tools", {"disabled": ["tool0", "tool1"]})[0], 200)
        rec = [r for r in self.audit_lines() if r.get("tool") == "mcp_tools" and r.get("verdict") == "allow"][-1]
        self.assertEqual(rec["args"]["off"], 2)
        self.assertEqual(rec["args"]["listed"], 3)
        self.assertNotIn("tool0", json.dumps(rec))  # counts only, no names

    def test_removing_the_server_forgets_the_entry(self):
        self.start_server(tools=many(2, "gw"))
        self.c.put("/api/mcp/servers/gw/tools", {"disabled": ["tool0"]})
        self.assertEqual(self.c.delete("/api/mcp/servers/gw")[0], 200)
        self.assertNotIn("disabled_tools", self.mcp_json())


if __name__ == "__main__":
    unittest.main()
