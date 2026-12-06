"""Build 77, W2b: the vault gate and run rules (trigami/vault.py: check_gate, the level table, needs_ok, after_decision, audit fields, the
Braveheart switch, shell_running relaxation) and the MCP answer scrub (trigami/mcpserver/engine.py).

Rows that need no page use the build-69 fake DevTools connection (tests/test_build69_vault.py); the headless rows at the end run the real fill
against the practice sign-in site in a real headless browser (skipped when none is installed). Only made-up logins; nothing leaves this machine."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from tests import test_build69_vault as T
from tests.helpers import practice_browser as P
from ._pro import needs_pro  # open core: these tests exercise Trigami Pro code
from trigami import browser as B
from trigami import redact, tripwire, vault
from trigami.providers import keystore

PW = "Correct-Horse-Practice-7731"
SEED = "JBSWY3DPEHPK3PXP"
ORIGIN = T.ORIGIN
NEEDS_OK = vault.REASONS["needs_ok"]


@pytest.fixture
def store(order):
    st = T.FakeStore(order)
    keystore.use_vault_store(st)
    yield st
    keystore.use_vault_store(None, probed=False)


@pytest.fixture
def order():
    return []


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    vault.clear_memory()
    vault._drop_cache()
    vault._notified.clear()
    vault._desktop_on = False
    redact._registered.clear()
    redact._pinned.clear()
    monkeypatch.setattr(vault, "shell_busy", lambda: False)
    yield
    vault.clear_memory()
    vault._notified.clear()
    vault._desktop_on = False
    redact._registered.clear()
    redact._pinned.clear()
    vault._browsers.clear()


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    h.mkdir()
    return h


@pytest.fixture
def on(home, store):
    assert vault.set_enabled(home, True) is True
    return home


def setup(tmp_path, on, order, *, kind="screen", use="ask", tick=False, switches=(), brave=False, path=None, run_id="run-1", address=ORIGIN):
    e = vault.add_entry(address, "sam", PW, "", SEED, use=use, act_unattended=tick)
    for k in switches:
        assert vault.set_switch(on, k, True) is True
    h = T.make(tmp_path, on, order, kind=kind, brave=brave)
    h.notes = []
    h.ctx.notify = h.notes.append
    h.ctx.run_id = run_id
    h.entry = e
    if path in ("visible", "ext"):
        h.br.vault_path = lambda: path
        h.br.vault_fill = lambda *a, **k: {"ok": True, "filled": ["username", "password"]}
        h.br.name = "Chrome on LAPTOP"
    return h


def fill(h, **a):
    return h.bt.browse({"action": "login", **a})


def start_row(h):
    return next(f for k, f in h.rows if k == "vault_fill")


# ---- the level table, every kind ----------------------------------------------------------------------------------------------
TABLE = {  # kind -> use -> "card" | "fill" | "needs_ok"
    "screen": {"ask": "card", "present": "fill", "unattended": "fill"},
    "phone": {"ask": "card", "present": "fill", "unattended": "fill"},
    "job": {"ask": "needs_ok", "present": "fill", "unattended": "fill"},
    "schedule": {"ask": "needs_ok", "present": "needs_ok", "unattended": "fill"},
    "worker": {"ask": "needs_ok", "present": "needs_ok", "unattended": "fill"},
}


@pytest.mark.parametrize("kind", list(TABLE))
@pytest.mark.parametrize("use", ["ask", "present", "unattended"])
@needs_pro
def test_level_table(tmp_path, on, store, order, kind, use):
    h = setup(tmp_path, on, order, kind=kind, use=use, switches=("vault_unattended",))
    out = fill(h)
    want = TABLE[kind][use]
    if want == "needs_ok":
        assert out == "error: " + NEEDS_OK and not h.asked and "Runtime.callFunctionOn" not in h.cdp.methods()
        assert len(h.notes) == 1
    else:
        assert out.startswith("Filled")
        assert len(h.asked) == (1 if want == "card" else 0)
        assert start_row(h)["level"] == use and start_row(h)["run_kind"] == kind
        assert start_row(h)["asked"] == ("card" if want == "card" else "level")


@pytest.mark.parametrize("kind", ["schedule", "worker"])
@needs_pro
def test_schedule_and_worker_need_the_unattended_switch_and_unknown_never_fills(tmp_path, on, store, order, kind):
    h = setup(tmp_path, on, order, kind=kind, use="unattended")
    assert fill(h) == "error: " + vault.REASONS["unattended"] and not h.asked
    assert vault.listed_for(h.bt) is False and vault.note_for(h.bt, ORIGIN + "/login") == ""
    vault.set_switch(on, "vault_unattended", True)
    assert vault.listed_for(h.bt) is True and "login: example.com" in vault.note_for(h.bt, ORIGIN + "/login")
    h.ctx.kind = "unknown"
    assert fill(h) == "error: " + vault.REASONS["unattended"]
    assert vault.listed_for(h.bt) is False


@needs_pro
def test_a_remembered_yes_is_a_remembered_row(tmp_path, on, store, order):
    h = setup(tmp_path, on, order, kind="screen", use="ask")
    assert fill(h).startswith("Filled") and fill(h).startswith("Filled")
    assert len(h.asked) == 1 and [f["asked"] for k, f in h.rows if k == "vault_fill"] == ["card", "remembered"]


def test_job_schedule_worker_never_call_the_broker(tmp_path, on, store, order):
    """The real context: its card path is `broker._ask_pending`. In every unattended kind it is called zero times."""
    for kind in ("job", "schedule", "worker"):
        for use in ("ask", "present", "unattended"):
            calls, sent = [], []
            app = SimpleNamespace(home=on, broker=SimpleNamespace(_closed=False, braveheart=False, _ask_pending=lambda *a, **k: calls.append(a)),
                                  notifier=SimpleNamespace(vault_needs_ok=lambda text, chat: sent.append(text)))
            vault._notified.clear()
            h = setup(tmp_path, on, order, kind=kind, use=use, switches=("vault_unattended",), address=f"https://{kind}-{use}.example.com")
            h.cdp.origin = f"https://{kind}-{use}.example.com"
            h.cdp.url = h.cdp.origin + "/login"
            ctx = vault.context_for(app, "run-x", "chat-1", kind, lambda: False)
            h.bt.vault_ctx = lambda: ctx
            fill(h)
            vault.delete_all()
            assert calls == [], (kind, use)


# ---- paths --------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("path,switch,words", [("visible", "vault_visible", "in a visible Trigami browser window"),
                                                ("ext", "vault_ext", "in your own browser (Chrome on LAPTOP)")])
@needs_pro
def test_path_switch_and_card_text(tmp_path, on, store, order, path, switch, words):
    h = setup(tmp_path, on, order, path=path)
    assert fill(h) == "error: " + vault.REASONS["path_off"] and not h.asked
    vault.set_switch(on, switch, True)
    assert fill(h).startswith("Filled") and len(h.asked) == 1 and words in h.asked[0]
    assert start_row(h)["path"] == path and switch in start_row(h)["allowed_by"]
    if path == "ext":
        assert start_row(h)["device"] == "Chrome on LAPTOP"
        assert h.bt not in vault._browsers          # no profile of ours to close
    else:
        assert h.bt in vault._browsers


@needs_pro
def test_headless_card_text_has_no_extra_words_and_no_path_means_unsupported(tmp_path, on, store, order):
    h = setup(tmp_path, on, order)
    assert fill(h).startswith("Filled") and " in " not in h.asked[0].split(" as sam")[1].split(".")[0]
    assert start_row(h)["path"] == "headless"
    h.br.vault_path = lambda: ""
    assert "own browser profile" in fill(h)


# ---- Braveheart ---------------------------------------------------------------------------------------------------------------
@needs_pro
def test_braveheart_switch_off_is_build_69(tmp_path, on, store, order):
    h = setup(tmp_path, on, order, use="present", brave=True)
    vault._yes[("c", "screen", "", "e")] = "m"
    assert "Braveheart" in fill(h) and "Runtime.callFunctionOn" not in h.cdp.methods()
    assert not vault._yes                        # the yeses were forgotten and the browsers closed, as in build 69


@needs_pro
def test_braveheart_switch_on_allows_by_level_and_keeps_browsers(tmp_path, on, store, order):
    h = setup(tmp_path, on, order, use="ask", brave=True, switches=("vault_braveheart", "vault_unattended"))
    vault._yes[("c", "screen", "", "e")] = "m"
    vault.on_braveheart(True, on)
    assert vault._yes                            # not cleared
    assert fill(h).startswith("Filled") and len(h.asked) == 1       # an ask login still gets a card (screen)
    assert start_row(h)["braveheart"] is True and "vault_braveheart" in start_row(h)["allowed_by"]
    assert h.bt in vault._browsers and h.bt._browser is not None
    vault.set_switch(on, "vault_braveheart", False)               # off again: build 69 behavior
    vault.on_braveheart(True, on)
    assert not vault._yes


@needs_pro
def test_braveheart_on_job_ask_login_is_needs_ok_not_a_card(tmp_path, on, store, order):
    h = setup(tmp_path, on, order, kind="job", use="ask", brave=True, switches=("vault_braveheart",))
    assert fill(h) == "error: " + NEEDS_OK and not h.asked


# ---- after sign-in ------------------------------------------------------------------------------------------------------------
def signed_in_job(h, monkeypatch):
    monkeypatch.setattr(B, "_is_global", lambda host, cache: True)
    assert fill(h).startswith("Filled")
    h.cdp.loader = "L2"
    h.bt._form_of = lambda item: {"method": "post"}
    h.bt._page.controls = [{"n": 1, "text": "Delete account", "form": 0, "sig": "s"}]
    h.bt._page.url = ORIGIN + "/home"
    h.br.goto = lambda url: None
    h.br.click_tag = lambda tag, sig="": None
    h.br.snapshot = lambda: {"url": ORIGIN + "/home", "title": "t", "text": "x"}


@pytest.mark.parametrize("kind", ["job", "schedule", "worker"])
@needs_pro
def test_with_every_new_switch_off_nothing_acts_after_sign_in(tmp_path, on, store, order, monkeypatch, kind):
    h = setup(tmp_path, on, order, kind=kind, use="unattended", tick=True, switches=("vault_unattended",) if kind != "job" else ())
    signed_in_job(h, monkeypatch)
    monkeypatch.setattr(vault, "switch", lambda home, key: False)   # every new switch off (turning one off would also close the browser)
    for what in ("download a file", "go to another website (other.example.org)"):
        assert vault.after_decision(h.bt, what).startswith("error: This run is signed in and nobody is watching; this login is not allowed to ")
    assert "nobody is watching" in h.bt.browse({"action": "click", "control": 1})            # a delete
    assert "nobody is watching" in h.bt.browse({"action": "open", "url": "https://other.example.org/"})
    assert "nobody is watching" in h.bt.browse({"action": "download", "url": ORIGIN + "/file.zip"})
    assert not h.asked and not any(k == "vault_after" for k, f in h.rows)
    assert len(h.notes) == 1


@needs_pro
def test_unattended_with_the_tick_and_the_switch_goes_ahead_and_is_audited(tmp_path, on, store, order, monkeypatch):
    redact.register("hunter2-secret-value", pinned=True)
    h = setup(tmp_path, on, order, kind="job", use="unattended", tick=True, switches=("vault_unattended",))
    signed_in_job(h, monkeypatch)
    assert vault.after_decision(h.bt, "press \"Delete hunter2-secret-value\"") == ""
    row = next(f for k, f in h.rows if k == "vault_after")
    assert row["decision"] == "auto" and "hunter2-secret-value" not in json.dumps(row) and row["run_kind"] == "job"
    assert not h.asked and not h.notes


@pytest.mark.parametrize("use,tick", [("unattended", False), ("present", False)])
@needs_pro
def test_without_the_tick_or_the_level_a_step_is_refused(tmp_path, on, store, order, monkeypatch, use, tick):
    h = setup(tmp_path, on, order, kind="job", use=use, tick=tick, switches=("vault_unattended",))
    signed_in_job(h, monkeypatch)
    assert "nobody is watching" in vault.after_decision(h.bt, "download a file")
    assert not any(k == "vault_after" for k, f in h.rows)


@needs_pro
def test_a_lowered_level_takes_effect_for_the_open_browser(tmp_path, on, store, order, monkeypatch):
    h = setup(tmp_path, on, order, kind="job", use="unattended", tick=True, switches=("vault_unattended",))
    signed_in_job(h, monkeypatch)
    vault.update_entry(h.entry.id, use="unattended", act_unattended=False)
    assert "nobody is watching" in vault.after_decision(h.bt, "download a file")


@needs_pro
def test_screen_and_phone_after_sign_in_are_unchanged(tmp_path, on, store, order, monkeypatch):
    for kind in ("screen", "phone"):
        h = setup(tmp_path, on, order, kind=kind, use="present", address=ORIGIN)
        signed_in_job(h, monkeypatch)
        assert vault.after_decision(h.bt, "download a file") == "" and not h.asked
        vault.delete_all()


# ---- notifications -----------------------------------------------------------------------------------------------------------
@needs_pro
def test_one_notice_per_run_per_login_with_the_exact_text(tmp_path, on, store, order):
    h = setup(tmp_path, on, order, kind="schedule", use="present", switches=("vault_unattended",))
    for _ in range(3):
        assert fill(h) == "error: " + NEEDS_OK
    assert h.notes == ["A schedule run wanted to sign in to example.com as sam. Allow it in Settings > Saved logins if you want that."]
    h.ctx.run_id = "run-2"
    fill(h)
    assert len(h.notes) == 2
    assert PW not in " ".join(h.notes) and SEED not in " ".join(h.notes)


@needs_pro
def test_a_failing_notice_never_blocks(tmp_path, on, store, order):
    h = setup(tmp_path, on, order, kind="job", use="ask")
    h.ctx.notify = lambda text: 1 / 0
    assert fill(h) == "error: " + NEEDS_OK


def test_the_real_notifier_hook_sends_one_clean_notice():
    from trigami.notify.notifier import Notifier
    sent = []
    n = Notifier.__new__(Notifier)
    n._announce = lambda kind, title, chat, run, link=None: sent.append((kind, title, chat))
    Notifier.vault_needs_ok(n, "A job run wanted to sign in to example.com as sam.\x00\nAllow it.", "chat-1")
    assert sent == [("run_needs_you", "A job run wanted to sign in to example.com as sam. Allow it.", "chat-1")]


# ---- running commands ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("kind,use,switches,brave,refused", [
    ("screen", "ask", (), False, True),
    ("screen", "unattended", (), False, True),                       # no switch allowed this run: build 69 rule
    ("job", "present", ("vault_unattended",), False, True),
    ("job", "unattended", (), False, True),                          # vault_unattended off
    ("job", "unattended", ("vault_unattended",), False, False),
    ("schedule", "unattended", ("vault_unattended",), False, False),
    ("worker", "unattended", ("vault_unattended",), False, False),
    ("screen", "unattended", ("vault_braveheart",), True, False),
    ("screen", "present", ("vault_braveheart",), True, True),
])
@needs_pro
def test_shell_running_relaxation(tmp_path, on, store, order, monkeypatch, kind, use, switches, brave, refused):
    h = setup(tmp_path, on, order, kind=kind, use=use, switches=switches, brave=brave)
    monkeypatch.setattr(vault, "shell_busy", lambda: True)
    out = fill(h)
    if refused:
        assert out == "error: " + vault.REASONS["shell_running"] and "Runtime.callFunctionOn" not in h.cdp.methods()
    else:
        assert out.startswith("Filled") and start_row(h)["shell_running"] is True


# ---- audit fields and leaks ---------------------------------------------------------------------------------------------------
@needs_pro
def test_audit_fields_on_both_rows(tmp_path, on, store, order):
    h = setup(tmp_path, on, order, kind="job", use="unattended", switches=("vault_unattended",))
    assert fill(h).startswith("Filled")
    start = start_row(h)
    for k in ("path", "level", "asked", "allowed_by", "run_kind", "braveheart", "shell_running", "source"):
        assert k in start, k
    assert (start["path"], start["level"], start["asked"], start["run_kind"], start["braveheart"], start["shell_running"], start["source"]) == \
           ("headless", "unattended", "level", "job", False, False, "")
    result = next(f for k, f in h.rows if k == "vault_fill_result")
    assert result["decision"] == "ok" and result["path"] == "headless" and result["level"] == "unattended"


@needs_pro
def test_an_unwritable_start_row_still_stops_the_fill(tmp_path, on, store, order):
    h = T.make(tmp_path, on, order, audit_ok=False)
    vault.add_entry(ORIGIN, "sam", PW)
    assert "could not be recorded" in fill(h) and "Runtime.callFunctionOn" not in h.cdp.methods()


def test_the_made_up_secrets_are_in_no_answer_row_or_notice(tmp_path, on, store, order):
    h = setup(tmp_path, on, order, kind="screen", use="present", switches=("vault_unattended",))
    outs = [fill(h), fill(h, part="code")]
    h2 = setup(tmp_path, on, order, kind="schedule", use="ask", switches=(), address="https://other.example.com")
    outs.append(fill(h2))
    blob = json.dumps([outs, h.rows, h2.rows, h.notes, h2.notes, h.asked])
    assert PW not in blob and SEED not in blob
    assert not P.leak_scan([outs, h.rows, h2.rows, h.notes, h2.notes, h.asked], [PW, SEED])


# ---- the MCP answer path ---------------------------------------------------------------------------------------------------------
def test_mcp_answers_and_progress_are_scrubbed():
    from trigami.mcpserver import engine
    assert redact.register(PW, pinned=True)
    job = SimpleNamespace(id="t1", waiting="", steps_seen=0, tests="", tool_counts={}, activity=[], written=[], approvals=[],
                          project={"name": "p"}, tidied="")
    eng = SimpleNamespace()
    engine.WorkerEngine._on_event(eng, job, "model_waiting", {"message": f"waiting on {PW}"})
    engine.WorkerEngine._on_event(eng, job, "tool", {"name": "browse", "status": "ok", "output": f"page says {PW}", "args": {}})
    out = engine.WorkerEngine._result(eng, job, SimpleNamespace(name="m"), "done", f"The password is {PW}.", 1, {}, True, None)
    blob = json.dumps([job.waiting, job.activity, out])
    assert PW not in blob and "[redacted]" in blob
    assert PW not in json.dumps(engine.Job.digest(SimpleNamespace(result=out, id="t1", state="done", finished=1.0, started=0.0, approvals=[]))) \
        if hasattr(engine, "Job") else True


def test_the_wider_switches_are_pinned_in_the_tripwire():
    for k in vault.SWITCH_KEYS:
        assert k in tripwire.SETTING_KEYS


# ---- real headless browser on the practice site (the fill itself, every kind) -------------------------------------------------
real = pytest.mark.skipif(not P.browser_exe(), reason="needs Microsoft Edge or Chrome installed (headless real-browser tests)")


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    s = P.start_site(tmp_path_factory.mktemp("site"))
    yield s
    P.cleanup(s)


@pytest.fixture(scope="module")
def br(site, tmp_path_factory):
    b = P.make_browser(site, tmp_path_factory.mktemp("browser"))
    yield b
    P.cleanup(b)


@real
@pytest.mark.parametrize("kind,use,want", [("screen", "ask", "card"), ("screen", "present", "fill"), ("job", "present", "fill"),
                                           ("job", "ask", "needs_ok"), ("schedule", "unattended", "fill"), ("worker", "present", "needs_ok")])
@needs_pro
def test_practice_site_headless_rows(tmp_path, monkeypatch, site, br, kind, use, want):
    P.patch_vault(monkeypatch)
    env = P.vault_env(tmp_path)
    try:
        e = env.add_login()
        vault.update_entry(e.id, use=use)
        vault.set_switch(env.home, "vault_unattended", True)
        site.received.clear()
        h = P.make_tools(tmp_path, env, br, kind=kind)
        notes = []
        h.ctx.notify, h.ctx.run_id = notes.append, "practice-run"
        br.goto(site.url("/login"))
        out = h.bt.browse({"action": "login"})
        if want == "needs_ok":
            assert out == "error: " + NEEDS_OK and not h.asked and len(notes) == 1
        else:
            assert out.startswith("Filled in the sign-in") and len(h.asked) == (1 if want == "card" else 0)
        assert not P.leak_scan([out, h.rows, notes, h.asked], [P.PASSWORD, P.TOTP_SEED])
    finally:
        P.cleanup(env)
