import json
from types import SimpleNamespace

import httpx
import pytest
from repomind.config import Config
from repomind.disclosure import sample_context
from repomind.flow import execute
from repomind.indexer import build_index
from repomind.provider import PLAN, ProviderError, Remote, Selection
from repomind.sample import SAMPLE_EDITS, SAMPLE_FILES, SAMPLE_PLAN, SAMPLE_PROMPT, SAMPLE_SUMMARY


def config(provider="anthropic"):
    return Config(
        provider=provider, base_url="https://model.invalid", key="private_api_key", model="unit"
    )


def invoke(handler, provider="anthropic", *, mode="remote"):
    task = SimpleNamespace(
        mode=mode, model="unit", prompt=SAMPLE_PROMPT, route_id=config(provider).route_id
    )
    repo = SimpleNamespace(sample=True, files=SAMPLE_FILES, graph=build_index(SAMPLE_FILES))
    if mode == "remote":
        sample_context(config(provider), repo, task)
    events = []

    def emit(kind, msg, paths=(), **fields):
        events.append({"kind": kind, "msg": msg, "paths": list(paths), **fields})

    execute(config(provider), task, repo, emit, httpx.MockTransport(handler))
    return events


def answer(obj):
    return httpx.Response(
        200,
        json={
            "content": [
                {"type": "thinking", "thinking": "not_shown"},
                {"type": "text", "text": json.dumps(obj)},
            ],
            "usage": {"input_tokens": 320, "output_tokens": 400},
        },
    )


SELECTION = dict(paths=["shop/pricing.py", "tests/test_checkout.py"], plan=SAMPLE_PLAN)


def test_replay_hits_correct_files_and_never_uses_api():
    events = invoke(lambda req: pytest.fail("network"), mode="demo")
    assert events[-1]["status"] == "pending_review"
    assert events[-2]["checks"][-1]["status"] == "skipped"
    assert set(events[0]["paths"][:2]) == set(SELECTION["paths"])
    assert not any(e["kind"] == "model" for e in events)


def test_structured_retry_against_original_and_budget():
    calls = []

    def handler(req):
        assert req.headers["x-api-key"] == "private_api_key"
        assert req.url.path == "/v1/messages"
        payload = json.loads(json.loads(req.content)["messages"][0]["content"])
        calls.append(payload)
        if len(calls) == 1:
            assert "evidence" in payload
            assert "tests/test_checkout.py" in payload["candidate_tests"]
            assert ["shop/checkout.py", "shop/pricing.py"] in payload["import_edges"]
            return answer(SELECTION)
        if len(calls) == 2:
            assert set(payload["sources"]) == set(SELECTION["paths"])
            return answer(
                dict(
                    summary="a", edits=[dict(path="shop/pricing.py", before="missing", after="abc")]
                )
            )
        assert "diagnostic" in payload
        assert calls[1]["sources"] == payload["sources"]
        return answer(dict(summary=SAMPLE_SUMMARY, edits=SAMPLE_EDITS))

    events = invoke(handler)
    assert events[-1]["status"] == "pending_review"
    assert events[-1]["diff"].count("+++ b/") == 2
    assert [e["usage"] for e in events if e["kind"] == "usage"][-1] == dict(
        calls=3, input_tokens=960, output_tokens=1200, reported_calls=3
    )
    assert len(calls) == 3 and "not_shown" not in str(events)


def test_outside_plan_rejected():
    def handler(req):
        if json.loads(req.content)["system"] == PLAN:
            return answer(SELECTION)
        return answer(
            dict(summary="a", edits=[dict(path="README.md", before="Orbit", after="Hidden")])
        )

    events = invoke(handler)
    assert events[-1]["status"] == "failed"
    assert "超出" in events[-1]["error"]


@pytest.mark.parametrize("code", [200, 307, 401, 429, 500])
def test_no_secrets_or_redirects(code):
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(
            code, headers={"Location": "https://else.invalid"}, text="sensitive_response"
        )

    events = invoke(handler)
    assert len(calls) == 1
    assert events[-1]["status"] == "failed"
    assert "sensitive_response" not in str(events)
    assert "private_api_key" not in str(events)


def test_openai_compatible_and_max_calls():
    def handler(req):
        assert req.url.path == "/chat/completions"
        assert req.headers["Authorization"] == "Bearer private_api_key"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(SELECTION)}}],
                "usage": {"prompt_tokens": 36, "completion_tokens": 18},
            },
        )

    c = Remote(config("openai"), lambda _: None, httpx.MockTransport(handler))
    for _ in range(3):
        assert c.ask(PLAN, {}, Selection).paths == SELECTION["paths"]
    assert c.usage["input_tokens"] == 108
    with pytest.raises(ProviderError):
        c.ask(PLAN, {}, Selection)
