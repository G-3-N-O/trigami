"""Build 69 R7-B: a screen-read chat and cloud models, Telegram answers, the Memory index, the memory-carry record."""
import inspect
from types import SimpleNamespace

import pytest

from trigami.eyes import model as eyes_model
from trigami.policy import Policy
from trigami.tools import Toolbox
from trigami.ui import runner as runner_mod
from trigami.ui import telegram_api
from trigami.ui.runner import Runner


def _screen_chat():
    return {"id": "c1", "workspace": "", "turns": [{"task": "t", "final": "from the screen", "desktop": True}]}


def _runner_for(rec, tmp_path):
    fake = SimpleNamespace(app=SimpleNamespace(chats=SimpleNamespace(record=rec)), chat_record=None)
    tb = Toolbox(tmp_path)
    tb.desktop_provider = SimpleNamespace()
    return fake, SimpleNamespace(toolbox=tb, policy=Policy(tmp_path))


def test_a_screen_chat_with_a_cloud_main_model_ends_before_any_model_call(tmp_path, monkeypatch):
    fake, s = _runner_for(_screen_chat(), tmp_path)
    fake.app._eyes_cloud_ok = False
    monkeypatch.setattr(eyes_model, "is_cloud", lambda e: True)
    with pytest.raises(runner_mod._ScreenChatRefused) as err:
        Runner._apply_chat_desktop_read(fake, s, object())
    assert str(err.value) == runner_mod.SCREEN_CHAT_CLOUD_WORDS
    fake.app._eyes_cloud_ok = True  # the person allowed cloud for the screen: the run goes on, marked as a screen read
    Runner._apply_chat_desktop_read(fake, s, object())
    assert s.toolbox.desktop_read is True


def test_a_screen_chat_with_a_local_model_goes_on(tmp_path, monkeypatch):
    fake, s = _runner_for(_screen_chat(), tmp_path)
    monkeypatch.setattr(eyes_model, "is_cloud", lambda e: False)
    Runner._apply_chat_desktop_read(fake, s, object())
    assert s.toolbox.desktop_read is True


def test_a_chat_without_a_screen_turn_may_use_a_cloud_model(tmp_path, monkeypatch):
    fake, s = _runner_for({"id": "c", "turns": [{"task": "t", "final": "f"}]}, tmp_path)
    monkeypatch.setattr(eyes_model, "is_cloud", lambda e: True)
    Runner._apply_chat_desktop_read(fake, s, object())
    assert not getattr(s.toolbox, "desktop_read", False)


def test_the_run_catches_the_refusal_before_the_model():
    src = inspect.getsource(Runner._run)
    assert "except _ScreenChatRefused" in src and "_apply_chat_desktop_read(session, entry)" in src


def test_telegram_answer_of_a_screen_read_run_is_status_and_link_only():
    fake = SimpleNamespace(_link=lambda: "http://x/")
    out = telegram_api.TelegramIntake.final_text(fake, {"status": "done", "final": "SECRET SCREEN TEXT", "steps": 2, "desktop_read": True})
    assert "SECRET" not in out and "Finished" in out and "http://x/" in out
    out = telegram_api.TelegramIntake.final_text(fake, {"status": "done", "final": "plain answer", "steps": 2})
    assert "plain answer" in out


def test_a_screen_turn_is_not_indexed_in_memory(tmp_path):
    from trigami import memory_db
    assert memory_db.index_last_turn(tmp_path, _screen_chat()) is False


def test_memory_carry_check_uses_the_runner_chat_record():
    assert "rec = (self.chat_record or (lambda: app.chats.record))()" in inspect.getsource(Runner._run)
