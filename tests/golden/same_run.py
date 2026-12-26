"""A short scripted run in an ordinary project with no network machine on (build 125): everything the model server was sent.

`capture(mode)` returns the tool list, the whole conversation (the system prompt, and every tool result as the model saw it), the last
request and what the card is built from, for native tool calls and for calls written as text. The frozen file `prompts/no_machine_run.json` was written by this same script running
on commit 3fc8bd58, the last one before build 125, so tests/test_build125_same.py proves that such a run did not change. Regenerate it only
for a change that is meant to reach every run, and only after reading the difference:
  TRIGAMI_GOLDEN_UPDATE=1 ./.venv/Scripts/python.exe -m pytest tests/test_build125_same.py
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import replace
from pathlib import Path

from .prompt_capture import GOLDEN_DIR, _entry, _normalize, _pinned

FROZEN = GOLDEN_DIR / "no_machine_run.json"
MODES = ("native", "text")
TASK = "Change VALUE to 42 in calc.py so that the check passes."
STEPS = (
    [("read_file", {"path": "calc.py"})],
    [("shell", {"command": "echo checking"})],
    [("shell", {"command": "exit 3"})],
    [("edit_file", {"path": "calc.py", "old_text": "VALUE = 1", "new_text": "VALUE = 42"})],
    [("write_file", {"path": "notes.txt", "content": "VALUE is 42 now\n"}), ("shell", {"command": "echo 3 passed in 0.1s"})],
    [("read_file", {"path": "missing.py"})],
    [("no_such_tool", {"path": "x"})],
    [("read_file", {"path": "../outside.txt"})],
)


def _replies(mode: str) -> list[dict]:
    from tests.stub_server import oa_calls, oa_text
    out = []
    for n, calls in enumerate(STEPS):
        if mode == "native":
            out.append(oa_calls(*[(f"c{n}{i}", name, args) for i, (name, args) in enumerate(calls)]))
        else:
            first, *more = [{"tool": name, "args": args} for name, args in calls]
            out.append(oa_text("```json\n" + json.dumps({**first, **({"also": more} if more else {})}) + "\n```"))
    return out + [oa_text("Done: VALUE is 42 and the check passed.") for _ in range(12)]


def _shell(args: dict) -> str:
    """The shell's answers, fixed, so the run is the same on every system."""
    command = args["command"]
    return "exit code 3\nboom" if command == "exit 3" else "exit code 0\n" + command.removeprefix("echo ")


def _settle(value, ws: Path, home: Path):
    """The same value with the two temp folders replaced in every string."""
    if isinstance(value, str):
        return _normalize(value, ws, home)
    if isinstance(value, dict):
        return {k: _settle(v, ws, home) for k, v in value.items()}
    return [_settle(v, ws, home) for v in value] if isinstance(value, (list, tuple)) else value


def capture(mode: str, base: Path | None = None) -> dict:
    from tests.stub_server import OPENAI_PATH, StubServer
    from trigami.config import Settings
    from trigami.session import make_agent, memory_block, open_session, tune_session
    from trigami.ui.projects import ProjectStore
    stub = StubServer().start()
    try:
        stub.queue(OPENAI_PATH, *_replies(mode))
        with tempfile.TemporaryDirectory(prefix="same-", dir=str(base) if base else None) as tmp:
            home, ws = Path(tmp) / "home", Path(tmp) / "ws"
            home.mkdir()
            ws.mkdir()
            (ws / "calc.py").write_bytes(b"VALUE = 1\n")
            (home / "gui.json").write_text(json.dumps({"fresh_eyes": False}), encoding="utf-8")
            entry = replace(_entry(stub.url), tool_mode=mode)
            with _pinned(home):
                ProjectStore(home).ensure(str(ws))
                session = open_session(entry=entry, registry={"golden": entry}, reg_path=home / "models.toml", workspace=ws, home=home,
                                       settings=Settings(), confirm=lambda *a: True, trust_env=False)
                try:
                    session.toolbox.specs["shell"] = replace(session.toolbox.specs["shell"], func=_shell)
                    tuning = tune_session(session, trust_env=False)
                    agent = make_agent(session, tuning, max_steps=20, compact_at=80, memory=memory_block(session, tuning),
                                       project="golden-project", origin="ui")
                    result = agent.run(TASK)
                finally:
                    session.close()
            bodies = [r["body"] for r in stub.requests if r["path"] == OPENAI_PATH and isinstance(r["body"], dict)]
            facts = {k: v for k, v in (result.facts or {}).items() if k != "edit_review"}  # that one holds times
            got = {"status": result.status, "final": result.final, "facts": facts, "requests": len(bodies), "tools": bodies[0].get("tools") or [],
                   "run": max((b["messages"] for b in bodies), key=len), "last": bodies[-1]["messages"][1:]}
            return _settle(got, ws, home)
    finally:
        stub.stop()


def text_of(captures: dict) -> str:
    return json.dumps(captures, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
