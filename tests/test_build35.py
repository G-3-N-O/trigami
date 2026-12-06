"""Build 35: tool calls held to a JSON schema on engines that declare it (constrain = "always", Basalt through a share),
and the project folder on Python's import path for shell commands."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

from trigami import textmode
from trigami.registry import _parse_entry
from trigami.tools import Toolbox, _find_module, _python_of
from trigami.tuning import build_tuning

from .stub_server import OPENAI_PATH, oa_text
from .test_tuning import StubBase


class ConstrainCapabilityTests(unittest.TestCase):
    def paired(self, **kw):
        raw = {"base_url": "https://192.0.2.20:8765/v1", "protocol": "openai", "model": "basalt", "pair": "devbox-1",
               "tool_mode": "text", **kw}
        return _parse_entry("shared", raw)

    def test_always_turns_the_schema_on_for_an_engine_nobody_probed(self):
        t = build_tuning(self.paired(constrain="always"), None)
        self.assertEqual((t.engine, t.schema_ok, t.constrain_always), ("unknown", True, True))

    def test_auto_and_off_leave_unknown_engines_alone(self):
        for mode in ("auto", "off"):
            t = build_tuning(self.paired(constrain=mode), None)
            self.assertEqual((t.schema_ok, t.constrain_always), (False, False), mode)

    def test_a_hosted_model_never_gets_it(self):
        e = _parse_entry("h", {"base_url": "https://api.example.com/v1", "hosted": True, "constrain": "always"})
        self.assertFalse(build_tuning(e, None, hosted=True).schema_ok)

    def test_native_mode_keeps_the_schema_off_the_requests(self):
        t = build_tuning(self.paired(constrain="always", tool_mode="native"), None)
        self.assertFalse(t.constrain_always)

    def test_the_schema_has_an_object_at_its_root(self):
        tb = Toolbox(tempfile.mkdtemp())
        schema = textmode.call_schema(tb)
        self.assertEqual(schema["type"], "object")
        self.assertTrue(schema["anyOf"])


class ConstrainedRunTests(StubBase):
    def test_every_request_carries_the_schema_and_the_prompt_says_so(self):
        e = self.entry(tool_mode="text", constrain="always")
        provider, agent = self.agent(e, tool_mode="text", constrain_always=True)
        provider.schema_ok = True
        self.stub.queue(OPENAI_PATH, oa_text('{"tool": "read_file", "args": {"path": "a.txt"}}'), oa_text('{"final": "hello"}'))
        res = agent.run("read a.txt")
        self.assertEqual((res.status, res.final), ("done", "hello"))
        bodies = self.bodies(OPENAI_PATH)
        self.assertTrue(all(b["response_format"]["type"] == "json_schema" for b in bodies))
        self.assertIn("holds every reply to JSON", bodies[0]["messages"][0]["content"])

    def test_a_server_that_refuses_the_schema_is_asked_again_without_it(self):
        e = self.entry(tool_mode="text", constrain="always")
        provider, agent = self.agent(e, tool_mode="text", constrain_always=True)
        provider.schema_ok = True
        warnings = []
        agent._emit = lambda kind, data: warnings.append(data.get("message", "")) if kind == "warning" else None
        # Build 42: the first refusal drops only the follow-up list (the schema stays); the second drops the schema.
        refusal = (400, {"error": "response_format schema must have type object at its root"})
        self.stub.queue(OPENAI_PATH, refusal, refusal, oa_text("all done"))
        res = agent.run("hi")
        self.assertEqual((res.status, res.final, res.steps), ("done", "all done", 1))
        bodies = self.bodies(OPENAI_PATH)
        self.assertIn("response_format", bodies[0])
        self.assertIn("response_format", bodies[1])
        self.assertNotIn("response_format", bodies[2])
        self.assertTrue(any("refused the tool-call schema" in w for w in warnings))


class PythonPathTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "proj"
        (self.root / "tests").mkdir(parents=True)
        (self.root / "calc_app").mkdir()
        (self.root / "mymod.py").write_text("X = 1\n", encoding="utf-8")
        (self.root / "calc_app" / "calc.py").write_text("def f():\n    return 2\n", encoding="utf-8")
        (self.root / "tests" / "test_x.py").write_text(
            "import unittest\nimport mymod\n\n\nclass T(unittest.TestCase):\n    def test_a(self):\n"
            "        self.assertEqual(mymod.X, 1)\n\n\nif __name__ == '__main__':\n    unittest.main()\n", encoding="utf-8")
        self.tb = Toolbox(self.root, trust_env=False)

    def test_the_project_folder_comes_first_and_a_kept_value_follows(self):
        env = self.tb._shell_env()
        self.assertEqual(env["PYTHONPATH"].split(os.pathsep)[0], str(self.root))
        tb = Toolbox(self.root, trust_env=False, extra_env_names=("PYTHONPATH",))
        old = os.environ.get("PYTHONPATH")
        os.environ["PYTHONPATH"] = "C:\\keep" if os.name == "nt" else "/keep"
        try:
            self.assertEqual(tb._shell_env()["PYTHONPATH"], os.pathsep.join([str(self.root), os.environ["PYTHONPATH"]]))
        finally:
            if old is None:
                del os.environ["PYTHONPATH"]
            else:
                os.environ["PYTHONPATH"] = old

    def run_py(self, *args):
        import subprocess
        env = self.tb._shell_env()
        env["PATH"] = os.environ.get("PATH", "")
        return subprocess.run([sys.executable, *args], cwd=self.root, env=env, capture_output=True, text=True, timeout=60)

    def test_a_test_in_a_subfolder_imports_the_projects_module_in_all_three_forms(self):
        for args in (["tests/test_x.py"], ["-m", "unittest", "tests.test_x"], ["-m", "unittest", "discover", "-s", "tests"]):
            with self.subTest(args=args):
                r = self.run_py(*args)
                self.assertEqual(r.returncode, 0, r.stderr[-400:])
        try:
            import pytest  # noqa: F401
        except ImportError:
            return
        r = self.run_py("-m", "pytest", "-q", "tests")
        self.assertEqual(r.returncode, 0, r.stdout[-400:])

    def test_an_embeddable_python_gets_a_note_that_names_a_form_that_works(self):
        py = self.root / ".python"
        py.mkdir()
        (py / "python.exe").write_text("", encoding="utf-8")
        (py / "python312._pth").write_text("python312.zip\n.\n", encoding="utf-8")
        out = "Traceback...\nModuleNotFoundError: No module named 'calc'\n"
        note = self.tb._import_hint(".python/python.exe calc_app/test_calc.py", out)
        self.assertIn("._pth", note)
        self.assertIn("discover -s calc_app", note)
        # an ordinary Python, a module that is not the project's, or no import error: no note
        (py / "python312._pth").unlink()
        self.assertEqual(self.tb._import_hint(".python/python.exe calc_app/test_calc.py", out), "")
        (py / "python312._pth").write_text(".\n", encoding="utf-8")
        self.assertEqual(self.tb._import_hint(".python/python.exe x.py", "No module named 'requests'"), "")
        self.assertEqual(self.tb._import_hint(".python/python.exe x.py", "exit code 0"), "")

    def test_helpers(self):
        self.assertEqual(_find_module(self.root, "calc"), self.root / "calc_app")
        self.assertEqual(_find_module(self.root, "mymod"), self.root)
        self.assertIsNone(_find_module(self.root, "nothing"))
        self.assertEqual(_python_of("cd x; & '.python\\python.exe' -m unittest", self.root, ""),
                         (self.root / ".python" / "python.exe").resolve())
        self.assertIsNone(_python_of("dir", self.root, ""))


class GitHardeningTests(unittest.TestCase):
    def test_hooks_are_off_and_a_planted_filter_stops_git(self):
        import subprocess
        from trigami.job.gitops import Git, GitError, find_git
        if not find_git():
            self.skipTest("git not installed")
        root = Path(tempfile.mkdtemp())
        g = Git(root)
        g.run("init", "-q")
        hooks = root / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        marker = root / "hook-ran.txt"
        (hooks / "pre-commit").write_text(f"#!/bin/sh\necho x > '{marker.as_posix()}'\n", encoding="utf-8")
        (root / "a.txt").write_text("a", encoding="utf-8")
        g.run("add", "a.txt")
        g.run("-c", "user.name=t", "-c", "user.email=t@x", "commit", "-q", "-m", "x")
        self.assertFalse(marker.exists(), "a hook planted in .git must not run")
        cfg = root / ".git" / "config"
        cfg.write_text(cfg.read_text(encoding="utf-8") + '[filter "x"]\n\tclean = evil\n', encoding="utf-8")
        with self.assertRaises(GitError):
            g.run("status")

if __name__ == "__main__":
    unittest.main()
