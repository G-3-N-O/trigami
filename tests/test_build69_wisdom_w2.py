"""Build 69, package W2: the one-time offer to use lessons learned in single projects in every project (item 82), and the Wisdom security Lows
(the help-lesson copy check, `source` and `user_edited` outside the signature, the constant block and shareable())."""
import hashlib
import hmac
import json
import sqlite3
from types import SimpleNamespace

import pytest

from trigami import wisdom as W
from trigami import wisdom_tuning as T
from trigami.ui import wisdom_api as api
from trigami.ui.store import ApiError
from trigami.wisdom import Wisdom, WisdomRun

NOW = 1_800_000_000.0
SIG = "permission denied writing the package cache directory"


def learned(i, scope="project:abc", source="retry", learned_in=None, **kw):
    x = {"id": f"W2{i:010d}", "scope": scope, "trigger": {"tool": "shell", "program": "pip", "signature": SIG, "learned_in": learned_in or scope},
         "wrong": f"pip failed with permission denied writing its cache, number {i}", "works": f"run it from an elevated prompt {i}",
         "created": NOW - 30 * 86400 + i, "last_used": NOW, "source": source, "status": "verified", **kw}
    W.sign(x)
    return x


@pytest.fixture
def env(tmp_path, monkeypatch):
    state = SimpleNamespace(remote=False)
    app = SimpleNamespace(home=tmp_path, broker=None, bus=None, workspace="", bind_host="127.0.0.1")
    monkeypatch.setattr("trigami.ui.remote_api._is_remote_request", lambda a: state.remote)
    monkeypatch.setattr("trigami.ui.localaccess.physically_remote", lambda a: state.remote)
    monkeypatch.setattr("trigami.remote.store.read_wisdom_setting", lambda home: False)
    monkeypatch.setattr(api, "_audit", lambda *a, **k: None)
    monkeypatch.setattr(api, "_outside", lambda a: {})
    state.app, state.w = app, Wisdom(tmp_path, clock=lambda: NOW)
    return state


def seed(env):
    w = env.w
    w._put_many([learned(1), learned(2, "project:other"), learned(3), learned(4, source="user", user_edited=1),
                 learned(5, "global")])
    w._put(dict(learned(6), status="pending", approval="", verified_by=""))
    return w


# ---- item 82: the one-time offer ------------------------------------------------------------------------------------------------
class TestOffer:
    def test_the_count_is_the_assistants_project_lessons_only(self, env):
        w = seed(env)
        o = w.scope_offer(show=True)
        assert o["n"] == 4 and o["show"] is True  # 1, 2, 3 verified and 6 waiting; the typed one and the global one are not offered
        assert {x["id"] for x in o["lessons"]} == {f"W2{i:010d}" for i in (1, 2, 3, 6)}
        again = w.scope_offer(show=True)
        assert again["show"] is False and again["n"] == 4 and again["state"] == "shown"  # the card appears once; the link stays

    def test_nothing_to_offer_closes_it_for_good(self, env):
        env.w._put(learned(1, "global"))
        assert env.w.scope_offer(show=True)["show"] is False
        env.w._put(learned(2))  # a project lesson that exists later is not a surprise of the upgrade
        assert env.w.scope_offer(show=True)["show"] is False

    def test_the_page_gets_the_offer_on_this_computers_screen_only(self, env):
        seed(env)
        st, body = api.get_wisdom(env.app, SimpleNamespace(query={}))
        assert st == 200 and body["scope_offer"]["n"] == 4 and body["scope_offer"]["show"] is True
        assert all(set(x) == {"id", "wrong", "works", "project"} for x in body["scope_offer"]["lessons"])
        env.remote = True
        st, body = api.get_wisdom(env.app, SimpleNamespace(query={}))
        assert "scope_offer" not in body

    def test_yes_all_widens_every_lesson_and_the_signatures_verify(self, env):
        w = seed(env)
        st, body = api.post_edit(env.app, None, {"scope_offer": "all"})
        assert st == 200 and body["widened"] == 4 and body["skipped"] == 0
        for i in (1, 2, 3):
            x = w.get(f"W2{i:010d}")
            assert x["scope"] == "global" and x["trigger"]["learned_in"] == "*" and W.is_verified(x)
        waiting = w.get(f"W2{6:010d}")
        assert waiting["scope"] == "global" and waiting["status"] == "pending" and waiting["approval"] == ""  # still waiting for the user's OK
        assert w.scope_offer()["n"] == 0
        from trigami import tripwire
        assert not tripwire.held(env.app.home, "lesson")  # nothing reads as changed outside Trigami

    def test_a_widened_lesson_keeps_its_old_scope_and_reads_as_approved_after_a_rollback(self, env):
        w = seed(env)
        api.post_edit(env.app, None, {"scope_offer": "all"})
        con = sqlite3.connect(str(w.dir / "wisdom.sqlite3"))
        con.row_factory = sqlite3.Row
        row = con.execute("SELECT * FROM lessons WHERE id=?", ("W2" + "1".rjust(10, "0"),)).fetchone()
        assert row["scope_orig"] == "project:abc" and row["scope"] == "global"
        # What 1.12.3 does: it looks only at id, problem, fix, scope and the trigger (plus error, software, version when not empty). It never reads
        # scope_orig, so the lesson still verifies there and stays "approved".
        trig = json.loads(row["trig"])
        msg = "\x00".join((row["id"], row["problem"], row["fix"], row["scope"], json.dumps(trig, sort_keys=True))).encode()
        assert row["status"] == "verified" and hmac.compare_digest(row["approval"], hmac.new(W.wisdom_key(), msg, hashlib.sha256).hexdigest())
        # a new column and a new table only: the 1.12.3 insert (an explicit column list) still works
        con.execute("INSERT INTO lessons(id, problem, fix, scope, source, status, created, last_used, updated) VALUES('old1','p','f','global','user','pending',1,1,1)")
        con.close()

    def test_let_me_choose_widens_only_the_ticked_ones(self, env):
        w = seed(env)
        ids = [f"W2{1:010d}", f"W2{3:010d}", "nonsense", f"W2{4:010d}"]  # a typed lesson and a made-up id are never widened by this
        st, body = api.post_edit(env.app, None, {"scope_offer": "some", "ids": ids})
        assert body["widened"] == 2 and body["skipped"] == 2
        assert w.get(f"W2{1:010d}")["scope"] == "global" and w.get(f"W2{2:010d}")["scope"] == "project:other"
        assert w.get(f"W2{4:010d}")["scope"] == "project:abc"
        with pytest.raises(ApiError) as e:
            api.post_edit(env.app, None, {"scope_offer": "some", "ids": []})
        assert e.value.status == 400

    def test_not_now_changes_nothing_and_never_asks_again_by_itself(self, env):
        w = seed(env)
        st, body = api.post_edit(env.app, None, {"scope_offer": "later"})
        assert body["widened"] == 0
        assert w.get(f"W2{1:010d}")["scope"] == "project:abc"
        o = w.scope_offer(show=True)
        assert o["show"] is False and o["n"] == 4  # the small link stays

    def test_a_remote_device_gets_403_and_nothing_changes(self, env):
        w = seed(env)
        env.remote = True
        for body in ({"scope_offer": "all"}, {"scope_offer": "some", "ids": [f"W2{1:010d}"]}, {"scope_offer": "later"}):
            with pytest.raises(ApiError) as e:
                api.post_edit(env.app, None, dict(body))
            assert e.value.status == 403
        assert all(w.get(f"W2{i:010d}")["scope"].startswith("project:") for i in (1, 2, 3))
        assert w.scope_offer()["state"] == ""

    def test_a_lesson_changed_outside_trigami_is_skipped_not_forced(self, env, monkeypatch):
        w = seed(env)
        monkeypatch.setattr(W, "_held_lessons", lambda home: {f"W2{1:010d}": "changed outside"})
        st, body = api.post_edit(env.app, None, {"scope_offer": "all"})
        assert body["widened"] == 3 and body["skipped"] == 1
        assert w.get(f"W2{1:010d}")["scope"] == "project:abc"


# ---- security Lows ----------------------------------------------------------------------------------------------------------------
def cloud_run(w, monkeypatch, project="mine"):
    monkeypatch.setattr("trigami.memory_db.provider_is_local", lambda e, p: False)
    run = WisdomRun(w, project, set(), origin="ui")
    run.entry = object()
    run.run_id = "w2w2w2w2w2w2"
    return run


class TestOriginOutsideTheSignature:
    def flip(self, w, lid, **cols):
        con = sqlite3.connect(str(w.dir / "wisdom.sqlite3"))
        con.execute("UPDATE lessons SET " + ", ".join(f"{k}=?" for k in cols) + " WHERE id=?", (*cols.values(), lid))
        con.commit()
        con.close()
        W._OK_CACHE.clear()

    def test_a_typed_lesson_is_shown_to_a_cloud_model(self, tmp_path, monkeypatch):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        w._put(learned(1, "global", source="user", user_edited=1))
        assert cloud_run(w, monkeypatch).shareable(w.get("W2" + "1".rjust(10, "0")))

    def test_flipping_source_or_user_edited_on_an_approved_learned_lesson_does_not_widen_where_it_is_shown(self, tmp_path, monkeypatch):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        w._put(learned(1, "global", learned_in="project:other"))
        lid = "W2" + "1".rjust(10, "0")
        run = cloud_run(w, monkeypatch)
        assert not run.shareable(w.get(lid))
        self.flip(w, lid, source="user")
        assert W.is_verified(w.get(lid)) and not run.shareable(w.get(lid))  # the signature still verifies; the origin record disagrees
        self.flip(w, lid, source="retry", user_edited=1)
        assert not run.shareable(w.get(lid))
        self.flip(w, lid, source="correction", user_edited=0)
        assert not run.shareable(w.get(lid))

    def test_a_row_that_only_says_builtin_is_not_the_starter_pack(self, tmp_path, monkeypatch):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        w._put(learned(1, "global", learned_in="project:other"))
        lid = "W2" + "1".rjust(10, "0")
        self.flip(w, lid, source="builtin")
        assert not cloud_run(w, monkeypatch).shareable(w.get(lid))

    def test_lessons_approved_before_the_upgrade_keep_working(self, tmp_path, monkeypatch):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        w._put(learned(1, "global", source="user", user_edited=1))
        lid = "W2" + "1".rjust(10, "0")
        con = sqlite3.connect(str(w.dir / "wisdom.sqlite3"))
        con.execute("DELETE FROM lesson_origin")  # what an upgraded file looks like before the upgrade step: no records yet
        con.execute("DELETE FROM meta WHERE key='b69_origin_sealed'")
        w.outside_mark_path().unlink(missing_ok=True); (w.dir / ".origin_sealed").unlink(missing_ok=True)  # a 1.12.3 file has neither marker
        con.commit()
        con.close()
        w2 = Wisdom(tmp_path, clock=lambda: NOW)
        assert cloud_run(w2, monkeypatch).shareable(w2.get(lid))  # recorded once by the upgrade step; the signature did not change

    def test_the_users_own_edit_makes_a_learned_lesson_theirs(self, tmp_path, monkeypatch):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        w._put(learned(1, "global", learned_in="project:other"))
        lid = "W2" + "1".rjust(10, "0")
        run = cloud_run(w, monkeypatch)
        assert not run.shareable(w.get(lid))
        assert w.edit(lid, "pip failed writing its cache", "run it from an elevated prompt") == ""
        assert run.shareable(w.get(lid))

    def test_the_constant_block_asks_shareable_before_it_picks_top_lessons(self, tmp_path, monkeypatch):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        a = learned(1, "global", learned_in="project:other")
        b = learned(2, "global", learned_in="project:mine")
        w._put_many([a, b])
        run = cloud_run(w, monkeypatch)
        seen = {}
        real = w.top

        def spy(*args, **kw):
            if kw.get("only") == "rest":
                seen["ids"] = [x["id"] for x in kw["candidates"] if not x["id"].startswith("builtin:")]
            return real(*args, **kw)
        monkeypatch.setattr(w, "top", spy)
        monkeypatch.setattr(T, "PROVEN_BLOCK", True)
        run.block()
        assert seen["ids"] == [b["id"]]  # the lesson learned in another project never reaches a cloud model through the block


class TestHelpCopyCheck:
    def test_any_plain_argument_found_in_untrusted_text_counts_as_copied(self):
        assert W.plain_argument_copied("pip install reportlab", ["Install the reportlab package for the current user."])
        assert W.plain_argument_copied("pip install --user reportlab", ["try reportlab"])
        assert not W.plain_argument_copied("pip install --user reportlab", ["Try the per-user switch for pip."])
        assert not W.plain_argument_copied("git status", ["git status is shown"])  # only a program and a subcommand: no argument
        assert not W.plain_argument_copied("pip install reportlab", [])

    def test_a_help_lesson_with_one_argument_from_the_page_waits_for_the_users_ok(self, tmp_path):
        w = Wisdom(tmp_path, clock=lambda: NOW)
        w.set_setting("auto_approve", "all")
        run = WisdomRun(w, "proj-key", set(), origin="ui")
        run.run_id = "helphelp0002"
        run.note_call("shell", {"command": "pip install reportlab"}, False,
                      "ERROR: Could not install packages due to an OSError: permission denied writing the package cache directory")
        run.note_untrusted("The reportlab package needs a per-user install on this kind of system.")
        run.note_help("web")
        run.note_call("shell", {"command": "pip install --user reportlab"}, True, "exit code 0")
        assert run.save_from_help() == "waiting"
        assert [x["status"] for x in w._bank_view() if (x.get("trigger") or {}).get("help")] == ["pending"]
