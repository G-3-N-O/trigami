"""The decision rules for the remote tools (ARCHITECTURE 1.21). `Policy.check` is the only
caller that acts on a verdict; the tools call `check_paths` again as a second line of defense.
Returns a plain `Gate` so this module never imports `policy` (policy imports it)."""

from __future__ import annotations

import re
from contextvars import ContextVar
from dataclasses import dataclass

from . import rules
from .store import Host

TOOL_RUN = "remote_run"
TOOL_READ = "remote_read_file"
TOOL_WRITE = "remote_write_file"
TOOL_EDIT = "remote_edit_file"
TOOL_LIST = "remote_list_dir"
TOOL_JOB_START = "remote_job_start"
TOOL_JOB_CHECK = "remote_job_check"
TOOL_JOB_STOP = "remote_job_stop"
TOOL_SEARCH = "remote_search"
JOB_TOOLS = (TOOL_JOB_START, TOOL_JOB_CHECK, TOOL_JOB_STOP)
CHANGE_TOOLS = (TOOL_WRITE, TOOL_EDIT)  # change a file there: every rule for one of them holds for the other
REMOTE_TOOLS = (TOOL_RUN, TOOL_READ, TOOL_WRITE, TOOL_EDIT, TOOL_LIST, TOOL_SEARCH) + JOB_TOOLS
THIS_COMPUTER = frozenset({"localhost", "127.0.0.1", "::1", "[::1]", "this machine", "this computer", "local"})
THIS_COMPUTER_NOTE = "That is this computer, so it ran with the normal tools (shell, read_file, write_file), not on a network machine."
THIS_COMPUTER_LIST = "That is this computer; use the normal tools (shell, read_file, write_file)."
_LOCAL_TOOL = {TOOL_RUN: ("shell", ("command",)), TOOL_READ: ("read_file", ("path",)),
               TOOL_WRITE: ("write_file", ("path", "content")), TOOL_EDIT: ("edit_file", ("path", "old_text", "new_text"))}
MAX_WRITE_BYTES = 1_000_000
# Set by the executor around one remote_edit_file call: gives the reason an extension refuses the whole new content, or "". The content is
# only known once the file was fetched, so the tool asks right before it writes (build 125).
EDIT_CHECK: ContextVar = ContextVar("trigami_remote_edit_check", default=None)


def local_equivalent(tool: str, args: object, known_hosts=()) -> tuple[str, dict] | str | None:
    """A remote_* call whose host names this computer ("localhost", "127.0.0.1", "this machine", ...) is the same
    operation on the ordinary local tool, so it goes through that tool's policy and approval like any other call.
    Returns (local tool, its arguments), a message string when there is no local equivalent (listing a folder), or
    None when the host is not a this-computer name (including a configured machine that happens to have such a name)."""
    if tool not in REMOTE_TOOLS or not isinstance(args, dict):
        return None
    host = args.get("host")
    if (not isinstance(host, str) or host in known_hosts or host.strip().lower() in {str(k).strip().lower() for k in known_hosts}
            or host.strip().lower() not in THIS_COMPUTER):
        return None
    if tool in (TOOL_LIST, TOOL_SEARCH) or tool in JOB_TOOLS or (tool == TOOL_READ and set(args) & {"start_line", "max_lines"}):
        return THIS_COMPUTER_LIST
    local, keep = _LOCAL_TOOL[tool]
    if any(not isinstance(args.get(k), str) for k in keep) or set(args) - _ARGS[tool]:
        return None  # malformed: the normal path words the error
    out = {k: args[k] for k in keep}
    if "replace_all" in args:  # edit_file words a value that is not true or false itself
        out["replace_all"] = args["replace_all"]
    return local, out


def drop_local_host(args: object) -> object:
    """An ordinary local tool (shell, read_file, ...) called with a `host` that names this computer (or is empty)
    is the same call without it. Any other host value is left alone so the normal "unexpected argument" error stands."""
    if isinstance(args, dict) and isinstance(args.get("host"), str) and args["host"].strip().lower() in THIS_COMPUTER | {""}:
        return {k: v for k, v in args.items() if k != "host"}
    return args


MAX_TIMEOUT_S = 300
MAX_PATTERN = 200
MAX_LINE_NUMBER = 10_000_000
MAX_RANGE_LINES = 2000
MAX_CREATES = 5  # files a command may name as the ones it will make (they are tracked as scratch)
MAX_CREATE_PATH = 500
INCLUDE_RE = re.compile(r"[A-Za-z0-9_.*?-]{1,40}")

_ARGS = {
    TOOL_RUN: {"host", "command", "timeout_s", "creates"},
    TOOL_READ: {"host", "path", "start_line", "max_lines"},
    TOOL_SEARCH: {"host", "pattern", "path", "include", "case_sensitive"},
    TOOL_WRITE: {"host", "path", "content"},
    TOOL_EDIT: {"host", "path", "old_text", "new_text", "replace_all"},
    TOOL_LIST: {"host", "path"},
    TOOL_JOB_START: {"host", "command", "creates"},
    TOOL_JOB_CHECK: {"host", "job", "tail_lines"},
    TOOL_JOB_STOP: {"host", "job"},
}


@dataclass(frozen=True)
class Gate:
    verdict: str  # allow | confirm | deny
    reason: str = ""
    rule: str = ""
    locked: bool = False  # a confirm that no setting or host toggle may waive; Braveheart answers it only through its "other machines" restriction line
    auto_allowed: bool = False


def _deny(reason: str, rule: str) -> Gate:
    return Gate("deny", reason, rule)


def _locked(reason: str, rule: str) -> Gate:
    return Gate("confirm", reason + "; always needs your approval", rule, locked=True)


def check_paths(host: Host, tool: str, args: dict) -> tuple[str, Gate | None]:
    """For the file tools: (canonical path, None) when the path is acceptable, else ("", a deny)."""
    canon, why = rules.normalize_path(args.get("path"), host.windows)
    if not canon:
        return "", _deny(why, "remote.bad_path")
    bad = rules.credential_path(canon)
    if bad:
        return "", _deny(f"'{canon.rsplit('/', 1)[-1] or canon}' {bad}; remote login and key files are never available", "remote.credentials")
    if host.whole_machine and not host.os:
        return "", _deny("test the machine to identify its system first", "remote.unknown_os")
    roots = host.file_roots
    if not roots:
        return "", _deny("no folders are allowed on this machine yet; add one on the Machines screen", "remote.no_roots")
    win = bool(host.windows)
    if not any(rules.inside(canon, r, win) for r in roots):
        return "", _deny("that path is outside the folders allowed on this machine", "remote.outside_roots")
    if tool in CHANGE_TOOLS and canon in roots and host.whole_machine:
        return "", _deny("choose a file below the drive or filesystem root", "remote.bad_path")
    if tool in CHANGE_TOOLS and host.access != "rw":
        return "", _deny("this machine is read only", "remote.read_only")
    return canon, None


def bad_search_args(args: dict) -> str:
    """Why the pattern / include / case_sensitive of a remote_search call are not acceptable ("" when they are). The pattern is a
    plain piece of text (not a regular expression), so it cannot be written to make the remote search run away."""
    pat = args.get("pattern")
    if not isinstance(pat, str) or not pat.strip() or len(pat) > MAX_PATTERN or any(ord(c) < 32 or ord(c) == 127 for c in pat):
        return f"pattern must be 1 to {MAX_PATTERN} characters of plain text on one line"
    inc = args.get("include")
    if inc is not None and (not isinstance(inc, str) or not INCLUDE_RE.fullmatch(inc)):
        return "include must be a file name pattern like *.py (letters, digits, . _ - * ? only)"
    cs = args.get("case_sensitive")
    if cs is not None and not isinstance(cs, bool):
        return "case_sensitive must be true or false"
    return ""


def bad_creates(value: object) -> str:
    """Why the `creates` list of a remote_run / remote_job_start call is not acceptable ("" when it is, or when it is absent)."""
    if value is None:
        return ""
    if (not isinstance(value, list) or not 1 <= len(value) <= MAX_CREATES
            or any(not isinstance(p, str) or not p.strip() or len(p) > MAX_CREATE_PATH or any(ord(c) < 32 or ord(c) == 127 for c in p) for p in value)):
        return f"creates must be a list of 1 to {MAX_CREATES} full file paths"
    return ""


def bad_range_args(args: dict) -> str:
    """Why start_line / max_lines of a remote_read_file call are not acceptable ("" when they are)."""
    for key, top in (("start_line", MAX_LINE_NUMBER), ("max_lines", MAX_RANGE_LINES)):
        v = args.get(key)
        if v is not None and (isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= top):
            return f"{key} must be a whole number from 1 to {top}"
    return ""


def check(host: Host, tool: str, args: dict, *, braveheart: bool = False) -> Gate:
    who = f"{host.name} as {host.account}"
    if not host.enabled or host.pin is None:
        return _deny(f"{host.name} is switched off", "remote.host_off")
    extra = set(args) - _ARGS[tool]
    if extra:
        return _deny(f"unexpected argument '{sorted(extra)[0][:40]}'", "remote.bad_args")

    if host.whole_machine and host.access == "ro" and tool in (TOOL_RUN, *JOB_TOOLS):
        return _deny("whole computer read only permits file reads, listings and searches only", "remote.read_only_run")
    if tool in (TOOL_JOB_CHECK, TOOL_JOB_STOP):
        from .procs import RID_RE
        job = args.get("job")
        if not isinstance(job, str) or not RID_RE.fullmatch(job):
            return _deny("job must be the id that remote_job_start returned", "remote.bad_args")
        tail = args.get("tail_lines")
        if tail is not None and (isinstance(tail, bool) or not isinstance(tail, int) or not 1 <= tail <= 200):
            return _deny("tail_lines must be a whole number from 1 to 200", "remote.bad_args")
        what = ("check on" if tool == TOOL_JOB_CHECK else "stop") + f" background job {job}"
    elif tool in (TOOL_RUN, TOOL_JOB_START):
        cmd = args.get("command")
        if not isinstance(cmd, str) or not cmd.strip():
            return _deny("command must be a non-empty string", "remote.bad_args")
        if len(cmd) > rules.MAX_COMMAND or any(ord(c) < 32 and c not in "\n\t" for c in cmd) or "\x7f" in cmd:
            return _deny("the command is too long or has characters that are not allowed", "remote.bad_args")
        t = args.get("timeout_s") if tool == TOOL_RUN else None
        if t is not None and (isinstance(t, bool) or not isinstance(t, int) or t < 1):
            return _deny(f"timeout_s must be a whole number of seconds, 1 or more (at most {MAX_TIMEOUT_S} are used)", "remote.bad_args")
        why = bad_creates(args.get("creates"))
        if why:
            return _deny(why, "remote.bad_args")
        hop = rules.hop_label(cmd)
        if hop:
            return _deny(f"blocked: the command {hop}; commands on {host.name} cannot be used to reach other machines",
                         "remote.hop")
        deny_label, confirm_label = rules.destructive_label(cmd)
        if deny_label:
            return _deny(f"blocked: {deny_label}", "remote.blocked")
        power = rules.reboot_label(cmd)
        if power:
            if not host.reboot_allowed:
                return _deny(f"blocked: {power}. Restarting or shutting down {host.name} is turned off for this machine", "remote.reboot_denied")
            return _locked(f"{who}: this command restarts, shuts down or changes disks on the machine", "remote.reboot")
        if rules.obfuscated(cmd):
            return _locked(f"{who}: the command is written in a way that cannot be checked", "remote.unreadable")
        if rules.credential_command(cmd):
            return _locked(f"{who}: the command {rules.credential_command(cmd)}", "remote.credentials_cmd")
        if confirm_label:
            return _locked(f"{who}: {confirm_label}", "remote.recursive_delete")
        if rules.env_file_command(cmd):
            return _locked(f"{who}: the command touches a .env file", "remote.env_file")
        if host.access != "rw":
            return _locked(f"{who}: this machine is read only and a command cannot be checked for that", "remote.read_only_run")
        what = "run a command" if tool == TOOL_RUN else "start a background job"
        if args.get("creates"):  # build 62: the user sees which paths will be labeled as Trigami's own files
            what += " (and list as Trigami's own scratch files, if it makes them: " + ", ".join(str(p)[:120] for p in args["creates"]) + ")"
    else:
        canon, bad = check_paths(host, tool, args)
        if bad is not None:
            return bad
        if tool == TOOL_SEARCH:
            why = bad_search_args(args)
            if why:
                return _deny(why, "remote.bad_args")
        if tool == TOOL_READ:
            why = bad_range_args(args)
            if why:
                return _deny(why, "remote.bad_args")
        if tool in CHANGE_TOOLS:
            for key in ("content",) if tool == TOOL_WRITE else ("old_text", "new_text"):
                text = args.get(key)
                if not isinstance(text, str):
                    return _deny(f"{key} must be a string", "remote.bad_args")
                if len(text.encode("utf-8", "replace")) > MAX_WRITE_BYTES:
                    return _deny(f"write exceeds {MAX_WRITE_BYTES} bytes", "remote.too_large")
            if not isinstance(args.get("replace_all", False), bool):
                return _deny("replace_all must be true or false", "remote.bad_args")
        if rules.env_file(canon):
            return _locked(f"{who}: '{canon.rsplit('/', 1)[-1]}' is an .env file", "remote.env_file")
        what = {TOOL_READ: f"read {canon}", TOOL_WRITE: f"write {canon}", TOOL_EDIT: f"change part of {canon}",
                TOOL_LIST: f"list {canon}", TOOL_SEARCH: f"search in {canon} for '{str(args.get('pattern'))[:60]}'"}[tool]
    if host.confirm == "allow" or braveheart:
        return Gate("allow", f"{who}: {what}", "remote.allow", auto_allowed=True)
    return Gate("confirm", f"{who}: {what}", "remote.ask")
