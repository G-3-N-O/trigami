"""Reasoning level: how long a thinking model may think before it answers.

Some local engines (Basalt, llama.cpp style servers) let a request carry a thinking budget. A big
budget is smarter and much slower, and a budget that fills the whole reply leaves no answer. This
module turns the user's level (Low, Medium, High, Model default) into the extra request fields a
model's registry entry asks for, and keeps `max_tokens` above the budget plus room for an answer.

A registry entry says HOW its server wants the level (`reasoning`):
  none          send nothing (the default; other engines and hosted APIs are unaffected)
  budget_tokens send `reasoning_budget_tokens` (Basalt: a cap on thinking tokens)
  effort        send OpenAI-style `reasoning_effort` ("low" | "medium" | "high")
  both          send the budget as `budget_tokens` does, plus `reasoning_effort` with the chosen level (build 121)
Nothing here touches the network.
"""

from __future__ import annotations

from dataclasses import dataclass

MODES = ("none", "budget_tokens", "effort", "both")
LEVELS = ("low", "medium", "high", "default")
LABELS = {"low": "Low", "medium": "Medium", "high": "High", "default": "Model default"}
BUDGETS = {"low": 1024, "medium": 4096, "high": 16384}  # thinking tokens, for budget_tokens
ANSWER_ROOM = 8192  # tokens left for the answer after the thinking budget (a whole file in one write_file call)
SMALL_ROOM = 2048  # the least room a small window keeps: it gives up thinking budget before answer room
MIN_BUDGET = 256
# Thinking tokens for a step after a step that worked (build 43: 2048 on every step after the first; 2.0.0: 1024, and a step after a
# failure gets the level's full budget instead, see step_cap). In the 12-03 bench most steps generated under 100 tokens and a few
# ran to the 2048 cap.
TOOL_STEP_CAP = 1024
FAILED_STEP_CAP = 4096  # 2.0.0: a step after a failure thinks up to the Medium budget (so High does not spend 16,384 on each failed command)
RUNAWAY_FACTOR = 1.5  # thinking past this many times the budget is a runaway: the call is cut off (CHARS_PER_THINK_TOKEN)
CHARS_PER_THINK_TOKEN = 4
DEFAULT_LEVEL = "medium"


def supported(entry) -> bool:
    return getattr(entry, "reasoning", "none") != "none"


def clean_choice(value: object) -> str | None:
    """A saved or submitted level, or None when it is not one (None means automatic)."""
    return value if isinstance(value, str) and value in LEVELS else None


def resolve(entry, choice: object = None) -> str:
    """The level a run uses. Models that do not declare support always get "default" (nothing sent);
    the others get the user's choice, or Medium when the user has not chosen."""
    if not supported(entry):
        return "default"
    return clean_choice(choice) or DEFAULT_LEVEL


@dataclass(frozen=True)
class Plan:
    fields: dict  # extra request fields, empty when nothing is sent
    max_tokens: int | None  # a max_tokens to send, or None to leave it as the caller had it
    budget: int | None = None  # the thinking budget actually sent (budget_tokens and both)
    room: int = 0  # the answer room kept above the budget (budget_tokens and both)


NOTHING = Plan({}, None)


def plan(mode: str, level: str, base_max_tokens: int, window: int | None = None, cap: int | None = None) -> Plan:
    """What to add to a request. `base_max_tokens` is the reply limit the caller would use anyway.

    For budget_tokens, max_tokens is raised to at least budget + ANSWER_ROOM (Medium: 12,288), so the reply cannot
    be all thinking and a file of 8 KB or more fits in one write_file call. A window caps it at half the window;
    the room then shrinks (never below SMALL_ROOM, and never above half the cap) and the budget lowers to fit.
    `cap` (build 43) lowers the thinking budget for a tool-calling step: the answer room stays as it was. In effort
    mode a cap below the High budget sends "low".
    `both` sends that same budget and also the level's word. The cap changes only the budget, never the word: the word is part of the
    prompt the engine builds, so changing it between steps would make the engine read the whole prompt again."""
    if level not in BUDGETS or mode == "none":
        return NOTHING
    if mode == "effort":
        if cap is not None and level != "low" and cap < BUDGETS["high"]:
            level = "low"
        return Plan({"reasoning_effort": level}, None)
    room = ANSWER_ROOM
    ceiling = None
    if window:
        ceiling = max(window // 2, MIN_BUDGET + SMALL_ROOM)
        room = min(ANSWER_ROOM, max(SMALL_ROOM, ceiling // 2))
    budget = BUDGETS[level]
    if ceiling is not None:
        budget = max(MIN_BUDGET, min(budget, ceiling - room))
    if cap is not None:
        budget = max(MIN_BUDGET, min(budget, cap))
    max_tokens = max(base_max_tokens, budget + room)
    if ceiling is not None:
        max_tokens = min(max_tokens, ceiling)
    fields = {"reasoning_budget_tokens": budget, **({"reasoning_effort": level} if mode == "both" else {})}
    return Plan(fields, max_tokens, budget, room)


def describe(mode: str, level: str, base_max_tokens: int = 4096, window: int | None = None) -> str:
    """Short words for the tuning line and details; empty when the model has no reasoning option."""
    if mode == "none":
        return ""
    if level not in BUDGETS:
        return "reasoning: model default"
    if mode == "effort":
        return f"{LABELS[level]} reasoning"
    p = plan(mode, level, base_max_tokens, window)
    return f"{LABELS[level]} reasoning ({p.budget:,} thinking tokens)"


def step_cap(step: int, last_failed: bool, worked_cap: int | None = TOOL_STEP_CAP) -> int | None:
    """2.0.0: the thinking cap for the next call, one rule. Step 1 (the plan) gets the level's full budget (None: no cap); a step after a
    failure (an error result, a nonzero exit, a denied or malformed call, a runaway reply) gets FAILED_STEP_CAP (the Medium budget, so Low
    and Medium keep their full budget and High is held to 4,096); a step after a step that worked gets `worked_cap`, the small budget. Thinking is where a step's time goes, and a step that worked rarely needs it."""
    if step <= 1:
        return None
    if last_failed:
        return FAILED_STEP_CAP if worked_cap is not None else None
    return worked_cap


def runaway_chars(budget: int | None) -> int:
    """How many characters of thinking mean the engine is ignoring its budget (0: no budget was sent, no limit)."""
    return int(budget * CHARS_PER_THINK_TOKEN * RUNAWAY_FACTOR) if budget else 0
