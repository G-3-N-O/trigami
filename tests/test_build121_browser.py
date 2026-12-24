"""Build 121 (2.2.0): the new parts of the screens in a real headless browser, with the models of a pretend shared computer. Local
only: a stub engine, a listener on 127.0.0.1 and the app's own page. Skipped where no Chromium-based browser is installed."""

from __future__ import annotations

import json
import os
import unittest
from unittest import mock

from trigami.share import client
from trigami.ui.store import GuiConfig

from ._rmtree_wait import wait_exit
from .share_harness import CHAT, FakeSecrets, Rig
from .test_build121_switch import BUSY, BusyWake, engine_wake
from .test_build54 import _browser_or_skip
from .ui_harness import GuiCase, wait_for

GLIM_U, GLIM = "TESTBOX-glimmer-uncensored-q8", "TESTBOX-glimmer-q8"
TIP = "Which model answers your next messages"


class ScreenTests(GuiCase):
    def setUp(self):
        browser, exe = _browser_or_skip()
        super().setUp()
        env = mock.patch.dict(os.environ, {"TRIGAMI_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        client.use_secret_store(FakeSecrets())
        self.addCleanup(client.use_secret_store, None)
        self.wake = engine_wake(BusyWake)
        self.rig = Rig(self, wake=self.wake, models=["glimmer-uncensored-q8", "glimmer-q8"], reasoning="both",
                       model_labels={"glimmer-uncensored-q8": "Glimmer Uncensored", "glimmer-q8": "Glimmer"})
        client.register_pairing(self.rig.pair(), host="127.0.0.1", port=self.rig.port, models_path=self.models)
        self.c.put("/api/ui", {"tour_done": True})
        self.b = browser.Browser(exe, self.dir / "prof", "local", root=self.ws)
        self.addCleanup(self.stop_browser)
        self.b.start()

    def stop_browser(self):
        proc = getattr(self.b, "proc", None)
        self.b.close()
        wait_exit(proc)  # let the browser process end before the temp folder is removed

    def open(self, width=1280, height=844):
        self.b._viewport(width, height, width < 768)
        self.b.goto(self.inst.url.replace("127.0.0.1", "localhost"))  # the test browser knows no other name for this computer
        self.until("document.querySelector('#model-select').options.length === 4")

    def js(self, code):
        return self.b.evaluate(code)

    def until(self, code):
        wait_for(lambda: self.js(code))

    def saved(self, cond):
        """Wait until the server has it. The test browser holds back each request of the page until this side reads from the browser, so
        ask it something each time: waiting on the server alone would wait for a request that never leaves."""
        wait_for(lambda: self.js("true") and cond())

    def choose(self, selector, value):
        self.js(f"(() => {{ const s = document.querySelector({json.dumps(selector)}); s.value = {json.dumps(value)};"
                " s.dispatchEvent(new Event('change', {bubbles: true})); })()")

    def no_overflow(self):
        self.assertLessEqual(self.js("document.documentElement.scrollWidth - innerWidth"), 0)

    def test_the_picker_shows_the_display_names_and_the_tooltip_the_computer(self):
        self.open()
        got = self.js("[...document.querySelector('#model-select').options].map(o => [o.value, o.textContent, o.title])")
        self.assertEqual([g[0] for g in got], ["stub", "other", GLIM_U, GLIM])
        self.assertTrue(got[2][1].startswith("Glimmer Uncensored") and got[3][1].startswith("Glimmer"), got)
        self.assertNotIn("TESTBOX", "".join(g[1] for g in got))  # the text stays short
        self.assertEqual([g[2] for g in got], ["", "", "Runs on TESTBOX", "Runs on TESTBOX"])
        self.assertEqual(self.js("document.querySelector('#model-select').title"), TIP)
        self.choose("#model-select", GLIM)
        self.assertEqual(self.js("document.querySelector('#model-select').title"), f"{TIP}. Runs on TESTBOX.")

    def test_on_a_phone_the_closed_box_shows_only_the_name_and_nothing_overflows(self):
        self.open(390)
        self.choose("#model-select", GLIM_U)
        self.assertEqual(self.js("document.querySelector('#model-select').selectedOptions[0].textContent"), "Glimmer Uncensored")
        self.no_overflow()
        self.js("document.querySelector('#btn-more').click()")
        self.until("document.querySelector('#composer-opts').getAttribute('data-open') === '1'")
        left, right = self.js("(() => { const r = document.querySelector('#composer-opts').getBoundingClientRect(); return [r.left, r.right]; })()")
        self.assertTrue(0 <= left < right <= 390, (left, right))
        self.no_overflow()

    def test_a_pick_loads_the_model_or_says_who_keeps_it_out(self):
        self.wake.other = "Nano"
        self.open()
        self.choose("#model-select", GLIM)
        self.until(f"document.querySelector('#wake-state').textContent === {json.dumps(BUSY)}")
        self.assertEqual(self.wake.eng.starts, 0)
        self.wake.other = ""
        self.choose("#model-select", "stub")
        self.choose("#model-select", GLIM)
        self.until("document.querySelector('#wake-state').textContent.startsWith('Waking the model')")
        wait_for(lambda: self.wake.eng.up)  # the engine answers, and it is not ready: it has completed nothing yet
        self.rig.stub.queue("/v1/chat/completions", CHAT)
        self.until("document.querySelector('#wake-state').textContent === 'Ready'")
        self.assertEqual(self.wake.eng.starts, 1)

    def test_the_reasoning_level_belongs_to_the_picked_model(self):
        self.open()
        hidden = "document.querySelector('#reasoning-pick').hidden"
        self.assertTrue(self.js(hidden))  # the stub has no such option
        self.choose("#model-select", GLIM)
        self.until(f"!{hidden}")
        self.choose("#reasoning-select", "high")
        self.saved(lambda: self.state()["model_reasoning"][GLIM]["level"] == "high")
        self.assertFalse(self.state()["model_reasoning"][GLIM_U]["own"])
        self.choose("#model-select", GLIM_U)
        self.until("document.querySelector('#reasoning-select').value === 'medium'")
        self.choose("#model-select", GLIM)
        self.until("document.querySelector('#reasoning-select').value === 'high'")

    def test_a_search_for_thinking_leads_to_the_reasoning_level(self):
        for width in (1280, 390):
            with self.subTest(width=width):
                self.open(width)
                self.choose("#model-select", GLIM)
                self.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'k', ctrlKey: true, bubbles: true}))")
                self.js("(() => { const i = document.querySelector('#top-search'); i.focus(); i.value = 'thinking';"
                        " i.dispatchEvent(new Event('input', {bubbles: true})); })()")
                hit = "[...document.querySelectorAll('#top-search-list li')].find(x => x.textContent.includes('Reasoning level'))"
                self.until(f"!!{hit}")
                self.js(f"(() => {{ const x = {hit}; for (const t of ['mousedown', 'mouseup', 'click'])"
                        " x.dispatchEvent(new MouseEvent(t, {bubbles: true, cancelable: true})); })()")
                self.until("document.activeElement === document.querySelector('#reasoning-select')")
                self.assertTrue(self.js("document.querySelector('#reasoning-select').getClientRects().length > 0"))  # it is on the screen

    def test_checking_finished_work_is_one_choice(self):
        for width in (1280, 390):
            with self.subTest(width=width):
                self.open(width)
                self.js("document.querySelector('#nav [data-screen=\"models\"]').click()")
                self.until("!!document.querySelector('#help-end-check')")
                self.no_overflow()
                if "fresh_eyes" not in GuiConfig(self.home).load():  # nobody chose yet
                    self.assertEqual(self.js("document.querySelector('#help-end-check').value"), "fresh")
                for choice, saved in (("fresh", (True, True)), ("off", (False, False)), ("standard", (True, False))):
                    self.choose("#help-end-check", choice)
                    self.saved(lambda: (self.c.get("/api/help/settings")[2]["settings"]["finish_check"],
                                        self.c.get("/api/advanced")[2]["fresh_eyes"]) == saved)


if __name__ == "__main__":
    unittest.main()
