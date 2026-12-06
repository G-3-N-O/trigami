"""Loop guard for hand-offs between agents.

Trigami can hand a task to Claude or Codex (the fallback), and Claude or Codex can hand a task to
Trigami (the worker MCP server). Without a guard that could go around forever: Claude -> Trigami
-> Claude -> Trigami. Every hop adds one to the integer in the environment variable below, and the
worker server refuses to start a task once the number is 1 or higher.

Anything that launches a Claude or Codex child process must pass `child_env()` (or an environment
made from it) so the next hop can see how deep it is.
"""

from __future__ import annotations

import os

NESTED_ENV = "TRIGAMI_NESTED_DEPTH"
MAX_DEPTH_SEEN = 1000


def depth(env: dict | None = None) -> int:
    """The hop count in `env` (default: this process). Anything that is not a whole number
    counts as nested, so a mangled value can never switch the guard off."""
    raw = (os.environ if env is None else env).get(NESTED_ENV)
    if raw is None or str(raw).strip() == "":
        return 0
    try:
        n = int(str(raw).strip())
    except ValueError:
        return 1
    return min(max(n, 0), MAX_DEPTH_SEEN)


def child_env(base: dict | None = None) -> dict:
    """A copy of `base` (default: this process's environment) with the hop count raised by one."""
    env = dict(os.environ if base is None else base)
    env[NESTED_ENV] = str(depth(env) + 1)
    return env


def is_nested(env: dict | None = None) -> bool:
    return depth(env) >= 1


def refusal_text() -> str:
    return ("Trigami was started from inside another agent hand-off (" + NESTED_ENV + "="
            + str(depth()) + "), so it will not run a worker task. This stops Claude -> Trigami -> Claude "
            "loops. Run the task directly instead.")


def mark_this_process() -> None:
    """Raise the hop count in this process's own environment, so every child it starts (a fallback
    CLI, for example) inherits it."""
    os.environ[NESTED_ENV] = str(depth() + 1)
