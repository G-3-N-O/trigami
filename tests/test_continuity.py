import json
from dataclasses import replace

import httpx
import pytest

from trigami.providers.base import ProviderError
from trigami.providers.continuity import Run, prepare, PER_REPLY
from trigami.providers.openai_compat import _Assembler, _parse, OpenAICompatProvider
from trigami.registry import ModelEntry
from trigami.share.chatfilter import sanitize_chat, ChatRefused

SECRET = "sentinel-for-test-only"


@pytest.fixture
def provider():
    p = OpenAICompatProvider(ModelEntry("small", "http://127.0.0.1:111/v1", model="small"))
    yield p
    p.close()


def record(run, provider, key="reasoning", stream=False, stop="stop"):
    with run.call([]):
        prepare(provider, [])
        if stream:
            asm = _Assembler(lambda *_: None)
            for value in (SECRET[:4], SECRET[4:]):
                asm.handle("", {"choices": [{"delta": {key: value}}]})
            asm.handle("", {"choices": [{"delta": {"content": "ok"}, "finish_reason": stop}]})
            assert SECRET not in json.dumps(asm.data())
            turn = _parse(asm.data(), asm._parts)
        else:
            turn = _parse({"choices": [{"message": {"content": "ok", key: SECRET}, "finish_reason": stop}]})
    message = {"role": "assistant", "content": turn.text}
    run.attach(turn, message)
    assert SECRET not in repr((turn, message, run))
    return message


def test_the_size_of_kept_reasoning_is_counted_as_prose():
    """Three bytes to a token made a run drop reasoning that fit: a 32k window, 17,600 tokens in use, counted as 25,000."""
    run, m = Run(), {"role": "assistant", "content": ""}
    run.saved[id(m)] = (m, "reasoning", "", 4000)
    assert run.estimate([m, {"role": "user"}]) == 1010


def wire(run, provider, message):
    body = [message.copy()]
    with run.call([message]):
        prepare(provider, body)
    return sanitize_chat({"messages": body}, "small")["messages"][0]


@pytest.mark.parametrize("key", ["reasoning", "reasoning_content"])
@pytest.mark.parametrize("stream", [True, False])
def test_scoped(provider, key, stream):
    run = Run()
    m = record(run, provider, key, stream)
    assert run.estimate([m]) > 0
    assert wire(run, provider, m)[key] == SECRET
    assert wire(run, provider, m.copy()) == m
    assert wire(Run(), provider, m) == m
    run.clear()
    assert wire(run, provider, m) == m


@pytest.mark.parametrize("attr,value", [("model", "other"), ("hosted", True), ("base_url", "https://example.org")])
def test_change(provider, attr, value):
    run = Run()
    m = record(run, provider)
    old = provider.entry
    provider.entry = replace(old, **{attr: value})
    assert wire(run, provider, m) == m
    provider.entry = old
    assert wire(run, provider, m) == m


def test_partial(provider):
    run = Run()
    m = record(run, provider, stop="length")
    assert wire(run, provider, m) == m


@pytest.mark.parametrize("bad", [
    {"role": "user"}, {"role": "tool"}, {"role": "system"}, {"reasoning": {}},
    {"reasoning": ["a"]}, {"reasoning": "x" * (PER_REPLY + 1)}, {"reasoning": "\u00e9" * PER_REPLY},
    {"reasoning_content": "second"}, {"reasoning": "\ud800"},
])
def test_filter(bad):
    with pytest.raises(ChatRefused):
        sanitize_chat({"messages": [{"role": "assistant", "reasoning": "a", **bad}]}, "test")


def test_total_limit():
    with pytest.raises(ChatRefused):
        sanitize_chat({"messages": [{"role": "assistant", "reasoning": "x" * PER_REPLY}] * 5}, "test")


def serve(provider, handler):
    import httpx
    provider._client.close()
    provider._client = httpx.Client(transport=httpx.MockTransport(handler))


PEG = "The model produced output that does not match the expected peg-native format"


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("said,kept", [("", ""), (PEG, PEG), ("the request exceeds the available context size", "context size")])
def test_error_cannot_echo_request(provider, stream, said, kept):
    """The echo is dropped; the fixed phrase the agent acts on is kept."""
    def reflect(request):
        assert SECRET in request.content.decode()
        return httpx.Response(500, json={"error": {"message": f"{said} {SECRET}".strip()}})

    run = Run()
    message = record(run, provider)
    serve(provider, reflect)
    with run.call([message]), pytest.raises(ProviderError) as err:
        provider.chat([message], None, **({"on_delta": lambda _t: None} if stream else {}))
    assert SECRET not in str(err.value) and "HTTP 500" in str(err.value) and kept in str(err.value)


def test_peg_error_keeps_the_exact_wording_the_agent_retries_on(provider):
    run = Run()
    message = record(run, provider)
    serve(provider, lambda r: httpx.Response(500, json={"error": {"code": 500, "message": PEG}}))
    with run.call([message]), pytest.raises(ProviderError) as err:
        provider.chat([message], None)
    assert str(err.value).endswith("returned HTTP 500: " + PEG)


def test_quoted_reply_is_cut_from_a_parse_error(provider):
    serve(provider, lambda r: httpx.Response(500, json={"error": {"message": f"Failed to parse input at pos 7: <think>{SECRET}"}}))
    with Run().call([]), pytest.raises(ProviderError) as err:
        provider.chat([{"role": "user", "content": "x"}], None)
    assert SECRET not in str(err.value) and "at pos 7" in str(err.value)


def test_stream_error_after_thinking_is_reduced():
    asm = _Assembler(lambda *_: None)
    asm.handle("", {"choices": [{"delta": {"reasoning": SECRET}}]})
    with pytest.raises(ProviderError) as err:
        asm.handle("", {"error": {"message": f"out of memory near {SECRET}"}})
    assert SECRET not in str(err.value) and "out of memory" in str(err.value)


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("status", [400, 422])
def test_a_server_that_refuses_the_field_is_asked_again_without_it(provider, stream, status):
    seen = []

    def strict(request):
        body = json.loads(request.content)
        seen.append(any(k in m for m in body["messages"] for k in ("reasoning", "reasoning_content")))
        if seen[-1]:
            return httpx.Response(status, json={"error": {"message": "extra fields not permitted"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok", "reasoning": SECRET}, "finish_reason": "stop"}]})

    run = Run()
    message = record(run, provider)
    serve(provider, strict)
    kw = {"on_delta": lambda _t: None} if stream else {}
    for _ in range(2):
        with run.call([message]):
            turn = provider.chat([message], None, **kw)
        run.attach(turn, message)
        assert turn.text == "ok"
    assert seen == [True, False, False] and not provider._stream_broken


def test_role_order_recovery_still_works(provider):
    def template(request):
        roles = [m["role"] for m in json.loads(request.content)["messages"]]
        if roles[-2:] == ["tool", "user"]:
            return httpx.Response(500, json={"error": {"message": f"Conversation roles must alternate {SECRET}"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})

    run = Run()
    message = record(run, provider)
    serve(provider, template)
    history = [message, {"role": "tool", "tool_call_id": "1", "content": "r"}, {"role": "user", "content": "n"}]
    with run.call(history):
        assert provider.chat(history, None).text == "ok"


@pytest.mark.parametrize("model", ["big:cloud", "big-cloud"])
def test_a_local_door_to_a_cloud_model_gets_nothing(provider, model):
    """`model:cloud` on localhost is a hosted model."""
    provider.entry = replace(provider.entry, model=model)
    run = Run()
    m = record(run, provider)
    assert wire(run, provider, m) == m and not run.saved


def test_agent_run_sends_it_back_and_records_it_nowhere(tmp_path, provider):
    from trigami.agent import Agent
    from trigami.audit import AuditLog
    from trigami.executor import Executor
    from trigami.policy import Policy
    from trigami.tools import Toolbox

    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    bodies, events = [], []

    def engine(request):
        bodies.append(json.loads(request.content))
        if len(bodies) == 1:
            msg = {"content": None, "reasoning_content": SECRET, "tool_calls": [
                {"id": "c1", "function": {"name": "read_file", "arguments": json.dumps({"path": "a.txt"})}}]}
        else:
            msg = {"content": "It says hello.", "reasoning_content": SECRET}
        return httpx.Response(200, json={"choices": [{"message": msg, "finish_reason": "stop"}]})

    serve(provider, engine)
    log = tmp_path / "audit.jsonl"
    agent = Agent(provider, Executor(Policy(tmp_path), Toolbox(tmp_path), audit=AuditLog(log)),
                  tool_mode="native", on_event=lambda kind, data: events.append((kind, data)))
    result = agent.run("What does a.txt say?")
    assert [m.get("reasoning_content") for m in bodies[1]["messages"] if m["role"] == "assistant"] == [SECRET]
    for place in (repr(result), repr(events), log.read_text(encoding="utf-8")):
        assert SECRET not in place
    assert not agent._continuity.saved
