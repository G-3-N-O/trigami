"""Build 72 (1.14.0): when Trigami asks before it opens a Word, Excel or PowerPoint file with Office or LibreOffice.

The rule: the scanner always runs on the copy; the file is then opened only when (a) the person approved the card for this call, or (b) the
assistant's own write_file made it in this run and the copy still holds those bytes, or (c) it lies inside a folder on the signed "Open with
Office without asking" list, or (d) Braveheart is on. Fakes only: Office, LibreOffice and every process tool are never started."""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

import pytest

from trigami import docview, officeconv, officetrust, tripwire
from trigami.config import RootSpec, Settings, with_braveheart
from trigami.executor import Executor
from trigami.guard import HardDeny
from trigami.policy import Policy
from trigami.tools import Toolbox
from trigami.ui import broker
from trigami.wisdom import Wisdom

from .test_build72_docview import FakeSystem, make_docx, no_real_programs  # noqa: F401  (the autouse guard against real programs)
from .test_policy import fake_which, public_resolver

BS = chr(92)


class Rig:
    pass


@pytest.fixture
def rig(tmp_path, monkeypatch):
    base = tmp_path.resolve()
    r = Rig()
    r.base, r.home, r.ws, r.trusted, r.other = base, base / "home", base / "ws", base / "trusted", base / "other"
    for d in (r.home, r.ws, r.trusted, r.other):
        d.mkdir()
    monkeypatch.setenv("TRIGAMI_HOME", str(r.home))
    Wisdom(r.home)
    r.hard = HardDeny.build(r.home)
    r.build(monkeypatch, Settings(roots=tuple(RootSpec(str(p), "rw") for p in (r.ws, r.trusted, r.other))))
    return r


def _build(self, monkeypatch, settings):
    self.system = FakeSystem(office=True)
    self.policy = Policy(self.ws, settings=settings, hard_deny=self.hard, resolver=public_resolver, which=fake_which)
    self.tb = Toolbox(self.ws, guard=self.policy.guard)
    self.tb.browser.can_see = True
    self.tb.docview.env = self.system.env()
    self.asked, self.answer = [], True

    def confirm(name, args, reason):
        self.asked.append((name, reason))
        return self.answer
    self.ex = Executor(self.policy, self.tb, confirm)
    return self


Rig.build = _build


def opened(rig_) -> bool:
    return bool(rig_.system.runs)


def run(rig_, path: str):
    return rig_.ex.run("view_document", {"path": path})


def own(rig_, path: Path) -> None:
    """Make `path` count as a file write_file made in this run (its bytes are those of that write)."""
    rig_.tb.adopt_created({rig_.tb._seen_key(path.resolve()): rig_.tb._file_hash(path)})


# ---- (b) own files -------------------------------------------------------------------------------------------------------------
def test_an_own_file_opens_with_no_card(rig):
    f = rig.ws / "mine.docx"
    make_docx(f)
    own(rig, f)
    d = rig.policy.check("view_document", {"path": "mine.docx"})
    assert d.verdict == "allow"
    res = run(rig, "mine.docx")
    assert res.status == "ok" and rig.asked == [] and opened(rig) and "Showing page" in res.text


def test_an_own_file_swapped_after_the_check_is_not_opened_without_approval(rig):
    f = rig.ws / "mine.docx"
    make_docx(f)
    own(rig, f)
    assert rig.policy.check("view_document", {"path": "mine.docx"}).verdict == "allow"
    make_docx(f, paras=("Somebody else's text",))  # swapped between the check and the tool
    text = rig.tb.specs["view_document"].func({"path": "mine.docx"})  # the tool, as the executor would call it after the "allow"
    assert not opened(rig) and "did not open this Word, Excel or PowerPoint file" in text and "Ask the person to approve" in text
    # a new check now asks, and without a yes nothing opens
    assert rig.policy.check("view_document", {"path": "mine.docx"}).rule == "doc.office_foreign"
    rig.answer = False
    assert run(rig, "mine.docx").status == "declined" and not opened(rig)


def test_a_file_that_is_swapped_for_a_stranger_between_copy_and_judgement_is_judged_on_the_copy(rig):
    f = rig.ws / "mine.docx"
    make_docx(f)
    own(rig, f)
    real = docview.shutil.copyfile

    def copy_then_swap(src, dst, *a, **k):
        out = real(src, dst, *a, **k)
        make_docx(Path(src), paras=("swapped after the copy",))  # the original changes; the copy still holds the own bytes
        return out
    docview.shutil.copyfile = copy_then_swap
    try:
        text = rig.tb.specs["view_document"].func({"path": "mine.docx"})
    finally:
        docview.shutil.copyfile = real
    assert opened(rig) and "Showing page" in text  # the copy is what is handed on, and it is the own file's bytes


# ---- (c) trusted folders -------------------------------------------------------------------------------------------------------
def test_a_file_in_a_trusted_folder_opens_with_no_card_and_one_outside_it_asks(rig):
    assert officetrust.add(rig.home, str(rig.trusted)) == (True, "")
    make_docx(rig.trusted / "in.docx")
    make_docx(rig.other / "out.docx")
    assert rig.policy.check("view_document", {"path": str(rig.trusted / "in.docx")}).verdict == "allow"
    res = run(rig, str(rig.trusted / "in.docx"))
    assert res.status == "ok" and rig.asked == [] and opened(rig)
    d = rig.policy.check("view_document", {"path": str(rig.other / "out.docx")})
    assert (d.verdict, d.locked, d.rule) == ("confirm", True, "doc.office_foreign")
    rig.system.runs.clear()
    assert run(rig, str(rig.other / "out.docx")).status == "ok" and len(rig.asked) == 1 and opened(rig)  # the person said yes: once


def test_removing_a_folder_makes_its_files_ask_again(rig):
    assert officetrust.add(rig.home, str(rig.trusted))[0]
    make_docx(rig.trusted / "in.docx")
    assert rig.policy.check("view_document", {"path": str(rig.trusted / "in.docx")}).verdict == "allow"
    assert officetrust.remove(rig.home, str(rig.trusted)) is True
    assert rig.policy.check("view_document", {"path": str(rig.trusted / "in.docx")}).rule == "doc.office_foreign"
    assert officetrust.listing(rig.home) == []


def test_a_file_swapped_to_a_stranger_outside_the_trusted_folder_at_copy_time_is_not_opened(rig):
    assert officetrust.add(rig.home, str(rig.trusted))[0]
    make_docx(rig.trusted / "in.docx")
    seen = []
    real = officetrust.is_trusted

    def trusted_then_removed(home, target, hard=None):
        seen.append(1)
        out = real(home, target, hard)
        if len(seen) == 1:
            officetrust.remove(rig.home, str(rig.trusted))  # the list changes right after the first look
        return out
    officetrust.is_trusted = trusted_then_removed
    try:
        text = rig.tb.specs["view_document"].func({"path": str(rig.trusted / "in.docx")})
    finally:
        officetrust.is_trusted = real
    assert not opened(rig) and "did not open this Word, Excel or PowerPoint file" in text  # judged again after the copy


def _refused(rig, raw, words):
    folder, why = officetrust.check_folder(raw, rig.home, rig.hard)
    assert folder is None and words in why, (raw, why)
    assert officetrust.add(rig.home, raw, rig.hard)[0] is False
    assert officetrust.load(rig.home) == []


def test_unc_and_device_spellings_are_refused_on_save(rig):
    for raw in (BS * 2 + "server" + BS + "share" + BS + "docs", "//server/share/docs", BS * 2 + "?" + BS + "C:" + BS + "Windows",
                BS * 2 + "." + BS + "C:" + BS + "Windows", "//?/C:/Windows", "//./C:/Windows",
                BS * 2 + "localhost" + BS + "c$" + BS + "Users", BS * 2 + "?" + BS + "UNC" + BS + "server" + BS + "share"):
        _refused(rig, raw, "another computer or a device path")


def test_the_trigami_home_the_key_folder_a_drive_root_and_the_profile_are_refused_on_save(rig):
    _refused(rig, str(rig.home), "own folder")
    (rig.home / "lessons").mkdir(exist_ok=True)
    _refused(rig, str(rig.home / "lessons"), "own folder")
    _refused(rig, str(rig.base), "own folder")  # contains the home
    key = rig.hard.key_dirs[0]
    key.mkdir(parents=True, exist_ok=True)
    _refused(rig, str(key), "approval key")
    _refused(rig, str(key.parent), "approval key")  # contains the key folder
    _refused(rig, Path(rig.base.anchor).as_posix(), "whole drive")
    _refused(rig, str(Path.home()), "user folder")
    _refused(rig, str(Path.home().parent), "user folder")  # contains the profile
    f = rig.other / "a.txt"
    f.write_text("x")
    _refused(rig, str(f), "existing folder")
    _refused(rig, str(rig.other / "nothing"), "existing folder")
    _refused(rig, "relative" + BS + "folder", "full path")
    _refused(rig, "", "full path")


def test_a_folder_that_turns_into_an_unacceptable_one_stops_counting(rig):
    sub = rig.trusted / "inner"
    sub.mkdir()
    assert officetrust.add(rig.home, str(sub))[0]
    make_docx(sub / "in.docx")
    assert officetrust.is_trusted(rig.home, sub / "in.docx", rig.hard) is True
    again = HardDeny.build(rig.home)
    again.key_dirs = [sub]  # (pretend the key folder now lies there): the re-check at use refuses it
    assert officetrust.is_trusted(rig.home, sub / "in.docx", again) is False
    assert officetrust.listing(rig.home, again)[0]["ok"] is False


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows only")
def test_a_junction_inside_a_trusted_folder_that_leads_outside_does_not_count(rig):
    import _winapi
    assert officetrust.add(rig.home, str(rig.trusted))[0]
    make_docx(rig.other / "far.docx")
    link = rig.trusted / "jump"
    _winapi.CreateJunction(str(rig.other), str(link))
    assert (link / "far.docx").is_file()
    assert officetrust.is_trusted(rig.home, link / "far.docx", rig.hard) is False
    d = rig.policy.check("view_document", {"path": str(link / "far.docx")})
    assert (d.verdict, d.rule) == ("confirm", "doc.office_foreign")
    # a trusted folder that is itself a junction is judged by where it leads: one leading into Trigami's home is refused
    bad = rig.base / "badlink"
    _winapi.CreateJunction(str(rig.home), str(bad))
    assert officetrust.check_folder(str(bad), rig.home, rig.hard)[0] is None


# ---- the list is signed, and the model cannot change it -------------------------------------------------------------------------
def _db(rig):
    return sqlite3.connect(rig.home / "lessons" / "wisdom.sqlite3")


def test_a_list_written_without_the_signature_is_ignored(rig):
    c = _db(rig)
    try:
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (officetrust.KEY, '["' + str(rig.trusted).replace(BS, BS * 2) + '"]'))
        c.commit()
    finally:
        c.close()
    assert officetrust.load(rig.home) == []
    make_docx(rig.trusted / "in.docx")
    assert rig.policy.check("view_document", {"path": str(rig.trusted / "in.docx")}).rule == "doc.office_foreign"


def test_a_saved_list_that_is_edited_outside_trigami_reads_as_empty(rig):
    assert officetrust.add(rig.home, str(rig.trusted))[0]
    assert officetrust.load(rig.home) == [str(rig.trusted)]
    c = _db(rig)
    try:
        c.execute("UPDATE meta SET value=? WHERE key=?", ('["' + str(rig.other).replace(BS, BS * 2) + '"]', officetrust.KEY))
        c.commit()
    finally:
        c.close()
    Wisdom(rig.home)
    tripwire._clear()
    tripwire._cache.clear()
    assert officetrust.load(rig.home) == []
    make_docx(rig.other / "out.docx")
    assert rig.policy.check("view_document", {"path": str(rig.other / "out.docx")}).rule == "doc.office_foreign"


def test_the_setting_is_a_protected_one_and_any_other_list_is_looser():
    assert officetrust.KEY in tripwire.SETTING_KEYS and tripwire.SETTING_DEFAULT[officetrust.KEY] == "[]"
    assert tripwire.looser(officetrust.KEY, '["a"]', '["b"]') is True and tripwire.looser(officetrust.KEY, '["a"]', '["a"]') is False
    assert tripwire.looser(officetrust.KEY, "[]", '["a"]') is False


def test_the_assistants_file_tools_and_shell_cannot_change_the_list(rig):
    db = rig.home / "lessons" / "wisdom.sqlite3"
    assert db.is_file()
    assert rig.policy.check("write_file", {"path": str(db), "content": "x"}).verdict == "deny"
    assert rig.policy.check("read_file", {"path": str(db)}).verdict == "deny"
    assert rig.policy.check("view_document", {"path": str(db)}).verdict == "deny"
    for cmd in ('python -c "import sqlite3; sqlite3.connect(r' + "'" + str(db) + "')" + '"', "cmdkey /add:Trigami /user:x /pass:y",
                'cmdkey /list', f'copy x "{db}"'):
        assert rig.policy.check("shell", {"command": cmd}).verdict != "allow", cmd
    # nor can the settings page's routes be reached except from this computer's own screen (graph_api's pattern)
    from trigami.ui import office_api
    assert {m for m, _p, _h in office_api.ROUTES} == {"GET", "POST"} and all("/api/office/" in p for _m, p, _h in office_api.ROUTES)


def test_the_settings_routes_exist_and_refuse_a_bad_folder(rig, monkeypatch):
    from trigami.ui import office_api
    from trigami.ui.store import ApiError

    class Req:
        def __init__(self, body=None):
            self.body, self.path = body, "/api/office/trusted"
    app = type("App", (), {"home": rig.home})()
    monkeypatch.setattr(office_api, "_local", lambda *a, **k: None)  # (the local-only gate is localaccess's own, tested there)
    assert office_api.get_trusted(app, Req())[1]["folders"] == []
    _s, st = office_api.post_add(app, Req({"path": str(rig.trusted)}))
    assert [f["path"] for f in st["folders"]] == [str(rig.trusted)] and st["folders"][0]["ok"] is True
    with pytest.raises(ApiError):
        office_api.post_add(app, Req({"path": BS * 2 + "server" + BS + "share"}))
    assert office_api.post_remove(app, Req({"path": str(rig.trusted)}))[1]["folders"] == []
    with pytest.raises(ApiError):
        office_api.post_remove(app, Req({"path": str(rig.trusted)}))


# ---- (d) Braveheart ------------------------------------------------------------------------------------------------------------
def test_braveheart_opens_a_file_the_scanner_passes_with_no_card(rig, monkeypatch):
    rig.build(monkeypatch, with_braveheart(Settings()))
    make_docx(rig.other / "out.docx")
    d = rig.policy.check("view_document", {"path": str(rig.other / "out.docx")})
    assert d.verdict == "allow" and d.rule == "braveheart"
    res = run(rig, str(rig.other / "out.docx"))
    assert res.status == "ok" and rig.asked == [] and opened(rig)


def test_braveheart_never_opens_a_file_the_scanner_fails_and_gives_no_automatic_yes(rig, monkeypatch):
    assert officetrust.set_mode(rig.home, "scan_pass")[0]  # (the default, "open all", opens it with a note: see test_build72_office_mode.py)
    rig.build(monkeypatch, with_braveheart(Settings()))
    bad = rig.other / "linked.docx"
    from .test_build72_w4_review_fixes import OOXML_BAD, docx_with
    docx_with(bad, **OOXML_BAD["includetext"])
    assert officeconv.inspect_source(".docx", bad)  # the scanner fails it
    assert rig.policy.check("view_document", {"path": str(bad)}).verdict == "allow"  # no card: there is nothing to approve
    res = run(rig, str(bad))
    assert not opened(rig) and rig.asked == [] and "did not open this file" in res.text
    old = rig.other / "theirs.doc"
    old.write_bytes(officeconv.OLE2_MAGIC + bytes(64))
    res = run(rig, str(old))
    assert not opened(rig) and "old-format" in res.text


def test_a_stub_that_is_not_a_real_office_file_is_never_opened_even_when_trusted_or_approved(rig):
    assert officetrust.add(rig.home, str(rig.trusted))[0]
    (rig.trusted / "stub.docx").write_bytes(b"PK\x03\x04")
    (rig.other / "stub.docx").write_bytes(b"PK\x03\x04")
    for p in (rig.trusted / "stub.docx", rig.other / "stub.docx"):
        rig.answer = True
        res = run(rig, str(p))
        assert not opened(rig) and rig.asked == [], p  # no card: the scanner fails it first
        assert "did not open this file" in res.text


def test_an_old_format_file_from_elsewhere_stays_text_only_even_in_a_trusted_folder(rig):
    assert officetrust.add(rig.home, str(rig.trusted))[0]
    (rig.trusted / "theirs.doc").write_bytes(officeconv.OLE2_MAGIC + bytes(64))
    res = run(rig, str(rig.trusted / "theirs.doc"))
    assert not opened(rig) and "old-format" in res.text


# ---- (a) the person's yes ------------------------------------------------------------------------------------------------------
def test_the_card_always_asks_for_a_stranger_in_every_profile_and_nothing_answers_it_by_itself(rig, monkeypatch):
    make_docx(rig.other / "out.docx")
    assert "doc.office_foreign" in broker.NEVER_AUTO_RULES
    for s in (Settings(roots=(RootSpec(str(rig.other), "rw"), RootSpec(str(rig.ws), "rw"))),
              Settings(profile="trusted-machine", roots=(RootSpec("*", "rw"),))):
        rig.build(monkeypatch, s)
        d = rig.policy.check("view_document", {"path": str(rig.other / "out.docx")})
        assert (d.verdict, d.locked, d.rule) == ("confirm", True, "doc.office_foreign")
    b = broker.ConfirmBroker(lambda kind, payload: None, timeout_s=0.2)  # "Stop asking" / a remembered answer / Braveheart's auto-yes
    b.braveheart, b.auto_all, b.auto_rules = False, True, {"doc.office_foreign"}
    got = b._ask_pending("r1", lambda: False, "view_document", "view_document out.docx", "opening this file", "doc.office_foreign", True, "",
                         timeout_s=0.2)
    assert got.approved is not True


def test_an_approved_card_opens_once_and_the_flag_is_cleared_after_one_call(rig):
    make_docx(rig.other / "out.docx")
    res = run(rig, str(rig.other / "out.docx"))
    assert res.status == "ok" and len(rig.asked) == 1 and opened(rig)
    assert rig.tb.office_approved is False
    rig.system.runs.clear()
    text = rig.tb.specs["view_document"].func({"path": str(rig.other / "out.docx")})  # the same call again, no new yes
    assert not opened(rig) and "Ask the person to approve" in text
    res = run(rig, str(rig.other / "out.docx"))  # through the executor it asks again
    assert len(rig.asked) == 2 and opened(rig)


def test_a_flag_left_set_does_not_survive_a_call_that_ends_early(rig):
    rig.tb.office_approved = True
    assert "error" in rig.tb.specs["view_document"].func({"path": "missing.docx"})
    assert rig.tb.office_approved is False


def test_a_declined_card_opens_nothing(rig):
    make_docx(rig.other / "out.docx")
    rig.answer = False
    res = run(rig, str(rig.other / "out.docx"))
    assert res.status == "declined" and not opened(rig) and rig.tb.office_approved is False


# ---- LibreOffice: macros off in its private profile ---------------------------------------------------------------------------
def test_the_libreoffice_profile_has_macros_off_before_the_command_runs(tmp_path):
    system = FakeSystem(office=False, soffice=r"C:" + BS + "LO" + BS + "soffice.exe")
    env = system.env()
    seen = []
    real_run = env.run

    def run_checking(argv, env_vars, timeout):
        url = next(a for a in argv if a.startswith("-env:UserInstallation=")).split("=", 1)[1]
        profile = Path(url2pathname(urlparse(url).path))
        xcu = profile / "user" / "registrymodifications.xcu"
        seen.append(xcu.read_text(encoding="utf-8") if xcu.is_file() else None)  # the file must exist BEFORE soffice starts
        return real_run(argv, env_vars, timeout)
    env.run = run_checking
    ws = tmp_path / "ws"
    ws.mkdir()
    make_docx(ws / "in.docx")
    tb = Toolbox(ws)
    tb.browser.can_see = True
    tb.docview.env = env
    tb.office_approved = True
    text = tb.specs["view_document"].func({"path": "in.docx"})
    assert "made into a PDF by LibreOffice" in text and len(seen) == 1 and seen[0] is not None
    assert "MacroSecurityLevel" in seen[0] and "<value>3</value>" in seen[0]
    assert "DisableMacrosExecution" in seen[0] and "<value>true</value>" in seen[0]
    assert "org.openoffice.Office.Common/Security/Scripting" in seen[0]
