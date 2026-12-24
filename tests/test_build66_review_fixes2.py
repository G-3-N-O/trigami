"""Build 66 (1.12.1), W4: the second security pass on main 7bdcf1b (N1, L1 to L6)."""
from pathlib import Path
from types import SimpleNamespace

import threading

import pytest

from trigami import tripwire as T
from trigami import wisdom as W
from trigami import wisdom_db as db
from trigami.registry import ModelEntry

from .test_build66_tripwire import _hash_of, add_lesson, home, ids, sql, wis  # noqa: F401

ROOT = Path(__file__).parent.parent


class TestN1:
    def test_a_replaced_tw_meta_holds_everything_and_the_scan_does_not_raise(self, home, tmp_path):
        from trigami.memory import MemoryStore
        w = wis(home)
        lid = add_lesson(w)
        ws = tmp_path / "ws"
        ws.mkdir()
        m = MemoryStore(ws, home)
        m.add_user("the user likes tea", scope="global")
        assert w._usable(w.get(lid)) and m.read("global")
        sql(home, "DROP TABLE tw_meta")
        sql(home, "CREATE TABLE tw_meta(key TEXT PRIMARY KEY)")
        T._clear(home)
        assert not w._usable(w.get(lid))  # lessons are not used
        assert m.read("global") == ""  # notes are not used
        for kind in T.KINDS:
            assert "anything" in T.held(home, kind), kind
        r = T.scan(home)  # no exception
        assert r["ledger"] == "broken" and r["restore"] is True and r.get("unreadable") is True
        n = T.notice(home)
        assert n["unreadable"] is True and n["count"] >= 1
        assert T.trust_restore(home)  # the local question re-baselines (and repairs the table)
        T._clear(home)
        assert T.held(home, "lesson") == {} and w._usable(w.get(lid)) and m.read("global")
        assert T.notice(home)["count"] == 0

    def test_a_garbage_tw_state_holds_everything_too(self, home):
        w = wis(home)
        lid = add_lesson(w)
        sql(home, "UPDATE tw_state SET counter='abc'")
        T._clear(home)
        assert not w._usable(w.get(lid))
        assert T.scan(home)["ledger"] == "broken"
        assert T.trust_restore(home)
        T._clear(home)
        assert w._usable(w.get(lid))

    def test_the_route_does_not_fail_when_the_record_is_unreadable(self, home):
        from trigami.ui import tripwire_api as api
        wis(home)
        sql(home, "DROP TABLE tw_meta")
        sql(home, "CREATE TABLE tw_meta(key TEXT PRIMARY KEY)")
        T._clear(home)
        code, n = api.get_tripwire(SimpleNamespace(home=home), None)
        assert code == 200 and n["unreadable"] is True

    def test_the_error_case_holds_every_kind(self, home, monkeypatch):
        wis(home)
        T._clear(home)

        def boom(*a, **k):
            raise RuntimeError("unreadable")
        monkeypatch.setattr(T, "_snapshot", boom)
        for kind in T.KINDS:
            assert T.HOLD_ALL in T.held(home, kind), kind
        assert T.setting_value(home, "auto_approve", "all") != "all"
        assert T.remote_flag(home, "allow_remote_wisdom", True) is False


class TestL2:
    def test_a_state_row_from_an_older_ledger_is_not_trusted(self, home):
        w = wis(home)
        lid = add_lesson(w)
        c = db.connect(home)
        old = [tuple(r) for r in c.execute("SELECT kind, key, hash, val, counter, mac FROM tw_state WHERE kind='lesson'")]
        c.close()
        sql(home, "UPDATE lessons SET pinned=1 WHERE id=?", lid)
        assert T.approve(home, f"lesson:{lid}", _hash_of(home, f"lesson:{lid}"))
        T._clear(home)
        assert ids(home) == set()
        for kind, key, h, val, counter, mac in old:  # put back a valid but superseded row
            sql(home, "UPDATE tw_state SET hash=?, val=?, counter=?, mac=? WHERE kind=? AND key=?", h, val, counter, mac, kind, key)
        T._clear(home)
        assert lid in T.held(home, "lesson")

    def test_pruning_keeps_the_live_records_trusted(self, home, monkeypatch):
        w = wis(home)
        lid = add_lesson(w)
        monkeypatch.setattr(T, "LOG_PRUNE_AT", 20)
        monkeypatch.setattr(T, "LOG_KEEP", 5)
        for i in range(30):
            w.set_setting("self_review", bool(i % 2))
        T._clear(home)
        c = db.connect(home)
        try:
            assert c.execute("SELECT COUNT(*) FROM tw_log").fetchone()[0] < 40
            assert T._chain_ok(c)
        finally:
            c.close()
        assert ids(home) == set() and lid not in T.held(home, "lesson")  # the lesson's old record was refreshed, not dropped

    def test_deleting_a_flagged_model_blesses_the_deletion(self, home, monkeypatch):
        from trigami.ui import api
        from trigami.ui.store import write_registry
        wis(home)
        reg = home / "models.toml"
        two = {"basalt": {"base_url": "http://10.0.0.54:8080/v1", "model": "m", "own_hardware": True, "own_hardware_for": "10.0.0.54"},
               "other": {"base_url": "http://127.0.0.1:9/v1", "model": "o"}}
        write_registry(reg, {"models": {"other": two["other"]}})
        T.use_registry(home, reg)
        write_registry(reg, {"models": two})
        entry = ModelEntry(name="basalt", base_url="http://10.0.0.54:8080/v1", own_hardware=True, own_hardware_for="10.0.0.54")
        T.bless(home, "model", "basalt", T.model_hash(entry), "1")
        assert T.model_held(home, entry) is False
        app = SimpleNamespace(home=home, model="other", registry_path=lambda: reg, registry=lambda: ({"other": object()}, "", reg),
                              config=SimpleNamespace(set_value=lambda *a: None, load=lambda: {}, _lock=threading.RLock(),
                                                     drop_reasoning=lambda n: None), models_arg=str(reg))
        monkeypatch.setattr(api, "_changed", lambda *a, **k: None)
        assert api.delete_model(app, None, "basalt")[0] == 200
        write_registry(reg, {"models": two})  # the same entry added again
        T._clear(home)
        assert T.model_held(home, entry) is True


class TestL3:
    def test_a_setting_is_grouped_only_when_an_older_version_ran(self, home):
        w = wis(home)
        add_lesson(w)
        c = db.connect(home)
        W._write_signed(c, "auto_approve", "all")  # a program with the key, not an older version
        c.close()
        T._clear(home)
        n = T.notice(home)
        assert n["older"] == [] and "setting:auto_approve" in {i["id"] for i in n["items"]}

    def test_the_group_never_loosens(self):
        assert T.looser("auto_approve", "all", "safe") and not T.looser("auto_approve", "off", "safe")
        assert T.looser("skill_draft_mode", "on", "ask") and not T.looser("skill_draft_mode", "ask", "on")
        assert T.looser("allow_remote_wisdom", "1", "0") and T.looser("self_review", "1", None)
        assert not T.looser("self_review", "0", "1")


class TestL4L5L1L6:
    def test_the_notice_says_no_store_while_the_in_memory_one_is_used(self, home):
        saved = list(T._store_override)
        try:
            T._store_override[:] = []
            wis(home)
            assert T.notice(home)["store"] is False
        finally:
            T._store_override[:] = saved

    def test_no_pytest_switch_in_production_code(self):
        assert "PYTEST_CURRENT_TEST" not in (ROOT / "trigami" / "tripwire.py").read_text(encoding="utf-8")

    def test_the_ledger_has_a_format_number(self, home):
        wis(home)
        c = db.connect(home)
        try:
            assert T._meta_get(c, "format") == str(T.FORMAT) == "1"
        finally:
            c.close()
        assert T.scan(home)["format"] == 1

    def test_the_help_page_says_a_recreated_home_asks_once(self):
        text = (ROOT / "trigami" / "ui" / "help" / "tripwire.md").read_text(encoding="utf-8")
        assert "A home recreated at the same path" in text and "asks once" in text
