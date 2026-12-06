"""Golden prompt capture (cleanup program WP0, part 1).

Produces, for four session shapes, the system prompt and the tool list exactly as the model server receives them: one short scripted
run goes through the real builders (`open_session`, `tune_session`, `make_agent`, then `Agent.run`) against the stub HTTP model server
(`tests/stub_server.py`) with the OpenAI-compatible provider, and the first recorded request body is taken apart. Nothing here uses a
real model, the network, the real config home or the real Wisdom key folder.

Shapes (what each one stands for):
  chat        the GUI/CLI chat run:       open_session(...) + make_agent(origin="ui"), a typed task.
  braveheart  the same with Braveheart:   open_session(braveheart=True), the typed phrase having been seen.
  job         one job milestone run:      open_session(recall=False) like job/cli.py, then job.headless.SessionRunner.run_once
                                          (the real tune + make_agent + agent.run); only the JobLoop is a small stand-in object.
  worker      an MCP worker task:         open_session(recall=False, braveheart=False) like mcpserver/engine.py `_open`, then
                                          make_agent(caller="worker:...", job=<id>, guard_stream=True, origin="mcp") like `_run`.
                                          The Engine class itself is not built (it needs the serve-mcp process state).

Pinned, so the dump is the same on any machine, OS and temp folder (patched at the detection point, not post-processed):
  - the OS check for the "Just me" install guidance in Agent._mode_setup (`trigami.agent.sys` shows platform "win32") and the install
    scope itself ("user"); LOCALAPPDATA is a fixed fake path, so the tools-folder sentence is fixed;
  - Office / LibreOffice detection ("nothing installed", as tests/conftest.py does);
  - the synced OneDrive folders (`syncfolders.synced_places`): one fixed place, so a machine with no OneDrive (a CI runner) or a
    different one gets the same "Saved places" sentence; the sentence itself is still built by the real `places_text`;
  - bundled tools on PATH: PATH holds only the temp home folder (no MinGit, ripgrep, Git bash, nothing), `git`/`rg` lookups find nothing;
  - the task text is fixed (it matters: the packaging help is added only for a task that matches _PACKAGING_TASK; these tasks do not);
  - the config home is a fresh temp folder per capture and TRIGAMI_HOME points at it; settings are the defaults.

Normalized after the capture (the ONLY text rewriting; keep this list short):
  1. the temp workspace path (both slash styles, resolved or not)  ->  <WS>
  2. the temp config-home path                                      ->  <HOME>
  3. the fake LOCALAPPDATA path stays as is (it is a fixed string, not volatile)
  4. line endings: CRLF -> LF; no trailing-whitespace edits.
Everything else must already be stable; if a capture differs between two runs, find the source and pin it here.

Regenerate the frozen files on purpose with:
  TRIGAMI_GOLDEN_UPDATE=1 ./.venv/Scripts/python.exe -m pytest tests/test_golden_prompts.py
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

GOLDEN_DIR = Path(__file__).resolve().parent / "prompts"
SHAPES = ("chat", "braveheart", "job", "worker")
FAKE_LOCALAPPDATA = "C:\\Users\\golden\\AppData\\Local"
TASKS = {  # fixed task text per shape; none matches agent._PACKAGING_TASK
    "chat": "Write a file notes.txt with the word hello.",
    "braveheart": "Write a file notes.txt with the word hello.",
    "job": "Milestone 1: write a file notes.txt with the word hello.",
    "worker": "Write a file notes.txt with the word hello.",
}


class _SysWin32:
    """Stands in for the `sys` module inside trigami.agent only: the platform reads as Windows, everything else is the real sys."""
    platform = "win32"

    def __getattr__(self, name):
        return getattr(sys, name)


def _fixed_place():
    from trigami.places import Place
    return Place("OneDrive - G3NO SYSTEMS LLC", "onedrive", "local", r"C:\golden\OneDrive - G3NO SYSTEMS LLC")


_FIXED_PLACE = _fixed_place()


def _normalize(text: str, ws: Path, home: Path) -> str:
    text = text.replace("\r\n", "\n")
    for path, token in ((ws, "<WS>"), (home, "<HOME>")):
        for variant in {str(path), str(path.resolve()), str(path).replace("\\", "/"), str(path.resolve()).replace("\\", "/")}:
            text = text.replace(variant, token)
    return text


@contextlib.contextmanager
def _pinned(home: Path):
    from trigami import officeinfo
    officeinfo.reset_cache(officeinfo.NOTHING)
    env = {"TRIGAMI_HOME": str(home), "LOCALAPPDATA": FAKE_LOCALAPPDATA, "PATH": str(home)}
    try:
        with mock.patch.dict(os.environ, env), \
                mock.patch("trigami.agent.sys", _SysWin32()), \
                mock.patch("trigami.session._install_scope", lambda h: "user"),                 mock.patch("trigami.syncfolders.synced_places", lambda *a, **k: [_FIXED_PLACE]):
            yield
    finally:
        officeinfo.reset_cache(None)


def _entry(url: str):
    from trigami.registry import ModelEntry
    return ModelEntry(name="golden", base_url=f"{url}/v1", protocol="openai", tool_mode="native", model="golden-model")


def _open(shape: str, entry, ws: Path, home: Path):
    from trigami.config import Settings
    from trigami.session import open_session
    common = dict(entry=entry, registry={"golden": entry}, reg_path=home / "models.toml", workspace=ws, home=home,
                  settings=Settings(), confirm=lambda *a: False, trust_env=False)
    if shape == "chat":
        return open_session(braveheart=False, **common)
    if shape == "braveheart":
        return open_session(braveheart=True, **common)
    if shape == "job":  # job/cli.py: recall=False, reasoning=None
        return open_session(reasoning=None, recall=False, max_output=8000, **common)
    return open_session(braveheart=False, reasoning="auto", recall=False, **common)  # mcpserver/engine.py _open


def _run_shape(shape: str, entry, ws: Path, home: Path) -> None:
    from trigami.session import make_agent, memory_block, tune_session
    task = TASKS[shape]
    session = _open(shape, entry, ws, home)
    try:
        if shape == "job":
            from trigami.job.headless import SessionRunner

            class _Loop:  # the parts of JobLoop that SessionRunner.run_once reads
                grow_mode = "off"
                unmetered = False
                milestones_view = None

                def run_limit(self):
                    return 3

                def run_ceiling(self):
                    return 3

            runner = SessionRunner(lambda: session, trust_env=False, compact_at=80)
            runner.bind(_Loop())
            runner.run_once(task, "", None, None)
            return
        tuning = tune_session(session, trust_env=False)
        if shape == "worker":
            agent = make_agent(session, tuning, max_steps=3, compact_at=80, instructions="", memory=memory_block(session, tuning),
                               caller="worker:golden", job="golden-job", project="golden-project", guard_stream=True, origin="mcp")
            agent.extend_budget = False
        else:
            agent = make_agent(session, tuning, max_steps=3, compact_at=80, stream=False, guard_stream=True, instructions="",
                               memory=memory_block(session, tuning), project="golden-project", tidy=True, origin="ui")
        agent.run(task)
    finally:
        session.close()


def capture(shape: str, base: Path | None = None) -> tuple[str, list]:
    """(system prompt text, tools array) of the first model request of one shape, normalized as documented above.
    `base` is the folder the temp home and workspace are made in (default: the system temp folder)."""
    from tests.stub_server import OPENAI_PATH, StubServer, oa_text
    stub = StubServer().start()
    try:
        stub.queue(OPENAI_PATH, *[oa_text("Done.") for _ in range(12)])
        with tempfile.TemporaryDirectory(prefix="golden-", dir=str(base) if base else None) as tmp:
            root = Path(tmp)
            home, ws = root / "home", root / "ws"
            home.mkdir()
            ws.mkdir()
            with _pinned(home):
                _run_shape(shape, _entry(stub.url), ws, home)
            reqs = [r for r in stub.requests if r["path"] == OPENAI_PATH and isinstance(r["body"], dict)]
            if not reqs:
                raise RuntimeError(f"golden prompts: the {shape} run sent no model request")
            body = reqs[0]["body"]
            system = next(m for m in body["messages"] if m.get("role") == "system")["content"]
            if not isinstance(system, str):
                system = "".join(p.get("text", "") for p in system)
            tools = body.get("tools") or []
            system = _normalize(system, ws, home)
            tools = json.loads(_normalize(json.dumps(tools), ws, home))
            return system, tools
    finally:
        stub.stop()


def tools_json(tools: list) -> str:
    return json.dumps(tools, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def sizes(system: str, tools: list) -> dict:
    return {"system_chars": len(system), "tool_json_chars": len(tools_json(tools)), "tool_count": len(tools)}


def paths(shape: str) -> tuple[Path, Path]:
    return GOLDEN_DIR / f"{shape}.system.txt", GOLDEN_DIR / f"{shape}.tools.json"


def sizes_text(all_sizes: dict) -> str:
    lines = ["# Golden prompt sizes", "",
             "Characters of the frozen system prompt, the pretty-printed tool JSON file, and the number of tools, per shape.",
             "Regenerated together with the golden files (see ../README.md).", "",
             "| shape | system chars | tool JSON chars | tools |", "|---|---|---|---|"]
    for shape in SHAPES:
        s = all_sizes[shape]
        lines.append(f"| {shape} | {s['system_chars']} | {s['tool_json_chars']} | {s['tool_count']} |")
    return "\n".join(lines) + "\n"


def write_all(captures: dict) -> None:
    GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
    all_sizes = {}
    for shape, (system, tools) in captures.items():
        sp, tp = paths(shape)
        sp.write_bytes(system.encode("utf-8"))
        tp.write_bytes(tools_json(tools).encode("utf-8"))
        all_sizes[shape] = sizes(system, tools)
    (GOLDEN_DIR / "SIZES.md").write_bytes(sizes_text(all_sizes).encode("utf-8"))
