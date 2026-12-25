"""Offline v12 route, disclosure and callback checks; transport never leaves this process."""

import json
from dataclasses import replace

import httpx
import pytest
from repomind import (
    context_scope,
    critic_trials,
    execution_trials,
    flow,
    inference_budget,
    patch_critic,
    policy_trials,
    provider,
)
from repomind.config import benchmark_route

from api.tests import test_policy_flow as v11

CFG = replace(v11.CFG, sol_critic=True)
CRITIQUE = {
    "overreach": "from quota import allows_size\nsealed_extra=allows_size(7)\nassert sealed_extra is True",
    "omission": "from client import accepts\nassert accepts(8)=='ok'",
    "alternative": "from quota import allows_size\nassert not allows_size(9)",
    "interaction": "from quota import allows_size\nassert [allows_size(i) for i in (1, 9)] == [True, False]",
}


def response(answer):
    return httpx.Response(
        200,
        json={
            "model": CFG.model,
            "usage": {"prompt_tokens": 70, "completion_tokens": 400},
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}],
        },
    )


def test_critic_route_is_explicit_and_inherits_grounded_policy_inputs():
    with pytest.raises(ValueError):
        replace(CFG, sol_policy=False)
    assert CFG.route_id == benchmark_route(CFG.model, critic=True) != v11.CFG.route_id
    _, _, old = v11.v10.setup_task(v11.CFG)
    _, _, new = v11.v10.setup_task(CFG)
    assert new.preview["digest"] != old.preview["digest"]
    for field in ("evidence", "pinned_windows", "bridge_windows"):
        assert new.preview[field] == old.preview[field]


@pytest.mark.parametrize(
    "mod,key", [(critic_trials, "PLAN"), (critic_trials, "EDIT"), (patch_critic, "PROMPT")]
)
def test_digest_binds_critic_templates_only_on_critic_route(monkeypatch, mod, key):
    old = v11.v10.setup_task(v11.CFG)[0]
    new = v11.v10.setup_task(CFG)[0]
    monkeypatch.setattr(mod, key, getattr(mod, key) + " changed")
    assert old.scope.digest == v11.v10.setup_task(v11.CFG)[0].scope.digest
    assert new.scope.digest != v11.v10.setup_task(CFG)[0].scope.digest


def test_unbound_calibration_uses_the_same_policy_grammar_with_critic_directions():
    task, _, prepared = v11.v10.setup_task(CFG)
    assert execution_trials.current() is None
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        return response(v11.SUITE)

    remote = provider.Remote(CFG, lambda _: None, httpx.MockTransport(handler))
    suite = remote.ask(
        context_scope.plan_template(prepared.preview),
        context_scope.planning_payload(task.prompt, prepared.preview),
        provider.Selection,
    )
    assert isinstance(suite, policy_trials.PolicySuite)
    (call,) = calls
    assert call["messages"][0]["content"] == provider.BOUNDARY + critic_trials.PLAN
    assert call["response_format"]["json_schema"]["name"] == "PolicySuite"
    assert call["max_completion_tokens"] == 6000


@pytest.mark.parametrize("cfg,handle", [(CFG, None), (v11.CFG, {})])
def test_cross_profile_is_rejected_before_any_work(cfg, handle):
    task, repo, _ = v11.v10.setup_task(cfg)

    def blocked(*args, **kwargs):
        pytest.fail("unexpected inference or execution")

    with execution_trials.bind(
        blocked,
        {},
        challenge={},
        contract={},
        judge={},
        policy={},
        critic=handle,
        critic_budget=[] if handle is not None else None,
    ):
        with pytest.raises(flow.FlowError, match="隔离验证器"):
            flow.investigate(cfg, task, repo, blocked, httpx.MockTransport(blocked))
    assert execution_trials.current() is None


@pytest.mark.parametrize("repair,offline", [(False, False), (True, False), (True, True)])
def test_worker_and_critic_receive_independent_messages_and_receipts(repair, offline):
    task, repo, _ = v11.v10.setup_task(CFG)
    calls, events, worker, review = [], [], [], []
    proposal = v11.v10.proposal
    candidates = dict(
        primary=proposal("return size <= 8"), alternative=proposal("return not size > 8")
    )
    responses = {"PolicySuite": v11.SUITE, "PairedCandidates": candidates, "Critique": CRITIQUE}

    checks, critic = [], {}

    def check(diff):
        checks.append(diff)
        return "independent" if repair and len(checks) == 1 else None

    def respond(request):
        item = json.loads(request.content)
        calls.append(item)
        schema = item["response_format"]["json_schema"]["name"]
        if schema == "Critique" and offline:
            return httpx.Response(503)
        if schema == "PairedCandidates" and checks:
            return response(
                dict(
                    primary=proposal("return 8 >= size"),
                    alternative=proposal("return size == 8 or size < 8"),
                )
            )
        return response(responses[schema])

    def runner(files, diff, scripts):
        values = ("pass",) * len(scripts)
        if len(scripts) == 4:
            return values
        return values, ("b" * 64, "c" * 64)

    def emit(stage, *args, **kw):
        if stage == "model":
            events.append(kw["usage"]["calls"])

    with (
        execution_trials.bind(
            runner,
            {},
            challenge={},
            contract={},
            judge={},
            policy={},
            critic=critic,
            critic_budget=review,
        ),
        inference_budget.observe(worker),
    ):
        assert type(execution_trials.current()) is critic_trials.Session
        result = flow.investigate(
            CFG, task, repo, emit, httpx.MockTransport(respond), candidate_check=check
        )
    assert [c["response_format"]["json_schema"]["name"] for c in calls] == [
        "PolicySuite",
        "PairedCandidates",
        "Critique",
    ] + (["PairedCandidates"] if repair else [])
    assert critic["status"] == ("error" if offline else "sealed")
    assert len(critic["rounds"]) == len(checks) == 1 + int(repair)
    assert checks[-1] == result["diff"]
    assert calls[1]["messages"][0]["content"].startswith(provider.BOUNDARY + critic_trials.EDIT)
    assert calls[2]["messages"][0]["content"] == provider.BOUNDARY + patch_critic.PROMPT
    assert all(c["store"] is False and len(c["messages"]) == 2 for c in calls)
    payload = json.loads(calls[2]["messages"][1]["content"])
    assert set(payload) == {"question", "path", "original", "proposal"}
    assert payload["path"] == "quota.py" and payload["question"] == task.prompt
    assert all(
        token not in repr(calls) for token in ("sealed_extra", "sealed_rival", "hidden_marker")
    )
    assert events == ([1, 2, 3] if repair else [1, 2])
    assert [r["stage"] for r in worker] == ["plan", "edit"] + (["repair"] if repair else [])
    assert [r["stage"] for r in review] == ["plan"]
    assert review[0]["status"] == ("unconfirmed" if offline else "complete")
