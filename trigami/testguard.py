"""Test-file guard (build 41): a run must not look finished because it edited the tests until they passed.

At the start of a run the harness remembers the test files that already exist in the project (test_*.py, *_test.py,
tests/ and test/ folders, *.test.js, *.spec.*): their text, up to a size limit. At the end it compares. A test file the
run only added to (no line removed) is fine, and so is a new test file. A file with lines removed or changed is listed
for review, and one that got weaker (fewer assertions, fewer test functions, a new skip or xfail, or deleted) makes the
run "not done". The count is line based on purpose: cheap, predictable and conservative about legitimate additions.
"""

from __future__ import annotations

import re
from pathlib import Path

from .evidence import GATE_SKIP_DIRS, snapshot

MAX_TEST_FILES = 300
MAX_TEST_BYTES = 300_000

_TEST_NAME = re.compile(r"(^|/)(test_[^/]*\.py|[^/]*_test\.py|[^/]*\.(test|spec)\.[A-Za-z0-9]+|[^/]*_spec\.[A-Za-z0-9]+)$", re.I)
_TEST_DIR = re.compile(r"(^|/)(tests?|__tests__|spec)/", re.I)
_EXPECT_DIR = re.compile(r"(^|/)(tests?|__tests__|specs?|testdata|_*snapshots?_*)/", re.I)
_TEXT_EXT = (".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".rb", ".php", ".go", ".rs", ".java", ".kt", ".cs", ".ps1")

_ASSERT = re.compile(r"(?:^|[\s;(])(?:assert\b|self\.assert\w*\s*\(|assert\w*\s*\(|expect\s*\(|pytest\.raises|should\.)", re.I)
_TEST_FUNC = re.compile(r"^\s*(?:async\s+)?def\s+test\w*|^\s*(?:it|test)\s*\(\s*['\"`]|^\s*func\s+Test\w+|^\s*#\[test\]")
_SKIP = re.compile(r"@(?:\w+\.)*skip\w*|\bmark\.skip\w*|\b[sS]kipTest\b|\bpytest\.skip\b|\.skip\s*\(|\bxfail\b|\bxit\s*\(|\bxdescribe\b|"
                   r"\bxtest\s*\(|\.todo\s*\(")
_COMMENT = re.compile(r"^\s*(#|//|\*|/\*)")


def is_test_path(rel: str) -> bool:
    """A project-relative path (forward slashes) that names a test file."""
    p = str(rel).replace("\\", "/")
    if not p.lower().endswith(_TEXT_EXT):
        return False
    return bool(_TEST_NAME.search(p) or _TEST_DIR.search(p))


def holds_expectations(rel: str) -> bool:
    """2.1.4: a test file, or any other file that says what the tests expect: a snapshot, or whatever sits in a test folder."""
    p = str(rel).replace("\\", "/")
    return is_test_path(p) or p.lower().endswith(".snap") or _EXPECT_DIR.search(p) is not None


def capture(root: Path | str | None) -> dict[str, str] | None:
    """{relative path: text} of the test files that exist now, or None when there is no folder to look at. Files that
    are too big, unreadable or past the file limit are left out (a cut scan never flags anything)."""
    if root is None:
        return None
    try:
        seen, _complete = snapshot(Path(root), GATE_SKIP_DIRS)
    except OSError:
        return None
    out: dict[str, str] = {}
    for rel, (size, _mtime) in seen.items():
        if len(out) >= MAX_TEST_FILES:
            break
        if size > MAX_TEST_BYTES or not is_test_path(rel):
            continue
        try:
            out[rel] = (Path(root) / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
    return out


def _lines(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


def _count(lines: list[str], pattern: re.Pattern) -> int:
    return sum(1 for ln in lines if not _COMMENT.match(ln) and pattern.search(ln))


def _weaker(old: str, new: str) -> str:
    """Why `new` is a weaker test file than `old`, or ''."""
    a, b = _lines(old), _lines(new)
    if _count(b, _ASSERT) < _count(a, _ASSERT):
        return "fewer assertions"
    if _count(b, _TEST_FUNC) < _count(a, _TEST_FUNC):
        return "test functions removed"
    if _count(b, _SKIP) > _count(a, _SKIP):
        return "a skip or expected failure was added"
    return ""


def compare(before: dict[str, str] | None, root: Path | str | None) -> dict:
    """What changed in the test files that existed before: {"weakened": [(path, why)], "modified": [path]}. Paths
    that were not there before are new tests and never listed."""
    out: dict = {"weakened": [], "modified": []}
    if before is None or root is None:
        return out
    for rel, old in sorted(before.items()):
        path = Path(root) / rel
        try:
            if not path.exists():
                out["weakened"].append((rel, "the file was deleted"))
                continue
            if path.is_symlink():
                out["weakened"].append((rel, "the file was replaced by a link"))
                continue
            new = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if new == old:
            continue
        why = _weaker(old, new)
        if why:
            out["weakened"].append((rel, why))
            continue
        removed = set(_lines(old)) - set(_lines(new))
        if removed:  # lines were taken out or reworded; added lines alone are fine
            out["modified"].append(rel)
    return out


def describe(report: dict) -> tuple[str, str]:
    """(status, note) for a compare() report: ('tests_weakened', ...), ('test_changes', ...) or ('', '')."""
    weak = report.get("weakened") or []
    mod = report.get("modified") or []
    if weak:
        names = "; ".join(f"{p} ({why})" for p, why in weak[:8])
        return "tests_weakened", ("Not done: this run weakened existing tests to get them passing, which is not a fix: "
                                  f"{names}. Review those files and restore the checks.")
    if mod:
        return "test_changes", ("Done with test changes to review: this run changed existing test files: "
                                + ", ".join(mod[:8]) + ". Look at them before relying on the result.")
    return "", ""
