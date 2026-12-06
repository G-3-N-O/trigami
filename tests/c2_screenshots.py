"""Headless check of the clean layout's steps and panels (build 69, C2). Not a unit test.

Run it from the repo:  python -m tests.c2_screenshots OUT_DIR BASE_DIR

A stub model server on 127.0.0.1, a throw-away config home under BASE_DIR (TRIGAMI_TEST_MEMORY_STORE=1), and Edge driven
headless through Playwright, so nothing appears on the desktop. It prints every console error and the checks it made."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

os.environ["TRIGAMI_TEST_MEMORY_STORE"] = "1"

from playwright.sync_api import sync_playwright

from trigami.ui.launch import start_instance

from .stub_server import OPENAI_PATH, StubServer, oa_calls, oa_text

TOKEN_JS = "document.querySelector('meta[name=sh-token]').content"


def api(pg, method, path, body=None):
    return pg.evaluate("([m,p,b]) => fetch(p,{method:m,headers:{'Content-Type':'application/json','X-Trigami-Token':"
                       + TOKEN_JS + "},body:b?JSON.stringify(b):undefined}).then(r=>r.text())", [method, path, body])


def main(out: Path, base: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    if base.exists():
        shutil.rmtree(base)
    home, ws = base / "home", base / "workspace"
    for d in (home, ws):
        d.mkdir(parents=True)
    (ws / "CLAUDE.md").write_text("Project notes for the check.\n", encoding="utf-8")
    (ws / "a.txt").write_text("hello\n", encoding="utf-8")
    stub = StubServer().start()
    models = base / "models.toml"
    models.write_text(f'[models.local-main]\nbase_url = "{stub.url}/v1"\nmodel = "local-main"\ntool_mode = "native"\nprobe = false\ncontext_window = 32768\n',
                      encoding="utf-8")
    inst = start_instance(models=str(models), model="local-main", workspace=str(ws), home=home, trust_env=False)
    problems: list[str] = []
    checks: list[str] = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            for label, vp in (("desktop", {"width": 1366, "height": 768}), ("phone", {"width": 390, "height": 844})):
                ctx = browser.new_context(viewport=vp, device_scale_factor=1)
                pg = ctx.new_page()
                pg.on("console", lambda m, t=label: problems.append(f"{t} console {m.type}: {m.text}") if m.type in ("error", "warning") else None)
                pg.on("pageerror", lambda e, t=label: problems.append(f"{t} pageerror: {e}"))
                pg.goto(inst.url)
                pg.wait_for_selector("#nav", timeout=10000)
                api(pg, "PUT", "/api/ui", {"tour_done": True})
                pg.reload()
                pg.wait_for_selector("#nav", timeout=10000)

                def shot(name):
                    pg.wait_for_timeout(300)
                    pg.screenshot(path=str(out / f"{name}-{label}.png"))

                def check(what, ok):
                    checks.append(f"{label}: {what}: {'ok' if ok else 'FAILED'}")
                    if not ok:
                        problems.append(f"{label}: {what} failed")

                check("clean layout is the default", pg.evaluate("document.body.dataset.layout") == "clean")
                check("panel closed by default", pg.evaluate("getComputedStyle(document.querySelector('#live')).display") == "none")
                shot("1-empty-closed")
                # a plain run: the card names the project notes that were read
                for _ in range(3):
                    stub.queue(OPENAI_PATH, oa_text("Hello. Nothing to do."))
                pg.fill("#task-input", "Say hello.")
                pg.click("#btn-send")
                pg.wait_for_selector(".runcard", timeout=40000)
                pg.wait_for_timeout(300)
                # The run itself reads no instruction file in this scratch folder (the guard skips it), so the saved card is
                # given the fact on its way back from the server, then the chat is opened again: the page must show the line.
                def add_notes(route):
                    resp = route.fetch()
                    data = resp.json()
                    for t in data.get("turns", []):
                        if isinstance(t.get("card"), dict):
                            t["card"]["project_notes"] = ["AGENTS.md", "CLAUDE.md"]
                    route.fulfill(response=resp, json=data)
                pg.route("**/api/chats/*", add_notes)
                pg.reload()
                pg.wait_for_selector(".runcard", timeout=15000)
                pg.wait_for_timeout(300)
                notes = pg.locator(".rc-notes")
                check("run card names the project notes", notes.count() >= 1 and "CLAUDE.md" in notes.first.inner_text())
                shot("1b-card-notes")
                pg.unroute("**/api/chats/*")
                stub.script.clear()
                pg.evaluate("document.querySelectorAll('.runcard').forEach(n => n.remove())")
                # a run with steps
                stub.queue(OPENAI_PATH, oa_calls(("c1", "shell", {"command": "echo one"})), oa_calls(("c2", "shell", {"command": "exit 3"})),
                           oa_text("All done."), oa_text("All done."), oa_text("All done."))
                pg.fill("#task-input", "Run two commands.")
                pg.click("#btn-send")
                for _ in range(60):   # allow any "may I?" question, then wait for the card
                    if pg.locator(".runcard").count():
                        break
                    if pg.locator(".confirm .btn.allow").count():
                        pg.click(".confirm .btn.allow")
                    pg.wait_for_timeout(500)
                pg.wait_for_selector(".runcard", timeout=5000)
                pg.wait_for_timeout(400)
                groups = pg.locator(".steps-group")
                if groups.count() == 0:
                    problems.append(f"{label}: no step group; chat log is: " + pg.evaluate("document.querySelector('#chat-log').innerText")[:600])
                    pg.screenshot(path=str(out / f"debug-{label}.png"))
                    break
                check("steps are collapsed group lines", groups.count() >= 1 and pg.evaluate("[...document.querySelectorAll('.steps-group')].every(g => !g.open)"))
                summary = groups.last.locator("summary").inner_text()
                checks.append(f"{label}: group line reads: {summary!r}")
                check("group line starts with Ran", summary.startswith("Ran "))
                check("the group's steps are hidden until it is opened", not pg.locator(".steps-group .toolline").last.is_visible())
                shot("2-run-collapsed")
                groups.last.locator("summary").click()
                check("clicking the line shows the steps", pg.locator(".steps-group .toolline").last.is_visible())
                shot("3-run-expanded")
                groups.last.locator("summary").click()
                ratio = pg.evaluate("document.querySelector('#chat-log').getBoundingClientRect().height / window.innerHeight")
                checks.append(f"{label}: conversation height with panel closed: {ratio:.2f} of the screen")
                if label == "phone":
                    check("conversation keeps at least 60 percent of the height", ratio >= 0.6)
                # panel: one click opens, one closes, remembered
                pg.evaluate("document.querySelector('#panel-btn').click()")
                pg.wait_for_timeout(200)
                check("panel opens with one click", pg.evaluate("getComputedStyle(document.querySelector('#live')).display") == "flex")
                heads = pg.evaluate("[...document.querySelectorAll('.psec-btn')].map(b => b.textContent.trim())")
                check("headings in order", heads == ["Speed and context", "Plan", "Steps", "Next run", "Tools", "Tuning"])
                order = pg.evaluate("[...document.querySelectorAll('#live .psec')].sort((a,b) => getComputedStyle(a).order - getComputedStyle(b).order).map(s => s.dataset.sec)")
                check("shown order is Plan, Steps, Speed, Next run, Tools, Tuning", order == ["plan", "steps", "speed", "next", "tools", "tuning"])
                shot("4-panel-open")
                pg.evaluate("document.querySelector('.psec[data-sec=\"steps\"] .psec-btn').click()")
                check("a heading folds", pg.evaluate("document.querySelector('#psec-steps').hidden") is True)
                pg.evaluate("document.querySelector('.psec[data-sec=\"tools\"] .psec-btn').click()")
                pg.wait_for_timeout(200)
                shot("5-panel-folded-tools-open")
                if label == "desktop":
                    pg.reload()
                    pg.wait_for_selector("#nav", timeout=10000)
                    check("open panel is remembered after a reload", pg.evaluate("document.body.dataset.panel") == "open")
                    check("a folded heading is remembered", pg.evaluate("document.querySelector('#psec-steps').hidden") is True)
                    pg.evaluate("document.querySelector('#panel-btn').click()")
                    check("panel closes with one click", pg.evaluate("getComputedStyle(document.querySelector('#live')).display") == "none")
                else:
                    check("phone: the panel is a full-height sheet", pg.evaluate("(() => { const r = document.querySelector('#live').getBoundingClientRect(); return r.height >= window.innerHeight - 1 && r.width >= window.innerWidth - 1; })()"))
                    check("phone: the close button is visible", pg.locator("#panel-close").is_visible())
                    pg.click("#panel-close")
                    pg.wait_for_timeout(200)
                    check("phone: close returns to the conversation", pg.evaluate("getComputedStyle(document.querySelector('#live')).display") == "none")
                    sw = pg.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                    check("phone: no horizontal overflow", sw <= 0)
                # the models screen: Add a local server
                pg.evaluate("document.querySelector('#nav .nav-item[data-screen=\"models\"]') && document.querySelector('#nav .nav-item[data-screen=\"models\"]').click()") if label == "desktop" else pg.evaluate("window.location.hash = ''")
                if label == "desktop":
                    pg.wait_for_selector("#fallback-panel", timeout=10000)
                    pg.click("text=Add a local server")
                    check("local server steps are numbered", pg.locator(".fb-local-steps li").count() >= 3)
                    pg.screenshot(path=str(out / "6-local-server-desktop.png"), full_page=True)
                    pg.click("text=Add LM Studio (local server)")
                    pg.wait_for_selector("#mf-base_url", timeout=5000)
                    check("the form is filled with the usual address", pg.input_value("#mf-base_url") == "http://127.0.0.1:1234/v1")
                ctx.close()
            browser.close()
    finally:
        inst.stop()
        stub.stop()
        shutil.rmtree(base, ignore_errors=True)
    for c in checks:
        print(c)
    for p in problems:
        print("PROBLEM:", p)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
