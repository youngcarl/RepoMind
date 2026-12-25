"""Offline integration of v8 agents, genuine graph dispatch, and a sealed fake runner."""

import json
from dataclasses import replace
from hashlib import sha256
from threading import Barrier
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError
from repomind import (
    api,
    challenges,
    config,
    context_scope,
    execution_trials,
    flow,
    inference_budget,
    provider,
    sandbox,
    screening,
    snapshots,
)

CFG = config.Config(
    demo=False,
    provider="openai",
    model="gpt-6.2-sol",
    base_url="https://api.openai.com/v1",
    key="offline-fixture",
    oss_benchmark=True,
    sol_grounded=True,
    sol_screen=True,
    sol_execute=True,
    sol_challenge=True,
)
VISIBLE = {"accessor.py": "def under_limit(x):\n    return x < 5\n"}
SUITE = {
    "reproduction": "from accessor import under_limit\nprobe_red = under_limit(5)\nassert probe_red",
    "boundary": "from accessor import under_limit\nprobe_edge = under_limit(5.1)\nassert not probe_edge",
    "preservation": "from accessor import under_limit\nobserved = under_limit(4)\nassert observed == True",
}
CONTROL = "a" * 64
DRIFT = "b" * 64
PASS = ("pass",) * 3
BASE = ("assertion", "pass", "pass")
PRIVATE = "private_runner_output"


@pytest.fixture(autouse=True)
def forbid_unmocked_requests(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("all model requests must use MockTransport")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)


def _proposal(after, before="return x < 5"):
    return dict(
        summary="implementation only", edits=[dict(path="accessor.py", before=before, after=after)]
    )


INITIAL = dict(primary=_proposal("return int(x <= 5)"), alternative=_proposal("return x <= 5"))
REPAIR = dict(
    primary=_proposal("return not x > 5"), alternative=_proposal("return x == 5 or x < 5")
)
PATCHES = tuple(
    sandbox.validate_edits(VISIBLE, proposal["edits"])[1]
    for pair in (INITIAL, REPAIR)
    for proposal in pair.values()
)


def _task(cfg=CFG):
    files = {**VISIBLE, "excluded.py": "hidden_marker = 42\n"}
    repo = SimpleNamespace(
        sample=False, files=files, revision=snapshots.digest(files), workspace="w", id="r"
    )
    task = SimpleNamespace(
        mode="remote",
        id="task",
        repo_id="r",
        workspace="w",
        requested_by="actor",
        prompt="Include the threshold in under_limit, preserving the public type",
        model=cfg.model,
        route_id=cfg.route_id,
    )
    scope = dict(
        provider=cfg.provider, excluded_paths=["excluded.py"], pinned_paths=["accessor.py"]
    )
    prepared = context_scope.prepare(
        files=files,
        revision=repo.revision,
        repo_id=repo.id,
        workspace=task.workspace,
        actor=task.requested_by,
        prompt=task.prompt,
        model=cfg.model,
        route_id=cfg.route_id,
        **scope,
    )
    task.scope = SimpleNamespace(task_id=task.id, digest=prepared.preview["digest"], **scope)
    return task, repo


class Harness:
    """Record only local synthetic inputs. Never import or execute the generated scripts."""

    def __init__(self):
        self.answers = [SUITE, INITIAL, REPAIR]
        self.finish = ["stop"] * 3
        self.calls, self.runs, self.checked, self.events = [], [], [], []
        self.trace, self.challenge, self.budget, self.static = {}, {}, [], []
        self.outputs = (4000, 12000, 12000)
        self.winner = PASS, CONTROL
        self.mutant = BASE, DRIFT
        self.barrier = Barrier(2, timeout=5)

    def respond(self, request):
        assert request.headers["authorization"] == "Bearer offline-fixture"
        body = json.loads(request.content)
        i = len(self.calls)
        self.calls.append(body)
        answer = self.answers[i]
        return httpx.Response(
            200,
            json=dict(
                model=CFG.model,
                choices=[
                    dict(finish_reason=self.finish[i], message=dict(content=json.dumps(answer)))
                ],
                usage=dict(prompt_tokens=70, completion_tokens=self.outputs[i])
                if self.outputs[i] is not None
                else {},
            ),
        )

    def runner(self, files, diff, scripts):
        self.runs.append((dict(files), diff, scripts, len(self.calls)))
        if diff is None:
            return BASE, CONTROL
        if diff in PATCHES:
            self.barrier.wait()
            if diff == PATCHES[0]:
                return PASS, DRIFT
            if diff == PATCHES[1]:
                return self.winner
            return PASS, CONTROL if diff == PATCHES[2] else DRIFT
        return self.mutant

    def run(self, category=None):
        def check(diff):
            self.checked.append(diff)
            return category if len(self.checked) == 1 else None

        def emit(*args, **kwargs):
            self.events.append((args, kwargs))

        with (
            execution_trials.bind(self.runner, self.trace, challenge=self.challenge),
            inference_budget.observe(self.budget),
            screening.observe(self.static),
        ):
            return flow.investigate(
                CFG, *_task(), emit, httpx.MockTransport(self.respond), candidate_check=check
            )


def _payload(body):
    assert body["store"] is False
    assert body["response_format"]["json_schema"]["strict"] is True
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    return json.loads(body["messages"][1]["content"])


def test_sealed_test_author_calibrates_before_patcher_and_only_winner_is_checked():
    h = Harness()
    result = h.run()
    assert execution_trials.current() is None
    assert [c["response_format"]["json_schema"]["name"] for c in h.calls] == [
        "ChallengeSuite",
        "PairedCandidates",
    ]
    first, second = h.calls
    assert challenges.PLAN in first["messages"][0]["content"]
    assert challenges.EDIT in second["messages"][0]["content"]
    assert set(first["response_format"]["json_schema"]["schema"]["properties"]) == set(SUITE)
    assert _payload(first)["pinned_paths"] == list(VISIBLE)
    assert _payload(second) == {
        "task": _task()[0].prompt,
        "plan": list(challenges.STEPS),
        "sources": VISIBLE,
    }
    assert h.trace["tests"] == list(SUITE.values())
    assert h.trace["baseline"] == list(BASE)
    assert h.runs[0] == ({}, None, tuple(SUITE.values()), 1)
    assert len(h.runs) == 4 and {r[1] for r in h.runs[1:3]} == set(PATCHES[:2])
    assert all(
        (files, scripts, n) == (VISIBLE, tuple(SUITE.values()), 2)
        for files, _, scripts, n in h.runs[1:]
    )
    (first_round,) = h.trace["rounds"]
    assert first_round["static"] == h.static[0]["selected"] == 0
    assert first_round["results"] == [list(PASS), list(PASS)]
    assert first_round["selected"] == 1
    assert h.challenge["control"] == CONTROL
    (audit,) = h.challenge["rounds"]
    assert audit["differential"] == ["drift", "equal"]
    mutant = h.runs[-1][1]
    assert mutant not in PATCHES and sha256(mutant.encode()).hexdigest() == audit["mutant"]["hash"]
    assert audit["mutant"]["outcome"] == "killed"
    assert h.checked == [result["diff"]] == [PATCHES[1]]
    assert result["diagnostic"] == "" and h.challenge["strategy"] is None
    for text in (
        "hidden_marker",
        "excluded.py",
        "probe_red",
        "probe_edge",
        "from accessor import",
        CONTROL,
        DRIFT,
        "reproduction=assertion",
        audit["mutant"]["hash"],
    ):
        assert text not in repr((h.calls, result, h.events))


@pytest.mark.parametrize(
    "category,winner,mutant,strategy",
    [
        ("independent", PASS, BASE, "reinterpret"),
        ("independent", PASS, PASS, "blind_spot"),
        ("independent", BASE, BASE, "trace"),
        ("independent", ("pass", "exception", "pass"), BASE, "boundary"),
        ("upstream", PASS, PASS, "narrow"),
        ("scope", PASS, PASS, "scope"),
    ],
)
def test_repair_only_gets_sanitized_strategy_and_selected_prior_edit(
    category, winner, mutant, strategy
):
    h = Harness()
    h.winner, h.mutant = (winner, CONTROL), (mutant, DRIFT)
    result = h.run(category)
    assert h.challenge["category"] == category and h.challenge["strategy"] == strategy
    assert len(h.trace["rounds"]) == 2 and len(h.runs) == 6
    assert h.challenge["rounds"][1]["mutant"] is None
    assert h.checked == [PATCHES[1], PATCHES[2]] and result["diff"] == PATCHES[2]
    assert len(h.calls) == 3 and result["attempts"] == 2
    retry = _payload(h.calls[2])
    assert retry["sources"] == VISIBLE and retry["plan"] == list(challenges.STEPS)
    assert retry["previous_edits"] == [{"path": "accessor.py", "after": "return x <= 5"}]
    assert retry["diagnostic"].startswith(challenges.ADVICE[strategy])
    for text in (
        "probe_red",
        "probe_edge",
        "from accessor import",
        CONTROL,
        DRIFT,
        "return int(x <= 5)",
        "reproduction=",
        "preservation=",
    ):
        assert text not in repr(h.calls[2])


def test_invalid_pair_repairs_anchors_without_running_invalid_candidates():
    h = Harness()
    h.answers[1] = dict(
        primary=_proposal("return False", "missing"), alternative=_proposal("return True", "absent")
    )
    result = h.run()
    assert h.challenge["strategy"] == "reanchor"
    assert h.trace["rounds"][0]["results"] == [None, None]
    assert h.challenge["rounds"][0]["mutant"] is None
    assert h.checked == [result["diff"]] == [PATCHES[2]]
    assert [r[3] for r in h.runs] == [1, 3, 3]


@pytest.mark.parametrize("reported", [True, False])
def test_peers_share_three_calls_and_one_completion_allowance(monkeypatch, reported):
    h = Harness()
    peers = []
    original = provider.Remote.ask

    def observe(peer, *args, **kwargs):
        peers.append(peer)
        return original(peer, *args, **kwargs)

    monkeypatch.setattr(provider.Remote, "ask", observe)
    if not reported:
        h.outputs = (None, 12000, 12000)
    h.run("upstream")
    tester, editor, repairer = peers
    assert tester is not editor and editor is repairer
    assert tester.usage is editor.usage and tester.allowance is editor.allowance
    assert [r["stage"] for r in h.budget] == ["plan", "edit", "repair"]
    assert all(r["status"] == "complete" for r in h.budget)
    assert [c["max_completion_tokens"] for c in h.calls] == [4000, 12000, 12000]
    assert editor.allowance.remaining == 0 and h.calls[-1]["reasoning_effort"] == "low"
    assert editor.usage == dict(
        calls=3,
        reported_calls=2 + int(reported),
        input_tokens=140 + 70 * int(reported),
        output_tokens=24000 + 4000 * int(reported),
    )
    with pytest.raises(provider.ProviderError):
        tester.ask("", {"task": "no fourth dispatch"}, provider.Selection)
    assert len(h.calls) == 3


@pytest.mark.parametrize("step", ["tester", "patcher"])
def test_no_test_directed_paths_and_no_single_candidate(step):
    h = Harness()
    if step == "tester":
        h.answers[0] = dict(SUITE, paths=["excluded.py"])
    else:
        h.answers[1] = dict(INITIAL, alternative=None)
    with pytest.raises(provider.ProviderError) as exc:
        h.run()
    assert "excluded.py" not in str(exc.value)
    assert len(h.runs) == int(step == "patcher") and not h.checked
    assert execution_trials.current() is None


def test_untrusted_checker_and_runner_failures_never_become_model_feedback():
    h = Harness()

    def broken(*args):
        raise RuntimeError(PRIVATE)

    h.runner = broken
    with pytest.raises(flow.FlowError) as exc:
        h.run(PRIVATE)
    assert len(h.calls) == 2 and len(h.checked) == 1
    assert h.trace["baseline"] == ["error"] * 3 and h.challenge["control"] is None
    assert h.trace["rounds"][0]["results"] == [["error"] * 3] * 2
    assert PRIVATE not in repr((exc.value, h.trace, h.challenge, h.calls, h.events))


def test_execution_opt_in_is_unavailable_to_team_environment_and_api(monkeypatch):
    env = dict(
        REPOMIND_DEMO="0",
        REPOMIND_MODEL=CFG.model,
        REPOMIND_BASE_URL=CFG.base_url,
        REPOMIND_PROVIDER="openai",
        REPOMIND_API_KEY="offline-fixture",
        REPOMIND_SOL_EXCERPTS="1",
        REPOMIND_SOL_SCREEN="1",
        REPOMIND_SOL_EXECUTE="1",
        REPOMIND_SOL_CHALLENGE="1",
        REPOMIND_OSS_BENCHMARK="1",
    )
    monkeypatch.setattr(config, "os", SimpleNamespace(environ=env))
    team = config.Config.load(worker=True)
    assert team.sol_screen and not (team.oss_benchmark or team.sol_execute or team.sol_challenge)
    assert len({CFG.route_id, replace(CFG, sol_challenge=False).route_id, team.route_id}) == 3
    for option in ("sol_execute", "sol_screen", "oss_benchmark", "sol_grounded"):
        with pytest.raises(ValueError):
            replace(CFG, **{option: False})
    for option in ("sol_challenge", "sol_execute", "runner", "candidate_check", "tests"):
        with pytest.raises(ValidationError) as exc:
            api.NewTask(repo_id="r", prompt="threshold", mode="remote", **{option: True})
        assert exc.value.errors()[0]["type"] == "extra_forbidden"


def test_v8_rejects_missing_or_wrong_executor_before_any_dispatch():
    def unexpected(*args):
        pytest.fail("no model or runner dispatch")

    def run():
        flow.investigate(CFG, *_task(), unexpected, httpx.MockTransport(unexpected))

    with pytest.raises(flow.FlowError, match="隔离"):
        run()
    with execution_trials.bind(unexpected, {}), pytest.raises(flow.FlowError, match="隔离"):
        run()

    v7 = replace(CFG, sol_challenge=False)
    with (
        execution_trials.bind(unexpected, {}, challenge={}),
        pytest.raises(flow.FlowError, match="隔离"),
    ):
        flow.investigate(v7, *_task(v7), unexpected, httpx.MockTransport(unexpected))


def test_calibration_is_single_use_and_discards_untrusted_observations():
    trace, challenge = {}, {}
    suite = challenges.ChallengeSuite(**SUITE)
    calls = []

    def runner(*args):
        calls.append(args)
        return BASE, PRIVATE

    with execution_trials.bind(runner, trace, challenge=challenge):
        session = execution_trials.current()
        session.calibrate(suite, "original")
        with pytest.raises(ValueError):
            session.calibrate(suite, "replacement")
        assert calls == [({}, None, tuple(SUITE.values()))]
    assert trace["baseline"] == list(BASE) and challenge["control"] is None
    assert PRIVATE not in repr((trace, challenge))
    with pytest.raises(ValueError), execution_trials.bind(runner, {}, challenge=challenge):
        pytest.fail("do not reuse a populated challenge record")


def test_v7_receipt_is_not_approval_for_v8_test_generation():
    task, repo = _task()
    old_task, _ = _task(replace(CFG, sol_challenge=False))
    assert old_task.scope.digest != task.scope.digest
    task.scope = old_task.scope

    def blocked(*args):
        pytest.fail("receipt mismatch must stop before any inference or execution")

    with execution_trials.bind(blocked, {}, challenge={}), pytest.raises(flow.FlowError):
        flow.investigate(CFG, task, repo, blocked, httpx.MockTransport(blocked))


def test_truncated_edit_discards_partial_pair_and_uses_the_single_compact_retry():
    h = Harness()
    h.finish[1] = "length"
    h.answers[1] = {"primary": _proposal("return partial_reply_marker")}
    h.answers[2] = REPAIR["primary"]
    result = h.run()
    assert [c["response_format"]["json_schema"]["name"] for c in h.calls] == [
        "ChallengeSuite",
        "PairedCandidates",
        "Proposal",
    ]
    assert [r["status"] for r in h.budget] == ["complete", "truncated", "complete"]
    assert [r["stage"] for r in h.budget] == ["plan", "edit", "repair"]
    retry = _payload(h.calls[2])
    assert retry["sources"] == VISIBLE and retry["plan"] == list(challenges.STEPS)
    assert retry["diagnostic"] == flow._TRUNCATION_DIAGNOSTIC
    assert retry["previous_edits"] == [] and h.calls[2]["reasoning_effort"] == "low"
    assert h.runs == [({}, None, tuple(SUITE.values()), 1)]
    assert h.static == h.trace["rounds"] == h.challenge["rounds"] == []
    assert h.challenge["strategy"] is None and h.challenge["category"] is None
    assert result["attempts"] == 2 and not result["diagnostic"]
    assert h.checked == [result["diff"]] == [PATCHES[2]]
    for marker in (
        "partial_reply_marker",
        "probe_red",
        "probe_edge",
        "from accessor import",
        CONTROL,
    ):
        assert marker not in repr((h.calls[2], h.events, result))
