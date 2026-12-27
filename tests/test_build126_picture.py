"""Build 126: a picture the model was shown counts as proof that it was read.

The finish check knew only commands (E) and tests (T), so a right answer read from a picture ended as "Not verified" after a wasted fix round.
The real session, policy, executor, agent and gate; only the model (scripted), the far end (files in memory) and the vision model are stand-ins."""

import hashlib

import pytest

from trigami import agent as agent_mod
from trigami import finishcheck as fc
from trigami.fallback import DayCounter, FallbackConfig, FallbackProvider
from trigami.gate import Gate
from trigami.providers import ProviderError

from .far_helpers import FarBox, add_machine, add_project, agent_of, open_run, standard_home
from .gate_helpers import call, say
from .test_build125_picture import FORMATS, READER, Vision, as_text, picture_bytes

TASK = "Fix clean() in words.py. Tell exactly which words are in frame.jpg."
FIX = "Fix clean() in words.py"
READ = "Tell exactly which words are in frame.jpg"
REPLY = f"R1 | {FIX} | E1\nR2 | {READ} | P1"
ANSWER = "Done. The words in frame.jpg are OPEN DAY."


@pytest.fixture(autouse=True)
def _no_reader(monkeypatch):
    monkeypatch.setattr("trigami.agent.spec_rules", lambda task: [])  # the goldfish reader is not what is tested here


class Scripted:
    """The run's model: finish-check calls get `reply`, the other calls the next step and then the answer."""

    def __init__(self, steps, reply=REPLY, refuses=False, text=False):
        self.steps, self.reply, self.refuses = [as_text(s) if text else s for s in steps], reply, refuses
        self.work, self.checks, self.seen = [], [], 0

    def chat(self, messages, tools, **kw):
        pictured = any(isinstance(p, dict) and p.get("type") == "image_url"
                       for m in messages if isinstance(m.get("content"), list) for p in m["content"])
        if pictured and self.refuses:
            raise ProviderError("this model does not support image input")
        self.seen += pictured
        if str(messages[0].get("content", "")).startswith("You check finished work"):
            self.checks.append(list(messages))
            return say(self.reply)
        self.work.append(list(messages))
        return self.steps.pop(0) if self.steps else say(ANSWER)

    def close(self):
        pass


def fix(on_box=True):
    host = {} if on_box else {"host": "box"}
    return [call("remote_write_file", path="/work/app/words.py", content="def clean(t):\n    return t.strip()\n", **host),
            call("remote_run", command="python3 check.py", **host)]


def frame(name="frame.jpg"):
    return call("remote_read_file", path=f"/work/app/{name}")  # a full path, as the machine's rules want it


@pytest.fixture
def lab(tmp_path):
    home, ws = standard_home(tmp_path / "home"), tmp_path / "ws"
    ws.mkdir()
    add_machine(home)
    add_project(home, ws, "box", "/work/app")
    opened = []

    def run(model, *, provider=None, task=TASK, files=None, text=False, **kw):
        far = FarBox(files or {"/work/app/frame.jpg": picture_bytes(), "/work/app/other.jpg": picture_bytes(color=(1, 2, 3))})
        s = open_run(home, ws, far, broker=kw.pop("broker", Vision("direct")), **kw)
        opened.append(s)
        events = []
        agent = agent_of(s, provider or model, text=text, events=events)
        out = agent.run(task)
        assert out.status == "done", out
        [checked] = [d for k, d in events if k == "finish_check"]
        assert checked["status"] == "checked", checked
        return agent, checked, out
    yield run
    for s in opened:
        s.close()


def evidence_of(checked):
    return [r["evidence"] for r in checked["requirements"]]


# ---- through the real loop -----------------------------------------------------------------------------------------------------
@FORMATS
def test_a_shown_picture_is_evidence_so_there_is_no_fix_round(lab, text):
    model = Scripted([*fix(), frame()], text=text)
    agent, checked, out = lab(model, text=text)
    assert checked["fix_round"] is False and checked["not_verified"] == 0 and len(model.checks) == 1
    assert evidence_of(checked)[1] == "the picture /work/app/frame.jpg on box was shown to the assistant (step 3)"
    assert "Not verified" not in out.final
    system, user = (m["content"] for m in model.checks[0])
    assert system == fc.SYSTEM + fc.PICTURE_RULE and fc.PICTURE_RULE.count("\n") == 1
    assert "\nP1 | step 3 | picture shown to the assistant | /work/app/frame.jpg on box\n</evidence_menu>" in user
    assert [r["path"] for r in agent.gate.pictures] == ["/work/app/frame.jpg"]


def test_a_picture_the_server_refuses_stays_not_verified(lab):
    model = Scripted([*fix(), frame()], refuses=True)
    agent, checked, out = lab(model)
    assert agent.gate.pictures == [] and checked["fix_round"] is True
    assert f"- {READ}" in out.final and "Not verified:" in out.final
    assert model.checks[0][0]["content"] == fc.SYSTEM and "P1 |" not in model.checks[0][1]["content"]
    assert model.checks[1][0]["content"] == fc.RECHECK_SYSTEM


def test_a_fallback_provider_that_drops_a_refused_picture_makes_no_record(lab, tmp_path):
    model = Scripted([*fix(), frame()], refuses=True)
    cfg = FallbackConfig(model="claude", on_down=True, mode="auto", daily_cap=5)
    provider = FallbackProvider(model, "m", lambda: pytest.fail("no hand-off"), "Claude", cfg, DayCounter(tmp_path))
    agent, checked, out = lab(model, provider=provider)
    assert agent.gate.pictures == [] and provider.left_pictures_out is False and f"- {READ}" in out.final


def test_a_picture_left_out_by_the_limit_makes_no_record(lab, monkeypatch):
    monkeypatch.setattr(agent_mod, "MAX_QUEUED_PICTURES", 1)
    from trigami.providers import AssistantTurn
    both = AssistantTurn(tool_calls=[frame("other.jpg").tool_calls[0], frame().tool_calls[0]])
    agent, checked, out = lab(Scripted([*fix(), both]))
    assert [r["path"] for r in agent.gate.pictures] == ["/work/app/other.jpg"] and f"- {READ}" in out.final


def test_a_picture_read_for_a_text_only_model_makes_no_record(lab):
    model = Scripted([*fix(), frame()])
    agent, checked, out = lab(model, broker=Vision("look", READER))
    assert agent.gate.pictures == [] and model.seen == 0 and f"- {READ}" in out.final


def test_the_recheck_gets_the_sentence_and_a_picture_shown_in_the_fix_round(lab):
    model = Scripted([*fix(), say(ANSWER), frame()], reply=f"R1 | {FIX} | E1\nR2 | {READ} | P1")
    agent, checked, out = lab(model)
    assert checked["fix_round"] is True and checked["not_verified"] == 0
    assert model.checks[0][0]["content"] == fc.SYSTEM
    assert model.checks[1][0]["content"] == fc.RECHECK_SYSTEM + fc.PICTURE_RULE


def test_a_page_of_a_document_proves_nothing(tmp_path):
    home, ws = standard_home(tmp_path / "home"), tmp_path / "ws"
    ws.mkdir()
    (ws / "report.pdf").write_bytes(picture_bytes(kind="PDF"))
    s = open_run(home, ws, broker=Vision("direct"))
    want = "Tell me what is in report.pdf"
    model = Scripted([call("write_file", path="a.py", content="X = 1\n"), call("view_document", path="report.pdf")],
                     reply=f"R1 | {want} | P1")
    events = []
    try:
        out = agent_of(s, model, events=events).run(f"Set X in a.py. {want}.")
    finally:
        s.close()
    [checked] = [d for k, d in events if k == "finish_check"]
    assert out.status == "done" and model.seen and evidence_of(checked) == [""] and checked["not_verified"] == 1


# ---- without a picture, nothing changes ----------------------------------------------------------------------------------------
def test_without_a_picture_the_instructions_and_the_menu_are_what_they_were(lab):
    model = Scripted(fix(), reply=f"R1 | {FIX} | E1")
    agent, checked, _out = lab(model, task=f"{FIX}.")
    system, user = (m["content"] for m in model.checks[0])
    assert user == (f"<request>\n{FIX}.\n</request>\n\n<evidence_menu>\n"
                    "E1 | step 2 | exit 0 | python3 check.py on box\n</evidence_menu>")
    assert agent.shell_records_for_carry()[-1]["tool"] == "remote_run"
    # taken from the commit before this change
    for text, digest in ((system, "fda0469944ba8366"), (fc.RECHECK_SYSTEM, "f45f326a7429652e"),
                         (fc.merged_system(True, True), "dba6fa027bbb90b1")):
        assert hashlib.sha256(text.encode()).hexdigest().startswith(digest)
    assert fc.merged_system(True, True, True).replace(fc.PICTURE_RULE, "") == fc.merged_system(True, True)


# ---- the menu ------------------------------------------------------------------------------------------------------------------
def shown(path, step=1, machine="box", **more):
    return {"tool": "picture", "call": step, "machine": machine, "path": path, **more}


def test_the_same_picture_is_listed_once_and_the_list_has_a_limit():
    gate = Gate()
    gate.pictures = [shown("a.jpg", 1), shown("b.jpg", 2), shown("a.jpg", 3), shown("a.jpg", 4, machine="")]
    menu = fc.build_menu(gate, None, [])
    assert menu.lines == ["P1 | step 2 | picture shown to the assistant | b.jpg on box",
                          "P2 | step 3 | picture shown to the assistant | a.jpg on box",
                          "P3 | step 4 | picture shown to the assistant | a.jpg"]
    gate.pictures = [shown(f"{i}|x\ny.jpg", i) for i in range(60)]
    menu = fc.build_menu(gate, None, [])
    assert len(menu.lines) == fc.T.FINISH_MENU_ITEMS and menu.lines[-1].endswith("| 59 x y.jpg on box")
    assert fc.parse_reply("R1 | x | p2, E1")[0].ids == ["P2", "E1"]


def test_a_resumed_run_still_has_the_pictures(lab):
    first, _checked, _out = lab(Scripted([*fix(), frame()]))
    carried = first.shell_records_for_carry()
    second = agent_mod.Agent.__new__(agent_mod.Agent)
    second.gate, second.shell_carry = Gate(), carried
    second._load_prior_shells()
    assert [r["tool"] for r in second.gate.prior_shells] == ["remote_run"]
    menu = fc.build_menu(second.gate, None, [])
    assert menu.lines[-1] == "P1 | earlier step 3 | picture shown to the assistant | /work/app/frame.jpg on box"


# ---- what a picture can prove ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("want", [
    READ, "Describe the photo", "Read the picture and tell me the time on it", "Tell me the time in frame.jpg",
    "Say what's on the screenshot", "What does the image show?", "Report the number on the label in the picture",
    "Tell me which words are written in FRAME.JPG", "Read the file frame.jpg and tell me the words", "List the colors in ./frame.jpg",
    "Tell me what the sign in the picture says", "Describe what is in camera/frame.jpg", "Tell the user which words are in frame.jpg",
    "Describe frame.jpg for me", "What is written in frame.jpg?", "What's written on the sign in the photo?", "Describe the picture to me",
    "Please describe the photo.", "Read frame.jpg and then tell me the words", "Describe the image, and say what color the car is",
    "Read the screenshot; report which error it gives", "What time is on the clock in frame.jpg", "Tell me which day the photo shows",
    "Say what is on the label in frame.jpg to the user", "Read frame.jpg for us", "List each name in the picture",
    "Tell me the words in camera/frame.jpg and also which color they are", "Report what the screenshot says",
    "Describe what you see in the photo", "What are the numbers in frame.jpg?", "Read the picture and tell me what is on the sign",
    "Describe the picture in frame.jpg", "Tell me if the photo is blurry",
])
def test_it_counts(want):
    assert fc.picture_proves(want, "camera/frame.jpg")


@pytest.mark.parametrize("want", [
    "sign in works", "the app reads the words in sign.png", "the program shows the text from the photo",
    "write a test for the picture reader", "Fix clean() so the words from the picture are joined", "Tell which words are in other.png",
    "Tell which words are in old-frame.jpg", "Tell which words are in frame.jpg and other.jpg", "List the words in frame.jpg in words.txt",
    "Describe the folder of frame.jpg", "Tell which words are in web/frame.jpg", "Say how many images were imported",
    "Which image formats are supported", "clean() tells what is in the picture", "The image should say what the user typed",
    "Report the total in the code", "The photo is shown on the page", "Describe the photo upload", "Save what the picture says",
    "Which photos are there", "frame.jpg", "Describe the result", "Put the photo in the report", "Sort the photo list by date",
    "Show which picture is selected", "The bot says what is in the photo", "The service tells which words are in the photo",
    "Describe the photo and put it in the report",
    "Read the words in frame.jpg and store them in the database", "Read the photo and fill in the spreadsheet",
    "Read frame.jpg and translate it into a text file", "Read the picture and email it to Bob",
    "Read the picture and log the words", "Read the picture and enter it in the ledger",
    "Tell me that the header is fixed in the screenshot", "Report that the logo was added to the picture",
    "In frame.jpg, read the words", "Look at the picture and report to the user what it says",
    "Tell me the time, date and place in frame.jpg", "Read frame.jpg, then email the words to Bob",
    "Describe the photo to Bob", "Read the words in the picture so the invoice gets paid", "Tell me what is in frame.jpg. Email it.",
    "Read frame.jpg & notify Bob", "Read frame.jpg - notify Bob", "Describe the photo while keeping the originals",
    "List the names from the photo in the spreadsheet", "Report the words from the picture in the database",
    "Tell me the logo in the picture was updated", "What was changed in the screenshot", "Say which file was renamed in the screenshot",
    "Read the invoice in frame.jpg and pay it", "Describe the photo before archiving it", "What should be done with the photo",
    "Read the picture using OCR", "Say the header is removed in the screenshot", "Tell me the photo was saved",
    "Tell which words are in frame.jpg on lab-pc", "Describe the photo on office-server", "What is written to the picture",
    "Report includes the photo", "List shows the image first", "Read-only mode hides the picture", "Describe the photo in the README",
    "Describe frame.jpg in the report", "Read the picture and list the names in the changelog", "Tell me the image is centered",
    "Say the header in the screenshot is blue now", "Report the photo has a border",
])
def test_it_does_not_count(want):
    assert not fc.picture_proves(want, "camera/frame.jpg")


def test_a_file_name_is_not_read_as_a_word():
    assert fc.picture_proves("Tell me what is in test.jpg", "test.jpg")
    assert fc.picture_proves("Describe the words in log.png", "log.png")


def test_a_picture_proves_no_figure_of_the_program():
    gate = Gate()
    gate.pictures = [shown("frame.jpg")]
    reqs = fc.parse_reply("R1 | The unpaid total is right | P1\nR2 | The app shows the count in frame.jpg | P1\n"
                          "R3 | Tell me the total in frame.jpg | P1")
    fc.verify(reqs, fc.build_menu(gate, None, []), "weak tests only")
    assert [r.verified for r in reqs] == [False, False, True]


@pytest.mark.parametrize("path, machine, want, counts", [
    ("frame.jpg", "office-server", "Tell exactly which words are in frame.jpg on office-server", True),
    ("frame.jpg", "office-server", "Describe the photo on Office-Server", True),
    ("frame.jpg", "office-server", "Tell exactly which words are in frame.jpg on lab-pc", False),
    ("frame.jpg", "box", "Describe the photo on box2", False),
    ("frame.jpg", "box", "Tell me the words in frame.jpg from lab-pc", False),
    ("frame.jpg", "box", "Tell me the words in frame.jpg from box", True),
    ("frame.jpg", "", "Describe the photo on box", False),
    (r"C:\Test Pictures\frame.jpg", "box", r"Tell which words are in C:\Test Pictures\frame.jpg on box", True),
    (r"C:\Test Pictures\frame.jpg", "box", "Describe frame.jpg", True),
    (r"C:\Test Pictures\frame.jpg", "box", r"Describe C:\Other Pictures\frame.jpg", False),
    ("/work/my photo.jpg", "box", "Describe my photo.jpg", True),
    ("/work/my photo.jpg", "box", "Read /work/my photo.jpg and tell me the words", True),
    ("/work/my photo.jpg", "box", "Describe photo.jpg", False),
    ("/work/app/frame.jpg", "box", "What is written in app/frame.jpg on box?", True),
    ("/work/app/frame.jpg", "box", "Describe web/frame.jpg", False),
    ("/work/app/frame.jpg", "box", "Describe frame.jpg.bak", False),
])
def test_the_path_and_the_machine_that_were_shown(path, machine, want, counts):
    assert fc.picture_proves(want, path, machine) is counts
