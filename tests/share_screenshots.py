"""Headless screenshots of the sharing and pairing panels (not a unit test).

Run it from the repo:  .venv\\Scripts\\python.exe -m tests.share_screenshots OUT_DIR [BASE_DIR]

Everything is local and disposable: a stub model server and the share listener on 127.0.0.1 (the one
GUI instance plays both the host and the other computer), a fake secret store, a throw-away config
home under BASE_DIR (default C:\\tg-demo-share, deleted at the end), and Edge driven headless through
Playwright (channel msedge), so nothing appears on the desktop and nothing leaves this machine."""

from __future__ import annotations

import shutil
import socket
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from trigami.share import client
from trigami.ui.launch import start_instance

from .share_harness import CHAT, MODELS, FakeSecrets
from .stub_server import StubServer


def main(out: Path, base: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    if base.exists():
        shutil.rmtree(base)
    home, ws = base / "home", base / "workspace"
    home.mkdir(parents=True)
    ws.mkdir()
    stub = StubServer().start()
    stub.get_json["/v1/models"] = MODELS
    stub.queue("/v1/chat/completions", {**CHAT, "usage": {"prompt_tokens": 14, "completion_tokens": 42}})
    models = base / "models.toml"
    models.write_text(f'[models.qwen3-coder]\nbase_url = "{stub.url}/v1"\nmodel = "qwen3-coder"\nprobe = false\n'
                      'context_window = 32768\n', encoding="utf-8")
    client.use_secret_store(FakeSecrets())
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    inst = start_instance(models=str(models), model="qwen3-coder", workspace=str(ws), home=home, trust_env=False)
    problems: list[str] = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            ctx = browser.new_context(viewport={"width": 1280, "height": 900}, device_scale_factor=1)
            pg = ctx.new_page()
            pg.on("console", lambda m: problems.append(f"console {m.type}: {m.text}") if m.type in ("error", "warning") else None)
            pg.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
            pg.goto(inst.url)
            pg.wait_for_selector("#nav", timeout=10000)
            pg.evaluate("fetch('/api/ui',{method:'PUT',headers:{'Content-Type':'application/json','X-Trigami-Token':"
                        "document.querySelector('meta[name=sh-token]').content},body:JSON.stringify({tour_done:true})})")
            pg.reload()
            pg.wait_for_selector("#nav", timeout=10000)
            pg.click('#nav .nav-item[data-screen="models"]')
            try:
                pg.wait_for_selector("#sh-start", timeout=10000)
            except Exception:
                print(pg.inner_text("#screen-models")[:1500], problems)
                raise
            pg.select_option("#sh-model", "qwen3-coder")
            pg.select_option("#sh-addr", "127.0.0.1")
            pg.fill("#sh-port", str(port))
            pg.fill("#sh-label", "DEVBOX")
            pg.click("#sh-start")
            pg.wait_for_selector("#sh-code", timeout=10000)
            code = pg.inner_text("#sh-code").replace("Pairing code", "").replace(" ", "").strip()
            pg.locator("#share-panel").scroll_into_view_if_needed()
            pg.evaluate("document.querySelector('#share-panel').scrollIntoView({block:'start'})")
            pg.wait_for_timeout(400)
            pg.screenshot(path=str(out / "share-desktop.png"))

            pg.fill("#pr-addr", "127.0.0.1")
            pg.fill("#pr-port", str(port))
            pg.fill("#pr-code", code)
            pg.evaluate("document.querySelector('#pair-panel').scrollIntoView({block:'start'})")
            pg.wait_for_timeout(400)
            pg.screenshot(path=str(out / "pair-desktop.png"))

            pg.click("#pr-go")
            pg.wait_for_selector("text=tokens per second", timeout=20000)
            pg.wait_for_timeout(1500)
            pg.evaluate("window.scrollTo(0, 0)")
            pg.evaluate("document.querySelector('#screen-models').scrollTop = 0")
            pg.wait_for_timeout(400)
            pg.screenshot(path=str(out / "paired-desktop.png"))
            browser.close()
    finally:
        inst.stop()
        stub.stop()
        client.use_secret_store(None)
        shutil.rmtree(base, ignore_errors=True)
    for p in problems:
        print("PROBLEM:", p)
    print("screenshots written to", out)
    return 1 if problems else 0


if __name__ == "__main__":
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("docs/screenshots")
    base_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("C:/tg-demo-share")
    sys.exit(main(out_dir, base_dir))
