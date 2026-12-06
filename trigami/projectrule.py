"""The Safe-project rule for shell commands (build 35; replaces build 34's worker-only case list).

One rule, the same in the chat, in jobs and in worker tasks:

    A command runs without asking when every path it names resolves inside the project folder and it only runs the
    project's own files or its tests (or is a read the shell allowlist already allows). Anything that names a path
    outside the project, reaches the network, or changes system settings still asks (and is refused when approvals
    are set to deny).

What the project's own code does once it runs is left to the OS sandbox: the rule applies only while the sandbox is on
(with the sandbox off, these commands ask as before). The policy calls `is_project_command` only for an ordinary
"not on the allowlist" kind of prompt, after every lock, deny and the path guard have already passed, so this never
lowers a locked rule, a deny, "shell: ask" or Braveheart's own handling.

A command is a chain of parts joined by `;` or `&&`. Each part is one of:

    cd | Set-Location | sl | chdir <folder inside the project>     (later parts start from there)
    a read the shell allowlist already allows                       (dir, type, ...)
    [&] <python> [-u|-B|...] script.py [args]                      the project's own Python file
    [&] <python> [-u|-B|...] -m unittest [discover] [listed flags] [project names or paths]
    [&] <python> [-u|-B|...] -m pytest [listed flags] [project paths]
    [&] <python> [-u|-B|...] -m <module of the project>  [args]    (a .py file or package folder inside the project)
    pytest [listed flags] [project paths]
    <python> --version

`<python>` is python, python3, py (optionally .exe), or a path to python(.exe) that resolves inside the project
folder (such as `.python\\python.exe`; it may be quoted after the `&` call operator). A part may end in `2>&1`, and
the last part may be piped to `Select-Object -First N` or `-Last N` (both only shape what is shown). Every argument
that looks like a path must resolve inside the project folder, relative to the folder the chain is in. A script's
quoted arguments are plain text (such as "7 / 2") unless they name a path, which must then be inside the project.
Refused: every module that is not the project's own (pip, venv, http.server, ...), other pipes and redirects, `&` as a
separator, backticks, `%`, a `cd` that leaves the project, and anything over 600 characters.

Build 37 adds shapes that build 36's QA saw refused (Windows PowerShell only, since sh reads them differently):

    "1+1","2*3" | python calc.py        a comma list or @("a","b") of quoted text or numbers piped into the project's program
    $env:NAME                            a read of a short list of harmless names (COMPUTERNAME, USERNAME, TEMP, PYTHON*, ...),
                                         alone or piped as plain text; every other name is refused
    $env:PYTHONPATH = "."                an assignment of a few harmless names (PYTHONPATH inside the project, PYTHONUTF8, ...)
    $x = "1+1","2*3"; $x | python calc.py   a variable that holds only quoted text, used only as piped plain text or after echo
    .python\\python.exe -c "import calc; print(calc.add(1, 2))"   inline code, only with a Python inside the project and no
                                         extra arguments. The code is parsed: statements that compute and print, imports only of
                                         a few pure standard-library modules or the project's own modules, no open, eval, exec,
                                         getattr, os, sys, dunder names, or strings that look like paths outside the project

Still refused: a file read piped in (`Get-Content f | ...`), `$(...)`, `$x.Method()`, a variable that holds anything but
quoted text, redirects to files, two pipes, `python -c` with a Python from the PATH, and every quoting trick.
"""

from __future__ import annotations

import ast
import os
import re
import sys
from pathlib import Path
from typing import Callable

MAX_LEN = 600
# A standard-library module wins over a project file of the same name (runpy is frozen, for one): never "the project's".
_STDLIB = frozenset(getattr(sys, "stdlib_module_names", ())) | frozenset(sys.builtin_module_names)
_PLAIN = re.compile(r"[A-Za-z0-9_.=:/\\+*-]+")  # an unquoted token: no pipes, redirects, &, ;, $, %, backticks, braces, and no , or @ (PowerShell splits on a comma and splats @name)
_QUOTED = re.compile(r"""(?:'[A-Za-z0-9_ .,+*/\\()=:<>-]*'|"[A-Za-z0-9_ .,+*/\\()=:<>-]*")""")  # plain text in quotes
_TOKEN = re.compile(r"""'[^']*'|"[^"]*"|[^ '"]+""")
_CD_WORDS = {"cd", "set-location", "sl", "chdir"}
_INTERPRETERS = {"python", "python3", "py", "python.exe", "python3.exe", "py.exe"}
_PY_FLAG = re.compile(r"-[uBsSEqO]+")  # harmless interpreter flags
_SCRIPT_FLAG = re.compile(r"--?[A-Za-z][A-Za-z0-9_-]*(=[A-Za-z0-9_.,/\\+@*-]*)?")  # the script's own options
_NUMBER = re.compile(r"-?\d+(\.\d+)?")
_PYTEST_FLAGS = re.compile(
    r"-v+|-q+|-x|-s|-l|-ra|-rA|--lf|--ff|--nf|--co|--collect-only|--no-header|--disable-warnings|--tb=(short|long|line|no|auto|native)"
    r"|--maxfail=\d{1,4}|--durations=\d{1,3}|--capture=(no|fd|sys)|--showlocals|--strict-markers|--color=(yes|no|auto)")
_PYTEST_VALUE_FLAGS = {"-k", "-m"}  # followed by an expression made of plain words
_UNITTEST_FLAGS = re.compile(r"-v|-q|-b|-f|-c|--verbose|--quiet|--buffer|--failfast|--locals")
_UNITTEST_PATH_FLAGS = {"-s", "-t"}  # discover: start directory, top-level directory
_UNITTEST_VALUE_FLAGS = {"-p", "-k"}  # discover: file pattern; test name pattern
_EXPR = re.compile(r"[A-Za-z0-9_.*-]{1,60}")
_DOTTED = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*")
_DRIVE_RELATIVE = re.compile(r"^[A-Za-z]:(?![\\/])")
_DRIVE_ABSOLUTE = re.compile(r"^[A-Za-z]:[\\/]")
_PATHISH = re.compile(r"[\\/:]|^\.|~")
_MERGE = re.compile(r"(.*?) +2>&1$")  # a trailing "send errors to the same output"
_SHOW = re.compile(r"(.*?) *\| *(?:Select-Object|select) +-(?:First|Last) +\d{1,4}$", re.I)


class _Where:
    """The project folder (nothing may leave it) and the folder relative paths start from (the project folder, or the
    folder a `cd` earlier in the chain moved into)."""

    def __init__(self, root: Path, cwd: Path | None = None) -> None:
        self.root = root.resolve()
        self.cwd = cwd or self.root

    def inside(self, token: str, node_ok: bool = False) -> Path | None:
        """The resolved path for `token` when it stays inside the project folder, else None. A colon is allowed only as
        a leading drive letter (then the path must be absolute) or, with `node_ok`, as the `::` of a pytest node id."""
        if node_ok:
            token = token.split("::", 1)[0]
        if not token or token.startswith("~") or "%" in token or _DRIVE_RELATIVE.match(token):
            return None
        rest = token[2:] if _DRIVE_ABSOLUTE.match(token) else token
        if ":" in rest:
            return None
        try:
            p = Path(token)
            if not p.is_absolute():
                p = self.cwd / p
            p = p.resolve()
            p.relative_to(self.root)
            return p
        except (OSError, ValueError, RuntimeError):
            return None


def _tokens(text: str) -> list[str] | None:
    """Split on spaces, keeping a quoted piece whole. None when a quote is not closed or touches other text, or when
    a piece holds anything outside the plain sets."""
    out: list[str] = []
    pos = 0
    while pos < len(text):
        if text[pos] == " ":
            pos += 1
            continue
        m = _TOKEN.match(text, pos)
        if m is None or (m.end() < len(text) and text[m.end()] != " "):
            return None
        tok = m.group(0)
        if tok[0] in "'\"":
            if not _QUOTED.fullmatch(tok):
                return None
            if tok[0] == '"' and "\\" in tok and os.name != "nt":
                return None  # sh reads \" inside double quotes as a quote, not the end of the string
        elif not _PLAIN.fullmatch(tok):
            return None
        out.append(tok)
        pos = m.end()
    return out


def _split_chain(text: str) -> list[str] | None:
    """The parts of `a; b && c`, split outside quotes. None for an empty part or a lone `&` (PowerShell's call operator
    is allowed only at the start of a part)."""
    parts, cur, quote, i = [], [], "", 0
    while i < len(text):
        c = text[i]
        if quote:
            quote = "" if c == quote else quote
            cur.append(c)
        elif c in "'\"":
            quote = c
            cur.append(c)
        elif c == ";":
            parts.append("".join(cur))
            cur = []
        elif text.startswith("&&", i):
            parts.append("".join(cur))
            cur = []
            i += 1
        else:
            cur.append(c)
        i += 1
    parts.append("".join(cur))
    parts = [p.strip() for p in parts]
    return None if any(not p for p in parts) else parts


def _split_pipe(part: str) -> tuple[str, str] | None:
    """`left | right` split at the one `|` outside quotes; None when there is no `|`, more than one, or an empty side."""
    quote, at = "", []
    for i, c in enumerate(part):
        if quote:
            quote = "" if c == quote else quote
        elif c in "'\"":
            quote = c
        elif c == "|":
            at.append(i)
    if len(at) != 1:
        return None
    left, right = part[:at[0]].strip(), part[at[0] + 1:].strip()
    return (left, right) if left and right else None


_ECHO = {"echo", "write-output"}
_ECHO_WORD = re.compile(r"[A-Za-z0-9_.+*/=:][A-Za-z0-9_.+*/=:-]*")  # a bare word echo prints as text (never a -flag)


_VAR = re.compile(r"\$([A-Za-z][A-Za-z0-9_]{0,20})")
_ENV = re.compile(r"\$env:([A-Za-z_][A-Za-z0-9_]{0,40})", re.I)
# Names PowerShell sets or reads itself: never a variable the task may define.
_RESERVED_VARS = frozenset({
    "args", "input", "error", "home", "host", "pid", "pwd", "pshome", "psversiontable", "profile", "null", "true", "false",
    "matches", "foreach", "switch", "this", "shellid", "stacktrace", "lastexitcode", "myinvocation", "pscmdlet", "psitem",
    "env", "executioncontext", "psboundparameters", "pscommandpath", "psscriptroot", "psculture", "psuiculture", "sender",
    "event", "eventargs", "_", "nestedpromptlevel", "maximumhistorycount", "ofs", "console", "iscoreclr", "islinux", "ismacos",
    "iswindows", "psedition", "psemailserver", "pssessionoption", "psstyle", "psnativecommandargumentpassing"})
# Environment variables a read may name (an allowlist: a secret has many spellings, so a denylist of them cannot work).
_ENV_READ = frozenset({"computername", "username", "os", "processor_architecture", "number_of_processors", "temp", "tmp",
                       "pythonpath", "pythonutf8", "pythonioencoding", "pythondontwritebytecode", "pythonunbuffered",
                       "pythonhashseed", "pythonwarnings"})
# Environment names a task may set: none of them changes which program starts or reaches outside the project.
_ENV_PATHS = {"pythonpath"}  # the value must be a folder inside the project
_ENV_TEXT = {"pythonutf8", "pythonioencoding", "pythondontwritebytecode", "pythonunbuffered", "pythonhashseed", "pythonwarnings"}
_ENV_VALUE = re.compile(r"[A-Za-z0-9_.-]{1,30}")
_LIST_ITEM = re.compile(r"""(?:'[A-Za-z0-9_ .,+*/\\()=:<>-]*'|"[A-Za-z0-9_ .,+*/\\()=:<>-]*"|-?\d+(?:\.\d+)?)""")


def _split_commas(text: str) -> list[str] | None:
    """`a, b, c` split at commas outside quotes; None for an empty item or an unclosed quote."""
    out, cur, quote = [], [], ""
    for c in text:
        if quote:
            quote = "" if c == quote else quote
            cur.append(c)
        elif c in "'\"":
            quote = c
            cur.append(c)
        elif c == ",":
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(c)
    out.append("".join(cur).strip())
    return None if quote or any(not x for x in out) else out


def _text_list(text: str) -> bool:
    """Quoted text or numbers only: `"a"`, `"a","b"`, `1, 2`, `@("a","b")`. PowerShell only (sh does not read these)."""
    if os.name != "nt":
        return False
    text = text.strip()
    if text.startswith("@(") and text.endswith(")"):
        text = text[2:-1].strip()
    items = _split_commas(text)
    return bool(items) and len(items) <= 50 and all(_LIST_ITEM.fullmatch(x) for x in items)


def _env_read_ok(text: str) -> bool:
    m = _ENV.fullmatch(text.strip())
    return bool(m) and m.group(1).lower() in _ENV_READ


def _known_var(text: str, known) -> bool:
    m = _VAR.fullmatch(text.strip())
    return bool(m) and m.group(1).lower() in known


def _assignment(part: str, where: "_Where", known: set) -> bool | None:
    """`$env:NAME = value` or `$name = "text"`. True when allowed (a variable is added to `known`), False when it is an
    assignment that is not, None when the part is not an assignment at all."""
    m = re.fullmatch(r"\$(env:)?([A-Za-z_][A-Za-z0-9_]{0,40}) *= *(.+)", part, re.I)
    if m is None:
        return None
    if os.name != "nt":
        return False
    is_env, name, value = bool(m.group(1)), m.group(2).lower(), m.group(3).strip()
    if is_env:
        tokens = _tokens(value)
        if not tokens or len(tokens) != 1:
            return False
        body = tokens[0][1:-1] if tokens[0][0] in "'\"" else tokens[0]
        if name in _ENV_PATHS:
            folder = where.inside(body) if body else None
            return folder is not None and folder.is_dir()
        return name in _ENV_TEXT and bool(_ENV_VALUE.fullmatch(body))
    if name in _RESERVED_VARS or name.endswith("preference") or not _text_list(value):
        return False
    known.add(name)
    return True


_DOLLAR_WORD = re.compile(r"(?<![^ ])\$[A-Za-z_][A-Za-z0-9_:]*(?![^ ])")


def _echo_with_vars(text: str, known) -> str | None:
    """`echo $env:NAME "text" $x`: each `$word` must be a safe `$env:` read or a variable the chain set to quoted text; it
    is then replaced by a plain word. None when `text` is not an echo / Write-Output, has no `$`, or has a bad one."""
    words = text.split(None, 1)
    if os.name != "nt" or len(words) != 2 or words[0].lower() not in _ECHO or "$" not in text:
        return None
    bad = []

    def swap(m):
        w = m.group(0)
        if not (_env_read_ok(w) or _known_var(w, known)):
            bad.append(w)
        return "x"
    out = _DOLLAR_WORD.sub(swap, text)
    return None if bad or "$" in out else out


def _literal_ok(left: str, known=frozenset()) -> bool:
    """Plain text only: one quoted string, a comma list of them, `$env:NAME`, a variable the chain set to quoted text, or
    echo / Write-Output of quoted strings, bare words and those two. A bare word at the start of a pipeline would be run
    as a command, so it is never accepted on its own."""
    if os.name == "nt" and (_text_list(left) or _env_read_ok(left) or _known_var(left, known)):
        return True
    left = _echo_with_vars(left, known) or left
    tokens = _tokens(left)
    if not tokens:
        return False
    if len(tokens) == 1:  # PowerShell prints a lone string; sh would run it as a program, so sh needs echo
        return tokens[0][0] in "'\"" and os.name == "nt"
    if tokens[0].lower() not in _ECHO:
        return False
    return all(t[0] in "'\"" or _ECHO_WORD.fullmatch(t) for t in tokens[1:])


_DELETE = {"remove-item", "rm", "del", "erase", "ri"}
_DELETE_FLAGS = {"-force", "-f"}
_DELETE_PATH_FLAGS = {"-path", "-literalpath"}


_MKDIR = frozenset({"mkdir", "md"})
_MKDIR_FLAGS = frozenset({"-p", "-force", "-f"})


def _mkdir_ok(tokens: list[str], where: _Where) -> bool:
    """`mkdir <folder>` (or md; -p and -Force are accepted) for one new folder inside the project (build 40). A folder
    only holds files: nothing runs by itself because it exists. No wildcards, no link on the way, nothing hidden or
    protected, no file of that name, and the folder must be below the project root, not the root itself."""
    from .protect import is_protected_path
    if tokens[0].lower() not in _MKDIR:
        return False
    target = None
    for tok in tokens[1:]:
        if tok.lower() in _MKDIR_FLAGS:
            continue
        if tok.startswith("-") or target is not None:
            return False
        target = tok[1:-1] if tok[0] in "'\"" and len(tok) > 2 and tok[-1] == tok[0] else tok
    if not target or any(c in target for c in "*?[]<>|"):
        return False
    p = where.inside(target)
    if p is None or p == where.root or p.is_file():
        return False
    if any(part.startswith(".") for part in p.relative_to(where.root).parts):
        return False  # hidden and tool-config folders (.git, .vscode, .trigami) are not created by a plain mkdir
    try:
        from .sandbox import is_reparse_point
        probe = p
        while probe != where.root and not probe.exists():
            probe = probe.parent
        if probe != where.root and (is_reparse_point(probe) or probe.is_symlink()):
            return False
    except OSError:
        return False
    return not is_protected_path(p, where.root)


def _delete_ok(tokens: list[str], where: _Where, own_file: Callable[[Path], bool] | None) -> bool:
    """`Remove-Item <file>` (or rm, del, erase, ri; -Force, -Path, -LiteralPath) of exactly one file inside the project
    that this task made itself. No wildcards, no folders, no links, nothing other programs run by themselves."""
    from .protect import is_protected_path
    if own_file is None or tokens[0].lower() not in _DELETE:
        return False
    target = None
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        low = tok.lower()
        i += 1
        if low in _DELETE_FLAGS:
            continue
        if low in _DELETE_PATH_FLAGS:
            if i >= len(tokens):
                return False
            tok = tokens[i]
            i += 1
        elif tok.startswith("-"):
            return False
        if target is not None:
            return False
        target = tok[1:-1] if tok[0] in "'\"" else tok
    if not target or any(c in target for c in "*?[]"):
        return False
    p = where.inside(target)
    if p is None or not p.is_file() or p == where.root:
        return False
    try:
        from .sandbox import is_reparse_point
        if is_reparse_point(where.cwd / target) or Path(where.cwd / target).is_symlink():
            return False
    except OSError:
        return False
    if is_protected_path(p, where.root):
        return False
    try:
        return bool(own_file(p))
    except Exception:
        return False


_DOTNET = {"dotnet", "dotnet.exe"}
_NPM = {"npm", "npm.cmd"}
_DOTNET_FLAGS = {"--no-restore", "--nologo", "--no-build"}
_DOTNET_VALUES = {"-c": {"debug", "release"}, "--configuration": {"debug", "release"},
                  "-v": {"q", "quiet", "m", "minimal", "n", "normal"}, "--verbosity": {"q", "quiet", "m", "minimal", "n", "normal"}}
_DOTNET_PROJECT = (".csproj", ".sln", ".slnx", ".fsproj", ".vbproj")


def _build_tool_ok(tokens: list[str], where: _Where) -> bool:
    """Build 36: the project's own .NET or npm build and tests. `dotnet build|test [project file or folder inside the
    project] [-c Debug|Release] [-v q|m|n] [--no-restore] [--nologo] [--no-build]`, and `npm test`, `npm run build`,
    `npm run test` (npm or npm.cmd). These run the project's own build scripts, like `python script.py` runs its code;
    restoring packages (network), `dotnet add`, `dotnet tool`, `npm install` and `npx` still ask."""
    name = tokens[0].lower()
    if name in _NPM:
        return [t.lower() for t in tokens[1:]] in (["test"], ["run", "build"], ["run", "test"])
    if name not in _DOTNET or len(tokens) < 2 or tokens[1].lower() not in ("build", "test"):
        return False
    target = None
    i = 2
    while i < len(tokens):
        tok, low = tokens[i], tokens[i].lower()
        i += 1
        if low in _DOTNET_FLAGS and not (low == "--no-build" and tokens[1].lower() != "test"):
            continue
        if low in _DOTNET_VALUES:
            if i >= len(tokens) or tokens[i].lower() not in _DOTNET_VALUES[low]:
                return False
            i += 1
            continue
        if tok.startswith("-") or tok[0] in "'\"" or target is not None:
            return False
        p = where.inside(tok)
        if p is None or not (p.is_dir() or (p.is_file() and p.suffix.lower() in _DOTNET_PROJECT)):
            return False
        target = p
    return True


def is_project_command(cmd: object, root: Path, allowlisted: Callable[[str], bool] | None = None,
                       own_file: Callable[[Path], bool] | None = None) -> bool:
    """True when `cmd` only runs the project's own files or tests (or allowlisted reads), with every path inside `root`.
    `allowlisted(part)` says whether one part on its own is a read the shell allowlist allows. `own_file(path)` says
    whether this task made that file (build 36: such a file may be deleted)."""
    if not isinstance(cmd, str) or not cmd.strip() or len(cmd) > MAX_LEN:
        return False
    if not cmd.isascii() or any(ord(c) < 32 or ord(c) == 127 for c in cmd):  # printable ASCII only: one reading for us and PowerShell
        return False
    text = cmd.strip()
    m = _SHOW.fullmatch(text)
    if m:
        text = m.group(1)
    parts = _split_chain(text)
    if not parts:
        return False
    where = _Where(root)
    known: set[str] = set()  # variables this chain set to quoted text (build 37)
    for part in parts:
        mm = _MERGE.fullmatch(part)
        if mm:
            part = mm.group(1).strip()
        piped = _split_pipe(part)
        if piped is not None:  # build 36: plain text piped into the project's own program
            left, right = piped
            call = right.startswith("& ")
            tokens = _tokens(right[2:] if call else right)
            if not (_literal_ok(left, known) and tokens and _run_ok(tokens, where, call)):
                return False
            continue
        if "$" in part:  # build 37: `$env:NAME`, an assignment of plain text, `echo $env:NAME`; nothing else may hold a `$`
            assigned = _assignment(part, where, known) if part.startswith("$") else None
            if assigned is not None:
                if not assigned:
                    return False
            elif not _literal_ok(part, known):
                return False
            continue
        inline = _inline_code_ok(part, where)  # build 37: python -c "<code>" with the project's own Python
        if inline is not None:
            if not inline:
                return False
            continue
        call = part.startswith("& ")  # PowerShell's call operator: the program may then be quoted
        tokens = _tokens(part[2:] if call else part)
        if not tokens:
            return False
        if not call and _delete_ok(tokens, where, own_file):
            continue
        if not call and _build_tool_ok(tokens, where):
            continue
        if not call and _mkdir_ok(tokens, where):
            continue
        if not call and tokens[0].lower() in _CD_WORDS:
            if len(tokens) != 2 or tokens[1][0] in "'\"":
                return False
            folder = where.inside(tokens[1])
            if folder is None or not folder.is_dir():
                return False
            where = _Where(root, folder)
            continue
        if _run_ok(tokens, where, call):
            continue
        if allowlisted is not None and not mm and not call and where.cwd == where.root and allowlisted(part):
            continue
        return False
    return True  # a chain of cd parts alone only moves within the project


_INLINE = re.compile(r"""(?:&\s+)?(?P<prog>"[^"]*"|'[^']*'|\S+)\s+(?P<flags>(?:-[uBsSEqO]+\s+)*)-c\s+(?:"(?P<dq>[^"]*)"|'(?P<sq>[^']*)')""")
_CODE_CHARS = re.compile(r"[A-Za-z0-9_ .,;:+*/()\[\]{}=<>!&|^@#-]*")
_CODE_PATHS = re.compile(r"""\.\.|\b[A-Za-z]:\s*[/\\]|\\|(^|['"(,=\[])\s*/|~""")
# What inline code may import: a few pure standard-library modules (nothing that opens a file, a socket or a program),
# and the project's own modules (their code is the project's own and runs like `python script.py` does).
_PURE_MODULES = frozenset({"math", "json", "re", "decimal", "fractions", "itertools", "collections", "statistics", "datetime"})
# Statements and expressions an inline snippet may use. No def, class, lambda, while, try, with, raise, del, global, await
# or yield: a snippet computes and prints; anything longer is a file.
_CODE_NODES = tuple(getattr(ast, n) for n in (
    "Module", "Expr", "Assign", "AugAssign", "AnnAssign", "If", "For", "Pass", "Break", "Continue", "Import", "ImportFrom", "alias",
    "Constant", "Name", "Load", "Store", "BinOp", "UnaryOp", "BoolOp", "Compare", "Call", "keyword", "Attribute", "Subscript", "Slice",
    "List", "Tuple", "Dict", "Set", "ListComp", "SetComp", "DictComp", "GeneratorExp", "comprehension", "IfExp", "JoinedStr",
    "FormattedValue", "Starred", "Add", "Sub", "Mult", "Div", "FloorDiv", "Mod", "Pow", "USub", "UAdd", "Not", "And", "Or", "Eq", "NotEq",
    "Lt", "LtE", "Gt", "GtE", "In", "NotIn", "Is", "IsNot", "BitAnd", "BitOr", "BitXor", "Invert", "LShift", "RShift", "MatMult") if hasattr(ast, n))
# Builtin names and attribute names that open a file or program, reach into the interpreter, or build code from text.
_CODE_BAD_NAMES = frozenset({
    "open", "eval", "exec", "compile", "getattr", "setattr", "delattr", "hasattr", "vars", "dir", "globals", "locals", "input",
    "breakpoint", "help", "exit", "quit", "memoryview", "type", "object", "super", "classmethod", "staticmethod", "property",
    "id", "os", "sys", "nt", "posix", "_winapi", "subprocess", "builtins", "format", "format_map", "system", "popen", "environ",
    "getenv", "putenv", "startfile", "spawn", "execv", "remove", "unlink", "rmdir", "rename", "replace", "truncate", "write",
    "writelines", "write_text", "write_bytes", "touch", "mkdir", "makedirs", "chdir", "kill", "read_text", "read_bytes"})


def _inline_code_safe(code: str, cwd: Path) -> bool:
    """The code is plain computing: parsed as Python, built only from the node types in `_CODE_NODES`, with no name or
    attribute that starts with an underscore (no dunder tricks) or is in `_CODE_BAD_NAMES`, and every import either one of
    `_PURE_MODULES` (no `import *`, no dots) or a module of the project; a name taken from a pure module may not be another
    module (so `re.sys` or `from json import decoder` does not lead out). A name denylist alone cannot work against a
    language with aliases and string building, which is why the code itself is parsed."""
    try:
        tree = ast.parse(code, mode="exec")
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    nodes = list(ast.walk(tree))
    if len(nodes) > 300:
        return False
    pure: dict[str, object] = {}  # local name -> the standard-library module it stands for
    for node in nodes:
        if not isinstance(node, _CODE_NODES):
            return False
        if isinstance(node, ast.Name) and (node.id.startswith("_") or node.id in _CODE_BAD_NAMES):
            return False
        if isinstance(node, ast.Attribute) and (node.attr.startswith("_") or node.attr in _CODE_BAD_NAMES):
            return False
        if isinstance(node, ast.keyword) and (node.arg is None or node.arg.startswith("_")):
            return False
        if isinstance(node, ast.alias) and node.asname and (node.asname.startswith("_") or node.asname in _CODE_BAD_NAMES):
            return False
        if isinstance(node, ast.Import):
            for a in node.names:
                if "." in a.name or not _module_name_ok(a.name, cwd):
                    return False
                if a.name in _PURE_MODULES:
                    pure[a.asname or a.name] = a.name
        elif isinstance(node, ast.ImportFrom):
            if node.level or not node.module or "." in node.module or not _module_name_ok(node.module, cwd):
                return False
            for a in node.names:
                if a.name == "*" or a.name.startswith("_") or a.name in _CODE_BAD_NAMES:
                    return False
                if node.module in _PURE_MODULES and not _plain_member(node.module, a.name):
                    return False
    for node in nodes:  # `alias.attr` on a pure module must be a function, class or constant, never another module
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in pure:
            if not _plain_member(pure[node.value.id], node.attr):
                return False
    return True


def _module_name_ok(name: str, cwd: Path) -> bool:
    if name in _PURE_MODULES:
        return True
    return name not in _STDLIB and bool(_DOTTED.fullmatch(name)) and _module_in_project(name, cwd)


def _plain_member(module: str, attr: str) -> bool:
    """`module.attr` exists and is not itself a module (checked on the real standard-library module, which is only imported)."""
    import importlib
    try:
        return not isinstance(getattr(importlib.import_module(module), attr), type(sys))
    except (ImportError, AttributeError):
        return False


def _inline_code_ok(part: str, where: _Where) -> bool | None:
    """`<project python> [-u ...] -c "<code>"`: None when the part is not shaped like that, else whether it is allowed.
    Windows PowerShell only. The interpreter must be a python inside the project (a bare `python` could be any program on
    the PATH); the code is one quoted string with no quote of its own other than the other kind, no `$`, backtick or `%`,
    no path that leaves the project, and none of the names in `_CODE_NAMES`."""
    m = _INLINE.fullmatch(part)
    if m is None:
        return None
    if os.name != "nt":
        return False
    prog = m.group("prog")
    if prog[0] in "'\"":
        if not part.startswith("&"):
            return False
        prog = prog[1:-1]
    name = prog.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if not _PATHISH.search(prog) or name not in _INTERPRETERS or where.inside(prog) is None:
        return False
    code = m.group("dq") if m.group("dq") is not None else m.group("sq")
    if not code.strip() or len(code) > 400 or (m.group("sq") is not None and '"' in code):  # PowerShell 5 drops a " in a native argument
        return False
    if not _CODE_CHARS.fullmatch(code.replace("'", "").replace('"', "")):
        return False
    return not _CODE_PATHS.search(code) and _inline_code_safe(code, where.cwd)


def _run_ok(tokens: list[str], where: _Where, call: bool = False) -> bool:
    """One part that runs the project's own Python file, module or tests. After the call operator the program may be
    quoted (a path with a space in it); then it must be a path to a python inside the project."""
    if call and tokens[0][0] in "'\"":
        inner = tokens[0][1:-1]
        if not inner or not _PATHISH.search(inner):
            return False
        tokens = [inner, *tokens[1:]]
    prog, rest = tokens[0], tokens[1:]
    if prog[:1] in "'\"":
        return False
    name = prog.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if _PATHISH.search(prog):  # a program given by path must be a python inside the project
        if where.inside(prog) is None or name not in _INTERPRETERS:
            return False
    elif name in ("pytest", "pytest.exe"):
        return _pytest_args_ok(rest, where)
    elif name not in _INTERPRETERS:
        return False
    i = 0
    while i < len(rest) and _PY_FLAG.fullmatch(rest[i]):
        i += 1
    rest = rest[i:]
    if not rest:
        return False
    if rest in (["--version"], ["-V"]):
        return True
    if rest[0] == "-m":
        if len(rest) < 2:
            return False
        if rest[1] == "pytest":
            return _pytest_args_ok(rest[2:], where)
        if rest[1] == "unittest":
            return _unittest_args_ok(rest[2:], where)
        # any other module only when it is the project's own (a .py file or a package folder in the chain's folder)
        top = rest[1].split(".")[0]
        if _DOTTED.fullmatch(rest[1]) and top not in _STDLIB and _module_in_project(rest[1], where.cwd):
            return _script_args_ok(rest[2:], where)
        return False
    if rest[0].startswith("-") or rest[0][0] in "'\"":  # -c, a glued -munittest, -W ..., a quoted program text
        return False
    script = where.inside(rest[0])
    if script is None or script.suffix.lower() != ".py" or not script.is_file():
        return False
    return _script_args_ok(rest[1:], where)


def _module_in_project(name: str, cwd: Path) -> bool:
    """`pkg.mod` or `mod` names a .py file or a package folder (with __init__.py or __main__.py) under `cwd`."""
    p = cwd.joinpath(*name.split("."))
    try:
        if p.with_suffix(".py").is_file():
            p.with_suffix(".py").resolve().relative_to(cwd.resolve())
            return True
        if p.is_dir() and ((p / "__init__.py").is_file() or (p / "__main__.py").is_file()):
            p.resolve().relative_to(cwd.resolve())
            return True
    except (OSError, ValueError, RuntimeError):
        return False
    return False


def _script_args_ok(args: list[str], where: _Where) -> bool:
    """The script is the project's own code; its arguments only have to stay inside the project when they are paths."""
    for tok in args:
        if tok[0] in "'\"":  # plain text in quotes, such as an expression: a path only if it names one outside
            body = tok[1:-1].strip()
            if re.search(r"(^|[\\/])\.\.([\\/]|$)|^[A-Za-z]:|^\.[\\/]|^\\\\|^/", body) and where.inside(body) is None:
                return False
            continue
        if _NUMBER.fullmatch(tok):
            continue
        if tok.startswith("-"):
            if not _SCRIPT_FLAG.fullmatch(tok):
                return False
            value = tok.split("=", 1)[1] if "=" in tok else ""
            if value and _PATHISH.search(value) and where.inside(value) is None:
                return False
        elif _PATHISH.search(tok) and where.inside(tok) is None:
            return False
    return True


def _pytest_args_ok(args: list[str], where: _Where) -> bool:
    i = 0
    while i < len(args):
        tok = args[i]
        i += 1
        if tok[0] in "'\"":
            return False
        if tok in _PYTEST_VALUE_FLAGS:
            if i >= len(args) or not _EXPR.fullmatch(args[i]):
                return False
            i += 1
        elif tok.startswith("-"):
            if not _PYTEST_FLAGS.fullmatch(tok):
                return False
        elif where.inside(tok, node_ok=True) is None:  # a test file, folder or node id inside the project
            return False
    return True


def _unittest_args_ok(args: list[str], where: _Where) -> bool:
    i = 0
    while i < len(args):
        tok = args[i]
        i += 1
        if tok[0] in "'\"":
            return False
        if tok == "discover":
            continue
        if tok in _UNITTEST_PATH_FLAGS:
            if i >= len(args) or where.inside(args[i]) is None:
                return False
            i += 1
        elif tok in _UNITTEST_VALUE_FLAGS:
            if i >= len(args) or not _EXPR.fullmatch(args[i]):
                return False
            i += 1
        elif tok.startswith("-"):
            if not _UNITTEST_FLAGS.fullmatch(tok):
                return False
        elif _DOTTED.fullmatch(tok):
            # a dotted test name: its first part must be the project's own module or package, not a library
            if not _dotted_in_project(tok, where.cwd):
                return False
        else:  # a test file or folder written as a path
            p = where.inside(tok)
            if p is None or not (p.suffix.lower() == ".py" or p.is_dir()):
                return False
    return True


def _dotted_in_project(name: str, cwd: Path) -> bool:
    """`pkg.module.Class.test`: the leading parts must be folders or a .py file of the project (at most two parts after
    the module may be left over: a class and a method), so a project module that happens to import `os` cannot be used
    to reach `tests.os.abort`."""
    parts = name.split(".")
    folder = cwd
    for i, part in enumerate(parts):
        if (folder / part).is_dir():
            folder = folder / part
            continue
        if (folder / (part + ".py")).is_file():
            return len(parts) - i - 1 <= 2
        return False
    return True  # a folder (package) only
