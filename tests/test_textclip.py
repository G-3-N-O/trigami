"""One clip: the shared helper and every helper that now calls it must give the same text as the old code (copied from HEAD before the merge)."""
import re

import pytest

from trigami import modelbroker, track, tools
from trigami.providers import base
from trigami.textclip import clip
from trigami.ui import tscert, vault_api

_CONTROL = modelbroker._CONTROL


def old_base_clip(text, limit=300):
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + "..."


def old_tools_clip(text, limit):
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def old_track_clip(text, limit):
    s = str(text or "").replace("\r", " ")
    return s if len(s) <= limit else s[:limit] + "..."


def old_vault_short(v, n=80):
    return " ".join(str(v if v is not None else "").split())[:n]


def old_tscert_short(text):
    text = " ".join((text or "").split())
    return text[:240]


class _E(Exception):
    pass


def old_modelbroker_short(exc):
    t = _CONTROL.sub(" ", str(exc)).strip()
    return t[:160] if t else type(exc).__name__


TEXTS = [
    "", " ", "a", "hello world", "x" * 10, "x" * 11, "x" * 400, "ab cd ef gh ij kl mn op",
    "line one\nline two\r\nline three", "a    b     c      d", "  lead and trail  ", "cut here    and more",
    "trailing spaces at the cut" + " " * 8 + "tail", "caf\u00e9 \u4e2d\u6587 \U0001F600 emoji text here", "tab\tseparated\tvalues",
    "word " * 100, "\x00\x01 ctrl \x1b[0m chars", "y" * 299, "y" * 300, "y" * 301,
]
LIMITS = [0, 1, 2, 3, 4, 5, 10, 11, 12, 80, 160, 240, 300]


@pytest.mark.parametrize("text", TEXTS)
@pytest.mark.parametrize("limit", LIMITS)
def test_clippers_match_old(text, limit):
    assert base.clip(text, limit) == old_base_clip(text, limit)
    assert tools._clip(text, limit) == old_tools_clip(text, limit)
    assert track._clip(text, limit) == old_track_clip(text, limit)
    assert vault_api._short(text, limit) == old_vault_short(text, limit)


@pytest.mark.parametrize("text", TEXTS)
def test_defaults_and_single_arg_forms(text):
    assert base.clip(text) == old_base_clip(text)
    assert vault_api._short(text) == old_vault_short(text)
    assert tscert._short(text) == old_tscert_short(text)
    assert modelbroker._short(_E(text)) == old_modelbroker_short(_E(text))


@pytest.mark.parametrize("v", [None, 0, False, 5, 1.5, [], ["a", "b c"], {"k": "v"}, "x" * 200])
def test_non_str_inputs(v):
    assert vault_api._short(v, 20) == old_vault_short(v, 20)
    assert track._clip(v, 20) == old_track_clip(v, 20)


@pytest.mark.parametrize("v", [None, "", "   ", "a\nb"])
def test_tscert_none_and_empty(v):
    assert tscert._short(v) == old_tscert_short(v)


def test_modelbroker_short_empty_message_uses_type_name():
    assert modelbroker._short(_E("")) == "_E"
    assert modelbroker._short(_E(" \x00 \n")) == old_modelbroker_short(_E(" \x00 \n")) == "_E"


def test_shared_clip_basics():
    assert clip("abc", 3) == "abc"
    assert clip("abcd", 3) == "abc..."
    assert clip("abcd", 3, marker="") == "abc"
    assert clip("a  b\nc", 10, collapse_ws=True) == "a b c"
    assert clip("  ab  ", 5, strip=True) == "ab"


# The two TOML value writers agree on text, whole numbers and booleans; they differ on floats (config quotes str(v)) and lists (config
# writes one quoted string), so they stay separate.
@pytest.mark.parametrize("v", ["", "a", 'q"uote', "back\\slash", "new\nline", "caf\u00e9 \U0001F600", "\x00\x1f", 0, -3, 10**20, True, False])
def test_toml_value_writers_agree_on_shared_types(v):
    from trigami import config
    from trigami.ui import store
    assert config._toml_value(v) == store._toml_value(v)
