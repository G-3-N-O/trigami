"""Build 38a: scratch files a run made are moved to .scratch/ before it reports done (trigami/tidy.py).

The fixture is modeled on the Block Game folder a small model left behind on a Windows test PC (patch_*.py, check_ui.py,
dbg_name.py, build_out.txt, a PyInstaller build/ and .spec, __pycache__): fake files in a temp directory."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.gate_helpers import GateCase, ScriptProvider, call, say
from tests import test_job as tj
from tests.test_job import done_summary, ms, needs_git
from trigami.tidy import Tidy, looks_like_scratch, summary_line, walk

SCRATCH_FILES = ["patch_ui.py", "patch_hold.py", "patch_check2.py", "check_ui.py", "dbg_name.py", "build_out.txt",
                 "build_err.txt", "inno_out.txt", "iss_err.txt", "out.txt", "status_probe.txt", "tmp_notes.txt",
                 "run.log"]
KEPT_FILES = ["ui_head.py", "smoke.py", "run_game.py", "DELIVERABLES.md", "sparkstack.iss", "README.md",
              "spark_stack/logic.py", "spark_stack/ui.py", "spark_stack/__init__.py", "tests/test_logic.py",
              "tests/conftest.py", "tests/check_extra.py", "dist/SparkStack.exe", "installer/SparkStack-Setup-1.0.0.exe",
              "screenshots/1_title.png", "test_helpers.py"]


def put(root: Path, rel: str, text: str = "x") -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


class TidyBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def exists(self, rel: str) -> bool:
        return (self.root / rel).exists()


class ClassifierTests(unittest.TestCase):
    def test_names_that_read_as_scratch(self):
        for name in SCRATCH_FILES + ["spark_stack/__pycache__/ui.cpython-312.pyc", "a/b/fix_names.py",
                                     "scratch_a.py", "probe_net.py", "server.tmp", "x_debug.txt", "debug.log"]:
            self.assertTrue(looks_like_scratch(name), name)

    def test_names_that_are_kept(self):
        for name in KEPT_FILES + ["main.py", "app/fixtures.py", "prefix_tool.py", "checker.py", "check.py", "patch.py",
                                  "notes.txt", "config.json", ".gitignore", "dist/patch_x.py", ".scratch/a/patch_x.py"]:
            self.assertFalse(looks_like_scratch(name), name)


class TidyTests(TidyBase):
    def project(self):
        for rel in KEPT_FILES:
            put(self.root, rel)
        put(self.root, "patch_old.py", "from an earlier session")  # existed before the run: never touched

    def run_mess(self, keep_text="build a block game"):
        self.project()
        tidy = Tidy(self.root, run_id="run-test")
        tidy.start()
        for rel in SCRATCH_FILES:
            put(self.root, rel)
        put(self.root, "spark_stack/__pycache__/ui.cpython-312.pyc")
        put(self.root, "spark_stack/__pycache__/logic.cpython-312.pyc")
        put(self.root, "tests/__pycache__/test_logic.cpython-312.pyc")
        for rel in ("build/SparkStack/warn-SparkStack.txt", "build/SparkStack/Analysis-00.toc", "build/SparkStack/PKG-00.toc",
                    "build/SparkStack/xref-SparkStack.html", "SparkStack.spec"):
            put(self.root, rel)
        return tidy, tidy.finish(keep_text)

    def test_scratch_made_in_the_run_moves_and_everything_else_stays(self):
        _tidy, out = self.run_mess()
        moved = set(out["moved"])
        for rel in SCRATCH_FILES:
            self.assertIn(rel, moved)
            self.assertFalse(self.exists(rel), rel)
            self.assertTrue(self.exists(f".scratch/run-test/{rel}"), rel)  # relative path kept
        for rel in KEPT_FILES + ["patch_old.py"]:
            self.assertTrue(self.exists(rel), f"{rel} must stay")
        self.assertNotIn("patch_old.py", moved)
        self.assertTrue(self.exists(".scratch/run-test/build/SparkStack/warn-SparkStack.txt"))
        self.assertTrue(self.exists(".scratch/run-test/SparkStack.spec"))
        self.assertTrue(self.exists(".scratch/run-test/spark_stack/__pycache__/ui.cpython-312.pyc"))
        self.assertTrue(self.exists(".scratch/run-test/tests/__pycache__/test_logic.cpython-312.pyc"))
        self.assertFalse(self.exists("build"), "the emptied build/ folder is removed")
        self.assertFalse(self.exists("spark_stack/__pycache__"))
        self.assertTrue(self.exists("tests"), "tests/ existed before and stays")
        self.assertEqual(out["dest"], ".scratch/run-test")

    def test_summary_line_format(self):
        _tidy, out = self.run_mess()
        line = out["line"]
        self.assertTrue(line.startswith(f"Tidied up: moved {len(out['moved'])} scratch files to .scratch/run-test/: "), line)
        self.assertIn("check_ui.py", line)
        self.assertIn("build/ (4 files)", line)
        self.assertIn("__pycache__ (3 files)", line)
        self.assertIn("+", line)  # more than the names shown
        self.assertEqual(summary_line(["patch_ui.py", "debug_calc.py"], ".scratch/job-1"),
                         "Tidied up: moved 2 scratch files to .scratch/job-1/: patch_ui.py, debug_calc.py")
        self.assertEqual(summary_line(["out.txt"], ".scratch/r"),
                         "Tidied up: moved 1 scratch file to .scratch/r/: out.txt")

    def test_a_file_the_task_names_stays(self):
        _tidy, out = self.run_mess("Write the game, then run check_ui.py and keep Patch_Hold.py around")
        self.assertTrue(self.exists("check_ui.py"))
        self.assertTrue(self.exists("patch_hold.py"))
        self.assertNotIn("check_ui.py", out["moved"])
        self.assertIn("patch_ui.py", out["moved"])

    def test_a_file_a_kept_file_imports_or_names_stays(self):
        self.project()
        tidy = Tidy(self.root, run_id="r")
        tidy.start()
        put(self.root, "check_rules.py", "def ok(): return True")
        put(self.root, "fix_names.py", "def go(): pass")
        put(self.root, "debug_calc.py", "print(1)")
        put(self.root, "app.py", "from check_rules import ok\n")
        put(self.root, "run.bat", "python fix_names.py\n")
        out = tidy.finish("")
        self.assertEqual(out["moved"], ["debug_calc.py"])
        self.assertTrue(self.exists("check_rules.py") and self.exists("fix_names.py"))

    def test_pyinstaller_build_stays_without_dist_or_when_it_existed_before(self):
        put(self.root, "main.py")
        tidy = Tidy(self.root, run_id="r")
        tidy.start()
        put(self.root, "build/app/warn-app.txt")
        put(self.root, "app.spec")
        self.assertEqual(tidy.finish(""), {"moved": [], "dest": "", "line": ""})  # no dist/: build/ might be the product
        self.assertTrue(self.exists("build/app/warn-app.txt"))
        # build/ existed before the run: its files are not this run's
        tidy2 = Tidy(self.root, run_id="r2")
        tidy2.start()
        put(self.root, "dist/app.exe")
        put(self.root, "build/app/Analysis-00.toc")
        self.assertEqual(tidy2.finish("")["moved"], [])

    def test_an_incomplete_before_walk_trusts_only_the_toolbox_list(self):
        put(self.root, "main.py")
        put(self.root, "patch_a.py")  # unknown origin
        tidy = Tidy(self.root, run_id="r")
        tidy.start()
        tidy.complete = False  # the before-walk was cut short
        put(self.root, "patch_b.py")
        put(self.root, "debug_c.py")
        out = tidy.finish("", {str((self.root / "patch_b.py").resolve()): "hash"})
        self.assertEqual(out["moved"], ["patch_b.py"])
        self.assertTrue(self.exists("patch_a.py") and self.exists("debug_c.py"))

    def test_a_cut_short_scan_keeps_everything_except_caches(self):
        self.project()
        tidy = Tidy(self.root, run_id="r")
        tidy.start()
        put(self.root, "debug_calc.py", "print(1)")
        put(self.root, "spark_stack/__pycache__/ui.cpython-312.pyc")
        with mock.patch("trigami.tidy.SCAN_FILE_LIMIT", 2):
            out = tidy.finish("")
        self.assertEqual(out["moved"], ["spark_stack/__pycache__/ui.cpython-312.pyc"])
        self.assertTrue(self.exists("debug_calc.py"))

    def test_a_big_kept_file_means_the_scan_was_cut_short(self):
        self.project()
        tidy = Tidy(self.root, run_id="r")
        tidy.start()
        put(self.root, "debug_calc.py", "print(1)")
        put(self.root, "big.py", "# imports debug_calc\n" + "x = 1\n" * 50)
        with mock.patch("trigami.tidy.SCAN_BYTES", 10):
            out = tidy.finish("")
        self.assertEqual(out["moved"], [])
        self.assertTrue(self.exists("debug_calc.py"))

    def test_a_log_in_an_existing_app_folder_stays_but_one_in_a_new_folder_moves(self):
        self.project()
        put(self.root, "app_data/readme.txt")
        tidy = Tidy(self.root, run_id="r")
        tidy.start()
        put(self.root, "app_data/server.log")  # the app under test writes its own log here
        put(self.root, "newdir/run.log")
        put(self.root, "root.log")
        out = tidy.finish("")
        self.assertEqual(sorted(out["moved"]), ["newdir/run.log", "root.log"])
        self.assertTrue(self.exists("app_data/server.log"))
        self.assertFalse(looks_like_scratch("app_data/server.log"))
        self.assertTrue(looks_like_scratch("app_data/server.log", set()))

    def test_an_incomplete_before_walk_does_not_remove_folders(self):
        put(self.root, "main.py")
        (self.root / "old_empty").mkdir()
        tidy = Tidy(self.root, run_id="r")
        tidy.start()
        tidy.complete = False
        put(self.root, "old_empty/patch_b.py")
        out = tidy.finish("", {str((self.root / "old_empty" / "patch_b.py").resolve()): "hash"})
        self.assertEqual(out["moved"], ["old_empty/patch_b.py"])
        self.assertTrue((self.root / "old_empty").is_dir())

    def test_chain_clean_accepts_a_differently_spelled_workspace(self):
        put(self.root, "main.py")
        tidy = Tidy(self.root / "." / "", run_id="r")
        self.assertTrue(tidy._chain_clean(self.root / "main.py"))
        self.assertTrue(tidy._chain_clean(self.root))

    def test_a_link_on_the_path_keeps_the_file(self):
        put(self.root, "main.py")
        tidy = Tidy(self.root, run_id="r")
        tidy.start()
        put(self.root, "linked/patch_x.py")
        put(self.root, "plain/patch_y.py")
        from trigami import sandbox
        real = sandbox.is_reparse_point
        with mock.patch.object(sandbox, "is_reparse_point",
                               lambda p: Path(p).name == "linked" or real(p)):
            out = tidy.finish("")
        self.assertEqual(out["moved"], ["plain/patch_y.py"])
        self.assertTrue(self.exists("linked/patch_x.py"))

    def test_a_scratch_destination_that_is_a_link_stops_the_move(self):
        put(self.root, "main.py")
        tidy = Tidy(self.root, run_id="r")
        tidy.start()
        put(self.root, "patch_x.py")
        from trigami import sandbox
        real = sandbox.is_reparse_point
        with mock.patch.object(sandbox, "is_reparse_point", lambda p: Path(p).name == ".scratch" or real(p)):
            out = tidy.finish("")
        self.assertEqual(out["moved"], [])
        self.assertTrue(self.exists("patch_x.py"))

    def test_a_second_tidy_with_the_same_id_does_not_overwrite(self):
        put(self.root, "main.py")
        for text in ("one", "two"):
            tidy = Tidy(self.root, run_id="same")
            tidy.start()
            put(self.root, "patch_x.py", text)
            self.assertEqual(tidy.finish("")["moved"], ["patch_x.py"])
        base = self.root / ".scratch" / "same"
        self.assertEqual((base / "patch_x.py").read_text(), "one")
        self.assertEqual((base / "patch_x.py.1").read_text(), "two")

    def test_nothing_changes_without_a_start_or_when_nothing_is_scratch(self):
        put(self.root, "main.py")
        self.assertEqual(Tidy(self.root).finish("")["moved"], [])
        tidy = Tidy(self.root)
        tidy.start()
        put(self.root, "game.py")
        self.assertEqual(tidy.finish(""), {"moved": [], "dest": "", "line": ""})

    def test_the_walk_never_enters_git_or_harness_folders(self):
        put(self.root, ".git/patch_x.py")
        put(self.root, ".scratch/r/patch_y.py")
        put(self.root, "node_modules/p/debug_z.py")
        files, _dirs, complete = walk(self.root)
        self.assertEqual(files, {})
        self.assertTrue(complete)


class AgentTidyTests(GateCase):
    def test_a_done_run_moves_its_scratch_and_says_so(self):
        (self.root / "patch_before.py").write_text("old")
        tidy = Tidy(self.root, run_id="run-a")
        provider = ScriptProvider(
            call("write_file", path="app.py", content="print('hi')"),
            call("write_file", path="patch_ui.py", content="print('patch')"),
            call("write_file", path="debug_calc.py", content="print('dbg')"),
            say("The app is done."), say("The app is done."))
        result = self.agent(provider, tidy=tidy).run("write app.py")
        self.assertEqual(result.status, "done")
        self.assertTrue(result.final.startswith("The app is done."))
        self.assertIn("Tidied up: moved 2 scratch files to .scratch/run-a/: ", result.final)
        self.assertIn("patch_ui.py", result.tidied)
        self.assertTrue((self.root / "app.py").exists())
        self.assertTrue((self.root / "patch_before.py").exists())
        self.assertFalse((self.root / "patch_ui.py").exists())
        self.assertTrue((self.root / ".scratch/run-a/debug_calc.py").exists())

    def test_a_run_that_stops_at_the_step_limit_with_nothing_open_is_tidied_too(self):
        # Build 40: it used to be tidied only on "done".
        tidy = Tidy(self.root, run_id="run-c")
        provider = ScriptProvider(call("write_file", path="app.py", content="print('hi')"),
                                  call("write_file", path="patch_ui.py", content="print('patch')"))
        result = self.agent(provider, tidy=tidy, max_steps=2).run("write app.py")
        self.assertEqual(result.status, "budget")
        self.assertIn("patch_ui.py", result.tidied)
        self.assertFalse((self.root / "patch_ui.py").exists())
        self.assertTrue((self.root / ".scratch/run-c/patch_ui.py").exists())

    def test_a_task_that_names_the_file_keeps_it(self):
        tidy = Tidy(self.root, run_id="run-b")
        provider = ScriptProvider(call("write_file", path="check_ui.py", content="print(1)"), say("done"), say("done"))
        result = self.agent(provider, tidy=tidy).run("write check_ui.py that checks the window")
        self.assertEqual(result.tidied, "")
        self.assertEqual(result.final, "done")
        self.assertTrue((self.root / "check_ui.py").exists())

    def test_off_by_default_and_not_for_an_unfinished_run(self):
        provider = ScriptProvider(call("write_file", path="patch_x.py", content="1"), say("done"), say("done"))
        self.agent(provider).run("write something")
        self.assertTrue((self.root / "patch_x.py").exists())

    def test_the_system_prompt_tells_the_model_where_scratch_goes(self):
        tidy = Tidy(self.root)
        provider = ScriptProvider(say("done"))
        self.agent(provider, tidy=tidy).run("hello")
        system = str(provider.calls[0][0][0]["content"])
        self.assertIn(str(Path(self.root).resolve() / ".scratch"), system)  # build 76 (item 172): absolute path
        self.assertNotIn("NOT proof", system)  # build 40: the windowed-program line only comes with a packaging task
        provider = ScriptProvider(say("done"), say("done"), say("done"))
        self.agent(provider, tidy=tidy).run("build the exe for the app and package it")
        self.assertIn("NOT proof", str(provider.calls[0][0][0]["content"]))


@needs_git
class JobTidyTests(tj.Tmp):
    def setUp(self):
        tj.Tmp.setUp(self)
        (self.ws / "readme.txt").write_text("start", encoding="utf-8")
        self.events, self.tasks, self.tests = [], [], []

    loop, notes = tj.LoopTests.loop, tj.LoopTests.notes

    def test_a_passed_milestone_moves_scratch_before_the_commit(self):
        def run(task, context, plan, base):
            (self.ws / "game.py").write_text("print('game')", encoding="utf-8")
            (self.ws / "patch_ui.py").write_text("print('p')", encoding="utf-8")
            (self.ws / "build_out.txt").write_text("log", encoding="utf-8")
            return done_summary(base=base)
        lp = self.loop(run, ms("Only"))
        p = lp.start("make a game", "stub", job_id="abc123")
        self.assertEqual(p.state, "done", p.reason)
        self.assertTrue((self.ws / "game.py").exists())
        self.assertFalse((self.ws / "patch_ui.py").exists())
        self.assertTrue((self.ws / ".scratch/job-abc123/patch_ui.py").exists())
        tracked = lp.git.run("ls-files")[1]
        self.assertIn("game.py", tracked)
        self.assertNotIn("patch_ui.py", tracked)
        line = [n for n in self.notes() if n.startswith("Tidied up:")]
        self.assertEqual(len(line), 1, self.notes())
        self.assertIn("moved 2 scratch files to .scratch/job-abc123/", line[0])
        self.assertIn("Tidied up:", p.milestones[0]["digest"])

    def test_a_file_a_milestone_test_or_goal_names_stays(self):
        def run(task, context, plan, base):
            (self.ws / "check_game.py").write_text("print('ok')", encoding="utf-8")
            (self.ws / "fix_it.py").write_text("print('x')", encoding="utf-8")
            return done_summary(base=base)
        lp = self.loop(run, ms("Only", test="python check_game.py"))
        p = lp.start("make a game, keep fix_it.py", "stub", job_id="j1")
        self.assertEqual(p.state, "done", p.reason)
        self.assertTrue((self.ws / "check_game.py").exists())
        self.assertTrue((self.ws / "fix_it.py").exists())
        self.assertEqual([n for n in self.notes() if n.startswith("Tidied up:")], [])


if __name__ == "__main__":
    unittest.main()
