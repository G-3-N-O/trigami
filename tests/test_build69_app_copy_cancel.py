"""Build 69 (A3): one running copy per user and config home (item 84), Cancel that always ends (item 85).

Fake processes, fake models and tiny local servers only: no window, no dialog, no real engine."""

from __future__ import annotations

import http.server
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from trigami.providers import ProviderError, cancelctl, make_provider
from trigami.registry import ModelEntry
from trigami import proctrack
from trigami.ui import launch, lock as lockmod, procsweep
from trigami.ui import projects_api
from trigami.ui.api import Request
from trigami.ui.lock import FOCUS_HEADER, StartGuard, probe_addresses, read_lock, try_focus, where_text, write_lock

from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .ui_harness import GuiCase, wait_for


# ---- a tiny stand-in for the running copy -----------------------------------------------------------
class _FocusHandler(http.server.BaseHTTPRequestHandler):
    pid = os.getpid()
    nonce = "n1"
    seen: list = []

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0) or 0))
        ok = self.path == "/api/focus" and self.headers.get(FOCUS_HEADER) == self.nonce
        body = json.dumps({"ok": True, "app": "trigami", "pid": self.pid} if ok else {"error": "no"}).encode()
        if ok:  # recorded BEFORE the answer goes out: the caller may check `seen` the instant it has the answer
            type(self).seen.append(self.client_address)
        self.send_response(200 if ok else 401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def _serve(host: str):
    handler = type("H", (_FocusHandler,), {"seen": []})
    try:
        srv = http.server.ThreadingHTTPServer((host, 0), handler)
    except OSError:
        return None, handler
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, handler


class SecondCopyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)

    def test_the_lock_records_where_the_copy_listens_and_whether_it_has_a_window(self):
        write_lock(self.home, 8780, "nonce", host="192.0.2.30", scheme="https", window=False, where="https://192.0.2.30:8780/")
        lock = read_lock(self.home)
        self.assertEqual((lock["host"], lock["scheme"], lock["window"], lock["port"]), ("192.0.2.30", "https", False, 8780))
        self.assertEqual(probe_addresses(lock)[0], ("https", "192.0.2.30", 8780))
        self.assertEqual(where_text(lock), "https://192.0.2.30:8780/")
        self.assertNotIn("token", (self.home / "gui.lock").read_text())

    def test_an_older_lock_without_the_new_fields_still_reads(self):
        (self.home / "gui.lock").write_text(json.dumps({"pid": os.getpid(), "port": 5, "focus_nonce": "n"}))
        lock = read_lock(self.home)
        self.assertEqual(probe_addresses(lock)[0], ("http", "127.0.0.1", 5))
        self.assertTrue(lockmod.has_window(lock))  # no field: it had a window
        self.assertEqual(where_text(lock), "http://127.0.0.1:5/")

    def test_a_copy_that_listens_only_on_another_address_is_found(self):
        """The bug of item 84: the web copy was on a LAN address, the focus call only tried 127.0.0.1, so it looked dead."""
        srv, handler = _serve("127.0.0.2")  # stands in for 192.0.2.30: reachable, but not on 127.0.0.1
        if srv is None:
            self.skipTest("this machine cannot listen on 127.0.0.2")
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        lock = {"pid": os.getpid(), "port": srv.server_address[1], "focus_nonce": "n1", "host": "127.0.0.2", "scheme": "http",
                "window": False}
        self.assertTrue(try_focus(lock))
        self.assertEqual(lock["reached"], f"http://127.0.0.2:{srv.server_address[1]}/")
        self.assertTrue(handler.seen)
        old_style = {"pid": os.getpid(), "port": srv.server_address[1], "focus_nonce": "n1"}  # what the old lock said
        self.assertFalse(try_focus(old_style))

    def test_a_wrong_answer_or_a_dead_process_is_not_a_running_copy(self):
        srv, _h = _serve("127.0.0.1")
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        lock = {"pid": os.getpid(), "port": srv.server_address[1], "focus_nonce": "wrong"}
        self.assertFalse(try_focus(lock))
        lock["focus_nonce"] = "n1"
        with mock.patch.object(lockmod, "pid_alive", return_value=False):  # a crashed copy: a stale lock
            self.assertFalse(try_focus(lock))

    # -- attach_to_running: what a second launch does ---------------------------------------------------
    def attach(self, *, no_window=False, opened=None, browsed=None):
        out = io.StringIO()
        code = launch.attach_to_running(
            self.home, no_window=no_window, out=out,
            window_opener=lambda url, title, on: (opened.append(url) if opened is not None else None) or True,
            browser_opener=lambda url: browsed.append(url) if browsed is not None else None)
        return code, out.getvalue()

    def test_no_lock_means_start(self):
        self.assertIsNone(self.attach()[0])

    def test_a_stale_lock_is_taken_over(self):
        write_lock(self.home, 5, "n", host="127.0.0.1")
        with mock.patch.object(launch, "pid_alive", return_value=False), mock.patch.object(launch, "try_focus", return_value=False):
            self.assertIsNone(self.attach()[0])  # the process is gone: nothing to attach to

    def test_a_copy_with_a_window_is_asked_to_focus(self):
        write_lock(self.home, 5, "n", host="192.0.2.30", scheme="https", window=True, where="https://192.0.2.30:5/")
        with mock.patch.object(launch, "try_focus", return_value=True):
            code, text = self.attach()
        self.assertEqual(code, 0)
        self.assertIn("already running at https://192.0.2.30:5/", text)
        self.assertIn("focus", text)

    def test_a_web_copy_with_no_window_gets_a_window_on_its_address(self):
        """Opening the app while the web copy runs attaches to it: the window opens on the running copy's own address."""
        (self.home / "gui.json").write_text(json.dumps({"auth_token": "A" * 24}), encoding="utf-8")
        write_lock(self.home, 8780, "n", host="192.0.2.30", scheme="http", window=False, where="http://192.0.2.30:8780/")
        opened, browsed = [], []
        with mock.patch.object(launch, "try_focus", return_value=True), \
                mock.patch.object(launch, "start_instance", side_effect=AssertionError("a second copy was started")):
            code, text = self.attach(opened=opened, browsed=browsed)
        self.assertEqual(code, 0)
        self.assertEqual(opened, ["http://192.0.2.30:8780/?t=" + "A" * 24])  # no second server, one window
        self.assertEqual(browsed, [])
        self.assertIn("without a window", text)

    def test_an_https_web_copy_opens_in_the_browser_not_the_embedded_window(self):
        (self.home / "gui.json").write_text(json.dumps({"auth_token": "B" * 24}), encoding="utf-8")
        write_lock(self.home, 8780, "n", host="192.0.2.30", scheme="https", window=False, where="https://192.0.2.30:8780/")
        opened, browsed = [], []
        with mock.patch.object(launch, "try_focus", return_value=True):
            code, _text = self.attach(opened=opened, browsed=browsed)
        self.assertEqual((code, opened, browsed), (0, [], ["https://192.0.2.30:8780/?t=" + "B" * 24]))

    def test_a_loopback_copy_with_no_window_is_refused_with_its_address(self):
        """Its random sign-in code lives only in that process, so no window can be opened on it: say where it runs."""
        write_lock(self.home, 61234, "n", host="127.0.0.1", scheme="http", window=False, where="http://127.0.0.1:61234/")
        opened = []
        with mock.patch.object(launch, "try_focus", return_value=True):
            code, text = self.attach(opened=opened)
        self.assertEqual((code, opened), (0, []))
        self.assertIn("http://127.0.0.1:61234/", text)
        self.assertIn("This second copy was not started", text)

    def test_two_no_window_copies_do_not_start_a_second(self):
        write_lock(self.home, 8780, "n", host="192.0.2.30", scheme="https", window=False, where="https://192.0.2.30:8780/")
        with mock.patch.object(launch, "try_focus", return_value=True):
            code, text = self.attach(no_window=True)
        self.assertEqual(code, 0)
        self.assertIn("not started", text)

    def test_a_live_process_on_the_port_that_does_not_answer_is_not_replaced(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        self.addCleanup(listener.close)
        write_lock(self.home, listener.getsockname()[1], "n", host="127.0.0.1", window=True)
        with mock.patch.object(launch, "try_focus", return_value=False):
            code, text = self.attach()
        self.assertEqual(code, 0)
        self.assertIn("did not answer", text)
        self.assertIn(str(os.getpid()), text)

    def test_a_live_pid_with_nothing_on_the_port_is_stale(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            free = s.getsockname()[1]  # closed again: nothing listens there
        write_lock(self.home, free, "n", host="127.0.0.1", window=True)
        with mock.patch.object(launch, "try_focus", return_value=False):
            self.assertIsNone(self.attach()[0])  # a reused process id must not block Trigami for ever

    # -- two starts at the same moment --------------------------------------------------------------------
    def test_the_start_guard_lets_one_start_at_a_time(self):
        with StartGuard(self.home) as first:
            self.assertTrue(first.held)
            other = mock.patch.object(lockmod.os, "getpid", return_value=os.getpid() + 1000)
            with other, mock.patch.object(lockmod, "pid_alive", return_value=True):
                with StartGuard(self.home) as second:
                    self.assertFalse(second.held)  # the first one is starting right now
        self.assertFalse((self.home / lockmod.START_NAME).exists())  # released
        with StartGuard(self.home) as again:
            self.assertTrue(again.held)

    def test_a_guard_left_by_a_crash_is_taken_over(self):
        (self.home / lockmod.START_NAME).write_text("99999999")
        with mock.patch.object(lockmod, "pid_alive", return_value=False):
            with StartGuard(self.home) as g:
                self.assertTrue(g.held)
        (self.home / lockmod.START_NAME).write_text(str(os.getpid() + 7))
        old = time.time() - 3600
        os.utime(self.home / lockmod.START_NAME, (old, old))  # old: its owner never finished
        with mock.patch.object(lockmod, "pid_alive", return_value=True):
            with StartGuard(self.home) as g:
                self.assertTrue(g.held)

    def test_main_does_not_start_a_second_server_beside_a_running_web_copy(self):
        """Through main(): a web copy (no window, LAN-style address) runs; opening the app must not call start_instance."""
        (self.home / "gui.json").write_text(json.dumps({"auth_token": "C" * 24}), encoding="utf-8")
        write_lock(self.home, 8780, "n", host="192.0.2.30", scheme="http", window=False, where="http://192.0.2.30:8780/")
        opened = []
        out = io.StringIO()
        with mock.patch.object(launch, "config_home", return_value=self.home), \
                mock.patch.object(launch, "try_focus", return_value=True), \
                mock.patch.object(launch, "start_instance", side_effect=AssertionError("a second copy was started")):
            code = launch.main([], window_opener=lambda url, title, on: opened.append(url) or True,
                               browser_opener=lambda url: opened.append(("browser", url)), out=out)
        self.assertEqual(code, 0)
        self.assertEqual(opened, ["http://192.0.2.30:8780/?t=" + "C" * 24])


# ---- the process sweep with fake processes ---------------------------------------------------------------
class SweepTests(unittest.TestCase):
    PROCS = {  # pid: (parent, name)
        10: (1, "trigami.exe"),       # us
        11: (10, "powershell.exe"),   # a command the run started
        12: (11, "python.exe"),       # what the command started
        13: (10, "claude.exe"),       # a model program
        14: (10, "msedge.exe"),       # the person's browser: never touched
        15: (14, "msedge.exe"),
        16: (14, "crashpad_handler.exe"),  # under a browser: never touched either
        20: (1, "notepad.exe"),       # not ours
        21: (10, "sh"),               # there before the run started
    }

    def test_descendants_walks_the_tree(self):
        self.assertEqual(set(procsweep.descendants(10, self.PROCS)), {11, 12, 13, 14, 15, 16, 21})

    def test_only_new_children_are_ended_and_browsers_are_spared(self):
        base = procsweep.baseline(lambda: self.PROCS, me=10) - {11, 12, 13}  # as if those three started after the run began
        killed = []
        ended = procsweep.kill_new(base, {11, 13}, lister=lambda: self.PROCS, kill=lambda pid: killed.append(pid) or True)
        self.assertEqual(sorted(killed), [11, 12, 13])
        self.assertEqual(sorted(ended), ["claude", "powershell", "python"])
        self.assertNotIn(20, killed)  # not a child of ours
        self.assertNotIn(14, killed)
        self.assertNotIn(16, killed)  # below a browser
        self.assertNotIn(21, killed)  # existed before the run

    def test_a_new_child_the_run_did_not_start_is_left_alone(self):
        """Build 71: another chat's command or a tool server that appeared during the run is new, but it is not the run's."""
        procs = dict(self.PROCS)
        procs[30] = (10, "powershell.exe")  # started meanwhile by something else
        procs[31] = (30, "python.exe")
        base = procsweep.baseline(lambda: self.PROCS, me=10) - {11, 12, 13}
        killed = []
        procsweep.kill_new(base, {11, 13}, lister=lambda: procs, kill=lambda pid: killed.append(pid) or True)
        self.assertEqual(sorted(killed), [11, 12, 13])  # not 30, 31

    def test_nothing_registered_means_nothing_ended(self):
        killed = []
        self.assertEqual(procsweep.kill_new(set(), (), lister=lambda: self.PROCS, kill=lambda pid: killed.append(pid) or True), [])
        self.assertEqual(killed, [])

    def test_a_registered_program_that_is_gone_ends_nothing_else(self):
        killed = []
        procsweep.kill_new(set(), {99}, lister=lambda: self.PROCS, kill=lambda pid: killed.append(pid) or True)
        self.assertEqual(killed, [])

    def test_a_registered_browser_is_still_spared(self):
        killed = []
        procsweep.kill_new(set(), {14}, lister=lambda: self.PROCS, kill=lambda pid: killed.append(pid) or True)
        self.assertEqual(killed, [])

    def test_the_run_scope_drops_finished_programs_and_is_per_run(self):
        done = mock.Mock(pid=41)
        done.poll.return_value = 0
        live = mock.Mock(pid=42)
        live.poll.return_value = None
        mine, theirs = proctrack.RunProcs(), proctrack.RunProcs()
        token = proctrack.bind(mine)
        try:
            proctrack.track(done)
            proctrack.track(live)
        finally:
            proctrack.unbind(token)
        proctrack.track(mock.Mock(pid=43))  # outside any run: recorded nowhere
        self.assertEqual(mine.live_pids(), {42})
        self.assertEqual(theirs.live_pids(), set())
        self.assertIsNone(proctrack.current())

    def test_a_thread_the_run_does_not_own_is_not_attributed_to_it(self):
        scope = proctrack.RunProcs()
        token = proctrack.bind(scope)
        seen = []
        try:
            t = threading.Thread(target=lambda: seen.append(proctrack.current()))  # a plain thread: no context copied
            t.start()
            t.join(5)
        finally:
            proctrack.unbind(token)
        self.assertEqual(seen, [None])

    def test_a_process_that_will_not_die_is_not_reported_as_ended(self):
        ended = procsweep.kill_new(set(), {11}, lister=lambda: {10: (1, "x"), 11: (10, "a.exe")}, kill=lambda pid: False)
        self.assertEqual(ended, [])

    def test_the_real_listing_sees_a_real_child(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.assertIn(child.pid, procsweep.descendants(os.getpid(), procsweep.list_processes()))
            ended = procsweep.kill_new(set(), {child.pid}, kill=lambda pid: procsweep._kill(pid) if pid == child.pid else False)
            self.assertTrue(ended)
            child.wait(timeout=10)
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)

    def test_a_real_child_the_run_did_not_start_survives_the_sweep(self):
        """Build 71: the sweep ends the run's own child and leaves a child started outside the run alone (both are new children of
        this process). Both are ended by recorded pid in the cleanup."""
        mine = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        stranger = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(lambda: (stranger.kill(), stranger.wait(timeout=10)) if stranger.poll() is None else None)
        self.addCleanup(lambda: (mine.kill(), mine.wait(timeout=10)) if mine.poll() is None else None)
        scope = proctrack.RunProcs()
        token = proctrack.bind(scope)
        try:
            proctrack.track(mine)  # what the run's spawn paths do
        finally:
            proctrack.unbind(token)
        ended = procsweep.kill_new(set(), scope.live_pids())
        self.assertTrue(ended)
        mine.wait(timeout=10)
        self.assertIsNone(stranger.poll(), "a program the run did not start was ended")


# ---- cancelable calls -------------------------------------------------------------------------------------
class CancelCtlTests(unittest.TestCase):
    def test_a_slow_call_returns_to_the_caller_as_soon_as_cancel_is_set(self):
        cancel = threading.Event()
        gate = threading.Event()
        late = []
        threading.Timer(0.3, cancel.set).start()
        t0 = time.monotonic()
        with self.assertRaises(cancelctl.CallCanceled):
            cancelctl.run_cancellable(lambda: (gate.wait(10), "late")[1], cancel, discard=late.append)
        self.assertLess(time.monotonic() - t0, 2.0)
        gate.set()
        wait_for(lambda: late)  # the call that finished too late is handed to `discard` (a stream would be closed)
        self.assertEqual(late, ["late"])

    def test_a_quick_call_and_its_errors_pass_through(self):
        cancel = threading.Event()
        self.assertEqual(cancelctl.run_cancellable(lambda: 5, cancel), 5)
        with self.assertRaises(ValueError):
            cancelctl.run_cancellable(lambda: (_ for _ in ()).throw(ValueError("x")), cancel)
        self.assertEqual(cancelctl.run_cancellable(lambda: 7, None), 7)  # no flag: just called

    def test_a_call_made_after_cancel_is_refused_at_once(self):
        cancel = threading.Event()
        cancel.set()
        ran = []
        with self.assertRaises(cancelctl.CallCanceled):
            cancelctl.run_cancellable(lambda: ran.append(1), cancel)
        self.assertEqual(ran, [])

    def test_the_run_flag_is_the_fallback_flag(self):
        flag = threading.Event()
        token = cancelctl.bind(flag)
        try:
            self.assertIs(cancelctl.pick(None), flag)
            other = threading.Event()
            self.assertIs(cancelctl.pick(other), other)
            self.assertFalse(cancelctl.run_is_canceled())
            flag.set()
            self.assertTrue(cancelctl.run_is_canceled())
        finally:
            cancelctl.unbind(token)
        self.assertIsNone(cancelctl.ambient())


class SilentServer:
    """Accepts connections and never answers: an engine that does not respond."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.conns: list = []
        self._stop = False
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.conns.append(conn)

    def close(self):
        self._stop = True
        for c in self.conns:
            try:
                c.close()
            except OSError:
                pass
        self.sock.close()


class ProviderCancelTests(unittest.TestCase):
    MSG = [{"role": "user", "content": "hi"}]

    def setUp(self):
        self.silent = SilentServer()
        self.addCleanup(self.silent.close)

    def provider(self, protocol):
        base = f"http://127.0.0.1:{self.silent.port}" + ("/v1" if protocol == "openai" else "")
        p = make_provider(ModelEntry("silent", base, protocol=protocol, model="m", timeout=60), trust_env=False)
        self.addCleanup(p.close)
        return p

    def cancel_after(self, secs):
        flag = threading.Event()
        threading.Timer(secs, flag.set).start()
        return flag

    def test_a_non_streaming_call_to_a_silent_engine_ends_when_the_run_is_canceled(self):
        for protocol in ("openai", "anthropic", "ollama"):
            with self.subTest(protocol=protocol):
                p = self.provider(protocol)
                flag = self.cancel_after(0.4)
                token = cancelctl.bind(flag)  # the run's own flag; the agent gave the provider none
                try:
                    t0 = time.monotonic()
                    with self.assertRaises(ProviderError) as cm:
                        p.chat(self.MSG, None)
                    self.assertLess(time.monotonic() - t0, 3.0)
                    self.assertIsInstance(cm.exception, cancelctl.CallCanceled)
                finally:
                    cancelctl.unbind(token)

    def test_a_streaming_call_to_a_silent_engine_ends_when_cancel_is_set(self):
        for protocol in ("openai", "anthropic"):
            with self.subTest(protocol=protocol):
                p = self.provider(protocol)
                from trigami.providers.stream import StreamCancel
                cancel = StreamCancel()
                threading.Timer(0.4, cancel.set).start()
                t0 = time.monotonic()
                with self.assertRaises(ProviderError):
                    p.chat(self.MSG, None, on_delta=lambda t: None, cancel=cancel)
                self.assertLess(time.monotonic() - t0, 3.0)

    def test_without_a_cancel_the_call_is_made_as_before(self):
        # (the stub engine answers; nothing is bound, so nothing changes)
        from .stub_server import StubServer
        stub = StubServer().start()
        self.addCleanup(stub.stop)
        stub.queue(OPENAI_PATH, oa_text("hello"))
        p = make_provider(ModelEntry("stub", f"{stub.url}/v1", protocol="openai", model="m", timeout=20), trust_env=False)
        self.addCleanup(p.close)
        self.assertEqual(p.chat(self.MSG, None).text, "hello")


# ---- Cancel through the app: slow command, CLI-style model, silent engine ------------------------------------
def _slow_child():
    """What a shell command or a model program is to the app: a child process that runs for a long time."""
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class CancelRunTests(GuiCase):
    def setUp(self):
        super().setUp()
        self.runner = self.inst.app.runner
        self.runner.STOP_GRACE_S, self.runner.FORCE_AFTER_S = 0.6, 2.5  # the same steps, quicker, so the test is short
        self.children: list = []
        self.addCleanup(self.stop_threads)  # runs after reap (cleanups run last-in first)
        self.addCleanup(self.reap)

    def reap(self):
        for c in self.children:
            if c.poll() is None:
                c.kill()
            c.wait(timeout=10)

    def stop_threads(self):
        """Build 71: no run thread and no stop watchdog may outlive its test: a watchdog left over on this worker used to fire
        during a later test. Fails loudly when one survives."""
        left = []
        for name in ("_watchdog", "_thread"):
            t = getattr(self.runner, name, None)
            if t is not None and t is not threading.current_thread():
                t.join(15)
                if t.is_alive():
                    left.append(t.name)
        self.assertEqual(left, [], "a run or stop-watchdog thread outlived its test")

    def read_call(self):
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "read_file", {"path": "a.txt"})), oa_text("never reached"))

    def cancel_and_time(self):
        t0 = time.monotonic()
        status, _h, body = self.c.post("/api/cancel")
        self.assertEqual(status, 200, body)
        return time.monotonic() - t0, body

    def test_a_slow_command_is_killed_and_the_run_is_stopped_within_seconds(self):
        from trigami.tools import Toolbox

        def slow_read(toolbox, args):  # a command that takes two minutes, like a shell command would
            child = proctrack.track(_slow_child())  # what the shell tool's spawn path does for the run
            self.children.append(child)
            child.wait()  # blocks the run thread exactly as proc.communicate() does
            return "exit code -1"

        self.read_call()
        with mock.patch.object(Toolbox, "read_file", slow_read):
            self.run_task("read it")
            wait_for(lambda: self.children)
            secs, body = self.cancel_and_time()
            last = self.finish_run(10)
        self.assertLess(secs, 6.0)
        self.assertTrue(body["idle"])
        self.assertIsNotNone(self.children[0].poll(), "the command was left running")
        self.assertEqual(last["status"], "canceled")
        self.assertIn("Stopped.", last["final"])
        self.assertIn("did not stop in time, so it was ended", last["final"])
        self.assertIn("Before the stop it did", last["final"])
        self.assertFalse(self.state()["running"])  # back to idle: the message box returns
        self.assertEqual(len(self.chat_requests()), 1)  # no second model call after the cancel

    def test_a_cancel_ends_the_runs_own_command_but_not_a_program_started_outside_the_run(self):
        """Build 71: another chat's command, a tool server or a setup job is a new child of the app too; Cancel must not end it."""
        from trigami.tools import Toolbox
        def slow_read(toolbox, args):
            child = proctrack.track(_slow_child())
            self.children.append(child)
            child.wait()
            return "exit code -1"

        self.read_call()
        with mock.patch.object(Toolbox, "read_file", slow_read):
            self.run_task("read it")
            wait_for(lambda: self.children)
            # Started AFTER the run began (so it is not in the run's baseline), from the test thread (so it is not the run's own):
            # the old sweep ended it with the run's command, exit code 15.
            stranger = _slow_child()
            self.children.append(stranger)
            self.cancel_and_time()
            last = self.finish_run(10)
        self.assertEqual(last["status"], "canceled")
        self.assertIsNotNone(self.children[0].poll(), "the run's own command was left running")
        self.assertIsNone(stranger.poll(), "Cancel ended a program the run did not start")

    def test_a_cli_style_model_stuck_mid_answer_is_stopped(self):
        """A model program (Claude Code, Codex) that never gets a cancel flag from the agent: its process is ended."""
        procs = []

        class CliLike:
            supports_stream = False
            schema_ok = False
            sampling: dict = {}

            def chat(self, messages, tools, **kw):
                child = proctrack.track(_slow_child())  # what the model program's spawn path does
                procs.append(child)
                self_children.append(child)
                child.wait()
                raise ProviderError("claude exited with code 1")

            def close(self):
                pass

        self_children = self.children
        with mock.patch("trigami.session.make_provider", lambda entry, trust_env=True: CliLike()):
            self.run_task("answer slowly")
            wait_for(lambda: procs)
            secs, body = self.cancel_and_time()
            last = self.finish_run(10)
        self.assertLess(secs, 6.0)
        self.assertTrue(body["idle"])
        self.assertIsNotNone(procs[0].poll())
        self.assertEqual(last["status"], "canceled")  # not "provider_error": the failure was the cancel
        self.assertIn("Stopped.", last["final"])

    def test_an_engine_that_never_responds_is_dropped_at_once(self):
        self.stub.first_byte_delay = 8.0
        try:
            self.stub.queue(OPENAI_PATH, oa_text("too late"))
            self.run_task("hello")
            wait_for(lambda: self.chat_requests())
            secs, body = self.cancel_and_time()
            last = self.finish_run(10)
        finally:
            self.stub.first_byte_delay = 0.0
        self.assertLess(secs, 3.0)  # not the 15 seconds of before, and not the engine's own timeout
        self.assertTrue(body["idle"])
        self.assertEqual(last["status"], "canceled")
        self.assertIn("Stopped.", last["final"])
        self.assertIn("Nothing had run yet.", last["final"])
        self.assertIn("did not answer in time", last["final"])

    def test_a_run_nothing_can_stop_is_freed_and_force_stop_is_offered(self):
        from trigami.tools import Toolbox
        hold = threading.Event()
        self.addCleanup(hold.set)
        self.read_call()
        with mock.patch.object(Toolbox, "read_file", lambda toolbox, args: (hold.wait(60), "x")[1]):
            self.run_task("read it")
            wait_for(lambda: self.state()["running"] and self.chat_requests())
            time.sleep(0.3)
            self.assertEqual(projects_api.get_cancel_status(self.inst.app, Request("GET", "/api/cancel/status"))[1],
                             {"running": True, "stopping": False, "can_force": False})
            result = {}
            presser = threading.Thread(target=lambda: result.update(zip(("secs", "body"), self.cancel_and_time())))
            presser.start()
            wait_for(lambda: projects_api.get_cancel_status(self.inst.app, Request("GET", "/x"))[1]["can_force"])  # the second press
            status, body = projects_api.post_force_stop(self.inst.app, Request("POST", "/api/cancel/force", {}, {}))
            presser.join(10)
            last = self.finish_run(10)
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"] and body["idle"])
        self.assertEqual(last["status"], "canceled")
        self.assertIn("Stopped.", last["final"])
        self.assertTrue(last.get("forced"))
        self.assertFalse(self.state()["running"])
        # and the app takes the next task
        self.stub.script.clear()
        self.stub.queue(OPENAI_PATH, oa_text("fine"))
        hold.set()
        self.run_task("again")
        self.assertEqual(self.finish_run(10)["final"], "fine")

    def test_force_stop_with_nothing_running_is_harmless(self):
        status, body = projects_api.post_force_stop(self.inst.app, Request("POST", "/api/cancel/force", {}, {}))
        self.assertEqual((status, body["ok"], body["idle"], body["forced"]), (200, True, True, False))

    def test_a_cancel_that_already_works_still_answers_quickly(self):
        self.stub.queue(OPENAI_PATH, oa_text("quick"))
        self.run_task("hello")
        self.finish_run()
        secs, body = self.cancel_and_time()  # nothing running
        self.assertLess(secs, 1.0)
        self.assertTrue(body["idle"])

    def test_the_wait_before_forcing_is_shorter(self):
        from trigami.ui.runner import Runner
        self.assertLessEqual(Runner.CANCEL_WAIT_S, 6.0)  # was 15
        self.assertLess(Runner.FORCE_AFTER_S, Runner.CANCEL_WAIT_S)


if __name__ == "__main__":
    unittest.main()
