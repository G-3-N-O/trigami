"""Build 69 F6 item 1: a held call's message (it can carry lesson text) never becomes the error line that goes to the fallback, the web query or the advisor."""

from __future__ import annotations

from types import SimpleNamespace

from trigami import advisor, wisdom
from trigami import agent as ag
from trigami.fallback import _scrub_wisdom_text
from trigami.helpsteps import HelpSteps
from trigami.ladder import EscalationRequest
from tests.test_build69_f4a import LESSON, LessonTextStaysHomeTests as _F4a

NOTE = wisdom.WisdomRun.render_moment([{"wrong": "zebrafoxtrot cache lock", "works": "run quuxplorp --all"}])


class HeldLessonTests(_F4a):
    # reuse the fallback helper; the inherited tests are switched off here (they run in their own file)
    test_a_failed_command_with_a_lesson_note_sends_no_lesson_text_to_the_fallback_or_the_search = None
    test_lesson_text_that_reached_the_error_hint_is_still_taken_out = None
    test_a_secret_is_removed_before_the_text_is_cut_to_length = None
    test_the_end_of_a_run_ends_parked_jobs = None

    def _held(self, a, with_fix):
        a._wisdom_before = lambda tool, args: wisdom.TAG + " Advice only, check it before using; it changes no rule.\n" + NOTE
        saved = ag.preflight.warnings
        self.addCleanup(setattr, ag.preflight, "warnings", saved)
        ag.preflight.warnings = lambda c: ["this waits forever"] if with_fix else []
        return a._hold_before("shell", {"command": "pip install x"})

    def _check(self, a):
        self.assertNotIn("zebrafoxtrot", a._err_text)
        self.assertNotIn("quuxplorp", a._err_text)
        esc, fb, asked = self.fallback(lambda: a._err_text)
        esc.escalate(EscalationRequest("make it work", "install x", "stuck", 12))
        sent = " ".join(str(m.get("content")) for m in fb.seen[0]) + " " + str(asked)
        self.assertNotIn("zebrafoxtrot", sent)
        a._tracker = None
        self.assertNotIn("quuxplorp", HelpSteps(a)._query())
        sit = str(advisor.situation(a))
        self.assertNotIn("zebrafoxtrot", sit)
        self.assertNotIn("quuxplorp", sit)

    def test_held_command_with_a_lesson_leaves_no_lesson_text_anywhere(self):
        for with_fix in (False, True):
            a = self.make_agent()
            res = self._held(a, with_fix)
            self.assertEqual(res.kind, "held")
            self.assertIn("\n\n" + wisdom.TAG, res.text)
            a._note_progress("shell", res.status, res.text, {"command": "pip install x"}, res.kind)
            self._check(a)

    def test_even_without_the_kind_the_tagged_block_is_cut_off(self):
        a = self.make_agent()
        res = self._held(a, True)
        a._note_progress("shell", res.status, res.text, {"command": "pip install x"})
        self._check(a)

    def test_wisdom_first_message_is_tagged(self):
        a = self.make_agent()
        a.wisdom_run = SimpleNamespace(active=True, last={"tool": "shell", "command": "x", "error": "e", "machine": ""}, _unresolved=True,
                                       lookup=lambda **k: [{"wrong": "w", "works": "x"}], render_moment=lambda rows: NOTE)
        a._emit_wisdom_uses = lambda: None
        a.helpsteps = SimpleNamespace(row=lambda *x, **k: None)
        res = a._wisdom_first("web_search", {"query": "q"})
        self.assertEqual(res.kind, "held")
        self.assertIn(wisdom.TAG, res.text)
        self.assertEqual(_scrub_wisdom_text(res.text), "[Wisdom text left out: it stays on this computer]")

    def test_untagged_lesson_lines_are_dropped(self):
        out = _scrub_wisdom_text("exit code 1\n- " + LESSON + "\n- What worked before: run quuxplorp.\nafter")
        self.assertNotIn("zebrafoxtrot", out)
        self.assertNotIn("quuxplorp", out)
        self.assertIn("exit code 1", out)
        self.assertIn("after", out)
