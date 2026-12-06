"""make_document: a JSON spec to a .docx (python-docx), 1.22.0.

Spec:
  {"title": "Quarterly report", "subtitle": "optional",
   "blocks": [
     {"heading": "Summary", "level": 1},                       # level 1 to 4 (default 1)
     {"paragraph": "Text with **bold** and *italic* words."},
     {"bullets": ["one", "two"]},  {"numbered": ["first", "second"]},   # each numbered list starts again at 1
     {"table": {"header": ["Item", "Cost"], "rows": [["Pens", "$4.00"]]}},
     {"image": "charts/q1.png", "width_in": 5, "caption": "optional"},
     {"page_break": true}]}"""

from __future__ import annotations

import io
import re
from datetime import datetime

from .office_common import CREATOR, SpecError, check_keys, need, patch_app_props

BLOCK_KEYS = ("heading", "level", "paragraph", "bullets", "numbered", "table", "image", "width_in", "caption", "page_break")
_INLINE = re.compile(r"(\*\*[^*]+\*\*|(?<![\w*])\*[^*\s][^*]*\*(?![\w*]))")


def _runs(par, text: str) -> None:
    for part in _INLINE.split(text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            par.add_run(part[2:-2]).bold = True
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            par.add_run(part[1:-1]).italic = True
        else:
            par.add_run(part)


def _restart_numbering(doc, par) -> None:
    """Give this paragraph its own numbering instance so a new numbered list starts at 1 (Word otherwise keeps counting)."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    numbering = doc.part.numbering_part.numbering_definitions._numbering
    style = doc.styles["List Number"]
    base = style.element.pPr.numPr.numId.val if style.element.pPr is not None and style.element.pPr.numPr is not None else None
    if base is None:
        return
    abstract = None
    for num in numbering.findall(qn("w:num")):
        if int(num.get(qn("w:numId"))) == int(base):
            abstract = num.find(qn("w:abstractNumId")).get(qn("w:val"))
    if abstract is None:
        return
    new_id = max([int(n.get(qn("w:numId"))) for n in numbering.findall(qn("w:num"))] + [0]) + 1
    num = OxmlElement("w:num")
    num.set(qn("w:numId"), str(new_id))
    ref = OxmlElement("w:abstractNumId")
    ref.set(qn("w:val"), abstract)
    num.append(ref)
    ov = OxmlElement("w:lvlOverride")
    ov.set(qn("w:ilvl"), "0")
    start = OxmlElement("w:startOverride")
    start.set(qn("w:val"), "1")
    ov.append(start)
    num.append(ov)
    numbering.append(num)
    return new_id


def _set_num(par, num_id) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    pPr = par._p.get_or_add_pPr()
    numPr = OxmlElement("w:numPr")
    il = OxmlElement("w:ilvl")
    il.set(qn("w:val"), "0")
    ni = OxmlElement("w:numId")
    ni.set(qn("w:val"), str(num_id))
    numPr.append(il)
    numPr.append(ni)
    pPr.append(numPr)


def build(spec: dict, resolve_image) -> tuple[bytes, dict]:
    """(bytes, info). `resolve_image(path)` returns a readable Path or raises SpecError."""
    from docx import Document
    from docx.enum.text import WD_BREAK
    from docx.shared import Inches

    check_keys(spec, ("title", "subtitle", "blocks"), "spec")
    blocks = need(spec, "blocks", list, "spec")
    doc = Document()
    title = str(spec.get("title") or "")
    counts = {"headings": 0, "paragraphs": 0, "lists": 0, "tables": 0, "images": 0, "page_breaks": 0}
    if title:
        doc.add_paragraph(title, style="Title")
    if spec.get("subtitle"):
        doc.add_paragraph(str(spec["subtitle"]), style="Subtitle")
    for i, b in enumerate(blocks, 1):
        where = f"block {i}"
        if not isinstance(b, dict):
            raise SpecError(f"{where} must be an object like {{\"paragraph\": \"text\"}}")
        check_keys(b, BLOCK_KEYS, where)
        kinds = [k for k in ("heading", "paragraph", "bullets", "numbered", "table", "image", "page_break") if k in b]
        if len(kinds) != 1:
            raise SpecError(f"{where}: give exactly one of heading, paragraph, bullets, numbered, table, image, page_break")
        kind = kinds[0]
        if kind == "heading":
            level = b.get("level", 1)
            if not isinstance(level, int) or isinstance(level, bool) or not 1 <= level <= 4:
                raise SpecError(f"{where}: 'level' must be 1 to 4")
            doc.add_heading(str(b["heading"]), level=level)
            counts["headings"] += 1
        elif kind == "paragraph":
            if not isinstance(b["paragraph"], str):
                raise SpecError(f"{where}: 'paragraph' must be text")
            for chunk in b["paragraph"].split("\n\n"):
                _runs(doc.add_paragraph(), chunk)
            counts["paragraphs"] += 1
        elif kind in ("bullets", "numbered"):
            items = b[kind]
            if not isinstance(items, list) or not items or any(isinstance(x, (dict, list)) for x in items):
                raise SpecError(f"{where}: '{kind}' must be a list of text items")
            num_id = _restart_numbering(doc, None) if kind == "numbered" else None
            for it in [x for x in items if x is not None]:
                p = doc.add_paragraph(style="List Bullet" if kind == "bullets" else "List Number")
                _runs(p, str(it))
                if num_id:
                    _set_num(p, num_id)
            counts["lists"] += 1
        elif kind == "table":
            t = b["table"]
            if not isinstance(t, dict):
                raise SpecError(f"{where}: 'table' must be {{\"header\": [...], \"rows\": [[...]]}}")
            check_keys(t, ("header", "rows"), f"{where} table")
            header = need(t, "header", list, f"{where} table")
            rows = t.get("rows", [])
            if not header or not isinstance(rows, list):
                raise SpecError(f"{where}: a table needs a header list and a rows list")
            for r, row in enumerate(rows, 1):
                if not isinstance(row, list) or len(row) > len(header):
                    raise SpecError(f"{where}: table row {r} must be a list with at most {len(header)} values")
            tbl = doc.add_table(rows=1, cols=len(header))
            tbl.style = "Table Grid"
            for c, h in enumerate(header):
                tbl.rows[0].cells[c].paragraphs[0].add_run(str(h)).bold = True
            for row in rows:
                cells = tbl.add_row().cells
                for c, v in enumerate(row):
                    cells[c].text = "" if v is None else str(v)
            doc.add_paragraph()
            counts["tables"] += 1
        elif kind == "image":
            path = resolve_image(b["image"])
            width = b.get("width_in", 5)
            if not isinstance(width, (int, float)) or isinstance(width, bool) or not 0.5 <= width <= 6.5:
                raise SpecError(f"{where}: 'width_in' must be a number from 0.5 to 6.5")
            try:
                doc.add_picture(str(path), width=Inches(width))
            except Exception:  # noqa: BLE001
                raise SpecError(f"{where}: '{b['image']}' is not a picture I can read (use PNG or JPEG)") from None
            if b.get("caption"):
                doc.add_paragraph(str(b["caption"]), style="Caption")
            counts["images"] += 1
        else:
            doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
            counts["page_breaks"] += 1
    cp = doc.core_properties
    now = datetime.now()
    cp.author, cp.last_modified_by, cp.title, cp.comments, cp.subject, cp.keywords, cp.category = CREATOR, CREATOR, title, "", "", "", ""
    cp.created = cp.modified = now
    out = io.BytesIO()
    doc.save(out)
    return patch_app_props(out.getvalue()), counts
