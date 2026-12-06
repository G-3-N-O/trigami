"""Build 66 (1.12.1), W4, D2: the tripwire routes (this computer, another device, the phone)."""
from types import SimpleNamespace

import pytest

from trigami import tripwire as T

from .test_build66_tripwire import add_lesson, home, sql, wis  # noqa: F401


@pytest.fixture
def env(home, monkeypatch):  # noqa: F811
    from trigami.ui import tripwire_api as api
    state = SimpleNamespace(remote=False, setting=False, answer=True)
    app = SimpleNamespace(home=home, bind_host="127.0.0.1", broker=SimpleNamespace(ask_phone_only=lambda *a, **k: state.answer))
    monkeypatch.setattr("trigami.ui.remote_api._is_remote_request", lambda a: state.remote)
    monkeypatch.setattr("trigami.ui.console_link.request_is_remote", lambda: state.remote)
    monkeypatch.setattr("trigami.remote.store.read_wisdom_setting", lambda h: state.setting)
    monkeypatch.setattr("trigami.ui.phone_api.bridge", lambda a: SimpleNamespace(active=lambda: True, blocked_reason=lambda: ""))
    monkeypatch.setattr(api, "_audit", lambda *a, **k: None)
    state.app, state.api = app, api
    return state


def hash_of(home, iid):
    return next(i["hash"] for i in T.scan(home)["items"] if i["id"] == iid)


def forge(home, lid):
    sql(home, "INSERT INTO lessons(id, problem, fix, scope, trig, status, approval, source, created, updated, last_used, error, tags, software, version, "
              "verified_by, user_edited, pinned, shown, helped, unhelped, thumbs_up, thumbs_down, score) "
              f"VALUES('{lid}', 'a plain problem', 'a plain fix', 'global', '{{}}', 'pending', '', 'user', 1, 1, 1, '', '', '', '', '', 0, 0, 0, 0, 0, 0, 0, 0)")
    T._clear(home)


def test_get_approve_delete_on_this_computer(home, env):
    add_lesson(wis(home))
    forge(home, "r1")
    forge(home, "r2")
    code, n = env.api.get_tripwire(env.app, None)
    assert code == 200 and {i["id"] for i in n["items"]} == {"lesson:r1", "lesson:r2"} and n["count"] == 2
    assert env.api.post_approve(env.app, None, {"id": "lesson:r1", "hash": hash_of(home, "lesson:r1")})[1]["count"] == 1
    assert env.api.post_delete(env.app, None, {"id": "lesson:r2", "hash": hash_of(home, "lesson:r2")})[1]["count"] == 0
    with pytest.raises(Exception) as e:
        env.api.post_approve(env.app, None, {"id": "lesson:nope", "hash": "0" * 64})
    assert getattr(e.value, "status", 0) == 404


def test_another_device_needs_the_switch_and_the_phone_and_never_for_a_setting(home, env):
    add_lesson(wis(home))
    forge(home, "r3")
    sql(home, "UPDATE meta SET value='all' WHERE key='auto_approve'")
    T._clear(home)
    env.remote = True
    for iid in ("setting:auto_approve", "lesson:r3"):
        with pytest.raises(Exception) as e:
            env.api.post_approve(env.app, None, {"id": iid, "hash": hash_of(home, iid)})
        assert getattr(e.value, "status", 0) == 403, iid
    env.setting = True  # remote approval is on: a text-only lesson goes through the phone; a setting never does
    with pytest.raises(Exception) as e:
        env.api.post_approve(env.app, None, {"id": "setting:auto_approve", "hash": hash_of(home, "setting:auto_approve")})
    assert e.value.status == 403
    env.answer = False
    with pytest.raises(Exception) as e:
        env.api.post_approve(env.app, None, {"id": "lesson:r3", "hash": hash_of(home, "lesson:r3")})
    assert e.value.status == 403
    env.answer = True
    assert env.api.post_approve(env.app, None, {"id": "lesson:r3", "hash": hash_of(home, "lesson:r3")})[0] == 200


def test_trust_restore_is_local_only_and_older_works(home, env):
    add_lesson(wis(home))
    env.remote = True
    with pytest.raises(Exception) as e:
        env.api.post_trust_restore(env.app, None, {"what": "restore"})
    assert e.value.status == 403
    env.remote = False
    assert env.api.post_trust_restore(env.app, None, {"what": "older", "items": []})[1]["count"] == 0
