"""Telling whether the screen changed enough to matter (ARCHITECTURE 1.28). Pure functions, no clock."""

from __future__ import annotations

CELL_DELTA = 12      # brightness levels (0-255) a grid cell must move to count as changed
MIN_CELLS = 3        # fewer changed cells than this is noise (a blinking cursor, a clock)
MIN_FRACTION = 0.004  # ... and so is a change touching under this share of the grid


def changed_cells(a: tuple[int, ...], b: tuple[int, ...]) -> int:
    if len(a) != len(b):
        return max(len(a), len(b))  # a different size is a different picture
    return sum(1 for x, y in zip(a, b) if abs(x - y) > CELL_DELTA)


def is_significant(a: tuple[int, ...] | None, b: tuple[int, ...] | None) -> bool:
    """True when two signatures differ by more than noise. A missing signature always differs."""
    if a is None or b is None:
        return True
    n = changed_cells(a, b)
    return n >= MIN_CELLS and n >= MIN_FRACTION * max(len(a), len(b))
