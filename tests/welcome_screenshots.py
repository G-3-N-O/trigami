r"""Headless screenshots of the first-run checklist, the engine recommendation and the Settings screens (not a unit test).

Run it from the repo:  .venv\Scripts\python.exe -m tests.welcome_screenshots OUT_DIR [BASE_DIR]

Local and disposable like the other screenshot scripts: a stub model server, a throw-away config home under BASE_DIR
(deleted at the end), fake hardware, and Edge driven headless through Playwright. Nothing shows on the desktop."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from trigami.ui.launch import start_instance

from .stub_server import OPENAI_PATH, StubServer, oa_text
from .test_setup import FakeProbes, fixture
from .ui_harness import Client

VIEWPORTS = (("desktop", {"width": 1280, "height": 900}), ("phone", {"width": 390, "height": 844}))


def shot(pg, out: Path, name: str, selector: str | None = None) -> None:
    pg.wait_for_timeout(350)
    (pg.locator(selector).first if selector else pg).screenshot(path=str(out / name))


def start(base: Path, name: str, models_text: str | None, stub: StubServer):
    home, ws = base / name / "home", base / name / "workspace"
    for d in (home, ws):
        d.mkdir(parents=True)
    models = base / name / "models.toml"
    models.write_text(models_text or "", encoding="utf-8")
    inst = start_instance(models=str(models), model="qwen3" if models_text else None, workspace=str(ws), home=home, trust_env=False)
    inst.app.setup_probes = FakeProbes(nvidia=fixture("nvidia_smi_devbox.csv"), win_json=fixture("windows_devbox.json"),
                                       wslconfig=fixture("wslconfig_devbox.txt"))
    inst.app.setup_detect_home = base / "nohome"
    inst.app.setup_env, inst.app.setup_which = {}, (lambda n: None)
    return inst


def main(out: Path, base: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    if base.exists():
        shutil.rmtree(base)
    stub = StubServer().start()
    for _ in range(6):
        stub.queue(OPENAI_PATH, oa_text("Hello."))
    problems: list[str] = []
    one = two = None
    try:
        one = start(base, "fresh", None, stub)
        two = start(base, "added", f'[models.qwen3]\nbase_url = "{stub.url}/v1"\nmodel = "qwen3"\ntool_mode = "text"\ncontext_window = 32768\n', stub)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            for label, vp in VIEWPORTS:
                def page(inst):
                    Client(inst).put("/api/ui", {"tour_done": False})  # the window shows once per config home
                    pg = browser.new_context(viewport=vp, device_scale_factor=1).new_page()
                    pg.on("console", lambda m, lb=label: problems.append(f"{lb} console {m.type}: {m.text}") if m.type in ("error", "warning") else None)
                    pg.on("pageerror", lambda e, lb=label: problems.append(f"{lb} pageerror: {e}"))
                    pg.goto(inst.url)
                    return pg
                # 1: a stranger, no model yet
                pg = page(one)
                pg.wait_for_selector(".dialog .checklist", timeout=10000)
                shot(pg, out, f"first-run-1-welcome-no-model-{label}.png")
                pg.keyboard.press("Escape")
                pg.wait_for_selector(".chat-empty .checklist", timeout=10000)
                shot(pg, out, f"first-run-2-empty-chat-{label}.png")
                pg.click(".chat-empty .check-item[data-step=model] button")
                pg.wait_for_selector(".rec-line", timeout=10000)
                shot(pg, out, f"first-run-3-find-a-model-{label}.png")
                # 2: a model is added; check it, then the checklist is ready
                pg = page(two)
                pg.wait_for_selector(".dialog .check-item[data-state=check]", timeout=10000)
                shot(pg, out, f"first-run-4-welcome-model-added-{label}.png")
                pg.click(".dialog .check-item[data-step=model] button")
                pg.wait_for_selector(".dialog-foot .btn.primary:has-text('Check it')", timeout=10000)
                pg.click(".dialog-foot .btn.primary:has-text('Check it')")
                pg.wait_for_selector(".dialog .check-item[data-step=model][data-state=done]", timeout=15000)
                shot(pg, out, f"first-run-5-welcome-ready-{label}.png")
                pg.wait_for_timeout(3500)  # let the toast fade before the Settings pictures
                # 3: Settings
                pg.keyboard.press("Escape")
                pg.click("#btn-settings")
                pg.wait_for_selector("#quick-settings", timeout=10000)
                pg.evaluate("window.TrigamiOpenSettings('general')")
                pg.wait_for_selector("#tab-general", timeout=10000)
                shot(pg, out, f"settings-1-general-{label}.png")
                pg.click("#tab-safety")
                pg.wait_for_selector("[data-setting='safety.risky']", timeout=10000)
                shot(pg, out, f"settings-2-safety-{label}.png")
                pg.evaluate("document.querySelectorAll('details.more').forEach(d => d.open = true)")
                pg.locator("[data-setting='safety.risky']").scroll_into_view_if_needed()
                shot(pg, out, f"settings-3-safety-risky-{label}.png")
                pg.click("#tab-advanced")
                pg.wait_for_timeout(500)
                pg.evaluate("document.querySelectorAll('details.more').forEach(d => d.open = true)")
                shot(pg, out, f"settings-4-advanced-{label}.png")
            browser.close()
    finally:
        for inst in (one, two):
            if inst is not None:
                inst.stop()
        stub.stop()
        shutil.rmtree(base, ignore_errors=True)
    for p in problems:
        print("PROBLEM", p)
    print("done", "with problems" if problems else "clean")
    return 1 if problems else 0


if __name__ == "__main__":
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("docs/screenshots")
    base_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("C:/tg-demo-welcome")
    sys.exit(main(out_dir, base_dir))
