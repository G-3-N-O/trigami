"""Build 38a: "the process is still running" is not proof for a GUI app or a packaged exe.

On Spark Stack the check "the exe launched and stayed alive" passed while the exe showed PyInstaller's "Unhandled
exception in script" dialog. The gate and the job's acceptance check now need a real signal: the app's own exit code
from a smoke run, an import check, or a window title that is not an error. A source patch made after the last
packaging step triggers a re-run nudge."""

import tempfile
import unittest
from pathlib import Path

from tests import test_job as tj
from tests.test_job import done_summary, ms, needs_git
from trigami.gate import (GATE_STALE_BUILD, Gate, alive_only, error_dialog, launches_program, proves, strong_signal,
                          validating_run)

ALIVE_CMD = "Start-Process dist\\SparkStack.exe; Start-Sleep 3; Get-Process SparkStack | Select-Object Responding"
SMOKE_CMD = "dist\\SparkStack.exe --smoke-test"
IMPORT_CMD = 'python -c "import spark_stack.ui; spark_stack.ui.main"'
STEP = "Verify the packaged exe launches"


def rec(command, text, code=0):
    return {"command": command, "code": code, "text": f"exit code {code}\n{text}"}


class SignalTests(unittest.TestCase):
    def test_what_counts_as_a_launch(self):
        self.assertTrue(launches_program(ALIVE_CMD))
        self.assertTrue(launches_program("Get-Process SparkStack"))
        self.assertTrue(launches_program("cd dist && start SparkStack.exe"))
        self.assertTrue(launches_program("python -c \"import subprocess; subprocess.Popen(['a.exe'])\""))

    def test_words_that_only_appear_in_a_command_are_not_launches(self):
        for cmd in ("pytest -k popen", "python -m unittest tests.test_tasklist", "python -m pytest -k start", "echo restart now"):
            self.assertFalse(launches_program(cmd), cmd)

    def test_error_dialogs_are_recognized(self):
        self.assertTrue(error_dialog("MainWindowTitle: Unhandled exception in script"))
        self.assertTrue(error_dialog("Fatal error detected\nFailed to execute script 'main'"))
        self.assertTrue(error_dialog("MainWindowTitle: Error"))
        self.assertTrue(error_dialog("Window title = Traceback"))
        self.assertFalse(error_dialog("MainWindowTitle: Spark Stack"))
        self.assertFalse(error_dialog("0 errors found"))

    def test_strong_signals(self):
        self.assertTrue(strong_signal(SMOKE_CMD, "smoke ok"))
        self.assertTrue(strong_signal("dist\\app.exe --version", "1.2.0"))
        self.assertTrue(strong_signal(IMPORT_CMD, ""))
        self.assertTrue(strong_signal(ALIVE_CMD, "MainWindowTitle: Spark Stack"))
        self.assertFalse(strong_signal(SMOKE_CMD, "smoke ok", code=1))
        self.assertFalse(strong_signal(SMOKE_CMD, "Unhandled exception in script"))
        self.assertFalse(strong_signal(ALIVE_CMD, "Responding: True"))
        self.assertFalse(strong_signal(ALIVE_CMD, "MainWindowTitle: Error"))
        self.assertTrue(alive_only(ALIVE_CMD, "SparkStack is still running"))
        self.assertFalse(alive_only(SMOKE_CMD, "ok"))

    def test_a_bare_smoke_run_of_a_windowed_exe_proves_nothing(self):
        # A GUI-subsystem exe started from the shell returns at once with exit code 0 and prints nothing.
        self.assertFalse(strong_signal(SMOKE_CMD, "exit code 0\n"))
        self.assertFalse(validating_run(rec(SMOKE_CMD, "")))
        self.assertFalse(proves(rec(SMOKE_CMD, ""), STEP))
        self.assertTrue(strong_signal(SMOKE_CMD, "exit code 0\nSparkStack 1.2 smoke ok"))
        waited = ("$p = Start-Process dist\\SparkStack.exe -ArgumentList --smoke-test -Wait -PassThru; "
                  "exit $p.ExitCode")
        self.assertTrue(strong_signal(waited, "exit code 0\n"))
        self.assertTrue(proves(rec(waited, ""), STEP))
        self.assertFalse(strong_signal("Start-Process dist\\SparkStack.exe --smoke-test", "exit code 0\n"))
        self.assertTrue(strong_signal("python app.py --smoke-test", "exit code 0\n"))  # an interpreter reports its own code

    def test_validating_run(self):
        self.assertFalse(validating_run(rec(ALIVE_CMD, "SparkStack is still running")))
        self.assertFalse(validating_run(rec("check_alive.ps1; Start-Process dist\\a.exe", "process is running")))
        self.assertTrue(validating_run(rec(SMOKE_CMD, "smoke ok")))
        self.assertTrue(validating_run(rec(ALIVE_CMD, "MainWindowTitle: Spark Stack")))
        self.assertFalse(validating_run(rec(SMOKE_CMD, "smoke ok\nMainWindowTitle: Unhandled exception in script")))
        self.assertTrue(validating_run(rec("python smoke_test.py", "smoke ok")))  # not a launch: unchanged


class GateGuiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.gate = Gate(Path(self._tmp.name))
        self.gate.plan_changed([STEP], [False], "set")

    def run_shell(self, command, text, code=0):
        self.gate.on_result("shell", {"command": command}, "ok", f"exit code {code}\n{text}")

    def test_alive_only_evidence_is_refused_for_a_gui_step(self):
        self.run_shell(ALIVE_CMD, "SparkStack is still running\nResponding: True")
        why = self.gate.check_done(1, STEP)
        self.assertIn("error: step 1 cannot be marked done yet", why)
        self.assertIn("no passing test run", why)

    def test_a_clean_exit_of_a_launch_the_step_names_is_not_proof(self):
        step = "Run SparkStack.exe and check it starts"
        self.gate.plan_changed([step], [False], "set")
        self.run_shell("Start-Process dist\\SparkStack.exe", "")
        self.assertIsNotNone(self.gate.check_done(1, step))

    def test_a_step_that_names_the_built_exe_is_not_satisfied_by_the_exe_existing(self):
        step = "Verify dist/SparkStack.exe launches"
        self.gate.plan_changed([step], [False], "set")
        exe = Path(self._tmp.name) / "dist" / "SparkStack.exe"
        exe.parent.mkdir()
        exe.write_text("MZ")  # PyInstaller just built it
        self.gate.on_result("shell", {"command": "pyinstaller app.spec"}, "ok", "exit code 0\nbuilt")
        self.run_shell(ALIVE_CMD, "SparkStack is still running")
        self.assertIsNotNone(self.gate.check_done(1, step))
        self.run_shell(SMOKE_CMD + " --self-test", "smoke ok")
        self.assertIsNone(self.gate.check_done(1, step))

    def test_a_smoke_run_exit_code_0_is_accepted(self):
        self.run_shell(SMOKE_CMD, "smoke ok")
        self.assertIsNone(self.gate.check_done(1, STEP))

    def test_an_import_check_is_accepted(self):
        self.run_shell(IMPORT_CMD, "")
        self.assertIsNone(self.gate.check_done(1, STEP))

    def test_an_error_dialog_title_is_refused(self):
        self.run_shell(ALIVE_CMD + " | Format-List MainWindowTitle", "MainWindowTitle: Unhandled exception in script")
        self.assertIsNotNone(self.gate.check_done(1, STEP))
        self.run_shell(SMOKE_CMD, "ok\nMainWindowTitle: Fatal error detected")
        self.assertIsNotNone(self.gate.check_done(1, STEP))

    def test_a_window_title_that_is_not_an_error_is_accepted(self):
        self.run_shell(ALIVE_CMD, "MainWindowTitle: Spark Stack")
        self.assertIsNone(self.gate.check_done(1, STEP))

    def test_proves_rejects_a_launch_with_an_error_dialog_even_with_a_test_summary(self):
        self.assertFalse(proves(rec("python -m unittest", "Ran 3 tests in 0.1s\n\nOK\nFatal error detected"), "Run the tests"))
        self.assertTrue(proves(rec("python -m unittest", "Ran 3 tests in 0.1s\n\nOK"), "Run the tests"))


class StaleBuildTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.gate = Gate(Path(self._tmp.name))

    def shell(self, command, text="ok", code=0):
        self.gate.on_result("shell", {"command": command}, "ok", f"exit code {code}\n{text}")

    def write(self, path):
        self.gate.on_result("write_file", {"path": path, "content": "x"}, "ok", "wrote")

    def test_a_patch_after_the_last_build_holds_the_final_answer(self):
        self.write("spark_stack/ui.py")
        self.shell("pyinstaller --onefile run_game.py", "built")
        self.shell(SMOKE_CMD, "smoke ok")
        self.assertIsNone(self.gate.final_problem())
        self.write("spark_stack/ui.py")  # a later patch deletes main()
        kind, message = self.gate.final_problem()
        self.assertEqual(kind, "stale_build")
        self.assertIn("pyinstaller --onefile run_game.py", message)
        self.assertIn("smoke test", message)
        self.assertEqual(message, GATE_STALE_BUILD.format(build="pyinstaller --onefile run_game.py"))

    def test_an_alive_check_does_not_clear_the_nudge(self):
        self.shell("pyinstaller app.spec", "built")
        self.write("app/ui.py")
        self.shell(ALIVE_CMD, "SparkStack is still running")
        self.assertEqual(self.gate.final_problem()[0], "stale_build")

    def test_a_real_check_after_the_patch_clears_it(self):
        self.shell("pyinstaller app.spec", "built")
        self.write("app/ui.py")
        self.shell(IMPORT_CMD, "")
        self.assertIsNone(self.gate.final_problem())

    def test_a_rebuild_needs_a_check_too(self):
        self.shell("pyinstaller app.spec", "built")
        self.write("app/ui.py")
        self.shell("pyinstaller app.spec", "built")
        self.assertEqual(self.gate.final_problem()[0], "stale_build")
        self.shell(SMOKE_CMD, "smoke ok")
        self.assertIsNone(self.gate.final_problem())

    def test_writes_before_any_build_and_non_source_files_do_not_trigger_it(self):
        self.write("app/ui.py")
        self.assertIsNone(self.gate.final_problem())
        self.shell("pyinstaller app.spec", "built")
        self.write("README.md")
        self.assertIsNone(self.gate.final_problem())

    def test_a_source_file_changed_by_a_command_counts_as_a_late_patch(self):
        root = Path(self._tmp.name)
        (root / "spark_stack").mkdir()
        ui = root / "spark_stack" / "ui.py"
        ui.write_text("def main():\n    pass\n")
        self.shell("pyinstaller app.spec", "built")
        (root / "dist").mkdir()
        (root / "dist" / "app.exe").write_text("MZ")  # build output is not source
        self.shell("dir", "files")
        self.assertIsNone(self.gate.final_problem())
        ui.write_text("# patched by patch_ui.py: main() deleted\n")  # no write_file call: a script did it
        self.shell("python patch_ui.py", "patched")
        self.assertEqual(self.gate.final_problem()[0], "stale_build")
        self.shell(SMOKE_CMD, "smoke ok")
        self.assertIsNone(self.gate.final_problem())
        self.shell("dir", "files")  # the same change is not counted twice
        self.assertIsNone(self.gate.final_problem())

    def test_a_failed_build_is_not_a_packaging_step(self):
        self.shell("pyinstaller app.spec", "boom", code=1)
        self.write("app/ui.py")
        self.assertEqual(self.gate.last_build, 0)


@needs_git
class AcceptanceTests(tj.Tmp):
    def setUp(self):
        tj.Tmp.setUp(self)
        (self.ws / "readme.txt").write_text("start", encoding="utf-8")
        self.events, self.tasks, self.tests = [], [], []

    loop = tj.LoopTests.loop

    def run_job(self, test_cmd, output):
        def run(task, context, plan, base):
            (self.ws / "app.py").write_text("print(1)", encoding="utf-8")
            return done_summary(base=base)
        lp = self.loop(run, ms("Only", test=test_cmd), test_results=[(True, output)] * 3)
        return lp.start("make an app", "stub")

    def test_a_passing_test_run_naming_popen_passes_the_milestone(self):
        p = self.run_job("pytest -k popen", "3 passed in 0.2s")
        self.assertEqual(p.state, "done", p.reason)
        self.assertTrue(launches_program("dist\\SparkStack.exe", "SparkStack is still running"))
        self.assertFalse(launches_program("dist\\tool.exe input.txt", "converted 3 files"))
        self.assertFalse(launches_program('"C:\\Py\\python.exe" -m unittest', "OK"))
        self.assertFalse(launches_program("pyinstaller app.spec", "built dist\\app.exe is running"))

    def test_a_check_that_only_shows_the_exe_is_alive_fails_the_milestone(self):
        p = self.run_job(ALIVE_CMD, "SparkStack is still running")
        self.assertEqual(p.state, "failed")
        self.assertIn("only shows the program is still running", p.milestones[0]["notes"])

    def test_an_error_dialog_in_the_output_fails_the_milestone(self):
        p = self.run_job(ALIVE_CMD + " | Format-List MainWindowTitle", "MainWindowTitle: Unhandled exception in script")
        self.assertEqual(p.state, "failed")
        self.assertIn("error dialog", p.milestones[0]["notes"])

    def test_a_bare_smoke_run_of_a_windowed_exe_fails_the_milestone(self):
        p = self.run_job(SMOKE_CMD, "exit code 0\n")
        self.assertEqual(p.state, "failed")
        self.assertIn("Start-Process", p.milestones[0]["notes"])

    def test_a_waited_smoke_run_passes(self):
        p = self.run_job("$p = Start-Process dist\\SparkStack.exe -ArgumentList --smoke-test -Wait -PassThru; exit $p.ExitCode", "")
        self.assertEqual(p.state, "done", p.reason)

    def test_a_smoke_run_passes(self):
        p = self.run_job(SMOKE_CMD, "smoke ok")
        self.assertEqual(p.state, "done", p.reason)

    def test_the_planner_is_told_not_to_test_with_still_running(self):
        from trigami.job import planner as pl
        self.assertIn("never test that the process is still running", pl.PLAN_SYSTEM)


if __name__ == "__main__":
    unittest.main()
