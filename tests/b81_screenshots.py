"""Headless screenshots of the project tokens chip and panel (build 81, 1.18.0). Not a unit test.

Run it from the repo:  .venv\\Scripts\\python.exe -m tests.b81_screenshots [OUT_DIR] [BASE_DIR]

The last part (live_files_shots) drives slow scripted runs and captures the one progress line (Step N of M, Files, speed, Context, Project
tokens), the files line under the open plan step, its open list, the quiet state and the near-limit color (1.18.0) at 360x780 and 1366x768
with Text size 120%, in the Clean layout and the Classic header. Shots with the prefix h- are the progress line, g- the Steps panel.

Defaults: OUT_DIR C:\\tmp\\trigami-scratch\\b81\\shots, BASE_DIR C:\\tmp\\trigami-scratch\\b81\\demo. Everything is local and disposable, like
tests/ui_screenshots.py: a stub model server on a random port (never a real model), a throw-away config home and sample project
folders under BASE_DIR, and Edge driven headless through Playwright, so nothing is shown on the desktop. The demo config home's
usage-ledger.jsonl is seeded with records for the demo project. BASE_DIR is deleted at the end; the browser, the UI instance and
the stub server are closed in a finally block. On every phone shot the page must not scroll sideways."""

from __future__ import annotations

import json
import re
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright

from trigami import usage
from trigami.ui.launch import start_instance

from .stub_server import OPENAI_PATH, StubServer, oa_calls, oa_text
from .ui_harness import Client, wait_for

MODEL = "qwen3-coder"
PROJECT = "Sample app"
CHATS = [
    ("Explain how the login flow works", "The login form posts to /api/login. The server checks the password hash, then sets a session cookie."),
    ("Add a dark mode toggle to the settings page", "I added a toggle to the settings page and saved the choice in local storage."),
]


def _ts(days_ago: float = 0.0) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat(timespec="seconds")


def seed_ledger(home: Path, chat_ids: list[str]) -> None:
    """Records for the demo project: main steps, a review, a summary, a Wisdom review, a Claude fallback call, a manager record
    and run records tying two runs to real demo chats (a third points at a chat that is gone)."""
    def call(run, days, pt, ct, cached, purpose="", model=MODEL, cloud=False, fb=False, est=False):
        rec = {"t": "call", "ts": _ts(days), "run": run, "job": run, "model": model, "cloud": cloud, "fb": fb, "caller": "Trigami",
               "project": PROJECT, "pt": pt, "ct": ct, "cached": cached, "est": est, "secs": 3.2}
        if purpose:
            rec["purpose"] = purpose
        usage.append(home, rec)

    def run_rec(run, days, chat):
        rec = {"t": "run", "ts": _ts(days), "run": run, "job": run, "caller": "Trigami", "project": PROJECT, "model": MODEL, "status": "done",
               "steps": 6, "secs": 41.0, "retries": 0, "rungs": {}, "fbs": 0}
        if chat:
            rec["chat"] = chat
        usage.append(home, rec)

    # today: the first chat
    for i in range(4):
        call("r-demo-1", 0.01 * i, 82000 + i * 9000, 1800 + i * 200, 60000 + i * 8000)
    call("r-demo-1", 0.02, 12000, 700, 0, purpose="review")
    call("r-demo-1", 0.02, 9000, 500, 0, purpose="summary")
    call("r-demo-1", 0.03, 15000, 900, 0, purpose="wisdom")
    call("r-demo-1", 0.03, 21000, 1100, 0, model="claude-sonnet-5-5", cloud=True, fb=True)
    run_rec("r-demo-1", 0.0, chat_ids[0])
    # three days ago: the second chat, with an estimated count
    for i in range(3):
        call("r-demo-2", 3, 64000 + i * 7000, 1500, 40000, est=(i == 2))
    call("r-demo-2", 3, 8000, 400, 0, purpose="skill_draft")
    run_rec("r-demo-2", 3, chat_ids[1])
    # twenty days ago: a chat that has since been deleted, and a manager record
    for i in range(5):
        call("r-demo-3", 20, 70000 + i * 5000, 1700, 52000)
    run_rec("r-demo-3", 20, "chat-that-is-gone")
    usage.append(home, {"t": "manager", "ts": _ts(20), "job": "r-demo-3", "run": "r-demo-3", "caller": "Claude Code", "project": PROJECT,
                        "model": "claude-opus-5-5", "mout": 900, "min": 2600, "est": True})
    usage.reset_project_cache()


# ---- the progress line and the live files (build 81, 1.18.0) --------------------------------------------------------------------
STEP_SECS = 5.0   # each model reply waits this long, so the run stays open while the shots are taken
SKEW_JS = "(() => { const o = Date.now.bind(Date); window.__skew = 0; Date.now = () => o() + window.__skew; })()"

# Where the progress line is, per layout: its parts in order (Step, Files, speed and Context, Project tokens) and the box they sit in.
LINE = {"clean": {"box": ".sl-line", "step": "#sl-step", "files": "#sl-files", "meters": "#sl-meters", "tokens": "#sl-tokens"},
        "classic": {"box": ".chat-pline", "step": "#chat-step", "files": "#chat-files", "meters": "#chat-meters", "tokens": "#chat-tokens"}}

LINE_INFO: dict = {}   # what the shots measured: how many lines the progress line took, per shot (printed at the end)


def live_files_shots(browser, inst, c, stub, out: Path, problems: list, project: Path) -> None:
    """Two slow scripted runs per window size (360x780 and 1366x768, Text size 120%).

    Run 1 has a plan and a file that grows (a few KB, then 15 KB more). Shots: the progress line during the run (Step, Files, Context, Project
    tokens in one line), the files line under the open plan step in the Steps panel, the open list, and the "No file changes for N min" state
    (the page clock is moved forward). Run 2 has a step limit of 5 and only reads, so the count reaches the margin: the count turns to the
    warning color (clean layout, then the Classic header). The page must not scroll sideways, every part must sit inside the window, and the
    dots must sit between the parts that are there and nowhere else."""
    body1 = "def run():\n    return 1\n" * 120
    body2 = "def more():\n    return 2\n" * 560

    def sideways(pg, label):
        sw, iw = pg.evaluate("[document.documentElement.scrollWidth, window.innerWidth]")
        if sw > iw:
            problems.append(f"{label}: scrollWidth {sw} > innerWidth {iw}")
        return iw

    def check_line(pg, tag, label, layout):
        """The parts that show are inside the window, in the order Step, Files, speed/Context, Project; the dots follow the visible parts;
        returns the text of the line and how many lines it took."""
        sel = LINE[layout]
        iw = sideways(pg, f"{tag} {label}")
        info = pg.evaluate("""(sel) => {
            const box = document.querySelector(sel.box);
            const parts = Array.from(box.children).filter(e => e.classList.contains('pl-part') && !e.hidden && e.getBoundingClientRect().width > 0);
            const mids = parts.map(e => { const b = e.getBoundingClientRect(); return (b.top + b.bottom) / 2; }).sort((a, b) => a - b);
            let rows = 0, last = -1e9; mids.forEach(m => { if (m - last > 8) rows++; last = m; });   // a pill and a text part on one row differ by a few pixels
            return { ids: parts.map(e => e.id), more: parts.map(e => e.classList.contains('pl-more')),
                     rects: parts.map(e => { const b = e.getBoundingClientRect(); return [Math.round(b.left), Math.round(b.right)]; }),
                     text: parts.map(e => e.innerText.replace(/\\s+/g, ' ').trim()).join(' | '), rows: rows, boxRight: Math.round(box.getBoundingClientRect().right) };
        }""", sel)
        want = [sel["step"][1:], sel["files"][1:], sel["meters"][1:], sel["tokens"][1:]]
        order = [want.index(i) for i in info["ids"] if i in want]
        if order != sorted(order):
            problems.append(f"{tag} {label}: parts out of order: {info['ids']}")
        if info["more"] and (not all(info["more"][:-1]) or info["more"][-1]):
            problems.append(f"{tag} {label}: dots are wrong for the parts shown {info['ids']}: {info['more']}")
        for (left, right), pid in zip(info["rects"], info["ids"]):
            if left < -1 or right > iw + 1:
                problems.append(f"{tag} {label}: {pid} is outside the window: {left}..{right} of {iw}")
        LINE_INFO[f"{tag}-{layout}-{label}"] = {"lines": info["rows"], "text": info["text"]}
        return info

    def start(pg, replies, max_steps=None):
        stub.first_byte_delay = 0.0
        stub.script.clear()
        wait_for(lambda: c.post("/api/chats/new")[0] == 200)
        stub.queue(OPENAI_PATH, *replies)
        stub.first_byte_delay = STEP_SECS
        pg.wait_for_timeout(300)
        body = {"task": "write the executor", "stream": True}
        if max_steps:
            body["max_steps"] = max_steps
        assert c.post("/api/run", body)[0] == 200

    def stop(pg, tag):
        stub.first_byte_delay = 0.0
        c.post("/api/cancel")
        try:
            wait_for(lambda: not c.get("/api/state")[2]["running"], 30)
        except AssertionError:
            problems.append(f"{tag}: the slow run did not stop")
        time.sleep(STEP_SECS + 1)   # a model call the stub is still sleeping on would otherwise take the next pass's first reply
        stub.script.clear()
        pg.wait_for_timeout(600)

    for tag, (w, h) in (("phone", (360, 780)), ("desktop", (1366, 768))):
        st, _h, resp = c.put("/api/ui", {"text_size": 1.2})
        assert st == 200, resp
        shutil.rmtree(project / "pkg", ignore_errors=True)
        ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=1)
        ctx.add_init_script(SKEW_JS)
        pg = ctx.new_page()
        pg.on("console", lambda m: problems.append(f"console {m.type}: {m.text}") if m.type in ("error", "warning") else None)
        pg.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
        pg.goto(inst.url)
        pg.wait_for_selector("#recents-list .recent", state="attached", timeout=10000)
        L = LINE["clean"]
        # ---- run 1: files grow
        start(pg, [oa_calls(("p1", "plan", {"action": "set", "steps": "write the executor\nrun the checks"})),
                   oa_calls(("w1", "write_file", {"path": "pkg/executor.py", "content": body1})),
                   oa_calls(("w2", "write_file", {"path": "pkg/executor.py", "content": body2, "append": True})),
                   oa_calls(("w3", "write_file", {"path": "pkg/notes.md", "content": "# Notes\n" * 30})),
                   oa_text("Done."), oa_text("Done."), oa_text("Done.")])
        try:
            pg.wait_for_function("(s) => { const b = document.querySelector(s); return !!b && !b.hidden && /^Files: [2-9]( changed| ·)/.test(b.textContent); }",
                                 arg=L["files"], timeout=90000)
            pg.wait_for_timeout(700)
            step = pg.text_content(L["step"] + " .pl-step-t")
            if not step.startswith("Step ") or " of 150" not in step:
                problems.append(f"{tag} step text: {step!r}")
            if not pg.get_attribute(L["step"], "title"):
                problems.append(f"{tag}: the step part has no tooltip")
            sr = pg.evaluate("(s) => document.querySelector(s + ' .sr-only').textContent", L["step"])
            if not (sr.startswith("Step ") and "the run's current limit" in sr):
                problems.append(f"{tag} screen reader text: {sr!r}")
            if pg.evaluate("(s) => !!document.querySelector(s).closest('[aria-live]')", L["step"]):
                problems.append(f"{tag}: the step count sits in a live region")
            line = pg.inner_text(L["files"])
            if not (line.startswith("Files: ") and " changed, " in line and " KB" in line):
                problems.append(f"{tag} live line: {line!r}")
            info = check_line(pg, tag, "progress", "clean")
            for pid in ("sl-step", "sl-files", "sl-tokens"):
                if pid not in info["ids"]:
                    problems.append(f"{tag} progress line has no {pid}: {info['ids']}")
            if pg.is_visible("#live-files-line"):
                problems.append(f"{tag}: the old files line under the Steps toggle is back")
            pg.screenshot(path=str(out / f"h-{tag}-120-progress-line.png"))
            pg.screenshot(path=str(out / f"h-{tag}-120-progress-bottom.png"), clip={"x": 0, "y": max(0, h - 230), "width": w, "height": 230})
            # the Steps panel: the files line under the open plan step
            if pg.evaluate("document.body.getAttribute('data-panel')") != "open":   # the steps panel is closed by default on a phone
                pg.click("#panel-btn")
            pg.wait_for_selector("#live:visible", timeout=5000)
            pg.wait_for_function("() => { const b = document.querySelector('#plan-adv li.current .live-files-line'); return !!b && !b.hidden; }", timeout=10000)
            pg.wait_for_timeout(300)
            plan_line = pg.inner_text("#plan-adv li.current .live-files-line")
            now_line = pg.inner_text(L["files"])
            if not plan_line.startswith("Files: ") or not now_line.startswith("Files: "):
                problems.append(f"{tag} line under the open plan step: {plan_line!r} (progress line says {now_line!r})")
            sideways(pg, f"{tag} live line")
            box = pg.evaluate("() => { const b = document.querySelector('#plan-adv li.current .live-files-line').getBoundingClientRect(); return [b.left, b.right]; }")
            iw = pg.evaluate("window.innerWidth")
            if box[0] < -1 or box[1] > iw + 1:
                problems.append(f"{tag} line under the plan step outside the window: {box}")
            pg.screenshot(path=str(out / f"g-{tag}-120-live-line.png"))
            pg.click("#plan-adv li.current .live-files-line")
            pg.wait_for_function("() => { const p = document.querySelector('#files-panel'); return !!p && !p.hidden && p.hasAttribute('data-live') && p.querySelectorAll('[data-file]').length >= 2; }",
                                 timeout=10000)
            pg.wait_for_timeout(300)
            text = pg.inner_text("#files-panel")
            for want in ("pkg/executor.py", "pkg/notes.md", "lines", "new"):
                if want not in text:
                    problems.append(f"{tag} live list has no {want!r}: {text[:200]!r}")
            sideways(pg, f"{tag} live list")
            pg.screenshot(path=str(out / f"g-{tag}-120-live-list.png"))
            pg.evaluate("window.__skew = 6 * 60 * 1000 + 5000")   # nothing changed on disk for six minutes, by the page clock
            pg.wait_for_function("(s) => /No (file )?changes for [3-9] min/.test(document.querySelector(s).textContent)", arg=L["files"], timeout=8000)
            pg.wait_for_timeout(300)
            quiet = pg.inner_text(L["files"])
            if not re.search(r"No (file )?changes for 6 min", quiet):
                problems.append(f"{tag} quiet line: {quiet!r}")
            if not pg.evaluate("(s) => document.querySelector(s).classList.contains('quiet')", L["files"]):
                problems.append(f"{tag}: the quiet line is not in the warning color")
            sideways(pg, f"{tag} quiet line")
            pg.screenshot(path=str(out / f"g-{tag}-120-live-quiet.png"))
            if pg.evaluate("document.body.getAttribute('data-panel')") == "open" and pg.is_visible("#panel-close"):
                pg.click("#panel-close")   # back to the chat screen, where the line is
                pg.wait_for_timeout(300)
            check_line(pg, tag, "quiet", "clean")
            pg.screenshot(path=str(out / f"h-{tag}-120-progress-quiet.png"))
            pg.screenshot(path=str(out / f"h-{tag}-120-progress-quiet-bottom.png"), clip={"x": 0, "y": max(0, h - 230), "width": w, "height": 230})
            # a page opened in the middle of the run: the step and the files line at once
            pg2 = ctx.new_page()
            pg2.on("pageerror", lambda e: problems.append(f"pageerror (second page): {e}"))
            pg2.goto(inst.url)
            try:
                pg2.wait_for_function("(a) => { const s = document.querySelector(a[0]), f = document.querySelector(a[1]); return !!s && !s.hidden && !!f && !f.hidden && /^Files: /.test(f.textContent); }",
                                      arg=[L["step"], L["files"]], timeout=10000)
                pg2.wait_for_timeout(300)
                LINE_INFO[f"{tag}-clean-opened-mid-run"] = {"text": pg2.inner_text(L["step"]) + " | " + pg2.inner_text(L["files"])}
            except Exception:
                problems.append(f"{tag}: a page opened in the middle of the run did not show the step and the files line")
            finally:
                pg2.close()
        finally:
            stop(pg, tag)
        for sel in (L["step"], L["files"]):
            if pg.is_visible(sel):
                problems.append(f"{tag}: {sel} is still showing after the run ended")
        check_line(pg, tag, "after", "clean")
        # ---- run 2: a step limit of 5 and only reads: the count reaches the margin
        start(pg, [oa_calls((f"r{n}", "read_file", {"path": f"missing{n}.txt"})) for n in range(1, 9)], max_steps=5)
        try:
            try:
                pg.wait_for_function("(s) => { const b = document.querySelector(s); return !!b && !b.hidden && /^Step [1-5] of 5$/.test(b.querySelector('.pl-step-t').textContent); }", arg=L["step"], timeout=30000)
            except Exception:
                problems.append(f"{tag}: no step count in the second run; state {c.get('/api/state')[2].get('progress')} running {c.get('/api/state')[2].get('running')} last {str(c.get('/api/state')[2].get('last_run'))[:400]}; "
                                f"page says {pg.evaluate('(s) => [document.querySelector(s).hidden, document.querySelector(s).textContent, document.body.dataset.running]', L['step'])}")
                print("DIAG", problems, flush=True)
                raise
            pg.wait_for_function("(s) => document.querySelector(s).classList.contains('near')", arg=L["step"], timeout=60000)
            pg.wait_for_timeout(300)
            near = pg.text_content(L["step"] + " .pl-step-t")
            color = pg.evaluate("(s) => getComputedStyle(document.querySelector(s)).color", L["step"])
            plain = pg.evaluate("(s) => getComputedStyle(document.querySelector(s).parentElement).color", L["step"])
            if color == plain:
                problems.append(f"{tag} near-limit color is the same as the plain text: {color}")
            if not (near == "Step 4 of 5" or near == "Step 5 of 5"):
                problems.append(f"{tag} near-limit text: {near!r}")
            sr = pg.evaluate("(s) => document.querySelector(s + ' .sr-only').textContent", L["step"])
            if "The limit is close." not in sr:
                problems.append(f"{tag} near-limit screen reader text: {sr!r}")
            check_line(pg, tag, "near-limit", "clean")
            pg.screenshot(path=str(out / f"h-{tag}-120-near-limit.png"))
            pg.screenshot(path=str(out / f"h-{tag}-120-near-limit-bottom.png"), clip={"x": 0, "y": max(0, h - 230), "width": w, "height": 230})
            # the same run in the Classic layout: the row in the chat header
            pg.evaluate("document.body.setAttribute('data-layout', 'classic')")
            pg.wait_for_function("(s) => { const b = document.querySelector(s); return !!b && b.getBoundingClientRect().width > 0; }", arg=LINE["classic"]["step"], timeout=10000)
            pg.wait_for_timeout(300)
            check_line(pg, tag, "near-limit", "classic")
            pg.screenshot(path=str(out / f"h-{tag}-120-classic-near-limit.png"))
            pg.evaluate("document.body.setAttribute('data-layout', 'clean')")
        finally:
            stop(pg, tag)
        ctx.close()
        shutil.rmtree(project / "pkg", ignore_errors=True)
    c.put("/api/ui", {"text_size": 1.0})


def main(out: Path, base: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    if base.exists():
        shutil.rmtree(base)
    home = base / "home"
    folders = {n: base / n for n in ("sample-app", "notes-site", "data-tools")}
    home.mkdir(parents=True)
    for name, p in folders.items():
        (p / "src").mkdir(parents=True)
        (p / "README.md").write_text(f"# {name}\n", encoding="utf-8")
    stub = StubServer().start()
    models = base / "models.toml"
    models.write_text(f'[models.{MODEL}]\nbase_url = "{stub.url}/v1"\ntool_mode = "native"\nmodel = "stub-model"\nprobe = false\ncontext_window = 32768\n',
                      encoding="utf-8")
    inst = start_instance(models=str(models), model=MODEL, workspace=str(folders["sample-app"]), home=home, trust_env=False)
    c = Client(inst)
    problems: list[str] = []
    browser = None
    try:
        def run(task, reply):
            wait_for(lambda: c.post("/api/chats/new")[0] == 200)
            stub.queue(OPENAI_PATH, oa_text(reply))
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
        for task, reply in CHATS:
            run(task, reply)
        c.put("/api/ui", {"tour_done": True})
        chat_ids = [ch["id"] for ch in c.get("/api/chats")[2]["chats"]][:2]
        assert len(chat_ids) == 2, chat_ids
        seed_ledger(home, chat_ids)

        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)

            def page_for(w, h):
                ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=1)
                pg = ctx.new_page()
                pg.on("console", lambda m: problems.append(f"console {m.type}: {m.text}") if m.type in ("error", "warning") else None)
                pg.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
                pg.on("requestfailed", lambda r: problems.append(f"requestfailed: {r.url}"))
                pg.goto(inst.url)
                pg.wait_for_selector("#recents-list .recent", state="attached", timeout=10000)
                pg.wait_for_timeout(400)
                return pg

            def set_text_size(v):
                st, _h, body = c.put("/api/ui", {"text_size": v})
                assert st == 200, body

            def no_sideways(pg, label, chip=None):
                """The page must not scroll sideways, and the chip must sit inside the window."""
                sw, iw = pg.evaluate("[document.documentElement.scrollWidth, window.innerWidth]")
                if sw > iw:
                    problems.append(f"{label}: scrollWidth {sw} > innerWidth {iw}")
                if chip:
                    r = pg.evaluate("(sel) => { const e = document.querySelector(sel); if (!e) return null; const b = e.getBoundingClientRect(); return [b.left, b.right, b.width]; }", chip)
                    if not r or r[2] <= 0 or r[0] < -1 or r[1] > iw + 1:
                        problems.append(f"{label}: chip {chip} is outside the window: {r}")

            def wait_chip(pg, sel):
                pg.wait_for_function("(sel) => { const e = document.querySelector(sel); return !!e && !e.hidden && /^Project \\d/.test(e.textContent); }", arg=sel, timeout=10000)

            def bottom(pg, name, h, w, height=170):
                pg.wait_for_timeout(300)
                pg.screenshot(path=str(out / name), clip={"x": 0, "y": max(0, h - height), "width": w, "height": height})

            def open_panel(pg, sel):
                pg.click(sel)
                pg.wait_for_function("() => { const p = document.querySelector('#ptok-panel'); return !!p && !p.hidden && p.textContent.indexOf('Tokens for') >= 0; }", timeout=10000)
                pg.wait_for_timeout(300)

            def check_panel(pg, label):
                text = pg.inner_text("#ptok-panel")
                for want in ("Tokens for " + PROJECT, "What they were used for", "By model", "Top chats", "Open full usage", "Deleted chat", "(estimate)"):
                    if want not in text:
                        problems.append(f"{label}: panel text has no {want!r}")
                if pg.get_attribute("#ptok-panel", "role") != "dialog":
                    problems.append(f"{label}: panel is not a dialog")

            # --- 360 x 780 phone, Clean layout (the default)
            set_text_size(1.0)
            pg = page_for(360, 780)
            wait_chip(pg, "#sl-tokens")
            chip = pg.inner_text("#sl-tokens")
            if not chip.startswith("Project ") or not chip.endswith(" tokens"):
                problems.append(f"chip text: {chip!r}")
            no_sideways(pg, "phone chat", "#sl-tokens")
            bottom(pg, "a-phone-chat-bottom-line.png", 780, 360)
            pg.screenshot(path=str(out / "a-phone-chat-full.png"))
            open_panel(pg, "#sl-tokens")
            check_panel(pg, "phone panel")
            no_sideways(pg, "phone panel")
            pg.screenshot(path=str(out / "b-phone-panel-open.png"))
            pg.click('.ptok-tab[data-range="today"]')
            pg.wait_for_timeout(200)
            pg.screenshot(path=str(out / "b-phone-panel-today.png"))
            pg.keyboard.press("Escape")
            pg.wait_for_function("() => document.querySelector('#ptok-panel').hidden")
            # the Projects screen on the phone
            pg.click('#nav .nav-item[data-screen="projects"]')
            pg.wait_for_selector(".proj-card")
            pg.wait_for_timeout(400)
            if pg.locator(".proj-card .proj-tokens").count() < 1:
                problems.append("projects screen: no token chip on the Sample app card")
            no_sideways(pg, "phone projects")
            pg.screenshot(path=str(out / "e-phone-projects.png"))
            pg.context.close()

            # --- 1366 x 768 desktop, Text size 120%
            set_text_size(1.2)
            pg = page_for(1366, 768)
            wait_chip(pg, "#sl-tokens")
            no_sideways(pg, "desktop 120% chat", "#sl-tokens")
            bottom(pg, "c-desktop-120-bottom-line.png", 768, 1366)
            pg.screenshot(path=str(out / "c-desktop-120-chat.png"))
            open_panel(pg, "#sl-tokens")
            check_panel(pg, "desktop panel")
            pg.screenshot(path=str(out / "d-desktop-120-panel-open.png"))
            # the Context meter and this panel close each other; Open full usage goes to the Activity screen grouped by project
            pg.click('.ptok-open')
            pg.wait_for_selector("#screen-activity:not([hidden]) .usage-card", timeout=10000)
            pg.wait_for_timeout(500)
            if pg.locator('#screen-activity .usage-tabs [aria-selected="true"]').all_inner_texts() != ["This month", "Project"]:
                problems.append("Open full usage: not on This month, grouped by Project: "
                                + str(pg.locator('#screen-activity .usage-tabs [aria-selected="true"]').all_inner_texts()))
            pg.screenshot(path=str(out / "d-desktop-120-open-full-usage.png"))
            pg.click('#nav .nav-item[data-screen="projects"]')
            pg.wait_for_selector(".proj-card .proj-tokens")
            pg.wait_for_timeout(300)
            pg.screenshot(path=str(out / "e-desktop-projects.png"))
            # Classic layout: the chip is in the chat header
            pg.click('#nav .nav-item[data-screen="chat"]')
            pg.evaluate("document.body.setAttribute('data-layout', 'classic')")
            wait_chip(pg, "#chat-tokens")
            pg.wait_for_timeout(300)
            no_sideways(pg, "desktop classic", "#chat-tokens")
            pg.screenshot(path=str(out / "f-desktop-classic-chat.png"))
            pg.context.close()

            # --- Classic layout on the phone
            set_text_size(1.2)
            pg = page_for(360, 780)
            pg.evaluate("document.body.setAttribute('data-layout', 'classic')")
            wait_chip(pg, "#chat-tokens")
            pg.wait_for_timeout(300)
            no_sideways(pg, "phone classic 120%", "#chat-tokens")
            pg.screenshot(path=str(out / "f-phone-classic-chat.png"))
            pg.context.close()

            # --- phone, Text size 120%: the bottom line wraps instead of overflowing
            pg = page_for(360, 780)
            wait_chip(pg, "#sl-tokens")
            no_sideways(pg, "phone 120% chat", "#sl-tokens")
            bottom(pg, "a-phone-120-bottom-line.png", 780, 360, 200)
            open_panel(pg, "#sl-tokens")
            no_sideways(pg, "phone 120% panel")
            pg.screenshot(path=str(out / "b-phone-120-panel-open.png"))
            pg.context.close()
            live_files_shots(browser, inst, c, stub, out, problems, folders["sample-app"])
    finally:
        try:
            if browser is not None:
                browser.close()
        except Exception:
            pass
        inst.stop()
        stub.stop()
        shutil.rmtree(base, ignore_errors=True)
    print(json.dumps({"problems": problems, "shots": str(out), "progress_line": LINE_INFO}, indent=1))
    return 1 if problems else 0


if __name__ == "__main__":
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(r"C:\tmp\trigami-scratch\b81\shots")
    base_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(r"C:\tmp\trigami-scratch\b81\demo")
    sys.exit(main(out_dir, base_dir))
