"""Frames: raw screen pictures held in memory, a PNG encoder, blanking and the coarse grid used to tell whether
the screen changed. Standard library only (no image library), so it also works in the single-exe build
(ARCHITECTURE 1.10, 1.28). A frame is never written anywhere by this module."""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass

GRID_COLS = 64
GRID_ROWS = 36


@dataclass
class Frame:
    """width x height pixels, 4 bytes each in B, G, R, A order (the layout Windows hands back)."""
    width: int
    height: int
    data: bytearray | bytes

    def __post_init__(self) -> None:
        if self.width <= 0 or self.height <= 0 or len(self.data) != self.width * self.height * 4:
            raise ValueError("frame data does not match its size")


Rect = tuple[int, int, int, int]  # left, top, right, bottom in frame pixels


def blank(frame: Frame, rects: list[Rect]) -> Frame:
    """The frame with each rectangle painted black. Returns a new frame; the input is not changed."""
    data = bytearray(frame.data)
    w, h = frame.width, frame.height
    for left, top, right, bottom in rects:
        left, top = max(0, int(left)), max(0, int(top))
        right, bottom = min(w, int(right)), min(h, int(bottom))
        if right <= left or bottom <= top:
            continue
        row = bytes([0, 0, 0, 255]) * (right - left)
        for y in range(top, bottom):
            o = (y * w + left) * 4
            data[o:o + len(row)] = row
    return Frame(w, h, data)


def png_bytes(frame: Frame) -> bytes:
    """A PNG (8-bit RGB) of the frame."""
    w, h = frame.width, frame.height
    data = frame.data
    raw = bytearray()
    stride = w * 4
    line = bytearray(w * 3)
    for y in range(h):
        row = data[y * stride:(y + 1) * stride]
        line[0::3] = row[2::4]
        line[1::3] = row[1::4]
        line[2::3] = row[0::4]
        raw.append(0)
        raw += line

    def chunk(kind: bytes, body: bytes) -> bytes:
        crc = zlib.crc32(kind + body) & 0xFFFFFFFF
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", crc)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 1)) + chunk(b"IEND", b""))


def signature(frame: Frame, cols: int = GRID_COLS, rows: int = GRID_ROWS) -> tuple[int, ...]:
    """A coarse picture of the frame: the mean of the green channel in each cell of a cols x rows grid, sampled
    (every second pixel in a row, every fourth row), so a 1280-wide frame costs a few milliseconds."""
    w, h = frame.width, frame.height
    cols, rows = min(cols, w), min(rows, h)
    cw, ch = w // cols, h // rows
    xs = 2 if cw >= 2 else 1  # horizontal sampling step in pixels
    ys = 4 if ch >= 8 else (2 if ch >= 4 else 1)
    k = max(1, cw // xs)  # samples per cell per row
    stride = w * 4
    data = frame.data
    out: list[int] = []
    for r in range(rows):
        sums = [0] * cols
        count = 0
        for y in range(r * ch, r * ch + ch, ys):
            o = y * stride
            g = data[o + 1:o + cols * cw * 4:4 * xs]
            for c in range(cols):
                sums[c] += sum(g[c * k:(c + 1) * k])
            count += 1
        per = max(1, count * k)
        out.extend(s // per for s in sums)
    return tuple(out)
