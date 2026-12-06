"""Build 69 D4 item 7: the desktop-control switch fails closed. Fakes only."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from trigami import desktop as pkg, vault
from trigami.desktop import settings as dsettings
from trigami.ui import desktop_api
from trigami.wisdom import Wisdom


@pytest.fixture(autouse=True)
def clean_state():
    pkg._sessions.clear()
    pkg._switch_on = False
    vault.set_desktop_control_active(False)
    yield
    pkg._sessions.clear()
    pkg._switch_on = False
    vault.set_desktop_control_active(False)


def test_an_unreadable_home_reads_off_for_the_tool_but_still_shuts_the_vault(monkeypatch):
    monkeypatch.setenv("TRIGAMI_DESKTOP_REAL_HOME", "1")

    def boom():
        raise OSError("no home")
    monkeypatch.setattr("trigami.config.config_home", boom)
    pkg._switch_on = None
    assert pkg.switch_on() is False
    pkg._switch_on = None
    assert pkg.active() is True  # the vault side keeps failing open (shut)


def test_start_reads_the_apps_own_home(tmp_path):
    app = SimpleNamespace(home=tmp_path)
    desktop_api.start(app)
    assert pkg.switch_on() is False and not (tmp_path / "lessons" / "wisdom.sqlite3").exists()  # nothing was created
    Wisdom(tmp_path)
    dsettings.switch_set(tmp_path, True)
    pkg._switch_on = None
    desktop_api.start(app)
    assert pkg.switch_on() is True and pkg.active() is True
