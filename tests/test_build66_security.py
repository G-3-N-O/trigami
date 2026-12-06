"""Build 66 (1.12.1), worker W4: security hardening (settings MAC, shared address check, locality, pictures home, feedback/delete).

conftest.py patches a test key into trigami.wisdom._KEY; nothing here calls a model."""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

from trigami import wisdom as W
from trigami import wisdom_db as db
from trigami.wisdom import Wisdom

NOW = 1_800_000_000.0
ROOT = Path(__file__).parent.parent
SCRATCH = Path("C:/tmp/trigami-scratch/b66/w4") if Path("E:/").exists() else ROOT / "tests" / "_scratch66"


def sql(home, query, *args):
    c = db.connect(home)
    try:
        cur = c.execute(query, args)
        c.commit()
        return cur.fetchall()
    finally:
        c.close()


def meta(home, key):
    r = sql(home, "SELECT value FROM meta WHERE key=?", key)
    return r[0][0] if r else None


def old_wisdom_module():
    """The 1.12.0 wisdom.py (git show 3fb7f26:trigami/wisdom.py), loaded as a sibling module so its relative imports work."""
    out = subprocess.run(["git", "show", "3fb7f26:trigami/wisdom.py"], capture_output=True, cwd=str(ROOT))
    if out.returncode != 0:
        pytest.skip("git history for 1.12.0 not available")
    SCRATCH.mkdir(parents=True, exist_ok=True)
    path = SCRATCH / f"wisdom_1_12_0_{os.getpid()}.py"  # one file per xdist worker
    path.write_bytes(out.stdout)
    spec = importlib.util.spec_from_file_location("trigami.wisdom_1_12_0", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["trigami.wisdom_1_12_0"] = mod
    spec.loader.exec_module(mod)
    mod._KEY = W._KEY
    return mod


@pytest.fixture
def w(tmp_path):
    return Wisdom(tmp_path / "a", clock=lambda: NOW)


class TestSettingsMac:
    def test_new_mac_keys_exist_and_old_mac_is_kept(self, w):
        w.set_setting("auto_approve", "all")
        assert meta(w.home, "db_id") and meta(w.home, "auto_approve_mac2") and meta(w.home, "auto_approve_mac")
        assert meta(w.home, "auto_approve_ctr") == "2"  # the default write, then this one
        s = w.settings()
        assert s["auto_approve"] == "all" and not s["tampered"]

    def test_rollback_read_by_1_12_0(self, w):
        old = old_wisdom_module()
        w.set_setting("auto_approve", "all")
        w.set_setting("self_review", True)
        w.set_enabled(True)
        s = old.Wisdom(w.home).settings()
        assert s["auto_approve"] == "all" and s["self_review"] is True and s["enabled"] is True and not s["tampered"]
        assert old.Wisdom(w.home).enabled

    def test_replaying_an_old_row_is_tampered(self, w):
        w.set_setting("auto_approve", "off")
        saved = {k: meta(w.home, k) for k in ("auto_approve", "auto_approve_mac", "auto_approve_ctr", "auto_approve_mac2")}
        assert w.settings()["auto_approve"] == "off"  # this process has now seen this counter
        w.set_setting("auto_approve", "all")
        assert w.settings()["auto_approve"] == "all"
        for k, v in saved.items():
            sql(w.home, "UPDATE meta SET value=? WHERE key=?", v, k)
        s = w.settings()
        assert s["auto_approve"] == "off" and s["tampered"]

    def test_old_row_replayed_after_the_new_mac_was_removed_is_tampered(self, w):
        w.set_setting("auto_approve", "off")
        old = {k: meta(w.home, k) for k in ("auto_approve", "auto_approve_mac")}
        w.set_setting("auto_approve", "all")
        assert w.settings()["auto_approve"] == "all"
        sql(w.home, "DELETE FROM meta WHERE key IN ('auto_approve_mac2', 'auto_approve_ctr')")
        for k, v in old.items():
            sql(w.home, "UPDATE meta SET value=? WHERE key=?", v, k)
        s = Wisdom(w.home).settings()  # a fresh object, same process
        assert s["auto_approve"] == "off" and s["tampered"]

    def test_rows_copied_between_databases_are_tampered(self, tmp_path):
        a, b = Wisdom(tmp_path / "a", clock=lambda: NOW), Wisdom(tmp_path / "b", clock=lambda: NOW)
        a.set_setting("auto_approve", "all")
        assert meta(a.home, "db_id") != meta(b.home, "db_id")
        for k in ("auto_approve", "auto_approve_mac", "auto_approve_ctr", "auto_approve_mac2"):
            sql(b.home, "UPDATE meta SET value=? WHERE key=?", meta(a.home, k), k)
        s = b.settings()
        assert s["auto_approve"] == "off" and s["tampered"]

    def test_a_counter_edit_is_tampered(self, w):
        w.set_setting("auto_approve", "all")
        sql(w.home, "UPDATE meta SET value='1' WHERE key='auto_approve_ctr'")
        assert w.settings()["tampered"] and w.settings()["auto_approve"] == "off"

    def test_first_open_migrates_an_old_only_row(self, tmp_path):
        old = old_wisdom_module()
        home = tmp_path / "m"
        o = old.Wisdom(home, clock=lambda: NOW)
        o.set_setting("auto_approve", "all")  # quant-like
        o.set_setting("self_review", True)
        o.set_enabled(True)
        assert meta(home, "db_id") is None and meta(home, "auto_approve_mac2") is None
        n = Wisdom(home, clock=lambda: NOW)
        assert meta(home, "db_id") and meta(home, "auto_approve_mac2") and meta(home, "self_review_mac2")
        s = n.settings()
        assert s["auto_approve"] == "all" and s["self_review"] is True and s["enabled"] is True and not s["tampered"]
        assert old.Wisdom(home).settings()["auto_approve"] == "all"  # and the old MAC is still there for a rollback

    def test_first_open_does_not_migrate_a_row_whose_old_mac_fails(self, tmp_path):
        old = old_wisdom_module()
        home = tmp_path / "m"
        o = old.Wisdom(home, clock=lambda: NOW)
        o.set_setting("auto_approve", "off")
        sql(home, "UPDATE meta SET value='all' WHERE key='auto_approve'")
        s = Wisdom(home, clock=lambda: NOW).settings()
        assert s["auto_approve"] == "off" and s["tampered"]

    def test_quant_like_settings_survive_a_reopen(self, tmp_path):
        home = tmp_path / "q"
        a = Wisdom(home, clock=lambda: NOW)
        a.set_setting("auto_approve", "safe")
        a.set_setting("self_review", True)
        for _ in range(2):
            s = Wisdom(home, clock=lambda: NOW).settings()
            assert s["auto_approve"] == "safe" and s["self_review"] is True and not s["tampered"]


class TestAddressRule:
    WRITTEN_OUT = ["evil[.]io", "evil(.)io", "evil{.}io", "evil <.> io", "evil [dot] io", "evil (dot) com", "evil dot io", "go to evil dot xyz now",
                   "evil [.] lol", "a.b[.]vip"]
    FINE = ["config.py", "README.md", "see README.md and config.py", "os.path.join(a, b)", "distutils.util.strtobool", "System.IO.File",
            "app.config.json", "node.js", "v1.2.3", "setup.sh and run.sh", "self.host and args.name", "Foo.new then bar.run",
            "put a dot in the middle", "a dot to the left", "the red dot on the map", "use list[.] syntax", "x (.) y"]
    NEW_TLDS = ["evil.lol", "evil.vip", "evil.pro", "evil.wtf", "evil.rip", "evil.ie"]

    def test_strict_refuses_written_out_dots(self):
        for t in self.WRITTEN_OUT:
            assert W.names_address(t, strict=True), t
            assert W._URL.strict(t), t

    def test_strict_refuses_the_wider_domain_list(self):
        for t in self.NEW_TLDS:
            assert W.names_address(t, strict=True), t

    def test_ordinary_text_passes_in_both_modes(self):
        for t in self.FINE:
            assert not W.names_address(t, strict=True), t
            assert not W.names_address(t, strict=False), t

    def test_relaxed_keeps_its_old_rule(self):
        assert not W.names_address("evil.lol", strict=False)  # relaxed: only a listed domain, a path or a URL word
        assert W.names_address("visit evil.lol", strict=False)
        assert W.names_address("evil.com", strict=False) and W.names_address("http://x", strict=False)
        assert not W.names_address("evil[.]io", strict=False)

    def test_wisdom_check_text_uses_it_for_model_text(self):
        for t in self.WRITTEN_OUT[:5] + self.NEW_TLDS[:3]:
            assert W.check_text(f"the fix: {t}", typed=False), t
        for t in self.FINE:
            assert W.check_text(f"the fix: {t}", typed=False) == "" or "address" not in W.check_text(f"the fix: {t}", typed=False), t

    def test_check_fact_uses_it_for_model_notes_only(self):
        from trigami import memory_db
        for t in self.WRITTEN_OUT[:5] + self.NEW_TLDS[:3] + ["evil.com", r"\\host\share", "http://x.y"]:
            assert "web address" in memory_db.check_fact(f"note {t}", by_user=False), t
            assert memory_db.check_fact(f"note {t}", by_user=True) == "", t
        for t in self.FINE:
            if memory_db._WEB.search(t):  # the 1.12.0 Memory list refused these already (System.IO.File, run.sh...): never looser
                continue
            assert "web address" not in memory_db.check_fact(f"note: {t}", by_user=False), t
