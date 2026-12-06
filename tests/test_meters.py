"""The speed gauge, the context meter and the Braveheart pause (build 36).

The logic lives in two small browser modules (`meters.js`, `pause.js`) with node tests under tests/js. The Python
side checks that those tests run green, that the agent sends what the meter needs (`compact_at` in `context_pct`),
and that the page wires everything in: scripts loaded before app.js, Braveheart first on the Safety tab, the
compaction marker, no HTML sinks."""

from __future__ import annotations

import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "trigami" / "ui" / "static"
APP = (STATIC / "app.js").read_text(encoding="utf-8")


class NodeSuites(unittest.TestCase):
    def _run(self, name: str) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not on PATH")
        r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / name)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-1500:])

    def test_meters_suite_passes(self):
        self._run("meters.test.js")

    def test_pause_suite_passes(self):
        self._run("pause.test.js")


class WiringTests(unittest.TestCase):
    def test_scripts_load_before_app(self):
        index = (STATIC / "index.html").read_text(encoding="utf-8")
        for name in ("meters.js", "pause.js"):
            self.assertIn(f'<script src="/{name}" defer></script>', index)
            self.assertLess(index.index(f"/{name}"), index.index("/app.js"))
        self.assertIn('id="chat-meters"', index)

    def test_modules_have_no_html_sinks(self):
        for name in ("meters.js", "pause.js"):
            body = (STATIC / name).read_text(encoding="utf-8")
            self.assertNotIn("innerHTML", body)
            self.assertNotIn("insertAdjacentHTML", body)

    def test_braveheart_section_comes_first_on_the_safety_tab(self):
        i = APP.index("function secSafety")
        body = APP[i:APP.index("/* ---- advanced ---- */", i)]
        self.assertLess(body.index('"safety.braveheart"'), body.index('selectField("How careful should it be?"'))
        self.assertIn("TrigamiPause.pause(pausable)", body)
        # the rows, in order (build 67, U2): what it can do without asking, other devices, Web, Sandbox and folders, Braveheart last, then More and Save
        order = ['safetyRow("ask"', 'safetyRow("other"', 'safetyRow("web"', 'safetyRow("sandbox"', 'safetyRow("braveheart"',
                 "box.appendChild(more);", "box.appendChild(saveRow())"]
        at = [body.index(x) for x in order]
        self.assertEqual(at, sorted(at), order)
        self.assertNotIn("Risky settings", body)
        self.assertNotIn('"Everyday safety"', body)
        # every control Braveheart overlays is in the paused list
        for needle in ("prof.node", "shell.node", "web.node", "wm.node", "browseLevel.node", "sandbox.node", "netBlock.node",
                       "autoPanel", "pausable.push(toolFoldersPanel(sbx))", "pausable.push(ln.node)"):
            self.assertIn(needle, body)
        # the page cap and the search engine are not overlaid by Braveheart, so they stay usable
        self.assertNotIn("browseCap.node", body)
        self.assertNotIn("pausable.push(browseEng", body)

    def test_the_web_browsing_card_has_its_controls_and_search_entries(self):
        i = APP.index("function secSafety")
        body = APP[i:APP.index("/* ---- advanced ---- */", i)]
        for needle in ('"Web browsing "', "sf-browse-level", "Off: ask me once per session, then look only",
                       "Look only:", "Full: also click buttons", "sf-browse-cap", "next.browse_level", "next.browse_page_cap"):
            self.assertIn(needle, body)
        for key in ("safety.browse_level", "safety.browse_page_cap", "safety.browse_engine", "projects.browser", "safety.risky"):
            self.assertIn(f'"{key}"', APP, key)
        # every setting that used to be on the tab is still on it
        for key in ("safety.profile", "safety.shell", "safety.web", "safety.web_methods", "safety.local_network", "safety.sandbox",
                    "safety.sandbox_network", "safety.auto_allow", "safety.private_mode", "safety.job_checkins",
                    "safety.job_checkin_minutes", "safety.ask_on_folder_change", "safety.remote_allow_auto"):
            self.assertIn(key, body, key)
        self.assertIn("safety.tool_folders", APP)

    def test_compaction_marker_and_gauge_events_are_wired(self):
        self.assertIn("TrigamiMeters.COMPACT_NOTE", APP)
        self.assertIn("Summarized older steps to make room", (STATIC / "meters.js").read_text(encoding="utf-8"))
        self.assertRegex(APP, r'case "timing":[^\n]*decode_tok_s')
        self.assertIn("METER.gauge.delta(p.text.length", APP)
        self.assertIn("job-meters", APP)


class AgentSendsWhatTheMeterNeeds(unittest.TestCase):
    def test_context_pct_carries_the_compaction_threshold(self):
        from trigami.track import ModelCallCtx, TrackConfig, Tracker
        events = []
        tr = Tracker("goal", 10, TrackConfig(context_window=1000, compact_at=70), lambda k, d: events.append((k, d)))
        tr.before_model_call(ModelCallCtx(1, 10, [{"role": "user", "content": "x" * 400}], None))
        pct = [d for k, d in events if k == "context_pct"]
        self.assertEqual(len(pct), 1)
        self.assertEqual(pct[0]["window"], 1000)
        self.assertEqual(pct[0]["compact_at"], 70)

    def test_no_context_window_sends_no_context_event(self):
        from trigami.track import ModelCallCtx, TrackConfig, Tracker
        events = []
        tr = Tracker("goal", 10, TrackConfig(context_window=None), lambda k, d: events.append((k, d)))
        tr.before_model_call(ModelCallCtx(1, 10, [{"role": "user", "content": "hi"}], None))
        self.assertFalse([1 for k, _ in events if k == "context_pct"])


if __name__ == "__main__":
    unittest.main()
