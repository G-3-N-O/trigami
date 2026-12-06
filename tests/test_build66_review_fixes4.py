"""Build 66 (1.12.1), W4: the fourth pass on main 0ae9c41 (a moved entry keeps its old flag binding; head and log read in one snapshot)."""
from types import SimpleNamespace

import pytest

from trigami import tripwire as T
from trigami import wisdom_db as db

from .test_build66_tripwire import add_lesson, home, ids, wis  # noqa: F401


def _setup(home, monkeypatch, own_extra=None):
    from trigami.ui import api
    from trigami.ui.store import write_registry
    wis(home)
    reg = home / "models.toml"
    write_registry(reg, {"models": {"basalt": {"base_url": "http://10.0.0.54:8080/v1", "model": "m"}}})
    T.use_registry(home, reg)
    flagged = {"base_url": "http://10.0.0.54:8080/v1", "model": "m", "own_hardware": True, "own_hardware_for": "10.0.0.54"}
    write_registry(reg, {"models": {"basalt": flagged}})
    from trigami.registry import ModelEntry
    entry = ModelEntry(name="basalt", base_url="http://10.0.0.54:8080/v1", own_hardware=True, own_hardware_for="10.0.0.54")
    T.bless(home, "model", "basalt", T.model_hash(entry), "1")  # the screen recorded it earlier
    T._clear(home)
    app = SimpleNamespace(home=home, models_arg=str(reg), model="basalt", registry_path=lambda: reg, registry=lambda: ({"basalt": object()}, "", reg), set_registry_path=lambda p: None,
                          bind_host="127.0.0.1")
    monkeypatch.setattr(api, "_changed", lambda *a, **k: None)
    return api, app, reg


class TestMovedEntry:
    def test_a_local_move_without_the_flag_in_the_request_keeps_the_old_binding_and_blesses_nothing(self, home, monkeypatch):
        from trigami import memory_pictures as mp
        from trigami.registry import ModelEntry
        from trigami.ui.store import read_raw_registry
        api, app, reg = _setup(home, monkeypatch)
        monkeypatch.setattr(api, "_local_only", lambda *a, **k: None)  # this computer's own screen
        api.put_model(app, SimpleNamespace(body={"base_url": "http://10.0.0.99:8080/v1", "model": "m"}), "basalt")  # moved, flag not in the request
        e = read_raw_registry(reg)["models"]["basalt"]
        assert e["own_hardware"] is True and e["own_hardware_for"] == "10.0.0.54"  # written back with its OLD binding
        T._clear(home)
        moved = ModelEntry(name="basalt", base_url="http://10.0.0.99:8080/v1", own_hardware=True, own_hardware_for="10.0.0.54")
        assert T.model_held(home, moved) is True  # nothing recorded the new address
        assert mp.references_allowed(moved, home) is False

    def test_an_explicit_on_from_this_screen_rebinds_and_blesses(self, home, monkeypatch):
        from trigami import memory_pictures as mp
        from trigami.registry import ModelEntry
        from trigami.ui.store import read_raw_registry
        api, app, reg = _setup(home, monkeypatch)
        monkeypatch.setattr(api, "_local_only", lambda *a, **k: None)
        api.put_model(app, SimpleNamespace(body={"base_url": "http://10.0.0.99:8080/v1", "model": "m", "own_hardware": True}), "basalt")
        e = read_raw_registry(reg)["models"]["basalt"]
        assert e["own_hardware"] is True and e["own_hardware_for"] == "10.0.0.99"
        T._clear(home)
        moved = ModelEntry(name="basalt", base_url="http://10.0.0.99:8080/v1", own_hardware=True, own_hardware_for="10.0.0.99")
        assert T.model_held(home, moved) is False and mp.references_allowed(moved, home) is True


class TestOneSnapshot:
    def test_a_commit_between_the_head_read_and_the_log_read_holds_nothing(self, home, monkeypatch):
        w = wis(home)
        lid = add_lesson(w)
        T._clear(home)
        real_head = T._head
        armed = {"on": True}

        def head_then_write(c):
            h = real_head(c)
            if armed["on"]:
                armed["on"] = False  # a second connection commits a new record right after the head was read
                c2 = db.connect(home)
                try:
                    c2.execute("BEGIN IMMEDIATE")
                    T._append(c2, T._db_id(c2), "meta", "interleaved", T._sha("x"), None)
                    c2.execute("COMMIT")
                finally:
                    c2.close()
            return h
        monkeypatch.setattr(T, "_head", head_then_write)
        c = db.connect(home)
        try:
            assert T._chain_ok(c) is True  # one read transaction: the new record is not seen, the chain is consistent
        finally:
            c.close()
        monkeypatch.setattr(T, "_head", real_head)
        T._clear(home)
        assert T.held(home, "lesson") == {} and w._usable(w.get(lid))
        assert ids(home) == set()

    def test_held_itself_survives_a_write_between_its_reads(self, home, monkeypatch):
        w = wis(home)
        lid = add_lesson(w)
        T._clear(home)
        T._chain_cache.clear()
        real_head = T._head
        calls = {"n": 0}

        def head_then_write(c):
            h = real_head(c)
            calls["n"] += 1
            if calls["n"] == 3:  # somewhere in held(): another process commits
                c2 = db.connect(home)
                try:
                    c2.execute("BEGIN IMMEDIATE")
                    T._append(c2, T._db_id(c2), "meta", "interleaved", T._sha("y"), None)
                    c2.execute("COMMIT")
                finally:
                    c2.close()
            return h
        monkeypatch.setattr(T, "_head", head_then_write)
        res = T.held(home, "lesson")
        monkeypatch.setattr(T, "_head", real_head)
        assert T.HOLD_ALL not in res and lid not in res
