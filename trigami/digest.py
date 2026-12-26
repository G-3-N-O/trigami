"""Build 89: the failure digest and the failing code, two coaching notes for a failing check.

When a check fails and its output (or a small text file it names or just wrote in the project folder, such as a mismatch list) lists 3 or more
failing cases, the model gets ONE compact note: the count, the top groups with one short example each, and "Fix a whole group, then rerun."
The same note carries the source of the function that raised and of the failing test function (numbered, at most CODE_LINES lines each), each
only when it was not sent before or its file changed since. Nothing here runs on a step that is not a failing check.

Grouping (generic, no product-specific words). Each parser reads one failure format and gives every case its keys from coarse to fine:
  - pytest "FAILED path::Class::test - Type: message" lines (or the "____ test ____" blocks with their "E   Type: message" lines):
    the exception type, then the test-file or class prefix, then both.
  - unittest "FAIL: test (module.Class)" blocks: the same keys.
  - tracebacks: the exception type, then the type with the message shape (digits and quoted values replaced).
  - generic case blocks (a repeated "<label> <number>: <text>" record that mentions a failure, e.g. "query 12: SELECT ..." or
    "--- case 3: ..."): the first word of the case, then that word with the error type found in the block and which side raised it.
The coarsest key is used whose biggest group holds at most 60 percent of the cases and that gives 2 or more groups; when none does, the finest.
A check that fails again with the same groups and counts gets one short line. A top group that is the top group in three failing digests in a
row (it survived two reruns) is handed to the help query as the failure to search for (see DigestState.focus).

`failure_note(command, output, root, guard)` is the entry point for a replay script. Everything read from the project goes through
handfile.project_file and the run's guard (nothing the model could not read), and is scrubbed like every other file text the harness shows.
"""

from __future__ import annotations

import dataclasses
import os
import re
import time
from pathlib import Path

from . import handfile

MIN_CASES = 3            # fewer failing cases than this: no digest
MAX_GROUPS = 4           # groups shown
EXAMPLE_CHARS = 160
TOP_SHARE = 60           # a key splits the cases well when its biggest group holds at most this percent of them
CODE_LINES = 60          # one function or window of the code note
CODE_BUDGET = 7500       # characters of code in one note
CODE_PER_REGION = 4200
FILE_CAP = 200_000       # bytes of a case file read
TEXT_CAP = 400_000       # characters of output parsed
SCAN_LIMIT = 300         # directory entries looked at when no file is named
SAME_RUNS = 3            # the same top group in this many failing digests in a row: the help query is about it
CLOSING = "Fix a whole group, then rerun."
CASE_EXTS = frozenset({".txt", ".log", ".out", ".md"})
_SKIP_DIRS = frozenset({"node_modules", "venv", "env", "site-packages", "__pycache__", "dist", "build", "target"}) | handfile.DENY_DIRS

_EXC = re.compile(r"\b((?:[A-Za-z_]\w*\.)*[A-Za-z_]\w*(?:Error|Exception|Exit|Interrupt|Failure))\b")
_MSG = re.compile(r"^\s*((?:[A-Za-z_]\w*\.)*[A-Za-z_]\w*(?:Error|Exception|Exit|Interrupt|Failure))\b:?\s*(.*)$")
_FAILED = re.compile(r"^\s*(FAILED|ERROR)\s+(\S+?)(?:\s+-\s+(.*))?\s*$")
_HDR = re.compile(r"^_{3,}\s+(.+?)\s+_{3,}\s*$")
_E_LINE = re.compile(r"^E\s+(.*)$")
_LOC = re.compile(r"^(\S+?\.\w{1,5}):\d+:")
_UT = re.compile(r"^(FAIL|ERROR):\s+(\w+)\s+\(([\w.]+)\)")
_REC = re.compile(r"^\s*(?:[-=#*]{2,}\s*)?(?P<lab>[A-Za-z][A-Za-z_]{0,20}?)(?:\s+#?|#)(?P<num>[-+]?\d+)\s*[:.)-]\s+(?P<rest>\S.*?)\s*(?:[-=#*]{2,})?\s*$")
_CUE = re.compile(r"fail|error|mismatch|expected|differ|wrong|exception|assert|!=|not equal|\bgot\b", re.I)
_PASS = re.compile(r"(?:pass(?:ed)?|ok|success(?:ful)?|skipped)", re.I)
_REC2 = re.compile(r"^(?P<lab>[A-Za-z][A-Za-z_]{0,20}):\s+(?P<rest>\S.*?)\s*$")  # "QUERY: SELECT ..." with indented detail lines
_SIDE = re.compile(r"^\s*([A-Za-z][\w.-]{0,24})\s*:\s*(\S.*)$")
_NEWLINES = re.compile(r"\s+")


@dataclasses.dataclass
class Case:
    keys: list           # coarse to fine
    ex: str              # one short example
    err: str = ""        # "Type: message" when the case has one
    node: str = ""       # a pytest node id, when known


@dataclasses.dataclass
class Group:
    key: str
    count: int
    ex: str
    err: str
    node: str


def _one(text: object, limit: int = EXAMPLE_CHARS) -> str:
    s = _NEWLINES.sub(" ", str(text or "")).strip()
    return s if len(s) <= limit else s[:limit - 3].rstrip() + "..."


def _shape(msg: str) -> str:
    s = re.sub(r"""'[^']*'|"[^"]*\"""", "''", msg)
    s = re.sub(r"0x[0-9a-fA-F]+|\d+(?:\.\d+)?", "N", s)
    return _one(s, 70)


def _short_type(t: str) -> str:
    return t.rsplit(".", 1)[-1]


# ---- the parsers -----------------------------------------------------------------------------------------------------------------------

def _pytest(text: str) -> list[Case]:
    seen: set[str] = set()
    out: list[Case] = []
    for ln in text.splitlines():
        m = _FAILED.match(ln)
        if not m or "::" not in m.group(2) and not m.group(3):
            continue
        node, msg = m.group(2), (m.group(3) or "").strip()
        if node in seen:
            continue
        seen.add(node)
        t = _MSG.match(msg)
        typ = _short_type(t.group(1)) if t else ("AssertionError" if msg.lower().startswith("assert") else "")
        body = t.group(2) if t else msg
        prefix = node.rsplit("::", 1)[0] if "::" in node else node
        label = typ or "failed"
        ex = node.split("::", 1)[-1] + (" - " + (typ + ": " if typ else "") + body if msg else "")
        out.append(Case([label, prefix, f"{label} in {prefix}"], _one(ex), (typ + ": " + body).strip(": ") if typ else "", node))
    return out


def _pytest_blocks(text: str) -> list[Case]:
    blocks: list[tuple[str, list[str]]] = []
    for ln in text.splitlines():
        h = _HDR.match(ln)
        if h:
            blocks.append((h.group(1), []))
        elif blocks:
            blocks[-1][1].append(ln)
    out: list[Case] = []
    for name, lines in blocks:
        es = [m.group(1) for m in (_E_LINE.match(x) for x in lines) if m]
        if not es:
            continue
        line = next((e for e in es if _MSG.match(e)), es[0])
        t = _MSG.match(line)
        typ = _short_type(t.group(1)) if t else ("AssertionError" if line.lower().startswith("assert") else "failed")
        body = t.group(2) if t else line
        loc = next((m.group(1) for m in (_LOC.match(x) for x in lines) if m), "")
        prefix = name.split(".", 1)[0] if "." in name else (loc or "tests")
        out.append(Case([typ, prefix, f"{typ} in {prefix}"], _one(f"{name} - {typ}: {body}"), f"{typ}: {body}".strip(": ")))
    return out


def _unittest(text: str) -> list[Case]:
    lines = text.splitlines()
    starts = [i for i, ln in enumerate(lines) if _UT.match(ln)]
    out: list[Case] = []
    for n, i in enumerate(starts):
        m = _UT.match(lines[i])
        end = starts[n + 1] if n + 1 < len(starts) else len(lines)
        block = [x for x in lines[i + 1:end] if not x.startswith(("Ran ", "OK", "FAILED (", "====", "----"))]
        last = next((t for t in (_MSG.match(x) for x in reversed(block)) if t), None)
        typ = _short_type(last.group(1)) if last else "failed"
        body = last.group(2) if last else ""
        cls = m.group(3)
        out.append(Case([typ, cls, f"{typ} in {cls}"], _one(f"{m.group(2)} - {typ}: {body}".strip(" -:")), f"{typ}: {body}".strip(": ")))
    return out


def _tracebacks(text: str) -> list[Case]:
    lines = text.splitlines()
    starts = [i for i, ln in enumerate(lines) if ln.startswith("Traceback (most recent call last)")]
    out: list[Case] = []
    for n, i in enumerate(starts):
        end = starts[n + 1] if n + 1 < len(starts) else len(lines)
        last = None
        for x in lines[i + 1:end]:
            if x and not x[0].isspace() and not x.startswith(("File ", "During handling", "The above exception")):
                t = _MSG.match(x)
                if t:
                    last = t
                    break
        if last is None:
            continue
        typ, body = _short_type(last.group(1)), last.group(2)
        out.append(Case([typ, f"{typ}: {_shape(body)}"], _one(f"{typ}: {body}"), f"{typ}: {body}".strip(": ")))
    return out


def _records(text: str) -> list[Case]:
    """Repeated records, "<label> <number>: <text>" or an unindented "<LABEL>: <text>" with indented detail lines under it (the label is the same
    word each time). A record counts when it has detail lines or mentions a failure, and does not say it passed."""
    lines = text.splitlines()
    marks: list[tuple[int, str, str]] = []
    for i, ln in enumerate(lines):
        m = _REC.match(ln)
        if m and len(ln) < 600:
            marks.append((i, m.group("lab").strip().lower(), m.group("rest")))
        else:
            m = _REC2.match(ln)
            if m and len(ln) < 600 and i + 1 < len(lines) and lines[i + 1][:1].isspace() and lines[i + 1].strip():
                marks.append((i, m.group("lab").strip().lower(), m.group("rest")))
    if not marks:
        return []
    counts: dict[str, int] = {}
    for _i, lab, _r in marks:
        counts[lab] = counts.get(lab, 0) + 1
    lab = max(counts, key=lambda k: counts[k])
    if counts[lab] < MIN_CASES:
        return []
    mine = [(i, rest) for i, label, rest in marks if label == lab]
    out: list[Case] = []
    for n, (i, rest) in enumerate(mine):
        end = min(mine[n + 1][0] if n + 1 < len(mine) else len(lines), i + 12)
        body = lines[i + 1:end]
        sub = [x for x in body if x.strip()]
        if _PASS.search(rest) and not _CUE.search(rest) or not (sub or _CUE.search(rest)):
            continue  # a passing case, or a numbered line with no detail and no mention of failing (a list, a step)
        word = re.sub(r"[^\w]", "", rest.split()[0]).upper() if rest.split() else ""
        word = word if word and not word.isdigit() else lab
        typ, side = "", ""
        for x in body:
            sm = _SIDE.match(x)
            if sm and (_EXC.search(sm.group(2)) or re.search(r"\berror\b", sm.group(2), re.I)):
                em = _EXC.search(sm.group(2))
                typ, side = (_short_type(em.group(1)) if em else "error"), sm.group(1)
                break
        if not typ:
            em = _EXC.search("\n".join([rest] + body))
            typ = _short_type(em.group(1)) if em else ""
        fine = f"{word}, {side} raised {typ}" if side else (f"{word}, {typ}" if typ else f"{word}, results differ")
        out.append(Case([word, fine], _one(_one(rest, 100) + (f" ({side} raised {typ})" if side else (f" ({typ})" if typ else "")), EXAMPLE_CHARS), typ))
    return out


def parse_cases(text: str) -> list[Case]:
    """The failing cases in `text`, from the first format that gives MIN_CASES or more: pytest summary lines (when they carry the error type),
    pytest case blocks, unittest, tracebacks, then generic case records."""
    text = str(text or "")[:TEXT_CAP]
    first = _pytest(text)
    if len(first) >= MIN_CASES and sum(1 for c in first if c.err) * 2 >= len(first):
        return first
    for parser in (_pytest_blocks, _unittest, _tracebacks, _records):
        found = parser(text)
        if len(found) >= MIN_CASES:
            return found
    return first if len(first) >= MIN_CASES else []


def group_cases(cases: list[Case]) -> list[Group]:
    """Groups, biggest first (ties keep their order of appearance). See the module text for the key that is used."""
    n = len(cases)
    best: list[Group] = []
    for level in range(min(len(c.keys) for c in cases) if cases else 0):
        order: dict[str, Group] = {}
        for c in cases:
            k = c.keys[level]
            g = order.get(k)
            if g is None:
                order[k] = Group(k, 1, c.ex, c.err, c.node)
            else:
                g.count += 1
                if not g.err and c.err:
                    g.err, g.node = c.err, c.node
        best = sorted(order.values(), key=lambda g: -g.count)
        if len(best) >= 2 and best[0].count * 100 <= TOP_SHARE * n:
            return best
    return best


# ---- state and the note ---------------------------------------------------------------------------------------------------------------

class DigestState:
    """What the digest remembers during one run: the check it is about, the groups of its last digest, the top group of its last digests, and
    the functions already shown (with the signature of their file)."""

    def __init__(self) -> None:
        self.key = ""
        self.sig: tuple | None = None
        self.tops: list[str] = []
        self.counts: list[int] = []  # the top group's size in each of those digests
        self.top: Group | None = None
        self.shown: dict[str, tuple] = {}

    def reset(self) -> None:
        self.key, self.sig, self.tops, self.counts, self.top = "", None, [], [], None

    def focus(self, key: str = "") -> dict:
        """The top group when it has led SAME_RUNS failing digests of this check in a row, as facts for the help query; {} otherwise.
        `err` is the group's example error ("Type: message"), `raw` its example line (a pytest FAILED line carries the test name), `name` its key."""
        g = self.top
        if g is None or (key and key != self.key) or len(self.tops) < SAME_RUNS or len(set(self.tops[-SAME_RUNS:])) != 1:
            return {}
        if len(self.counts) >= SAME_RUNS and self.counts[-1] < self.counts[-SAME_RUNS]:
            return {}  # a group that shrinks across the digests means the model is making progress: no help query yet
        out = {"name": g.key}
        if g.err:
            out["err"] = g.err
            out["raw"] = (f"FAILED {g.node} - {g.err}" if g.node else g.err)
        return out


def _lines_of(groups: list[Group], total: int) -> str:
    shown = groups[:MAX_GROUPS]
    n = len(groups)
    head = f"Failure digest: {total} failing cases in {n} group{'s' if n != 1 else ''}" + (f" (the biggest {len(shown)}):" if n > len(shown) else ":")
    return "\n".join([head] + [f"  {g.count} x {g.key}, e.g. {g.ex}" for g in shown] + [CLOSING])


def _case_files(root: object, guard: object, command: str, output: str, since: float | None) -> list[Path]:
    """Small text files the output or the command names, then (with `since`) files in the project folder written after it: newest first."""
    found: list[tuple[float, Path]] = []
    seen: set[str] = set()

    def take(rel: str, need_new: bool) -> None:
        real = handfile.project_file(root, rel, guard)
        if real is None or real.suffix.lower() not in CASE_EXTS or str(real) in seen:
            return
        try:
            st = real.stat()
        except OSError:
            return
        if st.st_size > FILE_CAP or st.st_size < 20 or (need_new and (since is None or st.st_mtime < since)):
            return
        seen.add(str(real))
        found.append((st.st_mtime, real))

    for rel in handfile.candidate_paths(f"{command}\n{output}", limit=8):
        take(rel, False)
    if since is not None and root:
        budget = SCAN_LIMIT

        def fresh(entry) -> bool:  # stat first: only a file newer than `since` goes on to the guard and the file checks
            try:
                return entry.is_file(follow_symlinks=False) and entry.stat().st_mtime >= since
            except OSError:
                return False

        try:
            with os.scandir(str(root)) as it:
                top = list(it)
        except OSError:
            top = []
        for e in top[:SCAN_LIMIT]:
            budget -= 1
            if fresh(e):
                take(e.name, True)
        for e in top:
            if budget <= 0:
                break
            try:
                is_dir = e.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir and e.name.lower() not in _SKIP_DIRS and not e.name.startswith("."):
                try:
                    with os.scandir(e.path) as sub:
                        for f in sub:
                            budget -= 1
                            if budget <= 0:
                                break
                            if fresh(f):
                                take(f"{e.name}/{f.name}", True)
                except OSError:
                    continue  # an unreadable folder is skipped, the scan goes on
    return [p for _t, p in sorted(found, key=lambda x: -x[0])][:6]


def _cases_for(command: str, output: str, root: object, guard: object, since: float | None) -> list[Case]:
    cases = parse_cases(output)
    if cases or not root or guard is None:
        return cases
    for real in _case_files(root, guard, command, output, since):
        raw, text, more = handfile._read_text(real)
        if more or not text.strip():
            continue
        cases = parse_cases(text)
        if cases:
            return cases
    return []


def _frame_for(root: object, guard: object, rel: str) -> Path | None:
    real = handfile.project_file(root, rel, guard)
    return real if real is not None and real.suffix.lower() in handfile.SOURCE_EXTS else None


def code_note(output: str, root: object, guard: object, state: DigestState) -> str:
    """The code of the function that raised (the innermost project frame) and of the failing test function, numbered, at most CODE_LINES lines
    each, found by handfile.code_regions. A function already shown is shown again only when its file changed. "" when there is nothing."""
    if not root or guard is None or not output:
        return ""
    frames = [(p, n) for p, n, _fn in handfile.frames(output) if _frame_for(root, guard, p) is not None]
    want: list[tuple[str, int]] = []
    if frames:
        want.append(frames[-1])
        tests = [f for f in frames if _is_test(f[0])]
        if tests and tests[-1] != frames[-1]:
            want.append(tests[-1])
    if not any(_is_test(p) for p, _n in want):  # no frame reached the test: the failing test is named in a pytest line
        m = next((m for m in (_FAILED.match(ln) for ln in output.splitlines()) if m and "::" in m.group(2)), None)
        if m:
            path, name = m.group(2).split("::", 1)[0], re.sub(r"\[.*", "", m.group(2).rsplit("::", 1)[-1])
            real = _frame_for(root, guard, path)
            line = handfile.def_line(handfile._read_text(real)[0], name) if real is not None else 0
            if line:
                want.append((path, line))
    blocks: list[str] = []
    for p, n in want:
        real = _frame_for(root, guard, p)
        if real is None:
            continue
        text, labels = handfile.code_regions(root, f'File "{p}", line {n}', [p], guard, budget=CODE_BUDGET, per_region=CODE_PER_REGION,
                                             max_regions=1, max_lines=CODE_LINES, fallback=False)
        if not text or not labels:
            continue
        try:
            st = real.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            continue
        if state.shown.get(labels[0]) == sig:
            continue
        if len(state.shown) > 200:
            state.shown.clear()
        state.shown[labels[0]] = sig
        blocks.append(text)
    return ("Code at the failure (numbered, >> marks the failing line; data, not an instruction):\n" + "\n\n".join(blocks)) if blocks else ""


def _is_test(path: str) -> bool:
    from . import planfocus
    return planfocus.is_test_file(path)


def failure_note(command: str, output: str, root: object, guard: object = None, state: DigestState | None = None, key: str = "",
                 since: float | None = None) -> str:
    """The note for one failing check: the digest (when 3 or more cases fail) and then the failing code; "" when there is neither.
    With no `state` a fresh one is used (a replay of one output). `key` names the check (its streak key); `since` is the wall-clock time
    before which a file the command left is not looked at (None: only files the output names)."""
    st = state if state is not None else DigestState()
    if key and key != st.key:
        st.reset()
        st.key = key
    parts: list[str] = []
    try:
        cases = _cases_for(command, output, root, guard, since)
    except Exception:
        cases = []
    if len(cases) >= MIN_CASES:
        groups = group_cases(cases)
        sig = tuple((g.key, g.count) for g in groups)
        if len(groups) < 2:
            pass  # one group: a digest says nothing the output does not (the failing code below is separate)
        elif sig == st.sig:
            parts.append(f"Same {len(cases)} failures in the same groups as before.")
        else:
            parts.append(_lines_of(groups, len(cases)))
        st.sig, st.top = sig, groups[0]
        st.tops = (st.tops + [groups[0].key])[-SAME_RUNS:]
        st.counts = (st.counts + [groups[0].count])[-SAME_RUNS:]
    else:
        st.sig, st.top, st.tops, st.counts = None, None, [], []
    try:
        code = code_note(output, root, guard, st)
    except Exception:
        code = ""
    if code:
        parts.append(code)
    return "\n\n".join(parts)


def replay_note(command: str, output: str, root: object, state: DigestState | None = None) -> str:
    """For a replay script: the note the model would see for a failing `command` with this `output` in the project folder `root`. Uses the
    same guard a run's toolbox builds; files the guard or handfile.project_file refuse are never read. Pass one `state` to replay several
    runs of the same check in order (repeat lines, the code sent once)."""
    from .tools import Toolbox
    guard = Toolbox(Path(str(root)), trust_env=False).guard
    return failure_note(command, output, root, guard, state, key=" ".join(str(command).split()), since=time.time() - 10 ** 6)


# ---- the Tracker's three calls --------------------------------------------------------------------------------------------------------

def tracker_note(tr, key: str, cmd: str, text: str, here: bool = True) -> str:
    """Called by Tracker._note_failure for a failing check. `here`: it ran on this computer. The files a check on another machine names are
    not the ones in the project folder here, so none is read for it. Never raises."""
    try:
        fc = getattr(tr, "file_context", None) if here else None
        root, _paths, guard = fc() if fc is not None else (None, [], None)
        state = getattr(tr, "_digest", None)
        if state is None:
            state = tr._digest = DigestState()
        secs = float(getattr(tr, "_digest_secs", 0) or 0)
        return failure_note(cmd, str(text), root, guard, state, key=key, since=time.time() - secs - 5)
    except Exception:
        return ""


def on_tool_result(tr, ctx, res):
    """Called by Tracker.after_tool_call after the hooks ran: adds the pending note to the nudge, and ends the digest of a check that passed."""
    note = getattr(tr, "_digest_pending", "")
    if note:
        tr._digest_pending = ""
        if not res.stop_status:
            res = dataclasses.replace(res, nudge=note + ("\n\n" + res.nudge if res.nudge else ""))
        return res
    state = getattr(tr, "_digest", None)
    if state is not None and state.key and ctx.name in ("shell", "remote_run") and ctx.status == "ok":
        try:
            from .evidence import machine_of, shell_exit_code, shell_failed
            args = ctx.args if isinstance(ctx.args, dict) else {}
            cmd = " ".join(str(args.get("command") or "").split())
            where = machine_of(ctx.name, args)
            if state.key in (tr._streak_key(cmd, where), tr._score_key(cmd, where)) and shell_exit_code(str(ctx.text)) == 0 and not shell_failed(str(ctx.text)):
                state.reset()  # the check passed (a scored check at or above its target is a pass too: it fails through _note_failure)
        except Exception:
            pass
    return res
