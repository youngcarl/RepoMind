"""Offline tests: real HTTP request shapes, no external inference."""

import json

import httpx
import pytest
from repomind import inference_budget as budget
from repomind import provider_reply
from repomind.config import Config
from repomind.provider import EDIT, PLAN, Proposal, Remote, Selection


def test_reserved_repair_and_pressure_threshold():
    for used, expected, effort in [
        (12000, 12000, "low"),
        (9000, 15000, "low"),
        (8999, 15001, "medium"),
        (100, 16000, "medium"),
    ]:
        a = budget.Allowance()
        plan = a.reserve("plan")
        a.settle(plan, (10, 4000))
        edit = a.reserve("edit")
        assert a.remaining == budget.RESERVE
        a.settle(edit, (1, used))
        fix = a.reserve("repair")
        assert (fix["limit"], fix["effort"]) == (expected, effort)
        assert 4000 + used + expected <= budget.WORKER


def test_missing_counts_are_not_refunded_and_overrun_fails_closed():
    a = budget.Allowance()
    for stage in ("plan", "edit", "repair"):
        event = a.reserve(stage)
        a.settle(event, None)
        assert event["output"] is None
    assert event["effort"] == "low" and a.remaining == 0
    with pytest.raises(provider_reply.ProviderError):
        a.reserve("repair")
    b = budget.Allowance()
    with pytest.raises(provider_reply.ProviderError):
        b.settle(b.reserve("edit"), (10, 12001))


@pytest.mark.parametrize("bench", [True, False])
@pytest.mark.parametrize("cut", [True, False])
def test_official_repair_and_receipt_isolation(bench, cut):
    c = Config(
        provider="openai",
        demo=False,
        key="fixture",
        model="gpt-6.2-sol",
        base_url="https://api.openai.com/v1",
        oss_benchmark=bench,
        sol_grounded=bench,
    )
    sent = []

    def serve(req):
        data = json.loads(req.content)
        sent.append(data)
        n = len(sent)
        content = (
            {"paths": ["a.py"], "plan": ["edit"]}
            if n == 1
            else {"edits": [{"path": "a.py", "before": "a", "after": "b"}], "summary": "done"}
        )
        return httpx.Response(
            200,
            json={
                "model": c.model,
                "choices": [
                    {
                        "finish_reason": "length" if n == 2 and cut else "stop",
                        "message": {"content": json.dumps(content), "reasoning": "never_save"},
                    }
                ],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": [1000, 12000 if cut else 600, 20][n - 1],
                },
            },
        )

    remote = Remote(c, lambda _: None, httpx.MockTransport(serve))
    trace = []
    with budget.observe(trace):
        remote.ask(PLAN, {}, Selection)
        with budget.observe([]):
            budget.Allowance().reserve("locate")
        if cut:
            with pytest.raises(provider_reply.ProviderError, match=provider_reply.TRUNCATED):
                remote.ask(EDIT, {}, Proposal)
        else:
            remote.ask(EDIT, {}, Proposal)
        remote.ask(EDIT, {}, Proposal, truncated_repair=cut)
        with pytest.raises(provider_reply.ProviderError):
            remote.ask(EDIT, {}, Proposal)
    budget.Allowance().reserve("plan")
    assert [e["stage"] for e in trace] == ["plan", "edit", "repair"]
    assert trace[1]["status"] == ("truncated" if cut else "complete")
    assert [body["max_completion_tokens"] for body in sent] == [
        4000,
        12000,
        15000 if cut else 16000,
    ]
    assert [body["reasoning_effort"] for body in sent] == [
        "medium",
        "medium",
        "low" if cut else "medium",
    ]
    assert all(body["store"] is False for body in sent)
    assert sum(r["output"] for r in trace) == remote.usage["output_tokens"]
    assert "never_save" not in json.dumps(trace)
