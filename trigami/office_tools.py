"""The three Office file tools (1.22.0): make_spreadsheet (.xlsx), make_document (.docx), make_slides (.pptx).

Each takes a JSON spec and a path inside the project, or a place (a OneDrive or SharePoint folder the OneDrive app syncs, or a Microsoft 365
location Worker B's Graph backend registers) plus a file name. The file is built in memory, then saved: inside the project through the
same path guard, undo copy and bookkeeping as write_file; into a place through its writer. The policy judges a project path exactly like a
write_file of that path (policy.py, `_office_check`)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from . import office_common, office_docx, office_pptx, office_xlsx, syncfolders, undo as _undo
from .office_common import SpecError
from .places import PlaceError, PlaceRegistry
from .syncfolders import LocalWriter
from .tools import ToolSpec

TOOL_NAMES = ("make_spreadsheet", "make_document", "make_slides")
EXT = {"make_spreadsheet": ".xlsx", "make_document": ".docx", "make_slides": ".pptx"}
ARG_KEYS = ("spec", "path", "place")

DESCRIPTIONS = {
    "make_spreadsheet": (
        "Make an Excel .xlsx from a JSON spec (use this, not your own code). spec: {sheets:[{name, header:[...], rows:[[...]], "
        "formats:{Column:currency|percent|date|integer|number}, totals:true, charts:[{type:column|bar|line|pie|scatter, title, x_title, "
        "y_title, categories:\"A2:A13\", values:\"B2:B13\"}]}]}. A value starting with = is a formula. Row 1 is the header."),
    "make_document": (
        "Make a Word .docx from a JSON spec (use this, not your own code). spec: {title, blocks:[{heading:text, level:1}, "
        "{paragraph:\"text with **bold** and *italic*\"}, {bullets:[...]}, {numbered:[...]}, {table:{header:[...], rows:[[...]]}}, "
        "{image:path}, {page_break:true}]}."),
    "make_slides": (
        "Make a PowerPoint .pptx from a JSON spec (use this, not your own code). spec: {title, slides:[{type:title, title, subtitle}, "
        "{type:bullets, title, bullets:[...]}, {type:table, title, header, rows}, {type:chart, title, chart:{type:column|bar|line|pie|"
        "scatter, categories:[...], series:[{name, values:[...]}]}}, {type:image, title, image:path}]}."),
}
COMMON = " path ends in {ext}. Or set place (a saved OneDrive or SharePoint place) and give a file name."


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


class OfficeTools:
    def __init__(self, toolbox):
        self.tb = toolbox
        self.places = PlaceRegistry()
        self.places.add_provider(lambda: syncfolders.synced_places())
        self.places.add_writer("local", LocalWriter)
        self.shared_ok: set[str] = set()  # shared libraries the person already approved a write to in this session

    # ---- tool table -------------------------------------------------------------------
    def specs(self) -> list[ToolSpec]:
        out = []
        for name in TOOL_NAMES:
            ext = EXT[name]
            params = {
                "type": "object",
                "properties": {
                    "spec": {"type": "object", "description": "the JSON spec described above"},
                    "path": {"type": "string", "description": f"file path ending in {ext}, or a file name when place is set"},
                    "place": {"type": "string", "description": "optional: the name of a saved place (OneDrive or SharePoint)"},
                },
                "required": ["spec", "path"],
                "additionalProperties": False,
            }
            out.append(ToolSpec(name, DESCRIPTIONS[name] + COMMON.format(ext=ext), params, self._func(name),
                                validator=self._validate, loose_schema=True))
        return out

    @staticmethod
    def _validate(args: dict) -> str:
        for k in args:
            if k not in ARG_KEYS:
                return f"unexpected argument '{k}'"
        if "spec" not in args or not isinstance(args["spec"], (dict, str)):
            return "argument 'spec' is required and must be a JSON object"
        if not isinstance(args.get("path"), str) or not args["path"].strip():
            return "argument 'path' is required and must be a string"
        if "place" in args and not isinstance(args["place"], str):
            return "argument 'place' must be a string"
        return ""

    def place_list_text(self) -> str:
        return syncfolders.places_text(self.places.list_places())

    def _func(self, name: str):
        def run(args: dict) -> str:
            try:
                return self.run(name, args)
            except (SpecError, PlaceError) as exc:
                return f"error: {exc}"
            except Exception as exc:  # noqa: BLE001  never a traceback to the model
                return f"error: could not make the file ({type(exc).__name__}: {str(exc)[:200]})"
        return run

    # ---- helpers ----------------------------------------------------------------------
    def _image(self, raw: object) -> Path:
        if not isinstance(raw, str) or not raw.strip():
            raise SpecError("an image needs a path")
        target, why, _r, _h = self.tb.guard.resolve(raw)
        if target is None:
            raise SpecError(f"image '{raw}': {why}")
        if not target.is_file():
            raise SpecError(f"image '{raw}' was not found")
        syncfolders.hydrate(target)
        return target

    def _build(self, name: str, spec: dict) -> tuple[bytes, str]:
        if name == "make_spreadsheet":
            from .graph.tools import formula_problem
            data, info = office_xlsx.build(spec, formula_problem)
            parts = [f"{n}: {_plural(r, 'row')} x {_plural(c, 'column')}" for n, r, c in info["sheets"]]
            text = f"{_plural(len(info['sheets']), 'sheet')} ({'; '.join(parts)}), {_plural(info['charts'], 'chart')}"
            if info["warnings"]:
                text += "\nWarnings: " + " | ".join(info["warnings"][:10])
            return data, text
        if name == "make_document":
            data, c = office_docx.build(spec, self._image)
            return data, (f"{_plural(c['headings'], 'heading')}, {_plural(c['paragraphs'], 'paragraph')}, {_plural(c['lists'], 'list')}, "
                          f"{_plural(c['tables'], 'table')}, {_plural(c['images'], 'image')}")
        data, c = office_pptx.build(spec, self._image)
        return data, (f"{_plural(c['slides'], 'slide')} ({_plural(c['charts'], 'chart')}, {_plural(c['tables'], 'table')}, "
                      f"{_plural(c['images'], 'image')})")

    def run(self, name: str, args: dict) -> str:
        spec = office_common.load_spec(args["spec"])
        ext = EXT[name]
        raw_path = args["path"].strip()
        place_name = args.get("place")
        if not raw_path.lower().endswith(ext):
            raise SpecError(f"the file name must end in {ext}")
        data, summary = self._build(name, spec)
        if place_name:
            norm = raw_path.replace("\\", "/")
            folder, _, fname = norm.rpartition("/")
            res = self.places.save(place_name, fname, data, folder)
            place = self.places.resolve(place_name)
            if place is not None and place.shared:
                self.shared_ok.add(place.name.lower())
            note = "".join(f"\n{n}." for n in res.notes)
            return f"Saved {res.where}\n{summary}{note}"
        target, why, _r, _h = self.tb.guard.resolve(raw_path, write=True)
        if target is None:
            return f"error: {why}"
        if target.is_dir():
            return "error: path is a directory"
        if target.is_file():
            early = self.tb.read_first_error({"path": raw_path})  # write_file's rule: an existing file the assistant has not read is not replaced
            if early:
                return early
        _undo.before_write(self.tb.root, target)
        target.parent.mkdir(parents=True, exist_ok=True)
        target2, why2, _r, _h = self.tb.guard.resolve(raw_path, write=True)  # re-check after the folders exist (a junction could be swapped in)
        if target2 is None:
            return f"error: {why2}"
        note = ""
        try:
            self.tb._write_atomic(target2, data)
        except PermissionError:  # open in Excel or locked: never overwrite, save beside it
            from .places import unique_name
            alt = target2.with_name(unique_name(target2.parent, target2.name))
            alt.write_bytes(data)
            note = f"\n'{target2.name}' is open or locked, so this was saved as '{alt.name}' instead."
            target2 = alt
        _undo.after_write(self.tb.root, target2)
        digest = hashlib.sha256(data).hexdigest()
        key = self.tb._seen_key(target2)
        self.tb._seen[key] = digest
        self.tb._created[key] = digest
        try:
            shown = os.path.relpath(target2, self.tb.root)
        except ValueError:
            shown = str(target2)
        return f"Saved {shown}\n{summary}{note}"
