"""Build 99, change 1: the one-line "measure, don't tune" rule is in the prompt the local model gets, in every prompt style."""
import json
import tempfile
import unittest
from pathlib import Path

from trigami import speed
from trigami.config import Settings
from trigami.registry import ModelEntry
from trigami.session import make_agent, open_session
from trigami.tuning import Tuning

from .stub_server import StubServer


class MeasureRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = StubServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.stub.stop()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name) / "h"
        self.ws = Path(self._tmp.name) / "ws"
        self.home.mkdir()
        self.ws.mkdir()

    def system(self, mode: str, window: int | None = None) -> str:
        entry = ModelEntry(name="m", base_url=f"{self.stub.url}/v1", protocol="openai", tool_mode=mode, model="stub-model",
                           context_window=window)
        s = open_session(entry=entry, registry={"m": entry}, reg_path=self.home / "models.toml", workspace=self.ws,
                         home=self.home, settings=Settings(), confirm=lambda *a: False, trust_env=False)
        self.addCleanup(s.close)
        a = make_agent(s, Tuning(tool_mode=mode), max_steps=5, compact_at=80)
        return a._mode_setup()[0]

    def test_rule_wording(self):
        t = speed.MEASURE_HELP
        self.assertIn("speed, size or time number", t)
        self.assertIn("gives no target", t)
        self.assertIn("measure it once, report it", t)
        self.assertIn("do not change the code", t)
        self.assertIn("is a target and must still be met", t)

    def test_native_prompt_has_it(self):
        self.assertIn(speed.MEASURE_HELP, self.system("native"))

    def test_text_prompt_has_it(self):
        self.assertIn(speed.MEASURE_HELP, self.system("text"))

    def test_a_normal_window_has_it_and_a_4k_window_carries_no_extras(self):
        self.assertIn(speed.MEASURE_HELP, self.system("native", 65536))
        self.assertNotIn(speed.MEASURE_HELP, self.system("native", 4096))

    def test_a_tuning_file_cannot_drop_it(self):
        (self.home / "tuning.json").write_text(json.dumps(
            {"prompt": {"replace": {"plan_help": "PLAN-REPLACED.", "finish_help": "FINISH-REPLACED.", "verify_rule": "V."}}}),
            encoding="utf-8")
        text = self.system("native")
        self.assertIn("PLAN-REPLACED.", text)
        self.assertIn(speed.MEASURE_HELP, text)


if __name__ == "__main__":
    unittest.main()
