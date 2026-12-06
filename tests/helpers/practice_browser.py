"""Build 77 test harness: a real headless browser pointed at the local practice sign-in site (tests/practice_site), plus the vault set-up and the
leak scan the saved-login tests share. Test-only: every certificate bypass lives here and nowhere in trigami/.

Typical use (a pytest fixture or a test body):

    site = start_site(tmp_path)                       # https + http servers on 127.0.0.1, random ports, throwaway certificate
    br = make_browser(site, tmp_path)                 # headless Edge or Chrome, practice hosts mapped to the site (skips when none is installed)
    env = vault_env(tmp_path)                         # a home folder, the in-memory vault store, the switch on
    env.add_login()                                   # the made-up login on https://login.trigami-practice.net
    h = make_tools(tmp_path, env, br)                 # BrowserTools + vault Context; h.bt.browse({"action": "login"}) is the real call
    br.goto(site.url("/login")); answer = h.bt.browse({"action": "login"})
    ...
    leak_scan([log_dir, answer, h.rows], [PASSWORD, TOTP_SEED])  # [] when the made-up secrets are nowhere
    cleanup(site, br, env)
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:  # `tests` is a package, but a helper run on its own should still import the practice site
    sys.path.insert(0, str(ROOT))

from tests.practice_site import logins  # noqa: E402
from tests.practice_site.logins import PASSWORD, REAL_ORIGIN, TOTP_SEED, USERNAME  # noqa: E402,F401
from tests.practice_site.server import PracticeSite  # noqa: E402

from trigami import browser as B  # noqa: E402
from trigami import jobtree, redact, vault  # noqa: E402
from trigami.providers import keystore  # noqa: E402

__all__ = ["PASSWORD", "TOTP_SEED", "USERNAME", "REAL_ORIGIN", "logins", "PracticeBrowser", "start_site", "make_browser", "vault_env",
           "make_tools", "leak_scan", "cleanup", "wait_for", "browser_exe", "submit_form", "patch_vault"]


def browser_exe() -> str:
    return B.find_browser() or ""


def start_site(folder: Path) -> PracticeSite:
    """Start the practice site; the certificate and key are written under `folder` (a test's temp folder)."""
    return PracticeSite(Path(folder) / "practice-site")


class PracticeBrowser(B.Browser):
    """Trigami's own web-mode browser, with test-only launch flags: the practice hosts resolve to the local site (everything else is unreachable)
    and the site's throwaway certificate is trusted by its public-key hash. The product's request check still runs: the practice hosts are put in
    its address cache as public ones, because they do not resolve in this process (the browser resolves them with the flag, not the operating system)."""

    def __init__(self, exe: str, profile_parent: Path, site: PracticeSite, **kw):
        super().__init__(exe, profile_parent, "web", **kw)
        # The browser upgrades a typed http:// address to https by itself; the plain-http practice page needs that off. The flag is repeated in full
        # because a second --disable-features replaces the product's own list instead of adding to it.
        self._test_args = (f"--host-resolver-rules={site.host_rules()}", f"--ignore-certificate-errors-spki-list={site.spki}",
                           f"--disable-features={B.DISABLED_FEATURES},HttpsUpgrades,HttpsFirstBalancedModeAutoEnable")
        self._cache.update({h: True for h in logins.ALL_HOSTS})


def make_browser(site: PracticeSite, folder: Path) -> PracticeBrowser:
    exe = browser_exe()
    if not exe:
        pytest.skip("needs Microsoft Edge or Chrome installed (the practice-site tests run a headless browser)")
    br = PracticeBrowser(exe, Path(folder) / "profiles", site)
    br.start()
    return br


def wait_for(br: B.Browser, expression: str, timeout: float = 8.0) -> bool:
    """Poll a JavaScript expression in the page until it is truthy."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if br.evaluate(expression):
                return True
        except Exception:
            pass
        time.sleep(0.1)
    return False


def submit_form(br: B.Browser, index: int = 0, wait_title: str = "") -> None:
    """Submit the page's n-th form (the way a person pressing Sign in would) and wait for the next page to load."""
    br.evaluate(f"setTimeout(function(){{ document.forms[{int(index)}].requestSubmit(); }}, 0); 1")
    if wait_title:
        wait_for(br, f"document.title === {json.dumps(wait_title)}")


# ---- the vault, in memory ---------------------------------------------------------------------------------------------------
def vault_env(folder: Path) -> SimpleNamespace:
    """A home folder, the in-memory vault store and the "Saved logins" switch turned on. Call env.close() (or cleanup) afterward."""
    home = Path(folder) / "home"
    home.mkdir(parents=True, exist_ok=True)
    store = keystore._MemoryVault()
    keystore.use_vault_store(store)
    vault.clear_memory()
    vault._drop_cache()
    vault._desktop_on = False
    if vault.set_enabled(home, True) is not True:
        keystore.use_vault_store(None, probed=False)
        pytest.skip("the saved-logins switch could not be turned on in this test setup")
    env = SimpleNamespace(home=home, store=store)

    def add_login(address: str = REAL_ORIGIN, username: str = USERNAME, password: str = PASSWORD, seed: str = TOTP_SEED, **kw):
        """Put the made-up login in the memory store (never a real one)."""
        vault._drop_cache()
        return vault.add_entry(address, username, password, kw.get("label", ""), seed)

    def close():
        vault.clear_memory()
        vault._drop_cache()
        redact._registered.clear()
        redact._pinned.clear()
        keystore.use_vault_store(None, probed=False)

    env.add_login, env.close = add_login, close
    return env


class _FakeToolbox:
    """The few Toolbox attributes BrowserTools reads (a plain class so it can be weakly referenced, like the real one)."""

    def __init__(self, root):
        self.root, self.sandbox_home, self.jobs, self.specs = root, root, jobtree.JobSet(), {}
        self.shell = lambda args, **kw: "ran"


def make_tools(folder: Path, env: SimpleNamespace, br: B.Browser, *, kind: str = "screen", answer: str = "allow", braveheart: bool = False) -> SimpleNamespace:
    """A BrowserTools holding `br`, with a vault Context for the run. `h.asked` lists the cards shown, `h.rows` the audit rows written."""
    # The caller monkeypatches vault.shell_busy to False (the test process has its own children, the browser): see `patch_vault` below.
    tb =_FakeToolbox(Path(folder))
    bt = B.BrowserTools(tb)
    bt._browser = br
    bt.level_fn, bt.full_tools = (lambda: "full"), True
    asked: list[str] = []
    rows: list[tuple] = []

    def ask(text, rule=None):
        asked.append(text)
        return answer

    def audit(kind_, **f):  # the real audit log, written under the test's home folder, so a leak scan can search the file too
        rows.append((kind_, dict(f)))
        from trigami.audit import AuditLog
        from trigami.config import audit_log_path
        return AuditLog(audit_log_path(env.home), {"chat": "practice-chat", "run": "practice-run"}).event(kind_, **f)

    ctx = vault.Context(kind, "practice-chat", env.home, lambda: braveheart, ask, audit)
    bt.vault_ctx = lambda: ctx
    return SimpleNamespace(bt=bt, br=br, ctx=ctx, asked=asked, rows=rows, tb=tb)


def patch_vault(monkeypatch) -> None:
    """The one vault patch these tests need: no "a command is still running" refusal (the browser is a child of the test process)."""
    monkeypatch.setattr(vault, "shell_busy", lambda: False)


def cleanup(*things) -> None:
    """Stop whatever was started: a site (stop), a browser (close), a vault env (close). Safe to call twice."""
    for t in things:
        for name in ("stop", "close"):
            fn = getattr(t, name, None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass
                break


# ---- the leak scan ------------------------------------------------------------------------------------------------------------
def _variants(secret: str) -> list[bytes]:
    return [secret.encode("utf-8"), secret.encode("utf-16-le"), base64.b64encode(secret.encode("utf-8")), secret.encode("utf-8").hex().encode()]


def leak_scan(places, secrets) -> list[str]:
    """Look for any of the `secrets` in `places`: a Path (a file, or a folder searched recursively), a str or bytes (a tool answer, a log text),
    or any other object (a list of audit rows, a dict), which is searched through its JSON text. Plain, UTF-16, base64 and hex forms are tried.
    Returns a list of "<where>: <masked secret>" hits; [] means none found. Nothing is printed and no secret is returned unmasked."""
    hits: list[str] = []
    mask = lambda s: s[:2] + "***" + f"({len(s)})"  # noqa: E731

    def check(where: str, blob: bytes) -> None:
        for s in secrets:
            if s and any(v in blob for v in _variants(s)):
                hits.append(f"{where}: {mask(s)}")

    for i, p in enumerate(places):
        if isinstance(p, os.PathLike):  # only a real Path is a place on disk; a str is always text (an empty one must not mean the current folder)
            root = Path(p)
            files = [root] if root.is_file() else [f for f in root.rglob("*") if f.is_file()]
            for f in files:
                try:
                    check(str(f), f.read_bytes())
                except OSError:
                    pass
        elif isinstance(p, bytes):
            check(f"item {i}", p)
        elif isinstance(p, str):
            check(f"item {i}", p.encode("utf-8"))
        else:
            check(f"item {i}", json.dumps(p, default=str).encode("utf-8"))
    return hits
