"""/rig and /setup in the terminal view, headless, with recorded hardware and a temp profile folder."""

import unittest

from .test_setup import FakeProbes, fixture
from .test_tui import HAVE_TEXTUAL, TuiCase


@unittest.skipUnless(HAVE_TEXTUAL, "textual is not installed")
class RigAndSetupCommands(TuiCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        app = self.backend.app
        app.setup_probes = FakeProbes(nvidia=fixture("nvidia_smi_devbox.csv"), win_json=fixture("windows_devbox.json"),
                                      wslconfig=fixture("wslconfig_devbox.txt"))
        app.setup_detect_home = self.dir / "nohome"
        app.setup_env, app.setup_which = {}, (lambda name: None)

    def joined(self, app):
        return "\n".join(app.chat_texts())

    async def test_rig_card_names_the_three_parts(self):
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await self.send(pilot, "/rig")
            await self.until(pilot, lambda: "Heart (engine)" in self.joined(app))
            text = self.joined(app)
            self.assertIn("Head (model):", text)
            self.assertIn("stub-model", text)
            self.assertIn("Body (harness):  Trigami 2.0.1, safe profile", text)
            self.assertIn("not scanned yet", text)
            await self.send(pilot, "/setup")
            await self.until(pilot, lambda: "Starter picks" in self.joined(app))
            await self.send(pilot, "/rig")
            await self.until(pilot, lambda: "RTX 5060 Ti" in self.joined(app).split("Heart (engine)")[-1])
        self.assertEqual(self.chat_requests(), [])  # nothing woke the model

    async def test_rig_score_shows_the_plan_and_needs_the_second_step(self):
        from unittest import mock
        from trigami.rigscore import live
        app = self.make_app()
        with mock.patch.object(live.ScoreJob, "start") as start:
            async with app.run_test(size=(120, 50)) as pilot:
                await self.send(pilot, "/rig score")
                await self.until(pilot, lambda: "Nothing has started" in self.joined(app))
                text = self.joined(app)
                self.assertIn("Score v2 (public suite)", text)
                self.assertIn("provisional reference, estimated", text)
                self.assertIn("Rig Score:", text)
                self.assertIn("Brain:", text)
                self.assertIn("Speed:", text)
                self.assertIn("Quick run (1 run)", text)
                start.assert_not_called()
                await self.send(pilot, "/rig score start quick")        # the preview was for the full score: show it again, start nothing
                await self.until(pilot, lambda: self.joined(app).count("Nothing has started") >= 2)
                start.assert_not_called()
                await self.send(pilot, "/rig score start quick")
                await self.until(pilot, lambda: "Started (1 run" in self.joined(app))
                start.assert_called_once()
                await self.send(pilot, "/rig score status")
                await self.until(pilot, lambda: "No score run is going" in self.joined(app) or "Scoring" in self.joined(app))
                await self.send(pilot, "/rig score last")
                await self.until(pilot, lambda: "No v2 scores yet" in self.joined(app))
        self.assertEqual(self.chat_requests(), [])

    async def test_setup_overview_plan_and_register_with_confirm(self):
        app = self.make_app()
        before = self.models.read_text(encoding="utf-8")
        async with app.run_test(size=(120, 50)) as pilot:
            await self.send(pilot, "/setup")
            await self.until(pilot, lambda: "Starter picks" in self.joined(app))
            text = self.joined(app)
            self.assertIn("Best engine for this PC: Basalt", text)
            self.assertIn("nothing is downloaded or started", text)
            self.assertIn("IQ3_S", text)
            await self.send(pilot, "/setup 3")
            await self.until(pilot, lambda: "What you would download" in self.joined(app))
            self.assertIn("jesdga/Qwen3.8-Flash-Next-Basalt", self.joined(app))
            await self.send(pilot, "/setup register 2")
            await self.until(pilot, lambda: "Type /setup confirm" in self.joined(app))
            self.assertEqual(self.models.read_text(encoding="utf-8"), before)  # the preview wrote nothing
            await self.send(pilot, "/setup confirm")
            await self.until(pilot, lambda: "Added the model" in self.joined(app))
            self.assertNotEqual(self.models.read_text(encoding="utf-8"), before)
            await self.send(pilot, "/setup confirm")
            await self.until(pilot, lambda: "Nothing is waiting" in self.joined(app))
            await self.send(pilot, "/setup register 9")
            await self.until(pilot, lambda: "Give the number of a pick" in self.joined(app))
        self.assertEqual(self.chat_requests(), [])

    async def test_cancel_writes_nothing(self):
        app = self.make_app()
        before = self.models.read_text(encoding="utf-8")
        async with app.run_test(size=(120, 50)) as pilot:
            await self.send(pilot, "/setup")
            await self.until(pilot, lambda: "Starter picks" in self.joined(app))
            await self.send(pilot, "/setup register 1")
            await self.until(pilot, lambda: "Type /setup confirm" in self.joined(app))
            await self.send(pilot, "/setup cancel")
            await self.until(pilot, lambda: "Canceled" in self.joined(app))
            await self.send(pilot, "/setup confirm")
            await self.until(pilot, lambda: "Nothing is waiting" in self.joined(app))
        self.assertEqual(self.models.read_text(encoding="utf-8"), before)


if __name__ == "__main__":
    unittest.main()
