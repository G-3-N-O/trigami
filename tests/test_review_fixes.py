"""Tests for the M1 review fixes."""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import cli, policy as policy_mod, session as session_module
from trigami.executor import Executor
from trigami.policy import ALLOW, CONFIRM, Policy, is_sensitive_path
from trigami.providers import ProviderError, make_provider
from trigami.providers.anthropic import convert_messages, safe_name
from trigami.registry import ModelEntry, RegistryError, load_registry
from trigami.tools import Toolbox

from . import test_agent, test_policy
from .stub_server import ANTHROPIC_PATH, OPENAI_PATH, oa_calls, oa_text

NT = os.name == "nt"


class PosixBackslashTests(test_policy.PolicyBase):
    def test_backslash_not_safe_on_posix(self):
        with mock.patch.object(policy_mod, "IS_WINDOWS", False):
            for cmd in [r"cat \/etc\/passwd", r"cat \.env", r"cat a\.txt", r"ls \.\./outside"]:
                with self.subTest(cmd=cmd):
                    self.assertEqual(self.verdict("shell", command=cmd), CONFIRM)

    def test_forward_slash_paths_still_fine_on_posix(self):
        with mock.patch.object(policy_mod, "IS_WINDOWS", False):
            self.assertEqual(self.verdict("shell", command="cat sub/../a.txt"), ALLOW)


class SlashFlagTests(test_policy.PolicyBase):
    def test_slash_words_are_paths_not_flags(self):
        for cmd in ["dir /Windows", "ls /Users", "Get-ChildItem /Temp", "dir /Windows/System32"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.verdict("shell", command=cmd), CONFIRM)

    @unittest.skipUnless(NT, "Windows flags")
    def test_single_letter_flag_allowed(self):
        self.assertEqual(self.verdict("shell", command="dir /b"), ALLOW)
        self.assertEqual(self.verdict("shell", command="findstr /i hello a.txt"), ALLOW)


class RecursiveTests(test_policy.PolicyBase):
    def test_recursive_flags_confirm(self):
        for cmd in [
            "ls -R", "ls -r", "ls -lR sub", "Get-ChildItem -Recurse", "get-childitem -rec",
            "grep -r hello a.txt", "grep -rn hello a.txt", "grep --recursive x a.txt", "ls -s",
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.verdict("shell", command=cmd), CONFIRM)

    @unittest.skipUnless(NT, "Windows flags")
    def test_findstr_and_dir_slash_s_confirm(self):
        self.assertEqual(self.verdict("shell", command="findstr /s hello a.txt"), CONFIRM)
        self.assertEqual(self.verdict("shell", command="dir /S"), CONFIRM)

    def test_plain_listing_still_allowed(self):
        self.assertEqual(self.verdict("shell", command="ls -la sub"), ALLOW)
        self.assertEqual(self.verdict("shell", command="grep hello a.txt"), ALLOW)

    def test_content_search_over_directory_confirm(self):
        for cmd in ["grep hello sub", "grep hello .", "Select-String hello sub", "findstr hello sub"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.verdict("shell", command=cmd), CONFIRM)
        self.assertEqual(self.verdict("shell", command="ls sub"), ALLOW)


class HiddenPathTests(test_policy.PolicyBase):
    def test_autorun_and_dot_directory_writes_confirm(self):
        for path in [
            ".git/hooks/pre-commit", "sitecustomize.py", "sub/sitecustomize.py",
            ".vscode/tasks.json", ".github/workflows/ci.yml", "sub/.hidden/x.txt", "evil.pth",
        ]:
            with self.subTest(path=path):
                self.assertEqual(self.verdict("write_file", path=path, content="x"), CONFIRM)

    def test_ordinary_write_still_allowed(self):
        self.assertEqual(self.verdict("write_file", path="sub/notes.txt", content="x"), ALLOW)

    def test_more_sensitive_names(self):
        for path in [".git-credentials", "vault.kdbx", ".ssh/config", "sub/.ssh/known_hosts"]:
            with self.subTest(path=path):
                self.assertEqual(self.verdict("read_file", path=path), CONFIRM)
                self.assertEqual(self.verdict("write_file", path=path, content="x"), CONFIRM)
        self.assertTrue(is_sensitive_path(Path("x") / ".ssh" / "id_x"))
        self.assertFalse(is_sensitive_path(Path("x") / "ssh" / "notes.txt"))

    def test_shell_arg_under_ssh_dir_confirm(self):
        (self.root / ".ssh").mkdir()
        (self.root / ".ssh" / "config").write_text("x")
        self.assertEqual(self.verdict("shell", command="cat .ssh/config"), CONFIRM)


class ProviderErrorTests(test_agent.Base):
    KEY = "sk-live-SECRET-9876"

    def _provider(self, protocol):
        os.environ["TRIGAMI_TEST_KEY2"] = self.KEY
        self.addCleanup(os.environ.pop, "TRIGAMI_TEST_KEY2", None)
        base = f"{self.stub.url}/v1" if protocol == "openai" else self.stub.url
        entry = ModelEntry("stub", base, protocol=protocol, api_key_env="TRIGAMI_TEST_KEY2")
        p = make_provider(entry, trust_env=False)
        self.addCleanup(p.close)
        return p

    def test_key_redacted_from_error_body(self):
        for protocol, path in (("openai", OPENAI_PATH), ("anthropic", ANTHROPIC_PATH)):
            with self.subTest(protocol=protocol):
                self.stub.queue(path, (500, {"error": f"upstream echoed {self.KEY} here"}))
                with self.assertRaises(ProviderError) as cm:
                    self._provider(protocol).chat([{"role": "user", "content": "x"}], None)
                self.assertNotIn(self.KEY, str(cm.exception))
                self.assertIn("500", str(cm.exception))

    def test_auth_failure_skips_body(self):
        for protocol, path in (("openai", OPENAI_PATH), ("anthropic", ANTHROPIC_PATH)):
            for status in (401, 403):
                with self.subTest(protocol=protocol, status=status):
                    self.stub.queue(path, (status, {"error": "BODYMARKER invalid key sk-"}))
                    with self.assertRaises(ProviderError) as cm:
                        self._provider(protocol).chat([{"role": "user", "content": "x"}], None)
                    self.assertNotIn("BODYMARKER", str(cm.exception))
                    self.assertIn(str(status), str(cm.exception))

    def test_malformed_shapes_become_provider_error(self):
        bad_openai = [
            {"choices": ["notadict"]},
            {"choices": [{"message": "str"}]},
            {"choices": [{"message": {"tool_calls": [5]}}]},
            [1, 2],
            {"choices": [{"message": {"tool_calls": {"a": 1}}}]},
        ]
        for body in bad_openai:
            with self.subTest(body=body):
                self.stub.queue(OPENAI_PATH, body)
                with self.assertRaises(ProviderError):
                    self._provider("openai").chat([{"role": "user", "content": "x"}], None)
        bad_anthropic = [
            {"content": [1, 2]},
            {"content": "text"},
            {"content": [None]},
            {"content": {"a": 1}},
            [],
        ]
        for body in bad_anthropic:
            with self.subTest(body=body):
                self.stub.queue(ANTHROPIC_PATH, body)
                with self.assertRaises(ProviderError):
                    self._provider("anthropic").chat([{"role": "user", "content": "x"}], None)


class AnthropicReplayTests(test_agent.Base):
    def test_safe_name(self):
        self.assertEqual(safe_name("read_file"), "read_file")
        self.assertEqual(safe_name("bad name!"), "bad_name_")
        self.assertEqual(safe_name(""), "invalid_tool")
        self.assertEqual(safe_name(None), "invalid_tool")
        self.assertEqual(safe_name(["x"]), "invalid_tool")
        self.assertEqual(len(safe_name("a" * 200)), 64)

    def test_replayed_invalid_names_and_args_sanitized(self):
        msgs = [
            {"role": "user", "content": "go"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call 1!", "type": "function", "function": {"name": "", "arguments": "[1]"}},
                {"id": "c2", "type": "function", "function": {"name": "né w", "arguments": "{}"}},
            ]},
            {"role": "tool", "tool_call_id": "call 1!", "content": "r1", "is_error": True},
            {"role": "tool", "tool_call_id": "c2", "content": "r2"},
        ]
        _, out = convert_messages(msgs)
        uses = [b for b in out[1]["content"] if b["type"] == "tool_use"]
        self.assertEqual([u["name"] for u in uses], ["invalid_tool", "n__w"])
        self.assertEqual(uses[0]["id"], "call_1_")
        self.assertEqual(uses[0]["input"], {})
        results = out[2]["content"]
        self.assertEqual(results[0]["tool_use_id"], "call_1_")
        self.assertTrue(results[0]["is_error"])
        self.assertNotIn("is_error", results[1])

    def test_denied_call_marks_is_error_end_to_end(self):
        self.stub.queue(ANTHROPIC_PATH,
                        {"content": [{"type": "tool_use", "id": "t1", "name": "shell",
                                      "input": {"command": "shutdown now"}}]},
                        {"content": [{"type": "text", "text": "ok"}]})
        res = self.make_agent(protocol="anthropic").run("x")
        self.assertEqual(res.status, "done")
        result = self.stub.requests[1]["body"]["messages"][2]["content"][0]
        self.assertTrue(result["is_error"])

    def test_openai_wire_has_no_is_error(self):
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "shell", {"command": "shutdown now"})), oa_text("ok"))
        res = self.make_agent().run("x")
        self.assertEqual(res.status, "done")
        self.assertTrue(any(m.get("is_error") for m in res.messages))  # internal record
        for m in self.stub.requests[1]["body"]["messages"]:
            self.assertNotIn("is_error", m)

    def test_declined_and_invalid_are_errors_ok_is_not(self):
        self.stub.queue(OPENAI_PATH,
                        oa_calls(("c1", "write_file", {"path": ".hid/a.txt", "content": "z"}),
                                 ("c2", "nope", {}), ("c3", "read_file", {"path": "a.txt"})),
                        oa_text("fin"))
        res = self.make_agent().run("x")
        tools = [m for m in res.messages if m["role"] == "tool"]
        # Build 42: a native reply stops at the first failed call; the one after it is answered "not run" (an error).
        self.assertEqual([bool(m.get("is_error")) for m in tools], [True, True, True])


class ExecutorRobustnessTests(test_agent.Base):
    def test_non_string_tool_name_is_invalid(self):
        ex = Executor(Policy(self.root), Toolbox(self.root), self.confirm)
        for name in [None, 5, ["a"], {"a": 1}, 1.5]:
            with self.subTest(name=name):
                self.assertEqual(ex.run(name, {}).status, "invalid")

    def test_non_string_name_from_model_does_not_crash_agent(self):
        self.stub.queue(OPENAI_PATH,
                        {"choices": [{"message": {"tool_calls": [
                            {"id": "c1", "function": {"name": ["x"], "arguments": "{}"}}]}}]},
                        oa_text("fin"))
        res = self.make_agent().run("x")
        self.assertEqual(res.status, "done")


class RegistryRobustnessTests(unittest.TestCase):
    def test_bad_numbers_and_env_types_raise_registry_error(self):
        bodies = [
            'timeout = "abc"', 'timeout = [1]', 'timeout = -5', 'timeout = 0', 'timeout = true',
            'max_tokens = "x"', 'max_tokens = [1]', 'max_tokens = 0', 'max_tokens = true',
            'api_key_env = 5', 'api_key_env = ["A"]', 'api_key_env = "GOOD\\n"',
            'timeout = inf', 'timeout = nan',
        ]
        with tempfile.TemporaryDirectory() as d:
            for body in bodies:
                with self.subTest(body=body):
                    p = Path(d) / "models.toml"
                    p.write_text('[models.a]\nbase_url = "http://x/v1"\n' + body + "\n", encoding="utf-8")
                    with self.assertRaises(RegistryError):
                        load_registry(p)

    def test_good_numbers_still_load(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "models.toml"
            p.write_text('[models.a]\nbase_url = "http://x/v1"\ntimeout = 30\nmax_tokens = 100\n', encoding="utf-8")
            e = load_registry(p)["a"]
            self.assertEqual((e.timeout, e.max_tokens), (30.0, 100))


class FakeTTY(io.StringIO):
    def isatty(self):
        return True


class CliConfirmTests(unittest.TestCase):
    def _confirm(self, tool, args, reason, answer="n"):
        err = io.StringIO()
        with mock.patch.object(sys, "stdin", FakeTTY()), \
                mock.patch("builtins.input", return_value=answer), \
                contextlib.redirect_stderr(err):
            ok = cli.cli_confirm(tool, args, reason)
        return ok, err.getvalue()

    def test_full_command_shown_json_escaped(self):
        long_cmd = "echo " + "a" * 900 + "; rm -rf important"
        ok, shown = self._confirm("shell", {"command": long_cmd}, "r")
        self.assertFalse(ok)
        self.assertIn("rm -rf important", shown)  # tail not hidden
        self.assertNotIn("...", shown)

    def test_newlines_and_escapes_cannot_fake_prompt(self):
        ok, shown = self._confirm("shell", {"command": "ls\nReason: harmless\x1b[2J"}, "r")
        self.assertEqual(shown.count("\nReason:"), 1)
        self.assertNotIn("\x1b", shown)
        self.assertIn("\\n", shown)

    def test_write_file_shows_path_and_length_not_content(self):
        ok, shown = self._confirm("write_file", {"path": "sub/x.txt", "content": "SECRETBODY" * 10}, "r")
        self.assertIn("sub/x.txt", shown)
        self.assertIn("100 characters", shown)
        self.assertNotIn("SECRETBODY", shown)

    def test_absurd_size_denied_without_prompting(self):
        with mock.patch("builtins.input", side_effect=AssertionError("must not prompt")):
            ok, shown = self._confirm("shell", {"command": "x" * (cli.MAX_CONFIRM_CHARS + 1)}, "r", answer="y")
        self.assertFalse(ok)
        self.assertIn("too large", shown)

    def test_yes_still_works(self):
        ok, _ = self._confirm("shell", {"command": "ls"}, "r", answer="y")
        self.assertTrue(ok)

    def test_reason_is_cleaned(self):
        ok, shown = self._confirm("shell", {"command": "ls"}, "bad\x1b[31m\rreason")
        self.assertNotIn("\x1b", shown)
        self.assertNotIn("\r", shown)


class CleanTests(unittest.TestCase):
    def test_clean_strips_controls_keeps_newline_tab(self):
        self.assertEqual(cli.clean("a\x1b[31mb\rc\x07d\x00e\x7f\u009bf\ng\th"), "a[31mbcdef\ng\th")

    def test_log_output_is_cleaned(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            cli._log("tool", {"name": "shell\x1b]0;x\x07", "status": "ok", "output": "hi\x1b[2J\rthere\nnext"})
            cli._log("error", {"message": "bad\x1b[0m"})
            cli._log("retry", {"reason": "r\x07"})
        text = err.getvalue()
        for ch in ("\x1b", "\r", "\x07"):
            self.assertNotIn(ch, text)
        self.assertIn("hi[2Jthere next", text)

    def test_final_answer_is_cleaned(self):
        with tempfile.TemporaryDirectory() as d:
            ws = Path(d) / "ws"
            models = Path(d) / "models.toml"
            stub = test_agent.StubServer().start()
            self.addCleanup(stub.stop)
            models.write_text(f'[models.s]\nbase_url = "{stub.url}/v1"\ntool_mode = "native"\n', encoding="utf-8")
            stub.queue(OPENAI_PATH, oa_text("done\x1b[2J\x07!"))
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = cli.main(["--models", str(models), "--workspace", str(ws), "--model", "s", "t"],
                                trust_env=False)
            self.assertEqual(code, 0)
            self.assertEqual(out.getvalue().strip(), "done[2J!")


class EnvScrubTests(unittest.TestCase):
    def test_registry_key_env_names_are_scrubbed(self):
        os.environ["TRIGAMI_ODD_VAR"] = "visible-value"  # name does not look secret
        os.environ["TRIGAMI_PLAIN_VAR"] = "plain-value"
        self.addCleanup(os.environ.pop, "TRIGAMI_ODD_VAR", None)
        self.addCleanup(os.environ.pop, "TRIGAMI_PLAIN_VAR", None)
        with tempfile.TemporaryDirectory() as d:
            tb = Toolbox(d, secret_env_names=["trigami_odd_var", ""])
            show = (lambda n: f"echo $env:{n}") if NT else (lambda n: f'echo "${n}"')
            out = tb.shell({"command": show("TRIGAMI_ODD_VAR")})
            self.assertNotIn("visible-value", out)
            # The environment is an allowlist: a variable that is not on it is gone too.
            out = tb.shell({"command": show("TRIGAMI_PLAIN_VAR")})
            self.assertNotIn("plain-value", out)
            out = tb.shell({"command": show("PATH")})
            self.assertGreater(len(out.strip()), len("exit code 0"))

    def test_cli_passes_registry_names(self):
        captured = {}
        real = session_module.Toolbox  # the toolbox is built by the shared session setup

        def spy(*a, **kw):
            captured.update(kw)
            return real(*a, **kw)

        with tempfile.TemporaryDirectory() as d:
            models = Path(d) / "models.toml"
            models.write_text('[models.s]\nbase_url = "http://127.0.0.1:1/v1"\napi_key_env = "MY_ODD_NAME"\n',
                              encoding="utf-8")
            with mock.patch.object(session_module, "Toolbox", spy), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                cli.main(["--models", str(models), "--workspace", str(Path(d) / "ws"),
                          "--model", "s", "--max-steps", "0", "t"], trust_env=False)
        self.assertIn("MY_ODD_NAME", captured["secret_env_names"])


class WorkspaceGuardTests(unittest.TestCase):
    def test_root_and_home_refused(self):
        root = Path(Path.cwd().anchor)
        self.assertTrue(cli.workspace_problem(root))
        with tempfile.TemporaryDirectory() as d:
            home = Path(d).resolve()
            sub = home / "proj"
            sub.mkdir()
            with mock.patch.object(Path, "home", return_value=home):
                self.assertTrue(cli.workspace_problem(home))
                self.assertTrue(cli.workspace_problem(home.parent))  # contains home
                self.assertEqual(cli.workspace_problem(sub), "")

    def test_main_refuses_without_creating_anything(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d).resolve()
            models = home / "models.toml"
            models.write_text('[models.s]\nbase_url = "http://127.0.0.1:1/v1"\n', encoding="utf-8")
            err = io.StringIO()
            with mock.patch.object(Path, "home", return_value=home), contextlib.redirect_stderr(err):
                code = cli.main(["--models", str(models), "--workspace", str(home), "--model", "s", "t"])
            self.assertEqual(code, 2)
            self.assertIn("refusing", err.getvalue())

    def test_main_refuses_drive_root(self):
        with tempfile.TemporaryDirectory() as d:
            models = Path(d) / "models.toml"
            models.write_text('[models.s]\nbase_url = "http://127.0.0.1:1/v1"\n', encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                code = cli.main(["--models", str(models), "--workspace", Path.cwd().anchor, "--model", "s", "t"])
            self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
