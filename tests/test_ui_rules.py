"""Decision.rule, Executor.last_decision, Agent cancel and the shared session setup."""

import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import cli, policy as policy_mod, session as session_mod
from trigami.agent import Agent
from trigami.config import ConfigError, RootSpec, Settings
from trigami.executor import Executor
from trigami.guard import HardDeny
from trigami.policy import ALLOW, CONFIRM, DENY, Policy
from trigami.providers import make_provider
from trigami.registry import ModelEntry, load_registry
from trigami.tools import Toolbox

from .stub_server import OPENAI_PATH, StubServer, oa_calls, oa_text


class RuleTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        d = Path(self._tmp.name).resolve()
        self.ws, self.home, self.ro, self.other = d / "ws", d / "home", d / "ro", d / "other"
        for p in (self.ws, self.home, self.ro, self.other):
            p.mkdir()
        (self.ws / "exists.txt").write_text("x")
        (self.ws / ".env").write_text("K=v")
        self.addrs = ["93.184.216.34"]

    def policy(self, **settings):
        def resolver(host, port, proto=0):
            if self.addrs is None:
                raise OSError("no such host")
            return [(2, 1, 6, "", (a, port)) for a in self.addrs]
        s = Settings(roots=(RootSpec(str(self.ws), "rw"), RootSpec(str(self.ro), "ro")), **settings)
        return Policy(self.ws, settings=s, hard_deny=HardDeny.build(self.home), resolver=resolver)

    def check(self, p, tool, **args):
        return p.check(tool, args)

    def test_every_confirm_and_deny_carries_a_rule(self):
        p = self.policy()
        cases = [
            (("read_file", {"path": ".env"}), CONFIRM, "file.sensitive"),
            (("read_file", {"path": str(self.other / "x")}), DENY, "file.outside_roots"),
            (("read_file", {"path": str(self.home / "audit.jsonl")}), DENY, "hard_deny"),
            (("write_file", {"path": "exists.txt", "content": "y"}), CONFIRM, "file.overwrite"),
            (("write_file", {"path": ".env", "content": "y"}), CONFIRM, "file.sensitive"),
            (("write_file", {"path": ".hidden/x.txt", "content": "y"}), CONFIRM, "file.hidden_path"),
            (("write_file", {"path": "sitecustomize.py", "content": "y"}), CONFIRM, "file.autorun"),
            (("write_file", {"path": str(self.other / "x.txt"), "content": "y"}), DENY, "file.outside_roots"),
            (("write_file", {"path": str(self.ro / "x.txt"), "content": "y"}), DENY, "file.read_only_root"),
            (("write_file", {"path": str(self.home / "x.toml"), "content": "y"}), DENY, "hard_deny"),
            (("write_file", {"path": "n.txt", "content": 5}), DENY, "file.bad_args"),
            (("write_file", {"path": "n.txt", "content": "y" * 2_000_000}), DENY, "file.too_large"),
            (("write_file", {"path": ".", "content": "y"}), DENY, "file.is_directory"),
            (("shell", {"command": "python -c pass"}), CONFIRM, "shell.not_allowlisted"),
            (("shell", {"command": "echo \"a\""}), CONFIRM, "shell.unsafe_characters"),
            (("shell", {"command": "ls -9"}), CONFIRM, "shell.unusual_flag"),
            (("shell", {"command": "ls -R"}), CONFIRM, "shell.recursive_flag"),
            (("shell", {"command": f"cat {self.home}/audit.jsonl"}), CONFIRM, "locked.harness_path"),
            (("shell", {"command": f"python {self.other}/x.py"}), CONFIRM, "locked.shell_path"),
            (("shell", {"command": f"rm -r {self.other}"}), CONFIRM, "shell.recursive_delete"),
            (("shell", {"command": "shutdown now"}), DENY, "shell.blocked"),
            (("shell", {"command": ""}), DENY, "shell.bad_command"),
            (("fetch_url", {"url": "http://example.com/"}), ALLOW, ""),
            (("fetch_url", {"url": "ftp://example.com/"}), DENY, "web.bad_scheme"),
            (("fetch_url", {"url": "http://u:p@example.com/"}), DENY, "web.credentials_in_url"),
            (("fetch_url", {"url": "http://example.com/", "method": "POST"}), DENY, "web.methods_off"),
            (("fetch_url", {"url": "http://example.com/", "nope": 1}), DENY, "web.bad_args"),
            (("fetch_url", {"url": "http://example.com/", "method": "TRACE"}), DENY, "web.bad_method"),
            (("nope", {}), DENY, "tool.unknown"),
        ]
        for (tool, args), verdict, rule in cases:
            with self.subTest(tool=tool, args=args if len(str(args)) < 100 else "…"):
                d = p.check(tool, args)
                self.assertEqual((d.verdict, d.rule), (verdict, rule), d.reason)
        self.assertEqual(p.check("read_file", "not a dict").rule, "args.invalid")

    def test_web_and_mode_rules(self):
        self.addrs = ["10.0.0.5"]
        self.assertEqual(self.check(self.policy(), "fetch_url", url="http://nas.local/").rule, "web.private_host")
        self.addrs = ["93.184.216.34"]
        d = self.check(self.policy(web_methods="ask"), "fetch_url", url="http://example.com/", method="POST")
        self.assertEqual((d.verdict, d.rule), (CONFIRM, "web.non_get"))
        d = self.check(self.policy(web="ask"), "fetch_url", url="http://example.com/")
        self.assertEqual((d.verdict, d.rule), (CONFIRM, "web.ask"))
        self.addrs = None
        d = self.check(self.policy(), "fetch_url", url="http://example.com/")
        self.assertEqual((d.verdict, d.rule), (CONFIRM, "web.unresolvable"))
        d = self.check(self.policy(shell="ask"), "shell", command="ls")
        self.assertEqual((d.verdict, d.rule), (CONFIRM, "shell.ask_mode"))
        # An auto-allowed confirm keeps its rule, so the audit trail and the GUI can still name it.
        d = self.check(self.policy(auto_allow=frozenset({"write_file"})), "write_file", path="exists.txt", content="y")
        self.assertEqual((d.verdict, d.auto_allowed, d.rule), (ALLOW, True, "file.overwrite"))

    def test_no_confirm_or_deny_site_forgets_its_rule(self):
        src = Path(policy_mod.__file__).read_text(encoding="utf-8")
        sites = 0
        for m in re.finditer(r"Decision\((CONFIRM|DENY)\b", src):
            depth, i = 1, m.end()
            while depth:
                depth += {"(": 1, ")": -1}.get(src[i], 0)
                i += 1
            sites += 1
            self.assertIn("rule=", src[m.start():i], src[m.start():i])
        self.assertGreater(sites, 30)

    def test_executor_exposes_the_decision_and_old_callbacks_still_work(self):
        p = self.policy()
        seen = []

        def old_style(tool, args, reason):  # the CLI's 3-argument form
            seen.append((tool, reason))
            return False

        ex = Executor(p, Toolbox(self.ws, guard=p.guard, trust_env=False), old_style)
        self.assertIsNone(ex.last_decision)
        ex.run("read_file", {"path": "exists.txt"})  # an unread existing file is refused before any card (build 33)
        res = ex.run("write_file", {"path": "exists.txt", "content": "z"})
        self.assertEqual(res.status, "declined")
        self.assertEqual(seen[0][0], "write_file")
        self.assertEqual(ex.last_decision.rule, "file.overwrite")

        def reads_decision(tool, args, reason):
            seen.append(ex.last_decision.rule)
            return True

        ex.confirm = reads_decision
        self.assertEqual(ex.run("write_file", {"path": "exists.txt", "content": "z"}).status, "ok")
        self.assertEqual(seen[-1], "file.overwrite")
        self.assertEqual(ex.run("shell", {"command": "shutdown now"}).status, "denied")
        self.assertEqual(ex.last_decision.rule, "shell.blocked")


class AgentCancelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = StubServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.stub.stop()

    def setUp(self):
        self.stub.script.clear()
        self.stub.requests.clear()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        (self.root / "a.txt").write_text("hi")

    def agent(self, **kw):
        entry = ModelEntry("stub", f"{self.stub.url}/v1", tool_mode="native", model="m")
        provider = make_provider(entry, trust_env=False)
        self.addCleanup(provider.close)
        ex = Executor(Policy(self.root, hard_deny=HardDeny.build(self.root / "no-home")),
                      Toolbox(self.root, trust_env=False))
        return Agent(provider, ex, tool_mode="native", **kw)

    def test_cancel_before_the_run_makes_no_model_call(self):
        a = self.agent()
        a.cancel()
        res = a.run("task")
        self.assertEqual((res.status, res.steps), ("canceled", 0))
        self.assertEqual(self.stub.requests, [])

    def test_cancel_during_a_run_stops_before_the_tools_and_the_next_call(self):
        events = []
        a = self.agent(on_event=lambda kind, data: events.append(kind))
        real_chat = a.provider.chat

        def chat_then_cancel(*args, **kw):  # the cancel arrives while the model is still answering
            turn = real_chat(*args, **kw)
            a.cancel()
            return turn

        a.provider.chat = chat_then_cancel
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "read_file", {"path": "a.txt"})), oa_text("never asked"))
        res = a.run("task")
        self.assertEqual(res.status, "canceled")
        self.assertEqual(len(self.stub.requests), 1)
        self.assertNotIn("tool", events)  # the tool the model asked for did not run
        self.assertTrue(a.canceled)

    def test_uncanceled_runs_are_unchanged(self):
        self.stub.queue(OPENAI_PATH, oa_text("done"))
        self.assertEqual(self.agent().run("task").status, "done")


class SessionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = StubServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.stub.stop()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name).resolve()
        self.ws, self.home = self.dir / "ws", self.dir / "home"
        self.ws.mkdir()
        self.home.mkdir()
        self.models = self.dir / "models.toml"
        self.models.write_text(f'[models.s]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\n')
        self.reg = load_registry(self.models)

    def open(self, settings=None, **kw):
        s = open_args = dict(entry=self.reg["s"], registry=self.reg, reg_path=self.models, workspace=self.ws,
                             home=self.home, settings=settings or Settings(), confirm=lambda t, a, r: False,
                             trust_env=False)
        s.update(kw)
        sess = session_mod.open_session(**open_args)
        self.addCleanup(sess.close)
        return sess

    def test_safety_checks_live_in_the_shared_setup(self):
        with self.assertRaises(ConfigError):  # config home inside an allowed root
            self.open(Settings(roots=(RootSpec(str(self.dir), "rw"),)))
        with self.assertRaises(ConfigError):  # remote with auto-allow
            self.open(Settings(remote=True, shell="allow-all"))
        banners = []
        sess = self.open(on_banner=banners.append, braveheart=True)
        self.assertTrue(sess.settings.braveheart)
        self.assertEqual(len(banners), 1)
        self.assertTrue(banners[0].braveheart)

    def test_tools_off_removes_specs_but_never_plan(self):
        sess = self.open(tools_off=["shell", "plan", "ghost"])
        self.assertNotIn("shell", sess.toolbox.specs)
        self.assertEqual(sorted(sess.toolbox.specs), ["browse", "decide", "edit_file", "fetch_url", "forget", "make_document", "make_slides", "make_spreadsheet", "read_file", "recall", "remember", "view_document", "view_page", "web_search", "write_file"])
        self.assertEqual(sess.executor.run("shell", {"command": "echo hi"}).kind, "unknown_tool")

    def test_fetch_url_off_also_turns_web_search_off(self):
        sess = self.open(tools_off=["fetch_url"])
        self.assertNotIn("fetch_url", sess.toolbox.specs)
        self.assertNotIn("web_search", sess.toolbox.specs)
        self.assertIn("web_search", self.open().toolbox.specs)

    def test_the_cli_uses_the_shared_setup(self):
        calls = []
        real = cli.open_session

        def spy(**kw):
            calls.append(sorted(kw))
            return real(**kw)

        self.stub.script.clear()
        self.stub.queue(OPENAI_PATH, oa_text("fine"))
        with mock.patch.object(cli, "open_session", spy), mock.patch.dict("os.environ", {"TRIGAMI_HOME": str(self.home)}):
            import contextlib, io
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = cli.main(["--models", str(self.models), "--workspace", str(self.ws), "--model", "s", "go"],
                                trust_env=False)
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertIn("on_banner", calls[0])


if __name__ == "__main__":
    unittest.main()
