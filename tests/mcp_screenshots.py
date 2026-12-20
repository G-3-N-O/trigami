"""Headless screenshots of Settings > Connections and an MCP approval card (not a unit test).

Run it from the repo:  .venv\\Scripts\\python.exe -m tests.mcp_screenshots OUT_DIR [BASE_DIR]

Everything is local and disposable: a stub model server on 127.0.0.1, the fake MCP server from the
tests (copied outside the workspace), a throw-away config home under BASE_DIR (default
C:\\tg-demo-mcp, deleted at the end), and Edge driven headless through Playwright (channel msedge),
so nothing appears on the desktop and nothing leaves this machine."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from trigami.ui.launch import start_instance

from .stub_server import OPENAI_PATH, StubServer, oa_calls, oa_text

FAKE = Path(__file__).with_name("fake_mcp_server.py")


def shot(pg, out: Path, name: str, selector: str | None = None) -> None:
    pg.wait_for_timeout(400)
    if selector:
        pg.locator(selector).first.screenshot(path=str(out / name))
    else:
        pg.screenshot(path=str(out / name))


def main(out: Path, base: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    if base.exists():
        shutil.rmtree(base)
    home, ws, srv = base / "home", base / "workspace", base / "servers"
    for d in (home, ws, srv / "state"):
        d.mkdir(parents=True)
    script = srv / "fake_mcp_server.py"
    shutil.copy(FAKE, script)
    stub = StubServer().start()
    stub.queue(OPENAI_PATH, oa_calls(("c1", "demo__echo", {"text": "hello from Trigami"})), oa_text("The server echoed it back."))
    models = base / "models.toml"
    models.write_text(f'[models.qwen3-coder]\nbase_url = "{stub.url}/v1"\nmodel = "qwen3-coder"\ntool_mode = "native"\nprobe = false\n'
                      'context_window = 32768\n', encoding="utf-8")
    inst = start_instance(models=str(models), model="qwen3-coder", workspace=str(ws), home=home, trust_env=False)
    problems: list[str] = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            for label, vp in (("desktop", {"width": 1280, "height": 900}), ("phone", {"width": 390, "height": 844})):
                ctx = browser.new_context(viewport=vp, device_scale_factor=1)
                pg = ctx.new_page()
                pg.on("console", lambda m: problems.append(f"{label} console {m.type}: {m.text}") if m.type in ("error", "warning") else None)
                pg.on("pageerror", lambda e: problems.append(f"{label} pageerror: {e}"))
                pg.goto(inst.url)
                pg.wait_for_selector("#nav", timeout=10000)
                pg.evaluate("fetch('/api/ui',{method:'PUT',headers:{'Content-Type':'application/json','X-Trigami-Token':"
                            "document.querySelector('meta[name=sh-token]').content},body:JSON.stringify({tour_done:true})})")
                pg.reload()
                pg.wait_for_selector("#nav", timeout=10000)
                pg.evaluate("location.hash = ''")
                pg.evaluate("document.querySelector('#btn-settings').click()")
                pg.wait_for_selector("#quick-settings", timeout=10000)
                pg.evaluate("window.TrigamiOpenSettings('general')")
                pg.wait_for_selector("#tab-connections", timeout=10000)
                pg.evaluate("document.querySelector('#tab-connections').click()")
                pg.wait_for_selector(".mcp-list", timeout=10000)
                shot(pg, out, f"mcp-1-empty-{label}.png")
                if label == "phone":
                    ctx.close()
                    continue

                pg.click("details[data-setting='connections.add'] > summary")
                pg.click("#mcp-tab-manual")
                pg.fill("#mcp-name", "demo")
                pg.fill("#mcp-cmd", sys.executable)
                pg.fill("#mcp-args", f"{script}\n{srv / 'state'}")
                pg.fill("#mcp-envs", "DEMO_TOKEN")
                shot(pg, out, "mcp-2-add-form-desktop.png")
                pg.click("#mcp-add")
                pg.wait_for_selector("[data-mcp-server='demo']", timeout=10000)
                pg.locator("[data-mcp-server='demo']").scroll_into_view_if_needed()
                shot(pg, out, "mcp-3-needs-approval-desktop.png")

                pg.click("[data-mcp-server='demo'] >> text=Review and approve")
                pg.wait_for_selector("#typed-confirm", timeout=5000)
                shot(pg, out, "mcp-4-approve-dialog-desktop.png")
                pg.fill("#typed-confirm", "run")
                pg.click(".dialog-foot >> text=Approve")
                pg.wait_for_selector("#mcp-on-demo", state="attached", timeout=10000)
                pg.click("label[for='mcp-on-demo']")
                pg.wait_for_selector("[data-mcp-server='demo'] .chip.ok", timeout=10000)
                pg.click("[data-mcp-server='demo'] >> text=Test")
                pg.wait_for_selector("[data-mcp-server='demo'] .mcp-tool", state="attached", timeout=20000)
                pg.click("[data-mcp-server='demo'] details.more > summary")
                pg.locator("[data-mcp-server='demo']").scroll_into_view_if_needed()
                shot(pg, out, "mcp-5-tools-desktop.png")
                shot(pg, out, "mcp-5b-server-card-desktop.png", "[data-mcp-server='demo']")

                pg.evaluate("document.querySelector('#nav .nav-item[data-screen=\"chat\"]').click()")
                pg.wait_for_selector("#task-input", timeout=10000)
                pg.fill("#task-input", "Use the demo server to echo a greeting.")
                pg.click("#btn-send")
                try:
                    pg.wait_for_selector(".confirm", timeout=20000)
                except Exception:
                    shot(pg, out, "mcp-debug-chat.png")
                    print("stub requests:", [(r["path"], (r["body"] or {}).get("stream")) for r in stub.requests])
                    print("left in script:", stub.script)
                    print(pg.evaluate("fetch('/api/state').then(r=>r.text())")[:3000])
                    raise
                shot(pg, out, "mcp-6-tool-approval-desktop.png")
                shot(pg, out, "mcp-6b-approval-card-desktop.png", ".confirm")
                ctx.close()
            browser.close()
    finally:
        inst.stop()
        stub.stop()
        shutil.rmtree(base, ignore_errors=True)
    for p in problems:
        print("PROBLEM:", p)
    print("screenshots written to", out)
    return 1 if problems else 0


if __name__ == "__main__":
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("docs/screenshots")
    base_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("C:/tg-demo-mcp")
    sys.exit(main(out_dir, base_dir))
