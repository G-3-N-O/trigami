"""Save places (1.22.0): a named place an Office file can be saved to, and the writer behind it.

The Office tools (make_spreadsheet, make_document, make_slides) build a file in memory and hand its bytes to `PlaceRegistry.save`.
A place is a local folder (the workspace, a OneDrive or SharePoint folder the OneDrive app already syncs) or a Microsoft 365
location reached through Graph. The Graph backend (worker B) registers itself here; nothing in this module touches the network.

    reg = PlaceRegistry()
    reg.add_provider(synced_places)                 # a function returning [Place, ...]; called again on every list/resolve
    reg.add_writer("graph", lambda place: GraphWriter(place))
    reg.list_places()                               # [Place, ...] for the model's short list
    reg.resolve("OneDrive - Company")               # a Place by friendly name (case-insensitive), or None
    reg.save("OneDrive - Company", "Budget.xlsx", data, subfolder="Finance")   # SaveResult
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

KINDS = ("local", "onedrive", "sharepoint", "graph")


class PlaceError(Exception):
    """A plain message the model can act on (shown without a traceback)."""


@dataclass(frozen=True)
class Place:
    name: str                 # friendly name shown to the model: "OneDrive - Company", "SharePoint: Finance - Documents"
    kind: str                 # one of KINDS
    backend: str = "local"    # which writer saves here: "local" (a folder on this computer) or "graph" (worker B)
    root: str = ""            # local backend: the folder's absolute path
    shared: bool = False      # True when other people see what is saved (a SharePoint or team library): the first write per session asks
    detail: str = ""          # one short line for the list (the library's web address, the account)
    ref: str = ""             # backend-private id (Graph: drive and folder IDs), never shown to the model


@dataclass
class SaveResult:
    where: str                # where the file ended up: a full path, or a web address for a Graph place
    final_name: str           # the name actually used (may differ from the one asked for: "Budget (2).xlsx")
    notes: list[str] = field(default_factory=list)   # plain sentences for the tool's reply ("saved as ... because ... was open")


class Writer(Protocol):
    def save(self, filename: str, data: bytes, subfolder: str = "") -> SaveResult:
        """Store `data` as `filename` (a plain file name, no folders) under `subfolder` (relative, may be ""). Never overwrites a file
        that is locked or open: save under a new name and say so in `notes`. Raise PlaceError with a plain message on failure."""


_BAD_NAME = re.compile(r'[<>:"|?*\x00-\x1f\\/]')


_DEVICE = re.compile(r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?$", re.I)


def clean_filename(name: str) -> str:
    """A safe file name: no folders, no characters Windows refuses, no trailing dots or spaces. PlaceError when nothing is left."""
    base = _BAD_NAME.sub("_", os.path.basename(str(name).replace("\\", "/"))).strip().rstrip(". ")
    if not base:
        raise PlaceError("the file name is empty")
    if _DEVICE.match(base):
        raise PlaceError(f"'{base}' is a reserved Windows name; pick another file name")
    return base


def clean_subfolder(sub: str) -> str:
    """A relative folder path inside a place: no drive, no '..', no leading slash. '' for none."""
    parts = [p for p in re.split(r"[\\/]+", str(sub or "")) if p and p != "."]
    if any(p == ".." or ":" in p for p in parts):
        raise PlaceError("the folder must be a relative path inside the place (no '..' and no drive letter)")
    if any(_DEVICE.match(p.strip()) for p in parts):
        raise PlaceError("the folder name is a reserved Windows name; pick another")
    return "/".join(_BAD_NAME.sub("_", p).strip().rstrip(". ") or "_" for p in parts)


class PlaceRegistry:
    def __init__(self) -> None:
        self._providers: list[Callable[[], list[Place]]] = []
        self._writers: dict[str, Callable[[Place], Writer]] = {}

    def add_provider(self, fn: Callable[[], list[Place]]) -> None:
        self._providers.append(fn)

    def add_writer(self, backend: str, factory: Callable[[Place], Writer]) -> None:
        self._writers[backend] = factory

    def list_places(self) -> list[Place]:
        out: list[Place] = []
        seen: set[str] = set()
        for fn in self._providers:
            try:
                got = fn() or []
            except Exception:  # noqa: BLE001  a broken provider never breaks the list
                got = []
            for p in got:
                if p.name.lower() not in seen:
                    seen.add(p.name.lower())
                    out.append(p)
        return out

    def resolve(self, name: str) -> Place | None:
        want = str(name or "").strip().lower()
        if not want:
            return None
        for p in self.list_places():
            if p.name.lower() == want:
                return p
        return None

    def writer_for(self, place: Place) -> Writer:
        factory = self._writers.get(place.backend)
        if factory is None:
            raise PlaceError(f"saving to '{place.name}' is not available right now")
        return factory(place)

    def save(self, place: Place | str, filename: str, data: bytes, subfolder: str = "") -> SaveResult:
        if isinstance(place, str):
            found = self.resolve(place)
            if found is None:
                names = ", ".join(p.name for p in self.list_places()) or "none"
                raise PlaceError(f"unknown place '{place}'. Known places: {names}. Or give a path inside the project.")
            place = found
        return self.writer_for(place).save(clean_filename(filename), data, clean_subfolder(subfolder))


def unique_name(folder: Path, filename: str) -> str:
    """'Name.xlsx' if free, else 'Name (2).xlsx', 'Name (3).xlsx' ..."""
    stem, dot, ext = filename.rpartition(".")
    if not dot:
        stem, ext = filename, ""
    cand, n = filename, 2
    while (folder / cand).exists():
        cand = f"{stem} ({n}){'.' + ext if ext else ''}"
        n += 1
    return cand
