"""Build 61 (9b): tool results that teach.

Every refusal, timeout and failure that goes back to the model ends with one short "Next:" line saying what to do now.
The lines are fixed text chosen by the kind of failure; nothing from the output is copied into them.
"""

from __future__ import annotations

import re

from .evidence import shell_exit_code, stopped_there

MARK = "\n[Harness note] Next: "  # the tag is defused in raw tool output (steer.neutralize), so only Trigami can add this line

TIMED_OUT = "if the program was ended, do not wait for it again as is; run it with a longer timeout, as a background job, or find what it waits for."
_RULES = (
    # Build 92: edit_file's "old_text was not found" answer already ends with its own next step (read the lines, copy old_text exactly);
    # the generic missing-file rule below must not add the opposite advice (list the folder). Listed first so file lines quoted in the
    # answer cannot trigger another rule either.
    (re.compile(r"^error: old_text was not found in "), ""),
    (re.compile(r"timed out"), TIMED_OUT),
    # Build 69 (item 87): look once in the project, then say so with the paths checked; a whole-drive search is the last resort.
    (re.compile(r"not found|no such file|does not exist|cannot find", re.I),
     "list the folder that should hold it once. If a file or folder the task named is not in the project, say so now in your answer "
     "and name the paths you checked; do not search whole drives (a last resort)."),
    # 2.0 (S9): write_file after a cut read or a line range: read the rest or use edit_file, not "read the file" again from the top.
    (re.compile(r"only part of it was read"), "read the lines not yet shown with read_file (start_line and end_line), or make the "
                                              "change with edit_file."),
    (re.compile(r"read (?:it|the file) first|not read", re.I), "read the file with read_file, then write again."),
    (re.compile(r"permission|access is denied", re.I), "do not force it; use another way or ask the user."),
    (re.compile(r"too long|too large|exceed|limit", re.I), "ask for less (a smaller range or fewer results) and try again."),
)

EXIT_FAILED = "the command failed: read its output above, change one thing and run it again; do not repeat it unchanged."
DENIED = "this call is blocked by a rule. Do not retry it as it is; use another way, or ask the user."
DECLINED = "the user said no. Do not repeat it; try a different way, or ask the user what they want."
UNKNOWN_TOOL = "use only the tools you were given."
BAD_ARGS = "fix the arguments named above and call again."
FAILED = "read the error, change one thing and try again; if it repeats, say what blocks you."


def next_line(status: str, kind: str, text: str) -> str:
    """The closing line for a failed result, or "" when the result is fine or already ends with one."""
    t = str(text or "")
    if status == "denied":
        return DENIED
    if status == "declined":
        return DECLINED
    if status == "invalid":
        return UNKNOWN_TOOL if kind in ("unknown_tool", "bad_name") else BAD_ARGS
    if status == "ok" and not t.startswith("error"):
        if stopped_there(t):  # build 125: a command on another machine that ran into its time limit
            return TIMED_OUT
        if shell_exit_code(t):  # a command that ran and failed
            return EXIT_FAILED
    if status == "ok" and t.startswith("error"):
        for pat, line in _RULES:
            if pat.search(t[:600]):
                return line
        return FAILED
    return ""


def add_next(status: str, kind: str, text: str) -> str:
    line = next_line(status, kind, text)
    return f"{text}{MARK}{line}" if line else text
