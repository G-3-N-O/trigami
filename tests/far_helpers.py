"""Shared pieces for the build 125 tests of parts B and C: a saved machine, a pretend far end for its connection, and a run built the way
every front end builds one (`open_session`, then `make_agent`) with a scripted model. No network, no real machine, no real model."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from trigami.config import Settings
from trigami.registry import ModelEntry
from trigami.remote.manager import RemoteManager
from trigami.remote.ssh import Out
from trigami.remote.store import HostStore, Pin
from trigami.session import make_agent, memory_block, open_session
from trigami.tuning import Tuning
from trigami.ui.projects import ProjectStore

from .test_b85_stuck import Model
from .test_remote_scratch import FakeMachine

HERE = "DESKPC"  # what this computer is called in these tests
PIN = Pin("ssh-ed25519", "AAAA", "SHA256:x")


class FarBox(FakeMachine):
    """Files in memory, and commands answered by `on_run(command)`: an exit code and the text it printed."""

    def __init__(self, files=None, on_run=None):
        super().__init__({p: (t.encode() if isinstance(t, str) else t) for p, t in (files or {}).items()})
        self.on_run = on_run or (lambda command: (0, "ok"))
        self.commands: list[str] = []
        self.hosts: list[str] = []

    def run_tracked(self, host, command, timeout=60.0):
        self.commands.append(command)
        self.hosts.append(host.name)
        code, text = self.on_run(command)
        return Out(code, text, ""), ""

    def sftp(self, host, lines, *args, **kw):
        if lines[0].startswith("cd "):  # build 126: the look for the project's folder before a run; it is there, and not counted here
            return Out(0, "", "")
        self.hosts.append(host.name)
        return super().sftp(host, lines, *args, **kw)

    def text(self, path: str) -> str:
        return self.files[path].decode()


def add_machine(home: Path, name: str = "box", *, on: bool = True, pin: bool = True, **fields) -> None:
    store = HostStore(home)
    store.put(name, {"address": "10.0.0.5", "account": "claude", "auth": "agent", "os": "posix", "access": "rw", "roots": ["/work"],
                     "confirm": "allow", **fields})
    if pin:
        store.set_pin(name, PIN)
        store.set_enabled(name, on)


def add_project(home: Path, ws: Path, machine: str = "", folder: str = "") -> dict:
    store = ProjectStore(home)
    proj = store.ensure(str(ws), active=True)
    return store.update(proj["id"], machine=machine, machine_folder=folder) if machine else proj


def entry_of(**kw) -> ModelEntry:
    return ModelEntry(**{"name": "m", "base_url": "http://127.0.0.1:9/v1", **kw})


def open_run(home: Path, ws: Path, far: FarBox | None = None, *, entry=None, settings: Settings | None = None, confirm=None, **kw):
    """`open_session` as a front end calls it. `far`: the pretend far end (None: no manager is given, as when no machine was ever set up)."""
    entry = entry or entry_of()
    remote = RemoteManager(home, transport=far) if far is not None else None
    return open_session(entry=entry, registry={entry.name: entry}, reg_path=home / "models.toml", workspace=ws, home=home,
                        settings=settings or Settings(), confirm=confirm or (lambda *a: True), remote=remote, trust_env=False,
                        **{"fallback": False, **kw})


def agent_of(session, model, *, text: bool = False, events: list | None = None, **kw):
    """The run's agent with `model` (a scripted provider) in place of the real one."""
    session.provider = model
    tuning = Tuning(tool_mode="text" if text else "native", tool_mode_source="explicit", input_budget=100_000)
    return make_agent(session, tuning, **{"max_steps": 40, "compact_at": 80, "memory": memory_block(session, tuning), "origin": "ui",
                                          "on_event": (lambda k, d: events.append((k, d))) if events is not None else None, **kw})


def system_of(session, *, text: bool = False, task: str = "Fix the script on box.", **kw) -> tuple[str, list]:
    """The system prompt and the tool list a run with this task starts with."""
    agent = agent_of(session, Model(None), text=text, **kw)
    agent._task_text = task
    agent._tool_skip = agent._decide_tools(task)
    system, tools = agent._mode_setup()
    return system, tools or []


def standard_home(home: Path) -> Path:
    """A config home with fresh eyes off (these scripted models have no reply for it)."""
    home.mkdir(parents=True, exist_ok=True)
    (home / "gui.json").write_text(json.dumps({"fresh_eyes": False}), encoding="utf-8")
    return home


def with_shell(session, func) -> None:
    session.toolbox.specs["shell"] = replace(session.toolbox.specs["shell"], func=func)
