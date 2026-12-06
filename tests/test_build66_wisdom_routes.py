"""Build 66 (1.12.1), worker W4, item 13: Wisdom delete from another device goes through the phone; feedback stays open."""
from types import SimpleNamespace

import pytest

from trigami.ui import wisdom_api as api
from trigami.ui.store import ApiError
from trigami.wisdom import Wisdom

NOW = 1_800_000_000.0


class Broker:
    def __init__(self, answer):
        self.answer, self.cards = answer, []

    def ask_phone_only(self, run_id, tool, shown, reason, rule, machine, timeout_s):
        self.cards.append((tool, shown, rule))
        return self.answer


@pytest.fixture
def env(tmp_path, monkeypatch):
    w = Wisdom(tmp_path, clock=lambda: NOW)
    why, row = w.add(scope="global", trigger={"tools": ["shell"]}, wrong="the build fails on stale caches", works="clear the cache folder first",
                     source="user")
    assert row, why
    state = SimpleNamespace(remote=False, setting=False, phone=True, answer=True)
    app = SimpleNamespace(home=tmp_path, broker=Broker(True), bus=None)
    monkeypatch.setattr("trigami.ui.remote_api._is_remote_request", lambda a: state.remote)
    monkeypatch.setattr("trigami.ui.localaccess.physically_remote", lambda a: state.remote)  # build 67: the one place that decides
    monkeypatch.setattr("trigami.remote.store.read_wisdom_setting", lambda home: state.setting)
    monkeypatch.setattr("trigami.ui.phone_api.bridge",
                        lambda a: SimpleNamespace(active=lambda: state.phone, blocked_reason=lambda: ""))
    monkeypatch.setattr(api, "_audit", lambda *a, **k: None)
    app.broker = Broker(None)
    state.app, state.lid, state.w = app, row["id"], w
    return state


def delete(st):
    st.app.broker.answer = st.answer
    return api.post_delete(st.app, None, {"id": st.lid})


def test_local_delete_is_unchanged(env):
    assert delete(env)[0] == 200
    assert env.w.all() == [] or all(x["id"] != env.lid for x in env.w.all())
    assert env.app.broker.cards == []


def test_remote_delete_is_refused_while_the_setting_is_off(env):
    env.remote = True
    with pytest.raises(ApiError) as e:
        delete(env)
    assert e.value.status == 403 and "Allow approving lessons" in str(e.value)
    assert any(x["id"] == env.lid for x in env.w.all())


def test_remote_delete_needs_a_phone(env):
    env.remote, env.setting, env.phone = True, True, False
    with pytest.raises(ApiError) as e:
        delete(env)
    assert e.value.status == 409
    assert any(x["id"] == env.lid for x in env.w.all())


def test_remote_delete_phone_says_no_or_nothing(env):
    env.remote, env.setting = True, True
    for answer in (False, None):
        env.answer = answer
        with pytest.raises(ApiError) as e:
            delete(env)
        assert e.value.status == 403
    assert any(x["id"] == env.lid for x in env.w.all())
    assert env.app.broker.cards and env.app.broker.cards[0][2] == "wisdom.approve_device"


def test_remote_delete_with_the_phone_yes(env):
    env.remote, env.setting = True, True
    assert delete(env)[0] == 200
    assert all(x["id"] != env.lid for x in env.w.all())
    assert "clear the cache folder" in env.app.broker.cards[0][1]


def test_remote_delete_of_a_missing_lesson_is_404(env):
    env.remote, env.setting = True, True
    env.lid = "nope"
    with pytest.raises(ApiError) as e:
        delete(env)
    assert e.value.status == 404


def test_feedback_from_another_device_stays_allowed(env):
    env.remote = True
    code, out = api.post_feedback(env.app, None, {"up": True, "run_id": "r" * 12})
    assert code == 200 and out["ok"]
