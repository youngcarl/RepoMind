"""Strict non-streaming reply contract; the fixture is the only HTTP transport."""

import json

import httpx
import pytest
from repomind.config import Config
from repomind.provider import Proposal, ProviderError, Remote, Selection
from repomind.provider_reply import PROTOCOL, REFUSED, TOOL, TRUNCATED

PLAN = dict(paths=["a.py"], plan=["确认变更", "修改函数"])
EDITS = dict(summary="修正边界", edits=[dict(path="a.py", before="return 0", after="return 1")])
PRIVATE = "UNTRUSTED_REPLY_DATA"
ADAPTERS = ("openai", "anthropic")


def chat(text, **fields):
    return dict(choices=[dict(message=dict(content=text, **fields))])


def blocks(text, **fields):
    return dict(content=[dict(type="text", text=text)], **fields)


def envelope(adapter, text):
    return blocks(text) if adapter == "anthropic" else chat(text)


def ask(adapter, data, schema=Selection, error=None):
    cfg = Config(provider=adapter, key="fixture", model="fixture", base_url="https://mock.invalid")
    metrics = []
    seen = []

    def handle(request):
        assert request.url.host == "mock.invalid"
        seen.append(request.method)
        if isinstance(data, bytes):
            return httpx.Response(200, content=data)
        return httpx.Response(200, json=data)

    client = Remote(cfg, metrics.append, httpx.MockTransport(handle))
    if error:
        with pytest.raises(ProviderError) as exc:
            client.ask("fixture", {}, schema)
        assert str(exc.value) == error and PRIVATE not in str(exc.value)
        result = None
    else:
        result = client.ask("fixture", {}, schema).model_dump()
    assert seen == ["POST"]
    assert metrics[0] == dict(calls=1, reported_calls=0, input_tokens=0, output_tokens=0)
    return result


@pytest.mark.parametrize("provider", ADAPTERS)
@pytest.mark.parametrize("schema,value", [(Selection, PLAN), (Proposal, EDITS)])
@pytest.mark.parametrize("wrap", [None, "", "json"])
def test_compatible_plain_and_fenced_replies(provider, schema, value, wrap):
    text = json.dumps(value, ensure_ascii=False)
    if wrap is not None:
        f = chr(96) * 3
        text = f" \n{f}{wrap}\r\n{text}\n{f}  "
    data = envelope(provider, text)
    if provider == "anthropic":
        data["content"] = [
            {"type": "thinking", "thinking": PRIVATE},
            {"type": "redacted_thinking", "data": PRIVATE},
            {"type": "text", "text": text[:11]},
            {"type": "text", "text": text[11:]},
        ]
    else:
        data["choices"][0]["message"].update(
            tool_calls=[], function_call=None, refusal=None, reasoning_content=PRIVATE
        )
    assert ask(provider, data, schema) == value


@pytest.mark.parametrize("provider", ADAPTERS)
@pytest.mark.parametrize(
    "bad",
    [
        b'{"usage":1,"usage":2}',
        b'{"a":[{"name":1,"na\\u006de":2}]}',
        b'{"a":NaN}',
        b'{"a":Infinity}',
        b'{"a":1e999}',
        b'{"bad":"\xff"}',
        b"[" * 2100 + b"]" * 2100,
        b"[]",
    ],
)
def test_malformed_outer_payload(provider, bad):
    ask(provider, bad, error=PROTOCOL)


@pytest.mark.parametrize("provider", ADAPTERS)
def test_valid_text_never_rescues_invalid_envelope(provider):
    raw = json.dumps(envelope(provider, json.dumps(PLAN))).encode()
    key = b"choices" if provider == "openai" else b"content"
    for prefix in [b'"' + key + b'":[],', b'"noise":NaN,', b'"noise":1e999,', b'"error":{},']:
        ask(provider, b"{" + prefix + raw[1:], error=PROTOCOL)


@pytest.mark.parametrize("provider", ADAPTERS)
@pytest.mark.parametrize("schema,value", [(Selection, PLAN), (Proposal, EDITS)])
def test_no_duplicate_keys_in_valid_inner_json_or_appended_answers(provider, schema, value):
    raw = json.dumps(value)
    repeated = (
        '{"paths":[],' + raw[1:]
        if schema is Selection
        else raw.replace('"before":', '"before": "lost", "bef\\u006fre":')
    )
    for answer in (repeated, raw + raw, raw + PRIVATE, 7, None, [raw]):
        ask(provider, envelope(provider, answer), schema, PROTOCOL)


TEXT = json.dumps(PLAN)


@pytest.mark.parametrize(
    "data,reason",
    [
        (chat(TEXT, role="tool"), PROTOCOL),
        (chat(TEXT, refusal=PRIVATE), REFUSED),
        (chat(TEXT, tool_calls=[{"name": PRIVATE}]), TOOL),
        (chat(TEXT, function_call={}), TOOL),
        (dict(choices=chat(TEXT)["choices"] * 2), PROTOCOL),
        (dict(choices=[dict(finish_reason="length")]), TRUNCATED),
        (dict(choices=[dict(finish_reason="function_call")]), TOOL),
        (dict(choices=[dict(finish_reason="content_filter")]), REFUSED),
        (dict(choices=[dict(message=dict(content=TEXT), finish_reason=None)]), PROTOCOL),
    ],
)
def test_ambiguous_or_incomplete_openai_turns(data, reason):
    ask("openai", data, error=reason)


@pytest.mark.parametrize(
    "kind,reason",
    [
        ("tool_use", TOOL),
        ("server_tool_use", TOOL),
        ("tool_result", TOOL),
        ("unrecognized", PROTOCOL),
    ],
)
def test_mixed_actions_are_not_plain_text(kind, reason):
    data = blocks(TEXT, role="assistant", stop_reason="end_turn")
    data["content"].append(dict(type=kind, name=PRIVATE))
    ask("anthropic", data, error=reason)


@pytest.mark.parametrize(
    "fields,reason",
    [
        (dict(role="user"), PROTOCOL),
        (dict(stop_reason=None), PROTOCOL),
        (dict(stop_reason="model_context_window_exceeded"), TRUNCATED),
        (dict(stop_reason="pause_turn"), PROTOCOL),
        (dict(stop_reason="stop_sequence"), PROTOCOL),
    ],
)
def test_no_unsolicited_stop_sequence_or_partial_turns(fields, reason):
    ask("anthropic", blocks(TEXT, **fields), error=reason)
