"""Headless screenshots of the fallback, worker and safety screens (not a unit test).

Run it from the repo:  .venv\\Scripts\\python.exe -m tests.fallback_screenshots OUT_DIR [BASE_DIR]

Everything is local and disposable: stub model servers on 127.0.0.1, stub `claude` and `codex` programs (the
tests' fake_ai_cli), a throw-away config home under BASE_DIR (deleted at the end), and Edge driven headless
through Playwright (channel msedge), so nothing appears on the desktop and nothing leaves this machine.
It prints every console message and page error it saw, plus any horizontal overflow at phone width."""

from __future__ import annotations

import os
import shutil
import sys
import threading
from pathlib import Path
from unittest import mock

from playwright.sync_api import sync_playwright

from trigami.providers import cli as cli_mod
from trigami.ui.launch import start_instance

from .stub_server import ANTHROPIC_PATH, StubServer, an_text

FAKE = str(Path(__file__).with_name("fake_ai_cli.py"))
TOKEN_JS = "document.querySelector('meta[name=sh-token]').content"


def api(pg, method: str, path: str, body=None):
    return pg.evaluate("([m,p,b]) => fetch(p,{method:m,headers:{'Content-Type':'application/json','X-Trigami-Token':"
                       + TOKEN_JS + "},body:b?JSON.stringify(b):undefined}).then(r=>r.text())", [method, path, body])


def main(out: Path, base: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    if base.exists():
        shutil.rmtree(base)
    home, ws = base / "home", base / "workspace"
    for d in (home, ws):
        d.mkdir(parents=True)
    main_stub, fb_stub = StubServer().start(), StubServer().start()  # the main one has no script: it answers 500 (down)
    models = base / "models.toml"
    models.write_text(
        f'[models.local-main]\nbase_url = "{main_stub.url}/v1"\nmodel = "local-main"\ntool_mode = "native"\nprobe = false\ncontext_window = 32768\n'
        f'[models.claude-api]\nprotocol = "anthropic"\nbase_url = "{fb_stub.url}"\nmodel = "claude-sonnet-5-5"\n'
        'api_key_env = "FAKE_FALLBACK_KEY"\nhosted = true\nprobe = false\ntool_mode = "text"\ncontext_window = 200000\n', encoding="utf-8")
    os.environ["FAKE_FALLBACK_KEY"] = "not-a-real-key"
    os.environ.pop("ANTHROPIC_API_KEY", None)
    patches = [mock.patch.object(cli_mod, "find_program", lambda name: [sys.executable, FAKE]),
               mock.patch.object(cli_mod, "_ENV_KEEP", cli_mod._ENV_KEEP | {"FAKE_CLI_MODE", "FAKE_CLI_KIND"}),
               mock.patch.dict(os.environ, {"FAKE_CLI_MODE": "signedout"})]
    for p in patches:
        p.start()
    inst = start_instance(models=str(models), model="local-main", workspace=str(ws), home=home, trust_env=False)
    problems: list[str] = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            for theme in ("dark", "light"):
                for label, vp in (("desktop", {"width": 1280, "height": 900}), ("phone", {"width": 390, "height": 844})):
                    tag = f"{theme}-{label}"
                    first = tag == "dark-desktop"
                    ctx = browser.new_context(viewport=vp, device_scale_factor=1)
                    pg = ctx.new_page()
                    pg.on("console", lambda m, t=tag: problems.append(f"{t} console {m.type}: {m.text}") if m.type in ("error", "warning") else None)
                    pg.on("pageerror", lambda e, t=tag: problems.append(f"{t} pageerror: {e}"))
                    pg.goto(inst.url)
                    pg.wait_for_selector("#nav", timeout=10000)
                    api(pg, "PUT", "/api/ui", {"tour_done": True, "theme": theme})
                    pg.reload()
                    pg.wait_for_selector("#nav", timeout=10000)

                    def shot(name, selector=None, full=True):
                        pg.wait_for_timeout(350)
                        path = str(out / f"{name}-{tag}.png")
                        if selector:  # a tall viewport so a long panel is not clipped by its scroll area
                            pg.set_viewport_size({"width": vp["width"], "height": 3200})
                            pg.wait_for_timeout(150)
                            pg.locator(selector).first.screenshot(path=path)
                            pg.set_viewport_size(vp)
                        else:
                            pg.screenshot(path=path, full_page=full)
                        sw = pg.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                        if label == "phone" and sw > 0:
                            problems.append(f"{tag} {name}: horizontal overflow of {sw}px")

                    # 1. Settings > Models > Fallback model
                    pg.evaluate("document.querySelector('#nav .nav-item[data-screen=\"models\"]').click()")
                    pg.wait_for_selector("#fallback-panel", timeout=10000)
                    pg.wait_for_timeout(500)
                    shot("1-fallback-models", "#fallback-panel")
                    os.environ["FAKE_CLI_MODE"] = "signedout"
                    pg.click("[data-setting='models.fallback.claude-cli'] >> text=Check")
                    pg.wait_for_selector("[data-setting='models.fallback.claude-cli'] + .hint ol", timeout=10000, state="attached")
                    shot("1a-fallback-check-not-ready", "#fallback-panel")
                    os.environ["FAKE_CLI_MODE"] = "ok"
                    pg.click("[data-setting='models.fallback.claude-cli'] >> text=Check")
                    pg.wait_for_selector("[data-setting='models.fallback.claude-cli'] + .hint .status-ok", timeout=10000, state="attached")
                    if first:  # the Add flow changes the registry, so only the first pass does it
                        pg.click("[data-setting='models.fallback.claude-cli'] >> text=Add")
                        pg.wait_for_selector(".dialog", timeout=5000)
                        shot("1b-fallback-terms-dialog")
                        pg.click(".dialog-foot >> text=I understand, add it")
                        pg.wait_for_selector("[data-setting='models.fallback.claude-cli'] .chip >> text=added", timeout=10000)
                        pg.select_option("#fb-model", "claude-api")
                        pg.fill("#fb-cap", "20")
                        pg.click("#fallback-panel >> text=Save fallback settings")
                        pg.wait_for_timeout(600)
                    shot("1c-fallback-saved", "#fallback-panel")

                    # 2. the ask card in Chat, then the answered-by label
                    if theme == "dark":
                        fb_stub.queue(ANTHROPIC_PATH, an_text("Done: the fallback answered this step."))
                        pg.evaluate("document.querySelector('#nav .nav-item[data-screen=\"chat\"]').click()")
                        pg.wait_for_selector("#task-input", timeout=10000)
                        pg.fill("#task-input", "Say hello.")
                        pg.click("#btn-send")
                        pg.wait_for_selector(".confirm", timeout=20000)
                        shot("2-fallback-ask-card", full=False)
                        pg.click(".confirm .btn.allow")
                        pg.wait_for_selector(".msg.assistant, .message.assistant", timeout=20000)
                        shot("2b-fallback-answered", full=False)
                    # 3. Connections > worker
                    pg.evaluate("document.querySelector('#btn-settings').click()")
                    pg.wait_for_selector("#quick-settings", timeout=10000)
                    pg.evaluate("window.TrigamiOpenSettings('general')")
                    pg.wait_for_selector("#tab-connections", timeout=10000)
                    pg.evaluate("document.querySelector('#tab-connections').click()")
                    pg.wait_for_selector("[data-setting='connections.worker']", timeout=10000)
                    shot("3-worker", "[data-setting='connections.worker']")
                    pg.evaluate("document.querySelector(\"[data-setting='connections.worker'] details.more\").open = true")
                    shot("3b-worker-setup", "[data-setting='connections.worker'] details.more")
                    # 4. Safety
                    pg.evaluate("document.querySelector('#tab-safety').click()")
                    pg.wait_for_selector("[data-setting='safety.braveheart']", timeout=10000)
                    shot("4-safety", full=True)
                    pg.click("[data-setting='safety.braveheart'] >> text=Turn Braveheart on")
                    pg.wait_for_selector(".dialog", timeout=5000)
                    shot("4b-braveheart-dialog")
                    pg.click(".dialog-foot >> text=Turn it on")
                    pg.wait_for_selector("[data-setting='safety.braveheart'] >> text=Turn Braveheart off", timeout=10000)
                    shot("4c-braveheart-on", full=False)
                    if theme == "dark":
                        pg.evaluate("document.querySelector('#nav .nav-item[data-screen=\"chat\"]').click()")
                        threading.Thread(target=lambda: inst.app.broker._ask(
                            "demo", lambda: False, "shell", "python build.py", "Blocked by the sandbox: the command tried to write C:\\Users\\me\\.ssh\\config (read from the command's own output, so it may be wrong). Run this command once without the sandbox? (To stop sandboxing commands, turn the sandbox off in Settings, Safety.)",
                            "sandbox.blocked", False, None), daemon=True).start()
                        pg.wait_for_selector(".confirm", timeout=10000)
                        shot("5-sandbox-blocked-card", full=False)
                        pg.click(".confirm .btn.deny")
                    api(pg, "DELETE", "/api/braveheart")
                    ctx.close()
            browser.close()
    finally:
        inst.stop()
        main_stub.stop()
        fb_stub.stop()
        for p in patches:
            p.stop()
        shutil.rmtree(base, ignore_errors=True)
    for p in problems:
        print("PROBLEM:", p)
    print("done;", len(problems), "problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else Path("C:/tg-demo-fallback")))
