"""Build 125: a run with no network machine on is byte for byte the run it was before.

The frozen file was written on commit 3fc8bd58 (the last one before build 125) by the script in tests/golden/same_run.py: the system prompt,
the tool list, every tool result as the model saw it, the last request and what the end card is built from, in both tool formats, for a
project that is in the project list. See that file for how to write it again on purpose."""

import difflib
import json
import os

import pytest

from ._pro import needs_pro
from .golden import same_run

UPDATE = os.environ.get("TRIGAMI_GOLDEN_UPDATE") == "1"


@needs_pro
def test_a_run_without_a_machine_did_not_change(tmp_path):
    got = same_run.text_of({mode: same_run.capture(mode, tmp_path) for mode in same_run.MODES})
    if UPDATE:
        same_run.FROZEN.write_bytes(got.encode("utf-8"))
    want = same_run.FROZEN.read_bytes().decode("utf-8").replace("\r\n", "\n")
    if got != want:
        diff = list(difflib.unified_diff(want.splitlines(), got.splitlines(), "before build 125", "now", lineterm="", n=1))
        pytest.fail("a run with no network machine changed:\n" + "\n".join(line[:400] for line in diff[:60]))


def test_the_frozen_run_covers_what_it_should():
    data = json.loads(same_run.FROZEN.read_text(encoding="utf-8"))
    for mode in same_run.MODES:
        run = json.dumps(data[mode]["run"])
        for part in ("exit code 3", "Edited calc.py", "wrote 16 bytes", "DENIED: path escapes", "error: not a file"):
            assert part in run, (mode, part)
