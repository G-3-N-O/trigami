"""Build 69 D4 item 10: <home>/desktop.json is covered by the tripwire. Temp homes only."""
from __future__ import annotations

import json
from types import SimpleNamespace

from trigami import tripwire
from trigami.desktop import settings as dsettings
from trigami.ui import desktop_api
from trigami.wisdom import Wisdom


def _items(home):
    tripwire._clear()
    tripwire._cache.clear()
    return [i for i in tripwire.scan(home)["items"] if i["kind"] == "desktop"]


def _home(tmp_path):
    Wisdom(tmp_path)
    tripwire.scan(tmp_path)  # the silent first baseline
    return tmp_path


def test_a_home_from_1_12_3_has_no_file_and_nothing_trips(tmp_path):
    home = _home(tmp_path)
    assert not (home / "desktop.json").exists() and _items(home) == []
    assert dsettings.load(home).limit == 50


def test_a_save_from_this_screen_is_recorded_and_does_not_trip(tmp_path):
    home = _home(tmp_path)
    dsettings.save(home, {"limit": 20, "once_per_program": True, "extra": ["Calculator"]})
    assert _items(home) == []
    s = dsettings.load(home)
    assert (s.limit, s.once_per_program, s.extra) == (20, True, ["Calculator"])
    dsettings.save(home, {"limit": 30})
    assert _items(home) == [] and dsettings.load(home).limit == 30


def test_a_change_made_outside_trigami_is_held_and_loosening_is_ignored(tmp_path):
    home = _home(tmp_path)
    dsettings.save(home, {"limit": 20, "extra": ["Calculator"]})
    (home / "desktop.json").write_text(json.dumps({"stop_key": "ctrl+alt+f12", "limit": 200, "once_per_program": True, "extra": ["Paint"]}), encoding="utf-8")
    items = _items(home)
    assert [i["key"] for i in items] == ["settings"]
    s = dsettings.load(home)
    assert s.limit == 50 and s.once_per_program is False and s.stop_key == "ctrl+alt+esc" and s.extra == ["Paint"]  # only the narrowing list is read
    assert tripwire.delete(home, items[0]["id"], items[0]["hash"]) is True  # the person's own Delete: back to the defaults
    assert _items(home) == [] and dsettings.load(home).limit == 50 and not (home / "desktop.json").exists()


def test_approve_keeps_the_changed_file(tmp_path):
    home = _home(tmp_path)
    dsettings.save(home, {"limit": 20})
    (home / "desktop.json").write_text(json.dumps({"limit": 77}), encoding="utf-8")
    item = _items(home)[0]
    assert tripwire.approve(home, item["id"], item["hash"]) is True
    assert _items(home) == [] and dsettings.load(home).limit == 77


def test_an_unrecorded_file_is_never_adopted_at_start_and_is_approved_at_the_screen(tmp_path):
    home = _home(tmp_path)
    assert not hasattr(tripwire, "adopt_desktop")
    (home / "desktop.json").write_text(json.dumps({"limit": 40}), encoding="utf-8")  # a file nobody recorded (upgraded home, deleted row)
    desktop_api.start(SimpleNamespace(home=home))
    items = _items(home)
    assert [i["key"] for i in items] == ["settings"]  # shown once as "changed outside Trigami", not blessed
    assert tripwire.approve(home, items[0]["id"], items[0]["hash"]) is True
    assert _items(home) == [] and dsettings.load(home).limit == 40
    (home / "desktop.json").write_text(json.dumps({"limit": 41}), encoding="utf-8")  # a later change is still caught
    assert [i["key"] for i in _items(home)] == ["settings"]


def test_start_with_no_file_raises_and_trips_nothing(tmp_path):
    home = _home(tmp_path)
    desktop_api.start(SimpleNamespace(home=home))
    assert _items(home) == []


def test_a_first_baseline_with_a_file_already_present_trips_nothing(tmp_path):
    (tmp_path / "desktop.json").write_text(json.dumps({"limit": 40}), encoding="utf-8")
    Wisdom(tmp_path)
    tripwire.scan(tmp_path)
    assert _items(tmp_path) == [] and dsettings.load(tmp_path).limit == 40
