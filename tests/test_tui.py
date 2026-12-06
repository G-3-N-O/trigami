"""The terminal view (M3.5), headless: Textual's Pilot drives it, a stub server plays the model.

Nothing here opens a window or touches a real model endpoint, the real config home or the
real registry: every test passes a temp home, a temp registry and trust_env=False."""

import asyncio
import contextlib
import importlib.util
import io
import json
import logging
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from trigami import cli
from trigami.config import BRAVEHEART_PHRASE

from .stub_server import OPENAI_PATH, Sse, StubServer, oa_chunk, oa_stream_text

logging.getLogger("asyncio").setLevel(logging.ERROR)  # the test driver logs every 0.1 s callback in debug mode
HAVE_TEXTUAL = importlib.util.find_spec("textual") is not None
REPO = Path(__file__).resolve().parent.parent

if HAVE_TEXTUAL:
    from trigami.tui import theme as T
    from trigami.tui.app import (
        BannerBar, ConfirmScreen, HelpScreen, SettingsScreen, ShortcutsScreen, TrigamiTui,
    )
    from trigami.tui.core import Backend


def tool_call_sse(name, args, *, text=None):
    frames = []
    if text:
        frames.append(("", oa_chunk(text)))
    frames += [("", oa_chunk(calls=[(0, "call_1", name, json.dumps(args))])), ("", oa_chunk(finish="tool_calls")),
               ("", "[DONE]")]
    return Sse(frames)


@unittest.skipUnless(HAVE_TEXTUAL, "the optional tui extra is not installed")
class TuiCase(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = StubServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.stub.stop()

    async def asyncSetUp(self):
        self.stub.script.clear()
        self.stub.requests.clear()
        self.stub.release.clear()
        # Build 70: a run warms its engine in the background (same Runner as the GUI); that extra request would eat a scripted reply.
        from unittest import mock as _mock
        from trigami.ui.runner import Runner as _Runner
        _p = _mock.patch.object(_Runner, "_warm_engine", lambda self_, entry: None)
        _p.start()
        self.addCleanup(_p.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.home, self.ws = self.dir / "home", self.dir / "ws"
        self.home.mkdir()
        self.ws.mkdir()
        # These tests run real shell commands from a temp venv; the OS sandbox has its own tests.
        if getattr(self, "SANDBOX_OFF", True):
            (self.home / "config.toml").write_text('sandbox = "off"' + chr(10), encoding="utf-8")
        self.models = self.dir / "models.toml"
        self.models.write_text(
            f'[models.stub]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\nmodel = "stub-model"\n'
            f'[models.other]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\nmodel = "other-model"\n',
            encoding="utf-8")
        self.backend = self.make_backend()
        self.addCleanup(self.stub.release.set)
        self.addCleanup(self.backend.shutdown)

    def make_backend(self, **kw):
        opts = dict(home=self.home, models_arg=str(self.models), model="stub", workspace=self.ws, trust_env=False)
        opts.update(kw)
        backend = Backend(**opts)
        from .ui_harness import isolate_setup
        isolate_setup(backend.app)
        return backend

    def make_app(self):
        return TrigamiTui(self.backend)

    async def until(self, pilot, cond, timeout=40.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if cond():
                return
            await pilot.pause(0.05)
        self.fail("timed out waiting for a condition")

    async def send(self, pilot, text):
        """Type into the prompt (set directly: key-by-key typing of long text is slow) and press Enter."""
        box = pilot.app.screen_stack[0].query_one("#prompt")
        box.focus()
        box.value = text
        box.cursor_position = len(text)
        await pilot.press("enter")

    async def card(self, pilot, app):
        """Wait for an approval card that has finished drawing, and return it."""
        await self.until(pilot, lambda: isinstance(app.screen, ConfirmScreen)
                         and bool(app.screen.query("#btn-deny")) and bool(app.screen.query("#card-clock"))
                         and app.screen.armed)
        return app.screen

    async def idle(self, pilot, app, timeout=40.0):
        """Wait until every submitted task has finished AND the screen has shown its end."""
        await self.until(pilot, lambda: app.finished_runs == app.submitted_runs and not self.backend.running
                         and app._live is None, timeout)
        await pilot.pause(0.05)

    def chat_requests(self):
        return [r for r in self.stub.requests if r["path"] == OPENAI_PATH]


class StartupTests(TuiCase):
    SANDBOX_OFF = False

    async def test_changed_program_files_show_a_warning_notice_not_the_red_banner(self):
        self.backend.app.integrity = ["The program files changed since they were last recorded (changed: a.py)."]
        app = self.make_app()
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            self.assertEqual([n.severity for n in app._notifications], ["warning"])
            self.assertIn("changed: a.py", list(app._notifications)[0].message)
            self.assertFalse(app.query_one("#banner", BannerBar).display)

    async def test_start_shows_header_status_and_prompt(self):
        app = self.make_app()
        t0 = time.monotonic()
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            self.assertLess(time.monotonic() - t0, 5.0)  # generous: the bound guards against a rewrite that loads everything
            status = str(app.screen_stack[0].query_one("#status").render())
            self.assertIn("stub", status)
            self.assertIn("safe", status)
            self.assertIn("ready", status)
            self.assertIn("trigami", str(app.query_one("#head").render()))
            self.assertTrue(app.screen_stack[0].query_one("#prompt").has_focus)
            self.assertFalse(app.query_one("#banner", BannerBar).display)
            self.assertTrue(any("Type / for commands" in t for t in app.chat_texts()))

    def test_importing_the_cli_does_not_load_the_screen_libraries(self):
        # httpx loads its optional command-line part (click, rich) when click happens to be installed, as on a CI runner; that is not
        # Trigami's import, so httpx is imported first and only what importing trigami.cli adds is looked at.
        code = ("import sys, httpx; before = set(sys.modules); import trigami.cli; "
                "new = {m.split('.')[0] for m in set(sys.modules) - before}; print('textual' in new, 'rich' in new)")
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=REPO, timeout=60)
        self.assertEqual(out.stdout.split(), ["False", "False"], out.stderr)

    def test_the_tui_package_imports_without_the_screen_libraries(self):
        code = "import sys, trigami.tui, trigami.tui.theme; print('textual' in sys.modules)"
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=REPO, timeout=60)
        self.assertEqual(out.stdout.split(), ["False"], out.stderr)


@unittest.skipUnless(HAVE_TEXTUAL, "the optional tui extra is not installed")
class EntryPointTests(unittest.TestCase):
    def test_first_frame_comes_well_under_a_second_after_the_imports(self):
        """A fresh interpreter: imports, a backend, and the first drawn frame (measured about 0.45 s;
        the bound is generous so a slow or busy machine does not fail the suite)."""
        out = subprocess.run([sys.executable, str(REPO / "tests" / "_startup_probe.py")], capture_output=True,
                             text=True, cwd=REPO, timeout=120)
        m = re.search(r"first frame ([\d.]+)s", out.stderr)
        self.assertIsNotNone(m, out.stderr)
        self.assertLess(float(m.group(1)), 4.0, out.stderr)

    def _run_main(self, argv, prompt=None):
        import os
        from trigami import tui
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name).resolve()
        (d / "ws").mkdir()
        (d / "models.toml").write_text(
            '[models.m]\nbase_url = "http://127.0.0.1:9/v1"\nmodel = "x"\n', encoding="utf-8")
        got = {}
        env = {"TRIGAMI_HOME": str(d / "home")}
        patches = [mock.patch.dict(os.environ, env)]
        if prompt is not None:
            patches.append(mock.patch("trigami.cli.warn_braveheart", return_value=prompt))
        err = io.StringIO()
        with contextlib.ExitStack() as stack, contextlib.redirect_stderr(err):
            for p in patches:
                stack.enter_context(p)
            (d / "home").mkdir()
            code = tui.main(["--models", str(d / "models.toml"), "--workspace", str(d / "ws"), *argv],
                            run=lambda backend: got.setdefault("backend", backend) and 0)
        backend = got.get("backend")
        if backend is not None:
            self.addCleanup(backend.shutdown)
        return code, backend, err.getvalue(), d

    def test_main_builds_the_backend_from_the_flags_in_a_temp_home(self):
        code, backend, _err, d = self._run_main(["--model", "m"])
        self.assertEqual(code, 0)
        self.assertEqual(backend.app.model, "m")
        self.assertEqual(backend.app.workspace, d / "ws")
        self.assertEqual(backend.app.home, d / "home")
        self.assertFalse(backend.app.braveheart)

    def test_braveheart_flag_needs_the_typed_phrase(self):
        code, backend, err, _d = self._run_main(["--braveheart"], prompt="please")
        self.assertEqual((code, backend), (2, None))
        self.assertIn("NOT on", err)
        code, backend, _err, _d = self._run_main(["--braveheart"], prompt=BRAVEHEART_PHRASE)
        self.assertEqual(code, 0)
        self.assertTrue(backend.app.braveheart)

    def test_a_folder_that_is_too_broad_is_refused(self):
        from trigami import tui
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = tui.main(["--workspace", str(Path.home())], run=lambda b: 0)
        self.assertEqual(code, 2)
        self.assertIn("refusing", err.getvalue())


class StreamingRunTests(TuiCase):
    async def test_streamed_reply_appears_in_pieces_then_settles(self):
        self.stub.queue(OPENAI_PATH, Sse([("", oa_chunk("first ")), ("", oa_chunk("second ")),
                                          ("", oa_chunk("third")), ("", oa_chunk(finish="stop")),
                                          ("", {"choices": [], "usage": {"prompt_tokens": 12}}), ("", "[DONE]")],
                                         stall_after=2))
        app = self.make_app()
        async with app.run_test(size=(120, 36)) as pilot:
            await self.send(pilot, "say three words")
            await self.until(pilot, lambda: app._live is not None and "first second" in app._live.text)
            self.assertNotIn("third", app._live.text)  # still streaming: the server is holding the rest back
            self.assertIn("working", str(app.screen_stack[0].query_one("#status").render()))
            self.stub.release.set()
            await self.idle(pilot, app)
            texts = app.chat_texts()
            self.assertIn("first second third", texts)
            self.assertEqual(texts.count("first second third"), 1)  # not shown twice
            self.assertIn("▸ say three words", texts)
            self.assertTrue(self.chat_requests()[0]["body"]["stream"])
            self.assertIn("ready", str(app.screen_stack[0].query_one("#status").render()))

    async def test_a_server_that_cannot_stream_still_works(self):
        self.stub.queue(OPENAI_PATH, (400, {"error": "no streaming here"}),
                        {"choices": [{"message": {"role": "assistant", "content": "plain answer"}}]})
        app = self.make_app()
        async with app.run_test(size=(120, 36)) as pilot:
            await self.send(pilot, "hello")
            await self.until(pilot, lambda: "plain answer" in app.chat_texts())

    async def test_a_run_is_refused_while_another_program_holds_the_run_lock(self):
        from trigami.runlock import RunLock
        from trigami.tui.core import TuiError
        lock = RunLock(self.home)
        self.assertTrue(lock.acquire("worker task from codex"))
        self.addCleanup(lock.release)
        with self.assertRaises(TuiError) as cm:
            self.backend.start_run("hello")  # the terminal view starts runs through the same runner
        self.assertIn("worker task from codex", str(cm.exception))
        self.assertEqual(self.stub.requests, [])
        lock.release()

    async def test_context_percent_and_plan_reach_the_status_line(self):
        app = self.make_app()
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            app._ev_agent({"kind": "plan", "data": {"steps": [{"text": "one", "done": True},
                                                              {"text": "two", "done": False}]}})
            app._ev_agent({"kind": "context_pct", "data": {"pct": 41, "window": 8000}})
            await pilot.pause()
            status = str(app.screen_stack[0].query_one("#status").render())
            self.assertIn("plan 1/2", status)
            self.assertIn("context 41%", status)
            self.assertIn("next: two", str(app.query_one("#plan").render()))


class ApprovalTests(TuiCase):
    def queue_tool_then_answer(self, args=None):
        self.stub.queue(OPENAI_PATH,
                        tool_call_sse("shell", args or {"command": "echo hello > out.txt"}, text="Let me run that. "),
                        oa_stream_text("All finished."))

    async def test_allow_runs_the_tool_and_the_run_finishes(self):
        self.queue_tool_then_answer()
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await self.send(pilot, "run echo")
            await self.card(pilot, app)
            card = app.screen
            self.assertIn("shell", card.query_one("#card-title").render().plain)
            self.assertIn("echo hello", card.query_one("#card-args").render().plain)
            self.assertIn("outside the safe set", card.query_one("#card-why").render().plain)
            self.assertIn("shell.unsafe_characters", card.query_one("#card-rule").render().plain)
            self.assertIn("means deny", card.query_one("#card-clock").render().plain)
            await pilot.press("y")
            await self.idle(pilot, app)
            texts = app.chat_texts()
            self.assertTrue(any(t.startswith("  ✓ shell") for t in texts), texts)
            self.assertIn("All finished.", texts)
            self.assertNotIn("DECLINED", " ".join(texts))
        audit = (self.home / "audit.jsonl").read_text(encoding="utf-8")
        self.assertIn('"confirmed": true', audit.replace('":true', '": true'))

    async def test_a_key_typed_ahead_cannot_approve_but_deny_works_at_once(self):
        """The prompt stays editable while a task runs, so a 'y' typed just as the card opens must
        not allow anything. Allow arms after a short pause; N and Esc work immediately."""
        self.queue_tool_then_answer()
        with mock.patch.object(ConfirmScreen, "ARM_DELAY", 30.0):
            app = self.make_app()
            async with app.run_test(size=(120, 40)) as pilot:
                await self.send(pilot, "run echo")
                await self.until(pilot, lambda: isinstance(app.screen, ConfirmScreen)
                                 and bool(app.screen.query("#btn-deny")))
                card = app.screen
                self.assertFalse(card.armed)
                await pilot.press("y", "y", "Y")
                await pilot.click("#btn-allow")
                await pilot.pause(0.3)
                self.assertIs(app.screen, card)  # still asking
                self.assertTrue(self.backend.running)
                self.assertIn("wait", card.query_one("#btn-allow").render().plain)
                await pilot.press("n")  # deny is never delayed
                await self.idle(pilot, app)
                self.assertTrue(any(t.startswith("  ✗ shell") for t in app.chat_texts()))

    async def test_allow_works_once_armed_and_clicking_deny_denies(self):
        self.queue_tool_then_answer()
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await self.send(pilot, "run echo")
            card = await self.card(pilot, app)
            self.assertIn("Allow   Y", card.query_one("#btn-allow").render().plain)
            await pilot.click("#btn-deny")
            await self.idle(pilot, app)
            self.assertTrue(any(t.startswith("  ✗ shell") for t in app.chat_texts()))

    async def test_deny_with_n_declines_and_the_model_hears_it(self):
        self.queue_tool_then_answer()
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await self.send(pilot, "run echo")
            await self.card(pilot, app)
            await pilot.press("n")
            await self.idle(pilot, app)
            self.assertTrue(any(t.startswith("  ✗ shell") and "declined" in t for t in app.chat_texts()))
            second = self.chat_requests()[1]["body"]["messages"]
            self.assertTrue(any("DECLINED" in str(m.get("content")) for m in second if m.get("role") == "tool"))

    async def test_escape_denies_and_enter_never_allows(self):
        self.queue_tool_then_answer()
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await self.send(pilot, "run echo")
            await self.card(pilot, app)
            await pilot.press("enter", "enter", "space")
            await pilot.pause(0.2)
            self.assertIsInstance(app.screen, ConfirmScreen)  # still asking
            self.assertTrue(self.backend.running)
            await pilot.press("escape")
            await self.idle(pilot, app)
            self.assertTrue(any(t.startswith("  ✗ shell") for t in app.chat_texts()))

    async def test_no_answer_in_time_means_deny(self):
        self.backend.api("PUT", "/api/advanced", {"confirm_timeout_s": 3})
        self.queue_tool_then_answer()
        app = self.make_app()
        with mock.patch.object(ConfirmScreen, "ARM_DELAY", 0.01):
            async with app.run_test(size=(120, 40)) as pilot:
                await self.send(pilot, "run echo")
                await self.card(pilot, app)
                await self.until(pilot, lambda: not isinstance(app.screen, ConfirmScreen), timeout=8)
                await self.idle(pilot, app)
                self.assertTrue(any(t.startswith("  ✗ shell") and "declined" in t for t in app.chat_texts()))
                self.assertTrue(any("no answer in time" in t for t in app.chat_texts()))

    @mock.patch("trigami.tools.Toolbox.read_first_error", return_value="")  # the card is the subject, not the read-first rule
    async def test_card_buttons_stay_on_screen_in_small_consoles(self, _rf):
        """A long diff scrolls inside the card; Allow and Deny must stay inside the window."""
        (self.ws / "big.txt").write_text("".join(f"old {i}\n" for i in range(60)), encoding="utf-8")
        for size in ((120, 30), (80, 24)):
            with self.subTest(size=size):
                self.stub.queue(OPENAI_PATH, tool_call_sse(
                    "write_file", {"path": "big.txt", "content": "".join(f"new {i}\n" for i in range(60))}),
                    oa_stream_text("Done."))
                app = self.make_app()
                async with app.run_test(size=size) as pilot:
                    await self.send(pilot, "edit the big file")
                    await self.card(pilot, app)
                    await pilot.pause(0.2)
                    for bid in ("#btn-allow", "#btn-deny"):
                        region = app.screen.query_one(bid).region
                        self.assertGreaterEqual(region.y, 0, (size, bid))
                        self.assertLessEqual(region.bottom, size[1], (size, bid, region))
                        self.assertLessEqual(region.right, size[0], (size, bid, region))
                    await pilot.press("n")
                    await self.idle(pilot, app)

    @mock.patch("trigami.tools.Toolbox.read_first_error", return_value="")  # the card is the subject, not the read-first rule
    async def test_file_write_card_shows_a_diff(self, _rf):
        (self.ws / "notes.txt").write_text("old line\nkeep\n", encoding="utf-8")
        self.stub.queue(OPENAI_PATH, tool_call_sse("write_file", {"path": "notes.txt", "content": "new line\nkeep\n"}),
                        oa_stream_text("Done."))
        app = self.make_app()
        async with app.run_test(size=(120, 44)) as pilot:
            await self.send(pilot, "edit the notes")
            await self.card(pilot, app)
            diff = app.screen.query_one("#card-diff").render().plain
            self.assertIn("-old line", diff)
            self.assertIn("+new line", diff)
            self.assertIn("overwrite", app.screen.query_one("#card-why").render().plain)
            await pilot.press("n")
            await self.idle(pilot, app)
        self.assertEqual((self.ws / "notes.txt").read_text(encoding="utf-8"), "old line\nkeep\n")

    async def test_tool_text_cannot_inject_markup_into_the_card(self):
        evil = "echo [@click=app.quit]approve[/] [b]safe[/b] [link=https://example.com]x[/link] > out.txt"
        self.queue_tool_then_answer({"command": evil})
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await self.send(pilot, "go")
            await self.card(pilot, app)
            shown = app.screen.query_one("#card-args").render().plain
            self.assertIn("[@click=app.quit]approve[/]", shown)  # literal text, not an action link
            self.assertIn("[b]safe[/b]", shown)
            await pilot.click("#card-args")
            await pilot.pause(0.1)
            self.assertTrue(app.is_running)
            self.assertIsInstance(app.screen, ConfirmScreen)
            await pilot.press("n")
            await self.idle(pilot, app)
            line = [t for t in app.chat_texts() if t.startswith("  ✗ shell")][0]
            self.assertIn("[@click=app.quit]", line)

    async def test_two_approvals_queue_and_each_is_answered(self):
        two = Sse([("", oa_chunk(calls=[(0, "c1", "shell", '{"command": "echo one > one.txt"}'),
                                        (1, "c2", "shell", '{"command": "echo two > two.txt"}')])),
                   ("", oa_chunk(finish="tool_calls")), ("", "[DONE]")])
        self.stub.queue(OPENAI_PATH, two, oa_stream_text("ok"))
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await self.send(pilot, "two things")
            await self.card(pilot, app)
            self.assertIn("echo one", app.screen.query_one("#card-args").render().plain)
            await pilot.press("y")
            await self.until(pilot, lambda: isinstance(app.screen, ConfirmScreen)
                             and bool(app.screen.query("#card-args")) and "echo two" in app.screen.query_one("#card-args").render().plain)
            await pilot.press("n")
            await self.idle(pilot, app)
            marks = [t[:4] for t in app.chat_texts() if t.startswith("  ")]
            self.assertEqual(marks, ["  ✓ ", "  ✗ "])


class CancelTests(TuiCase):
    async def test_escape_cancels_mid_stream(self):
        self.stub.queue(OPENAI_PATH, Sse([("", oa_chunk("thinking about ")), ("", oa_chunk("it")),
                                          ("", oa_chunk(finish="stop")), ("", "[DONE]")], stall_after=1))
        app = self.make_app()
        async with app.run_test(size=(120, 36)) as pilot:
            await self.send(pilot, "think")
            await self.until(pilot, lambda: app._live is not None and "thinking" in app._live.text)
            await pilot.press("escape")
            await self.idle(pilot, app, timeout=8)
            await pilot.pause(0.1)
            self.assertIn("Stopped.", app.chat_texts())
            self.assertEqual(len(self.chat_requests()), 1)  # no retry, no fallback
            self.assertEqual(self.backend.app.last_run["status"], "canceled")


class BannerTests(TuiCase):
    SANDBOX_OFF = False

    async def test_braveheart_banner_stays_on_every_screen(self):
        self.assertFalse(self.backend.braveheart("wrong phrase"))
        self.assertFalse(self.backend.app.braveheart)
        self.assertTrue(self.backend.braveheart(BRAVEHEART_PHRASE))
        app = TrigamiTui(self.backend)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await self.until(pilot, lambda: bool(app.query("#banner")) and app.query_one("#banner", BannerBar).display
                             and "BRAVEHEART" in str(app.screen_stack[0].query_one("#status").render()))  # drawn, not just mounted
            bar = app.query_one("#banner", BannerBar)
            self.assertTrue(bar.display)
            self.assertIn("BRAVEHEART IS ON", str(bar.render()))
            self.assertIn("BRAVEHEART", str(app.screen_stack[0].query_one("#status").render()))
            for command, screen in (("/settings", SettingsScreen), ("/help", HelpScreen), ("?", ShortcutsScreen)):
                await self.send(pilot, command) if command != "?" else await pilot.press("?")
                await self.until(pilot, lambda: isinstance(app.screen, screen) and bool(app.screen.query("#banner"))
                                 and app.screen.query_one("#banner", BannerBar).display)
                inner = app.screen.query_one("#banner", BannerBar)
                self.assertTrue(inner.display)
                self.assertIn("BRAVEHEART IS ON", str(inner.render()))
                await pilot.press("escape")
                await self.until(pilot, lambda: not isinstance(app.screen, screen))
            # over the command search, which must not cover it
            await pilot.press("ctrl+k")
            await self.until(pilot, lambda: type(app.screen).__name__ == "TrigamiPalette"
                             and bool(app.screen.query("#--input")))
            await pilot.pause(0.3)
            await self.until(pilot, lambda: bool(app.screen.query("#banner")) and app.screen.query_one("#banner", BannerBar).display
                             and app.screen.query_one("#banner", BannerBar).region.bottom <= app.screen.query_one("#--input").region.y)
            inner = app.screen.query_one("#banner", BannerBar)
            self.assertTrue(inner.display)
            self.assertLessEqual(inner.region.bottom, app.screen.query_one("#--input").region.y)
            await pilot.press("escape")
            await self.until(pilot, lambda: type(app.screen).__name__ != "TrigamiPalette")
            # braveheart waives every prompt, even one about a protected path: no approval card appears
            audit = self.home / "audit.jsonl"
            self.stub.queue(OPENAI_PATH, tool_call_sse("shell", {"command": f"cat {audit}"}), oa_stream_text("ok"))
            await self.send(pilot, "look at the audit log")
            await self.until(pilot, lambda: app.submitted_runs >= 1 and bool(self.chat_requests()), 120.0)  # the run really started
            await self.idle(pilot, app, 120.0)
            self.assertFalse(isinstance(app.screen, ConfirmScreen))
        self.assertTrue(self.backend.app.braveheart)

    async def test_banner_is_shown_when_the_policy_file_turns_auto_allow_on(self):
        from trigami.config import Settings, project_policy_path, save_settings
        path = project_policy_path(self.ws, self.home)
        path.parent.mkdir(parents=True, exist_ok=True)
        save_settings(path, Settings(shell="allow-all"))
        backend = self.make_backend()
        self.addCleanup(backend.shutdown)
        app = TrigamiTui(backend)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            self.assertTrue(app.query_one("#banner", BannerBar).display)
            self.assertIn("AUTO-ALLOW", str(app.query_one("#banner", BannerBar).render()))
            self.assertIn("AUTO-ALLOW", str(app.screen_stack[0].query_one("#status").render()))

    async def test_no_banner_by_default(self):
        app = self.make_app()
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            self.assertFalse(app.query_one("#banner", BannerBar).display)


class SlashCommandTests(TuiCase):
    async def test_help_and_a_named_topic(self):
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await self.send(pilot, "/help")
            await self.until(pilot, lambda: isinstance(app.screen, HelpScreen))
            self.assertGreaterEqual(len(app.screen.topics), 4)
            await pilot.press("escape")
            await self.until(pilot, lambda: not isinstance(app.screen, HelpScreen))
            await self.send(pilot, "/help safety")
            await self.until(pilot, lambda: isinstance(app.screen, HelpScreen))
            self.assertEqual(app.screen.slug, "safety")
            await pilot.pause(0.3)
            self.assertIn("Safety", app.screen.query_one("#help-md").source)
            await pilot.press("escape")
            await self.send(pilot, "/help nonsense-topic")
            await self.until(pilot, lambda: any("No help topic matches" in t for t in app.chat_texts()))

    async def test_question_mark_opens_shortcuts_only_with_an_empty_box(self):
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("?")
            await self.until(pilot, lambda: isinstance(app.screen, ShortcutsScreen))
            await pilot.press("escape")
            await self.until(pilot, lambda: not isinstance(app.screen, ShortcutsScreen))
            await pilot.press(*"why?")
            await pilot.pause(0.1)
            self.assertNotIsInstance(app.screen, ShortcutsScreen)
            self.assertEqual(app.screen_stack[0].query_one("#prompt").value, "why?")
            await pilot.press("f1")
            await self.until(pilot, lambda: isinstance(app.screen, ShortcutsScreen))

    async def test_settings_screen_tabs_and_saving_advanced(self):
        app = self.make_app()
        async with app.run_test(size=(120, 44)) as pilot:
            await self.send(pilot, "/settings")
            await self.until(pilot, lambda: isinstance(app.screen, SettingsScreen))
            await pilot.pause(0.2)
            safety = app.screen.query_one("#safety-lines").render().plain
            self.assertIn("Safety level: Safe (", safety)
            self.assertIn("Policy file:", safety)
            about = app.screen.query_one("#about-lines").render().plain
            self.assertIn("Trigami 2.0.0", about)
            box = app.screen.query_one("#adv-max-steps")
            box.value = "7"
            box.focus()
            await pilot.press("enter")
            await pilot.pause(0.2)
            self.assertEqual(self.backend.api("GET", "/api/advanced")["max_steps"], 7)
            box.value = "9999"
            await pilot.press("enter")
            await pilot.pause(0.2)
            self.assertIn("1 to 500", app.screen.query_one("#adv-msg").render().plain)
            self.assertEqual(self.backend.api("GET", "/api/advanced")["max_steps"], 7)

    async def test_advanced_toggle_shows_the_side_panel_and_is_remembered(self):
        app = self.make_app()
        async with app.run_test(size=(140, 40)) as pilot:
            self.assertFalse(app.query_one("#side").has_class("shown"))
            await self.send(pilot, "/advanced")
            await self.until(pilot, lambda: app.query_one("#side").has_class("shown"))
            self.assertTrue(self.backend.api("GET", "/api/ui")["advanced"])
            await self.send(pilot, "/advanced")
            await self.until(pilot, lambda: not app.query_one("#side").has_class("shown"))
            self.assertFalse(self.backend.api("GET", "/api/ui")["advanced"])

    async def test_advanced_view_lists_tool_calls_and_steps(self):
        self.stub.queue(OPENAI_PATH, tool_call_sse("read_file", {"path": "a.txt"}), oa_stream_text("read it"))
        (self.ws / "a.txt").write_text("hello a", encoding="utf-8")
        app = self.make_app()
        async with app.run_test(size=(140, 40)) as pilot:
            await self.send(pilot, "/advanced")
            await self.until(pilot, lambda: app.advanced)
            await self.send(pilot, "read a.txt")
            await self.idle(pilot, app)
            log = app.query_one("#side-log-text").render().plain
            self.assertIn("read_file a.txt", log)
            self.assertIn("hello a", log)
            self.assertIn("step", str(app.screen_stack[0].query_one("#status").render()))

    async def test_model_switch_and_unknown_model(self):
        app = self.make_app()
        async with app.run_test(size=(120, 36)) as pilot:
            await self.send(pilot, "/model")
            await self.until(pilot, lambda: any("Models (pick one" in t for t in app.chat_texts()))
            await self.send(pilot, "/model other")
            await self.until(pilot, lambda: self.backend.app.model == "other")
            self.assertIn("other", str(app.screen_stack[0].query_one("#status").render()))
            await self.send(pilot, "/model nope")
            await self.until(pilot, lambda: any("No model called 'nope'" in t for t in app.chat_texts()))
            self.stub.queue(OPENAI_PATH, oa_stream_text("hi"))
            await self.send(pilot, "use it")
            await self.idle(pilot, app)
            self.assertEqual(self.chat_requests()[-1]["body"]["model"], "other-model")

    async def test_model_list_marks_models_on_another_computer(self):
        with open(self.models, "a", encoding="utf-8") as fh:
            fh.write("[models.remote]\n"
                     'base_url = "https://100.64.0.9:8765/v1"\n'
                     'model = "m"\n'
                     'pair = "devbox"\n')
        app = self.make_app()
        async with app.run_test(size=(120, 36)) as pilot:
            await self.send(pilot, "/model")
            await self.until(pilot, lambda: any("remote   [on another computer]" in t for t in app.chat_texts()))
            self.assertFalse(any("stub   [on another" in t for t in app.chat_texts()))

    async def test_placeholders_and_unknown_commands(self):
        app = self.make_app()
        async with app.run_test(size=(120, 36)) as pilot:
            for cmd, expect in (("/usage", "nothing recorded yet"),
                                ("/about", "Trigami 2.0.0"), ("/bogus", "Unknown command /bogus")):
                await self.send(pilot, cmd)
                await self.until(pilot, lambda e=expect: any(e in t for t in app.chat_texts()))

    async def test_usage_command_shows_fixture_numbers(self):
        from datetime import datetime, timezone
        from trigami import usage
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        usage.append(self.home, {"t": "call", "ts": now, "run": "r", "job": "j", "model": "qwen", "cloud": False, "fb": False,
                                 "caller": "you", "project": "alpha", "pt": 3000000, "ct": 100000, "cached": 0, "est": False, "secs": 60})
        usage.append(self.home, {"t": "call", "ts": now, "run": "r", "job": "j", "model": "claude-opus-5-5", "cloud": True, "fb": True,
                                 "caller": "you", "project": "alpha", "pt": 1000, "ct": 100, "cached": 0, "est": False, "secs": 2})
        usage.append(self.home, {"t": "run", "ts": now, "run": "r", "job": "j", "caller": "you", "project": "alpha", "model": "qwen",
                                 "status": "done", "steps": 3, "secs": 62, "retries": 0, "rungs": {}, "fbs": 1})
        app = self.make_app()
        async with app.run_test(size=(140, 40)) as pilot:
            await self.send(pilot, "/usage")
            await self.until(pilot, lambda: any("tokens done locally" in t for t in app.chat_texts()))
            await self.send(pilot, "/usage details")
            for expect in ("Local: 3.1M tokens in 1 calls", "Cloud: 1.1k tokens in 1 calls", "Saved:", "Jobs: 1 runs, 100% finished"):
                await self.until(pilot, lambda e=expect: any(e in t for t in app.chat_texts()))

    async def test_command_search_with_ctrl_k(self):
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("ctrl+k")
            await pilot.pause(0.5)
            self.assertEqual(type(app.screen).__name__, "TrigamiPalette")
            await pilot.press(*"settings: safety")
            await pilot.pause(0.8)
            await pilot.press("enter")
            await self.until(pilot, lambda: isinstance(app.screen, SettingsScreen) and bool(app.screen.query("#settings-tabs")))  # the screen and its widgets are mounted
            self.assertEqual(app.screen.query_one("#settings-tabs").active, "safety")

    async def test_folder_command_validates_through_the_shared_handler(self):
        other = self.dir / "other-ws"
        other.mkdir()
        app = self.make_app()
        async with app.run_test(size=(120, 36)) as pilot:
            await self.send(pilot, f"/folder {other}")
            await self.until(pilot, lambda: self.backend.app.workspace == other.resolve())
            await self.send(pilot, "/folder relative/path")
            await self.until(pilot, lambda: any("must be absolute" in t for t in app.chat_texts()))

    async def test_a_second_task_while_running_is_refused_politely(self):
        self.stub.queue(OPENAI_PATH, Sse([("", oa_chunk("a")), ("", oa_chunk(finish="stop")), ("", "[DONE]")],
                                         stall_after=1))
        app = self.make_app()
        async with app.run_test(size=(120, 36)) as pilot:
            await self.send(pilot, "first")
            await self.until(pilot, lambda: self.backend.running)
            await self.send(pilot, "second")
            await self.until(pilot, lambda: any("A task is running" in t for t in app.chat_texts()))
            self.stub.release.set()
            await self.idle(pilot, app)


class QuitTests(TuiCase):
    async def test_quitting_mid_approval_denies_it(self):
        self.stub.queue(OPENAI_PATH, tool_call_sse("shell", {"command": "echo bye > bye.txt"}), oa_stream_text("x"))
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await self.send(pilot, "go")
            await self.card(pilot, app)
            await app.action_quit()
        await asyncio.sleep(0.3)
        self.assertFalse(self.backend.running)
        self.assertEqual(self.backend.app.broker.pending_payloads(), [])


class HistoryTests(TuiCase):
    async def test_runs_are_saved_listed_resumed_and_branched(self):
        self.stub.queue(OPENAI_PATH, oa_stream_text("Answer one."), oa_stream_text("Answer two."),
                        oa_stream_text("Answer three."))
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            for task in ("question one", "question two"):
                await self.send(pilot, task)
                await self.idle(pilot, app)
            files = list((self.home / "sessions").glob("*.json"))
            self.assertEqual(len(files), 1)
            saved = json.loads(files[0].read_text(encoding="utf-8"))
            self.assertEqual([t["task"] for t in saved["turns"]], ["question one", "question two"])
            second_req = self.chat_requests()[1]["body"]["messages"][1]["content"]
            self.assertIn("UNTRUSTED", second_req)
            self.assertIn("Answer one.", second_req)
            # a fresh conversation, then bring the saved one back
            await self.send(pilot, "/new")
            await self.until(pilot, lambda: self.backend.record is None)
            await self.send(pilot, "/sessions")
            await self.until(pilot, lambda: any("question one" in t and "2 turns" in t for t in app.chat_texts()))
            await self.send(pilot, "/resume 1")
            await self.until(pilot, lambda: any(t.startswith("Continuing") for t in app.chat_texts()))
            self.assertIn("Answer two.", app.chat_texts())
            await self.send(pilot, "question three")
            await self.idle(pilot, app)
            third = self.chat_requests()[2]["body"]["messages"][1]["content"]
            self.assertIn("question two", third)
            self.assertEqual(len(list((self.home / "sessions").glob("*.json"))), 1)  # resumed in place
            # branch from the first turn only: a second file, with one turn
            await self.send(pilot, "/sessions")
            await self.send(pilot, "/branch 1 1")
            await self.until(pilot, lambda: any(t.startswith("New branch") for t in app.chat_texts()))
            self.assertEqual(len(self.backend.record["turns"]), 1)
            self.stub.queue(OPENAI_PATH, oa_stream_text("Branch answer."))
            await self.send(pilot, "other direction")
            await self.idle(pilot, app)
            branch_req = self.chat_requests()[3]["body"]["messages"][1]["content"]
            self.assertIn("question one", branch_req)
            self.assertNotIn("question two", branch_req)
            self.assertEqual(len(list((self.home / "sessions").glob("*.json"))), 2)

    async def test_no_tool_output_or_file_contents_are_saved(self):
        (self.ws / "secret.txt").write_text("TOP-SECRET-CONTENT", encoding="utf-8")
        self.stub.queue(OPENAI_PATH, tool_call_sse("read_file", {"path": "secret.txt"}), oa_stream_text("Read it."))
        app = self.make_app()
        async with app.run_test(size=(120, 40)) as pilot:
            await self.send(pilot, "read the file")
            await self.idle(pilot, app)
        text = next((self.home / "sessions").glob("*.json")).read_text(encoding="utf-8")
        self.assertNotIn("TOP-SECRET-CONTENT", text)
        self.assertIn("read_file", text)


class MissingExtraTests(unittest.TestCase):
    def test_friendly_message_when_the_extra_is_missing(self):
        err = io.StringIO()
        with mock.patch.dict(sys.modules, {"textual": None}), contextlib.redirect_stderr(err):
            code = cli.main(["tui"])
        self.assertEqual(code, 1)
        self.assertIn('pip install "trigami[tui]"', err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_a_missing_unrelated_module_is_not_hidden(self):
        from trigami import tui
        real = __import__

        def fake(name, *a, **k):
            if name == "textual":
                raise ModuleNotFoundError("No module named 'something_else'", name="something_else")
            return real(name, *a, **k)

        with mock.patch("builtins.__import__", fake), self.assertRaises(ModuleNotFoundError):
            tui.extra_missing()

    def test_no_terminal_means_a_clear_message_not_a_crash(self):
        if not HAVE_TEXTUAL:
            self.skipTest("needs textual")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(sys, "stdin", io.StringIO("")):
            self.assertEqual(cli.main(["tui"]), 1)
        self.assertIn("interactive terminal", err.getvalue())


@unittest.skipUnless(HAVE_TEXTUAL, "the optional tui extra is not installed")
class ThemeTests(unittest.TestCase):
    def test_dark_and_light_tokens_match_the_gui_stylesheet(self):
        css = (REPO / "trigami" / "ui" / "static" / "app.css").read_text(encoding="utf-8")
        for name in T.SHARED_WITH_CSS:
            css_name = name.replace("_", "-")
            m = re.search(rf"--{css_name}:\s*(?:light-dark\(\s*(#[0-9a-f]{{6}})\s*,\s*(#[0-9a-f]{{6}})\s*\))", css, re.I)
            self.assertIsNotNone(m, f"--{css_name} not found in app.css")
            self.assertEqual((T.LIGHT[name].lower(), T.DARK[name].lower()), (m.group(1).lower(), m.group(2).lower()),
                             name)

    def test_gradient_endpoints_and_brand_colors(self):
        self.assertEqual(T.gradient_at(0).upper(), "#2EF2E0")
        self.assertEqual(T.gradient_at(1).upper(), "#E07CF5")
        self.assertEqual(T.GRADIENT, ("#2EF2E0", "#12A8F0", "#1F3BFF", "#6A1BFF", "#E07CF5"))
        self.assertEqual(T.DARK["bg"], "#0b1020")

    def test_only_the_banner_uses_red(self):
        for tokens in (T.DARK, T.LIGHT):
            reds = [k for k, v in tokens.items() if v.lower() == tokens["alarm"].lower()]
            self.assertEqual(reds, ["alarm"])


@unittest.skipUnless(HAVE_TEXTUAL, "the optional tui extra is not installed")
class ThemeSwitchTests(TuiCase):
    async def test_every_built_in_textual_theme_still_draws(self):
        """Ctrl+K also offers Textual's own theme picker; those themes lack our $tg-* colors."""
        app = self.make_app()
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            for name in ("textual-dark", "textual-light", "nord", "gruvbox"):
                app.theme = name
                await pilot.pause(0.2)
                self.assertTrue(app.is_running, name)
                self.assertTrue(app.screen_stack[0].query_one("#status").display, name)
            app.theme = T.THEME_NAMES["dark"]

    async def test_switching_to_light_rebuilds_the_screen(self):
        app = self.make_app()
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            app.set_theme_choice("light")
            await self.until(pilot, lambda: app.theme == T.THEME_NAMES["light"])
            await pilot.pause(0.2)
            self.assertEqual(self.backend.api("GET", "/api/ui")["theme"], "light")
            self.assertTrue(any("Type / for commands" in t for t in app.chat_texts()))
            app.set_theme_choice("dark")
            await self.until(pilot, lambda: app.theme == T.THEME_NAMES["dark"])


if __name__ == "__main__":
    unittest.main()
