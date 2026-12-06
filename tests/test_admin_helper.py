"""Build 38a, item 4d: the optional admin helper (trigami/adminhelper.py, private/adminhelper/*). Fakes only: no real
service, no pipe, no Windows prompt, no network. The C# service has its own `--self-test`, run here when csc exists."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from trigami import adminalert, adminhelper, stack, uninstall
from trigami.adminalert import Alerts
from trigami.ui import broker as broker_mod
from trigami.ui.broker import ConfirmBroker

from ._pro import needs_pro
from .test_admin_alert import spin
from .ui_harness import GuiCase

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "private" / "adminhelper"  # open core: the service source is Trigami Pro
needs_helper_src = unittest.skipUnless((SRC / "TrigamiAdminHelper.cs").is_file(), "the admin helper source (private/) is not in this tree")
ME = "S-1-5-21-111-222-333-1001"
OTHER = "S-1-5-21-111-222-333-1002"

SC_RUNNING = """
SERVICE_NAME: TrigamiAdminHelper
        TYPE               : 10  WIN32_OWN_PROCESS
        STATE              : 4  RUNNING
                                (STOPPABLE, NOT_PAUSABLE, ACCEPTS_SHUTDOWN)
        WIN32_EXIT_CODE    : 0  (0x0)
        PID                : 4321
"""
SC_STOPPED = SC_RUNNING.replace("4  RUNNING", "1  STOPPED").replace("4321", "0")


class FakeWorld:
    """sc.exe, whoami and the files, as one object that builds adminhelper.Deps."""

    def __init__(self, installed=True, running=True, recorded=ME, me=ME, version="1.0.0", source="C:\\app\\admin-helper\\TrigamiAdminHelper.exe"):
        self.installed, self.running, self.recorded, self.me, self.version, self.source = installed, running, recorded, me, version, source
        self.pipe_calls: list[tuple] = []
        self.pipe_reply = ("OK 0", "")
        self.elevated: list[tuple] = []
        self.elevate_result = (True, 0, "")
        self.runs: list[list[str]] = []
        self.installed_exe = False  # is the admin-only copy in Program Files there
        self.cleaned: list[str] = []

    def copy_of(self, src):
        return src + ".copy"

    def copy_private(self, src):
        return self.copy_of(src), (lambda: self.cleaned.append(src))

    def run(self, argv, timeout):
        self.runs.append(list(argv))
        name = Path(argv[0]).name.lower()
        if name == "sc.exe":
            if not self.installed:
                return 1060, "[SC] EnumQueryServicesStatus:OpenService FAILED 1060"
            return 0, SC_RUNNING if self.running else SC_STOPPED
        if name == "whoami.exe":
            return 0, f'"pc\\\\sam","{self.me}"\r\n'
        return 1, ""

    def read_text(self, path):
        if not self.installed:
            return None
        return {"version.txt": self.version, "installer-sid.txt": self.recorded}.get(Path(path).name)

    def deps(self, nonce="a" * 32):
        return adminhelper.Deps(
            run=self.run, read_text=self.read_text, program_files=lambda: "C:\\Program Files",
            source_exe=lambda: self.source,
            elevate=lambda exe, args, timeout: (self.elevated.append((exe, list(args))) or self.elevate_result),
            pipe=lambda line, timeout, pid: (self.pipe_calls.append((line, pid)) or self.pipe_reply),
            copy_private=self.copy_private, is_file=lambda p: self.installed_exe and Path(p).name == "TrigamiAdminHelper.exe",
            nonce=lambda: nonce, environ={})


class StatusTests(unittest.TestCase):
    def test_ready(self):
        st = adminhelper.status(FakeWorld().deps())
        self.assertEqual((st.installed, st.running, st.mine, st.ready, st.version, st.service_pid), (True, True, True, True, "1.0.0", 4321))

    def test_not_installed(self):
        st = adminhelper.status(FakeWorld(installed=False).deps())
        self.assertEqual((st.installed, st.ready, st.detail), (False, False, "not installed"))

    def test_stopped(self):
        st = adminhelper.status(FakeWorld(running=False).deps())
        self.assertEqual((st.installed, st.running, st.ready), (True, False, False))

    def test_installed_for_another_account_is_not_mine(self):
        st = adminhelper.status(FakeWorld(recorded=OTHER).deps())
        self.assertEqual((st.installed, st.running, st.mine, st.ready), (True, True, False, False))
        self.assertIn("another Windows account", st.detail)

    def test_the_sid_compare_ignores_case_only(self):
        self.assertTrue(adminhelper.status(FakeWorld(recorded=ME.lower()).deps()).mine)
        self.assertFalse(adminhelper.status(FakeWorld(recorded=ME + "0").deps()).mine)

    def test_a_failing_probe_is_not_ready(self):
        w = FakeWorld()
        d = w.deps()
        d.run = mock.Mock(side_effect=OSError("no sc"))
        self.assertFalse(adminhelper.status(d).ready)

    def test_status_uses_absolute_system_paths(self):
        w = FakeWorld()
        adminhelper.status(w.deps())
        for argv in w.runs:
            self.assertTrue(os.path.isabs(argv[0]), argv)

    @needs_pro
    def test_usable_for_needs_the_id_and_a_ready_helper(self):
        d = FakeWorld().deps()
        self.assertTrue(adminhelper.usable_for("Git.Git", d))
        self.assertFalse(adminhelper.usable_for("Evil.Thing", d))
        self.assertFalse(adminhelper.usable_for("Git.Git", FakeWorld(running=False).deps()))


@needs_pro
class RequestTests(unittest.TestCase):
    def test_only_the_id_and_a_nonce_go_over_the_pipe(self):
        w = FakeWorld()
        res = adminhelper.request("Git.Git", w.deps("0123456789abcdef0123456789abcdef"))
        self.assertTrue(res.ok)
        self.assertEqual(w.pipe_calls, [("INSTALL Git.Git 0123456789abcdef0123456789abcdef", 4321)])
        self.assertRegex(w.pipe_calls[0][0], r"^INSTALL [A-Za-z0-9.]+ [0-9a-f]{32}$")

    def test_every_listed_id_is_sendable_and_nothing_else_is(self):
        for pid in adminhelper.ALLOWED_IDS:
            w = FakeWorld()
            self.assertTrue(adminhelper.request(pid, w.deps()).ok, pid)
        for bad in ("Evil.Package", "git.git", "Git.Git /S", "Git.Git\nINSTALL Evil", "C:\\x\\y.exe", "https://x.example/a.exe",
                    "..\\Git.Git", "", "Git.Git ", None, 5):
            w = FakeWorld()
            res = adminhelper.request(bad, w.deps())
            self.assertFalse(res.ok, repr(bad))
            self.assertFalse(res.unreachable)
            self.assertEqual(w.pipe_calls, [], "an id off the list must be refused before the pipe is touched: %r" % (bad,))

    def test_a_helper_that_is_not_ready_is_unreachable_and_the_pipe_is_untouched(self):
        for w in (FakeWorld(installed=False), FakeWorld(running=False), FakeWorld(recorded=OTHER)):
            res = adminhelper.request("Git.Git", w.deps())
            self.assertTrue(res.unreachable)
            self.assertEqual(w.pipe_calls, [])

    def test_a_pipe_failure_is_unreachable(self):
        w = FakeWorld()
        w.pipe_reply = ("", "the admin helper is not running")
        res = adminhelper.request("Git.Git", w.deps())
        self.assertTrue(res.unreachable)
        d = w.deps()
        d.pipe = mock.Mock(side_effect=OSError("boom"))
        self.assertTrue(adminhelper.request("Git.Git", d).unreachable)

    def test_a_bad_nonce_never_sends(self):
        w = FakeWorld()
        self.assertFalse(adminhelper.request("Git.Git", w.deps("short")).ok)
        self.assertEqual(w.pipe_calls, [])

    def test_replies(self):
        self.assertEqual((adminhelper.parse_reply("OK 0").ok, adminhelper.parse_reply("OK 0").restart), (True, False))
        self.assertTrue(adminhelper.parse_reply("OK 3010").restart)
        self.assertTrue(adminhelper.parse_reply("OK 1641").restart)
        r = adminhelper.parse_reply("REFUSED package is not on the allowlist")
        self.assertFalse(r.ok)
        self.assertIn("allowlist", r.why)
        r = adminhelper.parse_reply("FAILED 1603 the installer stopped with an error")
        self.assertEqual((r.ok, r.code), (False, 1603))
        r = adminhelper.parse_reply("FAILED download: network error (Timeout)")
        self.assertFalse(r.ok)
        for junk in ("", "HELLO", "OK", "OK abc", "OK 1 2", "ok 0", "OK 0\x00", "OK 12345678901234", "PWNED 0"):
            self.assertFalse(adminhelper.parse_reply(junk).ok, junk)

    @needs_helper_src
    def test_the_list_matches_the_service_allowlist_file(self):
        rows = [ln.split("\t") for ln in (SRC / "allowlist.txt").read_text(encoding="utf-8").splitlines() if ln and not ln.startswith("#")]
        self.assertEqual(sorted(r[0] for r in rows), sorted(adminhelper.ALLOWED_IDS))

    @needs_helper_src
    def test_the_allowlist_file_is_pinned_and_https_on_vendor_hosts(self):
        rows = [ln.split("\t") for ln in (SRC / "allowlist.txt").read_text(encoding="utf-8").splitlines() if ln and not ln.startswith("#")]
        hosts = {"download.microsoft.com", "nodejs.org", "github.com"}
        for r in rows:
            self.assertEqual(len(r), 6, r)
            self.assertRegex(r[4], r"^[0-9a-f]{64}$")
            self.assertIn(r[2], ("exe", "msi"))
            m = re.match(r"^https://([^/]+)/", r[3])
            self.assertTrue(m and m.group(1) in hosts, r[3])
            self.assertNotRegex(r[5], r"[\"'&|;<>^%$`]")

    @needs_helper_src
    def test_the_csharp_allowlist_hosts_match_the_python_test(self):
        cs = (SRC / "TrigamiAdminHelper.cs").read_text(encoding="utf-8")
        self.assertIn('Hosts = { "download.microsoft.com", "nodejs.org", "github.com" }', cs)


@needs_pro
class InstallRemoveTests(unittest.TestCase):
    def test_install_runs_the_shipped_exe_elevated_with_this_accounts_sid_only(self):
        w = FakeWorld()
        ok, msg = adminhelper.install(w.deps())
        self.assertTrue(ok, msg)
        self.assertEqual(w.elevated, [(w.copy_of(w.source), ["--install", "--user-sid", ME])])
        self.assertEqual(w.cleaned, [w.source])

    def test_the_unsigned_flag_needs_the_development_variable(self):
        w = FakeWorld()
        d = w.deps()
        d.environ = {"TRIGAMI_ADMIN_HELPER_ALLOW_UNSIGNED": "1"}
        adminhelper.install(d)
        self.assertEqual(w.elevated[0][1][-1], "--allow-unsigned")
        w2 = FakeWorld()
        adminhelper.install(w2.deps())
        self.assertNotIn("--allow-unsigned", w2.elevated[0][1])

    def test_installed_build_checks_the_helper_is_signed_like_trigami(self):
        w = FakeWorld()
        d = w.deps()
        d.packaged = lambda: True
        d.signer = lambda path: "CN=G3NO SYSTEMS, LLC" if path in (sys.executable, w.copy_of(w.source)) else ""
        self.assertTrue(adminhelper.install(d)[0])
        w2 = FakeWorld()
        d2 = w2.deps()
        d2.packaged = lambda: True
        d2.signer = lambda path: "CN=G3NO SYSTEMS, LLC" if path == sys.executable else "CN=Someone Else"
        ok, msg = adminhelper.install(d2)
        self.assertFalse(ok)
        self.assertIn("not signed by Trigami's publisher", msg)
        self.assertEqual(w2.elevated, [])
        w3 = FakeWorld()  # an unsigned trigami.exe (a development build) cannot vouch for anything either
        d3 = w3.deps()
        d3.packaged = lambda: True
        d3.signer = lambda path: ""
        self.assertFalse(adminhelper.install(d3)[0])
        self.assertEqual(w3.elevated, [])

    def test_installed_build_ignores_the_unsigned_development_variable(self):
        w = FakeWorld()
        d = w.deps()
        d.packaged = lambda: True
        d.signer = lambda path: "CN=G3NO SYSTEMS, LLC"
        d.environ = {"TRIGAMI_ADMIN_HELPER_ALLOW_UNSIGNED": "1"}
        adminhelper.install(d)
        self.assertNotIn("--allow-unsigned", w.elevated[0][1])

    def test_no_helper_program_in_this_install(self):
        w = FakeWorld(source=None)
        ok, msg = adminhelper.install(w.deps())
        self.assertFalse(ok)
        self.assertEqual(w.elevated, [])

    def test_a_declined_prompt_and_exit_codes_are_plain_words(self):
        w = FakeWorld()
        w.elevate_result = (False, -1, "You declined the Windows prompt.")
        self.assertEqual(adminhelper.install(w.deps()), (False, "You declined the Windows prompt."))
        w.elevate_result = (True, 4, "")
        ok, msg = adminhelper.install(w.deps())
        self.assertFalse(ok)
        self.assertIn("not validly signed", msg)
        w.elevate_result = (True, 99, "")
        self.assertIn("code 99", adminhelper.install(w.deps())[1])

    def test_an_unknown_account_sid_is_refused_before_any_prompt(self):
        w = FakeWorld(me="")
        self.assertFalse(adminhelper.install(w.deps())[0])
        self.assertEqual(w.elevated, [])

    def test_remove_prefers_the_admin_only_installed_copy(self):
        w = FakeWorld()
        w.installed_exe = True
        self.assertTrue(adminhelper.remove(w.deps())[0])
        # Staged: a program run from the Program Files folder could not delete its own file (build-38 QA).
        self.assertEqual(w.elevated, [(w.copy_of(r"C:\Program Files\Trigami Admin Helper\TrigamiAdminHelper.exe"), ["--remove"])])

    def test_remove_falls_back_to_a_checked_copy_of_the_shipped_program(self):
        w = FakeWorld()
        self.assertTrue(adminhelper.remove(w.deps())[0])
        self.assertEqual(w.elevated, [(w.copy_of(w.source), ["--remove"])])
        w2 = FakeWorld()
        d = w2.deps()
        d.packaged = lambda: True
        d.signer = lambda path: "CN=A" if path == sys.executable else "CN=Other"
        ok, msg = adminhelper.remove(d)
        self.assertFalse(ok)
        self.assertEqual(w2.elevated, [])
        self.assertTrue(w2.cleaned)

    def test_the_private_copy_is_really_a_copy_and_is_deleted(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "TrigamiAdminHelper.exe"
            src.write_bytes(b"MZ")
            copy, cleanup = adminhelper._copy_private(str(src))
            self.assertNotEqual(Path(copy).parent, src.parent)
            self.assertEqual(Path(copy).read_bytes(), b"MZ")
            cleanup()
            self.assertFalse(Path(copy).parent.exists())

    def test_the_uninstaller_step(self):
        w = FakeWorld()
        self.assertEqual(uninstall.remove_admin_helper(Path("."), w.deps()), "admin helper: removed")
        self.assertEqual(w.elevated[-1][1], ["--remove"])
        w = FakeWorld(installed=False)
        self.assertEqual(uninstall.remove_admin_helper(Path("."), w.deps()), "admin helper: not installed")
        self.assertEqual(w.elevated, [])
        self.assertIn(uninstall.remove_admin_helper, uninstall.CLEANUP_STEPS)

    def test_a_service_whose_folder_is_gone_is_still_removed_but_no_service_means_no_prompt(self):
        w = FakeWorld(running=False)
        w.read_text = lambda path: None  # registered, stopped, folder gone
        self.assertEqual(uninstall.remove_admin_helper(Path("."), w.deps()), "admin helper: removed")
        w2 = FakeWorld(installed=False)
        d = w2.deps()
        d.run = mock.Mock(side_effect=OSError("no sc"))  # Windows could not be asked: no prompt
        self.assertEqual(uninstall.remove_admin_helper(Path("."), d), "admin helper: not installed")
        self.assertEqual(w2.elevated, [])

    def test_the_settings_words(self):
        self.assertEqual(adminhelper.SETTINGS_LABEL, "Admin helper")
        self.assertEqual(adminhelper.SETTINGS_HINT,
                         "Lets Trigami install a short list of tools for everyone on this PC after you click, without a Windows "
                         "prompt each time. Installing or removing it asks Windows once.")
        js = (ROOT / "trigami" / "ui" / "static" / "adminhelper.js").read_text(encoding="utf-8")
        self.assertIn(adminhelper.SETTINGS_HINT, js)
        self.assertIn('"Admin helper"', js)


# ---- the card is locked ---------------------------------------------------------------------------------------------------
class LockedCardTests(unittest.TestCase):
    """Braveheart, "allow all" and remembered answers must never press a button on the admin helper card."""

    def setUp(self):
        self.pub = []
        self.broker = ConfirmBroker(lambda kind, payload: self.pub.append((kind, payload)), timeout_s=0.4)

    def ask(self):
        return self.broker.ask_choice("r", adminalert.TOOL_HELPER, "why", adminalert.RULE_HELPER, adminalert.CHOICES_HELPER)

    def cards(self):
        return [p for k, p in self.pub if k == "confirm"]

    def test_rule_is_never_auto(self):
        self.assertIn("admin.helper", broker_mod.NEVER_AUTO_RULES)
        self.assertEqual(adminalert.RULE_HELPER, adminhelper.RULE)

    def test_braveheart_allow_all_and_remembered_answers_do_not_answer(self):
        from trigami.bhlines import BHLines, upgrade_defaults
        self.broker.set_lines(BHLines(upgrade_defaults(False), unanswered="refuse"))  # build 84: Braveheart with the line on and no wait
        self.broker.set_braveheart(True)
        self.assertEqual(self.ask(), "")
        self.broker.set_braveheart(False)
        self.broker.auto_all = True
        self.assertEqual(self.ask(), "")
        self.broker.auto_all = False
        self.broker.auto_rules.add("admin.helper")
        self.assertEqual(self.ask(), "")
        self.assertEqual(len(self.cards()), 3)  # each time the card was shown and nobody answered
        self.assertTrue(all(c["rule"] == "admin.helper" and c["locked"] for c in self.cards()))

    def test_a_click_answers_and_remember_ticks_do_not_stick(self):
        self.broker.timeout_s = 5.0
        out = {}
        t = threading.Thread(target=lambda: out.update(c=self.ask()), daemon=True)
        t.start()
        spin(lambda: self.cards())
        self.assertEqual([c["id"] for c in self.cards()[-1]["choices"]], ["helper", "user", "skip"])
        self.broker.answer(self.cards()[-1]["id"], True, remember_rule=True, allow_all_run=True, choice="helper")
        t.join(5)
        self.assertEqual(out["c"], "helper")
        self.assertEqual((self.broker.auto_rules, self.broker.auto_all), (set(), False))

    def test_the_words(self):
        self.assertEqual([lab for _i, lab in adminalert.CHOICES_HELPER], ["Install with the admin helper", "Install just for me instead", "Skip"])
        self.assertIn("without a Windows prompt", adminalert.helper_install_text("Git"))
        admin_js = (ROOT / "trigami" / "ui" / "static" / "admin.js").read_text(encoding="utf-8")
        self.assertIn("admin.helper", admin_js)


# ---- install_one with the helper ------------------------------------------------------------------------------------------
class HelperAlerts(Alerts):
    def __init__(self, helper_answer="helper", prompt_answer="skip", with_helper_card=True):
        super().__init__(ask=self._prompt, ask_helper=self._helper if with_helper_card else None)
        self.helper_answer, self.prompt_answer, self.cards = helper_answer, prompt_answer, []

    def _helper(self, reason, command_text, still_open):
        self.cards.append(("helper", command_text))
        return self.helper_answer

    def _prompt(self, reason, command_text, still_open):
        self.cards.append(("prompt", command_text))
        return self.prompt_answer


class InstallOneTests(unittest.TestCase):
    PID = "JRSoftware.InnoSetup"

    def run_one(self, alerts, *, helper_ready=True, result=None, worker=False, scope="machine"):
        req = mock.Mock(return_value=result or adminhelper.Result(True, "", 0))
        winget = mock.Mock(return_value=0)
        user = mock.Mock(return_value=mock.Mock(ok=True, why=""))
        with mock.patch.object(adminalert, "admin_helper_installed", return_value=helper_ready) as seam, \
                mock.patch.object(adminhelper, "request", req), mock.patch("trigami.userinstall.install", user):
            out = stack.install_one(self.PID, scope=scope, alerts=alerts, worker=worker, runner=winget, which=lambda n: "C:\\w\\winget.exe",
                                    emit=lambda t: None)
        return out, req, winget, user, seam

    def test_the_click_then_one_request_with_only_the_id_and_no_winget(self):
        al = HelperAlerts("helper")
        out, req, winget, user, _ = self.run_one(al)
        self.assertEqual(out, (True, "", "machine"))
        req.assert_called_once_with(self.PID)
        winget.assert_not_called()
        user.assert_not_called()
        self.assertEqual([c[0] for c in al.cards], ["helper"])  # one card, no Windows-prompt card

    def test_no_request_before_the_click_and_none_after_a_no(self):
        for answer in ("", "skip"):
            al = HelperAlerts(answer)
            out, req, winget, _u, _ = self.run_one(al)
            self.assertFalse(out[0])
            req.assert_not_called()
            winget.assert_not_called()

    def test_install_just_for_me_instead(self):
        out, req, winget, user, _ = self.run_one(HelperAlerts("user"))
        self.assertEqual(out[2], "user")
        req.assert_not_called()
        user.assert_called_once()

    def test_a_worker_never_uses_the_helper_and_never_goes_machine_wide(self):
        for kw in ({"worker": True, "alerts": HelperAlerts("helper")}, {"alerts": Alerts(worker=True, ask_helper=lambda *a: "helper")}):
            al = kw.pop("alerts")
            out, req, winget, user, seam = self.run_one(al, **kw)
            self.assertEqual(out[2], "user")
            req.assert_not_called()
            winget.assert_not_called()
            seam.assert_not_called()

    def test_no_helper_card_where_nobody_can_click(self):
        al = HelperAlerts("helper", prompt_answer="skip", with_helper_card=False)
        out, req, winget, _u, seam = self.run_one(al)
        req.assert_not_called()
        seam.assert_not_called()  # not even asked whether a helper exists
        self.assertEqual([c[0] for c in al.cards], ["prompt"])  # the usual Windows-prompt card, as before

    def test_a_helper_that_is_not_there_uses_the_usual_prompt_card(self):
        al = HelperAlerts("helper", prompt_answer="pc")
        out, req, winget, _u, _ = self.run_one(al, helper_ready=False)
        req.assert_not_called()
        self.assertEqual([c[0] for c in al.cards], ["prompt"])
        winget.assert_called_once()

    def test_just_me_never_looks_at_the_helper(self):
        out, req, winget, user, seam = self.run_one(HelperAlerts("helper"), scope="user")
        self.assertEqual(out[2], "user")
        req.assert_not_called()
        seam.assert_not_called()

    def test_unreachable_after_the_click_falls_back_to_the_usual_prompt(self):
        al = HelperAlerts("helper", prompt_answer="pc")
        out, req, winget, _u, _ = self.run_one(al, result=adminhelper.Result(False, "not running", unreachable=True))
        req.assert_called_once()
        self.assertEqual([c[0] for c in al.cards], ["helper", "prompt"])
        winget.assert_called_once()

    def test_a_refusal_or_failure_is_reported_not_retried_through_winget(self):
        for res in (adminhelper.Result(False, "the admin helper refused: SHA-256 does not match", None),
                    adminhelper.Result(False, "the admin helper could not finish: x", 1603)):
            out, req, winget, _u, _ = self.run_one(HelperAlerts("helper"), result=res)
            self.assertEqual(out, (False, res.why, "machine"))
            winget.assert_not_called()

    def test_audit_row_for_a_helper_install(self):
        audit = mock.Mock()
        with mock.patch.object(adminalert, "admin_helper_installed", return_value=True), \
                mock.patch.object(adminhelper, "request", return_value=adminhelper.Result(True, "", 0)):
            stack.install_one(self.PID, scope="machine", alerts=HelperAlerts("helper"), audit=audit, runner=mock.Mock(),
                              which=lambda n: "w", emit=lambda t: None)
        kw = audit.event.call_args.kwargs
        self.assertEqual((kw["package"], kw["decision"], kw["reason"]), (self.PID, "allow", "installed by the admin helper"))

    def test_the_seam_uses_the_real_check_unless_a_probe_is_given(self):
        self.assertTrue(adminalert.admin_helper_installed("x", probe=lambda p: True))
        with mock.patch.object(adminhelper, "usable_for", return_value=False) as m:
            self.assertFalse(adminalert.admin_helper_installed("Git.Git"))
            m.assert_called_once_with("Git.Git")


# ---- the routes -------------------------------------------------------------------------------------------------------------
class ApiTests(GuiCase):
    def setUp(self):
        super().setUp()
        self.world = FakeWorld()
        self.inst.app.adminhelper_deps = self.world.deps()

    def join(self):
        t = getattr(self.inst.app, "_adminhelper_thread", None)
        if t is not None:
            t.join(5)

    @needs_pro
    def test_status(self):
        st, _h, body = self.c.get("/api/adminhelper")
        self.assertEqual(st, 200)
        self.assertEqual((body["supported"], body["available"], body["busy"]), (True, True, ""))
        self.assertTrue(body["status"]["ready"])
        self.assertEqual(body["status"]["ids"], list(adminhelper.ALLOWED_IDS))

    @needs_pro
    def test_install_needs_confirmed_and_runs_in_the_background(self):
        self.assertEqual(self.c.request("POST", "/api/adminhelper/install", {})[0], 400)
        self.assertEqual(self.world.elevated, [])
        st = self.c.request("POST", "/api/adminhelper/install", {"confirmed": True})[0]
        self.assertEqual(st, 202)
        self.join()
        self.assertEqual(self.world.elevated[0][1][:2], ["--install", "--user-sid"])
        last = self.c.get("/api/adminhelper")[2]
        self.assertEqual((last["busy"], last["last"]["ok"]), ("", True))

    def test_remove_and_a_declined_prompt(self):
        self.world.elevate_result = (False, -1, "You declined the Windows prompt.")
        self.assertEqual(self.c.request("POST", "/api/adminhelper/remove", {"confirmed": True})[0], 202)
        self.join()
        last = self.c.get("/api/adminhelper")[2]["last"]
        self.assertEqual((last["ok"], last["message"]), (False, "You declined the Windows prompt."))
        self.assertEqual(self.world.elevated[0][1], ["--remove"])

    def test_a_phone_cannot_install_or_remove(self):
        with mock.patch("trigami.ui.console_link.request_is_remote", return_value=True):
            for action in ("install", "remove"):
                st = self.c.request("POST", "/api/adminhelper/" + action, {"confirmed": True})[0]
                self.assertEqual(st, 403)
        self.assertEqual(self.world.elevated, [])

    def test_the_page_loads_the_script(self):
        html = (ROOT / "trigami" / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("/adminhelper.js", html)
        self.assertEqual(self.c.get("/adminhelper.js")[0], 200)


# ---- packaging -----------------------------------------------------------------------------------------------------------------
class PackagingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("trigami_build_helper", ROOT / "packaging" / "build.py")
        cls.build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.build)

    def test_csc_command_embeds_the_allowlist_and_is_strict(self):
        cmd = self.build.csc_command("csc.exe", Path("out.exe"))
        self.assertIn("/platform:x64", cmd)
        self.assertIn("/warnaserror+", cmd)
        self.assertTrue(any(a.startswith("/resource:") and a.endswith(",allowlist.txt") for a in cmd))
        self.assertTrue(cmd[-1].endswith("TrigamiAdminHelper.cs"))

    def test_the_helper_is_ours_in_the_signature_audit_and_goes_to_the_installer(self):
        files, ours = self.build.shipped_files(Path("dist/trigami.exe"), None, None, helper=Path("dist/admin-helper/TrigamiAdminHelper.exe"))
        self.assertIn("admin-helper/TrigamiAdminHelper.exe", ours)
        self.assertIn("admin-helper/TrigamiAdminHelper.exe", [l for l, _ in files])
        cmd = self.build.iscc_command("ISCC.exe", "1.0.0", "1", Path("t.exe"), Path("dist"), helper=Path("h.exe"))
        self.assertIn("/DAdminHelperExe=h.exe", cmd)
        iss = (ROOT / "packaging" / "trigami.iss").read_text(encoding="utf-8")
        self.assertIn(r'DestDir: "{app}\admin-helper"', iss)

    def test_the_service_is_never_registered_by_the_installer(self):
        iss = (ROOT / "packaging" / "trigami.iss").read_text(encoding="utf-8").lower()
        self.assertNotIn("sc.exe", iss)
        self.assertNotIn("[service", iss)


@needs_helper_src
@unittest.skipUnless(sys.platform == "win32", "csc.exe is Windows only")
class CSharpSelfTest(unittest.TestCase):
    """Builds the service with the in-box compiler and runs its --self-test (no install, no log, no machine changes)."""

    def test_self_test(self):
        csc = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
        if not csc.is_file():
            self.skipTest("csc.exe (.NET Framework 4.x) not found")
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "TrigamiAdminHelper.exe"
            build = subprocess.run([str(csc), "/nologo", "/target:exe", "/platform:x64", "/warnaserror+", f"/out:{out}",
                                    f"/resource:{SRC / 'allowlist.txt'},allowlist.txt", "/r:System.ServiceProcess.dll",
                                    str(SRC / "TrigamiAdminHelper.cs")], capture_output=True, text=True, timeout=120)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            run = subprocess.run([str(out), "--self-test"], capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("self-test passed", run.stdout)
            self.assertNotIn("FAIL", run.stdout)
            # the usage line for anything else, and no install without administrator rights or a SID
            bad = subprocess.run([str(out), "--install"], capture_output=True, text=True, timeout=30)
            self.assertEqual(bad.returncode, 2)


@needs_helper_src
class HelperVersionTest(unittest.TestCase):
    def test_helper_version_is_the_product_version(self):
        from trigami import __version__
        src = (SRC / "TrigamiAdminHelper.cs").read_text(encoding="utf-8")
        self.assertIn(f'public const string Version = "{__version__}";', src)


if __name__ == "__main__":
    unittest.main()
