"""Build 125, part B: a project can work on another machine.

The real session, policy, executor, agent, tracker, gate and finish check, put together the way every front end does it; only the model
(scripted) and the far end of the connection (files in memory) are stand-ins. Cause 4 of docs/builds/BUILD125_PLAN.md is here too: a task that
names no machine left the remote tools out of the list."""

import json
import re
from dataclasses import replace

import pytest

from trigami import textmode, toolgroups, workplace
from trigami.config import ConfigError, Settings
from trigami.remote.store import HostStore

from .far_helpers import HERE, PIN, FarBox, add_machine, add_project, agent_of, open_run, standard_home, system_of, with_shell
from .gate_helpers import call, say
from .test_b85_stuck import Model

FORMATS = pytest.mark.parametrize("text", [False, True], ids=["native", "text"])
CAUSE_4 = "The working camera index is 1, backend CAP_DSHOW. Make the program use it and check that it starts."
CHECK = "cd /work && python3 -m pytest"
TRACE = "Traceback (most recent call last):\n  File \"calc.py\", line 9\nAssertionError: total is 41, expected 42\n1 failed in 0.1s"
LOCAL = {"shell", "read_file", "write_file", "edit_file", "make_spreadsheet", "make_document", "make_slides", "view_page"}
LOCAL_WORD = re.compile(r"(?<![\w-])(?:shell|read_file|write_file|edit_file)(?![\w-])")


@pytest.fixture(autouse=True)
def _name(monkeypatch):
    monkeypatch.setattr("socket.gethostname", lambda: HERE)


@pytest.fixture
def place(tmp_path):
    """A project on the machine "box", in /work/app, and the old copy of it on this computer."""
    home, ws = standard_home(tmp_path / "home"), tmp_path / "ws"
    (ws / "tests").mkdir(parents=True)
    (ws / "calc.py").write_bytes(b"VALUE = 1  # the old copy here\n")
    (ws / "tests" / "test_calc.py").write_bytes(b"def test_value():\n    assert False, 'the copy here was tested'\n")
    (ws / "AGENTS.md").write_bytes(b"Always answer in the old copy's way.\n")
    add_machine(home)
    add_project(home, ws, "box", "/work/app")
    return home, ws


def far_app():
    """A program on the machine whose check passes once VALUE is 42."""
    far = FarBox({"/work/app/calc.py": "VALUE = 1\nNAME = 'app'\n"})
    far.on_run = lambda command: ((0, "3 passed in 0.1s") if b"VALUE = 42" in far.files["/work/app/calc.py"] else (1, TRACE)) if "pytest" in command else (0, "ok")
    return far


def _name_of(tool):
    return tool.get("name") or tool["function"]["name"]


def written(turn, more=()):
    """A native tool call as a model without tool calls writes it."""
    first, *rest = [{"tool": tc.name, "args": tc.arguments} for t in (turn, *more) for tc in t.tool_calls]
    return say("```json\n" + json.dumps({**first, **({"also": rest} if rest else {})}) + "\n```")


def scripted(steps, text):
    return Model(lambda messages, n: (written(steps[n - 1]) if text else steps[n - 1]) if n <= len(steps) else say("Done: calc.py gives 42 on box."))


def snapshot(ws):
    return {p.relative_to(ws).as_posix(): p.read_bytes() for p in ws.rglob("*") if p.is_file() and ".trigami" not in p.parts}


# ---- the tool list and the prompt ----------------------------------------------------------------------------------------------
def test_cause_4_a_task_that_names_no_machine_keeps_the_remote_tools(place):
    home, ws = place
    s = open_run(home, ws, FarBox())
    try:
        assert "remote_run" in toolgroups.decide(s.toolbox.specs, CAUSE_4)  # by the words alone they would be left out
        _system, tools = system_of(s, task=CAUSE_4)
        names = {_name_of(t) for t in tools}
        assert {n for n in s.toolbox.specs if n.startswith("remote_")} <= names and "remote_edit_file" in names
        assert not names & LOCAL
        assert {"browse", "fetch_url", "remember", "decide"} <= names
    finally:
        s.close()


@FORMATS
@pytest.mark.parametrize("task", [CAUSE_4, "Look at the web page, the Word file and the pdf.", "Fix the script on box."])
def test_the_tools_of_this_computer_are_never_offered(place, text, task):
    home, ws = place
    s = open_run(home, ws, FarBox())
    try:
        system, tools = system_of(s, text=text, task=task)
        listed = {_name_of(t) for t in tools} | set(re.findall(r"^- (\w+): ", system, re.M))
        assert {"remote_run", "remote_read_file"} <= listed and not listed & LOCAL, listed & LOCAL
        assert LOCAL_WORD.sub("", system) == system  # and no other line of the prompt tells the model to use one
        agent = agent_of(s, Model(None), text=text)
        agent.is_job = True  # a job keeps every optional group: not these
        assert not {n for n in s.toolbox.specs if n not in agent._decide_tools(task)} & LOCAL
    finally:
        s.close()


@FORMATS
def test_the_prompt_says_where_the_project_is(place, text):
    home, ws = place
    (ws / ".trigami").mkdir()
    (ws / ".trigami" / "PLAN.md").write_text("1. make it 42\n")
    s = open_run(home, ws, FarBox())
    try:
        system, _tools = system_of(s, text=text)
        said = next(p for p in system.split("\n\n") if p.startswith("Where you work: "))
        for part in ("box", "(Linux or Mac)", "/work/app", HERE, "not the project"):
            assert part in said, part
        assert "10.0.0.5" not in said and "claude" not in said
        assert "make it 42" in system  # the plan is about the project
        assert "calc.py" not in system and not (ws / ".trigami" / "MAP.md").exists()  # the map is about the copy here
    finally:
        s.close()


def test_the_host_may_be_left_out_of_a_call(place):
    home, ws = place
    other = ws.parent / "other"
    other.mkdir()
    s, plain = open_run(home, ws, FarBox()), open_run(home, other, FarBox())
    try:
        for name, spec in s.toolbox.specs.items():
            if name.startswith("remote_"):
                assert "host" not in spec.parameters["required"] and "host" in plain.toolbox.specs[name].parameters["required"]
                assert "left out it is box" in spec.parameters["properties"]["host"]["description"]
        assert toolgroups._host_names(s.toolbox.specs) == toolgroups._host_names(plain.toolbox.specs) == ["box"]
        schema = json.dumps(textmode.call_schema(toolgroups.view(s.toolbox, frozenset())))
        assert '"required": ["command"]' in schema
    finally:
        s.close()
        plain.close()


# ---- a whole run ----------------------------------------------------------------------------------------------------------------
@FORMATS
def test_a_run_works_on_the_machine_from_start_to_end(place, text):
    """Reads and edits a file there, a check fails, then passes; the tracker, the gate and the finish check see it; the copy here is untouched."""
    home, ws = place
    before, far, seen, events = snapshot(ws), far_app(), {}, []
    s = open_run(home, ws, far, settings=Settings(shell="allow"))
    with_shell(s, lambda a: pytest.fail("a command ran on this computer"))

    def edit(old, new):
        return call("remote_edit_file", path="/work/app/calc.py", old_text=f"VALUE = {old}", new_text=f"VALUE = {new}")
    steps = [call("remote_read_file", path="/work/app/calc.py"), edit(1, 41), call("remote_run", command=CHECK), edit(41, 42),
             call("remote_run", command=CHECK)]

    def rule(messages, n):
        a, st = agent, agent._tracker._open_streak()
        if n == 4:
            seen["failing"], seen["green"], seen["files"] = st and st.n, a.gate.tests_green(), a._tracker._files
        if n == 6:
            seen["after"], seen["green after"] = st, a.gate.tests_green()
        if n <= len(steps):
            return written(steps[n - 1]) if text else steps[n - 1]
        return say("Done: calc.py gives 42 on box.")
    model = Model(rule)
    agent = agent_of(s, model, text=text, events=events)
    try:
        res = agent.run(CAUSE_4)
        rows = [json.loads(x) for x in (home / "audit.jsonl").read_text().splitlines()] if (home / "audit.jsonl").exists() else []
    finally:
        s.close()
    assert res.status == "done", res.final
    assert far.text("/work/app/calc.py").startswith("VALUE = 42\n")
    assert set(far.hosts) == {"box"} and far.commands == [CHECK, CHECK]
    assert (seen["failing"], seen["green"], seen["files"]) == (1, False, 1)
    assert (seen["after"], seen["green after"]) == (None, True)
    menu = str(model.calls[-1])
    assert "evidence_menu" in menu and f"exit 0 | {CHECK} on box | 3 passed" in menu  # the finish check looked at the run on box
    assert "test_value" not in menu
    assert snapshot(ws) == before
    assert {p.name for p in (ws / ".trigami").rglob("*")} <= {"PLAN.md", "DECISIONS.md"}  # no copy, map or snapshot of the folder here
    # the page, the card and the log name the machine although the model did not
    calls = [d for k, d in events if k == "tool"]
    assert [c["args"].get("host") for c in calls] == ["box"] * 5
    assert all(r["args"].get("host") == "box" for r in rows if str(r.get("tool", "")).startswith("remote_"))
    # ... and the model's own replies stay as it wrote them, or the server would read the whole prompt again
    assert not [m for m in model.calls[-2] if m["role"] == "assistant" and '"host"' in json.dumps([m.get("content"), m.get("tool_calls")]).replace("\\", "")]
    # nothing the harness wrote sends the model to a tool of this computer
    for m in max(model.calls, key=len):
        assert not LOCAL_WORD.search(str(m.get("content"))), m
    assert res.facts["written"] == ["box: /work/app/calc.py"] and res.facts["remote_written"] == []
    assert res.facts["tests"] == "passed"
    assert res.facts["checks_not_run"].startswith("This project is on box, so Trigami did not run its tests again at the end")


@FORMATS
def test_a_done_with_a_failing_check_there_is_sent_back(place, text):
    home, ws = place
    s = open_run(home, ws, far_app())
    model = scripted([call("remote_edit_file", path="/work/app/calc.py", old_text="VALUE = 1", new_text="VALUE = 41"), call("remote_run", command=CHECK)], text)
    agent = agent_of(s, model, text=text)
    try:
        agent.run(CAUSE_4)
    finally:
        s.close()
    assert any(CHECK in str(m["content"]) for m in model.calls[-1] if m["role"] == "user")


def test_a_check_that_passed_before_the_last_edit_proves_nothing(place):
    """There is no edit review for files on another machine, so the finish check itself drops a run from before the last change there."""
    home, ws = place
    s = open_run(home, ws, far_app())
    model = scripted([call("remote_edit_file", path="/work/app/calc.py", old_text="VALUE = 1", new_text="VALUE = 42"), call("remote_run", command=CHECK),
                      call("remote_edit_file", path="/work/app/calc.py", old_text="'app'", new_text="'camera'")], False)
    try:
        agent_of(s, model).run(CAUSE_4)
    finally:
        s.close()
    menu = next(str(m) for m in model.calls if "evidence_menu" in str(m))
    assert f"{CHECK} on box | 3 passed (before source change, no longer evidence)" in menu


@pytest.mark.parametrize("name", ["NO_WORK_NUDGE", "LENGTH_RUNAWAY_WRITE", "LENGTH_CUT_WRITE", "LENGTH_CUT_OTHER", "SERVER_INTERCEPT_HELP", "BATCH_HELP"])
def test_trigamis_own_words_name_the_tools_that_work_there(name):
    from trigami import agent, speed
    text = getattr(agent, name, None) or getattr(speed, name)
    said = workplace.there(text)
    assert LOCAL_WORD.search(text) and not LOCAL_WORD.search(said) and "remote_" in said and "append" not in said


@pytest.mark.parametrize("command, answer, said, counted", [
    ("cd /work/app && python3 fix.py", (0, "patched"), True, 0),
    ("cd /work/app && sed -i s/1/2/ calc.py", (0, ""), True, 1),
    ("cd /work/app && python3 fix.py && python3 -m pytest", (1, TRACE), True, 0),   # it changed a file and then failed
    ("cd /work/app && ls -la | grep calc; cat calc.py", (0, "VALUE = 1"), False, 0),
], ids=["a patch script", "sed", "a patch and a failing test", "only a look"])
def test_a_change_made_by_a_command_is_never_a_silent_pass(place, command, answer, said, counted):
    home, ws = place
    s = open_run(home, ws, FarBox(on_run=lambda c: answer))
    agent = agent_of(s, scripted([call("remote_run", command=command)], False), max_steps=8)
    try:
        res = agent.run(CAUSE_4)
        assert ("checks_not_run" in res.facts) is said
        assert len(agent.changes_there()) == counted  # what an automatic continue counts as new work
    finally:
        s.close()


# ---- a tool of this computer is refused ---------------------------------------------------------------------------------------------
def test_every_local_tool_is_refused_in_one_line(place):
    home, ws = place
    s = open_run(home, ws, FarBox(), settings=Settings(shell="allow"))
    with_shell(s, lambda a: pytest.fail("a command ran on this computer"))
    before = snapshot(ws)
    ran = []
    s.executor.on_result = lambda *a: ran.append(a)
    try:
        for name, args, use in (("shell", {"command": "dir"}, "remote_run"), ("read_file", {"path": "calc.py"}, "remote_read_file"),
                                ("write_file", {"path": "calc.py", "content": "x"}, "remote_write_file"),
                                ("edit_file", {"path": "calc.py", "old_text": "1", "new_text": "2"}, "remote_edit_file"),
                                ("read_file", {"path": str(ws / "calc.py")}, "remote_read_file"), ("read_file", {}, "remote_read_file"),
                                ("read_file", {"path": ".trigami/attachments/../../calc.py"}, "remote_read_file"),
                                ("shell", {"command": "dir", "host": "box"}, "remote_run"),
                                ("make_document", {"spec": "{}"}, "remote_run"), ("view_page", {"url": "index.html"}, "remote_run"),
                                ("view_page", {"url": "http://localhost:5000"}, "remote_run"), ("view_document", {"path": "report.pdf"}, "remote_run")):
            for origin in ("", "extension:x"):
                res = s.executor.run(name, dict(args), origin=origin)
                assert res.status == "held" and res.kind == "held", (name, res)
                assert res.text.startswith("Not run: this project works on box") and use in res.text and "\n" not in res.text, res.text
        res = s.executor.run("shell", {"command": "python -m pytest"}, harness_command=True)  # a command Trigami itself chose
        assert res.status == "held"
        for host in ("localhost", "This Computer", "127.0.0.1"):
            for name, more in (("remote_run", {"command": "dir"}), ("remote_list_dir", {"path": "/work"}), ("remote_read_file", {"path": "calc.py"})):
                res = s.executor.run(name, {"host": host, **more})
                assert (res.status, res.text) == ("held", "Not run: this project works on box. Leave host out to use it.")
    finally:
        s.close()
    assert ran == [] and snapshot(ws) == before


def test_an_attachment_can_still_be_read(place):
    home, ws = place
    folder = ws / ".trigami" / "attachments"
    folder.mkdir(parents=True)
    (folder / "note.txt").write_text("from the user")
    s = open_run(home, ws, FarBox())
    try:
        assert "from the user" in s.executor.run("read_file", {"path": ".trigami/attachments/note.txt"}).text
        assert workplace.refusal(s.executor.place, ws, "view_document", {"path": ".trigami/attachments/a.pdf"}) == ""
        assert workplace.refusal(s.executor.place, ws, "view_document", {"path": str(ws.parent / "elsewhere.pdf")}) == ""  # the policy judges that
    finally:
        s.close()


def test_no_file_of_the_copy_here_is_mailed_or_uploaded(place):
    home, ws = place
    s = open_run(home, ws, FarBox())
    names = ("graph_file_upload", "graph_file_download", "mail_send", "mail_draft")
    for name in names:
        s.toolbox.specs[name] = replace(s.toolbox.specs["fetch_url"], name=name, func=lambda a: pytest.fail("it ran"))
    try:
        for name, args in (("graph_file_upload", {"source_path": "calc.py", "folder_id": "x"}), ("graph_file_download", {"item_id": "x", "dest_path": "new/plan.txt"}),
                           ("mail_send", {"to": "a@b.c", "attachments": "calc.py"}), ("mail_draft", {"attachments": ["../ok.pdf", str(ws / "calc.py")]})):
            res = s.executor.run(name, args)
            assert res.status == "held" and "in the copy on this computer" in res.text and "\n" not in res.text, (name, res)
        ok = s.executor.refusal
        assert not ok("mail_send", {"to": "a@b.c"}) and not ok("mail_send", {"attachments": str(ws.parent / "ok.pdf")})  # the policy judges these
        assert not ok("graph_file_upload", {"source_path": ".trigami/attachments/a.png"}) and not ok("graph_file_upload", None)
    finally:
        s.close()


@FORMATS
def test_a_refused_call_ends_a_batched_reply_and_runs_nothing(place, text):
    home, ws = place
    far = far_app()
    s = open_run(home, ws, far)
    with_shell(s, lambda a: pytest.fail("a command ran on this computer"))
    pair = [call("read_file", path="calc.py"), call("remote_run", command="touch /work/app/x")]
    other = [call("remote_run", command="ls /work/app"), call("shell", command="dir")]
    if text:
        turns = [written(pair[0], pair[1:]), written(other[0], other[1:])]
    else:
        from trigami.providers import AssistantTurn
        turns = [AssistantTurn(tool_calls=[t.tool_calls[0] for t in ts]) for ts in (pair, other)]
    model = Model(lambda messages, n: turns[n - 1] if n <= 2 else say("Done."))
    agent = agent_of(s, model, text=text)
    try:
        agent.run(CAUSE_4)
    finally:
        s.close()
    assert far.commands == ["ls /work/app"]
    said = "\n".join(str(m["content"]) for m in max(model.calls, key=len))
    assert said.count("Not run: this project works on box, use remote_read_file.") == 1
    assert said.count("Not run: this project works on box, use remote_run.") == 1
    assert "the old copy here" not in said


@FORMATS
@pytest.mark.parametrize("same", [True, False], ids=["one file", "many files"])
def test_a_model_that_keeps_reading_here_is_noticed(place, text, same):
    """The run this build is about: hundreds of reads of the copy here. A refused read is no progress and no activity, so the ordinary help steps
    start: for the same call again and again, and for ever new files while a plan is open."""
    home, ws = place
    s = open_run(home, ws, FarBox())
    turns = [] if same else [call("plan", action="set", steps="Use camera 1\nCheck that it starts")]
    turns += [call("read_file", path="calc.py" if same else f"src/f{n}.py") for n in range(60)]
    model = Model(lambda messages, n: written(turns[n - 1]) if text else turns[n - 1])
    events = []
    agent = agent_of(s, model, text=text, events=events, max_steps=60)
    try:
        res = agent.run(CAUSE_4)
    finally:
        s.close()
    assert agent._written == set() and agent._judge._files == 0
    assert res.status != "done"
    loops = [d for k, d in events if k in ("loop", "stuck", "ladder")]
    first = next((i for i, (k, _d) in enumerate(events) if k in ("loop", "stuck", "ladder")), None)
    assert first is not None and sum(k == "tool" for k, _d in events[:first]) <= 10, loops


# ---- the run does not start -----------------------------------------------------------------------------------------------------------
FIX = ", or set this project to This computer."


@pytest.mark.parametrize("what, words", [
    ("off", "that machine is switched off. Turn it on under Network machines"),
    ("removed", "that machine was removed. Add it again under Network machines"),
    ("no fingerprint", "that machine has no accepted fingerprint. Test it and turn it on under Network machines"),
    ("folder", "its folder there (/work/app) cannot be used: that path is outside the folders allowed on this machine. Choose another folder on the project page"),
    ("no folder", "it has no folder there. Give the full path of the folder on the project page"),
    ("held", "that machine is on hold because its settings were changed outside Trigami. Look at the notice in Trigami and turn it on again"),
    ("tools off", "the tools for network machines are switched off. Turn them on in Settings"),
    ("unreadable", "Trigami cannot read its list of machines. Look at Network machines"),
])
@pytest.mark.parametrize("given", [True, False], ids=["manager given", "no manager"])
def test_a_run_whose_machine_cannot_be_used_does_not_start(place, monkeypatch, what, words, given):
    from trigami.remote.gate import REMOTE_TOOLS
    home, ws = place
    store, more = HostStore(home), {}
    if what == "off":
        store.set_enabled("box", False)
    elif what == "removed":
        store.remove("box")
    elif what == "no fingerprint":
        store.set_pin("box", None)
    elif what == "folder":
        add_machine(home, roots=["/srv"])
    elif what == "no folder":
        add_project(home, ws, "box", "")
    elif what == "held":
        monkeypatch.setattr("trigami.tripwire.held", lambda home, kind: {"box": "changed"} if kind == "machine" else {})
    elif what == "tools off":
        more["tools_off"] = REMOTE_TOOLS
    elif what == "unreadable":
        (home / "remote" / "hosts.json").write_text("{not json")
    started = []
    monkeypatch.setattr("trigami.session._attach_extensions", lambda *a: started.append("extensions") or (None, ()))
    with pytest.raises(ConfigError) as no:
        open_run(home, ws, FarBox() if given else None, **more)
    assert str(no.value) == f"This project works on box, but {words}{FIX}"
    assert started == []


def test_a_project_list_that_cannot_be_read_never_means_this_computer(place, monkeypatch, tmp_path):
    from trigami.ui.store import ApiError
    home, ws = place

    def busy(self):
        raise ApiError(503, "projects.json is busy")
    monkeypatch.setattr("trigami.ui.projects.ProjectStore._load", busy)
    with pytest.raises(ConfigError, match="cannot read its project list"):
        open_run(home, ws, FarBox())
    other = standard_home(tmp_path / "no-machines")  # where no machine was ever set up, the run starts as before
    assert workplace.find(other, ws, {}) is None


def test_other_folders_and_other_projects_are_ordinary(place, tmp_path):
    home, ws = place
    other, loose = tmp_path / "other", tmp_path / "loose"  # a project on this computer, and a folder that is no project
    other.mkdir()
    loose.mkdir()
    add_project(home, other)
    for folder in (other, loose):
        s = open_run(home, folder, FarBox())
        try:
            assert s.executor.place is None
            assert s.executor.run("write_file", {"path": "a.txt", "content": "x"}).status == "ok"
            assert s.executor.run("remote_run", {"command": "ls"}).status == "invalid"  # the machine must be named there
        finally:
            s.close()


def test_another_machine_can_still_be_named_and_nothing_is_switched_on(place):
    home, ws = place
    add_machine(home, "nas", address="192.0.2.6")
    add_machine(home, "dark", address="10.0.0.7", on=False)
    far = FarBox()
    s = open_run(home, ws, far)
    try:
        s.executor.run("remote_run", {"command": "ls"})
        s.executor.run("remote_run", {"host": "nas", "command": "ls"})
        s.executor.run("remote_run", {"host": " ", "command": "ls"})
        assert far.hosts == ["box", "nas", "box"]
        assert s.executor.run("remote_run", {"host": "dark", "command": "ls"}).status == "denied"
    finally:
        s.close()


def test_the_approval_card_and_the_log_show_the_machine_that_is_used(place):
    home, ws = place
    HostStore(home).put("box", {"address": "10.0.0.5", "account": "claude", "auth": "agent", "os": "posix", "access": "rw", "roots": ["/work"], "confirm": "ask"})
    asked = []
    s = open_run(home, ws, FarBox(), confirm=lambda tool, args, reason: asked.append((tool, dict(args), reason)) or False)
    try:
        model = scripted([call("remote_run", command="ls /work/app")], False)
        agent_of(s, model).run(CAUSE_4)
    finally:
        s.close()
    assert asked[0] == ("remote_run", {"command": "ls /work/app", "host": "box"}, "box as claude: run a command")
    log = [json.loads(x) for p in home.rglob("audit*.jsonl") for x in p.read_text().splitlines()]
    assert [r["args"]["host"] for r in log if r.get("tool") == "remote_run"] == ["box"]


# ---- the project file --------------------------------------------------------------------------------------------------------------------
def test_old_project_files_load_unchanged_and_the_two_fields_are_kept(tmp_path):
    from trigami.ui.projects import ProjectStore
    home = tmp_path / "home"
    home.mkdir()
    old = {"version": 1, "active": "abcdefabcdef", "projects": [{"id": "abcdefabcdef", "name": "App", "path": str(tmp_path), "instructions": "Use tabs."}]}
    (home / "projects.json").write_text(json.dumps(old))
    store = ProjectStore(home)
    p = store.get("abcdefabcdef")
    assert (p["machine"], p["machine_folder"], p["instructions"]) == ("", "", "Use tabs.")
    store.update(p["id"], machine="box", machine_folder="C:\\Apps\\EyeSpy")
    store.update(p["id"], description="x")
    p = ProjectStore(home).get("abcdefabcdef")
    assert (p["machine"], p["machine_folder"]) == ("box", "C:\\Apps\\EyeSpy")
    assert store.update(p["id"], machine="")["machine_folder"] == ""


assert PIN  # the fingerprint add_machine saves
