"""Team jobs on the page (build 127), in a real headless browser: the "Build with a team" dialog and the turn lines of the Job
block. Local only: the app's own page, no model is called. Skipped where no Chromium-based browser is installed."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami.job import gitops
from trigami.job import packet as pk

from ._rmtree_wait import cleanup_wait, wait_exit
from .test_build54 import _browser_or_skip
from .ui_harness import GuiCase, wait_for

needs_git = unittest.skipUnless(gitops.find_git(), "git is not installed on this computer")

ITEM = "[...document.querySelectorAll('#composer-extra button')].find(b => b.textContent === 'Build with a team')"
PICKS = "['plan','build','check','extra'].map(k => document.getElementById('team-' + k).value).join(',')"
BUTTON = "[...document.querySelectorAll('.dialog-foot button')].find(b => b.textContent === {!r})"


class TeamPageTests(GuiCase):
    def setUp(self):
        browser, exe = _browser_or_skip()
        super().setUp()
        with self.models.open("a", encoding="utf-8") as f:
            f.write('[models.far]\nbase_url = "https://api.example.com/v1"\n')
        self.c.put("/api/ui", {"tour_done": True})
        profile = tempfile.TemporaryDirectory(prefix="trigami-test-prof-")  # the browser's children can hold it a moment longer
        self.addCleanup(cleanup_wait, profile)
        self.b = browser.Browser(exe, Path(profile.name), "local", root=self.ws)
        self.addCleanup(self.stop_browser)
        self.b.start()

    def stop_browser(self):
        proc = getattr(self.b, "proc", None)
        self.b.close()
        wait_exit(proc)  # let the browser process end before the temp folder is removed

    def open(self, width=1280, height=844):
        self.b._viewport(width, height, width < 768)
        self.b.goto(self.inst.url.replace("127.0.0.1", "localhost"))
        self.until("!!document.querySelector('#model-select').options.length && !!(" + ITEM + ")")

    def js(self, code):
        return self.b.evaluate(code)

    def until(self, code):
        wait_for(lambda: self.js(code))

    def dialog(self):
        self.js(ITEM + ".click()")
        self.until("!!document.getElementById('team-check')")

    def closed(self):
        self.until("!document.getElementById('team-goal')")

    @needs_git
    def test_pick_start_remember_and_stop_using_a_team(self):
        started: list = []
        runner = self.inst.app.runner
        patcher = mock.patch.object(runner, "_job_main", lambda *a: started.append(a))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.open()
        self.js("document.getElementById('task-input').value = '/job make a small tool'")
        self.dialog()
        self.assertEqual(self.js("document.getElementById('team-goal').value"), "make a small tool")
        self.assertEqual(self.js("document.activeElement.id"), "team-goal")
        self.assertEqual(self.js("[...document.querySelectorAll('.dialog label')].map(l => l.textContent).join('|')"),
                         "What to build|Plan with|Build with|Check with|Extra model (optional)")
        self.assertEqual(self.js("[...document.getElementById('team-plan').options].map(o => o.value).join(',')"), "stub,other")
        self.assertEqual(self.js(PICKS), "stub,stub,stub,")
        self.assertIn("Models take turns", self.js("document.querySelector('.dialog').textContent"))
        self.assertEqual(self.js("document.getElementById('team-when-hint').textContent"),
                         "For long or hard projects that one model struggles with. Takes longer than one model.")
        self.assertFalse(self.js("!!(" + BUTTON.format("Stop using a team here") + ")"))
        self.js("document.getElementById('team-check').value = 'other'; " + BUTTON.format("Start") + ".click()")
        self.closed()
        self.until("document.getElementById('task-input').value === ''")
        wait_for(lambda: started)
        self.assertEqual(started[0][4], {"plan": "stub", "check": "other"})
        runner._job_thread.join(5)
        self.dialog()
        self.assertEqual(self.js(PICKS), "stub,stub,other,")
        self.js(BUTTON.format("Stop using a team here") + ".click()")
        self.closed()
        wait_for(lambda: not (self.inst.app.projects.active() or {}).get("team"))

    def test_the_extra_row_on_a_phone(self):
        with self.models.open("a", encoding="utf-8") as f:
            f.write('[models.third]\nbase_url = "' + self.stub.url + '/v1"\n')
        self.open(390, 780)
        self.dialog()
        options = "[...document.getElementById('team-extra').options].map(o => o.textContent + (o.disabled ? ' (off)' : '')).join(',')"
        self.assertEqual(self.js(options), "None,stub (off),other,third")
        self.assertIn("Gives a third opinion on the plan and checks the finished project a second time.",
                      self.js("document.getElementById('team-extra-hint').textContent"))
        self.js("document.getElementById('team-extra').value = 'other'")
        self.js("var s = document.getElementById('team-plan'); s.value = 'other'; s.dispatchEvent(new Event('change'))")
        self.assertEqual(self.js("document.getElementById('team-extra').value"), "", "the planner is no extra pair of eyes")
        self.assertEqual(self.js(options), "None,stub (off),other (off),third")
        self.assertTrue(self.js("var d = document.querySelector('.dialog'), r = d.getBoundingClientRect(); "
                                "r.left >= 0 && r.right <= innerWidth && d.scrollWidth <= d.clientWidth + 1"), "no sideways scrolling")
        start = BUTTON.format("Start")
        self.assertTrue(self.js(f"var b = {start}; b.scrollIntoView(); var r = b.getBoundingClientRect(); "
                                "r.bottom <= innerHeight && r.top >= 0"), "Start can be reached")

    def test_an_empty_goal_and_escape(self):
        self.open(390, 780)
        self.dialog()
        self.js(BUTTON.format("Start") + ".click()")
        self.until("document.querySelector('.dialog [role=alert]').textContent === 'Say what to build first.'")
        self.assertFalse(self.inst.app.runner.job_active)
        self.js("document.getElementById('team-goal').dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))")
        self.closed()

    def test_the_job_block_shows_a_line_per_turn(self):
        p = pk.Packet(goal="make a tool", model="stub", team={"plan": "other", "check": "stub", "extra": "extra"}, state="stopped",
                      phase="check",
                      turns=[pk.clean_turn({"turn": "ideas", "model": "other", "state": "done"}),
                             pk.clean_turn({"turn": "opinion", "model": "stub", "state": "skipped", "why": "it ran out of steps"})])
        fix = pk.new_milestone("Fix: it counts", "x")
        fix.update(state="not_fixed", kind="fix", requirement="it counts", check_language="python", check_test="assert 0")
        done = pk.new_milestone("One", "x")
        done["state"] = "passed"
        p.milestones = [done, fix]
        pk.save(self.ws, p)
        self.open()
        self.until("!!document.querySelector('#plan-simple .job-turn')")
        lines = self.js("[...document.querySelectorAll('#plan-simple .job-turn')].map(row => [...row.children]"
                        ".map(c => c.textContent).join(' = ')).join('|')")
        self.assertEqual(lines, "Ideas: other = done|Second opinion: stub = skipped|Third opinion: extra = skipped|"
                                "Build: stub = done|Check: stub = waiting|Second check: extra = waiting")
        self.assertIn("not fixed", self.js("document.querySelector('#plan-simple .job-ms').textContent"))


if __name__ == "__main__":
    unittest.main()
