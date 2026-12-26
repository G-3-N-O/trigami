"""Build 89: one line when the model keeps looking at the same file.

A local model on a long coding task often looks at one file again and again: read_file, or a shell command that prints part of it
(Get-Content -Skip/-First, `python -c` printing lines, sed -n, head, Select-String, type). Measured on the MiniSQL runs, shell slices are
30 to 32 percent of the steps even in the good run, so the count of slices alone says nothing; what separates the long runs is a long
burst of looks at ONE file. Two cases get one short line in that tool result's note:

  (a) the 6th look at the same file within the last 10 steps (LOOKS_IN_WINDOW looks, WINDOW steps);
  (b) a read of lines that are still in the conversation above and unchanged (same file, the lines inside lines read earlier).

At most once per file and three times per run (MAX_NOTES), and at most one (b) note per run so the burst note (a) keeps room. It never blocks a call, has no setting, and costs one dict update per look.

Build 125: remote_read_file and a remote_run that prints a file count too, each file by its machine and its whole path. Work on a machine can
run for a thousand steps, so there the room for notes comes back: one note per file in FILE_STEPS steps and MAX_NOTES in NOTE_STEPS.

What "still above" means: only a compaction and speed.shorten_results (build 124, a request that fits no other way) change old tool
results (speed.elide_old_writes shortens only the text of old write_file and edit_file calls), and both forget the regions. A region also ends when the file may have
changed: a write_file/edit_file to it, or any shell command that is not a look and not a plain test or status run (a scratch script can
patch any file). A region is only known when the lines are known: read_file with a range or a whole file that was not cut, and shell
slices whose range is in the command (sed -n 'a,bp', head -n, -Skip/-First, [a:b], show.py FILE a b).
"""

from __future__ import annotations

import re

from .evidence import LOCAL_NAME, half_written, is_picture, machine_of, on_machine, shell_exit_code

WINDOW = 10  # steps
LOOKS_IN_WINDOW = 6  # the 6th look at one file within WINDOW steps
MAX_NOTES = 3  # per run (and one per file)
MAX_AGAIN_NOTES = 1  # of those, at most one "already above" note
FILE_STEPS = 40  # build 125: on another machine, one note per file in this many steps
NOTE_STEPS = 60  # and MAX_NOTES (MAX_AGAIN_NOTES of them "already above") in this many

NOTE_MANY = "Harness note: you have looked at {f} several times; read the whole function with read_file (start_line/end_line) instead of printing slices."
NOTE_MANY_THERE = NOTE_MANY.replace("read_file (start_line/end_line)", "remote_read_file (start_line/max_lines)")
NOTE_AGAIN = "Harness note: {f} lines {a}-{b} are already above in this conversation and unchanged; use them instead of reading again."

_EXTS = ("py js mjs ts tsx jsx md txt json toml cfg ini yml yaml sql html css csv log sh ps1 bat cmd cs java go rs c h cpp hpp kt rb php xml "
         "lock gradle swift").split()
_FILE = re.compile(r"^[\w.~:\\/ -]*[\w-]\.(?:" + "|".join(_EXTS) + r")$", re.I)
_LITERAL = re.compile(r"""['"]([^'"\n*?]+?\.(?:""" + "|".join(_EXTS) + r"""))['"]""", re.I)
_TOKEN = re.compile(r""""[^"]*"|'[^']*'|\S+""")
_WRITES = re.compile(r"""(?ix)\b(set-content|add-content|out-file|remove-item|copy-item|move-item|rename-item|new-item)\b
    | \bsed\s+-[a-z]*i | \.write_text\( | \.write\( | \.writelines\( | open\([^)]*,\s*['"][^'"]*[wa+]
    | (?<![0-9&=<>-])>(?![&=>]) | \b(?:mv|rm|cp|del|copy|move|tee)\s""")
_READERS = frozenset("get-content gc cat type select-string sls sed head tail grep rg egrep more bat less".split())
_PYTHON = re.compile(r"(?i)^(?:.*[\\/])?(?:python[\d.]*|py)(?:\.exe)?$")
_HELPER = re.compile(r"(?i)^(?:show|outline|view|peek|cat|lines|slice|read|head|sl|look)\w*\.py$")
_QUIET = re.compile(r"(?i)^\s*(?:(?:python[\d.]*|py)(?:\.exe)?\s+-m\s+)?(?:pytest|unittest)\b|^\s*git\s+(?:status|diff|log|show)\b|^\s*(?:ls|dir|pwd)\b")
_HEADER = re.compile(r"^[^\n]*: lines (\d+)-(\d+) of \d+")
_HEADER_THERE = re.compile(r"\[lines (\d+) to (\d+) of \d+")  # the first line of a part of a file, under the label line
_CUT_THERE = re.compile(r"\n\[file cut at \d+ bytes\]\Z|\n\[\.\.\. \d+ (?:characters truncated \.\.\.|more characters left out)\]")
_SED = re.compile(r"""\bsed\s+(?:-\w+\s+)*-n\s+['"]?(\d+),(\d+)p""")
_HEAD = re.compile(r"""(?i)\bhead\s+(?:-n\s*|-)(\d+)\b""")
_SKIP = re.compile(r"(?i)-skip\s+(\d+)")
_FIRST = re.compile(r"(?i)-(?:first|totalcount|head)\s+(\d+)")
_SLICE = re.compile(r"\[(\d+):(\d+)\]")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")


def _key(path: str, machine: str = "") -> str:
    path = path.strip().strip("\"'").replace("\\", "/").lower()
    return f"{machine}: {path}" if machine and path else path.rsplit("/", 1)[-1]


def _tokens(seg: str) -> list[str]:
    return [t.strip("\"'") for t in _TOKEN.findall(seg)]


def _statements(cmd: str) -> list[str]:
    """The command cut at ; && and newlines that are outside quotes (python -c "a; b" is one statement)."""
    out, start, quote = [], 0, ""
    for m in re.finditer(r"""["']|;|&&|\r?\n""", cmd):
        t = m.group(0)
        if t in "\"'":
            quote = "" if quote == t else (quote or t)
        elif not quote:
            out.append(cmd[start:m.start()])
            start = m.end()
    out.append(cmd[start:])
    return [x.strip() for x in out if x.strip()]


def _unwrap(cmd: str) -> str:
    m = re.search(r"(?is)\b(?:powershell|pwsh)(?:\.exe)?\b.*?-c(?:ommand)?\s+(.*)$|\b(?:bash|sh)\s+-l?c\s+(.*)$", cmd)
    return (m.group(1) or m.group(2)).strip().strip("\"'") if m else cmd


def _range(cmd: str, helper: tuple[int, int] | None = None) -> tuple[int, int] | None:
    """The lines a slice command prints, when the command says (None: not known)."""
    if helper:
        return helper
    if re.search(r"(?i)-tail\b|\btail\b", cmd):
        return None
    m = _SED.search(cmd)
    if m:
        return int(m.group(1)), int(m.group(2))
    first = _FIRST.search(cmd) or _HEAD.search(cmd)
    if first:
        skip = _SKIP.search(cmd)
        s = int(skip.group(1)) if skip else 0
        return s + 1, s + int(first.group(1))
    m = _SLICE.search(cmd)
    if m and int(m.group(2)) > int(m.group(1)):
        return int(m.group(1)) + 1, int(m.group(2))
    return None


def _has_c_flag(toks: list[str]) -> bool:
    """`-c` after only interpreter options (python -X utf8 -c, python -I -c, py -3 -c, python3 -u -c)."""
    i = 1
    while i < len(toks) and toks[i].startswith("-") and len(toks[i]) > 1:
        if toks[i] == "-c":
            return True
        i += 2 if toks[i] in ("-X", "-W") else 1
    return False


def shell_look(command: str) -> tuple[str, tuple[int, int] | None] | None:
    """(file as written, known lines) when a shell command only prints part of one file; None for anything else (a command that
    writes, a search over many files, a program run)."""
    cmd = _unwrap(str(command)[:3000])
    if _WRITES.search(cmd):
        return None
    for stmt in _statements(cmd):
        head = re.split(r"(?<!\|)\|(?!\|)", stmt, maxsplit=1)[0]
        toks = _tokens(head)
        if not toks:
            continue
        prog = re.split(r"[\\/]", toks[0])[-1].lower()
        if prog.endswith(".exe"):
            prog = prog[:-4]
        if prog in _READERS:
            for t in toks[1:]:
                if not t.startswith("-") and "*" not in t and _FILE.match(t):
                    return t, _range(stmt)
            continue
        if _PYTHON.match(toks[0]):
            if _has_c_flag(toks) or "-" in toks[1:2] or "<<" in stmt or re.search(r"(?i)\bpython[\d.]*\s*-c\b", stmt):
                m = _LITERAL.search(stmt)
                if m and re.search(r"print|read|show|sys\.stdout", stmt):
                    return m.group(1), _range(stmt)
                continue
            if len(toks) > 2 and _HELPER.match(re.split(r"[\\/]", toks[1])[-1]):
                nums = [int(t) for t in toks[3:5] if t.isdigit()]
                if _FILE.match(toks[2]):
                    return toks[2], (nums[0], nums[1]) if len(nums) == 2 and nums[1] >= nums[0] else None
    return None


def _merge(spans: list[tuple[int, int]], new: tuple[int, int]) -> list[tuple[int, int]]:
    out, a, b = [], new[0], new[1]
    for s, e in sorted(spans + [new]):
        if out and s <= out[-1][1] + 1:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def _covered(spans: list[tuple[int, int]], a: int, b: int) -> bool:
    return any(s <= a and b <= e for s, e in spans)


class ReadNudge:
    """Keeps, per file, the steps of its recent looks and the lines still above. observe() sees every tool call."""

    def __init__(self) -> None:
        self._steps: dict[str, list[int]] = {}
        self._spans: dict[str, list[tuple[int, int]]] = {}
        self._said: set[str] = set()
        self.notes = 0
        self._again_notes = 0
        self._told: list[tuple[int, str, bool]] = []  # build 125: (step, file, "already above") of the newest notes about files on machines

    def forget_context(self) -> None:
        """Old results were rewritten or shortened: nothing counts as still above any more."""
        self._spans.clear()

    def observe(self, step: int, name: str, args: object, text: object, ok: bool = True, say: bool = True) -> str:
        """Record one finished tool call; the note to add to its result, or "". `say` False: record but keep the budget (the
        result already carries another note)."""
        if not ok or not isinstance(args, dict):
            return ""
        text = str(text or "")
        failed = text.startswith("error") or bool(shell_exit_code(text))
        machine = machine_of(name, args)
        broken = half_written(name, text)
        name = LOCAL_NAME.get(name, name)
        if name in ("write_file", "edit_file"):
            path = args.get("path")
            if isinstance(path, str) and (broken or not failed):
                self._spans.pop(_key(path, machine), None)
            return ""
        shown, span = "", None
        if name == "read_file" and isinstance(args.get("path"), str):
            shown = args["path"]
            if machine and is_picture(shown):
                return ""  # a picture has no lines, and a camera writes the next frame under the same name
            if failed:
                return ""
            if machine:
                text = text.partition("\n")[2]
                m = _HEADER_THERE.match(text)
                if not m and text.startswith("[the file has ") or _CUT_THERE.search(text):
                    m, args = None, {"start_line": 0}  # which lines came back is not known
            else:
                m = _HEADER.match(text)
            if m:
                span = (int(m.group(1)), int(m.group(2)))
            elif args.get("start_line") is None and args.get("end_line") is None and text and "[file truncated" not in text:
                span = (1, text.count("\n") + 1)
            elif isinstance(args.get("start_line"), int) and isinstance(args.get("end_line"), int) and not text:
                span = (args["start_line"], args["end_line"])  # a replay with no result text
        elif name == "shell" and isinstance(args.get("command"), str):
            found = shell_look(args["command"])
            if found is None:
                if not _QUIET.match(args["command"]):  # a command that may change files
                    self._spans = {k: v for k, v in self._spans.items() if not k.startswith(f"{machine}: ")} if machine else {}
                return ""
            if failed:
                return ""
            shown, span = found
        else:
            return ""
        if span is not None and span[1] < span[0]:
            span = None
        key = _key(shown, machine)
        if not key:
            return ""
        steps = [s for s in self._steps.get(key, []) if s > step - WINDOW] + [step]
        self._steps[key] = steps
        spans = self._spans.get(key, [])
        again = span is not None and _covered(spans, *span)
        if span is not None and not again:
            self._spans[key] = _merge(spans, span)
        if machine:
            self._told = [t for t in self._told if t[0] > step - NOTE_STEPS]
            said, notes, agains = any(k == key and s > step - FILE_STEPS for s, k, _a in self._told), len(self._told), sum(a for _s, _k, a in self._told)
        else:
            said, notes, agains = key in self._said, self.notes, self._again_notes
        if not say or said or notes >= MAX_NOTES:
            return ""
        again = again and agains < MAX_AGAIN_NOTES
        if not again and len(steps) < LOOKS_IN_WINDOW:
            return ""
        if machine:
            self._told.append((step, key, again))
        else:
            self._said.add(key)
            self.notes += 1
            self._again_notes += again
        shown = _CTRL.sub(" ", shown.strip())[:80] + on_machine(machine)
        return NOTE_AGAIN.format(f=shown, a=span[0], b=span[1]) if again else (NOTE_MANY_THERE if machine else NOTE_MANY).format(f=shown)
