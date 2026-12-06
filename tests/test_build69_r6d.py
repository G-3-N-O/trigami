"""Build 69 (R6-D, desktop review round 3): a screen read follows the chat into the next turn, the look tool keeps screen
questions local, the Telegram watcher answers only Telegram runs, and job runs never carry a phone origin. No real input,
no screen, no model calls."""
import inspect
import threading
from types import SimpleNamespace

from trigami import advisor, history, looktool, session, vault
from trigami.policy import Policy
from trigami.tools import Toolbox
from trigami.ui import telegram_api
from trigami.ui.runner import Runner


# ---- 1. the next turn of the same chat ----
def _chat_with_screen_turn():
    rec = history.new_record("m", "w")
    history.add_turn(rec, "look at the screen", "the screen shows a secret", "done", 2, ["desktop"], desktop=True)
    return rec


def test_the_flag_is_saved_cleaned_branched_and_old_records_have_none(tmp_path):
    rec = _chat_with_screen_turn()
    history.add_turn(rec, "plain", "ok", "done", 1, [])
    assert rec["turns"][0]["desktop"] is True and "desktop" not in rec["turns"][1]
    store = history.HistoryStore(tmp_path)
    store.save(rec)
    assert store.load(rec["id"])["turns"][0]["desktop"] is True
    assert history.branch(rec, 1)["turns"][0]["desktop"] is True
    assert "desktop" not in history._clean_turn({"task": "t", "desktop": "yes"})  # only a real True counts


def _runner_for(rec, tmp_path):
    fake = SimpleNamespace(app=SimpleNamespace(chats=SimpleNamespace(record=rec)), chat_record=None)
    fake._apply_chat_desktop_read = lambda s: Runner._apply_chat_desktop_read(fake, s)
    tb = Toolbox(tmp_path)
    tb.desktop_provider = SimpleNamespace()
    return fake, SimpleNamespace(toolbox=tb, policy=Policy(tmp_path))


def test_a_later_turn_in_the_chat_is_a_screen_read_run_and_the_fallback_refuses(tmp_path):  # typed or Telegram: same chat record
    fake, s = _runner_for(_chat_with_screen_turn(), tmp_path)
    fake._apply_chat_desktop_read(s)
    assert s.toolbox.desktop_read is True and s.toolbox.desktop_provider.desktop_read is True
    assert "this computer's screen" in s.policy.ext_read_hosts
    ask = advisor.make_runner(s.toolbox.desktop_provider, SimpleNamespace(executor=SimpleNamespace(toolbox=s.toolbox)))
    assert ask({"question": "q"}) == advisor.DESKTOP_REFUSAL


def test_a_chat_without_a_screen_turn_is_untouched(tmp_path):
    rec = history.new_record("m", "w")
    history.add_turn(rec, "plain", "ok", "done", 1, [])
    fake, s = _runner_for(rec, tmp_path)
    fake._apply_chat_desktop_read(s)
    assert not getattr(s.toolbox, "desktop_read", False)


def test_the_tui_checks_its_own_record(tmp_path):
    fake, s = _runner_for(None, tmp_path)  # the app's chat book has no record in the terminal app
    fake.chat_record = lambda: _chat_with_screen_turn()
    fake._apply_chat_desktop_read(s)
    assert s.toolbox.desktop_read is True


def test_the_summary_and_both_chat_savers_carry_the_flag():
    from trigami.tui import core
    from trigami.ui import chats
    assert '"desktop_read"' in inspect.getsource(Runner._run)
    assert 'summary.get("desktop_read")' in inspect.getsource(chats.ChatBook.finish)
    assert 'summary.get("desktop_read")' in inspect.getsource(core.TuiCore._record_turn) if hasattr(core, "TuiCore") else True


# ---- 2. the look tool ----
class _Broker:
    def __init__(self, ok=True, text="x"):
        self.kw, self.ok, self.text = None, ok, text

    def look(self, data, question, **kw):
        self.kw = kw
        return SimpleNamespace(ok=self.ok, text=self.text, model="cloud-v", seconds=1.0)


def _look(tmp_path, monkeypatch, read, broker):
    monkeypatch.setattr(looktool.attachments, "read", lambda root, p: b"png")
    tb = SimpleNamespace(root=tmp_path, desktop_read=read)
    return looktool.LookTool(tb, broker).look({"image": "a.png", "question": "what does the screen say?"})


def test_look_after_a_screen_read_is_local_only_and_names_the_screen(tmp_path, monkeypatch):
    b = _Broker(False, "cloud-v is not on this computer, and camera pictures stay on this computer. Pick one.")
    out = _look(tmp_path, monkeypatch, True, b)
    assert b.kw == {"local_only": True}
    assert "screen" in out and "camera" not in out


def test_look_without_a_screen_read_is_unchanged(tmp_path, monkeypatch):
    b = _Broker()
    assert "describes the picture" in _look(tmp_path, monkeypatch, False, b)
    assert b.kw == {"local_only": False}


# ---- 3. the Telegram watcher ----
def _watcher(runs, last_run):
    """`runs` is what app.run_id shows on each poll; origins say who started each."""
    it = iter(runs)
    class App:
        pending_resume = False
        runner = SimpleNamespace(run_origins={"t1": "telegram", "s1": "ui"})
        run_id = property(lambda self: next(it, None))
    app = App()
    app.last_run = last_run
    replies = []
    fake = SimpleNamespace(app=app, _stop=threading.Event(), _lock=threading.Lock(), _origin=True,
                           reply=replies.append, final_text=lambda s: "FINAL " + s["run"])
    fake._stop.wait = lambda t=None: False
    return fake, replies


def test_a_queued_screen_run_after_a_telegram_run_is_not_answered_over_telegram():
    fake, replies = _watcher(["t1", "s1", None], {"run": "s1", "origin": "ui", "final": "secret"})
    telegram_api.TelegramIntake._watch_main(fake, "t1")
    assert replies == []


def test_the_telegram_run_itself_is_still_answered():
    fake, replies = _watcher(["t1", None], {"run": "t1", "origin": "telegram", "final": "ok"})
    telegram_api.TelegramIntake._watch_main(fake, "t1")
    assert replies == ["FINAL t1"]


def test_a_summary_without_a_telegram_origin_is_not_sent():
    fake, replies = _watcher(["t1", None], {"run": "t1", "final": "ok"})
    telegram_api.TelegramIntake._watch_main(fake, "t1")
    assert replies == []


def test_the_run_origin_is_recorded_and_put_in_the_summary():
    assert "self.run_origins[b.run_id] = origin" in inspect.getsource(Runner.start)
    assert '"origin": "job" if job else raw_origin' in inspect.getsource(Runner._run)


# ---- 4. jobs ----
def test_job_builds_name_their_origin():
    src = inspect.getsource(Runner)
    assert src.count('recall=False, origin="job")') == 2


def test_a_job_run_gives_the_vault_no_origin(monkeypatch):
    seen = {}
    monkeypatch.setattr(vault, "kind_for_run", lambda app, origin, job: "job")
    monkeypatch.setattr(vault, "context_for", lambda *a, **k: seen.update(k) or "ctx")
    app = SimpleNamespace(chats=SimpleNamespace(record={"id": 7}))
    session.login_context_for(app, "r1", "telegram", True, lambda: False)()
    assert seen["origin"] == ""
    session.login_context_for(app, "r1", "telegram", False, lambda: False)()
    assert seen["origin"] == "telegram"


# ---- 5. defaults ----
def test_no_ui_defaults_remain():
    src = inspect.getsource(Runner)
    assert 'origin: str = "ui"' not in src and '"_last_origin", "ui")' not in src
