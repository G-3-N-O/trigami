"""Headless phone pictures of a long scripted run with the plan open (build 89, item 248 j: the plan header). Not a unit test.

Run it from the repo:  .venv\\Scripts\\python.exe -m tests.b89_phone_shots OUT_DIR PREFIX [dark] [BASE_DIR]

Stub model, throw-away home and LOCALAPPDATA under BASE_DIR, Edge headless through Playwright. Shots at 390x844 and 412x915 (phone),
Text size 95%, 100% and 120%, plus a desktop 1366x768 shot of the files line under the plan step."""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

BASE = Path(sys.argv[4]) if len(sys.argv) > 4 else Path(r"C:\tmp\trigami-scratch\b89\phone\demo")
REAL_ENV = dict(os.environ)   # Edge itself needs the real profile variables; only this process (the app under test) is isolated
os.environ["LOCALAPPDATA"] = str(BASE / "localappdata")  # never the real Wisdom key folder
os.environ["HOME"] = os.environ["USERPROFILE"] = str(BASE / "home")
(BASE / "localappdata").mkdir(parents=True, exist_ok=True)

from playwright.sync_api import sync_playwright  # noqa: E402

from trigami.ui.launch import start_instance  # noqa: E402

from .stub_server import OPENAI_PATH, StubServer, oa_calls, oa_text  # noqa: E402
from .ui_harness import Client, wait_for  # noqa: E402

STEPS = ("Lay down package skeleton: errors, tokens, values (typing/comparison), storage pager, record codecs\n"
         "Implement B-tree (insert/search/scan/delete + rebalance) and write tests, run them\n"
         "Implement catalog, table/index storage, transactions, database engine\n"
         "Implement SQL parser and relational executor (joins, groups, subqueries)\n"
         "Write CLI shell + speed test\n"
         "Write grade.py random query generator; iterate until >=98% pass\n"
         "Write REPORT.md")

# What the page must satisfy: nothing draws over the bottom nav, the files line sits clear of the plan items, no sideways scroll.
CHECK_JS = """() => {
  const out = [];
  const vis = e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e); return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const nav = document.querySelector('#nav');
  const nr = nav && vis(nav) ? nav.getBoundingClientRect() : null;
  const texty = Array.from(document.querySelectorAll('.screen:not([hidden]) .statusline *, .screen:not([hidden]) .plan-simple *, .screen:not([hidden]) .composer *')).filter(e => vis(e) && e.children.length === 0 && e.textContent.trim());
  const box = document.querySelector('#plan-simple') && document.querySelector('#plan-simple').getBoundingClientRect();
  if (nr && nr.top > 200) for (const e of texty) { const r = e.getBoundingClientRect(); if (box && e.closest('.plan-simple') && (r.bottom > box.bottom || r.top < box.top)) continue; if (r.bottom > nr.top + 1 && r.top < nr.bottom - 1) out.push('over the nav: ' + e.textContent.trim().slice(0, 40)); }
  const items = Array.from(document.querySelectorAll('.plan-simple li')).filter(vis);
  items.forEach((li, i) => {
    const b = li.querySelector('.live-files-line'); if (!b || !vis(b)) return;
    const br = b.getBoundingClientRect();
    for (const n of Array.from(li.childNodes).filter(n => n !== b)) { const rg = document.createRange(); rg.selectNodeContents(n); for (const r of rg.getClientRects()) {
      if (r.width > 0 && r.right > br.left + 1 && r.left < br.right - 1 && r.bottom > br.top + 1 && r.top < br.bottom - 1) out.push('files line overlaps its step text'); } }
    const nxt = items[i + 1]; if (nxt && nxt.getBoundingClientRect().top < br.bottom - 1) out.push('files line overlaps the next step');
  });
  /* build 89: one plan header, the not-ticked note whole, the header in view, the active step marked, the compaction note whole */
  const fold = document.querySelector('.plan-fold'); const box2 = document.querySelector('#plan-simple');
  if (fold && box2 && vis(box2)) {
    const heads = Array.from(document.querySelectorAll('#plan-simple .plan-fold-line, #plan-simple .plan-head')).filter(vis);
    if (heads.length !== 1) out.push('plan header shows ' + heads.length + ' times (want 1)');
    const sm = document.querySelector('#plan-simple .plan-fold-line');
    if (sm && vis(sm)) {
      if (sm.scrollWidth > sm.clientWidth + 1 || sm.scrollHeight > sm.clientHeight + 1) out.push('plan header is cut off');
      const sr = sm.getBoundingClientRect(), br2 = box2.getBoundingClientRect();
      if (sr.top < br2.top - 1 || sr.bottom > br2.bottom + 1) out.push('plan header is scrolled out of view');
      if (!/not ticked/.test(sm.textContent)) out.push('no not-ticked note');
    }
    const cur = document.querySelector('#plan-simple li.current');
    if (cur) { const cs = getComputedStyle(cur); if (cs.backgroundColor === 'rgba(0, 0, 0, 0)' && parseInt(cs.fontWeight, 10) < 600) out.push('active step has no highlight'); }
    else out.push('no active step');
  }
  const cns = document.querySelectorAll('.msg.compaction-note'); const cn = cns[cns.length - 1]; const log = document.querySelector('.screen:not([hidden]) .chat-log');
  if (cn && log && vis(cn)) { const a = cn.getBoundingClientRect(), b = log.getBoundingClientRect(); if (a.top < b.top - 1 || a.bottom > b.bottom + 1) out.push('compaction note is clipped'); if (cn.scrollWidth > cn.clientWidth + 1) out.push('compaction note is cut off sideways'); }
  const W = document.documentElement.clientWidth;
  if (document.documentElement.scrollWidth - W > 1) out.push('scrolls sideways');
  return out;
}"""


KEEP_ES = "(() => { const E = window.EventSource; window.EventSource = function (u, o) { const e = new E(u, o); window.__es = e; return e; }; window.EventSource.prototype = E.prototype; })()"
FAKE_SPEED = """() => { const send = (kind, data) => window.__es.dispatchEvent(new MessageEvent('agent', {data: JSON.stringify({kind, data})}));
  send('timing', {decode_tok_s: 146, decode_tok_s_approx: true}); send('model', {text: ''}); send('context_pct', {pct: 41, window: 32768}); }"""

FAKE_FOCUS = """() => { const send = (kind, data) => window.__es.dispatchEvent(new MessageEvent('agent', {data: JSON.stringify({kind, data})}));
  send('plan_focus', {active: 4}); send('compaction', {}); }"""


def main(out: Path, prefix: str, dark: bool) -> int:
    out.mkdir(parents=True, exist_ok=True)
    if BASE.exists():
        shutil.rmtree(BASE, ignore_errors=True)
    home, ws = BASE / "home", BASE / "ws"
    (ws / "pkg").mkdir(parents=True)
    home.mkdir(parents=True, exist_ok=True)
    (BASE / "localappdata").mkdir(parents=True, exist_ok=True)
    stub = StubServer().start()
    models = BASE / "models.toml"
    models.write_text(f'[models.qwen3-coder]\nbase_url = "{stub.url}/v1"\ntool_mode = "native"\nmodel = "stub"\nprobe = false\ncontext_window = 32768\n', encoding="utf-8")
    inst = start_instance(models=str(models), model="qwen3-coder", workspace=str(ws), home=home, trust_env=False)
    c = Client(inst)
    problems: list[str] = []
    browser = None
    try:
        c.put("/api/ui", {"tour_done": True})
        wait_for(lambda: c.post("/api/chats/new")[0] == 200)
        def wr(i):
            return oa_calls((f"w{i}", "write_file", {"path": f"pkg/mod{i}.py", "content": "def f():\n    return 1\n" * (400 + 200 * i)}))
        replies = [oa_text("ok"),   # the first model request is not the run's own (a quick pre-check takes it)
                   oa_calls(("p1", "plan", {"action": "set", "steps": STEPS})), wr(0), wr(1), wr(2),
                   oa_calls(("d1", "plan", {"action": "done", "steps": "1,2"})), wr(3), wr(4), wr(5)]
        replies += [oa_text("Working.")] * 4
        stub.queue(OPENAI_PATH, *replies)
        stub.first_byte_delay = 0.0
        assert c.post("/api/run", {"task": "build the database", "stream": True, "max_steps": 14})[0] == 200
        wait_for(lambda: (c.get("/api/state")[2].get("progress") or {}).get("step", 0) >= 7, 90)
        stub.first_byte_delay = 600.0   # the run now waits on the model, like a long run between replies
        time.sleep(1.5)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True, env=REAL_ENV)
            for (w, h) in ((390, 844), (412, 915), (412, 610), (1366, 768)):
                for ts in ((1.0, 0.95, 1.2) if w < 1000 else (1.0,)):
                    c.put("/api/ui", {"text_size": ts})
                    ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=2 if w < 1000 else 1,
                                              is_mobile=w < 1000, has_touch=w < 1000, color_scheme="dark" if dark else "light")
                    ctx.add_init_script(KEEP_ES)
                    pg = ctx.new_page()
                    pg.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
                    pg.goto(inst.url)
                    pg.wait_for_selector("#nav", timeout=15000)
                    try:
                        pg.wait_for_function("() => { const b = document.querySelector('.plan-simple li .live-files-line'); return !!b && !b.hidden; }", timeout=20000)
                    except Exception:
                        problems.append(f"{w}x{h} ts{ts}: no files line in the plan")
                    pg.evaluate(FAKE_SPEED)
                    pg.evaluate(FAKE_FOCUS)   # the page measured "Last reply about 146 tok/s" while the run worked
                    if w < 1000:
                        pg.click(".plan-fold-line")   # the plan sheet open, as on the owner's phone
                    pg.wait_for_timeout(1500)
                    tag = f"{w}x{h}_t{int(ts * 100)}"
                    found = pg.evaluate(CHECK_JS)
                    if found:
                        problems.append(f"{tag}: {sorted(set(found))}")
                    pg.screenshot(path=str(out / f"{prefix}_{tag}.png"))
                    if w >= 1000:
                        pg.click("#panel-btn")
                        pg.wait_for_timeout(600)
                        pg.screenshot(path=str(out / f"{prefix}_{tag}_panel.png"))
                    ctx.close()
    finally:
        stub.first_byte_delay = 0.0
        try:
            c.post("/api/cancel")
        except Exception:
            pass
        try:
            if browser is not None:
                browser.close()
        except Exception:
            pass
        inst.stop()
        stub.stop()
    print(json.dumps({"problems": problems}, indent=1))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), sys.argv[2], len(sys.argv) > 3 and sys.argv[3] == "dark"))
