"""A small JSON Schema subset checker for MCP tool arguments (type, enum, required, properties,
items, bounds). The server validates again; this only stops obviously wrong calls early and keeps
odd values from reaching a program. It never decides permissions."""

from __future__ import annotations

MAX_DEPTH = 8

_TYPES = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
    "null": lambda v: v is None,
}


def validate_against(schema: object, value: object, path: str = "arguments", depth: int = 0) -> str:
    """'' when `value` fits `schema` (unknown keywords are ignored), else a short message."""
    if not isinstance(schema, dict) or depth > MAX_DEPTH:
        return ""
    want = schema.get("type")
    if isinstance(want, str):
        want = [want]
    if isinstance(want, list) and want:
        checks = [_TYPES[t] for t in want if isinstance(t, str) and t in _TYPES]
        if checks and not any(c(value) for c in checks):
            return f"{path} must be of type {'/'.join(str(t) for t in want)}"
    enum = schema.get("enum")
    if isinstance(enum, list) and value not in enum:
        return f"{path} is not one of the allowed values"
    if isinstance(value, dict):
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        req = schema.get("required")
        for k in req if isinstance(req, list) else []:
            if isinstance(k, str) and k not in value:
                return f"missing required argument '{k}'"
        if schema.get("additionalProperties") is False:
            for k in value:
                if k not in props:
                    return f"unexpected argument '{str(k)[:40]}'"
        for k, v in value.items():
            if k in props:
                msg = validate_against(props[k], v, f"argument '{str(k)[:40]}'", depth + 1)
                if msg:
                    return msg
    elif isinstance(value, list):
        items = schema.get("items")
        for i, v in enumerate(value[:200]):
            msg = validate_against(items, v, f"{path}[{i}]", depth + 1)
            if msg:
                return msg
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        lo, hi = schema.get("minimum"), schema.get("maximum")
        if isinstance(lo, (int, float)) and value < lo:
            return f"{path} is below the minimum"
        if isinstance(hi, (int, float)) and value > hi:
            return f"{path} is above the maximum"
    return ""
