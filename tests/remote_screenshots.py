"""Headless screenshots of Machines > Network machines and a remote approval card (not a unit test).

Run it from the repo:  .venv\\Scripts\\python.exe -m tests.remote_screenshots OUT_DIR [BASE_DIR]

Everything is local and disposable: a stub model server and a fake SSH server on 127.0.0.1, a throw-away
config home under BASE_DIR (default C:\\tg-demo-remote, deleted at the end), and Edge driven headless
through Playwright (channel msedge), so nothing appears on the desktop and nothing leaves this
machine. Needs `pip install playwright` and `pip install asyncssh` (the `test` extra)."""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

from trigami.remote.manager import RemoteManager
from trigami.ui.launch import start_instance

from .ssh_fixture import FakeMachine, make_client_key
from .stub_server import OPENAI_PATH, StubServer, oa_calls, oa_text
from .test_remote_ssh import MemorySecrets

OVERFLOW_JS = """() => {
  const out = [];
  const W = document.documentElement.clientWidth;
  if (document.documentElement.scrollWidth - W > 1) out.push('document scrolls sideways by ' + (document.documentElement.scrollWidth - W));
  for (const el of document.querySelectorAll('.screen:not([hidden]) *')) {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    if (r.right > W + 1 && !el.closest('pre, .tabs, .diff, .out')) out.push((el.className || el.tagName) + ' ends at ' + Math.round(r.right) + ' of ' + W);
  }
  return out.slice(0, 8);
}"""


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
    home, ws, keys = base / "home", base / "workspace", base / "keys"
    for d in (home, ws, keys):
        d.mkdir(parents=True)
    key = keys / "id_ed25519_demo"
    machine = FakeMachine(authorized_key=make_client_key(key)).start()
    stub = StubServer().start()
    stub.queue(OPENAI_PATH, oa_calls(("c1", "remote_run", {"host": "sandbox", "command": "hostname"})), oa_text("It is FAKEHOST."))
    models = base / "models.toml"
    models.write_text(f'[models.qwen3-coder]\nbase_url = "{stub.url}/v1"\nmodel = "qwen3-coder"\ntool_mode = "native"\nprobe = false\n'
                      'context_window = 32768\n', encoding="utf-8")
    inst = start_instance(models=str(models), model="qwen3-coder", workspace=str(ws), home=home, trust_env=False)
    inst.app._remote = RemoteManager(home, MemorySecrets())  # never the real OS secret store
    problems: list[str] = []
    try:
        mgr = inst.app._remote
        mgr.store.put("sandbox", dict(address="127.0.0.1", port=machine.port, account="tester", auth="key", key_path=str(key),
                                      access="rw", roots=["/work", "/srv/an/extremely/long/folder/path/for/the/layout/check/that/keeps/going/and/going"]))
        mgr.test("sandbox", mgr.test("sandbox")["fingerprint"])
        mgr.store.set_enabled("sandbox", True)
        mgr.store.put("nas", dict(address="nas.example.local", account="admin", auth="password", confirm="ask"))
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
                pg.evaluate("document.querySelector('#nav .nav-item[data-screen=\"machines\"]').click()")
                pg.wait_for_selector("[data-machine='sandbox']", timeout=10000)
                pg.locator("[data-setting='machines.hosts']").scroll_into_view_if_needed()
                shot(pg, out, f"machines-1-list-{label}.png")
                over = pg.evaluate(OVERFLOW_JS)
                if over:
                    problems.append(f"{label} overflow: {over}")
                pg.click("details[data-setting='machines.add'] > summary")
                pg.locator("details[data-setting='machines.add']").scroll_into_view_if_needed()
                shot(pg, out, f"machines-2-add-form-{label}.png")
                over = pg.evaluate(OVERFLOW_JS)
                if over:
                    problems.append(f"{label} add form overflow: {over}")
                if label == "desktop":
                    # a fresh machine: Test shows the fingerprint to trust
                    pg.fill("#nm-name", "second")
                    pg.fill("#nm-address", "127.0.0.1")
                    pg.fill("#nm-port", str(machine.port))
                    pg.fill("#nm-account", "tester")
                    pg.fill("#nm-key", str(key))
                    pg.click("#nm-save")
                    pg.wait_for_selector("[data-machine='second']", timeout=10000)
                    pg.click("[data-machine='second'] button:text-is('Test')")
                    try:
                        pg.wait_for_selector("#typed-confirm", timeout=20000)
                    except Exception:
                        shot(pg, out, "machines-debug.png")
                        print("page says:", pg.evaluate("[...document.querySelectorAll('.status-bad')].map(e => e.textContent)"))
                        raise
                    shot(pg, out, "machines-3-trust-dialog-desktop.png")
                    pg.fill("#typed-confirm", "trust")
                    pg.click(".dialog-foot >> text=Trust this machine")
                    pg.wait_for_selector("[data-machine='second'] .chip:text-is('Off')", timeout=20000)
                    pg.locator("[data-machine='second']").scroll_into_view_if_needed()
                    shot(pg, out, "machines-4-tested-desktop.png", "[data-machine='second']")
                    pg.evaluate("document.querySelector('#nav .nav-item[data-screen=\"chat\"]').click()")
                    pg.wait_for_selector("#task-input", timeout=10000)
                    pg.fill("#task-input", "Check the hostname on sandbox.")
                    pg.click("#btn-send")
                    pg.wait_for_selector(".confirm", timeout=20000)
                    shot(pg, out, "machines-5-approval-desktop.png")
                    shot(pg, out, "machines-5b-approval-card-desktop.png", ".confirm")
                    pg.click(".confirm .btn.deny")  # the next (phone) pass must not start behind an open approval
                    pg.wait_for_selector(".confirm", state="detached", timeout=10000)
                ctx.close()
            browser.close()
    finally:
        inst.stop()
        stub.stop()
        machine.stop()
        shutil.rmtree(base, ignore_errors=True)
    for p in problems:
        print("PROBLEM:", p)
    print("screenshots written to", out)
    return 1 if problems else 0


if __name__ == "__main__":
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("docs/screenshots")
    base_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(tempfile.gettempdir()) / "tg-demo-remote"
    sys.exit(main(out_dir, base_dir))
