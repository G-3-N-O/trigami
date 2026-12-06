"""Build 66, item 27: /skill in the terminal app reads a skill on a scrollable page, and a skill can be written with real line breaks."""
import unittest

from trigami.skills import SkillStore

from .test_tui import HAVE_TEXTUAL, TuiCase

if HAVE_TEXTUAL:
    from textual import events
    from trigami.tui.app import PromptInput, SkillEditScreen, SkillScreen
    from trigami.tui.core import skill_page, skill_paste_line

BODY = "When to use: the log folder grows large.\n\nSteps\n1. Open the log folder.\n2. Move the old files into an archive folder.\n\nHow to check: the folder is smaller.\n"


@unittest.skipUnless(HAVE_TEXTUAL, "the optional tui extra is not installed")
class SkillViewTests(TuiCase):
    def add_skill(self, name="rotate-logs", files=None):
        ok, why = SkillStore(self.home).add_user(name, "Rotate the log folder", BODY, "logs", files=files, local=True)
        self.assertTrue(ok, why)

    def test_page_text_has_every_part(self):
        page = skill_page({"name": "rotate-logs", "status": "verified", "source": "user", "description": "Rotate the log folder", "has_code": True,
                           "files": [{"path": "SKILL.md", "size": 120}, {"path": "scripts/run.py", "size": 12, "is_code": True}]}, BODY)
        for want in ("rotate-logs", "Status: verified", "Source: user", "Rotate the log folder", "Files (2)", "scripts/run.py", "[script]",
                     "never runs them", "Move the old files into an archive folder."):
            self.assertIn(want, page)

    def test_paste_line_keeps_line_breaks_as_the_skill_form(self):
        self.assertEqual(skill_paste_line("rotate-logs: Rotate\r\n1. one\n2. two\n\n"), "rotate-logs: Rotate\\n1. one\\n2. two")
        self.assertEqual(skill_paste_line("\n\nname: d\nstep n"), "name: d\\nstep n")

    async def test_skill_name_opens_a_scrollable_readable_page(self):
        self.add_skill(files={"scripts/run.py": "print('hi')\n"})
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await self.send(pilot, "/skill rotate-logs")
            await self.until(pilot, lambda: isinstance(app.screen, SkillScreen) and bool(app.screen.query("#skill-text")))  # the screen and its widgets are mounted
            text = app.screen.query_one("#skill-text").render().plain
            for want in ("rotate-logs", "Status:", "Source:", "Rotate the log folder", "Files (", "scripts/run.py", "Move the old files into an archive folder."):
                self.assertIn(want, text)
            self.assertTrue(app.screen.query_one("#skill-scroll").has_focus)  # focused, so the arrow keys scroll it
            await pilot.press("escape")
            await self.until(pilot, lambda: not isinstance(app.screen, SkillScreen))

    async def test_an_unknown_skill_says_so_in_the_chat(self):
        app = self.make_app()
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            await self.send(pilot, "/skill nothing-here")
            await self.until(pilot, lambda: any("no such skill" in t.lower() for t in app.chat_texts()))
            self.assertNotIsInstance(app.screen, SkillScreen)

    async def test_no_name_opens_the_editor_and_saves_with_real_line_breaks(self):
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await self.send(pilot, "/skill")
            await self.until(pilot, lambda: isinstance(app.screen, SkillEditScreen) and bool(app.screen.query("#skill-edit-text")))  # the screen and its widgets are mounted
            ta = app.screen.query_one("#skill-edit-text")
            ta.text = "tidy-desk: Clear the desk each evening\n1. Put the papers in the tray.\n2. Wipe the surface."
            await pilot.press("ctrl+s")
            await self.until(pilot, lambda: not isinstance(app.screen, SkillEditScreen))
            await self.until(pilot, lambda: bool(SkillStore(self.home).get("tidy-desk")))
            md = SkillStore(self.home).read_file("tidy-desk", "SKILL.md", 4000)
            self.assertIn("2. Wipe the surface.", md)

    async def test_the_editor_cancels_with_escape_and_saves_nothing(self):
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await self.send(pilot, "/skill")
            await self.until(pilot, lambda: isinstance(app.screen, SkillEditScreen) and bool(app.screen.query("#skill-edit-text")))  # the screen and its widgets are mounted
            app.screen.query_one("#skill-edit-text").text = "x-y: z\nstep"
            await pilot.press("escape")
            await self.until(pilot, lambda: not isinstance(app.screen, SkillEditScreen))
            self.assertIsNone(SkillStore(self.home).get("x-y"))

    async def test_a_multi_line_paste_after_skill_stays_whole(self):
        app = self.make_app()
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            box = app.query_one("#prompt", PromptInput)
            box.focus()
            box.value = "/skill "
            box.cursor_position = len(box.value)
            box.post_message(events.Paste("tidy-up: Clear it\n1. First.\n2. Second."))
            await self.until(pilot, lambda: "2. Second." in box.value)
            self.assertEqual(box.value, "/skill tidy-up: Clear it\\n1. First.\\n2. Second.")
            await pilot.press("enter")
            await self.until(pilot, lambda: bool(SkillStore(self.home).get("tidy-up")))

    async def test_other_pastes_are_left_alone(self):
        app = self.make_app()
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            box = app.query_one("#prompt", PromptInput)
            box.focus()
            box.post_message(events.Paste("first line\nsecond line"))
            await self.until(pilot, lambda: bool(box.value))
            self.assertNotIn("\\n", box.value)
