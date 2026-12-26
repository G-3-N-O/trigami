"""Build 38a: the terminal UI shows the Windows admin prompt alert as a card with its own buttons (keys 1 to 3)."""

from __future__ import annotations

import json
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

    async def edit_card(self, pilot, app, args):
        """The card of an edit on another machine (build 125), through the real broker: what each part of it says."""
        broker = self.backend.app.broker
        text = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
        t = threading.Thread(target=lambda: broker._ask_pending("run1", lambda: False, "remote_edit_file", text, "box as claude: change part of /work/a.txt", "remote.ask", False, None),
                             daemon=True)
        t.start()
        self.addCleanup(t.join, 10)
        await self.until(pilot, lambda: isinstance(app.screen, ConfirmScreen) and bool(app.screen.query("#card-clock")) and app.screen.armed)
        await pilot.pause()
        deny = app.screen.query_one("#btn-deny").region
        self.assertTrue(deny.height and deny.bottom <= app.size.height, deny)  # long text scrolls in its box; the buttons stay on the screen
        for box in app.screen.query(".card-text"):  # and all of it can be reached
            self.assertEqual(box.virtual_size.height - box.max_scroll_y, box.scrollable_content_region.height)
        said = [app.screen.query_one(i).render().plain if app.screen.query(i) else None for i in ("#card-args", "#card-old", "#card-new")]
        await pilot.press("n")
        await self.until(pilot, lambda: not isinstance(app.screen, ConfirmScreen))
        return said

    async def test_an_edit_on_another_machine_shows_the_old_and_the_new_text_whole(self):
        base = {"host": "box", "path": "/work/a.txt"}
        long = "\n".join(f"line {n} [b]x[/b]" for n in range(400))
        with mock.patch.object(ConfirmScreen, "ARM_DELAY", 0.01):
            app = self.make_app()
            async with app.run_test(size=(120, 40)) as pilot:
                head, old, new = await self.edit_card(pilot, app, {**base, "old_text": long, "new_text": long + "\nEND", "replace_all": True})
                self.assertEqual(head, "host: box; path: /work/a.txt; replace all: true")
                self.assertEqual((old, new), (long, long + "\nEND"))  # far over the 1,500 characters other cards show, and no markup in it works
                _, old, new = await self.edit_card(pilot, app, {**base, "old_text": "a\r\n\tb", "new_text": ""})
                self.assertEqual((old.expandtabs(), new), ("a\n\tb".expandtabs(), "(nothing: the old text is removed)"))
                _, _, new = await self.edit_card(pilot, app, {**base, "old_text": "a", "new_text": "b\u202ec\u200b\ud800\x1b[2J"})
                self.assertEqual(new, "b[U+202E]c[U+200B][U+D800][U+001B][2J")
                for odd in ('{"cut', {**base, "old_text": 1, "new_text": "x"}, "[]"):  # not an edit as it should be: the plain text, as before
                    head, old, new = await self.edit_card(pilot, app, odd)
                    self.assertEqual((head, old, new), (odd if isinstance(odd, str) else json.dumps(odd), None, None))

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
