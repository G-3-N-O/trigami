"""Build 94: stream lines end at LF only.

The Basalt engine writes SSE events with json.dumps(ensure_ascii=False), so U+2028, U+2029 and U+0085
(and any control character JSON allows raw) can sit inside a data line. httpx's iter_lines() splits
wherever str.splitlines() does, which cut such an event in two and failed json.loads ("basalt sent a
stream event that is not JSON"). Reading bytes and splitting on LF alone keeps the event whole.
"""

import json

import httpx
import pytest

from trigami.providers.base import ProviderError
from trigami.providers.stream import iter_raw_lines, run_stream, sse_events

# Characters str.splitlines() treats as line breaks that are NOT line breaks in SSE or NDJSON.
TRICKY = {
    "u2028": " ", "u2029": " ", "u0085": "\u0085",
    "vt": "\x0b", "ff": "\x0c", "fs": "\x1c", "gs": "\x1d", "rs": "\x1e",
}


def _response(chunks):
    return httpx.Response(200, content=iter(chunks))


def _chunk(raw: bytes, size: int):
    return [raw[i:i + size] for i in range(0, len(raw), size)]


def _event_bytes(text: str, ensure_ascii=False) -> bytes:
    return b"data: " + json.dumps({"t": text}, ensure_ascii=ensure_ascii).encode("utf-8") + b"\n\n"


@pytest.mark.parametrize("name", sorted(TRICKY))
@pytest.mark.parametrize("size", [1, 2, 3, 5, 4096])
def test_tricky_character_stays_in_one_event(name, size):
    text = f"before{TRICKY[name]}after"
    got = list(sse_events(_response(_chunk(_event_bytes(text), size))))
    assert len(got) == 1
    # JSON allows U+2028/2029/0085 raw; the control characters arrive escaped by json.dumps.
    assert json.loads(got[0][1]) == {"t": text}


def test_raw_control_characters_in_data_line_are_not_line_breaks():
    # Even a raw (invalid JSON, but still one SSE line) control character must not split the line.
    raw = ("data: a" + "".join(TRICKY.values()) + "b\n\n").encode("utf-8")
    got = list(sse_events(_response(_chunk(raw, 3))))
    assert got == [("", "a" + "".join(TRICKY.values()) + "b")]


@pytest.mark.parametrize("size", [1, 2, 3, 4, 7])
def test_four_byte_character_split_across_chunks(size):
    text = "go \U0001F600 now é中"
    got = list(sse_events(_response(_chunk(_event_bytes(text), size))))
    assert len(got) == 1 and json.loads(got[0][1]) == {"t": text}


def test_crlf_split_between_chunks():
    chunks = [b"event: x\r", b"\ndata: {\"a\": 1}\r", b"\n\r", b"\n"]
    assert list(sse_events(_response(chunks))) == [("x", '{"a": 1}')]


def test_final_line_without_newline_is_delivered():
    assert list(sse_events(_response([b'data: {"a": 1}']))) == [("", '{"a": 1}')]
    assert list(sse_events(_response([b'data: {"a"', b': 1}\n']))) == [("", '{"a": 1}')]


def test_existing_behavior_kept():
    raw = (b": comment\n"
           b"event: one\ndata: {\"a\":1}\n\n"
           b"data:{\"b\":2}\n"
           b"data: more\n\n"
           b"id: 5\n"
           b"\n"
           b"data: [DONE]\n\n")
    assert list(sse_events(_response(_chunk(raw, 4)))) == [
        ("one", '{"a":1}'), ("", '{"b":2}\nmore'), ("", "[DONE]")]


def test_iter_raw_lines_ndjson():
    # Ollama-style NDJSON: one JSON object per LF-ended line, with U+2028 inside a value.
    rows = [{"m": "a b"}, {"m": "c\u0085d\U0001F600"}]
    raw = b"".join(json.dumps(r, ensure_ascii=False).encode("utf-8") + b"\n" for r in rows)
    lines = list(iter_raw_lines(_response(_chunk(raw, 3))))
    assert [json.loads(x) for x in lines] == rows


def test_run_stream_delivers_event_with_u2028():
    seen = []
    raw = _event_bytes("x y z\u0085w") + b"data: [DONE]\n\n"
    run_stream(_response(_chunk(raw, 5)), lambda ev, obj: seen.append(obj), None, lambda: bool(seen), "basalt")
    assert seen == [{"t": "x y z\u0085w"}]


def test_run_stream_still_reports_a_truly_bad_event():
    raw = b"data: {not json\n\n"
    with pytest.raises(ProviderError, match="not JSON"):
        run_stream(_response([raw]), lambda ev, obj: None, None, lambda: False, "basalt")
