"""Build 37: the approval card (and the phone ask and terminal prompt) for typing into a password field never carries the
typed text; the audit row and the activity event already hid it in build 36."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from trigami.audit import AuditLog
from trigami.executor import Executor

from .test_build36_browsing import LOGIN, PLAIN, Base
from ._pro import needs_pro  # open core: these tests exercise Trigami Pro code


class CardTests(Base):
    def run_fill(self, args, yes=True):
        pol, tb = self.stack("full")
        self.open(tb, LOGIN if args["field"] == 2 else PLAIN)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        log = Path(tmp.name) / "audit.jsonl"
        seen = []
        ex = Executor(pol, tb, lambda t, a, r: seen.append((t, json.dumps(a), r)) or yes, audit=AuditLog(log))
        res = ex.run("browse", args)
        return res, seen, log.read_text(encoding="utf-8")

    @needs_pro
    def test_the_card_for_a_password_field_does_not_show_the_text(self):
        res, seen, audit = self.run_fill({"action": "fill", "field": 2, "text": "hunter22"})
        self.assertEqual(len(seen), 1, "a password field always asks")
        self.assertNotIn("hunter22", seen[0][1])
        self.assertIn("[typed text hidden, 8 characters]", seen[0][1])
        self.assertNotIn("hunter22", seen[0][2])
        self.assertNotIn("hunter22", audit)
        self.assertNotIn("hunter22", res.shown_args["text"])
        self.assertEqual(self.made[0][2].did, [("fill", "f2", "hunter22")], "the page still got the real text")

    @needs_pro
    def test_a_declined_card_hides_it_too(self):
        res, seen, audit = self.run_fill({"action": "fill", "field": 2, "text": "hunter22"}, yes=False)
        self.assertEqual(res.status, "declined")
        self.assertNotIn("hunter22", seen[0][1])
        self.assertNotIn("hunter22", audit)
        self.assertEqual(self.made[0][2].did if self.made else [], [])

    @needs_pro
    def test_the_gui_card_text_and_the_terminal_prompt_use_the_hidden_form(self):
        from trigami.cli import describe_call
        res, seen, _audit = self.run_fill({"action": "fill", "field": 2, "text": "s3cret-pw"})
        args = json.loads(seen[0][1])
        self.assertNotIn("s3cret-pw", describe_call("browse", args))
        self.assertEqual(args["action"], "fill")
        self.assertEqual(args["field"], 2)


if __name__ == "__main__":
    unittest.main()
