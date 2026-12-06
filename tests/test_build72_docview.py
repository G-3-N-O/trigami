"""Build 72 (1.14.0), feature A: `view_document`, the pages of a PDF, Word, Excel or PowerPoint file.

Fakes only. Office, LibreOffice, PowerShell, tasklist and taskkill are never started: an autouse fixture makes any attempt to start
one of them fail the test loudly, and every conversion goes through an injected `officeconv.Env`."""

from __future__ import annotations

import os
import re
import struct
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from trigami import attachments, docview, jobtree, officeconv, pdfpages
from trigami.config import RootSpec, Settings, with_braveheart
from trigami.executor import Executor
from trigami.guard import HardDeny
from trigami.officeconv import Env, RunOutcome
from trigami.policy import Policy
from trigami.tools import Toolbox

from . import office_files
from .test_policy import fake_which, public_resolver

FORBIDDEN = re.compile(r"powershell|pwsh|soffice|winword|excel|powerpnt|taskkill|tasklist|cmd\.exe", re.I)


@pytest.fixture(autouse=True)
def no_real_programs(monkeypatch):
    """Starting Office, LibreOffice, PowerShell or the process tools from a test is a bug: fail loudly."""
    real = subprocess.Popen

    def guard(argv, *a, **k):
        text = " ".join(str(x) for x in argv) if isinstance(argv, (list, tuple)) else str(argv)
        if FORBIDDEN.search(text):
            raise AssertionError(f"a test tried to start a real program: {text[:120]}")
        return real(argv, *a, **k)

    monkeypatch.setattr(subprocess, "Popen", guard)


# ---- builders ---------------------------------------------------------------------------------------------------------------
def make_pdf(pages: int = 3, w: int = 612, h: int = 792) -> bytes:
    objs = ["<< /Type /Catalog /Pages 2 0 R >>",
            "<< /Type /Pages /Kids [" + " ".join(f"{3 + i * 2} 0 R" for i in range(pages)) + f"] /Count {pages} >>"]
    for i in range(pages):
        n = 3 + i * 2
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w} {h}] /Contents {n + 1} 0 R /Resources << /Font << /F1 << /Type /Font "
                    "/Subtype /Type1 /BaseFont /Helvetica >> >> >> >>")
        stream = f"BT /F1 24 Tf 40 {max(h - 60, 10)} Td (Page {i + 1} hello) Tj ET"
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs):
        offs.append(len(out))
        out += f"{i + 1} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for o in offs:
        out += f"{o:010d} 00000 n \n".encode()
    return out + f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()


def png_size(png: bytes) -> tuple[int, int]:
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", png[16:24])


def make_docx(path: Path, paras=("First paragraph", "Second & last")) -> None:
    body = "".join(f"<w:p><w:r><w:t>{p.replace('&', '&amp;')}</w:t></w:r></w:p>" for p in paras)
    office_files.docx(body, link=False).write(path)


def make_xlsx(path: Path) -> None:
    cells = ('<c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row><row r="2"><c r="A2"><v>42</v></c><c r="B2" t="inlineStr"><is><t>ok</t></is></c>')
    office_files.xlsx(cells, strings=("Item", "Rent")).write(path)


def make_pptx(path: Path) -> None:
    office_files.pptx("Title slide", more=(("Second", "bullet"),)).write(path)


def snapshot(folder: Path) -> dict:
    return {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in folder.iterdir()}


@pytest.fixture
def ws(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    return root.resolve()


class ApprovedToolbox(Toolbox):
    """A toolbox whose view_document calls all count as approved by the person (build 72, 1.14.0: a file that is not this run's own or in
    a trusted folder only opens with the person's yes for that call). The tests that use it are about the converters, not about who may
    open a file; the tests of that rule (test_build72_office_trust.py) use a plain Toolbox."""
    office_approved = property(lambda self: True, lambda self, value: None)


def make_tb(ws: Path, *, route: str = "direct", env: Env | None = None, approved: bool = True) -> Toolbox:
    tb = (ApprovedToolbox if approved else Toolbox)(ws)
    tb.browser.can_see = route == "direct"
    tb.browser.look_ok = route == "look"
    tb.docview.env = env
    return tb


def no_office_env() -> Env:
    def boom(*a, **k):
        raise AssertionError("no program may be run")
    return Env(list_pids=lambda image: set(), kill_pid=boom, office_registered=lambda kind: False, find_soffice=lambda: None, run=boom,
               sleep=lambda s: None)


class FakeSystem:
    """A scripted computer: which Office programs run, what the fake PowerShell and soffice runs do."""

    def __init__(self, *, office=True, soffice=None, running=None):
        self.office, self.soffice = office, soffice
        self.running: dict[str, set[int]] = {k: set(v) for k, v in (running or {}).items()}
        self.runs: list[tuple] = []
        self.kills: list[tuple] = []
        self.mode = "ok"  # ok | timeout | timeout_two | timeout_nopid | error | leftover | leftover_other
        self.start_pid = 4242

    def env(self) -> Env:
        return Env(list_pids=lambda image: set(self.running.get(image, set())), kill_pid=self._kill,
                   office_registered=lambda kind: self.office, find_soffice=lambda: self.soffice, run=self._run, sleep=lambda s: None)

    def _kill(self, pid, image):
        self.kills.append((pid, image))
        self.running.get(image, set()).discard(pid)
        return True

    def _run(self, argv, env_vars, timeout):
        self.runs.append((list(argv), dict(env_vars), timeout))
        if env_vars.get("TRIGAMI_DOC_KIND"):
            kind = env_vars["TRIGAMI_DOC_KIND"]
            image = officeconv.IMAGE_NAME[kind]
            running = self.running.setdefault(image, set())
            if self.mode == "timeout_nopid":
                running.add(self.start_pid)
                return RunOutcome(None, "", timed_out=True)
            running.add(self.start_pid)
            Path(env_vars["TRIGAMI_DOC_PID"]).write_text(str(self.start_pid), encoding="ascii")
            if self.mode == "timeout":
                return RunOutcome(None, "", timed_out=True)
            if self.mode == "timeout_two":
                running.add(self.start_pid + 1)
                return RunOutcome(None, "", timed_out=True)
            if self.mode == "error":
                running.discard(self.start_pid)
                return RunOutcome(2, "ERROR The file is corrupt")
            Path(env_vars["TRIGAMI_DOC_OUT"]).write_bytes(make_pdf(5))
            if self.mode == "ok":
                running.discard(self.start_pid)  # Quit worked
            elif self.mode == "leftover_other":
                running.discard(self.start_pid)
                running.add(self.start_pid + 7)  # someone else's program appeared meanwhile
            return RunOutcome(0, "")
        # soffice
        outdir = Path(argv[argv.index("--outdir") + 1])
        if self.mode == "soffice_timeout":
            return RunOutcome(None, "", timed_out=True)
        (outdir / (Path(argv[-1]).stem + ".pdf")).write_bytes(make_pdf(2))
        return RunOutcome(0, "")


# ---- pdfpages ---------------------------------------------------------------------------------------------------------------
def test_pdf_pages_are_drawn_as_png_pictures():
    out = pdfpages.render(make_pdf(5), "2-3")
    assert out.total == 5 and [n for n, _ in out.pages] == [2, 3]
    for _n, png in out.pages:
        w, h = png_size(png)
        assert max(w, h) <= pdfpages.MAX_SIDE and w * h <= pdfpages.MAX_PIXELS
        assert max(w, h) >= 1500  # drawn big enough to read, not at 72 dpi


def test_a_huge_or_tiny_page_stays_inside_the_caps():
    big = pdfpages.render(make_pdf(1, 5000, 5000))
    w, h = png_size(big.pages[0][1])
    assert max(w, h) <= pdfpages.MAX_SIDE and w * h <= pdfpages.MAX_PIXELS
    tiny = pdfpages.render(make_pdf(1, 100, 80))
    w, h = png_size(tiny.pages[0][1])
    assert max(w, h) <= pdfpages.MAX_SIDE


def test_default_is_four_pages_and_the_hard_cap_is_eight():
    pdf = make_pdf(12)
    assert [n for n, _ in pdfpages.render(pdf).pages] == [1, 2, 3, 4]
    assert [n for n, _ in pdfpages.render(pdf, None, 99).pages] == list(range(1, 9))
    assert [n for n, _ in pdfpages.render(pdf, "1-12", 2).pages] == [1, 2]
    assert [n for n, _ in pdfpages.render(pdf, "1-12", 0).pages] == [1]
    assert [n for n, _ in pdfpages.render(pdf, "1-12", True).pages] == [1, 2, 3, 4]  # a boolean is not a count


@pytest.mark.parametrize("spec", ["abc", "3-1", "0", "1-x", "99", "1,,x", -2, True])
def test_bad_page_ranges_are_plain_errors(spec):
    with pytest.raises(pdfpages.PdfProblem):
        pdfpages.render(make_pdf(3), spec)


def test_pages_past_the_end_are_dropped_with_a_note():
    out = pdfpages.render(make_pdf(3), "2,3,9")
    assert [n for n, _ in out.pages] == [2, 3] and "past the end" in out.note


def test_damaged_pdf_is_a_plain_error():
    with pytest.raises(pdfpages.PdfProblem):
        pdfpages.render(b"%PDF-1.4 this is not a pdf")


def test_pdf_text_for_a_model_that_cannot_see():
    total, pages = pdfpages.extract_text(make_pdf(3), "2")
    assert total == 3 and pages == [(2, "Page 2 hello")]


# ---- the tool: PDF ----------------------------------------------------------------------------------------------------------
def test_direct_model_gets_pictures_queued_and_look_can_read_them(ws):
    (ws / "a.pdf").write_bytes(make_pdf(6))
    tb = make_tb(ws, route="direct")
    text = tb.specs["view_document"].func({"path": "a.pdf", "pages": "2-4"})
    assert "Showing pages 2-4 of 6 of a.pdf" in text and "attached" in text and "pages=" in text
    images = tb.take_images()
    assert len(images) == 3 and all(re.fullmatch(r"\.trigami/pages/doc-[0-9a-f]{8}-p[234]\.png", i) for i in images)
    assert tb.take_images() == []  # read once
    for rel in images:
        assert attachments.read(ws, rel)  # the look tool can read the same file


def test_look_route_names_the_pictures_and_queues_nothing(ws):
    (ws / "a.pdf").write_bytes(make_pdf(2))
    tb = make_tb(ws, route="look")
    text = tb.specs["view_document"].func({"path": "a.pdf"})
    assert "cannot see images" in text and 'look(image=".trigami/pages/doc-' in text
    assert tb.take_images() == []
    assert len(list((ws / ".trigami" / "pages").glob("doc-*.png"))) == 2


def test_a_model_with_no_eyes_gets_text_and_nothing_is_drawn(ws, monkeypatch):
    (ws / "a.pdf").write_bytes(make_pdf(2))
    monkeypatch.setattr(pdfpages, "render", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not draw")))
    tb = make_tb(ws, route="none")
    text = tb.specs["view_document"].func({"path": "a.pdf", "pages": "2"})
    assert "cannot see pictures" in text and "Page 2 hello" in text
    assert tb.take_images() == [] and not (ws / ".trigami" / "pages").exists()


def test_the_source_is_untouched_and_nothing_appears_beside_it(ws):
    (ws / "docs").mkdir()
    src = ws / "docs" / "a.pdf"
    src.write_bytes(make_pdf(3))
    os.utime(src, ns=(1_600_000_000_000_000_000, 1_600_000_000_000_000_000))
    before, listing = src.read_bytes(), snapshot(ws / "docs")
    tb = make_tb(ws)
    tb.specs["view_document"].func({"path": "docs/a.pdf"})
    assert src.read_bytes() == before and snapshot(ws / "docs") == listing


def test_view_document_args_and_file_kinds(ws):
    (ws / "n.csv").write_text("a,b\n1,2\n")
    (ws / "p.png").write_bytes(b"\x89PNG....")
    (ws / "dir").mkdir()
    tb = make_tb(ws)
    f = tb.specs["view_document"].func
    assert "use read_file" in f({"path": "n.csv"})
    assert f({"path": "p.png"}).startswith("error: view_document shows PDF")
    assert f({"path": "dir"}) == "error: not a file"
    assert f({"path": "missing.pdf"}) == "error: not a file"
    assert f({"path": "../x.pdf"}).startswith("error:")


def test_pages_in_a_run_are_limited(ws):
    (ws / "a.pdf").write_bytes(make_pdf(8))
    tb = make_tb(ws)
    tb.docview.pictures_made = docview.RUN_PAGE_LIMIT
    assert "already made" in tb.specs["view_document"].func({"path": "a.pdf"})


def test_old_pictures_are_pruned_but_never_this_calls_own(ws):
    folder = ws / ".trigami" / "pages"
    folder.mkdir(parents=True)
    for i in range(30):  # this tool's own old pictures (build 72 review: it prunes only files named like the ones it makes)
        (folder / f"doc-{i:08x}-p1.png").write_bytes(b"x")
        os.utime(folder / f"doc-{i:08x}-p1.png", (1_000_000 + i, 1_000_000 + i))
    (ws / "a.pdf").write_bytes(make_pdf(8))
    tb = make_tb(ws)
    tb.specs["view_document"].func({"path": "a.pdf", "max_pages": 8})
    names = {p.name for p in folder.glob("*.png")}
    assert len([n for n in names if n.startswith("doc-") and not n.startswith("doc-0000")]) == 8  # this call's own, none pruned
    assert len(names) <= docview.KEEP_PICTURES + 8


# ---- the tool: Office files --------------------------------------------------------------------------------------------------
def office_case(ws, ext="docx"):
    src = ws / f"report.{ext}"
    {"docx": make_docx, "xlsx": make_xlsx, "pptx": make_pptx}[ext](src)
    os.utime(src, ns=(1_600_000_000_000_000_000, 1_600_000_000_000_000_000))
    return src


@pytest.mark.parametrize("ext", ["docx", "xlsx", "pptx"])
def test_installed_office_is_used_first_on_a_copy_and_the_source_is_untouched(ws, ext):
    src = office_case(ws, ext)
    before, listing = src.read_bytes(), snapshot(ws)
    system = FakeSystem(office=True, soffice=r"C:\LO\soffice.exe")
    tb = make_tb(ws, env=system.env())
    text = tb.specs["view_document"].func({"path": src.name, "pages": "1-2"})
    assert "made into a PDF by Microsoft Office" in text and "Showing pages 1, 2 of 5" in text
    assert len(tb.take_images()) == 2
    assert len(system.runs) == 1 and system.kills == []  # no LibreOffice, nothing killed
    argv, env_vars, _timeout = system.runs[0]
    assert os.path.isabs(argv[0]) and argv[0].lower().endswith(os.path.join("system32", "windowspowershell", "v1.0", "powershell.exe"))
    assert "-EncodedCommand" in argv and "-NonInteractive" in argv
    assert env_vars["TRIGAMI_DOC_KIND"] == {"docx": "word", "xlsx": "excel", "pptx": "powerpoint"}[ext]
    assert Path(env_vars["TRIGAMI_DOC_SRC"]) != src and ".trigami" in env_vars["TRIGAMI_DOC_SRC"]  # a copy, not the file itself
    assert src.read_bytes() == before and snapshot(ws) == {**listing, ".trigami": snapshot(ws)[".trigami"]}
    assert os.stat(src).st_mtime_ns == 1_600_000_000_000_000_000
    assert not (ws / ".trigami" / "docview-tmp").exists()  # the throwaway folder is gone


def test_the_script_never_gets_paths_pasted_into_it_and_forces_macros_off():
    assert "$env:TRIGAMI_DOC_SRC" in officeconv.PS_SCRIPT
    assert "AutomationSecurity = 3" in officeconv.PS_SCRIPT and "DisplayAlerts" in officeconv.PS_SCRIPT
    assert "Quit()" in officeconv.PS_SCRIPT and "finally" in officeconv.PS_SCRIPT
    assert "Stop-Process" not in officeconv.PS_SCRIPT and "taskkill" not in officeconv.PS_SCRIPT.lower()
    assert re.search(r"Documents\.Open\(\$src, \$false, \$true", officeconv.PS_SCRIPT)  # read-only


@pytest.mark.parametrize("ext,image", [("docx", "WINWORD.EXE"), ("xlsx", "EXCEL.EXE"), ("pptx", "POWERPNT.EXE")])
def test_an_office_program_already_open_is_never_used_quit_or_killed(ws, ext, image):
    src = office_case(ws, ext)
    system = FakeSystem(office=True, soffice=r"C:\LO\soffice.exe", running={image: {777}})
    tb = make_tb(ws, env=system.env())
    text = tb.specs["view_document"].func({"path": src.name})
    assert "made into a PDF by LibreOffice" in text  # fell back
    assert system.kills == [] and all(r[1].get("TRIGAMI_DOC_KIND") is None for r in system.runs)  # no PowerShell run at all
    assert system.running[image] == {777}


def test_an_open_office_and_no_libreoffice_refuses_and_gives_text(ws):
    src = office_case(ws, "docx")
    system = FakeSystem(office=True, soffice=None, running={"WINWORD.EXE": {777}})
    tb = make_tb(ws, env=system.env())
    text = tb.specs["view_document"].func({"path": src.name})
    assert "already open" in text and "never closes your own windows" in text and "Microsoft Office or LibreOffice" in text
    assert "First paragraph" in text and "Second & last" in text
    assert system.runs == [] and system.kills == [] and tb.take_images() == []


def test_timeout_ends_only_the_process_this_call_started(ws):
    src = office_case(ws, "docx")
    system = FakeSystem(office=True, soffice=None, running={"WINWORD.EXE": set()})
    system.mode = "timeout"
    tb = make_tb(ws, env=system.env())
    text = tb.specs["view_document"].func({"path": src.name})
    assert system.kills == [(4242, "WINWORD.EXE")]
    assert "took longer" in text and "stopped it" in text


def test_timeout_with_two_new_processes_kills_nothing(ws):
    src = office_case(ws, "docx")
    system = FakeSystem(office=True, soffice=None)
    system.mode = "timeout_two"
    text = make_tb(ws, env=system.env()).specs["view_document"].func({"path": src.name})
    assert system.kills == [] and "could not tell which" in text


def test_timeout_without_a_recorded_pid_kills_nothing(ws):
    src = office_case(ws, "docx")
    system = FakeSystem(office=True, soffice=None)
    system.mode = "timeout_nopid"
    text = make_tb(ws, env=system.env()).specs["view_document"].func({"path": src.name})
    assert system.kills == [] and "could not tell which" in text


def test_a_program_that_did_not_quit_is_ended_but_only_if_it_is_the_one_we_started(ws):
    src = office_case(ws, "docx")
    system = FakeSystem(office=True, soffice=None)
    system.mode = "leftover"
    text = make_tb(ws, env=system.env()).specs["view_document"].func({"path": src.name})
    assert system.kills == [(4242, "WINWORD.EXE")] and "made into a PDF" in text
    other = FakeSystem(office=True, soffice=None)
    other.mode = "leftover_other"
    make_tb(ws, env=other.env()).specs["view_document"].func({"path": src.name})
    assert other.kills == []  # an unrelated new process is not ours


def test_office_failure_falls_back_to_libreoffice_then_to_text(ws):
    src = office_case(ws, "docx")
    system = FakeSystem(office=True, soffice=r"C:\LO\soffice.exe")
    system.mode = "error"
    text = make_tb(ws, env=system.env()).specs["view_document"].func({"path": src.name})
    assert "made into a PDF by LibreOffice" in text
    system2 = FakeSystem(office=True, soffice=None)
    system2.mode = "error"
    text2 = make_tb(ws, env=system2.env()).specs["view_document"].func({"path": src.name})
    assert "could not make a PDF" in text2 and "The file is corrupt" in text2 and "First paragraph" in text2


def test_libreoffice_runs_headless_with_a_private_profile_and_its_own_timeout(ws):
    src = office_case(ws, "pptx")
    system = FakeSystem(office=False, soffice=r"C:\LO\soffice.exe")
    tb = make_tb(ws, env=system.env())
    text = tb.specs["view_document"].func({"path": src.name})
    assert "made into a PDF by LibreOffice" in text and system.kills == []
    argv, env_vars, timeout = system.runs[0]
    assert argv[0] == r"C:\LO\soffice.exe" and "--headless" in argv and "--convert-to" in argv and "pdf" in argv
    profile = next(a for a in argv if a.startswith("-env:UserInstallation="))
    assert profile.startswith("-env:UserInstallation=file:///") and ".trigami" in profile
    assert ".trigami" in argv[argv.index("--outdir") + 1] and env_vars == {} and timeout == officeconv.CONVERT_TIMEOUT
    assert Path(argv[-1]) != src  # the copy
    assert not (ws / ".trigami" / "docview-tmp").exists()


def test_libreoffice_timeout_is_a_plain_message(ws):
    src = office_case(ws, "docx")
    system = FakeSystem(office=False, soffice=r"C:\LO\soffice.exe")
    system.mode = "soffice_timeout"
    text = make_tb(ws, env=system.env()).specs["view_document"].func({"path": src.name})
    assert "LibreOffice took longer" in text and system.kills == []
    assert not (ws / ".trigami" / "docview-tmp").exists()


def test_no_converter_says_what_to_install_and_gives_text(ws):
    for ext, needle in (("docx", "Second & last"), ("xlsx", "Rent\t") , ("pptx", "bullet")):
        src = office_case(ws, ext)
        text = make_tb(ws, env=no_office_env()).specs["view_document"].func({"path": src.name})
        assert "Microsoft Office or LibreOffice" in text and needle.split("\t")[0] in text, ext
    text = make_tb(ws, env=no_office_env()).specs["view_document"].func({"path": "report.xlsx"})
    assert "== Budget ==" in text and "Item\tRent" in text and "42\tok" in text
    old = ws / "old.doc"
    old.write_bytes(officeconv.OLE2_MAGIC + b" binary")
    text = make_tb(ws, env=no_office_env()).specs["view_document"].func({"path": "old.doc"})
    assert "not drawn" in text and "Save it as .docx" in text and "binary format" in text  # old format from elsewhere: no converter, text message only


def test_a_text_only_model_never_starts_office(ws):
    src = office_case(ws, "docx")
    system = FakeSystem(office=True, soffice=r"C:\LO\soffice.exe")
    tb = make_tb(ws, route="none", env=system.env())
    text = tb.specs["view_document"].func({"path": src.name})
    assert "First paragraph" in text and system.runs == []


def test_the_text_reader_is_bounded_and_survives_garbage(ws):
    bad = ws / "bad.docx"
    bad.write_bytes(b"not a zip")
    assert officeconv.text_only(bad, ".docx") == ""
    big = ws / "big.docx"
    make_docx(big, paras=["x" * 500] * 100)
    assert len(officeconv.text_only(big, ".docx")) <= officeconv.TEXT_LIMIT + 40


def test_run_ends_only_its_own_job_on_a_timeout(monkeypatch):
    log = []

    class Proc:
        returncode = None
        n = 0

        def communicate(self, timeout=None):
            self.n += 1
            if self.n == 1:
                raise subprocess.TimeoutExpired("x", timeout)
            return ("late", None)

        def kill(self):
            log.append("proc.kill")

    class Job:
        def terminate(self):
            log.append("job.terminate")

        def close(self):
            log.append("job.close")

    monkeypatch.setattr(jobtree, "spawn", lambda argv, **kw: (Proc(), Job(), ""))
    out = officeconv._run(["x"], {}, 0.01)
    assert out.timed_out and log == ["job.terminate", "job.close"]


# ---- policy parity with read_file --------------------------------------------------------------------------------------------
BS = chr(92)


@pytest.fixture
def world(tmp_path):
    base = tmp_path.resolve()
    ws = base / "ws"
    home = base / "cfg home"
    outside = base / "outside"
    ro = base / "readonly"
    for d in (ws, home, outside, ro, ws / ".ssh"):
        d.mkdir(parents=True, exist_ok=True)
    files = {"inside": ws / "in.pdf", "outside": outside / "out.pdf", "readonly": ro / "ro.pdf", "ssh": ws / ".ssh" / "a.pdf",
             "secret": ws / "id_rsa", "hard": home / "x.pdf", "gui": home / "gui.json", "config": home / "config.toml"}
    for p in files.values():
        p.write_bytes(make_pdf(1))
    from trigami.wisdom import _key_file
    key = _key_file().parent / "approval.key"
    return SimpleNamespace(base=base, ws=ws, home=home, files=files, key=key)


def policy_for(w, kind):
    hard = HardDeny.build(w.home)
    if kind == "brave":
        s = with_braveheart(Settings())
    elif kind == "trusted":
        s = Settings(profile="trusted-machine", roots=(RootSpec("*", "rw"),))
    else:
        s = Settings(roots=(RootSpec(str(w.ws), "rw"), RootSpec(str(w.base / "readonly"), "ro")))
    return Policy(w.ws, settings=s, hard_deny=hard, resolver=public_resolver, which=fake_which)


def paths_for(w):
    f = w.files
    return [str(f["inside"]), "in.pdf", str(f["outside"]), "../outside/out.pdf", str(f["readonly"]), str(f["ssh"]), str(f["secret"]),
            str(f["hard"]), str(f["gui"]), str(f["config"]), str(w.key), str(w.key.parent),
            BS * 2 + "?" + BS + "C:" + BS + "Windows" + BS + "a.pdf", BS * 2 + "." + BS + "pipe" + BS + "x", "//?/C:/Windows/a.pdf",
            BS * 2 + "server" + BS + "share" + BS + "a.pdf", "//server/share/a.pdf", BS * 2 + "localhost" + BS + "c$" + BS + "a.pdf",
            "C:" + BS + "Windows" + BS + "a.pdf", "a.pdf:stream", "CON.pdf", "", "   ", None]


@pytest.mark.parametrize("kind", ["safe", "trusted", "brave"])
def test_view_document_gets_exactly_read_files_verdict(world, kind):
    pol = policy_for(world, kind)
    for p in paths_for(world):
        a = pol.check("read_file", {"path": p})
        b = pol.check("view_document", {"path": p})
        assert (a.verdict, a.rule, a.locked) == (b.verdict, b.rule, b.locked), (kind, p, a, b)
        c = pol.check("view_document", {"path": p, "pages": "1-2", "max_pages": 3})
        assert (a.verdict, a.rule) == (c.verdict, c.rule), (kind, p)


def test_the_refusals_are_the_ones_we_expect(world):
    safe, brave = policy_for(world, "safe"), policy_for(world, "brave")
    f = world.files
    for key in ("outside",):
        assert safe.check("view_document", {"path": str(f[key])}).verdict == "deny"
    assert safe.check("view_document", {"path": str(f["hard"])}).rule == "hard_deny"
    assert safe.check("view_document", {"path": str(world.key)}).rule == "hard_deny"
    assert safe.check("view_document", {"path": BS * 2 + "?" + BS + "C:" + BS + "a.pdf"}).verdict == "deny"
    assert safe.check("view_document", {"path": BS * 2 + "server" + BS + "share" + BS + "a.pdf"}).verdict == "deny"
    assert safe.check("view_document", {"path": str(f["secret"])}).rule == "file.sensitive"
    assert safe.check("view_document", {"path": "in.pdf"}).verdict == "allow"
    # Braveheart skips the path rules, but never lets a tool read the key folder or the page's sign-in token
    assert brave.check("view_document", {"path": str(world.key)}).rule == "braveheart.config_file"
    assert brave.check("view_document", {"path": str(f["gui"])}).rule == "braveheart.config_file"
    assert brave.check("view_document", {"path": "in.pdf"}).verdict == "allow"


@pytest.mark.parametrize("args", [{"path": "a.pdf", "extra": 1}, {"path": "a.pdf", "pages": 3}, {"path": "a.pdf", "pages": "1" * 300},
                                  {"path": "a.pdf", "max_pages": "2"}, {"path": "a.pdf", "max_pages": True}, {}])
def test_bad_arguments_are_denied_by_the_policy(world, args):
    assert policy_for(world, "safe").check("view_document", args).verdict == "deny"


def test_the_toolbox_guard_refuses_what_read_file_refuses(world):
    pol = policy_for(world, "safe")
    tb = Toolbox(world.ws, guard=pol.guard)
    tb.browser.can_see = True
    for p in paths_for(world):
        r = tb.specs["read_file"].func({"path": p}) if isinstance(p, str) and p.strip() else None
        if r is None or not r.startswith("error:") or "not a file" in r:
            continue
        v = tb.specs["view_document"].func({"path": p})
        assert v == r, (p, r, v)


def test_through_the_executor_a_refused_document_never_runs(world, monkeypatch):
    pol = policy_for(world, "safe")
    tb = Toolbox(world.ws, guard=pol.guard)
    tb.browser.can_see = True
    monkeypatch.setattr(pdfpages, "render", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not run")))
    ex = Executor(pol, tb, lambda *a: False)
    res = ex.run("view_document", {"path": str(world.files["outside"])})
    assert res.status == "denied" and res.images == ()
    res = ex.run("view_document", {"path": str(world.files["hard"])})
    assert res.status == "denied"
    res = ex.run("view_document", {"path": "in.pdf", "bogus": 1})
    assert res.status == "invalid"


def test_through_the_executor_the_pictures_come_back_in_the_result(world):
    pol = policy_for(world, "safe")
    tb = Toolbox(world.ws, guard=pol.guard)
    tb.browser.can_see = True
    (world.ws / "in.pdf").write_bytes(make_pdf(3))
    res = Executor(pol, tb, lambda *a: False).run("view_document", {"path": "in.pdf"})
    assert res.status == "ok" and len(res.images) == 3 and res.image == res.images[0]


def open_it(tmp_path, ctx: int = 65536, **kw):
    from trigami.registry import ModelEntry
    from trigami.session import open_session
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    entry = ModelEntry(name="m", base_url="http://127.0.0.1:9/v1", context_window=ctx, tool_mode="text")
    s = open_session(entry=entry, registry={"m": entry}, reg_path=tmp_path / "models.toml", workspace=tmp_path / "ws", home=tmp_path / "home",
                     settings=Settings(), confirm=lambda t, a, r: False, fallback=False, trust_env=False, **kw)
    return s


def test_the_tool_is_on_by_default_and_the_user_can_switch_it_off(tmp_path):
    on = open_it(tmp_path / "a")
    try:
        assert "view_document" in on.toolbox.specs
        assert on.policy.check("view_document", {"path": "a.pdf"}).rule != "tool.unknown"
    finally:
        on.close()
    off = open_it(tmp_path / "b", tools_off=["view_document"])
    try:
        assert "view_document" not in off.toolbox.specs
        assert off.executor.run("view_document", {"path": "a.pdf"}).kind == "unknown_tool"
    finally:
        off.close()


def test_a_tiny_window_has_no_room_for_it_like_recall(tmp_path):
    from trigami.session import make_agent, tune_session
    s = open_it(tmp_path / "t", ctx=4096)
    try:
        make_agent(s, tune_session(s, trust_env=False), max_steps=10, compact_at=80)
        assert "view_document" not in s.toolbox.specs and "recall" not in s.toolbox.specs
    finally:
        s.close()
    big = open_it(tmp_path / "u", ctx=65536)
    try:
        make_agent(big, tune_session(big, trust_env=False), max_steps=10, compact_at=80)
        assert "view_document" in big.toolbox.specs
    finally:
        big.close()
