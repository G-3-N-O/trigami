"""Headless screenshots of the top bar with Braveheart on, at phone and desktop width (not a unit test).

Run:  .venv\\Scripts\\python.exe -m tests.header_shots OUT_DIR [BASE_DIR]
Local and disposable: a stub model, a throw-away config home, Edge headless through Playwright."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from trigami.ui.launch import start_instance

from .stub_server import StubServer
from .ui_harness import Client

MODEL = "qwen3-coder"
DUMP = """() => [...document.querySelectorAll('.topbar > *, .topbar .bh-wrap > *')].map(e => {
  const r = e.getBoundingClientRect(), cs = getComputedStyle(e);
  return {id: e.id, cls: String(e.className), tag: e.tagName, hidden: e.hidden || cs.display === 'none',
          x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height),
          text: (e.textContent || '').trim().slice(0, 30), label: e.getAttribute('aria-label') || e.title || ''};
})"""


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
    try:
        c.put("/api/ui", {"tour_done": True})
        st, _h, body = c.post("/api/braveheart", {"confirm": True})
        print("braveheart on:", st, str(body)[:100])
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            for w, h in ((390, 800), (1400, 900)):
                ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=1)
                pg = ctx.new_page()
                pg.goto(inst.url)
                pg.wait_for_timeout(1500)
                for row in pg.evaluate(DUMP):
                    print(w, row)
                pg.screenshot(path=str(out / f"header-{w}.png"), clip={"x": 0, "y": 0, "width": w, "height": 200})
                ctx.close()
            browser.close()
    finally:
        inst.stop() if hasattr(inst, "stop") else None
        stub.stop() if hasattr(stub, "stop") else None
        shutil.rmtree(base, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else Path(r"C:\tg-demo-header")))
