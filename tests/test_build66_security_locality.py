"""Build 66 (1.12.1), worker W4: private-text locality (item 10), the pairing record from the app's own home (item 22), and (build 66 fix
round) the own_hardware flag bound to its host and recorded by Trigami."""
from types import SimpleNamespace

import pytest

from trigami import tripwire
from trigami.registry import ModelEntry

LAN = "https://10.0.0.54:8765/v1"
PAIRED = dict(pair="devbox-ab12", own_hardware=True, own_hardware_for="devbox-ab12", own_hardware_fp="aa")
OWN = dict(own_hardware=True, own_hardware_for="10.0.0.54")  # set from this computer's screen: bound to the host


def entry(**kw):
    base = dict(name="basalt", base_url=LAN, vision=True)
    base.update(kw)
    return ModelEntry(**base)


def recorded(home, e):
    """What the models screen does when the user sets the flag: Trigami records it."""
    if e is not None and getattr(e, "own_hardware", False):
        tripwire.bless(home, "model", e.name, tripwire.model_hash(e), "1")
    return e


@pytest.fixture
def homes(monkeypatch):
    seen = []
    records = {"devbox-ab12": {"fingerprint": "aa"}}

    def fake(home=None):
        seen.append(home)
        return SimpleNamespace(host=records.get)
    monkeypatch.setattr("trigami.share.client.client_store", fake)
    return seen


class TestPrivateTextOk:
    def test_loopback_and_flagged_lan_are_ok_a_plain_lan_engine_is_not(self, tmp_path, homes):
        from trigami import memory_db as m
        assert m.private_text_ok(entry(base_url="http://127.0.0.1:8080/v1"), None, tmp_path)
        assert m.provider_is_local(entry(), None) and not m.private_text_ok(entry(), None, tmp_path)  # LAN, no flag
        assert m.private_text_ok(recorded(tmp_path, entry(**OWN)), None, tmp_path)
        assert not m.private_text_ok(entry(base_url="https://api.openai.com/v1", own_hardware=True), None, tmp_path)
        assert not m.private_text_ok(None, None, tmp_path)

    def test_quants_paired_basalt_keeps_working(self, tmp_path, homes):
        from trigami import memory_db as m
        assert m.private_text_ok(recorded(tmp_path, entry(**PAIRED)), None, tmp_path)
        assert not m.private_text_ok(entry(**{**PAIRED, "own_hardware_fp": "bb"}), None, tmp_path)  # another certificate
        assert not m.private_text_ok(entry(**{**PAIRED, "own_hardware_for": "other"}), None, tmp_path)  # flag set for another pair
        assert not m.private_text_ok(entry(**{**PAIRED, "own_hardware": False}), None, tmp_path)
        assert not m.private_text_ok(entry(**PAIRED), SimpleNamespace(calls=1), tmp_path)  # a hand-off happened in this run

    def test_references_read_the_apps_own_home(self, tmp_path, homes):
        from trigami import memory_pictures as mp
        e = recorded(tmp_path, entry(**PAIRED))
        assert mp.references_allowed(e, tmp_path)
        assert homes[-1] == tmp_path
        assert not mp.references_allowed(e)  # no home known: fails safe, no default home is read
        assert len(homes) == 1

    def test_recall_offer_and_call(self, tmp_path, homes):
        from trigami import memory_db as m
        tb = SimpleNamespace(specs={})
        sess = SimpleNamespace(toolbox=tb, settings=SimpleNamespace(private_mode=False), entry=entry(), provider=None, home=tmp_path,
                               workspace=tmp_path, audit=None)
        assert m.attach(sess) is False and "recall" not in tb.specs  # LAN engine without the flag: no recall
        sess.entry = recorded(tmp_path, entry(**OWN))
        assert m.attach(sess) is True and "recall" in tb.specs
        spec = m.make_recall_spec(tmp_path, "p", entry(), None)  # a call made with an unflagged LAN engine
        assert spec.func({"query": "x"}).startswith("error: recall is only")

    def test_self_review_needs_it_too(self, tmp_path, homes, monkeypatch):
        from trigami import wisdom_learn as L
        monkeypatch.setattr(L, "review_wanted", lambda wr: True)
        monkeypatch.setattr(L, "_QUEUE", [])
        for flagged in (False, True):
            e = recorded(tmp_path, entry(**OWN)) if flagged else entry()
            wr = SimpleNamespace(entry=e, provider=None, w=SimpleNamespace(home=tmp_path))
            assert L.queue_review(wr, system="s", task="t", status="done") is flagged


class TestOwnHardwareIsBoundAndRecorded:
    """M9: a flag on a non-paired entry counts only for the host it was set for; the model hash also covers base_url and protocol."""

    def test_an_old_flag_without_its_host_reads_as_off(self, tmp_path, homes):
        from trigami import memory_pictures as mp
        e = recorded(tmp_path, entry(own_hardware=True))
        assert not mp.references_allowed(e, tmp_path)
        e = recorded(tmp_path, entry(own_hardware=True, own_hardware_for="10.0.0.99"))
        assert not mp.references_allowed(e, tmp_path)
        e = recorded(tmp_path, entry(**OWN))
        assert mp.references_allowed(e, tmp_path)

    def test_pointing_the_entry_somewhere_else_voids_the_record(self, tmp_path, homes):
        from trigami import memory_pictures as mp
        e = recorded(tmp_path, entry(**OWN))
        assert mp.references_allowed(e, tmp_path)
        moved = entry(**{**OWN, "base_url": "https://10.0.0.54:9999/v1"})  # same host, another port: the record no longer matches
        assert not mp.references_allowed(moved, tmp_path)
        other = entry(**{**OWN, "protocol": "ollama"})
        assert not mp.references_allowed(other, tmp_path)

    def test_a_flag_with_no_record_is_held(self, tmp_path, homes):
        from trigami import memory_pictures as mp
        tripwire.bless(tmp_path, "setting", "x", "h", "v")  # a ledger exists
        assert not mp.references_allowed(entry(**OWN), tmp_path)  # nobody recorded it
        assert tripwire.model_held(tmp_path, entry(**OWN))
