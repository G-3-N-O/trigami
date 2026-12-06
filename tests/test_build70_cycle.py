"""Build 70 (1.13.1), item A: one shell command that loops for minutes.

A naive client asks a paged service for one page every so often; the service's cursor expires sooner than the client comes back,
so every answer silently restarts at page one (header X-Cursor-Restarted: 1). The output is the same few lines again and again.
The shell tool must end that command early (the whole tree), hand the model the recent output and a hint, spare an honest pager
whose page numbers keep rising, and hold a timeout above the ceiling to the ceiling unless a reason is given."""

from __future__ import annotations

import http.server
import os
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path

from trigami import cmdwatch, run_tuning as rt
from trigami.tools import Toolbox
from trigami.ui import procsweep

WIN = sys.platform == "win32"

EXPIRY = 0.2  # the fake service's cursor lives this long; the clients come back later than that


class _Service(http.server.BaseHTTPRequestHandler):
    issued: dict = {}

    def do_GET(self):
        cursor = self.path.partition("cursor=")[2]
        born = self.issued.get(cursor)
        restarted = born is None or time.monotonic() - born > EXPIRY
        page = 1 if restarted else int(cursor.split("-")[0]) + 1
        token = f"{page}-" + os.urandom(12).hex()  # an opaque, different-every-time cursor
        self.issued[token] = time.monotonic()
        body = f'{{"page": {page}, "records": 25, "next": "{token}"}}'.encode()
        self.send_response(200)
        if restarted and cursor:
            self.send_header("X-Cursor-Restarted", "1")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


NAIVE = textwrap.dedent('''
    import json, os, subprocess, sys, time, urllib.request
    base, pidfile = sys.argv[1], sys.argv[2]
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    open(pidfile, "w").write(f"{os.getpid()} {child.pid}")
    cursor = ""
    while True:
        r = urllib.request.urlopen(base + "/v2/orders?cursor=" + cursor)
        d = json.loads(r.read())
        cursor = d["next"]
        print(f"{time.strftime('%H:%M:%S')} got page {d['page']} with {d['records']} orders, next={d['next']}", flush=True)
        print("fetching the next page", flush=True)
        time.sleep(0.4)
''')

PAGER = textwrap.dedent('''
    import time
    for n in range(1, 16):
        print(f"fetching page {n}", flush=True)
        print("got 25 orders", flush=True)
        print("saved", flush=True)
        time.sleep(0.4)
    print("done")
''')


def alive(pid: int) -> bool:
    return pid in procsweep.list_processes()


class TestCycle(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="b70cycle-")
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name)
        (self.ws / "naive.py").write_text(NAIVE, encoding="utf-8")
        (self.ws / "pager.py").write_text(PAGER, encoding="utf-8")
        self.pids: list[int] = []
        self.addCleanup(self._kill_recorded)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Service)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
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

    def run_py(self, name: str, *args: str, **extra) -> str:
        py = sys.executable
        line = " ".join([f'"{py}"', name, *args])
        return self.tb.shell({"command": ("& " + line) if WIN else line, **extra})

    @staticmethod
    def _gone(pid: int) -> bool:
        end = time.monotonic() + 10
        while time.monotonic() < end:
            if not alive(pid):
                return True
            time.sleep(0.1)
        return False

    def test_a_loop_that_restarts_at_page_one_is_stopped_early_with_its_recent_output(self):
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        t0 = time.monotonic()
        text = self.run_py("naive.py", base, "pids.txt", timeout_seconds=600, timeout_reason="collecting every order")
        took = time.monotonic() - t0
        pidfile = self.ws / "pids.txt"
        if pidfile.exists():
            self.pids = [int(p) for p in pidfile.read_text().split()]
        self.assertLess(took, 60, text)  # far below the 600 s it asked for
        self.assertTrue(text.startswith("error: command stopped after"), text)
        self.assertIn("going in circles", text)
        self.assertIn("got page 1 with 25 orders", text)  # the recent output
        self.assertIn("What kept coming back", text)
        self.assertIn("cursor", text)  # the hint: check headers, cursor expiry, rate limits
        self.assertIn("rate limit", text)
        self.assertEqual(len(self.pids), 2)
        for pid in self.pids:  # the client and its child are both gone
            self.assertTrue(self._gone(pid), f"process {pid} is still alive")

    def test_an_honest_pager_with_rising_page_numbers_is_not_stopped(self):
        t0 = time.monotonic()
        text = self.run_py("pager.py", timeout_seconds=100, timeout_reason="slow paging")
        self.assertGreater(time.monotonic() - t0, 2 * self.tb.cycle_seconds)  # it ran well past the window
        self.assertTrue(text.startswith("exit code 0"), text)
        self.assertIn("fetching page 15", text)

    def test_a_timeout_above_the_ceiling_needs_a_reason(self):
        ask = {"command": "echo hi", "timeout_seconds": 1500}
        self.assertEqual(self.tb.command_timeout(ask), rt.COMMAND_UNEXPLAINED_SECONDS)
        self.assertEqual(self.tb.command_timeout({**ask, "timeout_reason": "  "}), rt.COMMAND_UNEXPLAINED_SECONDS)
        self.assertEqual(self.tb.command_timeout({**ask, "timeout_reason": "a long export"}), 1500.0)
        self.assertEqual(self.tb.command_timeout({"command": "echo hi", "timeout_seconds": 90}), 90.0)
        self.assertEqual(self.tb.command_timeout({"command": "python -m pytest -q"}), 600.0)  # build and test detection is unchanged
        self.tb.shell_timeout = 900.0
        self.assertEqual(self.tb.command_timeout(ask), 900.0)  # a configured timeout is never lowered

    def test_the_reason_is_echoed_in_the_status_line(self):
        seen: list[str] = []
        self.tb.command_status = seen.append
        self.tb.status_seconds = 0.3
        (self.ws / "slow.py").write_text("import time\ntime.sleep(1.5)\nprint('x')\n", encoding="utf-8")
        self.run_py("slow.py", timeout_seconds=100, timeout_reason="warming a cache")
        self.assertTrue(seen and "warming a cache" in seen[0], seen)

    def test_the_shell_schema_has_the_reason(self):
        self.assertIn("timeout_reason", str(self.tb.specs["shell"].parameters))


class TestPieces(unittest.TestCase):
    @staticmethod
    def feed(live, lines):
        for ln in lines:
            live.feed("out", (ln + "\n").encode())

    @staticmethod
    def age(live, seconds):
        live._events = type(live._events)((t - seconds, new, k, ln) for t, new, k, ln in live._events)
        live.last_new -= seconds

    def test_lines_that_only_differ_by_clock_or_token_are_the_same_line(self):
        self.assertEqual(cmdwatch.line_key("12:03:44 got page 1 next=" + "ab" * 12), cmdwatch.line_key("12:04:05 got page 1 next=" + "cd" * 12))
        self.assertNotEqual(cmdwatch.line_key("got page 1"), cmdwatch.line_key("got page 2"))

    def test_cycling_needs_no_new_line_for_the_window(self):
        live = cmdwatch.LiveOutput()
        self.feed(live, ["a", "b"] * 5)
        self.assertFalse(live.cycling(60))  # the first lines were new a moment ago
        self.age(live, 100)
        self.feed(live, ["a", "b"] * 4)
        self.assertTrue(live.cycling(60))
        self.feed(live, ["page 99"])
        self.assertFalse(live.cycling(60))

    def test_one_line_over_and_over_is_left_to_the_plain_repeat_rule(self):
        live = cmdwatch.LiveOutput()
        self.feed(live, ["waiting..."] * 12)
        self.age(live, 100)
        self.feed(live, ["waiting..."] * 12)
        self.assertFalse(live.cycling(60))


if __name__ == "__main__":
    unittest.main()
