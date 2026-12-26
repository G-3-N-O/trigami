"""What a command did to the files of the machine it ran on (build 125).

On this computer Trigami looks at the project folder to see what changed. On another machine it has the command and nothing else, so the
command is read, part by part: did it clearly write a code or test file, is its effect unknown (a script, a build), or did it only look?
Nothing here runs anything or asks a machine for anything.

Only a clear write makes an earlier test pass stale (Gate.changed_there): asking for a test run after every script would make each task
slower. An unknown effect only takes "after the last change" off the end card. Text in quotes and in here-documents is what a command
writes or searches for, never what it does."""

from __future__ import annotations

import re
from typing import NamedTuple

from .gate import _ASKS_ONLY, _names_check, _norm_path, _split_segments, is_code_file
from .policy import DEFAULT_SHELL_ALLOWLIST
from .track import _QUOTED

LOOK, CHECK, CODE, OTHER, UNSURE = "look", "check", "code", "other", "unsure"  # what one part of a command does
BEFORE, AFTER = 1, 2  # where in the command it stands: before its last check, or after it (also when it has no check)

# Programs that change no file of a project. Anything that is not here, and is not a known writer or a check, is unknown.
_LOOKS = DEFAULT_SHELL_ALLOWLIST | frozenset(
    "cd chdir pushd popd set-location push-location pop-location sl gc gci ls sls cat less more nl stat file du df tree find which where whereis "
    "whoami hostname uname id date uptime free ps top pgrep lsof ss netstat ip ping nslookup journalctl nvidia-smi awk gawk sed sort uniq cut tr diff "
    "cmp comm jq rg egrep fgrep md5sum sha1sum sha256sum column xxd od strings printf printenv true false test [ [[ sleep exit export set unset "
    "source . alias read wait clear break continue return done fi esac for foreach case in try catch finally systemctl service kill pkill killall "
    "tasklist taskkill stop-process start-sleep mypy pyflakes flake8 pylint shellcheck git curl wget invoke-webrequest iwr invoke-restmethod irm".split())
_LOOKING_VERB = re.compile(r"(?:get|test|select|format|measure|compare|convertto|convertfrom|resolve|join|split|sort|group|where|foreach|write|out)-[a-z]+")
_GIT = re.compile(r"\bgit(?:\s+-[cC]\s+\S+)*\s+([a-z][\w-]*)", re.I)
_GIT_LOOKS = frozenset("status diff log show branch rev-parse ls-files blame describe remote shortlog grep cat-file add commit push fetch tag config mv rm".split())  # mv and rm: only a dry run, or out of the index
_SYNTAX_ONLY = re.compile(r"\bnode\s+(?:--check|-c)\s|\b(?:ba)?sh\s+-n\s|\s-m\s+(?:py_compile|compileall|mypy|pyflakes|flake8|pylint)\b|\s--no-?emit\b", re.I)
_IN_PLACE = re.compile(r"\s(?:-[npelazsruw0]*i(?:\.\w+)?|--in-place\S*)(?=\s|$)", re.I)  # sed -i, sed -E -i.bak, and -I of a Mac's sed
_IN_PLACE_PERL = re.compile(r"\s-[npalsw\d]*i(?:\.\w+)?(?=\s|$)")  # perl -pi -e, ruby -i.bak: there -I names a folder, so the case counts
_DOWNLOAD_TO = {"wget": re.compile(r"-[a-zA-Z]*O|--output-document"), "": re.compile(r"-[a-zA-Z]*o|--output|(?i:-outfile)")}  # the option before the file's name
_BY_ADDRESS = re.compile(r"-[a-zA-Z]*O|--remote-name(?:-all)?")  # curl: the name is the one in the address, as wget does by itself
# PowerShell options whose value is neither a file that is written nor one that is deleted
_TAKES_VALUE = frozenset("-encoding -enc -value -width -stream -exclude -delimiter -erroraction -ea -warningaction -wa -credential -inputobject".split())

_HERE_DOCUMENT = re.compile(r"((?<!<)<<-?[ \t]*(['\"]?)([\w.-]+)\2[^\n]*)\n.*?^[ \t]*\3[ \t]*$", re.S | re.M)
_HERE_STRING = re.compile(r"@(['\"])[ \t]*\n.*?\n\1@", re.S)
_TO_FILE = re.compile(r"(?<![\d&>=-])>>?[ \t]*(?![&>\s])")  # `2>`, `&>` and `->` are no files of the project
_IN_AND_OUT = re.compile(r"\d*>&\d+|[\d&*]*>>?[ \t]*\S*|<{1,3}-?[ \t]*\S*")
# What stands before the program itself: a loop word, sudo, xargs, a time limit, a variable
_LEAD = re.compile(r"\s*(?:(?:(?:do|then|else|elif|if|while|until|time|nohup|exec|command|sudo|env|xargs)(?:\s+-\S+(?:\s+\d+)?)*|!"
                   r"|timeout(?:\s+-\S+)*\s+[\d.]+\w?|\w+=\S*)\s+|\$[\w:]+\s*=\s*)*", re.I)
# A shell that is given its command as one text: `powershell -NoProfile -Command "..."`, `bash -lc '...'`, `cmd /c dir`
_WRAPPED = re.compile(r"\s*(?:sudo\s+)?(?:\S*[\\/])?(?:(?:powershell|pwsh)(?:\.exe)?(?:\s+-(?!c)\w+(?:\s+[A-Za-z]\w*)?)*\s+-c(?:ommand)?"
                      r"|(?:ba|z|da)?sh\s+-[a-z]*c|cmd(?:\.exe)?\s+/c)\s+(\S.*)", re.I | re.S)
_NOWHERE = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr", "nul", "$null"})
# A temp folder: a probe the model writes there and throws away is no part of the project
_TEMP = re.compile(r"^(?:/private)?(?:/var)?/tmp/|^[a-z]:/(?:windows/)?temp/|/appdata/local/temp/|^(?:\$env:|%|\$\{?)(?:temp|tmp|tmpdir)\b")
_FETCHERS = frozenset({"curl", "wget", "invoke-webrequest", "iwr", "invoke-restmethod", "irm"})


class Effect(NamedTuple):
    code: int  # a code or test file was clearly written: 0, BEFORE or AFTER
    unsure: int  # something ran whose effect nobody can tell: 0, BEFORE or AFTER
    wrote: bool  # some file was written, or may have been: not when it only looked or only ran the tests


def _file(name: str, unknown: str) -> str:
    """What writing this file means. `unknown`: the answer for a name without an ending (a folder, a variable, `Makefile`)."""
    n = _norm_path(name)
    if n in _NOWHERE:
        return LOOK
    if is_code_file(n):
        return OTHER if _TEMP.search(n) else CODE
    return OTHER if re.search(r"\.\w{1,12}$", n) else unknown


def _worst(kinds: list[str]) -> str:
    return next((k for k in (CODE, UNSURE, OTHER) if k in kinds), LOOK)


def _download(prog: str, words: list[str]) -> str:
    """What curl, wget or Invoke-WebRequest wrote: "" when it only shows what it got."""
    option = _DOWNLOAD_TO.get(prog, _DOWNLOAD_TO[""])
    for word, after in zip(words, [*words[1:], ""]):
        name, given, value = word.partition("=")
        if option.fullmatch(name):
            to = value if given else after
            return LOOK if to == "-" else _file(to, UNSURE)
    if "-O-" in words or "-qO-" in words:
        return LOOK
    if prog != "wget" and not any(_BY_ADDRESS.fullmatch(w) for w in words):
        return ""
    return CODE if not {"-P", "--output-dir"} & set(words) and CODE in [_file(w.split("?")[0], "") for w in words if "://" in w] else UNSURE


def _writer(prog: str, words: list[str], bare: str) -> str:
    """What a program whose work is writing, moving or deleting files did, "" for any other program. `bare`: the part with its quoted text
    blanked."""
    names = [n for before, w in zip(words, words[1:]) if not w.startswith("-") and before.lower() not in _TAKES_VALUE for n in w.split(",") if n]
    last = names[-1] if names else ""

    def after(*options: str) -> list[str]:
        return [w for before, w in zip(words, words[1:]) if before.lower() in options]
    if (prog == "sed" and _IN_PLACE.search(bare)) or (prog in ("perl", "ruby") and _IN_PLACE_PERL.search(bare)):
        return CODE if CODE in [_file(n, "") for n in names] else _file(last, CODE)
    if prog == "tee":
        return _worst([_file(n, OTHER) for n in names])
    if prog in ("cp", "copy", "copy-item", "cpi"):
        return _file((after("-destination") or [last])[0], UNSURE)
    if prog in ("mv", "move", "move-item", "mi", "ren", "rename", "rename-item", "rni"):  # the file it had is gone too
        return CODE if CODE in [_file(n, "") for n in names] else _file(last, UNSURE)
    if prog in ("rm", "del", "erase", "unlink", "remove-item", "ri"):
        return _worst([_file(n, UNSURE) for n in names if not (prog in ("del", "erase") and re.fullmatch(r"/\w", n))] or [UNSURE])
    if prog in _FETCHERS:
        return _download(prog, words)
    if prog in ("set-content", "add-content", "out-file", "sc", "ac"):
        named = after("-path", "-filepath", "-literalpath") or names or [""]
        return _file(named[0], CODE if named[0].startswith("$") and prog != "out-file" else OTHER)
    if prog == "patch":
        return LOOK if "--dry-run" in words else CODE
    git = _GIT.search(bare) if prog == "git" else None
    if git is not None:
        verb = git.group(1).lower()
        if verb == "apply":
            return LOOK if {"--check", "--stat", "--numstat", "--summary"} & set(words) else CODE
        if verb == "checkout":
            return LOOK if {"-b", "-B", "--orphan"} & set(words) else _file(last, CODE)
        if verb == "restore":
            return LOOK if "--staged" in words and "--worktree" not in words else _file(last, CODE)
        if verb in ("mv", "rm") and not {"--cached", "--dry-run", "-n"} & set(words):
            return CODE if CODE in [_file(n, "") for n in names] else UNSURE
        return LOOK if verb in _GIT_LOOKS else UNSURE
    return ""


def _part(part: str) -> str:
    """What one part of a command does."""
    part = part[_LEAD.match(part).end():]
    bare = _QUOTED.sub(lambda m: "\x00" * len(m.group(0)), part)  # the same length, so a place in one is the same place in the other

    def word_at(i: int) -> str:
        return part[i:i + len(re.match(r"\S*", bare[i:]).group(0))].strip("'\"")
    sent = _worst([_file(word_at(m.end()), OTHER) for m in _TO_FILE.finditer(bare)])
    if sent == CODE:
        return CODE
    bare = _IN_AND_OUT.sub(lambda m: " " * len(m.group(0)), bare)
    words = [word_at(m.start()) for m in re.finditer(r"\S+", bare)]
    if not words or not re.search(r"\w|^[.\[]", words[0]) or words[0].startswith("-") or (
            bare.startswith("\x00") and not re.search(r"[\\/]|\.exe$", words[0], re.I)) or (
            re.match(r"\$|\[-?\d", words[0]) and (len(words) == 1 or not re.match(r"(?!in$)[\w./\\$]|-[mc]$", words[1]))):
        return CHECK if len(words) > 1 and words[0][0] == "$" and _names_check(part) else sent  # an operator, a text or a value: no program
    prog = re.sub(r"\.exe$", "", re.split(r"[\\/]", words[0])[-1].lower()) or words[0]
    wrote = _writer(prog, words, bare)
    if wrote:
        return _worst([wrote, sent])
    if prog == "find":
        run = re.search(r"\s-(?:exec|execdir|ok|okdir)\s+", bare)
        return _worst([_part(part[run.end():]) if run else UNSURE if " -delete" in bare else LOOK, sent])
    if (prog in _LOOKS or _LOOKING_VERB.fullmatch(prog)) and " inplace" not in bare:
        return sent
    if _ASKS_ONLY.search(part) or _SYNTAX_ONLY.search(part):
        return sent
    return CHECK if _names_check(part) else UNSURE


def parts(command: object, inside: int = 0) -> list[str]:
    """What each part of a command does, in order. `inside`: how many shells it was handed through."""
    text = re.sub(r"\\\r?\n", " ", str(command or "")).replace("\r\n", "\n")
    text = _HERE_STRING.sub("''", _HERE_DOCUMENT.sub(r"\1", text))
    out: list[str] = []
    for part in _split_segments(text):
        given = _WRAPPED.match(part) if inside < 2 else None
        if given is None:
            out.append(_part(part))
        else:
            script = given[1]
            out += parts(script[1:script.rfind(script[0])] if script[0] in "\"'" else script, inside + 1)
    return out


def effect(command: object, tested: bool = False) -> Effect:
    """What a command did to the files of its machine. `tested`: its output has a test summary, so when no part names a test the last
    unknown one ran them (`make check`, `./run.sh`)."""
    kinds = parts(command)
    if tested and CHECK not in kinds and UNSURE in kinds:
        kinds[len(kinds) - 1 - kinds[::-1].index(UNSURE)] = CHECK
    last = len(kinds) - 1 - kinds[::-1].index(CHECK) if CHECK in kinds else -1

    def where(kind: str) -> int:
        at = [i for i, k in enumerate(kinds) if k == kind]
        return (AFTER if at[-1] > last else BEFORE) if at else 0
    return Effect(where(CODE), where(UNSURE), CODE in kinds or UNSURE in kinds or (OTHER in kinds and CHECK not in kinds))


def only_looks(command: object) -> bool:
    """Nothing in this command can have changed the project: it only lists, reads or searches files (and changes folder). Anything else may
    have, also when it failed, so the end card then says which checks did not run."""
    return set(parts(command)) <= {LOOK}
