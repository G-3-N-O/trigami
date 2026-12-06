"""Builders for realistic Word, Excel and PowerPoint packages (build 72), made the way python-docx, openpyxl and python-pptx write them:
a [Content_Types].xml with Defaults and Overrides, _rels/.rels, document relationships, a web hyperlink and a picture. Every test of the
allowlist reader starts from one of these clean baselines and changes exactly one thing, so a file is refused for the reason under test."""

from __future__ import annotations

import base64
import zipfile
from pathlib import Path

CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
S_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
PKG = "http://schemas.openxmlformats.org/package/2006/relationships/"
OD = "application/vnd.openxmlformats-officedocument."
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
LINK = "http://example.test/page"

NSDECL_W = f'xmlns:w="{W_NS}" xmlns:r="{R}" xmlns:a="{A_NS}"'


class Pkg:
    """A package in memory. `parts` maps a name to text or bytes; a name set there replaces the generated one (so a test can write a raw
    .rels or [Content_Types].xml by hand). `rels` maps a source part ('' for the package) to (Id, Type, Target, Mode) tuples."""

    def __init__(self) -> None:
        self.parts: dict[str, str | bytes] = {}
        self.defaults: dict[str, str] = {"rels": "application/vnd.openxmlformats-package.relationships+xml", "xml": "application/xml"}
        self.overrides: dict[str, str] = {}
        self.rels: dict[str, list[tuple[str, str, str, str]]] = {}

    def add(self, name: str, data: str | bytes, ct: str | None = None) -> "Pkg":
        self.parts[name] = data
        if ct:
            self.overrides["/" + name] = ct
        return self

    def rel(self, source: str, rid: str, rtype: str, target: str, mode: str = "") -> "Pkg":
        self.rels.setdefault(source, []).append((rid, rtype if rtype.startswith("http") else R + "/" + rtype, target, mode))
        return self

    def content_types_xml(self) -> str:
        d = "".join(f'<Default Extension="{e}" ContentType="{c}"/>' for e, c in self.defaults.items())
        o = "".join(f'<Override PartName="{p}" ContentType="{c}"/>' for p, c in self.overrides.items())
        return f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Types xmlns="{CT_NS}">{d}{o}</Types>'

    def rels_xml(self, source: str) -> str:
        items = "".join(
            f'<Relationship Id="{i}" Type="{t}" Target="{tg}"' + (f' TargetMode="{m}"' if m else "") + "/>" for i, t, tg, m in self.rels.get(source, []))
        return f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="{REL_NS}">{items}</Relationships>'

    @staticmethod
    def rels_name(source: str) -> str:
        if not source:
            return "_rels/.rels"
        folder, _s, base = source.rpartition("/")
        return (folder + "/" if folder else "") + "_rels/" + base + ".rels"

    def write(self, path: Path, encoding: str = "utf-8") -> Path:
        files: dict[str, str | bytes] = {}
        files["[Content_Types].xml"] = self.parts.get("[Content_Types].xml", self.content_types_xml())
        for source in self.rels:
            files[self.rels_name(source)] = self.parts.get(self.rels_name(source), self.rels_xml(source))
        for name, data in self.parts.items():
            if name != "[Content_Types].xml":
                files[name] = data
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in files.items():
                z.writestr(name, data if isinstance(data, bytes) else data.encode(encoding))
        return Path(path)


def _common(pkg: Pkg) -> None:
    pkg.defaults.update({"png": "image/png", "jpeg": "image/jpeg"})
    pkg.add("docProps/core.xml", '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Report</dc:title></cp:coreProperties>',
            "application/vnd.openxmlformats-package.core-properties+xml")
    pkg.add("docProps/app.xml", '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"><Application>x</Application></Properties>',
            OD + "extended-properties+xml")
    pkg.add("theme/theme1.xml", f'<a:theme xmlns:a="{A_NS}" name="Office"/>', OD + "theme+xml")
    pkg.add("media/image1.png", PNG)
    pkg.rel("", "rId1", "officeDocument", "")
    pkg.rel("", "rId2", PKG + "metadata/core-properties", "docProps/core.xml")
    pkg.rel("", "rId3", R + "/extended-properties", "docProps/app.xml")


def docx(body: str = "<w:p><w:r><w:t>Hello body text</w:t></w:r></w:p>", *, link: bool = True) -> Pkg:
    pkg = Pkg()
    _common(pkg)
    pkg.rels[""][0] = ("rId1", R + "/officeDocument", "word/document.xml", "")
    pkg.parts.pop("theme/theme1.xml")
    pkg.overrides.pop("/theme/theme1.xml")
    pkg.parts.pop("media/image1.png")
    hyper = '<w:p><w:hyperlink r:id="rId9"><w:r><w:t>a link</w:t></w:r></w:hyperlink></w:p>' if link else ""
    pic = ('<w:p><w:r><w:drawing><a:graphic><a:graphicData><a:blip r:embed="rId8"/></a:graphicData></a:graphic></w:drawing></w:r></w:p>')
    pkg.add("word/document.xml", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:document {NSDECL_W}><w:body>{body}{hyper}{pic}</w:body></w:document>',
            OD + "wordprocessingml.document.main+xml")
    pkg.add("word/styles.xml", f'<w:styles xmlns:w="{W_NS}"/>', OD + "wordprocessingml.styles+xml")
    pkg.add("word/settings.xml", f'<w:settings xmlns:w="{W_NS}"/>', OD + "wordprocessingml.settings+xml")
    pkg.add("word/fontTable.xml", f'<w:fonts xmlns:w="{W_NS}"/>', OD + "wordprocessingml.fontTable+xml")
    pkg.add("word/theme/theme1.xml", f'<a:theme xmlns:a="{A_NS}" name="Office"/>', OD + "theme+xml")
    pkg.add("word/media/image1.png", PNG)
    pkg.rel("word/document.xml", "rId1", "styles", "styles.xml")
    pkg.rel("word/document.xml", "rId2", "settings", "settings.xml")
    pkg.rel("word/document.xml", "rId3", "fontTable", "fontTable.xml")
    pkg.rel("word/document.xml", "rId4", "theme", "theme/theme1.xml")
    pkg.rel("word/document.xml", "rId8", "image", "media/image1.png")
    if link:
        pkg.rel("word/document.xml", "rId9", "hyperlink", LINK, "External")
    return pkg


def xlsx(cells: str = '<c r="A1" t="s"><v>0</v></c><c r="B1"><f>SUM(1,2)</f><v>3</v></c>', strings: tuple = ("Item",)) -> Pkg:
    pkg = Pkg()
    _common(pkg)
    pkg.rels[""][0] = ("rId1", R + "/officeDocument", "xl/workbook.xml", "")
    pkg.parts.pop("theme/theme1.xml")
    pkg.overrides.pop("/theme/theme1.xml")
    pkg.parts.pop("media/image1.png")
    pkg.add("xl/workbook.xml", f'<workbook xmlns="{S_NS}" xmlns:r="{R}"><sheets><sheet name="Budget" sheetId="1" r:id="rId1"/></sheets>'
            '<definedNames><definedName name="_xlnm.Print_Area" localSheetId="0">Budget!$A$1:$B$2</definedName></definedNames></workbook>',
            OD + "spreadsheetml.sheet.main+xml")
    pkg.add("xl/worksheets/sheet1.xml", f'<worksheet xmlns="{S_NS}" xmlns:r="{R}"><sheetData><row r="1">{cells}</row></sheetData>'
            '<hyperlinks><hyperlink ref="A1" r:id="rId1"/></hyperlinks><drawing r:id="rId2"/></worksheet>', OD + "spreadsheetml.worksheet+xml")
    pkg.add("xl/sharedStrings.xml", f'<sst xmlns="{S_NS}">' + "".join(f"<si><t>{t}</t></si>" for t in strings) + "</sst>", OD + "spreadsheetml.sharedStrings+xml")
    pkg.add("xl/styles.xml", f'<styleSheet xmlns="{S_NS}"/>', OD + "spreadsheetml.styles+xml")
    pkg.add("xl/theme/theme1.xml", f'<a:theme xmlns:a="{A_NS}" name="Office"/>', OD + "theme+xml")
    pkg.add("xl/drawings/drawing1.xml", f'<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" xmlns:a="{A_NS}" '
            f'xmlns:r="{R}"><xdr:pic><xdr:blipFill><a:blip r:embed="rId1"/></xdr:blipFill></xdr:pic></xdr:wsDr>', OD + "drawing+xml")
    pkg.add("xl/media/image1.png", PNG)
    pkg.rel("xl/workbook.xml", "rId1", "worksheet", "worksheets/sheet1.xml")
    pkg.rel("xl/workbook.xml", "rId2", "sharedStrings", "sharedStrings.xml")
    pkg.rel("xl/workbook.xml", "rId3", "styles", "styles.xml")
    pkg.rel("xl/workbook.xml", "rId4", "theme", "theme/theme1.xml")
    pkg.rel("xl/worksheets/sheet1.xml", "rId1", "hyperlink", LINK, "External")
    pkg.rel("xl/worksheets/sheet1.xml", "rId2", "drawing", "../drawings/drawing1.xml")
    pkg.rel("xl/drawings/drawing1.xml", "rId1", "image", "../media/image1.png")
    return pkg


def pptx(text: str = "Title slide", more: tuple = ()) -> Pkg:
    pkg = Pkg()
    _common(pkg)
    pkg.rels[""][0] = ("rId1", R + "/officeDocument", "ppt/presentation.xml", "")
    pkg.parts.pop("theme/theme1.xml")
    pkg.overrides.pop("/theme/theme1.xml")
    pkg.parts.pop("media/image1.png")
    ns = f'xmlns:p="{P_NS}" xmlns:a="{A_NS}" xmlns:r="{R}"'
    pkg.add("ppt/presentation.xml", f'<p:presentation {ns}><p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst></p:presentation>',
            OD + "presentationml.presentation.main+xml")
    pkg.add("ppt/slides/slide1.xml", f'<p:sld {ns}><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:rPr><a:hlinkClick r:id="rId2"/></a:rPr>'
            f'<a:t>{text}</a:t></a:r></a:p></p:txBody></p:sp><p:pic><p:blipFill><a:blip r:embed="rId3"/></p:blipFill></p:pic></p:spTree></p:cSld></p:sld>',
            OD + "presentationml.slide+xml")
    pkg.add("ppt/slideLayouts/slideLayout1.xml", f'<p:sldLayout {ns}/>', OD + "presentationml.slideLayout+xml")
    pkg.add("ppt/slideMasters/slideMaster1.xml", f'<p:sldMaster {ns}/>', OD + "presentationml.slideMaster+xml")
    pkg.add("ppt/theme/theme1.xml", f'<a:theme xmlns:a="{A_NS}" name="Office"/>', OD + "theme+xml")
    pkg.add("ppt/media/image1.png", PNG)
    pkg.rel("ppt/presentation.xml", "rId1", "slide", "slides/slide1.xml")
    for n, lines in enumerate(more, 2):
        body = "".join(f"<a:p><a:r><a:t>{t}</a:t></a:r></a:p>" for t in lines)
        pkg.add(f"ppt/slides/slide{n}.xml", f'<p:sld {ns}><p:cSld><p:spTree><p:sp><p:txBody>{body}</p:txBody></p:sp></p:spTree></p:cSld></p:sld>',
                OD + "presentationml.slide+xml")
        pkg.rel("ppt/presentation.xml", f"rId{10 + n}", "slide", f"slides/slide{n}.xml")
        pkg.rel(f"ppt/slides/slide{n}.xml", "rId1", "slideLayout", "../slideLayouts/slideLayout1.xml")
    pkg.rel("ppt/presentation.xml", "rId2", "slideMaster", "slideMasters/slideMaster1.xml")
    pkg.rel("ppt/presentation.xml", "rId3", "theme", "theme/theme1.xml")
    pkg.rel("ppt/slides/slide1.xml", "rId1", "slideLayout", "../slideLayouts/slideLayout1.xml")
    pkg.rel("ppt/slides/slide1.xml", "rId2", "hyperlink", LINK, "External")
    pkg.rel("ppt/slides/slide1.xml", "rId3", "image", "../media/image1.png")
    return pkg


BUILDERS = {".docx": docx, ".xlsx": xlsx, ".pptx": pptx}
