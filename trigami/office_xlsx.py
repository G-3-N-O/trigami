"""make_spreadsheet: a JSON spec to an .xlsx (XlsxWriter), 1.22.0.

Spec:
  {"title": "optional document title",
   "sheets": [{
      "name": "Sales",                       # 31 characters at most, none of []:*?/\\ ; unique without regard to case
      "header": ["Month", "Revenue", "Cost"],
      "rows": [["Jan", 4200, 3100], ["Feb", "4,350", "=B3*0.7"]],   # a value starting with "=" is a formula
      "formats": {"Revenue": "currency", "C": "percent"},          # by header text or column letter: text number integer currency
                                                                    # percent date datetime, or a raw Excel format like "0.00"
      "totals": true,                        # or {"Revenue": "sum", "Cost": "average"} (sum average min max count)
      "freeze": true, "filter": true,        # both default to true
      "charts": [{"type": "column", "title": "Revenue", "x_title": "Month", "y_title": "USD",
                  "categories": "A2:A13", "values": "B2:B13", "at": "F2", "sheet": "Charts"}]}]}
Chart: type bar|column|line|pie|scatter. categories and values are cell ranges ("B2:B13", or "Sales!B2:B13"); values may be a list
for several series; names (optional) are the series names. Left out, categories are the first column and values every numeric column.
"sheet" puts the chart on another sheet (made if new); "at" is its top-left cell."""

from __future__ import annotations

import io
import re

from .office_common import (COMPANY, CREATOR, MAX_CELLS, SpecError, check_keys, need, to_date, to_number, to_percent)

SHEET_KEYS = ("name", "header", "rows", "formats", "totals", "freeze", "filter", "charts")
CHART_KEYS = ("type", "title", "x_title", "y_title", "categories", "values", "names", "at", "sheet")
CHART_TYPES = ("column", "bar", "line", "pie", "scatter")
TOTAL_FUNCS = {"sum": "SUM", "average": "AVERAGE", "min": "MIN", "max": "MAX", "count": "COUNT"}
FORMATS = {
    "text": "@", "number": "#,##0.00", "integer": "#,##0", "currency": '"$"#,##0.00', "percent": "0.0%",
    "date": "m/d/yyyy", "datetime": "m/d/yyyy h:mm",
}
NUMERIC = ("number", "integer", "currency", "percent")
_BAD_SHEET = re.compile(r"[\[\]:*?/\\\x00-\x1f]")
_RANGE = re.compile(r"^(?:(?P<sheet>'[^']+(?:''[^']*)*'|[^!]+)!)?\$?(?P<c1>[A-Za-z]{1,3})\$?(?P<r1>\d+)(?::\$?(?P<c2>[A-Za-z]{1,3})\$?(?P<r2>\d+))?$")


def check_sheet_name(name: object, seen: set[str]) -> str:
    if not isinstance(name, str) or not name.strip():
        raise SpecError("each sheet needs a 'name'")
    if len(name) > 31:
        raise SpecError(f"sheet name '{name}' is {len(name)} characters; Excel allows 31 at most")
    if _BAD_SHEET.search(name):
        raise SpecError(f"sheet name '{name}' has a character Excel does not allow ( [ ] : * ? / \\ )")
    if name.startswith("'") or name.endswith("'"):
        raise SpecError(f"sheet name '{name}' may not start or end with an apostrophe")
    if name.lower() == "history":
        raise SpecError("'History' is reserved by Excel; pick another sheet name")
    if name.lower() in seen:
        raise SpecError(f"two sheets are named '{name}' (names are compared without regard to case)")
    seen.add(name.lower())
    return name


def _col_index(label: str) -> int:
    n = 0
    for ch in label.upper():
        n = n * 26 + ord(ch) - 64
    return n - 1


def _letter(col: int) -> str:
    s = ""
    col += 1
    while col:
        col, r = divmod(col - 1, 26)
        s = chr(65 + r) + s
    return s


def _parse_range(text: object, default_sheet: str, sheets: dict[str, tuple[int, int]], where: str):
    """(sheet, first_row, first_col, last_row, last_col), 0-based, from "B2:B13" or "Sheet!B2:B13"."""
    if not isinstance(text, str):
        raise SpecError(f"{where}: a range must be text like \"B2:B13\"")
    m = _RANGE.match(text.strip())
    if not m:
        raise SpecError(f"{where}: '{text}' is not a cell range like \"B2:B13\" or \"Sales!B2:B13\"")
    sheet = m.group("sheet") or default_sheet
    if sheet.startswith("'"):
        sheet = sheet[1:-1].replace("''", "'")
    if sheet.lower() not in {k.lower() for k in sheets}:
        raise SpecError(f"{where}: range '{text}' names the sheet '{sheet}', which is not in this workbook")
    real = next(k for k in sheets if k.lower() == sheet.lower())
    c1, r1 = _col_index(m.group("c1")), int(m.group("r1")) - 1
    c2 = _col_index(m.group("c2")) if m.group("c2") else c1
    r2 = int(m.group("r2")) - 1 if m.group("r2") else r1
    if r1 < 0 or r2 < r1 or c2 < c1:
        raise SpecError(f"{where}: range '{text}' runs backwards")
    rows, cols = sheets[real]
    if r1 >= rows or r2 >= rows or c2 >= cols:
        raise SpecError(f"{where}: range '{text}' is outside the data on '{real}' ({cols} columns, {rows} rows with the header). "
                        "Check the row and column numbers (row 1 is the header).")
    return real, r1, c1, r2, c2


def build(spec: dict, formula_problem) -> tuple[bytes, dict]:
    """(file bytes, info) where info has sheets [(name, rows, cols)], charts, warnings. Raises SpecError."""
    import xlsxwriter
    from xlsxwriter.utility import xl_range_abs

    check_keys(spec, ("title", "sheets"), "spec")
    sheets_in = need(spec, "sheets", list, "spec")
    if not sheets_in:
        raise SpecError("spec: 'sheets' needs at least one sheet")
    if len(sheets_in) > 50:
        raise SpecError("spec: at most 50 sheets")
    seen: set[str] = set()
    warnings: list[str] = []
    prepared = []
    dims: dict[str, tuple[int, int]] = {}
    cells = 0
    for i, sh in enumerate(sheets_in, 1):
        if not isinstance(sh, dict):
            raise SpecError(f"sheet {i} must be an object with name, header and rows")
        check_keys(sh, SHEET_KEYS, f"sheet {i}")
        name = check_sheet_name(sh.get("name"), seen)
        where = f"sheet '{name}'"
        header = need(sh, "header", list, where)
        if not header or any(not isinstance(h, (str, int, float)) or isinstance(h, bool) for h in header):
            raise SpecError(f"{where}: 'header' must be a list of column titles (text)")
        header = [str(h) for h in header]
        rows = sh.get("rows", [])
        if not isinstance(rows, list):
            raise SpecError(f"{where}: 'rows' must be a list of rows, each a list of values")
        for r, row in enumerate(rows, 2):
            if not isinstance(row, list):
                raise SpecError(f"{where}: row {r} must be a list of values, not {type(row).__name__}")
            if len(row) > len(header):
                raise SpecError(f"{where}: row {r} has {len(row)} values but the header has {len(header)} columns")
        cells += len(header) * (len(rows) + 1)
        if cells > MAX_CELLS:
            raise SpecError(f"the workbook is too large (over {MAX_CELLS} cells); split it into smaller files")
        fmts = sh.get("formats", {})
        if not isinstance(fmts, dict):
            raise SpecError(f"{where}: 'formats' must be an object like {{\"Revenue\": \"currency\"}}")
        colfmt: dict[int, str] = {}
        for key, val in fmts.items():
            idx = next((j for j, h in enumerate(header) if h.lower() == str(key).lower()), None)
            if idx is None and re.fullmatch(r"[A-Za-z]{1,3}", str(key)):
                idx = _col_index(str(key))
            if idx is None or idx >= len(header):
                raise SpecError(f"{where}: 'formats' names '{key}', which is not a header or column letter. Headers: {', '.join(header)}")
            if not isinstance(val, str):
                raise SpecError(f"{where}: the format for '{key}' must be text (one of {', '.join(FORMATS)} or an Excel format)")
            colfmt[idx] = val
        for val in colfmt.values():
            if val not in FORMATS and not re.search(r"[0#?]|[dmyh]{2}", val):
                raise SpecError(f"{where}: '{val}' is not a format. Use one of {', '.join(FORMATS)} or an Excel format such as 0.00")
        dims[name] = (len(rows) + 1, len(header))
        prepared.append((name, sh, header, rows, colfmt))

    out = io.BytesIO()
    wb = xlsxwriter.Workbook(out, {"in_memory": True, "use_future_functions": True, "strings_to_numbers": False,
                                   "strings_to_formulas": False, "strings_to_urls": False, "nan_inf_to_errors": True})
    wb.set_properties({"title": str(spec.get("title") or ""), "author": CREATOR, "company": COMPANY, "comments": ""})
    # Excel recalculates every formula when it opens the file (XlsxWriter's default is fullCalcOnLoad="1"; the test checks it).
    wsmap: dict[str, object] = {}
    for name, *_ in prepared:
        wsmap[name] = wb.add_worksheet(name)
    base = {"font_name": "Calibri", "font_size": 11}
    fcache: dict = {}

    def fmt(**kw):
        key = tuple(sorted(kw.items()))
        if key not in fcache:
            fcache[key] = wb.add_format({**base, **kw})
        return fcache[key]

    head_fmt = fmt(bold=True, bg_color="#DCE6F1", bottom=1, text_wrap=False)
    chart_count = 0
    sheet_info = []
    pending_charts = []
    for name, sh, header, rows, colfmt in prepared:
        ws = wsmap[name]
        for c, h in enumerate(header):
            ws.write_string(0, c, h, head_fmt)
        kinds = [colfmt.get(c, "") for c in range(len(header))]
        widths = [max(8, len(h) + 2) for h in header]
        numeric_seen = [0] * len(header)
        nonempty = [0] * len(header)
        colnums: list[list] = [[] for _ in header]  # the numbers actually written, for the totals row's cached values
        for r, row in enumerate(rows, 1):
            for c, v in enumerate(row):
                kind = kinds[c]
                excel = FORMATS.get(kind, kind)
                where = f"sheet '{name}' cell {_letter(c)}{r + 1}"
                if v is None or v == "":
                    continue
                nonempty[c] += 1
                if isinstance(v, str) and v.startswith("="):
                    numeric_seen[c] += 1
                    why = formula_problem(v)
                    if why:
                        raise SpecError(f"{where}: the formula is not allowed ({why})")
                    ws.write_formula(r, c, v, fmt(num_format=excel) if kind else None)
                    widths[c] = max(widths[c], 12)
                    continue
                if kind in ("date", "datetime") or (kind and kind not in FORMATS and re.search(r"[dmyh]{2}", kind) and not re.search(r"[0#]", kind)):
                    d = to_date(v)
                    if d is None:
                        n = to_number(v, declared=True)
                        if n is not None:  # already an Excel serial number
                            ws.write_number(r, c, n, fmt(num_format=excel))
                            continue
                        warnings.append(f"{where}: '{v}' is not a date I can read, so it was left as text")
                        ws.write_string(r, c, str(v))
                        continue
                    ws.write_datetime(r, c, d, fmt(num_format=excel))
                    widths[c] = max(widths[c], 12)
                    continue
                declared = kind in NUMERIC or (kind and kind not in FORMATS and re.search(r"[0#]", kind) is not None)
                n = None
                if kind == "percent" or (isinstance(v, str) and v.strip().endswith("%")):
                    n = to_percent(v)
                    if n is not None and not kind:
                        kind, excel = "percent", FORMATS["percent"]
                        kinds[c] = "percent"
                if n is None:
                    n = to_number(v, declared=bool(declared))
                    if n is not None and kind == "percent" and abs(n) > 1:
                        n = n / 100
                        warnings.append(f"{where}: {v} in a percent column was read as {v}%")
                if n is not None and kind != "text":
                    ws.write_number(r, c, n, fmt(num_format=excel) if kind else None)
                    numeric_seen[c] += 1
                    colnums[c].append(n)
                    widths[c] = max(widths[c], len(f"{n:,.2f}") + 1)
                elif declared and isinstance(v, str):
                    raise SpecError(f"{where}: '{v}' is not a number, but column '{header[c]}' is formatted as {kind}. "
                                    "Fix the value or leave out that format.")
                elif isinstance(v, bool):
                    ws.write_boolean(r, c, v)
                elif isinstance(v, (int, float)):
                    ws.write_number(r, c, v)
                else:
                    text = str(v)
                    ws.write_string(r, c, text)
                    widths[c] = max(widths[c], min(60, max((len(x) for x in text.split("\n")), default=0) + 2))
        last_data = len(rows)  # 0-based row index of the last data row is len(rows)
        total_row = None
        totals = sh.get("totals")
        if totals:
            funcs: dict[int, str] = {}
            if totals is True:
                idlike = re.compile(r"(?i)^(year|id|zip|zip ?code|phone|code|no\.?|number|#|rank)$")
                for c, k in enumerate(kinds):
                    if c == 0 or idlike.match(header[c].strip()):  # the first column holds the "Total" label; years and IDs are not added up
                        continue
                    if k in ("number", "integer", "currency") or (k and k not in FORMATS and re.search(r"[0#]", k) and "%" not in k) or \
                            (not k and numeric_seen[c] and numeric_seen[c] == nonempty[c]):
                        funcs[c] = "SUM"
            elif isinstance(totals, dict):
                for key, f in totals.items():
                    idx = next((j for j, h in enumerate(header) if h.lower() == str(key).lower()), None)
                    if idx is None and re.fullmatch(r"[A-Za-z]{1,3}", str(key)):
                        idx = _col_index(str(key))
                    if idx is None or idx >= len(header) or str(f).lower() not in TOTAL_FUNCS:
                        raise SpecError(f"sheet '{name}': 'totals' must name a header and one of {', '.join(TOTAL_FUNCS)}")
                    if idx == 0:
                        raise SpecError(f"sheet '{name}': the first column holds the \"Total\" label, so it cannot be totaled; total another column")
                    funcs[idx] = TOTAL_FUNCS[str(f).lower()]
            else:
                raise SpecError(f"sheet '{name}': 'totals' must be true or an object like {{\"Revenue\": \"sum\"}}")
            if rows and funcs:
                total_row = last_data + 1
                tf = {"bold": True, "top": 1}
                ws.write_string(total_row, 0, "Total", fmt(**tf))
                for c, func in funcs.items():
                    col = _letter(c)
                    k = kinds[c] or ("number" if numeric_seen[c] else "")
                    excel = FORMATS.get(k, k) or "General"
                    nums = colnums[c]
                    cached = {"SUM": sum(nums), "AVERAGE": (sum(nums) / len(nums)) if nums else 0, "MIN": min(nums, default=0),
                              "MAX": max(nums, default=0), "COUNT": len(nums)}[func]
                    ws.write_formula(total_row, c, f"={func}({col}2:{col}{last_data + 1})", fmt(num_format=excel, **tf), cached)
                    widths[c] = max(widths[c], len(f"{cached:,.2f}") + 2)
                for c in range(1, len(header)):
                    if c not in funcs:
                        ws.write_blank(total_row, c, None, fmt(**tf))
            elif totals:
                warnings.append(f"sheet '{name}': 'totals' was skipped (no rows, or no numeric column to add up)")
        for c, w in enumerate(widths):
            ws.set_column(c, c, min(max(w, 8), 60))
        if sh.get("freeze", True) is not False:
            ws.freeze_panes(1, 0)
        if sh.get("filter", True) is not False and rows:
            ws.autofilter(0, 0, last_data, len(header) - 1)
        sheet_info.append((name, len(rows), len(header)))
        for j, ch in enumerate(sh.get("charts") or [], 1):
            pending_charts.append((name, j, ch, header, kinds, numeric_seen))

    ranges_ok = dict(dims)
    placed: dict[str, int] = {}
    for name, j, ch, header, kinds, numeric_seen in pending_charts:
        where = f"chart {j} on sheet '{name}'"
        if not isinstance(ch, dict):
            raise SpecError(f"{where} must be an object")
        check_keys(ch, CHART_KEYS, where)
        ctype = str(ch.get("type", "column")).lower()
        if ctype not in CHART_TYPES:
            raise SpecError(f"{where}: type '{ctype}' is not one of {', '.join(CHART_TYPES)}")
        nrows = dims[name][0]
        if nrows < 2:
            raise SpecError(f"{where}: the sheet has no data rows to chart")
        cats_in = ch.get("categories", f"A2:A{nrows}")
        vals_in = ch.get("values")
        if vals_in is None:
            nums = [c for c in range(1, len(header)) if numeric_seen[c]] or [1 if len(header) > 1 else 0]
            vals_in = [f"{_letter(c)}2:{_letter(c)}{nrows}" for c in nums]
        if isinstance(vals_in, str):
            vals_in = [vals_in]
        if not isinstance(vals_in, list) or not vals_in:
            raise SpecError(f"{where}: 'values' must be a range like \"B2:B13\" or a list of ranges")
        names = ch.get("names")
        if names is not None and (not isinstance(names, list) or len(names) != len(vals_in)):
            raise SpecError(f"{where}: 'names' must be a list with one name per values range")
        chart = wb.add_chart({"type": ctype, **({"subtype": "marker_only"} if ctype == "scatter" else {})})
        crange = _parse_range(cats_in, name, ranges_ok, where)
        if ctype == "pie" and len(vals_in) > 1:
            raise SpecError(f"{where}: a pie chart has one series; give one values range")
        for k, v in enumerate(vals_in):
            vr = _parse_range(v, name, ranges_ok, where)
            series = {"categories": [crange[0], crange[1], crange[2], crange[3], crange[4]],
                      "values": [vr[0], vr[1], vr[2], vr[3], vr[4]]}
            if names:
                series["name"] = str(names[k])
            elif vr[1] > 0:  # the cell above the values holds the series name
                series["name"] = [vr[0], vr[1] - 1, vr[2]]
            chart.add_series(series)
        if ch.get("title"):
            chart.set_title({"name": str(ch["title"])})
        else:
            chart.set_title({"none": True})
        if ctype != "pie":
            if ch.get("x_title"):
                chart.set_x_axis({"name": str(ch["x_title"])})
            if ch.get("y_title"):
                chart.set_y_axis({"name": str(ch["y_title"])})
        if len(vals_in) == 1 and ctype != "pie":
            chart.set_legend({"none": True})
        chart.set_size({"width": 640, "height": 360})
        target = ch.get("sheet", name)
        if not isinstance(target, str):
            raise SpecError(f"{where}: 'sheet' must be a sheet name")
        if target.lower() not in {k.lower() for k in wsmap}:
            check_sheet_name(target, set(k.lower() for k in wsmap))
            wsmap[target] = wb.add_worksheet(target)
        tws = wsmap[next(k for k in wsmap if k.lower() == target.lower())]
        at = ch.get("at")
        slot = placed.get(target.lower(), 0)
        placed[target.lower()] = slot + 1
        if at is None:  # beside the data on its own sheet, else stacked down the other sheet; 20 rows apart
            at = f"{_letter(dims[name][1] + 1)}{2 + 20 * slot}" if target.lower() == name.lower() else f"A{1 + 20 * slot}"
        if not isinstance(at, str) or not re.fullmatch(r"[A-Za-z]{1,3}\d{1,7}", at.strip()):
            raise SpecError(f"{where}: 'at' must be a cell like \"F2\"")
        tws.insert_chart(at.strip().upper(), chart)
        chart_count += 1
    wb.close()
    return out.getvalue(), {"sheets": sheet_info, "charts": chart_count, "warnings": warnings}
