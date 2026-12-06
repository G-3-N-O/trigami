"""Run the public Rig Score v2 suite against a real (or stubbed) model endpoint, in a throwaway folder.

Safety, in order of importance:
- It never runs by itself. `ScoreJob.start` is called only by the GUI route after the user confirmed.
- The workspace is a new folder in the system temp area, never inside a project or the config home. The
  policy is built here, not read from disk: the `safe` profile, the temp folder as the only root, no
  Braveheart, no auto-allow, shell and web tools removed, no MCP server started.
- With nobody to answer a question, a confirm is declined, except one: overwriting a file INSIDE the throwaway
  folder with `write_file` (the edit tasks need it). Nothing else is ever approved (`sandbox_confirm`).
- The checkers run the task's tests in a separate Python process in that folder (a time limit, a scrubbed
  environment). That is code the model wrote, so it runs only inside the throwaway folder.
- The folder is deleted when the run ends, however it ends.
- Nothing is uploaded; the only network traffic is to the model endpoint of the chosen registry entry.
"""

from __future__ import annotations

import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path

import httpx

from ..cli import clean
from ..config import RootSpec, Settings
from ..providers.ollama import OllamaProvider
from ..providers.openai_compat import OpenAICompatProvider
from ..session import make_agent, open_session, tune_session
from ..track import DEFAULT_COMPACT_AT
from . import longctx, scoring, suite
from .interface import SCORE_VERSION, run_suite

SEED = 20261027


class NullMcp:
    """Stands in for the MCP manager so that no connected server is started during a score run."""

    class _Store:
        def allow_map(self):
            return {}

    class _Snap:
        tools: dict = {}
        warnings: tuple = ()

    store = _Store()

    def snapshot(self):
        return self._Snap()

    def is_up(self, name):
        return False

    def shutdown(self):
        pass


def make_sandbox() -> Path:
    return Path(tempfile.mkdtemp(prefix="trigami-rigscore-")).resolve()


def remove_sandbox(path: Path) -> None:
    for _ in range(5):
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return
        time.sleep(0.2)


def sandbox_settings(sandbox: Path) -> Settings:
    return Settings.from_dict({"profile": "safe", "roots": [{"path": str(sandbox), "mode": "rw"}]}, "rigscore")


def sandbox_confirm(sandbox: Path):
    """The only question a score run answers yes to: `write_file` onto a path that resolves inside the throwaway
    folder (an edit of a file the task gave the model). Everything else, and anything outside, is declined."""
    root = Path(sandbox).resolve()

    def confirm(tool: str, args: dict, reason: str) -> bool:
        if tool != "write_file" or not isinstance(args, dict) or not isinstance(args.get("path"), str):
            return False
        try:
            target = (root / args["path"]).resolve()
        except (OSError, ValueError):
            return False
        return target != root and target.is_relative_to(root)
    return confirm


def sampling_for(provider) -> dict:
    """Temperature 0 everywhere, plus a fixed seed where the API accepts one. Anything else is tagged nondeterministic."""
    if isinstance(provider, (OpenAICompatProvider, OllamaProvider)):
        return {"temperature": 0, "seed": SEED, "deterministic": True, "tag": f"temperature 0, seed {SEED}"}
    return {"temperature": 0, "seed": None, "deterministic": False, "tag": "nondeterministic (temperature 0, no seed available)"}


class LiveHarness:
    """The `Harness` for a real endpoint. One session (provider + policy + executor) for the whole run."""

    def __init__(self, session, tuning, sandbox: Path, *, cancel: threading.Event, clock=time.perf_counter) -> None:
        self.session, self.tuning, self.sandbox, self.cancel, self.clock = session, tuning, sandbox, cancel, clock
        self._agent = None

    def _chat(self, prompt: str, *, stream: bool = False):
        first = []
        t0 = self.clock()

        def on_delta(_text):
            if not first:
                first.append(self.clock())
        turn = self.session.provider.chat([{"role": "user", "content": prompt}], None, **({"on_delta": on_delta} if stream else {}))
        return turn, t0, self.clock(), (first[0] if first else None)

    def probe_speed(self, run_index: int = 1) -> dict:
        """Decode speed from a short answer, then prefill speed and time to first token from a ~8k prompt. Cold start
        is not measured: the engine is already running and Trigami does not stop or start it."""
        out = {"decode_tps": None, "prefill_tps": None, "ttft_s": None, "cold_start_s": None}
        try:
            turn, t0, t1, tf = self._chat(suite.SPEED_DECODE_PROMPT, stream=True)
            t = turn.timings or {}
            if t.get("completion_tokens") and t.get("decode_ms"):
                out["decode_tps"] = round(t["completion_tokens"] / (t["decode_ms"] / 1000), 2)
            else:
                toks = max(1, len(turn.text) // 3)
                span = (t1 - tf) if tf is not None and t1 > tf else (t1 - t0)
                out["decode_tps"] = round(toks / span, 2) if span > 0 else None
            prompt = suite.ttft_prompt(run_index)
            turn, t0, t1, tf = self._chat(prompt, stream=True)
            t = turn.timings or {}
            ttft = (tf - t0) if tf is not None else (t1 - t0)
            if t.get("prompt_tokens") and t.get("prefill_ms"):
                out["prefill_tps"] = round(t["prompt_tokens"] / (t["prefill_ms"] / 1000), 2)
                out["ttft_s"] = round(ttft, 3)
            elif ttft > 0:
                ptoks = turn.prompt_tokens or int(len(prompt) / longctx.CHARS_PER_TOKEN)
                out["prefill_tps"] = round(ptoks / ttft, 2)
                out["ttft_s"] = round(ttft, 3)
            out["prompt_tokens"] = turn.prompt_tokens or int(len(prompt) / longctx.CHARS_PER_TOKEN)
        except Exception as exc:  # a failed probe leaves that part out; the rest of the suite still runs
            out["error"] = type(exc).__name__
        out["cold_start_note"] = "cold start was not measured: the engine was already running, and Trigami does not stop or start your engine"
        return out

    def _reset_sandbox(self, files: dict) -> None:
        for child in self.sandbox.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
        for name, text in files.items():
            target = self.sandbox / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")

    def run_agent_task(self, task: dict, hard_timeout_s: float = 600.0) -> dict:
        self._reset_sandbox(task["files"])
        stats = {"tool_calls": 0, "tool_invalid": 0, "retries": 0, "loops": 0}

        def on_event(kind, data):
            if kind == "tool":
                stats["tool_calls"] += 1
                if data.get("status") == "invalid":
                    stats["tool_invalid"] += 1
            elif kind == "retry":
                stats["retries"] += 1
            elif kind == "loop":
                stats["loops"] += 1

        agent = make_agent(self.session, self.tuning, max_steps=suite.MAX_STEPS.get(task["tier"], 20), compact_at=DEFAULT_COMPACT_AT,
                           on_event=on_event, record_usage=False, verify=False, tidy=False, overrides=False, origin="bench")  # benchmark runs are not real work
        agent.record_wisdom_run = False  # build 64: a benchmark run is not a user's task, so it adds nothing to the first-try share
        agent.spec_check = False  # build 56: the finish-time rule check would change what a score measures
        self._agent = agent
        timed_out = threading.Event()

        def fire():
            timed_out.set()
            agent.cancel()
        timer = threading.Timer(hard_timeout_s, fire)
        timer.daemon = True
        if self.cancel.is_set():
            agent.cancel()
        t0 = self.clock()
        timer.start()
        status, steps = "error", 0
        try:
            res = agent.run(suite.TASK_PREAMBLE + task["prompt"], "")
            status, steps = res.status, res.steps
        except Exception as exc:
            status = type(exc).__name__
        finally:
            timer.cancel()
        seconds = round(self.clock() - t0, 2)   # the checker below is not part of the time
        if timed_out.is_set():
            status = "timeout"
        passed = False
        try:
            passed = bool(task["check"](self.sandbox)) and not self.cancel.is_set() and not timed_out.is_set()
        except Exception:
            passed = False
        return {"passed": passed, "status": status, "steps": steps, "seconds": seconds, **stats}

    def run_longctx(self, rung_id: str, target_tokens: int, hard_timeout_s: float = 600.0, run_index: int = 1) -> dict:
        window = self.tuning.input_budget or self.tuning.window
        if not longctx.fits(target_tokens, window):
            # counts against the rig: a length it cannot hold scores zero, it is not skipped
            return {"passed": False, "did_not_fit": True, "seconds": None, "status": "does not fit", "tokens": target_tokens,
                    "window": window}
        prompt, expected = longctx.build_prompt(target_tokens, run_index)
        t0 = self.clock()
        client = getattr(self.session.provider, "_client", None)
        old_timeout = getattr(client, "timeout", None)
        try:
            if client is not None:      # the registry's request timeout (120 s by default) must not fail a slow rig before the hard timeout does
                client.timeout = httpx.Timeout(max(float(hard_timeout_s), 60.0))
            turn, *_ = self._chat(prompt)
            seconds = round(self.clock() - t0, 2)
            ok = longctx.check_answer(turn.text, expected) and not self.cancel.is_set() and seconds <= hard_timeout_s
            return {"passed": ok, "seconds": seconds, "status": "done", "tokens": target_tokens}
        except Exception as exc:
            return {"passed": False, "seconds": round(self.clock() - t0, 2), "status": type(exc).__name__, "tokens": target_tokens,
                    "error": clean(exc)[:200]}     # a request error is not a wrong answer: the result shows which it was
        finally:
            if client is not None and old_timeout is not None:
                client.timeout = old_timeout

    def resources(self) -> dict:
        return {}

    def cancel_now(self) -> None:
        if self._agent is not None:
            self._agent.cancel()


def rig_description(app, entry, tuning, scan: dict | None, sampling: dict | None = None) -> dict:
    """Everything that identifies the rig for comparison later."""
    from .. import __version__, brand
    from ..setup.rig import guess_engine
    eng = guess_engine(entry)
    gpus = [{"name": g.get("name"), "vram_total": g.get("vram_total"), "driver": g.get("driver")} for g in (scan or {}).get("gpus", [])]
    return {
        "model": entry.model, "registry_name": entry.name, "quant": getattr(tuning, "quant", "") or "",
        "context": tuning.window or entry.context_window, "reasoning": getattr(tuning, "reasoning", "") or "none", "engine": eng["name"], "engine_known": eng["known"],
        "engine_version": "", "gpus": gpus, "ram_total": ((scan or {}).get("ram") or {}).get("total"),
        "os": ((scan or {}).get("os") or {}).get("name", ""), "harness": f"{brand.PRODUCT_NAME} {__version__} build {brand.BUILD}",
        "score_version": SCORE_VERSION, "memory_gb": scoring.memory_budget_gb(scan), "hosted": bool(entry.hosted),
        "sampling": sampling or {}, "sampling_tag": (sampling or {}).get("tag", ""),
    }


class ScoreJob:
    """One Rig Score run (one pass or several) on its own thread. The app holds at most one."""

    def __init__(self, app, entry_name: str, *, clock=time.time, runs: int = suite.DEFAULT_RUNS, tasks: list | None = None,
                 rungs: list | None = None) -> None:
        self.app, self.entry_name, self.clock = app, entry_name, clock
        self.runs = max(1, int(runs))
        self.tasks = suite.TASKS if tasks is None else tasks
        self.rungs = longctx.RUNGS if rungs is None else rungs
        self.id = uuid.uuid4().hex[:12]
        self.state = "starting"  # starting | running | done | canceled | error
        self.step = ""
        self.result: dict | None = None
        self.error = ""
        self.cancel = threading.Event()
        self.thread: threading.Thread | None = None
        self._harness: LiveHarness | None = None
        self.sandbox: Path | None = None

    def view(self) -> dict:
        return {"id": self.id, "state": self.state, "step": self.step, "error": self.error,
                "result": self.result, "model": self.entry_name, "runs": self.runs}

    def start(self) -> None:
        app = self.app
        with app.runner.lock, app.lock:  # the same two locks, in the same order, that a chat run takes to start
            if app.run_id is not None:
                raise RuntimeError("a run is already active")
            app.run_id = "score-" + self.id  # the chat runner treats this as busy; no chat turn is saved for it
        self.thread = threading.Thread(target=self._run, name="trigami-rigscore", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.cancel.set()
        if self._harness:
            self._harness.cancel_now()

    def _run(self) -> None:
        app = self.app
        session = None
        sandbox = None
        # Build 71: the end state is published only after the session is closed, the sandbox removed and the app freed, so a
        # client that sees "done" / "canceled" / "error" can start the next run at once (it used to get "a run is already active").
        final = None
        try:
            from ..setup import scan as _scan
            reg, _err, reg_path = app.registry()
            entry = reg[self.entry_name]
            sandbox = self.sandbox = make_sandbox()
            session = open_session(entry=entry, registry=reg, reg_path=reg_path, workspace=sandbox, home=app.home,
                                   settings=sandbox_settings(sandbox), confirm=sandbox_confirm(sandbox), trust_env=app.trust_env,
                                   braveheart=False, tools_off=("shell", "fetch_url", "edit_file"), mcp=NullMcp(),
                                   reasoning=app.config.advanced()["reasoning_level"], fallback=False,
                                   project_state=False)
            self.state, self.step = "running", "Checking the model"
            tuning = tune_session(session, trust_env=app.trust_env)
            sampling = sampling_for(session.provider)
            if hasattr(session.provider, "sampling"):
                session.provider.sampling = {k: v for k, v in sampling.items() if k in ("temperature", "seed") and v is not None}
            self._harness = LiveHarness(session, tuning, sandbox, cancel=self.cancel)
            rig = rig_description(app, entry, tuning, _scan.get_scan(app.home, probes=getattr(app, "setup_probes", None)), sampling)
            result = run_suite(rig, self._harness, self.tasks, self.rungs, runs=self.runs, clock=self.clock,
                               progress=lambda s: setattr(self, "step", s), cancelled=self.cancel.is_set)
            result["id"] = self.id
            self.result = result
            if self.cancel.is_set():
                final = "canceled"
            else:
                from .store import save_result
                save_result(app.home, result)
                final = "done"
        except Exception as exc:
            final, self.error = "error", clean(exc)[:300] or type(exc).__name__
        finally:
            if session is not None:
                try:
                    session.close()
                except Exception:
                    pass
            if sandbox is not None:
                remove_sandbox(sandbox)
            with app.lock:
                if app.run_id == "score-" + self.id:
                    app.run_id = None
            if final is not None:
                self.state = final
            self.step = "" if self.state in ("done", "canceled", "error") else self.step
