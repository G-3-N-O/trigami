"""2.1.4: "function A calls function B", when the task says so in plain words, checked against the code without a model.

`missing_calls` names each such pair where the code of A never mentions B, neither itself nor through another function of the
project. Everything here leans toward saying nothing: a false alarm costs a needless round, a miss costs what it cost before. So a task
that speaks of changing, moving or replacing anything is left alone (it may describe today's code), and a pair counts only when both names are written as functions in the task, each is defined exactly once in the project, and the sentence is a plain
"A calls B" (also: A must call B, make A call B, keep A calling B; the same with use and invoke). Python and JavaScript/TypeScript only.
"""
from __future__ import annotations

import ast
import re

EXTS = (".py", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx")
MAX_CALLEES = 4  # "A calls B then C": more names than this is a list of something else
_NAME = r"`?(?:\w+\.)*([A-Za-z_$][\w$]*)(\([^()\n]{0,200}\))?`?"
_WORDS = r"(?:(?:also|always|still|first|then)\s+)?"
_MUST = r"(?:must|should|shall|has\s+to|needs\s+to)"
_RULE = re.compile(
    rf"(?<![\w`.$]){_NAME}(?:\s+in\s+`?[\w./\\-]+\.\w+`?)?\s+(?:{_WORDS}(?:calls|uses|invokes)"
    rf"|{_MUST}\s+{_WORDS}(?:call|use|invoke))\s+"
    rf"|\b(?:make|have|let)\s+{_NAME}\s+(?:call|use|invoke)\s+"
    rf"|\bkeep\s+{_NAME}\s+(?:calling|using|invoking)\s+", re.I)
_CALLEE = re.compile(rf"(the\s+)?((?:function|helper|method)\s+)?{_NAME}")
_JOIN = re.compile(r"\s*(?:,\s*(?:and\s+)?(?:then\s+)?|(?:and|then)\s+(?:then\s+)?)", re.I)
# What may follow a name that is really the object of "calls". "uses total prices" and "calls B or C" are something else.
_AFTER = re.compile(r"\s*(?:$|[.,;:)]|(?:and|then|to|for|in|from|with|on|so|before|after|when|once|which|exactly|twice)\b)", re.I)
# "must use cents" may mean the unit: a plain word after "use" counts only in a requirement, and only where nothing qualifies it.
_AFTER_USE = re.compile(r"\s*(?!,?\s*not\b)(?:$|[.,;:)]|(?:and|then|to)\b)", re.I)
_CHANGES = re.compile(r"(?i)\b(?:chang\w*|switch\w*|instead|replac\w*|mov(?:e[sd]?|ing)|renam\w*|refactor\w*)\b")
_UNSURE = re.compile(r"(?i)\b(?:not|never|no longer|without|avoid|stop|rather than|unless|currently|today|already|previously|originally"
                     r"|used to|right now|at the moment|when|whenever|if|while|until|after|because|why|bugs?|problems?|issues?|wrong|wrongly|broken|legacy)\b|n't\b")
_GONE = r"(?i)\b(?:remove|delete|drop|inline|stop using|no longer|get rid of)\b[^.;\n]{0,60}"
_FENCE = re.compile(r"```.*?(?:```|\Z)", re.S)
_JS_DEF = re.compile(r"^[ \t]*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\s*\*?\s*([A-Za-z_$][\w$]*)\s*[(<]"
                     r"|(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=\s*(?:async\s*)?(?:function\b|\([^()\n]*\)\s*(?::[^=\n]+)?=>|[\w$]+\s*=>))", re.M)
_JS_TOP = re.compile(r"^(?:export|async|function|class|const|let|var|module|import|if|for|\(|//|/\*)", re.M)


def _word(name: str) -> str:
    return rf"(?<![\w$]){re.escape(name)}(?![\w$])"


def required_calls(task: str, functions) -> list[tuple[str, str]]:
    """The (caller, callee) pairs the task states plainly. `functions`: the names it writes as functions."""
    functions, out = set(functions), []
    task = _FENCE.sub(" ", str(task or ""))
    if _CHANGES.search(task):
        return []
    sentences = [s for s in re.split(r"(?<=[.!?;])\s+|\n", task) if s.strip()]
    for said in sentences:
        for m in _RULE.finditer(said):
            a = next(g for g in m.group(1, 3, 5) if g)
            marked = any(m.group(2, 4, 6)) or "`" in m.group(0)
            before = said[:m.start()]
            if a not in functions or (not marked and re.search(r"(?i)\b(?:the|an?|this|that|your|our|each|every|which)\s*$", before)):
                continue
            found, at = [], m.end()
            while len(found) <= MAX_CALLEES:
                c = _CALLEE.match(said, at)
                if c is None or c[3] not in functions:
                    break
                code = c[2] or c[4] or "`" in c[0] or "_" in c[3] or re.search(r"[a-z][A-Z]", c[3])
                calls = re.search(r"(?i)\bcall(?:s|ing)?\s+$", m[0]) is not None
                plain = calls or (re.search(rf"(?i)\b{_MUST}\b", m[0]) and _AFTER_USE.match(said, c.end()))
                if _AFTER.match(said, c.end()) is None or (not code and (c[1] or not plain)):
                    found = []  # an ordinary word ("uses the total", "uses total prices"), so the sentence is about something else
                    break
                found.append(c[3])
                at = c.end()
                j = _JOIN.match(said, at)
                if j is None:
                    break
                at = j.end()
            if not found or len(found) > MAX_CALLEES or _UNSURE.search(said[:at]):
                continue
            for b in found:
                if b != a and not any(re.search(_GONE + _word(b), s) for s in sentences):
                    out.append((a, b))
    return list(dict.fromkeys(out))


def _python(text: str) -> list[tuple[str, str]]:
    lines = text.split("\n")
    return [(n.name, "\n".join(lines[n.lineno - 1:n.end_lineno])) for n in ast.walk(ast.parse(text))
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def _javascript(text: str) -> list[tuple[str, str]]:
    """Each function with its code: up to the first later line that starts something new while every bracket is closed. Not parsed, so a
    file whose brackets do not add up (one in a string) is left out."""
    if text.count("{") != text.count("}") or text.count("(") != text.count(")"):
        return []
    defs = {m.start(): m[1] or m[2] for m in _JS_DEF.finditer(text)}
    tops = {m.start() for m in _JS_TOP.finditer(text)}
    out, ends, level, last = [], {}, (0, 0), len(text)  # ends: brackets open -> the nearest later line that starts something with as many open
    for at in sorted({*defs, *tops}, reverse=True):  # from the end, so each stretch of text is counted once
        part, last = text[at:last], at
        level = (level[0] + part.count("}") - part.count("{"), level[1] + part.count(")") - part.count("("))
        if at in defs:
            out.append((defs[at], text[at:ends.get(level, len(text))]))
        if at in tops:
            ends[level] = at
    return out


def functions_in(files: dict[str, str]) -> dict[str, tuple[str, str]]:
    """{function: (file, code)} for every function defined exactly once in these files. Raises when a Python file cannot be read."""
    seen: dict[str, list[tuple[str, str]]] = {}
    for rel, text in files.items():
        for name, code in (_python if rel.lower().endswith(".py") else _javascript)(text):
            seen.setdefault(name, []).append((rel, code))
    return {name: rows[0] for name, rows in seen.items() if len(rows) == 1}


def missing_calls(task: str, functions, read) -> list[tuple[str, str, str]]:
    """(caller, callee, the caller's file) for each stated call the code does not show. [] when the wording or the code is not clear.
    `read()` gives {path: text} of the project's code without its tests, and is only asked when the task states a call."""
    pairs = required_calls(task, functions)
    if not pairs:
        return []
    files = read()
    try:
        defs = functions_in({f: t.replace("\r\n", "\n") for f, t in files.items() if f.lower().endswith(EXTS)})
    except (SyntaxError, ValueError, RecursionError):
        return []
    everything, out = "\n".join(files.values()), []
    for a, b in pairs:
        if a not in defs or b not in defs:
            continue
        if re.search(rf"{_word(b)}\s+as\s+\w|{_word(b)}\s*:\s*[A-Za-z_$]|[:=]\s*(?:[\w$]+\.)*{_word(b)}\s*(?:[;,)}}]|$)"
                     rf"|^(?:(?:export\s+)?(?:const|let|var)\s+)?[\w$]+\s*=(?![=>]).*{_word(b)}", everything, re.M):
            continue  # it may go by another name somewhere
        reach, todo = {a}, [a]
        while todo and b not in reach:
            new = (set(re.findall(r"[\w$]+", defs[todo.pop()][1])) & defs.keys()) - reach
            reach |= new
            todo += new
        if b not in reach:
            out.append((a, b, defs[a][0]))
    return out
