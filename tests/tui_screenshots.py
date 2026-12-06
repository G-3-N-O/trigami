"""Export headless screenshots of the terminal view: `python -m tests.tui_screenshots [OUT_DIR] [--png]`.

Everything runs against a stub model on a random loopback port, a temp config home and a temp
registry (never the real ones), and nothing opens a window: Textual draws into memory and the
SVG is written to disk. `--png` also turns each SVG into a PNG with a headless Edge or Chrome
(no window), when one is installed. Default OUT_DIR is docs/screenshots.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from trigami.tui.app import ConfirmScreen, HelpScreen, SettingsScreen, ShortcutsScreen, TrigamiTui
from trigami.tui.core import Backend

from .stub_server import OPENAI_PATH, Sse, StubServer, oa_chunk

REPO = Path(__file__).resolve().parent.parent
SIZE = (112, 36)

NOTES = """# Notes

- Ship the terminal view with streaming.
- Keep the approvals simple: Y or N.
- Write the release notes in plain words.
"""


def call(name: str, args: dict, text: str | None = None, *, stall_after: int | None = None) -> Sse:
    frames = []
    for piece in ([text] if text else []):
        frames.append(("", oa_chunk(piece)))
    frames += [("", oa_chunk(calls=[(0, f"call_{name}", name, json.dumps(args))])),
               ("", oa_chunk(finish="tool_calls")), ("", "[DONE]")]
    return Sse(frames, stall_after=stall_after)


def say(*pieces: str, stall_after: int | None = None) -> Sse:
    frames = [("", oa_chunk(p)) for p in pieces] + [("", oa_chunk(finish="stop")), ("", "[DONE]")]
    return Sse(frames, stall_after=stall_after)


class Rig:
    def __init__(self, tmp: Path, stub: StubServer, *, braveheart: bool = False):
        self.stub = stub
        self.ws = tmp / "projects" / "notes-demo"
        self.ws.mkdir(parents=True)
        (self.ws / "notes.md").write_text(NOTES, encoding="utf-8")
        home = tmp / "home"
        home.mkdir()
        models = tmp / "models.toml"
        models.write_text(
            f'[models.strata-27b]\nbase_url = "{stub.url}/v1"\ntool_mode = "native"\nmodel = "stub"\n'
            "context_window = 32768\n"
            f'[models.basalt-12b]\nbase_url = "{stub.url}/v1"\ntool_mode = "native"\nmodel = "stub2"\n',
            encoding="utf-8")
        self.backend = Backend(home=home, models_arg=str(models), model="strata-27b", workspace=self.ws,
                               trust_env=False)
        if braveheart:
            from trigami.config import BRAVEHEART_PHRASE
            self.backend.braveheart(BRAVEHEART_PHRASE)
        self.app = TrigamiTui(self.backend)

    def script_plan_run(self, *, hold_final: bool = False) -> None:
        q = self.stub.queue
        q(OPENAI_PATH,
          call("plan", {"action": "set", "steps": "Read notes.md\nSummarize the three notes\nWrite summary.txt"},
               "I'll start with a short plan. "),
          call("read_file", {"path": "notes.md"}, "Reading the notes. "),
          call("plan", {"action": "done", "step": 1}),
          call("shell", {"command": "echo Ship streaming, keep approvals simple, write plain release notes. > summary.txt"},
               "Now I'll write the summary file. "),
          call("plan", {"action": "done", "step": 2}),
          call("plan", {"action": "done", "step": 3}),
          say("Done. summary.txt now holds a one-line summary of the three notes.", stall_after=1 if hold_final else None))


async def wait(pilot, cond, timeout=15.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        await pilot.pause(0.05)
    raise TimeoutError("screenshot scenario timed out")


async def type_into(pilot, app, text: str) -> None:
    box = app.screen_stack[0].query_one("#prompt")
    box.focus()
    box.value = text
    box.cursor_position = len(text)
    await pilot.press("enter")


async def scenario_approval(rig: Rig, out: Path) -> None:
    rig.script_plan_run()
    app = rig.app
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        await type_into(pilot, app, "Summarize notes.md into summary.txt")
        await wait(pilot, lambda: isinstance(app.screen, ConfirmScreen) and app.screen.query("#btn-deny")
                   and app.screen.armed)
        await pilot.pause(0.3)
        (out / "tui-main-approval.svg").write_text(app.export_screenshot(title="Trigami"), encoding="utf-8")
        await pilot.press("y")
        await wait(pilot, lambda: app.finished_runs == 1)
        await pilot.pause(0.3)
        (out / "tui-main-done.svg").write_text(app.export_screenshot(title="Trigami"), encoding="utf-8")


async def scenario_streaming(rig: Rig, out: Path) -> None:
    rig.stub.queue(OPENAI_PATH,
                   call("plan", {"action": "set", "steps": "Read notes.md\nSummarize the three notes\nWrite summary.txt"}),
                   call("read_file", {"path": "notes.md"}, "Reading the notes. "),
                   call("plan", {"action": "done", "step": 1}),
                   say("The notes say to ", "ship the terminal view with streaming, ", "keep approvals to a single ",
                       "key press, and ", stall_after=3))
    app = rig.app
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        await type_into(pilot, app, "/advanced")
        await wait(pilot, lambda: app.advanced)
        await type_into(pilot, app, "Summarize notes.md into summary.txt")
        await wait(pilot, lambda: app._live is not None and "single" in app._live.text)
        await pilot.pause(0.5)
        (out / "tui-advanced-streaming.svg").write_text(app.export_screenshot(title="Trigami"), encoding="utf-8")
        rig.stub.release.set()
        await pilot.press("escape")
        await wait(pilot, lambda: app.finished_runs == 1)


async def scenario_screens(rig: Rig, out: Path) -> None:
    app = rig.app
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        await type_into(pilot, app, "/help safety")
        await wait(pilot, lambda: isinstance(app.screen, HelpScreen))
        await pilot.pause(0.8)
        (out / "tui-help.svg").write_text(app.export_screenshot(title="Trigami"), encoding="utf-8")
        await pilot.press("escape")
        await pilot.pause(0.2)
        await pilot.press("question_mark")
        await wait(pilot, lambda: isinstance(app.screen, ShortcutsScreen))
        await pilot.pause(0.4)
        (out / "tui-shortcuts.svg").write_text(app.export_screenshot(title="Trigami"), encoding="utf-8")
        await pilot.press("escape")
        await pilot.pause(0.2)
        await type_into(pilot, app, "/settings general")
        await wait(pilot, lambda: isinstance(app.screen, SettingsScreen))
        await pilot.pause(0.6)
        (out / "tui-settings.svg").write_text(app.export_screenshot(title="Trigami"), encoding="utf-8")


MD_REPLY = """## Totaling a CSV column

Here is a short way to **read** a CSV file and print the total of one column. It uses only the standard library.

1. Save the script as `totals.py`
2. Run it from the project folder
   - on Windows use `py totals.py`
   - elsewhere use `python3 totals.py`

```python
import csv

def total(path, column):
    with open(path, newline="") as f:
        return sum(float(r[column]) for r in csv.DictReader(f))
```

| Column | Meaning |
|--------|---------|
| `date` | Day of the sale |
| `amount` | Price in dollars |

```bash
python3 totals.py   # prints a number
```

> Tip: wrap the call in `try` if the file might be missing.
"""


async def scenario_markdown(rig: Rig, out: Path) -> None:
    pieces = [MD_REPLY[i:i + 24] for i in range(0, len(MD_REPLY), 24)]
    rig.stub.queue(OPENAI_PATH, Sse([("", oa_chunk(p)) for p in pieces] + [("", oa_chunk(finish="stop")), ("", "[DONE]")]))
    app = rig.app
    async with app.run_test(size=(112, 47)) as pilot:
        await pilot.pause()
        await type_into(pilot, app, "Show me how to total a column in a CSV file")
        await wait(pilot, lambda: app.finished_runs == 1 and app._live is None)
        await pilot.pause(1.2)
        (out / "tui-markdown.svg").write_text(app.export_screenshot(title="Trigami"), encoding="utf-8")


async def scenario_braveheart(rig: Rig, out: Path) -> None:
    app = rig.app
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        await pilot.press("ctrl+k")  # the banner stays above the command search
        await wait(pilot, lambda: type(app.screen).__name__ == "TrigamiPalette" and app.screen.query("#--input"))
        await pilot.pause(0.6)
        (out / "tui-braveheart.svg").write_text(app.export_screenshot(title="Trigami"), encoding="utf-8")


def to_png(svg: Path) -> bool:
    """SVG to PNG with a headless browser (no window). False when none is installed."""
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        shutil.which("msedge") or "", shutil.which("chrome") or "", shutil.which("google-chrome") or "",
    ]
    exe = next((c for c in candidates if c and Path(c).exists()), None)
    if exe is None:
        return False
    import re
    text = svg.read_text(encoding="utf-8")
    m = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', text)
    w, h = (int(float(m.group(1))) + 16, int(float(m.group(2))) + 16) if m else (1400, 900)
    with tempfile.TemporaryDirectory() as prof:
        subprocess.run([exe, "--headless=new", "--disable-gpu", f"--user-data-dir={prof}", "--hide-scrollbars",
                        f"--window-size={w},{h}", f"--screenshot={svg.with_suffix('.png')}", svg.resolve().as_uri()],
                       capture_output=True, timeout=120)
    return svg.with_suffix(".png").exists()


async def capture(out: Path, only: str | None = None) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    stub = StubServer().start()
    written: list[Path] = []
    try:
        for name, fn, kw in (("approval", scenario_approval, {}), ("streaming", scenario_streaming, {}),
                             ("screens", scenario_screens, {}), ("braveheart", scenario_braveheart,
                                                                  {"braveheart": True}),
                             ("markdown", scenario_markdown, {})):
            if only and name != only:
                continue
            with tempfile.TemporaryDirectory() as tmp:
                stub.script.clear()
                stub.release.clear()
                rig = Rig(Path(tmp), stub, **kw)
                try:
                    await fn(rig, out)
                finally:
                    stub.release.set()
                    rig.backend.shutdown()
    finally:
        stub.stop()
    written = sorted(out.glob("tui-*.svg"))
    return written


def main(argv: list[str]) -> int:
    only = next((a.split("=", 1)[1] for a in argv if a.startswith("--only=")), None)
    args = [a for a in argv if not a.startswith("--")]
    out = Path(args[0]) if args else REPO / "docs" / "screenshots"
    files = asyncio.run(capture(out, only))
    if only:
        files = [f for f in files if f.stem == f"tui-{only}"]
    if "--png" in argv:
        for f in files:
            if not to_png(f):
                print("no headless browser found; SVG only", file=sys.stderr)
                break
    for f in files:
        print(f)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
