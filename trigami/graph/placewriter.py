"""The Microsoft Graph backend for the save places of release 1.22.0 (`trigami/places.py`, Worker A): a place whose backend is "graph" is
the person's WRITE FOLDER on OneDrive or SharePoint (Settings > Microsoft 365). The Office tools build a file in memory and call
`GraphWriter.save`; this uploads it (one request up to 4 MB, an upload session above) into that folder or a folder below it.

    from trigami.graph.placewriter import register
    register(registry, home)          # adds the provider and the "graph" writer to a PlaceRegistry

Rules it keeps, the same as the file tools: only inside the write folder (every ID checked against it, never a typed path); never
overwrites (a name that exists becomes "Name (2).xlsx" on Microsoft's side, and the reply says so); program and macro file names are
refused; nothing here sends anything to other people. It returns plain `PlaceError` sentences."""

from __future__ import annotations

import io
from pathlib import Path

from . import GraphError
from . import config as C
from . import service as gsvc
from .tools import PROGRAM_SUFFIXES, UPLOAD_CAP, LARGE_UPLOAD_CAP, GraphTools, _q, valid_new_name


def _places():
    from .. import places           # worker A's module; imported when used, so this file loads on its own
    return places


def _tools(svc, cfg) -> GraphTools:
    return GraphTools(svc, None, None, cfg)


class GraphWriter:
    def __init__(self, place, home, service=None):
        self.place, self.home, self._svc = place, home, service

    def _fail(self, text: str):
        return _places().PlaceError(text)

    def save(self, filename: str, data: bytes, subfolder: str = ""):
        pl = _places()
        svc = self._svc or gsvc.get(self.home)
        ready, cfg = svc.tools_ready()
        if not ready or not cfg.can_write:
            raise pl.PlaceError("Microsoft 365 is not connected for saving. Sign in and choose a write folder in Settings.")
        drive, _, folder = str(self.place.ref).partition("|")
        if not (cfg.write_drive and cfg.write_item) or (drive, folder) != (cfg.write_drive, cfg.write_item):
            raise pl.PlaceError("This place is not your Microsoft 365 write folder (it may have changed). Choose it again.")
        if not isinstance(subfolder, str) or subfolder.count("/") > 7:
            raise pl.PlaceError("The folder inside the place must be a short relative path.")
        if not (C.valid_id(drive) and C.valid_id(folder)):
            raise pl.PlaceError("This Microsoft 365 place has no folder. Choose a write folder in Settings.")
        if not isinstance(data, (bytes, bytearray)) or len(data) > LARGE_UPLOAD_CAP:
            raise pl.PlaceError(f"The file is too big to save to Microsoft 365 (the limit is {LARGE_UPLOAD_CAP // (1024 * 1024)} MB).")
        try:
            name = valid_new_name(filename)
            if Path(name.rstrip(" .")).suffix.lower() in PROGRAM_SUFFIXES:
                raise GraphError("Program, script and macro-enabled files are not saved to Microsoft 365 this way.", "path_refused")
            gt = _tools(svc, cfg)
            meta = gt.confine(drive, folder, folder_only=True)     # the place is the write folder itself, checked by ID even under full write
            if not isinstance(meta.get("folder"), dict):
                raise GraphError("The place is not a folder.", "not_folder")
            parent = folder
            for seg in [s for s in subfolder.split("/") if s]:
                parent = self._ensure_folder(gt, drive, parent, seg)
            item = self._put_new(gt, drive, parent, name, bytes(data))
        except GraphError as exc:
            raise pl.PlaceError(str(exc)) from None
        final = str(item.get("name") or name)
        notes = [f"'{name}' already existed, so it was saved as '{final}'."] if final != name else []
        return pl.SaveResult(where=str(item.get("webUrl") or f"{self.place.name}/{final}")[:500], final_name=final, notes=notes)

    @staticmethod
    def _ensure_folder(gt: GraphTools, drive: str, parent: str, seg: str) -> str:
        """The ID of folder `seg` below `parent`, created when it is not there. Every lookup is by ID from the confined parent."""
        seg = valid_new_name(seg)
        r = gt.svc.call("GET", f"/drives/{drive}/items/{parent}:/{_q(seg)}?$select=id,folder")
        if r.status == 200:
            d = r.json()
            if isinstance(d.get("folder"), dict) and C.valid_id(d.get("id")):
                return d["id"]
            raise GraphError(f"'{seg}' exists and is not a folder.", "not_folder")
        if r.status != 404:
            gt._ok(r, "looking for the folder")
        made = gt._ok(gt.svc.call("POST", f"/drives/{drive}/items/{parent}/children",
                                  json={"name": seg, "folder": {}, "@microsoft.graph.conflictBehavior": "fail"}), "creating the folder")
        if not C.valid_id(made.get("id")):
            raise GraphError("Microsoft did not create the folder.", "failed")
        return made["id"]

    @staticmethod
    def _put_new(gt: GraphTools, drive: str, parent: str, name: str, data: bytes) -> dict:
        if len(data) <= UPLOAD_CAP:
            r = gt.svc.call("PUT", f"/drives/{drive}/items/{parent}:/{_q(name)}:/content?@microsoft.graph.conflictBehavior=rename",
                            content=data, headers={"Content-Type": "application/octet-stream"})
            return gt._ok(r, "saving the file")
        r = gt.svc.call("POST", f"/drives/{drive}/items/{parent}:/{_q(name)}:/createUploadSession",
                        json={"item": {"@microsoft.graph.conflictBehavior": "rename", "name": name}})
        return gt._send_fragments(r, io.BytesIO(data), len(data))


def graph_places(home, service=None):
    """The provider: the write folder as one place, only while signed in with write permission and a folder chosen."""
    def provide() -> list:
        pl = _places()
        svc = service or gsvc.get(home)
        ready, cfg = svc.tools_ready()
        if not ready or not (cfg.write_drive and cfg.write_item):
            return []
        where = "SharePoint" if cfg.write_on_sharepoint else "OneDrive"
        label = (cfg.write_path or "write folder").strip()[:80]
        return [pl.Place(name=f"Microsoft 365: {where} {label}", kind="sharepoint" if cfg.write_on_sharepoint else "graph",
                         # shared=True: others may see it and it leaves this computer, so the first save of a session asks
                         backend="graph", shared=True, detail=f"{where} folder {label} (your Microsoft 365 write folder)",
                         ref=f"{cfg.write_drive}|{cfg.write_item}")]
    return provide


def register(registry, home, service=None) -> None:
    """Add the Graph provider and writer to a `PlaceRegistry`."""
    registry.add_provider(graph_places(home, service))
    registry.add_writer("graph", lambda place: GraphWriter(place, home, service))
