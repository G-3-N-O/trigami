"""Desktop control ("let the assistant use my computer"), build 69 package D2. Design: docs/designs/DESKTOP_CONTROL_DESIGN_1.13.0.md (revision 3).

Off by default. This module keeps the two facts the login vault asks about (`active()`): the signed switch, read once at startup, and the
open sessions. `active()` is true when the switch is on OR a session is open (R13), so a session that ends with the switch still on
leaves the vault refused. It never raises in normal use; if it did, the vault would count that as "on".

Only these may import this package: `trigami/ui/desktop_api.py` (so the vault flag is live from the start) and the program's own tool
registration. Extensions, MCP servers and other plug-ins must not (rule D-G6, R20).
"""

from __future__ import annotations

import os
import sys
import threading

from . import settings

_lock = threading.RLock()
_switch_on: bool | None = None  # None until read; read from the signed setting at startup (`init`)
_sessions: dict[str, object] = {}
_ended: dict[str, None] = {}  # run ids whose control has ended (insertion ordered, capped): the tool never starts a second session for one of them
_ENDED_KEEP = 512
_home = None


def init(home) -> bool:
    """Read the signed switch once (program start). Returns it."""
    global _switch_on, _home
    with _lock:
        _home = home
        _switch_on = settings.switch_get(home) if settings.wisdom_exists(home) else False  # no settings database yet: off, and none is created here
        _sync_vault()
        return _switch_on


def _lazy_init(unknown: bool = True) -> bool:
    """`active()` was asked before `init`: read the switch from the default home, but only if its settings file already exists. `unknown` is what to answer when the home could not be found: `active()` says True (the vault
    stays shut), `switch_on()` says False (the tool is not offered)."""
    global _switch_on
    if "pytest" in sys.modules and not os.environ.get("TRIGAMI_DESKTOP_REAL_HOME"):
        with _lock:  # a test run never opens the real home's settings database; tests that need the switch call `init(tmp_home)`
            if _switch_on is None:
                _switch_on = False
            return bool(_switch_on)
    try:
        from ..config import config_home
        home = config_home()
        on = settings.switch_get(home) if settings.wisdom_exists(home) else False
    except Exception:  # noqa: BLE001
        return unknown  # could not tell (not cached: the next question tries again)
    with _lock:
        if _switch_on is None:
            _switch_on = on
        return bool(_switch_on)


def active() -> bool:
    """True while the switch is on or a session is open. Read by `vault.desktop_control_active()`."""
    if _sessions:
        return True
    if _switch_on is None:
        return _lazy_init()
    return bool(_switch_on)


def switch_on() -> bool:
    return bool(_switch_on) if _switch_on is not None else _lazy_init(unknown=False)  # build 69 (D4): fails closed; only `active()` fails open


def set_switch(home, on: bool) -> bool:
    """Store and apply the switch (the route has already checked that the request is from this computer's own screen)."""
    global _switch_on, _home
    with _lock:
        _home = home
        value = settings.switch_set(home, bool(on))
        _switch_on = value
        if not value:
            for s in list(_sessions.values()):
                try:
                    s.end("switch")
                except Exception:  # noqa: BLE001
                    pass
        _sync_vault()
        return value


def register(run_id: str, session) -> None:
    with _lock:
        _sessions[run_id] = session
        _sync_vault()


def mark_ended(run_id: str) -> None:
    """Build 69 (D4): control for this run is over for good (stop key, Stop button, the limit, the idle timeout, a takeover, the run end). The
    run's next tool call is refused instead of starting a fresh session (which would get a new bar and a reset action count)."""
    with _lock:
        _ended.pop(run_id, None)
        _ended[run_id] = None
        while len(_ended) > _ENDED_KEEP:
            _ended.pop(next(iter(_ended)), None)


def was_ended(run_id: str) -> bool:
    return run_id in _ended


def unregister(run_id: str) -> None:
    with _lock:
        _sessions.pop(run_id, None)
        mark_ended(run_id)
        _sync_vault()


def session_for(run_id: str):
    return _sessions.get(run_id)


def _sync_vault() -> None:
    """Tell the vault (D-VT1). It also asks `active()` itself, so this is the belt to that pair of braces."""
    try:
        from .. import vault
        vault.set_desktop_control_active(bool(_sessions) or bool(_switch_on))
    except Exception:  # noqa: BLE001
        pass
