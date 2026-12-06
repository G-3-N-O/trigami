"""Shared pieces of the Office file builders (make_spreadsheet, make_document, make_slides), 1.22.0.

A spec is plain JSON. The builders are forgiving where that is safe (a number written as the text "4,200" becomes a number) and strict
where it is not (an unknown key, a bad range or a bad sheet name is an error the model can fix in one more call). Every error is a
SpecError carrying a plain sentence; the tools show it as "error: ...", never as a traceback."""

from __future__ import annotations

import io
import json
import re
import zipfile
from datetime import date, datetime

CREATOR = "Trigami"
COMPANY = "G3NO SYSTEMS, LLC"
MAX_CELLS = 500_000
MAX_SPEC_BYTES = 4_000_000


class SpecError(Exception):
    """A problem with the spec, in a sentence the model can act on."""


def load_spec(raw: object) -> dict:
    """The spec as a dict. Accepts the object itself or a JSON string (small models escape nested JSON badly, so both work)."""
    if isinstance(raw, str):
        if len(raw) > MAX_SPEC_BYTES:
            raise SpecError("the spec is too large")
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise SpecError(f"the spec is not valid JSON ({exc}). Send it as a JSON object.") from None
    if not isinstance(raw, dict):
        raise SpecError("the spec must be a JSON object")
    return raw


def check_keys(obj: dict, allowed: tuple[str, ...], where: str) -> None:
    extra = [k for k in obj if k not in allowed]
    if extra:
        raise SpecError(f"{where}: unknown key '{extra[0]}'. Allowed keys: {', '.join(allowed)}.")


def need(obj: dict, key: str, kind: type | tuple, where: str):
    v = obj.get(key)
    if not isinstance(v, kind) or isinstance(v, bool) and kind is not bool:
        names = kind.__name__ if isinstance(kind, type) else "/".join(k.__name__ for k in kind)
        raise SpecError(f"{where}: '{key}' is required and must be a {names}.")
    return v


_PLAIN = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
_GROUPED = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_CCY = re.compile(r"^[\s$€£¥]+|[\s$€£¥]+$")


def to_number(v: object, *, declared: bool = False):
    """int/float for a number or a number-looking text, else None. "4,200" -> 4200; "$1,234.50" -> 1234.5; "(500)" -> -500;
    "12%" is NOT handled here (see to_percent). Without `declared` (a column the spec did not mark numeric) a text with a leading
    zero ("00123", a ZIP code or an ID) stays text."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v
    if not isinstance(v, str):
        return None
    s = v.strip()
    neg = False
    if len(s) > 2 and s[0] == "(" and s[-1] == ")":
        neg, s = True, s[1:-1].strip()
    s = _CCY.sub("", s)
    if s.startswith("-") or s.startswith("+"):
        sign, body = s[0], _CCY.sub("", s[1:])
        s = sign + body
    if not (_PLAIN.match(s) or _GROUPED.match(s)):
        return None
    digits = s.lstrip("+-")
    if not declared and ((len(digits) > 1 and digits[0] == "0" and digits[1].isdigit())   # ZIP codes and IDs
                         or s.startswith("+") or "e" in s.lower() or len(digits.replace(".", "").replace(",", "")) > 15):  # phone numbers, 1E5 part numbers, card-length IDs
        return None
    num = float(s.replace(",", ""))
    if neg:
        num = -num
    return int(num) if num == int(num) and "." not in s and "e" not in s.lower() and abs(num) < 1e15 else num


def to_percent(v: object):
    """0.12 for "12%" or 12%; None when it is not a percent text."""
    if isinstance(v, str) and v.strip().endswith("%"):
        n = to_number(v.strip()[:-1], declared=True)
        if n is not None:
            return n / 100
    return None


_DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%m/%d/%y", "%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y", "%B %d %Y", "%b %d %Y",
                 "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M")


def to_date(v: object):
    """A datetime for a date text in a common US or ISO form (or a date/datetime), else None."""
    if isinstance(v, datetime):
        return v.replace(tzinfo=None)
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day)
    if not isinstance(v, str):
        return None
    s = v.strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _set_text(xml: str, tag: str, value: str) -> str:
    pat = re.compile(rf"<{tag}(?:\s[^>]*)?>.*?</{tag}>|<{tag}\s*/>", re.S)
    new = f"<{tag}>{value}</{tag}>"
    if pat.search(xml):
        return pat.sub(lambda _m: new, xml, count=1)
    return xml.replace("</Properties>", new + "</Properties>", 1)


def patch_app_props(data: bytes) -> bytes:
    """Write the company into docProps/app.xml (python-docx and python-pptx do not expose it) and make sure no library name is left in
    any document property. Returns the new zip bytes."""
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            blob = src.read(info.filename)
            if info.filename == "docProps/app.xml":
                xml = blob.decode("utf-8")
                xml = _set_text(xml, "Company", COMPANY.replace("&", "&amp;"))
                blob = xml.encode("utf-8")
            dst.writestr(info, blob)
    return out.getvalue()


_LIB_NAMES = (b"python-docx", b"python-pptx", b"openpyxl", b"XlsxWriter", b"xlsxwriter")


def library_names_in(data: bytes) -> list[str]:
    """Names of libraries found in any XML part of the file (a test uses this: the output must not name its maker)."""
    found: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for n in z.namelist():
            if n.endswith((".xml", ".rels")):
                blob = z.read(n)
                found += [f"{lib.decode()} in {n}" for lib in _LIB_NAMES if lib in blob]
    return found
