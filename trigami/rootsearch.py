"""One refusal for the shell tool on Windows (2.2.2): a search of everything through Git Bash.

In Git Bash (MSYS) `/` holds /proc/sys, which opens raw Windows devices. A `find /` there was the last thing that ran when a computer
stopped with a blue screen (2026-12-24; the link is likely, not proven). Such a search is never what the work needs, so the model
gets one line and goes on; nobody is asked. This is a seat belt, not a security rule: a script file with the same command still runs.

`searches_everything(command, path)` reads a PowerShell command. It looks only into Git Bash: `bash -c "find / ..."` and MSYS's own
find.exe and friends. Named folders, ssh, WSL's bash and Windows commands such as `dir /s` are never refused."""

from __future__ import annotations

import re
import shlex
import shutil

REFUSAL = ("error: not run: a search that starts at / in Git Bash goes through every drive and raw Windows devices, and can crash Windows. "
           "Search a named folder instead, for example /c/Users/name/project.")

_SHELLS = ("bash", "sh", "dash", "zsh")
_SEARCHES = ("find", "du", "ls", "grep", "egrep", "fgrep", "rg", "fd")
_WRAPPERS = ("time", "nohup", "nice", "exec", "command", "env", "sudo", "winpty", "timeout", "do", "then", "else", "if", "while", "!", "{", "$")
_ROOT = re.compile(r"/+(?:\.|\*)?|/(?:proc|dev)(?:/.*)?")
_REDIRECT = re.compile(r"\d*(?:>>?|<)(.*)")
_ASSIGN = re.compile(r"\w+=.*", re.S)


def _stages(text: str, escape: str) -> list[list[str]]:
    lex = shlex.shlex(text.replace("\r", " ").replace("\n", " ; "), posix=True, punctuation_chars=";&|()")
    lex.whitespace_split, lex.commenters, lex.escape = True, "", escape
    out: list[list[str]] = [[]]
    try:
        for token in lex:
            if token and not token.strip(";&|()"):
                out.append([])
            else:
                out[-1].append(token)
    except ValueError:  # an open quote: the shell will say so itself
        pass
    return [s for s in out if s]


def _bare(stage: list[str]) -> list[str]:
    """The stage without what may stand in front of a command (VAR=1, time, timeout 5) and without redirections."""
    words, skip = [], False
    for token in stage:
        redirect = _REDIRECT.fullmatch(token)
        if skip or redirect:
            skip = bool(redirect) and not redirect[1]
            continue
        words.append(token)
    while words and (words[0].lstrip("`") in _WRAPPERS or _ASSIGN.fullmatch(words[0]) or re.fullmatch(r"\d+[smh]?|-\S+", words[0])):
        words.pop(0)
    return words


def _name(word: str) -> str:
    return re.split(r"[\\/]", word.strip("`"))[-1].lower().removesuffix(".exe")


def _where(word: str, path: str) -> str:
    return word if re.search(r"[\\/]", word) else shutil.which(word, path=path) or ""


def _msys(word: str, path: str) -> bool:
    """Is this Git's (MSYS's) shell, not WSL's bash?"""
    full = _where(word, path)
    return bool(full) and not re.search(r"[\\/](?:system32|sysnative|syswow64|windowsapps)[\\/]", full, re.I)


def _from_root(name: str, args: list[str], here: bool) -> bool:
    """`here`: the folder it runs in is / itself."""
    options = [a for a in args if a.startswith("-") and len(a) > 1]
    short = "".join(o for o in options if not o.startswith("--"))
    if name == "find":  # the folders come before the first test
        places = []
        for a in args:
            if a in ("-H", "-L", "-P"):
                continue
            if a.startswith(("-", "(", "!")):
                break
            places.append(a)
    else:
        if name == "ls" and "R" not in short and "--recursive" not in options:
            return False
        if name.endswith("grep") and not re.search("[rR]", short) and not any(o in ("--recursive", "--dereference-recursive") for o in options):
            return False
        places = [a for a in args if a not in options]
        if name in ("rg", "fd", "grep", "egrep", "fgrep") and "--files" not in options and not re.search("[ef]", short):
            places = places[1:]  # the first one is what to look for
    if here and (not places or any(p in (".", "./", "*") for p in places)):
        return True
    return any(_ROOT.fullmatch(p) and p != "/dev/null" for p in places)


def _in_bash(script: str) -> bool:
    here = False
    for stage in map(_bare, _stages(script, "\\")):
        if not stage:
            continue
        name = _name(stage[0])
        if name == "cd":
            here = len(stage) > 1 and bool(_ROOT.fullmatch(stage[1]))
        elif name in _SHELLS:
            if _in_bash(_script(stage)):
                return True
        elif name in _SEARCHES and _from_root(name, stage[1:], here):
            return True
    return False


def _script(stage: list[str]) -> str:
    for i, word in enumerate(stage[1:-1], 1):
        if re.fullmatch(r"-[a-z]*c", word):
            return stage[i + 1]
    return ""


def searches_everything(command: str, path: str = "") -> bool:
    """`command` as PowerShell gets it, `path` the PATH it runs with."""
    for stage in map(_bare, _stages(command, "")):
        if not stage:
            continue
        name = _name(stage[0])
        if name in ("cmd", "powershell", "pwsh"):
            rest = [i for i, w in enumerate(stage) if i and re.fullmatch(r"/[ck]|-c(?:ommand)?", w, re.I)]
            inner = stage[rest[0] + 1:] if rest else []
            if len(inner) == 1 and " " in inner[0]:
                if searches_everything(inner[0], path):
                    return True
                continue
            stage = inner
            if not stage:
                continue
            name = _name(stage[0])
        if name in _SHELLS:
            if _msys(stage[0], path) and _in_bash(_script(stage)):
                return True
        elif name in _SEARCHES and re.search(r"[\\/]usr[\\/]bin[\\/]", _where(stage[0], path), re.I) and _from_root(name, stage[1:], False):
            return True
    return False
