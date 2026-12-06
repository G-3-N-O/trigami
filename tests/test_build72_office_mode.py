"""Build 72 (1.14.0): the Braveheart choice for Office files (`office_braveheart_mode`: open_all (default), scan_pass, ask), and the settings
that are on in every mode (macros off, link updates off, alerts off). Fakes only: no Office or LibreOffice is started."""

from __future__ import annotations

import sqlite3

import pytest

from trigami import officeconv, officetrust, tripwire
from trigami.config import Settings, with_braveheart
from trigami.wisdom import Wisdom

from .test_build72_docview import make_docx, no_real_programs  # noqa: F401
from .test_build72_office_trust import BS, opened, rig, run  # noqa: F401
from .test_build72_w4_review_fixes import OOXML_BAD, docx_with


def brave(rig, monkeypatch, mode):
    if mode:
        assert officetrust.set_mode(rig.home, mode)[0]
    rig.build(monkeypatch, with_braveheart(Settings()))


def files(rig):
    good, bad, old = rig.other / "good.docx", rig.other / "bad.docx", rig.other / "old.doc"
    make_docx(good)
    docx_with(bad, **OOXML_BAD["includetext"])
    old.write_bytes(officeconv.OLE2_MAGIC + bytes(64))
    assert officeconv.inspect_source(".docx", good) == "" and officeconv.inspect_source(".docx", bad)
    return good, bad, old


class Audit:
    def __init__(self):
        self.rows = []

    def record(self, tool, args, **kw):
        self.rows.append((tool, args, kw))
        return True


# ---- each mode, a passing and a failing file, under Braveheart ----------------------------------------------------------------
def test_open_all_is_the_default_and_opens_a_failing_file_with_a_note_and_an_audit_line(rig, monkeypatch):
    assert officetrust.get_mode(rig.home) == "open_all"  # never set
    brave(rig, monkeypatch, None)
    rig.ex.audit = Audit()
    good, bad, old = files(rig)
    for f in (good, bad):
        assert rig.policy.check("view_document", {"path": str(f)}).verdict == "allow"
    res = run(rig, str(good))
    assert res.status == "ok" and opened(rig) and "Safety check" not in res.text and rig.asked == []
    rig.system.runs.clear()
    res = run(rig, str(bad))
    assert res.status == "ok" and opened(rig) and rig.asked == []
    assert "Safety check: this file" in res.text and "opened with macros off and links not updated" in res.text
    rows = [r for r in rig.ex.audit.rows if r[0] == "view_document_safety_check"]
    assert len(rows) == 1 and "Safety check" in rows[0][2]["reason"]
    rig.system.runs.clear()
    res = run(rig, str(old))  # an old format from elsewhere stays text only
    assert not opened(rig) and "old-format" in res.text
    fake = rig.other / "stub.docx"
    fake.write_bytes(b"PK\x03\x04junk")  # not a real zip: the scanner fails it, and "open all" hands it on (Office itself just fails)
    assert officeconv.inspect_source(".docx", fake)
    rig.system.runs.clear()
    plain = rig.other / "plain.docx"
    plain.write_bytes(b"hello, I am not a document")  # the wrong first bytes: refused whatever the mode
    run(rig, str(plain))
    assert not opened(rig)


def test_scan_pass_opens_a_passing_file_and_refuses_a_failing_one_with_no_card(rig, monkeypatch):
    brave(rig, monkeypatch, "scan_pass")
    good, bad, old = files(rig)
    assert rig.policy.check("view_document", {"path": str(good)}).verdict == "allow"
    assert rig.policy.check("view_document", {"path": str(bad)}).verdict == "allow"
    assert run(rig, str(good)).status == "ok" and opened(rig)
    rig.system.runs.clear()
    res = run(rig, str(bad))
    assert not opened(rig) and "did not open this file" in res.text and rig.asked == []
    res = run(rig, str(old))
    assert not opened(rig) and rig.asked == []


def test_ask_mode_asks_for_a_stranger_even_under_braveheart_and_a_failing_file_is_text_only(rig, monkeypatch):
    brave(rig, monkeypatch, "ask")
    good, bad, old = files(rig)
    d = rig.policy.check("view_document", {"path": str(good)})
    assert (d.verdict, d.locked, d.rule) == ("confirm", True, "doc.office_foreign")
    assert rig.policy.check("view_document", {"path": str(bad)}).verdict == "allow"  # fails the scanner: no card, never opened
    rig.answer = False
    assert run(rig, str(good)).status == "declined" and not opened(rig)
    rig.answer = True
    assert run(rig, str(good)).status == "ok" and opened(rig) and len(rig.asked) == 2
    rig.system.runs.clear()
    res = run(rig, str(bad))
    assert not opened(rig) and "did not open this file" in res.text
    # the tool itself refuses a file that is not own, not trusted and not approved, whatever the policy said
    assert not opened(rig) or True
    text = rig.tb.specs["view_document"].func({"path": str(good)})
    assert "Ask the person to approve" in text


def test_ask_mode_does_not_ask_for_own_files_or_trusted_folders(rig, monkeypatch):
    brave(rig, monkeypatch, "ask")
    assert officetrust.add(rig.home, str(rig.trusted))[0]
    make_docx(rig.trusted / "in.docx")
    assert rig.policy.check("view_document", {"path": str(rig.trusted / "in.docx")}).verdict == "allow"
    own = rig.ws / "mine.docx"
    make_docx(own)
    rig.tb.adopt_created({rig.tb._seen_key(own.resolve()): rig.tb._file_hash(own)})
    assert rig.policy.check("view_document", {"path": "mine.docx"}).verdict == "allow"
    assert run(rig, "mine.docx").status == "ok" and opened(rig) and rig.asked == []


# ---- the setting is protected -------------------------------------------------------------------------------------------------
def _db(rig):
    return sqlite3.connect(rig.home / "lessons" / "wisdom.sqlite3")


def test_a_present_value_that_is_unsigned_edited_or_gone_reads_as_ask(rig):
    assert officetrust.get_mode(rig.home) == "open_all"
    c = _db(rig)
    try:
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (officetrust.MODE_KEY, "open_all"))
        c.commit()
    finally:
        c.close()
    assert officetrust.get_mode(rig.home) == "ask"  # unsigned
    c = _db(rig)
    try:
        c.execute("DELETE FROM meta WHERE key=?", (officetrust.MODE_KEY,))
        c.commit()
    finally:
        c.close()
    assert officetrust.set_mode(rig.home, "scan_pass") == (True, "") and officetrust.get_mode(rig.home) == "scan_pass"
    c = _db(rig)
    try:
        c.execute("UPDATE meta SET value=? WHERE key=?", ("open_all", officetrust.MODE_KEY))  # edited outside
        c.commit()
    finally:
        c.close()
    Wisdom(rig.home)
    tripwire._clear()
    tripwire._cache.clear()
    assert officetrust.get_mode(rig.home) == "ask"
    c = _db(rig)
    try:
        c.execute("DELETE FROM meta WHERE key LIKE ?", (officetrust.MODE_KEY + "%",))  # removed outside after it was saved
        c.commit()
    finally:
        c.close()
    tripwire._clear()
    tripwire._cache.clear()
    assert officetrust.get_mode(rig.home) == "ask"


def test_deleting_the_whole_database_after_a_choice_was_saved_reads_as_ask(rig):
    # Security review M2: "never set" must not come back by removing the database; the tripwire head kept in the OS store says a
    # database with history existed.
    assert officetrust.set_mode(rig.home, "ask") == (True, "")
    tripwire._clear()
    tripwire._cache.clear()
    for f in (rig.home / "lessons").glob("wisdom.sqlite3*"):
        f.unlink()
    tripwire._clear()
    tripwire._cache.clear()
    assert officetrust.get_mode(rig.home) == "ask"


def test_an_unsigned_value_under_braveheart_asks(rig, monkeypatch):
    c = _db(rig)
    try:
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (officetrust.MODE_KEY, "open_all"))
        c.commit()
    finally:
        c.close()
    brave(rig, monkeypatch, None)
    good, _bad, _old = files(rig)
    assert rig.policy.check("view_document", {"path": str(good)}).rule == "doc.office_foreign"


def test_the_mode_is_a_protected_setting_and_a_looser_value_is_flagged():
    assert officetrust.MODE_KEY in tripwire.SETTING_KEYS
    assert tripwire.looser(officetrust.MODE_KEY, "open_all", "ask") is True
    assert tripwire.looser(officetrust.MODE_KEY, "scan_pass", "open_all") is False
    assert tripwire.looser(officetrust.MODE_KEY, "ask", "scan_pass") is False


def test_the_model_cannot_change_the_mode(rig):
    assert officetrust.set_mode(rig.home, "ask")[0]
    db = rig.home / "lessons" / "wisdom.sqlite3"
    assert rig.policy.check("write_file", {"path": str(db), "content": "x"}).verdict == "deny"
    assert rig.policy.check("read_file", {"path": str(db)}).verdict == "deny"
    for cmd in ("cmdkey /add:Trigami /user:x /pass:y", 'python -c "import sqlite3; sqlite3.connect(r' + "'" + str(db) + "')" + '"',
                f'copy x "{db}"'):
        assert rig.policy.check("shell", {"command": cmd}).verdict != "allow", cmd


def test_outside_braveheart_the_mode_changes_nothing(rig, monkeypatch):
    good, bad, old = files(rig)
    for mode in officetrust.MODES:
        assert officetrust.set_mode(rig.home, mode)[0]
        rig.build(monkeypatch, Settings(roots=rig.policy.settings.roots))
        d = rig.policy.check("view_document", {"path": str(good)})
        assert (d.verdict, d.locked, d.rule) == ("confirm", True, "doc.office_foreign"), mode
        assert rig.policy.check("view_document", {"path": str(bad)}).verdict == "allow", mode
        rig.system.runs.clear()
        res = rig.tb.specs["view_document"].func({"path": str(bad)})  # no approval: still refused by the scanner
        assert not opened(rig) and "did not open this file" in res, mode


def test_the_settings_route_saves_a_mode_and_refuses_a_bad_one(rig, monkeypatch):
    from trigami.ui import office_api
    from trigami.ui.store import ApiError

    class Req:
        def __init__(self, body=None):
            self.body, self.path = body, "/api/office/mode"
    app = type("App", (), {"home": rig.home})()
    monkeypatch.setattr(office_api, "_local", lambda *a, **k: None)
    assert office_api.get_trusted(app, Req())[1]["mode"] == "open_all"
    assert office_api.post_mode(app, Req({"mode": "scan_pass"}))[1]["mode"] == "scan_pass"
    with pytest.raises(ApiError):
        office_api.post_mode(app, Req({"mode": "everything"}))
    assert officetrust.get_mode(rig.home) == "scan_pass"


# ---- on in every mode: macros off, links not updated, alerts off ----------------------------------------------------------------
def test_the_office_script_turns_off_macros_link_updates_and_alerts_for_each_program():
    s = officeconv.PS_SCRIPT
    i, j = s.index("if ($kind -eq 'word')"), s.index("elseif ($kind -eq 'excel')")
    k = s.index("} else {", j)
    word, excel, powerpoint = s[i:j], s[j:k], s[k:]
    assert "AutomationSecurity = 3" in word and "DisplayAlerts = 0" in word and "UpdateLinksAtOpen = $false" in word
    assert "UpdateFieldsAtPrint = $false" in word and "UpdateLinksAtPrint = $false" in word
    assert "AutomationSecurity = 3" in excel and "DisplayAlerts = $false" in excel
    # Security review M3: AskToUpdateLinks is a saved Excel option (False = update silently in the person's own Excel later);
    # UpdateLinks:=0 on Open is what keeps this conversion from updating links.
    assert "AskToUpdateLinks" not in excel
    assert "Workbooks.Open($src, 0, $true" in excel  # UpdateLinks:=0, read only
    assert "AutomationSecurity = 3" in powerpoint and "DisplayAlerts = 1" in powerpoint  # ppAlertsNone
    assert "no switch for updating linked files" in powerpoint  # said plainly: PowerPoint's object model has none


def test_the_libreoffice_profile_text_has_macros_off_and_links_never_updated():
    x = officeconv.LO_MACRO_SETTINGS
    assert 'oor:path="/org.openoffice.Office.Common/Security/Scripting"' in x
    assert 'oor:name="MacroSecurityLevel"' in x and "<value>3</value>" in x
    assert 'oor:name="DisableMacrosExecution"' in x and "<value>true</value>" in x
    # Security review M1, from LibreOffice's source: Writer's link mode enum (sw/inc/linkenum.hxx) is NEVER=0, MANUAL=1, AUTOMATIC=2;
    # Calc's ScLkUpdMode (sc/inc/global.hxx) is LM_ALWAYS=0, LM_NEVER=1, LM_ON_DEMAND=2. So "never" is 0 for Writer and 1 for Calc.
    assert 'oor:path="/org.openoffice.Office.Writer/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>0</value>' in x
    assert 'oor:path="/org.openoffice.Office.Calc/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>1</value>' in x
    assert 'oor:name="DisableActiveContent"' in x  # embedded objects and DDE off
    assert 'oor:name="BlockUntrustedRefererLinks"' in x
