"""Where a run works (build 125): this computer, or a network machine the project is on.

The words here are the only ones the model is given about it. They are added only when a network machine is on for the run, never in
Private mode and never for a model that is not on the owner's own hardware (session.open_session decides, once per run), and they are taken
out when a chat is handed to such a model (`without_place`, fallback._for_handoff). A computer's name only: no account, no address.

A project on a machine: `find` reads the project's two fields once, at the start of the run, and refuses the run in plain words when the
machine cannot be used. `Executor.place` then holds the answer for the whole run; the executor is the one place that fills in the machine
(`fill_host`) and the one place that refuses the tools of this computer (`refusal`)."""

from __future__ import annotations

import re
import socket
from dataclasses import dataclass
from pathlib import Path

from . import evidence, steer
from .config import ConfigError
from .providers import cancelctl

LABEL = "Where you work: "  # the paragraph is one line, so `without_place` can find it whole
_HERE = "This is from this computer"
_PLACE_TEXT = re.compile(r"(?:\n\n)?^" + re.escape(LABEL) + r"[^\n]*|\n?^" + re.escape(f"{steer.HARNESS_TAG} {_HERE} (") + r"[^\n]*", re.M)
NAMED_HERE = frozenset({"shell", "read_file"})  # the local tools whose results say which computer they are from


FAR_NAME = {near: far for far, near in evidence.LOCAL_NAME.items()}  # shell -> remote_run, read_file -> remote_read_file, ...
MAKES_FILES = ("make_spreadsheet", "make_document", "make_slides")
LOCAL_TOOLS = frozenset({*FAR_NAME, *MAKES_FILES, "view_page", "view_document"})  # what a run in a project on a machine leaves out of its list and refuses
ATTACHMENTS = ".trigami/attachments"  # what the user attached to the chat: the one thing `read_file` may still read
SENDS = frozenset({"graph_file_upload", "mail_send", "mail_draft"})  # these can take a file of this computer with them


@dataclass(frozen=True)
class Place:
    """The machine a project is on, for one run."""
    machine: str
    folder: str  # as the user typed it
    os: str = ""  # "windows", "posix" or "" (not known yet)


class CannotStart(ConfigError):
    """The project is on a machine and the run may not start. The text is for the user."""


def chosen(home: Path, workspace: Path) -> tuple[str, str]:
    """(machine, folder there) of the project in this folder, or of the project this folder is inside of; ("", "") for this computer, also when
    no project has the folder."""
    from .remote.store import hosts_path
    from .ui.projects import ProjectStore
    store = ProjectStore(home)
    try:
        damaged = store.damaged()
        proj = store.nearest(workspace) or {}
    except Exception as exc:
        if not hosts_path(Path(home)).exists():
            return "", ""  # no machine was ever set up, so no project is on one
        raise CannotStart("Trigami cannot read its project list right now, so it does not know which computer this project works on. "
                          "Try again in a moment.") from exc
    if damaged:
        raise CannotStart(store.damaged_text())
    return str(proj.get("machine") or ""), str(proj.get("machine_folder") or "")


def find(home: Path, workspace: Path, hosts: dict, tools_off=()) -> Place | None:
    """Where the project in this folder works, None for this computer. `hosts`: the machines that are on for this run (the same frozen list
    the remote tools get). Raises CannotStart when the machine cannot be used: such a run never falls back to the copy on this computer."""
    from .remote.gate import REMOTE_TOOLS
    machine, folder = chosen(home, workspace)
    if not machine:
        return None
    why = problem(home, hosts, machine, folder)
    if not why and set(REMOTE_TOOLS) <= set(tools_off):
        why = "the tools for network machines are switched off. Turn them on in Settings"
    if why:
        raise CannotStart(f"This project works on {machine}, but {why}, or set this project to This computer.")
    return Place(machine, folder, hosts[machine].os)


def check_folder(remote, host, place: Place) -> None:
    """Build 126: before anything is started, the machine is asked whether the project's folder is there (`RemoteManager.folder_missing`).
    Stop during the question ends it, and the task does not start."""
    why = remote.folder_missing(host, place.folder)
    if cancelctl.run_is_canceled():
        raise CannotStart("Stopped. The task was not started.")
    if why:
        raise CannotStart(f"This project works on {place.machine}, but {why}, or set this project to This computer.")


def no_job(home: Path, workspace: Path) -> None:
    """A multi-step job tests and saves every step in the folder on this computer, so a project on a machine cannot have one yet."""
    machine, _folder = chosen(home, workspace)
    if machine:
        raise CannotStart(f"This project works on {machine}, and a multi-step job works only on this computer, because it tests and saves each "
                          "step here. Ask for the work in a chat instead, or set this project to This computer.")


def problem(home: Path, hosts: dict, machine: str, folder: str) -> str:
    """Why a project cannot work on this machine in this folder, and what to do about it; "" when it can. Asks nothing of the machine."""
    from .remote import gate
    from .remote.store import HostStore, RemoteConfigError
    host = hosts.get(machine)
    if host is None:
        try:
            saved = HostStore(Path(home)).get(machine)
        except RemoteConfigError:
            return "Trigami cannot read its list of machines. Look at Network machines"
        if saved is None:
            return "that machine was removed. Add it again under Network machines"
        if saved.pin is None:
            return "that machine has no accepted fingerprint. Test it and turn it on under Network machines"
        if not saved.enabled:
            return "that machine is switched off. Turn it on under Network machines"
        return "that machine is on hold because its settings were changed outside Trigami. Look at the notice in Trigami and turn it on again"
    if not folder.strip():
        return "it has no folder there. Give the full path of the folder on the project page"
    _path, bad = gate.check_paths(host, gate.TOOL_READ, {"path": folder})
    if bad is not None:
        return f"its folder there ({folder}) cannot be used: {bad.reason}. Choose another folder on the project page"
    return ""


REFUSED = "Not run: this project works on "  # how every answer of `refusal` and `Executor.refusal` starts


def refusal(place: Place, root: Path, name: object, args: object) -> str:
    """For a run whose project is on a machine: the one line that answers a call to a tool that works on this computer, "" when the call may
    go on. The copy of the project on this computer is never read, changed or run."""
    if not isinstance(name, str):
        return ""  # answered by Executor._run: a tool name must be a string
    start = f"{REFUSED}{place.machine}, "
    path = args.get("path") if isinstance(args, dict) else None
    if name == "read_file" and _inside(root, path, ATTACHMENTS):
        return ""
    if name in FAR_NAME:
        return f"{start}use {FAR_NAME[name]}."
    if name in MAKES_FILES:
        return f"{start}and {name} makes files on this computer. Use remote_run to make the file there."
    if name == "view_page":
        return f"{start}and view_page shows pages of this computer only. Use remote_run to check the page there, or remote_read_file to see a picture of it."
    if name == "view_document" and _inside(root, path) and not _inside(root, path, ".trigami"):
        return f"{start}and that file is in the copy on this computer. Use remote_run to look at the file there, or remote_read_file if it is a picture."
    if name in SENDS and any(_inside(root, p) and not _inside(root, p, ".trigami") for p in _sent(name, args)):
        return f"{start}and that file is in the copy on this computer, which may be out of date. Nothing was sent or saved."
    if name == "graph_file_download" and isinstance(args, dict) and _inside(root, args.get("dest_path")):
        return f"{start}and that would save the file in the copy on this computer. Nothing was saved."
    return ""


def _sent(name: str, args: object) -> list:
    """The files of this computer a call takes with it."""
    from .graph.outward import attachment_paths
    if not isinstance(args, dict):
        return []
    return [args.get("source_path")] if name == "graph_file_upload" else attachment_paths(args.get("attachments"))


_NEAR_WORD = re.compile(r"(?<![\w-])(shell|read_file|write_file|edit_file)(?![\w-])")
_APPENDED = re.compile(r"(?<![\w-])write_file(?: and)? append=true")


def there(text: str) -> str:
    """Trigami's own words to the model, with the tools a project on a machine uses in place of the ones it refuses. There is no append on
    another machine: a long file is continued with an edit."""
    return _NEAR_WORD.sub(lambda m: FAR_NAME[m.group(1)], _APPENDED.sub("remote_edit_file", text))


def _inside(root: Path, path: object, folder: str = ".") -> bool:
    try:
        return isinstance(path, str) and (Path(root) / path).resolve().is_relative_to((Path(root) / folder).resolve())
    except (OSError, ValueError):
        return False


def computer_name() -> str:
    """What this computer is called, without the network's name behind it; "" when it cannot be read."""
    try:
        return socket.gethostname().split(".")[0].strip()[:60]
    except OSError:
        return ""


def about(computer: str, remote: bool) -> str:
    """The paragraph for a project on this computer. `remote`: the remote tools are in this run's list."""
    text = f"{LABEL}this computer is {computer}. shell and the file tools act on {computer} only."
    if remote:
        text += (" Every other machine has its own files and programs, reached only with the remote_* tools: before you read, change or run "
                 "something, be sure which machine it is on.")
    return text


def about_machine(place: Place, computer: str) -> str:
    """The paragraph for a project on a machine."""
    system = {"windows": " (Windows)", "posix": " (Linux or Mac)"}.get(place.os, "")
    return (f"{LABEL}this project is on the machine {place.machine}{system}, in the folder {place.folder}. Work on it with the remote_* tools: "
            f"without host they use {place.machine}; give full paths, and start a command with a change to that folder, because it does not start "
            f"there. The copy of the project on this computer ({computer}) is not the project: do not use it.")


def not_checked(place: Place) -> str:
    """The line on the end card of a run that changed a project on a machine: what Trigami does by itself in a project on this computer."""
    return (f"This project is on {place.machine}, so Trigami did not run its tests again at the end and did not look through the changed "
            "files and tests itself")


def from_here(computer: str) -> str:
    """The last line of a `shell` or `read_file` result, in the text the model sees only."""
    return f"{steer.HARNESS_TAG} {_HERE} ({computer})."


def without_place(text: str) -> str:
    return _PLACE_TEXT.sub("", text)
