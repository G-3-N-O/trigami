"""Build 36 live work: tool envelopes never print as prose, the inline search in the header, the Advanced panel split
(fixed top, own scroll area, own settings section), and the Simple and Detailed views.

The logic lives in two small browser modules (`activity.js`, `topsearch.js`) with node tests under tests/js. The
Python side runs them and checks that the page wires them in."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "trigami" / "ui" / "static"
APP = (STATIC / "app.js").read_text(encoding="utf-8")
CSS = (STATIC / "app.css").read_text(encoding="utf-8")


class NodeSuites(unittest.TestCase):
    def _run(self, name: str) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not on PATH")
        r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / name)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-1500:])

    def test_activity_suite_passes(self):
        self._run("activity.test.js")

    def test_topsearch_suite_passes(self):
        self._run("topsearch.test.js")


class WiringTests(unittest.TestCase):
    def test_envelope_is_hidden_in_every_place_the_reply_text_is_painted(self):
        self.assertIn("hideEnvelopes", APP)
        paint = APP[APP.index("function paintStream()"):APP.index("function scheduleStream")]
        self.assertIn("visibleText(S.streamText, S.streamEnv", paint)
        model = APP[APP.index('case "model": {'):APP.index('case "warning"')]
        self.assertIn("visibleText(", model)
        end = APP[APP.index('case "run_end": {'):APP.index('case "banner"')]
        self.assertIn("visibleText(", end)
        delta = APP[APP.index('case "delta": {'):APP.index('case "confirm":')]
        self.assertIn("visibleText(S.streamText, S.streamEnv || undefined).text) break", delta)   # no empty chat bubble for an envelope

    def test_constrain_and_gate_fold_into_the_step_card(self):
        agent = APP[APP.index("function agentEvent"):APP.index("/* ================= confirm")]
        self.assertRegex(agent, r'case "constrain": case "gate": \{')
        self.assertIn("S.pendingDetails.push", agent)
        self.assertIn("rec.details = S.pendingDetails.splice(0)", APP)
        self.assertIn('"detail-line"', APP)

    def test_the_budget_warning_is_filtered_and_compaction_is_one_line(self):
        self.assertIn("isBudgetWarning(m)", APP)
        comp = APP[APP.index('if (kind === "compaction"'):]
        comp = comp[:comp.index("break;")]
        self.assertIn("COMPACT_NOTE", comp)
        self.assertEqual(comp.count("COMPACT_NOTE"), 2)   # the chat line and the one activity line, never the raw event

    def test_ctrl_k_focuses_the_inline_search(self):
        self.assertIn("focusSearch(); return;", APP)
        self.assertNotIn("openPalette", APP)
        self.assertIn("TrigamiTopSearch.create", APP)
        self.assertIn("initSearch();", APP)

    def test_live_prefs_are_remembered_through_the_wrapped_store(self):
        self.assertIn("createPrefs(", APP)
        self.assertIn("LUI.prefs.setMode(LUI.mode)", APP)
        self.assertIn("LUI.prefs.setFollow(LUI.follow)", APP)
        self.assertIn('"data-live"', APP)
        self.assertIn("if (!LUI.follow) return;", APP)
        self.assertNotRegex(APP, r"localStorage\.(get|set)Item\(\s*[\"']trigami\.live")

    def test_simple_and_detailed_are_two_containers_toggled_by_css(self):
        self.assertRegex(CSS, r'body\[data-live="simple"\] \.activity-detailed')
        self.assertRegex(CSS, r'body\[data-live="detailed"\] \.activity-simple')
        self.assertIn("SLOG.addLine(grp.key, grp.title", APP)
        self.assertIn("SLOG.update(rec.sline, rec)", APP)

    def test_the_panel_has_a_fixed_top_and_its_own_scroll_area(self):
        self.assertRegex(CSS, r"\.live-top \{ flex: none;")
        self.assertRegex(CSS, r"\.live-scroll \{ flex: 1 1 auto;[^}]*overflow-y: auto")
        self.assertRegex(CSS, r'body\[data-view="advanced"\] aside.live \{ display: flex; flex-direction: column; \}')
        self.assertRegex(CSS, r'body\[data-view="advanced"\] #chat-meters \{ display: none; \}')

    def test_thumbnails_only_take_project_relative_paths(self):
        self.assertIn("function safeImagePath", APP)
        self.assertIn("rec.image && safeImagePath(rec.image)", APP)

    def test_no_html_sinks_in_the_new_page_code(self):
        for name in ("activity.js", "topsearch.js"):
            body = (STATIC / name).read_text(encoding="utf-8")
            self.assertNotIn("innerHTML", body)
            self.assertNotIn("insertAdjacentHTML", body)


if __name__ == "__main__":
    unittest.main()
