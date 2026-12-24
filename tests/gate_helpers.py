"""Shared pieces for the gate and review tests: a scripted provider and an agent built on a temp folder."""

import json
import tempfile
import unittest
from pathlib import Path

from trigami.agent import Agent
from trigami.audit import AuditLog
from trigami.executor import Executor
from trigami.policy import Policy
from trigami.providers import AssistantTurn
from trigami.providers.base import ToolCall
from trigami.tools import Toolbox

_ids = iter(range(1, 10_000))


def call(name: str, **args) -> AssistantTurn:
    return AssistantTurn(tool_calls=[ToolCall(f"c{next(_ids)}", name, args)])


def say(text: str) -> AssistantTurn:
    return AssistantTurn(text=text)


def plan_set(*steps: str) -> AssistantTurn:
    return call("plan", action="set", steps="\n".join(steps))


def plan_done(n: int) -> AssistantTurn:
    return call("plan", action="done", step=n)


def standard_check(home) -> None:
    """"Check finished work: Standard" for runs of this home. Fresh eyes is on when nobody chose, and these scripted models have no reply for it."""
    (Path(home) / "gui.json").write_text(json.dumps({"fresh_eyes": False}), encoding="utf-8")


class ScriptProvider:
    """Answers each chat() call with the next scripted turn and records the messages it was sent."""

    def __init__(self, *turns: AssistantTurn):
        self.turns = list(turns)
        self.calls: list[tuple[list[dict], object]] = []

    def chat(self, messages, tools, **kwargs):
        self.calls.append((list(messages), tools))
        if not self.turns:
            raise AssertionError("the script ran out of turns")
        return self.turns.pop(0)

    def close(self):
        pass


class GateCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        (self.root / "a.txt").write_text("hello from a")
        self.audit_path = self.root.parent / (self.root.name + "-audit.jsonl")
        self.addCleanup(lambda: self.audit_path.unlink(missing_ok=True))
        self.events: list[tuple[str, dict]] = []

    def agent(self, provider, **kw) -> Agent:
        executor = Executor(Policy(self.root), Toolbox(self.root, trust_env=False), lambda *a: True,
                            audit=AuditLog(self.audit_path))
        return Agent(provider, executor, tool_mode="native", on_event=lambda k, d: self.events.append((k, d)), **kw)

    def audit_rows(self) -> list[dict]:
        import json
        if not self.audit_path.exists():
            return []
        return [json.loads(line) for line in self.audit_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def gate_rows(self) -> list[dict]:
        return [r for r in self.audit_rows() if r["tool"] == "gate"]

    def user_messages(self, provider, index: int) -> str:
        return "\n".join(str(m.get("content")) for m in provider.calls[index][0] if m.get("role") == "user")
