"""Offline CLI pairs. Run this same file with PYTHONPATH set to each checkout, from its root.
Use only synthetic JavaScript fixtures and loopback scripted replies. Requires node.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from unittest.mock import patch

from tests.stub_server import StubServer, OPENAI_PATH, oa_calls, oa_text
from trigami import cli, run_tuning, sandbox
from trigami.agent import Agent
from trigami.tools import Toolbox


def fixture(case, n):
    # Returned fixes are canned tool calls, not an evaluation of the model's coding skill.
    if case == "lookup":
        program = f"module.exports = function(input, key) {{ const bins = input || {{}}; return (bins[key] || 0) + {n}; }};"
        old, new = "input || {}", "Object.assign(Object.create(null), input || {})"
        public = [f"f({{a:2}},'a')==={n+2}", f"f(null,'b')==={n}"]
    elif case == "unique":
        program = "module.exports = ids => ids.slice().sort();"
        old, new = "ids.slice()", "Array.from(new Set(ids))"
        public = ["f(['b','a']).join()==='a,b'", "f(['a','a']).length===1"]
    else:
        program = f"module.exports = value => value + {n};"
        old, new = "value -", "value +"
        public = [f"f(2)==={n+2}", f"f(0)==={n}"]
    return program, old, new, public


def grade(ws, case, n):
    # This separate process runs AFTER Trigami finished. No private assertion goes into its workspace.
    if case == "lookup":
        check = f"f({{}}, 'valueOf')==={n} && f({{}}, 'toString')==={n} && f({{x:9}},'x')==={n+9}"
    elif case == "unique":
        check = "f(['k7','k1','k7','k1']).join()==='k1,k7' && f([]).length===0"
    else:
        check = f"f(-37)==={n-37} && f(7.25)==={n+7.25}"
    return subprocess.run(["node", "-e", "const f=require('./work');process.exit((" + check + ")?0:1)"],
                          cwd=ws, timeout=8, check=False).returncode == 0


def pair(stub, profile, case, n):
    program, old, new, public = fixture(case, n)
    with tempfile.TemporaryDirectory(dir=Path.cwd().parent) as temp:
        root = Path(temp).resolve()
        ws = root / "project"
        ws.mkdir()
        home = root / "home"
        home.mkdir()
        run_tuning.save(home, run_tuning.RunTuning(finish_check=False))
        registry = root / "models.toml"
        registry.write_text(f'[models.{profile}]\nbase_url = "{stub.url}/v1"\ntool_mode = "native"\nmodel="scripted"\n')
        (ws / "test.js").write_text("const f=require('./work'); const cases=[" + ",".join(public)
                                     + "]; console.log('examples.json '+cases.filter(Boolean).length+'/'+cases.length+' passed.');")
        cmd = "node test.js"
        accepted = {program, program.replace(old, new), program.replace(new, old)}
        runner = (ws / "test.js").read_text()

        def fixture_shell(toolbox, args, **kwargs):
            # Approved fixture only. No command from the model runs on the host.
            assert toolbox.root == ws and args == {"command": cmd}
            source = (ws / "work.js").read_text(encoding="utf-8-sig")
            assert source in accepted and (ws / "test.js").read_text() == runner
            public_run = subprocess.run(["node", "test.js"], cwd=ws, timeout=5, capture_output=True, text=True)
            return f"exit code {public_run.returncode}\n{public_run.stdout}"

        script = [oa_calls(("s1", "write_file", dict(path="work.js", content=program))),
                  oa_calls(("s2", "shell", dict(command=cmd)))]
        if case == "late":
            script.append(oa_calls(("s3", "edit_file", dict(path="work.js", old_text=new, new_text=old))))
        script += [oa_text("All tests passed."), oa_calls(("s4", "edit_file", dict(path="work.js", old_text=old, new_text=new))),
                   oa_text("Checked."), oa_text("Checked.")]
        stub.script.clear()
        stub.requests.clear()
        stub.queue(OPENAI_PATH, *script)
        # Reply to a generic "run what you built" with a check, not an oracle fix.
        def respond(body):
            if len(stub.script[OPENAI_PATH]) == 3:
                prompt = str(body["messages"][-1].get("content", ""))
                if "Final code review" not in prompt and "failed" not in prompt.lower():
                    stub.script[OPENAI_PATH][0] = oa_calls(("s4", "shell", dict(command=cmd)))
        stub.render_check = respond
        result = []
        original = Agent.run

        def capture(agent, *args, **kwargs):
            res = original(agent, *args, **kwargs)
            result.append((res, agent.gate.shells))
            return res

        out = io.StringIO()
        with patch.dict(os.environ, TRIGAMI_HOME=str(home)), patch.object(Agent, "run", capture), patch.object(Toolbox, "shell", fixture_shell):
            start = time.perf_counter()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                rc = cli.main(["--workspace", str(ws), "--models", str(registry), "--model", profile, "--quiet",
                               "--max-steps", str(len(script)-2),
                               "Implement the utility in work.js and run its tests."],
                              confirm=lambda tool, args, reason: (tool in ("write_file", "edit_file") and args.get("path") == "work.js")
                              or (tool == "shell" and args == {"command": cmd}), ask_ok=lambda *a: False, trust_env=False)
            ms = round((time.perf_counter()-start)*1000)
            sandbox.revoke(home)
        if not result:
            raise AssertionError(out.getvalue()[-600:])
        res, shells = result[0]
        chats = [r["body"] for r in stub.requests if r["path"] == OPENAI_PATH]
        assert all("k7" not in json.dumps(c["messages"][-1]) and "7.25" not in json.dumps(c["messages"][-1])
                   and "valueOf" not in json.dumps(c["messages"][-1]) for c in chats)
        if not shells or "examples.json" not in shells[0]["text"]:
            raise AssertionError((out.getvalue()[-400:], [r["text"][:160] for r in shells]))
        assert (ws / "work.js").read_text(encoding="utf-8-sig") in accepted
        return dict(profile=profile, case=case, ms=ms, status=res.status, rc=rc, checks=len(shells), calls=len(chats),
                    private=grade(ws, case, n), review=res.facts.get("edit_review", {}))


if __name__ == "__main__":
    server = StubServer().start()
    try:
        for i, profile in enumerate(("basalt", "nano-heretic", "glimmer-heretic")):
            for case in ("clean", "unique", "lookup", "late"):
                print(json.dumps(pair(server, profile, case, 13+i)), flush=True)
    finally:
        server.stop()
