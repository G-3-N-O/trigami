"""Build 36: text typed into the browser is not written in plain text to the audit log or the activity event. A password
field (or a call approved through the password ask) hides it completely; any other fill keeps at most 40 characters."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from trigami import browser as B
from trigami.audit import AuditLog
from trigami.executor import Executor

from .test_build36_browsing import LOGIN, PLAIN, Base
from ._pro import needs_pro  # open core: these tests exercise Trigami Pro code


class HelperTests(unittest.TestCase):
    def test_hidden_cut_and_untouched(self):
        a = {"action": "fill", "field": 2, "text": "hunter22"}
        self.assertEqual(B.redact_browse_args("browse", a, True)["text"], "[typed text hidden, 8 characters]")
        self.assertEqual(a["text"], "hunter22")  # a copy: the call keeps its own text
        self.assertEqual(B.redact_browse_args("browse", a)["text"], "hunter22")
        long = {"action": "fill", "field": 1, "text": "x" * 100}
        cut = B.redact_browse_args("browse", long)["text"]
        self.assertTrue(cut.startswith("x" * 40 + " ") and "x" * 41 not in cut)
        other = {"action": "open", "url": "https://a.example.com/"}
        self.assertIs(B.redact_browse_args("browse", other, True), other)
        self.assertEqual(B.redact_browse_args("browse", {"action": "type", "text": "abc"}, True)["text"],
                         "[typed text hidden, 3 characters]")


class AuditTests(Base):
    def run_fill(self, args, confirm_yes=True):
        pol, tb = self.stack("full")
        self.open(tb, LOGIN if args["field"] == 2 else PLAIN)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        log = Path(tmp.name) / "audit.jsonl"
        ex = Executor(pol, tb, lambda t, a, r: confirm_yes, audit=AuditLog(log))
        res = ex.run("browse", args)
        rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
        return res, rows

    @needs_pro
    def test_a_password_is_never_in_the_audit_row_or_the_ui_args(self):
        res, rows = self.run_fill({"action": "fill", "field": 2, "text": "hunter22"})
        self.assertEqual(res.status, "ok")
        self.assertEqual(self.made[0][2].did, [("fill", "f2", "hunter22")])  # it really was typed
        self.assertNotIn("hunter22", json.dumps(rows))
        self.assertEqual(rows[-1]["args"]["text"], "[typed text hidden, 8 characters]")
        self.assertEqual(res.shown_args["text"], "[typed text hidden, 8 characters]")

    @needs_pro
    def test_a_declined_password_is_hidden_too(self):
        res, rows = self.run_fill({"action": "fill", "field": 2, "text": "hunter22"}, confirm_yes=False)
        self.assertEqual(res.status, "declined")
        self.assertNotIn("hunter22", json.dumps(rows))
        self.assertEqual(res.shown_args["text"], "[typed text hidden, 8 characters]")

    @needs_pro
    def test_an_ordinary_fill_keeps_at_most_forty_characters(self):
        res, rows = self.run_fill({"action": "fill", "field": 1, "text": "y" * 90})
        self.assertEqual(res.status, "ok")
        self.assertNotIn("y" * 41, json.dumps(rows))
        self.assertIn("y" * 40, rows[-1]["args"]["text"])
        self.assertNotIn("y" * 41, res.shown_args["text"])
        self.assertEqual(self.made[0][2].did[-1][2], "y" * 90)  # the page got all of it

    @needs_pro
    def test_a_short_ordinary_fill_is_unchanged(self):
        res, rows = self.run_fill({"action": "fill", "field": 1, "text": "me@example.com"})
        self.assertEqual(rows[-1]["args"]["text"], "me@example.com")


if __name__ == "__main__":
    unittest.main()
