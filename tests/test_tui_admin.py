"""Build 38a: the terminal UI shows the Windows admin prompt alert as a card with its own buttons (keys 1 to 3)."""

from __future__ import annotations

import threading
import unittest
from unittest import mock

from trigami import adminalert

from .test_tui import HAVE_TEXTUAL, TuiCase

if HAVE_TEXTUAL:
    from trigami.tui.app import ConfirmScreen


@unittest.skipUnless(HAVE_TEXTUAL, "the optional tui extra is not installed")
class AdminCardTuiTests(TuiCase):
    def ask(self):
        out = {}
        broker = self.backend.app.broker
        t = threading.Thread(target=lambda: out.update(c=broker.ask_choice(
            "run1", adminalert.TOOL, adminalert.running_command_text(), adminalert.RULE, adminalert.CHOICES,
            args_text="winget install --id X")), daemon=True)
        t.start()
        self.addCleanup(t.join, 10)
        return t, out

    async def open_card(self, pilot, app):
        await self.until(pilot, lambda: isinstance(app.screen, ConfirmScreen) and bool(app.screen.query("#btn-c2"))
                         and bool(app.screen.query("#card-clock")))
        return app.screen

    async def test_three_buttons_no_allow_or_deny_and_keys_one_to_three(self):
        with mock.patch.object(ConfirmScreen, "ARM_DELAY", 0.01):
            app = self.make_app()
            async with app.run_test(size=(120, 40)) as pilot:
                t, out = self.ask()
                card = await self.open_card(pilot, app)
                await self.until(pilot, lambda: card.armed)
                labels = [card.query_one(f"#btn-c{i}").render().plain for i in range(3)]
                self.assertTrue("Approve at the PC" in labels[0] and "Install just for me instead" in labels[1] and "Skip" in labels[2])
                self.assertFalse(card.query("#btn-allow") or card.query("#btn-deny"))
                await pilot.press("y", "n", "escape")  # the plain keys answer nothing on this card
                await pilot.pause(0.3)
                self.assertIs(app.screen, card)
                await pilot.press("2")
                await self.until(pilot, lambda: not isinstance(app.screen, ConfirmScreen))
                t.join(5)
                self.assertEqual(out["c"], "user")

    async def test_clicking_a_button_answers_with_its_choice(self):
        with mock.patch.object(ConfirmScreen, "ARM_DELAY", 0.01):
            app = self.make_app()
            async with app.run_test(size=(120, 40)) as pilot:
                t, out = self.ask()
                card = await self.open_card(pilot, app)
                await self.until(pilot, lambda: card.armed)
                await pilot.click("#btn-c2")
                await self.until(pilot, lambda: not isinstance(app.screen, ConfirmScreen))
                t.join(5)
                self.assertEqual(out["c"], "skip")


if __name__ == "__main__":
    unittest.main()
