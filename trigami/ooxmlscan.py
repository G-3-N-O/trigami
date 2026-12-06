"""An allowlist reader for Word, Excel and PowerPoint (OOXML) files, run before Office or LibreOffice may open one (build 72).

The old scanner looked for bad text with regular expressions and was bypassed (character references, a `>` inside an attribute,
UTF-16 parts, other namespace prefixes, parts outside word/, and so on). This one parses every part with the standard library's expat
(namespace aware, raw bytes, so the declared UTF-8 or UTF-16 is honored) and lets a file through only when everything in it is on a
list of known harmless things:

* `[Content_Types].xml` must be there, and every part of the zip must have a content type that is on the list for its kind of file.
  A part Trigami does not know (an embedded object, an ActiveX control, a macro project, an external workbook link, a connection, a query
  table, a pivot cache, an altChunk's RTF or HTML, a web extension, a part typed only by `application/xml` outside customXml/) refuses.
* Relationships are read as decoded attributes. An internal relationship must be of a type on the list and must not name an address. An
  outside (External) one is allowed only as a plain web or mail hyperlink whose Id is used only by a hyperlink element.
* Word field codes are put back together (also when split over runs) and INCLUDEPICTURE, INCLUDETEXT, LINK, DDE, DDEAUTO, IMPORT and any
  code naming an address or a file refuse.
* Every Excel formula (cells, names, validation, conditional formats) must pass the Graph formula allowlist.
* A DOCTYPE or an entity, an encoding other than UTF-8 or UTF-16, a processing instruction, or any parse error refuses.

`scan(ext, path)` returns '' when the file may be handed on, else a short reason that reads after "it" ("points to an address ...").
Nothing here starts a program or touches anything but the file.
"""

from __future__ import annotations

import posixpath
import re
import zipfile
from pathlib import Path
from urllib.parse import unquote
from xml.parsers import expat

MAX_PARTS = 20000
XML_READ_LIMIT = 30 * 1024 * 1024   # one part larger than this once unpacked refuses (zip-bomb guard)
XML_TOTAL_LIMIT = 150 * 1024 * 1024  # all parts together
MAX_DEPTH = 400
FIELD_TEXT_LIMIT = 100000

NS_CT = "http://schemas.openxmlformats.org/package/2006/content-types"
NS_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
NS_R = frozenset({"http://schemas.openxmlformats.org/officeDocument/2006/relationships", "http://purl.oclc.org/ooxml/officeDocument/relationships"})
NS_W = frozenset({"http://schemas.openxmlformats.org/wordprocessingml/2006/main", "http://purl.oclc.org/ooxml/wordprocessingml/main"})
NS_SML = frozenset({"http://schemas.openxmlformats.org/spreadsheetml/2006/main", "http://purl.oclc.org/ooxml/spreadsheetml/main"})
NS_A = frozenset({"http://schemas.openxmlformats.org/drawingml/2006/main", "http://purl.oclc.org/ooxml/drawingml/main"})

HYPERLINK_ELEMENTS = frozenset(
    [(n, "hyperlink") for n in NS_W | NS_SML] + [(n, e) for n in NS_A for e in ("hlinkClick", "hlinkHover", "hlinkMouseOver")])

BAD_FIELDS = frozenset({"INCLUDEPICTURE", "INCLUDETEXT", "LINK", "DDE", "DDEAUTO", "IMPORT", "DATABASE", "RD"})
# Elements that mean "another file, program or data source is involved": refused wherever they appear (by local name).
BAD_ELEMENTS = frozenset({
    "altChunk", "attachedTemplate", "subDoc", "frameset", "mailMerge", "externalReference", "externalReferences", "externalData", "pivotCaches",
    "queryTable", "webPr", "dbPr", "oleObject", "oleObjects", "oleObj", "control", "controls", "webPublishing", "webPublishItem", "webPublishItems",
    "webPublishObject", "webPublishObjects"})
_BAD_ELEMENTS_LOWER = frozenset(e.lower() for e in BAD_ELEMENTS)  # compared without case (an o:OLEObject is an oleObject)
FORMULA_ELEMENTS = frozenset({"f", "formula", "formula1", "formula2", "definedName", "calculatedColumnFormula", "totalsRowFormula"})
URL_ATTRIBUTES = frozenset({"href", "src", "url"})
REFRESH_ATTRIBUTES = frozenset({"refreshonload", "refreshonopen"})
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")
WEB_TARGET = re.compile(r"^(?:https?://|mailto:)", re.I)

HYPERLINK_TYPES = frozenset({
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink", "http://purl.oclc.org/ooxml/officeDocument/relationships/hyperlink"})

_P = "application/vnd.openxmlformats-officedocument."
_W = _P + "wordprocessingml."
_S = _P + "spreadsheetml."
_PR = _P + "presentationml."
COMMON_TYPES = frozenset(t.lower() for t in (
    "application/vnd.openxmlformats-package.relationships+xml", "application/vnd.openxmlformats-package.core-properties+xml",
    "application/vnd.openxmlformats-package.digital-signature-xmlsignature+xml", "application/vnd.openxmlformats-package.digital-signature-origin",
    "application/vnd.openxmlformats-package.digital-signature-certificate",
    _P + "extended-properties+xml", _P + "custom-properties+xml", _P + "theme+xml", _P + "themeOverride+xml", _P + "customXmlProperties+xml",
    _P + "drawingml.chart+xml", _P + "drawingml.chartshapes+xml", _P + "drawingml.diagramData+xml", _P + "drawingml.diagramLayout+xml",
    _P + "drawingml.diagramStyle+xml", _P + "drawingml.diagramColors+xml", _P + "drawing+xml", _P + "vmlDrawing",
    "application/vnd.ms-office.drawingml.diagramDrawing+xml", "application/vnd.ms-office.chartstyle+xml", "application/vnd.ms-office.chartcolorstyle+xml",
    "image/png", "image/jpeg", "image/jpg", "image/gif", "image/bmp", "image/tiff", "image/x-emf", "image/x-wmf", "image/emf", "image/wmf", "image/svg+xml"))
BY_KIND = {
    ".docx": frozenset(t.lower() for t in (
        _W + "document.main+xml", _W + "document.glossary+xml", _W + "styles+xml", _W + "settings+xml", _W + "webSettings+xml", _W + "fontTable+xml",
        _W + "numbering+xml", _W + "footnotes+xml", _W + "endnotes+xml", _W + "header+xml", _W + "footer+xml", _W + "comments+xml",
        _W + "commentsExtended+xml", _W + "commentsIds+xml", _W + "people+xml", "application/vnd.ms-word.stylesWithEffects+xml")),
    ".xlsx": frozenset(t.lower() for t in (
        _S + "sheet.main+xml", _S + "worksheet+xml", _S + "chartsheet+xml", _S + "sharedStrings+xml", _S + "styles+xml", _S + "calcChain+xml",
        _S + "table+xml", _S + "comments+xml", _S + "printerSettings")),
    ".pptx": frozenset(t.lower() for t in (
        _PR + "presentation.main+xml", _PR + "slide+xml", _PR + "slideLayout+xml", _PR + "slideMaster+xml", _PR + "notesSlide+xml",
        _PR + "notesMaster+xml", _PR + "handoutMaster+xml", _PR + "presProps+xml", _PR + "viewProps+xml", _PR + "tableStyles+xml",
        _PR + "commentAuthors+xml", _PR + "comments+xml", _PR + "tags+xml")),
}
MAIN_TYPE = {".docx": (_W + "document.main+xml").lower(), ".xlsx": (_S + "sheet.main+xml").lower(), ".pptx": (_PR + "presentation.main+xml").lower()}
BINARY_TYPES = frozenset({"image/png", "image/jpeg", "image/jpg", "image/gif", "image/bmp", "image/tiff", "image/x-emf", "image/x-wmf", "image/emf",
                          "image/wmf", (_S + "printerSettings").lower(), "application/vnd.openxmlformats-package.digital-signature-certificate",
                          "application/vnd.openxmlformats-package.digital-signature-origin"})

# Relationship types that may be internal, by the last part of the type's address. The address must start like one of the known families.
_REL_COMMON = frozenset({
    "officeDocument", "extended-properties", "custom-properties", "metadata/core-properties", "metadata/thumbnail", "theme", "themeOverride", "image",
    "chart", "chartUserShapes", "diagramData", "diagramLayout", "diagramQuickStyle", "diagramColors", "diagramDrawing", "chartStyle", "chartColorStyle",
    "customXml", "customXmlProps", "hyperlink", "vmlDrawing", "printerSettings", "drawing", "digital-signature/origin", "digital-signature/signature",
    "digital-signature/certificate", "digital-signature-origin", "signature", "certificate", "origin"})
REL_BY_KIND = {
    ".docx": _REL_COMMON | {"styles", "settings", "webSettings", "fontTable", "numbering", "footnotes", "endnotes", "header", "footer", "comments",
                            "glossaryDocument", "commentsExtended", "commentsIds", "people", "stylesWithEffects"},
    ".xlsx": _REL_COMMON | {"worksheet", "chartsheet", "sharedStrings", "styles", "calcChain", "table", "comments"},
    ".pptx": _REL_COMMON | {"slide", "slideLayout", "slideMaster", "notesSlide", "notesMaster", "handoutMaster", "presProps", "viewProps", "tableStyles",
                            "commentAuthors", "comments", "tags"},
}
_REL_FAMILIES = (
    re.compile(r"^http://schemas\.openxmlformats\.org/officeDocument/2006/relationships/(.+)$"),
    re.compile(r"^http://purl\.oclc\.org/ooxml/officeDocument/relationships/(.+)$"),
    re.compile(r"^http://schemas\.openxmlformats\.org/package/2006/relationships/(.+)$"),
    re.compile(r"^http://schemas\.microsoft\.com/office/\d{4}(?:/\d\d)?/relationships/(.+)$"),
)
_ENCODINGS = frozenset({"utf-8", "utf8", "utf-16", "utf-16le", "utf-16be"})


class Refuse(Exception):
    """The file may not be opened; the text reads after 'it'."""


def _split(name: str) -> tuple[str, str]:
    ns, _sep, local = name.rpartition(" ")
    return ns, local


def _parser(handlers: dict) -> expat.XMLParserType:
    p = expat.ParserCreate(namespace_separator=" ")
    p.buffer_text = False

    def doctype(*_a):
        raise Refuse("has a document type declaration (DOCTYPE) in one of its parts")

    def entity(*_a):
        raise Refuse("declares an entity in one of its parts")

    def decl(_version, encoding, _standalone):
        if encoding is not None and encoding.lower() not in _ENCODINGS:
            raise Refuse("has a part in a text encoding other than UTF-8 or UTF-16")

    def pi(*_a):
        raise Refuse("has a processing instruction in one of its parts")

    p.StartDoctypeDeclHandler = doctype
    p.EntityDeclHandler = entity
    p.XmlDeclHandler = decl
    p.ProcessingInstructionHandler = pi
    p.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    for k, v in handlers.items():
        setattr(p, k, v)
    return p


def _parse(data: bytes, handlers: dict) -> None:
    try:
        _parser(handlers).Parse(data, True)
    except expat.ExpatError:
        raise Refuse("has a part that is not well-formed or uses an encoding Trigami does not read") from None


# ---- the field codes of Word ------------------------------------------------------------------------------------------------
def field_codes(events: list[tuple[str, str]]) -> list[str]:
    """Put field codes back together. `events` are ("begin"|"separate"|"end", ""), ("instr", text) and ("simple", code) in document order."""
    done: list[str] = []
    stack: list[list] = []  # [text, closed]
    stray = ""
    for kind, text in events:
        if kind == "simple":
            done.append(text)
        elif kind == "instr":
            if stack:
                stack[-1][0] += text
            else:
                stray += text
        elif kind == "begin":
            if stack:  # a field inside another field's code could build a field name (QUOTE "LI" + "NK"): not checked, refused
                raise Refuse("has a field inside another field")
            stack.append(["", False])
        elif kind == "separate" and stack:
            if not stack[-1][1]:
                done.append(stack[-1][0])
            stack[-1][1] = True
        elif kind == "end" and stack:
            item = stack.pop()
            if not item[1]:
                done.append(item[0])
    done.extend(item[0] for item in stack if not item[1])
    if stray:
        done.append(stray)
    return done


def field_problem(code: str) -> str:
    """'' when a Word field code is harmless, else why not. A HYPERLINK to a web or mail address is the one field that may name one."""
    low = code.lower()
    m = re.match(r'\s*"?\s*([A-Za-z]+)', code)
    word = m.group(1).upper() if m else ""
    if not code.strip():
        return ""
    if not word:  # a field whose name cannot be read (a hidden character in front of it) is not judged, it is refused
        return "has a field whose name cannot be read"
    squeezed = re.sub(r"\s+", "", code).upper()
    if word in BAD_FIELDS or any(b in squeezed for b in ("INCLUDEPICTURE", "INCLUDETEXT", "DDEAUTO")):
        return "has a field that includes or links another file"
    if "file:" in low or "\\\\" in code or "ftp:" in low or "//" in code.replace("http://", "").replace("https://", ""):
        return "has a field that names a file or a network share"
    if "http:" in low or "https:" in low:
        if word == "HYPERLINK" and not re.search(r"(?i)\b(?:INCLUDE|LINK|DDE|IMPORT)", code):
            return ""
        return "has a field that names a web address"
    return ""


# ---- one part of the package ------------------------------------------------------------------------------------------------
class _PartReader:
    """The handlers for one XML part. `watch` is the set of relationship Ids of outside hyperlinks of this part."""

    def __init__(self, watch: frozenset[str]) -> None:
        self.watch = watch
        self.events: list[tuple[str, str]] = []
        self.depth = 0
        self.collect: list[str] | None = None  # text of an instrText or a formula element being read
        self.collect_kind = ""
        self.size = 0

    def handlers(self) -> dict:
        return {"StartElementHandler": self.start, "EndElementHandler": self.end, "CharacterDataHandler": self.chars}

    def start(self, name: str, attrs: dict) -> None:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise Refuse("has parts nested too deeply to check")
        ens, el = _split(name)
        if el.lower() in _BAD_ELEMENTS_LOWER:
            raise Refuse("uses a linked or embedded object, a control, a template or an outside data source")
        for key, val in attrs.items():
            ans, al = _split(key)
            low = al.lower()
            if ans in NS_R and al in ("link", "href"):
                raise Refuse("has a linked picture or object")
            if low in URL_ATTRIBUTES:
                v = val.strip()
                if ("\\" in v or v.startswith("//") or (SCHEME.match(v) and not v.lower().startswith(("data:", "mailto:")))
                        or unquote(v).replace("/", "\\").startswith("\\\\")):
                    raise Refuse("points to an address or file outside itself")
            if low in REFRESH_ATTRIBUTES and val.strip().lower() in ("1", "true", "on"):
                raise Refuse("asks to refresh from an outside source when opened")
            if val in self.watch and (ens, el) not in HYPERLINK_ELEMENTS:
                raise Refuse("uses an outside address for something other than a plain hyperlink (a template, a picture or an object)")
            if ens in NS_W and el == "fldSimple" and low == "instr":
                self.events.append(("simple", val))
            if ens in NS_W and el == "fldChar" and low == "fldchartype" and val in ("begin", "separate", "end"):
                self.events.append((val, ""))
        if ens in NS_W and el in ("instrText", "delInstrText"):
            self.collect, self.collect_kind = [], "instr"
        elif el in FORMULA_ELEMENTS:  # any namespace: x14 conditional formats and data validation (xm:f) and chart references (c:f) too
            self.collect, self.collect_kind = [], "formula"

    def chars(self, data: str) -> None:
        if self.collect is not None:
            self.size += len(data)
            if self.size > FIELD_TEXT_LIMIT * 20:
                raise Refuse("has a field or formula too long to check")
            self.collect.append(data)

    def end(self, name: str) -> None:
        self.depth -= 1
        ens, el = _split(name)
        if self.collect is None:
            return
        if (ens in NS_W and el in ("instrText", "delInstrText") and self.collect_kind == "instr") or (
                el in FORMULA_ELEMENTS and self.collect_kind == "formula"):
            text = "".join(self.collect)
            kind = self.collect_kind
            self.collect, self.collect_kind, self.size = None, "", 0
            if kind == "instr":
                self.events.append(("instr", text))
            elif text.strip():
                from .graph.tools import formula_problem
                if formula_problem("=" + text.strip().lstrip("=")):
                    raise Refuse("has a formula that is not on Trigami's list of safe ones")

    def finish(self) -> None:
        for code in field_codes(self.events):
            why = field_problem(code)
            if why:
                raise Refuse(why)


def _scan_svg(data: bytes) -> None:
    """A picture in SVG may not point anywhere: no href that is not '#...' or 'data:', no CSS url() that is not '#...', no @import."""
    css = re.compile(r"(?i)@import|url\(\s*['\"]?\s*(?!#|data:)")

    def start(name: str, attrs: dict) -> None:
        for key, val in attrs.items():
            al = _split(key)[1].lower()
            v = val.strip()
            if al in ("href", "src") and v and not v.startswith("#") and not v.lower().startswith("data:image/"):
                raise Refuse("has a picture that points to an address or file outside itself")
            if css.search(val):
                raise Refuse("has a picture that points to an address or file outside itself")
        if _split(name)[1] in ("script", "foreignObject"):
            raise Refuse("has a picture with a script or an embedded page")

    css_text: list[str] = []

    def chars(data_: str) -> None:
        css_text.append(data_)

    _parse(data, {"StartElementHandler": start, "CharacterDataHandler": chars})
    if css.search("".join(css_text)):
        raise Refuse("has a picture that points to an address or file outside itself")


# ---- the package ------------------------------------------------------------------------------------------------------------
def _read(zf: zipfile.ZipFile, info: zipfile.ZipInfo, budget: list[int]) -> bytes:
    if info.flag_bits & 0x1:
        raise Refuse("is encrypted")
    if info.file_size > XML_READ_LIMIT:
        raise Refuse("has a part too large to check")
    with zf.open(info) as fh:
        data = fh.read(XML_READ_LIMIT + 1)
    if len(data) > XML_READ_LIMIT:
        raise Refuse("has a part too large to check")
    budget[0] += len(data)
    if budget[0] > XML_TOTAL_LIMIT:
        raise Refuse("has parts too large to check")
    return data


def _content_types(data: bytes) -> tuple[dict[str, str], dict[str, str]]:
    defaults: dict[str, str] = {}
    overrides: dict[str, str] = {}
    state = {"depth": 0}

    def start(name: str, attrs: dict) -> None:
        state["depth"] += 1
        ns, el = _split(name)
        if state["depth"] == 1:
            if (ns, el) != (NS_CT, "Types"):
                raise Refuse("has a [Content_Types].xml that is not the standard one")
            return
        if state["depth"] != 2 or ns != NS_CT or el not in ("Default", "Override"):
            raise Refuse("has a [Content_Types].xml that is not the standard one")
        ct = attrs.get("ContentType")
        if not ct:
            raise Refuse("has a [Content_Types].xml that is not the standard one")
        if el == "Default":
            ext = attrs.get("Extension", "").lower()
            if ext in defaults or not ext:
                raise Refuse("has a [Content_Types].xml that is not the standard one")
            defaults[ext] = ct.strip().lower()
        else:
            part = attrs.get("PartName", "").lower()
            if not part.startswith("/") or part in overrides:
                raise Refuse("has a [Content_Types].xml that is not the standard one")
            overrides[part] = ct.strip().lower()

    def end(_name: str) -> None:
        state["depth"] -= 1

    _parse(data, {"StartElementHandler": start, "EndElementHandler": end})
    return defaults, overrides


def _resolve(source: str, target: str) -> str:
    """The part name a relationship's target points at (lower case, no leading slash), or '' when it leaves the package."""
    t = unquote(target)
    if t.startswith("/"):
        path = posixpath.normpath(t.lstrip("/"))
    else:
        path = posixpath.normpath(posixpath.join(posixpath.dirname(source), t))
    if path.startswith("..") or path in (".", ""):
        return ""
    return path.lower()


def _rel_type_ok(rtype: str, ext: str) -> bool:
    for fam in _REL_FAMILIES:
        m = fam.match(rtype)
        if m:
            return m.group(1) in REL_BY_KIND[ext]
    return False


def _read_rels(data: bytes, source: str, ext: str) -> tuple[list[tuple[str, str]], set[str]]:
    """The relationships of one .rels part: (the list of (Id, Type) of internal ones, the Ids of the plain outside hyperlinks). Raises Refuse."""
    rels: list[tuple[str, str]] = []
    external: set[str] = set()
    seen: set[str] = set()
    state = {"depth": 0}

    def start(name: str, attrs: dict) -> None:
        state["depth"] += 1
        ns, el = _split(name)
        if state["depth"] == 1:
            if (ns, el) != (NS_REL, "Relationships"):
                raise Refuse("has a relationships part that is not the standard one")
            return
        if state["depth"] != 2 or (ns, el) != (NS_REL, "Relationship"):
            raise Refuse("has a relationships part that is not the standard one")
        rid, rtype, target = attrs.get("Id"), attrs.get("Type"), attrs.get("Target")
        mode = attrs.get("TargetMode")
        if not rid or rtype is None or target is None or rid in seen:
            raise Refuse("has a relationships part that is not the standard one")
        seen.add(rid)
        if mode is None or mode == "Internal":
            if not _rel_type_ok(rtype, ext):
                raise Refuse("uses a linked or embedded object, a frame, a template or another part Trigami does not open")
            low = unquote(target)
            if (SCHEME.match(target) or SCHEME.match(low) or target.startswith("//") or "\\" in target or "\\" in low
                    or low.startswith("//") or any(ord(c) < 32 for c in target)):
                raise Refuse("points to an address or file outside itself")
            rels.append((rid, rtype))
        elif mode == "External":
            if (rtype not in HYPERLINK_TYPES or not WEB_TARGET.match(target) or "\\" in target or "\\" in unquote(target)
                    or any(ord(c) < 32 for c in target) or not source):
                raise Refuse("points to an address or file outside itself")
            external.add(rid)
        else:
            raise Refuse("has a relationship Trigami cannot judge")

    def end(_name: str) -> None:
        state["depth"] -= 1

    _parse(data, {"StartElementHandler": start, "EndElementHandler": end})
    return rels, external


def _source_of(rels_name: str) -> str | None:
    """The part a .rels part belongs to ('' for the package itself), or None when its place is not a _rels folder."""
    folder, _s, base = rels_name.rpartition("/")
    if not base.endswith(".rels"):
        return None
    if folder == "_rels" or folder.endswith("/_rels"):
        parent = folder[: -len("_rels")].rstrip("/")
        stem = base[: -len(".rels")]
        if not stem:
            return "" if not parent else None
        return f"{parent}/{stem}" if parent else stem
    return None


def scan(ext: str, path: Path) -> str:
    """'' when the OOXML file at `path` (of kind `ext`: .docx, .xlsx or .pptx) may be opened by Office or LibreOffice, else the reason."""
    ext = ext.lower()
    if ext not in BY_KIND:
        return "is not a kind of file Trigami checks"
    try:
        _scan(ext, Path(path))
    except Refuse as exc:
        return str(exc)
    except Exception:  # noqa: BLE001  anything unexpected (a damaged zip, an odd compression method) fails closed
        return "could not be checked"
    return ""


_H = bytes.fromhex
_WMF = (_H("d7cdc69a"), _H("01000900"), _H("02000900"))
_MAGIC = {
    "image/png": (_H("89504e470d0a1a0a"),), "image/jpeg": (_H("ffd8ff"),), "image/jpg": (_H("ffd8ff"),), "image/gif": (b"GIF87a", b"GIF89a"),
    "image/bmp": (b"BM",), "image/tiff": (_H("49492a00"), _H("4d4d002a")), "image/x-wmf": _WMF, "image/wmf": _WMF,
}
_EMF_HEAD = _H("01000000")
_TEXT_LEAD = _H("efbbbffffe00") + b" " + _H("090d0a")  # a byte order mark, NULs and white space in front of markup
_UTF16_BOMS = (_H("fffe"), _H("feff"))


def _binary_ok(ct: str, data: bytes) -> None:
    """A part declared as a picture starts like that picture; any other binary part (printer settings, signature parts) must not be markup."""
    if ct in ("image/x-emf", "image/emf"):
        if data[:4] != _EMF_HEAD or data[40:44] != b" EMF":
            raise Refuse("has a part whose content does not match its type")
        return
    magic = _MAGIC.get(ct)
    if magic is not None:
        if not data.startswith(magic):
            raise Refuse("has a part whose content does not match its type")
        return
    if data[:64].lstrip(_TEXT_LEAD).startswith(b"<") or data[:2] in _UTF16_BOMS:
        raise Refuse("has a part whose content does not match its type")


def _scan(ext: str, path: Path) -> None:
    allowed = COMMON_TYPES | BY_KIND[ext]
    budget = [0]
    with zipfile.ZipFile(path) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_PARTS:
            raise Refuse("has an unusual number of parts")
        entries: dict[str, zipfile.ZipInfo] = {}  # lower-case name -> entry
        for info in infos:
            name = info.filename
            if name.endswith("/"):
                if info.file_size:
                    raise Refuse("has an odd entry")
                continue
            low = name.lower()
            if ("\\" in name or name.startswith("/") or ":" in name or any(s in ("..", ".", "") for s in name.split("/")) or low in entries
                    or any(ord(c) < 32 for c in name)):
                raise Refuse("has a part with an odd or repeated name")
            entries[low] = info
        if zf.comment:  # a second package hidden in the zip comment could be what another reader opens
            raise Refuse("has a zip comment")
        if "mimetype" in entries or any(k.startswith("meta-inf/") for k in entries):
            raise Refuse("holds parts of another kind of document (it may be an OpenDocument file saved with this ending)")
        ct_info = entries.get("[content_types].xml")
        if ct_info is None or ct_info.filename != "[Content_Types].xml":
            raise Refuse("has no [Content_Types].xml (it may be another kind of file saved with that ending)")
        defaults, overrides = _content_types(_read(zf, ct_info, budget))
        types: dict[str, str] = {}
        for low, info in entries.items():
            if low == "[content_types].xml":
                continue
            ct = overrides.get("/" + low)
            if ct is None:
                base = low.rsplit("/", 1)[-1]
                ct = defaults.get(base.rsplit(".", 1)[-1]) if "." in base else None
            if ct is None:
                raise Refuse("has a part with no content type")
            is_custom_xml = ct == "application/xml" and low.startswith("customxml/")
            if ct not in allowed and not is_custom_xml:
                raise Refuse("holds a part Trigami does not open (an embedded or linked object, a macro, a connection or an include)")
            if low.endswith(".rels") != (ct == "application/vnd.openxmlformats-package.relationships+xml"):
                raise Refuse("has a part whose type does not match its place")
            types[low] = ct
        # relationships first: which outside hyperlink Ids each part may use, and the main part
        watch: dict[str, set[str]] = {}
        for low, ct in types.items():
            if not low.endswith(".rels"):
                continue
            source = _source_of(low)
            if source is None:
                raise Refuse("has a part whose type does not match its place")
            if source and source not in types:
                raise Refuse("has relationships for a part that is not there")
            _rels, external = _read_rels(_read(zf, entries[low], budget), source, ext)
            if external:
                watch[source] = external
        # the main part: the officeDocument target of the package relationships, typed as this kind of file's main part
        if not _main_ok(zf, entries, types, ext, budget):
            raise Refuse("has no main part of the kind its ending says (it may be another kind of file saved with that ending)")
        for low, ct in types.items():
            if low.endswith(".rels"):
                continue
            data = _read(zf, entries[low], budget)
            if ct in BINARY_TYPES:
                _binary_ok(ct, data)  # a part typed as a picture must be one: a header or a sheet relabeled as PNG is refused
                continue
            if ct == "image/svg+xml":
                _scan_svg(data)  # and below, like every other markup part (fields, links, formulas)
            reader = _PartReader(frozenset(watch.get(low, ())))
            _parse(data, reader.handlers())
            reader.finish()


def _main_ok(zf: zipfile.ZipFile, entries: dict, types: dict[str, str], ext: str, budget: list[int]) -> bool:
    info = entries.get("_rels/.rels")
    if info is None:
        return False
    found: list[str] = []
    state = {"depth": 0}

    def start(name: str, attrs: dict) -> None:
        state["depth"] += 1
        if state["depth"] == 2 and _split(name) == (NS_REL, "Relationship") and attrs.get("TargetMode") in (None, "Internal"):
            if attrs.get("Type", "").rsplit("/", 1)[-1] == "officeDocument" and _rel_type_ok(attrs.get("Type", ""), ext):
                found.append(_resolve("", attrs.get("Target", "")))

    def end(_n: str) -> None:
        state["depth"] -= 1

    _parse(_read(zf, info, budget), {"StartElementHandler": start, "EndElementHandler": end})
    return len(found) == 1 and types.get(found[0]) == MAIN_TYPE[ext]
