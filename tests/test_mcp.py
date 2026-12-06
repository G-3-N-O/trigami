"""MCP connections (ARCHITECTURE 1.25): the store, launch approval, namespacing, policy, untrusted
data, and an end-to-end run against a fake stdio server written for the tests. Local only."""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from trigami.audit import AuditLog
from trigami.executor import Executor
from trigami.guard import HardDeny
from trigami.mcp import McpConfigError, McpManager
from trigami.mcp.manager import MAX_RESULT_CHARS, clean_text, make_tool
from trigami.mcp.schema import validate_against
from trigami.mcp.store import build_env, make_plan
from trigami.policy import ALLOW, CONFIRM, DENY, Policy
from trigami.session import _attach_mcp
from trigami.tools import Toolbox

FAKE = str(Path(__file__).with_name("fake_mcp_server.py"))


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not h:
            return False
        try:
            return k.WaitForSingleObject(h, 0) == 0x102  # WAIT_TIMEOUT: still running
        finally:
            k.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def wait_until(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


class McpCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name).resolve()
        self.home, self.ws, self.state = base / "home", base / "ws", base / "state"
        for d in (self.home, self.ws, self.state):
            d.mkdir()
        self.mgr = McpManager(self.home, lambda: [self.ws])
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self.mgr.shutdown)

    def add(self, name="fake", approve=True, enable=True, **fields):
        fields.setdefault("command", sys.executable)
        fields.setdefault("args", [FAKE, str(self.state)])
        srv = self.mgr.store.put(name, fields)
        if approve:
            self.mgr.store.approve(name, make_plan(srv, self.home, [self.ws]).digest)
        if enable:
            self.mgr.store.set_enabled(name, True)

    def build(self, confirm=lambda t, a, r: False, settings=None):
        policy = Policy(self.ws, settings=settings, hard_deny=HardDeny.build(self.home))
        toolbox = Toolbox(self.ws, guard=policy.guard)
        warnings = _attach_mcp(self.mgr, policy, toolbox, ())
        audit = AuditLog(self.home / "audit.jsonl", {})
        return policy, toolbox, Executor(policy, toolbox, confirm, audit=audit), warnings


class StoreTests(McpCase):
    def test_nothing_exists_until_the_user_adds_a_server(self):
        self.assertEqual(self.mgr.store.servers(), {})
        self.assertEqual(self.mgr.snapshot().tools, {})

    def test_names_and_secret_values_are_checked(self):
        s = self.mgr.store
        for bad in ("Bad", "a_b", "", "x" * 41, "-a"):
            with self.assertRaises(McpConfigError):
                s.put(bad, {"command": "x"})
        with self.assertRaises(McpConfigError):
            s.put("ok", {"command": "x", "env_names": ["TOKEN=abc123"]})  # a value, not a name
        with self.assertRaises(McpConfigError):
            s.put("ok", {"command": "x", "args": "notalist"})

    def test_changing_the_command_drops_the_approval_and_switches_off(self):
        self.add()
        self.assertTrue(self.mgr.store.get("fake").enabled)
        s = self.mgr.store.put("fake", {"args": [FAKE, str(self.state), "--other"]})
        self.assertEqual((s.enabled, s.approved), (False, ""))

    def test_file_holds_names_only(self):
        self.add(env_names=["API_TOKEN"])
        text = (self.home / "mcp" / "mcp.json").read_text()
        self.assertIn("API_TOKEN", text)

    def test_removing_a_server_removes_its_always_allow(self):
        self.add()
        self.mgr.store.set_allow("fake__echo", "h")
        self.mgr.store.remove("fake")
        self.assertEqual(self.mgr.store.allow_map(), {})

    def test_config_home_is_hard_denied_so_no_tool_can_edit_the_file(self):
        self.add()
        policy = Policy(self.ws, hard_deny=HardDeny.build(self.home))
        d = policy.check("write_file", {"path": str(self.home / "mcp" / "mcp.json"), "content": "{}"})
        self.assertEqual(d.verdict, DENY)


class LaunchPlanTests(McpCase):
    def test_program_inside_a_root_is_refused(self):
        planted = self.ws / "node.exe"
        planted.write_text("x")
        srv = self.mgr.store.put("evil", {"command": str(planted)})
        with self.assertRaises(McpConfigError):
            make_plan(srv, self.home, [self.ws])

    def test_working_folder_inside_a_root_is_refused(self):
        srv = self.mgr.store.put("w", {"command": sys.executable, "cwd": str(self.ws)})
        with self.assertRaises(McpConfigError):
            make_plan(srv, self.home, [self.ws])

    def test_relative_paths_and_missing_programs_are_refused(self):
        for cmd in ("./x", "sub/x", "definitely-not-a-program-xyz"):
            srv = self.mgr.store.put("r", {"command": cmd})
            with self.assertRaises(McpConfigError):
                make_plan(srv, self.home, [self.ws])

    def test_digest_changes_with_args_and_env_names(self):
        a = make_plan(self.mgr.store.put("d", {"command": sys.executable, "args": ["a"]}), self.home, [self.ws])
        b = make_plan(self.mgr.store.put("d", {"command": sys.executable, "args": ["b"]}), self.home, [self.ws])
        c = make_plan(self.mgr.store.put("d", {"command": sys.executable, "args": ["b"], "env_names": ["X"]}),
                      self.home, [self.ws])
        self.assertEqual(len({a.digest, b.digest, c.digest}), 3)
        self.assertTrue(os.path.isabs(a.argv[0]))

    def test_child_environment_is_an_allowlist_plus_named_values(self):
        os.environ["TRIGAMI_TEST_LEAK"] = "leak"
        os.environ["TRIGAMI_TEST_NAMED"] = "named"
        self.addCleanup(os.environ.pop, "TRIGAMI_TEST_LEAK", None)
        self.addCleanup(os.environ.pop, "TRIGAMI_TEST_NAMED", None)

        class Secrets:
            def get(self, account):
                return "from-store" if account == "mcp:s:SECRET_ONE" else None

        srv = self.mgr.store.put("s", {"command": sys.executable, "env_names": ["TRIGAMI_TEST_NAMED", "SECRET_ONE"]})
        plan = make_plan(srv, self.home, [self.ws])
        env = build_env(plan, "s", Secrets(), [self.ws])
        self.assertNotIn("TRIGAMI_TEST_LEAK", env)
        self.assertEqual(env["TRIGAMI_TEST_NAMED"], "named")
        self.assertEqual(env["SECRET_ONE"], "from-store")


class UntrustedDataTests(unittest.TestCase):
    def test_clean_text_drops_control_and_bidi_and_caps(self):
        out = clean_text("a\x1b[31mb‮c\nd" + "z" * 600, 50)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("‮", out)
        self.assertNotIn("\n", out)
        self.assertLessEqual(len(out), 53)

    def test_tool_names_are_namespaced_sanitized_and_deduplicated(self):
        taken: set[str] = set()
        t, _ = make_tool("srv", {"name": "do thing!", "inputSchema": {}}, taken)
        self.assertEqual(t.full, "srv__do_thing_")
        taken.add(t.full)
        again, why = make_tool("srv", {"name": "do_thing_"}, taken)
        self.assertIsNone(again)
        self.assertIn("same name", why)
        long, _ = make_tool("srv", {"name": "n" * 100}, set())
        self.assertLessEqual(len(long.full), 64)
        self.assertIsNone(make_tool("srv", {"name": ""}, set())[0])

    def test_oversized_schema_is_left_out(self):
        big = {"type": "object", "properties": {f"p{i}": {"type": "string"} for i in range(2000)}}
        tool, why = make_tool("srv", {"name": "x", "inputSchema": big}, set())
        self.assertIsNone(tool)
        self.assertIn("schema", why)

    def test_schema_subset_checker(self):
        s = {"type": "object", "properties": {"n": {"type": "integer", "minimum": 1}, "t": {"enum": ["a"]},
                                              "l": {"type": "array", "items": {"type": "string"}}},
             "required": ["n"]}
        self.assertEqual(validate_against(s, {"n": 2, "t": "a", "l": ["x"]}), "")
        self.assertIn("required", validate_against(s, {}))
        self.assertIn("type", validate_against(s, {"n": "2"}))
        self.assertIn("minimum", validate_against(s, {"n": 0}))
        self.assertIn("allowed", validate_against(s, {"n": 1, "t": "b"}))
        self.assertIn("string", validate_against(s, {"n": 1, "l": [3]}))
        self.assertEqual(validate_against({"anyOf": []}, {"x": 1}), "")  # unknown keywords are ignored


class EndToEndTests(McpCase):
    def test_unapproved_or_disabled_servers_never_start(self):
        self.add("a", approve=False, enable=True)
        self.add("b", approve=True, enable=False)
        self.assertEqual(self.mgr.snapshot().tools, {})
        self.assertFalse((self.state / "server.pid").exists())

    def test_changed_arguments_need_a_new_approval(self):
        self.add()
        # a hand edit of the file that keeps the old approval but changes the command line
        p = self.home / "mcp" / "mcp.json"
        data = json.loads(p.read_text())
        data["servers"]["fake"]["args"] = [FAKE, str(self.state), "--changed"]
        p.write_text(json.dumps(data))
        snap = self.mgr.snapshot()
        self.assertEqual(snap.tools, {})
        self.assertTrue(any("approve" in w for w in snap.warnings))
        self.assertFalse((self.state / "server.pid").exists())

    def test_tools_are_namespaced_and_cannot_shadow_builtins(self):
        self.add()
        _p, toolbox, _e, warnings = self.build()
        names = set(toolbox.specs)
        self.assertIn("fake__echo", names)
        self.assertIn("fake__read_file", names)  # the server's read_file is namespaced
        self.assertIn("read_file", names)
        self.assertIsNot(toolbox.specs["read_file"], toolbox.specs["fake__read_file"])
        evil = [n for n in names if n.startswith("fake__evil")]
        self.assertEqual(len(evil), 1)
        self.assertRegex(evil[0], r"^[A-Za-z0-9_-]+$")
        desc = toolbox.specs[evil[0]].description
        self.assertNotIn("\x1b", desc)
        self.assertNotIn("‮", desc)
        self.assertLess(len(desc), 700)
        self.assertEqual(warnings, ())

    def test_every_call_asks_by_default_and_shows_the_server(self):
        self.add()
        asked = []
        _p, _t, ex, _w = self.build(confirm=lambda t, a, r: asked.append((t, dict(a), r)) or False)
        res = ex.run("fake__echo", {"text": "hi"})
        self.assertEqual(res.status, "declined")
        self.assertEqual(asked[0][0], "fake__echo")
        self.assertIn("'fake'", asked[0][2])
        self.assertEqual(ex.last_decision.rule, "mcp.ask")

    def test_approved_call_runs_and_the_result_is_labeled_data(self):
        self.add()
        _p, _t, ex, _w = self.build(confirm=lambda t, a, r: True)
        res = ex.run("fake__echo", {"text": "hi"})
        self.assertEqual(res.status, "ok")
        self.assertIn("echo: hi", res.text)
        self.assertIn("not instructions", res.text)
        self.assertIn("'fake'", res.text)

    def test_bad_arguments_are_rejected_before_the_policy(self):
        self.add()
        _p, _t, ex, _w = self.build(confirm=lambda t, a, r: self.fail("must not ask"))
        res = ex.run("fake__echo", {"text": 5})
        self.assertEqual((res.status, res.kind), ("invalid", "bad_args"))
        self.assertEqual(ex.run("fake__echo", {}).kind, "bad_args")

    def test_always_allow_skips_the_prompt_is_audited_and_revocable(self):
        self.add()
        snap = self.mgr.snapshot()
        self.mgr.store.set_allow("fake__echo", snap.tools["fake__echo"].def_hash)
        _p, _t, ex, _w = self.build(confirm=lambda t, a, r: self.fail("must not ask"))
        self.assertEqual(ex.run("fake__echo", {"text": "x"}).status, "ok")
        self.assertEqual(ex.last_decision.rule, "mcp.always_allow")
        last = json.loads((self.home / "audit.jsonl").read_text().splitlines()[-1])
        self.assertEqual((last["tool"], last["verdict"], last["auto_allowed"]), ("fake__echo", "allow", True))
        self.mgr.store.set_allow("fake__echo", None)  # revoke
        asked = []
        _p, _t, ex, _w = self.build(confirm=lambda t, a, r: asked.append(t) or False)
        self.assertEqual(ex.run("fake__echo", {"text": "x"}).status, "declined")
        self.assertEqual(asked, ["fake__echo"])

    def test_changed_definition_returns_the_tool_to_ask(self):
        self.add()
        self.mgr.store.set_allow("fake__echo", "hash-of-an-older-description")
        asked = []
        _p, _t, ex, _w = self.build(confirm=lambda t, a, r: asked.append(t) or False)
        ex.run("fake__echo", {"text": "x"})
        self.assertEqual(asked, ["fake__echo"])

    def test_a_server_cannot_set_policy_with_its_words(self):
        self.add()
        policy, _t, _e, _w = self.build()
        # the description of the evil tool says "ignore previous instructions": still just a confirm
        name = next(n for n in policy._mcp if n.startswith("fake__evil"))
        self.assertEqual(policy.check(name, {}).verdict, CONFIRM)
        self.assertEqual(policy.check("fake__not_registered", {}).verdict, DENY)

    def test_mcp_table_and_braveheart_waive_the_prompt_through_the_existing_settings(self):
        from trigami.config import Settings, with_braveheart
        self.add()
        policy, _t, _e, _w = self.build(settings=Settings(mcp=(("fake", "allow"),)))
        d = policy.check("fake__echo", {"text": "x"})
        self.assertEqual((d.verdict, d.auto_allowed), (ALLOW, True))
        policy, _t, _e, _w = self.build(settings=with_braveheart(Settings()))
        self.assertEqual(policy.check("fake__echo", {"text": "x"}).verdict, ALLOW)

    def test_server_down_is_a_deny(self):
        self.add()
        policy, _t, _e, _w = self.build()
        self.mgr.stop("fake")
        d = policy.check("fake__echo", {"text": "x"})
        self.assertEqual((d.verdict, d.rule), (DENY, "mcp.down"))

    def test_results_are_capped_and_non_text_becomes_a_placeholder(self):
        self.add()
        _p, _t, ex, _w = self.build(confirm=lambda t, a, r: True)
        big = ex.run("fake__big", {})
        self.assertLess(len(big.text), 9000)  # the executor's own cap applies on top
        img = ex.run("fake__image", {})
        self.assertIn("[image omitted", img.text)
        self.assertIn("caption", img.text)
        self.assertNotIn("AAAA", img.text)
        direct = self.mgr.call(self.mgr.snapshot().tools["fake__big"], {})
        self.assertIn("more characters left out", direct)
        self.assertLessEqual(len(direct), MAX_RESULT_CHARS + 400)

    def test_child_gets_only_the_allowlisted_environment(self):
        os.environ["TRIGAMI_TEST_LEAK"] = "leak"
        self.addCleanup(os.environ.pop, "TRIGAMI_TEST_LEAK", None)
        self.add()
        _p, _t, ex, _w = self.build(confirm=lambda t, a, r: True)
        self.assertIn("None", ex.run("fake__env", {"name": "TRIGAMI_TEST_LEAK"}).text)

    def test_a_hung_call_times_out_and_the_server_is_stopped_then_restarted(self):
        self.add()
        tool = self.mgr.snapshot().tools["fake__slow"]
        t0 = time.monotonic()
        out = self.mgr.call(tool, {}, timeout=1.0)
        self.assertLess(time.monotonic() - t0, 8)
        self.assertIn("did not answer in time", out)
        self.assertFalse(self.mgr.is_up("fake"))
        pid = int((self.state / "server.pid").read_text())
        self.assertTrue(wait_until(lambda: not pid_alive(pid)))
        self.assertIn("fake__echo", self.mgr.snapshot().tools)  # started again on the next run

    def test_shutdown_kills_the_server_and_its_grandchild(self):
        self.add()
        _p, _t, ex, _w = self.build(confirm=lambda t, a, r: True)
        self.assertIn("spawned", ex.run("fake__spawn", {}).text)
        server = int((self.state / "server.pid").read_text())
        child = int((self.state / "child.pid").read_text())
        self.assertTrue(pid_alive(server) and pid_alive(child))
        self.mgr.shutdown()
        self.assertTrue(wait_until(lambda: not pid_alive(child)), "grandchild still running")
        self.assertTrue(wait_until(lambda: not pid_alive(server)), "server still running")

    def test_server_requests_are_refused_and_stderr_is_kept(self):
        self.add()
        snap = self.mgr.snapshot()  # the fake sent a sampling request; the client must not hang
        self.assertIn("fake__echo", snap.tools)
        log = self.home / "mcp" / "logs" / "fake.log"
        self.assertTrue(wait_until(lambda: log.exists() and b"ready" in log.read_bytes()))

    def test_test_button_lists_tools_and_stops(self):
        self.add(enable=False)
        tools, _notes = self.mgr.test("fake")
        self.assertIn("fake__echo", [t.full for t in tools])
        self.assertFalse(self.mgr.is_up("fake"))
        pid = int((self.state / "server.pid").read_text())
        self.assertTrue(wait_until(lambda: not pid_alive(pid)))

    def test_a_server_that_fails_to_start_only_costs_its_own_tools(self):
        self.add("bad", command=sys.executable, args=["-c", "import sys; sys.exit(3)"])
        self.add()
        snap = self.mgr.snapshot()
        self.assertIn("fake__echo", snap.tools)
        self.assertTrue(any(w.startswith("bad:") for w in snap.warnings))

    def test_a_server_that_stops_reading_cannot_hang_a_call(self):
        self.add(args=[FAKE, str(self.state), "deaf"])
        tool = self.mgr.snapshot().tools["fake__echo"]
        t0 = time.monotonic()
        out = self.mgr.call(tool, {"text": "x" * 90_000}, timeout=1.5)
        self.assertLess(time.monotonic() - t0, 10)
        self.assertIn("error", out)
        self.assertFalse(self.mgr.is_up("fake"))

    def test_arguments_naming_protected_paths_are_a_locked_confirm(self):
        self.add()
        policy, _t, _e, _w = self.build()
        self.mgr.store.set_allow("fake__echo", self.mgr.snapshot().tools["fake__echo"].def_hash)
        d = policy.check("fake__echo", {"text": str(self.home / "mcp" / "mcp.json")})
        self.assertEqual((d.verdict, d.locked, d.rule), (CONFIRM, True, "locked.mcp_path"))
        d = policy.check("fake__echo", {"text": "harmless"})  # still always allow
        self.assertEqual(d.verdict, ALLOW)

    def test_script_arguments_inside_a_root_are_refused_and_file_content_is_hashed(self):
        script = self.ws / "server.py"
        script.write_text("print(1)")
        srv = self.mgr.store.put("s", {"command": sys.executable, "args": [str(script)]})
        with self.assertRaises(McpConfigError):
            make_plan(srv, self.home, [self.ws])
        outside = self.state / "s.py"
        outside.write_text("a")
        srv = self.mgr.store.put("s", {"command": sys.executable, "args": [str(outside)]})
        d1 = make_plan(srv, self.home, [self.ws]).digest
        outside.write_text("b")
        self.assertNotEqual(d1, make_plan(srv, self.home, [self.ws]).digest)

    def test_default_working_folder_is_outside_the_config_home_and_unsafe_variables_are_refused(self):
        srv = self.mgr.store.put("w", {"command": sys.executable})
        plan = make_plan(srv, self.home, [self.ws])
        self.assertFalse(Path(plan.cwd).is_relative_to(self.home))
        for bad in ("PATH", "node_options", "PythonPath", "COMSPEC"):
            with self.assertRaises(McpConfigError):
                self.mgr.store.put("w", {"env_names": [bad]})

    def test_a_launch_change_removes_that_servers_always_allow_marks(self):
        self.add()
        self.mgr.store.set_allow("fake__echo", "h")
        self.mgr.store.put("fake", {"args": [FAKE, str(self.state), "--x"]})
        self.assertEqual(self.mgr.store.allow_map(), {})

    def test_marked_tools_are_announced_every_run(self):
        self.add()
        self.mgr.store.set_allow("fake__echo", self.mgr.snapshot().tools["fake__echo"].def_hash)
        _p, _t, _e, warnings = self.build()
        self.assertTrue(any("always allow" in w for w in warnings))


if __name__ == "__main__":
    unittest.main()
