"""Is the private Pro package (`trigami_pro`) in this build?

The public source and the public wheel never contain it; only the signed build does. Without it, every Pro
feature is off no matter what license is saved, and the app runs as Free. The gate runs inside policy checks, so the
answer must stay cheap: once the package is imported (or blocked with a None entry in sys.modules, as the tests'
"public edition" switch does) the answer is a dictionary lookup; otherwise the path search runs once per process.
Tests patch `present` to simulate either build.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from functools import lru_cache

PACKAGE = "trigami_pro"


@lru_cache(maxsize=1)
def _found() -> bool:
    try:
        if importlib.util.find_spec(PACKAGE) is not None:
            return True
    except (ImportError, ValueError):
        pass
    try:  # a compiled (Nuitka) build may not answer find_spec; importing it is the final word
        importlib.import_module(PACKAGE)
        return True
    except Exception:
        return False


def present() -> bool:
    if PACKAGE in sys.modules:
        return sys.modules[PACKAGE] is not None
    return _found()
