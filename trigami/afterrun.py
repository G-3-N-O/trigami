"""Things that happen when Trigami starts and when a run ends (build 104): QuantLink sharing and PC sync.

`on_start(home)` and `after_run(home, run_id)` are the only two calls the rest of the app makes. Each piece is import-guarded and wrapped in
try/except, nothing here raises, and nothing blocks: network and folder work run on a background thread. A failure here never fails or slows a run."""

from __future__ import annotations

import threading
from pathlib import Path


def _background(name: str, fn, *args) -> None:
    def go():
        try:
            fn(*args)
        except Exception:
            pass
    try:
        threading.Thread(target=go, name=name, daemon=True).start()
    except Exception:
        pass


def _sync_set_up(home) -> bool:
    """PC sync has been set up on this PC (cheap; reads nothing, writes nothing). Without it there is nothing to sync, and a background
    thread would only touch the home folder after the run (tests delete their temporary homes right then)."""
    try:
        return (Path(home) / "pcsync" / "state.json").is_file()
    except Exception:
        return False


def _share_decided(home) -> bool:
    """A QuantLink choice exists (the installer's file or a saved choice). Without one nothing can be sent."""
    try:
        h = Path(home)
        return (h / "quantlink.json").is_file() or (h / "installer-choices.json").is_file()
    except Exception:
        return False


def _pcsync(home) -> None:
    try:
        from . import pcsync  # W1's module; absent on a branch without it
    except Exception:
        return
    try:
        pcsync.sync_now(home)
    except Exception:
        pass


def _quantlink_start(home) -> None:
    try:
        from . import quantlink
        quantlink.apply_installer_choice(home)  # reads the installer's file once; quick, local
        quantlink.share_pending(home)           # starts its own thread when sharing is on and the notice was shown
    except Exception:
        pass


def on_start(home) -> None:
    """App start: take the installer's QuantLink choice, send what is queued, sync PCs."""
    if _share_decided(home):
        _quantlink_start(home)
    if _sync_set_up(home):
        _background("pcsync-start", _pcsync, home)


def after_run(home, run_id: str = "") -> None:
    """A run ended (Wisdom has recorded it): share new lessons, sync PCs. Never during a run."""
    if home is None:
        return
    if _share_decided(home):
        try:
            from . import quantlink
            quantlink.share_pending(home)
        except Exception:
            pass
    if _sync_set_up(home):
        _background("pcsync-run", _pcsync, home)
