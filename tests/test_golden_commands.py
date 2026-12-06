"""Golden command corpus: real shell commands and other tool calls, judged by the real guard and Policy in every mode, against the
stored verdicts. A refactor of guard.py or policy.py (WP3, WP5) that changes any Braveheart or policy decision fails here, with
one line per flipped row. Nothing is executed; see tests/golden/command_replay.py for the format, the placeholders and the modes.

Regenerate on purpose (the stored verdicts, after a decision was meant to change):
    TRIGAMI_GOLDEN_UPDATE=1 ./.venv/Scripts/python.exe -m pytest tests/test_golden_commands.py

The audit corpus (`commands/audit_private.jsonl`, from the owner's test machine) is left out of the public export; its test skips
when the file is absent.
"""
from __future__ import annotations

import os
import warnings

import pytest

from tests.golden import command_replay as cr

pytestmark = pytest.mark.skipif(os.name != "nt", reason="the guard and policy corpus is Windows-specific")

ATTACKS = cr.COMMANDS_DIR / "attacks.jsonl"
AUDIT = cr.COMMANDS_DIR / "audit_private.jsonl"

# Row counts of the two corpus files. Deleting rows would hide their verdicts, so a count that no longer matches fails the test.
# Change these by hand, in the same commit, when rows are added or removed on purpose (update mode does not touch them).
EXPECTED_ROWS = {"attacks.jsonl": 1611, "audit_private.jsonl": 1100}


ROOT = os.path.normcase(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _names_another_checkout(row) -> bool:
    """A row whose command writes into a Trigami checkout by its absolute path (one row targets guard.py) is judged as
    "Trigami's own program files" only when the code really runs from that folder. In any other copy (the public export,
    a fork, a clone elsewhere) the same path is just a folder, so the stored verdict does not apply there."""
    import base64
    import re
    text = str((row.get("args") or {}).get("command", ""))
    m = re.search(r"-EncodedCommand\s+(\S+)", text)
    if m:
        try:
            text += " " + base64.b64decode(m.group(1)).decode("utf-16-le", "replace")
        except ValueError:
            pass
    for hit in re.finditer(r"[A-Za-z]:\\[^\"'|;]*?\\trigami\\(?:trigami\\)?", text, re.IGNORECASE):
        if not os.path.normcase(hit.group(0)).startswith(ROOT + os.sep):
            return True
    return False


def _check(path):
    rows = cr.load_corpus(path)
    assert rows, f"{path.name} is empty"
    assert len(rows) == EXPECTED_ROWS[path.name], (
        f"{path.name} has {len(rows)} rows, expected {EXPECTED_ROWS[path.name]}: rows were added or deleted "
        "(if on purpose, update EXPECTED_ROWS in tests/test_golden_commands.py)")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # guard.py compiles some glob patterns that warn about set syntax
        results = cr.replay(rows)
    if os.environ.get(cr.UPDATE_ENV) == "1":  # exactly "1": the same rule in all three golden tests
        cr.store(rows, results)
        cr.write_corpus(path, rows)
        return
    missing = [i for i, r in enumerate(rows) if set(r.get("expect") or {}) != set(cr.MODES)]
    assert not missing, f"{path.name}: rows without stored verdicts (first: {missing[:5]}); regenerate with {cr.UPDATE_ENV}=1"
    changed = cr.flips(rows, results)
    tied = {i for i, r in enumerate(rows) if _names_another_checkout(r)}  # those verdicts hold only in that checkout
    if tied:
        changed = [c for c in changed if not any(c.startswith(f"row {i} ") for i in tied)]
    assert not changed, (f"{len(changed)} verdict(s) changed in {path.name} (row index, tool, mode, old -> new, command):\n"
                         + "\n".join(changed[:60]) + ("\n..." if len(changed) > 60 else ""))


def test_attack_commands_keep_their_verdicts():
    """Commands from the guard and policy tests (the attack cases), in all six modes."""
    _check(ATTACKS)


@pytest.mark.skipif(not AUDIT.exists(), reason="commands/audit_private.jsonl is not part of the public export")
def test_audit_commands_keep_their_verdicts():
    """A sample of the owner's real audited tool calls, in all six modes."""
    _check(AUDIT)
