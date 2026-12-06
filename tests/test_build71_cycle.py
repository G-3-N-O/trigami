"""Build 71 (1.13.2), items 105 and 102 (first half): a loop that block-buffered output hid, and a loop whose every line is new.

105: Python block-buffers stdout when it is not a terminal, so a fetch script's lines came in gulps and the cycle check saw nothing
for minutes; the shell environment now sets PYTHONUNBUFFERED=1.
102: with live lines, the test agent's loop ("page 7: rows=25 kept_total=25 next=yes", the page rising, the running total flat) looks like
progress line by line. The cycle check now knows a number that rises next to a flat running total."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import unittest.mock
from pathlib import Path
from unittest import mock

from trigami import cmdwatch, sandbox
from trigami.tools import Toolbox
from trigami.ui import procsweep

WIN = sys.platform == "win32"

# Slow on purpose: Python's block buffer is about 8 KB, so a fast script would flush by itself and pass for the wrong reason.
QUANT = textwrap.dedent('''
    import os, sys, time
    open(sys.argv[1], "w").write(str(os.getpid()))
    for page in range(1, 200):
        print(f"page {page}: rows=25 kept_total=25 next=yes")
        time.sleep(0.5)
''')

BOUNDED = textwrap.dedent('''
    import os, sys, time
    open(sys.argv[1], "w").write(str(os.getpid()))
    for page in range(1, 17):
        print(f"page {page}: rows=25 kept_total=25 next=yes")
        time.sleep(0.5)
''')

TWO_LINES = textwrap.dedent('''
    import os, sys, time
    open(sys.argv[1], "w").write(str(os.getpid()))
    while True:
        print("asking the service")
        time.sleep(0.4)
        print("service says: start over")
        time.sleep(0.4)
''')


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class TestChildren(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="b71cycle-")
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name)
        for name, body in (("quant.py", QUANT), ("bounded.py", BOUNDED), ("two.py", TWO_LINES)):
            (self.ws / name).write_text(body, encoding="utf-8")
        self.pids: list[int] = []
        self.addCleanup(self._kill_recorded)
        self.tb = Toolbox(self.ws, trust_env=False)
        self.tb.cycle_seconds = 3.0
        self.tb.quiet_seconds = 120.0
        self.tb.repeat_seconds = 120.0

    def _kill_recorded(self):  # only the PIDs this test saw its own scripts record
        for pid in self.pids:
            try:
                if WIN:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=15)
                else:
                    os.kill(pid, 9)
            except Exception:
                pass

    def run_py(self, name: str, **extra) -> str:
        line = f'"{sys.executable}" {name} pid.txt'
        out = self.tb.shell({"command": ("& " + line) if WIN else line, **extra})
        pidfile = self.ws / "pid.txt"
        if pidfile.exists():
            self.pids = [int(p) for p in pidfile.read_text().split()]
        return out

    @staticmethod
    def _gone(pid: int) -> bool:
        end = time.monotonic() + 10
        while time.monotonic() < end:
            if pid not in procsweep.list_processes():
                return True
            time.sleep(0.1)
        return False

    def test_quants_counter_loop_is_stopped_even_though_python_is_not_on_a_terminal(self):
        t0 = time.monotonic()
        text = self.run_py("quant.py", timeout_seconds=600, timeout_reason="collecting every page")
        took = time.monotonic() - t0
        self.assertLess(took, 40, text)  # a few windows (3 s each), far below the 100 s the script would run
        self.assertTrue(text.startswith("error: command stopped after"), text)
        self.assertIn("going in circles", text)
        self.assertIn("What kept coming back", text)
        self.assertRegex(text, r"page \d+: rows=25 kept_total=25 next=yes")
        self.assertEqual(len(self.pids), 1)
        self.assertTrue(self._gone(self.pids[0]), "the script is still alive")

    def test_control_without_the_env_var_the_lines_arrive_in_one_gulp_and_nothing_fires(self):
        real = self.tb._shell_env

        def without(*a, **k):
            env = real(*a, **k)
            env.pop("PYTHONUNBUFFERED", None)
            return env

        with mock.patch.dict(os.environ):
            os.environ.pop("PYTHONUNBUFFERED", None)
            with mock.patch.object(self.tb, "_shell_env", without):
                text = self.run_py("bounded.py", timeout_seconds=60, timeout_reason="a bounded run")
        self.assertTrue(text.startswith("exit code 0"), text)  # it ran its 8 s to the end; the check never saw a line
        self.assertIn("page 16:", text)

    def test_an_exactly_repeating_two_line_pattern_is_caught_without_flush(self):
        t0 = time.monotonic()
        text = self.run_py("two.py", timeout_seconds=600, timeout_reason="polling a service")
        self.assertLess(time.monotonic() - t0, 40, text)
        self.assertIn("going in circles", text)
        self.assertIn("service says: start over", text)
        self.assertTrue(self._gone(self.pids[0]), "the script is still alive")

    def test_the_shell_env_always_sets_python_unbuffered(self):
        with mock.patch.dict(os.environ, {"PYTHONUNBUFFERED": "0"}):
            self.assertEqual(self.tb._shell_env()["PYTHONUNBUFFERED"], "1")
            self.assertEqual(self.tb._shell_env(project_path=False)["PYTHONUNBUFFERED"], "1")  # the run-once-unsandboxed path too

    @unittest.skipUnless(sandbox.availability().ok, "the OS sandbox is not available on this machine")
    def test_the_sandboxed_child_gets_the_variable(self):
        # Same layout as the build 69 sandboxed process-tree tests: one temp folder holding the workspace and the sandbox home.
        tmp = tempfile.TemporaryDirectory(prefix="b71sb-")
        self.addCleanup(tmp.cleanup)
        ws, home = Path(tmp.name) / "ws", Path(tmp.name) / "home"
        ws.mkdir()
        home.mkdir()
        tb = Toolbox(ws, trust_env=False, sandbox="on", sandbox_home=home)
        seen: list[dict] = []
        real_run = sandbox.run

        def spy(argv, **kw):  # the env block the sandbox is handed (run_windows turns it into the child's environment block)
            seen.append(dict(kw.get("env") or {}))
            return real_run(argv, **kw)

        with unittest.mock.patch.object(sandbox, "run", spy):
            text = tb.shell({"command": 'Write-Output "UNBUF=$env:PYTHONUNBUFFERED"' if WIN else 'echo "UNBUF=$PYTHONUNBUFFERED"'})
        self.assertEqual(len(seen), 1, text)
        self.assertEqual(seen[0].get("PYTHONUNBUFFERED"), "1")
        # The child's own view, where the sandbox can start the shell here. On DEVBOX (2026-11-16) a sandboxed PowerShell fails to
        # load its runtime (0x80070005) from this test process, with or without the variable, so that part is checked only when it runs.
        if "UNBUF=" in text:
            self.assertIn("UNBUF=1", text)


class TestLiveOutput(unittest.TestCase):
    def setUp(self):
        self.clock = _Clock()
        p = mock.patch("trigami.cmdwatch.time.monotonic", self.clock)  # no threads here, so patching the shared clock is safe
        p.start()
        self.addCleanup(p.stop)
        self.live = cmdwatch.LiveOutput()

    def play(self, lines, step=1.0):
        for ln in lines:
            self.live.feed("out", (ln + "\n").encode())
            self.clock.t += step

    def loop(self, make, n=100):
        self.live = cmdwatch.LiveOutput()  # a fresh command each time
        self.play([make(i) for i in range(1, n + 1)])
        return self.live.cycling(75)

    def test_quants_lines_are_a_loop(self):
        self.assertTrue(self.loop(lambda i: f"page {i}: rows=25 kept_total=25 next=yes"))
        s = self.live.cycle_summary(75)
        self.assertRegex(s, r"page \d+: rows=25 kept_total=25 next=yes")

    def test_running_total_label_variants_are_loops(self):
        self.assertTrue(self.loop(lambda i: f"request {i}: got 25, total_kept=25"))
        self.assertTrue(self.loop(lambda i: f"request {i}: got 25, so far 25"))
        self.assertTrue(self.loop(lambda i: f"batch {i} rows_total: 25"))
        self.assertTrue(self.loop(lambda i: f"batch {i} totalKept=25"))
        self.assertTrue(self.loop(lambda i: f"batch {i} running total 25"))

    def test_a_plain_total_is_honest_ambiguous_and_never_stops(self):  # review M1: a miss falls back to the time limit
        self.assertFalse(self.loop(lambda i: f"request {i}: got 25, total 25"))

    def test_honest_lines_with_a_plain_label_or_a_denominator_never_stop(self):
        for make in (lambda i: f"step {i} of 40 (total 40 tasks)", lambda i: f"batch {i} processed, kept 100 files",
                     lambda i: f"scanning dir {i} files seen 10", lambda i: f"Running test {i}: unique ids saved 12",
                     lambda i: f"Processing file {i} (total: 100)", lambda i: f"item {i}, total 100",
                     lambda i: f"item {i}/100 sum 100", lambda i: f"item {i} overall 100 collected 100",
                     lambda i: f"item {i} of 100, kept_total=100 out of 100"):
            self.assertFalse(self.loop(make), make(7))

    def test_a_label_needs_a_left_word_boundary(self):
        for make in (lambda i: f"item {i} checksum 5", lambda i: f"item {i} subtotal 3", lambda i: f"item {i} unseen 4",
                     lambda i: f"item {i} xcumulative 5", lambda i: f"item {i} Subtotal 3"):
            self.assertFalse(self.loop(make), make(7))

    def test_a_shape_printed_long_ago_does_not_age_a_new_burst(self):  # review L6
        self.play(["page 1: rows=25 kept_total=25 next=yes"])
        self.clock.t += 1000
        self.play([f"page {i}: rows=25 kept_total=25 next=yes" for i in range(2, 32)])  # 30 s of burst
        self.assertFalse(self.live.cycling(75))
        self.play([f"page {i}: rows=25 kept_total=25 next=yes" for i in range(32, 100)])  # now it has streaked 98 s
        self.assertTrue(self.live.cycling(75))

    def test_a_long_key_is_not_cached(self):  # review M2
        live = cmdwatch.LiveOutput()
        live.feed("out", ("page 1 " + "x" * 5000 + "\n").encode())
        self.assertEqual(live._shapes, {})

    def test_it_waits_for_the_whole_window(self):
        self.play([f"page {i}: rows=25 kept_total=25 next=yes" for i in range(1, 31)])
        self.assertFalse(self.live.cycling(75))  # only 30 s of it so far
        self.play([f"page {i}: rows=25 kept_total=25 next=yes" for i in range(31, 100)])
        self.assertTrue(self.live.cycling(75))

    def test_another_new_line_in_the_window_is_progress(self):
        self.play([f"page {i}: rows=25 kept_total=25 next=yes" for i in range(1, 100)])
        self.play(["wrote a file named report.csv"])
        self.assertFalse(self.live.cycling(75))

    def test_a_growing_total_is_progress(self):
        self.assertFalse(self.loop(lambda i: f"page {i}: rows=25 kept_total={25 * i} next=yes"))

    def test_a_flat_page_size_alone_is_progress(self):
        self.assertFalse(self.loop(lambda i: f"page {i}: got 25 orders"))
        self.assertFalse(self.loop(lambda i: f"processed batch {i} (100 items)"))

    def test_a_flat_parameter_is_not_a_running_total(self):
        self.assertFalse(self.loop(lambda i: f"processed {i} files with 4 workers"))

    def test_bare_counters_and_the_honest_pager_are_progress(self):
        self.assertFalse(self.loop(lambda i: f"fetching page {i}"))

    def test_the_honest_pager_in_order(self):
        lines = []
        for n in range(1, 40):
            lines += [f"fetching page {n}", "got 25 orders", "saved"]
        self.play(lines, step=0.9)
        self.assertFalse(self.live.cycling(75))

    def test_percentages_denominators_and_decimals_are_progress(self):
        names = ["a", "b", "c", "d", "e"]
        self.assertFalse(self.loop(lambda i: f"Downloading x.whl {i % 100}%"))
        self.assertFalse(self.loop(lambda i: f"tests/test_{names[i % 5]}.py ....  [ {i % 100}%]"))
        self.assertFalse(self.loop(lambda i: f"Collecting foo{i}"))
        self.assertFalse(self.loop(lambda i: f"  Downloading foo-1.2.whl ({i}.2 MB)"))
        self.assertFalse(self.loop(lambda i: f"npm http fetch GET 200 https://registry.npmjs.org/pkg{i} {i}ms"))
        self.assertFalse(self.loop(lambda i: f"[{i}/340] Compiling f{i}.c"))
        self.assertFalse(self.loop(lambda i: f"[{i}/340] Compiling same.c"))
        self.assertFalse(self.loop(lambda i: f"3 of 120 done, step {i}"))
        self.assertFalse(self.loop(lambda i: f"Epoch {i}/100 loss=0.53"))
        self.assertFalse(self.loop(lambda i: f"read {i * 1024} bytes"))
        self.assertFalse(self.loop(lambda i: f"read {i * 1024} of 99999999999 bytes"))

    def test_a_plain_poll_still_needs_two_kinds(self):
        self.assertFalse(self.loop(lambda i: "waiting..."))

    def test_a_two_line_cycle_still_fires(self):
        self.play(["asking the service", "service says: start over"] * 5, step=1.0)
        self.clock.t += 100
        self.play(["asking the service", "service says: start over"] * 20, step=1.0)
        self.assertTrue(self.live.cycling(75))

    def test_shapes_keep_urls_paths_and_long_numbers_distinct(self):
        self.assertIsNone(cmdwatch.shape_of(cmdwatch.line_key("copy /data/file12 to /backup/file12")))
        self.assertIsNone(cmdwatch.shape_of(cmdwatch.line_key("id 1234567890123 ok")))
        self.assertNotEqual(cmdwatch.line_key("GET https://x.test/a/1234567890123"), cmdwatch.line_key("GET https://x.test/a/1234567890124"))
        self.assertEqual(cmdwatch.line_key("12:03:44 went to 2026-01-02T10:00:00Z"), cmdwatch.line_key("12:05:01 went to 2026-03-04T11:11:11Z"))

    def test_the_summary_is_scrubbed_then_cut(self):
        self.play([f"page {i}: rows=25 kept_total=25 secret=hunter2hunter2" for i in range(1, 100)])
        with mock.patch("trigami.redact.scrub_registered", lambda s: str(s).replace("hunter2hunter2", "[hidden]")):
            self.assertNotIn("hunter2", self.live.cycle_summary(75))


class TestLinear(unittest.TestCase):
    def test_a_64_kb_line_is_fast_in_every_shape(self):
        shapes = {
            "digits": "1" * 65536,
            "kv": "a=1 " * 16384,
            "kv2": "page=1 total=2 " * 4400,
            "spaces": "x " * 32768,
            "dashes": "-" * 65536,
            "a-": "a-" * 32768,
            "=+": "=+" * 32768,
            "hex": "ab" * 32768,
            "slashes": "1/" * 32768,
            "subtotal": "subtotal " * 7300,
            "_total": "_total=1 " * 7300,
            "of": "of 1 " * 13000,
        }
        live = cmdwatch.LiveOutput()
        for name, text in shapes.items():
            t0 = time.perf_counter()
            for _ in range(2):
                live.feed("out", (text + "\n").encode())
            live.cycling(75)
            live.cycle_summary(75)
            took = time.perf_counter() - t0
            self.assertLess(took, 0.5, f"{name}: {took:.2f}s")


if __name__ == "__main__":
    unittest.main()
