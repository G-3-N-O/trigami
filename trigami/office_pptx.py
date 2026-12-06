"""make_slides: a JSON spec to a .pptx (python-pptx), 1.22.0. 16:9, a clean default look.

Spec:
  {"title": "Deck title (document property)",
   "slides": [
     {"type": "title",   "title": "Q3 Review", "subtitle": "Finance"},
     {"type": "bullets", "title": "Highlights", "bullets": ["Sales up 12%", "Costs flat"], "notes": "optional speaker notes"},
     {"type": "table",   "title": "Numbers", "header": ["Month", "Revenue"], "rows": [["Jan", "4,200"]]},
     {"type": "chart",   "title": "Revenue", "chart": {"type": "column", "categories": ["Jan", "Feb"],
                          "series": [{"name": "Revenue", "values": [4200, 4350]}], "x_title": "", "y_title": ""}},
     {"type": "image",   "title": "Photo", "image": "pictures/site.png"}]}
Chart types: bar, column, line, pie, scatter (scatter: series values are [x, y] pairs, no categories)."""

from __future__ import annotations

import io
from datetime import datetime

from .office_common import CREATOR, SpecError, check_keys, need, patch_app_props, to_number

SLIDE_KEYS = ("type", "title", "subtitle", "bullets", "header", "rows", "chart", "image", "notes")
CHART_KEYS = ("type", "categories", "series", "x_title", "y_title", "title")
W, H = 12192000, 6858000  # 13.333 x 7.5 inches
NAVY = (0x1F, 0x3A, 0x5F)
GRAY = (0x44, 0x4B, 0x55)
MAX_SLIDES = 100


def _rgb(c):
    from pptx.dml.color import RGBColor
    return RGBColor(*c)


def _title(slide, text: str, size=32, top=360000):
    from pptx.util import Emu, Pt
    t = slide.shapes.title
    t.left, t.top, t.width, t.height = Emu(609600), Emu(top), Emu(W - 1219200), Emu(1000000)
    t.text_frame.text = text
    for p in t.text_frame.paragraphs:
        for r in p.runs:
            r.font.size, r.font.bold, r.font.name, r.font.color.rgb = Pt(size), True, "Calibri", _rgb(NAVY)
        p.alignment = 1  # left
    return t


def _number_list(values, where):
    out = []
    for v in values:
        n = to_number(v, declared=True)
        if n is None:
            raise SpecError(f"{where}: '{v}' is not a number")
        out.append(n)
    return out


def build(spec: dict, resolve_image) -> tuple[bytes, dict]:
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData, XyChartData
    from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
    from pptx.util import Emu, Inches, Pt

    check_keys(spec, ("title", "slides"), "spec")
    slides = need(spec, "slides", list, "spec")
    if not slides or len(slides) > MAX_SLIDES:
        raise SpecError(f"spec: 'slides' must hold 1 to {MAX_SLIDES} slides")
    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(W), Emu(H)
    counts = {"slides": 0, "charts": 0, "tables": 0, "images": 0}
    for i, s in enumerate(slides, 1):
        where = f"slide {i}"
        if not isinstance(s, dict):
            raise SpecError(f"{where} must be an object with a 'type'")
        check_keys(s, SLIDE_KEYS, where)
        kind = s.get("type", "bullets")
        text = str(s.get("title", ""))
        if kind == "title":
            sl = prs.slides.add_slide(prs.slide_layouts[0])
            t = sl.shapes.title
            t.left, t.top, t.width, t.height = Emu(914400), Emu(2000000), Emu(W - 1828800), Emu(1500000)
            t.text_frame.text = text
            for p in t.text_frame.paragraphs:
                for r in p.runs:
                    r.font.size, r.font.bold, r.font.name, r.font.color.rgb = Pt(44), True, "Calibri", _rgb(NAVY)
                p.alignment = 1
            sub = sl.placeholders[1]
            sub.left, sub.top, sub.width, sub.height = Emu(914400), Emu(3600000), Emu(W - 1828800), Emu(900000)
            sub.text_frame.text = str(s.get("subtitle", ""))
            for p in sub.text_frame.paragraphs:
                for r in p.runs:
                    r.font.size, r.font.name, r.font.color.rgb = Pt(24), "Calibri", _rgb(GRAY)
                p.alignment = 1
        elif kind == "bullets":
            items = s.get("bullets")
            if not isinstance(items, list) or not items:
                raise SpecError(f"{where}: a bullets slide needs a 'bullets' list")
            sl = prs.slides.add_slide(prs.slide_layouts[1])
            _title(sl, text)
            body = sl.placeholders[1]
            body.left, body.top, body.width, body.height = Emu(609600), Emu(1500000), Emu(W - 1219200), Emu(H - 2100000)
            tf = body.text_frame
            tf.word_wrap = True
            for k, it in enumerate(items):
                p = tf.paragraphs[0] if k == 0 else tf.add_paragraph()
                p.text = str(it)
                for r in p.runs:
                    r.font.size, r.font.name, r.font.color.rgb = Pt(26 if len(items) <= 6 else 20), "Calibri", _rgb(GRAY)
        elif kind == "table":
            header, rows = s.get("header"), s.get("rows", [])
            if not isinstance(header, list) or not header or not isinstance(rows, list):
                raise SpecError(f"{where}: a table slide needs 'header' (a list) and 'rows' (a list of lists)")
            for r, row in enumerate(rows, 1):
                if not isinstance(row, list) or len(row) > len(header):
                    raise SpecError(f"{where}: row {r} must be a list with at most {len(header)} values")
            if len(rows) > 15:
                raise SpecError(f"{where}: a table slide holds at most 15 rows; split it over two slides")
            sl = prs.slides.add_slide(prs.slide_layouts[5])
            _title(sl, text)
            height = min(H - 2000000, 420000 * (len(rows) + 1))
            gf = sl.shapes.add_table(len(rows) + 1, len(header), Emu(609600), Emu(1500000), Emu(W - 1219200), Emu(height))
            for c, h in enumerate(header):
                gf.table.cell(0, c).text = str(h)
            for r, row in enumerate(rows, 1):
                for c, v in enumerate(row):
                    gf.table.cell(r, c).text = "" if v is None else str(v)
            for r in range(len(rows) + 1):
                for c in range(len(header)):
                    for p in gf.table.cell(r, c).text_frame.paragraphs:
                        for run in p.runs:
                            run.font.size, run.font.name = Pt(16), "Calibri"
            counts["tables"] += 1
        elif kind == "chart":
            ch = s.get("chart")
            if not isinstance(ch, dict):
                raise SpecError(f"{where}: a chart slide needs a 'chart' object")
            check_keys(ch, CHART_KEYS, f"{where} chart")
            ctype = str(ch.get("type", "column")).lower()
            series = ch.get("series")
            if ctype not in ("bar", "column", "line", "pie", "scatter"):
                raise SpecError(f"{where}: chart type '{ctype}' is not one of bar, column, line, pie, scatter")
            if not isinstance(series, list) or not series or any(not isinstance(x, dict) or not isinstance(x.get("values"), list) for x in series):
                raise SpecError(f"{where}: chart 'series' must be a list of {{\"name\": ..., \"values\": [...]}}")
            if ctype == "pie" and len(series) > 1:
                raise SpecError(f"{where}: a pie chart has one series")
            if ctype == "scatter":
                data = XyChartData()
                for k, se in enumerate(series, 1):
                    ser = data.add_series(str(se.get("name", f"Series {k}")))
                    for pt in se["values"]:
                        if not isinstance(pt, list) or len(pt) != 2:
                            raise SpecError(f"{where}: scatter values must be [x, y] pairs")
                        x, y = _number_list(pt, where)
                        ser.add_data_point(x, y)
                kind_enum = XL_CHART_TYPE.XY_SCATTER
            else:
                cats = ch.get("categories")
                if not isinstance(cats, list) or not cats:
                    raise SpecError(f"{where}: chart 'categories' must be a list of labels")
                data = CategoryChartData()
                data.categories = [str(c) for c in cats]
                for k, se in enumerate(series, 1):
                    vals = _number_list(se["values"], where)
                    if len(vals) != len(cats):
                        raise SpecError(f"{where}: series {k} has {len(vals)} values but there are {len(cats)} categories")
                    data.add_series(str(se.get("name", f"Series {k}")), vals)
                kind_enum = {"bar": XL_CHART_TYPE.BAR_CLUSTERED, "column": XL_CHART_TYPE.COLUMN_CLUSTERED,
                             "line": XL_CHART_TYPE.LINE_MARKERS, "pie": XL_CHART_TYPE.PIE}[ctype]
            sl = prs.slides.add_slide(prs.slide_layouts[5])
            _title(sl, text)
            gf = sl.shapes.add_chart(kind_enum, Emu(609600), Emu(1500000), Emu(W - 1219200), Emu(H - 2000000), data)
            chart = gf.chart
            chart.has_title = bool(ch.get("title"))
            if ch.get("title"):
                chart.chart_title.text_frame.text = str(ch["title"])
            chart.has_legend = len(series) > 1 or ctype == "pie"
            if chart.has_legend:
                chart.legend.position, chart.legend.include_in_layout = XL_LEGEND_POSITION.BOTTOM, False
            if ctype != "pie":
                for axis, key in ((chart.category_axis, "x_title"), (chart.value_axis, "y_title")):
                    if ch.get(key):
                        axis.has_title = True
                        axis.axis_title.text_frame.text = str(ch[key])
            counts["charts"] += 1
        elif kind == "image":
            path = resolve_image(s.get("image"))
            sl = prs.slides.add_slide(prs.slide_layouts[5])
            _title(sl, text)
            try:
                pic = sl.shapes.add_picture(str(path), Emu(0), Emu(1500000))
            except Exception:  # noqa: BLE001
                raise SpecError(f"{where}: '{s.get('image')}' is not a picture I can read (use PNG or JPEG)") from None
            box_w, box_h = W - 1219200, H - 2000000
            scale = min(box_w / pic.width, box_h / pic.height)
            pic.width, pic.height = int(pic.width * scale), int(pic.height * scale)
            pic.left, pic.top = int((W - pic.width) / 2), 1500000
            counts["images"] += 1
        else:
            raise SpecError(f"{where}: type '{kind}' is not one of title, bullets, table, chart, image")
        if s.get("notes"):
            sl.notes_slide.notes_text_frame.text = str(s["notes"])
        counts["slides"] += 1
    cp = prs.core_properties
    now = datetime.now()
    cp.author, cp.last_modified_by, cp.title, cp.comments, cp.subject, cp.keywords, cp.category = CREATOR, CREATOR, str(spec.get("title") or ""), "", "", "", ""
    cp.created = cp.modified = now
    out = io.BytesIO()
    prs.save(out)
    return patch_app_props(out.getvalue()), counts
