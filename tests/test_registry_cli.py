import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from trigami import cli
from trigami.registry import RegistryError, find_registry_path, load_registry

from .stub_server import OPENAI_PATH, StubServer, oa_calls, oa_text

REPO = Path(__file__).resolve().parent.parent


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def write(self, name, text):
        p = self.dir / name
        p.write_text(text, encoding="utf-8")
        return p

    def test_load_toml_and_defaults(self):
        p = self.write("models.toml", '[models.a]\nbase_url = "http://127.0.0.1:1/v1"\n')
        reg = load_registry(p)
        self.assertEqual(reg["a"].tool_mode, "text")  # safe default
        self.assertEqual(reg["a"].protocol, "openai")
        self.assertEqual(reg["a"].model, "a")

    def test_load_json(self):
        p = self.write("models.json", json.dumps({"models": {"b": {
            "base_url": "http://127.0.0.1:1", "protocol": "anthropic", "tool_mode": "native"}}}))
        self.assertEqual(load_registry(p)["b"].protocol, "anthropic")

    def test_rejects_key_in_api_key_env(self):
        p = self.write("models.toml",
                       '[models.a]\nbase_url = "http://x/v1"\napi_key_env = "sk-abc123-def"\n')
        with self.assertRaises(RegistryError):
            load_registry(p)

    def test_rejects_bad_values(self):
        for body in [
            'base_url = "ftp://x"',
            'base_url = "http://x"\ntool_mode = "magic"',
            'base_url = "http://x"\nprotocol = "grpc"',
            'base_url = "http://x"\nsurprise = 1',
        ]:
            with self.subTest(body=body):
                p = self.write("models.toml", f"[models.a]\n{body}\n")
                with self.assertRaises(RegistryError):
                    load_registry(p)

    def test_example_file_is_never_live_config(self):
        with self.assertRaises(RegistryError):
            load_registry(REPO / "models.example.toml")

    def test_missing_registry_is_an_error_pointing_at_example(self):
        old = os.environ.pop("TRIGAMI_MODELS", None)
        self.addCleanup(lambda: old is None or os.environ.__setitem__("TRIGAMI_MODELS", old))
        with self.assertRaises(RegistryError) as cm:
            find_registry_path(None, cwd=self.dir)
        self.assertIn("models.example.toml", str(cm.exception))

    def test_example_file_parses_when_copied(self):
        copy = self.write("models.toml", (REPO / "models.example.toml").read_text(encoding="utf-8"))
        reg = load_registry(copy)
        self.assertEqual(reg["llamacpp"].tool_mode, "text")
        self.assertEqual(reg["llamacpp"].base_url, "http://127.0.0.1:8080/v1")
        self.assertEqual(reg["claude"].api_key_env, "ANTHROPIC_API_KEY")
        self.assertEqual(reg["openai"].api_key_env, "OPENAI_API_KEY")


class CliTests(unittest.TestCase):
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
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.ws = self.dir / "ws"
        self.ws.mkdir()
        (self.ws / "a.txt").write_text("cli file")
        self.models = self.dir / "models.toml"
        self.models.write_text(
            f'[models.stub]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\n'
            f'[models.stubtext]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "text"\n',
            encoding="utf-8",
        )

    def run_cli(self, *argv, confirm=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(
                ["--models", str(self.models), "--workspace", str(self.ws), *argv],
                confirm=confirm or (lambda t, a, r: False),
                trust_env=False,
            )
        return code, out.getvalue(), err.getvalue()

    def test_native_end_to_end(self):
        self.stub.queue(OPENAI_PATH,
                        oa_calls(("c1", "read_file", {"path": "a.txt"})), oa_text("it says cli file"))
        code, out, err = self.run_cli("--model", "stub", "read it")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "it says cli file")
        self.assertIn("read_file", err)

    def test_text_end_to_end(self):
        self.stub.queue(OPENAI_PATH,
                        oa_text('```json\n{"tool": "read_file", "args": {"path": "a.txt"}}\n```'),
                        oa_text("fin"))
        code, out, _ = self.run_cli("--model", "stubtext", "read it")
        self.assertEqual((code, out.strip()), (0, "fin"))

    def test_max_steps_exit_code(self):
        call = oa_calls(("c1", "read_file", {"path": "a.txt"}))
        self.stub.queue(OPENAI_PATH, call, call, call)
        code, out, _ = self.run_cli("--model", "stub", "--max-steps", "2", "loop")
        self.assertEqual(code, 1)
        self.assertIn("step limit", out)

    def test_interactive_confirm_gate_in_cli(self):
        self.stub.queue(OPENAI_PATH,
                        oa_calls(("c1", "write_file", {"path": ".hid/a.txt", "content": "new"})),
                        oa_text("ok"))
        seen = []
        code, _, _ = self.run_cli("--model", "stub", "write", confirm=lambda t, a, r: seen.append(t) or False)
        self.assertEqual(seen, ["write_file"])
        self.assertEqual((self.ws / "a.txt").read_text(), "cli file")

    def test_no_terminal_means_decline(self):
        import sys
        saved = sys.stdin
        sys.stdin = io.StringIO("y\n")  # not a TTY: must not be read as approval
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertFalse(cli.cli_confirm("write_file", {"path": "a"}, "r"))
        finally:
            sys.stdin = saved

    def test_unknown_model_and_missing_args(self):
        self.assertEqual(self.run_cli("--model", "nope", "x")[0], 2)
        self.assertEqual(self.run_cli("--model", "stub")[0], 2)

    def test_list_models_and_version(self):
        code, out, _ = self.run_cli("--list-models")
        self.assertEqual(code, 0)
        self.assertIn("stub", out)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(cli.main(["--version"]), 0)
        self.assertIn("Trigami 2.0.1", buf.getvalue())

    def test_default_workspace_is_repo_workspace(self):
        self.assertEqual(cli.default_workspace(), REPO / "workspace")


if __name__ == "__main__":
    unittest.main()
