"""Build 84 W6: runs get the person's protect lines, the phone's texts for Braveheart answers, one source for the protect labels."""
from __future__ import annotations

from types import SimpleNamespace

from trigami import bhlines, config, policy
from trigami.ui import phone, runner


def test_labels_have_one_source():
    assert config.PROTECT_KEYS == frozenset(bhlines.PROTECT_KEYS)
    assert set(policy._PROTECT_LINE_LABELS) == set(bhlines.PROTECT_KEYS)
    for k, label in policy._PROTECT_LINE_LABELS.items():
        assert label == bhlines._LABELS[k]
    assert set(config.PROTECT_NAMES) == set(bhlines.PROTECT_KEYS)


def test_phone_texts_for_braveheart():
    t = phone._RESOLVED_TEXT
    assert t[("braveheart", True)] == "Allowed by Braveheart."
    assert t[("braveheart-wait", True)] == "Nobody answered: allowed by Braveheart."
    assert ("timeout", True) not in t


def test_runner_protect_of_follows_the_lines():
    lines = bhlines.BHLines(dict(bhlines.FRESH_DEFAULTS))
    lines.lines["protect_program"] = False
    app = SimpleNamespace(lines=lines)
    assert runner._protect_of(app) == frozenset({"protect_settings", "protect_destructive"})
    assert runner._protect_of(SimpleNamespace()) is None


def test_remote_checks_pass_the_protect_lines(monkeypatch, tmp_path):
    seen = []
    real = config.with_braveheart

    def spy(settings, protect=None):
        seen.append(protect)
        return real(settings, protect=protect)

    monkeypatch.setattr(config, "with_braveheart", spy)
    lines = bhlines.BHLines(dict(bhlines.FRESH_DEFAULTS))
    lines.lines["protect_settings"] = False
    app = SimpleNamespace(lines=lines, braveheart=True, bind_host="127.0.0.1", run_remote_problem="")
    runner._note_run_remote_problem(app, config.Settings())
    assert seen == [frozenset({"protect_program", "protect_destructive"})]
    seen.clear()
    app.bind_host = "0.0.0.0"
    try:
        runner._remote_gui_check(app, config.Settings())
    except Exception:
        pass
    assert seen and seen[0] == frozenset({"protect_program", "protect_destructive"})
