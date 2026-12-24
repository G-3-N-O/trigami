"""Scripted-model replay (cleanup program WP0, part 2).

Three scripted runs go through the REAL agent loop (`trigami.agent.Agent`, a real Tracker, Ladder, Executor, Policy and Toolbox, a real
Gate, the real finish check, goldfish reader and compaction) and a REAL provider (the OpenAI-compatible adapter). The only stand-ins:

  * the model: `tests/stub_server.py` answers over HTTP from a rule (`Script`) that looks at the request it just got, so the order of
    the scripted replies cannot drift when a helper call (finish check, goldfish, summary) sits between two main calls;
  * the shell tool: a function with fixed results (a real shell is not the same on every machine); web_search: a fixed list;
  * the fallback model (run "stuck"): a fake that records what it was asked;
  * the clock: the tracker and the agent's compaction stopwatch use a fixed clock. Otherwise a busy PC can cross
    the 50 ms reporting threshold and add a wait to the timing event. The outer benchmark still uses real time.

The output of a run is the exact sequence of request bodies sent to the model (the stub's view, after JSON decoding, key order kept)
and the events the loop emitted. `record()` turns that into the stored form; the test compares a fresh run to the stored one.

Volatile text that is normalized before anything is hashed or stored (this is the whole list):
  1. the workspace folder (any spelling: backslashes, slashes, doubled backslashes)  -> <WS>
  2. the temp home (settings and help log folder)                                      -> <HOME>
  3. (pinned, not normalized) the per-user tools folder of the install-scope paragraph is patched to the fixed text <TOOLS>
  4. the audit file next to the workspace                                              -> <AUDIT>
  5. run ids: 12 hex characters under a "run_id"/"run" key (the run's own id is pinned too)  -> <RUN>
  6. any event field whose key says a duration or a time (secs, seconds, ms, elapsed, wall, at, ts) -> "<t>"
  7. the `line` text of the `run_timing` event (it prints seconds and a percent of time)  -> "<t>"
Machine-dependent detections are pinned, not normalized: the shell tool text says PowerShell (`tools.IS_WINDOWS` is True), the install
scope is "user", the clock is fake, the shell and the search are fakes, and the Wisdom lessons bank is off (a bare Agent has none).
"""

from __future__ import annotations

import dataclasses
import difflib
import hashlib
import json
import re
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.gate_helpers import standard_check
from tests.stub_server import OPENAI_PATH, StubServer, oa_calls, oa_text
from trigami import finishcheck, goldfish, hooks, track
from trigami.agent import Agent
from trigami.audit import AuditLog
from trigami.executor import Executor
from trigami.fallback import DayCounter, FallbackConfig, FallbackEscalator, FallbackProvider
from trigami.gate import Gate
from trigami.ladder import LadderConfig
from trigami.policy import Policy
from trigami.providers import AssistantTurn, make_provider
from trigami.registry import ModelEntry
from trigami.tools import Toolbox

GOLDEN_DIR = Path(__file__).resolve().parent / "replay"
RUNS = ("build", "stuck", "long")

import socket
PUBLIC = lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]  # noqa: E731
_TIME_KEY = re.compile(r"(secs|seconds|_ms$|elapsed|wall|^at$|^ts$|duration)", re.I)
_RUN_ID = re.compile(r"\b[0-9a-f]{12}\b")
SEARCH_RESULTS = "1. B-tree split fix\n   https://example.test/fix\n   Split the node before inserting"
PASS_PYTEST = "exit code 0\n.. [100%]\n2 passed in 0.1s"
STUCK_CHECK = "python checks\\t_btree.py"  # build 98: not under .scratch (a failing probe there never declares the run stuck)
STUCK_FAIL = "exit code 1\nTraceback (most recent call last):\n  File \"btree.py\", line 9\nAssertionError: node 1034 missing"
STUCK_PASS = "exit code 0\n12 passed in 0.4s"

APP = "def total(xs):\n    return sum(xs)\n"
TEST_APP = "from app import total\n\n\ndef test_total_adds_up():\n    assert total([1, 2, 3]) == 6\n\n\ndef test_empty_is_zero():\n    assert total([]) == 0\n"


# ---------------------------------------------------------------------------------------------------- normalizing
class Norm:
    def __init__(self, ws: Path, home: Path, audit: Path):
        def spellings(p: Path) -> list[str]:
            s = str(p)
            return sorted({s, s.replace("\\", "/"), s.replace("\\", "\\\\")}, key=len, reverse=True)
        self.pairs = [(x, "<AUDIT>") for x in spellings(audit)] + [(x, "<WS>") for x in spellings(ws)] + [(x, "<HOME>") for x in spellings(home)]

    def text(self, s: str) -> str:
        for old, new in self.pairs:
            s = s.replace(old, new)
        return s

    def obj(self, o, key: str = ""):
        if isinstance(o, str):
            return self.text(o)
        if isinstance(o, dict):
            return {k: ("<t>" if _TIME_KEY.search(str(k)) and isinstance(v, (int, float)) and not isinstance(v, bool) else
                        "<RUN>" if str(k) in ("run_id", "run") and isinstance(v, str) and _RUN_ID.fullmatch(v) else self.obj(v, str(k)))
                    for k, v in o.items()}
        if isinstance(o, (list, tuple)):
            return [self.obj(x, key) for x in o]
        return o


def canon(body) -> str:
    """The exact text hashed: JSON in the key order the provider sent (a key moved is a changed request), no spaces."""
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def digest(body) -> str:
    return hashlib.sha256(canon(body).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------------------------------- scripted model
class Script:
    """The stub model's brain. `main(messages, n)` answers the loop's own calls (n counts them from 1); a call whose first message is a
    helper's system text (finish check, goldfish reader, summary) is answered from `helpers` and not counted."""

    def __init__(self, main, finish=None, gold=None, summary=None):
        self.main, self.finish, self.gold, self.summary = main, finish or [], gold or [], summary or []
        self.n = 0
        self.kinds: list[str] = []  # which brain answered request i

    def answer(self, body: dict):
        messages = body.get("messages") or []
        head = str(messages[0].get("content", "")) if messages else ""
        if head.startswith(finishcheck.SYSTEM[:40]) or head.startswith(finishcheck.RECHECK_SYSTEM[:40]):
            kind, queue = "finish_check", self.finish
        elif head.startswith(goldfish.SYSTEM[:40]):
            kind, queue = "goldfish", self.gold
        elif head.startswith(track.SUMMARY_SYSTEM[:40]):
            kind, queue = "summary", self.summary
        else:
            self.n += 1
            self.kinds.append("main")
            return self.main(messages, self.n)
        self.kinds.append(kind)
        if not queue:
            return (500, {"error": f"no scripted {kind} reply"})
        r = queue.pop(0)
        return oa_text(r(messages) if callable(r) else r)


class _Queue(list):
    """Stands in for the stub's per-path list: `pop(0)` asks the Script, with the request the stub just recorded."""

    def __init__(self, stub: StubServer, script: Script):
        super().__init__([0])
        self.stub, self.script = stub, script

    def pop(self, index=-1):
        out = self.script.answer(self.stub.requests[-1]["body"])
        if isinstance(out, dict) and "choices" in out:
            return out
        if isinstance(out, AssistantTurn):
            return oa_calls(*[(c.id, c.name, c.arguments) for c in out.tool_calls]) if out.tool_calls else oa_text(out.text)
        return out

    def __bool__(self):
        return True


def call(name: str, *, cid: str, **args):
    return oa_calls((cid, name, args))


def calls(*items):
    """One reply with several tool calls: items are (id, name, args)."""
    return oa_calls(*items)


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


class FakeFallback:
    """The fallback model: records what it was asked (the stuck run's hand-off) and answers with fixed advice."""

    def __init__(self, answers):
        self.answers, self.log = list(answers), []

    def chat(self, messages, tools, **kw):
        self.log.append(list(messages))
        return AssistantTurn(text=self.answers.pop(0) if self.answers else "no idea")

    def close(self):
        pass


def _timing_line(kind: str, data):
    if kind == "run_timing" and isinstance(data, dict) and "line" in data:
        data = dict(data, line="<t>")
    return data


# ---------------------------------------------------------------------------------------------------- one run
@dataclasses.dataclass
class Replay:
    name: str
    requests: list[dict]       # [{"to": "model"|"fallback", "kind": ..., "body": normalized body}]
    events: list[dict]         # [{"kind": ..., "data": normalized}]
    result: dict
    searches: list[str]
    shell_commands: list[str]


def _entry(stub: StubServer) -> ModelEntry:
    return ModelEntry("stub", f"{stub.url}/v1", protocol="openai", tool_mode="native", model="stub-model")


def run_scenario(name: str, base: Path) -> Replay:
    """Run one scripted scenario inside `base` (a fresh empty folder) and return what the model was sent and what the loop emitted."""
    spec = SCENARIOS[name]
    ws = (base / "ws").resolve()
    home = (base / "home").resolve()
    ws.mkdir()
    home.mkdir()
    standard_check(home)  # the record covers the goldfish reader and the finish check, which fresh eyes would stand in for
    audit_path = (base / "audit.jsonl").resolve()
    for rel, text in spec.get("files", {}).items():
        (ws / rel).write_text(text, encoding="utf-8")
    norm = Norm(ws, home, audit_path)
    script: Script = spec["script"]()
    shell_log: list[str] = []
    searches: list[str] = []
    events: list[tuple[str, dict]] = []
    shell_n = [0]

    stub = StubServer()
    stub.script[OPENAI_PATH] = _Queue(stub, script)
    stub.start()
    provider = make_provider(_entry(stub), trust_env=False)
    fallback = FakeFallback(spec["fallback"]) if spec.get("fallback") else None
    fb_times: list[tuple[int, int]] = []  # (index in fallback.log, how many stub requests had been made when it was asked)
    env = {"TRIGAMI_HOME": str(home)}
    for k in ("LOCALAPPDATA", "APPDATA", "USERPROFILE", "HOME"):  # never the real folders of whoever runs the test
        env[k] = str(base / "env" / k.lower())
        (base / "env" / k.lower()).mkdir(parents=True, exist_ok=True)
    try:
        with mock.patch.dict("os.environ", env), \
                mock.patch("trigami.tools.IS_WINDOWS", True), \
                mock.patch("trigami.installscope.tools_folder", lambda: "<TOOLS>"), \
                mock.patch("trigami.track.time", SimpleNamespace(monotonic=(clock := Clock()))), \
                mock.patch("trigami.agent.time", SimpleNamespace(monotonic=time.monotonic, perf_counter=clock)):
            hooks.clear()
            tb = Toolbox(ws, trust_env=False)
            for _n in ("make_spreadsheet", "make_document", "make_slides"):
                tb.specs.pop(_n, None)  # 1.22.0: the scripted runs were recorded on the older tool list and a fixed budget
            tb.install_scope = lambda: "user"

            def fake_search(args):
                searches.append(str(args.get("query")))
                return SEARCH_RESULTS
            tb.specs["web_search"] = dataclasses.replace(tb.specs["web_search"], func=fake_search)

            def fake_shell(args):
                shell_n[0] += 1
                cmd = str(args.get("command", ""))
                shell_log.append(cmd)
                return spec["shell"](cmd, shell_n[0])
            tb.specs["shell"] = dataclasses.replace(tb.specs["shell"], func=fake_shell)

            prov, escalator = provider, None
            if fallback is not None:
                orig_chat = fallback.chat

                def noting_chat(messages, tools, **kw):
                    fb_times.append((len(fallback.log), len(stub.requests)))
                    return orig_chat(messages, tools, **kw)
                fallback.chat = noting_chat
                cfg = FallbackConfig(model="claude", on_stuck=True, mode="auto", daily_cap=30)
                prov = FallbackProvider(provider, "local", lambda: fallback, "Claude", cfg, DayCounter(home), None)
                escalator = FallbackEscalator(prov)
            executor = Executor(Policy(ws, resolver=PUBLIC), tb, lambda *a: True, audit=AuditLog(audit_path))
            kw = dict(spec.get("agent", {}))
            if spec.get("gate"):
                kw["gate"] = Gate(ws)
            if spec.get("ladder"):
                kw["ladder"] = LadderConfig(can_switch_mode=False, research=True, escalation=fallback is not None, handoff=False)
            agent = Agent(prov, executor, tool_mode="native", on_event=lambda k, d: events.append((k, d)), escalator=escalator, **kw)
            agent.help_home = home
            agent.tool_groups = not spec.get("all_tools")  # 2.0.0 (toolgroups.py): a run can keep every tool
            agent.run_id = "0123456789ab"
            res = agent.run(spec["task"])
    finally:
        stub.stop()
        provider.close()
        hooks.clear()

    timeline: list[dict] = []
    fb_at = list(fb_times)
    for j, req in enumerate(stub.requests):
        while fb_at and fb_at[0][1] <= j:
            i, _ = fb_at.pop(0)
            timeline.append({"to": "fallback", "kind": "fallback", "body": norm.obj({"messages": fallback.log[i]})})
        kind = script.kinds[j] if j < len(script.kinds) else "?"
        timeline.append({"to": "model", "kind": kind, "body": norm.obj(req["body"])})
    for i, _ in fb_at:
        timeline.append({"to": "fallback", "kind": "fallback", "body": norm.obj({"messages": fallback.log[i]})})
    return Replay(
        name=name, requests=timeline,
        events=[{"kind": k, "data": _timing_line(k, norm.obj(d))} for k, d in events],
        result={"status": res.status, "final": norm.text(str(res.final)), "steps": res.steps},
        searches=[norm.text(s) for s in searches], shell_commands=[norm.text(c) for c in shell_log])


# ---------------------------------------------------------------------------------------------------- the stored form
def record(rp: Replay) -> tuple[list[str], list[str]]:
    """(jsonl lines of the requests, jsonl lines of the events). The system message and the tool list are written once (request 1) and
    named `"=1"` where a later request repeats them; the hash always covers the full body."""
    first_system = first_tools = None
    lines = []
    for i, r in enumerate(rp.requests, 1):
        body = r["body"]
        shown = dict(body)
        msgs = shown.get("messages")
        if isinstance(msgs, list) and msgs and msgs[0].get("role") == "system":
            if first_system is None:
                first_system = msgs[0]
            elif msgs[0] == first_system:
                shown["messages"] = [{"role": "system", "content": "=1"}] + msgs[1:]
        if "tools" in shown:
            if first_tools is None:
                first_tools = shown["tools"]
            elif shown["tools"] == first_tools:
                shown["tools"] = "=1"
        text = canon(body)
        lines.append(json.dumps({"i": i, "to": r["to"], "kind": r["kind"], "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                                 "chars": len(text), "body": shown}, ensure_ascii=False, separators=(",", ":")))
    ev = [json.dumps({"kind": e["kind"], "data": e["data"]}, ensure_ascii=False, separators=(",", ":"), sort_keys=True) for e in rp.events]
    ev.append(json.dumps({"kind": "_result", "data": rp.result}, ensure_ascii=False, separators=(",", ":"), sort_keys=True))
    return lines, ev


def load_requests(path: Path) -> list[dict]:
    """The stored requests with the `"=1"` marks filled in again (full bodies, as run_scenario produced them)."""
    out, first_system, first_tools = [], None, None
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        body = row["body"]
        msgs = body.get("messages")
        if isinstance(msgs, list) and msgs and msgs[0].get("role") == "system":
            if msgs[0].get("content") == "=1" and first_system is not None:
                body["messages"] = [first_system] + msgs[1:]
            elif first_system is None:
                first_system = msgs[0]
        if body.get("tools") == "=1":
            body["tools"] = first_tools
        elif "tools" in body and first_tools is None:
            first_tools = body["tools"]
        row["body"] = body
        out.append(row)
    return out


def body_lines(body) -> list[str]:
    """A request body as readable lines, one per message (and one for everything else), for a diff."""
    out = []
    for k, v in body.items():
        if k == "messages" and isinstance(v, list):
            for i, m in enumerate(v):
                out.append(f"messages[{i}] {json.dumps(m, ensure_ascii=False)}")
        elif k == "tools" and isinstance(v, list):
            out.append("tools " + ",".join(str(t.get("function", {}).get("name")) for t in v) + f" ({len(json.dumps(v))} chars)")
            out.append("tools-json " + json.dumps(v, ensure_ascii=False))
        else:
            out.append(f"{k} {json.dumps(v, ensure_ascii=False)}")
    return out


def first_difference(stored: list[dict], fresh: list[dict], limit: int = 6000) -> str:
    """Where the fresh run first differs from the stored one: the request number and a unified diff of its body, message by message."""
    for i in range(max(len(stored), len(fresh))):
        if i >= len(stored):
            return f"request {i + 1}: the fresh run sent a request the record does not have ({fresh[i]['kind']})"
        if i >= len(fresh):
            return f"request {i + 1}: the record has a request ({stored[i]['kind']}) the fresh run never sent"
        a, b = stored[i]["body"], fresh[i]["body"]
        if digest(a) != digest(b):
            diff = "\n".join(difflib.unified_diff(body_lines(a), body_lines(b), "recorded", "fresh", lineterm="", n=1))
            if len(diff) > limit:
                diff = diff[:limit] + f"\n... ({len(diff) - limit} more characters of diff)"
            return f"request {i + 1} ({fresh[i]['kind']}) differs:\n{diff}"
    return ""


def first_event_difference(stored: list[str], fresh: list[str]) -> str:
    for i in range(max(len(stored), len(fresh))):
        a = stored[i] if i < len(stored) else "(no such event in the record)"
        b = fresh[i] if i < len(fresh) else "(no such event in the fresh run)"
        if a != b:
            diff = "\n".join(difflib.unified_diff([a], [b], "recorded", "fresh", lineterm=""))
            return f"event {i + 1} differs:\n{diff[:3000]}"
    return ""


# ---------------------------------------------------------------------------------------------------- scenario 1: build
BUILD_TASK = ("Write app.py with a function total(xs) and test it with pytest in test_app.py.\n"
              "- total must add all the numbers in the list\n- an empty list must give 0\n- never use eval or exec")


def _build_script() -> Script:
    def main(messages, n):
        if n == 1:
            return call("plan", cid="b1", action="set", steps="write app.py and its tests\nrun the tests\nreport the result")
        if n == 2:  # two writes in one reply (batching)
            return calls(("b2", "write_file", {"path": "app.py", "content": APP}),
                         ("b3", "write_file", {"path": "test_app.py", "content": TEST_APP}))
        if n == 3:
            return call("plan", cid="b4", action="done", step=1)
        if n == 4:  # says done without ever having run the program: the verify nudge sends it back
            return oa_text("Done: app.py and test_app.py are written.")
        if n == 5:
            return call("shell", cid="b5", command="python -m pytest -q")
        if n == 6:  # two plan steps are still open: the gate holds this "done"
            return oa_text("Done: total works and the tests pass.")
        if n == 7:
            return call("plan", cid="b6", action="done", step=2)
        if n == 8:  # only the wrap-up step is left and the tests are green: the finish nudge says so
            return call("plan", cid="b7", action="done", step=3)
        if n == 9:  # a last small change after the tests passed: the end-of-run test rerun has to look again
            return call("edit_file", cid="b8", path="app.py", old_text="    return sum(xs)", new_text="    return sum(xs)  # adds the list")
        return oa_text("Done: app.py adds a list of numbers, an empty list gives 0, and test_app.py passes (2 passed).")
    return Script(main,
                  finish=["R1 | total adds all the numbers in the list | T1,E1\nR2 | an empty list gives 0 | T2,E1\nR3 | never use eval or exec | E1"],
                  gold=["ALL MET"])


def _build_shell(cmd: str, k: int) -> str:
    return PASS_PYTEST if "pytest" in cmd else "exit code 0\nok"


# ---------------------------------------------------------------------------------------------------- scenario 2: stuck
STUCK_TASK = "make the B-tree stress test pass"


def _stuck_script() -> Script:
    def main(messages, n):
        if n == 1:
            return call("plan", cid="s1", action="set", steps="fix the B+ tree internal node split\nwrite the notes")
        if n == 2:
            return call("read_file", cid="s2", path="btree.py")
        if n <= 18:
            k = (n - 3) // 2
            if n % 2 == 1:
                return call("edit_file", cid=f"s{n}", path="btree.py", old_text=f"VALUE = {k}", new_text=f"VALUE = {k + 1}")
            return call("shell", cid=f"s{n}", command=STUCK_CHECK)
        if n == 19:
            return call("plan", cid="s19", action="done", step=1)
        if n == 20:
            return call("plan", cid="s20", action="done", step=2)
        return oa_text("Done: the B-tree stress test passes after splitting the node before the insert.")
    return Script(main)


def _stuck_shell(cmd: str, k: int) -> str:
    return STUCK_PASS if k >= 8 else STUCK_FAIL


# ---------------------------------------------------------------------------------------------------- scenario 3: long
LONG_TASK = "Write a small report generator in parts: part1.py to part5.py, then fix part1.py."
FILLER = "# " + "x" * 70 + "\n"


def _long_script() -> Script:
    def main(messages, n):
        if n == 1:
            return call("plan", cid="l1", action="set", steps="write the five parts\nfix part1\nreport")
        if 2 <= n <= 7:
            i = n - 1
            return call("write_file", cid=f"l{n}", path=f"part{i}.py", content=f"PART = {i}\n" + FILLER * 36)
        if n == 8:
            return call("plan", cid="l8", action="done", step=1)
        if n == 9:
            return call("edit_file", cid="l9", path="part1.py", old_text="PART = 1", new_text="PART = 10")
        if n == 10:
            return call("shell", cid="l10", command="python part1.py")
        if n == 11:
            return call("plan", cid="l11", action="done", step=2)
        if n == 12:
            return call("plan", cid="l12", action="done", step=3)
        return oa_text("Done: the five parts are written and part1.py is fixed.")
    return Script(main, summary=["Goal: five report parts. Written so far: part1.py and part2.py (filler comments). Next: part3.py to part5.py.",
                                "Goal: five report parts. Written so far: part1.py to part4.py (filler comments). Next: part5.py, then fix part1.py."])


SCENARIOS: dict[str, dict] = {
    "build": {"script": _build_script, "task": BUILD_TASK, "shell": _build_shell, "gate": True,
              "agent": {"max_steps": 30, "stall_steps": 50}},
    "stuck": {"script": _stuck_script, "task": STUCK_TASK, "shell": _stuck_shell, "ladder": True,
              "files": {"btree.py": "VALUE = 0\n"}, "fallback": ["Split the node before inserting the key, then re-run."],
              "agent": {"max_steps": 60, "stall_steps": 80}},
    "long": {"script": _long_script, "task": LONG_TASK, "shell": _build_shell,
             "agent": {"max_steps": 40, "stall_steps": 50, "context_window": 9500, "input_budget": 7500, "compact_at": 80,
                       "keep_turns": 2, "elide_after": 4},
             "all_tools": True},  # 2.0.0: the full tool list, so the window fills and compaction happens as recorded
}


def run_in_temp(name: str, tmp_root: Path | None = None) -> Replay:
    with tempfile.TemporaryDirectory(dir=tmp_root) as d:
        return run_scenario(name, Path(d))
