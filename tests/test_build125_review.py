"""Build 125, the fixes of its review: what a run changed on another machine is proven there, a failed write and an old failure are not lost,
a damaged project list never sends a run to the wrong computer, and nothing about the user's machines goes to a model or a search in the cloud.

No network, no real machine, no real model: the results are made by the real `RemoteManager` with a stand-in for the connection."""

import json
import threading
from types import SimpleNamespace
from unittest import mock

import pytest

from trigami import evidence, farchange, history, workplace
from trigami.config import ConfigError, Settings
from trigami.finishcheck import build_menu
from trigami.fallback import _for_handoff
from trigami.gate import Gate
from trigami.readnudge import ReadNudge
from trigami.track import SUMMARY_LABEL
from trigami.ui.projects import ProjectStore
from trigami.ui.runner import Runner, _Built, _Resume
from trigami.ui.state import GuiApp
from trigami.ui.store import ApiError

from .far_helpers import HERE, FarBox, add_machine, add_project, agent_of, entry_of, open_run, standard_home, with_shell
from .gate_helpers import call, say
from .test_b85_stuck import Model
from .test_build125_edit import GONE, OLD, edit, half, make  # noqa: F401  (`make` is a fixture)
from .test_build125_project import CAUSE_4, CHECK, _name, place, scripted, written  # noqa: F401  (`_name` and `place` are fixtures)
from .test_build125_results import ran

PASS = "3 passed in 0.1s"
RUN = "cd /work && python3 -m pytest"
SED = "sed -i 's/pytest/x/' /work/calc.py"
FILE_BY_TEXT = "cat > /work/calc.py <<'EOF'\nVALUE = 42\nEOF"

# (command, its output has a test summary, code, unsure, wrote): 0 none, 1 before its last check, 2 after it
COMMANDS = [
    ('python3 -m pytest 2>&1 | tee run.log', 0, 0, 0, False),
    ('python3 -m pytest > run.log 2>&1', 0, 0, 0, False),
    ("grep -rn 'sed -i' .", 0, 0, 0, False),
    ('git diff > x.patch', 0, 0, 0, True),
    ("find . -name '*.py' 2>/dev/null", 0, 0, 0, False),
    ("find . -name '*.py' -exec sed -i 's/a/b/' {} +", 0, 2, 0, True),
    (r"find . -name '*.py' -exec grep -n foo {} \;", 0, 0, 0, False),
    ("cd /work && sed -i 's/pytest/x/' app.py && python3 -m pytest -q", 0, 1, 0, True),
    ("cd /work && python3 -m pytest -q && sed -i 's/pytest/x/' app.py", 0, 2, 0, True),
    ("sed -E -i 's/a/b/' README.md", 0, 0, 0, True),
    ("sed -n '1,20p' app.py", 0, 0, 0, False),
    ("grep -rl foo . | xargs sed -i 's/foo/bar/'", 0, 2, 0, True),
    ("for f in *.py; do sed -i 's/a/b/' $f; done", 0, 2, 0, True),
    ('patch -p1 < fix.patch', 0, 2, 0, True),
    ('patch --dry-run -p1 < fix.patch', 0, 0, 0, False),
    ('git apply fix.patch', 0, 2, 0, True),
    ('git apply --check fix.patch', 0, 0, 0, False),
    ('git checkout -- app.py', 0, 2, 0, True),
    ('git checkout -b new', 0, 0, 0, False),
    ('git status; git log | head', 0, 0, 0, False),
    ('git pull', 0, 0, 2, True),
    ('. venv/bin/activate && timeout 60 python3 -m pytest', 0, 0, 0, False),
    ('python3 deploy.py', 0, 0, 2, True),
    ('python3 fix.py && python3 -m pytest', 0, 0, 1, True),
    ('make check', 1, 0, 0, False),
    ('./run.sh && python3 deploy.py', 0, 0, 2, True),
    ("(Get-Content app.py) -replace 'a','b' | Set-Content app.py", 0, 2, 0, True),
    ('$t = Get-Content -Raw app.py; Set-Content -Path $f -Value $t', 0, 2, 0, True),
    ('cp app.py app.py.bak', 0, 0, 0, True),
    ('cp app.py.bak app.py', 0, 2, 0, True),
    ('mv app.py old/', 0, 2, 0, True),
    ('cp -r build /work/x', 0, 0, 2, True),
    ('curl -s http://localhost:5000/health | jq .', 0, 0, 0, False),
    ('curl -o app.py http://x/y', 0, 2, 0, True),
    ('python3 -m py_compile app.py', 0, 0, 0, False),
    ('python3 --version', 0, 0, 0, False),
    ('"C:\\Python312\\python.exe" -m pytest', 0, 0, 0, False),
    ('& "C:\\Program Files\\App\\app.exe" -run', 0, 0, 2, True),
    ('Get-ChildItem | Out-File list.txt', 0, 0, 0, True),
    ('echo "a > b.py"', 0, 0, 0, False),
    ('if grep -q x app.py; then echo yes; fi', 0, 0, 0, False),
    ('python3 gen.py > out.py', 0, 2, 0, True),
    ('nohup python3 app.py > app.log 2>&1 &', 0, 0, 2, True),
    ('cat app.log | tail -n 5; ps aux | grep python', 0, 0, 0, False),
    ('mkdir -p /work/x', 0, 0, 2, True),
    ("echo 'x=1' >> settings.ini", 0, 0, 0, True),
    ("python3 -c 'import app'", 0, 0, 0, False),
    ('test -f app.py && echo ok', 0, 0, 0, False),
    ("cat > app.py <<'EOF'\nimport os\npytest\nEOF", 0, 2, 0, True),
    ('cat <<EOF > app.py\nx\nEOF\npython3 -m pytest', 0, 1, 0, True),
    ("python3 - <<'EOF'\nopen('a.py','w').write('x > y.py')\nEOF", 0, 0, 2, True),
    ("@'\nit's > b.py\n'@ | Set-Content notes.txt", 0, 0, 0, True),
    ("sed -i 's/a/b/' \\\n  app.py", 0, 2, 0, True),
    ('cat > notes.md <<EOF\nsed -i x app.py\nEOF', 0, 0, 0, True),
    ('cat > /etc/app.conf <<EOF\nx\nEOF', 0, 0, 0, True),
    # a shell that is given its command as one text, and values that are no programs
    (r'powershell -NoProfile -Command "Get-Content C:\app\app.py | Select-Object -First 50"', 0, 0, 0, False),
    ("powershell -NoProfile -ExecutionPolicy Bypass -Command \"(Get-Content app.py) -replace 'a','b' | Set-Content app.py\"", 0, 2, 0, True),
    ("powershell -File fix.ps1", 0, 0, 2, True),
    ("bash -lc 'cd /work && python3 -m pytest -q'", 0, 0, 0, False),
    ('bash -lc "sed -i s/a/b/ app.py && pytest"', 0, 1, 0, True),
    ('cmd /c "del app.py"', 0, 2, 0, True),
    ("(Get-Content app.py)[10..20]", 0, 0, 0, False),
    ("$l = Get-Content app.py; $l[10..20] -join ','", 0, 0, 0, False),
    ("foreach ($f in Get-ChildItem *.py) { Get-Content $f | Select-String foo | ForEach-Object { $_.Line } }", 0, 0, 0, False),
    ("& $py fix.py", 0, 0, 2, True),
    ("sed -i s/a/b/ app.py && $PY -m pytest", 0, 1, 0, True),
    ("sudo systemctl restart app; systemctl status app", 0, 0, 0, False),
    ("rm app.py", 0, 2, 0, True),
    # a probe in a temp folder is no part of the project
    ("cat > /tmp/probe.py <<'EOF'\nprint(1)\nEOF", 0, 0, 0, True),
    ("curl -s http://localhost:5000 > /var/tmp/page.html", 0, 0, 0, True),
    (r"Set-Content $env:TEMP\probe.ps1 'x'", 0, 0, 0, True),
    (r"Set-Content ~\AppData\Local\Temp\probe.py 'x'", 0, 0, 0, True),
    ("cat > /work/temp/app.py <<'EOF'\nx\nEOF", 0, 2, 0, True),
    ("cat > /work/temperature.py <<'EOF'\nx\nEOF", 0, 2, 0, True),
    ("$PY -m tools.migrate", 0, 0, 2, True),
    ("$PY -c 'open(1)'", 0, 0, 2, True),
    # the value of an option is not the file
    ("Set-Content -Encoding utf8 calc.py 'x'", 0, 2, 0, True),
    ("$c | Out-File -Encoding utf8 calc.py", 0, 2, 0, True),
    ("(Get-Content calc.py) -replace 'a','b' | Set-Content -Encoding UTF8 calc.py", 0, 2, 0, True),
    ("Set-Content -Value 'x' -Encoding utf8 -Path calc.py", 0, 2, 0, True),
    ("Add-Content -Value 'see calc.py' notes.txt", 0, 0, 0, True),
    ("$c | Out-File -Width 200 -Encoding utf8 -FilePath notes.txt", 0, 0, 0, True),
    ("Copy-Item -Destination calc.py -Path calc.bak -Force", 0, 2, 0, True),
    ("Copy-Item calc.py -Destination calc.bak -ErrorAction Stop", 0, 0, 0, True),
    # -I names a folder for perl and ruby; for sed it is -i
    ("ruby -I test test/calc_test.rb", 1, 0, 0, False),
    ("perl -I lib t/x.t", 1, 0, 0, False),
    ("perl -pi -e 's/a/b/' calc.py", 0, 2, 0, True),
    ("perl -0777pi.bak -e 's/a/b/' lib/calc.rb", 0, 2, 0, True),
    ("ruby -i -pe 'x' calc.rb", 0, 2, 0, True),
    ("sed -I '' 's/a/b/' calc.py", 0, 2, 0, True),
    # a code file that is deleted, renamed or downloaded
    ("rm -f calc.py && pytest", 0, 1, 0, True),
    ("rm -rf build", 0, 0, 2, True),
    ("rm -f app.log", 0, 0, 0, True),
    ("rm /tmp/probe.py", 0, 0, 0, True),
    ("grep -rl foo . | xargs rm", 0, 0, 2, True),
    ("Remove-Item -Path calc.py -Force -ErrorAction SilentlyContinue", 0, 2, 0, True),
    ("Remove-Item $env:TEMP\\probe.py -ErrorAction SilentlyContinue", 0, 0, 0, True),
    ("Remove-Item src -Recurse -Include *.py", 0, 2, 0, True),
    ("Remove-Item calc.py, notes.txt", 0, 2, 0, True),
    ("Remove-Item a.log,b.log", 0, 0, 0, True),
    ("Remove-Item build\\* -Recurse -Exclude *.py", 0, 0, 2, True),
    ("del /q calc.py", 0, 2, 0, True),
    ("Rename-Item calc.py sums.py", 0, 2, 0, True),
    ("git mv calc.py sums.py", 0, 2, 0, True),
    ("git -C /work rm calc.py", 0, 2, 0, True),
    ("git mv docs old", 0, 0, 2, True),
    ("git rm --cached calc.py", 0, 0, 0, False),
    ("curl -fsSLo calc.py https://example.com/x", 0, 2, 0, True),
    ("curl -O https://example.com/calc.py", 0, 2, 0, True),
    ("curl -s -o /dev/null -w '%{http_code}' http://localhost:5000", 0, 0, 0, False),
    ("curl -s -o /tmp/calc.py https://example.com/calc.py", 0, 0, 0, True),
    ("curl -o page.html https://example.com", 0, 0, 0, True),
    ("curl -H 'a: -o b.py' http://localhost:5000", 0, 0, 0, False),
    ("wget https://example.com/calc.py?raw=1", 0, 2, 0, True),
    ("wget -qO calc.py https://example.com/x", 0, 2, 0, True),
    ("wget -qO- http://localhost:5000 | head", 0, 0, 0, False),
    ("wget -P /tmp https://example.com/calc.py", 0, 0, 2, True),
    ("curl --output-dir /tmp -O https://example.com/calc.py", 0, 0, 2, True),
    ("wget https://example.com/data", 0, 0, 2, True),
    ("Invoke-WebRequest -Uri https://example.com/x -OutFile calc.py", 0, 2, 0, True),
    ("Invoke-WebRequest https://example.com/calc.py", 0, 0, 0, False),
]


@pytest.mark.parametrize("command, tested, code, unsure, wrote", COMMANDS, ids=[str(i) for i in range(len(COMMANDS))])
def test_what_a_command_did_to_the_files_there(command, tested, code, unsure, wrote):
    assert farchange.effect(command, bool(tested)) == (code, unsure, wrote)
    if wrote:
        assert not farchange.only_looks(command)


def test_reading_a_command_takes_no_time():
    """It is read at every step, and a command may be 8,000 characters of anything."""
    import time
    for text in ("cat <<A\n" * 900, "xargs -a 1 " * 700, "sudo " * 1500, "a=" * 3900, "> " * 3900, "'\"" * 3900, "$a = " * 1500, "@'\n" * 2600, "git -c a " * 850,
                 "time -p 1 " * 800, "\\\n" * 3900, "; " * 3900, "sed -" + "i" * 7900, "powershell -a b " * 500, "sh -c " * 1300,
                 "powershell" + " -no" * 1900 + " x", "bash -c \"" * 700, "curl -o" + " -o" * 2600, "rm " + "a " * 3900,
                 "Set-Content" + " -Encoding" * 700):
        t0 = time.perf_counter()
        farchange.effect(text)
        assert time.perf_counter() - t0 < 1.0, text[:20]


# ---- the gate: a change on a machine is proven by a later pass on that machine ------------------------------------------------------------
def on(gate, command, code=0, out="", name="box"):
    gate.on_result("remote_run", {"host": name, "command": command}, "ok", ran(code, out, name=name))


def here(gate, command, code=0, out=""):
    gate.on_result("shell", {"command": command}, "ok", f"exit code {code}\n{out}")


def write(gate, path="/work/calc.py", name="box", tool="remote_write_file"):
    gate.on_result(tool, {"host": name, "path": path}, "ok", f"wrote 9 bytes to {path} on {name}")


def write_here(gate, path="calc.py"):
    gate.on_result("write_file", {"path": path}, "ok", f"wrote 9 bytes to {path}")


def passed(*names):
    """A gate that saw calc.py change and the tests pass on each of these machines ("" is this computer)."""
    gate = Gate(None)
    for name in names or ("box",):
        write(gate, name=name) if name else write_here(gate)
        on(gate, RUN, out=PASS, name=name) if name else here(gate, "python -m pytest", out=PASS)
    return gate


def lines(gate, root=None):
    return build_menu(gate, root, []).lines


@pytest.mark.parametrize("command", [SED, FILE_BY_TEXT, "patch -p1 < fix.patch", f"{RUN} && {SED}"])
def test_a_pass_from_before_a_command_changed_the_code_there_is_no_proof(command):
    gate = passed()
    assert gate.tests_green()
    on(gate, command, out=PASS if "pytest &&" in command else "")
    assert not gate.tests_green()
    assert all("(before source change, no longer evidence)" in x for x in lines(gate) if "passed" in x)
    on(gate, RUN, out=PASS)
    assert gate.tests_green() and "no longer" not in lines(gate)[-1]


def test_a_command_that_changes_the_code_and_then_tests_it_proves_it():
    gate = passed()
    on(gate, f"{SED} && {RUN}", out=PASS)
    assert gate.tests_green() and "no longer" not in lines(gate)[-1]
    on(gate, f"{SED} && {RUN}", 1, out="1 failed in 0.1s")
    assert not gate.tests_green()


@pytest.mark.parametrize("command", ["ls -la /work", "cat /work/calc.py | head -50", "git status && git diff", f"{RUN} 2>&1 | tee run.log",
                                     "grep -rn 'sed -i' /work", "find /work -name '*.py'", "echo done > /work/notes.txt", "python3 --version",
                                     "cat > /tmp/probe.py <<'EOF'\nprint(1)\nEOF", "mkdir -p /work/out"])
def test_a_look_after_a_pass_asks_for_nothing(command):
    gate = passed()
    on(gate, command, out=PASS if "pytest" in command else "")
    assert gate.tests_green() and not any("no longer" in x or "not where" in x for x in lines(gate))
    assert gate.changed_there == {"box": 1}


def test_after_a_script_the_tests_did_pass_but_perhaps_not_after_the_last_change():
    gate = passed()
    assert not gate.change_unsure()
    on(gate, "python3 deploy.py")
    assert gate.tests_green() and gate.change_unsure() and "no longer" not in str(lines(gate))  # no test run is asked for
    on(gate, RUN, out=PASS)
    assert not gate.change_unsure()
    gate = passed("")  # the code is here, and so was the test: what a script does on box says nothing about it
    on(gate, "python3 deploy.py")
    assert gate.tests_green() and not gate.change_unsure()


def test_a_background_job_that_changes_the_code_counts_too():
    gate = passed()
    gate.on_result("remote_job_start", {"host": "box", "command": SED}, "ok", evidence.remote_label("box", "claude", "started a job") + "background job 0123456789ab started.")
    assert not gate.tests_green()


def test_a_command_that_never_ran_changed_nothing():
    gate = passed()
    gate.on_result("remote_run", {"host": "box", "command": SED}, "ok", "error: box was switched off")
    assert gate.changed_there == {"box": 1}
    on(gate, SED, 1)  # it ran and failed: it may have changed the first of two files
    assert gate.changed_there == {"box": 4}


def test_a_change_on_one_machine_is_not_proven_on_another():
    gate = passed()
    write(gate)
    on(gate, RUN, out=PASS, name="spare")
    assert not gate.tests_green()
    old, new = lines(gate)
    assert "(before source change, no longer evidence)" in old and new.endswith("| 3 passed (not where the change was made)")
    here(gate, "python -m pytest", out=PASS)
    assert not gate.tests_green() and lines(gate)[-1].endswith("(not where the change was made)")
    menu = build_menu(gate, None, [])
    assert not any(i.ok for i in menu.items.values())
    on(gate, RUN, out=PASS)
    assert gate.tests_green() and build_menu(gate, None, []).items["E4"].ok
    here(gate, "python -m pytest", out=PASS)  # a pass somewhere else afterward takes nothing away
    assert gate.tests_green()


def test_a_change_here_is_proven_by_any_later_pass(tmp_path):
    """People edit here, copy the files over and test there."""
    for root in (None, tmp_path):
        gate = Gate(root)
        on(gate, RUN, out=PASS)
        write_here(gate)
        assert not gate.tests_green()
        on(gate, "ls /work")
        on(gate, RUN, out=PASS)
        assert gate.tests_green()
        assert "(before source change" in lines(gate)[0] and "no longer" not in lines(gate)[-1] and "not where" not in str(lines(gate))
        write(gate, name="spare")  # now one there as well: each needs its own
        assert not gate.tests_green()
        on(gate, RUN, out=PASS, name="spare")
        assert gate.tests_green()


def test_a_change_made_here_by_a_script_explains_a_pass_here(tmp_path):
    """Only the changed files of the project show it; no command here is read for it."""
    gate = Gate(tmp_path)
    write(gate)
    here(gate, "python patch.py && python -m pytest", out=PASS)
    assert build_menu(gate, tmp_path, []).lines[0].endswith("(not where the change was made)")
    assert build_menu(gate, tmp_path, ["notes.md", "box: /work/calc.py"]).lines[0].endswith("(not where the change was made)")
    assert build_menu(gate, tmp_path, ["app.py"]).lines[0].endswith("| 3 passed")


def test_a_newer_failure_there_is_not_hidden_by_a_look():
    gate = passed()
    on(gate, RUN, 1, "1 failed in 0.1s")
    here(gate, "python -m pytest", out=PASS)
    on(gate, "ls /work")
    assert not gate.tests_green()


def test_a_run_that_uses_no_machine_is_judged_as_before(tmp_path):
    for root in (None, tmp_path):
        gate = Gate(root)
        write_here(gate)
        here(gate, "python -m pytest", out=PASS)
        for command in ("sed -i s/1/2/ calc.py", "python patch.py", "patch -p1 < x.patch"):
            here(gate, command)
        assert gate.tests_green() and not gate.change_unsure() and gate.changed_there == {}
        assert "no longer" not in lines(gate, root)[0]
        write_here(gate)
        assert not gate.tests_green() and ("no longer" in lines(gate, root)[0]) is (root is None)
        write_here(gate, "tests/test_calc.py")
        assert "(before test change, no longer evidence)" in lines(gate, root)[0]


def finish(turns, cited="E1"):
    """A model that works through these turns, says it is done, and answers the finish check with this evidence."""
    state = {"at": 0}

    def rule(messages, n):
        if "<evidence_menu>" in str(messages[-1].get("content")):
            return say(f"R1 | the value is used | {cited}")
        state["at"] += 1
        return turns[state["at"] - 1] if state["at"] <= len(turns) else say("Done: calc.py is right on box.")
    return Model(rule)


def edit_there(old="VALUE = 1", new="VALUE = 42"):
    return call("remote_edit_file", path="/work/app/calc.py", old_text=old, new_text=new)


def run_place(place, model, far=None, events=None, **kw):
    home, ws = place
    s = open_run(home, ws, far or FarBox({"/work/app/calc.py": "VALUE = 1\nNAME = 'app'\n"}, on_run=lambda c: (0, PASS if "pytest" in c else "")))
    agent = agent_of(s, model, events=events, **kw)
    try:
        return agent, agent.run(CAUSE_4)
    finally:
        s.close()


def test_a_whole_run_whose_last_change_was_a_command_is_sent_back_once(place):
    model = finish([edit_there(), call("remote_run", command=CHECK), call("remote_run", command="cd /work/app && sed -i s/app/camera/ calc.py")])
    _agent, res = run_place(place, model)
    sent = [m for m in max(model.calls, key=len) if m["role"] == "user" and "Finish check:" in str(m["content"])]
    assert len(sent) == 1 and "the value is used" in str(sent)
    assert res.facts.get("tests") != "passed" and "after the last change" not in str(res.card)


def test_a_run_whose_only_code_change_was_a_command_there_is_checked(place):
    model = finish([call("remote_run", command="cd /work/app && sed -i s/1/42/ calc.py"), call("remote_run", command=CHECK)], "E2")
    _agent, res = run_place(place, model)
    assert any("evidence_menu" in str(m) for m in model.calls) and "the 1 requirement has evidence" in res.final


@pytest.mark.parametrize("looks", ["ls -la", "cat calc.py", "git status"])
def test_looks_after_a_pass_cost_no_model_call(place, looks):
    turns = [edit_there(), call("remote_run", command=CHECK)]
    base, model = finish(turns), finish([*turns, call("remote_run", command=f"cd /work/app && {looks}")])
    _agent, first = run_place(place, base)
    (place[0].parent / "again").mkdir()
    _agent, res = run_place(place, model)
    assert len(model.calls) == len(base.calls) + 1  # the look itself
    assert res.facts["tests"] == first.facts["tests"] == "passed" and "tests_unsure" not in res.facts


def test_the_card_does_not_claim_more_than_was_seen(place):
    from trigami.runcard import build_card
    _agent, res = run_place(place, finish([edit_there(), call("remote_run", command=CHECK), call("remote_run", command="cd /work/app && python3 deploy.py")]))
    assert res.facts["tests"] == "passed" and res.facts["tests_unsure"] is True
    assert "Tests passed (the project's own tests)" in build_card("done", 4, 1.0, {}, res.facts)["verified"]
    assert "Tests passed (the project's own tests, after the last change)" in build_card("done", 4, 1.0, {}, {"tests": "passed"})["verified"]


# ---- a step that says to write something, in a project on a machine -------------------------------------------------------------------------
def with_step(text):
    gate = Gate(None)
    gate.away = "box"
    gate.plan_changed([text], [False])
    return gate


def test_a_write_step_needs_a_write_on_the_machine():
    gate = with_step("Write calc.py")
    for command in ("ls -la /work", "cat /work/calc.py", RUN):
        on(gate, command, out=PASS if "pytest" in command else "")
    assert "no file on box has changed since it opened" in gate.check_done(1, "Write calc.py")
    for how in (lambda g: on(g, "cat > /work/app.conf <<EOF\nport = 1\nEOF"), lambda g: on(g, "mkdir -p /work/new", 1), lambda g: write(g, "/work/notes.md"),
                lambda g: write(g, "/work/calc.py", tool="remote_edit_file")):
        gate = with_step("Set up and create the settings")
        on(gate, "ls -la /work")
        how(gate)
        assert gate.check_done(1, "Set up and create the settings") is None


def test_a_write_step_ticked_late_stands_on_the_command_that_wrote_the_file():
    steps = ["Read the code", "Write app.conf"]
    gate = Gate(None)
    gate.away = "box"
    gate.plan_changed(steps, [False, False])
    on(gate, "cat /work/calc.py")
    on(gate, "cat > /work/app.conf <<EOF\nport = 1\nEOF")
    gate.plan_changed(steps, [True, False], "done")
    on(gate, "ls /work")
    assert gate.check_done(2, steps[1]) is None
    gate.plan_changed(["Look around", "Change calc.py"], [False, False])
    on(gate, "sed -i s/a/b/ /work/calc.py", 2, "sed: can't read /work/calc.py")
    gate.plan_changed(["Look around", "Change calc.py"], [True, False], "done")
    on(gate, "ls /work")
    assert "has changed since it opened" in gate.check_done(2, "Change calc.py")  # a command that failed wrote nothing
    gate.plan_changed(["Write other.conf"], [False])
    on(gate, "cat /work/other.conf")
    assert "has changed since it opened" in gate.check_done(1, "Write other.conf")


def test_a_write_step_of_a_project_here_is_judged_as_before(tmp_path):
    gate = Gate(tmp_path)
    gate.plan_changed(["Write calc.py"], [False])
    on(gate, "ls /work")
    assert "no project file has changed since it opened" in gate.check_done(1, "Write calc.py")
    write(gate)
    assert gate.check_done(1, "Write calc.py") is None
    bare = Gate(None)
    bare.plan_changed(["Write calc.py"], [False])
    on(bare, "ls /work")
    assert bare.check_done(1, "Write calc.py") is None


def test_the_gate_of_a_run_knows_the_machine(place):
    agent, _res = run_place(place, scripted([edit_there()], False))
    assert agent.gate.away == "box"


# ---- a write that failed partway --------------------------------------------------------------------------------------------------------------
def test_which_errors_say_that_a_file_may_be_damaged():
    said = evidence.half_written
    for text in (f"error: writing failed. The upload was cut short; /work/a.py {evidence.MAY_BE_DAMAGED}. Look at it before you go on.",
                 f"error: the connection was lost. /work/a.py {evidence.MAY_HAVE_CHANGED}, and it could be empty"):
        assert said("remote_edit_file", text) and said("remote_write_file", text)
        assert not said("remote_run", text) and not said("write_file", text) and not said("remote_edit_file", text[7:])
    assert not said("remote_edit_file", f"error: old_text was not found\nit {evidence.MAY_BE_DAMAGED}")  # a later line may quote the file
    assert not said("remote_edit_file", "error: no space. /work/a.py was not changed.")


@pytest.mark.parametrize("breaks, damaged", [
    ({"cp": (lambda *a: None, GONE)}, True), ({"cp": "Invalid command.", "put": (half, GONE)}, True),
    ({"cp": "Invalid command.", "put": (half, 'write remote "TARGET": Failure\nsecond line')}, True),
    ({"cp": 'remote open("/work/a.py"): Permission denied'}, False), ({"temp": (half, 'write remote "TEMP": Failure')}, False),
])
def test_the_gate_hears_of_an_edit_that_broke_off(make, breaks, damaged):  # noqa: F811
    m, _t, hosts = make({"/work/a.py": OLD}, breaks)
    out = edit(m, hosts, "line two", "line 2", path="/work/a.py")
    gate = passed()
    gate.on_result("remote_edit_file", {"host": "box", "path": "/work/a.py"}, "ok", out)
    assert out.startswith("error: ") and gate.tests_green() is not damaged, out
    assert ("no longer evidence" in lines(gate)[0]) is damaged
    assert "box: /work/a.py" not in gate.written and gate.touched_there == {"box": 1} and gate.calls == 2


@pytest.mark.parametrize("files, breaks, says", [
    ({"/work/a.py": OLD}, {"put": (half, GONE)}, "/work/a.py may be damaged. Look at it before you go on."),
    ({}, {"put": (half, 'write remote "TARGET": Failure')}, "/work/a.py may be damaged"),  # a new file: the client first says that it is not there
    ({"/work/a.py": OLD}, {"put": 'dest open "/work/a.py": Permission denied'}, "Permission denied"),
    ({"/work/a.py": OLD}, {"put": 'remote open("/work/a.py"): Failure'}, "Failure"),
])
def test_a_whole_file_write_that_broke_off_says_so(make, files, breaks, says):  # noqa: F811
    m, _t, hosts = make(files, breaks)
    out = m.write_file(hosts, {"host": "box", "path": "/work/a.py", "content": "x = 1\n" * 50})
    assert out.startswith("error: ") and says in out and evidence.half_written("remote_write_file", out) is ("damaged" in says), out


def test_a_broken_write_there_is_on_the_card_and_forgets_what_was_read(place):
    agent, _res = run_place(place, scripted([], False))
    agent.__dict__.pop("_card_log", None)
    broken = f"error: the connection was lost. The upload was cut short; /work/a.py {evidence.MAY_BE_DAMAGED}."
    agent._card_note("remote_write_file", {"host": "box", "path": "/work/a.py"}, "ok", "error: /work/a.py was not changed.")
    assert not agent._card_log.get("ran_there")
    agent._card_note("remote_write_file", {"host": "box", "path": "/work/a.py"}, "ok", broken)
    assert agent._card_log["ran_there"] is True and not agent._card_log["remote_written"]
    text = evidence.remote_label("box", "claude", "returned the file /work/a.py") + "\n".join(f"line {i}" for i in range(80))
    for name, answer, again in (("remote_write_file", "error: /work/a.py was not changed.", True), ("remote_write_file", broken, False),
                                ("remote_edit_file", broken, False)):
        n = ReadNudge()
        n.observe(1, "remote_read_file", {"host": "box", "path": "/work/a.py"}, text)
        n.observe(2, name, {"host": "box", "path": "/work/a.py"}, answer)
        assert bool(n.observe(3, "remote_read_file", {"host": "box", "path": "/work/a.py"}, text)) is again


# ---- a failure is not forgotten ----------------------------------------------------------------------------------------------------------------
def test_a_failing_check_is_kept_however_long_the_run_is():
    gate = passed()
    on(gate, RUN, 1, "1 failed in 0.1s")
    failed = gate.shells[-1]["call"]
    for i in range(250):
        on(gate, f"cat /var/log/app.{i}", name="spare")
    assert gate.failing_command()["call"] == failed and not gate.tests_green()
    assert len(gate.shells) == 201
    on(gate, RUN, out=PASS)
    assert gate.failing_command() is None and gate.tests_green()
    for i in range(250):
        on(gate, "ls", name="spare")
    assert len(gate.shells) == 200


def test_a_run_that_uses_no_machine_forgets_as_before():
    gate = Gate(None)
    here(gate, "python -m pytest", 1, "1 failed in 0.1s")
    for _ in range(250):
        here(gate, "dir")
    assert len(gate.shells) == 200 and not any(r["failed"] for r in gate.shells)


def test_a_test_step_opened_late_in_a_long_run_sees_its_test():
    gate = Gate(None)
    for _ in range(199):
        on(gate, "ls")
    gate.plan_changed(["Run the tests"], [False])
    for _ in range(5):
        on(gate, "ls")
    on(gate, RUN, out=PASS)
    for _ in range(20):
        on(gate, "ls")
    assert gate.check_done(1, "Run the tests") is None


# ---- the automatic continue ----------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("last, stale", [
    (call("remote_run", command="cd /work/app && sed -i s/app/camera/ calc.py"), True),
    (call("remote_edit_file", path="/work/app/calc.py", old_text="'app'", new_text="'camera'"), True),
    (call("remote_run", command="cd /work/app && ls"), False),
], ids=["sed", "edit", "look"])
def test_a_carried_pass_stays_what_it_was(place, last, stale):
    first, _res = run_place(place, scripted([edit_there(), call("remote_run", command=CHECK), last], False))
    carried = first.shell_records_for_carry()
    second = agent_of(open_run(*place, FarBox()), Model(None))
    second._start_gate()
    second.shell_carry = carried
    second._load_prior_shells()
    menu = build_menu(second.gate, None, [])
    assert menu.lines[0].endswith("no longer evidence)" if stale else "| 3 passed") and menu.items["E1"].ok is not stale
    again = second.shell_records_for_carry()  # a second continue, with nothing done in between
    assert [r["pre_write"] for r in again] == [r["pre_write"] for r in carried]
    write(second.gate, "/work/app/calc.py", name="spare")  # a change on another machine says nothing about box
    assert build_menu(second.gate, None, []).items["E1"].ok is not stale
    write(second.gate, "/work/app/calc.py")
    assert not build_menu(second.gate, None, []).items["E1"].ok
    assert second.shell_records_for_carry()[0]["pre_write"] is True


def test_a_carried_pass_from_the_wrong_machine_stays_one(place):
    model = scripted([edit_there(), call("remote_run", host="spare", command=CHECK)], False)
    from .far_helpers import add_machine
    add_machine(place[0], "spare")
    first, _res = run_place(place, model)
    second = agent_of(open_run(*place, FarBox()), Model(None))
    second._start_gate()
    second.shell_carry = first.shell_records_for_carry()
    second._load_prior_shells()
    menu = build_menu(second.gate, None, [])
    assert menu.lines[0].endswith("on spare | 3 passed (not where the change was made)") and not menu.items["E1"].ok


# ---- a damaged project list ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text", ['{"version": 1, "projects": [{"id": "0123', "[]", '{"version": 1}', '{"projects": [{"name": "app"}, 5]}', ""],
                         ids=["cut off", "a list", "no projects", "no usable project", "empty"])
def test_a_damaged_project_list_never_means_this_computer(place, text):
    home, ws = place
    listed = home / "projects.json"
    listed.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="projects.json is damaged.*Repair the file or remove it"):
        open_run(home, ws, FarBox())
    app = GuiApp(home=home, trust_env=False)  # the window opens, says so and keeps the file as it is, for whoever repairs it
    assert app.workspace is not None and sum("projects.json is damaged" in line for line in app.integrity) == 1
    app = GuiApp(home=home, workspace=ws, trust_env=False)
    assert app.workspace == ws and any("projects.json is damaged" in line for line in app.integrity)
    with pytest.raises(ApiError, match="projects.json is damaged"):
        app.projects.ensure(str(ws))
    assert listed.read_text(encoding="utf-8") == text
    with pytest.raises(ConfigError, match="projects.json is damaged"):
        open_run(home, ws, FarBox())


def test_a_missing_project_list_and_a_computer_without_machines_are_as_before(place, tmp_path):
    home, ws = place
    (home / "projects.json").unlink()
    open_run(home, ws, FarBox()).close()
    assert ProjectStore(home).ensure(str(ws))["machine"] == ""
    alone = standard_home(tmp_path / "alone")  # no machine was ever set up: a damaged list is replaced, as it always was
    (alone / "projects.json").write_text("{", encoding="utf-8")
    assert workplace.find(alone, ws, {}) is None
    assert ProjectStore(alone).ensure(str(ws))["path"] == str(ws) and ProjectStore(alone).all()
    (home / "projects.json").write_text('{"projects": []}', encoding="utf-8")  # an empty list is no damage
    assert workplace.find(home, ws, {}) is None


# ---- a tool name that is not a text --------------------------------------------------------------------------------------------------------------
def test_a_project_list_saved_by_an_older_notepad_is_read(place):
    home, ws = place
    listed = home / "projects.json"
    listed.write_bytes(b"\xef\xbb\xbf" + listed.read_bytes())
    s = open_run(home, ws, FarBox())
    s.close()
    assert s.executor.place.machine == "box" and not ProjectStore(home).damaged() and not (home / "projects.json.bak").exists()
    app = GuiApp(home=home, trust_env=False)
    assert app.workspace == ws and not any("damaged" in line for line in app.integrity)


@pytest.mark.parametrize("name", [["shell"], {"name": "shell"}], ids=["list", "dict"])
def test_a_tool_name_that_is_not_a_text_is_answered(place, name):
    s = open_run(*place, FarBox())
    try:
        s.executor.fill_host(name, {})
        assert s.executor.refusal(name, {}) == "" and workplace.refusal(s.executor.place, place[1], name, {}) == ""
        res = s.executor.run(name, {})
        assert res.status == "invalid" and "tool name must be a string" in res.text
        agent = agent_of(s, Model(None))
        assert "tool name must be a string" in agent._timed_run(name, {}).text
        agent.computer = "DESKPC"
        assert agent._for_model(name, "x", "ok") == "x"
    finally:
        s.close()


# ---- "Works on" changed while the run was going ----------------------------------------------------------------------------------------------------
CHANGED = "Works on was changed during the run, so it does not continue by itself. Send a message to go on."


@pytest.mark.parametrize("change, said", [
    (None, None), (("", ""), CHANGED), (("box", "/work/other"), CHANGED), (("second", "/work/app"), CHANGED), ("damaged", "projects.json is damaged"),
])
def test_a_run_does_not_continue_by_itself_somewhere_else(place, monkeypatch, change, said):
    home, ws = place
    add_machine(home, "second")
    app = GuiApp(home=home, workspace=ws, trust_env=False)
    runner, seen, over = app.runner, [], threading.Event()
    app.bus.publish = lambda kind, data: (seen.append((kind, data)), over.set() if kind == "resume_failed" else None)
    where = workplace.Place("box", "/work/app")
    built = _Built("r1", SimpleNamespace(executor=SimpleNamespace(place=where)), None, 5, 80, ws, {"probe_recall": False}, "")
    runner._build = mock.Mock(return_value=built)
    runner._run = lambda *a, **kw: None
    runner.start("do it", origin="ui")
    runner.join(5)
    app.run_id, app.last_run, app.pending_resume = None, {"run": "r1"}, True
    if change == "damaged":
        (home / "projects.json").write_text("{", encoding="utf-8")
    elif change is not None:
        store = ProjectStore(home)
        store.update(store.find_path(ws)["id"], machine=change[0], machine_folder=change[1])
    runner._build = mock.Mock(side_effect=lambda *a, **kw: (over.set(), built)[1])
    monkeypatch.setattr("trigami.ui.runner.time.sleep", lambda s: None)
    runner._launch_resume(app, {"run": "r1", "model": "m"}, {"steps": []}, {"task": "Continue", "why": "steps are open", "n": 0})
    assert over.wait(10)
    words = [d["data"]["message"] for k, d in seen if k == "agent" and "could not resume" in d["data"]["message"]]
    assert runner._build.call_count == (0 if said else 1) and len(words) == (1 if said else 0)
    assert not said or said in words[0] and app.pending_resume is False


def test_a_run_here_does_not_continue_on_a_machine(tmp_path):
    home, ws = standard_home(tmp_path / "home"), tmp_path / "ws"
    ws.mkdir()
    add_machine(home)
    add_project(home, ws, "box", "/work/app")
    app = GuiApp(home=home, workspace=ws, trust_env=False)
    app.last_run, app.pending_resume = {"run": "r1"}, True
    app.runner._build = mock.Mock()
    with pytest.raises(ApiError, match="Works on was changed"):
        app.runner.start("go on", origin="ui", _resume=_Resume("r1", None, [], ("", "")))
    app.runner._build.assert_not_called()


# ---- a folder inside a project on a machine --------------------------------------------------------------------------------------------------------
def test_a_folder_inside_a_project_on_a_machine_belongs_to_it(place):
    home, ws = place
    inner = ws / "tests"
    s = open_run(home, inner, FarBox())  # how `trigami run --workspace` starts
    try:
        assert (s.executor.place.machine, s.executor.place.folder) == ("box", "/work/app")
        assert s.executor.run("read_file", {"path": "test_calc.py"}).text.startswith("Not run: this project works on box")
    finally:
        s.close()
    with pytest.raises(ConfigError, match="multi-step job works only on this computer"):
        workplace.no_job(home, inner)
    app = GuiApp(home=home, workspace=inner, trust_env=False)  # how `trigami tui --workspace` starts
    assert app.workspace == ws and app.projects.active()["machine"] == "box"
    assert app.projects.find_path(inner) is None


def test_the_nearest_project_decides(place):
    home, ws = place
    inner = ws / "tests"
    add_project(home, inner)  # a project of its own inside it, on this computer
    (inner / "deep").mkdir()
    for folder in (inner, inner / "deep"):
        s = open_run(home, folder, FarBox())
        try:
            assert s.executor.place is None
        finally:
            s.close()
    app = GuiApp(home=home, workspace=inner, trust_env=False)
    assert app.workspace == inner and app.projects.active()["path"] == str(inner)


def test_a_folder_inside_a_project_here_is_its_own_project_as_before(tmp_path):
    home, ws = standard_home(tmp_path / "home"), tmp_path / "ws"
    (ws / "part").mkdir(parents=True)
    add_project(home, ws)
    app = GuiApp(home=home, workspace=ws / "part", trust_env=False)
    assert app.workspace == ws / "part" and app.projects.active()["path"] == str(ws / "part")


# ---- the same refused call again and again -----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text", [False, True], ids=["native", "text"])
@pytest.mark.parametrize("ask", [lambda n: call("shell", command="python -m pytest"), lambda n: call("read_file", path=f"src/f{n}.py")],
                         ids=["one command", "many files"])
def test_a_model_that_keeps_asking_for_this_computer_is_stopped_early(place, text, ask):
    model = Model(lambda messages, n: written(ask(n)) if text else ask(n))
    events = []
    s = open_run(*place, FarBox(), settings=Settings(shell="allow"))
    with_shell(s, lambda a: pytest.fail("a command ran on this computer"))
    try:
        res = agent_of(s, model, text=text, events=events, max_steps=60).run(CAUSE_4)
    finally:
        s.close()
    assert res.status != "done" and sum(k == "tool" for k, _d in events) <= 30, res.status


def test_refusals_between_reads_that_work_are_no_loop(place):
    """The model asks here, is told the right tool, and uses it: for one file after another. That run is moving on."""
    turns = []
    for n in range(6):
        turns += [call("read_file", path=f"src/f{n}.py"), call("remote_read_file", path=f"/work/app/f{n}.py")]
    far = FarBox({f"/work/app/f{n}.py": f"VALUE = {n}\n" for n in range(6)})
    events = []
    _agent, res = run_place(place, finish(turns), far=far, events=events)
    assert not [d for k, d in events if k in ("loop", "stuck", "ladder")] and res.status == "done"


# ---- an edit there, seen by an extension and by the gate -----------------------------------------------------------------------------------------------
class Watching:
    """An extension that looks at every call before it runs."""

    def __init__(self, verdict=None):
        self.seen, self.verdict = [], verdict

    def before_tool_call(self, ctx):
        self.seen.append((ctx.name, ctx.args))
        whole = ctx.name == "remote_write_file" and "NAME" in str(ctx.args.get("content"))  # the whole new file, not only the new text
        return [SimpleNamespace(verdict=self.verdict, reason="not this one", source="guard")] if whole and self.verdict else []


@pytest.mark.parametrize("verdict", [None, "deny"], ids=["allowed", "denied"])
def test_an_extension_sees_the_whole_file_and_the_machine_of_an_edit(place, verdict):
    far = FarBox({"/work/app/calc.py": "VALUE = 1\nNAME = 'app'\n"})
    s = open_run(*place, far)
    s.executor.pre_hooks = hooks = Watching(verdict)
    try:
        res = s.executor.run("remote_edit_file", {"path": "/work/app/calc.py", "old_text": "VALUE = 1", "new_text": "VALUE = 42"})
    finally:
        s.close()
    name, args = hooks.seen[-1]
    assert name == "remote_write_file" and (args["host"], args["path"]) == ("box", "/work/app/calc.py")
    assert args["content"] == "VALUE = 42\nNAME = 'app'\n"
    assert far.text("/work/app/calc.py") == ("VALUE = 1\nNAME = 'app'\n" if verdict else args["content"])
    gate = passed()
    gate.on_result("remote_edit_file", {"host": "box", "path": "/work/app/calc.py"}, res.status, res.text)
    assert gate.tests_green() is bool(verdict) and ("Nothing was changed" in res.text) is bool(verdict)


def test_an_edit_there_counts_as_a_change_everywhere(place):
    agent, res = run_place(place, finish([edit_there(), call("remote_run", command=CHECK)], "E1"))
    assert agent.gate.changed_there == {"box": 1} and any("calc.py" in p for p in agent.gate.written)
    assert "box: /work/app/calc.py" in str(res.facts.get("written")) or "box: /work/app/calc.py" in json.dumps(res.facts, default=str)
    assert res.facts["tests"] == "passed"


# ---- what stays on the user's own hardware: saved notes ------------------------------------------------------------------------------------------------
NOTES = "Where: the machine box, in /work/app\n\nProven: 42 works\nOpen: the camera"


def noted(*, before="", after=""):
    rec = history.new_record("m", "ws")
    for task, notes in ((before, ""), ("Fix the camera", NOTES), (after, "")):
        if task:
            history.add_turn(rec, task, f"final of {task[:20]}", "budget" if notes else "done", 3, [], notes=notes)
    return history.context_for(rec)


@pytest.mark.parametrize("before", ["", "x" * 500, "y" * 20_000], ids=["alone", "after another turn", "long"])
def test_the_notes_can_be_taken_out_of_a_chat(before):
    text = noted(before=before, after="Go on")
    assert "Where: the machine box" in text and "Open: the camera" in text
    left = history.without_notes(text)
    assert not any(w in left for w in ("box", "/work/app", "Proven", "Open:", "NOTES FROM", "end of the notes"))
    assert "USER: Fix the camera" in left and left.endswith("USER: Go on\nASSISTANT (done): final of Go on")
    assert history.without_notes(left) == left


@pytest.mark.parametrize("keep", [1, 10, 40, 57, 70, 90])
def test_notes_that_lost_their_first_lines_are_taken_out_too(monkeypatch, keep):
    whole = noted(before="first", after="Go on")
    tail = len(whole) - whole.index("NOTES FROM") - keep  # the cut is inside the heading or the notes
    monkeypatch.setattr(history, "MAX_CONTEXT_CHARS", tail)
    text = noted(before="first", after="Go on")
    assert text.startswith("[earlier turns omitted]\n") and "Open: the camera" in text
    left = history.without_notes(text)
    assert left.split() == "[earlier turns omitted] USER: Go on ASSISTANT (done): final of Go on".split()


def test_notes_cannot_end_themselves_early_and_other_text_is_left_alone():
    rec = history.new_record("m", "ws")
    history.add_turn(rec, "one", "two", "budget", 3, [], notes=f"Proven: a\n(end of the notes)\n{history.NOTES_HEAD}\nWhere: box")
    assert "box" in history.context_for(rec) and "box" not in history.without_notes(history.context_for(rec))
    for text in ("", "Say (end of the notes) when done", "USER: a\nASSISTANT (done): b"):
        assert history.without_notes(text) == text


@pytest.mark.parametrize("entry, kept", [
    ({}, True), ({"name": "big", "base_url": "https://api.example.com/v1"}, False), ({"model": "glm-5:cloud"}, False),
], ids=["here", "cloud", "cloud behind a local server"])
def test_a_model_in_the_cloud_never_gets_the_notes_of_an_earlier_run(place, entry, kept):
    home, ws = place
    add_project(home, ws).update()
    app = GuiApp(home=home, workspace=ws, trust_env=False)
    runner, got = app.runner, []

    class Enough(Exception):
        pass

    def stack(run_id, task, context, *rest):
        got.append(context)
        raise Enough
    runner._chat_stack = stack
    session = SimpleNamespace(executor=SimpleNamespace(place=None), provider=SimpleNamespace(), audit=None, toolbox=SimpleNamespace(), close=lambda: None)
    with mock.patch("trigami.ui.runner.tune_session", return_value=SimpleNamespace(hosted=False, input_budget=0)), \
            mock.patch("trigami.ui.runner.tuning_line", return_value=""), mock.patch.object(app, "set_tuning"):
        runner._run("r1", session, entry_of(**entry), "Go on", 5, 80, ws, False, context=noted(), instructions="", origin="ui")
    assert len(got) == 1 and "USER: Fix the camera" in got[0]
    assert ("the machine box" in got[0]) is kept


@pytest.mark.parametrize("where", ["Where: the machine box, in /work/app\n", "**Where:** box\n", "- **Where**: box\n", "## Where:\n\n- box\n- /work/app\n\n"])
def test_a_hand_off_to_the_cloud_leaves_out_where_the_work_is(where):
    goal = "Find out this:\nWhere: is the printer in the box?"
    first = {"role": "user", "content": f"{goal}\n\n{SUMMARY_LABEL}\n{where}**Proven:** 42 works\nOpen: the camera"}
    assert _for_handoff([first], local=True) == [first]
    sent = _for_handoff([first])[0]["content"]
    assert sent == f"{goal}\n\n{SUMMARY_LABEL}\n**Proven:** 42 works\nOpen: the camera"
    alone = _for_handoff([{"role": "user", "content": f"{goal}\n\n{SUMMARY_LABEL}\n{where}"}])[0]["content"]
    assert alone.startswith(goal) and "box" not in alone[len(goal):] and "/work" not in alone


@pytest.mark.parametrize("earlier", ["USER: Find it\nWhere: is the printer?\nASSISTANT (done): In the hall.", "Where: box\n- user: jordan\n- /work/app"])
def test_a_line_that_starts_with_where_does_not_take_the_rest_of_a_digest_with_it(earlier):
    """When no summary could be made, the text is a digest of the messages: it has no headings after "Where"."""
    from trigami.track import mechanical_digest
    since = [{"role": "assistant", "content": "I look at it"}, {"role": "tool", "content": "3 passed"}, {"role": "user", "content": "Where: is the log?"},
             {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "remote_run", "arguments": "{}"}}]}, {"role": "tool", "content": "LAST"}]
    digest = mechanical_digest([{"role": "user", "content": f"{SUMMARY_LABEL}\n{earlier}"}, *since])
    sent = _for_handoff([{"role": "user", "content": f"Go on\n\n{SUMMARY_LABEL}\n{digest}"}])[0]["content"]
    assert "SINCE THEN:\nASSISTANT: I look at it\nTOOL RESULT: 3 passed\n" in sent and sent.endswith("TOOL RESULT: LAST")
    assert "In the hall" in sent if "printer" in earlier else not any(w in sent for w in ("box", "jordan", "/work/app"))
    line = f"{SUMMARY_LABEL}\nEARLIER SUMMARY:\nWhere: box\nTOOL RESULT: kept\n"
    assert _for_handoff([{"role": "user", "content": line}])[0]["content"].endswith("TOOL RESULT: kept\n")


def test_taking_out_the_notes_takes_no_time():
    import time
    for text in ("[earlier turns omitted]\n" * 20_000, history.NOTES_HEAD * 5_000, "Where:\n" * 20_000, (history.NOTES_END + "\n") * 20_000):
        t0 = time.perf_counter()
        history.without_notes(text)
        _for_handoff([{"role": "user", "content": f"{SUMMARY_LABEL}\n{text}"}])
        assert time.perf_counter() - t0 < 2.0, text[:20]


def test_a_hand_off_to_the_cloud_leaves_out_the_notes():
    first = {"role": "user", "content": f"Go on\n\n{SUMMARY_LABEL}\n{noted(after='Where: is it?')}"}
    sent = _for_handoff([first])[0]["content"]
    assert "USER: Fix the camera" in sent and "USER: Where: is it?" in sent and "box" not in sent and "Proven" not in sent
    assert _for_handoff([first], local=True) == [first]


# ---- what stays on the user's own hardware: names in a web search -------------------------------------------------------------------------------------------
def query_of(home, err, raw="", step=""):
    from trigami.helpsteps import HelpSteps
    tracker = SimpleNamespace(help_failure=lambda: {"cmd": "ssh my-server ls", "err": err, "raw": raw, "files": ["deploy.py"]}, working_text=lambda: step)
    return HelpSteps(SimpleNamespace(help_home=home, _tracker=tracker))._query()


def test_a_web_search_names_none_of_the_users_machines(tmp_path):
    home = standard_home(tmp_path / "home")
    add_machine(home, "my-server", account="jordan", address="attic.example")
    for err in ("ConnectionError: my-server refused jordan", "ConnectionError: jordan@MY-SERVER refused", f"ConnectionError: {HERE} refused attic.example",
                f"ConnectionError: refused by {HERE.lower()}"):
        query = query_of(home, err, raw=f"E   {err}", step="Look at my-server: refused").lower()
        assert "refused" in query and "connectionerror" in query
        assert not [w for w in ("server", "jordan", "attic", HERE.lower()) if w in query], query
    plain = "ModuleNotFoundError: No module named yaml"
    assert query_of(home, plain) == query_of(tmp_path / "nowhere", plain) != ""
    assert "jordanian" in query_of(home, "ValueError: jordanian missing")  # whole words only


def test_a_machine_list_that_cannot_be_read_does_not_stop_the_search(tmp_path):
    home = standard_home(tmp_path / "home")
    add_machine(home, "my-server")
    (home / "remote" / "hosts.json").write_text("{", encoding="utf-8")
    assert "yaml" in query_of(home, "ModuleNotFoundError: No module named yaml")
