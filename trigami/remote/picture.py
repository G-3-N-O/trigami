"""Build 125: a picture on a network machine, checked and made smaller, so that remote_read_file can show it to the model.

The bytes come from another computer and are untrusted: only the five usual kinds of picture are ever decoded, and the size in pixels is read
from the header and checked before anything is decoded. What the model gets is a new, smaller picture made here, with nothing else of the file
in it. The same step makes the saved reference pictures (memory_pictures.shrunk); the size is the one page pictures and attachments use.
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass

from ..clip.imaging import MAX_SIDE
from ..memory_pictures import PictureProblem, shrunk

MAX_BYTES = 10_000_000  # a 3264 x 2448 camera frame is 1 to 5 MB
MAX_PIXELS = 52_000_000  # 8192 x 6144, the biggest a common camera makes
KINDS = ("JPEG", "PNG", "WEBP", "BMP", "GIF")


@dataclass(frozen=True)
class Picture:
    about: str  # size in pixels, kind, size of the file and a mark of its content, so that a new picture under the same name reads differently
    mark: str
    small: object  # the smaller picture (Pillow)

    def encoded(self, kind: str) -> bytes:
        out = io.BytesIO()
        self.small.save(out, kind, **({"quality": 82, "optimize": True} if kind == "JPEG" else {}))
        return out.getvalue()


def opened(data: bytes) -> Picture:
    """The picture in these bytes. Raises PictureProblem with a reason in plain words."""
    try:
        from PIL import Image
    except ImportError:
        raise PictureProblem("pictures cannot be shown here: the Pillow package is missing") from None
    too_large = f"the picture has too many pixels to be shown (at most {MAX_PIXELS // 1_000_000} million)"
    try:
        im = Image.open(io.BytesIO(data), formats=KINDS)  # reads the header only
        kind, (width, height) = im.format, im.size
        if width * height > MAX_PIXELS:
            raise PictureProblem(too_large)
        if im.mode.startswith("I;16"):  # 16-bit gray, which would come out white
            im = im.point(lambda v: v * (1 / 256)).convert("L")
        small = shrunk(im, MAX_SIDE)
    except PictureProblem:
        raise
    except Image.DecompressionBombError:
        raise PictureProblem(too_large) from None
    except Exception:  # noqa: BLE001  whatever a decoder says about bytes from outside
        raise PictureProblem("that is not a picture that can be read: it is another kind of file, it is damaged, or it was still being "
                             "written (then read it again)") from None
    mark = hashlib.sha256(data).hexdigest()[:8]
    return Picture(f"{width} x {height} pixels, {kind}, {len(data):,} bytes, content mark {mark}", mark, small)
