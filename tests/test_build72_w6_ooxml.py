"""Build 72 (1.14.0), worker W6: the allowlist reader that decides whether a Word, Excel or PowerPoint file may be opened by Office or
LibreOffice (trigami/ooxmlscan.py), and the small items that go with it (N4 the run's own files, N5 the Graph settings signature in the
tripwire, N7 the registry views and PSModulePath, N9 the formula tokenizer).

Fakes only: no Office, LibreOffice, PowerShell or registry is touched. Every refusal test starts from a clean, realistic baseline built in
tests/office_files.py and changes one thing; the reason text is asserted so a file is never refused for another reason than the one tested."""

from __future__ import annotations

import sqlite3
import sys
import zipfile
from pathlib import Path

import pytest

from trigami import officeconv, ooxmlscan, tripwire
from trigami.executor import Executor
from trigami.graph import config as GC
from trigami.graph.tools import formula_problem
from trigami.policy import Policy
from trigami.tools import Toolbox
from trigami.wisdom import Wisdom

from . import office_files as F
from .test_build72_docview import FakeSystem, make_tb, no_real_programs, policy_for, world, ws  # noqa: F401
from .test_build72_w4_review_fixes import REL_BASE, VIEWS, fake_registry  # noqa: F401

OUTSIDE = "outside itself"
NOT_OPEN = "Trigami does not open"
FIELD = "field"
FORMULA = "formula"
BS = chr(92)
RTF_CT = "application/rtf"


def check(pkg: F.Pkg, tmp_path: Path, ext: str = ".docx", encoding: str = "utf-8") -> str:
    path = pkg.write(tmp_path / f"case{ext}", encoding)
    return officeconv.inspect_source(ext, path)


def add_rel(pkg: F.Pkg, raw: str, source: str = "word/document.xml") -> F.Pkg:
    """Put a hand-written <Relationship .../> into the relationships part of `source`."""
    base = pkg.rels_xml(source)
    pkg.parts[pkg.rels_name(source)] = base.replace("</Relationships>", raw + "</Relationships>")
    return pkg


def doc_with(pkg: F.Pkg, xml_inside_body: str) -> F.Pkg:
    pkg.parts["word/document.xml"] = (f'<?xml version="1.0" encoding="UTF-8"?>\n<w:document {F.NSDECL_W}><w:body>{xml_inside_body}</w:body></w:document>')
    return pkg


# ---- clean files still pass ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("ext", [".docx", ".xlsx", ".pptx"])
def test_an_ordinary_file_with_a_web_hyperlink_and_a_picture_passes(tmp_path, ext):
    pkg = F.BUILDERS[ext]()
    assert any(r[3] == "External" for rels in pkg.rels.values() for r in rels)  # the baseline really has a web link ...
    assert any(name.endswith(".png") for name in pkg.parts)                        # ... and a picture
    assert check(pkg, tmp_path, ext) == ""


@pytest.mark.parametrize("ext", [".docx", ".xlsx", ".pptx"])
def test_an_ordinary_file_still_converts_through_view_document(ws, ext):
    F.BUILDERS[ext]().write(ws / f"report{ext}")
    system = FakeSystem(office=True, soffice=None)
    tb = make_tb(ws, env=system.env())
    text = tb.specs["view_document"].func({"path": f"report{ext}"})
    assert len(system.runs) == 1 and "made into a PDF" in text


def test_a_docx_with_custom_xml_glossary_footnotes_and_a_web_hyperlink_field_passes(tmp_path):
    pkg = doc_with(F.docx(), field_p_http())
    pkg.defaults["xml"] = "application/xml"
    pkg.add("customXml/item1.xml", "<b:Sources xmlns:b='urn:x'/>")
    pkg.add("customXml/itemProps1.xml", '<ds:datastoreItem xmlns:ds="http://schemas.openxmlformats.org/officeDocument/2006/customXml" ds:itemID="{1}"/>',
            F.OD + "customXmlProperties+xml")
    pkg.rel("word/document.xml", "rId40", "customXml", "../customXml/item1.xml")
    pkg.add("word/footnotes.xml", f'<w:footnotes xmlns:w="{F.W_NS}"/>', F.OD + "wordprocessingml.footnotes+xml")
    pkg.rel("word/document.xml", "rId41", "footnotes", "footnotes.xml")
    assert check(pkg, tmp_path) == ""


def field_p_http() -> str:
    return ('<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText> HYPERLINK "http://example.test/a" </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>site</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>')


def test_a_clean_svg_picture_passes_and_one_that_points_outside_is_refused(tmp_path):
    clean = F.docx()
    clean.defaults["svg"] = "image/svg+xml"
    clean.add("word/media/a.svg", '<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1" style="fill:url(#g)"/></svg>')
    assert check(clean, tmp_path) == ""
    bad = F.docx()
    bad.defaults["svg"] = "image/svg+xml"
    bad.add("word/media/a.svg", '<svg xmlns="http://www.w3.org/2000/svg" xmlns:x="http://www.w3.org/1999/xlink"><image x:href="http://e.test/a.png"/></svg>')
    assert OUTSIDE in check(bad, tmp_path)


# ---- the bypasses of the old regex scanner -------------------------------------------------------------------------------------
def test_a_character_reference_in_target_mode_is_decoded_before_judging(tmp_path):
    pkg = add_rel(F.docx(), f'<Relationship Id="rId50" Type="{REL_BASE}image" Target="http://example.test/a.png" TargetMode="&#69;xternal"/>')
    assert OUTSIDE in check(pkg, tmp_path)


def test_a_character_reference_in_the_type_is_decoded_before_judging(tmp_path):
    pkg = add_rel(F.docx(), f'<Relationship Id="rId50" Type="{REL_BASE}attached&#84;emplate" Target="template.dotm"/>')
    assert NOT_OPEN in check(pkg, tmp_path)


def test_a_literal_greater_than_in_an_attribute_does_not_cut_the_element(tmp_path):
    pkg = add_rel(F.docx(), f'<Relationship Id="rId50" Note="a>b" Type="{REL_BASE}image" Target="http://example.test/a.png" TargetMode="External"/>')
    assert OUTSIDE in check(pkg, tmp_path)


def test_a_prefixed_decoy_type_does_not_hide_the_real_single_quoted_type(tmp_path):
    raw = (f'<Relationship xmlns:f="urn:x" f:Type="{REL_BASE}hyperlink" Id="rId50" Type=\'{REL_BASE}image\' '
           'Target="http://example.test/a.png" TargetMode="External"/>')
    assert OUTSIDE in check(add_rel(F.docx(), raw), tmp_path)


def test_a_relationship_with_only_a_prefixed_type_is_refused(tmp_path):
    raw = f'<Relationship xmlns:f="urn:x" f:Type="{REL_BASE}hyperlink" Id="rId50" Target="http://example.test/a" TargetMode="External"/>'
    assert check(add_rel(F.docx(), raw), tmp_path)


def test_utf16_parts_are_parsed_not_read_as_utf8(tmp_path):
    clean = F.docx()
    for name in ("word/document.xml", "word/_rels/document.xml.rels"):
        text = clean.parts.get(name) or clean.rels_xml("word/document.xml")
        clean.parts[name] = text.replace('encoding="UTF-8"', 'encoding="UTF-16"').encode("utf-16")
    assert check(clean, tmp_path) == ""  # a clean UTF-16 file is understood
    bad = F.docx()
    raw = (f'<Relationship Id="rId50" Type="{REL_BASE}image" Target="http://example.test/a.png" TargetMode="External"/>')
    xml = bad.rels_xml("word/document.xml").replace("</Relationships>", raw + "</Relationships>").replace('encoding="UTF-8"', 'encoding="UTF-16"')
    bad.parts["word/_rels/document.xml.rels"] = xml.encode("utf-16")
    assert OUTSIDE in check(bad, tmp_path)  # a bad one is read for what it says
    field = doc_with(F.docx(), '<w:p><w:fldSimple w:instr=" INCLUDEPICTURE &quot;a.png&quot; "/></w:p>')
    field.parts["word/document.xml"] = field.parts["word/document.xml"].replace('encoding="UTF-8"', 'encoding="UTF-16"').encode("utf-16-le")
    field.parts["word/document.xml"] = b"\xff\xfe" + field.parts["word/document.xml"]
    assert FIELD in check(field, tmp_path)


@pytest.mark.parametrize("encoding", ["windows-1252", "iso-8859-1", "us-ascii", "cp037"])
def test_an_encoding_other_than_utf8_or_utf16_is_refused(tmp_path, encoding):
    pkg = F.docx()
    pkg.parts["word/styles.xml"] = f'<?xml version="1.0" encoding="{encoding}"?>\n<w:styles xmlns:w="{F.W_NS}"/>'
    assert "encoding" in check(pkg, tmp_path)


def test_a_doctype_or_an_entity_is_refused(tmp_path):
    pkg = F.docx()
    pkg.parts["word/styles.xml"] = f'<?xml version="1.0"?>\n<!DOCTYPE w:styles [<!ENTITY a "b">]>\n<w:styles xmlns:w="{F.W_NS}">&a;</w:styles>'
    assert "DOCTYPE" in check(pkg, tmp_path)
    pkg2 = F.docx()
    pkg2.parts["word/styles.xml"] = f'<!DOCTYPE w:styles>\n<w:styles xmlns:w="{F.W_NS}"/>'
    assert "DOCTYPE" in check(pkg2, tmp_path)


def test_a_part_that_is_not_well_formed_is_refused(tmp_path):
    pkg = F.docx()
    pkg.parts["word/styles.xml"] = f'<w:styles xmlns:w="{F.W_NS}"><w:a></w:styles>'
    assert "well-formed" in check(pkg, tmp_path)


def test_fields_are_found_by_namespace_not_by_the_w_prefix(tmp_path):
    body = ('<x:p><x:r><x:fldChar x:fldCharType="begin"/></x:r><x:r><x:instrText> INCLUDE</x:instrText></x:r><x:r><x:instrText>PICTURE "a.png" </x:instrText></x:r>'
            '<x:r><x:fldChar x:fldCharType="separate"/></x:r><x:r><x:fldChar x:fldCharType="end"/></x:r></x:p>')
    pkg = F.docx()
    pkg.parts["word/document.xml"] = f'<x:document xmlns:x="{F.W_NS}"><x:body>{body}</x:body></x:document>'
    assert FIELD in check(pkg, tmp_path)


def test_a_single_quoted_field_attribute_is_read(tmp_path):
    pkg = doc_with(F.docx(), "<w:p><w:fldSimple w:instr=' INCLUDETEXT \"x.docx\" '/></w:p>")
    assert FIELD in check(pkg, tmp_path)


@pytest.mark.parametrize("code", ['INCLUDEPICTURE "a.png"', 'LINK Excel.Sheet.12 "b.xlsx"', "DDE a b c", "DDEAUTO a b", 'IMPORT "x"', 'INCLUDETEXT "y"',
                                  'IF "x" = "http://e.test/"', 'AUTOTEXT "file:///C:/x"', "QUOTE " + BS * 2 + "host" + BS + "share"])
def test_dangerous_field_codes_are_refused(tmp_path, code):
    pkg = doc_with(F.docx(), f'<w:p><w:fldSimple w:instr="{code.replace(chr(34), "&quot;")}"/></w:p>')
    assert FIELD in check(pkg, tmp_path), code


def test_a_main_part_outside_word_and_not_ending_in_xml_is_still_read(tmp_path):
    pkg = F.docx()
    xml = pkg.parts.pop("word/document.xml").replace("<w:body>", '<w:body><w:p><w:fldSimple w:instr=" INCLUDEPICTURE &quot;http://e.test/a.png&quot; "/></w:p>')
    pkg.overrides.pop("/word/document.xml")
    pkg.add("stuff/main.bin", xml, F.OD + "wordprocessingml.document.main+xml")
    pkg.rels["stuff/main.bin"] = pkg.rels.pop("word/document.xml")
    pkg.parts.pop(pkg.rels_name("word/document.xml"), None)
    pkg.rels[""][0] = ("rId1", F.R + "/officeDocument", "stuff/main.bin", "")
    assert FIELD in check(pkg, tmp_path)


def test_a_main_part_of_the_wrong_kind_is_refused(tmp_path):
    pkg = F.docx()
    pkg.overrides["/word/document.xml"] = F.OD + "wordprocessingml.document.macroEnabled.main+xml"
    assert NOT_OPEN in check(pkg, tmp_path)
    pkg = F.docx()
    pkg.rels[""][0] = ("rId1", F.R + "/officeDocument", "word/styles.xml", "")
    assert "main part" in check(pkg, tmp_path)


def test_an_alt_chunk_to_an_internal_rtf_part_is_refused(tmp_path):
    pkg = F.docx()
    pkg.defaults["rtf"] = RTF_CT
    pkg.add("word/afchunk.rtf", b"{" + BS.encode() + b"rtf1 {" + BS.encode() + b"field{" + BS.encode() + b'*\\fldinst INCLUDEPICTURE "http://e.test/a.png"}}}')
    pkg.rel("word/document.xml", "rId60", "aFChunk", "afchunk.rtf")
    assert NOT_OPEN in check(pkg, tmp_path)
    pkg = doc_with(F.docx(), '<w:altChunk r:id="rId60"/>')
    pkg.rel("word/document.xml", "rId60", "styles", "styles.xml")
    assert "linked or embedded" in check(pkg, tmp_path)


@pytest.mark.parametrize("name,ct", [
    ("xl/connections.xml", F.OD + "spreadsheetml.connections+xml"),
    ("xl/queryTables/queryTable1.xml", F.OD + "spreadsheetml.queryTable+xml"),
    ("xl/externalLinks/externalLink1.xml", F.OD + "spreadsheetml.externalLink+xml"),
    ("xl/richData/rdrichvalue.xml", "application/vnd.ms-excel.rdrichvalue+xml"),
    ("xl/webextensions/webextension1.xml", "application/vnd.ms-office.webextension+xml"),
    ("xl/embeddings/oleObject1.bin", F.OD + "oleObject"),
    ("xl/vbaProject.bin", "application/vnd.ms-office.vbaProject"),
    ("xl/activeX/activeX1.xml", "application/vnd.ms-office.activeX+xml"),
    ("xl/pivotCache/pivotCacheDefinition1.xml", F.OD + "spreadsheetml.pivotCacheDefinition+xml"),
])
def test_excel_parts_that_fetch_or_run_things_are_refused(tmp_path, name, ct):
    pkg = F.xlsx()
    pkg.add(name, '<connections xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" refreshOnLoad="1"><webPr url="http://e.test/"/></connections>', ct)
    assert NOT_OPEN in check(pkg, tmp_path, ".xlsx")


def test_a_part_with_no_content_type_or_the_generic_one_outside_custom_xml_is_refused(tmp_path):
    pkg = F.docx()
    pkg.parts["word/extra.dat"] = b"x"
    assert "no content type" in check(pkg, tmp_path)
    pkg = F.docx()
    pkg.parts["xl/connections.xml"] = '<connections xmlns="x" refreshOnLoad="1"/>'  # typed by the Default application/xml only
    assert NOT_OPEN in check(pkg, tmp_path)


@pytest.mark.parametrize("formula", [
    'WEBSERVICE("http://example.test/")', 'IMAGE("http://example.test/a.png")', 'RTD("prog.id","","a")', 'SUM(1,2)+INDIRECT("A1")', "A1//B1",
    "Book2.xlsx!Name", "SUM([1]Sheet1!A1)", 'HYPERLINK("http://e.test/","x")'])
def test_excel_formulas_go_through_the_graph_allowlist(tmp_path, formula):
    xml = formula.replace("&", "&amp;").replace('"', "&quot;")
    pkg = F.xlsx(cells=f'<c r="A1"><f>{xml}</f></c>')
    pkg.parts["xl/workbook.xml"] = pkg.parts["xl/workbook.xml"].replace("<sheets>", '<calcPr fullCalcOnLoad="1"/><sheets>') if False else pkg.parts["xl/workbook.xml"]
    assert FORMULA in check(pkg, tmp_path, ".xlsx"), formula


def test_a_defined_name_validation_and_conditional_formula_are_checked_too(tmp_path):
    pkg = F.xlsx()
    pkg.parts["xl/workbook.xml"] = pkg.parts["xl/workbook.xml"].replace("</definedNames>", '<definedName name="Evil">WEBSERVICE("http://e.test/")</definedName></definedNames>')
    assert FORMULA in check(pkg, tmp_path, ".xlsx")
    pkg = F.xlsx()
    pkg.parts["xl/worksheets/sheet1.xml"] = pkg.parts["xl/worksheets/sheet1.xml"].replace(
        "<hyperlinks>", '<dataValidations><dataValidation><formula1>WEBSERVICE("http://e.test/")</formula1></dataValidation></dataValidations><hyperlinks>')
    assert FORMULA in check(pkg, tmp_path, ".xlsx")


def test_a_workbook_that_asks_to_refresh_on_load_is_refused(tmp_path):
    pkg = F.xlsx()
    pkg.parts["xl/workbook.xml"] = pkg.parts["xl/workbook.xml"].replace("<sheets>", '<pivotCache refreshOnLoad="1"/><sheets>')
    assert "refresh" in check(pkg, tmp_path, ".xlsx")


def test_an_opendocument_file_renamed_docx_is_refused_and_never_reaches_a_converter(ws):
    path = ws / "report.docx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.text")
        z.writestr("content.xml", "<office:document-content xmlns:office='urn:oasis:names:tc:opendocument:xmlns:office:1.0'/>")
        z.writestr("META-INF/manifest.xml", "<manifest/>")
    assert "OpenDocument" in officeconv.inspect_source(".docx", path)
    system = FakeSystem(office=True, soffice=r"C:\LO\soffice.exe")
    tb = make_tb(ws, env=system.env())
    text = tb.specs["view_document"].func({"path": "report.docx"})
    assert system.runs == [] and "did not open this file" in text


def test_a_hyperlink_typed_relationship_used_by_something_else_is_refused(tmp_path):
    link = f'<Relationship Id="rId70" Type="{REL_BASE}hyperlink" Target="http://example.test/t.dotm" TargetMode="External"/>'
    # an attached template in settings.xml
    pkg = add_rel(F.docx(), link)
    pkg.parts["word/settings.xml"] = f'<w:settings xmlns:w="{F.W_NS}" xmlns:r="{F.R}"><w:attachedTemplate r:id="rId70"/></w:settings>'
    assert check(pkg, tmp_path)
    # a linked picture
    pkg = doc_with(add_rel(F.docx(), link), '<w:p><w:r><w:drawing><a:blip r:link="rId70"/></w:drawing></w:r></w:p>')
    assert "linked" in check(pkg, tmp_path)
    # the same Id used as the embed of a picture, and as a VML image (r:id, and o:relid)
    pkg = doc_with(add_rel(F.docx(), link), '<w:p><w:r><w:drawing><a:blip r:embed="rId70"/></w:drawing></w:r></w:p>')
    assert "plain hyperlink" in check(pkg, tmp_path)
    pkg = doc_with(add_rel(F.docx(), link), '<w:p><w:r><w:pict xmlns:v="urn:schemas-microsoft-com:vml"><v:imagedata r:id="rId70"/></w:pict></w:r></w:p>')
    assert "plain hyperlink" in check(pkg, tmp_path)
    pkg = doc_with(add_rel(F.docx(), link), '<w:p><w:r><w:pict xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office"><v:imagedata o:relid="rId70"/></w:pict></w:r></w:p>')
    assert "plain hyperlink" in check(pkg, tmp_path)
    # and the proper use of the same relationship is fine
    pkg = doc_with(add_rel(F.docx(), link), '<w:p><w:hyperlink r:id="rId70"><w:r><w:t>x</w:t></w:r></w:hyperlink></w:p>')
    assert check(pkg, tmp_path) == ""


def test_a_vml_picture_with_an_outside_href_is_refused(tmp_path):
    pkg = doc_with(F.docx(), '<w:p><w:r><w:pict xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office">'
                             '<v:imagedata o:href="http://example.test/a.png"/></w:pict></w:r></w:p>')
    assert OUTSIDE in check(pkg, tmp_path)


@pytest.mark.parametrize("target,mode,rtype", [
    ("http://example.test/x", "External", "hyperlink"), ("https://example.test/x?a=1&amp;b=2", "External", "hyperlink"),
    ("mailto:a@example.test", "External", "hyperlink")])
def test_only_plain_web_and_mail_hyperlinks_may_be_outside(tmp_path, target, mode, rtype):
    assert check(add_rel(F.docx(), f'<Relationship Id="rId50" Type="{REL_BASE}{rtype}" Target="{target}" TargetMode="{mode}"/>'), tmp_path) == ""


@pytest.mark.parametrize("target", ["file:///C:/x.docx", BS * 2 + "host" + BS + "share" + BS + "a", "ftp://example.test/a", "http://e.test/a" + BS + "b",
                                    "//host/share/a", "javascript:alert(1)"])
def test_an_outside_hyperlink_to_anything_but_web_or_mail_is_refused(tmp_path, target):
    assert OUTSIDE in check(add_rel(F.docx(), f'<Relationship Id="rId50" Type="{REL_BASE}hyperlink" Target="{target}" TargetMode="External"/>'), tmp_path)


def test_internal_relationships_may_not_name_an_address_and_odd_modes_are_refused(tmp_path):
    for target in ("http://e.test/a.png", BS * 2 + "host" + BS + "a", "//host/a", "%5C%5Chost%5Ca", "file:///C:/a"):
        assert OUTSIDE in check(add_rel(F.docx(), f'<Relationship Id="rId50" Type="{REL_BASE}image" Target="{target}"/>'), tmp_path), target
    assert check(add_rel(F.docx(), f'<Relationship Id="rId50" Type="{REL_BASE}image" Target="x.png" TargetMode="external"/>'), tmp_path)
    assert check(add_rel(F.docx(), f'<Relationship Id="rId50" Type="{REL_BASE}image" Target="x.png" TargetMode="Internal"/>'), tmp_path) == ""


def test_the_relationship_namespace_duplicate_ids_and_unknown_types_are_checked(tmp_path):
    pkg = F.docx()
    pkg.parts[pkg.rels_name("word/document.xml")] = '<Relationships><Relationship Id="a" Type="x" Target="y"/></Relationships>'
    assert "not the standard" in check(pkg, tmp_path)
    pkg = add_rel(F.docx(), f'<Relationship Id="rId1" Type="{REL_BASE}image" Target="x.png"/>')
    assert "not the standard" in check(pkg, tmp_path)
    pkg = add_rel(F.docx(), '<Relationship Id="rId50" Type="http://example.test/odd" Target="x.png"/>')
    assert NOT_OPEN in check(pkg, tmp_path)
    for kind in ("attachedTemplate", "oleObject", "externalLink", "frame", "subDocument", "aFChunk", "package", "control", "vbaProject", "mailMergeSource"):
        assert NOT_OPEN in check(add_rel(F.docx(), f'<Relationship Id="rId50" Type="{REL_BASE}{kind}" Target="x.bin"/>'), tmp_path), kind


def test_strict_namespaces_are_understood(tmp_path):
    pkg = F.docx()
    strict_w = "http://purl.oclc.org/ooxml/wordprocessingml/main"
    strict_r = "http://purl.oclc.org/ooxml/officeDocument/relationships"
    pkg.parts["word/document.xml"] = (f'<w:document xmlns:w="{strict_w}" xmlns:r="{strict_r}"><w:body><w:p><w:fldSimple w:instr=" INCLUDEPICTURE x "/></w:p>'
                                      '</w:body></w:document>')
    assert FIELD in check(pkg, tmp_path)
    pkg = F.docx()
    add_rel(pkg, f'<Relationship Id="rId50" Type="{strict_r}/hyperlink" Target="http://example.test/a" TargetMode="External"/>')
    assert check(pkg, tmp_path) == ""


def test_a_zip_with_repeated_names_or_an_encrypted_entry_is_refused(tmp_path):
    path = tmp_path / "dup.docx"
    pkg = F.docx()
    pkg.write(path)
    with zipfile.ZipFile(path, "a") as z:
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            z.writestr("word/Document.xml", "<x/>")  # the same name in another case
    assert "repeated" in officeconv.inspect_source(".docx", path)
    assert officeconv.inspect_source(".docx", tmp_path / "missing.docx")
    junk = tmp_path / "junk.docx"
    junk.write_bytes(b"PK\x03\x04" + bytes(100))
    assert officeconv.inspect_source(".docx", junk) == "could not be checked"


def test_the_old_regex_helpers_are_gone():
    for name in ("_plain_hyperlink", "_scan_ooxml", "_field_names_bad", "_REL_TYPE", "_REL_ELEMENT", "_FIELD_TOKEN"):
        assert not hasattr(officeconv, name), name


# ---- item 1: old binary formats never reach a converter unless this run made them ---------------------------------------------------
def test_an_old_format_file_from_elsewhere_is_never_converted(ws):
    for name in ("a.doc", "a.xls", "a.ppt"):
        (ws / name).write_bytes(officeconv.OLE2_MAGIC + bytes(300))
        system = FakeSystem(office=True, soffice=r"C:\LO\soffice.exe")
        tb = make_tb(ws, env=system.env())
        text = tb.specs["view_document"].func({"path": name})
        assert system.runs == [], name
        assert "not drawn" in text and ".docx, .xlsx or .pptx" in text, name


def test_an_old_format_file_write_file_made_is_scanned_by_bytes_then_converted(ws):
    system = FakeSystem(office=True, soffice=None)
    tb = make_tb(ws, env=system.env())
    tb.specs["write_file"].func({"path": "mine.doc", "content": "plain text"})  # the first bytes are not OLE2: refused by that, not converted
    text = tb.specs["view_document"].func({"path": "mine.doc"})
    assert system.runs == [] and "does not start like a real .doc" in text
    assert officeconv.inspect_source(".doc", ws / "mine.doc", own=True)


# ---- N4: only a file write_file made counts as this run's own for the policy confirm ---------------------------------------------------
def test_a_file_that_appeared_during_a_command_does_not_count_as_this_runs_own(world):
    pol = policy_for(world, "safe")
    tb = Toolbox(world.ws)
    Executor(pol, tb, lambda *a, **k: True)
    made = world.ws / "made.docx"
    from .test_build72_docview import make_docx
    make_docx(made)
    tb._run_made.add(tb._seen_key(made.resolve()))  # what a no-click command that produced it records
    assert tb.is_task_file(made) is True            # the Safe-project delete rule keeps counting it ...
    d = pol.check("view_document", {"path": "made.docx"})
    assert d.verdict == "confirm" and d.rule == "doc.office_foreign"  # ... but opening it in a program asks


def test_a_file_write_file_made_is_own_until_its_bytes_change(world):
    tb = Toolbox(world.ws)
    tb.specs["write_file"].func({"path": "mine.docx", "content": "x"})
    assert tb.made_by_write_file(world.ws / "mine.docx") is True
    (world.ws / "mine.docx").write_bytes(b"PK\x03\x04 swapped")  # replaced by something else after the write
    assert tb.made_by_write_file(world.ws / "mine.docx") is False and tb.made_by_write_file(world.ws / "nothing.docx") is False


def test_a_file_that_existed_before_is_not_made_by_write_file(world):
    tb = Toolbox(world.ws)
    (world.ws / "old.docx").write_bytes(b"PK\x03\x04")
    tb.specs["read_file"].func({"path": "old.docx"})
    tb.specs["write_file"].func({"path": "old.docx", "content": "replaced"})
    assert tb.made_by_write_file(world.ws / "old.docx") is False


def test_the_scanner_still_runs_on_a_run_own_file(ws):
    pkg = F.docx()
    pkg.parts["word/styles.xml"] = f'<!DOCTYPE x>\n<w:styles xmlns:w="{F.W_NS}"/>'
    pkg.write(ws / "mine.docx")
    system = FakeSystem(office=True, soffice=None)
    tb = make_tb(ws, env=system.env())
    tb.made_by_write_file = lambda p, content_of=None: True
    text = tb.specs["view_document"].func({"path": "mine.docx"})
    assert system.runs == [] and "did not open this file" in text


# ---- N5: the Graph settings signature is a protected setting --------------------------------------------------------------------------
def test_the_graph_digest_is_a_protected_setting_and_any_change_is_looser():
    assert GC.SIGN_KEY in tripwire.SETTING_KEYS
    assert tripwire.looser(GC.SIGN_KEY, "b" * 64, "a" * 64) is True and tripwire.looser(GC.SIGN_KEY, "a" * 64, "a" * 64) is False


def test_an_older_signed_copy_put_back_after_a_restart_is_caught(tmp_path):
    from trigami import wisdom
    Wisdom(tmp_path)
    doc1, doc2 = {"client_id": "11111111-1111-1111-1111-111111111111"}, {"client_id": "22222222-2222-2222-2222-222222222222"}
    GC.sign_config(tmp_path, doc1)
    tripwire.scan(tmp_path)

    def rows():
        c = sqlite3.connect(Path(tmp_path) / "lessons" / "wisdom.sqlite3")
        try:
            return dict(c.execute("SELECT key, value FROM meta WHERE key LIKE ?", (GC.SIGN_KEY + "%",)).fetchall())
        finally:
            c.close()

    old = rows()
    GC.sign_config(tmp_path, doc2)
    tripwire.scan(tmp_path)
    assert GC.config_verified(tmp_path, doc2) is True and GC.config_verified(tmp_path, doc1) is False
    c = sqlite3.connect(Path(tmp_path) / "lessons" / "wisdom.sqlite3")
    try:
        for k, v in old.items():  # another program puts the whole older signed row back
            c.execute("UPDATE meta SET value=? WHERE key=?", (v, k))
        c.commit()
    finally:
        c.close()
    wisdom._HWM.clear()          # a restart forgets what this process saw
    tripwire._clear()
    tripwire._cache.clear()
    with Wisdom(tmp_path)._conn() as conn:  # the signature alone accepts the older copy after a restart: only the tripwire stops it
        value, tampered = wisdom.read_signed(conn, GC.SIGN_KEY, True)
    assert value == GC.config_digest(doc1) and tampered is False
    assert GC.config_verified(tmp_path, doc1) is False  # the older document no longer verifies
    assert GC.config_verified(tmp_path, doc2) is False  # and the newer one is held until the person trusts it again
    assert GC.SIGN_KEY in tripwire.held(tmp_path, "setting") or tripwire.HOLD_ALL in tripwire.held(tmp_path, "setting")


def test_a_normal_save_verifies_and_an_existing_install_is_not_flagged(tmp_path, monkeypatch):
    Wisdom(tmp_path)
    doc = {"client_id": "33333333-3333-3333-3333-333333333333"}
    with monkeypatch.context() as m:  # the program before this change: it did not know the key
        m.setattr(tripwire, "SETTING_KEYS", tuple(x for x in tripwire.SETTING_KEYS if x != GC.SIGN_KEY))
        tripwire._clear()
        tripwire.scan(tmp_path)  # (Graph settings first shipped in this build, so no install holds a signature yet)
    tripwire._clear()
    tripwire._cache.clear()
    after = tripwire.scan(tmp_path)
    assert not [i for i in after["items"] if i["key"] == GC.SIGN_KEY], after["items"]
    GC.sign_config(tmp_path, doc)  # the person saves the settings again
    assert GC.config_verified(tmp_path, doc) is True


# ---- N7 ---------------------------------------------------------------------------------------------------------------------------
@pytest.mark.skipif(sys.platform != "win32", reason="the registry is Windows only")
@pytest.mark.parametrize("which", ["64", "32"])
@pytest.mark.parametrize("key", ["progid", "clsid"])
def test_a_per_user_class_override_in_either_registry_view_refuses_com(monkeypatch, which, key):
    import winreg
    monkeypatch.setenv("ProgramFiles", r"C:\Program Files")
    monkeypatch.setenv("ProgramFiles(x86)", r"C:\Program Files (x86)")
    clsid = "{00020906-0000-0000-C000-000000000046}"
    view = winreg.KEY_WOW64_64KEY if which == "64" else winreg.KEY_WOW64_32KEY
    values = {("HKLM", r"software\classes\word.application\clsid"): clsid,
              ("HKLM", rf"software\classes\clsid\{clsid}\localserver32".lower()): r'"C:\Program Files\Microsoft Office\WINWORD.EXE" /Automation'}
    path = r"software\classes\word.application" if key == "progid" else rf"software\classes\clsid\{clsid}".lower()
    fake_registry(monkeypatch, values, exists={("HKCU", path, view)})
    assert officeconv._office_registered("word") is False
    assert {v for _h, _k, v in VIEWS} >= {winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY} or which == "64"  # both views are asked
    fake_registry(monkeypatch, values, exists=set())
    assert officeconv._office_registered("word") is True


def test_the_powershell_run_pins_the_module_path_to_the_windows_modules(ws):
    F.docx().write(ws / "report.docx")
    system = FakeSystem(office=True, soffice=None)
    tb = make_tb(ws, env=system.env())
    tb.specs["view_document"].func({"path": "report.docx"})
    env_vars = system.runs[0][1]
    assert [k for k in env_vars if k.lower() == "psmodulepath"] == ["PSMODULEPATH"]
    value = env_vars["PSMODULEPATH"]
    assert Path(value).is_absolute() and value.lower().endswith("windowspowershell" + BS + "v1.0" + BS + "modules") and ";" not in value


# ---- N9: the formula tokenizer -----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("formula,bad", [
    ("=A1//B1", True), ("=SUM(A1:A3)//2", True), ("=Book2.xlsx!Name", True), ("=SUM(Report.xlsx!A1)", True), ("=1+1//x", True),
    ("=SUM(A1:A3)/2", False), ("=Sheet1!A1+1", False), ("='My Sheet'!A1", False), ('="a//b"', True), ("=A1/B1", False), ("='Q1.2025'!A1", False),
    ("=IFERROR(A1/B1,0)", False)])
def test_the_formula_tokenizer_refuses_double_slashes_and_workbook_names(formula, bad):
    assert bool(formula_problem(formula)) is bad, formula
