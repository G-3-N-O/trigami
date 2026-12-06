"""Build 41 in the terminal view: popular servers, paste, Claude Desktop, remote servers, secrets, log, runner install.

Real GUI backend through the headless TUI (like ConnectionsTuiTests). Fake secret values only; the OS secret store is
replaced by an in-memory one."""

import json
import unittest
from pathlib import Path
from unittest import mock

from trigami.ui import mcp_api

from .test_mcp_build41 import MemSecrets
from .test_tui import HAVE_TEXTUAL, TuiCase

SECRET = "FAKE-SECRET-VALUE-123"
SNIPPET = json.dumps({"mcpServers": {"files": {"command": "npx", "args": ["-y", "@x/server-thing@1.0.0"],
                                               "env": {"FAKE_TOKEN": SECRET, "OTHER_KEY": ""}}}})


def everything_shown(screen) -> str:
    """Every piece of text any widget on the screen currently holds."""
    from textual.widgets import Input, OptionList, Static, TextArea
    out = []
    for w in screen.query("*"):
        if isinstance(w, Static):
            out.append(str(w.render()))
        elif isinstance(w, Input):
            out.append(w.value + " " + (w.placeholder or ""))
        elif isinstance(w, TextArea):
            out.append(w.text)
        elif isinstance(w, OptionList):
            out.extend(str(w.get_option_at_index(i).prompt) for i in range(w.option_count))
    return "\n".join(out)


@unittest.skipUnless(HAVE_TEXTUAL, "the optional tui extra is not installed")
class Build41TuiTests(TuiCase):
    async def open_connections(self, pilot):
        from trigami.tui.app import SettingsScreen
        self.secrets = MemSecrets()
        mcp_api.manager(self.backend.app).secrets = self.secrets
        await self.send(pilot, "/settings connections")
        await self.until(pilot, lambda: isinstance(pilot.app.screen, SettingsScreen) and hasattr(pilot.app.screen, "mcp_cands")
                         and bool(pilot.app.screen.query("#mcp-budget")))  # mounted, not just pushed (a loaded machine is slow here)
        await pilot.pause(0.1)
        return pilot.app.screen

    async def press(self, pilot, screen, bid):
        screen.query_one("#" + bid).press()
        await pilot.pause(0.15)

    def servers(self):
        return {s["name"]: s for s in self.backend.api("GET", "/api/mcp")["servers"]}

    async def test_paste_reads_adds_clears_and_never_shows_a_value(self):
        from textual.widgets import Input, TextArea
        app = self.make_app()
        async with app.run_test(size=(80, 24)) as pilot:
            screen = await self.open_connections(pilot)
            screen.query_one("#mcp-paste-text", TextArea).text = SNIPPET
            await self.press(pilot, screen, "mcp-paste-read")
            await self.until(pilot, lambda: "1. files" in screen.query_one("#mcp-paste-cands").render().plain)
            shown = screen.query_one("#mcp-paste-cands").render().plain
            self.assertIn("1. files", shown)
            self.assertIn("FAKE_TOKEN: value found: will be saved to the secret store", shown)
            self.assertIn("OTHER_KEY: no value yet", shown)
            screen.query_one("#mcp-paste-picks", Input).value = "7"
            await self.press(pilot, screen, "mcp-paste-add")
            self.assertIn("no number 7", screen.query_one("#mcp-msg").render().plain)
            self.assertNotIn("files", self.servers())
            screen.query_one("#mcp-paste-picks", Input).value = "1"
            await self.press(pilot, screen, "mcp-paste-add")
            await self.until(pilot, lambda: "files" in self.servers())
            self.assertEqual(screen.query_one("#mcp-paste-text", TextArea).text, "")
            self.assertEqual(self.secrets.data, {"mcp:files:FAKE_TOKEN": SECRET})
            self.assertIn("Added files", screen.query_one("#mcp-paste-cands").render().plain)
            self.assertNotIn(SECRET, everything_shown(screen))
            self.assertIn("Secrets: set", screen.query_one("#mcp-detail").render().plain)
            self.assertIn("Secrets: not set", screen.query_one("#mcp-detail").render().plain)

    async def test_claude_desktop_numbered_list_and_import(self):
        from textual.widgets import Input
        from trigami.mcp import paste
        app = self.make_app()
        found = (Path("claude_desktop_config.json"), paste.parse_snippet(SNIPPET))
        with mock.patch.object(paste, "read_claude_desktop", return_value=found):
            async with app.run_test(size=(80, 24)) as pilot:
                screen = await self.open_connections(pilot)
                await self.press(pilot, screen, "mcp-desk-read")
                await self.until(pilot, lambda: "1. files" in screen.query_one("#mcp-desk-cands").render().plain)
                screen.query_one("#mcp-desk-picks", Input).value = "all"
                await self.press(pilot, screen, "mcp-desk-add")
                await self.until(pilot, lambda: "files" in self.servers())
                self.assertEqual(self.secrets.data, {"mcp:files:FAKE_TOKEN": SECRET})
                self.assertNotIn(SECRET, everything_shown(screen))

    async def test_popular_servers_search_and_add_with_a_typed_path_and_a_hidden_secret(self):
        from textual.widgets import Input, OptionList
        app = self.make_app()
        async with app.run_test(size=(80, 24)) as pilot:
            screen = await self.open_connections(pilot)
            self.assertGreaterEqual(screen.query_one("#mcp-cat-list", OptionList).option_count, 5)
            screen.query_one("#mcp-cat-search", Input).value = "github"
            await self.until(pilot, lambda: screen.query_one("#mcp-cat-list", OptionList).option_count == 1)
            self.assertEqual(screen.query_one("#mcp-cat-list", OptionList).option_count, 1)
            self.assertEqual(screen.mcp_cat_pick, "github")
            detail = screen.query_one("#mcp-cat-detail").render().plain
            self.assertIn("Safety:", detail)
            box = screen.query_one("#mcp-cat-in1", Input)
            self.assertTrue(box.display and box.password)
            self.assertFalse(screen.query_one("#mcp-cat-in2", Input).display)
            box.value = SECRET
            await self.press(pilot, screen, "mcp-cat-add")
            await self.until(pilot, lambda: "github" in self.servers())
            self.assertEqual(list(self.secrets.data.values()), ["Bearer " + SECRET])
            self.assertFalse(self.servers()["github"]["approved"])
            self.assertEqual(box.value, "")
            self.assertNotIn(SECRET, everything_shown(screen))
            # a folder entry shows a plain (not hidden) box, and a bad path is reported, not added
            screen.query_one("#mcp-cat-search", Input).value = "documents"
            await self.until(pilot, lambda: screen.mcp_cat_pick not in ("", "github") and not screen.query_one("#mcp-cat-in1", Input).password)
            fbox = screen.query_one("#mcp-cat-in1", Input)
            self.assertFalse(fbox.password)
            fbox.value = str(self.dir / "no-such-folder")
            await self.press(pilot, screen, "mcp-cat-add")
            self.assertNotIn("filesystem", self.servers())
            self.assertTrue(screen.query_one("#mcp-msg").render().plain.strip())
            fbox.value = str(self.ws)
            await self.press(pilot, screen, "mcp-cat-add")
            await self.until(pilot, lambda: "filesystem" in self.servers())

    async def test_remote_server_secret_for_a_header_name_and_log(self):
        from textual.widgets import Input
        app = self.make_app()
        async with app.run_test(size=(80, 24)) as pilot:
            screen = await self.open_connections(pilot)
            screen.query_one("#mcp-r-name", Input).value = "remote"
            screen.query_one("#mcp-r-url", Input).value = "https://example.com/mcp"
            screen.query_one("#mcp-r-headers", Input).value = "Authorization"
            await self.press(pilot, screen, "mcp-r-add")
            await self.until(pilot, lambda: "remote" in self.servers())
            detail = screen.query_one("#mcp-detail").render().plain
            self.assertIn("Address: https://example.com/mcp", detail)
            self.assertIn("Header Authorization  Secrets: not set", detail)
            name_box, value_box = screen.query_one("#mcp-secret-name", Input), screen.query_one("#mcp-secret-value", Input)
            self.assertTrue(value_box.password)
            self.assertEqual(name_box.value, "Authorization")
            value_box.value = "Bearer " + SECRET
            await self.press(pilot, screen, "mcp-secret-set")
            await self.until(pilot, lambda: self.secrets.data == {"mcp:remote:hdr:authorization": "Bearer " + SECRET}
                             and value_box.value == "" and "Header Authorization  Secrets: set" in screen.query_one("#mcp-detail").render().plain)
            self.assertEqual(self.secrets.data, {"mcp:remote:hdr:authorization": "Bearer " + SECRET})
            self.assertEqual(value_box.value, "")
            self.assertIn("Header Authorization  Secrets: set", screen.query_one("#mcp-detail").render().plain)
            await self.press(pilot, screen, "mcp-log")
            await self.until(pilot, lambda: "Log (secrets hidden):" in screen.query_one("#mcp-detail").render().plain)
            self.assertIn("Log (secrets hidden):", screen.query_one("#mcp-detail").render().plain)
            self.assertNotIn(SECRET, everything_shown(screen))

    async def test_install_button_needs_a_second_press_then_polls_to_the_message(self):
        app = self.make_app()
        async with app.run_test(size=(80, 24)) as pilot:
            screen = await self.open_connections(pilot)
            self.backend.api("PUT", "/api/mcp/servers/needs-node", {"command": "npx", "args": ["-y", "@x/y@1.0.0"]})
            screen.refresh_mcp()
            screen.mcp_pick = "needs-node"
            screen.mcp_servers["needs-node"]["fix"] = {"tool": "node", "label": "Node.js", "can_install": True,
                                                       "text": "This server needs Node.js, which is not installed on this PC.",
                                                       "url": "https://nodejs.org"}
            screen.show_mcp()
            # refresh_mcp refills the list; the list's own "highlighted" message can still be on its way (slow on a loaded machine)
            # and would re-pick a server and reset the one-press-more state, so let those messages land first, then pick again
            await pilot.pause(0.5)
            await self.until(pilot, lambda: (screen.mcp_pick == "needs-node") or not pilot.app.screen.query("#mcp-list"))
            screen.mcp_pick = "needs-node"
            screen.show_mcp()
            await pilot.pause()
            btn = screen.query_one("#mcp-install")
            self.assertTrue(btn.display)
            self.assertEqual(str(btn.label), "Install Node.js")
            with mock.patch.object(mcp_api, "post_install_runner", return_value=(200, {"state": "running"})) as post, \
                    mock.patch.object(mcp_api, "get_install_runner",
                                      return_value=(200, {"state": "done", "message": "Installed. You can add the server again.",
                                                          "lines": []})):
                await self.press(pilot, screen, "mcp-install")
                post.assert_not_called()
                await self.until(pilot, lambda: str(btn.label) == "Press again to install Node.js")
                self.assertEqual(str(btn.label), "Press again to install Node.js")
                await self.press(pilot, screen, "mcp-install")
                await self.until(pilot, lambda: post.called)  # the press is handled on the app's own time, slower on a loaded machine
                post.assert_called_once()
                self.assertEqual(post.call_args.args[2], {"tool": "node", "confirmed": True})
                await self.until(pilot, lambda: "Installed." in screen.query_one("#mcp-msg").render().plain)
                self.assertIsNone(screen.mcp_timer)

    async def test_tools_can_be_turned_off_and_the_budget_warning_shows(self):
        import sys
        from textual.widgets import Input
        from trigami.mcp.manager import make_tool
        app = self.make_app()
        async with app.run_test(size=(100, 30)) as pilot:
            screen = await self.open_connections(pilot)
            api = self.backend.api
            api("PUT", "/api/mcp/servers/gw", {"command": sys.executable, "args": ["-c", "pass"], "create": True})
            digest = api("GET", "/api/mcp")["servers"][0]["plan"]["digest"]
            api("POST", "/api/mcp/servers/gw/approve", {"digest": digest, "confirmed": True})
            api("POST", "/api/mcp/servers/gw/enable", {"enabled": True})
            mgr = mcp_api.manager(self.backend.app)
            mgr._listed["gw"] = [make_tool("gw", {"name": f"t{i}", "description": "Does a thing.",
                                                  "inputSchema": {"type": "object", "properties": {}}}, set())[0]
                                 for i in range(45)]
            screen.refresh_mcp()
            screen.mcp_pick = "gw"
            screen.show_mcp()
            self.assertIn("Tools on: 45 of 45", screen.query_one("#mcp-detail").render().plain)
            self.assertIn("turn off tools you don't need", screen.query_one("#mcp-budget").render().plain)
            screen.query_one("#mcp-off", Input).value = "t1, gw__t2"
            await self.press(pilot, screen, "mcp-off-set")
            await self.until(pilot, lambda: mgr.store.disabled_tools("gw") == ["t1", "t2"])
            shown = screen.query_one("#mcp-detail").render().plain
            self.assertIn("Tools on: 43 of 45", shown)
            self.assertIn("Off: t1, t2", shown)
            self.assertIn("[OFF]", shown)
            self.assertIn("2 tool(s) turned off for gw", screen.query_one("#mcp-msg").render().plain)
            screen.query_one("#mcp-off", Input).value = "nope"
            await self.press(pilot, screen, "mcp-off-set")
            self.assertEqual(mgr.store.disabled_tools("gw"), ["t1", "t2"])
            await self.until(pilot, lambda: "pick from the tools it listed" in screen.query_one("#mcp-msg").render().plain)  # the press answers on a worker thread
            app.refresh_status()
            self.assertIn("tools use", pilot.app.screen_stack[0].query_one("#status").render().plain)


if __name__ == "__main__":
    unittest.main()
