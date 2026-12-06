"""Build 75 (item 159): the text of the file a hand-over to the fallback model is about.

A hint, a stall question or a step handed to the fallback model used to name a file without carrying it, and the model answered "I can't read
that file". This module picks the files a hand-over is about and returns their text, ready to leave the computer, under the same rules the
full second look (build 74, `review.collect_diff(strict=True)`) uses for changed files:

  * only a regular file whose REAL place (links and junctions resolved) is inside the project folder, reached without crossing a link;
  * never a file that usually holds a secret (`review.secret_file`: .env*, *.pem, *.key, *.pfx, *.p12, id_*), never anything under .trigami,
    .git, .ssh and similar folders, and never one of Trigami's own config, state or spend files (the `guard.HardDeny` names);
  * secrets are scrubbed (`redact.scrub`, the Wisdom note scrubber and the home folder as ~) BEFORE the text is cut to length;
  * at most MAX_FILES files and the caller's character budget, with a "[cut: N more lines]" mark where a file was cut (the head is kept).

Nothing here runs in Private mode: the caller (`FallbackProvider._file_text`) refuses first. Plain imports only.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from .review import READ_LIMIT_BYTES, secret_file

MAX_FILES = 3
MIN_PER_FILE = 400
DENY_DIRS = frozenset({".trigami", ".scratch", ".git", ".hg", ".svn", ".ssh", ".aws", ".gnupg", ".azure", ".kube", ".docker"})
# A path-like word with a file extension: "helpdesk/cli.py", "src\\a.ts", "README.md", "cli.py:42" (the line number is dropped).
_PATH_WORD = re.compile(r"(?<![\w./\\:-])((?:[A-Za-z]:)?[\w.\-]+(?:[/\\][\w.\-]+)*\.[A-Za-z0-9]{1,8})(?![\w])")


def _denied_names() -> frozenset:
    """Trigami's own config, state and spend file names (guard.HardDeny), lower case, last path part only."""
    try:
        from .guard import HardDeny
        names = [*HardDeny.NAME_NEEDLES, *HardDeny.SPEND_NAMES, *HardDeny.CONFIG_NAMES]
        return frozenset(str(n).replace("\\", "/").rsplit("/", 1)[-1].lower() for n in names)
    except Exception:
        return frozenset()


def candidate_paths(text: str, limit: int = 6) -> list[str]:
    """Path-like words in `text` (a question, a step), in order, without repeats. Nothing is checked here; `project_file` decides."""
    out: list[str] = []
    for m in _PATH_WORD.finditer(str(text or "")):
        word = m.group(1).rstrip(".")
        if word and word not in out and "://" not in word:
            out.append(word)
        if len(out) >= limit:
            break
    return out


def _key(root: object, rel: object) -> str:
    """A comparable form of a project path (absolute, normalized, case folded), or "" when it cannot be made."""
    try:
        rel = str(rel).strip().strip("\"'`")
        if not rel or "\0" in rel:
            return ""
        base = os.path.abspath(str(root))
        return os.path.normcase(os.path.normpath(rel if os.path.isabs(rel) else os.path.join(base, rel)))
    except (OSError, ValueError):
        return ""


def order_read(root: object, named: list[str], read: list[str]) -> list[str]:
    """Build 75 (item 159 review H1): the files that may go are ONLY the ones this run already read (`read`, oldest first). The paths the
    question or step names (`named`) decide the order, nothing more: a named path that was not read is dropped. Most recent read last."""
    by_key = {_key(root, r): r for r in read if _key(root, r)}
    out: list[str] = []
    for n in named:
        k = _key(root, n)
        if k in by_key and by_key[k] not in out:
            out.append(by_key[k])
    for r in reversed(read):
        if r not in out and _key(root, r):
            out.append(r)
    return out


_SCRIPT_TOKEN = re.compile(r"""[^\s"'`;&|<>()=,]+\.(?:py|js|mjs|cjs|ts|ps1|sh|rb|go|pl|lua|php)(?=$|[\s"'`;&|<>(),])""", re.I)


def command_script(cmd: object) -> str:
    """Build 90: the script file a failing check's command runs (the last script-like word of its first 2,000 characters), as typed, or "".
    It is only a candidate: `project_file(..., allow=...)` still decides whether it may go."""
    found = _SCRIPT_TOKEN.findall(str(cmd or "")[:2000])
    return found[-1].strip("\"'`") if found else ""


def _to_rel(root: object, root_real: str, rel: str) -> str:
    """`rel` as a path relative to the project: an absolute one is turned into its place under the project (it may still start with ".." when it is outside)."""
    if os.path.isabs(rel):
        probe = os.path.abspath(rel)
        rel = os.path.relpath(probe, os.path.abspath(str(root)))
        if rel.startswith("..") or os.path.isabs(rel):
            rel = os.path.relpath(os.path.realpath(probe), root_real)
    return rel


def _rel_key(root: object, root_real: str, rel: object) -> str:
    """A comparable relative path (normalized, case folded), or "" for none."""
    r = str(rel or "").strip().strip("\"'`")
    try:
        return os.path.normcase(os.path.normpath(_to_rel(root, root_real, r))) if r else ""
    except ValueError:
        return ""


def project_file(root: object, rel: object, guard: object = None, allow: object = "") -> Path | None:
    """The real path of `rel` when it is a plain, allowed file inside `root`; None otherwise (including when it does not exist).
    `guard` is the run's PathGuard: its hard check must pass too (Trigami's own files and folders, the config home wherever it is). With no
    guard nothing is allowed. Also refused: a name a secret file usually has (policy and sandbox lists) and a hard-linked file.
    Build 90: `allow` is ONE relative path (the script a failing check runs): when `rel` is exactly that path, a `.scratch` folder on the way
    no longer refuses it. Every other refusal (the other DENY_DIRS, `..`, a drive, secret names, links, hard links, the guard, outside the
    project) still applies to it."""
    try:
        if guard is None or getattr(guard, "hard", None) is None:
            return None
        if not root or not isinstance(rel, str) or not rel.strip() or "\0" in rel:
            return None
        rel = rel.strip().strip("\"'`")
        root_real = os.path.realpath(str(root))
        rel = _to_rel(root, root_real, rel)  # an absolute path is fine only when it names a place under the project
        if ":" in rel:  # a drive letter or an alternate data stream
            return None
        norm = os.path.normpath(rel)
        parts = [p for p in re.split(r"[\\/]+", norm) if p]
        if not parts or any(p == ".." for p in parts) or norm.startswith(".."):
            return None
        deny = DENY_DIRS - {".scratch"} if allow and _rel_key(root, root_real, allow) == os.path.normcase(norm) else DENY_DIRS
        if any(p.lower() in deny for p in parts[:-1]) or parts[-1].lower() in deny:
            return None
        name = parts[-1].lower()
        if secret_file(name) or name in _denied_names() or name.startswith(".env"):
            return None
        wanted = os.path.join(root_real, norm)
        real = os.path.realpath(wanted)
        if os.path.normcase(real) != os.path.normcase(wanted):  # a link or junction somewhere on the way: not read
            return None
        if os.path.commonpath([os.path.normcase(root_real), os.path.normcase(real)]) != os.path.normcase(root_real):
            return None
        if not os.path.isfile(real) or os.path.islink(wanted):
            return None
        from . import policy, sandbox
        rp = Path(real)
        if policy.is_sensitive_path(rp) or sandbox.is_secret_name(rp.name):
            return None
        if guard.hard.check(rp):  # a reason came back: the guard would refuse a read of it
            return None
        if os.stat(real).st_nlink > 1:  # a hard link may be a second name for a file outside the project
            return None
        return rp
    except Exception:
        return None


def _read_text(path: Path) -> tuple[str, str, bool]:
    """(raw text, scrubbed text, more_bytes_follow) of a file the caller already checked with `project_file`; ("", "", False) for a binary or
    unreadable file or one swapped for a link or hard link between the check and the read."""
    try:
        before = os.stat(path)
        with open(path, "rb") as fh:
            now = os.fstat(fh.fileno())  # the file opened is the file checked: not swapped for a link in between, and not hard linked
            if now.st_nlink > 1 or now.st_ino != before.st_ino or now.st_dev != before.st_dev:
                return "", "", False
            data = fh.read(READ_LIMIT_BYTES + 1)
    except OSError:
        return "", "", False
    if b"\0" in data:
        return "", "", False
    more_bytes = len(data) > READ_LIMIT_BYTES
    raw = data[:READ_LIMIT_BYTES].decode("utf-8", "replace").replace("\r", "")
    from .fallback import _scrub_wisdom_text
    from .redact import scrub
    return raw, scrub(_scrub_wisdom_text(raw), paths=True), more_bytes  # scrubbed BEFORE it is cut: a half-cut key would slip through


def _excerpt(path: Path, budget: int) -> str:
    """The head of the file's text, scrubbed first and then cut at a line end with "[cut: N more lines]"; "" for a binary or unreadable file."""
    _raw, text, more_bytes = _read_text(path)
    if not text:
        return ""
    lines = text.split("\n")
    kept, used = [], 0
    for ln in lines:
        if used + len(ln) + 1 > budget and kept:
            break
        kept.append(ln[:budget])
        used += len(ln) + 1
    left = len(lines) - len(kept)
    body = "\n".join(kept)
    if left > 0 or more_bytes:
        body += f"\n[cut: {left} more line{'s' if left != 1 else ''}]" if left > 0 else "\n[cut: the rest of the file]"
    return body


def file_block(root: object, wanted: list[str], budget: int, max_files: int = MAX_FILES, guard: object = None,
               allow: object = "") -> tuple[str, list[str]]:
    """(text, names): the text of up to `max_files` of the `wanted` paths that pass `project_file`, one labeled block each, together at most
    about `budget` characters. ("", []) when none qualifies or the budget is too small to be useful."""
    if budget < MIN_PER_FILE:
        return "", []
    found: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for rel in wanted:
        p = project_file(root, rel, guard, allow)
        if p is None or os.path.normcase(str(p)) in seen:
            continue
        seen.add(os.path.normcase(str(p)))
        try:
            shown = Path(p).relative_to(os.path.realpath(str(root))).as_posix()
        except ValueError:
            continue
        found.append((shown, p))
        if len(found) >= max_files:
            break
    blocks, names = [], []
    left = budget
    for i, (shown, p) in enumerate(found):
        share = max(MIN_PER_FILE, left // (len(found) - i))
        head = f"=== {shown} (text of the file, secrets removed) ===\n"
        body = _excerpt(p, max(0, share - len(head) - 40))
        if not body.strip():
            continue
        blk = head + body
        blocks.append(blk)
        names.append(shown)
        left -= len(blk) + 2
        if left < MIN_PER_FILE:
            break
    return "\n\n".join(blocks), names


# ---- build 88: the code around a failure ------------------------------------------------------------------------------------
_PY_FRAME = re.compile(r'File "([^"\n]+)", line (\d+)(?:, in (\S+))?')
_COLON_FRAME = re.compile(r"(?<![\w.\\/:-])((?:[A-Za-z]:)?[\w.\-]+(?:[/\\][\w.\-]+)*\.[A-Za-z0-9]{1,8}):(\d{1,6})(?!\d)")
SOURCE_EXTS = frozenset({".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".java", ".kt", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".go",
                         ".rs", ".rb", ".php", ".swift", ".lua", ".sh", ".ps1", ".sql", ".html", ".css", ".vue", ".svelte"})


def frames(text: str) -> list[tuple[str, int, str]]:
    """(path, line, function) of every traceback frame or `file:line` mark in `text`, in the order they appear (the deepest frame is last)."""
    found: list[tuple[int, str, int, str]] = []
    for m in _PY_FRAME.finditer(text or ""):
        found.append((m.start(), m.group(1), int(m.group(2)), m.group(3) or ""))
    for m in _COLON_FRAME.finditer(text or ""):
        found.append((m.start(), m.group(1), int(m.group(2)), ""))
    found.sort(key=lambda f: f[0])
    return [(p, n, fn) for _pos, p, n, fn in found]


def _py_region(raw: str, line: int) -> tuple[int, int, str]:
    """(first line, last line, name) of the smallest def or class around `line` (1-based) in Python text; (0, 0, "") when there is none."""
    import ast
    try:
        tree = ast.parse(raw)
    except (SyntaxError, ValueError, RecursionError):
        return 0, 0, ""
    best = (0, 0, "")
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            lo = min([node.lineno] + [d.lineno for d in node.decorator_list])
            hi = getattr(node, "end_lineno", None) or lo
            if lo <= line <= hi and (not best[0] or hi - lo < best[1] - best[0]):
                best = (lo, hi, node.name)
    return best


def def_line(raw: str, name: str) -> int:
    """Build 89: the first line (1-based) of the Python def or class called `name` in `raw` (a test function named by a pytest line); 0 when none."""
    import ast
    try:
        tree = ast.parse(raw)
    except (SyntaxError, ValueError, RecursionError):
        return 0
    hits = [n.lineno for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name]
    return min(hits) if hits else 0


def _numbered(lines: list[str], lo: int, hi: int, mark: int, cap: int, max_lines: int = 0) -> tuple[int, int, str]:
    """Lines lo..hi (1-based, inclusive) with numbers and `>>` on `mark`. When they do not fit `cap` characters a window around `mark` is kept.
    Build 89: `max_lines` (0: no limit) also keeps a window of at most that many lines around `mark`, the first line of the range stays."""
    if max_lines and hi - lo + 1 > max_lines:
        mid = mark if lo <= mark <= hi else lo
        a = max(lo, min(mid - max_lines // 2, hi - max_lines + 1))
        b = a + max_lines - 1
        cut_head = a > lo
        if cut_head:  # the def line stays, with a gap mark, in place of the first window lines
            a += 2
        lo2, hi2, body = _numbered(lines, a, b, mark, cap)
        if cut_head:
            lines_head = f"{'>>' if lo == mark else '  '}{lo:>5}| {lines[lo - 1][:240]}" + "\n         ..." + "\n"
            return lo, hi2, lines_head + body
        return lo2, hi2, body

    def fmt(i: int) -> str:
        return f"{'>>' if i == mark else '  '}{i:>5}| {lines[i - 1][:240]}"
    lo, hi = max(1, lo), min(len(lines), hi)
    size = {i: len(fmt(i)) + 1 for i in range(lo, hi + 1)}
    if sum(size.values()) > cap:
        a = b = mark if lo <= mark <= hi else lo
        used = size[a]
        while True:
            grew = False
            if a > lo and used + size[a - 1] <= cap:
                a -= 1
                used += size[a]
                grew = True
            if b < hi and used + size[b + 1] <= cap:
                b += 1
                used += size[b]
                grew = True
            if not grew:
                break
        first = fmt(lo) + "\n         ...\n" if a > lo + 1 and used + len(fmt(lo)) + 20 <= cap + 400 else ""  # the def line stays when a window cut it off
        lo, hi = a, b
        return lo, hi, first + "\n".join(fmt(i) for i in range(lo, hi + 1))
    return lo, hi, "\n".join(fmt(i) for i in range(lo, hi + 1))


def code_regions(root: object, failure_text: str, paths: list[str], guard: object, budget: int = 4000, per_region: int = 1500,
                 max_regions: int = 3, max_lines: int = 0, fallback: bool = True) -> tuple[str, list[str]]:
    """Build 88: (text, labels): the code around where a failure happened, numbered, the failing line marked `>>`. The deepest traceback frame
    (or `file:line` mark) in `failure_text` whose file the run read, edited or wrote (`paths`) and `project_file` allows comes first, then
    the next frames up, one region per file; a Python def or class is kept whole when it fits, else the lines around the failing one. With no
    usable frame: the head of the most recently changed source file in `paths`. Scrubbed like `_excerpt` (before any cutting); a file whose
    scrubbed text has another number of lines than the original (a multi-line secret was collapsed) is skipped. ("", []) when nothing qualifies.
    Build 89: `max_lines` caps each region's lines (0: no cap); `fallback=False` skips the guess from error words and the newest changed file."""
    allowed: dict[str, Path] = {}
    for p in paths:
        real = project_file(root, p, guard)
        if real is not None:
            allowed[os.path.normcase(str(real))] = real
    if not allowed or budget < MIN_PER_FILE:
        return "", []
    root_real = os.path.realpath(str(root))
    blocks: list[str] = []
    labels: list[str] = []
    used_files: set[str] = set()
    left = budget

    def add(real: Path, line: int, mark: bool = True) -> None:
        nonlocal left
        raw, text, _more = _read_text(real)
        rl, sl = raw.split("\n"), text.split("\n")
        if not raw.strip() or len(rl) != len(sl):
            return
        try:
            shown = real.relative_to(root_real).as_posix()
        except ValueError:
            return
        if line > len(sl):
            return
        lo, hi, name = 1, len(sl), ""
        if line:
            plo, phi, pname = _py_region(raw, line) if real.suffix.lower() == ".py" else (0, 0, "")
            lo, hi, name = (plo, phi, pname) if plo else (line - 25, line + 25, "")
        cap = min(per_region, left - 120)
        if cap < 200:
            return
        a, b, body = _numbered(sl, lo, hi, line if mark else 0, cap, max_lines)
        what = (f"function {name}" if name else "lines around the failure" if line and mark else "the end of the file" if line else "start of the file")
        head = f"=== {shown} lines {a}-{b} ({what}{'; the failing line is marked >>' if line and mark else ''}) ===\n"
        blocks.append(head + body)
        labels.append(f"{shown}:{a}-{b}")
        used_files.add(os.path.normcase(str(real)))
        left -= len(head) + len(body) + 2

    for p, n, _fn in reversed(frames(failure_text)):
        if len(blocks) >= max_regions or left < 320:
            break
        real = project_file(root, p, guard)
        key = os.path.normcase(str(real)) if real is not None else ""
        if not key or key not in allowed or key in used_files:
            continue
        add(real, n)
    if not blocks and fallback:  # no traceback frame (a CLI that prints one error line): the function that holds the error's words, else the newest edit's
        words = _error_words(failure_text)
        seen: set[str] = set()
        cands: list[tuple[int, Path, int]] = []  # (score, file, line), newest file first
        for p in reversed(list(paths)):
            real = project_file(root, p, guard)
            key = os.path.normcase(str(real)) if real is not None else ""
            if real is None or key in seen or real.suffix.lower() not in SOURCE_EXTS or len(seen) >= 4:
                continue
            seen.add(key)
            sc, ln = _best_line(real, words)
            cands.append((sc, real, ln))
        best = max(cands, key=lambda c: c[0], default=None)  # max keeps the first (newest) of equal scores
        if best is not None and best[0] > 0:
            add(best[1], best[2])
        elif cands:
            add(cands[0][1], _last_code_line(cands[0][1]), mark=False)  # nothing matches: the function nearest the end of the newest changed source file
    return "\n\n".join(blocks), labels


def _word_stem(w: str) -> str:
    return re.sub(r"(es|s|ed|ing)$", "", w.lower())


def _overlap(name: str, words: list[str]) -> int:
    """How many of the failure's words a function name matches (by stem, so "deletes" matches delete and _drop_delete_key)."""
    parts = [_word_stem(x) for x in re.split(r"_+", name) if len(x) >= 4]
    stems = {_word_stem(w) for w in words if len(w) >= 4}
    return sum(1 for st in stems if any(st.startswith(x) or x.startswith(st) for x in parts if min(len(x), len(st)) >= 4))


def _calls_in_order(node) -> list[str]:
    """Names called inside `node` (a function or a whole module): `x.name(...)` and `name(...)`, in source order, without repeats."""
    import ast
    found = []
    for n in ast.walk(node):
        if isinstance(n, ast.Call):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
            if name:
                found.append((n.lineno, n.col_offset, name))
    return list(dict.fromkeys(name for _l, _c, name in sorted(found)))


def focus_code(root: object, script: str, failure_text: str, paths: list[str], guard: object, budget: int = 5500) -> tuple[str, list[str]]:
    """Build 90: (text, labels) for a failure that names no frame: the function under test and the functions it calls directly, in call order.
    The names the check's own script calls (allowed through `project_file(..., allow=script)`) are ranked by how many of the failure's words they
    match (by stem); the best one that is defined in a Python file the run read or wrote gets its source, then the functions of the same file it
    calls directly. Scrubbed like `code_regions` (a file whose scrubbed text has another number of lines is skipped). ("", []) when nothing fits."""
    import ast
    sp = project_file(root, script, guard, script)
    if sp is None:
        return "", []
    try:
        called = _calls_in_order(ast.parse(_read_text(sp)[0]))
    except (SyntaxError, ValueError, RecursionError):
        return "", []
    words = _error_words(failure_text)
    defs: dict[str, list] = {}  # name -> [(real path, scrubbed lines, node, first line)]
    root_real = os.path.realpath(str(root))
    for pth in paths:
        real = project_file(root, pth, guard)
        if real is None or real.suffix.lower() != ".py":
            continue
        raw, text, _m = _read_text(real)
        if not raw.strip() or len(raw.split("\n")) != len(text.split("\n")):
            continue
        try:
            tree = ast.parse(raw)
        except (SyntaxError, ValueError, RecursionError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                defs.setdefault(node.name, []).append((real, text.split("\n"), node, tree))
    ranked = [(_overlap(n, words), -i, n) for i, n in enumerate(called) if n in defs]
    ranked = [r for r in ranked if r[0] > 0]
    if not ranked:
        return "", []
    best = max(ranked)[2]
    real, lines, node, tree = defs[best][0]
    chosen = [(real, lines, node)]
    local = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    callees = [local[n] for n in _calls_in_order(node) if n in local and n != best]
    size = lambda nd: (getattr(nd, "end_lineno", None) or nd.lineno) - nd.lineno + 1
    # call order, but the short ones (a getter, a one-line helper) come after the ones that do real work, so a small budget is not spent on them
    chosen += [(real, lines, nd) for nd in callees if size(nd) > 7] + [(real, lines, nd) for nd in callees if size(nd) <= 7]
    blocks, labels, left = [], [], budget
    try:
        shown = real.relative_to(root_real).as_posix()
    except ValueError:
        return "", []
    for _r, ls, nd in chosen:
        lo = min([nd.lineno] + [d.lineno for d in nd.decorator_list])
        hi = getattr(nd, "end_lineno", None) or lo
        cap = min(left - 120, 1700 if nd.name == best else 1100)  # one long helper cannot use up the rest
        if cap < 200:
            break
        a, b, body = _numbered(ls, lo, hi, 0, cap)
        head = f"=== {shown} lines {a}-{b} (function {nd.name}{'; the one the check calls and the failure names' if nd.name == best else ''}) ===\n"
        blocks.append(head + body)
        labels.append(f"{shown}:{a}-{b}")
        left -= len(head) + len(body) + 2
    return "\n\n".join(blocks), labels


_ERR_STOP = frozenset(("traceback", "most", "recent", "call", "last", "file", "line", "exit", "code", "harness", "note", "next", "command", "failed",
                       "passed", "output", "read", "above", "change", "thing", "run", "again", "repeat", "unchanged", "error", "errors", "with",
                       "that", "this", "from", "have", "were", "which", "name", "check", "test", "tests", "assert", "assertion", "exception",
                       "module", "none", "true", "false", "self", "return", "print"))


def _error_words(text: str) -> list[str]:
    """The distinctive words of the failure text (identifiers and message words of four letters or more; no type names, no harness words)."""
    out: list[str] = []
    for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]{3,}", text or ""):
        lw = w.lower()
        if lw in _ERR_STOP or lw.endswith(("error", "exception")) or lw in out:
            continue
        out.append(lw)
    return out[:40]


def _best_line(real: Path, words: list[str]) -> tuple[int, int]:
    """(score, 1-based line) of the line of a file with the most of `words`; (0, 0) when none match or the file cannot be read."""
    if not words:
        return 0, 0
    try:
        raw, _t, _m = _read_text(real)
    except Exception:
        return 0, 0
    best = (0, 0)
    for i, ln in enumerate(raw.split("\n"), 1):
        low = ln.lower()
        sc = sum(1 for w in words if w in low)
        if sc > best[0]:
            best = (sc, i)
    return best


def _last_code_line(real: Path) -> int:
    """The last non-blank line of a file (the function around it is the one nearest the end); 0 when it cannot be read."""
    try:
        raw, _t, _m = _read_text(real)
    except Exception:
        return 0
    lines = raw.split("\n")
    while lines and not lines[-1].strip():
        lines.pop()
    return len(lines)
