"""Build 67 (1.12.2): the switch "Trust devices on my home network". Contract: docs/designs/TRUST_HOME_NETWORK_DESIGN_1.12.2.md, section A and
the rulings.

The value lives in `wisdom.sqlite3` as a signed Wisdom setting (key `trust_home_network`) and is one of the tripwire's protected
settings. Reading is strict and has no cache:

  * missing, unsigned, a MAC that does not verify, a counter that went backward, any error, an open tripwire item on the key (or on
    all settings) and a tripwire ledger whose last blessed value is not "1" all read OFF;
  * only the exact text "1" reads ON.

This module only stores and reads the value. Whether a request may use it is `ui/localaccess.py`; turning it ON is allowed from this
computer's own screen only (the route enforces that, `HOME_OK` never contains it).
"""

from __future__ import annotations

KEY = "trust_home_network"


def get(home) -> bool:
    """True only for a verified, blessed "1". Never raises."""
    try:
        from . import tripwire
        from .wisdom import Wisdom, read_signed
        with Wisdom(home)._conn() as c:
            value, tampered = read_signed(c, KEY, True)
        if tampered or value != "1":
            return False
        held = tripwire.held(home, "setting")
        if KEY in held or tripwire.HOLD_ALL in held:
            return False
        return tripwire.blessed_value(home, "setting", KEY) == "1"  # a replayed older signed row is not the value Trigami last wrote
    except Exception:
        return False


def set(home, on: bool) -> bool:  # noqa: A001 - the contract names it `set`
    """Store the switch (signed, and blessed by the tripwire as the user's own choice). Callers decide who may; returns the new value."""
    from .wisdom import Wisdom
    w = Wisdom(home)
    with w._txn() as c:
        w._put_signed(c, KEY, "1" if on else "0")
    return get(home)
