"""A tiny "something is waiting for the user's OK" signal (build 67, section C).

The Wisdom store and the skill store call `emit(home, kind, ident)` where a lesson or a skill is saved as PENDING; the
Notifier subscribes. The stores know nothing about the app, and the signal never raises into them. What travels is only
the config home, the kind ("lesson" or "skill") and an internal id (a lesson id or a skill name) so the notifier can look
again at flush time; the id is never put into a notice. A listener must be quick and must not touch the store (the emit can
happen inside the store's own write)."""

from __future__ import annotations

import threading
from pathlib import Path

KINDS = ("lesson", "skill")

_lock = threading.Lock()
_listeners: list = []


def subscribe(fn):
    """Add a listener `fn(home, kind, ident)`. Returns a function that removes it."""
    with _lock:
        _listeners.append(fn)

    def unsubscribe() -> None:
        with _lock:
            if fn in _listeners:
                _listeners.remove(fn)
    return unsubscribe


def emit(home: object, kind: str, ident: object = "") -> None:
    if kind not in KINDS:
        return
    with _lock:
        subs = list(_listeners)
    for fn in subs:
        try:
            fn(Path(str(home)), kind, str(ident or ""))
        except Exception:
            pass
