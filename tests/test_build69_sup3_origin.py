"""Build 69 (supervisor 3): the session hands the run's raw origin to the vault, so a Telegram button
answer counts only for a run started from Telegram (R5-V item 5)."""
from types import SimpleNamespace

from trigami import session, vault


def test_login_context_passes_the_raw_origin(monkeypatch):
    seen = {}
    monkeypatch.setattr(vault, "kind_for_run", lambda app, origin, job: "phone")
    monkeypatch.setattr(vault, "context_for", lambda *a, **k: seen.update(k) or "ctx")
    app = SimpleNamespace(chats=SimpleNamespace(record={"id": 7}))
    for origin in ("telegram", "remote_ui", "ui"):
        assert session.login_context_for(app, "r1", origin, False, lambda: False)() == "ctx"
        assert seen["origin"] == origin
