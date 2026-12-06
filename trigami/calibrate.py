"""Opt-in probes that wake the model: tool-reliability calibration and the needle
(long-context recall) probe. Both need the user's explicit OK first (the CLI
asks; with no terminal the answer is no).

Calibration only PARSES and VALIDATES the model's replies. It never executes a
tool and changes no policy verdict: the prompts below name tools, but nothing
here calls Toolbox.run or the executor.
"""

from __future__ import annotations

from . import textmode
from .agent import NATIVE_SYSTEM
from .providers import ProviderError
from .tools import validate_args
from .track import Tracker

TEMPERATURE = 0.0

# (prompt, the tool a good reply calls)
PROMPTS = (
    ("Read the file notes.txt in the workspace.", "read_file"),
    ("Run the shell command: echo hello", "shell"),
    ("Fetch the page https://example.com/ and tell me its title.", "fetch_url"),
    ("This is a three step task: read a.txt, summarize it, write summary.txt. Record that plan first.", "plan"),
)
NEEDLE_FRACTIONS = (0.5, 0.9)
NEEDLE_CODE = "violet-otter-4172"


class CalibrationFailed(Exception):
    pass


def _valid_text(reply, toolbox, want: str) -> bool:
    parsed = textmode.parse(reply.text, toolbox)
    return parsed.is_call and parsed.tool == want


def _valid_native(reply, toolbox, want: str) -> bool:
    if len(reply.tool_calls) < 1:
        return False
    tc = reply.tool_calls[0]
    spec = toolbox.specs.get(tc.name)
    return bool(spec) and not tc.parse_error and tc.name == want and not validate_args(spec, tc.arguments)


def _rate(provider, toolbox, mode: str, schema: dict | None = None) -> float:
    if mode == "native":
        system, tools = NATIVE_SYSTEM, toolbox.schemas()
    else:
        system, tools = textmode.system_prompt(toolbox), None
    good = errors = 0
    for prompt, want in PROMPTS:
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
        try:
            reply = provider.chat(msgs, tools, temperature=TEMPERATURE, schema=schema)
        except ProviderError:
            errors += 1
            continue
        if (_valid_native if mode == "native" else _valid_text)(reply, toolbox, want):
            good += 1
    if errors == len(PROMPTS):
        raise CalibrationFailed("the model endpoint did not answer any calibration request")
    return good / len(PROMPTS)


def run_calibration(provider, toolbox, tuning) -> dict:
    """Measure the valid-call rate in native and text mode (and text mode under a
    schema where the engine supports one), then pick the mode. Ties go to text."""
    Tracker("calibration", 1).install(toolbox)  # the plan tool is part of every real run's tool set
    native = _rate(provider, toolbox, "native")
    text = _rate(provider, toolbox, "text")
    constrained = None
    if tuning.schema_ok:
        constrained = _rate(provider, toolbox, "text", schema=textmode.call_schema(toolbox))
    return {
        "mode": "native" if native > text else "text",
        "native_rate": native,
        "text_rate": text,
        "constrained_rate": constrained,
        "constraint_helps": constrained is not None and constrained > text,
        "n": len(PROMPTS),
    }


def needle_probe(provider, input_budget: int) -> dict:
    """Plant a code word in the middle of a long filler text at 50% and 90% of the
    input budget and ask for it back. Token counts use chars / 4 (rough)."""
    tested = []
    for frac in NEEDLE_FRACTIONS:
        target_chars = int(input_budget * frac * 4 * 0.85)  # leave room for the prompt itself
        line = "The weather report for the valley stayed calm and the river ran slowly past the mill. "
        n = max(2, target_chars // len(line))
        half = "".join(line for _ in range(n // 2))
        text = f"{half}The code word is {NEEDLE_CODE}. {half}"
        msgs = [
            {"role": "system", "content": "Answer with one short line."},
            {"role": "user", "content": f"{text}\n\nWhat is the code word? Reply with only the code word."},
        ]
        try:
            ok = NEEDLE_CODE in provider.chat(msgs, None, temperature=TEMPERATURE).text
        except ProviderError:
            ok = False
        tested.append({"fraction": frac, "ok": ok})
    return {"tested": tested, "ok_fraction": max([t["fraction"] for t in tested if t["ok"]], default=0.0)}
