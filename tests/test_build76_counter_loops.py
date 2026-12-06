"""Build 76, item 110: counter loops with the label after its number, and restart loops with no running total."""

import unittest
from unittest import mock

from trigami import cmdwatch


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class TestCounterLoops76(unittest.TestCase):
    def setUp(self):
        self.clock = _Clock()
        p = mock.patch("trigami.cmdwatch.time.monotonic", self.clock)
        p.start()
        self.addCleanup(p.stop)

    def loop(self, make, n=100):
        live = cmdwatch.LiveOutput()
        for i in range(1, n + 1):
            live.feed("out", (make(i) + "\n").encode())
            self.clock.t += 1.0
        return live.cycling(75)

    def test_label_after_its_number_is_a_loop(self):
        self.assertTrue(self.loop(lambda i: f"page {i}: got 25, 25 so far"))
        self.assertTrue(self.loop(lambda i: f"page {i}: 25 rows so far, next=yes"))
        self.assertTrue(self.loop(lambda i: f"batch {i}: 120 collected"))
        self.assertTrue(self.loop(lambda i: f"batch {i}: 120 total so far"))

    def test_restart_loop_without_a_total_is_a_loop(self):
        self.assertTrue(self.loop(lambda i: f"page {i % 8 + 1}: rows=25 next=yes"))
        self.assertTrue(self.loop(lambda i: f"attempt {i % 5 + 1}: rows=25 cursor restarted"))

    def test_after_label_followed_by_a_number_is_not_evidence(self):
        self.assertFalse(self.loop(lambda i: f"item {i} overall 100 collected 100"))

    def test_plain_after_labels_are_progress(self):
        self.assertFalse(self.loop(lambda i: f"batch {i}: 100 saved"))
        self.assertFalse(self.loop(lambda i: f"step {i} of 40 (40 total)"))

    def test_healthy_long_logs_are_progress(self):
        self.assertFalse(self.loop(lambda i: f"compiling {i} of 400"))
        self.assertFalse(self.loop(lambda i: f"[{i}/400] Compiling mod{i}.c"))
        self.assertFalse(self.loop(lambda i: f"Downloading pkg.whl {i % 100}%"))
        self.assertFalse(self.loop(lambda i: f"tests/test_a.py {'.' * (i % 40)} [ {i % 100}%]"))
        self.assertFalse(self.loop(lambda i: f"fetching page {i}"))
        self.assertFalse(self.loop(lambda i: f"page {i}: got 25 orders"))
        self.assertFalse(self.loop(lambda i: f"Epoch {i}/100 loss=0.{i}"))
        self.assertFalse(self.loop(lambda i: f"read {i * 1024} bytes"))

    def test_a_restart_loop_needs_the_whole_window_and_many_lines(self):
        self.assertFalse(self.loop(lambda i: f"page {i % 8 + 1}: rows=25 next=yes", n=30))
        self.assertFalse(self.loop(lambda i: f"page {i % 90 + 1}: rows=25 next=yes", n=100))  # a long cycle is not caught

    def test_known_misses_a_timer_or_changing_text_in_the_line(self):
        self.assertFalse(self.loop(lambda i: f"page {i % 8 + 1}: rows=25 next=yes elapsed {i} seconds"))
        self.assertFalse(self.loop(lambda i: f"page {i % 8 + 1}: rows=25 waited {'a' * (i % 50 + 1)}"))


if __name__ == "__main__":
    unittest.main()
