"""Build 53 (1.9.2): the "Approve installs too" switch under Braveheart."""
from __future__ import annotations

import threading
import time
import unittest

from trigami import __version__, brand, stack
from trigami.bhlines import BHLines, upgrade_defaults
from trigami.ui.broker import ConfirmBroker, NEVER_AUTO_RULES


def _ask(broker, rule):
    out = []
    t = threading.Thread(target=lambda: out.append(broker.ask("r1", "install_tools", "why", rule)), daemon=True)
    t.start()
    return t, out


class ApproveInstallsTests(unittest.TestCase):
    def setUp(self):
        self.published = []
        self.resolved = []
        self.broker = ConfirmBroker(lambda k, p: self.published.append((k, p)), timeout_s=5)
        # build 84: "Approve installs too" is the line "Ask before installing software" turned off; these tests model an upgraded install
        # (every ask line on) where an unanswered card is refused, as in 1.19.0
        self.broker.set_lines(BHLines(upgrade_defaults(False), unanswered="refuse"))
        self.broker.add_listener(lambda k, d: self.resolved.append(d) if k == "resolved" else None)
        self.addCleanup(self.broker.shutdown)

    def _waiting(self, rule):
        return [p for k, p in self.published if k == "confirm" and p["rule"] == rule]

    def _stays_locked(self, rule):
        t, out = _ask(self.broker, rule)
        time.sleep(0.3)
        self.assertEqual(out, [], rule + " must wait for a click")
        pend = self._waiting(rule)
        self.assertEqual(len(pend), 1)
        self.broker.answer(pend[0]["id"], False)
        t.join(2)
        self.assertEqual(out, [False])

    def test_off_by_default_and_install_card_asks(self):
        self.assertFalse(self.broker.approve_installs)
        self.broker.set_braveheart(True)
        self._stays_locked(stack.ASK_RULE)

    def test_on_auto_approves_install_and_marks_the_switch(self):
        self.broker.set_braveheart(True)
        self.assertTrue(self.broker.set_approve_installs(True))
        t, out = _ask(self.broker, stack.ASK_RULE)
        t.join(2)
        self.assertEqual(out, [True])
        self.assertEqual(self._waiting(stack.ASK_RULE), [])
        self.assertEqual(self.resolved[-1]["by"], "braveheart")
        self.assertTrue(self.broker.installs_auto())

    def test_cannot_turn_on_without_braveheart(self):
        self.assertFalse(self.broker.set_approve_installs(True))
        self.assertFalse(self.broker.installs_auto())
        self._stays_locked(stack.ASK_RULE)

    def test_braveheart_off_means_no_auto_install_and_the_line_is_kept(self):
        self.broker.set_braveheart(True)
        self.broker.set_approve_installs(True)
        self.broker.set_braveheart(False)
        self.assertFalse(self.broker.approve_installs)  # nothing is automatic with Braveheart off
        self._stays_locked(stack.ASK_RULE)
        self.broker.set_braveheart(True)  # build 84: the lines are kept when Braveheart goes off, so the line is still off
        self.assertTrue(self.broker.installs_auto())
        self.broker.set_approve_installs(False)
        self.assertFalse(self.broker.installs_auto())
        self.published.clear()
        self._stays_locked(stack.ASK_RULE)

    def test_other_locked_rules_stay_locked(self):
        self.broker.set_braveheart(True)
        self.broker.set_approve_installs(True)
        for rule in sorted(NEVER_AUTO_RULES - {stack.ASK_RULE}):
            self._stays_locked(rule)

    def test_turning_it_on_answers_a_waiting_install_card_only(self):
        self.broker.set_braveheart(True)
        t, out = _ask(self.broker, stack.ASK_RULE)
        t2, out2 = _ask(self.broker, "admin.prompt")
        time.sleep(0.3)
        self.broker.set_approve_installs(True)
        t.join(2)
        self.assertEqual(out, [True])
        time.sleep(0.2)
        self.assertEqual(out2, [])
        self.broker.answer(self._waiting("admin.prompt")[0]["id"], False)
        t2.join(2)

    def test_new_broker_starts_off(self):  # a restart builds a new one; nothing is saved
        self.broker.set_braveheart(True)
        self.broker.set_approve_installs(True)
        fresh = ConfirmBroker(lambda k, p: None)
        self.addCleanup(fresh.shutdown)
        self.assertFalse(fresh.approve_installs)


class StackAuditTests(unittest.TestCase):
    def _run(self, auto):
        import tempfile
        from pathlib import Path
        from tests.test_stack import Install, NO_REG
        calls = []

        class Audit:
            def record(self, tool, args, **kw):
                calls.append(kw)
                return True

            def event(self, *a, **k):
                return True

        def ask(tool, args, reason):
            return True
        ask.auto_install = lambda: auto
        have = {"winget"}
        with tempfile.TemporaryDirectory() as d:
            stack.ensure(Path(d), "a Windows desktop app", ask=ask, runner=Install(tools=have),
                         which=lambda n: ("C:\bin\\" + n) if n in have else None, exists=lambda p: False,
                         environ={"PATH": "C:\a"}, reader=NO_REG, audit=Audit(), register=lambda p: None,
                         emit=lambda t: None, platform="win32", install_scope="user")
        return [c for c in calls if c.get("verdict") in ("allow", "confirm")]

    def test_audit_records_auto_approved_install(self):
        rec = self._run(True)
        self.assertTrue(rec)
        self.assertEqual((rec[0]["verdict"], rec[0]["auto_allowed"]), ("allow", True))
        self.assertIn("Ask before installing software", rec[0]["reason"])

    def test_audit_records_a_normal_click_as_before(self):
        rec = self._run(False)
        self.assertTrue(rec)
        self.assertEqual((rec[0]["verdict"], rec[0]["auto_allowed"]), ("confirm", False))


class VersionTests(unittest.TestCase):
    def test_version(self):
        self.assertEqual((__version__, brand.BUILD), ("2.0.0", "105"))


from tests.test_ui_server import GuiCase  # noqa: E402


class ApiTests(GuiCase):
    def test_needs_braveheart_and_confirm_and_shows_in_state(self):
        from trigami.bhlines import BHLines, upgrade_defaults
        self.inst.app.set_lines(BHLines(upgrade_defaults(False)))  # build 84: an upgraded install asks about installs; fresh ones do not
        self.assertIs(self.state()["approve_installs"], False)
        st, _, _ = self.c.post("/api/braveheart/installs", {"confirm": True})
        self.assertEqual(st, 409)  # Braveheart is off
        self.c.post("/api/braveheart", {"confirm": True})
        st, _, _ = self.c.post("/api/braveheart/installs", {})
        self.assertEqual(st, 400)
        self.assertIs(self.state()["approve_installs"], False)
        st, _, _ = self.c.post("/api/braveheart/installs", {"confirm": True})
        self.assertEqual(st, 200)
        self.assertIs(self.state()["approve_installs"], True)
        self.c.delete("/api/braveheart/installs")
        self.assertIs(self.state()["approve_installs"], False)
        self.c.post("/api/braveheart/installs", {"confirm": True})
        self.c.delete("/api/braveheart")
        self.assertIs(self.state()["approve_installs"], False)
        self.assertFalse(self.inst.app.broker.approve_installs)
