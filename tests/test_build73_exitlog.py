"""Build 73 (item 134): the web UI process logs every exit. The functions are called directly; no real signal is sent."""
import signal
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from trigami.ui import exitlog


class ExitLogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "logs" / "gui.log"
        patcher = mock.patch.dict(exitlog._state, {"path": self.path, "installed": False, "code": None, "handler": None})
        patcher.start()
        self.addCleanup(patcher.stop)

    def text(self):
        return self.path.read_text(encoding="utf-8") if self.path.exists() else ""

    def test_write_line_has_time_pid_and_creates_the_folder(self):
        self.assertTrue(exitlog.write_line(self.path, "hello"))
        t = self.text()
        self.assertRegex(t, r"^=== web UI \d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4} pid=\d+ hello\n$")

    def test_write_line_never_raises(self):
        self.assertFalse(exitlog.write_line(Path(self.tmp.name) / "logs" / "x" / "\0bad", "x"))

    def test_exit_code_words_show_hex(self):
        self.assertEqual(exitlog.exit_code_words(0xC000013A), "code=3221225786 (0xC000013A)")
        self.assertEqual(exitlog.exit_code_words(None), "code=0 (0x0)")
        self.assertIn("1", exitlog.exit_code_words("boom"))

    def test_console_handler_logs_each_event_and_lets_windows_carry_on(self):
        for ctrl, name in ((0, "CTRL_C_EVENT"), (1, "CTRL_BREAK_EVENT"), (2, "CTRL_CLOSE_EVENT"), (5, "CTRL_LOGOFF_EVENT"), (6, "CTRL_SHUTDOWN_EVENT")):
            self.assertIs(exitlog.console_handler(ctrl), False)
            self.assertIn(name, self.text())
        exitlog.console_handler(99)
        self.assertIn("unknown(99)", self.text())

    def test_console_handler_never_raises_even_with_no_log(self):
        exitlog._state["path"] = None
        self.assertIs(exitlog.console_handler(2), False)

    def test_excepthook_logs_the_traceback_then_calls_the_previous_hook(self):
        seen = []
        try:
            raise ValueError("kaboom")
        except ValueError as e:
            exitlog.excepthook(type(e), e, e.__traceback__, lambda *a: seen.append(a))
        self.assertIn("ValueError: kaboom", self.text())
        self.assertEqual(len(seen), 1)

    def test_thread_excepthook_logs_but_skips_systemexit(self):
        seen = []
        t = threading.Thread(name="worker-x")
        args = mock.Mock(exc_type=RuntimeError, exc_value=RuntimeError("bad"), exc_traceback=None, thread=t)
        exitlog.thread_excepthook(args, lambda a: seen.append(a))
        self.assertIn("thread worker-x", self.text())
        before = self.text()
        args2 = mock.Mock(exc_type=SystemExit, exc_value=SystemExit(), exc_traceback=None, thread=t)
        exitlog.thread_excepthook(args2, lambda a: seen.append(a))
        self.assertEqual(self.text(), before)
        self.assertEqual(len(seen), 2)

    def test_signal_wrapper_logs_then_calls_the_old_handler(self):
        calls = []
        h = exitlog.signal_wrapper("SIGINT", lambda s, f: calls.append(s))
        h(signal.SIGINT, None)
        self.assertIn("signal SIGINT", self.text())
        self.assertEqual(calls, [signal.SIGINT])

    def test_atexit_line_names_the_code_when_known(self):
        exitlog._state["code"] = 7
        exitlog._atexit()
        self.assertIn("atexit", self.text())
        self.assertIn("code=7 (0x7)", self.text())

    def test_run_logs_a_normal_return_with_its_code(self):
        with mock.patch.object(exitlog, "install"):
            self.assertEqual(exitlog.run(lambda: 3, self.tmp.name), 3)
        self.assertIn("returned normally; code=3", self.text())

    def test_run_logs_systemexit_keyboardinterrupt_and_exceptions_and_reraises(self):
        def boom():
            raise RuntimeError("nope")

        def quit_():
            raise SystemExit(4)

        def ctrl_c():
            raise KeyboardInterrupt()

        with mock.patch.object(exitlog, "install"):
            with self.assertRaises(SystemExit):
                exitlog.run(quit_, self.tmp.name)
            with self.assertRaises(KeyboardInterrupt):
                exitlog.run(ctrl_c, self.tmp.name)
            with self.assertRaises(RuntimeError):
                exitlog.run(boom, self.tmp.name)
        t = self.text()
        self.assertIn("SystemExit raised; code=4", t)
        self.assertIn("KeyboardInterrupt reached the top", t)
        self.assertIn("RuntimeError", t)

    def test_log_path_is_logs_gui_log_in_the_home(self):
        self.assertEqual(exitlog.log_path("/h"), Path("/h") / "logs" / "gui.log")


if __name__ == "__main__":
    unittest.main()
