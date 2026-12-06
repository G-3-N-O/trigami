"""Build 62: the model picker uses the wake state the waking line uses. Fakes only."""
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from tests.test_build46_models import BrokerCase, entry
from trigami.share.wake import Wake


class PickerWake(BrokerCase):
    def make_wake(self, answers: bool, loaded: bool):
        w = Wake(lambda: answers, ["engine"], None, idle_s=600, sleep=lambda s: time.sleep(0.005),
                 spawn=lambda argv: SimpleNamespace(poll=lambda: None, terminate=lambda: None), poll_s=0.005)
        w.ready_check = lambda: loaded  # the engine answers the probe, but the weights are not loaded
        w._loaded = loaded
        return w

    def test_an_engine_that_answers_but_is_still_loading_is_not_ready(self):
        self.add(entry("main", wake_start=["engine.exe"], wake_idle_minutes=5))
        w = self.make_wake(answers=True, loaded=False)
        w._early = True  # an early wake is in flight
        with mock.patch("trigami.providers.waking.wake_for", lambda e, **kw: w):
            st = {s["name"]: s for s in self.broker().states()}
        self.assertEqual(st["main"]["state"], "waking")
        self.assertIn("waking up", st["main"]["label"])
        self.assertNotEqual(st["main"]["label"], "ready")

    def test_a_loaded_engine_is_ready_and_a_sleeping_one_will_load(self):
        self.add(entry("main", wake_start=["engine.exe"], wake_idle_minutes=5, load_seconds=30))
        w = self.make_wake(answers=True, loaded=True)
        with mock.patch("trigami.providers.waking.wake_for", lambda e, **kw: w):
            st = self.broker().states()[0]
        self.assertEqual(st["label"], "ready")
        w = self.make_wake(answers=False, loaded=False)
        with mock.patch("trigami.providers.waking.wake_for", lambda e, **kw: w):
            st = self.broker().states()[0]
        self.assertEqual(st["state"], "will_load")


if __name__ == "__main__":
    unittest.main()
