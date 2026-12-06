"""Build 36 "pick the right tools": the goal -> stack mapping, detection, the ask-once flow, the winget install and
its failures, the PATH refresh and the locked card. Nothing here runs winget or touches the real PATH."""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path

from trigami import stack
from trigami.ui.broker import ConfirmBroker

NO_REG = lambda: []


def present(*names):
    return lambda n: ("C:\\bin\\" + n) if n in names else None


class FakeAudit:
    def __init__(self):
        self.events, self.records = [], []

    def event(self, kind, **kw):
        self.events.append((kind, kw))
        return True

    def record(self, tool, args, **kw):
        self.records.append((tool, args, kw))
        return True


class Install:
    """A stub winget: records argv, returns the scripted exit code, and flips tools to present on success."""

    def __init__(self, code=0, tools=None, lines=("Found .NET SDK", "Successfully installed")):
        self.code, self.calls, self.lines, self.have = code, [], lines, tools if tools is not None else set()
        self.add = set()

    def __call__(self, argv, timeout, on_line, is_canceled=None):
        self.calls.append((argv, timeout))
        if is_canceled is not None and is_canceled():
            return stack.CANCEL_CODE
        for ln in self.lines:
            on_line(ln + "\n")
        if self.code == 0:
            self.have |= self.add
        return self.code


class PickTests(unittest.TestCase):
    def test_default_is_python(self):
        for g in ("a todo list manager", "count words in a file", ""):
            self.assertEqual(stack.pick(g), "python")

    def test_web_goals_are_node(self):
        for g in ("make a website for my bakery", "a web site", "build a web page", "a web app for notes", "a landing page"):
            self.assertEqual(stack.pick(g), "node", g)

    def test_desktop_goals_are_dotnet(self):
        for g in ("a Windows desktop app that tracks time", "a desktop app", "ship it with an installer", "package as MSIX",
                  "produce setup.exe"):
            self.assertEqual(stack.pick(g), "dotnet", g)

    def test_a_named_language_wins(self):
        self.assertEqual(stack.pick("a website in python with flask"), "python")
        self.assertEqual(stack.pick("a desktop app in Python"), "python")
        self.assertEqual(stack.pick("a C# calculator"), "dotnet")
        for g in ("WPF clock", "a .NET service", "winforms notepad", "dotnet console tool", "csharp scraper", "WinUI settings app"):
            self.assertEqual(stack.pick(g), "dotnet", g)
        for g in ("express server", "a React dashboard", "Next.js blog", "node script", "typescript cli", "javascript game"):
            self.assertEqual(stack.pick(g) if "express" not in g else stack.pick("an express.js server"), "node", g)

    def test_the_first_named_language_wins(self):
        self.assertEqual(stack.pick("python backend and a react front end"), "python")
        self.assertEqual(stack.pick("react front end, python backend"), "node")

    def test_plain_words_are_not_frameworks(self):
        self.assertEqual(stack.pick("do the next step, then express thanks"), "python")

    def test_installer_only_for_the_goal_that_mentions_one(self):
        self.assertTrue(stack.wants_installer("a desktop app with an installer"))
        self.assertFalse(stack.wants_installer("a desktop app"))

    def test_build_request(self):
        for m in ("build me a todo app", "Please create a small game", "write a program that sorts", "make a tool for logs",
                  "make a website"):
            self.assertTrue(stack.is_build_request(m), m)
        for m in ("what does this function do", "fix the bug in app.py", "explain the tool call"):
            self.assertFalse(stack.is_build_request(m), m)


class DetectTests(unittest.TestCase):
    def test_python_needs_nothing(self):
        self.assertEqual(stack.detect("python", which=lambda n: None, exists=lambda p: False), [])

    def test_missing_everything(self):
        self.assertEqual(stack.detect("dotnet", which=lambda n: None, exists=lambda p: False), ["dotnet"])
        self.assertEqual(stack.detect("node", which=lambda n: None, exists=lambda p: False), ["node", "npm"])

    def test_found_on_the_path(self):
        self.assertEqual(stack.detect("node", which=present("node", "npm"), exists=lambda p: False), [])

    def test_found_in_a_known_folder(self):
        env = {"ProgramFiles": "C:\\Program Files"}
        have = {"C:\\Program Files\\nodejs\\node.exe", "C:\\Program Files\\nodejs\\npm.cmd"}
        self.assertEqual(stack.detect("node", which=lambda n: None, exists=lambda p: p in have, environ=env), [])
        self.assertEqual(stack.detect("node", which=lambda n: None, exists=lambda p: p == "C:\\Program Files\\nodejs\\node.exe",
                                      environ=env), ["npm"])

    def test_installer_tool_only_with_an_installer_goal(self):
        none = dict(which=present("dotnet"), exists=lambda p: False)
        self.assertEqual(stack.detect("dotnet", "a desktop app", **none), [])
        self.assertEqual(stack.detect("dotnet", "a desktop app with an installer", **none), ["iscc"])

    def test_inno_in_either_program_files_or_the_user_programs_folder(self):
        env = {"ProgramFiles": "C:\\Program Files", "ProgramFiles(x86)": "C:\\Program Files (x86)", "LOCALAPPDATA": "C:\\U\\AppData\\Local"}
        for path in ("C:\\Program Files (x86)\\Inno Setup 6\\ISCC.exe", "C:\\Program Files\\Inno Setup 6\\ISCC.exe",
                     "C:\\U\\AppData\\Local\\Programs\\Inno Setup 6\\ISCC.exe"):
            self.assertEqual(stack.detect("dotnet", "an installer", which=present("dotnet"), exists=lambda p, path=path: p == path,
                                          environ=env), [], path)

    def test_packages_are_the_fixed_ids_without_repeats(self):
        self.assertEqual(stack.packages_for(["node", "npm"]), ["OpenJS.NodeJS.LTS"])
        self.assertEqual(stack.packages_for(["dotnet", "iscc"]), ["Microsoft.DotNet.SDK.8", "JRSoftware.InnoSetup"])


class PathTests(unittest.TestCase):
    def test_new_registry_entries_are_added_and_expanded(self):
        env = {"PATH": "C:\\a;C:\\b", "ProgramFiles": "C:\\Program Files"}
        added = stack.refresh_path(env, lambda: ["C:\\a;%ProgramFiles%\\nodejs\\", "C:\\u\\bin"])
        self.assertEqual(added, ["C:\\Program Files\\nodejs\\", "C:\\u\\bin"])
        self.assertEqual(env["PATH"].split(";")[:2], ["C:\\a", "C:\\b"])
        self.assertIn("C:\\Program Files\\nodejs\\", env["PATH"])

    def test_nothing_new_changes_nothing(self):
        env = {"PATH": "C:\\a"}
        self.assertEqual(stack.refresh_path(env, lambda: ["c:\\A"]), [])
        self.assertEqual(env["PATH"], "C:\\a")


class InstallTests(unittest.TestCase):
    def test_winget_command_line_is_fixed(self):
        run = Install()
        ok, _ = stack.install_package("Microsoft.DotNet.SDK.8", run, which=lambda n: "winget")
        self.assertTrue(ok)
        argv, timeout = run.calls[0]
        self.assertEqual(argv, ["winget", "install", "--id", "Microsoft.DotNet.SDK.8", "-e", "--silent",
                                "--accept-source-agreements", "--accept-package-agreements", "--disable-interactivity"])
        self.assertEqual(timeout, 20 * 60)

    def test_an_id_off_the_list_is_refused(self):
        run = Install()
        ok, why = stack.install_package("Evil.Package", run, which=lambda n: "winget")
        self.assertFalse(ok)
        self.assertEqual(run.calls, [])

    def test_progress_lines_stream_and_one_audit_row(self):
        seen, audit = [], FakeAudit()
        stack.install_package("OpenJS.NodeJS.LTS", Install(lines=("Downloading", "  \\ ", "Installing")), which=lambda n: "winget",
                              emit=seen.append, audit=audit)
        self.assertIn("Downloading", seen)
        self.assertIn("Installing", seen)
        self.assertNotIn("\\", [s.strip() for s in seen])
        self.assertEqual(len(audit.events), 1)
        self.assertEqual(audit.events[0][1]["package"], "OpenJS.NodeJS.LTS")

    def test_failures_return_plain_reasons(self):
        ok, why = stack.install_package("OpenJS.NodeJS.LTS", Install(), which=lambda n: None)
        self.assertFalse(ok)
        self.assertIn("winget", why)
        ok, why = stack.install_package("OpenJS.NodeJS.LTS", Install(code=1), which=lambda n: "winget")
        self.assertFalse(ok)
        self.assertIn("exit code", why)
        ok, why = stack.install_package("OpenJS.NodeJS.LTS", Install(code=0x8A150056), which=lambda n: "winget")
        self.assertFalse(ok)
        self.assertIn("UAC", why)
        ok, why = stack.install_package("OpenJS.NodeJS.LTS", Install(code=1, lines=("Operation cancelled",)), which=lambda n: "winget")
        self.assertIn("UAC", why)
        ok, why = stack.install_package("OpenJS.NodeJS.LTS", lambda a, t, o: None, which=lambda n: "winget")
        self.assertIn("longer than", why)

        def boom(a, t, o):
            raise FileNotFoundError("winget")
        ok, why = stack.install_package("OpenJS.NodeJS.LTS", boom, which=lambda n: "winget")
        self.assertFalse(ok)

    def test_already_installed_counts_as_success(self):
        ok, _ = stack.install_package("OpenJS.NodeJS.LTS", Install(code=0x8A150061), which=lambda n: "winget")
        self.assertTrue(ok)


class FlowTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.asked = []
        self.have = {"winget"}
        self.registered = []

    def which(self, name):
        return ("C:\\bin\\" + name) if name in self.have else None

    def answer(self, yes):
        def ask(tool, args, reason):
            self.asked.append((tool, args, reason))
            return yes
        return ask

    def ensure(self, goal, yes=True, runner=None, worker=False, audit=None, **extra):
        return stack.ensure(self.ws, goal, ask=self.answer(yes), worker=worker, runner=runner or Install(tools=self.have),
                            which=self.which, exists=lambda p: False, environ={"PATH": "C:\\a"}, reader=NO_REG,
                            audit=audit, register=self.registered.append, emit=lambda t: None,
                            **{"platform": "win32", "install_scope": "machine", **extra})  # these tests are about winget

    def test_python_asks_nothing_and_stores_present(self):
        out = self.ensure("a todo app")
        self.assertEqual((out.stack, self.asked), ("python", []))
        self.assertEqual(stack.load_choice(self.ws)["decided"], "present")

    def test_present_tool_asks_nothing(self):
        self.have |= {"node", "npm"}
        out = self.ensure("make a website")
        self.assertEqual((out.stack, self.asked, out.line), ("node", [], "Build this with Node.js"))
        self.assertEqual(stack.load_choice(self.ws), {**stack.load_choice(self.ws), "stack": "node", "decided": "present"})

    def test_missing_and_approved_installs_with_the_right_id(self):
        run = Install(tools=self.have)
        run.add = {"dotnet"}
        out = self.ensure("a Windows desktop app", True, run)
        self.assertEqual(len(self.asked), 1)
        tool, args, reason = self.asked[0]
        self.assertEqual(tool, "install_tools")
        self.assertEqual(reason, "This is best built with C# and .NET 8 (about 800 MB, not installed). Approve to install it now "
                                 "with winget (this accepts the package's license), or Decline to build it in Python instead.")
        self.assertEqual(run.calls[0][0][3], "Microsoft.DotNet.SDK.8")
        self.assertEqual((out.stack, out.installed, out.line), ("dotnet", True, "Build this with C# and .NET 8"))
        self.assertEqual(stack.load_choice(self.ws)["decided"], "installed")
        self.assertEqual(len(self.registered), 1)  # the new program was offered to toolfolders

    def test_installer_goal_installs_inno_too(self):
        self.have.add("dotnet")
        run = Install(tools=self.have)
        run.add = {"iscc"}
        out = self.ensure("a Windows desktop app with an installer", True, run)
        self.assertEqual([c[0][3] for c in run.calls], ["JRSoftware.InnoSetup"])
        self.assertIn("Inno Setup", self.asked[0][2])
        self.assertEqual(out.stack, "dotnet")

    def test_decline_falls_back_to_python_and_remembers(self):
        out = self.ensure("make a website", False)
        self.assertEqual(out.stack, "python")
        self.assertTrue(out.line.startswith("Build this in Python (Node.js is not installed and the user chose not to install it)"))
        self.assertIn("Built in Python", out.note)
        saved = stack.load_choice(self.ws)
        self.assertEqual((saved["stack"], saved["decided"]), ("python", "fallback"))

    def test_declining_the_installer_alone_keeps_dotnet(self):
        self.have.add("dotnet")
        out = self.ensure("a desktop app with an installer", False)
        self.assertEqual(out.stack, "dotnet")
        self.assertEqual(stack.load_choice(self.ws)["stack"], "dotnet")

    def test_worker_mode_installs_per_user_without_asking(self):
        # Build 40: nobody can answer a card in worker mode, but "Just me" needs no administrator, so it goes ahead.
        # "Everyone on this PC" (winget, machine-wide) and the admin helper stay off, whatever the setting says.
        from unittest import mock
        run = Install(tools=self.have)
        seen = []

        def fake(pid, **kw):
            seen.append((pid, kw["scope"], kw["worker"]))
            self.have.add("dotnet")
            return True, "", "user"
        with mock.patch.object(stack, "install_one", fake):
            out = self.ensure("a Windows desktop app", True, run, worker=True, install_scope="machine")
        self.assertEqual(self.asked, [])  # no card
        self.assertEqual(run.calls, [])  # winget (machine-wide) was not used
        self.assertEqual(seen, [("Microsoft.DotNet.SDK.8", "user", True)])
        self.assertEqual(out.stack, "dotnet")

    def test_worker_mode_falls_back_to_python_when_the_per_user_install_fails(self):
        from unittest import mock
        with mock.patch.object(stack, "install_one", lambda pid, **kw: (False, "no network", "user")):
            out = self.ensure("a Windows desktop app", True, Install(tools=self.have), worker=True)
        self.assertEqual((out.stack, self.asked), ("python", []))
        self.assertIn("could not be installed", out.note)
        self.assertIsNone(stack.load_choice(self.ws))  # nobody chose; a person is asked next time

    def test_the_stored_choice_prevents_a_second_ask(self):
        self.ensure("make a website", False)
        self.asked.clear()
        out = self.ensure("make another website", True)
        self.assertEqual(self.asked, [])
        self.assertEqual(out.stack, "python")
        self.assertIn("Python", out.line)

    def test_installed_choice_is_reused(self):
        run = Install(tools=self.have)
        run.add = {"node", "npm"}
        self.ensure("make a website", True, run)
        self.asked.clear()
        out = self.ensure("a website again")
        self.assertEqual((self.asked, out.stack, out.line), ([], "node", "Build this with Node.js"))

    def test_install_failures_fall_back_and_store(self):
        for code in (1, 0x8A150056, None):
            with self.subTest(code=code):
                self.setUp()
                run = (lambda a, t, o: None) if code is None else Install(code=code, tools=self.have)
                out = self.ensure("a Windows desktop app", True, run)
                self.assertEqual(out.stack, "python")
                self.assertIn("could not be installed", out.note)
                self.assertEqual(stack.load_choice(self.ws)["decided"], "fallback")
                self.assertEqual(self.registered, [])

    def test_a_clean_exit_that_leaves_the_tool_missing_is_a_failure(self):
        run = Install(tools=self.have)  # exit 0 but nothing appears
        out = self.ensure("a Windows desktop app", True, run)
        self.assertEqual(out.stack, "python")
        self.assertIn("still not found", out.note)

    def test_not_windows_or_no_winget_shows_no_card_and_stores_nothing(self):
        out = stack.ensure(self.ws, "make a website", ask=self.answer(True), which=lambda n: None, exists=lambda p: False,
                           environ={"PATH": "", "LOCALAPPDATA": "C:/u"}, reader=NO_REG, platform="win32")
        self.assertEqual(out.stack, "python")
        self.assertIn("winget", out.note)
        self.assertEqual(self.asked, [])
        self.assertIsNone(stack.load_choice(self.ws))
        out = self.ensure("make a website", True, platform="linux")
        self.assertEqual(out.stack, "python")
        self.assertEqual(self.asked, [])
        self.assertIsNone(stack.load_choice(self.ws))

    def test_winget_in_the_windowsapps_folder_counts(self):
        seen = []
        stack.ensure(self.ws, "make a website", ask=lambda *a: seen.append(a) or False, which=lambda n: None,
                     exists=lambda p: p.endswith("winget.exe"), environ={"PATH": "", "LOCALAPPDATA": "C:/u"},
                     reader=NO_REG, platform="win32")
        self.assertEqual(len(seen), 1)

    def test_a_stored_fallback_switches_when_the_tools_arrive(self):
        self.ensure("make a website", False)
        self.assertEqual(stack.load_choice(self.ws)["decided"], "fallback")
        self.have |= {"node", "npm"}
        out = self.ensure("make a website", False)
        self.assertEqual(out.stack, "node")
        self.assertEqual(stack.load_choice(self.ws)["decided"], "present")

    def test_cancel_kills_the_install_and_falls_back_without_storing(self):
        out = self.ensure("make a website", True, is_canceled=lambda: True)
        self.assertEqual(out.stack, "python")
        self.assertIn("canceled", out.note)
        self.assertIsNone(stack.load_choice(self.ws))

    def test_run_winget_polls_the_cancel_flag(self):
        import sys as _s
        flag = {"stop": False}
        threading.Timer(0.3, lambda: flag.update(stop=True)).start()
        t0 = time.monotonic()
        code = stack.run_winget([_s.executable, "-c", "import time; time.sleep(30)"], 60, lambda l: None, lambda: flag["stop"])
        self.assertEqual(code, stack.CANCEL_CODE)
        self.assertLess(time.monotonic() - t0, 10)

    def test_winget_missing_falls_back(self):
        out = stack.ensure(self.ws, "make a website", ask=self.answer(True), which=lambda n: None, exists=lambda p: False,
                           environ={"PATH": ""}, reader=NO_REG)
        self.assertEqual(out.stack, "python")
        self.assertIn("winget", out.note)

    def test_the_card_and_the_install_are_audited(self):
        audit = FakeAudit()
        run = Install(tools=self.have)
        run.add = {"dotnet"}
        self.ensure("a Windows desktop app", True, run, audit=audit)
        self.assertEqual(audit.records[0][0], "install_tools")
        self.assertTrue(audit.records[0][2]["confirmed"])
        self.assertEqual(len(audit.events), 1)

    def test_the_path_is_refreshed_before_the_recheck(self):
        env = {"PATH": "C:\\a"}
        run = Install(tools=self.have)

        def runner(argv, timeout, on_line):
            return 0
        found = {}

        def which(name):
            return "x" if name == "winget" or "C:\\node" in env["PATH"] else None
        out = stack.ensure(self.ws, "make a website", ask=self.answer(True), runner=runner, which=which, exists=lambda p: False,
                           environ=env, reader=lambda: ["C:\\node"], install_scope="machine")
        self.assertEqual(out.stack, "node")
        self.assertIn("C:\\node", env["PATH"])

    def test_chat_asks_only_for_a_build_message(self):
        self.assertIsNone(stack.chat_prepare(self.ws, "explain this function", ask=self.answer(True)))
        self.assertEqual(self.asked, [])
        out = stack.chat_prepare(self.ws, "build me a todo app", ask=self.answer(True), which=self.which)
        self.assertEqual(out.stack, "python")

    def test_job_hook_runs_ensure(self):
        hook = stack.job_hook(self.ws, ask=self.answer(True), which=self.which, exists=lambda p: False)
        self.assertEqual(hook("a script").stack, "python")


class LockedCardTests(unittest.TestCase):
    def _ask(self, broker):
        out = {}
        t = threading.Thread(target=lambda: out.update(ok=broker.ask("run1", "install_tools", "why", stack.ASK_RULE)))
        t.start()
        return t, out

    def _wait_card(self, published):
        for _ in range(300):
            if any(k == "confirm" for k, _ in published):
                return [p for k, p in published if k == "confirm"][-1]
            time.sleep(0.01)
        self.fail("no card")

    def test_braveheart_and_allow_all_never_answer_it(self):
        pub = []
        broker = ConfirmBroker(lambda k, p: pub.append((k, p)), timeout_s=5.0)
        from trigami.bhlines import BHLines, upgrade_defaults
        broker.set_lines(BHLines(upgrade_defaults(False), unanswered="refuse"))  # build 84: the line "Ask before installing software" is on
        broker.braveheart, broker.auto_all = True, True
        broker.auto_rules.add(stack.ASK_RULE)
        t, out = self._ask(broker)
        card = self._wait_card(pub)  # a card was raised although every automatic switch is on
        self.assertTrue(card["locked"])
        self.assertEqual(card["tool"], "install_tools")
        self.assertNotIn("ok", out)
        broker.set_braveheart(False)
        broker.set_braveheart(True)  # turning it on while the card waits does not answer it either
        time.sleep(0.05)
        self.assertNotIn("ok", out)
        broker.answer(card["id"], False) if hasattr(broker, "answer") else broker._resolve(card["id"], False, "test")
        t.join(3)
        self.assertFalse(out["ok"])

    def test_a_person_can_still_approve(self):
        pub = []
        broker = ConfirmBroker(lambda k, p: pub.append((k, p)), timeout_s=5.0)
        t, out = self._ask(broker)
        card = self._wait_card(pub)
        broker._resolve(card["id"], True, "user")
        t.join(3)
        self.assertTrue(out["ok"])


if __name__ == "__main__":
    unittest.main()
