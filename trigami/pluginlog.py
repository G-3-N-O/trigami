"""The plug-in route loader's log, kept outside trigami/ui (the UI package may not import logging: tests/test_ui_hygiene.py).

`warning(fmt, *args)` and `warn(msg)` write one line to the standard logger "trigami.ui.plugins". Callers pass short text only: a
module name, an exception class name or a route rule, never a token, a path from the user's home or a request body."""

from __future__ import annotations

import logging

_log = logging.getLogger("trigami.ui.plugins")


def warning(fmt: str, *args) -> None:
    _log.warning(fmt, *args)


def warn(msg: str) -> None:
    _log.warning("%s", msg)
