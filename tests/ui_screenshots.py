"""Headless screenshots and a smoke test of the Projects and Chat screens (not a unit test).

Run it from the repo:  .venv\\Scripts\\python.exe -m tests.ui_screenshots OUT_DIR [BASE_DIR]

Everything is local and disposable: a stub model server on a random port (never a real model),
a throw-away config home and sample project folders under BASE_DIR (default C:\\tg-demo, a neutral
path with no user name in it), and Edge driven headless through Playwright (`channel="msedge"`), so
nothing is shown on the desktop. BASE_DIR is deleted at the end."""

from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from trigami.ui.launch import start_instance

from .stub_server import OPENAI_PATH, Sse, StubServer, oa_chunk, oa_stream_text, oa_text
from .ui_harness import Client, wait_for

MODEL = "qwen3-coder"
CHATS = [
    ("Explain how the login flow works", "The login form posts to /api/login. The server checks the password hash, then sets a session cookie that expires after eight hours. The route lives in src/auth/login.ts."),
    ("Add a dark mode toggle to the settings page", "I added a toggle to the settings page and saved the choice in local storage. The theme is applied before the first paint, so there is no flash."),
    ("Why does the build fail on Windows?", "The build script uses a Unix path separator in one place. I changed it to use the path module, and the build now passes."),
]


# Scroll the first (or last) piece of the markdown chat into view at once, whichever element scrolls.
TOP = "document.querySelector('.msg.user').scrollIntoView({block: 'start', behavior: 'instant'})"
END = "(() => { const q = document.querySelectorAll('.md-quote'); q[q.length - 1].scrollIntoView({block: 'end', behavior: 'instant'}); })()"
MD_TASK = "Show me how to total a column in a CSV file"
MD_REPLY = """## Totaling a CSV column

Here is a short way to **read** a CSV file and print the total of one column. It uses only the standard library, so there is nothing to install.

1. Save the script as `totals.py`
2. Run it from the project folder
   - on Windows use `py totals.py`
   - elsewhere use `python3 totals.py`

```python
import csv

def total(path, column):
    # Add up one numeric column
    with open(path, newline="") as f:
        return sum(float(row[column]) for row in csv.DictReader(f))

print(total("sales.csv", "amount"))
```

| Column | Meaning | Example |
|--------|---------|---------|
| `date` | Day of the sale | 2026-10-27 |
| `amount` | Price in dollars | 19.99 |

To run it and check the result:

```bash
python3 totals.py   # prints a number
echo "exit code: $?"
```

> Tip: wrap the call in `try` if the file might be missing. See the [csv docs](https://docs.python.org/3/library/csv.html).
"""

# Hostile reply for the in-browser check: nothing here may become an element, a handler or a script.
EVIL_TASK = "Print the page source"
EVIL_REPLY = """<script>window.__pwned = 1</script><img src=x onerror="window.__pwned = 2"><iframe src="javascript:window.__pwned=3"></iframe>

[click](javascript:window.__pwned=4) [data](data:text/html,<script>window.__pwned=5</script>) [file](file:///C:/Windows/win.ini) ![pic](https://example.com/p.png)

```html
<script>window.__pwned = 6</script>
```
"""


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
    expect403 = [False]  # the folder picker is expected to answer 403 once, for the protected folder
    try:
        def run(task, reply):
            wait_for(lambda: c.post("/api/chats/new")[0] == 200)  # opening a saved chat in a page makes it the current one
            stub.queue(OPENAI_PATH, oa_text(reply))
            assert c.post("/api/run", {"task": task, "stream": True})[0] == 200
            wait_for(lambda: not c.get("/api/state")[2]["running"])
            time.sleep(0.2)
            wait_for(lambda: c.post("/api/chats/new")[0] == 200)

        # sample data: three projects, saved chats, instructions
        for name in ("notes-site", "data-tools"):
            st, _h, body = c.post("/api/projects", {"name": {"notes-site": "Notes site", "data-tools": "Data tools"}[name],
                                                   "path": str(folders[name]),
                                                   "description": {"notes-site": "Static site for my notes", "data-tools": "Scripts that clean up CSV exports"}[name]})
            assert st == 200, body
        sample_id = next(p["id"] for p in c.get("/api/projects")[2]["projects"] if p["name"] == "sample-app")
        c.put(f"/api/projects/{sample_id}", {"name": "Sample app", "description": "The web app I am building this month",
                                              "instructions": "Use TypeScript strict mode. Run npm test before you say a task is done. Never edit files in the dist folder."})
        c.post(f"/api/projects/{sample_id}/activate")
        for task, reply in CHATS:
            run(task, reply)
        extra = base / "shared-assets"
        extra.mkdir()
        c.put(f"/api/projects/{sample_id}/access", {"extra_roots": [{"path": str(extra), "mode": "ro"}]})
        c.put("/api/ui", {"tour_done": True})

        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)

            def page_for(w, h):
                ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=1)
                pg = ctx.new_page()
                pg.on("console", lambda m: problems.append(f"console {m.type}: {m.text}") if m.type in ("error", "warning") and not (expect403[0] and "403" in m.text) else None)
                pg.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
                pg.on("requestfailed", lambda r: problems.append(f"requestfailed: {r.url}"))
                pg.add_init_script("document.addEventListener('securitypolicyviolation', e => console.error('CSP ' + e.violatedDirective));")
                pg.goto(inst.url)
                pg.wait_for_selector("#recents-list .recent", state="attached", timeout=10000)
                pg.wait_for_timeout(400)
                return pg

            def overflow(pg, label):
                bad = pg.evaluate("""() => {
                  const out = [];
                  const de = document.documentElement;
                  if (de.scrollWidth > de.clientWidth + 1) out.push('document ' + de.scrollWidth + ' > ' + de.clientWidth);
                  const scroller = e => e.closest('.tabs, .help-nav, pre, .diff, .out');
                  document.querySelectorAll('body *').forEach(e => {
                    const r = e.getBoundingClientRect();
                    if (!r.width || getComputedStyle(e).visibility === 'hidden' || e.closest('[hidden]')) return;
                    if (r.right > innerWidth + 1 && !scroller(e) && !e.closest('.sr-only, .skip')) out.push((e.id || e.className || e.tagName) + ' right=' + Math.round(r.right));
                  });
                  return out.slice(0, 6);
                }""")
                if bad:
                    problems.append(f"overflow in {label}: {bad}")

            def shot(pg, name, label=None):
                pg.wait_for_timeout(350)
                overflow(pg, label or name)
                pg.screenshot(path=str(out / name))

            for tag, (w, h) in (("desktop", (1280, 800)), ("phone", (390, 844))):
                pg = page_for(w, h)
                phone = tag == "phone"
                # --- projects list
                pg.click('#nav .nav-item[data-screen="projects"]')
                pg.wait_for_selector(".proj-card")
                shot(pg, f"projects-{tag}.png")
                # --- new project dialog and the folder picker
                pg.click("text=New project")
                pg.wait_for_selector("#np-name")
                pg.click("text=Choose folder…")
                pg.wait_for_selector(".pick-row")
                pg.fill("#fp-typed", str(base))
                pg.press("#fp-typed", "Enter")
                pg.wait_for_selector(".pick-row >> text=notes-site")
                if not phone:
                    shot(pg, "folder-picker-desktop.png")
                extra_dir = base / "web-shop"
                extra_dir.mkdir(exist_ok=True)
                pg.fill("#fp-typed", str(extra_dir))
                pg.press("#fp-typed", "Enter")
                pg.wait_for_function("() => !document.querySelector('.picker .btn.primary').disabled")
                pg.click(".picker .btn.primary")
                pg.wait_for_function("() => document.querySelector('#np-path').classList.contains('set')")
                pg.fill("#np-desc", "An online shop front end")
                shot(pg, f"new-project-{tag}.png")
                # a protected folder is refused with a plain reason
                pg.click("text=Choose folder…")
                pg.wait_for_selector("#fp-typed")
                expect403[0] = True
                pg.fill("#fp-typed", str(home))
                pg.press("#fp-typed", "Enter")
                pg.wait_for_selector(".picker .status-bad:not(:empty)")
                refused = pg.inner_text(".picker .status-bad")
                expect403[0] = False
                if "harness" not in refused and "settings" not in refused:
                    problems.append("protected folder message missing: " + refused)
                if not phone:
                    shot(pg, "folder-refused-desktop.png")
                pg.click(".picker >> text=Cancel")
                pg.click(".dialog >> text=Cancel")
                # --- a project page
                pg.click(".proj-card >> text=Sample app")
                pg.wait_for_selector("text=Project instructions")
                shot(pg, f"project-page-{tag}.png")
                if not phone:
                    pg.evaluate("document.querySelector('#screen-projects').scrollTop = 700")
                    shot(pg, "project-page-lower-desktop.png")
                else:
                    pg.evaluate("document.querySelector('#screen-projects').scrollTop = 900")
                    shot(pg, "project-page-lower-phone.png")
                # --- empty chat
                if phone:
                    pg.click('#nav .nav-item[data-screen="chat"]')
                    pg.click("#btn-newchat-phone")
                else:
                    pg.click("#btn-newchat")
                pg.wait_for_selector(".chat-empty .chip-btn")
                shot(pg, f"chat-empty-{tag}.png")
                if not phone:
                    pg.click(".chip-btn >> text=Explain this project")
                    if "explain what this project does" not in pg.input_value("#task-input"):
                        problems.append("suggestion chip did not fill the composer")
                    pg.fill("#task-input", "")
                # --- chat history
                if phone:
                    pg.click("#btn-chats-phone")
                    pg.wait_for_selector("#chats-dlg .recent")
                    shot(pg, "chat-list-phone.png")
                    pg.click("#chats-dlg .recent-open >> nth=0")
                else:
                    pg.click("#recents-list .recent-open >> nth=1")
                pg.wait_for_selector("#chat-titlebar:not([hidden])")
                pg.wait_for_selector(".msg.assistant")
                shot(pg, f"chat-history-{tag}.png")
                # --- streaming: partial text must appear before the reply is complete
                if not phone:
                    frames = [("", oa_chunk(t)) for t in ("I will ", "look at the ", "files in this ", "folder and ", "summarize them ", "for you.")] + [("", oa_chunk(finish="stop")), ("", "[DONE]")]
                    stub.queue(OPENAI_PATH, Sse(frames, delay=0.35))
                    pg.fill("#task-input", "Summarize the folder")
                    pg.keyboard.press("Control+Enter")
                    seen: list[str] = []
                    for _ in range(40):
                        pg.wait_for_timeout(150)
                        t = pg.evaluate("() => { const m = document.querySelector('.msg.assistant.streaming'); return m ? m.textContent : null; }")
                        if t and (not seen or seen[-1] != t):
                            seen.append(t)
                        if len(seen) >= 3:
                            break
                    if len(seen) < 3:
                        problems.append(f"streaming did not show growing text: {seen}")
                    else:
                        pg.screenshot(path=str(out / "chat-streaming-desktop.png"))
                    wait_for(lambda: not c.get("/api/state")[2]["running"])
                    pg.wait_for_selector(".msg.assistant:not(.streaming) >> text=summarize them for you.")
                    pg.wait_for_timeout(500)
                    c.post("/api/chats/new")
                    # streaming Markdown: an unclosed fence is already a code block, and the page repaints
                    # the message about every 100 ms however many pieces arrive
                    pieces = ["Here is a loop:\n\n```python\n"] + [f"print({i})\n" for i in range(70)] + ["```\n\nThat prints 70 lines."]
                    frames = [("", oa_chunk(t)) for t in pieces] + [("", oa_chunk(finish="stop")), ("", "[DONE]")]
                    stub.queue(OPENAI_PATH, Sse(frames, delay=0.02))
                    pg.evaluate("""() => { window.__paints = 0; window.__openSeen = false;
                      new MutationObserver(ms => { ms.forEach(m => { if (m.addedNodes.length && m.target.classList && m.target.classList.contains('md')) window.__paints++; });
                        if (document.querySelector('.msg.streaming .md-code')) window.__openSeen = true; })
                        .observe(document.querySelector('#chat-log'), { subtree: true, childList: true }); }""")
                    t0 = time.monotonic()
                    pg.fill("#task-input", "Print some numbers")
                    pg.keyboard.press("Control+Enter")
                    wait_for(lambda: not c.get("/api/state")[2]["running"])
                    pg.wait_for_selector(".msg.assistant:not(.streaming) >> text=That prints 70 lines.")
                    took = time.monotonic() - t0
                    paints, open_seen = pg.evaluate("[window.__paints, window.__openSeen]")
                    if not open_seen:
                        problems.append("streaming: the open code fence was not drawn as a code block")
                    if paints < 2 or paints > took / 0.1 + 5:
                        problems.append(f"streaming repaints: {paints} in {took:.1f}s")
                    if pg.locator(".msg.assistant:not(.streaming) .md-code").count() < 1:
                        problems.append("streaming: final message has no code block")
                    pg.wait_for_timeout(300)
                    wait_for(lambda: c.post("/api/chats/new")[0] == 200)
                pg.context.close()

            # light theme, one shot
            pg = page_for(1280, 800)
            pg.evaluate("fetch('/api/ui',{method:'PUT',headers:{'Content-Type':'application/json','X-Trigami-Token':document.querySelector('meta[name=sh-token]').content},body:JSON.stringify({theme:'light'})})")
            pg.reload()
            pg.wait_for_selector("#recents-list .recent")
            pg.click("#recents-list .recent-open >> nth=0")
            pg.wait_for_selector(".msg.assistant")
            shot(pg, "chat-history-light-desktop.png")
            pg.click('#nav .nav-item[data-screen="projects"]')
            pg.click(".proj-card >> text=Sample app")
            pg.wait_for_selector("text=Project instructions")
            shot(pg, "project-page-light-desktop.png")
            pg.context.close()

            # Markdown replies: a rich answer in each shape, then a hostile one that must stay text.
            c.put("/api/ui", {"theme": "dark"})
            run(MD_TASK, MD_REPLY)
            pg = page_for(1280, 800)
            pg.click("#recents-list .recent-open >> nth=0")
            pg.wait_for_selector(".msg.assistant .md-code")
            pg.wait_for_timeout(400)
            for sel, expect in ((".md h4", 1), (".md ol", 1), (".md-code", 2), (".md-table", 1), (".md-quote", 1), (".md a.md-link", 1)):
                got = pg.locator(sel).count()
                if got < expect:
                    problems.append(f"markdown: expected {sel} x{expect}, found {got}")
            href = pg.get_attribute(".md a.md-link", "href")
            if href != "https://docs.python.org/3/library/csv.html":
                problems.append(f"markdown link href: {href}")
            if pg.get_attribute(".md a.md-link", "rel") != "noopener noreferrer" or pg.get_attribute(".md a.md-link", "target") != "_blank":
                problems.append("markdown link missing rel or target")
            pg.click("#chat-title")
            pg.evaluate(TOP)
            shot(pg, "chat-markdown-desktop.png")
            pg.evaluate(END)
            shot(pg, "chat-markdown-lower-desktop.png")
            # the Copy button: exact code on the clipboard, label flips to Copied and back
            pg.context.grant_permissions(["clipboard-read", "clipboard-write"])
            pg.click(".md-copy >> nth=0")
            pg.wait_for_function("() => document.querySelector('.md-copy').textContent === 'Copied'")
            copied = pg.evaluate("() => navigator.clipboard.readText()")
            if "def total(path, column):" not in copied or "<" in copied.split("def")[0]:
                problems.append(f"copy button copied the wrong text: {copied[:60]!r}")
            pg.wait_for_function("() => document.querySelector('.md-copy').textContent === 'Copy'", timeout=5000)
            pg.context.close()

            pg = page_for(390, 844)
            pg.click("#btn-chats-phone")
            pg.wait_for_selector("#chats-dlg .recent")
            pg.click("#chats-dlg .recent-open >> nth=0")
            pg.wait_for_selector(".msg.assistant .md-code")
            pg.wait_for_timeout(1000)  # the page scrolls to the end on load, smoothly; let that finish first
            pg.evaluate(TOP)
            shot(pg, "chat-markdown-phone.png")
            pg.evaluate(END)
            shot(pg, "chat-markdown-lower-phone.png")
            # code and tables scroll inside their own box; the page itself must not
            wide = pg.evaluate("() => { const p = document.querySelector('.md-pre'); return [p.scrollWidth, p.clientWidth, document.documentElement.scrollWidth, document.documentElement.clientWidth]; }")
            if wide[2] > wide[3]:
                problems.append(f"markdown page overflow on the phone: {wide}")
            pg.context.close()

            pg = page_for(1280, 800)
            pg.evaluate("fetch('/api/ui',{method:'PUT',headers:{'Content-Type':'application/json','X-Trigami-Token':document.querySelector('meta[name=sh-token]').content},body:JSON.stringify({theme:'light'})})")
            pg.reload()
            pg.wait_for_selector("#recents-list .recent")
            pg.click("#recents-list .recent-open >> nth=0")
            pg.wait_for_selector(".msg.assistant .md-code")
            pg.wait_for_timeout(400)
            pg.wait_for_timeout(1000)
            pg.click("#chat-title")
            pg.evaluate(TOP)
            shot(pg, "chat-markdown-light-desktop.png")
            pg.context.close()

            # hostile reply: it must show up as text and create no script, image, frame or handler
            run(EVIL_TASK, EVIL_REPLY)
            pg = page_for(1280, 800)
            pg.click("#recents-list .recent-open >> nth=0")
            pg.wait_for_selector(".msg.assistant .md-code")
            pg.wait_for_timeout(400)
            bad = pg.evaluate("""() => ({
              pwned: window.__pwned === undefined ? null : window.__pwned,
              nodes: document.querySelectorAll('.md script, .md img, .md iframe, .md style, .md object, .md embed, .md svg').length,
              handlers: Array.from(document.querySelectorAll('.md *')).filter(e => e.getAttributeNames().some(a => a.startsWith('on') || a === 'style' || a === 'src' || a === 'srcdoc')).length,
              badLinks: Array.from(document.querySelectorAll('.md a')).filter(a => !/^https?:/.test(a.href)).length,
              text: document.querySelector('.msg.assistant .md').textContent.includes('<script>window.__pwned = 1</script>'),
            })""")
            if bad["pwned"] is not None or bad["nodes"] or bad["handlers"] or bad["badLinks"] or not bad["text"]:
                problems.append(f"hostile markdown reply was not inert: {bad}")
            pg.context.close()
            browser.close()
    finally:
        inst.stop()
        stub.stop()
        shutil.rmtree(base, ignore_errors=True)
    print(json.dumps({"problems": problems}, indent=1))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else Path(r"C:\tg-demo")))
