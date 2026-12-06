"""Headless screenshots of My rig, the setup wizard, the fit list and the Rig Score screen (not a unit test).

Run it from the repo:  .venv\\Scripts\\python.exe -m tests.setup_screenshots OUT_DIR [BASE_DIR]

Everything is local and disposable: hardware comes from the recorded DEVBOX scan (tests/fixtures/setup)
so the pictures do not depend on the machine they are taken on, a throw-away config home under BASE_DIR
(default C:\\tg-demo-rig, deleted at the end), and Edge driven headless through Playwright, so nothing
appears on the desktop. No model is contacted."""

from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from trigami.rigscore import store
from trigami.ui.launch import start_instance

from .stub_server import StubServer
from .test_setup import FakeProbes, fixture


def shot(pg, out: Path, name: str, selector: str | None = None) -> None:
    pg.wait_for_timeout(500)
    if selector:
        pg.locator(selector).first.screenshot(path=str(out / name))
    else:
        pg.screenshot(path=str(out / name))


def seed_scores(home: Path) -> None:
    """Two Score v2 results from a scripted harness (so the numbers are reproducible) and one old v1 result."""
    from trigami.rigscore import interface as I, longctx, tasks
    from .test_rigscore_v2 import FakeHarness

    def run(rid, t, runs, ctx, factor, fails, jitter=None):
        rig = {"model": "qwen3.8-flash-next", "quant": "IQ3_S", "context": ctx, "engine": "Basalt", "engine_version": "", "reasoning": "none",
               "gpus": [{"name": "NVIDIA GeForce RTX 5060 Ti", "vram_total": 17103536128}] * 2, "ram_total": 68537950208, "memory_gb": 96,
               "hosted": False, "harness": "Trigami 0.1.0 build 1", "sampling": {"temperature": 0, "seed": 20261027, "deterministic": True,
               "tag": "temperature 0, seed 20261027"}, "sampling_tag": "temperature 0, seed 20261027"}
        res = I.run_suite(rig, FakeHarness(factor=factor, fails=fails, jitter=jitter), tasks.TASKS, longctx.RUNGS, runs=runs, clock=lambda: t)
        res.update(id=rid, finished=t, started=t - 1500)
        store.save_result(home, res)
    run("a" * 12, time.time() - 86400, 3, 32768, 1.3, {"t4-bank-ledger", "t4-todo-priority", "t3-lru-cache", "t2-deep-merge", "lc-32k", "lc-64k", "lc-128k"},
        {1: 1.0, 2: 1.08, 3: 0.95})
    run("b" * 12, time.time() - 3600, 1, 65536, 1.7, {"t4-bank-ledger", "t4-todo-priority", "t4-expression-evaluator", "t3-lru-cache", "lc-128k"})
    store.save_result(home, {
        "id": "c" * 12, "score_version": "Score v1 (sample suite)", "suite": "sample-v1", "finished": time.time() - 9 * 86400, "started": 0,
        "total": 688, "sub_scores": {"speed": 760, "agent": 700, "reliability": 790, "context": 1000, "efficiency": None}, "canceled": False,
        "rig": {"model": "qwen3.8-flash-next", "quant": "IQ3_S", "context": 32768, "engine": "Basalt", "gpus": [{"name": "NVIDIA GeForce RTX 5060 Ti"}] * 2},
        "metrics": {"speed": {"decode_tps": 78.4}, "tasks": [], "recall": []}})


def main(out: Path, base: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    if base.exists():
        shutil.rmtree(base)
    home, ws = base / "home", base / "workspace"
    for d in (home, ws):
        d.mkdir(parents=True)
    stub = StubServer().start()  # only here so the registry has a local address; nothing ever calls it
    models = base / "models.toml"
    models.write_text(f'[models.basalt]\nbase_url = "{stub.url}/v1"\nmodel = "qwen3.8-flash-next"\ntool_mode = "text"\n'
                      'context_window = 32768\nreasoning = "budget_tokens"\nengine = "llamacpp"\n', encoding="utf-8")
    inst = start_instance(models=str(models), model="basalt", workspace=str(ws), home=home, trust_env=False)
    inst.app.setup_probes = FakeProbes(nvidia=fixture("nvidia_smi_devbox.csv"), win_json=fixture("windows_devbox.json"),
                                       wslconfig=fixture("wslconfig_devbox.txt"))
    inst.app.setup_detect_home = base / "nohome"
    inst.app.setup_env, inst.app.setup_which = {}, (lambda name: None)
    seed_scores(home)
    problems: list[str] = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            for label, vp in (("desktop", {"width": 1280, "height": 900}), ("phone", {"width": 390, "height": 844})):
                ctx = browser.new_context(viewport=vp, device_scale_factor=1)
                pg = ctx.new_page()
                pg.on("console", lambda m, lb=label: problems.append(f"{lb} console {m.type}: {m.text}") if m.type in ("error", "warning") else None)
                pg.on("pageerror", lambda e, lb=label: problems.append(f"{lb} pageerror: {e}"))
                pg.goto(inst.url)
                pg.wait_for_selector("#nav", timeout=10000)
                pg.evaluate("fetch('/api/ui',{method:'PUT',headers:{'Content-Type':'application/json','X-Trigami-Token':"
                            "document.querySelector('meta[name=sh-token]').content},body:JSON.stringify({tour_done:true})})")
                pg.reload()
                pg.wait_for_selector("#nav", timeout=10000)

                def open_models(view_tab):
                    pg.evaluate("document.querySelector('#nav [data-screen=models]').click()")
                    pg.wait_for_selector("#mtab-rig", timeout=10000)
                    pg.evaluate(f"document.querySelector('#mtab-{view_tab}').click()")

                open_models("rig")
                pg.wait_for_selector(".rig-part", timeout=10000)
                pg.wait_for_selector(".spec", timeout=10000)
                shot(pg, out, f"rig-1-my-rig-{label}.png")
                pg.click(".rig-part.head")
                pg.wait_for_selector(".fit-card", timeout=10000)
                shot(pg, out, f"rig-2-model-picker-{label}.png")
                if label == "desktop":
                    pg.fill("#ctx-slider", "6")
                    pg.evaluate("document.querySelector('#ctx-slider').dispatchEvent(new Event('input'))")
                    pg.wait_for_timeout(700)
                    shot(pg, out, "rig-3-fit-list-long-context-desktop.png", ".dialog")
                    pg.fill("#ctx-slider", "3")
                    pg.evaluate("document.querySelector('#ctx-slider').dispatchEvent(new Event('input'))")
                    pg.wait_for_timeout(700)
                pg.keyboard.press("Escape")
                pg.click(".rig-part.heart")
                pg.wait_for_selector(".fit-card.engine", timeout=10000)
                shot(pg, out, f"rig-4-engine-picker-{label}.png")
                pg.keyboard.press("Escape")

                open_models("find")
                pg.wait_for_selector(".fit-card[data-model]", timeout=10000)
                shot(pg, out, f"rig-5-wizard-{label}.png")
                pg.locator(".fit-card[data-model='qwen3.8-flash-next-basalt'][data-quant='IQ3_S'] button", has_text="What to download").click()
                pg.wait_for_selector(".dl-kv", timeout=10000)
                pg.click("text=I'll download it myself")
                shot(pg, out, f"rig-6-download-plan-{label}.png")
                pg.keyboard.press("Escape")
                pg.locator(".fit-card[data-model='qwen3-8b'] button", has_text="Register this model").click()
                pg.wait_for_selector(".dialog.narrow", timeout=10000)
                shot(pg, out, f"rig-7-register-confirm-{label}.png")
                pg.keyboard.press("Escape")

                open_models("score")
                pg.wait_for_selector(".score-hero", timeout=10000)
                shot(pg, out, f"rig-8-rig-score-{label}.png")
                if label == "desktop":
                    shot(pg, out, "rig-9-rig-score-result-desktop.png", ".score-card")
                else:
                    pg.evaluate("document.querySelector('.score-hero').scrollIntoView({block: 'center'})")
                    shot(pg, out, "rig-9-rig-score-result-phone.png")
                    pg.evaluate("document.querySelector('.class-box').scrollIntoView({block: 'start'})")
                    shot(pg, out, "rig-9b-rig-score-class-phone.png")
                    pg.evaluate("document.querySelector('.hist').scrollIntoView({block: 'start'})")
                    shot(pg, out, "rig-9c-rig-score-history-phone.png")
                if label == "desktop":
                    pg.locator(".hist-row input[type=checkbox]").nth(0).check()
                    pg.locator(".hist-row input[type=checkbox]").nth(1).check()
                    pg.click("text=Compare the two selected")
                    pg.wait_for_selector(".cmp-table", timeout=10000)
                    shot(pg, out, "rig-10-rig-score-compare-desktop.png", ".compare")
                pg.evaluate("window.scrollTo(0, 0); document.querySelector('.btn.primary') && document.querySelector('.btn.primary').scrollIntoView({block: 'start'})")
                pg.locator("button", has_text="Score this rig").first.click()
                pg.wait_for_selector(".dialog", timeout=10000)
                shot(pg, out, f"rig-11-rig-score-confirm-{label}.png", ".dialog")
                pg.keyboard.press("Escape")
                ctx.close()
            browser.close()
    finally:
        inst.stop()
        stub.stop()
        shutil.rmtree(base, ignore_errors=True)
    if problems:
        print("PROBLEMS:\n" + "\n".join(problems))
        return 1
    print("ok:", ", ".join(sorted(p.name for p in out.glob("rig-*.png"))))
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(Path(args[0]), Path(args[1]) if len(args) > 1 else Path(r"C:\tg-demo-rig")))
