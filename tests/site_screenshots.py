"""Headless website screenshots of the web UI (not a unit test). Built on the tests/b81_screenshots.py approach.

Run it from the repo:  ./.venv/Scripts/python.exe -m tests.site_screenshots OUT_DIR [BASE_DIR] [TEXT_SIZE]

Makes, at Text size 90% by default (third argument, 0.9 to 1.3) and the default Clean layout, with made-up data only:
  welcome-desktop-dark, projects-desktop-dark, chat-answer-{desktop,phone}-{dark,light}, chat-working-{desktop,phone}-{dark,light},
  approval-desktop-{dark,light}   (desktop is 1440x900, phone 390x844; phone light is skipped unless asked for below)

Everything is local and disposable: a stub model server (never a real model), a throw-away config home and sample project
folders under BASE_DIR (default C:\\tg-demo, a neutral path with no user name in it), and Edge driven headless through
Playwright, so nothing is shown on the desktop. BASE_DIR is deleted at the end; the browser, the UI instance and the stub
server are closed in a finally block. Each shot is checked for sideways scrolling and console errors."""

from __future__ import annotations

import atexit
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

# Build 84 (NEXT_BUILD 224 g): this script starts Trigami outside pytest, so it skips tests/conftest.py's isolation. Do the same here
# before any trigami module is used: the real %LOCALAPPDATA% (the Wisdom key folder gets origin-*.sealed files) is never written;
# a private temp folder stands in, and the tripwire head stays in memory instead of the real secret store. The real value is kept
# in TRIGAMI_TEST_REAL_LOCALAPPDATA, as the tests do. The throw-away config home is already under BASE_DIR.
os.environ.setdefault("TRIGAMI_TEST_REAL_LOCALAPPDATA", os.environ.get("LOCALAPPDATA", ""))
_ISOLATED_LOCALAPPDATA = tempfile.mkdtemp(prefix="trigami-localappdata-")
os.environ["LOCALAPPDATA"] = _ISOLATED_LOCALAPPDATA
os.environ["TRIGAMI_TEST_MEMORY_STORE"] = "1"
os.environ["TRIGAMI_UPDATE_URL"] = "http://127.0.0.1:9/none"
atexit.register(shutil.rmtree, _ISOLATED_LOCALAPPDATA, True)

from playwright.sync_api import sync_playwright

from trigami.ui.launch import start_instance

from .b81_screenshots import seed_ledger
from .stub_server import OPENAI_PATH, StubServer, oa_calls, oa_text
from .ui_harness import Client, wait_for

MODEL = "qwen3-coder"
PROJECT = "Sample app"
ANSWER_TASK = "Show me how to total a column in a CSV file"
ANSWER = """## Totaling a CSV column

Here is a short way to **read** a CSV file and print the total of one column. It uses only the standard library, so nothing needs to be installed.

```python
import csv

def total(path, column):
    with open(path, newline="") as f:
        return sum(float(row[column]) for row in csv.DictReader(f))

print(total("orders.csv", "amount"))
```

A few things to keep in mind:

- The first row of the file must hold the column names.
- Empty cells raise an error, so clean them up first.
- Use `decimal.Decimal` instead of `float` for money.
"""
OTHER_CHATS = [
    ("Explain how the login flow works", "The login form posts to /api/login. The server checks the password hash, then sets a session cookie."),
    ("Add a dark mode toggle to the settings page", "I added a toggle to the settings page and saved the choice in local storage."),
]
STEP_SECS = 3.0
BODY = "def run():\n    return 1\n" * 60
SHOTS: dict[str, str] = {}

def rich(reply: dict, prompt: int, secs: float = STEP_SECS) -> dict:
    """A scripted reply that also reports usage and server timings, so the panel shows a speed (about 170 tok/s) and the context."""
    out = dict(reply)
    done = int(secs * 1000 * 0.85 * 0.17)   # about 170 tokens a second over 85% of the call
    out["usage"] = {"prompt_tokens": prompt, "completion_tokens": done}
    out["timings"] = {"prompt_n": prompt // 8, "prompt_ms": 350.0, "predicted_n": done, "predicted_ms": secs * 850.0}
    return out



def main(out: Path, base: Path, text_size: float = 0.9) -> int:
    if not 0.9 <= text_size <= 1.3:
        raise SystemExit("text size must be between 0.9 and 1.3")
    out.mkdir(parents=True, exist_ok=True)
    if base.exists():
        shutil.rmtree(base)
    home = base / "home"
    folders = {n: base / n for n in ("sample-app", "notes-site", "data-tools")}
    home.mkdir(parents=True)
    for name, p in folders.items():
        (p / "src").mkdir(parents=True)
        (p / "README.md").write_text(f"# {name}\n", encoding="utf-8")
    (folders["sample-app"] / "src" / "settings.py").write_text("THEME = 'light'\nPAGE_SIZE = 20\n", encoding="utf-8")
    stub = StubServer().start()
    models = base / "models.toml"
    models.write_text(f'[models.{MODEL}]\nbase_url = "{stub.url}/v1"\ntool_mode = "native"\nmodel = "stub-model"\nprobe = false\ncontext_window = 65536\n',
                      encoding="utf-8")
    inst = start_instance(models=str(models), model=MODEL, workspace=str(folders["sample-app"]), home=home, trust_env=False)
    c = Client(inst)
    problems: list[str] = []
    browser = None
    try:
        def run(task, replies):
            wait_for(lambda: c.post("/api/chats/new")[0] == 200)
            stub.queue(OPENAI_PATH, *replies)
            assert c.post("/api/run", {"task": task, "stream": True})[0] == 200
            wait_for(lambda: not c.get("/api/state")[2]["running"])
            time.sleep(0.2)
            wait_for(lambda: c.post("/api/chats/new")[0] == 200)

        for name, title, desc in (("notes-site", "Notes site", "Static site for my notes"), ("data-tools", "Data tools", "Scripts that clean up CSV exports")):
            st, _h, body = c.post("/api/projects", {"name": title, "path": str(folders[name]), "description": desc})
            assert st == 200, body
        sample_id = next(p["id"] for p in c.get("/api/projects")[2]["projects"] if p["name"] == "sample-app")
        c.put(f"/api/projects/{sample_id}", {"name": PROJECT, "description": "The web app I am building this month"})
        c.post(f"/api/projects/{sample_id}/activate")

        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)

            def page_for(w, h):
                ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=1)
                pg = ctx.new_page()
                pg.on("console", lambda m: problems.append(f"console {m.type}: {m.text}") if m.type in ("error", "warning") else None)
                pg.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
                pg.on("response", lambda r: problems.append(f"http {r.status}: {r.url.split('?')[0]}") if r.status >= 400 and "/api/update" not in r.url else None)
                pg.goto(inst.url)
                pg.wait_for_selector("#sl-tokens, .chat-empty, #recents-list", state="attached", timeout=10000)
                pg.wait_for_timeout(600)
                return pg

            def drop_new_chats(before):
                for ch in c.get("/api/chats")[2]["chats"]:
                    if ch["id"] not in before:
                        c.delete(f"/api/chats/{ch['id']}")

            def theme(pg, name):
                pg.evaluate("(n) => document.documentElement.setAttribute('data-theme', n)", name)
                pg.wait_for_timeout(300)

            def shot(pg, name, label):
                sw, iw = pg.evaluate("[document.documentElement.scrollWidth, window.innerWidth]")
                if sw > iw:
                    problems.append(f"{name}: scrollWidth {sw} > innerWidth {iw}")
                pg.screenshot(path=str(out / name))
                SHOTS[name] = label

            def both(pg, stem, size, label):
                for t in ("dark", "light"):
                    theme(pg, t)
                    shot(pg, f"{stem}-{size}-{t}.png", label)

            c.put("/api/update/settings", {"check": False})   # no update check in the demo (it would only look for a newer build)
            c.put("/api/ui", {"theme": "dark", "text_size": text_size})

            # 1. first-run welcome checklist (nothing has run yet, tour not done)
            pg = page_for(1440, 900)
            pg.wait_for_selector("text=Three quick steps and you are ready", timeout=10000)
            shot(pg, "welcome-desktop-dark.png", "welcome checklist")
            pg.context.close()

            # data for the other screens
            for task, reply in OTHER_CHATS:
                run(task, [oa_text(reply)])
            run(ANSWER_TASK, [oa_text(ANSWER)])
            c.put("/api/ui", {"tour_done": True})
            chat_ids = [ch["id"] for ch in c.get("/api/chats")[2]["chats"]][:2]
            seed_ledger(home, chat_ids)

            # 5. Projects screen
            pg = page_for(1440, 900)
            pg.click('#nav .nav-item[data-screen="projects"]')
            pg.wait_for_selector(".proj-card .proj-tokens")
            pg.wait_for_timeout(400)
            shot(pg, "projects-desktop-dark.png", "projects screen")
            pg.context.close()

            # 1 and 6. a finished answer
            def open_answer(pg, phone):
                if phone:
                    pg.evaluate("document.querySelector('#btn-chats-phone').click()")
                    pg.wait_for_selector("#chats-dlg .recent")
                    pg.click("#chats-dlg .recent-open >> nth=0")
                else:
                    pg.click("#recents-list .recent-open >> nth=0")
                pg.wait_for_selector(".msg.assistant .md-code")
                pg.wait_for_timeout(1200)
                pg.evaluate("document.querySelector('.msg.user').scrollIntoView({block: 'start', behavior: 'instant'})")
                pg.wait_for_timeout(300)

            pg = page_for(1440, 900)
            open_answer(pg, False)
            both(pg, "chat-answer", "desktop", "finished answer")
            pg.context.close()
            pg = page_for(390, 844)
            open_answer(pg, True)
            theme(pg, "dark")
            shot(pg, "chat-answer-phone-dark.png", "finished answer, phone")
            pg.context.close()

            # 2 and 6. a run that is working
            def working(w, h, phone):
                before = {ch["id"] for ch in c.get("/api/chats")[2]["chats"]}
                stub.first_byte_delay = 0.0
                stub.script.clear()
                wait_for(lambda: c.post("/api/chats/new")[0] == 200)
                rd = lambda n: oa_calls((f"r{n}", "read_file", {"path": "src/settings.py"}))
                stub.queue(OPENAI_PATH,
                           oa_calls(("p1", "plan", {"action": "set", "steps": "Read the settings page\nAdd the language picker\nSave the choice\nRun the checks"})),
                           rd(1), oa_calls(("p2", "plan", {"action": "done", "step": 1})),
                           oa_calls(("w1", "write_file", {"path": "src/language.py", "content": BODY})),
                           rd(2), oa_calls(("p3", "plan", {"action": "done", "step": 2})),
                           oa_calls(("w2", "write_file", {"path": "src/picker.py", "content": BODY})),
                           rd(3), rd(4), rd(5), rd(6), rd(7), oa_text("Done."), oa_text("Done."))
                pg = page_for(w, h)
                stub.first_byte_delay = STEP_SECS
                assert c.post("/api/run", {"task": "Add a language picker to the settings page", "stream": True})[0] == 200
                try:
                    pg.wait_for_function("() => { const b = document.querySelector('#sl-files'); return !!b && !b.hidden && /^Files: [1-9]/.test(b.textContent); }", timeout=60000)
                    pg.wait_for_function("() => { const b = document.querySelector('#sl-tokens'); return !!b && !b.hidden && /^Project \\d/.test(b.textContent); }", timeout=10000)
                    pg.wait_for_function("() => /Plan[^0-9]+2[/]4/.test(document.body.innerText)", timeout=60000) if not phone else None
                    pg.wait_for_timeout(500)
                    if not phone:
                        if pg.evaluate("document.body.getAttribute('data-panel')") != "open" and pg.is_visible("#panel-btn"):
                            pg.click("#panel-btn")
                        pg.wait_for_timeout(500)
                    if phone:
                        theme(pg, "dark")
                        shot(pg, "chat-working-phone-dark.png", "working, phone")
                    else:
                        both(pg, "chat-working", "desktop", "working with progress line and plan")
                    LINE = pg.inner_text(".sl-line")
                    SHOTS[f"progress-line-{'phone' if phone else 'desktop'}"] = " ".join(LINE.split())
                finally:
                    stub.first_byte_delay = 0.0
                    c.post("/api/cancel")
                    try:
                        wait_for(lambda: not c.get("/api/state")[2]["running"], 30)
                    except AssertionError:
                        problems.append("the slow run did not stop")
                    time.sleep(STEP_SECS + 1)
                    stub.script.clear()
                    pg.context.close()
                    drop_new_chats(before)
                    for f in ("language.py", "picker.py"):
                        (folders["sample-app"] / "src" / f).unlink(missing_ok=True)

            working(1440, 900, False)
            working(390, 844, True)

            # 4. speed and context: the right panel with a speed, the context meter and its breakdown; the phone bottom line
            def speed_run(w, h, phone):
                before = {ch["id"] for ch in c.get("/api/chats")[2]["chats"]}
                stub.first_byte_delay = 0.0
                stub.script.clear()
                wait_for(lambda: c.post("/api/chats/new")[0] == 200)
                rd = lambda n: rich(oa_calls((f"s{n}", "read_file", {"path": "src/settings.py"})), 19500 + 700 * n)
                stub.queue(OPENAI_PATH,
                           rich(oa_calls(("p1", "plan", {"action": "set", "steps": "Read the settings page\nAdd the language picker\nSave the choice\nRun the checks"})), 19500),
                           rd(1), rich(oa_calls(("p2", "plan", {"action": "done", "step": 1})), 21000),
                           rich(oa_calls(("w1", "write_file", {"path": "src/language.py", "content": BODY})), 21800),
                           rd(2), rd(3), rd(4), rd(5), rd(6), rd(7), rd(8), rich(oa_text("Done."), 28000), rich(oa_text("Done."), 28000))
                pg = page_for(w, h)
                stub.first_byte_delay = STEP_SECS
                assert c.post("/api/run", {"task": "Add a language picker to the settings page", "stream": True})[0] == 200
                try:
                    pg.wait_for_function("() => document.body.innerText.indexOf('tok' + String.fromCharCode(47) + 's') >= 0 && /Last reply|Writing/.test(document.body.innerText)", timeout=60000)
                    pg.wait_for_function("() => /Step [4-9] of 150/.test(document.body.innerText)", timeout=60000)
                    pg.wait_for_timeout(800)
                    if phone:
                        theme(pg, "dark")
                        shot(pg, "chat-speed-phone-dark.png", "speed on the phone bottom line")
                        SHOTS["speed-line-phone"] = " ".join(pg.inner_text(".sl-line").split())
                    else:
                        if pg.evaluate("document.body.getAttribute('data-panel')") != "open" and pg.is_visible("#panel-btn"):
                            pg.click("#panel-btn")
                        pg.wait_for_selector("#live-meters:visible", timeout=10000)
                        pg.click("#live-meters [data-meter='context']")
                        pg.wait_for_selector("#ctx-panel", timeout=10000)
                        pg.wait_for_timeout(600)
                        SHOTS["speed-panel-text"] = " ".join(pg.inner_text("#live-top").split())[:300]
                        both(pg, "chat-speed", "desktop", "speed and context with breakdown")
                finally:
                    stub.first_byte_delay = 0.0
                    c.post("/api/cancel")
                    try:
                        wait_for(lambda: not c.get("/api/state")[2]["running"], 30)
                    except AssertionError:
                        problems.append("the speed run did not stop")
                    time.sleep(STEP_SECS + 1)
                    stub.script.clear()
                    pg.context.close()
                    drop_new_chats(before)
                    (folders["sample-app"] / "src" / "language.py").unlink(missing_ok=True)

            speed_run(1440, 900, False)
            speed_run(390, 844, True)

            # 5. the Project tokens panel
            pg = page_for(1440, 1150)   # taller, so the whole panel (totals, bars, models, top chats) fits
            open_answer(pg, False)
            pg.click("#sl-tokens")
            pg.wait_for_function("() => { const p = document.querySelector('#ptok-panel'); return !!p && !p.hidden && p.textContent.indexOf('Tokens for') >= 0; }", timeout=10000)
            pg.wait_for_timeout(500)
            SHOTS["project-tokens-text"] = " ".join(pg.inner_text("#ptok-panel").split())[:600]
            both(pg, "project-tokens", "desktop", "Project tokens panel")
            pg.context.close()

            # 3. an approval card: overwriting an existing file waits for Allow / Deny
            stub.first_byte_delay = 0.0
            stub.script.clear()
            before = {ch["id"] for ch in c.get("/api/chats")[2]["chats"]}
            wait_for(lambda: c.post("/api/chats/new")[0] == 200)
            stub.queue(OPENAI_PATH,
                       oa_calls(("c0", "read_file", {"path": "src/settings.py"}), ("w1", "write_file", {"path": "src/settings.py", "content": "THEME = 'dark'\nPAGE_SIZE = 20\n"})),
                       oa_text("Done."), oa_text("Done."))
            pg = page_for(1440, 900)
            assert c.post("/api/run", {"task": "Set the default theme to dark in the settings file", "stream": True})[0] == 200
            try:
                pg.wait_for_selector("button.btn.allow", timeout=30000)
                pg.wait_for_timeout(800)
                both(pg, "approval", "desktop", "approval card")
            finally:
                for q in c.get("/api/state")[2].get("pending_confirms", []) or []:
                    c.post("/api/confirm", {"id": q.get("id"), "approved": False})
                c.post("/api/cancel")
                try:
                    wait_for(lambda: not c.get("/api/state")[2]["running"], 30)
                except AssertionError:
                    problems.append("the approval run did not stop")
                pg.context.close()
                drop_new_chats(before)
    finally:
        try:
            if browser is not None:
                browser.close()
        except Exception:
            pass
        inst.stop()
        stub.stop()
        shutil.rmtree(base, ignore_errors=True)
    print(json.dumps({"problems": problems, "shots": SHOTS, "out": str(out)}, indent=1))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else Path("C:/tg-demo"),
                  float(sys.argv[3]) if len(sys.argv) > 3 else 0.9))
