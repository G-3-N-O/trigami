"""Desktop control: the signed switch and the person's few settings (design note section 4).

The switch is a signed Wisdom setting (`desktop_control`), read the way `home_trust.py` reads its switch: only the exact text "1" reads on,
everything else (missing, unsigned, a MAC that does not verify, any error) reads off. The other settings live in `<home>/desktop.json`;
none of them can touch the built-in block list.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..eyes import privacy as _privacy
from ..fsutil import write_atomic
from .guard import STOP_KEYS, Settings

KEY = "desktop_control"
FILE = "desktop.json"
DEFAULT_LIMIT, MAX_LIMIT = 50, 200


def switch_get(home) -> bool:
    """True only for a verified "1". Never raises."""
    try:
        from .. import tripwire
        from ..wisdom import Wisdom, read_signed
        with Wisdom(home)._conn() as c:
            value, tampered = read_signed(c, KEY, True)
        if tampered or value != "1":
            return False
        if KEY in tripwire.SETTING_KEYS:  # when the tripwire knows the key it must agree too
            held = tripwire.held(home, "setting")
            if KEY in held or tripwire.HOLD_ALL in held:
                return False
            return tripwire.blessed_value(home, "setting", KEY) == "1"
        return True
    except Exception:  # noqa: BLE001
        return False


def switch_set(home, on: bool) -> bool:
    from ..wisdom import Wisdom
    w = Wisdom(home)
    with w._txn() as c:
        w._put_signed(c, KEY, "1" if on else "0")
    return switch_get(home)


def wisdom_exists(home) -> bool:
    return (Path(home) / "lessons" / "wisdom.sqlite3").exists()


def _path(home) -> Path:
    return Path(home) / FILE


def _held(home) -> bool:
    """True when desktop.json was changed outside Trigami (the tripwire): its stop key, limit and "ask once" are then ignored."""
    try:
        from .. import tripwire
        h = tripwire.held(home, "desktop")
        return "settings" in h or tripwire.HOLD_ALL in h
    except Exception:  # noqa: BLE001
        return True


def load(home) -> Settings:
    s = Settings()
    try:
        data = json.loads(_path(home).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return s
        if _held(home):  # build 69 (D4): only the private-window list (it can only narrow what is allowed) is read from a changed file
            try:
                s.extra = _privacy.clean_extra(data.get("extra", []))
            except ValueError:
                s.extra = []
            return s
        if data.get("stop_key") in STOP_KEYS:
            s.stop_key = data["stop_key"]
        lim = data.get("limit")
        if isinstance(lim, int) and not isinstance(lim, bool):
            s.limit = max(1, min(MAX_LIMIT, lim))
        s.once_per_program = data.get("once_per_program") is True
        try:
            s.extra = _privacy.clean_extra(data.get("extra", []))
        except ValueError:
            s.extra = []
    except Exception:  # noqa: BLE001
        pass
    return s


def save(home, body: dict) -> Settings:
    """Validate and store. Raises ValueError with a plain sentence. Unknown keys are ignored; the block list is not a setting."""
    s = load(home)
    if "stop_key" in body:
        if body["stop_key"] not in STOP_KEYS:
            raise ValueError("Pick one of the stop keys in the list.")
        s.stop_key = body["stop_key"]
    if "limit" in body:
        lim = body["limit"]
        if not isinstance(lim, int) or isinstance(lim, bool) or not 1 <= lim <= MAX_LIMIT:
            raise ValueError(f"The action limit must be a whole number from 1 to {MAX_LIMIT}.")
        s.limit = lim
    if "once_per_program" in body:
        if not isinstance(body["once_per_program"], bool):
            raise ValueError("Choose ask every time or ask once per program.")
        s.once_per_program = body["once_per_program"]
    if "extra" in body:
        s.extra = _privacy.clean_extra(body["extra"])
    p = _path(home)
    p.parent.mkdir(parents=True, exist_ok=True)
    from .. import tripwire  # build 69 (D4): the file is covered by the tripwire; a save from this screen is the person's own choice
    with tripwire.writing(home, ("desktop",)):
        tripwire.user_ok("desktop", "settings")
        write_atomic(p, json.dumps({"stop_key": s.stop_key, "limit": s.limit, "once_per_program": s.once_per_program, "extra": s.extra}), mode=None, newline=None)
    return s
