"""Headless screenshots of Settings > Safety's Braveheart restriction list and one confirm card with the countdown (not a unit test).

Run:  .venv\\Scripts\\python.exe -m tests.b84_bh_shots OUT_DIR [BASE_DIR]
Local and disposable: a stub model, a throw-away config home, an isolated LOCALAPPDATA, Edge headless through Playwright.
Per width (desktop 1280, phone 375) and theme (dark, light): 1 defaults (groups collapsed), 2 all groups open, 3 "Protect Trigami's
program files" off, 4 Braveheart off, 5 a card with the countdown; plus one phone shot at Text size 120%. Prints layout problems."""

from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path

# This script starts Trigami outside pytest, so it does its own isolation (as tests/site_screenshots.py): never the real
# %LOCALAPPDATA% (Wisdom key folder), never the real ~/.trigami, never the real secret store.
os.environ.setdefault("TRIGAMI_TEST_REAL_LOCALAPPDATA", os.environ.get("LOCALAPPDATA", ""))
_ISOLATED = tempfile.mkdtemp(prefix="trigami-localappdata-")
os.environ["LOCALAPPDATA"] = _ISOLATED
os.environ["TRIGAMI_TEST_MEMORY_STORE"] = "1"
os.environ["TRIGAMI_UPDATE_URL"] = "http://127.0.0.1:9/none"
atexit.register(shutil.rmtree, _ISOLATED, True)

from playwright.sync_api import sync_playwright

from trigami.ui.launch import start_instance

from .stub_server import StubServer
from .ui_harness import Client

MODEL = "qwen3-coder"
WIDTHS = ((1280, 900, "desktop"), (375, 812, "phone"))
THEMES = ("dark", "light")

# Layout check run in the page: anything wider than the page, and any element in the list that overflows its own box sideways.
CHECK = """() => {
  const de = document.documentElement, out = [];
  if (de.scrollWidth > window.innerWidth) out.push('page scrolls sideways: ' + de.scrollWidth + ' > ' + window.innerWidth);
  const root = document.querySelector('.bh-lines');
  if (root) for (const e of root.querySelectorAll('*')) {
    const r = e.getBoundingClientRect();
    if (r.width && (r.right > window.innerWidth + 1 || r.left < -1)) out.push('outside viewport: ' + e.tagName + '.' + e.className + ' ' + Math.round(r.left) + '..' + Math.round(r.right) + ' ' + (e.textContent || '').trim().slice(0, 30));
    if (e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).overflowX !== 'visible') out.push('clipped text: ' + e.tagName + '.' + e.className + ' ' + e.scrollWidth + ' > ' + e.clientWidth);
  }
  return out;
}"""


def main(out: Path, base: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    if base.exists():
        shutil.rmtree(base)
    home = base / "home"
    proj = base / "proj"
    home.mkdir(parents=True)
    proj.mkdir(parents=True)
    stub = StubServer().start()
    models = base / "models.toml"
    models.write_text(f'[models.{MODEL}]\nbase_url = "{stub.url}/v1"\ntool_mode = "native"\nmodel = "stub-model"\nprobe = false\ncontext_window = 32768\n',
                      encoding="utf-8")
    inst = start_instance(models=str(models), model=MODEL, workspace=str(proj), home=home, trust_env=False)
    c = Client(inst)
    problems: list[str] = []
    try:
        c.put("/api/ui", {"tour_done": True, "theme": "dark", "text_size": 1.0})
        c.put("/api/update/settings", {"check": False})
        st, _h, body = c.post("/api/braveheart", {"confirm": True})
        print("braveheart on:", st)
        # this one is shot with the install card asking, so the card shows the wait: the line "Ask before installing software" is on
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)

            def page(w, h, scheme="dark"):
                ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=1)   # fresh storage: groups at their defaults
                pg = ctx.new_page()
                pg.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
                pg.goto(inst.url)
                pg.wait_for_selector("#nav, #sl-tokens, .chat-empty", state="attached", timeout=10000)
                pg.wait_for_timeout(600)
                return pg

            def theme(pg, name):
                pg.evaluate("(n) => document.documentElement.setAttribute('data-theme', n)", name)
                pg.wait_for_timeout(250)

            def open_safety(pg):
                pg.evaluate("window.TrigamiOpenSettings('safety')")
                pg.wait_for_selector(".bh-lines", state="attached", timeout=10000)
                # the Braveheart row is a closed <details> when Braveheart is off: open it as a person would
                pg.evaluate("document.querySelector('.bh-lines').closest('details') && (document.querySelector('.bh-lines').closest('details').open = true)")
                pg.wait_for_selector(".bh-lines", state="visible", timeout=10000)
                pg.wait_for_timeout(400)

            def shot(pg, name, full=True):
                bad = pg.evaluate(CHECK)
                for b in bad:
                    problems.append(f"{name}: {b}")
                # a tall window so the whole list is in one viewport shot (an element shot would drag the sticky top bar into it)
                pg.set_viewport_size({"width": pg.viewport_size["width"], "height": 2400})
                pg.wait_for_timeout(300)
                pg.evaluate("document.querySelector('.bh-lines-wrap').scrollIntoView({block: 'start'})")
                pg.wait_for_timeout(200)
                pg.screenshot(path=str(out / name))
                print("shot", name, "problems:", len(bad))

            def expand_all(pg):
                pg.evaluate("document.querySelectorAll('.bh-group-toggle[aria-expanded=false]').forEach(b => b.click())")
                pg.wait_for_timeout(250)

            def collapse_all(pg):
                pg.evaluate("document.querySelectorAll('.bh-group-toggle[aria-expanded=true]').forEach(b => b.click())")
                pg.wait_for_timeout(250)

            def put_lines(patch):
                st, _h, body = c.put("/api/braveheart/lines", patch)
                assert st == 200, body

            for w, h, label in WIDTHS:
                # (1) defaults, collapsed; (2) all expanded
                c.post("/api/braveheart/lines/defaults", {})
                put_lines({"unanswered": "approve", "wait_s": 60})
                pg = page(w, h)
                open_safety(pg)
                for t in THEMES:
                    theme(pg, t)
                    shot(pg, f"bh-{label}-{t}-1-collapsed.png")
                expand_all(pg)
                for t in THEMES:
                    theme(pg, t)
                    shot(pg, f"bh-{label}-{t}-2-expanded.png")
                pg.context.close()
                # (3) program files protection off: the protections group opens by itself, red banner
                put_lines({"lines": {"protect_program": False}, "confirm": True})
                pg = page(w, h)
                open_safety(pg)
                for t in THEMES:
                    theme(pg, t)
                    shot(pg, f"bh-{label}-{t}-3-protection-off.png")
                    # the banner is in the page header area, so also the top of the screen
                    pg.set_viewport_size({"width": w, "height": h})
                    pg.evaluate("window.scrollTo(0, 0); document.querySelectorAll('*').forEach(e => { if (e.scrollTop) e.scrollTop = 0; })")
                    pg.wait_for_timeout(200)
                    pg.screenshot(path=str(out / f"bh-{label}-{t}-3b-protection-off-top.png"))
                pg.context.close()
                put_lines({"lines": {"protect_program": True}})
                # (4) Braveheart off: the list is grayed
                assert c.delete("/api/braveheart")[0] == 200
                pg = page(w, h)
                open_safety(pg)
                expand_all(pg)
                for t in THEMES:
                    theme(pg, t)
                    shot(pg, f"bh-{label}-{t}-4-braveheart-off.png")
                pg.context.close()
                assert c.post("/api/braveheart", {"confirm": True})[0] == 200
                # (5) a card with the countdown: install card, line on, no answer approves after the wait
                put_lines({"lines": {"ask_installs": True}, "unanswered": "approve", "wait_s": 120})
                res: dict = {}
                th = threading.Thread(target=lambda: res.setdefault("ok", inst.app.broker.ask("b84shot", "install_package", "Install the package requests so the script can run.", "stack.install")), daemon=True)
                th.start()
                for _ in range(100):
                    if c.get("/api/state")[2].get("pending_confirms"):
                        break
                    threading.Event().wait(0.05)
                pend = c.get("/api/state")[2].get("pending_confirms") or []
                print("pending cards:", len(pend), "bh_wait:", pend[0].get("bh_wait") if pend else None)
                pg = page(w, h)
                pg.wait_for_selector("[data-confirm]", timeout=10000)
                pg.wait_for_timeout(1200)
                for t in THEMES:
                    theme(pg, t)
                    pg.evaluate("document.querySelector('[data-confirm]').scrollIntoView({block: 'center'})")
                    pg.wait_for_timeout(200)
                    bad = pg.evaluate(CHECK)
                    for b in bad:
                        problems.append(f"card {label} {t}: {b}")
                    pg.screenshot(path=str(out / f"bh-{label}-{t}-5-card-countdown.png"))
                    pg.query_selector("[data-confirm]").screenshot(path=str(out / f"bh-{label}-{t}-5b-card-only.png"))
                    print("card text:", pg.evaluate("document.querySelector('[data-confirm]').innerText")[:300].replace("\n", " | "))
                pg.context.close()
                pend = c.get("/api/state")[2].get("pending_confirms") or []
                for q in pend:
                    c.post("/api/confirm", {"id": q.get("id"), "approved": False})
                th.join(5)
                put_lines({"lines": {"ask_installs": False}})
            # Text size 120% on the phone: collapsed, expanded, and the card
            c.put("/api/ui", {"text_size": 1.2})
            c.post("/api/braveheart/lines/defaults", {})
            for t in THEMES:
                pg = page(375, 812)
                open_safety(pg)
                theme(pg, t)
                shot(pg, f"bh-phone-{t}-6-text120-collapsed.png")
                expand_all(pg)
                shot(pg, f"bh-phone-{t}-6-text120-expanded.png")
                pg.context.close()
            browser.close()
    finally:
        try:
            inst.stop()
        except Exception:
            pass
        try:
            stub.stop()
        except Exception:
            pass
        shutil.rmtree(base, ignore_errors=True)
    print("PROBLEMS:" if problems else "no layout problems found by the script")
    for p in problems:
        print(" ", p)
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else Path(r"C:\tmp\trigami-scratch\b84\shots_tmp")))
