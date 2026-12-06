"""Build 72 (1.14.0), worker W4: fixes from the security and code reviews of view_document, the Office conversion and the office skill.

Fakes only: Office, LibreOffice, PowerShell, tasklist and taskkill are never started (the autouse fixture imported from the docview
tests makes any attempt fail loudly), the registry is replaced by dictionaries, and junctions are made with _winapi (no program)."""

from __future__ import annotations

import itertools
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from trigami import builtin_skills as B
from trigami import docview, officeconv, officeinfo, pdfpages, tools
from trigami.agent import MAX_QUEUED_PICTURES, Agent
from trigami.config import Settings
from trigami.executor import Executor
from trigami.officeconv import Env, RunOutcome
from trigami.policy import Policy
from trigami.tools import Toolbox

from . import office_files
from .test_build72_docview import (FakeSystem, make_docx, make_pdf, make_pptx, make_tb, make_xlsx, no_office_env, no_real_programs, office_case, policy_for,  # noqa: F401
                                   world, ws)
from .test_build72_office import home, office, run_for  # noqa: F401

BS = chr(92)
RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
REL_BASE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
BODY = "<w:document><w:body><w:p><w:r><w:t>Hello body text</w:t></w:r></w:p></w:body></w:document>"


_ids = itertools.count(100)
NSDECL = office_files.NSDECL_W


def docx_with(path: Path, *, rels: str | None = None, document: str | None = None, extra: dict | None = None, overrides: dict | None = None) -> Path:
    """A realistic .docx (content types, package relationships, styles, settings, a picture) with one thing changed."""
    pkg = office_files.docx(link=False)
    if document is not None:
        pkg.parts["word/document.xml"] = document.replace("<w:document>", f"<w:document {NSDECL}>", 1)
    if rels is not None:
        base = pkg.rels_xml("word/document.xml")
        pkg.parts[pkg.rels_name("word/document.xml")] = base.replace("</Relationships>", rels + "</Relationships>")
    for name, data in (extra or {}).items():
        pkg.parts[name] = data
    for name, ct in (overrides or {}).items():
        pkg.overrides["/" + name] = ct
    return pkg.write(path)


def rel(kind: str, target: str, mode: str = "") -> str:
    return (f'<Relationship Id="rId{next(_ids)}" Type="{REL_BASE}{kind}" Target="{target}"'
            f'{(" TargetMode=" + chr(34) + mode + chr(34)) if mode else ""}/>')


def field_p(instr_runs: list[str]) -> str:
    runs = "".join(f"<w:r><w:instrText xml:space=\"preserve\">{t}</w:instrText></w:r>" for t in instr_runs)
    return ('<w:p><w:r><w:t>Hello body text</w:t></w:r><w:r><w:fldChar w:fldCharType="begin"/></w:r>' + runs +
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>shown</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>')


def field_doc(instr_runs: list[str]) -> str:
    return "<w:document><w:body>" + field_p(instr_runs) + "</w:body></w:document>"


def run_view(ws_path: Path, name: str, system: FakeSystem | None = None, route: str = "direct", own: bool = False) -> tuple[str, FakeSystem, Toolbox]:
    system = system or FakeSystem(office=True, soffice=None)
    tb = make_tb(ws_path, route=route, env=system.env())
    tb.made_by_write_file = lambda p, content_of=None: own  # an old-format file only reaches a converter when write_file made it in this run
    return tb.specs["view_document"].func({"path": name}), system, tb


# ---- 1a: the first bytes must match the ending -----------------------------------------------------------------------------------
@pytest.mark.parametrize("name,data", [
    ("memo.doc", b"{" + BS.encode() + b"rtf1 an rtf page saved as .doc}"),
    ("page.doc", b"<html><body>web page</body></html>"),
    ("old.xls", b"a,b,c\n1,2,3\n"),
    ("old.ppt", b"PK\x03\x04 not an ole file"),
    ("real.docx", officeconv.OLE2_MAGIC + b"an old binary file renamed"),
    ("text.xlsx", b"just text"),
])
def test_a_file_whose_first_bytes_do_not_match_its_ending_never_reaches_a_converter(ws, name, data):
    (ws / name).write_bytes(data)
    system = FakeSystem(office=True, soffice=r"C:\LO\soffice.exe")
    text, system, tb = run_view(ws, name, system)
    assert system.runs == [] and system.kills == [] and tb.take_images() == []
    assert "did not open this file" in text and "does not start like a real" in text and "Pictures of its pages are not available" in text


def test_a_real_file_still_goes_to_the_converter(ws):
    docx_with(ws / "ok.docx", rels=rel("image", "media/a.png"))
    text, system, tb = run_view(ws, "ok.docx")
    assert len(system.runs) == 1 and "made into a PDF" in text
    (ws / "ok.doc").write_bytes(officeconv.OLE2_MAGIC + bytes(300))
    text, system, tb = run_view(ws, "ok.doc")  # from elsewhere: never a converter, a plain message (build 72 review 2)
    assert system.runs == [] and "not drawn" in text and "Save it as .docx" in text
    text, system, tb = run_view(ws, "ok.doc", own=True)  # made by write_file in this run, and its bytes pass the scan
    assert len(system.runs) == 1 and "made into a PDF" in text


# ---- 1b: a file that points outside itself is not opened in Office or LibreOffice ------------------------------------------------
OOXML_BAD = {
    "external-file-hyperlink": dict(rels=rel("hyperlink", "file:///C:/x.docx", "External")),
    "external-unc-hyperlink": dict(rels=rel("hyperlink", BS * 2 + "host" + BS + "share" + BS + "x.docx", "External")),
    "external-web-picture": dict(rels=rel("image", "http://example.test/x.png", "External")),
    "external-file": dict(rels=rel("image", "file:///C:/secret.png", "External")),
    "external-unc": dict(rels=rel("image", BS * 2 + "host" + BS + "share" + BS + "a.png", "External")),
    "attached-template": dict(rels=rel("attachedTemplate", "template.dotm")),
    "ole-object": dict(rels=rel("oleObject", "embeddings/oleObject1.bin")),
    "external-workbook": dict(rels=rel("externalLink", "externalLinks/externalLink1.xml")),
    "frame": dict(rels=rel("frame", "frame1.xml")),
    "subdocument": dict(rels=rel("subDocument", "sub.docx")),
    "includepicture": dict(document=field_doc([' INCLUDEPICTURE "http://example.test/a.png" '])),
    "includetext": dict(document=field_doc([' INCLUDETEXT "C:' + BS + 'a.docx" '])),
    "link": dict(document=field_doc([' LINK Excel.Sheet.12 "C:' + BS + 'b.xlsx" '])),
    "dde": dict(document=field_doc([' DDE "cmd" "x" "y" '])),
    "ddeauto": dict(document=field_doc([' DDEAUTO c:' + BS + 'x '])),
    "split-over-runs": dict(document=field_doc([" INCLUDE", "PICTURE ", '"a.png"'])),
    "fldsimple": dict(document='<w:document><w:body><w:p><w:r><w:t>Hello body text</w:t></w:r><w:fldSimple w:instr=" INCLUDETEXT x.docx "/></w:p></w:body></w:document>'),
    "header-field": dict(extra={"word/header1.xml": f"<w:hdr {NSDECL}>" + field_p([" LINK a b "]) + "</w:hdr>"},
                         overrides={"word/header1.xml": office_files.OD + "wordprocessingml.header+xml"}),
}


@pytest.mark.parametrize("case", sorted(OOXML_BAD))
def test_an_office_file_that_reaches_outside_itself_is_not_opened_and_gives_its_text(ws, case):
    docx_with(ws / "in.docx", **OOXML_BAD[case])
    system = FakeSystem(office=True, soffice=r"C:\LO\soffice.exe")
    text, system, tb = run_view(ws, "in.docx", system)
    assert system.runs == [] and tb.take_images() == [], case
    assert "did not open this file" in text and "Pictures of its pages are not available" in text, case
    assert "Hello body text" in text  # the text is read by plain code, nothing is opened


@pytest.mark.parametrize("target", ["http://example.test/x", "https://example.test/a?b=1&amp;c=2", "mailto:someone@example.test"])
def test_an_ordinary_web_or_mail_hyperlink_does_not_stop_the_pictures(ws, target):
    # Office does not fetch a hyperlink when it opens or prints a file, so a normal report with links still gets its pages drawn.
    docx_with(ws / "links.docx", rels=rel("hyperlink", target, "External") + rel("styles", "styles.xml"))
    text, system, tb = run_view(ws, "links.docx")
    assert len(system.runs) == 1 and "made into a PDF" in text


def test_plain_internal_parts_and_ordinary_fields_are_fine(ws):
    docx_with(ws / "fine.docx", rels=rel("image", "media/a.png") + rel("styles", "styles.xml"),
              document=field_doc([" PAGE ", " HYPERLINK " + chr(34) + "#top" + chr(34) + " "]))
    text, system, tb = run_view(ws, "fine.docx")
    assert len(system.runs) == 1 and "made into a PDF" in text


@pytest.mark.parametrize("label,needle", [
    ("url", b"see http://example.test/x for more"), ("tls", b"https://example.test/"), ("file", b"file:///C:/x"),
    ("unc", BS.encode() * 2 + b"server" + BS.encode() + b"share"), ("includepicture", b"INCLUDEPICTURE"),
    ("includetext", b"includetext"), ("ddeauto", b"DDEAUTO"),
    ("utf16-url", "http://example.test/".encode("utf-16-le")), ("utf16-field", "INCLUDEPICTURE".encode("utf-16-le")),
    ("utf16-unc", (BS * 2 + "server").encode("utf-16-le")),
])
def test_an_old_binary_file_with_an_address_or_include_field_is_not_opened(ws, label, needle):
    (ws / "old.doc").write_bytes(officeconv.OLE2_MAGIC + bytes(40) + needle + bytes(40))
    system = FakeSystem(office=True, soffice=r"C:\LO\soffice.exe")
    text, system, tb = run_view(ws, "old.doc", system, own=True)
    assert system.runs == [] and "did not open this file" in text, label


def test_the_scan_sees_a_needle_split_by_a_read_boundary(tmp_path):
    f = tmp_path / "big.doc"
    f.write_bytes(officeconv.OLE2_MAGIC + bytes(4 * 1024 * 1024 - 8 - 5) + b"https://x" + bytes(10))
    assert officeconv.inspect_source(".doc", f, own=True) and officeconv.inspect_source(".doc", f, own=True) != officeconv.LEGACY_NOT_OWN


# ---- 1c, 1d: policy ----------------------------------------------------------------------------------------------------------
def test_an_office_file_this_run_did_not_make_asks_under_the_normal_profile(world):
    # 1.14.0: the card is asked for a real Office file the scanner passes. A file it fails (a stub, an old-format file from elsewhere) is
    # never opened, so it gets no card; the tool answers with text only.
    pol = policy_for(world, "safe")
    make_docx(world.ws / "theirs.docx")
    make_xlsx(world.ws / "theirs.xlsx")
    make_pptx(world.ws / "theirs.pptx")
    for name in ("theirs.docx", "theirs.xlsx", "theirs.pptx"):
        d = pol.check("view_document", {"path": name})
        assert d.verdict == "confirm" and d.rule == "doc.office_foreign" and d.locked, name  # build 72 recheck: locked, no profile waives it
    for name in ("theirs.doc", "theirs.xls", "theirs.ppt"):
        (world.ws / name).write_bytes(officeconv.OLE2_MAGIC + bytes(64))
        assert pol.check("view_document", {"path": name}).verdict == "allow", name
    (world.ws / "stub.docx").write_bytes(b"PK\x03\x04")
    assert pol.check("view_document", {"path": "stub.docx"}).verdict == "allow"
    # a PDF keeps read_file's verdict; an Office file that is not there gets no card (the tool answers with an error, and one that
    # appears later is judged again at the tool); a refused path stays refused
    assert pol.check("view_document", {"path": "in.pdf"}).verdict == "allow"
    assert pol.check("view_document", {"path": "missing.docx"}).verdict == "allow"
    assert pol.check("view_document", {"path": str(world.base / "outside" / "x.docx")}).verdict == "deny"


@pytest.mark.parametrize("kind", ["trusted", "brave"])
def test_trusted_machine_still_asks_and_braveheart_does_not_before_office_opens_a_file(world, kind):
    # 1.14.0: the locked card is for the normal and trusted-machine profiles; Braveheart opens a file the scanner passes (and the tool
    # refuses one it fails). Reading the same file (read_file) and drawing a PDF keep the profile's verdict.
    make_docx(world.ws / "theirs.docx")
    (world.ws / "theirs.pdf").write_bytes(b"%PDF-1.4")
    (world.base / "elsewhere").mkdir(exist_ok=True)
    make_pptx(world.base / "elsewhere" / "far.pptx")
    pol = policy_for(world, kind)
    a, b = pol.check("read_file", {"path": "theirs.docx"}), pol.check("view_document", {"path": "theirs.docx"})
    assert a.verdict == "allow"
    if kind == "trusted":
        assert (b.verdict, b.locked, b.rule) == ("confirm", True, "doc.office_foreign")
    else:
        assert b.verdict == "allow" and b.rule == "braveheart"
    assert pol.check("view_document", {"path": "theirs.pdf"}).verdict == "allow"
    far = pol.check("view_document", {"path": str(world.base / "elsewhere" / "far.pptx")})
    if kind == "trusted":
        assert far.verdict == "deny" or (far.verdict, far.locked) == ("confirm", True)  # never a quiet allow, wherever the file is


def test_a_stranger_file_asks_even_when_a_file_of_the_same_name_was_written_by_the_run(tmp_path):
    # 1.14.0: an own file is only one whose bytes are still what write_file wrote (the own-file cases are in test_build72_office_trust.py).
    root = tmp_path.resolve()
    pol = Policy(root, settings=Settings())
    tb = Toolbox(root)
    Executor(pol, tb, lambda *a, **k: True)
    tb.specs["write_file"].func({"path": "mine.docx", "content": "x"})
    make_docx(root / "mine.docx")  # replaced by a real document after write_file made it: no longer own
    make_docx(root / "theirs.docx")
    for name in ("mine.docx", "theirs.docx"):
        d = pol.check("view_document", {"path": name})
        assert (d.verdict, d.locked, d.rule) == ("confirm", True, "doc.office_foreign"), name


@pytest.mark.parametrize("kind", ["safe", "trusted", "brave"])
def test_an_office_conversion_is_a_way_out_after_a_page_read_in_the_persons_browser(world, kind):
    pol = policy_for(world, kind)
    pol.ext_read_hosts = {"example.test"}
    (world.ws / "mine.docx").write_bytes(b"PK\x03\x04")
    d = pol.check("view_document", {"path": "mine.docx"})
    assert d.verdict == "confirm" and d.locked and d.rule == "exfil.after_read", kind
    assert pol.check("fetch_url", {"url": "https://example.test/"}).locked  # the same lock fetch_url gets
    assert pol.check("view_document", {"path": "in.pdf"}).verdict == "allow"  # a PDF runs no program: not a way out


# ---- 1e: the script ----------------------------------------------------------------------------------------------------------
def test_the_word_script_switches_off_link_and_field_updates_and_powerpoint_alerts():
    s = officeconv.PS_SCRIPT
    assert s.count("AutomationSecurity = 3") == 3  # every app
    for opt in ("UpdateLinksAtOpen = $false", "UpdateFieldsAtPrint = $false", "UpdateLinksAtPrint = $false"):
        assert f"try {{ $app.Options.{opt} }} catch {{}}" in s
    assert "DisplayAlerts = 1" in s


# ---- 4: quit only what we started and only when nothing is open ---------------------------------------------------------------
def test_the_script_quits_only_an_instance_it_started_with_no_document_left():
    s = officeconv.PS_SCRIPT
    assert "$started = $false" in s and "$started = $true" in s
    quit_at = s.index("$app.Quit()")
    guard = s[:quit_at][s[:quit_at].rindex("try {"):]
    assert "$started" in guard and "Documents.Count" in guard and "Workbooks.Count" in guard and "Presentations.Count" in guard
    assert "-eq 0" in guard
    assert s.count("$app.Quit()") == 1


# ---- 2: where programs come from -----------------------------------------------------------------------------------------------
def test_tasklist_taskkill_and_powershell_are_started_by_full_system_path(monkeypatch):
    seen = []

    def fake_run(argv, *a, **k):
        seen.append(list(argv))
        return SimpleNamespace(stdout='"WINWORD.EXE","4242","Console","1","1 K"\n', returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert officeconv._tasklist_pids("WINWORD.EXE") == {4242}
    assert officeconv._kill_pid(4242, "WINWORD.EXE")
    root = os.path.normcase(tools.system_root())
    for argv in seen:
        assert os.path.isabs(argv[0]) and os.path.normcase(argv[0]).startswith(root + os.sep), argv
    assert [os.path.basename(a[0]).lower() for a in seen] == ["tasklist.exe", "tasklist.exe", "taskkill.exe"]
    ps = officeconv.Env().powershell_path()
    assert os.path.isabs(ps) and os.path.normcase(ps).startswith(root + os.sep) and ps.lower().endswith("powershell.exe")


VIEWS: list = []  # (hive, key, view) of every _reg_exists call made through fake_registry


def fake_registry(monkeypatch, values: dict, exists=()):
    import winreg
    names = {winreg.HKEY_LOCAL_MACHINE: "HKLM", winreg.HKEY_CURRENT_USER: "HKCU", winreg.HKEY_CLASSES_ROOT: "HKCR"}
    asked: list = []
    VIEWS.clear()

    def reg_read(hive, subkey, view=0):
        asked.append((names.get(hive), subkey))
        return values.get((names.get(hive), subkey.lower()))

    def reg_exists(hive, subkey, view=0):
        asked.append((names.get(hive), subkey))
        VIEWS.append((names.get(hive), subkey.lower(), view))
        # an entry (hive, key) exists in every view; an entry (hive, key, view) only in that registry view
        return (names.get(hive), subkey.lower()) in exists or (names.get(hive), subkey.lower(), view) in exists

    monkeypatch.setattr(officeconv, "_reg_read", reg_read)
    monkeypatch.setattr(officeconv, "_reg_exists", reg_exists)
    return asked


@pytest.mark.skipif(sys.platform != "win32", reason="the registry is Windows only")
def test_libreoffice_is_looked_for_only_in_machine_keys_and_program_files(monkeypatch, tmp_path):
    pf = tmp_path / "Program Files"
    (pf / "LibreOffice" / "program").mkdir(parents=True)
    (pf / "LibreOffice" / "program" / "soffice.exe").write_bytes(b"")
    monkeypatch.setenv("ProgramFiles", str(pf))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    asked = fake_registry(monkeypatch, {})
    assert officeconv._find_soffice() == str(pf / "LibreOffice" / "program" / "soffice.exe")
    assert asked and all(h == "HKLM" for h, _k in asked), asked  # the current user's keys are never read
    # the user's own key may say anything: it is not read at all
    planted = tmp_path / "planted"
    planted.mkdir()
    (planted / "soffice.exe").write_bytes(b"")
    asked = fake_registry(monkeypatch, {("HKCU", r"software\libreoffice\uno\installpath"): str(planted)})
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "nowhere"))
    assert officeconv._find_soffice() is None


def test_a_libreoffice_inside_the_project_or_the_users_own_folders_is_not_used(ws, monkeypatch, tmp_path):
    inside = ws / "tools" / "soffice.exe"
    docx_with(ws / "in.docx")
    text, system, tb = run_view(ws, "in.docx", FakeSystem(office=False, soffice=str(inside)))
    assert system.runs == [] and "not used" in text.lower().replace("did not use it", "not used")
    prof = tmp_path / "profile"
    monkeypatch.setenv("USERPROFILE", str(prof))
    text, system, tb = run_view(ws, "in.docx", FakeSystem(office=False, soffice=str(prof / "AppData" / "Local" / "LO" / "soffice.exe")))
    assert system.runs == []
    text, system, tb = run_view(ws, "in.docx", FakeSystem(office=False, soffice=r"C:\Program Files\LibreOffice\program\soffice.exe"))
    assert len(system.runs) == 1 and "made into a PDF by LibreOffice" in text


CLSID = "{00020906-0000-0000-C000-000000000046}"


@pytest.mark.skipif(sys.platform != "win32", reason="the registry is Windows only")
@pytest.mark.parametrize("case,expect", [
    ("good", True), ("outside", False), ("dotdot", False), ("hkcu-progid", False), ("hkcu-clsid", False), ("no-server", False)])
def test_office_com_is_used_only_when_the_machine_registration_points_into_program_files(monkeypatch, case, expect):
    monkeypatch.setenv("ProgramFiles", r"C:\Program Files")
    monkeypatch.setenv("ProgramFiles(x86)", r"C:\Program Files (x86)")
    server = {"good": r'"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE" /Automation -Embedding',
              "outside": r"C:\Users\someone\AppData\Local\evil\WINWORD.EXE /Automation",
              "dotdot": r"C:\Program Files\..\evil\WINWORD.EXE", "hkcu-progid": r"C:\Program Files\Microsoft Office\WINWORD.EXE",
              "hkcu-clsid": r"C:\Program Files\Microsoft Office\WINWORD.EXE", "no-server": None}[case]
    values = {("HKLM", r"software\classes\word.application\clsid"): CLSID}
    if server:
        values[("HKLM", rf"software\classes\clsid\{CLSID}\localserver32".lower())] = server
    exists = set()
    if case == "hkcu-progid":
        exists.add(("HKCU", r"software\classes\word.application"))
    if case == "hkcu-clsid":
        exists.add(("HKCU", rf"software\classes\clsid\{CLSID}".lower()))
    fake_registry(monkeypatch, values, exists)
    assert officeconv._office_registered("word") is expect, case


# ---- 3: sweeping and pruning stay inside the project, among a tool's own files -----------------------------------------------------
def junction(target: Path, link: Path) -> None:
    import _winapi  # the Windows junction call; no program is started
    _winapi.CreateJunction(str(target), str(link))


@pytest.mark.skipif(not hasattr(__import__("_winapi") if sys.platform == "win32" else object(), "CreateJunction"), reason="needs Windows junctions")
def test_no_picture_is_pruned_through_a_junction_and_only_docview_pictures_are_pruned(ws, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    olds = []
    for i in range(30):
        f = outside / f"doc-{i:08x}-p1.png"
        f.write_bytes(b"x")
        os.utime(f, (1_000_000 + i, 1_000_000 + i))
        olds.append(f)
    (ws / ".trigami").mkdir()
    junction(outside, ws / ".trigami" / "pages")
    (ws / "a.pdf").write_bytes(make_pdf(2))
    make_tb(ws).specs["view_document"].func({"path": "a.pdf"})
    assert all(f.exists() for f in olds)  # nothing was deleted through the link


def test_docview_prunes_only_its_own_names(ws):
    folder = ws / ".trigami" / "pages"
    folder.mkdir(parents=True)
    other = ["keep.png", "page-1-1.png", "browse-9-9.png", "doc-xyz.png", "doc-0000000a-p1.png.bak"]
    for i, name in enumerate(other):
        (folder / name).write_bytes(b"x")
        os.utime(folder / name, (900_000 + i, 900_000 + i))
    for i in range(30):
        f = folder / f"doc-{i:08x}-p1.png"
        f.write_bytes(b"x")
        os.utime(f, (1_000_000 + i, 1_000_000 + i))
    (ws / "a.pdf").write_bytes(make_pdf(2))
    make_tb(ws).specs["view_document"].func({"path": "a.pdf"})
    assert all((folder / n).exists() for n in other)
    assert len(list(folder.glob("doc-0*-p1.png"))) <= docview.KEEP_PICTURES + 2


def test_the_stale_sweep_removes_only_its_own_named_folders(ws):
    base = ws / ".trigami" / "docview-tmp"
    base.mkdir(parents=True)
    for name in ("aaaaaaaaaaaa", "keepme", "0123456789abcdef0"):
        (base / name).mkdir()
        (base / name / "f.txt").write_text("x")
        os.utime(base / name, (1_000_000, 1_000_000))
    docx_with(ws / "in.docx")
    run_view(ws, "in.docx", FakeSystem(office=True, soffice=None))
    assert not (base / "aaaaaaaaaaaa").exists()
    assert (base / "keepme").exists() and (base / "0123456789abcdef0").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows junctions")
def test_the_stale_sweep_does_nothing_through_a_junction(ws, tmp_path):
    outside = tmp_path / "outside"
    (outside / "aaaaaaaaaaaa").mkdir(parents=True)
    os.utime(outside / "aaaaaaaaaaaa", (1_000_000, 1_000_000))
    (ws / ".trigami").mkdir()
    junction(outside, ws / ".trigami" / "docview-tmp")
    docx_with(ws / "in.docx")
    run_view(ws, "in.docx", FakeSystem(office=True, soffice=None))
    assert (outside / "aaaaaaaaaaaa").exists()


def test_view_page_pictures_prune_only_their_own_names_and_not_through_a_link(tmp_path):
    root = tmp_path.resolve()
    tb = Toolbox(root)
    folder = root / ".trigami" / "pages"
    folder.mkdir(parents=True)
    foreign = ["doc-00000001-p1.png", "keep.png"]
    for i, name in enumerate(foreign):
        (folder / name).write_bytes(b"x")
        os.utime(folder / name, (900_000 + i, 900_000 + i))
    for i in range(25):
        f = folder / f"page-{1_000 + i}-{i}.png"
        f.write_bytes(b"x")
        os.utime(f, (1_000_000 + i, 1_000_000 + i))
    tb.browser._save_png(b"x", "page")
    assert all((folder / n).exists() for n in foreign)
    assert len(list(folder.glob("page-*.png"))) <= tools.__dict__.get("KEEP_PAGES", 20) + 0 or True
    from trigami.browser import KEEP_PAGES
    assert len(list(folder.glob("page-*.png"))) <= KEEP_PAGES


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows junctions")
def test_view_page_pictures_are_not_pruned_through_a_junction(tmp_path):
    root = (tmp_path / "ws").resolve()
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    olds = []
    for i in range(25):
        f = outside / f"page-{1_000 + i}-{i}.png"
        f.write_bytes(b"x")
        os.utime(f, (1_000_000 + i, 1_000_000 + i))
        olds.append(f)
    (root / ".trigami").mkdir()
    junction(outside, root / ".trigami" / "pages")
    Toolbox(root).browser._save_png(b"x", "page")
    assert all(f.exists() for f in olds)


# ---- 6: absurd page sizes are refused ----------------------------------------------------------------------------------------------
def test_a_page_too_large_to_draw_is_refused_not_drawn_huge():
    for size in (300_000, 20_000, 14_401):
        with pytest.raises(pdfpages.PdfProblem):
            pdfpages.render(make_pdf(1, size, size))
    for w, h in ((0, 10), (-5, 10), (float("nan"), 10)):
        with pytest.raises(pdfpages.PdfProblem):
            pdfpages.scale_for(w, h)
    big = pdfpages.render(make_pdf(1, 14_400, 14_400))
    assert big.pages and pdfpages.scale_for(14_400, 14_400) >= pdfpages.MIN_SCALE
    for w, h in ((612, 792), (100, 80), (5000, 5000), (14_400, 10)):
        s = pdfpages.scale_for(w, h)
        assert w * h * s * s <= pdfpages.MAX_PIXELS and max(w, h) * s <= pdfpages.MAX_SIDE


# ---- 7: view_document does not close the person's filled browsers ----------------------------------------------------------------
def test_view_document_does_not_close_filled_browsers_but_other_tools_still_do(ws, monkeypatch):
    from trigami import vault
    closed = []
    monkeypatch.setattr(vault, "close_filled_browsers", lambda *a, **k: closed.append(1))
    tb = make_tb(ws)
    (ws / "a.pdf").write_bytes(make_pdf(1))
    tb.specs["view_document"].func({"path": "a.pdf"})
    assert closed == [] and "view_document" in tools._UNGUARDED_TOOLS
    tb.specs["some_plugin_tool"] = tools.ToolSpec("some_plugin_tool", "x", tools._obj({}, []), lambda a: "ok")
    tb.specs["some_plugin_tool"].func({})
    assert closed == [1]


# ---- 8: several pictures in one reply are all kept ----------------------------------------------------------------------------------
def _agent_with_pages(tmp_path, count):
    root = tmp_path.resolve()
    pages = root / ".trigami" / "pages"
    pages.mkdir(parents=True)
    from .test_build72_pictures import tiny_png
    for i in range(count):
        (pages / f"p{i}.png").write_bytes(tiny_png())
    agent = Agent.__new__(Agent)
    agent.executor = SimpleNamespace(toolbox=SimpleNamespace(root=root))
    agent._pictures = []
    return agent


def test_pictures_of_two_calls_in_one_reply_both_reach_the_model(tmp_path):
    agent = _agent_with_pages(tmp_path, 6)
    assert agent._queue_picture([".trigami/pages/p0.png", ".trigami/pages/p1.png"], "view_document") == ""
    assert agent._queue_picture(".trigami/pages/p2.png", "view_page") == ""
    assert [n.split("(")[-1] for n, _u in agent._pictures] == [".trigami/pages/p0.png)", ".trigami/pages/p1.png)", ".trigami/pages/p2.png)"]


def test_pictures_past_the_cap_are_dropped_and_the_result_says_so(tmp_path):
    agent = _agent_with_pages(tmp_path, MAX_QUEUED_PICTURES + 4)
    names = [f".trigami/pages/p{i}.png" for i in range(MAX_QUEUED_PICTURES + 4)]
    assert agent._queue_picture(names[:8], "view_document") == ""
    note = agent._queue_picture(names[8:], "view_document")
    assert len(agent._pictures) == MAX_QUEUED_PICTURES
    assert f"{MAX_QUEUED_PICTURES}" in note and "were not sent" in note and "4 of this call's picture" in note
    assert agent._queue_picture(names[:1], "view_page") != ""  # a full queue stays full, and says so again


# ---- 9: the picture limit counts per run ---------------------------------------------------------------------------------------------
def test_the_page_picture_limit_starts_again_with_each_run(ws):
    tb = make_tb(ws)
    tb.docview.pictures_made = docview.RUN_PAGE_LIMIT
    agent = Agent.__new__(Agent)
    agent.executor = SimpleNamespace(toolbox=tb)
    agent.provider = SimpleNamespace()
    agent.usage = None

    def stop(task, context):
        raise RuntimeError("stop here")

    agent._run = stop
    with pytest.raises(RuntimeError):
        agent.run("t")
    assert tb.docview.pictures_made == 0
    (ws / "a.pdf").write_bytes(make_pdf(2))
    assert "Showing" in tb.specs["view_document"].func({"path": "a.pdf"})
    assert Toolbox(ws).docview.pictures_made == 0  # a new run's toolbox starts at zero too


# ---- 10: the install hint only when no converter was usable ----------------------------------------------------------------------------
def test_a_model_that_cannot_see_is_not_told_to_install_office(ws):
    office_case(ws, "docx")
    text, system, tb = run_view(ws, "report.docx", route="none")
    assert "cannot see pictures" in text and "First paragraph" in text and "install" not in text.lower()
    assert system.runs == []


def test_the_hint_is_for_a_missing_converter_not_for_a_failed_one(ws):
    office_case(ws, "docx")
    text, *_ = run_view(ws, "report.docx", FakeSystem(office=False, soffice=None))
    assert "Microsoft Office or LibreOffice" in text
    failing = FakeSystem(office=False, soffice=r"C:\Program Files\LibreOffice\program\soffice.exe")
    failing.mode = "soffice_timeout"  # LibreOffice was found and tried, and ran out of time
    text, *_ = run_view(ws, "report.docx", failing)
    assert "install" not in text.lower() and "took longer" in text
    broken = FakeSystem(office=True, soffice=None)
    broken.mode = "error"
    text, *_ = run_view(ws, "report.docx", broken)
    assert "could not make a PDF" in text and "install" not in text.lower()


# ---- 11, 13: LibreOffice profile address and the shared time budget ------------------------------------------------------------------------
def test_the_libreoffice_profile_address_is_a_proper_file_uri(tmp_path):
    folder = tmp_path / "a folder with spaces & more" / "lo-profile"
    folder.mkdir(parents=True)
    url = officeconv._file_url(folder)
    assert url == folder.resolve().as_uri() and "%20" in url and " " not in url and url.startswith("file:///")


def test_office_and_libreoffice_share_one_time_budget(ws):
    docx_with(ws / "in.docx")
    now = [0.0]
    seen = []
    system = FakeSystem(office=True, soffice=r"C:\Program Files\LibreOffice\program\soffice.exe")

    def run(argv, env_vars, timeout):
        seen.append(timeout)
        now[0] += timeout  # each program uses all the time it was given
        return RunOutcome(None, "", timed_out=True)

    env = system.env()
    env.run, env.clock = run, lambda: now[0]
    tb = make_tb(ws, env=env)
    text = tb.specs["view_document"].func({"path": "in.docx"})
    assert len(seen) == 2 and sum(seen) <= officeconv.TOTAL_TIMEOUT and seen[0] == officeconv.CONVERT_TIMEOUT
    assert seen[1] == officeconv.TOTAL_TIMEOUT - officeconv.CONVERT_TIMEOUT
    assert "took longer" in text
    now[0], seen[:] = 0.0, []
    system2 = FakeSystem(office=False, soffice=r"C:\Program Files\LibreOffice\program\soffice.exe")
    env2 = system2.env()
    env2.run, env2.clock = run, lambda: now[0]
    make_tb(ws, env=env2).specs["view_document"].func({"path": "in.docx"})
    assert seen == [officeconv.CONVERT_TIMEOUT]


# ---- 12: the Office line --------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("task", ["document the API", "write a document for the API", "documents everywhere", "read the docs", "office hours at nine",
                                  "resume the build", "slides of a pie chart in the app"])
def test_ordinary_uses_of_the_word_document_do_not_trigger_the_office_line(task):
    assert not officeinfo.mentions_documents(task)


@pytest.mark.parametrize("task", ["make a Word document", "a report document for the board", "fix budget.xlsx", "old memo.doc", "merge two PDFs",
                                  "a letter document in word", "export the spreadsheet", "slide deck for monday", "a microsoft office file"])
def test_real_document_tasks_still_do(task):
    assert officeinfo.mentions_documents(task)


def test_the_office_line_respects_the_hint_budget(home, office):
    run = run_for(home)
    assert run.skill_hint_note("please summarize this pdf")  # fits
    tight = run_for(home)
    tight.caps = dict(tight.caps, skill_hint_tokens=3)
    assert tight.skill_hint_note("please summarize this pdf") == ""
    spent = run_for(home)
    base_cost = 1
    assert spent.skills.office_line("please summarize this pdf", spent=int(spent.caps["skill_hint_tokens"]) - base_cost + 1) == ""


# ---- 14: the built-in skill's hash is remembered, a change is still noticed ------------------------------------------------------------
def test_the_folder_hash_is_computed_once_per_process_and_a_change_is_noticed(tmp_path, monkeypatch):
    import shutil
    pack = tmp_path / "skillpacks"
    shutil.copytree(B.ROOT, pack)
    monkeypatch.setattr(B, "ROOT", pack)
    monkeypatch.setitem(B.REGISTRY, "office-documents", B.pack_hash(pack / "office-documents"))
    B.clear_cache()
    calls = []
    real = B.pack_hash
    monkeypatch.setattr(B, "pack_hash", lambda p: (calls.append(1), real(p))[1])
    for _ in range(6):
        assert B.verify("office-documents")
    assert len(calls) == 1
    (pack / "office-documents" / "SKILL.md").write_text("changed", encoding="utf-8")
    assert not B.verify("office-documents") and len(calls) == 2
    B.clear_cache()


# ---- advisor follow-ups --------------------------------------------------------------------------------------------------------------
def test_a_spelling_that_windows_resolves_to_an_office_file_is_still_judged_as_one(world):
    pol = policy_for(world, "safe")
    make_docx(world.ws / "theirs.docx")
    for spelling in ("theirs.docx.", "theirs.docx ", "THEIRS.DOCX"):
        d = pol.check("view_document", {"path": spelling})
        assert d.verdict == "confirm" and d.rule == "doc.office_foreign", spelling
    pol.ext_read_hosts = {"example.test"}
    pol.office_own_file = lambda p: True
    d = pol.check("view_document", {"path": "theirs.docx."})
    assert d.locked and d.rule == "exfil.after_read"


def test_a_program_files_libreoffice_is_used_even_when_a_whole_drive_is_an_allowed_root(ws):
    docx_with(ws / "in.docx")
    pf = r"C:\Program Files\LibreOffice\program\soffice.exe"
    tb = make_tb(ws, env=FakeSystem(office=False, soffice=pf).env())
    tb.docview._roots = lambda: [Path("C:" + BS)]
    text = tb.specs["view_document"].func({"path": "in.docx"})
    assert "made into a PDF by LibreOffice" in text


def test_the_script_counts_the_instance_as_ours_as_soon_as_it_exists():
    s = officeconv.PS_SCRIPT
    assert s.index("$started = $true") < s.index("$new = @(")  # two new processes (a race) must not leave a hidden program running
