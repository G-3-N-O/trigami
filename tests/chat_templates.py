"""Real chat templates (read from the GGUF headers of the models in the engine comparison, 2026-11-03) rendered with
jinja2, so a test can ask "would llama.cpp accept this request?" without a model or a GPU. The fixtures are in
tests/fixtures/templates/. jinja2 is optional: tests that need it skip without it (pip install jinja2)."""

from __future__ import annotations

import datetime
import json
from pathlib import Path

try:
    import jinja2
    from jinja2.sandbox import ImmutableSandboxedEnvironment
except ImportError:  # pragma: no cover
    jinja2 = None

DIR = Path(__file__).parent / "fixtures" / "templates"


class TemplateRefused(Exception):
    pass


def available() -> bool:
    return jinja2 is not None


def _raise(msg):
    raise TemplateRefused(msg)


def load(name: str):
    env = ImmutableSandboxedEnvironment(trim_blocks=True, lstrip_blocks=True)
    env.globals["raise_exception"] = _raise
    env.globals["strftime_now"] = lambda fmt: datetime.datetime(2026, 11, 3).strftime(fmt)
    env.filters["tojson"] = lambda v, **k: json.dumps(v, ensure_ascii=False)
    return env.from_string((DIR / name).read_text(encoding="utf-8"))


def refusal(template, body: dict) -> str:
    """"" when the template renders this request, else the error text in the shape llama.cpp sends."""
    tools = body.get("tools")
    msgs = []
    for m in body["messages"]:
        m = dict(m)
        tcs = m.get("tool_calls")
        if tcs:  # llama.cpp hands templates the arguments as an object, not a string
            m["tool_calls"] = [{**tc, "function": {**tc["function"], "arguments": _obj(tc["function"].get("arguments"))}}
                               for tc in tcs]
        msgs.append(m)
    try:
        template.render(messages=msgs, tools=tools, add_generation_prompt=True, bos_token="<s>", eos_token="</s>",
                        enable_thinking=False)
    except TemplateRefused as exc:
        return ("\n------------\nWhile executing CallExpression at line 189, column 32 in source:\n"
                "...== 0) %}↵            {{- raise_exception('After the optional system message, con...\n"
                "                                           ^\nError: Jinja Exception: " + str(exc))
    return ""


def _obj(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return {}
    return value if value is not None else {}


def roles_ok(messages: list[dict]) -> str:
    """The Mistral-style rule, spelled out: system only first, then user and plain assistant messages alternate
    (tool results and tool-call assistants do not count), starting with user. "" when fine."""
    idx = 0
    for i, m in enumerate(messages):
        role = m.get("role")
        if role == "system":
            if i != 0:
                return f"system message at position {i}"
            continue
        if role == "tool" or (role == "assistant" and m.get("tool_calls")):
            continue
        if (role == "user") != (idx % 2 == 0):
            return f"{role} message at position {i} breaks the alternation"
        idx += 1
    return ""
