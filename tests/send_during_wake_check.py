r"""Build 62: does the Send button work while the model is waking? A headless page test (not a unit test).

Run:  .venv/Scripts\python.exe -m tests.send_during_wake_check [--click|--ctrl|--fast] [BASE_DIR]

A stub model server, a throw-away home, and a fake slow engine (the wake lasts WAKE_S seconds), driven through headless Edge
(Playwright), so nothing shows on the desktop. Prints what the page did after the click."""
from __future__ import annotations

import shutil
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from playwright.sync_api import sync_playwright

from trigami.providers import waking
from trigami.share.wake import Wake
from trigami.ui.launch import start_instance

from .stub_server import OPENAI_PATH, StubServer, oa_text
from .ui_harness import Client

WAKE_S = 25.0


def check(mode: str, base: Path, wake_s: float = WAKE_S) -> dict:
    if base.exists():
        shutil.rmtree(base)
    home = base / "home"
    work = base / "work"
    home.mkdir(parents=True)
    work.mkdir(parents=True)
    stub = StubServer().start()
    models = base / "models.toml"
    models.write_text(f'[models.m]\nbase_url = "{stub.url}/v1"\ntool_mode = "native"\nmodel = "stub-model"\nprobe = false\ncontext_window = 32768\nwake_start = ["fake-engine"]\n', encoding="utf-8")
    up = {"t": None}

    def up_now():
        return up["t"] is not None and time.monotonic() >= up["t"]

    def probe():
        return up["t"] is not None and time.monotonic() >= up["t"]

    def spawn(argv):
        up["t"] = time.monotonic() + wake_s
        return SimpleNamespace(poll=lambda: None, terminate=lambda: None)

    wake = Wake(probe, ["fake-engine"], None, idle_s=600, spawn=spawn, poll_s=0.2, wake_timeout_s=120)
    waking.wake_for = lambda entry, **kw: wake  # one slow fake engine for every model
    stub.queue(OPENAI_PATH, oa_text("Hello from the stub."))
    inst = start_instance(models=str(models), model="m", workspace=str(work), home=home, trust_env=False)
    c = Client(inst)
    c.put("/api/ui", {"tour_done": True})
    res: dict = {}
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            pg = browser.new_context(viewport={"width": 1280, "height": 800}).new_page()
            log = []
            pg.on("console", lambda m: log.append(f"console {m.type}: {m.text}"))
            pg.on("pageerror", lambda e: log.append(f"pageerror: {e}"))
            pg.on("request", lambda r: log.append(f"-> {r.method} {r.url.split('/', 3)[-1]}") if "/api/run" in r.url or "/wake" in r.url else None)
            pg.goto(inst.url)
            pg.wait_for_selector("#task-input", timeout=10000)
            pg.wait_for_timeout(500)
            before = pg.locator("#btn-send").bounding_box()
            pg.fill("#task-input", "")
            pg.type("#task-input", "say hello", delay=30)  # real key events: the page asks for a wake
            if mode != "--fast":  # --fast clicks the moment the last key is typed, before the wake text can show
                pg.wait_for_selector("#wake-state:not([hidden])", timeout=8000)
            res["wake_text"] = pg.inner_text("#wake-state")
            print("wake text:", res["wake_text"])
            after = pg.locator("#btn-send").bounding_box()
            print("Send button box before typing %s, with the wake text shown %s" % (before, after))
            t0 = time.monotonic()
            if mode == "--ctrl":
                pg.press("#task-input", "Control+Enter")
            else:
                pg.click("#btn-send")
            pg.wait_for_timeout(2000)
            res["sent_during_wake"] = pg.locator(".msg.user").count() > 0 and pg.input_value("#task-input") == "" and not up_now()
            print("after 3 s: textarea=%r, send disabled=%s, chat log has user msg=%s, wake text=%r" % (
                pg.input_value("#task-input"), pg.is_disabled("#btn-send"), pg.locator(".msg.user").count() > 0, pg.inner_text("#wake-state")))
            pg.wait_for_selector(".msg.user", timeout=60000)
            print("user message shown after %.1f s" % (time.monotonic() - t0))
            pg.wait_for_selector(".msg.assistant", timeout=60000)
            print("assistant replied after %.1f s" % (time.monotonic() - t0))
            res["replied"] = True
            print("\n".join(log))
            browser.close()
    finally:
        inst.server.stop()
        wake.close()
        stub.stop()
        shutil.rmtree(base, ignore_errors=True)
    return res


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a.startswith("--")]
    rest = [a for a in sys.argv[1:] if not a.startswith("--")]
    print(check(args[0] if args else "--click", Path(rest[0] if rest else "C:/tmp/trigami-scratch/b62-b/wake-check")))
