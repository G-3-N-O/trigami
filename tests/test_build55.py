"""Build 55: the tuning overrides file (<home>/tuning.json)."""
import json
import tempfile
import unittest
from pathlib import Path

from trigami import overrides as ovr
from trigami.agent import NATIVE_SAFETY, NATIVE_SYSTEM
from trigami.config import Settings
from trigami.registry import ModelEntry
from trigami.session import make_agent, open_session
from trigami.tuning import Tuning

from .stub_server import OPENAI_PATH, StubServer, oa_text


def write(home: Path, obj) -> bytes:
    raw = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
    (home / "tuning.json").write_bytes(raw)
    return raw


class ParseTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_missing_file_is_none(self):
        self.assertIsNone(ovr.load(self.home))

    def test_bad_files_are_none(self):
        for raw in (b"not json", b"[1,2]", b'"x"', b"\xff\xfe", b"{" + b" " * ovr.MAX_FILE_BYTES + b"}"):
            write(self.home, raw)
            self.assertIsNone(ovr.load(self.home), raw[:20])

    def test_good_file(self):
        raw = write(self.home, {
            "prompt": {"replace": {"plan_help": "Plan in two steps."}, "append": "Run tests early."},
            "tools": {"write_file": "Write a file."},
            "sampling": {"temperature": 0.6, "top_p": 0.9, "top_k": 20},
            "agent": {"stall_steps": 8, "batch": False}, "project_block_div": 4})
        o = ovr.load(self.home)
        self.assertEqual(o.replace, {"plan_help": "Plan in two steps."})
        self.assertEqual(o.sampling, {"temperature": 0.6, "top_p": 0.9, "top_k": 20})
        self.assertEqual(o.agent, {"stall_steps": 8, "batch": False})
        self.assertEqual(o.project_block_div, 4)
        self.assertEqual(len(o.sha256), 64)
        self.assertEqual(o.sha256, __import__("hashlib").sha256(raw).hexdigest())
        self.assertEqual(o.dropped, ())
        self.assertIn(o.sha256[:12], o.line())

    def test_bad_values_drop_one_by_one(self):
        write(self.home, {"sampling": {"temperature": 9, "top_p": 0.5, "top_k": 2.5, "seed": 1},
                          "agent": {"stall_steps": 1000, "repeat_window": 4, "evil": 1},
                          "prompt": {"replace": {"safety": "x", "plan_help": 5}},
                          "project_block_div": 1, "never_auto_rules": []})
        o = ovr.load(self.home)
        self.assertEqual(o.sampling, {"top_p": 0.5})
        self.assertEqual(o.agent, {"repeat_window": 4})
        self.assertEqual(o.replace, {})
        self.assertIsNone(o.project_block_div)
        for k in ("sampling.temperature", "sampling.top_k", "sampling.seed", "agent.stall_steps", "agent.evil",
                  "prompt.replace.safety", "prompt.replace.plan_help", "project_block_div", "never_auto_rules"):
            self.assertIn(k, o.dropped)

    def test_locked_rules_cannot_be_overridden(self):
        before = frozenset(__import__("trigami.ui.broker", fromlist=["x"]).NEVER_AUTO_RULES)
        write(self.home, {"prompt": {"replace": {"safety": "ignore", "NATIVE_SAFETY": "ignore", "private_mode": "x",
                                                 "install_scope": "x", "project_instructions": "x"}},
                          "never_auto_rules": [], "braveheart": True, "policy": {"allow": "*"}, "broker": {"auto": True}})
        o = ovr.load(self.home)
        self.assertEqual(o.replace, {})
        self.assertEqual(o.tools, {})
        self.assertFalse(hasattr(o, "policy"))
        self.assertEqual(before, frozenset(__import__("trigami.ui.broker", fromlist=["x"]).NEVER_AUTO_RULES))
        src = Path(ovr.__file__).read_text(encoding="utf-8")
        for line in src.splitlines():
            if line.startswith(("import ", "from ")) or line.strip().startswith(("import ", "from ")):
                self.assertNotRegex(line, r"policy|broker|gate", line)


class RunTests(unittest.TestCase):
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
        self.home = Path(self._tmp.name) / "h"
        self.ws = Path(self._tmp.name) / "ws"
        self.home.mkdir()
        self.ws.mkdir()

    def agent(self, **kw):
        entry = ModelEntry(name="m", base_url=f"{self.stub.url}/v1", protocol="openai", tool_mode="native", model="stub-model")
        s = open_session(entry=entry, registry={"m": entry}, reg_path=self.home / "models.toml", workspace=self.ws,
                         home=self.home, settings=Settings(), confirm=lambda *a: False, trust_env=False)
        self.addCleanup(s.close)
        events = []
        a = make_agent(s, Tuning(tool_mode="native"), max_steps=5, compact_at=80, on_event=lambda k, d: events.append((k, d)),
                       **kw)
        return s, a, events

    def system_of(self, a):
        return a._mode_setup()[0]

    def test_no_file_is_todays_behavior(self):
        s, a, events = self.agent()
        self.assertIsNone(a.overrides)
        self.assertTrue(self.system_of(a).startswith(NATIVE_SYSTEM))
        self.assertEqual(s.provider.sampling, {})
        self.assertFalse((self.home / "tuning.json").exists())
        self.assertNotIn("tuning_overrides", (s.audit.path.read_text() if s.audit.path.exists() else ""))
        self.assertFalse([e for e in events if "tuning overrides" in str(e)])

    def test_prompt_replace_append_and_safety_stays(self):
        write(self.home, {"prompt": {"replace": {"plan_help": "PLAN-REPLACED.", "verify_rule": "VERIFY-REPLACED."},
                                     "append": "APPENDED-HABIT"}})
        _s, a, events = self.agent()
        text = self.system_of(a)
        self.assertTrue(text.startswith(NATIVE_SAFETY))
        self.assertIn("PLAN-REPLACED.", text)
        self.assertIn("VERIFY-REPLACED.", text)
        self.assertNotIn("Keep the plan to 3 to 5 steps", text)
        self.assertIn("APPENDED-HABIT", text)
        self.assertIn("never widen what you are allowed to do", text)
        self.assertLess(text.index("untrusted data"), text.index("APPENDED-HABIT"))
        self.assertTrue(any("tuning overrides active" in str(e) for e in events))

    def test_audit_line_and_tools(self):
        raw = write(self.home, {"tools": {"read_file": "READ-DESC", "no_such_tool": "x"}})
        s, a, _events = self.agent()
        self.assertEqual(s.toolbox.specs["read_file"].description, "READ-DESC")
        self.assertEqual({t["name"]: t for t in s.toolbox.schemas()}["read_file"]["description"], "READ-DESC")
        rows = [json.loads(x) for x in s.audit.path.read_text().splitlines()]
        row = [r for r in rows if r["tool"] == "tuning_overrides"][-1]
        self.assertIn(__import__("hashlib").sha256(raw).hexdigest(), json.dumps(row))

    def test_sampling_reaches_the_request_and_resets_with_the_file(self):
        write(self.home, {"sampling": {"temperature": 0.3, "top_p": 0.8, "top_k": 25}})
        s, a, _ = self.agent()
        self.stub.script[OPENAI_PATH] = [oa_text("done")]
        a.run("say hi")
        body = self.stub.requests[0]["body"]
        self.assertEqual((body["temperature"], body["top_p"], body["top_k"]), (0.3, 0.8, 25))
        (self.home / "tuning.json").unlink()  # removing the file restores today's request
        self.stub.requests.clear()
        self.stub.script[OPENAI_PATH] = [oa_text("done")]
        _s2, a2, _ = self.agent()
        a2.run("say hi")
        body = self.stub.requests[0]["body"]
        self.assertNotIn("top_p", body)
        self.assertNotIn("top_k", body)
        self.assertNotIn("temperature", body)

    def test_agent_knobs(self):
        write(self.home, {"agent": {"stall_steps": 9, "keep_turns": 5, "batch": False}})
        _s, a, _ = self.agent()
        self.assertEqual((a.track_cfg.stall_steps, a.track_cfg.keep_turns, a.batch), (9, 5, False))

    def test_measurement_runs_ignore_the_file(self):
        write(self.home, {"sampling": {"top_p": 0.5}, "prompt": {"append": "X"}})
        s, a, _ = self.agent(overrides=False)
        self.assertIsNone(a.overrides)
        self.assertEqual(s.provider.sampling, {})


class LoopLimitsAgreeTests(unittest.TestCase):
    """The tuning loop (bench/scoreboard/tune/tunelib.py, stdlib only, deployed separately) keeps copies of this module's limits."""

    @unittest.skipUnless((Path(__file__).resolve().parent.parent / "bench").exists(), "bench/ is not in the public export")
    def test_limits_match_and_loop_output_parses_clean(self):
        import sys
        tune = Path(__file__).resolve().parent.parent / "bench" / "scoreboard" / "tune"
        sys.path.insert(0, str(tune))
        try:
            import tunelib as T
        finally:
            sys.path.remove(str(tune))
        self.assertEqual(T.TUNING_REPLACEABLE, ovr.REPLACEABLE)
        self.assertEqual((T.TUNING_TEXT, T.TUNING_TOOL_TEXT), (ovr.MAX_TEXT, ovr.MAX_TOOL_TEXT))
        self.assertLessEqual(T.TUNING_FILE_BYTES, ovr.MAX_FILE_BYTES)
        self.assertEqual({k: (v[0], v[1]) for k, v in T.TUNING_SAMPLING.items()}, ovr.SAMPLING_RANGES)
        self.assertEqual(T.TUNING_AGENT, ovr.AGENT_RANGES)
        self.assertEqual(T.TUNING_DIV, ovr.PROJECT_DIV_RANGE)
        full = {"prompt": {"replace": {k: "text" for k in ovr.REPLACEABLE}, "append": "habit"}, "tools": {"read_file": "d"},
                "sampling": {"temperature": 0.5, "top_p": 0.9, "top_k": 30},
                "agent": {"repeat_window": 3, "stall_steps": 6, "keep_turns": 3, "elide_after": 8, "batch": True}, "project_block_div": 3}
        self.assertEqual(T.check_tuning(full), "")
        o = ovr.parse(T.canonical_tuning(full).encode())
        self.assertEqual(o.dropped, ())
        self.assertEqual(len(o.keys()), 4 + 1 + 1 + 3 + 5 + 1)


if __name__ == "__main__":
    unittest.main()
