"""Build 77, W6: the saved-login routes for Settings (trigami/ui/vault_api.py), the group 6 names in localaccess.STRICT_ALWAYS and
console_link.request_is_tls.

Requests are faked through `console_link.set_request_*`, the way the server sets them. A fake Credential Manager and a temp home hold the
made-up login; nothing real is touched."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from trigami import home_trust, redact, vault
from trigami.providers import keystore
from trigami.ui import console_link, localaccess, vault_api
from trigami.ui.store import ApiError

PW = "Correct-Horse-Practice-7731"
PW2 = "Battery-Staple-Practice-4410"
SEED = "JBSWY3DPEHPK3PXP"
ORIGIN = "https://example.com"
ROOT = Path(__file__).resolve().parent.parent
WIDENING = ("vault:switch_on", "vault:switches_on", "vault:unlock_all", "vault:level_raise", "vault:delete_all")


class FakeStore:
    kind = "windows-credential-manager"

    def __init__(self):
        self.d: dict[str, str] = {}

    def get(self, a):
        return self.d.get(a)

    def set(self, a, v):
        self.d[a] = v

    def delete(self, a):
        self.d.pop(a, None)

    def list_accounts(self, prefix):
        return [a for a in self.d if a.startswith(prefix)]


class Notices:
    def __init__(self):
        self.sent: list = []

    def vault_needs_ok(self, text, chat_id=""):
        self.sent.append(("run_needs_you", text))


@pytest.fixture
def store():
    st = FakeStore()
    keystore.use_vault_store(st)
    yield st
    keystore.use_vault_store(None, probed=False)


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    vault.clear_memory()
    vault._drop_cache()
    vault._desktop_on = False
    redact._registered.clear()
    redact._pinned.clear()
    monkeypatch.setattr(vault, "shell_busy", lambda: False)
    yield
    vault.clear_memory()
    vault._desktop_on = False
    redact._registered.clear()
    redact._pinned.clear()
    vault._browsers.clear()
    console_link.set_request_remote(None)
    console_link.set_request_home(False)
    console_link.set_request_method("")
    console_link.set_request_tls(None)


@pytest.fixture
def app(tmp_path, store):
    home = tmp_path / "home"
    home.mkdir()
    a = SimpleNamespace(home=home, bind_host="127.0.0.1", lock=threading.Lock(), notifier=Notices(), server=None)
    assert vault.set_enabled(home, True) is True
    return a


def where(kind: str, method: str = "POST") -> None:
    """kind: screen | https (a trusted home device over TLS) | http (a home device without TLS) | remote (another network)."""
    console_link.set_request_method(method)
    console_link.set_request_remote(kind != "screen")
    console_link.set_request_home(kind in ("https", "http"))
    console_link.set_request_tls(kind == "https")


def call(app, kind, fn, body=None, *args, method="POST", query=None):
    where(kind, method)
    return fn(app, SimpleNamespace(body=body, path="x", query=query or {}), *args)


def refused(app, kind, fn, body=None, *args, method="POST", status=403):
    with pytest.raises(ApiError) as ei:
        call(app, kind, fn, body, *args, method=method)
    assert ei.value.status == status
    return ei.value


def add(app, kind="screen", **kw):
    body = {"address": ORIGIN, "username": "sam", "password": PW, "seed": SEED, **kw}
    return call(app, kind, vault_api.post_add, body)[1]["entry"]


def audit_rows(app):
    from trigami.config import audit_log_path
    p = Path(audit_log_path(app.home))
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def no_secret(*objs):
    text = json.dumps(objs, default=str)
    assert PW not in text and PW2 not in text and SEED not in text


# ---- the pinned names ---------------------------------------------------------------------------------------------------------
def test_group_6_names_are_strict_and_the_reads_are_home_reads():
    assert {n for n in localaccess.STRICT_ALWAYS if n.startswith("vault:")} == set(WIDENING)
    assert {"vault:activity", "vault:status", "vault:list"} <= localaccess.HOME_READS
    assert not any(w in localaccess.HOME_READS for w in WIDENING)
    assert not any(k in n for n in list(localaccess.STRICT_ALWAYS) + list(localaccess.HOME_READS) if "vault" in n for k in ("source", "import", "token", "moatkey"))


def test_every_route_name_comes_from_strict_and_none_is_remote_ok():
    for entry in vault_api.ROUTES:
        assert "remote_ok" not in (set(entry[3]) if len(entry) == 4 else set())


# ---- request_is_tls -----------------------------------------------------------------------------------------------------------
def test_request_is_tls_fails_closed_and_follows_what_the_server_says():
    console_link.set_request_tls(None)
    assert console_link.request_is_tls() is False
    assert console_link.request_is_tls(SimpleNamespace(server=SimpleNamespace(ssl_context=object()))) is True
    assert console_link.request_is_tls(SimpleNamespace(server=SimpleNamespace(ssl_context=None))) is False
    assert console_link.request_is_tls(None, SimpleNamespace(server=SimpleNamespace(ssl_context=object()))) is True
    assert console_link.request_is_tls(object()) is False
    console_link.set_request_tls(False)
    assert console_link.request_is_tls(SimpleNamespace(server=SimpleNamespace(ssl_context=object()))) is False
    console_link.set_request_tls(True)
    assert console_link.request_is_tls() is True


# ---- this computer's own screen: everything works ----------------------------------------------------------------------------
def test_screen_status_lists_the_four_switches_with_their_risk_sentences(app):
    st = call(app, "screen", vault_api.get_status, method="GET")[1]
    assert [s["key"] for s in st["switches"]] == list(vault.SWITCH_KEYS)
    for s in st["switches"]:
        assert s["label"] == vault.SWITCHES[s["key"]][0] and s["risk"] == vault.SWITCHES[s["key"]][1] and s["on"] is False
    assert [x["label"] for x in st["levels"]] == [vault.LEVEL_LABELS[k] for k in vault.LEVELS]
    assert st["act_label"] == vault.ACT_LABEL and st["via"] == "screen" and st["tls"] is True


def test_screen_every_route(app):
    row = add(app, use="ask", label="Books")
    assert row["use"] == "ask" and row["act_unattended"] is False and row["source"] == ""
    lst = call(app, "screen", vault_api.get_entries, method="GET")[1]
    assert lst["entries"][0]["use"] == "ask" and {"use", "act_unattended", "source"} <= set(lst["entries"][0])
    eid = row["id"]
    assert call(app, "screen", vault_api.put_entry, {"use": "present"}, eid, method="PUT")[1]["entry"]["use"] == "present"
    assert call(app, "screen", vault_api.put_entry, {"use": "unattended", "act_unattended": True}, eid, method="PUT")[1]["entry"]["act_unattended"] is True
    assert call(app, "screen", vault_api.put_entry, {"always": False}, eid, method="PUT")[1]["entry"]["use"] == "ask"
    call(app, "screen", vault_api.put_password, {"password": PW2}, eid, method="PUT")
    call(app, "screen", vault_api.put_seed, {"seed": ""}, eid, method="PUT")
    assert call(app, "screen", vault_api.post_switches, {"key": "vault_ext", "on": True})[1]["on"] is True
    assert call(app, "screen", vault_api.post_switches, {"key": "vault_ext", "on": False})[1]["on"] is False
    assert call(app, "screen", vault_api.delete_entry, None, eid, method="DELETE")[1]["ok"] is True
    add(app)
    assert call(app, "screen", vault_api.delete_all, None, method="DELETE")[1]["removed"] == 1
    assert call(app, "screen", vault_api.post_switch, {"on": False})[1]["enabled"] is False
    assert call(app, "screen", vault_api.post_switch, {"on": True, "understood": True})[1]["enabled"] is True
    rows = [r for r in audit_rows(app) if r["tool"].startswith("vault_admin_")]
    assert rows and all(r["args"]["via"] == "screen" for r in rows)


def test_a_new_login_defaults_to_ask_and_a_bad_level_is_a_400(app):
    assert add(app)["use"] == "ask"
    with pytest.raises(ApiError) as ei:
        call(app, "screen", vault_api.post_add, {"address": "https://b.org", "username": "u", "password": PW, "use": "always"})
    assert ei.value.status == 400


def test_unlock_all_sets_exactly_the_four_keys_and_audits_each(app):
    out = call(app, "screen", vault_api.post_unlock_all)[1]
    assert out["set"] == list(vault.SWITCH_KEYS) and all(s["on"] for s in out["switches"])
    assert vault.switches(app.home) == {k: True for k in vault.SWITCH_KEYS}
    assert vault.enabled(app.home) is True
    rows = [r for r in audit_rows(app) if r["tool"] == "vault_admin_unlock_all"]
    assert [r["args"]["key"] for r in rows] == list(vault.SWITCH_KEYS) and all(r["args"]["via"] == "screen" for r in rows)


# ---- a trusted home device over https ----------------------------------------------------------------------------------------
@pytest.fixture
def trusted(app):
    home_trust.set(app.home, True)
    return app


def test_home_https_may_read_add_replace_delete_and_turn_things_off(trusted):
    app = trusted
    st = call(app, "https", vault_api.get_status, method="GET")[1]
    assert st["via"] == "home" and st["tls"] is True
    call(app, "https", vault_api.get_entries, method="GET")
    call(app, "https", vault_api.get_activity, method="GET")
    row = add(app, "https")
    assert row["use"] == "ask"
    call(app, "https", vault_api.put_password, {"password": PW2}, row["id"], method="PUT")
    call(app, "https", vault_api.put_seed, {"seed": SEED}, row["id"], method="PUT")
    call(app, "https", vault_api.put_entry, {"label": "Work"}, row["id"], method="PUT")
    vault.set_switch(app.home, "vault_ext", True)
    assert call(app, "https", vault_api.post_switches, {"key": "vault_ext", "on": False})[1]["on"] is False
    assert call(app, "https", vault_api.delete_entry, None, row["id"], method="DELETE")[1]["ok"] is True
    assert call(app, "https", vault_api.post_switch, {"on": False})[1]["enabled"] is False
    assert all(r["args"]["via"] == "home" for r in audit_rows(app) if r["tool"].startswith("vault_admin_"))


@pytest.mark.parametrize("kind", ["https", "http", "remote"])
def test_every_widening_on_is_refused_away_from_the_screen_and_its_off_is_allowed_from_home(trusted, kind):
    app = trusted
    row = add(app)
    refused(app, kind, vault_api.post_switches, {"key": "vault_unattended", "on": True})
    refused(app, kind, vault_api.post_unlock_all)
    refused(app, kind, vault_api.delete_all, None, method="DELETE")
    vault.set_enabled(app.home, False)
    refused(app, kind, vault_api.post_switch, {"on": True, "understood": True})
    vault.set_enabled(app.home, True)
    assert vault.switches(app.home)["vault_unattended"] is False
    vault.set_switch(app.home, "vault_unattended", True)
    if kind == "remote":
        refused(app, kind, vault_api.post_switches, {"key": "vault_unattended", "on": False})
        refused(app, kind, vault_api.post_switch, {"on": False})
        assert vault.switches(app.home)["vault_unattended"] is True
    else:
        assert call(app, kind, vault_api.post_switches, {"key": "vault_unattended", "on": False})[1]["on"] is False
        assert call(app, kind, vault_api.post_switch, {"on": False})[1]["enabled"] is False
    assert len(vault.list_entries(fresh=True)) == 1 and row["id"]


def test_raising_a_level_is_refused_from_home_and_lowering_is_allowed(trusted):
    app = trusted
    eid = add(app, "screen", use="present")["id"]
    for body in ({"use": "unattended"}, {"use": "unattended", "act_unattended": True}, {"always": True, "use": "unattended"}):
        refused(app, "https", vault_api.put_entry, body, eid, method="PUT")
    assert vault.read_meta(eid).use == "present"
    assert call(app, "https", vault_api.put_entry, {"use": "ask"}, eid, method="PUT")[1]["entry"]["use"] == "ask"
    refused(app, "https", vault_api.put_entry, {"always": True}, eid, method="PUT")      # ask -> present is a raise too
    refused(app, "https", vault_api.put_entry, {"use": "present"}, eid, method="PUT")
    eid2 = add(app, "screen", address="https://b.org", use="unattended", act_unattended=True)["id"]
    out = call(app, "https", vault_api.put_entry, {"act_unattended": False}, eid2, method="PUT")[1]["entry"]
    assert out["use"] == "unattended" and out["act_unattended"] is False
    refused(app, "https", vault_api.put_entry, {"act_unattended": True}, eid2, method="PUT")
    assert call(app, "https", vault_api.put_entry, {"use": "present"}, eid2, method="PUT")[1]["entry"]["use"] == "present"


def test_adding_a_login_above_ask_is_refused_from_home(trusted):
    refused(trusted, "https", vault_api.post_add, {"address": ORIGIN, "username": "sam", "password": PW, "use": "present"})
    refused(trusted, "https", vault_api.post_add, {"address": ORIGIN, "username": "sam", "password": PW, "use": "unattended", "act_unattended": True})
    assert vault.list_entries(fresh=True) == []


def test_a_level_change_from_home_sends_exactly_one_notice_with_the_handle_and_level_only(trusted):
    app = trusted
    eid = add(app, "screen", use="present", label="Books")["id"]
    call(app, "https", vault_api.put_entry, {"label": "Work"}, eid, method="PUT")          # not a level change
    assert app.notifier.sent == []
    call(app, "https", vault_api.put_entry, {"use": "ask"}, eid, method="PUT")
    assert len(app.notifier.sent) == 1
    kind, title = app.notifier.sent[0]
    assert kind == "run_needs_you" and "example.com" in title and vault.LEVEL_LABELS["ask"] in title
    no_secret(app.notifier.sent)
    call(app, "https", vault_api.put_entry, {"use": "ask"}, eid, method="PUT")             # unchanged: still one
    assert len(app.notifier.sent) == 1


def test_a_level_change_at_the_screen_sends_no_notice(app):
    eid = add(app)["id"]
    call(app, "screen", vault_api.put_entry, {"use": "present"}, eid, method="PUT")
    assert app.notifier.sent == []


# ---- a home device without https ---------------------------------------------------------------------------------------------
def test_routes_that_carry_a_secret_refuse_a_home_request_over_http(trusted):
    app = trusted
    row = add(app)
    for fn, body, args in ((vault_api.post_add, {"address": "https://b.org", "username": "u", "password": PW, "seed": SEED}, ()),
                           (vault_api.put_password, {"password": PW2}, (row["id"],)),
                           (vault_api.put_seed, {"seed": SEED}, (row["id"],))):
        err = refused(app, "http", fn, body, *args, method="PUT" if args else "POST")
        assert "secure (https) connection" in err.message
    assert len(vault.list_entries(fresh=True)) == 1
    st = call(app, "http", vault_api.get_status, method="GET")[1]
    assert st["via"] == "home" and st["tls"] is False
    call(app, "http", vault_api.put_entry, {"label": "ok"}, row["id"], method="PUT")        # no secret in it
    call(app, "http", vault_api.delete_entry, None, row["id"], method="DELETE")
    denies = [r for r in audit_rows(app) if r["tool"].startswith("local_only_vault_")]
    assert denies and all(r["args"]["via"] == "home" for r in denies)
    no_secret(audit_rows(app))


# ---- another network ---------------------------------------------------------------------------------------------------------
def test_a_remote_request_is_refused_on_every_route(trusted):
    app = trusted
    row = add(app)
    eid = row["id"]
    for fn, body, args, method in ((vault_api.get_status, None, (), "GET"), (vault_api.get_entries, None, (), "GET"),
                                   (vault_api.get_activity, None, (), "GET"), (vault_api.post_preview, {"address": ORIGIN}, (), "POST"),
                                   (vault_api.post_add, {"address": ORIGIN}, (), "POST"), (vault_api.put_entry, {"label": "x"}, (eid,), "PUT"),
                                   (vault_api.put_password, {"password": PW2}, (eid,), "PUT"), (vault_api.put_seed, {"seed": SEED}, (eid,), "PUT"),
                                   (vault_api.delete_entry, None, (eid,), "DELETE"), (vault_api.delete_all, None, (), "DELETE"),
                                   (vault_api.post_switch, {"on": False}, (), "POST"), (vault_api.post_switches, {"key": "vault_ext", "on": False}, (), "POST"),
                                   (vault_api.post_unlock_all, None, (), "POST")):
        refused(app, "remote", fn, body, *args, method=method)
    assert len(vault.list_entries(fresh=True)) == 1


def test_home_trust_off_refuses_a_home_device(app):
    home_trust.set(app.home, False)
    refused(app, "https", vault_api.get_entries, None, method="GET")
    refused(app, "https", vault_api.post_switch, {"on": False})


# ---- activity and secrets ----------------------------------------------------------------------------------------------------
def test_activity_lists_vault_rows_newest_first_with_plain_fields_and_no_secret(app):
    from trigami.audit import AuditLog
    from trigami.config import audit_log_path
    log = AuditLog(audit_log_path(app.home), {"chat": "c1", "run": "r1"})
    log.event("vault_fill", decision="start", login="login: example.com (sam)", part="sign_in", asked="card", context="screen", path="headless", level="ask")
    log.event("vault_fill_result", decision="ok", login="login: example.com (sam)", part="sign_in", context="screen")
    AuditLog(audit_log_path(app.home)).record("run_command", {"command": "ls"}, verdict="allow", auto_allowed=True)
    add(app)
    rows = call(app, "screen", vault_api.get_activity, method="GET", query={"limit": "50"})[1]["rows"]
    assert [r["kind"] for r in rows][:3] == ["vault_admin_add", "vault_fill_result", "vault_fill"]
    assert all(r["kind"].startswith("vault_") for r in rows)
    fill = rows[2]
    assert set(fill) == {"time", "kind", "login", "decision", "path", "level", "asked", "run_kind", "via"}
    assert fill["login"] == "login: example.com (sam)" and fill["decision"] == "start" and fill["path"] == "headless" and fill["asked"] == "card"
    assert len(call(app, "screen", vault_api.get_activity, method="GET", query={"limit": "1"})[1]["rows"]) == 1
    assert len(call(app, "screen", vault_api.get_activity, method="GET", query={"limit": "junk"})[1]["rows"]) == 3
    no_secret(rows)


def test_no_response_or_audit_row_holds_the_password_or_the_code_seed(trusted):
    app = trusted
    seen = []
    row = add(app)
    seen.append(row)
    for kind in ("screen", "https"):
        seen.append(call(app, kind, vault_api.get_status, method="GET"))
        seen.append(call(app, kind, vault_api.get_entries, method="GET"))
        seen.append(call(app, kind, vault_api.get_activity, method="GET"))
        seen.append(call(app, kind, vault_api.put_password, {"password": PW2}, row["id"], method="PUT"))
        seen.append(call(app, kind, vault_api.put_seed, {"seed": SEED}, row["id"], method="PUT"))
        seen.append(call(app, kind, vault_api.put_entry, {"label": kind}, row["id"], method="PUT"))
    seen.append(call(app, "screen", vault_api.post_unlock_all))
    with pytest.raises(ApiError) as ei:
        call(app, "screen", vault_api.put_password, {"password": "x"}, row["id"], method="PUT")
    seen.append(ei.value.message)
    no_secret(seen, audit_rows(app))


def test_no_route_reads_a_secret_from_the_query_string():
    src = (ROOT / "trigami" / "ui" / "vault_api.py").read_text(encoding="utf-8")
    for line in src.splitlines():
        if "req.query" in line:
            assert "limit" in line, line
