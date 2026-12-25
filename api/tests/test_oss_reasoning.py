"""Exercise the official OSS route in process, without credentials or network calls."""

import json
from unittest.mock import Mock

import httpcore
import httpx
import pytest
from repomind.config import Config
from repomind.provider import EDIT, PLAN, Proposal, ProviderError, Remote, Selection
from repomind.provider_reply import TRUNCATED

SELECTION = {"paths": ["a.py"], "plan": ["Change the value"]}
PROPOSAL = {"summary": "Change", "edits": [{"path": "a.py", "before": "x = 1", "after": "x = 2"}]}


def remote(handler, usage, model="gpt-5.4", benchmark=True):
    cfg = Config(
        demo=False,
        provider="openai",
        base_url="https://api.openai.com/v1",
        model=model,
        key="fixture-only",
        oss_benchmark=benchmark,
    )
    transport = httpx.MockTransport(handler) if handler is not None else None
    return Remote(cfg, usage.append, transport=transport)


def response(answer, finish="stop"):
    message = {"content": json.dumps(answer), "reasoning": "private-reasoning"}
    return httpx.Response(
        200,
        json={
            "choices": [{"finish_reason": finish, "message": message}],
            "usage": {
                "prompt_tokens": 20,
                "completion_tokens": 30,
                "completion_tokens_details": {"reasoning_tokens": 10},
            },
        },
    )


def test_oss_reasoning_plan_edit_repair_and_call_limit(caplog):
    requests, usage = [], []

    def handle(request):
        assert request.method == "POST"
        assert request.url == "https://api.openai.com/v1/chat/completions"
        requests.append(json.loads(request.content))
        return response(SELECTION if len(requests) == 1 else PROPOSAL)

    client = remote(handle, usage)
    assert client.ask(PLAN, {}, Selection).model_dump() == SELECTION
    assert client.ask(EDIT, {}, Proposal).model_dump() == PROPOSAL
    assert client.ask(EDIT, {"diagnostics": ["fix"]}, Proposal).model_dump() == PROPOSAL
    with pytest.raises(ProviderError):
        client.ask(EDIT, {}, Proposal)
    assert len(requests) == 3
    for i, body in enumerate(requests):
        assert body["model"] == "gpt-5.4"
        assert body["max_completion_tokens"] == (3600 if i == 0 else 7200)
        assert body["reasoning_effort"] == ("low" if i == 0 else "medium")
        assert body["store"] is False
        assert body["response_format"] == {"type": "json_object"}
        assert "max_tokens" not in body
        assert "temperature" not in body
    assert len(usage) == 6
    assert usage[-1] == {"calls": 3, "reported_calls": 3, "input_tokens": 60, "output_tokens": 90}
    assert "private-reasoning" not in caplog.text


def test_oss_reasoning_truncated_turn_still_counts():
    usage = []
    client = remote(lambda _: response(SELECTION, "length"), usage)
    with pytest.raises(ProviderError) as err:
        client.ask(PLAN, {}, Selection)
    assert str(err.value) == TRUNCATED
    assert usage[-1] == {"calls": 1, "reported_calls": 1, "input_tokens": 20, "output_tokens": 30}


@pytest.mark.parametrize("model,benchmark", [("gpt-5.4", False), ("gpt-5.4-mini", True)])
def test_other_routes_keep_legacy_parameters(model, benchmark):
    requests = []

    def handle(request):
        requests.append(json.loads(request.content))
        return response(SELECTION if len(requests) == 1 else PROPOSAL)

    client = remote(handle, [], model, benchmark)
    client.ask(PLAN, {}, Selection)
    client.ask(EDIT, {}, Proposal)
    for body, limit in zip(requests, [2800, 5400], strict=True):
        assert body["max_tokens"] == limit
        assert "max_completion_tokens" not in body
        assert "reasoning_effort" not in body
        if benchmark:
            assert body["temperature"] == 0
            assert body["store"] is False
            assert body["response_format"] == {"type": "json_object"}
        else:
            assert set(body) == {"model", "messages", "max_tokens"}


def mock_stream(status=200):
    data = response(SELECTION).content
    head = f"HTTP/1.1 {status} Test\r\nContent-Length: {len(data)}\r\n\r\n"
    stream = httpcore.MockStream([head.encode() + data])
    stream.write = Mock()
    return stream


@pytest.mark.parametrize("fault", [httpcore.ConnectError, httpcore.ConnectTimeout])
def test_oss_connect_retry_sends_a_single_post(monkeypatch, fault):
    stream = mock_stream()
    connect = Mock(side_effect=[fault(), stream])
    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect)
    transport = Mock(wraps=httpx.HTTPTransport)
    monkeypatch.setattr(httpx, "HTTPTransport", transport)
    usage = []
    client = remote(None, usage)
    assert client.ask(PLAN, {}, Selection).model_dump() == SELECTION
    transport.assert_called_once_with(retries=1, trust_env=False)
    assert connect.call_count == 2
    sent = b"".join(call.args[0] for call in stream.write.call_args_list)
    assert sent.count(b"POST /v1/chat/completions HTTP/1.1") == 1
    assert usage[-1] == {"calls": 1, "reported_calls": 1, "input_tokens": 20, "output_tokens": 30}


@pytest.mark.parametrize("benchmark,attempts", [(True, 2), (False, 1)])
def test_connect_retry_limit(monkeypatch, benchmark, attempts):
    connect = Mock(side_effect=httpcore.ConnectError)
    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect)
    usage = []
    client = remote(None, usage, model="fixture-model", benchmark=benchmark)
    with pytest.raises(ProviderError):
        client.ask(PLAN, {}, Selection)
    assert connect.call_count == attempts
    assert len(usage) == 1
    assert usage[0]["calls"] == 1


@pytest.mark.parametrize("fault", ["read", "write", "write-timeout", 401, 429, 500])
def test_oss_never_replays_a_started_request(monkeypatch, fault):
    stream = mock_stream(fault if isinstance(fault, int) else 200)
    if fault == "read":
        stream.read = Mock(side_effect=httpcore.ReadTimeout)
    if fault == "write":
        # httpcore looks for an early error response after a failed body write.
        stream.write.side_effect = [None, httpcore.WriteError]
        stream.read = Mock(return_value=b"")
    if fault == "write-timeout":
        stream.write.side_effect = httpcore.WriteTimeout
    connect = Mock(return_value=stream)
    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect)
    usage = []
    client = remote(None, usage)
    with pytest.raises(ProviderError) as err:
        client.ask(PLAN, {}, Selection)
    if isinstance(fault, int):
        assert f"HTTP {fault}" in str(err.value)
    connect.assert_called_once()
    assert stream.write.called
    assert len(usage) == 1
    assert usage[0]["calls"] == 1


def test_oss_injected_transport_never_retried():
    handle = Mock(side_effect=httpx.ConnectTimeout("fixture"))
    client = remote(handle, [])
    with pytest.raises(ProviderError):
        client.ask(PLAN, {}, Selection)
    handle.assert_called_once()
