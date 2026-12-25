"""Offline end-to-end contracts for the opt-in, evidence-grounded judge route."""

import json
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from repomind import (
    context_scope,
    evidence,
    execution_trials,
    flow,
    inference_budget,
    judged_trials,
    provider,
    snapshots,
    test_judge,
    wire,
)
from repomind.config import Config

CFG = Config(
    demo=False,
    provider="openai",
    model="gpt-6.2-sol",
    base_url="https://api.openai.com/v1",
    oss_benchmark=True,
    sol_grounded=True,
    sol_screen=True,
    sol_execute=True,
    sol_challenge=True,
    sol_contract=True,
    sol_judge=True,
)
V9 = replace(CFG, sol_judge=False)
PRIMARY = '''def allows_size(size):
    """Return True for sizes up to and including 8.
    >>> allows_size(4)
    True
    """
    return size < 8
'''
SCRIPTS = {
    "reproduction": "from quota import allows_size\nassert allows_size(8) is True",
    "boundary": "from quota import allows_size\nassert not allows_size(9)",
    "preservation": "from quota import allows_size\nobserved = allows_size(4)\nassert observed is True",
    "transfer": "from client import accepts\nassert accepts(8) == 'ok'",
    "compatibility": "from client import accepts\nassert [accepts(1), accepts(9)] == ['ok', 'no']",
    "rival": "from quota import allows_size\nsealed_rival = allows_size(8.0)\nassert sealed_rival == True",
    "legacy": "from quota import allows_size\nobserved = [allows_size(i) for i in (6, 9)]\nassert len(observed) == 2",
}


def setup_task(cfg=CFG):
    files = {
        "quota.py": PRIMARY,
        "client.py": "from quota import allows_size\ndef accepts(n):\n    return 'ok' if allows_size(n) else 'no'\n",
        "hidden.py": "from quota import allows_size\nhidden_marker = allows_size(8)\n",
    }
    repo = SimpleNamespace(
        id="repo", sample=False, workspace="w", files=files, revision=snapshots.digest(files)
    )
    task = SimpleNamespace(
        mode="remote",
        id="test",
        repo_id=repo.id,
        workspace=repo.workspace,
        requested_by="actor",
        prompt="Focus: allows_size\nInclude the limit in allows_size; preserve the return type.",
        model=cfg.model,
        route_id=cfg.route_id,
    )
    scope = dict(provider=cfg.provider, pinned_paths=["quota.py"], excluded_paths=["hidden.py"])
    prepared = context_scope.prepare(
        files=files,
        revision=repo.revision,
        repo_id=repo.id,
        workspace=task.workspace,
        actor=task.requested_by,
        prompt=task.prompt,
        model=task.model,
        route_id=task.route_id,
        **scope,
    )
    task.scope = SimpleNamespace(task_id=task.id, digest=prepared.preview["digest"], **scope)
    return task, repo, prepared


def test_judge_is_opt_in_and_keeps_v9_behavior():
    with pytest.raises(ValueError):
        replace(CFG, sol_contract=False)
    assert V9.route_id != CFG.route_id
    _, _, old = setup_task(V9)
    _, _, current = setup_task()
    assert not any("kind" in e for e in old.preview["evidence"])
    assert current.refs == old.refs
    assert current.preview["pinned_windows"] == old.preview["pinned_windows"]
    assert current.preview["bridge_windows"] == old.preview["bridge_windows"]
    assert current.preview["digest"] != old.preview["digest"]


@pytest.mark.parametrize("template", ["PLAN", "EDIT"])
def test_task_approval_binds_both_judge_templates(monkeypatch, template):
    _, _, current = setup_task()
    _, _, legacy = setup_task(V9)
    monkeypatch.setattr(judged_trials, template, getattr(judged_trials, template) + " changed")
    assert current.preview["digest"] != setup_task()[2].preview["digest"]
    assert legacy.preview["digest"] == setup_task(V9)[2].preview["digest"]


@pytest.mark.parametrize("cfg,handle", [(CFG, None), (V9, {})])
def test_rejects_cross_profile_executor_before_any_request(cfg, handle):
    task, repo, _ = setup_task(cfg)

    def blocked(*args, **kwargs):
        pytest.fail("unexpected inference or execution")

    with execution_trials.bind(blocked, {}, challenge={}, contract={}, judge=handle):
        with pytest.raises(flow.FlowError, match="隔离验证器"):
            flow.investigate(cfg, task, repo, blocked, httpx.MockTransport(blocked))
    assert execution_trials.current() is None


def test_escaped_planning_budget_only_admits_whole_tagged_records(monkeypatch):
    task, _, prepared = setup_task()
    preview = prepared.preview
    tagged = [entry for entry in preview["evidence"] if "kind" in entry]
    assert tagged[0]["kind"] == "example"
    payload = context_scope.planning_payload(task.prompt, preview)
    total = len(wire.encode(payload))
    for bound, expected in [(total, tagged), (total - 1, tagged[:-1])]:
        monkeypatch.setattr(context_scope, "MAX_PLANNING_CHARACTERS", bound)
        narrowed = setup_task()[2].preview
        actual = context_scope.planning_payload(task.prompt, narrowed)
        assert len(wire.encode(actual)) <= bound
        assert [entry for entry in actual["evidence"] if "kind" in entry] == expected


def proposal(after):
    return dict(
        summary="Include upper bound",
        edits=[dict(path="quota.py", before="return size < 8", after=after)],
    )


def test_judge_receives_disclosed_records_only_and_shares_worker_budget():
    task, repo, prepared = setup_task()
    calls, runs, frames, checks, usage = [], [], [], [], []
    judge, contract = {}, {}
    answers = [
        SCRIPTS,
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
                "usage": {"prompt_tokens": 101, "completion_tokens": [4000, 12000, 12000][index]},
                "choices": [
                    {"finish_reason": "stop", "message": {"content": json.dumps(answers[index])}}
                ],
            },
        )

    def runner(files, diff, tests):
        runs.append((len(calls), diff, len(tests)))
        base = ("assertion", "pass", "pass", "assertion", "pass", "assertion", "pass")
        return base if diff is None else ("pass",) * 7, ("b" * 64, "c" * 64)

    def check(diff):
        checks.append(diff)
        return "independent" if len(checks) == 1 else None

    def emit(event, *args, **kwargs):
        if event == "model":
            frames.append(kwargs["evidence"])

    with (
        execution_trials.bind(runner, {}, challenge={}, contract=contract, judge=judge),
        inference_budget.observe(usage),
    ):
        assert isinstance(execution_trials.current(), judged_trials.Session)
        result = flow.investigate(
            CFG, task, repo, emit, httpx.MockTransport(respond), candidate_check=check
        )

    assert result["diff"] == checks[1]
    assert [c["response_format"]["json_schema"]["name"] for c in calls] == [
        "JudgeSuite",
        "PairedCandidates",
        "PairedCandidates",
    ]
    assert [r["stage"] for r in usage] == ["plan", "edit", "repair"]
    assert [c["max_completion_tokens"] for c in calls] == [4000, 12000, 12000]
    assert calls[0]["messages"][0]["content"] == provider.BOUNDARY + judged_trials.PLAN
    assert all(
        c["messages"][0]["content"].startswith(provider.BOUNDARY + judged_trials.EDIT)
        for c in calls[1:]
    )
    assert runs[:2] == [(1, None, 7)] * 2
    assert all(size == 7 for _, _, size in runs)
    payloads = [json.loads(c["messages"][1]["content"]) for c in calls]
    entries = [r for r in payloads[0]["evidence"] if "kind" in r]
    assert entries and judge["evidence"] == test_judge.receipts(entries)
    assert frames[0] == evidence.capture(prepared, payloads[0], "planning")
    assert all("evidence" not in p for p in payloads[1:])
    assert contract["bridges"] == ["client.py"]
    assert len(judge["rounds"]) == 2
    for marker in ("hidden.py", "hidden_marker", "sealed_rival", "b" * 64, "c" * 64):
        assert marker not in repr((calls, frames, result))


@pytest.mark.parametrize(
    "schema,payload,restart,stage,answer",
    [
        (
            provider.Selection,
            {"question": "size?", "inventory": ["quota.py"]},
            False,
            "locate",
            dict(plan=["Read"], paths=["quota.py"]),
        ),
        (
            provider.Proposal,
            {"task": "include limit"},
            True,
            "repair",
            proposal("return size <= 8"),
        ),
    ],
)
def test_locator_and_truncated_repair_keep_their_original_grammars(
    schema, payload, restart, stage, answer
):
    usage, calls = [], []

    def respond(request):
        calls.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": CFG.model,
                "usage": {"prompt_tokens": 10, "completion_tokens": 20},
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}],
            },
        )

    remote = provider.Remote(CFG, lambda _: None, httpx.MockTransport(respond))
    with inference_budget.observe(usage):
        result = remote.ask("original", payload, schema, truncated_repair=restart)
    assert isinstance(result, schema)
    assert calls[0]["response_format"]["json_schema"]["name"] == schema.__name__
    assert calls[0]["messages"][0]["content"].startswith("original")
    assert usage[0]["stage"] == stage
