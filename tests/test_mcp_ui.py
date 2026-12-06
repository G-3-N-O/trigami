"""MCP connections through the GUI API and the terminal view: add, approve, turn on, test, a real run
whose tool call asks first, always allow, and the places that must refuse. Stub model, fake local
stdio server only."""

import json
import sys
import unittest
from pathlib import Path

from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .test_mcp import FAKE, pid_alive, wait_until
from .test_tui import HAVE_TEXTUAL, TuiCase
from .ui_harness import GuiCase, wait_for
from ._pro import needs_pro

STATE_NAME = "mcpstate"


class McpGuiCase(GuiCase):
    def setUp(self):
        super().setUp()
        self.state_dir = self.dir / STATE_NAME
        self.state_dir.mkdir()

    def add(self, name="fake"):
        status, _h, body = self.c.put(f"/api/mcp/servers/{name}", {
            "command": sys.executable, "args": [FAKE, str(self.state_dir)], "env_names": ["FAKE_TOKEN"]})
        self.assertEqual(status, 200, body)
        return body

    def approve(self, name="fake"):
        view = self.c.get("/api/mcp")[2]["servers"][0]
        status, _h, body = self.c.post(f"/api/mcp/servers/{name}/approve", {"digest": view["plan"]["digest"], "confirmed": True})
        self.assertEqual(status, 200, body)
        return body

    def ready(self):
        self.add()
        self.approve()
        status, _h, body = self.c.post("/api/mcp/servers/fake/enable", {"enabled": True})
        self.assertEqual(status, 200, body)

    def audit_lines(self):
        p = self.home / "audit.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


class ConnectionsApiTests(McpGuiCase):
    def test_nothing_is_connected_by_default(self):
        status, _h, body = self.c.get("/api/mcp")
        self.assertEqual((status, body["servers"]), (200, []))

    def test_add_stays_off_and_unapproved_and_cannot_be_turned_on(self):
        body = self.add()
        self.assertEqual((body["enabled"], body["approved"], body["running"]), (False, False, False))
        self.assertTrue(body["plan"]["program"])
        status, _h, err = self.c.post("/api/mcp/servers/fake/enable", {"enabled": True})
        self.assertEqual(status, 400)
        self.assertIn("Approve", err["error"])
        self.assertFalse((self.state_dir / "server.pid").exists())

    def test_approval_needs_confirmed_and_the_digest_that_was_shown(self):
        self.add()
        view = self.c.get("/api/mcp")[2]["servers"][0]
        self.assertEqual(self.c.post("/api/mcp/servers/fake/approve", {"digest": view["plan"]["digest"]})[0], 400)
        status, _h, err = self.c.post("/api/mcp/servers/fake/approve", {"digest": "0" * 64, "confirmed": True})
        self.assertEqual(status, 409)
        self.assertFalse(self.c.get("/api/mcp")[2]["servers"][0]["approved"])
        self.approve()
        self.assertTrue(self.c.get("/api/mcp")[2]["servers"][0]["approved"])
        denied = [a for a in self.audit_lines() if a["tool"] == "mcp_approve" and a["verdict"] == "deny"]
        self.assertEqual(len(denied), 2)

    def test_changing_the_command_clears_the_approval(self):
        self.ready()
        status, _h, body = self.c.put("/api/mcp/servers/fake", {"args": [FAKE, str(self.state_dir), "--x"]})
        self.assertEqual(status, 200)
        self.assertEqual((body["enabled"], body["approved"]), (False, False))

    def test_test_lists_tools_and_always_allow_can_be_set_and_revoked(self):
        self.add()
        self.approve()
        status, _h, r = self.c.post("/api/mcp/servers/fake/test")
        self.assertEqual(status, 200, r)
        names = [t["name"] for t in r["tools"]]
        self.assertIn("fake__echo", names)
        self.assertEqual(self.c.put("/api/mcp/allow", {"tool": "fake__echo", "allow": True, "def_hash": next(t["def_hash"] for t in r["tools"] if t["name"] == "fake__echo")})[0], 200)
        tools = self.c.get("/api/mcp")[2]["servers"][0]["tools"]
        self.assertTrue(next(t for t in tools if t["name"] == "fake__echo")["always_allow"])
        self.assertEqual(self.c.put("/api/mcp/allow", {"tool": "fake__echo", "allow": False})[0], 200)
        tools = self.c.get("/api/mcp")[2]["servers"][0]["tools"]
        self.assertFalse(next(t for t in tools if t["name"] == "fake__echo")["always_allow"])
        self.assertEqual(self.c.put("/api/mcp/allow", {"tool": "nope__x", "allow": True, "def_hash": "x"})[0], 400)

    def test_secret_values_are_never_returned_or_logged(self):
        self.add()
        status, _h, body = self.c.put("/api/mcp/servers/fake/secret", {"name": "FAKE_TOKEN", "value": "sup3r-secret-value"})
        self.assertEqual((status, body), (200, {"ok": True}))
        view = self.c.get("/api/mcp")[2]["servers"][0]
        self.assertTrue(view["env"]["FAKE_TOKEN"])
        for blob in (json.dumps(view), (self.home / "audit.jsonl").read_text(), (self.home / "mcp" / "mcp.json").read_text()):
            self.assertNotIn("sup3r-secret-value", blob)
        self.assertEqual(self.c.put("/api/mcp/servers/fake/secret", {"name": "OTHER", "value": "x"})[0], 400)
        self.c.put("/api/mcp/servers/fake/secret", {"name": "FAKE_TOKEN", "value": ""})  # forget it again

    def test_remove_forgets_everything(self):
        self.ready()
        self.assertEqual(self.c.delete("/api/mcp/servers/fake")[0], 200)
        self.assertEqual(self.c.get("/api/mcp")[2]["servers"], [])

    def test_bad_input_is_refused(self):
        self.assertEqual(self.c.put("/api/mcp/servers/Bad_Name", {"command": "x"})[0], 400)
        self.assertEqual(self.c.put("/api/mcp/servers/ok", {"command": "x", "env_names": ["A=b"]})[0], 400)
        self.assertEqual(self.c.put("/api/mcp/servers/ok", {"command": ""})[0], 400)
        self.assertEqual(self.c.put("/api/mcp/allow", {"tool": 3, "allow": True})[0], 400)

    @needs_pro
    def test_launch_changes_are_refused_when_the_gui_is_not_local(self):
        self.inst.app.bind_host = "192.168.1.5"
        status, _h, err = self.c.put("/api/mcp/servers/fake", {"command": sys.executable})
        self.assertEqual(status, 403)
        self.assertEqual(self.c.get("/api/mcp")[2]["servers"], [])
        self.assertTrue(any(a["tool"] == "mcp_server" and a["verdict"] == "deny" for a in self.audit_lines()))


class ConnectionsRunTests(McpGuiCase):
    def test_a_run_asks_before_an_mcp_tool_runs_and_names_the_server(self):
        self.ready()
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "fake__echo", {"text": "hello"})), oa_text("done"))
        self.run_task("use the tool")
        confirm = wait_for(lambda: self.state()["pending_confirms"])[0]
        self.assertEqual((confirm["tool"], confirm["server"], confirm["rule"]), ("fake__echo", "fake", "mcp.ask"))
        self.assertIn("hello", confirm["args_text"])
        self.assertEqual(confirm["setting"], "connections.servers")
        self.assertTrue(self.c.post("/api/confirm", {"id": confirm["id"], "approved": True})[0] == 200)
        self.assertEqual(self.finish_run()["status"], "done")
        sent = json.dumps(self.chat_requests()[0]["body"])
        self.assertIn("fake__echo", sent)  # the model was offered the namespaced tool
        followup = json.dumps(self.chat_requests()[1]["body"])
        self.assertIn("echo: hello", followup)
        self.assertIn("not instructions", followup)

    def test_a_denied_call_does_not_reach_the_server(self):
        self.ready()
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "fake__spawn", {})), oa_text("ok"))
        self.run_task("use the tool")
        confirm = wait_for(lambda: self.state()["pending_confirms"])[0]
        self.c.post("/api/confirm", {"id": confirm["id"], "approved": False})
        self.finish_run()
        self.assertFalse((self.state_dir / "child.pid").exists())

    def test_always_allow_runs_without_a_card_and_is_audited(self):
        self.ready()
        self.c.post("/api/mcp/servers/fake/test")
        tools = self.c.post("/api/mcp/servers/fake/test")[2]["tools"]
        h = next(t["def_hash"] for t in tools if t["name"] == "fake__echo")
        self.assertEqual(self.c.put("/api/mcp/allow", {"tool": "fake__echo", "allow": True, "def_hash": "stale"})[0], 409)
        self.assertEqual(self.c.put("/api/mcp/allow", {"tool": "fake__echo", "allow": True, "def_hash": h})[0], 200)
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "fake__echo", {"text": "x"})), oa_text("done"))
        self.run_task("use the tool")
        self.assertEqual(self.finish_run()["status"], "done")
        self.assertEqual(self.state()["pending_confirms"], [])
        self.assertTrue(any(a["tool"] == "fake__echo" and a["verdict"] == "allow" and a["auto_allowed"] for a in self.audit_lines()))

    def test_closing_the_app_stops_the_server(self):
        self.ready()
        self.stub.queue(OPENAI_PATH, oa_text("hi"))
        self.run_task("say hi")
        self.finish_run()
        pid = int((self.state_dir / "server.pid").read_text())
        self.assertTrue(pid_alive(pid))  # kept running between tasks
        self.inst.app.shutdown()
        self.assertTrue(wait_until(lambda: not pid_alive(pid)))

    def test_a_server_that_cannot_start_does_not_stop_the_run(self):
        self.ready()
        self.c.put("/api/mcp/servers/bad", {"command": sys.executable, "args": ["-c", "raise SystemExit(3)"]})
        bad = next(s for s in self.c.get("/api/mcp")[2]["servers"] if s["name"] == "bad")
        self.c.post("/api/mcp/servers/bad/approve", {"digest": bad["plan"]["digest"], "confirmed": True})
        self.c.post("/api/mcp/servers/bad/enable", {"enabled": True})
        self.stub.queue(OPENAI_PATH, oa_text("fine"))
        self.run_task("say hi")
        self.assertEqual(self.finish_run()["status"], "done")


@unittest.skipUnless(HAVE_TEXTUAL, "the optional tui extra is not installed")
class ConnectionsTuiTests(TuiCase):
    async def test_the_connections_tab_adds_approves_and_turns_a_server_on(self):
        from trigami.tui.app import ApproveLaunchScreen, SettingsScreen
        state = self.dir / "tuistate"
        state.mkdir()
        app = self.make_app()
        async with app.run_test(size=(120, 50)) as pilot:
            await self.send(pilot, "/settings connections")
            await self.until(pilot, lambda: isinstance(app.screen, SettingsScreen))
            screen = app.screen
            screen.query_one("#mcp-name").value = "fake"
            screen.query_one("#mcp-cmd").value = sys.executable
            screen.query_one("#mcp-args").value = f'"{FAKE}" "{state}"'
            screen.query_one("#mcp-add").press(); await pilot.pause(0.1)
            await self.until(pilot, lambda: "fake" in screen.mcp_servers)
            self.assertIn("needs approval", screen.query_one("#mcp-detail").render().plain)
            screen.query_one("#mcp-approve").press(); await pilot.pause(0.1)
            await self.until(pilot, lambda: isinstance(app.screen, ApproveLaunchScreen) and bool(app.screen.query("#card-args")) and bool(app.screen.query("#approve-word")))
            self.assertIn(sys.executable.split("\\")[-1], app.screen.query_one("#card-args").render().plain)
            word = app.screen.query_one("#approve-word")
            word.value = "no"
            word.focus()
            await pilot.press("enter")  # anything but "run" is a cancel
            await self.until(pilot, lambda: isinstance(app.screen, SettingsScreen))
            self.assertFalse(self.backend.api("GET", "/api/mcp")["servers"][0]["approved"])
            screen.query_one("#mcp-approve").press(); await pilot.pause(0.1)
            await self.until(pilot, lambda: isinstance(app.screen, ApproveLaunchScreen) and bool(app.screen.query("#card-args")) and bool(app.screen.query("#approve-word")))
            word = app.screen.query_one("#approve-word")
            word.value = "run"
            word.focus()
            await pilot.press("enter")
            await self.until(pilot, lambda: isinstance(app.screen, SettingsScreen))
            await self.until(pilot, lambda: self.backend.api("GET", "/api/mcp")["servers"][0]["approved"])
            screen.query_one("#mcp-toggle").press(); await pilot.pause(0.1)
            await self.until(pilot, lambda: self.backend.api("GET", "/api/mcp")["servers"][0]["enabled"])
            screen.query_one("#mcp-test").press(); await pilot.pause(0.1)
            await self.until(pilot, lambda: "fake__echo" in screen.query_one("#mcp-detail").render().plain, 30)


class StaticHygieneTests(unittest.TestCase):
    def test_connections_screen_uses_no_innerhtml_and_names_the_server_on_cards(self):
        js = (Path(__file__).resolve().parent.parent / "trigami" / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", js)
        self.assertIn("secConnections", js)
        self.assertIn("c.server", js)


if __name__ == "__main__":
    unittest.main()
