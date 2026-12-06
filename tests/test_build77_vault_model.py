"""Build 77, W2a: the saved-logins data model and the wider switches (trigami/vault.py, trigami/tripwire.py keys).

Everything runs against a fake Credential Manager and a temp Wisdom home; the password is made up and nothing real is touched."""
from __future__ import annotations

import hmac
import json
from types import SimpleNamespace

import pytest

from trigami import redact, tripwire, vault
from trigami.providers import keystore

PW = "Correct-Horse-Practice-7731"
ORIGIN = "https://example.com"
NEW_KEYS = ("vault_ext", "vault_visible", "vault_unattended", "vault_braveheart")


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
    redact._registered.clear()
    redact._pinned.clear()
    monkeypatch.setattr(vault, "shell_busy", lambda: False)
    yield
    vault.clear_memory()
    redact._registered.clear()
    redact._pinned.clear()
    vault._browsers.clear()


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    h.mkdir()
    return h


def read_meta_v69(entry_id):
    """build 69's read_meta (git show 641ded6:trigami/vault.py), with a plain namespace for its Entry: what 1.15.x would see."""
    st = vault._store()
    raw = st.get(f"meta:{entry_id}")
    if raw is None:
        return None
    try:
        m = json.loads(raw)
        good = (isinstance(m, dict) and m.get("v") == 1 and m.get("id") == entry_id and isinstance(m.get("mac"), str)
                and hmac.compare_digest(m["mac"], vault.sign_meta(m)))
        origin, err = vault.normalize_origin(m.get("origin")) if good else ("", "x")
        if not good or err or origin != m.get("origin"):
            return SimpleNamespace(ok=False)
        return SimpleNamespace(id=entry_id, origin=origin, username=str(m.get("username", "")), label=str(m.get("label", "")),
                               always=m.get("always") is True, has_totp=m.get("has_totp") is True, mac=m["mac"], ok=True)
    except Exception:
        return SimpleNamespace(ok=False)


# ---- the switches ---------------------------------------------------------------------------------------------------------
def test_contract_texts_and_names():
    assert vault.PATHS == ("headless", "visible", "ext") and vault.LEVELS == ("ask", "present", "unattended")
    assert vault.SWITCH_KEYS == NEW_KEYS and set(vault.SWITCHES) == set(NEW_KEYS)
    assert all(len(v) == 2 and v[0] and v[1].endswith(".") for v in vault.SWITCHES.values())
    assert vault.LEVEL_LABELS == {"ask": "Ask me once per chat", "present": "Use without asking while I am here",
                                  "unattended": "Use without asking, even when nobody is watching"}
    assert vault.ACT_LABEL == "May also post, send, delete and download when nobody is watching"


def test_tripwire_lists_the_new_keys_with_default_off_and_a_label():
    for k in NEW_KEYS:
        assert k in tripwire.SETTING_KEYS and tripwire.SETTING_DEFAULT[k] == "0"
        assert tripwire.looser(k, "1", None) is True and tripwire.looser(k, "0", "1") is False


def test_switches_read_off_by_default(home, store):
    assert vault.switches(home) == {k: False for k in NEW_KEYS}


def test_switch_set_and_unset(home, store):
    assert vault.set_switch(home, "vault_ext", True) is True
    assert vault.switch(home, "vault_ext") is True and vault.switch(home, "vault_visible") is False
    assert vault.switches(home)["vault_ext"] is True
    assert vault.set_switch(home, "vault_ext", False) is False and vault.switch(home, "vault_ext") is False


def test_switch_unknown_key_reads_off_and_cannot_be_set(home, store):
    assert vault.switch(home, "vault_enabled") is False and vault.switch(home, "nope") is False
    with pytest.raises(ValueError):
        vault.set_switch(home, "vault_src_moatkey", True)
    with pytest.raises(ValueError):
        vault.set_switch(home, "vault_enabled", True)


def test_switch_reads_off_without_credential_manager(home, store):
    vault.set_switch(home, "vault_ext", True)
    keystore.use_vault_store(None)
    assert vault.switch(home, "vault_ext") is False


def test_switch_reads_off_when_the_stored_value_is_changed_outside(home, store):
    from trigami import wisdom_db
    vault.set_switch(home, "vault_visible", False)
    c = wisdom_db.connect(home)
    try:
        c.execute("UPDATE meta SET value='1' WHERE key=?", ("vault_visible",))   # a program that can only write the database
        c.commit()
    finally:
        c.close()
    assert vault.switch(home, "vault_visible") is False


def test_switch_reads_off_when_the_mac_is_wrong(home, store):
    from trigami import wisdom_db
    vault.set_switch(home, "vault_visible", True)
    assert vault.switch(home, "vault_visible") is True
    c = wisdom_db.connect(home)
    try:
        for suffix in ("_mac", "_mac2"):
            c.execute("UPDATE meta SET value='00' WHERE key=?", ("vault_visible" + suffix,))
        c.commit()
    finally:
        c.close()
    assert vault.switch(home, "vault_visible") is False


def test_switch_reads_off_when_unsigned(home, store):
    from trigami import wisdom_db
    vault.set_switch(home, "vault_braveheart", True)
    c = wisdom_db.connect(home)
    try:
        c.execute("DELETE FROM meta WHERE key LIKE 'vault_braveheart_%'")
        c.commit()
    finally:
        c.close()
    assert vault.switch(home, "vault_braveheart") is False   # a bare "1" with no MAC never reads on


def test_switch_reads_off_while_the_tripwire_holds_it(home, store, monkeypatch):
    vault.set_switch(home, "vault_unattended", True)
    assert vault.switch(home, "vault_unattended") is True
    monkeypatch.setattr(tripwire, "held", lambda h, kind: {"vault_unattended"})
    assert vault.switch(home, "vault_unattended") is False
    monkeypatch.setattr(tripwire, "held", lambda h, kind: {tripwire.HOLD_ALL})
    assert vault.switch(home, "vault_unattended") is False


def test_switch_reads_off_on_any_error(home, store, monkeypatch):
    vault.set_switch(home, "vault_ext", True)

    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(tripwire, "held", boom)
    assert vault.switch(home, "vault_ext") is False


def test_turning_a_switch_off_clears_memory_and_closes_filled_browsers(home, store):
    closed = []

    class Bt:
        def close(self):
            closed.append(1)
    bt = Bt()
    vault._browsers.add(bt)
    vault._yes[("c", "screen", "o", "e")] = "m"
    vault.set_switch(home, "vault_ext", True)
    assert vault._yes and not closed          # turning on leaves them alone
    vault.set_switch(home, "vault_ext", False)
    assert not vault._yes and closed == [1]


def test_unlock_all_sets_exactly_the_four_keys(home, store):
    e = vault.add_entry(ORIGIN, "sam", PW)
    assert vault.enabled(home) is False
    assert vault.unlock_all(home) == list(NEW_KEYS)
    assert vault.switches(home) == {k: True for k in NEW_KEYS}
    assert vault.enabled(home) is False                      # the master switch is untouched
    assert vault.read_meta(e.id).use == "ask"                # and so is every login's level


# ---- Entry and records ----------------------------------------------------------------------------------------------------
def test_new_login_defaults_and_row_fields(home, store):
    e = vault.add_entry(ORIGIN, "sam", PW)
    assert (e.use, e.act_unattended, e.source, e.always) == ("ask", False, "", False)
    r = e.row()
    assert (r["use"], r["act_unattended"], r["source"], r["always"]) == ("ask", False, "", False)
    with pytest.raises(Exception):
        e.use = "present"                                     # frozen
    m = json.loads(store.d[f"meta:{e.id}"])
    assert m["v"] == 1 and m["use"] == "ask" and m["always"] is False and m["act_unattended"] is False and m["source"] == ""


def test_levels_round_trip_and_always_follows(home, store):
    p = vault.add_entry(ORIGIN, "a", PW, use="present")
    u = vault.add_entry("https://example.org", "b", PW, use="unattended", act_unattended=True)
    n = vault.add_entry("https://example.net", "c", PW, use="present", act_unattended=True)   # a tick without unattended is dropped
    assert (p.use, p.always, p.act_unattended) == ("present", True, False)
    assert (u.use, u.always, u.act_unattended) == ("unattended", True, True)
    assert (n.use, n.always, n.act_unattended) == ("present", True, False)
    assert json.loads(store.d[f"meta:{n.id}"])["act_unattended"] is False
    with pytest.raises(ValueError):
        vault.add_entry("https://example.io", "d", PW, use="root")


def test_update_entry_levels_always_and_resign(home, store):
    e = vault.add_entry(ORIGIN, "sam", PW)
    e = vault.update_entry(e.id, use="unattended", act_unattended=True)
    assert (e.use, e.always, e.act_unattended) == ("unattended", True, True)
    e = vault.update_entry(e.id, use="present")                # leaving unattended drops the tick
    assert (e.use, e.always, e.act_unattended) == ("present", True, False)
    e = vault.update_entry(e.id, always=False)
    assert (e.use, e.always) == ("ask", False)
    e = vault.update_entry(e.id, always=True)
    assert (e.use, e.always) == ("present", True)
    e = vault.update_entry(e.id, always=False, use="unattended")   # `use` wins
    assert e.use == "unattended" and e.always is True and e.act_unattended is False
    e = vault.update_entry(e.id, act_unattended=True)           # the tick alone, level kept
    assert e.use == "unattended" and e.act_unattended is True
    e = vault.update_entry(e.id, label="Work")                 # an unrelated edit keeps level and tick
    assert (e.use, e.act_unattended, e.label) == ("unattended", True, "Work")
    assert e.ok and vault.read_secret(e)["password"] == PW     # re-signed: the secret still verifies
    with pytest.raises(ValueError):
        vault.update_entry(e.id, use="root")


def test_upgrade_a_build_69_record_reads_from_always(home, store):
    for always, want in ((False, "ask"), (True, "present")):
        eid = f"{0 if always else 1:016x}"
        meta = {"v": 1, "id": eid, "origin": ORIGIN, "username": "u", "label": "", "always": always, "has_totp": False, "created": "2026-01-01"}
        meta["mac"] = vault.sign_meta(meta)
        store.d[f"meta:{eid}"] = json.dumps(meta)
        e = vault.read_meta(eid)
        assert e.ok and e.use == want and e.always is always and e.act_unattended is False and e.source == ""


def test_unknown_use_reads_ask_and_the_tick_needs_unattended(home, store):
    cases = [({"use": "root", "always": True}, "ask", False), ({"use": 7}, "ask", False),
             ({"use": "present", "act_unattended": True}, "present", False),
             ({"use": "unattended", "act_unattended": "yes"}, "unattended", False),
             ({"use": "unattended", "act_unattended": True}, "unattended", True)]
    for i, (extra, use, tick) in enumerate(cases):
        eid = f"{i + 10:016x}"
        meta = {"v": 1, "id": eid, "origin": ORIGIN, "username": "u", "label": "", "always": False, "has_totp": False, "created": "2026-01-01", **extra}
        meta["mac"] = vault.sign_meta(meta)
        store.d[f"meta:{eid}"] = json.dumps(meta)
        e = vault.read_meta(eid)
        assert (e.use, e.act_unattended) == (use, tick), extra


def test_a_changed_field_breaks_the_signature(home, store):
    e = vault.add_entry(ORIGIN, "sam", PW)
    m = json.loads(store.d[f"meta:{e.id}"])
    m["use"] = "unattended"                                    # raised by hand without re-signing
    store.d[f"meta:{e.id}"] = json.dumps(m)
    assert vault.read_meta(e.id).ok is False


def test_rollback_a_build_77_record_verifies_under_build_69(home, store):
    for use, tick in (("ask", False), ("present", False), ("unattended", True)):
        e = vault.add_entry(f"https://{use}.example.com", "sam", PW, use=use, act_unattended=tick)
        old = read_meta_v69(e.id)
        assert old.ok and old.always is (use != "ask") and old.username == "sam" and old.origin == e.origin
    e = vault.update_entry(e.id, use="ask")                    # an edit re-signs; still readable
    assert read_meta_v69(e.id).ok and read_meta_v69(e.id).always is False
    assert json.loads(store.d[f"meta:{e.id}"])["v"] == 1


# ---- is_raise -------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("cur,tick,new,new_tick,raised", [
    ("ask", False, None, None, False),
    ("ask", False, "ask", None, False),
    ("ask", False, "present", None, True),
    ("ask", False, "unattended", None, True),
    ("present", False, "ask", None, False),
    ("present", False, "present", None, False),
    ("present", False, "unattended", None, True),
    ("unattended", False, "present", None, False),
    ("unattended", False, "unattended", None, False),
    ("unattended", False, None, True, True),           # the tick going on is a raise
    ("unattended", True, None, False, False),          # off is not
    ("unattended", True, None, True, False),           # unchanged
    ("unattended", True, "present", True, False),      # lowering the level drops the tick
    ("present", False, None, True, False),             # a tick without unattended means nothing
    ("ask", False, "bogus", None, True),               # unknown counts as a raise
])
def test_is_raise_table(home, store, cur, tick, new, new_tick, raised):
    e = vault.add_entry(ORIGIN, "sam", PW, use=cur, act_unattended=tick)
    assert vault.is_raise(e, new, new_tick) is raised


# ---- the made-up password never shows up ----------------------------------------------------------------------------------
def test_the_password_never_appears_in_a_row_handle_or_meta(home, store):
    e = vault.add_entry(ORIGIN, "sam", PW, label="Work", use="unattended", act_unattended=True)
    e = vault.update_entry(e.id, use="present")
    assert PW not in json.dumps(e.row()) and PW not in e.handle() and PW not in repr(e)
    assert PW not in store.d[f"meta:{e.id}"]
    assert all(PW not in json.dumps(x.row()) for x in vault.list_entries(fresh=True))
