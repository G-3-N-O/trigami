"""Pictures of the pages of a PDF (build 72, `view_document`).

Uses pypdfium2 (Apache-2.0 / BSD-3, PDFium inside), never PyMuPDF (AGPL). The PDF is read from bytes the caller loaded
(so PDFium never holds a handle on the source file). Each page is drawn on white, sized so its long side is at most
`MAX_SIDE` pixels and its area at most `MAX_PIXELS`, and written as a PNG by a small zlib writer (no Pillow). A page whose
PNG is still over `MAX_PNG_BYTES` is drawn again smaller.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field

MAX_SIDE = 1600
MAX_PIXELS = 2_100_000
MAX_PNG_BYTES = 3_000_000  # the same limit view_page uses for a picture sent to the model
DEFAULT_PAGES = 4
HARD_PAGES = 8
MAX_PDF_BYTES = 100 * 1024 * 1024
TEXT_CHARS_PER_PAGE = 6000
MAX_PAGE_POINTS = 14400.0  # the PDF format's own largest page side (200 inches); a page past this is refused, not drawn
MIN_SCALE = 0.05  # the smallest drawing scale allowed (PDF points to pixels)


class PdfProblem(Exception):
    """A plain-words reason the document could not be turned into pictures or text."""


def parse_pages(spec: object, total: int, limit: int) -> tuple[list[int], str]:
    """(1-based pages to show, note). `spec` is "1-3,5", an int, or empty (the first pages). At most `limit` pages are
    kept; pages past the end of the document are left out and the note says so. Raises PdfProblem for text that is not a range."""
    note = ""
    if spec is None or (isinstance(spec, str) and not spec.strip()):
        wanted = list(range(1, total + 1))
    elif isinstance(spec, bool):
        raise PdfProblem("pages must look like 1-3,5")
    elif isinstance(spec, int):
        wanted = [spec]
    elif isinstance(spec, str):
        wanted = []
        for part in spec.replace(" ", "").split(","):
            if not part:
                continue
            if "-" in part:
                a, _, b = part.partition("-")
                if not (a.isdigit() and b.isdigit()):
                    raise PdfProblem("pages must look like 1-3,5")
                lo, hi = int(a), int(b)
                if hi < lo:
                    raise PdfProblem(f"the range {part} runs backwards")
                if hi - lo > 100000:
                    raise PdfProblem("that page range is too large")
                wanted.extend(range(lo, hi + 1))
            elif part.isdigit():
                wanted.append(int(part))
            else:
                raise PdfProblem("pages must look like 1-3,5")
    else:
        raise PdfProblem("pages must look like 1-3,5")
    seen: set[int] = set()
    inside = []
    for p in wanted:
        if p < 1:
            raise PdfProblem("page numbers start at 1")
        if p <= total and p not in seen:
            seen.add(p)
            inside.append(p)
    if len(inside) < len([p for p in dict.fromkeys(wanted)]):
        note = f"The document has {total} page(s); pages past the end were left out. "
    if not inside:
        raise PdfProblem(f"the document has {total} page(s), and none of the pages you asked for exist")
    if len(inside) > limit:
        inside = inside[:limit]
    return inside, note


def clamp_pages(value: object) -> int:
    """The max_pages argument: 1 to HARD_PAGES, DEFAULT_PAGES when missing or not a number."""
    if isinstance(value, bool) or not isinstance(value, int):
        return DEFAULT_PAGES
    return max(1, min(HARD_PAGES, value))


def scale_for(width_pt: float, height_pt: float) -> float:
    """The drawing scale (PDF points to pixels) that keeps the long side and the area inside the caps. Raises PdfProblem for a page
    whose size is absurd, or so large that even the smallest allowed scale would draw more than MAX_PIXELS (a refusal, never a huge bitmap)."""
    try:
        width_pt, height_pt = float(width_pt), float(height_pt)
    except (TypeError, ValueError):
        raise PdfProblem("a page of the document has no usable size") from None
    if not (width_pt == width_pt and height_pt == height_pt) or width_pt <= 0 or height_pt <= 0:  # NaN, zero or negative
        raise PdfProblem("a page of the document has no usable size")
    if max(width_pt, height_pt) > MAX_PAGE_POINTS:
        raise PdfProblem("a page of the document is far larger than any real page, so it is not drawn")
    scale = (MAX_SIDE - 2) / max(width_pt, height_pt)  # a pixel of margin: PDFium rounds the size up
    if width_pt * height_pt * scale * scale > MAX_PIXELS * 0.99:
        scale = (MAX_PIXELS * 0.99 / (width_pt * height_pt)) ** 0.5
    if scale < MIN_SCALE or width_pt * height_pt * scale * scale > MAX_PIXELS:
        raise PdfProblem("a page of the document is too large to draw")
    return scale


def png_from_rgb(width: int, height: int, rows) -> bytes:
    """A PNG (8-bit RGB) from an iterable of `height` row byte strings of `width * 3` bytes each."""
    raw = bytearray()
    for row in rows:
        raw.append(0)  # filter: none
        raw += row
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b""))


@dataclass
class Rendered:
    total: int
    pages: list[tuple[int, bytes]] = field(default_factory=list)  # (page number, PNG bytes)
    note: str = ""


def _open(data: bytes):
    import pypdfium2 as pdfium  # imported here: a run that never opens a PDF never loads PDFium
    try:
        return pdfium.PdfDocument(data)
    except Exception as exc:  # noqa: BLE001  PdfiumError: damaged, or protected by a password
        text = str(exc).lower()
        if "password" in text:
            raise PdfProblem("the PDF is protected by a password, so it cannot be shown") from None
        raise PdfProblem("the PDF could not be opened (it may be damaged)") from None


def render_png(page, scale: float) -> bytes:
    bitmap = page.render(scale=scale, rev_byteorder=True)  # RGB, drawn on white
    try:
        width, height, stride = bitmap.width, bitmap.height, bitmap.stride
        channels = max(3, int(getattr(bitmap, "n_channels", 3)))
        buf = bytes(bitmap.buffer)
    finally:
        bitmap.close()
    rows = []
    for y in range(height):
        row = buf[y * stride:y * stride + width * channels]
        if channels != 3:
            row = b"".join(row[x * channels:x * channels + 3] for x in range(width))
        rows.append(row)
    return png_from_rgb(width, height, rows)


def render(data: bytes, pages_spec: object = None, max_pages: object = None) -> Rendered:
    """Pictures of the wanted pages (at most `max_pages`, never more than HARD_PAGES)."""
    if len(data) > MAX_PDF_BYTES:
        raise PdfProblem("the PDF is larger than 100 MB, so it is not shown")
    doc = _open(data)
    try:
        total = len(doc)
        if total < 1:
            raise PdfProblem("the PDF has no pages")
        wanted, note = parse_pages(pages_spec, total, clamp_pages(max_pages))
        out = Rendered(total=total, note=note)
        for number in wanted:
            page = doc[number - 1]
            try:
                width, height = page.get_size()
                scale = scale_for(width, height)
                png = render_png(page, scale)
                tries = 0
                while len(png) > MAX_PNG_BYTES and tries < 3:  # a very detailed page: draw it smaller
                    scale *= 0.7
                    png = render_png(page, scale)
                    tries += 1
                out.pages.append((number, png))
            finally:
                page.close()
        return out
    finally:
        doc.close()


def extract_text(data: bytes, pages_spec: object = None, max_pages: object = None) -> tuple[int, list[tuple[int, str]]]:
    """(total pages, [(page number, text)]) for the wanted pages, for a model that cannot see pictures."""
    if len(data) > MAX_PDF_BYTES:
        raise PdfProblem("the PDF is larger than 100 MB, so it is not shown")
    doc = _open(data)
    try:
        total = len(doc)
        if total < 1:
            raise PdfProblem("the PDF has no pages")
        wanted, _note = parse_pages(pages_spec, total, clamp_pages(max_pages))
        out = []
        for number in wanted:
            page = doc[number - 1]
            try:
                tp = page.get_textpage()
                try:
                    text = tp.get_text_bounded()
                finally:
                    tp.close()
            finally:
                page.close()
            out.append((number, str(text or "").strip()[:TEXT_CHARS_PER_PAGE]))
        return total, out
    finally:
        doc.close()
