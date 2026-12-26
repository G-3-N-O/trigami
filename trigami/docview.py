"""`view_document` (build 72): look at the pages of a document the model made or was given.

A PDF is drawn page by page (pdfpages.py, PDFium). A Word, Excel or PowerPoint file is first made into a PDF from a copy kept in
a throwaway folder under `.trigami` (officeconv.py: installed Office, else LibreOffice), then drawn the same way. The pictures are
saved in `.trigami/pages` (where view_page puts its pictures) and reach the model by the same road as a page picture: straight to a
main model that can see, or through the `look` tool for a text-only one when a vision model is set up. A model with neither gets the
text of the document instead, and Office is not started for it.

The path is judged exactly as read_file's is (the toolbox guard here, the policy before the call): roots, hard-deny paths,
Braveheart's config-file rule, device and UNC refusals. The source file is only read; nothing is written beside it.
"""

from __future__ import annotations

import os
import re
import shutil
import time
import uuid
from pathlib import Path

from . import officeconv, officetrust, pdfpages
from .guard import link_below
from .looktool import NOTE_FOR_PICTURE
from .tools import ToolSpec, _obj

PAGES_FOLDER = ".trigami/pages"
TMP_FOLDER = ".trigami/docview-tmp"
KEEP_PICTURES = 24  # the newest pictures kept in the pages folder (view_page keeps 20 of its own)
RUN_PAGE_LIMIT = 80  # pictures one run may ask for in total (a loop that keeps asking is stopped)
STALE_SECONDS = 3600
OWN_PICTURE = re.compile(r"doc-[0-9a-f]{8}-p\d+\.png")  # the only pictures this tool ever deletes
OWN_WORKDIR = re.compile(r"[0-9a-f]{12}")  # the only throwaway folders this tool ever deletes
PDF_EXT = ".pdf"
TEXT_EXT = (".csv", ".tsv", ".txt", ".md", ".json", ".xml", ".html", ".htm", ".log")

DESCRIPTION = (
    "Look at the pages of a PDF, Word, Excel or PowerPoint file you made or were given, to check how it looks. "
    "pages like 1-3,5; at most 8 pages per call (4 by default). Plain text: use read_file.")


NEEDS_APPROVAL = ("Trigami did not open this Word, Excel or PowerPoint file in Office or LibreOffice: it is not a file the assistant made in "
                  "this task, it is not in a folder listed under Settings, Open with Office without asking, and the person did not approve "
                  "opening it. Ask the person to approve it (call view_document again and the approval card appears), or to add its "
                  "folder to that list.")


def _is_link(p: Path) -> bool:
    try:
        return p.is_symlink() or bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return True


def _page_words(numbers: list[int]) -> str:
    if len(numbers) > 2 and numbers == list(range(numbers[0], numbers[-1] + 1)):
        return f"{numbers[0]}-{numbers[-1]}"
    return ", ".join(str(n) for n in numbers)


class DocViewTools:
    """The `view_document` tool for one Toolbox. `env` (officeconv.Env) is replaced in tests so no program is ever started."""

    def __init__(self, toolbox, env: officeconv.Env | None = None) -> None:
        self.tb = toolbox
        self.env = env
        self._images: list[str] = []  # project-relative pictures from the last call, taken once by the executor
        self.pictures_made = 0
        self.last_meta: dict = {}
        self.safety_note = ""  # set when Braveheart "open all" opened a file the scanner failed; shown to the model, audited by the executor

    # ---- plumbing ---------------------------------------------------------------------------------------------------------
    def spec(self) -> ToolSpec:
        return ToolSpec("view_document", DESCRIPTION, _obj({
            "path": {"type": "string", "description": "the file, inside the project"},
            "pages": {"type": "string", "description": "optional, like 1-3,5"},
            "max_pages": {"type": "integer", "description": "optional, 1 to 8"},
        }, ["path"]), self.view_document)

    def begin_run(self) -> None:
        """A new run starts: the page-picture limit counts from zero (a Toolbox can outlive one run: a test rig, a job loop)."""
        self.pictures_made = 0
        self._images = []

    def take_images(self) -> list[str]:
        out, self._images = self._images, []
        return out

    @property
    def pages_dir(self) -> Path:
        return self.tb.root / PAGES_FOLDER

    def _sees(self) -> str:
        """"direct" (the main model reads pictures), "look" (a vision model reads them for it) or "none"."""
        br = getattr(self.tb, "browser", None)
        if getattr(br, "can_see", False):
            return "direct"
        if getattr(br, "look_ok", False):
            return "look"
        return "none"

    def _save(self, pages: list[tuple[int, bytes]], tag: str = "") -> list[str]:
        """`tag`: 8 hex digits for the name, so the same picture keeps its name (build 125); never written through a link of that name."""
        folder = self.pages_dir
        folder.mkdir(parents=True, exist_ok=True)
        if not tag or any(os.path.lexists(p) and _is_link(p) for p in (folder / f"doc-{tag}-p{n}.png" for n, _png in pages)):
            tag = uuid.uuid4().hex[:8]
        made: list[str] = []
        for number, png in pages:
            name = f"doc-{tag}-p{number}.png"
            (folder / name).write_bytes(png)
            made.append(f"{PAGES_FOLDER}/{name}")
        if link_below(self.tb.root, folder):  # a link on the way could lead the delete out of the project: nothing is pruned
            return made
        keep = {Path(m).name for m in made}
        old = sorted((p for p in folder.glob("doc-*.png") if OWN_PICTURE.fullmatch(p.name) and not _is_link(p)),
                     key=lambda p: p.stat().st_mtime)
        for p in old[:-KEEP_PICTURES]:
            if p.name not in keep:
                try:
                    p.unlink()
                except OSError:
                    pass
        return made

    def _sweep_stale(self, base: Path) -> None:
        """Old throwaway folders of this tool (named like the ones it makes) are removed; never through a link."""
        if link_below(self.tb.root, base):
            return
        try:
            for d in base.iterdir():
                if (OWN_WORKDIR.fullmatch(d.name) and not _is_link(d) and d.is_dir()
                        and time.time() - d.stat().st_mtime > STALE_SECONDS):
                    shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass

    # ---- the tool ---------------------------------------------------------------------------------------------------------
    def view_document(self, args: dict) -> str:
        # The executor sets this one-shot flag right before the call when the person approved the card for THIS call; it is read and
        # cleared here whatever happens next, so one yes opens one file once.
        self.safety_note = ""
        approved = bool(getattr(self.tb, "office_approved", False))
        self.tb.office_approved = False
        target, why, _root, _hard = self.tb.guard.resolve(args.get("path"))
        if target is None:
            return f"error: {why}"
        if not target.is_file():
            return "error: not a file"
        ext = target.suffix.lower()
        if ext in TEXT_EXT:
            return f"error: {target.name} is a plain text file: use read_file to read it."
        if ext != PDF_EXT and ext not in officeconv.KIND_OF_EXT:
            return ("error: view_document shows PDF, Word (.docx, .doc), Excel (.xlsx, .xls) and PowerPoint (.pptx, .ppt) files. "
                    "For a web page use view_page; for a picture the user attached use look.")
        try:
            size = target.stat().st_size
        except OSError:
            return "error: the file could not be read"
        if size > officeconv.MAX_SOURCE_BYTES:
            return "error: the file is larger than 100 MB, so it is not shown"
        pages_spec, max_pages = args.get("pages"), args.get("max_pages")
        route = self._sees()
        if self.pictures_made >= RUN_PAGE_LIMIT:
            return (f"error: {RUN_PAGE_LIMIT} page pictures were already made in this run. Describe what you found so far, or read the "
                    "text of the document instead.")
        try:
            if route == "none":  # no converter was tried, so no "install Office" hint: that is not why there are no pictures
                return self._text_result(target, ext, pages_spec, max_pages, "The model cannot see pictures and no vision model is set up, "
                                                                           "so here is the text of the document instead.", hint=False)
            data, via, note, hint = self._pdf_bytes(target, ext, approved=approved)
            if data is None:
                return self._text_result(target, ext, pages_spec, max_pages, note, hint=hint)
            rendered = pdfpages.render(data, pages_spec, max_pages)
        except pdfpages.PdfProblem as exc:
            return f"error: {exc}"
        except Exception as exc:  # noqa: BLE001  never let a bad document break the run
            return f"error: the document could not be shown ({type(exc).__name__})"
        rels = self._save(rendered.pages)
        self.pictures_made += len(rels)
        numbers = [n for n, _png in rendered.pages]
        self.last_meta = {"images": rels, "total": rendered.total, "pages": numbers}
        shown = f"Showing page{'s' if len(numbers) != 1 else ''} {_page_words(numbers)} of {rendered.total} of {target.name}"
        more = ""
        rest = rendered.total - len(numbers)
        if rest > 0:
            more = (f" To see other pages, call view_document again with pages (for example pages=\"{_next_range(numbers, rendered.total)}\"); "
                    f"at most {pdfpages.HARD_PAGES} pages per call.")
        via_text = f" (made into a PDF by {_via_name(via)})" if via else ""
        head = f"{shown}{via_text}. {rendered.note}"
        if self.safety_note:
            head = f"{self.safety_note} {head}"
        if route == "direct":
            self._images = list(rels)
            return f"{head}{'The pictures are attached.' if len(rels) != 1 else 'The picture is attached.'} Saved as {', '.join(rels)}.{more}"
        notes = " ".join(NOTE_FOR_PICTURE.format(path=r) for r in rels[:1])
        return (f"{head}The model cannot see images. The pictures are saved at {', '.join(rels)}. {notes} "
                f"Call it once per page you need.{more}")

    def _roots(self) -> list[Path]:
        """The folders a LibreOffice may not be run from: the project and every allowed root."""
        out = [Path(self.tb.root)]
        try:
            out.extend(Path(r) for r, _m in getattr(self.tb.guard.roots, "roots", ()))
        except Exception:  # noqa: BLE001
            pass
        return out

    def _home(self):
        h = getattr(getattr(self.tb.guard, "hard", None), "home", None)
        if h:
            return h
        from .config import config_home
        return config_home()

    def _trusted(self, target: Path) -> bool:
        return officetrust.is_trusted(self._home(), target, getattr(self.tb.guard, "hard", None))

    def _pdf_bytes(self, target: Path, ext: str, approved: bool = False) -> tuple[bytes | None, str, str, bool]:
        """(PDF bytes, how it was made, '', False) or (None, '', why there are none, whether to say what to install). A PDF is read
        straight; an Office file goes through a copy."""
        if ext == PDF_EXT:
            return target.read_bytes(), "", "", False
        base = self.tb.root / TMP_FOLDER
        base.mkdir(parents=True, exist_ok=True)
        self._sweep_stale(base)
        work = base / uuid.uuid4().hex[:12]
        work.mkdir()
        try:
            trusted = self._trusted(target)  # checked before the copy and again after it: both must hold for the file that was copied
            copy = work / f"source{ext}"
            shutil.copyfile(target, copy)  # a copy: Office and LibreOffice never open the person's own file
            trusted = trusted and self._trusted(target)
            try:  # an old-format file is handed on only when write_file made it in this run (and it still holds those bytes)
                own = bool(self.tb.made_by_write_file(target, content_of=copy))  # the copy's bytes, the ones handed on
            except Exception:  # noqa: BLE001
                own = False
            reason = officeconv.inspect_source(ext, copy, own=own)  # the scanner runs on the copy in every case, before anything else
            brave = bool(getattr(self.tb.guard, "open_all", False))
            mode = officetrust.get_mode(self._home()) if brave else ""  # read now, at copy time
            if reason:
                # Braveheart "open all" opens an OOXML file the scanner fails (the result says so, and the executor audits it); an old-format
                # file from elsewhere, and a file that is not the kind its ending says, stay text only.
                hard = reason == officeconv.LEGACY_NOT_OWN or ext in officeconv.LEGACY_EXT or reason.startswith("does not start like")
                if not (mode == "open_all" and not hard):
                    return None, "", officeconv.refusal_message(reason), False
                self.safety_note = f"Safety check: this file {reason}; opened with macros off and links not updated."
            # Opened only with one of: this call's approval, a file this run made (still those bytes), a listed folder, or Braveheart in
            # "open all" or "open only files that pass the check" (not "always ask"). Judged here on the copy, whatever the policy said
            # earlier (a file can change between the check and the copy).
            if not (approved or own or trusted or mode in ("open_all", "scan_pass")):
                return None, "", NEEDS_APPROVAL, False
            res = officeconv.convert(ext, copy, work, self.env or officeconv.Env(), blocked_roots=self._roots(), own=own, scanned=True)
            if res.pdf is None:
                return None, "", res.message or officeconv.INSTALL_HINT, res.hint or not res.message
            return res.pdf.read_bytes(), res.via, "", False
        finally:
            shutil.rmtree(work, ignore_errors=True)
            try:
                base.rmdir()  # only when nothing else is in it
            except OSError:
                pass

    def _text_result(self, target: Path, ext: str, pages_spec: object, max_pages: object, why: str, hint: bool = False) -> str:
        """The document as text: for a model that cannot see, or when no program here can draw the pages. `hint` adds the line that says
        what to install, and is set only when no converter was usable."""
        why = (why or "").strip()
        tip = f" {officeconv.INSTALL_HINT}" if hint and "install" not in why.lower() else ""
        if ext == PDF_EXT:
            try:
                total, pages = pdfpages.extract_text(target.read_bytes(), pages_spec, max_pages)
            except pdfpages.PdfProblem as exc:
                return f"error: {exc}"
            body = "\n\n".join(f"== Page {n} ==\n{t or '(no text on this page; it may be a scan or a picture)'}" for n, t in pages)
            nums = [n for n, _t in pages]
            return f"{why} Text of page(s) {_page_words(nums)} of {total} of {target.name}:\n{body}".strip()
        if ext in (".docx", ".xlsx", ".pptx"):
            text = officeconv.text_only(target, ext)
            if text:
                return (f"{why}{tip} Pictures of the pages are not available. This is the text of {target.name} "
                        f"(no layout, colors or pictures):\n{text}").strip()
            return f"{why}{tip} The text of {target.name} could not be read either.".strip()
        return f"{why}{tip} The old binary format ({ext}) cannot be read as text by Trigami.".strip()


def _next_range(shown: list[int], total: int) -> str:
    start = shown[-1] + 1
    return f"{start}-{min(total, start + pdfpages.DEFAULT_PAGES - 1)}" if start <= total else "1"


def _via_name(via: str) -> str:
    return {"microsoft-office": "Microsoft Office", "libreoffice": "LibreOffice"}.get(via, via)
