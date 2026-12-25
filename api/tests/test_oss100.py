"""Blind denominator, provenance and per-turn receipt invariants."""

import json
from copy import deepcopy
from dataclasses import replace

import httpx
import pytest
from repomind.config import Config
from repomind.provider import EDIT, Proposal, Remote

from scripts import oss100_report as report
from scripts import oss100_run as run


def test_isolated_legacy_wire_profile():
    config = Config(
        provider="openai",
        demo=False,
        base_url=run.core.URL,
        model=run.MODEL,
        oss_benchmark=True,
        sol_grounded=True,
        key="fixture",
    )
    with pytest.raises(ValueError):
        replace(config, sol_legacy=True, sol_grounded=False)
    old = replace(config, sol_legacy=True)
    assert old.route_id != config.route_id

    def serve(request):
        msg = json.loads(request.content)
        assert msg["max_completion_tokens"] == 7200
        assert msg["reasoning_effort"] == "high"
        return httpx.Response(
            200,
            json={
                "model": config.model,
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": json.dumps(
                                {
                                    "edits": [{"path": "a.py", "before": "a", "after": "b"}],
                                    "summary": "edited",
                                }
                            )
                        },
                    }
                ],
            },
        )

    Remote(old, lambda u: None, httpx.MockTransport(serve)).ask(EDIT, {}, Proposal)


def test_cannot_drop_red_case_or_ambiguously_rewrite_node():
    red = ["t.py::f[one", "t.py::g"]
    run.link_nodes(["t.py::f[one more]", "t.py::g"], red, full=True)
    for bad in [["t.py::g"], ["t.py::x", "t.py::g"], ["t.py::f[one a]", "t.py::f[one b]"]]:
        with pytest.raises(RuntimeError):
            run.link_nodes(bad, red, full=True)


def test_require_new_100_unique_questions_and_projects():
    rows = [dict(id=str(i), project=f"org/lib{i % 5}", question=f"repair {i}") for i in range(100)]
    run.validate_cases(rows)
    for change in [{"question": "Repair  0  "}, {"id": "0"}, {"project": "SymPy/sympy"}]:
        with pytest.raises(RuntimeError):
            run.validate_cases(rows[:-1] + [rows[-1] | change])
    with pytest.raises(RuntimeError):
        run.validate_cases(rows[:-1])


def test_cannot_hide_truncated_turn_or_borrow_worker_tokens():
    usage = dict(calls=1, reported_calls=1, input_tokens=100, output_tokens=900)
    row = dict(
        status="delivered",
        ok=True,
        locator_usage=usage,
        usage=dict(calls=3, reported_calls=3, input_tokens=300, output_tokens=14000),
    )
    events = [
        dict(stage="locate", limit=4000, output=900, status="complete", effort="medium"),
        dict(stage="plan", limit=4000, output=1000, status="complete", effort="medium"),
        dict(stage="edit", limit=12000, output=12000, status="truncated", effort="medium"),
        dict(stage="repair", limit=15000, output=1000, status="complete", effort="low"),
    ]
    for e in events:
        e["input"] = 100
    report.verify_trace(events, row)
    for change in (
        {"limit": 16000},
        {"status": "truncated"},
        {"output": 300},
        {"effort": "medium"},
        {"prompt": "private"},
    ):
        altered = deepcopy(events)
        altered[-1].update(change)
        with pytest.raises(ValueError):
            report.verify_trace(altered, row)


def test_only_unconfirmed_transport_failures_qualify():
    row = dict(ok=False, diagnosis="provider_timeout", budget=[dict(status="unconfirmed")])
    assert run.interrupted(row)
    assert run.interrupted(dict(row, diagnosis=None, failure="ProviderError"))
    for change in (
        dict(ok=True),
        dict(http=429),
        dict(diagnosis="test_failed"),
        dict(budget=[]),
        dict(budget=[dict(status="truncated")]),
    ):
        assert not run.interrupted(row | change)


def test_receipt_fallback_and_route_mismatch_stop():
    row = dict(locator={}, ok=True)
    events = [
        dict(input=100, output=20, status="complete"),
        dict(input=None, output=None, status="model_mismatch"),
    ]
    run.account(row, events)
    assert row["locator"]["usage"] == dict(
        calls=1, reported_calls=1, input_tokens=100, output_tokens=20
    )
    assert row["usage"] == dict(calls=1, reported_calls=0, input_tokens=0, output_tokens=0)
    assert not row["ok"] and row["failure"] == "model_mismatch"


def test_dispatch_throttles_outages_not_unsolved_tasks():
    pace = run.DispatchPacer()
    outage = dict(ok=False, diagnosis="provider_timeout", budget=[dict(status="unconfirmed")])
    failed = dict(ok=False, diagnosis="test_failed", budget=[dict(status="complete")])
    pace.update(outage, 0)
    assert pace.delay(1) == 0
    pace.update(outage, 2)
    assert pace.delay(2) == 4
    assert pace.delay(6) == 0 and pace.delay(6) == 3
    for now in range(7, 20):
        pace.update(outage, now)
    assert pace.delay(19) == 30
    pace.update(failed, 20)
    assert pace.delay(20) == 0 and pace.failures == 0
