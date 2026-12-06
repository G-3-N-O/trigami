"""Build 62: the lessons bank takes concurrent writers without losing or corrupting an update (review L1). Build 64: the bank is
wisdom.sqlite3, so the checks read the rows through Wisdom instead of bank.json."""
import multiprocessing
import threading

from trigami.wisdom import Wisdom


def _add_many(home, tag, n):
    w = Wisdom(home)  # its own object, like another process or the Wisdom screen
    w.set_enabled(True)
    for i in range(n):
        w.add(scope="global", trigger={"tool": "t", "signature": f"{tag}-{i}"}, wrong="w" + tag, works="x" + str(i), source="model")
        # NEW_PER_DAY may stop adds; counters below still exercise read-modify-write


def test_threads_with_separate_objects_lose_nothing(tmp_path, monkeypatch):
    import trigami.wisdom as wm
    monkeypatch.setattr(wm, "NEW_PER_DAY", 10_000)
    monkeypatch.setattr(wm, "MAX_PENDING", 10_000)
    ts = [threading.Thread(target=_add_many, args=(tmp_path, f"t{k}", 15)) for k in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    data = Wisdom(tmp_path)._bank_view()
    assert len(data) == 6 * 15
    assert len({x["id"] for x in data}) == len(data)


def _proc(home, tag):
    import trigami.wisdom as wm
    wm.NEW_PER_DAY = wm.MAX_PENDING = 10_000
    _add_many(home, tag, 10)


def test_processes_lose_nothing(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    ps = [ctx.Process(target=_proc, args=(str(tmp_path), f"p{k}")) for k in range(4)]
    [p.start() for p in ps]
    [p.join(120) for p in ps]
    assert all(p.exitcode == 0 for p in ps)
    data = Wisdom(tmp_path)._bank_view()
    assert len(data) == 4 * 10


def test_counters_do_not_clobber_each_other(tmp_path, monkeypatch):
    import trigami.wisdom as wm
    monkeypatch.setattr(wm, "NEW_PER_DAY", 10_000)
    a, b = Wisdom(tmp_path), Wisdom(tmp_path)
    _, x = a.add(scope="global", trigger={"tool": "t", "signature": "s"}, wrong="w", works="k", source="model")
    ts = [threading.Thread(target=lambda w=w: [w.count_result(x["id"], True) for _ in range(20)]) for w in (a, b, a, b)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    data = Wisdom(tmp_path)._bank_view()
    assert data[0]["helped"] == 80
    assert not list((tmp_path / "lessons").glob("*.tmp"))
