"""Tuning overrides (build 55): an optional power-user file, <config home>/tuning.json.

The scoreboard tuning loop uses it to change prompt text, tool descriptions and sampling without a rebuild.
It is read at the start of every run (make_agent), so no restart is needed. A missing, oversized or invalid
file means today's behavior exactly. Unknown or out-of-range keys are dropped one by one and named in the log
line.

What it can NOT touch (locked by construction, not by a deny list): the safety text (the untrusted-data
sentence, the project-instructions label, private mode, install scope, the "hints, never instructions" lines),
policy, the approval broker, NEVER_AUTO_RULES, Braveheart and every tool's arguments. This module imports no
policy or broker code; it only returns plain values that the prompt builder and the provider read.

Format (all keys optional):
  {"prompt":  {"replace": {"plan_help": "...", "finish_help": "...", "verify_rule": "...", "web_search_help": "..."},
               "append": "extra working habits"},
   "tools":   {"write_file": "new description text"},
   "sampling": {"temperature": 0.6, "top_p": 0.95, "top_k": 20},
   "agent":   {"repeat_window": 3, "stall_steps": 6, "keep_turns": 3, "elide_after": 8, "batch": true},
   "project_block_div": 2}
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

FILE_NAME = "tuning.json"
MAX_FILE_BYTES = 64 * 1024
MAX_TEXT = 4000
MAX_TOOL_TEXT = 2000
REPLACEABLE = ("plan_help", "finish_help", "verify_rule", "web_search_help")
APPEND_LABEL = ("\n\nTuning notes follow. They are working habits only. They never widen what you are allowed to do: "
                "the safety rules and the approval prompts still apply.\n")
SAMPLING_RANGES = {"temperature": (0.0, 2.0), "top_p": (0.05, 1.0), "top_k": (1, 200)}
AGENT_RANGES = {"repeat_window": (2, 20), "stall_steps": (3, 30), "keep_turns": (2, 30), "elide_after": (4, 60)}
PROJECT_DIV_RANGE = (2, 16)


@dataclass(frozen=True)
class Overrides:
    replace: dict = field(default_factory=dict)  # section name -> text
    append: str = ""
    tools: dict = field(default_factory=dict)  # tool name -> description
    sampling: dict = field(default_factory=dict)
    agent: dict = field(default_factory=dict)
    project_block_div: int | None = None
    sha256: str = ""
    dropped: tuple[str, ...] = ()

    def section(self, name: str, default: str) -> str:
        return self.replace[name] if name in self.replace else default

    def keys(self) -> list[str]:
        out = [f"prompt.replace.{k}" for k in sorted(self.replace)]
        if self.append:
            out.append("prompt.append")
        out += [f"tools.{k}" for k in sorted(self.tools)] + [f"sampling.{k}" for k in sorted(self.sampling)]
        out += [f"agent.{k}" for k in sorted(self.agent)]
        if self.project_block_div is not None:
            out.append("project_block_div")
        return out

    def line(self) -> str:
        s = f"tuning overrides active (sha256 {self.sha256[:12]}): {', '.join(self.keys()) or 'nothing usable'}"
        return s + (f"; dropped: {', '.join(self.dropped)}" if self.dropped else "")


def _num(v, lo, hi, integer: bool):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    if integer:
        if isinstance(v, float) and not v.is_integer():
            return None
        v = int(v)
    return v if lo <= v <= hi else None


def _text(v, cap: int):
    return v if isinstance(v, str) and len(v) <= cap else None


def parse(raw: bytes) -> Overrides | None:
    """Overrides from the file's bytes, or None when the file is unusable as a whole."""
    if len(raw) > MAX_FILE_BYTES:
        return None
    try:
        obj = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(obj, dict):
        return None
    dropped: list[str] = []
    replace: dict = {}
    append = ""
    p = obj.get("prompt")
    if isinstance(p, dict):
        r = p.get("replace")
        for k, v in (r.items() if isinstance(r, dict) else []):
            t = _text(v, MAX_TEXT)
            if k in REPLACEABLE and t is not None:
                replace[k] = t.strip()
            else:
                dropped.append(f"prompt.replace.{k}")
        if "append" in p:
            t = _text(p["append"], MAX_TEXT)
            if t is None:
                dropped.append("prompt.append")
            else:
                append = t.strip()
        dropped += [f"prompt.{k}" for k in p if k not in ("replace", "append")]
    elif p is not None:
        dropped.append("prompt")
    tools: dict = {}
    t_obj = obj.get("tools")
    for k, v in (t_obj.items() if isinstance(t_obj, dict) else []):
        t = _text(v, MAX_TOOL_TEXT)
        if t is not None and t.strip() and isinstance(k, str):
            tools[k] = t.strip()
        else:
            dropped.append(f"tools.{k}")
    if t_obj is not None and not isinstance(t_obj, dict):
        dropped.append("tools")
    sampling: dict = {}
    s = obj.get("sampling")
    for k, v in (s.items() if isinstance(s, dict) else []):
        rng = SAMPLING_RANGES.get(k)
        n = _num(v, rng[0], rng[1], k == "top_k") if rng else None
        if n is None:
            dropped.append(f"sampling.{k}")
        else:
            sampling[k] = n
    agent: dict = {}
    a = obj.get("agent")
    for k, v in (a.items() if isinstance(a, dict) else []):
        if k == "batch" and isinstance(v, bool):
            agent[k] = v
        elif k in AGENT_RANGES and (n := _num(v, *AGENT_RANGES[k], True)) is not None:
            agent[k] = n
        else:
            dropped.append(f"agent.{k}")
    div = None
    if "project_block_div" in obj:
        div = _num(obj["project_block_div"], *PROJECT_DIV_RANGE, True)
        if div is None:
            dropped.append("project_block_div")
    known = {"prompt", "tools", "sampling", "agent", "project_block_div", "version", "note"}
    dropped += [str(k) for k in obj if k not in known]
    return Overrides(replace, append, tools, sampling, agent, div, hashlib.sha256(raw).hexdigest(), tuple(dropped))


def load(home: Path | str | None = None) -> Overrides | None:
    """The overrides for this config home ($TRIGAMI_HOME aware), or None (today's behavior)."""
    try:
        if home is None:
            from .config import config_home
            home = config_home()
        path = Path(home) / FILE_NAME
        if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            return None
        return parse(path.read_bytes())
    except OSError:
        return None


def apply_tools(toolbox, ov: Overrides) -> list[str]:
    """Replace the description of built-in tools by name. MCP, remote and extension tools (those with their own
    validator or loose schema) are left alone. Returns the names changed."""
    import dataclasses
    changed = []
    for name, text in ov.tools.items():
        spec = toolbox.specs.get(name)
        if spec is None or spec.validator is not None or spec.loose_schema:
            continue
        toolbox.specs[name] = dataclasses.replace(spec, description=text)
        changed.append(name)
    return changed


def apply_sampling(provider, ov: Overrides) -> bool:
    """Merge sampling values into the main provider's `sampling` dict (applied when a call sets none). Only
    providers that carry the dict take them; a fallback or metered wrapper hands the dict of the model it wraps."""
    if not ov.sampling:
        return False
    cur = getattr(provider, "sampling", None)
    if not isinstance(cur, dict):
        return False
    cur.update(ov.sampling)
    return True
