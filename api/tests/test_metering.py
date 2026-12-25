"""Missing usage is not equivalent to a reported zero. Responses are fixture data only."""

import json

import httpx
import pytest
from repomind.config import Config
from repomind.insights import _account
from repomind.provider import MAX_TOKENS_PER_CALL, PLAN, ProviderError, Remote, Selection

ANSWER = json.dumps({"paths": ["unit.py"], "plan": ["检查边界"]})


def client_for(provider, usage_records, *, answer=ANSWER):
    cfg = Config(provider=provider, model="fake", base_url="https://fixture.invalid", key="fixture")
    incoming = iter(usage_records)
    readings = []

    def send(request):
        if provider == "anthropic":
            response = {"content": [{"type": "text", "text": answer}]}
        else:
            response = {"choices": [{"message": {"content": answer}}]}
        value = next(incoming)
        if value is not None:
            response["usage"] = value
        return httpx.Response(200, json=response)

    return Remote(cfg, readings.append, httpx.MockTransport(send)), readings


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("value", [None, False, -1, 1.5, "123", [], {}, MAX_TOKENS_PER_CALL + 1])
def test_missing_partial_unbounded_or_invalid_counters_never_change_sum(provider, value):
    a, b = (
        ("input_tokens", "output_tokens")
        if provider == "anthropic"
        else ("prompt_tokens", "completion_tokens")
    )
    client, observations = client_for(
        provider, [{a: 17, b: 9}, {a: value, b: 99}, {a: 55, b: value}]
    )
    for _ in range(3):
        assert client.ask(PLAN, {}, Selection).paths == ["unit.py"]
    assert client.usage == dict(calls=3, reported_calls=1, input_tokens=17, output_tokens=9)
    assert [x["calls"] for x in observations] == [1, 1, 2, 2, 3, 3]
    assert [x["reported_calls"] for x in observations] == [0, 1, 1, 1, 1, 1]


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_reported_zero_counts_even_if_response_is_rejected(provider):
    names = (
        ("input_tokens", "output_tokens")
        if provider == "anthropic"
        else ("prompt_tokens", "completion_tokens")
    )
    client, readings = client_for(provider, [dict.fromkeys(names, 0)], answer="not an edit")
    with pytest.raises(ProviderError):
        client.ask(PLAN, {}, Selection)
    assert readings[-1] == dict(calls=1, reported_calls=1, input_tokens=0, output_tokens=0)


def test_absent_then_valid_usage_aggregates_only_valid_response():
    client, _ = client_for(
        "openai", [None, "not a mapping", {"prompt_tokens": 21, "completion_tokens": 8}]
    )
    for _ in range(3):
        client.ask(PLAN, {}, Selection)
    total = dict(calls=0, reported_calls=0, input_tokens=0, output_tokens=0)
    _account(total, client.usage)
    assert total == dict(calls=3, reported_calls=1, input_tokens=21, output_tokens=8)


@pytest.mark.parametrize(
    "row,registered",
    [
        (None, 0),
        ([], 0),
        ({"calls": -2}, 0),
        ({"calls": True}, 0),
        ({"calls": 4}, 0),
        ({"calls": 1, "reported_calls": 2, "input_tokens": 10, "output_tokens": 1}, 1),
        ({"calls": 1, "reported_calls": True, "input_tokens": 10, "output_tokens": 1}, 1),
        ({"calls": 1, "reported_calls": 1, "input_tokens": 0, "output_tokens": -1}, 1),
        ({"calls": 2, "input_tokens": 33, "output_tokens": 20}, 2),
        ({"calls": 1, "reported_calls": 1, "input_tokens": 2**64, "output_tokens": 1}, 1),
    ],
)
def test_legacy_or_invalid_aggregates_never_overstate_coverage(row, registered):
    total = dict(calls=0, reported_calls=0, input_tokens=0, output_tokens=0)
    _account(total, row)
    assert total == dict(calls=registered, reported_calls=0, input_tokens=0, output_tokens=0)
