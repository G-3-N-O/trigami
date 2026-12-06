"""Network machines in the terminal view (/machines): the same handlers as the app window, driven with
Textual's headless pilot against a fake SSH server on 127.0.0.1. No real model, no real machine."""

import importlib.util
import unittest
from pathlib import Path

from .ssh_fixture import HAVE_ASYNCSSH, FakeMachine, make_client_key
from .test_tui import HAVE_TEXTUAL, TuiCase

if HAVE_TEXTUAL:
    from textual.widgets import Input, OptionList, Select, Static

    from trigami.tui.app import MachineFormScreen, MachinesScreen, PasswordScreen, YesNoScreen


class DictSecrets:
    """Stands in for the OS secret store, so the test never touches the real one."""

    def __init__(self):
        self.items = {}

    def get(self, account):
        return self.items.get(account)

    def set(self, account, value):
        self.items[account] = value

    def delete(self, account):
        self.items.pop(account, None)


def screen_text(app) -> str:
    """Every visible string on the top screen: static text, list rows and the contents of boxes."""
    parts = []
    for w in app.screen.query(Static):
        r = w.render()
        parts.append(getattr(r, "plain", str(r)))
    for ol in app.screen.query(OptionList):
        for i in range(ol.option_count):
            p = ol.get_option_at_index(i).prompt
            parts.append(getattr(p, "plain", str(p)))
    for inp in app.screen.query(Input):
        parts.append(inp.value)
    return "\n".join(parts)


@unittest.skipUnless(HAVE_TEXTUAL, "the optional tui extra is not installed")
@unittest.skipUnless(HAVE_ASYNCSSH, "asyncssh is not installed")
class MachinesTuiTests(TuiCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        from trigami.remote.manager import RemoteManager
        self.secrets = DictSecrets()
        self.backend.app._remote = RemoteManager(self.home, self.secrets)
        keys = self.dir / "keys"
        keys.mkdir()
        self.key = keys / "id_test"
        pub = make_client_key(self.key)
        self.machine = FakeMachine(authorized_key=pub).start()
        self.addCleanup(self.machine.stop)

    def hosts(self):
        return self.backend.api("GET", "/api/remote")["hosts"]

    async def open_machines(self, pilot, app):
        await self.send(pilot, "/machines")
        await self.until(pilot, lambda: isinstance(app.screen, MachinesScreen))
        screen = app.screen   # the screen is current before its buttons are mounted: wait for them (NoMatches '#mach-add' under load)
        await self.until(pilot, lambda: all(len(screen.query(sel)) > 0 for sel in ("#mach-add", "#mach-test", "#mach-remove")))
        return screen

    async def open_form(self, pilot, app, screen):
        """Press Add and wait until the form is fully built. The screen is current before its children are
        mounted, and a Select updates its label child when its value is set; setting it (or saving, which
        reads it) before that child exists raises NoMatches('#label') under load."""
        screen.query_one("#mach-add").press()
        await self.until(pilot, lambda: isinstance(app.screen, MachineFormScreen))
        form = app.screen
        await self.until(pilot, lambda: len(form.query(Select)) > 0 and all(
            s.is_mounted and len(s.query("#label")) > 0 for s in form.query(Select)))
        await pilot.pause()
        return form

    async def add_host(self, pilot, app, screen, name="lab"):
        form = await self.open_form(pilot, app, screen)
        form.query_one("#m-name", Input).value = name
        form.query_one("#m-address", Input).value = "127.0.0.1"
        form.query_one("#m-port", Input).value = str(self.machine.port)
        form.query_one("#m-account", Input).value = "tester"
        form.query_one("#m-key", Input).value = str(self.key)
        form.query_one("#m-save").press()
        await self.until(pilot, lambda: isinstance(app.screen, MachinesScreen))
        await self.until(pilot, lambda: name in screen.hosts)

    async def start_test(self, pilot, app, screen):
        screen.query_one("#mach-test").press()
        await self.until(pilot, lambda: isinstance(app.screen, YesNoScreen))
        card = app.screen
        await self.until(pilot, lambda: card.armed)
        return card

    async def test_empty_list_says_nothing_connects(self):
        app = self.make_app()
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await self.open_machines(pilot, app)
            # The screen is current before its first render finishes; wait for the text.
            await self.until(pilot, lambda: "Nothing connects until you add a machine and press Test."
                             in screen_text(app))
            self.assertEqual(self.hosts(), [])
            await pilot.press("escape")
            await self.until(pilot, lambda: not isinstance(app.screen, MachinesScreen))

    async def test_listed_in_help_and_palette(self):
        from trigami.tui.app import ShortcutsScreen, TrigamiCommands
        app = self.make_app()
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.press("f1")
            await self.until(pilot, lambda: isinstance(app.screen, ShortcutsScreen))
            self.assertIn("/machines", screen_text(app))
            provider = TrigamiCommands(app.screen)
            self.assertIn("/machines", [title for title, _h, _cb in provider._entries()])

    async def test_form_shows_the_servers_words_on_a_bad_save(self):
        app = self.make_app()
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await self.open_machines(pilot, app)
            form = await self.open_form(pilot, app, screen)
            form.query_one("#m-name", Input).value = "Bad Name"
            form.query_one("#m-save").press()
            await self.until(pilot, lambda: "lowercase" in screen_text(app))
            self.assertIsInstance(app.screen, MachineFormScreen)
            self.assertEqual(self.hosts(), [])

    async def test_test_shows_the_fingerprint_n_does_not_pin_y_signs_in_and_on_works(self):
        app = self.make_app()
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await self.open_machines(pilot, app)
            await self.add_host(pilot, app, screen)
            row = self.hosts()[0]
            self.assertEqual((row["port"], row["access"], row["confirm"], row["enabled"], row["pin"]),
                             (self.machine.port, "ro", "ask", False, None))
            self.assertIn("read only", screen_text(app))

            # N does not pin
            card = await self.start_test(pilot, app, screen)
            text = screen_text(app)
            self.assertIn(self.machine.fingerprint(), text)
            self.assertIn("Is this the fingerprint lab shows? Accept it?", text)
            await pilot.press("n")
            await self.until(pilot, lambda: isinstance(app.screen, MachinesScreen))
            self.assertIsNone(self.hosts()[0]["pin"])

            # Esc does not pin either
            card = await self.start_test(pilot, app, screen)
            await pilot.press("escape")
            await self.until(pilot, lambda: isinstance(app.screen, MachinesScreen))
            self.assertIsNone(self.hosts()[0]["pin"])

            # Y before the arming delay does nothing; after it, Y pins and signs in
            screen.query_one("#mach-test").press()
            await self.until(pilot, lambda: isinstance(app.screen, YesNoScreen))
            card = app.screen
            self.assertFalse(card.armed)
            await pilot.press("y")
            self.assertFalse(card.answered)
            await self.until(pilot, lambda: card.armed)
            await pilot.press("y")
            await self.until(pilot, lambda: isinstance(app.screen, MachinesScreen))
            await self.until(pilot, lambda: self.hosts()[0]["pin"] is not None)
            self.assertEqual(self.hosts()[0]["pin"]["fingerprint"], self.machine.fingerprint())
            await self.until(pilot, lambda: "Signed in to lab as tester." in screen_text(app))
            self.assertIn(self.machine.fingerprint()[:19], screen_text(app))
            self.assertTrue(self.machine.logins)

            # turn it on and off
            screen.query_one("#mach-toggle").press()
            await self.until(pilot, lambda: self.hosts()[0]["enabled"])
            await self.until(pilot, lambda: "lab is now on." in screen_text(app))
            screen.query_one("#mach-toggle").press()
            await self.until(pilot, lambda: not self.hosts()[0]["enabled"])

            # forget the fingerprint
            screen.query_one("#mach-forget").press()
            await self.until(pilot, lambda: self.hosts()[0]["pin"] is None)

    async def test_turning_on_without_a_pinned_fingerprint_shows_the_servers_refusal(self):
        app = self.make_app()
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await self.open_machines(pilot, app)
            await self.add_host(pilot, app, screen)
            screen.query_one("#mach-toggle").press()
            await self.until(pilot, lambda: "fingerprint" in screen.query_one("#mach-msg", Static).render().plain.lower())
            self.assertFalse(self.hosts()[0]["enabled"])

    async def test_password_is_never_shown_or_stored_in_the_file(self):
        secret = "hunter2-very-secret"
        app = self.make_app()
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await self.open_machines(pilot, app)
            form = await self.open_form(pilot, app, screen)
            form.query_one("#m-name", Input).value = "pw"
            form.query_one("#m-address", Input).value = "127.0.0.1"
            form.query_one("#m-account", Input).value = "tester"
            form.query_one("#m-auth").value = "password"
            form.query_one("#m-save").press()
            await self.until(pilot, lambda: "pw" in screen.hosts)
            self.assertIn("Password stored: no", screen_text(app))
            screen.query_one("#mach-password").press()
            await self.until(pilot, lambda: isinstance(app.screen, PasswordScreen) and bool(app.screen.query("#pw-value")))  # the screen and its widgets are mounted
            box = app.screen.query_one("#pw-value", Input)
            self.assertTrue(box.password)
            box.value = secret
            box.focus()
            await pilot.press("enter")
            await self.until(pilot, lambda: isinstance(app.screen, MachinesScreen))
            await self.until(pilot, lambda: "Password stored: yes" in screen_text(app))
            self.assertNotIn(secret, screen_text(app))
            self.assertEqual(self.secrets.items.get("remote:password:pw"), secret)
            self.assertNotIn(secret, str(self.hosts()))
            for path in Path(self.home).rglob("*"):
                if path.is_file():
                    self.assertNotIn(secret.encode(), path.read_bytes(), str(path))

    async def test_remove_asks_first(self):
        app = self.make_app()
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await self.open_machines(pilot, app)
            await self.add_host(pilot, app, screen)
            screen.query_one("#mach-remove").press()
            await self.until(pilot, lambda: isinstance(app.screen, YesNoScreen))
            await pilot.press("n")
            await self.until(pilot, lambda: isinstance(app.screen, MachinesScreen))
            self.assertEqual(len(self.hosts()), 1)
            screen.query_one("#mach-remove").press()
            await self.until(pilot, lambda: isinstance(app.screen, YesNoScreen))
            card = app.screen
            await self.until(pilot, lambda: card.armed)
            await pilot.press("y")
            await self.until(pilot, lambda: isinstance(app.screen, MachinesScreen))
            await self.until(pilot, lambda: self.hosts() == [])
            await self.until(pilot, lambda: "Nothing connects until you add a machine and press Test." in screen_text(app))


if __name__ == "__main__":
    unittest.main()
