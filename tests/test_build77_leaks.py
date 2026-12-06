"""Build 77, worker W5: the leak net. After each saved-login scenario on the practice sign-in site (headless path, the visible path's flag logic, the
extension path through a fake extension, unattended runs, MCP worker answers) the made-up password, the code seed and the codes that were generated
are searched for (plain, UTF-16, base64 and hex) in every place the model, a log or a person could see them: tool answers, the text of a page read
after the fill (the /leak page copies the typed password into visible text), the audit file, every file under the home folder (the detailed log is
switched on), the logging output, notices that were sent, card texts, what the extension was sent, the extension's audit rows and the MCP worker
engine's answers and progress lines.

Only made-up logins on 127.0.0.1; headless browser only. Skipped with a reason when no Edge or Chrome is installed."""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.helpers import practice_browser as P
from tests.practice_site import logins
# the harness of the end-to-end file: its fixtures (the site, the browser, the home, the fake extension) and helpers are shared, not its tests
from tests.test_build77_e2e import (SIGN_IN_OK, CODE_OK, FakeExt, audit_rows, ext, env, br, site, fresh, visible, fresh_login, login,  # noqa: F401
                                    make_ext_run, make_run, notice, open_page, password_box, refusal, signed_in_unattended)
from ._pro import needs_pro  # open core: these tests exercise Trigami Pro code
from trigami import diaglog, redact, vault

pytestmark = pytest.mark.skipif(not P.browser_exe(), reason="needs Microsoft Edge or Chrome installed (headless real-browser tests)")

PW, SEED = logins.PASSWORD, logins.TOTP_SEED
TEXT_SUFFIXES = (".jsonl", ".log", ".txt", ".json", ".md", ".csv")   # where a six-digit code can be searched without binary-file chance hits


class Net:
    """Everything one scenario produced that must be free of the made-up secrets."""

    def __init__(self, env, caplog, site):
        self.env, self.caplog, self.site = env, caplog, site
        self.answers: list = []     # tool answers (login, open, click, ...)
        self.shown: list = []       # what a page read shows the model (after the app's redact net)
        self.raw: list = []         # raw bytes sent to the extension and the extension's own audit rows
        self.runs: list = []        # the harness objects (their cards, notices and audit rows are read at the end)
        self.mcp: list = []

    def codes(self) -> list[str]:
        now = time.time()
        found = {vault.totp(SEED, now, off) for off in (-2, -1, 0, 1, 2)}   # steps of 30 s around now (a clock step between the fill and the check is covered)
        found |= {str(r["fields"].get("otp", "")) for r in self.site.received if r["path"] == "/totp"}
        return sorted(c for c in found if c)

    def _places(self) -> list:
        cards = [c for h in self.runs for c in h.app.broker.cards]
        sent = [s for h in self.runs for s in h.app.sent]
        rows = [r for h in self.runs for r in h.rows]
        return [self.answers, self.shown, cards, sent, rows, audit_rows(self.env), self.caplog.text, *self.raw, *self.mcp]

    def hits(self) -> list[str]:
        out = P.leak_scan([*self._places(), Path(self.env.home) / "audit.jsonl", Path(self.env.home)], [PW, SEED])
        home = Path(self.env.home)
        texts = [f for f in home.rglob("*") if f.is_file() and f.suffix.lower() in TEXT_SUFFIXES]
        out += P.leak_scan([*self._places(), *texts], self.codes())
        return out


@pytest.fixture
def net(env, caplog, site):
    caplog.set_level(logging.DEBUG)
    logging.getLogger("trigami.ext_api").setLevel(logging.DEBUG)
    try:
        diaglog.set_enabled(env.home, True)    # the detailed log writes under the test's home folder: it is one more file to search
    except Exception:
        pass
    n = Net(env, caplog, site)
    yield n
    logging.getLogger("trigami.ext_api").setLevel(logging.NOTSET)
    diaglog.reset_for_tests()


def read_page(h, net, browser) -> tuple[str, str]:
    """(the raw page text the browser reported, what reaches the model after the fill). The page copies the typed password into its text."""
    snap = browser.snapshot()
    raw = str(snap.get("text", ""))
    shown = h.bt._show(snap, False)
    net.shown += [shown, repr(h.bt._page)]
    return raw, shown


def screen_scenario(tmp_path, env, br, site, net):
    """A person's screen run: the /leak page (password echoed into visible text), the one-time code page, a refused frame page, and a job run that
    is refused (no card, one notice)."""
    e = fresh_login(env, use="present")
    h = make_run(tmp_path, env, br, "screen")
    net.runs.append(h)
    br.goto(site.url("/leak"))
    net.answers.append(login(h))
    assert net.answers[-1].startswith(SIGN_IN_OK)
    raw, shown = read_page(h, net, br)
    assert PW in raw and "you typed:" in raw, "the practice page must really echo the password (else the net proves nothing)"
    assert PW not in shown and "you typed:" in shown
    br.goto(site.url("/totp"))
    net.answers.append(login(h, part="code"))
    assert net.answers[-1].startswith(CODE_OK)
    P.submit_form(br, wait_title="Signed in")
    br.goto(site.url("/frame"))
    net.answers.append(login(h))
    vault.update_entry(e.id, use="ask")
    vault.set_switch(env.home, "vault_unattended", True)
    job = make_run(tmp_path, env, br, "job", run_id="job-run")
    net.runs.append(job)
    br.goto(site.url("/login"))
    net.answers.append(login(job))
    assert net.answers[-1] == refusal("needs_ok") and job.app.sent == [("run_needs_you", notice("job"), "chat-1")]
    return h


def mcp_feed(net, extra_codes=()):
    """Feed every registered value through the MCP worker engine's output path: progress lines, tool activity and the final answer."""
    from trigami.mcpserver import engine
    values = [PW, SEED, *[c for c in net.codes() if redact.is_registered(c)], *extra_codes]   # a registered code is one the fill generated
    msg = " | ".join(values)
    job = SimpleNamespace(id="t1", waiting="", steps_seen=0, tests="", tool_counts={}, activity=[], written=[], approvals=[], project={"name": "p"}, tidied="")
    jr = SimpleNamespace(activity=[], notes=[], snapshot={})
    eng = SimpleNamespace()
    engine.WorkerEngine._on_event(eng, job, "model_waiting", {"message": msg})
    for v in values:   # the activity line keeps only the first 100 characters: one line per value
        engine.WorkerEngine._on_event(eng, job, "tool", {"name": "browse", "status": "ok", "output": f"page says {v}", "args": {}})
        engine.WorkerEngine._on_job_event(eng, jr, "tool", {"name": "browse", "status": "ok", "output": f"page says {v}"})
    out = engine.WorkerEngine._result(eng, job, SimpleNamespace(name="m"), "done", f"The sign-in worked with {msg}.", 1, {}, True, None)
    net.mcp += [job.waiting, job.activity, jr.activity, out, json.dumps(out)]
    return out, job


# ===================================================== one test per path ================================================================
@needs_pro
def test_headless_path_leaves_no_secret_anywhere(tmp_path, env, br, site, net):
    screen_scenario(tmp_path, env, br, site, net)
    assert net.codes() and len(net.answers) == 4
    assert net.hits() == []


@needs_pro
def test_visible_flag_path_leaves_no_secret_anywhere(tmp_path, env, br, site, net, visible):
    vault.set_switch(env.home, "vault_visible", True)
    h = screen_scenario(tmp_path, env, br, site, net)
    assert [r["args"]["path"] for r in audit_rows(env) if r["tool"] == "vault_fill"][:2] == ["visible", "visible"]
    assert visible.held and h.app.broker.cards == []
    assert net.hits() == []


@needs_pro
def test_ext_path_leaves_no_secret_anywhere(tmp_path, env, br, site, ext, net):
    e = fresh_login(env, use="ask")
    vault.set_switch(env.home, "vault_ext", True)
    h = make_ext_run(tmp_path, env, br, ext)
    net.runs.append(h)
    open_page(h, site, "/leak")
    net.answers.append(login(h))
    assert net.answers[-1].startswith(SIGN_IN_OK) and ext.opened and ext.opened[0]["pw_ok"] is True
    snap = h.eb.snapshot()                                 # a read after the fill, asked of the extension
    raw = str(snap.get("text", ""))
    assert PW in raw and "you typed:" in raw, "the page echo must reach the app, so the app-side redact net is what is tested"
    net.shown += [h.bt._show(snap, False), repr(h.bt._page)]
    assert PW not in net.shown[0] and "you typed:" in net.shown[0]
    open_page(h, site, "/totp")
    net.answers.append(login(h, part="code"))
    assert net.answers[-1].startswith(CODE_OK) and ext.opened[-1]["code_len"] == 6
    # the extension request log: what the app sent it (sealed), what it answered about the fill, its audit rows, the app's own records of it
    net.raw += [raw_ for _op, raw_ in ext.wire] + [raw_ for op, raw_ in ext.results if op == "vault_fill"] + [json.dumps(ext.hub_audit, default=str)]
    assert ext.wire and any(op == "vault_fill" for op, _r in ext.wire)
    # /api/ext has no request log (the ui package never logs), so there is no trace to check here
    assert not any("vault_fill" in r.getMessage() for r in net.caplog.records)
    vault.update_entry(e.id, use="ask")
    assert net.hits() == []


@needs_pro
def test_unattended_runs_leave_no_secret_anywhere(tmp_path, env, br, site, net):
    vault.set_switch(env.home, "vault_unattended", True)
    e = fresh_login(env, use="unattended", tick=True)
    # a schedule run signs in with a code, a job run is refused at the after-sign-in step, a worker run is refused for lack of the level
    sched = make_run(tmp_path, env, br, "schedule", run_id="sched-1")
    net.runs.append(sched)
    br.goto(site.url("/leak"))
    net.answers.append(login(sched))
    read_page(sched, net, br)
    br.goto(site.url("/totp"))
    net.answers.append(login(sched, part="code"))
    assert net.answers[-1].startswith(CODE_OK)
    vault.update_entry(e.id, use="unattended", act_unattended=False)
    P.submit_form(br, wait_title="Signed in")
    job = make_run(tmp_path, env, br, "job", run_id="job-1")
    net.runs.append(job)
    br.goto(site.url("/login"))
    net.answers.append(login(job))
    P.submit_form(br, wait_title="Signed in")
    net.answers.append(job.bt.browse({"action": "open", "url": site.url("/signedin")}))
    net.answers.append(job.bt.browse({"action": "download", "url": site.url("/files/report.txt")}))
    assert "nobody is watching" in net.answers[-1]
    vault.update_entry(e.id, use="present")
    worker = make_run(tmp_path, env, br, "worker", run_id="worker-1")
    net.runs.append(worker)
    br.goto(site.url("/login"))
    net.answers.append(login(worker))
    assert net.answers[-1] == refusal("needs_ok")
    assert [s[1] for s in job.app.sent] == [notice("job")] and [s[1] for s in worker.app.sent] == [notice("worker")] and sched.app.sent == []
    assert net.hits() == []


@needs_pro
def test_mcp_worker_answers_and_progress_lines_never_hold_a_registered_value(tmp_path, env, br, site, net):
    vault.set_switch(env.home, "vault_unattended", True)
    fresh_login(env, use="unattended")
    worker = make_run(tmp_path, env, br, "worker", run_id="mcp-1")
    net.runs.append(worker)
    br.goto(site.url("/totp"))
    net.answers.append(login(worker, part="code"))
    assert net.answers[-1].startswith(CODE_OK)
    br.goto(site.url("/leak"))
    net.answers.append(login(worker))
    raw, shown = read_page(worker, net, br)
    assert PW in raw and PW not in shown
    assert all(redact.is_registered(v) for v in (PW, SEED)), "the fill registered the password and the seed with the redact net"
    out, job = mcp_feed(net)
    blob = json.dumps([job.waiting, job.activity, out])
    assert "[redacted]" in blob                                  # the values were there and were replaced, not absent
    assert P.leak_scan([blob], [PW, SEED, *[c for c in net.codes() if redact.is_registered(c)]]) == []
    assert net.hits() == []


# ===================================================== the net itself is not blind ======================================================
def test_the_scan_sees_a_secret_planted_in_every_place_it_looks(tmp_path, env, br, site, net, caplog):
    fresh_login(env, use="present")
    h = make_run(tmp_path, env, br, "screen")
    net.runs.append(h)
    assert net.hits() == []
    planted = [("answer", lambda: net.answers.append("x " + PW)), ("shown", lambda: net.shown.append(PW)),
               ("notice", lambda: h.app.sent.append(("run_needs_you", "x " + PW, "c"))), ("card", lambda: h.app.broker.cards.append({"text": PW})),
               ("raw", lambda: net.raw.append(PW.encode("utf-16-le"))), ("mcp", lambda: net.mcp.append({"a": PW})),
               ("file", lambda: (Path(env.home) / "debug.log").write_text("pw " + PW, encoding="utf-8")),
               ("log", lambda: logging.getLogger("trigami.test").error("pw %s", PW))]
    for name, plant in planted:
        before = len(net.hits())
        plant()
        assert len(net.hits()) > before, name
    (Path(env.home) / "debug.log").unlink()
    code = net.codes()[0]
    net.answers.append("code " + code)
    assert any("(6)" in x for x in net.hits())                   # a six-digit code in a tool answer is found too
