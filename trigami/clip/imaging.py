"""Pictures without an image library: region math, crop, shrink, and reading a Windows clipboard bitmap (DIB).
Frames are the same BGRA frames Eyes uses (trigami/eyes/frames.py), whose PNG writer is reused."""

from __future__ import annotations

import struct
from array import array

from ..eyes.frames import Frame, png_bytes

MAX_SIDE = 1600
MIN_SELECTION = 8  # pixels on screen; a smaller drag is a slip of the mouse


def drag_to_frame_rect(start: tuple[float, float], end: tuple[float, float], canvas: tuple[int, int],
                       frame: tuple[int, int], min_size: int = MIN_SELECTION) -> tuple[int, int, int, int] | None:
    """A drag on the overlay (canvas pixels, any direction) as a rectangle in frame pixels, clamped to the frame.
    The canvas and the frame can differ in size (scaled screens); each axis is scaled separately. A selection
    smaller than `min_size` canvas pixels in either direction is ignored (None)."""
    cw, ch = max(1, canvas[0]), max(1, canvas[1])
    fw, fh = frame
    x0, x1 = sorted((start[0], end[0]))
    y0, y1 = sorted((start[1], end[1]))
    x0, x1 = max(0.0, x0), min(float(cw), x1)
    y0, y1 = max(0.0, y0), min(float(ch), y1)
    if x1 - x0 < min_size or y1 - y0 < min_size:
        return None
    sx, sy = fw / cw, fh / ch
    left, right = int(round(x0 * sx)), int(round(x1 * sx))
    top, bottom = int(round(y0 * sy)), int(round(y1 * sy))
    left, top = max(0, min(left, fw - 1)), max(0, min(top, fh - 1))
    right, bottom = max(left + 1, min(right, fw)), max(top + 1, min(bottom, fh))
    return left, top, right, bottom


def crop(frame: Frame, rect: tuple[int, int, int, int]) -> Frame:
    left, top, right, bottom = rect
    left, top = max(0, left), max(0, top)
    right, bottom = min(frame.width, right), min(frame.height, bottom)
    if right <= left or bottom <= top:
        raise ValueError("empty crop")
    w, h = right - left, bottom - top
    out = bytearray(w * h * 4)
    stride = frame.width * 4
    for y in range(h):
        o = (top + y) * stride + left * 4
        out[y * w * 4:(y + 1) * w * 4] = frame.data[o:o + w * 4]
    return Frame(w, h, out)


def shrink(frame: Frame, max_side: int = MAX_SIDE) -> Frame:
    """The frame scaled down (nearest neighbor) so its long side is at most `max_side`; unchanged when smaller."""
    long_side = max(frame.width, frame.height)
    if long_side <= max_side:
        return frame
    k = max_side / long_side
    w, h = max(1, round(frame.width * k)), max(1, round(frame.height * k))
    src = array("I")
    src.frombytes(bytes(frame.data))
    cols = [min(frame.width - 1, int(x / k)) for x in range(w)]
    out = array("I")
    for y in range(h):
        sy = min(frame.height - 1, int(y / k))
        row = src[sy * frame.width:(sy + 1) * frame.width]
        out.extend([row[c] for c in cols])
    return Frame(w, h, out.tobytes())


def to_png(frame: Frame, max_side: int = MAX_SIDE) -> bytes:
    return png_bytes(shrink(frame, max_side))


def parse_dib(blob: bytes) -> Frame:
    """A packed DIB (what CF_DIB and CF_DIBV5 hold: the info header, then the pixels) as a frame. Handles 24 and
    32 bits per pixel, plain or with the usual BGRA bit masks, top-down or bottom-up. Raises ValueError otherwise."""
    if len(blob) < 40:
        raise ValueError("the clipboard picture is too short to read")
    size, width, height, _planes, bpp, comp, _img, _xp, _yp, clr_used, _ci = struct.unpack_from("<IiiHHIIiiII", blob, 0)
    if size < 40 or size > len(blob):
        raise ValueError("the clipboard picture has an unknown header")
    if bpp not in (24, 32):
        raise ValueError(f"a {bpp}-bit clipboard picture is not supported (24 and 32 bit are)")
    if comp not in (0, 3, 6):  # BI_RGB, BI_BITFIELDS, BI_ALPHABITFIELDS
        raise ValueError("a compressed clipboard picture is not supported")
    top_down = height < 0
    height = abs(height)
    if width <= 0 or height <= 0 or width > 20000 or height > 20000:
        raise ValueError("the clipboard picture has a strange size")
    offset = size
    if comp in (3, 6):
        if len(blob) < 52:
            raise ValueError("the clipboard picture is cut short")
        masks = struct.unpack_from("<III", blob, 40)
        if size == 40:
            offset += 16 if comp == 6 else 12
    else:
        masks = (0xFF0000, 0xFF00, 0xFF)
    if bpp == 32 and masks != (0xFF0000, 0xFF00, 0xFF):
        raise ValueError("this clipboard picture uses an unusual color layout")
    offset += clr_used * 4
    stride = ((width * bpp + 31) // 32) * 4
    if len(blob) < offset + stride * height:
        raise ValueError("the clipboard picture is cut short")
    out = bytearray(width * height * 4)
    px = bpp // 8
    for y in range(height):
        src_y = y if top_down else height - 1 - y
        start = offset + src_y * stride
        row = blob[start:start + width * px]
        dst = bytearray(width * 4)
        dst[0::4], dst[1::4], dst[2::4] = row[0::px], row[1::px], row[2::px]
        dst[3::4] = b"\xff" * width
        out[y * width * 4:(y + 1) * width * 4] = dst
    return Frame(width, height, out)


def is_png(blob: bytes) -> bool:
    return blob[:8] == b"\x89PNG\r\n\x1a\n" and len(blob) > 33
