"""Display-only helpers for the approval card, the exfil card and the audit line of a Microsoft 365 write (build 72 review). Nothing here
decides anything and nothing here touches the network: the policy and the card use these to SHOW the person what is about to be written."""

from __future__ import annotations

import json
import re

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f​-‏ -‮⁦-⁩]")


def clean(text: object, limit: int = 120) -> str:
    """Text that came from Microsoft or the model, made safe to show on one line: no control or direction-changing characters, clipped."""
    return _CONTROL.sub(" ", str(text))[:limit]


def data_preview(raw: object, cap: int = 400) -> str:
    """A capped, one-line preview of the `data` argument of graph_excel_write (a JSON list of rows): formulas first, then the other cells.
    Says how many cells it left out. The whole call is on the ordinary card; this is for the card that has no room for it."""
    if not isinstance(raw, str) or not raw.strip():
        return ""
    try:
        grid = json.loads(raw)
    except ValueError:
        return clean(raw, cap)
    cells = [c for row in grid if isinstance(row, list) for c in row] if isinstance(grid, list) else []
    texts = [("" if c is None else str(c)) for c in cells]
    ordered = [t for t in texts if t.lstrip().startswith("=")] + [t for t in texts if not t.lstrip().startswith("=")]
    out, used = [], 0
    for t in ordered:
        t = clean(t, 100)
        if used + len(t) + 3 > cap:
            break
        out.append(t)
        used += len(t) + 3
    left = len(ordered) - len(out)
    return " | ".join(out) + (f" ... (+{left} more cells)" if left else "")
