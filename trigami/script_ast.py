"""Allowlist check for a Python script the model ran (used by wisdom_learn.script_is_clean). Pure: text in, verdict out.

A script is judged clean only when its syntax tree uses nothing outside a small safe set: a few stdlib modules, a few builtins, no
dynamic lookup, no name that starts with an underscore, and `open` only for reading a relative path written as a string literal. Anything else is not clean.
The point is that the script can compute and print, and cannot start a program, reach the network or a remote path, write a file
(including itself) or load code by a name built at run time."""
from __future__ import annotations

import ast

# imports a script may use (top-level names). Everything else is not clean, unless it is a checked sibling file.
ALLOWED_MODULES = frozenset("""math json re collections itertools functools datetime csv string textwrap decimal fractions statistics
dataclasses enum copy random time abc heapq bisect unittest argparse sys""".split())
_SYS_OK = frozenset({"argv", "stdin", "stdout", "stderr", "exit"})
_DUNDER_ATTR_OK = frozenset({"__init__", "__post_init__"})  # super().__init__(...) and dataclass hooks
_BAD_NAMES = frozenset("""eval exec compile __import__ getattr setattr delattr vars globals locals dir breakpoint input help
get_type_hints ForwardRef singledispatch singledispatchmethod FileType loadTestsFromName loadTestsFromNames discover mock
open_connection fromfile_prefix_chars Formatter TestProgram operator attrgetter methodcaller itemgetter update_wrapper wraps
Action""".split())
_BAD_ATTRS = frozenset("""get_type_hints ForwardRef singledispatch singledispatchmethod FileType loadTestsFromName loadTestsFromNames discover mock
TestProgram system popen eval exec Formatter get_field get_value gi_frame gi_code cr_frame cr_code ag_frame ag_code f_back f_builtins
f_globals f_locals f_code f_trace tb_frame tb_next operator attrgetter methodcaller itemgetter update_wrapper wraps Action""".split())  # method names that load code or run things (re.compile and the like are fine)
_BAD_KEYWORDS = frozenset({"module", "argv", "testLoader", "fromfile_prefix_chars", "namespace"})
# The only dunder methods a class may define: none of them looks up or sets attributes by a computed name.
_DUNDER_DEFS_OK = frozenset("__init__ __post_init__ __repr__ __str__ __eq__ __lt__ __hash__ __len__ __iter__".split())
# Builtins a script may read without binding them. Any other name that is read but never bound in the file is not clean (a name can
# only come from somewhere the check cannot see, such as globals merged in at run time). Not here: type (builds a class from a dict of
# any dunders), hasattr (runs a getter by a computed name), id, exit, quit and everything in _BAD_NAMES.
_SAFE_BUILTINS = frozenset("""print len range int float complex str bool bytes bytearray list dict set frozenset tuple abs min max sum
sorted reversed enumerate zip map filter any all round divmod pow isinstance issubclass hash repr format chr ord hex oct bin iter next
super object property staticmethod classmethod slice callable open NotImplemented Ellipsis __name__
BaseException Exception ArithmeticError AssertionError AttributeError EOFError FileNotFoundError IndexError KeyError LookupError
NotImplementedError OSError OverflowError RuntimeError StopIteration TypeError UnicodeDecodeError UnicodeEncodeError ValueError
ZeroDivisionError IOError PermissionError IsADirectoryError""".split())
_OPEN_MODES = frozenset("rtb")
_MAIN_KEYWORDS = frozenset({"verbosity", "exit", "failfast", "buffer", "catchbreak", "warnings", "tb_locals"})
_MAX_NODES = 60_000
_LEAKS: frozenset | None = None


def _import_allowed() -> None:
    """Import every allowed module and all its submodules (never a __main__ or a test package), so module_leaks sees them all:
    a script can import any of them, whether or not this process happened to load them."""
    import importlib
    import pkgutil
    todo = sorted(ALLOWED_MODULES)
    while todo:
        name = todo.pop()
        try:
            mod = importlib.import_module(name)
        except Exception:
            continue
        for info in pkgutil.iter_modules(getattr(mod, "__path__", None) or []):
            if info.name not in ("__main__", "test", "tests"):
                todo.append(f"{name}.{info.name}")


def module_leaks() -> frozenset:
    """Attribute names under which an allowed module (or one of its submodules) holds ANOTHER module that is not allowed, such as
    `collections._sys`, `argparse._os`, `fractions.operator` or `json.codecs`. A script could reach os or sys through them, so those
    names are never clean. Worked out once from the real modules on this PC, after importing every allowed module and submodule."""
    global _LEAKS
    if _LEAKS is None:
        import sys as _s
        import types
        _import_allowed()
        leaks = set()
        for name, mod in list(_s.modules.items()):
            if not isinstance(mod, types.ModuleType) or name.split(".")[0] not in ALLOWED_MODULES:
                continue
            for attr, val in list(vars(mod).items()):
                if isinstance(val, types.ModuleType) and val.__name__.split(".")[0] not in (ALLOWED_MODULES - {"sys"}):
                    leaks.add(attr)  # sys is allowed only as the name `sys` with a few attributes, never reached through another module
        _LEAKS = frozenset(leaks)
    return _LEAKS


def _private(name: object) -> bool:
    """A name that starts with an underscore. Private names are never clean (unittest's _get_module_from_name, random._os ...), on
    any object, `self` included: an unbound call (`A.f(obj)`) passes any object in as `self`. Kept: `__name__` (the main guard), the
    attributes `__init__` and `__post_init__`, and a bare `_` as a throwaway variable (it can only be the script's own local)."""
    return isinstance(name, str) and name.startswith("_") and name != "_"


def literal_read_path_ok(path: object) -> bool:
    """A string that can only name a file below the current folder: no drive or stream (:), no leading slash, no .., no ~ or
    wildcard, no character that is not plain."""
    if not isinstance(path, str) or not path or len(path) > 260:
        return False
    if path[0] in "/" + chr(92) or path[0] == "~" or any(ch in path for ch in ':*?"<>|' + chr(0)):
        return False
    parts = path.replace(chr(92), "/").split("/")
    return all(p not in ("..", "") for p in parts)


def _open_ok(call: ast.Call, root=None) -> bool:
    if call.keywords and any(k.arg is None for k in call.keywords):
        return False
    if not call.args or len(call.args) > 2:
        return False
    p = call.args[0]
    if not (isinstance(p, ast.Constant) and literal_read_path_ok(p.value)):
        return False
    if root is not None:  # the shell runs in the workspace root: the file must still be inside it after links and junctions are followed
        try:
            (root / p.value).resolve().relative_to(root)
        except (OSError, ValueError, RuntimeError):
            return False
    mode = call.args[1] if len(call.args) == 2 else next((k.value for k in call.keywords if k.arg == "mode"), None)
    if mode is not None and not (isinstance(mode, ast.Constant) and isinstance(mode.value, str) and mode.value
                                 and set(mode.value) <= _OPEN_MODES):
        return False
    for k in call.keywords:
        if k.arg not in ("mode", "encoding", "errors", "newline") or (k.arg != "mode" and not isinstance(k.value, ast.Constant)):
            return False
    return True


def _names_bound(nodes: list) -> bool:
    """Every name the script reads is bound somewhere in the file (import, assignment, def, class, parameter, for, with, except or
    comprehension target, match capture) or is a safe builtin. Scopes are not told apart: a name bound anywhere counts."""
    bound: set[str] = set()
    for n in nodes:
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            bound.add(n.id)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            bound.update((a.asname or a.name).split(".")[0] for a in n.names)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(n.name)
        elif isinstance(n, ast.arg):
            bound.add(n.arg)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            bound.add(n.name)
        elif isinstance(n, (ast.MatchAs, ast.MatchStar)) and n.name:
            bound.add(n.name)
        elif isinstance(n, ast.MatchMapping) and n.rest:
            bound.add(n.rest)
    return all(n.id in bound or n.id in _SAFE_BUILTINS for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load))


def check(text: str, local: frozenset = frozenset(), root=None) -> tuple[bool, bool]:
    """(clean, imports_unittest). `local` are the stems of sibling files that were checked too; `root` (a resolved
    Path) is the workspace the script runs in. Never raises."""
    try:
        tree = ast.parse(text)
        nodes = list(ast.walk(tree))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False, False
    if len(nodes) > _MAX_NODES:
        return False, False
    ok_open: set[int] = set()
    ok_main: set[int] = set()
    sys_names = sys_attrs = 0
    uses_unittest = False
    for n in nodes:
        if isinstance(n, ast.Import):
            for a in n.names:
                top = a.name.split(".")[0]
                if (top in ("sys", "unittest") and (a.asname or a.name != top)) or (top not in ALLOWED_MODULES and top not in local) or any(
                        _private(p) for p in a.name.split(".")) or _private(a.asname):
                    return False, False
                uses_unittest = uses_unittest or top == "unittest"
        elif isinstance(n, ast.ImportFrom):
            if n.level:  # `from . import x`, `from .mod import y`: only inside the package, which the caller reads in full (never sys.path)
                if (n.module and any(_private(p) for p in n.module.split("."))) or any(
                        x.name == "*" or x.name in module_leaks() or _private(x.name) or _private(x.asname) for x in n.names):
                    return False, False
                continue
            if not n.module:
                return False, False
            top = n.module.split(".")[0]
            if n.module == "__future__":
                continue
            if (top not in ALLOWED_MODULES and top not in local) or (top == "unittest" and n.module != top) or any(
                    _private(p) for p in n.module.split(".")):
                return False, False
            for a in n.names:
                if (top == "unittest" and a.name == "main") or a.name in module_leaks() or a.name == "*" or a.name in _BAD_NAMES or _private(a.name) or _private(a.asname) or (top == "sys" and a.name not in _SYS_OK):
                    return False, False
            uses_unittest = uses_unittest or top == "unittest"
        elif isinstance(n, ast.Call):
            if isinstance(n.func, ast.Name) and n.func.id == "open":
                if not _open_ok(n, root):
                    return False, False
                ok_open.add(id(n.func))
            if any(k.arg is None or k.arg in _BAD_KEYWORDS or _private(k.arg) for k in n.keywords) or any(
                    k.arg == "action" and not isinstance(k.value, ast.Constant) for k in n.keywords):
                return False, False  # a ** argument hides the names of the keywords
            f = n.func
            if isinstance(f, ast.Attribute) and f.attr == "main" and isinstance(f.value, ast.Name) and f.value.id == "unittest":
                # unittest.main loads modules by name: only a bare call with plain options is accepted
                if n.args or any(k.arg not in _MAIN_KEYWORDS for k in n.keywords):
                    return False, False
                ok_main.add(id(f))
        elif isinstance(n, ast.Attribute):
            if n.attr in _BAD_ATTRS or (n.attr == "main" and isinstance(n.value, ast.Name) and n.value.id == "unittest" and id(n) not in ok_main):
                return False, False
            if (_private(n.attr) and n.attr not in _DUNDER_ATTR_OK) or n.attr in module_leaks():
                return False, False  # a private name or dunder (on any object, self too), or a name under which an allowed module holds another module
            if isinstance(n.value, ast.Name) and n.value.id == "sys":
                if n.attr not in _SYS_OK:
                    return False, False
                sys_attrs += 1
        elif isinstance(n, ast.Name):
            if n.id in _BAD_NAMES:
                return False, False
            if _private(n.id) and n.id != "__name__":
                return False, False
            if n.id == "sys":
                sys_names += 1
        elif isinstance(n, ast.arg):
            if _private(n.arg):
                return False, False
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            return False, False
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if _private(n.name) and n.name not in _DUNDER_DEFS_OK:
                return False, False  # a private helper, or a dunder hook such as __setattr__, __getattr__, __set_name__, __init_subclass__
        elif isinstance(n, ast.ClassDef):
            if _private(n.name):
                return False, False
    if not _names_bound(nodes):
        return False, False
    # `open` as a Name must have been marked by its Call; ast.walk visits the Call before its func, so re-check any left over
    for n in nodes:
        if isinstance(n, ast.Name) and n.id == "open" and id(n) not in ok_open:
            return False, False
    if sys_names != sys_attrs:
        return False, False  # `sys` used any way other than sys.argv / stdin / stdout / stderr / exit
    return True, uses_unittest
