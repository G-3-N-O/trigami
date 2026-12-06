"""Open core: the private Pro package (private/trigami_pro) goes on sys.path here (imported by tests/__init__.py; no conftest), and
tests that exercise Pro code are marked `needs_pro` so they skip where it is not there (the public export has no `private/`).
TRIGAMI_TEST_NO_PRO=1 behaves like the export. Tests of the Free edition hide the package with `hidden()` instead of relying on
it being absent."""

from __future__ import annotations

import contextlib
import os
import sys
import unittest
from pathlib import Path

PRIVATE = Path(__file__).resolve().parents[1] / "private"
HAVE_PRO = (PRIVATE / "trigami_pro" / "__init__.py").is_file() and os.environ.get("TRIGAMI_TEST_NO_PRO") != "1"
if HAVE_PRO and str(PRIVATE) not in sys.path:
    sys.path.insert(0, str(PRIVATE))

needs_pro = unittest.skipUnless(HAVE_PRO, "Trigami Pro (private/trigami_pro) is not in this tree")


@contextlib.contextmanager
def hidden():
    """Behave as the public edition: `import trigami_pro` fails and trigami.pro_hook finds nothing."""
    from trigami import pro_hook
    saved = {k: v for k, v in sys.modules.items() if k == "trigami_pro" or k.startswith("trigami_pro.")}
    for k in saved:
        sys.modules.pop(k, None)
    sys.modules["trigami_pro"] = None  # type: ignore[assignment]  # makes `import trigami_pro` raise ImportError
    pro_hook.block(True)
    try:
        yield
    finally:
        pro_hook.block(False)
        sys.modules.pop("trigami_pro", None)
        sys.modules.update(saved)
