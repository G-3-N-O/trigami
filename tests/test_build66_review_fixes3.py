"""Build 66 (1.12.1), W4: the third security pass on main 87e4297 (P1, L-A, L-B, frozen builds)."""
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from trigami import tripwire as T
from trigami import wisdom_db as db

from .test_build66_tripwire import _hash_of, add_lesson, home, ids, sql, wis  # noqa: F401

ROOT = Path(__file__).parent.parent


def _fill(home, n, kind="meta"):
    """n live ledger items of a kind the snapshots never look at (so they are only ever 'live records')."""
    c = db.connect(home)
    try:
        c.execute("BEGIN IMMEDIATE")
        db_id = T._db_id(c)
        for i in range(n):
            T._append(c, db_id, kind, f"item-{i}", T._sha("x", i), None)
        c.execute("COMMIT")
        return db_id
    finally:
        c.close()


def _churn(home, db_id, rounds, per_round=50):
    c = db.connect(home)
    try:
        for r in range(rounds):
            c.execute("BEGIN IMMEDIATE")
            for i in range(per_round):
                T._append(c, db_id, "meta", "churn", T._sha("c", r, i), None)
            T._prune(c, db_id)
            c.execute("COMMIT")
    finally:
        c.close()


def _trusted(home, kind="meta"):
    c = db.connect(home)
    try:
        return len(T._states(c, T._db_id(c), (kind,)).get(kind, {})), T._chain_ok(c)
    finally:
        c.close()


class TestP1:
    def test_pruning_with_more_live_items_than_the_tail_keeps_them_all_trusted(self, home, monkeypatch):
        wis(home)
        monkeypatch.setattr(T, "LOG_KEEP", 10)
        monkeypatch.setattr(T, "LOG_PRUNE_AT", 30)
        monkeypatch.setattr(T, "LOG_MARGIN", 5)
        db_id = _fill(home, 25)
        _churn(home, db_id, rounds=6, per_round=20)
        live, chain = _trusted(home)
        assert live == 27 and chain  # the 25 items, the churning one and the baseline record: every one still has its newest record
        c = db.connect(home)
        try:
            assert c.execute("SELECT COUNT(*) FROM tw_log").fetchone()[0] < 200  # and the log did get pruned
        finally:
            c.close()

    def test_a_realistic_size_pruned_twice_holds_nothing(self, home):
        w = wis(home)
        add_lesson(w)
        db_id = _fill(home, 2500)
        before = None
        for _ in range(2):  # enough writes to prune twice at the real limits
            _churn(home, db_id, rounds=1, per_round=T.LOG_PRUNE_AT + 600)
            c = db.connect(home)
            try:
                before = c.execute("SELECT COUNT(*) FROM tw_log").fetchone()[0]
            finally:
                c.close()
        live, chain = _trusted(home)
        assert live == 2502
        assert chain
        assert before < 2 * (2500 + T.LOG_MARGIN) + T.LOG_PRUNE_AT + 700
        T._clear(home)
        assert T.held(home, "lesson") == {} and ids(home) == set()


class TestLA:
    def _two_writes(self, w):
        lid = add_lesson(w)
        add_lesson(w, wrong="a second thing breaks", works="do the second fix")
        return lid

    def test_a_broken_chain_holds_everything_and_the_banner_says_so(self, home):
        w = wis(home)
        lid = self._two_writes(w)
        assert w._usable(w.get(lid))
        sql(home, "UPDATE tw_log SET hash='x' WHERE counter=(SELECT MAX(counter) FROM tw_log)")
        T._clear(home)
        assert not w._usable(w.get(lid))
        assert T.HOLD_ALL in T.held(home, "setting")
        assert T.notice(home)["ledger"] == "broken"

    def test_cutting_the_newest_records_and_putting_back_an_older_state_row_does_not_trust_it(self, home):
        w = wis(home)
        lid = add_lesson(w)
        c = db.connect(home)
        old_state = [tuple(r) for r in c.execute("SELECT kind, key, hash, val, counter, mac FROM tw_state WHERE kind='lesson'")]
        old_head = tuple(c.execute("SELECT counter, mac FROM tw_head").fetchone())
        c.close()
        sql(home, "UPDATE lessons SET pinned=1 WHERE id=?", lid)
        assert T.approve(home, f"lesson:{lid}", _hash_of(home, f"lesson:{lid}"))
        # the attacker cuts the log back to the earlier head and puts the earlier signed row back
        sql(home, "DELETE FROM tw_log WHERE counter > ?", old_head[0])
        sql(home, "UPDATE tw_head SET counter=?, mac=?", old_head[0], old_head[1])
        for kind, key, h, val, counter, mac in old_state:
            sql(home, "UPDATE tw_state SET hash=?, val=?, counter=?, mac=? WHERE kind=? AND key=?", h, val, counter, mac, kind, key)
        T._clear(home)
        assert T.HOLD_ALL in T.held(home, "lesson")  # the head is behind the secret store's: a pending restore holds everything
        assert not w._usable(w.get(lid))
        assert T.notice(home)["restore"] is True
        assert T.trust_restore(home)
        T._clear(home)
        assert T.held(home, "lesson") == {}

    def test_benign_cases_do_not_hold_anything(self, home):
        w = wis(home)
        lid = self._two_writes(w)
        w.set_setting("auto_approve", "off")
        w.set_setting("auto_approve", "safe")
        T._clear(home)
        assert T.held(home, "lesson") == {} and T.held(home, "setting") == {} and w._usable(w.get(lid))
        assert T.notice(home)["count"] == 0 and T.notice(home)["ledger"] == "ok"


class TestLB:
    def test_an_edit_leaves_a_held_flag_and_its_binding_in_the_file_and_does_not_bless_it(self, home, monkeypatch):
        from trigami import memory_pictures as mp
        from trigami.registry import ModelEntry
        from trigami.ui import api
        from trigami.ui.store import read_raw_registry, write_registry
        wis(home)
        reg = home / "models.toml"
        write_registry(reg, {"models": {"basalt": {"base_url": "http://10.0.0.54:8080/v1", "model": "m"}}})
        T.use_registry(home, reg)
        write_registry(reg, {"models": {"basalt": {"base_url": "http://10.0.0.54:8080/v1", "model": "m", "own_hardware": True,
                                                   "own_hardware_for": "10.0.0.54"}}})
        T._clear(home)
        app = SimpleNamespace(home=home, models_arg=str(reg), model="basalt", registry_path=lambda: reg, registry=lambda: ({"basalt": object()}, "", reg), set_registry_path=lambda p: None)
        monkeypatch.setattr(api, "_changed", lambda *a, **k: None)
        monkeypatch.setattr(api, "_local_only", lambda *a, **k: (_ for _ in ()).throw(AssertionError("keeping a flag is not local-only work")))
        api.put_model(app, SimpleNamespace(body={"base_url": "http://10.0.0.54:8080/v1", "model": "m", "timeout": 50}), "basalt")
        e = read_raw_registry(reg)["models"]["basalt"]
        assert e.get("own_hardware") is True and e.get("own_hardware_for") == "10.0.0.54"  # unchanged in the file
        T._clear(home)
        entry = ModelEntry(name="basalt", base_url="http://10.0.0.54:8080/v1", own_hardware=True, own_hardware_for="10.0.0.54")
        assert T.model_held(home, entry) is True  # and still not trusted: it reads as off
        assert mp.references_allowed(entry, home) is False


class TestFrozen:
    def test_a_packaged_build_ignores_the_test_variable(self, monkeypatch):
        monkeypatch.setenv("TRIGAMI_TEST_MEMORY_STORE", "1")
        saved = list(T._store_override)
        try:
            T._store_override[:] = []
            assert T._store() is T._memory_store
            monkeypatch.setattr("trigami.frozen.is_frozen", lambda: True)
            monkeypatch.setattr("trigami.providers.keystore.store", lambda: "the real store")
            assert T._store() == "the real store"
        finally:
            T._store_override[:] = saved
