"""The monthly cap on hosted Claude API calls (build 31).

Every model entry that speaks the Anthropic protocol at a non-local address is metered (`is_metered`): the Claude
API key models, wherever they are used (the main model, the fallback, the job planner). `MeteredProvider`
(providers/metered.py) asks `allowed` before each call and `charge`s the tokens after it. The sign-in route
(`claude -p`) is not metered: it runs on the user's plan and costs $0 here.

The running total lives in <home>/api-spend.json: {"month": "2026-11", "dollars": 0.42, "tokens_in": ..., "tokens_out": ...}.
The month is the LOCAL calendar month and a new month starts at zero. The app, the command line and the worker
server are separate programs, so every write happens under an operating-system lock (<home>/api-spend.lock), the
way fallback.DayCounter does it. Both files are in the hard-deny set and Braveheart still refuses writes to them
(guard.HardDeny.SPEND_NAMES). The cap itself is `api_monthly_dollars` in the GLOBAL config.toml (config.py).

The cap is checked before a call, not predicted: the call that crosses it is paid and the next one is refused, so
the total can pass the cap by at most one call. Dollars come from the usage price table (usage.hosted_price), the
same one the planner's per-job tally uses; cached input is counted at the full input price, which can only
over-count.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from . import usage
from .config import api_monthly_dollars, config_home
from .runlock import exclusive
from .tuning import is_local_host

LEDGER = "api-spend.json"
LOCK = "api-spend.lock"
LOCK_WAIT = 2.0
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")

_lock = threading.Lock()
_floor: dict[tuple[str, str], float] = {}  # per file and month: the highest total this program has seen


def is_metered(entry) -> bool:
    """A Claude API model: the Anthropic protocol at an address that is not on this computer or its network."""
    return getattr(entry, "protocol", "") == "anthropic" and not is_local_host(getattr(entry, "base_url", ""))


def _month() -> str:
    return time.strftime("%Y-%m")


def month_label(month: str) -> str:
    try:
        return MONTHS[int(month[5:7]) - 1]
    except (ValueError, IndexError):
        return month


def path(home: Path) -> Path:
    return Path(home) / LEDGER


def _read(home: Path) -> dict | None:
    """The ledger as it stands, {} when there is none yet, None when it cannot be read or is damaged."""
    try:
        d = json.loads(path(home).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return None
    ok = (isinstance(d, dict) and isinstance(d.get("month"), str) and isinstance(d.get("tokens_in"), int)
          and isinstance(d.get("tokens_out"), int) and isinstance(d.get("dollars"), (int, float))
          and not isinstance(d.get("dollars"), bool) and d["dollars"] >= 0)
    return d if ok else None


def month_total(home: Path | None = None) -> float:
    """Dollars of Claude API calls so far this month (0.0 in a new month). A damaged record counts as unknown: see
    `allowed`, which refuses then."""
    home = Path(home or config_home())
    month = _month()
    d = _read(home) or {}
    n = float(d["dollars"]) if d.get("month") == month else 0.0
    return max(n, _floor.get((str(path(home)), month), 0.0))


def view(home: Path | None = None) -> dict:
    """For the Settings page and the usage dashboard."""
    home = Path(home or config_home())
    d = _read(home) or {}
    month = _month()
    same = d.get("month") == month
    return {"month": month, "label": month_label(month), "dollars": round(month_total(home), 4),
            "cap": api_monthly_dollars(home), "tokens_in": d["tokens_in"] if same else 0,
            "tokens_out": d["tokens_out"] if same else 0, "damaged": _read(home) is None}


def allowed(home: Path | None = None, cap: float | None = None) -> tuple[bool, str]:
    """(True, "") while this month's total is under the cap, else (False, a plain sentence for the user). `cap`
    defaults to the global config's `api_monthly_dollars`. A record that cannot be read refuses (fail closed)."""
    home = Path(home or config_home())
    cap = api_monthly_dollars(home) if cap is None else cap
    if _read(home) is None:
        return False, ("The Claude API spend record (api-spend.json in the settings folder) cannot be read, so Claude API "
                       "calls are paused. Delete that file to start this month's count over.")
    spent = month_total(home)
    if spent >= cap:
        return False, (f"The Claude API monthly cap is reached (${spent:.2f} of ${cap:.2f} in {month_label(_month())}). "
                       "Raise it in Settings > Models next to the Claude key, or wait until next month.")
    return True, ""


def price(model: str, tokens_in: int, tokens_out: int, home: Path | None = None) -> float:
    pin, pout = usage.hosted_price(usage.load_prices(Path(home or config_home())), model)
    return (max(0, tokens_in) * pin + max(0, tokens_out) * pout) / 1e6


def charge(home: Path | None, model: str, tokens_in: int, tokens_out: int) -> float:
    """Add one call to this month's total and return its dollars. Never raises: the call has already been paid
    for, so a lock or disk problem only means this call goes uncounted."""
    home = Path(home or config_home())
    dollars = price(model, tokens_in, tokens_out, home)
    month = _month()
    with _lock:
        try:
            with exclusive(home / LOCK, LOCK_WAIT):
                d = _read(home)
                if d is None:
                    d = {}  # damaged: start the month from what this program has seen
                if d.get("month") != month:
                    d = {"month": month, "dollars": 0.0, "tokens_in": 0, "tokens_out": 0}
                key = (str(path(home)), month)
                total = max(float(d["dollars"]), _floor.get(key, 0.0)) + dollars
                d = {"month": month, "dollars": round(total, 6), "tokens_in": d["tokens_in"] + max(0, tokens_in),
                     "tokens_out": d["tokens_out"] + max(0, tokens_out)}
                _floor[key] = total
                from .fallback import _write_atomic  # imported here: fallback imports the providers package
                _write_atomic(path(home), json.dumps(d))
        except (OSError, TimeoutError):
            pass
    return dollars
