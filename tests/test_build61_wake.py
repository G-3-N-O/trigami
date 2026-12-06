"""Build 61: wake the model early. Fakes only: no engine is started."""

import subprocess
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trigami.share.wake import Wake

ROOT = Path(__file__).resolve().parent.parent


class FakeEngine:
    """A start command whose engine answers `after` probe calls later."""

    def __init__(self, ready_after: int = 3):
        self.up = False
        self.calls = 0
        self.ready_after = ready_after
        self.spawned = []
        self._lock = threading.Lock()

    def probe(self) -> bool:
        with self._lock:
            if self.spawned:
                self.calls += 1
                if self.calls >= self.ready_after:
                    self.up = True
            return self.up

    def spawn(self, argv):
        self.spawned.append(argv)
        return SimpleNamespace(poll=lambda: None, terminate=lambda: None)


def wait_for(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class EarlyWake(unittest.TestCase):
    def make(self, **kw):
        eng = FakeEngine(**kw)
        w = Wake(eng.probe, ["engine"], None, idle_s=600, sleep=lambda s: time.sleep(0.005), spawn=eng.spawn, poll_s=0.005)
        return eng, w

    def test_early_wake_starts_the_engine_once_however_often_it_is_asked(self):
        eng, w = self.make()
        first = w.wake_early()
        self.assertEqual(first["state"], "waking")
        for _ in range(5):
            w.wake_early()
        self.assertTrue(wait_for(lambda: w.info()["state"] == "ready"))
        self.assertEqual(w.starts, 1)
        self.assertEqual(len(eng.spawned), 1)
        self.assertEqual(w.active, 0)  # counted as a short use, then released: the idle timer runs from now

    def test_a_real_request_during_an_early_wake_joins_it(self):
        eng, w = self.make(ready_after=30)
        w.wake_early()
        w.begin()  # the message sent while the model wakes
        w.end()
        self.assertEqual(w.starts, 1)
        self.assertTrue(eng.up)

    def test_engine_sleeps_on_its_normal_timer_afterwards(self):
        now = [0.0]
        eng = FakeEngine(ready_after=2)
        w = Wake(eng.probe, ["engine"], None, idle_s=600, clock=lambda: now[0], sleep=lambda s: time.sleep(0.005),
                 spawn=eng.spawn, poll_s=0.005)
        w.wake_early()
        self.assertTrue(wait_for(lambda: w.started_by_us and not w._early))
        self.assertFalse(w.tick())  # not idle long enough yet
        now[0] += 601
        self.assertTrue(w.tick())  # nobody used it: it goes back to sleep

    def test_nothing_to_do_when_awake_or_without_a_start_command(self):
        eng = FakeEngine()
        eng.up = True
        w = Wake(eng.probe, ["engine"], None, spawn=eng.spawn)
        self.assertEqual(w.wake_early()["state"], "ready")
        self.assertEqual(eng.spawned, [])
        plain = Wake(lambda: False, [], None)
        self.assertEqual(plain.wake_early()["state"], "off")

    def test_answering_the_probe_is_not_ready_until_a_real_completion_works(self):
        eng, w = self.make(ready_after=1)  # the engine answers /models at once, like Basalt
        checks = []
        loaded = threading.Event()  # the weights finish loading when the test says so
        w.ready_check = lambda: checks.append(1) or loaded.is_set()
        w.wake_early()
        self.assertTrue(wait_for(lambda: len(checks) >= 2))
        self.assertTrue(eng.up)
        self.assertEqual(w.info()["state"], "waking")  # up by the probe, still not ready
        loaded.set()
        self.assertTrue(wait_for(lambda: w.info()["state"] == "ready"))
        self.assertEqual(w.starts, 1)
        self.assertEqual(w.active, 0)
        self.assertIsNotNone(w.last_wake_s)

    def test_loaded_engine_is_not_checked_again_and_a_stop_forgets_it(self):
        eng, w = self.make(ready_after=1)
        w.ready_check = lambda: True
        w.wake_early()
        self.assertTrue(wait_for(lambda: w.info()["state"] == "ready"))
        n = len(eng.spawned)
        self.assertEqual(w.wake_early()["state"], "ready")
        self.assertEqual(len(eng.spawned), n)
        w._stop_engine()
        self.assertFalse(w._loaded)

    def test_reading_the_state_never_wakes_or_counts_as_use(self):
        eng, w = self.make()
        used = w.last_used
        self.assertEqual(w.info()["state"], "off")
        self.assertEqual(w.last_used, used)
        self.assertEqual(eng.spawned, [])

    def test_eta_counts_down_from_the_last_measured_wake(self):
        now = [100.0]
        w = Wake(lambda: False, ["e"], None, clock=lambda: now[0])
        w.waking, w._wake_began, w.last_wake_s = True, 100.0, 200.0
        now[0] = 150.0
        self.assertEqual(w.info()["eta_s"], 150)


class WakeApi(unittest.TestCase):
    def app(self, entry):
        return SimpleNamespace(model="m", registry=lambda: ({"m": entry}, "", None))

    def test_local_model_with_a_start_command_wakes_through_its_wake(self):
        from trigami.ui import wake_api
        w = mock.Mock()
        w.wake_early.return_value = {"state": "waking", "eta_s": 200}
        w.info.return_value = {"state": "off", "eta_s": 0}
        entry = SimpleNamespace(pair=None, wake_start=["x"])
        with mock.patch.object(wake_api, "_local_wake", return_value=w):
            status, got = wake_api.post_wake(self.app(entry), SimpleNamespace(body={}))
            self.assertEqual((status, got["state"], got["eta_s"], got["needs_wake"]), (200, "waking", 200, True))
            w.wake_early.assert_called_once()
            status, got = wake_api.get_wake(self.app(entry), SimpleNamespace(body=None))
            self.assertEqual(got["state"], "off")  # GET reads, never wakes
            w.wake_early.assert_called_once()

    def test_model_on_another_computer_asks_the_share_host(self):
        from trigami.ui import wake_api
        entry = SimpleNamespace(pair="host1", wake_start=())
        with mock.patch("trigami.share.client.remote_status",
                        return_value={"ok": True, "state": "waking", "eta_s": 90, "text": "waking"}) as rs:
            _s, got = wake_api.post_wake(self.app(entry), SimpleNamespace(body={}))
            rs.assert_called_once_with(entry, wake=True)
            self.assertEqual((got["state"], got["needs_wake"]), ("waking", True))
            wake_api.get_wake(self.app(entry), SimpleNamespace(body=None))
            self.assertFalse(rs.call_args.kwargs["wake"])

    def test_cloud_or_always_on_model_needs_no_wake(self):
        from trigami.ui import wake_api
        _s, got = wake_api.post_wake(self.app(SimpleNamespace(pair=None, wake_start=())), SimpleNamespace(body={}))
        self.assertFalse(got["needs_wake"])

    def test_share_host_knows_the_wake_path(self):
        from trigami.share import service
        self.assertIn(("POST", "/wake"), service.AUTH_PATHS)
        self.assertIn("/wake", service.KNOWN_PATHS)


class JsSuite(unittest.TestCase):
    def test_wake_suite_passes(self):
        import shutil
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not on PATH")
        r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "wake.test.js")], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-1500:])


if __name__ == "__main__":
    unittest.main()
