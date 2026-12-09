"""Build 54 (1.9.3): the page check, longer build timeouts, auto-resume on a budget report, "Just me" installs, the guided
Claude setup, easier ChatGPT errors and the optional full log."""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from trigami import __version__, brand, fulllog, installscope, longcmd, pagecheck
from trigami.gate import Gate, reports_budget_out
from trigami.policy import Policy

from ._rmtree_wait import cleanup_wait, wait_exit

ROOT = Path(__file__).resolve().parent.parent


# ---- 1. the page check ----------------------------------------------------------------------------------------------
class JudgeTests(unittest.TestCase):
    def test_an_error_fails_even_when_buttons_work(self):
        ok, text = pagecheck.judge(["Uncaught SyntaxError: Cannot use import statement outside a module (app.js:1)"],
                                   [{"label": "New game", "changed": True}], False)
        self.assertFalse(ok)
        self.assertTrue(text.startswith(pagecheck.FAIL_MARK))
        self.assertIn("import statement", text)

    def test_controls_that_all_do_nothing_fail(self):
        ok, text = pagecheck.judge([], [{"label": "Start", "changed": False}, {"label": "Reset", "changed": False}], False)
        self.assertFalse(ok)
        self.assertIn("none of them changed anything", text)

    def test_some_dead_controls_are_only_a_warning(self):
        ok, text = pagecheck.judge([], [{"label": "Start", "changed": True}, {"label": "Help", "changed": False}], False)
        self.assertTrue(ok)
        self.assertTrue(text.startswith(pagecheck.PASS_MARK))
        self.assertIn("'Help'", text)

    def test_a_page_that_changes_by_itself_is_judged_on_errors_only(self):
        ok, _ = pagecheck.judge([], [{"label": "Go", "changed": False}], True)
        self.assertTrue(ok)

    def test_no_controls_and_no_errors_passes(self):
        ok, text = pagecheck.judge([], [], False)
        self.assertTrue(ok)
        self.assertIn("No buttons or links", text)

    def test_noise_is_ignored_and_dangerous_labels_are_not_clicked(self):
        self.assertFalse(pagecheck.keep_error("Failed to load resource: the server responded with a status of 404 () /favicon.ico"))
        self.assertFalse(pagecheck.keep_error("net::ERR_BLOCKED_BY_CLIENT"))
        self.assertTrue(pagecheck.keep_error("Uncaught ReferenceError: x is not defined"))
        self.assertFalse(pagecheck.candidates_ok("Delete account"))
        self.assertFalse(pagecheck.candidates_ok("Pay now"))
        self.assertTrue(pagecheck.candidates_ok("New game"))

    def test_the_marks_are_read_back(self):
        self.assertIs(pagecheck.failed("Page: x. Page check: FAILED. boom"), True)
        self.assertIs(pagecheck.failed("Page: x. Page check: PASSED. fine"), False)
        self.assertIsNone(pagecheck.failed("Page: x."))


class GatePageTests(unittest.TestCase):
    def test_a_failed_page_check_holds_the_final_answer_until_a_pass(self):
        g = Gate()
        g.on_result("view_page", {"url": "index.html"}, "ok", "Page: Chess. Page check: FAILED. The page reported errors: boom.")
        kind, msg = g.final_problem()
        self.assertEqual(kind, "page_check")
        self.assertIn("index.html", msg)
        self.assertIn("boom", msg)
        g.on_result("view_page", {"url": "http://localhost:3000/index.html"}, "ok", "Page: Chess. Page check: PASSED. No console errors.")
        self.assertIsNone(g.final_problem())

    def test_the_end_note_never_claims_a_failed_page_works(self):
        g = Gate()
        g.on_result("view_page", {"url": "a/index.html"}, "ok", "Page check: FAILED. x")
        _status, note = g.end_check(None)
        self.assertIn("page check failed", note)
        self.assertIn("index.html", note)

    def test_a_passing_check_leaves_the_gate_alone(self):
        g = Gate()
        g.on_result("view_page", {"url": "index.html"}, "ok", "Page check: PASSED. No console errors.")
        self.assertIsNone(g.final_problem())


def _browser_or_skip():
    from trigami import browser as B
    try:
        exe = B.find_browser()
    except Exception:
        exe = ""
    if not exe:
        raise unittest.SkipTest("no Chromium-based browser here")
    return B, exe


class RealPageCheckTests(unittest.TestCase):
    """The original failure, in a real headless browser."""

    def setUp(self):
        self.B, self.exe = _browser_or_skip()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.addCleanup(cleanup_wait, self._tmp)

    def check(self, files: dict, name="index.html") -> dict:
        for n, body in files.items():
            (self.root / n).write_text(body, encoding="utf-8")
        b = self.B.Browser(self.exe, self.root / "prof", "local", root=self.root)
        b.start()
        try:
            res = b.render((self.root / name).as_uri(), 800, False, check=True)
        finally:
            proc = getattr(b, "proc", None)
            b.close()
            wait_exit(proc)  # let the browser process end before the temp folder is removed
        return res["check"]

    def test_an_es_module_loaded_as_a_classic_script_fails(self):
        res = self.check({
            "index.html": "<!doctype html><title>Chess</title><button id=b>New game</button><script src=app.js></script>",
            "app.js": "import { start } from './game.js';\ndocument.getElementById('b').onclick = start;\n",
            "game.js": "export function start() { document.title = 'started'; }\n"})
        self.assertFalse(res["ok"], res["text"])
        self.assertIn("Page check: FAILED", res["text"])

    def test_working_buttons_pass(self):
        res = self.check({"index.html": "<!doctype html><title>T</title><button id=b>Add</button><ul id=l></ul>"
                          "<script>document.getElementById('b').onclick=function(){var li=document.createElement('li');li.textContent='x';"
                          "document.getElementById('l').appendChild(li);};</script>"})
        self.assertTrue(res["ok"], res["text"])
        self.assertEqual([t["changed"] for t in res["tried"]], [True])

    def test_buttons_that_do_nothing_fail(self):
        res = self.check({"index.html": "<!doctype html><title>T</title><button>Start</button><button>Reset</button><p>board</p>"})
        self.assertFalse(res["ok"], res["text"])
        self.assertIn("none of them changed anything", res["text"])

    def test_a_click_that_throws_fails(self):
        res = self.check({"index.html": "<!doctype html><title>T</title><button onclick=\"nothere()\">Go</button>"})
        self.assertFalse(res["ok"], res["text"])
        self.assertIn("nothere", res["text"])

    def test_an_alert_in_a_click_handler_does_not_stall_and_counts_as_a_response(self):
        t0 = time.monotonic()
        res = self.check({"index.html": "<!doctype html><title>T</title><button onclick=\"alert('Checkmate')\">Go</button>"})
        self.assertTrue(res["ok"], res["text"])
        self.assertLess(time.monotonic() - t0, 20)

    def test_a_canvas_game_with_a_working_button_passes(self):
        res = self.check({"index.html": "<!doctype html><canvas id=c width=50 height=50></canvas><button id=b>Draw</button>"
                          "<script>document.getElementById('b').onclick=function(){var x=document.getElementById('c').getContext('2d');"
                          "x.fillStyle='red';x.fillRect(0,0,30,30);};</script>"})
        self.assertTrue(res["ok"], res["text"])


# ---- 2. longer timeouts for build and test commands -----------------------------------------------------------------
class TimeoutTests(unittest.TestCase):
    def test_known_long_commands(self):
        for cmd in ("gradlew test", r".\gradlew.bat test", "./gradlew assembleDebug", "cd app && npm install", "npm ci", "pnpm install",
                    "yarn", "yarn test", "npm run build", "npm test", "pip install -r requirements.txt", "py -m pip install x",
                    "python -m pytest -x", "pytest", "cargo build --release", "dotnet build", "dotnet test", "mvn package",
                    "flutter build apk", "echo hi; gradle test", "set X=1 && mvn -q verify"):
            self.assertTrue(longcmd.is_long_running(cmd), cmd)

    def test_other_commands_keep_the_plain_default(self):
        for cmd in ("ls", "git status", "node app.js", "python app.py", "npm run dev", "npm start", "dotnet run", "cargo run",
                    "pip --version", "type gradlew", "echo gradlew"):
            self.assertFalse(longcmd.is_long_running(cmd), cmd)

    def test_timeouts(self):
        from trigami.tools import Toolbox
        with tempfile.TemporaryDirectory() as d:
            tb = Toolbox(d)
            self.assertEqual(tb.command_timeout({"command": "dir"}), 30.0)
            self.assertEqual(tb.command_timeout({"command": "gradlew test"}), 600.0)
            self.assertEqual(tb.command_timeout({"command": "dir", "timeout_seconds": 120}), 120.0)
            self.assertEqual(tb.command_timeout({"command": "dir", "timeout_seconds": 99999, "timeout_reason": "slow import"}), 1800.0)
            self.assertEqual(tb.command_timeout({"command": "dir", "timeout_seconds": 99999}), 120.0)  # build 70: no reason, held to the ceiling
            self.assertEqual(tb.command_timeout({"command": "dir", "timeout_seconds": "x"}), 30.0)
            tb2 = Toolbox(d, shell_timeout=900)
            self.assertEqual(tb2.command_timeout({"command": "gradlew test"}), 900.0)  # a user-set value is never lowered
            self.assertEqual(tb2.command_timeout({"command": "dir", "timeout_seconds": 5}), 900.0)

    def test_the_shell_tool_takes_timeout_seconds(self):
        from trigami.tools import Toolbox, validate_args
        with tempfile.TemporaryDirectory() as d:
            spec = Toolbox(d).specs["shell"]
            self.assertEqual(validate_args(spec, {"command": "x", "timeout_seconds": 60}), "")
            self.assertIn("timeout_seconds", spec.description)

    def test_a_timeout_message_points_at_timeout_seconds(self):
        from trigami.tools import Toolbox
        with tempfile.TemporaryDirectory() as d:
            tb = Toolbox(d)
            self.assertIn("timeout_seconds", tb._timeout_text(30.0))
            self.assertNotIn("timeout_seconds", tb._timeout_text(1800.0))


# ---- 3. auto-resume when the model reports it ran out of budget -----------------------------------------------------
REPORT = ("I ran out of model calls: the model-call budget was exhausted before the plan was finished. "
          "Steps 1 to 3 are done. Please start another run and I will continue with step 4.")


class ResumeTests(unittest.TestCase):
    def runner(self):
        from trigami.ui.runner import Runner
        r = Runner.__new__(Runner)
        r._cancel_requested = threading.Event()
        r._auto_resumes, r._resume_progress = {}, {}
        r._last_max_steps, r._last_stream = None, False
        r.started = []
        r.start = lambda task, **kw: r.started.append(task)
        events = []
        app = SimpleNamespace(chats=SimpleNamespace(record={"id": "c1"}, context=lambda: "", begin=lambda t: None),
                              bus=SimpleNamespace(publish=lambda k, d: events.append(d)))
        return r, app, events

    def resume(self, r, app, status, final, total, done):
        got = r._maybe_auto_resume(app, {"status": status, "final": final, "run": "r", "model": "m"},
                                   {"total": total, "done": done, "steps": ["s"] * total})
        time.sleep(0.8)
        return got

    def test_the_phrase(self):
        self.assertTrue(reports_budget_out(REPORT))
        self.assertTrue(reports_budget_out("The step limit was reached. Want me to continue in a new run?"))
        self.assertFalse(reports_budget_out("Your budget tracker app is ready. Want me to add charts?"))
        self.assertFalse(reports_budget_out("Which database do you want, Postgres or SQLite?"))

    def test_the_real_final_message_from_the_2026_11_07_android_run_resumes(self):
        # Taken from the a Windows test PC chat: the run ended "done" with this text and the plan still had open steps.
        real = ("I cannot finish the remaining steps in this run - the model-call budget is exhausted (40 of 40 used). "
                "Here is the plain state.\n\nVerified done this run (each confirmed by a passing targeted test run):\n"
                "- perftMatchesKnownValues - the test now checks Kiwipete depths 1/2/3. Passes.\n\n"
                "4. Run the full ./gradlew test once green, then ./gradlew assembleDebug for the APK, then write README.md.\n\n"
                "What I need from you: another run, roughly 10-15 model calls, to apply the three fixes above and run the suite "
                "plus assembleDebug.\n\n"
                "One caution for whoever continues: those last three timeouts included a run that changed nothing between attempts. "
                "Run `gradlew --stop` first and give the API tests a 120-second timeout before assuming the code is wrong.\n\n\n"
                "Done with test changes to review: this run changed existing test files: app/src/test/java/com/trigami/chessandroid/chess/"
                "RulesTest.kt, app/src/test/java/com/trigami/chessandroid/net/ApiClientTest.kt. Look at them before relying on the result.")
        self.assertTrue(reports_budget_out(real))
        r, app, _ = self.runner()
        self.assertTrue(self.resume(r, app, "done", real, 6, 3))
        self.assertEqual(len(r.started), 1)
        # The run that stopped had no plan left to count (total 0): the old rule needed open plan steps and let it end, and a
        # person had to type "continue". The message alone is enough now.
        r2, app2, _ = self.runner()
        self.assertTrue(self.resume(r2, app2, "done", real, 0, 0))
        self.assertEqual(len(r2.started), 1)

    def test_other_ways_of_saying_it(self):
        for text in ("The step budget is nearly used up, so I am stopping. Please run me again to continue.",
                     "I reached the limit of model calls. Start another run and I will go on.",
                     "I am out of steps for this run; continue in a new run."):
            self.assertTrue(reports_budget_out(text), text)

    def test_a_done_run_with_a_budget_report_and_open_steps_resumes(self):
        r, app, _ = self.runner()
        self.assertTrue(self.resume(r, app, "done", REPORT, 6, 3))
        self.assertEqual(len(r.started), 1)
        self.assertIn("3 of 6 plan steps are still open", r.started[0])

    def test_a_real_question_with_open_steps_does_not_resume(self):
        r, app, _ = self.runner()
        self.assertFalse(self.resume(r, app, "done", "Which database do you want, Postgres or SQLite?", 6, 3))
        self.assertEqual(r.started, [])

    def test_a_budget_report_without_a_plan_resumes_too(self):
        r, app, _ = self.runner()
        self.assertTrue(self.resume(r, app, "done", REPORT, 0, 0))
        self.assertIn("ran out of model calls", r.started[0])

    def test_no_progress_twice_stops(self):
        r, app, events = self.runner()
        self.assertTrue(self.resume(r, app, "done", REPORT, 6, 3))   # first resume
        self.assertTrue(self.resume(r, app, "done", REPORT, 6, 3))   # strike 0 -> 1 (no new step)... still allowed once
        self.assertFalse(self.resume(r, app, "done", REPORT, 6, 3))  # second strike: stop
        self.assertTrue(any("stuck" in str(e.get("data", {}).get("message", "")) for e in events))


# ---- 4. "Just me" installs ------------------------------------------------------------------------------------------
class InstallScopeTests(unittest.TestCase):
    def test_machine_wide_installers_are_spotted(self):
        for cmd in ("msiexec /i jdk-17.msi /qn", r"msiexec.exe /i C:\x\jdk.msi", r".\jdk.msi", "Start-Process jdk.msi -Wait",
                    "winget install Microsoft.OpenJDK.17", "winget upgrade --id X", "choco install jdk17",
                    "Start-Process setup.exe -Verb RunAs", "cd x; & msiexec /i a.msi"):
            self.assertTrue(installscope.machine_install_problem(cmd), cmd)

    def test_per_user_ways_are_left_alone(self):
        for cmd in ("winget install --id Microsoft.OpenJDK.17 -e --scope user", "winget install X --scope=user", "winget list",
                    "pip install requests", "Expand-Archive jdk.zip -DestinationPath C:\\t",
                    "Invoke-WebRequest -Uri https://x/jdk.msi -OutFile jdk.msi", "gradlew test", "echo hello"):
            self.assertEqual(installscope.machine_install_problem(cmd), "", cmd)

    def test_the_message_steers_to_the_per_user_path(self):
        msg = installscope.check_command("msiexec /i jdk.msi", "user")
        self.assertTrue(msg.startswith("blocked:"))
        self.assertIn("--scope user", msg)
        self.assertIn("Trigami Tools", msg)
        self.assertEqual(installscope.check_command("msiexec /i jdk.msi", "machine"), "")
        self.assertEqual(installscope.check_command("msiexec /i jdk.msi", None), "")

    def test_the_policy_denies_before_any_card(self):
        with tempfile.TemporaryDirectory() as d:
            p = Policy(Path(d))
            p.install_scope = lambda: "user"
            dec = p.check("shell", {"command": "msiexec /i jdk.msi /qn"})
            self.assertEqual(dec.verdict, "deny")
            self.assertEqual(dec.rule, "shell.machine_install")
            self.assertIn("Install per user", dec.reason)
            p.install_scope = lambda: "machine"
            self.assertNotEqual(p.check("shell", {"command": "msiexec /i jdk.msi /qn"}).rule, "shell.machine_install")
            p.install_scope = None
            self.assertNotEqual(p.check("shell", {"command": "msiexec /i jdk.msi /qn"}).rule, "shell.machine_install")

    def test_quoted_paths_with_spaces_are_spotted(self):
        for cmd in ('& "C:\\Program Files\\x y\\jdk.msi" /qn', "Start-Process -FilePath 'C:\\Temp\\my jdk.msi' -Wait",
                    'cd C:\\t; "C:\\a b\\jdk-17.msi"'):
            self.assertTrue(installscope.machine_install_problem(cmd), cmd)

    def test_it_holds_in_braveheart_too(self):
        # The 2026-11-07 Java MSI ran with Braveheart on; Braveheart answers "allow" before the shell rules are read.
        from trigami.config import Settings, with_braveheart
        with tempfile.TemporaryDirectory() as d:
            p = Policy(Path(d), settings=with_braveheart(Settings()))
            p.install_scope = lambda: "user"
            for cmd in ("msiexec /i jdk-17.msi /qn", "winget install Microsoft.OpenJDK.17"):
                dec = p.check("shell", {"command": cmd})
                self.assertEqual((dec.verdict, dec.rule), ("deny", "shell.machine_install"), cmd)
            self.assertEqual(p.check("shell", {"command": "winget install X --scope user"}).verdict, "allow")
            p.install_scope = lambda: "machine"
            self.assertEqual(p.check("shell", {"command": "msiexec /i jdk-17.msi /qn"}).verdict, "allow")

    def test_guidance_only_for_just_me(self):
        self.assertIn("--scope user", installscope.guidance("user"))
        self.assertEqual(installscope.guidance("machine"), "")


# ---- 5. Claude: one-button setup ------------------------------------------------------------------------------------
class ClaudeFlowTests(unittest.TestCase):
    def flow(self, states, run=None, verify=None):
        from trigami.providers.claude_setup import ClaudeFlow
        seq = list(states)
        calls = []

        def status():
            return seq.pop(0) if len(seq) > 1 else seq[0]

        def fake_run(argv, stdin_text, *, env, timeout, cancel=None):
            calls.append(argv)
            return (run or (lambda a: (0, "", "")))(argv)
        f = ClaudeFlow(run=fake_run, status=status, find=lambda: ["C:\\u\\claude.exe"], platform="win32",
                       verify=verify or (lambda prefix: (True, "Anthropic, PBC")))
        return f, calls

    def go(self, f, install):
        f.start(install)
        f.wait(10)
        return f.view()

    def test_ready_when_installed_and_signed_in(self):
        f, calls = self.flow([{"installed": True, "signed_in": True}])
        self.assertEqual(self.go(f, False)["state"], "ready")
        self.assertEqual(calls, [])

    def test_missing_waits_for_a_yes_and_installs_per_user(self):
        f, calls = self.flow([{"installed": False, "signed_in": False}])
        self.assertEqual(self.go(f, False)["state"], "need_install")
        self.assertEqual(calls, [])
        f2, calls2 = self.flow([{"installed": False, "signed_in": False}, {"installed": True, "signed_in": False},
                                {"installed": True, "signed_in": True}])
        self.assertEqual(self.go(f2, True)["state"], "ready")
        self.assertIn("claude.ai/install.ps1", " ".join(calls2[0]))
        self.assertEqual(calls2[1][-2:], ["auth", "login"])

    def test_an_unsigned_download_is_never_run(self):
        f, calls = self.flow([{"installed": False, "signed_in": False}, {"installed": True, "signed_in": False}],
                             verify=lambda prefix: (False, "signature status NotSigned"))
        v = self.go(f, True)
        self.assertEqual(v["state"], "error")
        self.assertIn("signature", v["message"])
        self.assertFalse(any(c[-2:] == ["auth", "login"] for c in calls))

    def test_the_signature_check_outcomes(self):
        from trigami.providers.claude_setup import check_signature
        good = check_signature(["C:\\u\\claude.exe"], run=lambda *a, **k: (0, "Valid|CN=Anthropic, PBC, O=Anthropic, PBC\r\n", ""), platform="win32")
        self.assertTrue(good[0])
        self.assertFalse(check_signature(["x"], run=lambda *a, **k: (0, "NotSigned|\r\n", ""), platform="win32")[0])
        self.assertFalse(check_signature(["x"], run=lambda *a, **k: (0, "Valid|CN=Someone Else\r\n", ""), platform="win32")[0])
        self.assertFalse(check_signature(["x"], run=lambda *a, **k: (1, "", "boom"), platform="win32")[0])
        self.assertTrue(check_signature(["x"], platform="linux")[0])

    def test_not_signed_in_opens_the_claude_sign_in(self):
        f, calls = self.flow([{"installed": True, "signed_in": False}, {"installed": True, "signed_in": True}])
        self.assertEqual(self.go(f, False)["state"], "ready")
        self.assertEqual(calls[0][-2:], ["auth", "login"])

    def test_a_sign_in_that_does_not_finish_is_a_plain_error(self):
        f, _ = self.flow([{"installed": True, "signed_in": False}])
        v = self.go(f, False)
        self.assertEqual(v["state"], "error")
        self.assertIn("Set up", v["message"])

    def test_an_installer_failure_is_a_plain_error(self):
        f, _ = self.flow([{"installed": False, "signed_in": False}], run=lambda a: (1, "", "network down"))
        v = self.go(f, True)
        self.assertEqual(v["state"], "error")
        self.assertIn("network down", v["message"])

    def test_the_installer_command_is_fixed_and_per_user(self):
        from trigami.providers.claude_setup import install_argv
        argv = install_argv("win32")
        self.assertEqual(argv[-1], "irm https://claude.ai/install.ps1 | iex")
        self.assertNotIn("RunAs", " ".join(argv))
        self.assertEqual(install_argv("linux")[-1], "curl -fsSL https://claude.ai/install.sh | bash")

    def test_the_program_is_found_in_the_user_install_folder(self):
        import os
        from trigami.providers import cli
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / ".local" / "bin").mkdir(parents=True)
            exe = Path(d) / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude")
            exe.write_text("x")
            old = {k: os.environ.get(k) for k in ("PATH", "USERPROFILE", "HOME")}
            try:
                os.environ["PATH"] = ""
                os.environ["USERPROFILE"] = os.environ["HOME"] = d
                self.assertEqual([x.lower() for x in cli.find_program("claude")], [str(exe).lower()])
                self.assertIsNone(cli.find_program("codex"))
            finally:
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


# ---- 6. ChatGPT: plain errors ---------------------------------------------------------------------------------------
class ChatGptMessageTests(unittest.TestCase):
    def test_errors_say_what_to_do(self):
        text = (ROOT / "trigami" / "providers" / "chatgpt_auth.py").read_text(encoding="utf-8")
        self.assertIn("Set a default web browser in Windows", text)
        self.assertNotIn('"the ChatGPT sign-in failed"', text)

    def test_the_two_sign_in_cards_come_first(self):
        js = (ROOT / "trigami" / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        a, b, c = js.index("/* Claude (my sign-in): checked"), js.index("/* ChatGPT (my sign-in)"), js.index("/* the two API-key cards")
        self.assertTrue(a < b < c)
        self.assertIn("without another click", js)


# ---- 7. the full log ------------------------------------------------------------------------------------------------
class FullLogTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.addCleanup(cleanup_wait, self._tmp)

    def set_on(self, on):
        from trigami.ui.store import GuiConfig
        GuiConfig(self.home).update("advanced", {"full_logs": on})

    def test_off_by_default_and_nothing_written(self):
        from trigami.ui.store import GuiConfig
        self.assertIs(GuiConfig(self.home).advanced()["full_logs"], False)
        self.assertFalse(fulllog.FullLog(self.home).record("web_search", query="q"))
        self.assertEqual(fulllog.read(self.home), [])

    def test_on_keeps_full_text_and_redacts_secrets(self):
        self.set_on(True)
        fl = fulllog.FullLog(self.home)
        self.assertTrue(fl.record("fallback_question", sent="how do I fix this? " + "x" * 5000 + " api_key=sk-abcdefgh12345678", answer="Do Y."))
        row = fulllog.read(self.home)[0]
        self.assertEqual(row["kind"], "fallback_question")
        self.assertGreater(len(row["sent"]), 5000)
        self.assertNotIn("sk-abcdefgh12345678", row["sent"])
        self.assertIn("[redacted]", row["sent"])
        self.assertEqual(row["answer"], "Do Y.")
        fulllog.clear(self.home)
        self.assertEqual(fulllog.read(self.home), [])

    def test_the_fallback_provider_logs_question_and_answer(self):
        from trigami.fallback import FallbackConfig, FallbackProvider, DayCounter
        from trigami.providers.base import AssistantTurn
        self.set_on(True)

        class FB:
            def chat(self, messages, tools, **kw):
                return AssistantTurn(text="Try the other approach.", tool_calls=[])
        fp = FallbackProvider(object(), "main", lambda: FB(), "claude-code",
                              FallbackConfig.from_dict({"model": "claude-code", "mode": "auto", "on_stuck": True}), DayCounter(self.home))
        fp.fulllog = fulllog.FullLog(self.home)
        out = fp._question_handoff("What is wrong with my build?", "stuck")
        self.assertEqual(out, "Try the other approach.")
        row = fulllog.read(self.home)[0]
        self.assertEqual((row["kind"], row["sent"], row["answer"], row["to"]), ("fallback_question", "What is wrong with my build?", "Try the other approach.", "claude-code"))

    def test_web_search_and_fetch_are_logged_when_on(self):
        from trigami.tools import Toolbox
        self.set_on(True)
        with tempfile.TemporaryDirectory() as d:
            tb = Toolbox(d)
            tb.fulllog = fulllog.FullLog(self.home)
            tb._full("web_search", query="gradle offline", results=[{"title": "Docs", "url": "https://example.com/d"}])
            tb._full("fetch_url", url="https://example.com/page", method="GET")
        rows = fulllog.read(self.home)
        self.assertEqual({r["kind"] for r in rows}, {"web_search", "fetch_url"})
        self.assertEqual(next(r for r in rows if r["kind"] == "web_search")["results"][0]["url"], "https://example.com/d")

    def test_the_setting_is_validated(self):
        from trigami.ui.store import ApiError, check_advanced
        self.assertEqual(check_advanced({"full_logs": True}), {"full_logs": True})
        with self.assertRaises(ApiError):
            check_advanced({"full_logs": "yes"})


class VersionTests(unittest.TestCase):
    def test_version(self):
        self.assertEqual((__version__, brand.BUILD), ("2.0.1", "106"))


from tests.test_ui_server import GuiCase  # noqa: E402


class ApiTests(GuiCase):
    def test_full_log_routes(self):
        self.c.put("/api/advanced", {"full_logs": True})
        fulllog.FullLog(self.inst.app.home).record("web_search", query="hello", results=[])
        st, _, body = self.c.get("/api/full-log")
        self.assertEqual(st, 200)
        self.assertTrue(body["enabled"])
        self.assertEqual(body["rows"][0]["query"], "hello")
        self.assertIn("code and file contents", body["warning"])
        st, _, body = self.c.delete("/api/full-log")
        self.assertEqual((st, body["rows"]), (200, []))

    def test_claude_setup_routes(self):
        from trigami.providers.claude_setup import ClaudeFlow
        app = self.inst.app
        app.claude_flow = ClaudeFlow(run=lambda *a, **k: (0, "", ""), status=lambda: {"installed": True, "signed_in": True})
        st, _, _ = self.c.post("/api/fallback/claude/start", {})
        self.assertEqual(st, 200)
        app.claude_flow.wait(10)
        st, _, body = self.c.get("/api/fallback/claude/status")
        self.assertEqual((st, body["state"]), (200, "ready"))


if __name__ == "__main__":
    unittest.main()
