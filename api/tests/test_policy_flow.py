"""Offline tests for the ten-check policy profile and the shared worker ceiling."""

import json
from dataclasses import replace

import httpx
import pytest
from repomind import (
    execution_trials,
    flow,
    inference_budget,
    policy_trials,
    provider,
    test_judge,
)

from api.tests import test_judge_flow as v10

CFG = replace(v10.CFG, sol_policy=True)
SUITE = {
    **v10.SCRIPTS,
    "limit_case": "from quota import allows_size\nsealed_limit = allows_size(8.001)\nassert sealed_limit is False",
    "alternate": "from client import accepts\nsealed_alternate = accepts(8.0)\nassert sealed_alternate in ('ok',)",
    "roundtrip": "from quota import allows_size\nsealed_cycle = int(str(8))\nassert allows_size(sealed_cycle) == allows_size(7)",
}


def test_policy_requires_explicit_isolated_judging():
    assert CFG.route_id != v10.CFG.route_id
    with pytest.raises(ValueError):
        replace(CFG, sol_judge=False)
    task, _, prepared = v10.setup_task(CFG)
    _, _, old = v10.setup_task(v10.CFG)
    assert task.scope.digest != old.preview["digest"]
    for key in ("bridge_windows", "pinned_windows", "evidence"):
        assert prepared.preview[key] == old.preview[key]


@pytest.mark.parametrize("template", ["PLAN", "EDIT"])
def test_policy_template_binding_does_not_invalidate_existing_judge_receipts(monkeypatch, template):
    task, _, _ = v10.setup_task(CFG)
    legacy, _, _ = v10.setup_task(v10.CFG)
    monkeypatch.setattr(policy_trials, template, getattr(policy_trials, template) + " changed")
    assert task.scope.digest != v10.setup_task(CFG)[0].scope.digest
    assert legacy.scope.digest == v10.setup_task(v10.CFG)[0].scope.digest


@pytest.mark.parametrize("cfg,handle", [(CFG, None), (v10.CFG, {})])
def test_requires_exact_executor_match(cfg, handle):
    task, repo, _ = v10.setup_task(cfg)

    def blocked(*args, **kwargs):
        pytest.fail("unexpected inference or execution")

    with execution_trials.bind(blocked, {}, challenge={}, contract={}, judge={}, policy=handle):
        with pytest.raises(flow.FlowError, match="隔离验证器"):
            flow.investigate(cfg, task, repo, blocked, httpx.MockTransport(blocked))
    assert execution_trials.current() is None


@pytest.mark.parametrize(
    "plan_spent,edit_cap", [(None, 10000), (6000, 10000), (4600, 11400), (2000, 12000)]
)
def test_larger_policy_plan_is_not_a_larger_worker_budget(plan_spent, edit_cap):
    assert inference_budget.Allowance().reserve("locate", policy=True)["limit"] == 4000
    assert inference_budget.Allowance().reserve("plan")["limit"] == 4000
    a = inference_budget.Allowance()
    plan = a.reserve("plan", policy=True)
    assert plan["limit"] == 6000
    a.settle(plan, None if plan_spent is None else (50, plan_spent))
    edit = a.reserve("edit", policy=True)
    assert edit["limit"] == edit_cap and a.remaining >= 12000
    a.settle(edit, (100, edit_cap))
    repair = a.reserve("repair", policy=True)
    assert (plan_spent or 6000) + edit_cap + repair["limit"] == 28000


def test_policy_runs_ten_probes_before_paired_edits_with_a_single_shared_allowance():
    task, repo, _ = v10.setup_task(CFG)
    calls, runs, checks, usage = [], [], [], []
    judge, policy = {}, {}
    proposal = v10.proposal
    answers = [
        SUITE,
        dict(primary=proposal("return size <= 8"), alternative=proposal("return not size > 8")),
        dict(
            primary=proposal("return size == 8 or size < 8"),
            alternative=proposal("return 8 >= size"),
        ),
    ]

    def respond(request):
        index = len(calls)
        calls.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": CFG.model,
                "usage": {"prompt_tokens": 101, "completion_tokens": [6000, 10000, 12000][index]},
                "choices": [
                    {"finish_reason": "stop", "message": {"content": json.dumps(answers[index])}}
                ],
            },
        )

    def runner(files, diff, tests):
        runs.append((len(calls), diff, len(tests)))
        baseline = (
            "assertion",
            "pass",
            "pass",
            "assertion",
            "pass",
            "assertion",
            "pass",
            "pass",
            "assertion",
            "assertion",
        )
        return baseline if diff is None else ("pass",) * 10, ("b" * 64, "c" * 64)

    def check(diff):
        checks.append(diff)
        return "independent" if len(checks) == 1 else None

    with (
        execution_trials.bind(runner, {}, challenge={}, contract={}, judge=judge, policy=policy),
        inference_budget.observe(usage),
    ):
        assert isinstance(execution_trials.current(), policy_trials.Session)
        result = flow.investigate(
            CFG,
            task,
            repo,
            lambda *a, **k: None,
            httpx.MockTransport(respond),
            candidate_check=check,
        )

    assert result["diff"] == checks[1]
    formats = [c["response_format"]["json_schema"] for c in calls]
    assert [f["name"] for f in formats] == ["PolicySuite", "PairedCandidates", "PairedCandidates"]
    assert set(formats[0]["schema"]["required"]) == set(SUITE)
    assert calls[0]["messages"][0]["content"] == provider.BOUNDARY + policy_trials.PLAN
    assert all(
        c["messages"][0]["content"].startswith(provider.BOUNDARY + policy_trials.EDIT)
        for c in calls[1:]
    )
    assert [r["stage"] for r in usage] == ["plan", "edit", "repair"]
    assert [c["max_completion_tokens"] for c in calls] == [6000, 10000, 12000]
    assert runs[:2] == [(1, None, 10)] * 2
    assert all(size == 10 for _, _, size in runs)
    payload = json.loads(calls[0]["messages"][1]["content"])
    tagged = [e for e in payload["evidence"] if "kind" in e]
    assert tagged and judge["evidence"] == test_judge.receipts(tagged)
    assert len(policy["rounds"]) == 2
    for token in (
        "hidden_marker",
        "sealed_limit",
        "sealed_alternate",
        "sealed_cycle",
        "b" * 64,
        "c" * 64,
    ):
        assert token not in repr((calls, result))
