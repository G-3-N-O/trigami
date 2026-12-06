"""Build 38a: the "Windows will ask for administrator approval" alert, the Install-new-tools-for setting, the Everyone-on-
this-PC path (the card comes BEFORE winget), and the safety net for a command that waits on a Windows admin prompt.
Fakes only: no winget, no real consent.exe, no network."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from trigami import adminalert, stack, uacwatch
from trigami.adminalert import Alerts
from trigami.tools import Toolbox
from trigami.ui import broker as broker_mod
from trigami.ui.broker import ConfirmBroker
from trigami.ui.store import ApiError, GuiConfig, check_advanced

from .test_stack import Install
from .test_userinstall import Fakes, INDEX, zip_bytes
from .ui_harness import Client, GuiCase, wait_for


def spin(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


# ---- the setting ----------------------------------------------------------------------------------------------------
class SettingTests(unittest.TestCase):
    def test_default_is_just_me(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(GuiConfig(Path(d)).advanced()["install_scope"], "user")

    def test_only_user_or_machine_is_accepted(self):
        self.assertEqual(check_advanced({"install_scope": "machine"}), {"install_scope": "machine"})
        self.assertEqual(check_advanced({"install_scope": "user"}), {"install_scope": "user"})
        for bad in ("everyone", "", None, True, 1):
            with self.assertRaises(ApiError):
                check_advanced({"install_scope": bad})

    def test_save_and_reload(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = GuiConfig(Path(d))
            cfg.update("advanced", check_advanced({"install_scope": "machine"}))
            self.assertEqual(GuiConfig(Path(d)).advanced()["install_scope"], "machine")

    def test_the_words(self):
        self.assertEqual(adminalert.INSTALL_SETTING_LABEL, "Install new tools for")
        self.assertEqual((adminalert.INSTALL_JUST_ME, adminalert.INSTALL_EVERYONE), ("Just me", "Everyone on this PC"))
        self.assertEqual([lab for _i, lab in adminalert.CHOICES], ["Approve at the PC", "Install just for me instead", "Skip"])


class SettingApiTests(GuiCase):
    def test_get_put_roundtrip(self):
        body = self.c.get("/api/advanced")[2]
        self.assertEqual(body["install_scope"], "user")
        st = self.c.request("PUT", "/api/advanced", {"install_scope": "machine"})[0]
        self.assertEqual(st, 200)
        self.assertEqual(self.c.get("/api/advanced")[2]["install_scope"], "machine")
        self.assertEqual(self.c.request("PUT", "/api/advanced", {"install_scope": "sudo"})[0], 400)

    def test_the_page_has_the_setting_and_the_card_script(self):
        js = (Path(__file__).resolve().parent.parent / "trigami" / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        for want in ("Install new tools for", "Just me", "Everyone on this PC", "install_scope", "admin_wait"):
            self.assertIn(want, js)
        admin = (Path(__file__).resolve().parent.parent / "trigami" / "ui" / "static" / "admin.js").read_text(encoding="utf-8")
        self.assertIn("Windows will ask for administrator approval", admin)


# ---- the broker's choice card ---------------------------------------------------------------------------------------
class ChoiceCardTests(unittest.TestCase):
    def setUp(self):
        self.pub = []
        self.broker = ConfirmBroker(lambda kind, payload: self.pub.append((kind, payload)), timeout_s=5.0)

    def ask(self, **kw):
        out = {}

        def go():
            out["choice"] = self.broker.ask_choice("run1", adminalert.TOOL, "why", adminalert.RULE, adminalert.CHOICES, **kw)
        t = threading.Thread(target=go, daemon=True)
        t.start()
        self.addCleanup(t.join, 5)
        return t, out

    def card(self):
        spin(lambda: [p for k, p in self.pub if k == "confirm"])
        return [p for k, p in self.pub if k == "confirm"][-1]

    def test_the_card_carries_the_three_choices_and_is_locked(self):
        t, out = self.ask()
        c = self.card()
        self.assertEqual([x["label"] for x in c["choices"]], ["Approve at the PC", "Install just for me instead", "Skip"])
        self.assertTrue(c["locked"])
        self.assertEqual(c["rule"], "admin.prompt")
        self.broker.answer(c["id"], True, choice="skip")
        t.join(5)
        self.assertEqual(out["choice"], "skip")

    def test_each_choice_comes_back(self):
        for choice in ("pc", "user", "skip"):
            t, out = self.ask()
            c = self.card()
            self.broker.answer(c["id"], True, choice=choice)
            t.join(5)
            self.assertEqual(out["choice"], choice)
            self.pub.clear()

    def test_an_unknown_choice_or_a_plain_yes_is_refused(self):
        t, out = self.ask()
        c = self.card()
        with self.assertRaises(ValueError):
            self.broker.answer(c["id"], True)
        with self.assertRaises(ValueError):
            self.broker.answer(c["id"], True, choice="format-c")
        self.broker.answer(c["id"], True, choice="skip")
        t.join(5)

    def test_a_choice_on_a_plain_card_is_refused(self):
        out = {}
        t = threading.Thread(target=lambda: out.update(ok=self.broker._ask("r", lambda: False, "shell", "x", "why", "shell.ask", False, None)), daemon=True)
        t.start()
        c = self.card()
        with self.assertRaises(ValueError):
            self.broker.answer(c["id"], True, choice="pc")
        self.broker.answer(c["id"], False)
        t.join(5)

    def test_a_choice_card_needs_a_locked_rule(self):
        with self.assertRaises(ValueError):
            self.broker.ask_choice("r", "x", "why", "shell.confirm", adminalert.CHOICES)

    def test_timeout_and_cancel_answer_nothing(self):
        self.broker.timeout_s = 0.2
        self.assertEqual(self.broker.ask_choice("r", adminalert.TOOL, "why", adminalert.RULE, adminalert.CHOICES), "")
        self.broker.timeout_s = 5.0
        self.assertEqual(self.broker.ask_choice("r", adminalert.TOOL, "why", adminalert.RULE, adminalert.CHOICES, lambda: True), "")

    def test_the_card_closes_itself_when_the_prompt_goes_away(self):
        gone = threading.Event()
        t, out = self.ask(still_wanted=lambda: not gone.is_set())
        c = self.card()
        resolved = []
        self.broker.add_listener(lambda k, d: resolved.append((k, d.get("by"))))
        gone.set()
        t.join(5)
        self.assertEqual(out["choice"], "")
        self.assertEqual(self.broker.pending_payloads(), [])
        self.assertIn(("resolved", "gone"), resolved)
        self.assertIn(c["id"], [p["id"] for k, p in self.pub if k == "confirm_resolved"] or [c["id"]])


class NoAutomaticYesTests(unittest.TestCase):
    """"Allow all" and remembered answers must NEVER press a button on the admin card. Braveheart presses only its go-ahead button, and
    only with the line off or after the wait (build 84)."""

    def setUp(self):
        self.pub = []
        self.broker = ConfirmBroker(lambda kind, payload: self.pub.append((kind, payload)), timeout_s=0.4)

    def ask(self):
        return self.broker.ask_choice("r", adminalert.TOOL, "why", adminalert.RULE, adminalert.CHOICES)

    def cards(self):
        return [p for k, p in self.pub if k == "confirm"]

    def test_the_rule_is_in_the_never_auto_set(self):
        self.assertIn("admin.prompt", broker_mod.NEVER_AUTO_RULES)

    def asking(self):
        """Build 84: the line "Ask before Trigami's administrator actions" is on and an unanswered card is refused (the old 1.19.0 behavior)."""
        from trigami.bhlines import BHLines, upgrade_defaults
        self.broker.set_lines(BHLines(upgrade_defaults(False), unanswered="refuse"))

    def test_braveheart_already_on(self):
        self.asking()
        self.broker.set_braveheart(True)
        self.assertEqual(self.ask(), "")  # nobody answered: it timed out instead of being answered yes
        self.assertEqual(len(self.cards()), 1)  # and the card was shown

    def test_braveheart_with_the_line_off_presses_the_go_ahead_button(self):
        self.broker.set_braveheart(True)  # build 84: the fresh defaults leave the line off
        self.assertEqual(self.ask(), "pc")
        self.assertEqual(len(self.cards()), 0)

    def test_allow_all_for_this_chat(self):
        self.broker.auto_all = True
        self.assertEqual(self.ask(), "")
        self.assertEqual(len(self.cards()), 1)

    def test_a_remembered_rule(self):
        self.broker.auto_rules.add("admin.prompt")
        self.assertEqual(self.ask(), "")
        self.assertEqual(len(self.cards()), 1)

    def test_braveheart_turned_on_while_the_card_waits(self):
        self.broker.timeout_s = 1.0
        self.asking()
        out = {}
        t = threading.Thread(target=lambda: out.update(c=self.ask()), daemon=True)
        t.start()
        spin(lambda: self.cards())
        self.broker.set_braveheart(True)
        t.join(5)
        self.assertEqual(out["c"], "")  # timed out; the card was still open when Braveheart came on
        self.assertTrue(any(k == "confirm_resolved" and p["by"] == "timeout" for k, p in self.pub))

    def test_remember_and_allow_all_ticks_on_an_answer_do_not_stick(self):
        self.broker.timeout_s = 5.0
        out = {}
        t = threading.Thread(target=lambda: out.update(c=self.ask()), daemon=True)
        t.start()
        spin(lambda: self.cards())
        self.broker.answer(self.cards()[-1]["id"], True, remember_rule=True, allow_all_run=True, choice="pc")
        t.join(5)
        self.assertEqual(out["c"], "pc")
        self.assertEqual((self.broker.auto_rules, self.broker.auto_all), (set(), False))


class ConfirmApiTests(GuiCase):
    def test_the_api_takes_a_choice(self):
        app = self.inst.app
        out = {}
        t = threading.Thread(target=lambda: out.update(c=app.broker.ask_choice(
            "run1", adminalert.TOOL, "why", adminalert.RULE, adminalert.CHOICES)), daemon=True)
        t.start()
        self.addCleanup(t.join, 5)
        wait_for(lambda: app.broker.pending_payloads())
        cid = app.broker.pending_payloads()[0]["id"]
        self.assertEqual(self.c.request("POST", "/api/confirm", {"id": cid, "approved": True})[0], 400)
        self.assertEqual(self.c.request("POST", "/api/confirm", {"id": cid, "choice": "nope"})[0], 400)
        self.assertEqual(self.c.request("POST", "/api/confirm", {"id": cid, "choice": 7})[0], 400)
        self.assertEqual(self.c.request("POST", "/api/confirm", {"id": cid, "choice": "user"})[0], 200)
        t.join(5)
        self.assertEqual(out["c"], "user")
        self.assertEqual(self.c.request("POST", "/api/confirm", {"id": cid, "choice": "user"})[0], 409)


# ---- the phone ------------------------------------------------------------------------------------------------------
from .test_phone import CHAT, PhoneCase  # noqa: E402  (after the others; it imports the GUI harness)


class PhoneChoiceTests(PhoneCase):
    def setUp(self):
        super().setUp()
        self.pair()

    def ask_choice(self):
        out = {}
        t = threading.Thread(target=lambda: out.update(c=self.app.broker.ask_choice(
            "run1", adminalert.TOOL, adminalert.running_command_text(), adminalert.RULE, adminalert.CHOICES,
            args_text="winget install --id X")), daemon=True)
        t.start()
        self.addCleanup(t.join, 5)
        wait_for(lambda: self.app.broker.pending_payloads())
        return self.app.broker.pending_payloads()[0]["id"], out, t

    def tap(self, cid, data):
        self.fake.push(callback_query={"id": f"q{self.fake.next_update}", "data": data, "from": {"id": CHAT},
                                       "message": {"message_id": self.fake.sent[-1]["message_id"], "chat": {"id": CHAT}}})

    def test_three_buttons_and_the_command(self):
        cid, out, t = self.ask_choice()
        msg = self.card()
        rows = msg["reply_markup"]["inline_keyboard"]
        self.assertEqual([r[0]["text"] for r in rows], ["Approve at the PC", "Install just for me instead", "Skip"])
        self.assertIn("winget install --id X", msg["text"])
        self.assertIn("waiting for a Windows administrator prompt", msg["text"])
        self.assertIn("never automatic", msg["text"])
        self.app.broker.answer(cid, True, choice="skip")
        t.join(5)

    def test_each_button_answers_with_its_choice(self):
        for i, want in enumerate(("pc", "user", "skip")):
            cid, out, t = self.ask_choice()
            self.card(i + 1)
            self.tap(cid, f"c{i}:{cid}")
            t.join(5)
            self.assertEqual(out["c"], want)
            wait_for(lambda: not self.app.broker.pending_payloads())

    def test_a_plain_approve_tap_cannot_answer_it(self):
        cid, out, t = self.ask_choice()
        self.card()
        self.tap(cid, f"a:{cid}")
        time.sleep(0.4)
        self.assertEqual(len(self.app.broker.pending_payloads()), 1)
        self.app.broker.answer(cid, True, choice="skip")
        t.join(5)

    def test_the_message_is_edited_when_the_prompt_is_gone(self):
        gone = threading.Event()
        out = {}
        t = threading.Thread(target=lambda: out.update(c=self.app.broker.ask_choice(
            "run1", adminalert.TOOL, "why", adminalert.RULE, adminalert.CHOICES, still_wanted=lambda: not gone.is_set())), daemon=True)
        t.start()
        wait_for(lambda: self.app.broker.pending_payloads())
        self.card()
        gone.set()
        t.join(5)
        wait_for(lambda: self.fake.edits)
        self.assertIn("Windows prompt is gone", self.fake.edits[-1]["text"])


# ---- the Everyone-on-this-PC install path ---------------------------------------------------------------------------
class ScriptedAlerts(Alerts):
    def __init__(self, answer, log):
        super().__init__(ask=self._ask, on_wait=None)
        self.answer, self.log, self.asked = answer, log, []

    def _ask(self, reason, command_text, still_open):
        self.log.append("card")
        self.asked.append((reason, command_text))
        return self.answer


class EveryoneTests(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.dir = Path(self._t.name).resolve()
        self.ws = self.dir / "ws"
        self.ws.mkdir()
        self.local = self.dir / "Local"
        self.local.mkdir()
        self.env = {"PATH": "C:\\a", "LOCALAPPDATA": str(self.local)}
        self.log: list[str] = []
        self.fk = Fakes(self.dir)
        self.registered = []

    def stage_node(self):
        name = "node-v22.11.0-win-x64.zip"
        z = zip_bytes({"node-v22.11.0-win-x64/node.exe": b"MZ", "node-v22.11.0-win-x64/npm.cmd": b"@echo"})
        import hashlib
        self.fk.web["https://nodejs.org/dist/index.json"] = json.dumps(INDEX).encode()
        self.fk.web["https://nodejs.org/dist/v22.11.0/SHASUMS256.txt"] = f"{hashlib.sha256(z).hexdigest()}  {name}\n".encode()
        self.fk.web[f"https://nodejs.org/dist/v22.11.0/{name}"] = z

    def run_ensure(self, answer, scope="machine", worker=False, alerts=True, **kw):
        log = self.log
        al = ScriptedAlerts(answer, log) if alerts else None
        calls = []

        def runner(argv, timeout, on_line, is_canceled=None):
            log.append("winget")
            calls.append(argv)
            return 0
        which = lambda n: "C:\\w\\winget.exe" if n == "winget" else None  # noqa: E731
        local = str(self.local)
        out = stack.ensure(self.ws, "make a website", ask=lambda *a: True, worker=worker, runner=runner, which=which,
                           exists=lambda p: str(p).startswith(local) and os.path.exists(p), environ=self.env,
                           reader=lambda: [], register=self.registered.append, emit=lambda t: None, platform="win32",
                           install_scope=scope, alerts=al, user_deps=self.fk.deps(), **kw)
        return out, al, calls

    def test_the_card_comes_before_winget_and_pc_then_starts_winget(self):
        out, al, calls = self.run_ensure(uacwatch.CHOICE_PC)
        self.assertEqual(self.log[:2], ["card", "winget"])  # paused and asked BEFORE winget started
        self.assertEqual(len(al.asked), 1)
        self.assertIn("needs Windows administrator approval", al.asked[0][0])
        self.assertEqual(calls[0][calls[0].index("--id") + 1], "OpenJS.NodeJS.LTS")
        self.assertNotIn("--scope", calls[0])

    def test_just_for_me_switches_to_the_per_user_install(self):
        self.stage_node()
        out, al, calls = self.run_ensure(uacwatch.CHOICE_USER)
        self.assertEqual(calls, [])  # winget never ran
        self.assertEqual(self.log, ["card"])
        self.assertTrue(out.installed, out.note)
        self.assertTrue((self.local / "Programs" / "Trigami Tools" / "node" / "node.exe").exists())
        self.assertTrue(self.registered)  # offered to the tool folders

    def test_skip_and_no_answer_fall_back_to_python(self):
        for answer in (uacwatch.CHOICE_SKIP, ""):
            self.log.clear()
            with tempfile.TemporaryDirectory() as d:
                self.ws = Path(d)
                out, al, calls = self.run_ensure(answer)
            self.assertEqual(calls, [], answer)
            self.assertEqual(self.log, ["card"])
            self.assertEqual(out.stack, "python")
            self.assertIn("you chose to skip it", out.note)

    def test_just_me_never_raises_the_card(self):
        self.stage_node()
        out, al, calls = self.run_ensure(uacwatch.CHOICE_PC, scope="user")
        self.assertEqual((al.asked, calls), ([], []))
        self.assertTrue(out.installed)

    def test_worker_mode_installs_nothing_and_never_asks(self):
        out, al, calls = self.run_ensure(uacwatch.CHOICE_PC, worker=True)
        self.assertEqual((al.asked, calls, out.stack), ([], [], "python"))

    def test_install_one_in_worker_mode_goes_per_user_never_machine_wide(self):
        self.stage_node()
        ok, why, how = stack.install_one("OpenJS.NodeJS.LTS", scope="machine", alerts=Alerts(ask=None, worker=True),
                                         worker=True, runner=lambda *a: self.fail("winget must not run"),
                                         deps=self.fk.deps(), environ=self.env)
        self.assertEqual((ok, how), (True, "user"))

    def test_an_elevated_trigami_never_installs(self):
        self.stage_node()
        with mock.patch.object(uacwatch, "running_elevated", return_value=True):
            out, al, calls = self.run_ensure(uacwatch.CHOICE_PC)
        self.assertEqual((calls, al.asked), ([], []))
        self.assertEqual(out.stack, "python")
        self.assertIn("running as administrator", out.note)

    def test_no_per_user_installer_says_it_needs_everyone(self):
        self.fk.run_code = 0x8A150010
        ok, why, how = stack.install_one("JRSoftware.InnoSetup", scope="user", deps=self.fk.deps(), environ=self.env)
        self.assertFalse(ok)
        self.assertIn("needs Everyone on this PC", why)

    def test_without_a_way_to_ask_the_old_machine_wide_flow_is_unchanged(self):
        out, al, calls = self.run_ensure(uacwatch.CHOICE_PC, alerts=False)
        self.assertEqual(self.log, ["winget"])

    def test_the_helper_seam_says_no_without_a_helper(self):
        self.assertFalse(adminalert.admin_helper_installed("Microsoft.DotNet.SDK.8", probe=lambda pid: False))


# ---- a command that waits on an admin prompt ------------------------------------------------------------------------
class RunnerTests(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.ws = Path(self._t.name).resolve()
        self.rows = [("consent.exe", 9, 5)]
        self.waits = []
        self.asked = []
        self.notes = []

    def toolbox(self, answer, seconds=20):
        tb = Toolbox(self.ws, shell_timeout=30)

        def ask(reason, command_text, still_open):
            self.asked.append((reason, command_text, still_open()))
            if answer == "pc":
                self.rows.clear()  # the person answered the Windows prompt at the PC
            return answer
        tb.admin = Alerts(ask=ask, on_wait=self.waits.append, note=self.notes.append)
        tb.uac_probe = (lambda: list(self.rows), 5, 0.1)
        self.cmd = {"command": f"Start-Sleep {seconds}" if os.name == "nt" else f"sleep {seconds}"}
        return tb

    def test_just_me_stops_the_command_and_tells_the_model(self):
        tb = self.toolbox("user")
        t0 = time.monotonic()
        out = tb.shell(self.cmd)
        self.assertLess(time.monotonic() - t0, 15)  # killed, did not wait for the sleep
        self.assertEqual(out, adminalert.tool_result("user"))
        self.assertIn("per-user install", out)
        self.assertEqual(self.waits[0], True)
        self.assertEqual(self.notes, [adminalert.STOPPED_NOTE])  # the person is told what to do with the prompt left on screen
        self.assertEqual(len(self.asked), 1)
        self.assertIn("Start-Sleep" if os.name == "nt" else "sleep", self.asked[0][1])

    def test_skip_stops_the_command_and_tells_the_model_to_pick_another_way(self):
        out = self.toolbox("skip").shell(self.cmd)
        self.assertEqual(out, adminalert.tool_result("skip"))
        self.assertIn("pick another way", out.lower())
        self.assertNotIn("per-user install", out)

    def test_approve_at_the_pc_keeps_waiting_and_the_command_finishes(self):
        tb = self.toolbox("pc", seconds=1)
        out = tb.shell(self.cmd)
        self.assertTrue(out.startswith("exit code 0"), out)
        self.assertEqual(self.waits[0], True)
        self.assertEqual(self.waits[-1], False)  # the wait line is cleared

    def test_a_prompt_in_another_session_changes_nothing(self):
        self.rows[:] = [("consent.exe", 9, 8)]
        tb = self.toolbox("user", seconds=1)
        out = tb.shell(self.cmd)
        self.assertTrue(out.startswith("exit code 0"), out)
        self.assertEqual((self.asked, self.waits), ([], []))

    def test_no_alert_hook_runs_exactly_as_before(self):
        tb = Toolbox(self.ws, shell_timeout=30)
        self.assertTrue(tb.shell({"command": "echo hi"}).startswith("exit code 0"))

    def test_the_command_timeout_still_applies_when_nobody_answers(self):
        tb = self.toolbox("", seconds=20)
        tb.shell_timeout = 1.5
        out = tb.shell(self.cmd)
        self.assertIn("timed out", out)


# ---- the words the person and the model see while it waits ---------------------------------------------------------
class WaitingTextTests(unittest.TestCase):
    def test_the_status_line_says_waiting_for_a_windows_admin_prompt(self):
        self.assertTrue(adminalert.waiting_note().startswith("Waiting for a Windows admin prompt"))
        self.assertEqual(uacwatch.WAITING_TEXT, "Waiting for a Windows admin prompt")

    def test_worker_status_has_a_waiting_note(self):
        from trigami.mcpserver.engine import Job, WorkerEngine
        job = Job("t1", "task", {"name": "p"}, "m", 5, "caller")
        session = types.SimpleNamespace(toolbox=types.SimpleNamespace(admin=None))
        WorkerEngine._worker_alerts(session, job)
        self.assertIsNone(session.toolbox.admin.ask)  # nobody can answer a card in worker mode
        self.assertTrue(session.toolbox.admin.worker)
        session.toolbox.admin.on_wait(True)
        self.assertTrue(job.status_dict()["waiting_note"].startswith("Waiting for a Windows admin prompt"))
        session.toolbox.admin.on_wait(False)
        self.assertNotIn("waiting_note", job.status_dict())

    def test_the_window_publishes_admin_wait_and_the_card(self):
        from trigami.ui.runner import Runner
        events = []
        app = types.SimpleNamespace(bus=types.SimpleNamespace(publish=lambda k, d: events.append((k, d))),
                                    broker=mock.Mock(), _phone=None)
        app.broker.ask_choice.return_value = "skip"
        r = Runner.__new__(Runner)
        r.app = app
        r._cancel_requested = threading.Event()
        al = r._admin_alerts("run9")
        self.assertEqual(al.choose("why", "cmd", lambda: True), "skip")
        args = app.broker.ask_choice.call_args[0]
        self.assertEqual((args[1], args[3]), ("admin_prompt", "admin.prompt"))
        al.on_wait(True)
        al.on_wait(False)
        self.assertEqual(events, [("admin_wait", {"run": "run9", "active": True}), ("admin_wait", {"run": "run9", "active": False})])


if __name__ == "__main__":
    unittest.main()
