"""Golden prompt dumps (cleanup program WP0, part 1): the system prompt and the tool list as sent to the model, per session shape.

A mismatch means the text the model sees changed. If that was intended and reviewed, regenerate (see tests/golden/README.md):
  TRIGAMI_GOLDEN_UPDATE=1 ./.venv/Scripts/python.exe -m pytest tests/test_golden_prompts.py     (no -n: one process writes the files)
"""

import difflib
import os

import pytest

from .golden import prompt_capture as pc
from ._pro import needs_pro

UPDATE = os.environ.get("TRIGAMI_GOLDEN_UPDATE") == "1"
REGEN = "TRIGAMI_GOLDEN_UPDATE=1 ./.venv/Scripts/python.exe -m pytest tests/test_golden_prompts.py"


@pytest.fixture(scope="module")
def captures(tmp_path_factory):
    base = tmp_path_factory.mktemp("golden")
    got = {shape: pc.capture(shape, base) for shape in pc.SHAPES}
    if UPDATE:
        pc.write_all(got)
    return got


def _fail_with_diff(label: str, path, want: str, got: str) -> None:
    diff = list(difflib.unified_diff(want.splitlines(), got.splitlines(), f"frozen {path.name}", f"current {label}", lineterm="", n=2))
    shown = "\n".join(diff[:80]) + (f"\n... ({len(diff) - 80} more diff lines)" if len(diff) > 80 else "")
    pytest.fail(f"golden prompt changed: {label}\nfile: {path}\nIf the change is intended and reviewed, regenerate with:\n  {REGEN}\n\n{shown}")


def _read(path) -> str:
    if not path.exists():
        pytest.fail(f"golden file missing: {path}\nCreate it with:\n  {REGEN}")
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")  # a checkout with CRLF conversion must not fail the test


@pytest.mark.parametrize("shape", pc.SHAPES)
def test_system_prompt_is_frozen(captures, shape):
    system, _tools = captures[shape]
    sp, _tp = pc.paths(shape)
    want = _read(sp)
    if want != system:
        _fail_with_diff(f"{shape} system prompt", sp, want, system)


@needs_pro
@pytest.mark.parametrize("shape", pc.SHAPES)
def test_tool_list_is_frozen(captures, shape):
    _system, tools = captures[shape]
    _sp, tp = pc.paths(shape)
    want, got = _read(tp), pc.tools_json(tools)
    if want != got:
        _fail_with_diff(f"{shape} tool list", tp, want, got)


@needs_pro
def test_sizes_file_matches(captures):
    got = pc.sizes_text({shape: pc.sizes(*captures[shape]) for shape in pc.SHAPES})
    path = pc.GOLDEN_DIR / "SIZES.md"
    want = _read(path)
    if want != got:
        _fail_with_diff("sizes", path, want, got)


def test_the_four_shapes_really_differ(captures):
    """Guards the capture itself: Braveheart changes the tool list, a job has no recall tool and no scratch folder note."""
    names = {s: [t["function"]["name"] for t in captures[s][1]] for s in pc.SHAPES}
    assert captures["chat"][1] != captures["braveheart"][1]
    assert "recall" in names["chat"] and "recall" not in names["job"] and "recall" not in names["worker"]
    assert captures["job"][0] != captures["chat"][0]
